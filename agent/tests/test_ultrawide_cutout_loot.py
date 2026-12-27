"""Regression tests for 20:9 cutout (1600x720, safe_inset_left=68) loot gallery, shop back arrow, and single-run missing skip."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from engine_kit import VirtualClock
from ma9_agent.daily_event_screen import locate_loot_tile_points, selected_loot, timed_centers
from ma9_agent.engine.bridge import BridgeSummary, _BoundedJob, _StatusMirror
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.car_picker.trial_vision import read_trial_top_tabs
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.common_pages import _back
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.loot_cycle_bridge import format_android_loot_result
from ma9_agent.engine.loot_pages import daily_gallery, loot_garage, loot_hub
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.models import League
from ma9_agent.mp_classic_screen import selected_league
from ma9_agent.nav_index import _locate_top_bar_anchors, identify_screen
from ma9_agent.screen_evidence import back_arrow, back_arrow_point
from ma9_agent.viewport import ViewportLayout, bind_capture

ROOT = Path(__file__).resolve().parents[2]
IMG_ROOT = ROOT / "assets" / "resource" / "image"


def _row(x: int, y: int, w: int, h: int, text: str, conf: float = 0.99) -> dict:
    return {"text": text, "confidence": conf, "box": [int(x), int(y), int(w), int(h)]}


def _make_20_9_cutout_frame(*, safe_inset_left: int = 68, with_back_at: int = 0) -> np.ndarray:
    """Create a 1600x720 (from 2800x1260 20:9 punch-hole phone) canvas with realistic top bar."""
    frame = np.full((720, 1600, 3), 24, dtype=np.uint8)
    # Bright top header bar (gallery() requires bar.mean() > 85)
    frame[:50, :] = (110, 110, 110)
    # White back-arrow block at canvas x = with_back_at + 21 .. with_back_at + 152, chevron at x ≈ with_back_at + 96
    bx = with_back_at
    frame[:60, bx + 21 : bx + 152] = (248, 248, 248)
    tip_x = bx + 21 + 72  # 93 when bx=0 -> chevron center ≈ (99, 34)
    mid_y = 34
    for d in range(13):
        frame[mid_y - d - 1 : mid_y - d + 2, tip_x + d : tip_x + d + 3] = (20, 20, 20)
        frame[mid_y + d - 1 : mid_y + d + 2, tip_x + d : tip_x + d + 3] = (20, 20, 20)
    layout = ViewportLayout(
        raw_width=2800,
        raw_height=1260,
        canvas_width=1600,
        canvas_height=720,
        active_left=0,
        active_right=1600,
        safe_inset_left=safe_inset_left,
        safe_inset_right=0,
    )
    bind_capture(frame, layout=layout)
    return frame


def _stamp_template(frame: np.ndarray, rel_path: str, cx: int, cy: int, scale: float = 1.0) -> tuple[int, int, int, int]:
    tpl = cv2.imread(str(IMG_ROOT / rel_path))
    assert tpl is not None, rel_path
    if scale != 1.0:
        tpl = cv2.resize(tpl, (round(tpl.shape[1] * scale), round(tpl.shape[0] * scale)), interpolation=cv2.INTER_LINEAR)
    th, tw = tpl.shape[:2]
    x0 = cx - tw // 2
    y0 = cy - th // 2
    frame[y0 : y0 + th, x0 : x0 + tw] = tpl
    return x0, y0, tw, th


def _obs(frame: np.ndarray, rows: list[dict]) -> Observation:
    return Observation(1, 1.0, frame, tuple(rows))


def _paint_refill_countdown(frame: np.ndarray, text: str, *, clock: bool = True) -> None:
    left, right = (1037, 1188) if len(text) > 3 else (1105, 1188)
    frame[118:148, left:right] = (95, 0, 248)
    if clock:
        cv2.circle(frame, (left + 16, 134), 9, (252, 252, 252), 2)
        cv2.line(frame, (left + 13, 122), (left + 19, 122), (252, 252, 252), 2)
        cv2.line(frame, (left + 16, 129), (left + 19, 134), (252, 252, 252), 2)
    cv2.putText(frame, text, (left + 33, 140), cv2.FONT_HERSHEY_SIMPLEX, .8, (252, 252, 252), 2)
    # Refill label and ticket/pass crest occupy the outer Trial shield probes.
    cv2.putText(frame, "REFILL", (945, 140), cv2.FONT_HERSHEY_SIMPLEX, .6, (236, 236, 236), 2)
    cv2.fillConvexPoly(frame, np.array([(1236, 112), (1277, 112), (1263, 140), (1236, 152)]), (20, 150, 210))


def _filter_l1(page: str, frame: np.ndarray, rows: list[dict]) -> list[dict]:
    rects = DEFAULT_ROI_PROVIDER.rois_for(page, frame)
    kept: list[dict] = []
    for row in rows:
        x, y, w, h = row["box"]
        # Match partial/full overlap semantics: every word must fit inside an L1 ROI without clipping its left edge
        if any(l <= x and x + w <= r and t <= y and y + h <= b for l, t, r, b in rects):
            kept.append(row)
    return kept


class UltrawideCutoutLootAndShopTests(unittest.TestCase):
    def test_loot_garage_distinguishes_refill_countdown_from_both_multiplayer_bars(self) -> None:
        catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        for text in ("3s", "09m56s"):
            with self.subTest(countdown=text):
                frame = _make_20_9_cutout_frame(safe_inset_left=78)
                _stamp_template(frame, "daily_loot/garage.png", 265, 138, scale=1.18)
                _paint_refill_countdown(frame, text)
                # The batched garage OCR does not read the timer.
                rows = [_row(219, 120, 157, 48, "车辆选择"), _row(217, 162, 243, 39, "选择参与此赛事的车辆。")]
                self.assertIsNone(selected_league(frame))
                self.assertFalse(read_trial_top_tabs(frame).present)
                seen = catalog.read(_obs(frame, rows))
                self.assertEqual(seen.page, "loot_garage", seen.note)
                self.assertIn("返回", seen.read.controls)
                self.assertEqual(tuple(frame[119, 1180]), (95, 0, 248))

    def test_loot_garage_still_rejects_visible_multiplayer_shields_with_countdown(self) -> None:
        right_shields = (998, 1061, 1125, 1188, 1252)
        left_shields = (744, 807, 871, 934)
        for extra_shields, expected_league in (((), None), (left_shields, list(League)[6])):
            with self.subTest(classic=bool(extra_shields)):
                frame = _make_20_9_cutout_frame(safe_inset_left=78)
                _stamp_template(frame, "daily_loot/garage.png", 265, 138, scale=1.18)
                _paint_refill_countdown(frame, "09m56s")
                for cx in extra_shields + right_shields:
                    points = np.array([(cx-10, 150), (cx+10, 150), (cx+8, 163), (cx, 170), (cx-8, 163)])
                    cv2.fillConvexPoly(frame, points, (35, 115, 210))
                frame[178:188, 1110:1140] = (95, 0, 248)
                self.assertEqual(read_trial_top_tabs(frame).present, not extra_shields)
                self.assertEqual(selected_league(frame), expected_league)
                rows = [_row(219, 120, 157, 48, "车辆选择"), _row(217, 162, 243, 39, "选择参与此赛事的车辆。")]
                self.assertIsNone(loot_garage(_obs(frame, rows), root=ROOT))

    def test_ambiguous_pink_bar_without_stopwatch_does_not_clear_multiplayer_guard(self) -> None:
        frame = _make_20_9_cutout_frame(safe_inset_left=78)
        _stamp_template(frame, "daily_loot/garage.png", 265, 138, scale=1.18)
        _paint_refill_countdown(frame, "09m56s", clock=False)
        rows = [_row(219, 120, 157, 48, "车辆选择"), _row(217, 162, 243, 39, "选择参与此赛事的车辆。")]
        self.assertTrue(read_trial_top_tabs(frame).present)
        self.assertIsNone(loot_garage(_obs(frame, rows), root=ROOT))

    def test_cutout_20_9_selected_daily_gallery_loot_hub_and_garage_no_double_shift(self) -> None:
        """1600x720 + safe_inset_left=68 keeps gallery title, free/hub/garage art, and `<` back intact."""
        frame = _make_20_9_cutout_frame(safe_inset_left=68, with_back_at=0)
        # Real A9 20:9 places left title starting around x=96 and templates without double safe_inset_left:
        _stamp_template(frame, "daily_events/tickets.png", 1420, 110, scale=1.0)
        _stamp_template(frame, "daily_loot/free.png", 140, 155, scale=1.18)
        # Green '进入' button stripe at bottom
        frame[645:685, 220:360] = (40, 235, 170)

        rows = [
            _row(96, 86, 224, 38, "每日车辆战利品"),
            _row(96, 272, 110, 30, "活动规则"),
            _row(260, 650, 64, 32, "进入"),
            _row(855, 22, 115, 26, "17,070+"),
            _row(1040, 22, 150, 26, "9,055,579+"),
        ]
        # Verify L1 ROI covers the full title box starting at x=96 (no clipping of leading '每')
        l1_rows = _filter_l1("daily_gallery", frame, rows)
        self.assertEqual([r["text"] for r in l1_rows if "战利品" in r["text"]], ["每日车辆战利品"])
        self.assertIsNotNone(selected_loot(frame, "每日车辆战利品 活动规则", IMG_ROOT))

        obs = _obs(frame, l1_rows)
        seen = daily_gallery(obs, root=ROOT)
        self.assertIsNotNone(seen)
        self.assertTrue(seen.facts["loot_selected"])
        self.assertIn("战利品入口", seen.controls)
        self.assertIn("返回", seen.controls)
        # Back arrow click point must land on the real `<` chevron (~99, 34), NOT double-shifted ~164
        bx, by = seen.controls["返回"].point
        self.assertTrue(88 <= bx <= 112 and 24 <= by <= 44, (bx, by))

        # Verify loot_hub (hub_zero at un-double-shifted x=175) & loot_garage (garage at x=140)
        hub_frame = _make_20_9_cutout_frame(safe_inset_left=68, with_back_at=0)
        _stamp_template(hub_frame, "daily_loot/hub_zero.png", 175, 195, scale=1.18)
        hub_rows = [
            _row(96, 110, 210, 36, "每日车辆战利品"),
            _row(1140, 195, 130, 30, "俱乐部奖励"),
            _row(1410, 645, 96, 36, "比赛"),
            _row(855, 22, 115, 26, "17,070+"),
            _row(1040, 22, 150, 26, "9,055,579+"),
        ]
        hub_l1 = _filter_l1("loot_hub", hub_frame, hub_rows)
        hub_seen = loot_hub(_obs(hub_frame, hub_l1), root=ROOT)
        self.assertIsNotNone(hub_seen)
        self.assertIn("选车", hub_seen.controls)

        gar_frame = _make_20_9_cutout_frame(safe_inset_left=68, with_back_at=0)
        _stamp_template(gar_frame, "daily_loot/garage.png", 165, 120, scale=1.18)
        gar_rows = [
            _row(110, 88, 120, 32, "车辆选择"),
            _row(855, 22, 115, 26, "17,070+"),
            _row(1040, 22, 150, 26, "9,055,579+"),
        ]
        gar_seen = loot_garage(_obs(gar_frame, gar_rows), root=ROOT)
        self.assertIsNotNone(gar_seen)
        self.assertIn("返回", gar_seen.controls)

    def test_cutout_20_9_unselected_loot_tile_scales_1_18_and_1_25_and_rejects_paid(self) -> None:
        """1600x720 + safe_inset_left=68 detects 1.18x/1.25x unselected loot card via L1 ROI and rejects paid badges."""
        daily_dir = IMG_ROOT / "daily_events"
        for scale in (1.18, 1.25):
            with self.subTest(scale=scale):
                frame = _make_20_9_cutout_frame(safe_inset_left=68, with_back_at=0)
                _stamp_template(frame, "daily_events/tickets.png", 1420, 110, scale=1.0)
                cx, cy = 620, 560
                _stamp_template(frame, "daily_events/promo_loot_card.png", cx, cy, scale=scale)
                badge_cx = cx + round(62 * scale)
                badge_cy = cy - round(70 * scale)
                _stamp_template(frame, "daily_events/promo_free_ticket.png", badge_cx, badge_cy, scale=scale)

                # Badge OCR sits lifted near y ≈ 460..478 (and even 435 on higher cards) — inside L1 gallery_card_tickets
                rows = [
                    _row(96, 86, 170, 36, "每日赛事"),
                    _row(1380, 195, 110, 30, "精选奖励"),
                    _row(badge_cx - 24, badge_cy - 12, 48, 24, "今0"),
                    _row(855, 22, 115, 26, "17,070+"),
                    _row(1040, 22, 150, 26, "9,055,579+"),
                ]
                l1_rows = _filter_l1("daily_gallery", frame, rows)
                self.assertIn("今0", [r["text"] for r in l1_rows])

                pts = locate_loot_tile_points(frame, l1_rows, daily_dir)
                self.assertEqual(len(pts), 1, (scale, pts))
                self.assertLessEqual(abs(pts[0][0] - cx), 4)
                self.assertLessEqual(abs(pts[0][1] - cy), 4)

                seen = daily_gallery(_obs(frame, l1_rows), root=ROOT)
                self.assertIsNotNone(seen)
                self.assertTrue(seen.facts["has_loot_tile"])
                self.assertIn("战利品卡片", seen.controls)

                # Safety invariant: paid / non-zero / currency badge text MUST still be rejected!
                for bad_label in ("今1", "2", "¥0", "0元"):
                    bad_rows = [
                        _row(badge_cx - 24, badge_cy - 12, 48, 24, bad_label) if r["text"] == "今0" else r
                        for r in l1_rows
                    ]
                    self.assertEqual(locate_loot_tile_points(frame, bad_rows, daily_dir), [], (scale, bad_label))

    def test_shop_packs_back_arrow_anchor_aligns_with_real_20_9_cutout_chevron(self) -> None:
        """nav_index shop.packs escape:back_arrow matches real 20:9 `<` centroid instead of 16:9 [left+38, 28]."""
        frame = _make_20_9_cutout_frame(safe_inset_left=68, with_back_at=0)
        self.assertTrue(back_arrow(frame))
        expected_pt = back_arrow_point(frame)
        self.assertIsNotNone(expected_pt)
        self.assertTrue(88 <= expected_pt[0] <= 112 and 24 <= expected_pt[1] <= 44, expected_pt)

        rows = [
            _row(175, 18, 90, 28, "商店"),
            _row(210, 110, 120, 32, "传奇包"),
            _row(500, 110, 120, 32, "卡包"),
            _row(855, 22, 115, 26, "17,070+"),
            _row(1040, 22, 150, 26, "9,055,579+"),
        ]
        anchors = _locate_top_bar_anchors(frame, rows, has_home=False, has_back=True, top_bar_dimmed=False)
        self.assertEqual(anchors["escape:back_arrow"], [expected_pt[0], expected_pt[1]])
        back_ctrl = _back(_obs(frame, rows))
        self.assertEqual(back_ctrl["返回"].point, expected_pt)

        # Also verify full identify_screen on shop.packs produces the exact aligned back anchor
        ident = identify_screen(frame, rows)
        self.assertEqual(ident.anchors.get("escape:back_arrow"), [expected_pt[0], expected_pt[1]])


@dataclass
class _FakeResult:
    ok: bool
    task_id: str
    status: str
    summary: str
    stop_reason: str | None
    elapsed_s: float
    report: dict


class SingleRunMissingSkipTests(unittest.TestCase):
    def test_wait_when_parked_false_missing_skips_in_one_round_with_zero_restarts(self) -> None:
        """Single-run daily.loot (wait_when_parked=False) exits cleanly on first 'missing' without killing the game."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clock = VirtualClock()
            ledger = StartLedger(root / "starts.jsonl", clock.wall)
            mirror = _StatusMirror(root, "车辆战利品", goal_text="目标 1 局")

            run_calls = 0
            restart_calls = 0

            class _MissingLootJob:
                name = "daily.loot"

                def run(self) -> Outcome:
                    nonlocal run_calls
                    run_calls += 1
                    return Outcome("finished", "missing", "gallery_seek", facts={"reason": "daily_loot_unavailable"})

            def restart() -> bool:
                nonlocal restart_calls
                restart_calls += 1
                return True

            bounded = _BoundedJob(_MissingLootJob(), ledger, max_rounds=1, wait_when_parked=False, mirror=mirror)
            campaign = Campaign(
                (Plan(bounded, priority=10, goal_is_daily=False),),
                ledger,
                clock,
                root / "board.json",
                restart=restart,
                stopping=lambda: False,
                preview=False,
            )
            report = campaign.run(seconds=3600.0)
            self.assertEqual(run_calls, 1)
            self.assertEqual(restart_calls, 0)
            self.assertEqual(report.status, "finished")
            self.assertEqual(bounded.terminal_result, "missing")

            # Verify Android loot formatter turns this into a clean ok=True skipped result (0 starts)
            summary = BridgeSummary(
                ok=True,
                status_code="missing",
                terminal=bounded.terminal_result,
                booked_rounds=0,
                booked_coins=0,
                starts_sent=0,
                report=report,
                facts=bounded.terminal_facts,
                engine_dir="debug/engine",
            )
            fake_session = type("S", (), {"storage": type("St", (), {"data_root": root})()})()
            res = format_android_loot_result(
                fake_session, "车辆战利品", live=True, rounds=1, started=0.0, summary=summary, result_cls=_FakeResult
            )
            self.assertTrue(res.ok)
            self.assertEqual(res.status, "skipped")
            self.assertEqual(res.report["limit_reason"], "daily_loot_unavailable")

            # Preview mode (live=False) on missing/empty/closed must return clear Chinese skip text, never 'daily.loot: goal'
            for term, expected_phrase in (
                ("missing", "未在当前列表找到 0 票战利品入口"),
                ("empty", "未找到有油可用车辆"),
                ("closed", "未开放"),
            ):
                p_summary = BridgeSummary(
                    ok=True,
                    status_code=term,
                    terminal=term,
                    booked_rounds=0,
                    booked_coins=0,
                    starts_sent=0,
                    report=report,
                    facts={"reason": "daily_loot_unavailable" if term == "missing" else term},
                    engine_dir="debug/engine",
                )
                p_res = format_android_loot_result(
                    fake_session, "车辆战利品", live=False, rounds=1, started=0.0, summary=p_summary, result_cls=_FakeResult
                )
                self.assertTrue(p_res.ok, term)
                self.assertEqual(p_res.status, "skipped", term)
                self.assertIn(expected_phrase, p_res.summary, term)
                self.assertNotIn("安全停机", p_res.summary, term)
                self.assertNotIn("daily.loot: goal", p_res.summary, term)

    def test_timed_centers_20_9_handles_lifted_widened_countdown_strips(self) -> None:
        """20:9 (1600x720) timed_centers detects lifted 1.18x/1.25x red countdown strips (y=432..514, w=108..172)."""
        frame = _make_20_9_cutout_frame(safe_inset_left=68, with_back_at=0)
        # Paint 3 red countdown strips: 1.0x (w=122 at y=482), 1.18x (w=144 at y=452), 1.25x (w=154 at y=438)
        frame[482:506, 200:322] = (50, 40, 225)
        frame[452:482, 620:764] = (50, 40, 225)
        frame[438:470, 1080:1234] = (50, 40, 225)
        centers = sorted(timed_centers(frame))
        self.assertEqual(len(centers), 3, centers)
        self.assertEqual(centers[0], 200 + 81)
        self.assertLessEqual(abs(centers[1] - (620 + round(81 * 144 / 122.0))), 2)
        self.assertLessEqual(abs(centers[2] - (1080 + round(81 * 154 / 122.0))), 2)

    def test_cutout_20_9_notification_shield_above_zero_badge_separates_cleanly(self) -> None:
        """20:9 (1600x720) separates yellow [!] notification shield above scaled [ticket]0 while blocking paid/forged."""
        daily_dir = IMG_ROOT / "daily_events"
        scale = 1.25
        cx, cy = 660, 560

        def build_frame(*, paint_notif: bool = True):
            frame = _make_20_9_cutout_frame(safe_inset_left=68, with_back_at=0)
            _stamp_template(frame, "daily_events/tickets.png", 1420, 110, scale=1.0)
            # Red countdown strip aligned to card center (1.25x: w=153, start = cx - 101)
            frame[442:472, cx - 101 : cx - 101 + 153] = (50, 40, 225)
            _stamp_template(frame, "daily_events/promo_loot_card.png", cx, cy, scale=scale)
            tpl_ft = cv2.imread(str(IMG_ROOT / "daily_events/promo_free_ticket.png"))
            tpl_ft = cv2.resize(tpl_ft, (round(tpl_ft.shape[1] * scale), round(tpl_ft.shape[0] * scale)))
            bh, bw = tpl_ft.shape[:2]
            bx, by = cx + round(24 * scale), cy - round(86 * scale)
            frame[by : by + bh, bx : bx + bw] = tpl_ft
            sx, sy = cx + round(73 * scale), cy - round(95 * scale)
            if paint_notif:
                # Real pentagon yellow-lime notification shield with dark '!' stem + dot
                pts_poly = np.array([
                    (sx - round(10 * scale), sy - round(11 * scale)),
                    (sx + round(10 * scale), sy - round(11 * scale)),
                    (sx + round(10 * scale), sy + round(5 * scale)),
                    (sx, sy + round(11 * scale)),
                    (sx - round(10 * scale), sy + round(5 * scale)),
                ], np.int32)
                cv2.fillConvexPoly(frame, pts_poly, (0, 251, 212))
                sw = max(2, round(3 * scale))
                frame[sy - round(6 * scale) : sy + round(2 * scale), sx - sw // 2 : sx - sw // 2 + sw] = 10
                frame[sy + round(4 * scale) : sy + round(7 * scale), sx - sw // 2 : sx - sw // 2 + sw] = 10
            rows = [
                _row(96, 86, 170, 36, "每日赛事"),
                _row(1380, 195, 110, 30, "精选奖励"),
                _row(sx - round(10 * scale), sy - round(11 * scale), round(20 * scale), round(22 * scale), "!"),
                _row(bx + round(10 * scale), by + round(3 * scale), round(28 * scale), round(14 * scale), "今0"),
                _row(855, 22, 115, 26, "17,070+"),
                _row(1040, 22, 150, 26, "9,055,579+"),
            ]
            return frame, rows

        frame, rows = build_frame(paint_notif=True)
        diag: dict = {}
        pts = locate_loot_tile_points(frame, rows, daily_dir, diag=diag)
        self.assertEqual(len(pts), 1, (pts, diag))
        self.assertEqual(diag.get("notification"), 1, diag)
        self.assertEqual(diag.get("cost_text"), "今0", diag)

        # Without genuine yellow [!] shield pixels, must NOT strip leading '!' -> rejected
        no_shield_frame, no_shield_rows = build_frame(paint_notif=False)
        self.assertEqual(locate_loot_tile_points(no_shield_frame, no_shield_rows, daily_dir), [])

        # Forged paid/currency labels beneath the shield MUST still be rejected!
        for bad_label in ("今1", "2", "¥0", "0元", "10"):
            bad_rows = [dict(r, text=bad_label) if r["text"] == "今0" else r for r in rows]
            self.assertEqual(locate_loot_tile_points(frame, bad_rows, daily_dir), [], bad_label)


if __name__ == "__main__":
    unittest.main()
