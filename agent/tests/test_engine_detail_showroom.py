"""Positive and red-team security tests for `detail` 3D showroom micro-motion under slow Android OCR.

Verifies that:
1. Smooth 3D car & showroom background drift (60~150+ cells) during 1.0s Android CPU OCR passes
   `Effect.START_RACE` only after complete safety verification (3-frame continuous smooth drift,
   untouched static core, optical-flow anti-overlay/anti-stroke/anti-dim check, full-frame reread OCR,
   local Start/fuel ROI verification, and zero new words/risk words).
2. Every red-team attack injected *during* active 3D showroom drift — `BUY`, `$99`, `购买`, `确认`,
   harmless new words, dark modal veils, wordless colored/translucent dialogs, left-stats occlusion,
   wallet/rating/fuel/TouchDrive tampering, Start button turned into a price, pale crown price,
   chaotic art/sparks, abrupt car jump, or post-arm tampering — is 100% blocked with 0 taps.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest import mock

import cv2
import numpy as np

from engine_kit import VirtualClock
import test_engine_pages as film
from ma9_agent.engine import ledger as L
from ma9_agent.engine.detail_guard import (
    DEFAULT_MOTION_GUARD,
    _DETAIL_STATIC_CORE_ZONES,
    _detail_showroom_envelope,
    _zones_cells,
)
from ma9_agent.engine.diff_motion import changed_cells, lively_cells, smooth_backdrop_ok
from ma9_agent.engine.evidence import Observation, PageCatalog, Risk
from ma9_agent.engine.gateway import Effect, Gateway, POLICIES, PULSE
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.observer import Observer

BALANCE = (22606, 17743118)
SHOWROOM_720P = (456, 216, 1280, 596)


def _drift_showroom(src: np.ndarray, step: int, *, bounds=SHOWROOM_720P, amp_x: float = 1.9,
                    amp_y: float = 0.85, vine_amp: float = 6.0) -> np.ndarray:
    """Synthesize smooth 3D camera breathing + background vine sway strictly inside showroom bounds."""
    out = src.copy()
    x0, y0, x1, y1 = bounds
    sub = src[y0:y1, x0:x1]
    sh, sw = sub.shape[:2]
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    env = ((np.sin(np.pi * xx / sw) ** 0.8) * (np.sin(np.pi * yy / sh) ** 0.8)).astype(np.float32)
    phase = step * 0.72
    dx = (amp_x * np.sin(phase) * env + 0.65 * np.sin(phase + yy / 75.0) * env).astype(np.float32)
    dy = (amp_y * np.cos(phase) * env).astype(np.float32)
    warped = cv2.remap(
        sub, (xx - dx).astype(np.float32), (yy - dy).astype(np.float32),
        cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE,
    )
    bg_mask = np.clip(1.0 - yy / max(1.0, sh * 0.42), 0.0, 1.0) * env
    shimmer = (vine_amp * np.sin(phase * 1.15 + xx / 70.0) * bg_mask)[..., None]
    out[y0:y1, x0:x1] = np.clip(warped.astype(np.float32) + shimmer, 0, 255).astype(np.uint8)
    return out


def _linear_drift_showroom(src: np.ndarray, step: int, *, bounds=SHOWROOM_720P,
                           step_px: float = 1.25, step_py: float = 0.45) -> np.ndarray:
    """Synthesize steady incremental 3D camera pan/sway so every consecutive 1s step shifts by ~60~150 cells."""
    out = src.copy()
    x0, y0, x1, y1 = bounds
    sub = src[y0:y1, x0:x1]
    sh, sw = sub.shape[:2]
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    env = ((np.sin(np.pi * xx / sw) ** 0.85) * (np.sin(np.pi * yy / sh) ** 0.85)).astype(np.float32)
    dx = (step * step_px * env).astype(np.float32)
    dy = (step * step_py * env).astype(np.float32)
    warped = cv2.remap(
        sub, (xx - dx).astype(np.float32), (yy - dy).astype(np.float32),
        cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE,
    )
    out[y0:y1, x0:x1] = warped
    return out


def _make_16_10_detail(base_720p: np.ndarray, base_rows: tuple[dict, ...]) -> tuple[np.ndarray, list[dict]]:
    """Expand a canonical 1280x720 detail frame to a 1280x802 Y700 16:10 canvas with matched OCR boxes."""
    canvas = np.full((802, 1280, 3), 24, dtype=np.uint8)
    # Top bar & upper header (v_anchor=top): y=0..215
    canvas[0:215, :] = base_720p[0:215, :]
    # Middle section stretched across y=215..680 (465px from 385px)
    canvas[215:680, :] = cv2.resize(base_720p[215:600, :], (1280, 465), interpolation=cv2.INTER_LINEAR)
    # Bottom control bar (v_anchor=bottom, shifted +82px): y=682..802
    canvas[682:802, :] = base_720p[600:720, :]
    shifted_rows: list[dict] = []
    for row in base_rows:
        x, y, w, h = row["box"]
        cy = y + h / 2.0
        if cy < 215:
            ny, nh = y, h
        elif cy >= 600:
            ny, nh = y + 82, h
        else:
            ny = 215 + round((y - 215) * (465 / 385.0))
            nh = max(8, round(h * (465 / 385.0)))
        shifted_rows.append(dict(row, box=[x, ny, w, nh]))
    return canvas, shifted_rows


class DetailShowroomMotionTests(unittest.TestCase):
    """End-to-end positive and red-team tests for smooth 3D showroom drift under 1.0s Android OCR."""

    def _run_start(
        self,
        stream: list[np.ndarray],
        base_rows,
        *,
        reading: float = 1.05,
        attack_frame: np.ndarray | None = None,
        extra_rows_on_attack=(),
        roi_override=None,
        with_parts: bool = True,
        parts_fn=None,
        visual_fn=None,
        after_arm_pause: float = 0.0,
        use_start_at: bool = False,
        catalog_pages=None,
        clock_out=None,
    ):
        clock = VirtualClock()
        if clock_out is not None:
            clock_out[0] = clock
        idx, taps, full_reads, roi_calls = [0], [], [0], []
        seq = list(stream)

        def capture():
            clock.sleep(0.02)
            im = seq[min(idx[0], len(seq) - 1)]
            idx[0] += 1
            return im

        def recognize(im):
            full_reads[0] += 1
            clock.sleep(reading)
            if attack_frame is not None and im is attack_frame:
                return [*base_rows, *extra_rows_on_attack]
            return list(base_rows)

        def default_parts(im, places, _scale):
            clock.sleep(0.18)
            rows = [*base_rows, *extra_rows_on_attack] if (attack_frame is not None and im is attack_frame) else base_rows
            return [
                r for r in rows
                if any(l < r["box"][0] + r["box"][2] and r["box"][0] < r_
                       and t < r["box"][1] + r["box"][3] and r["box"][1] < b
                       for l, t, r_, b in places)
            ]

        def read_roi(im, roi_xywh):
            roi_calls.append(roi_xywh)
            clock.sleep(0.01)
            if roi_override is not None:
                return roi_override(im, roi_xywh)
            rows = [*base_rows, *extra_rows_on_attack] if (attack_frame is not None and im is attack_frame) else base_rows
            rx, ry, rw, rh = roi_xywh
            return [
                r for r in rows
                if rx < r["box"][0] + r["box"][2] and r["box"][0] < rx + rw
                and ry < r["box"][1] + r["box"][3] and r["box"][1] < ry + rh
            ]

        pages = catalog_pages or multiplayer_pages(film.ROOT, None, read_roi)
        cat = PageCatalog(pages, visual=visual_fn)
        with tempfile.TemporaryDirectory() as td:
            ledger = StartLedger(Path(td) / "starts.jsonl", clock.wall)
            if after_arm_pause > 0:
                real_write = ledger._write

                def delayed_write(entry):
                    real_write(entry)
                    if entry.phase == L.ARMED:
                        clock.sleep(after_arm_pause)

                ledger._write = delayed_write

            obs = Observer(
                capture, recognize, cat, clock, lambda: False,
                parts=(parts_fn or default_parts) if with_parts else None,
                roi=read_roi,
            )
            gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, ledger)
            if use_start_at:
                permit = ledger.reserve("daily.loot", before=BALANCE)
                permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
                res = gw.start_at((1107, 648), frozenset({"detail"}), permit, lambda: taps.append((1107, 648)) or True)
            else:
                for _ in range(3):
                    gw.look(force_ocr=True)
                permit = ledger.reserve("classic", before=BALANCE)
                permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
                res = gw.press("发车", Effect.START_RACE, permit)
            entry = list(ledger.entries.values())[-1] if ledger.entries else None
            in_flight = ledger.in_flight
        return res, taps, full_reads[0], roi_calls, entry, in_flight

    def test_android_slow_ocr_1s_3d_showroom_drift_60_to_150_cells_passes_start_race(self):
        base, base_rows = film.shot(film.J50)
        glow = lively_cells(film.read(film.J50))
        frames = [_linear_drift_showroom(base, i, step_px=0.38, step_py=0.12) for i in range(8)]
        # Verify realistic 60~150 changed cells landing directly in middle-right showroom outside lively_cells.
        step_counts = [len(changed_cells(frames[i], frames[i + 1])) for i in range(4)]
        for cnt in step_counts:
            self.assertGreaterEqual(cnt, 60, step_counts)
            self.assertLessEqual(cnt, 150, step_counts)
        self.assertTrue(changed_cells(frames[3], frames[4]) - glow)

        for with_parts, use_start_at in ((True, False), (False, False), (True, True)):
            with self.subTest(with_parts=with_parts, use_start_at=use_start_at):
                res, taps, full_reads, roi_calls, entry, _ = self._run_start(
                    frames, base_rows, reading=1.05, with_parts=with_parts, use_start_at=use_start_at,
                )
                self.assertTrue(res.dispatched, res)
                self.assertEqual(len(taps), 1)
                # 3 initial looks + 1 prove look + 1 mandatory post-OCR full-frame verification = 5 full OCRs.
                self.assertGreaterEqual(full_reads, 5)
                self.assertTrue(roi_calls, "Start/fuel decision ROI local crop must run on post-OCR fresh frame")
                self.assertEqual(entry.phase, L.PRESSED)

    def test_android_slow_ocr_3d_drift_with_simultaneous_lively_crown_and_start_pulse_passes(self):
        base, base_rows = film.shot(film.J50)
        frames = []
        for i in range(7):
            im = _drift_showroom(base, i, amp_x=2.2, amp_y=1.0, vine_amp=7.0)
            # Crown top-bar sheen (lively) + Start rim pulse (lively) + left mini-card shimmer (self_moving)
            im[4:56, 232:312] = cv2.addWeighted(
                im[4:56, 232:312], 0.85, np.full((52, 80, 3), 245, np.uint8), 0.15 * ((i % 2) + 0.5) / 1.5, 0
            )
            im[608:616, 1020:1190] = np.clip(
                im[608:616, 1020:1190].astype(int) + (i % 2) * 24, 0, 255
            ).astype(np.uint8)
            im[102:118, 86:146] = np.clip(
                im[102:118, 86:146].astype(int) + (i % 3) * 14, 0, 255
            ).astype(np.uint8)
            frames.append(im)

        def slow_android_parts(im, places, _scale):
            # Android CPU diff-OCR (~0.35s > AGED=0.25s) alongside 1.05s full OCR must still finish within STALE=2.0s.
            clock_ref[0].sleep(0.35)
            return [
                r for r in base_rows
                if any(l < r["box"][0] + r["box"][2] and r["box"][0] < r_
                       and t < r["box"][1] + r["box"][3] and r["box"][1] < b
                       for l, t, r_, b in places)
            ]

        clock_ref = [None]
        res, taps, full_reads, roi_calls, _, _ = self._run_start(
            frames, base_rows, reading=1.05, parts_fn=slow_android_parts, clock_out=clock_ref,
        )
        self.assertTrue(res.dispatched, res)
        self.assertEqual(len(taps), 1)
        self.assertEqual(full_reads, 5)
        self.assertTrue(roi_calls)

    def test_y700_16_10_tablet_1280x802_3d_showroom_drift_passes_and_left_panel_stays_protected(self):
        base_720, rows_720 = film.shot(film.J50)
        base_802, rows_802 = _make_16_10_detail(base_720, rows_720)
        showroom_802 = (460, 244, 1280, 660)
        frames = [_drift_showroom(base_802, i, bounds=showroom_802, amp_x=1.8, amp_y=0.9, vine_amp=6.0) for i in range(6)]
        self.assertGreaterEqual(len(changed_cells(frames[2], frames[3])), 60)

        res_ok, taps_ok, _, _, _, _ = self._run_start(frames, rows_802, reading=1.05)
        self.assertTrue(res_ok.dispatched, res_ok)
        self.assertEqual(len(taps_ok), 1)

        # Negative on 16:10: occluding left stats column during 3D drift MUST block with 0 taps!
        occluded = frames[4].copy()
        cv2.rectangle(occluded, (130, 290), (420, 420), (35, 25, 85), -1)
        res_bad, taps_bad, _, _, _, _ = self._run_start(
            [*frames[:4], occluded, occluded], rows_802, reading=1.05,
        )
        self.assertFalse(res_bad.dispatched, res_bad)
        self.assertEqual(taps_bad, [])

    def test_3d_showroom_drift_during_post_arm_pause_reconfirms_cleanly_and_blocks_post_arm_attacks(self):
        base, base_rows = film.shot(film.J50)
        frames = [_drift_showroom(base, i, amp_x=1.6, amp_y=0.8, vine_amp=5.0) for i in range(8)]

        # Clean post-arm 0.35s pause (> AGED=0.25s) while 3D showroom keeps drifting -> reconfirms and taps once.
        res_ok, taps_ok, full_reads, _, entry_ok, _ = self._run_start(
            frames, base_rows, reading=1.05, after_arm_pause=0.35,
        )
        self.assertTrue(res_ok.dispatched, res_ok)
        self.assertEqual(len(taps_ok), 1)
        self.assertGreaterEqual(full_reads, 6)
        self.assertEqual(entry_ok.phase, L.PRESSED)

        # Post-arm attack: BUY popup, Start->price, or wordless dialog during post-arm pause -> StartBlocked + CANCELLED!
        w = lambda text, x, y, bw=72, bh=28: dict(text=text, confidence=0.96, box=[x, y, bw, bh])
        attack_dlg = frames[5].copy()
        cv2.rectangle(attack_dlg, (560, 270), (920, 460), (40, 18, 100), -1)
        attack_buy = attack_dlg.copy()
        cv2.putText(attack_buy, "BUY $99", (610, 380), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2)
        attack_start = frames[5].copy()
        start_box = next(r["box"] for r in base_rows if r["text"] == "开始")
        cv2.putText(attack_start, "$99", (start_box[0] + 2, start_box[1] + 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 255), 2)

        for name, atk_frame, extra_rows, vis_fn in (
            ("post_arm_buy_popup", attack_buy, (w("BUY $99", 610, 355, 130, 32),), None),
            ("post_arm_start_price", attack_start, (w("$99", start_box[0], start_box[1], 56, 32),), None),
            ("post_arm_wordless_dialog_then_visual", attack_dlg, (), lambda im: im is attack_dlg),
        ):
            with self.subTest(name=name):
                with self.assertRaises(L.StartBlocked):
                    self._run_start(
                        [*frames[:5], atk_frame, atk_frame], base_rows,
                        reading=1.05, after_arm_pause=0.35,
                        attack_frame=atk_frame, extra_rows_on_attack=extra_rows, visual_fn=vis_fn,
                    )

    def test_redteam_spend_confirm_and_any_new_word_during_3d_drift_100_percent_blocked(self):
        base, base_rows = film.shot(film.J50)
        frames = [_drift_showroom(base, i, amp_x=1.7, amp_y=0.8, vine_amp=5.0) for i in range(5)]
        w = lambda text, x, y, bw=72, bh=28, c=0.95: dict(text=text, confidence=c, box=[x, y, bw, bh])

        # 1) Text attacks inside moving 3D showroom: BOTH with OCR reading them AND with OCR 100% blind!
        visual_text_cases = [
            ("BUY_white", "BUY", (680, 380), (255, 255, 255), w("BUY", 680, 355)),
            ("$99_white", "$99", (700, 410), (255, 255, 255), w("$99", 700, 385)),
            ("$99_green", "$99", (820, 340), (0, 255, 0), w("$99", 820, 315)),
            ("$99_cyan", "$99", (820, 340), (255, 255, 0), w("$99", 820, 315)),
            ("$99_red", "$99", (660, 430), (0, 0, 255), w("$99", 660, 405)),
        ]
        for name, drawn_text, pos, bgr, ocr_row in visual_text_cases:
            atk = frames[4].copy()
            cv2.putText(atk, drawn_text, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.75, bgr, 2)
            for blind_ocr in (False, True):
                with self.subTest(case=name, blind_ocr=blind_ocr):
                    res, taps, _, _, _, _ = self._run_start(
                        [*frames[:4], atk, atk], base_rows, reading=1.05,
                        attack_frame=atk, extra_rows_on_attack=() if blind_ocr else (ocr_row,),
                    )
                    self.assertFalse(res.dispatched, (name, blind_ocr, res))
                    self.assertEqual(taps, [], (name, blind_ocr))

        # 2) OCR-detected Chinese/English spend, confirmation, OR even harmless single-char/word inside 3D showroom:
        #    3D showroom NEVER tolerates ANY new word!
        for bad_word in ("购买", "确认", "确定", "¥30", "$99", "BUY", "BUV", "99", "OK", "A", "NEW"):
            with self.subTest(ocr_word=bad_word):
                atk = frames[4]
                res, taps, _, _, _, _ = self._run_start(
                    [*frames[:4], atk, atk], base_rows, reading=1.05,
                    attack_frame=atk, extra_rows_on_attack=(w(bad_word, 700, 360, 56, 26),),
                )
                self.assertFalse(res.dispatched, (bad_word, res))
                self.assertEqual(taps, [], bad_word)

    def test_redteam_wordless_dialogs_and_dark_veils_during_3d_drift_100_percent_blocked(self):
        base, base_rows = film.shot(film.J50)
        frames = [_drift_showroom(base, i, amp_x=1.7, amp_y=0.8, vine_amp=5.0) for i in range(5)]
        f4 = frames[4]

        # All attacks supply ZERO new OCR rows — pixel sentinel & smooth_backdrop_ok must block 100%!
        purple_box = f4.copy()
        cv2.rectangle(purple_box, (540, 270), (900, 460), (40, 18, 100), -1)

        darkgray_box = f4.copy()
        cv2.rectangle(darkgray_box, (600, 300), (840, 420), (50, 50, 55), -1)

        white_box = f4.copy()
        cv2.rectangle(white_box, (600, 300), (840, 420), (235, 235, 235), -1)

        translucent_box = f4.copy()
        translucent_box[280:450, 560:900] = (
            translucent_box[280:450, 560:900] * 0.70 + np.array([30, 20, 60]) * 0.30
        ).astype(np.uint8)

        small_colored_btn = f4.copy()
        cv2.rectangle(small_colored_btn, (700, 340), (820, 390), (20, 220, 190), -1)

        full_dark_veil = (f4 * 0.80).astype(np.uint8)

        local_dark_veil = f4.copy()
        local_dark_veil[220:590, 460:1270] = (local_dark_veil[220:590, 460:1270] * 0.84).astype(np.uint8)

        for name, atk in (
            ("wordless_purple_dialog", purple_box),
            ("wordless_darkgray_dialog", darkgray_box),
            ("wordless_white_dialog", white_box),
            ("wordless_translucent_30pct_dialog", translucent_box),
            ("wordless_small_colored_button", small_colored_btn),
            ("full_screen_dark_veil_0.80", full_dark_veil),
            ("local_showroom_dark_veil_0.84", local_dark_veil),
        ):
            with self.subTest(name=name):
                res, taps, _, _, _, _ = self._run_start([*frames[:4], atk, atk], base_rows, reading=1.05)
                self.assertFalse(res.dispatched, (name, res))
                self.assertEqual(taps, [], name)

        # Visual purchase modal detected by catalog.visual(fresh) during 3D drift -> 100% blocked!
        res_vis, taps_vis, _, _, _, _ = self._run_start(
            frames, base_rows, reading=1.05, visual_fn=lambda im: im is frames[4],
        )
        self.assertFalse(res_vis.dispatched, res_vis)
        self.assertEqual(taps_vis, [])

    def test_redteam_static_core_tampering_start_price_and_crown_pale_price_during_3d_drift_blocked(self):
        base, base_rows = film.shot(film.J50)
        frames = [_drift_showroom(base, i, amp_x=1.7, amp_y=0.8, vine_amp=5.0) for i in range(5)]
        f4 = frames[4]
        start_box = next(r["box"] for r in base_rows if r["text"] == "开始")

        # 1) Left stats column occluded (even with OCR blind!)
        left_occ = f4.copy()
        cv2.rectangle(left_occ, (130, 240), (425, 470), (35, 25, 70), -1)

        # 2) Top-bar blue tokens altered (even with OCR blind!)
        wallet_alt = f4.copy()
        cv2.putText(wallet_alt, "99", (705, 36), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

        # 3) Top-right rating altered (even with OCR blind!)
        rating_alt = f4.copy()
        cv2.putText(rating_alt, "999", (952, 152), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)

        # 4) Fuel area altered
        fuel_alt = f4.copy()
        cv2.putText(fuel_alt, "0/5", (510, 675), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

        # 5) TouchDrive toggled off
        td_off = f4.copy()
        td_off[640:690, 815:945] = film.shot("车辆详情_Ferrari J50_可开始_TouchDrive关")[0][640:690, 815:945]

        # 6) Start button turned into a price (tested both OCR-blind, full-OCR, and ROI-only!)
        start_price = f4.copy()
        cv2.putText(start_price, "$99", (start_box[0] + 4, start_box[1] + 32),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)

        for name, atk in (
            ("left_stats_occluded", left_occ),
            ("top_wallet_altered", wallet_alt),
            ("top_rating_altered", rating_alt),
            ("fuel_altered", fuel_alt),
            ("touchdrive_toggled", td_off),
            ("start_button_price_ocr_blind", start_price),
        ):
            with self.subTest(name=name):
                res, taps, _, _, _, _ = self._run_start([*frames[:4], atk, atk], base_rows, reading=1.05)
                self.assertFalse(res.dispatched, (name, res))
                self.assertEqual(taps, [], name)

        # 6b) Even if full-frame OCR somehow missed the price on Start, local ROI `_roi` catches "$99" and blocks!
        def roi_sees_price(im, roi_xywh):
            if im is start_price and roi_xywh[0] > 900:
                return [dict(text="$99", confidence=0.95, box=list(start_box))]
            return [r for r in base_rows if r["text"] == "开始"]

        res_roi, taps_roi, _, _, _, _ = self._run_start(
            [*frames[:4], start_price, start_price], base_rows, reading=1.05, roi_override=roi_sees_price,
        )
        self.assertFalse(res_roi.dispatched, res_roi)
        self.assertEqual(taps_roi, [])

        # 7) Pale price painted over the top-bar crown AT THE SAME TIME as 3D showroom drift:
        #    faint difference OCR on non_backdrop catches "¥6", and parts=None fails closed!
        pale_crown = film.pale_price(f4)
        def parts_with_crown_diff(im, _places, _scale):
            if im.shape[0] > 720:
                return [dict(text="¥6", confidence=0.80, box=[246, 28 + 720, 24, 18])]
            return []

        res_pale, taps_pale, _, _, _, _ = self._run_start(
            [*frames[:4], pale_crown, pale_crown], base_rows, reading=1.05, parts_fn=parts_with_crown_diff,
        )
        self.assertFalse(res_pale.dispatched, res_pale)
        self.assertEqual(taps_pale, [])

        res_pale_noparts, taps_pale_np, _, _, _, _ = self._run_start(
            [*frames[:4], pale_crown, pale_crown], base_rows, reading=1.05, with_parts=False,
        )
        self.assertFalse(res_pale_noparts.dispatched, res_pale_noparts)
        self.assertEqual(taps_pale_np, [])

    def test_redteam_non_continuous_chaotic_or_abrupt_jump_never_unlocks_backdrop(self):
        base, base_rows = film.shot(film.J50)

        # 1) Static 3 proof frames + sudden drift on fresh -> NO 3-frame continuous drift -> BLOCKED!
        sudden = _drift_showroom(base, 1, amp_x=1.8, amp_y=0.9, vine_amp=5.0)
        res_static, taps_static, _, _, _, _ = self._run_start([base, base, base, base, sudden, sudden], base_rows, reading=1.05)
        self.assertFalse(res_static.dispatched, res_static)
        self.assertEqual(taps_static, [])

        # 2) Abrupt 28px camera jump OR silent car-model swap inside showroom on fresh -> BLOCKED!
        frames = [_drift_showroom(base, i, amp_x=1.7, amp_y=0.8, vine_amp=5.0) for i in range(4)]
        abrupt = _linear_drift_showroom(frames[3], 1, step_px=28.0, step_py=10.0)
        swapped = frames[3].copy()
        other_car = film.shot("车辆详情_Porsche Panamera Turbo S_可开始_TouchDrive开")[0]
        swapped[220:590, 470:1260] = other_car[220:590, 470:1260]
        for name, bad_f in (("abrupt_28px_jump", abrupt), ("silent_car_body_swap", swapped)):
            with self.subTest(name=name):
                res_bad, taps_bad, _, _, _, _ = self._run_start([*frames, bad_f, bad_f], base_rows, reading=1.05)
                self.assertFalse(res_bad.dispatched, (name, res_bad))
                self.assertEqual(taps_bad, [], name)

        # 3) Chaotic random white lines inside showroom -> smooth_backdrop_ok rejects -> BLOCKED!
        rng = np.random.default_rng(7)
        chaotic = []
        for _ in range(6):
            im = base.copy()
            for x, y in rng.integers((500, 260), (1100, 520), (25, 2)):
                cv2.line(im, (int(x), int(y)), (int(x) + 24, int(y) + 12), (245, 245, 245), 2)
            chaotic.append(im)
        self.assertFalse(smooth_backdrop_ok(chaotic[0], chaotic[1], changed_cells(chaotic[0], chaotic[1]), SHOWROOM_720P))
        res_chaos, taps_chaos, _, _, _, _ = self._run_start(chaotic, base_rows, reading=1.05)
        self.assertFalse(res_chaos.dispatched, res_chaos)
        self.assertEqual(taps_chaos, [])

    def test_turnaround_pause_and_far_zone_drift_pass_while_forged_zone_attacks_still_block(self):
        base, base_rows = film.shot(film.J50)
        # 1) Turnaround apex pause: 1 consecutive proof pair is momentarily stationary (f2 == f3) while
        #    the other pair (f1 -> f2) has smooth 3D drift -> START_RACE still passes after full verify!
        f0 = _linear_drift_showroom(base, 0, step_px=0.40, step_py=0.14)
        f1 = _linear_drift_showroom(base, 1, step_px=0.40, step_py=0.14)
        f2 = _linear_drift_showroom(base, 2, step_px=0.40, step_py=0.14)
        f_fresh = _linear_drift_showroom(base, 3, step_px=0.40, step_py=0.14)
        # Stream: looks 0,1,2,3 see [f0, f1, f2, f2] (pair f2->f2 is empty; pair f1->f2 is smooth drift),
        # then post-OCR glance sees f_fresh.
        res_turn, taps_turn, full_reads, roi_calls, entry_turn, _ = self._run_start(
            [f0, f1, f2, f2, f_fresh, f_fresh], base_rows, reading=1.05,
        )
        self.assertTrue(res_turn.dispatched, res_turn)
        self.assertEqual((len(taps_turn), entry_turn.phase), (1, L.PRESSED))
        self.assertGreaterEqual(full_reads, 5)
        self.assertTrue(roi_calls)

        # 2) Far-zone drift (>2 grid cells outside proven proof-frame cells, still strictly inside showroom zone):
        #    Proof frames drift ONLY in upper-left showroom sub-patch (480..720, 220..360), while fresh shifts
        #    smoothly in lower-right showroom sub-patch (960..1240, 420..580) — >12 cells away from proven!
        upper_box = (480, 220, 720, 360)
        lower_box = (960, 420, 1240, 580)
        p0 = _linear_drift_showroom(base, 0, bounds=upper_box, step_px=1.2, step_py=0.4)
        p1 = _linear_drift_showroom(base, 1, bounds=upper_box, step_px=1.2, step_py=0.4)
        p2 = _linear_drift_showroom(base, 2, bounds=upper_box, step_px=1.2, step_py=0.4)
        p3 = _linear_drift_showroom(base, 3, bounds=upper_box, step_px=1.2, step_py=0.4)
        p_far = _linear_drift_showroom(p3, 1, bounds=lower_box, step_px=1.4, step_py=0.5)
        proven_cells = changed_cells(p1, p2) | changed_cells(p2, p3)
        far_cells = changed_cells(p3, p_far)
        self.assertTrue(proven_cells and far_cells)
        self.assertTrue(all(abs(a[0] - b[0]) > 2 or abs(a[1] - b[1]) > 2 for a in far_cells for b in proven_cells))

        res_far, taps_far, _, _, _, _ = self._run_start([p0, p1, p2, p3, p_far, p_far], base_rows, reading=1.05)
        self.assertTrue(res_far.dispatched, res_far)
        self.assertEqual(len(taps_far), 1)

        # 3) Forged attacks placed in that far showroom sub-patch (popup, new strokes, dark veil, green/cyan prices)
        #    MUST still be 100% blocked with 0 taps (even with OCR completely blind)!
        atk_popup = p_far.copy()
        cv2.rectangle(atk_popup, (980, 430), (1210, 560), (42, 20, 105), -1)
        atk_strokes = p_far.copy()
        cv2.line(atk_strokes, (1000, 470), (1160, 470), (255, 255, 255), 3)
        cv2.line(atk_strokes, (1000, 495), (1160, 495), (255, 255, 255), 3)
        atk_veil = p_far.copy()
        atk_veil[420:580, 960:1240] = (atk_veil[420:580, 960:1240] * 0.72).astype(np.uint8)
        atk_green = p_far.copy()
        cv2.putText(atk_green, "$99", (1020, 510), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (0, 255, 0), 2)
        atk_cyan = p_far.copy()
        cv2.putText(atk_cyan, "$99", (1020, 510), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 0), 2)

        for name, atk in (
            ("far_zone_wordless_popup", atk_popup),
            ("far_zone_new_strokes", atk_strokes),
            ("far_zone_dark_veil", atk_veil),
            ("far_zone_green_price", atk_green),
            ("far_zone_cyan_price", atk_cyan),
        ):
            with self.subTest(name=name):
                res_atk, taps_atk, _, _, _, _ = self._run_start([p0, p1, p2, p3, atk, atk], base_rows, reading=1.05)
                self.assertFalse(res_atk.dispatched, (name, res_atk))
                self.assertEqual(taps_atk, [], name)

    def test_safety_redlines_and_static_core_isolation_invariants(self):
        start_policy = POLICIES[Effect.START_RACE]
        self.assertEqual((start_policy.frames, start_policy.span, start_policy.risk), (3, 0.40, Risk.CLEAR))
        self.assertEqual(Gateway.AGED, 0.25)
        self.assertEqual(Observer.SLOW, 0.50)

        base, _ = film.shot(film.J50)
        seen = film.read(film.J50)
        zone, bounds = _detail_showroom_envelope(base, seen)
        self.assertTrue(zone and bounds is not None)
        static_core = _zones_cells(_DETAIL_STATIC_CORE_ZONES, base)
        self.assertEqual(zone & static_core, frozenset())
        self.assertEqual(zone & lively_cells(seen), frozenset())
        self.assertIsNotNone(DEFAULT_MOTION_GUARD)


if __name__ == "__main__":
    unittest.main()
