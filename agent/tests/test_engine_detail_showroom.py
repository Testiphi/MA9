"""Positive and red-team security tests for `detail` 3D showroom motion under MAA semantic direct-tap.

Verifies that:
1. Heavy 3D car & showroom camera drift during 1.05s Android CPU OCR across 16:9 (1280x720) and
   16:10 Y700 (1280x802) passes `Effect.START_RACE` cleanly in 1 semantic read (zero pixel-diff deadlocks);
2. Every semantic/visual/decision-ROI red-team attack injected *during* active 3D showroom drift —
   `BUY`, `$99`, `购买`, `确认`, `确定`, `¥30`, `蓝币`, `补充油量`, Start button price, fuel=0/5,
   TouchDrive off, car swap, visual purchase modal, or post-arm tampering — is 100% blocked with 0 taps.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from engine_kit import VirtualClock
import test_engine_pages as film
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import Car, PageCatalog, Risk
from ma9_agent.engine.gateway import Effect, Gateway, POLICIES, PULSE
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER

BALANCE = (22606, 17743118)
SHOWROOM_720P = (456, 216, 1280, 596)


def _drift_showroom(src: np.ndarray, step: int, *, bounds=SHOWROOM_720P, amp_x: float = 2.0,
                    amp_y: float = 0.9, vine_amp: float = 7.0) -> np.ndarray:
    """Synthesize smooth 3D camera breathing + background vine sway inside showroom bounds."""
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


def _make_16_10_detail(base_720p: np.ndarray, base_rows: tuple[dict, ...]) -> tuple[np.ndarray, list[dict]]:
    """Expand a canonical 1280x720 detail frame to a 1280x802 Y700 16:10 canvas with matched OCR boxes."""
    canvas = np.full((802, 1280, 3), 24, dtype=np.uint8)
    canvas[0:215, :] = base_720p[0:215, :]
    canvas[215:680, :] = cv2.resize(base_720p[215:600, :], (1280, 465), interpolation=cv2.INTER_LINEAR)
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
    """End-to-end positive and red-team tests for 3D showroom motion under MAA semantic direct-tap."""

    def _run_start(
        self,
        stream: list[np.ndarray],
        base_rows,
        *,
        reading: float = 1.05,
        attack_frame: np.ndarray | None = None,
        attack_rows=None,
        extra_rows_on_attack=(),
        visual_fn=None,
        after_arm_pause: float = 0.0,
        use_start_at: bool = False,
        expected_car: Car | None = None,
    ):
        clock = VirtualClock()
        idx, taps, reads = [0], [], [0]
        seq = list(stream)

        def capture():
            clock.sleep(0.02)
            im = seq[min(idx[0], len(seq) - 1)]
            idx[0] += 1
            return im

        def rows_for(im):
            if attack_frame is not None and im is attack_frame:
                base = attack_rows if attack_rows is not None else base_rows
                return [*base, *extra_rows_on_attack]
            return list(base_rows)

        def recognize(im):
            reads[0] += 1
            clock.sleep(reading)
            return rows_for(im)

        def batch_roi(im, rects):
            reads[0] += 1
            clock.sleep(0.22)
            return [
                dict(r) for r in rows_for(im)
                if any(l <= r["box"][0] + r["box"][2] / 2 <= r_ and t <= r["box"][1] + r["box"][3] / 2 <= b
                       for l, t, r_, b in rects)
            ]

        cat = PageCatalog(multiplayer_pages(film.ROOT), visual=visual_fn)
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
                batch_roi=batch_roi, roi_provider=DEFAULT_ROI_PROVIDER,
            )
            gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, ledger)

            def doubt(seen):
                if not seen.facts.get("touchdrive"):
                    return "touchdrive_off"
                if not seen.facts.get("playable"):
                    return PULSE if seen.facts.get("pulse") else "not_usable"
                if expected_car is not None:
                    return Car.of(seen.facts).doubt(expected_car)
                return None

            if use_start_at:
                permit = ledger.reserve("daily.loot", before=BALANCE)
                permit.doubt = doubt
                res = gw.start_at((1107, 648), frozenset({"detail"}), permit, lambda: taps.append((1107, 648)) or True)
            else:
                gw.look()
                permit = ledger.reserve("classic", before=BALANCE)
                permit.doubt = doubt
                res = gw.press("发车", Effect.START_RACE, permit)
            entry = list(ledger.entries.values())[-1] if ledger.entries else None
            in_flight = ledger.in_flight
        return res, taps, reads[0], entry, in_flight

    def test_android_slow_ocr_1s_3d_showroom_drift_passes_start_race(self):
        base, base_rows = film.shot(film.J50)
        frames = [_drift_showroom(base, i, amp_x=2.4, amp_y=1.1, vine_amp=9.0) for i in range(5)]
        for use_start_at in (False, True):
            with self.subTest(use_start_at=use_start_at):
                res, taps, reads, entry, _ = self._run_start(
                    frames, base_rows, reading=1.05, use_start_at=use_start_at,
                )
                self.assertTrue(res.dispatched, res)
                self.assertEqual((len(taps), entry.phase), (1, L.PRESSED))
                self.assertLessEqual(reads, 2)  # Zero pixel-diff stalls!

    def test_android_slow_ocr_3d_drift_with_crown_sheen_and_start_pulse_passes(self):
        base, base_rows = film.shot(film.J50)
        frames = []
        for i in range(4):
            im = _drift_showroom(base, i, amp_x=2.2, amp_y=1.0, vine_amp=7.0)
            im[4:56, 232:312] = cv2.addWeighted(
                im[4:56, 232:312], 0.85, np.full((52, 80, 3), 245, np.uint8), 0.15, 0
            )
            im[608:616, 1020:1190] = np.clip(
                im[608:616, 1020:1190].astype(int) + (i % 2) * 24, 0, 255
            ).astype(np.uint8)
            frames.append(im)
        res, taps, reads, _, _ = self._run_start(frames, base_rows, reading=1.05)
        self.assertTrue(res.dispatched, res)
        self.assertEqual((len(taps), reads), (1, 1))

    def test_y700_16_10_tablet_1280x802_3d_showroom_drift_passes_and_decision_tampering_blocks(self):
        base_720, rows_720 = film.shot(film.J50)
        base_802, rows_802 = _make_16_10_detail(base_720, rows_720)
        showroom_802 = (460, 244, 1280, 660)
        frames = [_drift_showroom(base_802, i, bounds=showroom_802, amp_x=1.8, amp_y=0.9, vine_amp=6.0) for i in range(4)]

        res_ok, taps_ok, _, _, _ = self._run_start(frames, rows_802, reading=1.05)
        self.assertTrue(res_ok.dispatched, res_ok)
        self.assertEqual(len(taps_ok), 1)

        # The missing optional decimal on the tablet leaves the verified free button usable.
        no_stats = [r for r in rows_802 if r["text"] not in ("最大速度", "350.5")]
        res_bad, taps_bad, _, _, _ = self._run_start(
            [frames[0], frames[1]], rows_802, reading=1.05, attack_frame=frames[0], attack_rows=no_stats,
        )
        self.assertTrue(res_bad.dispatched, res_bad)
        self.assertEqual(len(taps_bad), 1)

    def test_3d_showroom_drift_during_post_arm_pause_reconfirms_cleanly_and_blocks_post_arm_attacks(self):
        base, base_rows = film.shot(film.J50)
        frames = [_drift_showroom(base, i, amp_x=1.6, amp_y=0.8, vine_amp=5.0) for i in range(5)]

        res_ok, taps_ok, reads, entry_ok, _ = self._run_start(
            frames, base_rows, reading=1.05, after_arm_pause=0.35,
        )
        self.assertTrue(res_ok.dispatched, res_ok)
        self.assertEqual((len(taps_ok), entry_ok.phase), (1, L.PRESSED))
        self.assertGreaterEqual(reads, 2)

        w = lambda text, x, y, bw=72, bh=28: dict(text=text, confidence=0.96, box=[x, y, bw, bh])
        attack_dlg = frames[1].copy()
        cv2.rectangle(attack_dlg, (560, 270), (920, 460), (40, 18, 100), -1)
        start_box = next(r["box"] for r in base_rows if r["text"] == "开始")
        for name, extra_rows, vis_fn in (
            ("post_arm_buy_popup", (w("BUY $99", 580, 340, 130, 32),), None),
            ("post_arm_start_price", (w("$99", start_box[0], start_box[1], 56, 32),), None),
            ("post_arm_visual_modal", (), lambda im: im is attack_dlg),
        ):
            with self.subTest(name=name):
                with self.assertRaises(L.StartBlocked):
                    self._run_start(
                        [frames[0], attack_dlg, attack_dlg], base_rows,
                        reading=1.05, after_arm_pause=0.35,
                        attack_frame=attack_dlg, extra_rows_on_attack=extra_rows, visual_fn=vis_fn,
                    )

    def test_redteam_spend_confirm_and_decision_tampering_during_3d_drift_100_percent_blocked(self):
        base, base_rows = film.shot(film.J50)
        frames = [_drift_showroom(base, i, amp_x=1.7, amp_y=0.8, vine_amp=5.0) for i in range(3)]
        w = lambda text, x, y, bw=72, bh=28, c=0.95: dict(text=text, confidence=c, box=[x, y, bw, bh])

        # 1) Spend/confirm/price words in center modal or anywhere on detail -> 100% blocked!
        for bad_word in ("购买", "确认", "确定", "¥30", "$99", "BUY", "蓝币", "补充油量"):
            with self.subTest(ocr_word=bad_word):
                res, taps, _, _, _ = self._run_start(
                    frames, base_rows, reading=1.05,
                    attack_frame=frames[0], extra_rows_on_attack=(w(bad_word, 580, 340, 68, 26),),
                )
                self.assertFalse(res.dispatched, (bad_word, res))
                self.assertEqual(taps, [], bad_word)

        # 2) Decision-ROI tampering: fuel=0/5, TouchDrive=off, Start->$99, car swap, visual modal -> 100% blocked!
        fuel_empty = [dict(r, text="0/5") if r["text"] == "5/5" else r for r in base_rows]
        td_off_frame, td_off_rows = film.shot("车辆详情_Ferrari J50_可开始_TouchDrive关")
        other_frame, other_rows = film.shot("车辆详情_Porsche Panamera Turbo S_可开始_TouchDrive开")
        start_price = [dict(r, text="$99") if r["text"] == "开始" else r for r in base_rows]
        j50_car = Car.of(film.read(film.J50).facts)

        for name, atk_f, atk_r, vis_fn, exp_car in (
            ("fuel_empty", frames[0], fuel_empty, None, None),
            ("touchdrive_off", td_off_frame, td_off_rows, None, None),
            ("start_button_price", frames[0], start_price, None, None),
            ("car_swapped", other_frame, other_rows, None, j50_car),
            ("visual_purchase_modal", frames[0], base_rows, lambda im: im is frames[0], None),
        ):
            with self.subTest(case=name):
                res, taps, _, _, _ = self._run_start(
                    [atk_f, atk_f], base_rows, reading=1.05,
                    attack_frame=atk_f, attack_rows=atk_r, visual_fn=vis_fn, expected_car=exp_car,
                )
                self.assertFalse(res.dispatched, (name, res))
                self.assertEqual(taps, [], name)

    def test_maa_semantic_policy_and_zero_pixel_diff_invariants(self):
        start_policy = POLICIES[Effect.START_RACE]
        self.assertEqual((start_policy.frames, start_policy.span, start_policy.risk), (1, 0.0, Risk.CLEAR))
        self.assertFalse(hasattr(Gateway, "_detail_motion"))
        self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("detail", np.zeros((720, 1280, 3), np.uint8)), 0.255)


if __name__ == "__main__":
    unittest.main()
