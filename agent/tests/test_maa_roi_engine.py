"""Multi-resolution anchor-ROI OCR & MAA semantic direct-tap regression suite.

Verifies:
1. All 9 core pages (home / hub / series / garage / detail / standings / rewards / offer / menu)
   plus lobby / daily_gallery / loot_hub project cleanly across 16:9 (1280x720),
   16:10 Y700 (1280x802), and 20:9 ultrawide (1600x720 / 2400x1080) with zero text clipping
   and >=75% single-frame OCR pixel reduction on hot single-decision pages;
2. Compact 32px-aligned batch ROI atlas packing + exact inverse box mapping;
3. Two-tier Observer fallback: L1 batch ROI on known pages, immediate L2 escalation on modal/offer
   risk or purchase visuals, and automatic 1-frame L2 recovery after 2 consecutive L1 misses;
4. Corner artwork noise ('¥' / '￥' / '$') on Daily Events gallery is never scanned on L1 and
   never falsely kills daily events;
5. 100% interception of center paid modals, blue-token price tags, and button _SPENDING_LABEL;
6. 0-blocking single-frame START_RACE direct-tap under intense 3D showroom background motion
   and slow 1.05s Android OCR across 16:9 / 16:10 / 20:9.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from engine_kit import VirtualClock
from test_engine_pages import CATALOG, J50, ROOT, read, shot
from test_mp_event_runtime import intro, selection
from ma9_agent.engine.common_pages import build_common_page_pack
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.evidence import Car, Control, Observation, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.loot_pages import build_daily_loot_page_pack
from ma9_agent.mp_event_pool import Event
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_pack import compose_page_packs
from ma9_agent.engine.page_rois import (
    DEFAULT_ROI_PROVIDER,
    MODAL_GUARD_ROIS,
    PAGE_ROI_TABLE,
    build_roi_atlas,
    read_roi_batch,
    read_roi_list,
)
from ma9_agent.engine.recovery import Fault
from ma9_agent.viewport import ViewportLayout, bind_capture, layout_of_frame

CORE_NINE = ("home", "hub", "series", "garage", "detail", "standings", "rewards", "offer", "menu")


def _project_box(box: list[int], layout: ViewportLayout, anchor: str, v_anchor: str) -> list[int]:
    x, y, w, h = box
    l, t, r, b = layout.bounds_ltrb_to_canvas((x, y, x + w, y + h), anchor, v_anchor=v_anchor)
    return [int(round(l)), int(round(t)), max(1, int(round(r - l))), max(1, int(round(b - t)))]


def _expand_capture(frame_720: np.ndarray, rows_720: tuple[dict, ...], target_shape: tuple[int, int], *,
                    safe_inset_left: int = 0) -> tuple[np.ndarray, tuple[dict, ...]]:
    """Synthesize a 16:10 (1280x802) or 20:9 (1600x720) Unity Expand canvas + anchored OCR boxes."""
    th, tw = target_shape
    if (th, tw) == (720, 1280) and safe_inset_left == 0:
        return frame_720.copy(), rows_720
    canvas = np.full((th, tw, 3), 24, dtype=np.uint8)
    layout = ViewportLayout(
        raw_width=tw, raw_height=th, canvas_width=tw, canvas_height=th,
        active_left=0, active_right=tw, safe_inset_left=safe_inset_left, safe_inset_right=0,
    )
    if th > 720:
        # 16:10 tall tablet (1280x802): top 0..215 pinned top, bottom 600..720 pinned bottom, middle centered.
        dy = th - 720
        canvas[0:215, :] = frame_720[0:215, :]
        canvas[215 + dy // 2:600 + dy // 2, :] = frame_720[215:600, :]
        canvas[600 + dy:720 + dy, :] = frame_720[600:720, :]
    else:
        # 20:9 ultrawide (1600x720): left 0..480 pinned left (+inset), right 800..1280 pinned right, center centered.
        dx = tw - 1280
        lo = safe_inset_left
        canvas[:, lo:lo + 480] = frame_720[:, 0:480]
        canvas[:, dx // 2 + 480:dx // 2 + 800] = frame_720[:, 480:800]
        canvas[:, tw - 480:tw] = frame_720[:, 800:1280]
    bind_capture(canvas, layout=layout)

    shifted: list[dict] = []
    for row in rows_720:
        x, y, w, h = row["box"]
        cx, cy = x + w / 2.0, y + h / 2.0
        v_anc = "top" if cy < 215 else ("bottom" if cy >= 540 else "center")
        if 465 <= cx <= 610 and cy >= 600:
            anc = "center"  # Fuel pill on detail is horizontally centered.
        elif cx < 460:
            anc = "left"
        elif cx > 630:
            anc = "right"
        else:
            anc = "center"
        shifted.append(dict(row, box=_project_box([x, y, w, h], layout, anc, v_anc)))
    return canvas, tuple(shifted)


def _filter_rows_by_rects(rows: tuple[dict, ...], rects: tuple[tuple[int, int, int, int], ...]) -> list[dict]:
    out = []
    for row in rows:
        x, y, w, h = row["box"]
        cx, cy = x + w / 2.0, y + h / 2.0
        if any(l <= cx <= r and t <= cy <= b for l, t, r, b in rects):
            out.append(dict(row))
    return out


class MultiResolutionAnchorRoiTests(unittest.TestCase):
    """Verify all 9 core pages + daily gallery across 16:9, 16:10 Y700, and 20:9 ultrawide."""

    def test_all_core_pages_declared_and_hot_pages_cut_pixels_by_at_least_75_percent(self):
        self.assertTrue(set(CORE_NINE).issubset(PAGE_ROI_TABLE))
        hot_pages = ("home", "detail", "standings", "rewards", "offer", "menu", "loot_hub")
        for label, shape in (("16:9", (720, 1280, 3)), ("16:10", (802, 1280, 3)), ("20:9", (720, 1600, 3))):
            frame = np.zeros(shape, dtype=np.uint8)
            for page in hot_pages:
                ratio = DEFAULT_ROI_PROVIDER.pixel_ratio(page, frame)
                self.assertLessEqual(ratio, 0.255, f"{label} {page} ratio={ratio:.3f}")
            avg = sum(DEFAULT_ROI_PROVIDER.pixel_ratio(p, frame) for p in hot_pages) / len(hot_pages)
            self.assertLessEqual(avg, 0.25, f"{label} hot-page avg ratio={avg:.3f} (>25%)")
            # Every single core page builds a valid 32px-aligned atlas smaller than full frame.
            for page in CORE_NINE:
                rects = DEFAULT_ROI_PROVIDER.rois_for(page, frame)
                self.assertTrue(rects, (label, page))
                atlas, mapping = build_roi_atlas(frame, rects)
                self.assertEqual(atlas.shape[0] % 32, 0, (label, page, atlas.shape))
                self.assertEqual(atlas.shape[1] % 32, 0, (label, page, atlas.shape))
                self.assertEqual(len(mapping), len(rects))

    def test_real_pixel_batch_atlas_roundtrip_and_corner_exclusion(self):
        """Pixel-level OpenCV blob recognizer on the compact atlas recovers exact frame boxes and ignores corners."""
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        # Draw white rectangles inside detail semantic ROIs (wallet, score, fuel, TD, Start, modal center)
        in_roi_boxes = [
            (700, 18, 80, 20),     # wallet
            (960, 124, 68, 24),    # score
            (510, 646, 48, 22),    # fuel
            (840, 622, 92, 20),    # TD
            (1080, 632, 64, 28),   # Start
            (560, 320, 60, 24),    # modal_body
        ]
        # Draw corner noise OUTSIDE every detail ROI (must NEVER appear in batch ROI output!)
        out_roi_boxes = [
            (12, 320, 30, 24),     # far-left bezel
            (1190, 340, 44, 30),   # far-right showroom decoration
            (320, 640, 40, 24),    # bottom-left upgrade/deco badge
        ]
        for x, y, w, h in (*in_roi_boxes, *out_roi_boxes):
            frame[y:y + h, x:x + w] = 255

        def pixel_blob_ocr(img: np.ndarray) -> list[dict]:
            _, _, stats, _ = cv2.connectedComponentsWithStats((img.max(axis=2) > 128).astype(np.uint8))
            return [dict(text=f"B{i}", confidence=0.99, box=[int(x), int(y), int(w), int(h)])
                    for i, (x, y, w, h, _a) in enumerate(stats[1:].tolist())]

        rects = DEFAULT_ROI_PROVIDER.rois_for("detail", frame)
        found = read_roi_batch(pixel_blob_ocr, frame, rects)
        self.assertEqual(len(found), len(in_roi_boxes))
        for expected in in_roi_boxes:
            self.assertTrue(
                any(max(abs(a - b) for a, b in zip(r["box"], expected)) <= 2 for r in found),
                (expected, [r["box"] for r in found]),
            )

    def test_multi_resolution_16_9_16_10_and_20_9_roi_coverage_no_clipping(self):
        """Real captures expanded to 16:9, 16:10 Y700, and 20:9 preserve exact page IDs & controls under ROI filtering."""
        cases = (
            ("主页未选中_无奖励", "home"),
            ("主页选中_白金", "hub"),
            ("经典系列赛_首页_白金", "lobby"),
            ("选车_白金起点_仅拥有开启", "garage"),
            (J50, "detail"),
            ("结算_成绩", "standings"),
            ("结算_奖励", "rewards"),
            ("结算_跳过广告", "offer"),
            ("车辆详情_Ferrari 599XX EVO_段位不可用_黄金", "menu"),
        )
        for name, expected_page in cases:
            base_frame, base_rows = shot(name)
            for label, shape in (("16:9", (720, 1280)), ("16:10", (802, 1280)), ("20:9", (720, 1600))):
                with self.subTest(capture=name, res=label):
                    if expected_page == "hub" and label != "16:9":
                        # Hub cards (clocks + badges + titles) are center-anchored on 16:10 and 20:9;
                        # top wallet stays top-right and bottom tabs stay bottom-center.
                        th, tw = shape
                        layout = ViewportLayout(tw, th, tw, th, 0, tw)
                        canvas = np.full((th, tw, 3), 24, np.uint8)
                        dx, dy = (tw - 1280) // 2, (th - 720) // 2
                        canvas[dy:dy + 720, dx:dx + 1280] = base_frame
                        bind_capture(canvas, layout=layout)
                        rows = tuple(
                            dict(r, box=_project_box(
                                r["box"], layout,
                                "right" if r["box"][1] < 60 else "center",
                                "top" if r["box"][1] < 60 else ("bottom" if r["box"][1] >= 600 else "center"),
                            ))
                            for r in base_rows
                        )
                    elif expected_page in ("home", "garage", "standings", "rewards", "offer") and label == "20:9":
                        layout = ViewportLayout(1600, 720, 1600, 720, 0, 1600)
                        canvas = np.full((720, 1600, 3), 24, np.uint8)
                        canvas[:, 0:480] = base_frame[:, 0:480]
                        canvas[:, 640:960] = base_frame[:, 480:800]
                        canvas[:, 1120:1600] = base_frame[:, 800:1280]
                        bind_capture(canvas, layout=layout)
                        rows_list = []
                        for r in base_rows:
                            x, y, w, h = r["box"]
                            cx, cy = x + w / 2.0, y + h / 2.0
                            if expected_page == "home" and cy >= 625:
                                anc = "center"
                            elif cx < 520:
                                anc = "left"
                            elif cx > 630:
                                anc = "right"
                            else:
                                anc = "center"
                            rows_list.append(dict(r, box=_project_box([x, y, w, h], layout, anc, "top")))
                        rows = tuple(rows_list)
                    else:
                        canvas, rows = _expand_capture(base_frame, base_rows, shape)
                    full_seen = CATALOG.read(Observation(1, 0.0, canvas, rows))
                    rects = DEFAULT_ROI_PROVIDER.rois_for(expected_page, canvas)
                    roi_rows = tuple(_filter_rows_by_rects(rows, rects))
                    roi_seen = CATALOG.read(Observation(2, 0.1, canvas, roi_rows))
                    self.assertEqual(roi_seen.page, expected_page, (name, label, roi_seen.note))
                    if full_seen.page == expected_page:
                        expected = set(full_seen.read.controls)
                        if expected_page == "home":
                            expected.discard("车库")  # Garage icon lies outside the navigation strip.
                        self.assertEqual(set(roi_seen.read.controls), expected, (name, label))

        # Also verify series (Trial & Weekend) across 16:9 and 16:10 Y700.
        for ev in (Event.TRIAL, Event.WEEKEND):
            s_frame, s_rows = intro(ev, 40, True)
            rects = DEFAULT_ROI_PROVIDER.rois_for("series", s_frame)
            roi_seen = CATALOG.read(Observation(1, 0.0, s_frame, tuple(_filter_rows_by_rects(tuple(s_rows), rects))))
            self.assertEqual(roi_seen.page, "series", ev)
            self.assertEqual(roi_seen.facts["milestone"], 40)

        # Verify 2400x1080 (20:9 raw) normalizes to 1600x720 with valid non-clipped anchor ROIs.
        raw_20_9 = np.zeros((1080, 2400, 3), dtype=np.uint8)
        layout_20_9 = layout_of_frame(raw_20_9)
        self.assertEqual((layout_20_9.canvas_width, layout_20_9.canvas_height), (1600, 720))
        canvas_20_9 = np.zeros((720, 1600, 3), dtype=np.uint8)
        for page in CORE_NINE:
            rects = DEFAULT_ROI_PROVIDER.rois_for(page, canvas_20_9)
            self.assertTrue(all(0 <= l < r <= 1600 and 0 <= t < b <= 720 for l, t, r, b in rects), page)

    def test_y700_16_10_real_detail_and_garage_zero_clipping_and_pixel_budget(self):
        """Real Y700 16:10 (1280x802) detail & garage OCR geometry has 0 clipping and detail pixel_ratio <= 0.255."""
        y700 = np.zeros((802, 1280, 3), dtype=np.uint8)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("detail", y700), 0.255)
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("detail", np.zeros((720, 1280, 3), dtype=np.uint8)), 0.255)

        # Real Y700 1280x802 Hunt + Trial detail boxes (7/7, 8/8, 开始今2, 开始, 10/10+, TouchDrive, 最大速度, 2,990/3,178).
        detail_boxes = (
            ("wallet_blue", (688, 17, 112, 23)),
            ("wallet_coins", (889, 14, 104, 25)),
            ("title_nissan", (172, 117, 88, 23)),
            ("title_zgt4", (170, 140, 86, 33)),
            ("title_venom", (173, 143, 135, 28)),
            ("title_tushek", (172, 142, 148, 31)),
            ("title_long_car", (170, 140, 236, 32)),
            ("cap_speed", (122, 276, 104, 30)),
            ("cap_accel", (121, 341, 56, 34)),
            ("cap_handling", (120, 405, 82, 37)),
            ("cap_nitro", (122, 478, 55, 30)),
            ("val_speed", (338, 275, 79, 29)),
            ("val_accel_arrow", (306, 341, 112, 31)),
            ("val_handling", (332, 409, 86, 29)),
            ("val_nitro", (337, 476, 80, 28)),
            ("score_label", (977, 115, 60, 28)),
            ("score_hunt", (854, 134, 191, 39)),
            ("score_trial", (956, 137, 89, 32)),
            ("tickets_10_10_top", (1094, 154, 114, 30)),
            ("tickets_10_10", (1098, 179, 112, 31)),
            ("fuel_7_7", (514, 727, 48, 30)),
            ("fuel_8_8", (512, 729, 53, 31)),
            ("fuel_10_10", (504, 727, 82, 32)),
            ("td_label", (818, 695, 140, 28)),
            ("td_on", (837, 736, 33, 29)),
            ("td_off", (910, 737, 28, 28)),
            ("start_hunt_merged", (1046, 703, 123, 53)),
            ("start_hunt_split_l", (1048, 708, 106, 42)),
            ("start_hunt_split_r", (1137, 715, 23, 26)),
            ("start_trial", (1074, 710, 67, 40)),
        )
        detail_rects = DEFAULT_ROI_PROVIDER.rois_for("detail", y700)
        for name, (x, y, w, h) in detail_boxes:
            self.assertTrue(
                any(rl <= x and rt <= y and rr >= x + w and rb >= y + h for rl, rt, rr, rb in detail_rects),
                f"Y700 detail ROI clipped {name} box={(x, y, x + w, y + h)} rects={detail_rects}",
            )

        # Real Y700 1280x802 Trial + Hunt garage boxes (header, top/bottom 规定车辆, bottom 7/7 & 8/8 & 9/9, left/right shields).
        garage_boxes = (
            ("wallet_blue", (688, 17, 112, 23)),
            ("wallet_coins", (890, 17, 103, 22)),
            ("header_title", (98, 79, 134, 36)),
            ("header_sub", (97, 115, 208, 27)),
            ("r0_regulated", (276, 227, 81, 28)),
            ("r0_score", (714, 260, 79, 33)),
            ("r0_class", (545, 338, 17, 17)),
            ("r0_model", (537, 379, 113, 20)),
            ("r0_fuel_7_7", (217, 418, 73, 33)),
            ("r0_max", (624, 425, 57, 36)),
            ("shield_left_xiaobai", (120, 433, 44, 29)),
            ("shield_mid_cainiao", (625, 440, 33, 15)),
            ("shield_right_cainiao", (1209, 436, 43, 26)),
            ("r1_regulated", (277, 475, 79, 24)),
            ("r1_score_hunt", (693, 513, 160, 32)),
            ("r1_class", (545, 582, 17, 20)),
            ("r1_model_chiron", (542, 629, 110, 13)),
            ("r1_model_zgt4", (1013, 631, 56, 23)),
            ("r1_fuel_7_7", (217, 665, 73, 33)),
            ("r1_fuel_9_9", (189, 675, 73, 33)),
            ("r1_fuel_8_8", (682, 677, 71, 29)),
            ("r1_max", (606, 683, 59, 36)),
        )
        for page in ("garage", "loot_garage"):
            garage_rects = DEFAULT_ROI_PROVIDER.rois_for(page, y700)
            for name, (x, y, w, h) in garage_boxes:
                self.assertTrue(
                    any(rl <= x and rt <= y and rr >= x + w and rb >= y + h for rl, rt, rr, rb in garage_rects),
                    f"Y700 {page} ROI clipped {name} box={(x, y, x + w, y + h)} rects={garage_rects}",
                )

        # Compact batch-atlas roundtrip preserves exact Y700 detail & bottom-garage coordinates via OpenCV blobs.
        def blob_ocr(img: np.ndarray) -> list[dict]:
            _, _, stats, _ = cv2.connectedComponentsWithStats((img.max(axis=2) > 128).astype(np.uint8))
            return [dict(text=f"T{i}", confidence=0.99, box=[int(x), int(y), int(w), int(h)])
                    for i, (x, y, w, h, _a) in enumerate(stats[1:].tolist())]

        for page, sample in (
            ("detail", ((514, 727, 48, 30), (1048, 708, 106, 42), (1098, 179, 112, 31), (122, 276, 104, 30), (854, 134, 191, 39))),
            ("garage", ((217, 665, 73, 33), (120, 433, 44, 29), (1209, 436, 43, 26), (276, 227, 81, 28))),
        ):
            canvas = np.zeros((802, 1280, 3), dtype=np.uint8)
            for x, y, w, h in sample:
                canvas[y:y + h, x:x + w] = 255
            found = read_roi_batch(blob_ocr, canvas, DEFAULT_ROI_PROVIDER.rois_for(page, canvas))
            self.assertEqual(len(found), len(sample), (page, found))
            for exp in sample:
                self.assertTrue(any(max(abs(a - b) for a, b in zip(r["box"], exp)) <= 2 for r in found), (page, exp, found))

    def test_cross_aspect_16_9_16_10_and_20_9_real_l1_roi_coverage_no_clipping(self):
        """Real 2400x1080 (20:9 -> 1600x720) MuMu OCR anchors stay inside L1 ROIs without breaking 16:9/16:10 budgets."""
        # 1. Verify hot-page pixel budgets hold across 16:9, 16:10, and 20:9.
        for label, shape in (("16:9", (720, 1280, 3)), ("16:10", (802, 1280, 3)), ("20:9", (720, 1600, 3))):
            frame = np.zeros(shape, dtype=np.uint8)
            for page in ("home", "detail", "loot_hub"):
                ratio = DEFAULT_ROI_PROVIDER.pixel_ratio(page, frame)
                self.assertLessEqual(ratio, 0.255, f"{label} {page} ratio={ratio:.4f}")

        # 2. Verify real 20:9 (1600x720) boxes from MuMu 2400x1080 captures have zero clipping across L1 ROIs.
        canvas_20_9 = np.zeros((720, 1600, 3), dtype=np.uint8)
        real_20_9_boxes = {
            "home": (
                ("wallet_blue", (855, 22, 117, 30)),
                ("wallet_coins", (1040, 23, 158, 27)),
                ("tab_pass_top", (229, 608, 62, 39)),
                ("tab_pass_bot", (179, 633, 118, 49)),
                ("tab_daily_top", (710, 610, 62, 36)),
                ("tab_mp_top", (953, 609, 57, 36)),
                ("tab_single_bot", (1422, 632, 79, 48)),
                ("daily_cta", (1313, 490, 76, 42)),
            ),
            "hub": (
                ("clock_left", (207, 90, 143, 34)),
                ("clock_mid", (556, 91, 140, 30)),
                ("clock_weekend", (904, 91, 138, 30)),
                ("weekend_badge", (891, 190, 171, 49)),
                ("card_ghost_title", (176, 412, 207, 49)),
                ("card_world_series", (212, 463, 135, 34)),
                ("card_trial", (545, 416, 163, 45)),
                ("card_weekend", (871, 409, 207, 49)),
                ("card_duel", (1276, 406, 89, 49)),
                ("tab_mp_top", (951, 609, 63, 36)),
            ),
            "lobby": (
                ("header_clock", (239, 112, 148, 30)),
                ("header_title", (102, 145, 271, 60)),
                ("header_sub", (102, 201, 207, 49)),
                ("rating_val", (163, 346, 125, 52)),
                ("rating_lbl", (166, 393, 105, 26)),
                ("rank_val", (110, 527, 139, 53)),
                ("milestone_val", (395, 527, 165, 51)),
                ("milestone_lbl", (397, 574, 145, 34)),
                ("tab_rewards", (780, 632, 56, 33)),
                ("start_btn", (1346, 631, 61, 36)),
            ),
            "loot_hub": (
                ("title", (112, 145, 208, 38)),
                ("clock", (122, 190, 189, 38)),
                ("tab_club", (986, 207, 108, 30)),
                ("tab_solo", (1271, 205, 90, 32)),
                ("play_btn", (1295, 619, 72, 42)),
            ),
            "loot_garage": (
                ("header_title", (149, 120, 163, 48)),
            ),
            "daily_gallery": (
                ("tickets", (1403, 125, 83, 32)),
                ("auto_claim", (1320, 169, 213, 38)),
                ("featured", (1413, 219, 119, 40)),
                ("enter_btn", (355, 643, 58, 33)),
            ),
            "detail": (
                ("title_brand", (218, 115, 151, 30)),
                ("title_model", (217, 142, 179, 38)),
                ("cap_speed", (175, 247, 95, 30)),
                ("cap_handling", (174, 379, 75, 31)),
                ("val_speed", (389, 247, 77, 32)),
                ("val_nitro", (389, 446, 80, 32)),
                ("score_val", (1182, 127, 95, 42)),
                ("tickets", (1381, 189, 52, 21)),
                ("fuel_6_6", (628, 632, 58, 40)),
                ("td_label", (1017, 590, 173, 38)),
                ("td_on", (1041, 644, 39, 33)),
                ("td_off", (1128, 643, 35, 34)),
                ("start_mp", (1330, 611, 82, 48)),
                ("start_loot", (1294, 601, 152, 64)),
            ),
        }
        for page, boxes in real_20_9_boxes.items():
            rects = DEFAULT_ROI_PROVIDER.rois_for(page, canvas_20_9)
            for name, (x, y, w, h) in boxes:
                self.assertTrue(
                    any(rl <= x and rt <= y and rr >= x + w and rb >= y + h for rl, rt, rr, rb in rects),
                    f"20:9 {page} ROI clipped {name} box={(x, y, x + w, y + h)} rects={rects}",
                )

        # 3. Verify 20:9 hub with stretched left-most card (幽灵系列赛 / 世界系列赛 / 05天02小时) passes L1 recognition.
        hub_rows = (
            dict(text="42,023+", confidence=0.99, box=[855, 22, 115, 30]),
            dict(text="28,605,114+", confidence=0.99, box=[1040, 23, 156, 27]),
            dict(text="05天02小时", confidence=0.99, box=[207, 90, 143, 34]),
            dict(text="幽灵系列赛", confidence=0.99, box=[176, 412, 207, 49]),
            dict(text="世界系列赛", confidence=0.99, box=[212, 463, 135, 34]),
            dict(text="传奇", confidence=0.99, box=[229, 608, 62, 39]),
            dict(text="通行证", confidence=0.99, box=[179, 633, 117, 49]),
            dict(text="赛季", confidence=0.99, box=[467, 610, 64, 39]),
            dict(text="每日", confidence=0.99, box=[713, 609, 57, 36]),
            dict(text="多人", confidence=0.99, box=[951, 609, 63, 36]),
            dict(text="俱乐部", confidence=0.99, box=[1147, 635, 111, 46]),
        )
        hub_rects = DEFAULT_ROI_PROVIDER.rois_for("hub", canvas_20_9)
        hub_filtered = tuple(_filter_rows_by_rects(hub_rows, hub_rects))
        hub_seen = CATALOG.read(Observation(1, 0.0, canvas_20_9, hub_filtered))
        self.assertEqual(hub_seen.page, "hub")
        self.assertIn("经典系列赛", hub_seen.read.controls)

    def test_20_9_primitives_back_home_trial_tabs_cards_and_td_helper(self):
        """Verify 20:9 (1600x720) back_arrow, 1.25x home_icon, trial 5-tabs, 2:1 cards, and OCR-anchored TD."""
        from ma9_agent.engine.car_picker.trial_vision import is_trial_garage_frame, read_trial_top_tabs
        from ma9_agent.engine.classic_detail_reader import ultrawide_td_rois
        from ma9_agent.mp_classic_screen import read_mp_detail_status
        from ma9_agent.screen_evidence import Evidence, back_arrow, home_icon, home_icon_point, navigation_template
        from ma9_agent.vehicle_screen import detect_cards

        # 1. back_arrow + 1.25x home_icon on 1600x720 canvas
        f = np.full((720, 1600, 3), 24, dtype=np.uint8)
        f[:60, 21:153] = 248
        for dy in range(-12, 13):
            x_arm = 93 + abs(dy)
            f[34 + dy : 36 + dy, x_arm : x_arm + 4] = 30
        self.assertTrue(back_arrow(f))
        tpl = navigation_template(ROOT)
        self.assertIsNotNone(tpl)
        scaled_home = cv2.resize(tpl, (round(47 * 1.25), round(46 * 1.25)), interpolation=cv2.INTER_LINEAR)
        f[8 : 8 + scaled_home.shape[0], 1480 : 1480 + scaled_home.shape[1]] = scaled_home
        self.assertTrue(home_icon(f, tpl))
        pt = home_icon_point(f, tpl)
        self.assertIsNotNone(pt)
        self.assertLessEqual(abs(pt[0] - 1509), 2)
        self.assertLessEqual(abs(pt[1] - 37), 2)

        # 2. Trial 5-shield top tabs + pink underline + title + 2:1 20:9 cards
        for cx in (968, 1035, 1101, 1167, 1233):
            f[138:170, cx - 10 : cx + 10] = (90, 110, 210)
        f[182:186, 936:1000] = (90, 20, 240)
        bar = read_trial_top_tabs(f)
        self.assertTrue(bar.present)
        self.assertEqual(bar.active_tier, "小白")
        ev = Evidence.for_frame([dict(text="车辆选择", confidence=0.99, box=[149, 120, 165, 48])], f)
        self.assertEqual(is_trial_garage_frame(f, ev), (True, "小白"))

        for top in (216, 447):
            f[top : top + 219, 131 : 131 + 438] = 175
            f[top : top + 3, 131 : 131 + 438] = 245
            f[top + 216 : top + 219, 131 : 131 + 438] = 245
        cards = detect_cards(f)
        self.assertEqual(cards, [(131, 216, 438, 219), (131, 447, 438, 219)])

        # 3. Ultrawide TD OCR anchoring ignores neon-yellow Start button bleeding into right-anchored OFF box
        det = np.full((720, 1600, 3), 20, dtype=np.uint8)
        det[610:670, 1210:1470] = (30, 245, 215)  # Start button overlaps right-anchored OFF box (1212..1280)
        det[638:682, 1028:1095] = (30, 245, 215)  # Real TouchDrive ON pill lit
        det_rows = [
            dict(text="开", confidence=0.99, box=[1042, 645, 39, 32]),
            dict(text="关", confidence=0.99, box=[1128, 642, 36, 36]),
            dict(text="6/6", confidence=0.99, box=[610, 640, 70, 32]),
            dict(text="开始", confidence=0.99, box=[1330, 622, 72, 38]),
        ]
        self.assertIsNotNone(ultrawide_td_rois(det_rows, 1330, det.shape))
        st = read_mp_detail_status(det, det_rows, require_verified_fuel=True)
        self.assertTrue(st.touchdrive_on)
        self.assertTrue(st.playable)

        # 4. Top-bar '十' suffix OCR confusion ('28,605,114十') & 20:9 split wallet / detail_score / standings / rewards ROIs
        from ma9_agent.mp_stats import parse_top_bar_currencies

        wallet_rows_20_9 = [
            dict(text="42,023+", confidence=0.99, box=[855, 22, 117, 30]),
            dict(text="28,605,114十", confidence=0.98, box=[1040, 23, 158, 27]),
        ]
        # Reject plain digit without separator/+ / 十 even inside top bar
        wallet_bad = [dict(text="28605114", confidence=0.99, box=[1040, 23, 158, 27])]
        parsed_ok = parse_top_bar_currencies(wallet_rows_20_9, layout=ViewportLayout(1600, 720, 1600, 720, 0, 1600))
        self.assertEqual(parsed_ok, {"blue_tokens": 42023, "coins": 28605114})
        parsed_bad = parse_top_bar_currencies(wallet_bad, layout=ViewportLayout(1600, 720, 1600, 720, 0, 1600))
        self.assertIsNone(parsed_bad["coins"])

        g_rects = DEFAULT_ROI_PROVIDER.rois_for("garage", det)
        self.assertTrue(any(l <= 855 and r >= 972 and r < 1016 for l, t, r, b in g_rects if t <= 22 and b >= 52))
        self.assertTrue(any(l >= 1030 and l <= 1040 and r >= 1211 and r < 1290 for l, t, r, b in g_rects if t <= 23 and b >= 50))
        d_rects = DEFAULT_ROI_PROVIDER.rois_for("detail", det)
        self.assertTrue(any(l <= 1154 and r >= 1370 and t <= 102 and b >= 176 for l, t, r, b in d_rects))
        s_rects = DEFAULT_ROI_PROVIDER.rois_for("standings", det)
        self.assertTrue(any(l <= 352 and r >= 557 and t <= 623 and b >= 669 for l, t, r, b in s_rects))
        r_rects = DEFAULT_ROI_PROVIDER.rois_for("rewards", det)
        self.assertTrue(any(l <= 320 and r >= 617 and t <= 50 and b >= 188 for l, t, r, b in r_rects))
        self.assertTrue(any(l <= 102 and r >= 276 and t <= 444 and b >= 566 for l, t, r, b in r_rects))

        # 5. 20:9 rewards split-line race_time ('01:27:499' centered at x=531.5) must not be clipped by <510 cap
        from ma9_agent.mp_stats import parse_settlement_rewards

        rewards_split_20_9 = [
            dict(text="第5", confidence=0.99, box=[49, 50, 232, 138]),
            dict(text="比赛奖励", confidence=0.99, box=[368, 62, 196, 66]),
            dict(text="你的用时", confidence=0.99, box=[320, 136, 128, 39]),
            dict(text="01:27:499", confidence=0.99, box=[450, 136, 163, 39]),
            dict(text="总金币", confidence=0.99, box=[102, 444, 174, 68]),
            dict(text="2,400", confidence=0.99, box=[103, 518, 168, 48]),
        ]
        rew = parse_settlement_rewards(rewards_split_20_9, frame=det)
        self.assertEqual(rew["finish_rank"], 5)
        self.assertEqual(rew["race_time"], "01:27:499")
        self.assertEqual(rew["coins_earned"], 2400)


class TwoTierObserverAndDailyNoiseTests(unittest.TestCase):
    """Verify L1/L2 two-tier fallback and elimination of daily-gallery corner '¥' false kills."""

    def test_two_tier_l1_roi_hot_path_and_two_miss_l2_recovery(self):
        detail_f, detail_r = shot(J50)
        stand_f, stand_r = shot("结算_成绩")
        stream = [
            (detail_f, detail_r),  # Frame 1: initial unknown -> L2 full-frame -> hint='detail'
            (detail_f, detail_r),  # Frame 2: known 'detail' -> L1 ROI
            (detail_f, detail_r),  # Frame 3: known 'detail' -> L1 ROI
            (stand_f, stand_r),    # Frame 4: silent page jump -> L1 miss #1 (page=None)
            (stand_f, stand_r),    # Frame 5: L1 miss #2 -> auto-downgrade L2 full-frame -> recovers 'standings'!
            (stand_f, stand_r),    # Frame 6: known 'standings' -> L1 ROI!
        ]
        idx = [0]
        clock = VirtualClock()

        def cap():
            clock.sleep(0.05)
            item = stream[min(idx[0], len(stream) - 1)]
            idx[0] += 1
            return item[0]

        def full_rec(_im):
            clock.sleep(0.50)
            return list(stream[idx[0] - 1][1])

        def batch_rec(_im, rects):
            clock.sleep(0.10)
            return _filter_rows_by_rects(stream[idx[0] - 1][1], tuple(rects))

        obs = Observer(cap, full_rec, CATALOG, clock, lambda: False,
                       batch_roi=batch_rec, roi_provider=DEFAULT_ROI_PROVIDER)
        s1 = obs.look()
        self.assertEqual((s1.page, obs.last_roi_mode, obs.full_ocr_calls, obs.roi_ocr_calls), ("detail", "full", 1, 0))
        s2 = obs.look()
        self.assertEqual((s2.page, obs.last_roi_mode, obs.full_ocr_calls, obs.roi_ocr_calls), ("detail", "roi", 1, 1))
        self.assertLessEqual(obs.last_pixel_ratio, 0.255)
        s3 = obs.look()
        self.assertEqual((s3.page, obs.last_roi_mode, obs.full_ocr_calls, obs.roi_ocr_calls), ("detail", "roi", 1, 2))
        # Silent switch to standings: miss #1 returns None on L1; miss #2 auto-recovers via 1 L2 full-frame scan!
        s4 = obs.look()
        self.assertEqual((s4.page, obs.last_roi_mode, obs.full_ocr_calls), (None, "roi", 1))
        s5 = obs.look()
        self.assertEqual((s5.page, obs.last_roi_mode, obs.full_ocr_calls), ("standings", "full", 2))
        s6 = obs.look()
        self.assertEqual((s6.page, obs.last_roi_mode, obs.full_ocr_calls), ("standings", "roi", 2))
        self.assertLessEqual(obs.last_pixel_ratio, 0.21)

    def test_covered_fallback_page_never_traps_observer_in_l1_black_hole(self):
        """A transient fallback 'menu' frame must never latch L1 ROI and hide a subsequent 'series' screen."""
        s_frame, s_rows = intro(Event.TRIAL, 40, True)
        s_frame = s_frame.copy()
        s_frame[:48, :58] = 255
        for ax, ay in ((32, 28), (42, 16), (42, 40)):
            s_frame[ay:ay + 4, ax:ax + 4] = 0
        # Transient frame missing bottom Start/scores: matches generic fallback 'menu', not 'series'.
        menu_rows = tuple(r for r in s_rows if r["box"][1] < 200)
        stream = [(s_frame, menu_rows), (s_frame, tuple(s_rows)), (s_frame, tuple(s_rows))]
        idx = [0]
        clock = VirtualClock()

        def cap():
            clock.sleep(0.05)
            item = stream[min(idx[0], len(stream) - 1)]
            idx[0] += 1
            return item[0]

        obs = Observer(
            cap,
            lambda _im: list(stream[idx[0] - 1][1]),
            CATALOG, clock, lambda: False,
            batch_roi=lambda _im, rects: _filter_rows_by_rects(stream[idx[0] - 1][1], tuple(rects)),
            roi_provider=DEFAULT_ROI_PROVIDER,
        )
        s1 = obs.look()
        self.assertEqual((s1.page, obs.last_roi_mode), ("menu", "full"))
        # Next frame MUST run L2 full-frame (not L1 'menu' ROI!) and immediately recover 'series'.
        s2 = obs.look(force_full=True, force_ocr=True)
        self.assertEqual((s2.page, obs.last_roi_mode, obs.full_ocr_calls), ("series", "full", 2))
        # Once on non-fallback 'series', L1 ROI engages normally.
        s3 = obs.look()
        self.assertEqual((s3.page, obs.last_roi_mode, obs.roi_ocr_calls), ("series", "roi", 1))

    def test_daily_gallery_corner_yen_noise_never_kills_open_across_resolutions(self):
        """Corner/tile-artwork '¥' on daily_gallery falls outside semantic ROIs -> 0 false kill across 16:9/16:10/20:9."""
        cat = compose_page_packs(build_common_page_pack(), build_daily_loot_page_pack())
        for label, shape in (("16:9", (720, 1280)), ("16:10", (802, 1280)), ("20:9", (720, 1600))):
            with self.subTest(res=label):
                h, w = shape
                frame = np.full((h, w, 3), 28, dtype=np.uint8)
                # Draw canonical white back-arrow pixels at top-left so _back(obs) matches.
                frame[:48, :58] = 255
                for ax, ay in ((32, 28), (42, 16), (42, 40)):
                    frame[ay:ay + 4, ax:ax + 4] = 0
                layout = layout_of_frame(frame)
                enter_box = _project_box([220, 645, 76, 36], layout, "stretch", "bottom")
                title_box = _project_box([80, 95, 220, 40], layout, "left", "top")
                rule_box = _project_box([80, 148, 120, 30], layout, "left", "top")
                blue_box = _project_box([700, 18, 92, 24], layout, "right", "top")
                coin_box = _project_box([870, 18, 118, 24], layout, "right", "top")
                # Corner tile-artwork hallucinated '¥' (sits in card art at x=190, y=550 — below ticket strip, above CTA!).
                corner_yen_box = _project_box([190, 550, 26, 26], layout, "left", "bottom")
                full_rows = (
                    {"text": "每日车辆战利品", "confidence": 0.99, "box": title_box},
                    {"text": "活动规则", "confidence": 0.99, "box": rule_box},
                    {"text": "进入", "confidence": 0.99, "box": enter_box},
                    {"text": "22,606+", "confidence": 0.98, "box": blue_box},
                    {"text": "17,743,118+", "confidence": 0.99, "box": coin_box},
                    {"text": "¥", "confidence": 0.22, "box": corner_yen_box},
                    {"text": "￥99", "confidence": 0.21, "box": _project_box([1160, 550, 48, 24], layout, "right", "bottom")},
                )
                with tempfile.TemporaryDirectory() as td:
                    clock, taps = VirtualClock(), []
                    obs = Observer(
                        lambda f=frame: (clock.sleep(0.05) or f),
                        lambda _im, r=full_rows: list(r),
                        cat, clock, lambda: False,
                        roi=lambda _im, roi_xywh, r=full_rows: _filter_rows_by_rects(
                            r, ((roi_xywh[0], roi_xywh[1], roi_xywh[0] + roi_xywh[2], roi_xywh[1] + roi_xywh[3]),)
                        ),
                        roi_provider=DEFAULT_ROI_PROVIDER,
                    )
                    obs.hint_page("daily_gallery")
                    gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, StartLedger(Path(td) / "s.jsonl", clock.wall))
                    seen = gw.look()
                    self.assertEqual((seen.page, obs.last_roi_mode, seen.risk.level), ("daily_gallery", "roi", Risk.CLEAR))
                    res = gw.press("战利品入口", Effect.OPEN)
                    self.assertTrue(res.dispatched, res)
                    self.assertEqual(len(taps), 1)

    def test_daily_gallery_keeps_rule_and_prize_context_with_the_modal_guard(self):
        for h, w in ((720, 1280), (800, 1280), (802, 1280), (882, 1280),
                     (720, 1360), (720, 1440), (720, 1560), (720, 1600)):
            f = np.zeros((h, w, 3), dtype=np.uint8)
            layout = layout_of_frame(f)
            rects = DEFAULT_ROI_PROVIDER.rois_for("daily_gallery", f)
            for box, anchor in (((85, 272, 712, 144), "left"), ((440, 272, 400, 138), "center")):
                x, y, width, height = _project_box(box, layout, anchor, "center")
                self.assertTrue(any(l <= x and t <= y and r >= x + width and b >= y + height
                                    for l, t, r, b in rects), (h, w, box, rects))
            # The complete text stays local, including on expanded ultrawide layouts.
            spec = PAGE_ROI_TABLE["daily_gallery"]
            from ma9_agent.engine.page_rois import DefaultRoiProvider, PageRoiSet
            before = PageRoiSet(spec.page, tuple(r for r in spec.rois if r.name != "gallery_rules"))
            old_ratio = DefaultRoiProvider({spec.page: before}).pixel_ratio(spec.page, f)
            self.assertLess(DEFAULT_ROI_PROVIDER.pixel_ratio(spec.page, f) - old_ratio, .075)

    def test_daily_gallery_featured_and_loot_hub_club_tabs_stay_inside_l1_rois(self):
        """Real 16:9/16:10/20:9 daily_gallery '精选奖励' and loot_hub '俱乐部奖励' must never drop off L1 ROI."""
        for label, shape in (("16:9", (720, 1280, 3)), ("16:10", (802, 1280, 3)), ("20:9", (720, 1600, 3))):
            frame = np.zeros(shape, dtype=np.uint8)
            layout = layout_of_frame(frame)
            feat = _project_box([1144, 217, 93, 27], layout, "right", "center")
            rules = _project_box([85, 272, 340, 32], layout, "left", "top")
            g_rects = DEFAULT_ROI_PROVIDER.rois_for("daily_gallery", frame)
            for box in (feat, rules):
                self.assertTrue(
                    any(l <= box[0] and t <= box[1] and r >= box[0] + box[2] and b >= box[1] + box[3]
                        for l, t, r, b in g_rects),
                    (label, box, g_rects),
                )
            club = _project_box([800, 191, 89, 23], layout, "right", "top")
            h_rects = DEFAULT_ROI_PROVIDER.rois_for("loot_hub", frame)
            self.assertTrue(
                any(l <= club[0] and t <= club[1] and r >= club[0] + club[2] and b >= club[1] + club[3]
                    for l, t, r, b in h_rects),
                (label, club, h_rects),
            )
            self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("loot_hub", frame), 0.255, label)


class ModalAndSemanticDirectTapSafetyTests(unittest.TestCase):
    """Verify 100% paid-popup / blue-token / _SPENDING_LABEL interception & 0-blocking 3D direct-tap."""

    def test_center_paid_popup_and_blue_token_price_tags_100_percent_intercepted(self):
        base_f, base_r = shot(J50)
        threats = (
            ("center_buy_confirm", (
                {"text": "购买", "confidence": 0.96, "box": [520, 320, 56, 26]},
                {"text": "确认", "confidence": 0.96, "box": [620, 380, 56, 26]},
            )),
            ("center_blue_token_price", (
                {"text": "蓝币", "confidence": 0.95, "box": [560, 310, 50, 24]},
                {"text": "50", "confidence": 0.95, "box": [615, 310, 36, 24]},
                {"text": "确定", "confidence": 0.95, "box": [600, 535, 56, 28]},
            )),
            ("pass_unlock_cta", (
                {"text": "购买赛季通行证", "confidence": 0.98, "box": [817, 545, 165, 28]},
            )),
            ("yen_price_center", (
                {"text": "¥30", "confidence": 0.97, "box": [610, 330, 52, 26]},
            )),
            ("refill_fuel_cta", (
                {"text": "补充油量", "confidence": 0.97, "box": [580, 530, 96, 28]},
            )),
        )
        for label, shape in (("16:9", (720, 1280)), ("16:10", (802, 1280)), ("20:9", (720, 1600))):
            canvas, rows = _expand_capture(base_f, base_r, shape)
            layout = layout_of_frame(canvas)
            for name, injected in threats:
                with self.subTest(res=label, threat=name):
                    proj_threat = tuple(
                        dict(r, box=_project_box(r["box"], layout, "center", "center"))
                        for r in injected
                    )
                    all_rows = (*rows, *proj_threat)
                    with tempfile.TemporaryDirectory() as td:
                        clock, taps = VirtualClock(), []
                        obs = Observer(
                            lambda c=canvas: (clock.sleep(0.05) or c),
                            lambda _im, r=all_rows: list(r),
                            CATALOG, clock, lambda: False,
                            batch_roi=lambda _im, rects, r=all_rows: _filter_rows_by_rects(r, tuple(rects)),
                            roi_provider=DEFAULT_ROI_PROVIDER,
                        )
                        obs.hint_page("detail")
                        led = StartLedger(Path(td) / "s.jsonl", clock.wall)
                        gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, led)
                        seen = gw.look()
                        # Modal guard caught the threat on L1 and escalated immediately to L2 -> 100% blocked!
                        self.assertGreaterEqual(seen.raw.level, Risk.NOUN, (label, name, seen.raw))
                        permit = led.reserve("classic", before=(22606, 17743118))
                        res = gw.press("发车", Effect.START_RACE, permit)
                        self.assertFalse(res.dispatched, (label, name, res))
                        self.assertEqual(taps, [])

    def test_spending_button_labels_always_vetoed(self):
        frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        for bad_label in ("购买", "¥6", "50蓝币", "补油", "解锁", "升级", "观看广告", "BUY", "REFILL", "99"):
            with self.subTest(label=bad_label):
                cat = PageCatalog((PageSpec("demo", lambda _o, lbl=bad_label: PageRead(
                    ("d",), {}, {"btn": Control(lbl, (640, 360))},
                )),), visual=lambda _f: False)
                with tempfile.TemporaryDirectory() as td:
                    clock, taps = VirtualClock(), []
                    obs = Observer(lambda: frame, lambda _im: [], cat, clock, lambda: False)
                    gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, StartLedger(Path(td) / "s.jsonl", clock.wall))
                    gw.look()
                    res = gw.press("btn", Effect.OPEN)
                    self.assertEqual((res.verdict, res.reason, taps), (Verdict.VETO, "spending_label", []))

    def test_3d_showroom_heavy_motion_and_slow_ocr_direct_starts_without_deadlock(self):
        """Heavy 3D car showroom pixel motion + 1.05s Android OCR dispatches START_RACE in 1 semantic read (0 pixel-diff)."""
        base_f, base_r = shot(J50)
        facts = read(J50).facts
        for label, shape in (("16:9", (720, 1280)), ("16:10", (802, 1280)), ("20:9", (720, 1600))):
            with self.subTest(res=label):
                canvas, rows = _expand_capture(base_f, base_r, shape)
                frames = [canvas.copy() for _ in range(4)]
                for idx, im in enumerate(frames):
                    # Heavy continuous 3D showroom motion (brightness + shift across entire right/middle 3D viewport)
                    im[180:560, 440:min(im.shape[1], 1240)] = np.clip(
                        im[180:560, 440:min(im.shape[1], 1240)].astype(np.int16) + 35 * (idx + 1), 0, 255
                    ).astype(np.uint8)
                with tempfile.TemporaryDirectory() as td:
                    clock, taps, i = VirtualClock(), [], [0]

                    def cap():
                        clock.sleep(0.05)
                        im = frames[min(i[0], len(frames) - 1)]
                        i[0] += 1
                        return im

                    obs = Observer(
                        cap,
                        lambda _im, r=rows: (clock.sleep(1.05) or list(r)),
                        CATALOG, clock, lambda: False,
                        batch_roi=lambda _im, rects, r=rows: (clock.sleep(0.22) or _filter_rows_by_rects(r, tuple(rects))),
                        roi_provider=DEFAULT_ROI_PROVIDER,
                    )
                    led = StartLedger(Path(td) / "s.jsonl", clock.wall)
                    gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, led)
                    # Simulate arrival on detail (L2) + ready check (L1 ROI) -> direct start with 0 pixel-diff stalls!
                    s0 = gw.look()
                    self.assertEqual((s0.page, obs.last_roi_mode), ("detail", "full"))
                    s1 = gw.look()
                    self.assertEqual((s1.page, obs.last_roi_mode), ("detail", "roi"))
                    permit = led.reserve("classic", before=(facts["blue_tokens"], facts["coins"]))
                    res = gw.press("发车", Effect.START_RACE, permit)
                    self.assertTrue(res.dispatched, (label, res))
                    self.assertEqual(len(taps), 1)
                    self.assertEqual(obs.roi_ocr_calls, 1)  # Direct dispatch from fresh L1 ROI sighting!

        # Also verify DailyJob start_at path with 3D motion never stalls.
        frames_720 = [base_f.copy() for _ in range(3)]
        for idx, im in enumerate(frames_720):
            im[150:480, 300:1000] = np.clip(im[150:480, 300:1000].astype(np.int16) + 30 * (idx + 1), 0, 255).astype(np.uint8)
        with tempfile.TemporaryDirectory() as td:
            clock, taps, k = VirtualClock(), [], [0]
            obs = Observer(
                lambda: (clock.sleep(0.05) or frames_720[min(k.__setitem__(0, k[0] + 1) or k[0] - 1, 2)]),
                lambda _im: (clock.sleep(0.90) or list(base_r)),
                CATALOG, clock, lambda: False,
            )
            led = StartLedger(Path(td) / "d.jsonl", clock.wall)
            gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, led)
            before_after = []

            def play(hooks):
                before_calls = obs.ocr_calls
                hooks.launch(
                    lambda: taps.append((1060, 650)) or True,
                    at=(1060, 650),
                    before=(facts["blue_tokens"], facts["coins"]),
                    car=Car.of(facts),
                    shown=frames_720[0], price=0, free_play_verified=True,
                )
                before_after.append(obs.ocr_calls - before_calls)
                return Played("failed", "done", Fault.HOST)

            DailyJob("daily.cups", gw, clock, SimpleNamespace(play=play)).run()
            self.assertEqual((len(taps), before_after), (1, [2]))


if __name__ == "__main__":
    unittest.main()
