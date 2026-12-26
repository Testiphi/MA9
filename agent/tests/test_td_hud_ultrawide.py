"""Regression tests for 20:9 ultrawide in-race TD HUD detection & pure-accessibility actuator."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from ma9_agent.race_controller import TDControlCommand
from ma9_agent.td_hud_reader import (
    TDProgressReader,
    is_race_hud_alive,
    read_minimap_curve,
    read_nitro_bar,
    resolve_progress_template_path,
)
from ma9_agent.td_race_adapter import MaaTDTouchActuator, project_td_coords
from ma9_agent.viewport import ViewportLayout

ROOT = Path(__file__).resolve().parents[2]


class _FakeJob:
    def __init__(self, succeeded: bool = True):
        self.succeeded = succeeded

    def wait(self):
        return self


class _SingleTouchController:
    supports_multitouch = False

    def __init__(self, *, fail_click: bool = False, fail_down: bool = False):
        self.events: list[tuple] = []
        self.fail_click = fail_click
        self.fail_down = fail_down

    def post_click(self, x: int, y: int, contact: int = 0):
        self.events.append(("click", x, y, contact))
        return _FakeJob(not self.fail_click)

    def post_swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int, contact: int = 0):
        self.events.append(("swipe", x1, y1, x2, y2, duration, contact))
        return _FakeJob(True)

    def post_touch_down(self, x: int, y: int, contact: int = 0):
        self.events.append(("down", x, y, contact))
        return _FakeJob(not self.fail_down)

    def post_touch_move(self, x: int, y: int, contact: int = 0):
        self.events.append(("move", x, y, contact))
        return _FakeJob(True)

    def post_touch_up(self, contact: int = 0):
        self.events.append(("up", contact))
        return _FakeJob(True)


class UltrawideTdHudAndPureA11yTests(unittest.TestCase):
    def test_20_9_hud_liveness_nitro_progress_and_minimap(self):
        frame = np.full((720, 1600, 3), 25, dtype=np.uint8)
        # 1. Pause '||' bars (BGR white bars at x=95..106 and 116..127, gap 107..115, y=42..75)
        frame[42:75, 95:107] = (252, 252, 252)
        frame[42:75, 116:128] = (252, 252, 252)
        # 2. Top-right pink speed/time badge (BGR: B=85, G=25, R=238 at x=1310..1533, y=113..155)
        frame[113:155, 1310:1533] = (85, 25, 238)
        # 3. Left minimap red-rimmed yellow player arrow (matches real A9 HUD: red rim + yellow center)
        frame[270:291, 182:224] = (20, 35, 230)
        frame[273:296, 187:219] = (10, 195, 245)
        # 4. Top-center nitro bar (72% yellow BGR (30, 210, 240) at x=558..906, gray at 906..1042, y=40..62)
        frame[40:62, 558:906] = (30, 210, 240)
        frame[40:62, 906:1042] = (165, 162, 160)

        # 5. Progress counter '6%' scaled 1.20x from canonical templates at [65:103, 230:333]
        tpl_path = resolve_progress_template_path(ROOT)
        with np.load(tpl_path) as data:
            digits = data["digits"].astype(np.float32)
            pct = data["pct"].astype(np.float32)
            y_lo, y_hi = int(data["y_slice"][0]), int(data["y_slice"][1])
            w_dig, w_pct = int(data["w_dig"]), int(data["w_pct"])
        base = np.full((32, 86, 3), 25, dtype=np.uint8)
        def _u8(arr: np.ndarray) -> np.ndarray:
            lo, hi = float(arr.min()), float(arr.max())
            return np.clip(25.0 + 225.0 * (arr - lo) / max(hi - lo, 1e-6), 0, 255).astype(np.uint8)
        d6 = _u8(digits[6])
        p_glyph = _u8(pct)
        for ch in range(3):
            base[y_lo:y_hi, 48 : 48 + w_dig, ch] = d6
            base[y_lo:y_hi, 64 : 64 + w_pct, ch] = p_glyph
        frame[65:103, 230:333] = cv2.resize(base, (103, 38), interpolation=cv2.INTER_CUBIC)

        live = is_race_hud_alive(frame, bgr=True)
        self.assertTrue(live.alive)
        self.assertTrue(live.pause_hit)
        self.assertEqual(live.pink_hits, 4)
        self.assertGreaterEqual(live.minimap_rim_hits, 4)
        self.assertTrue(live.entry_signal)

        nitro = read_nitro_bar(frame, bgr=True)
        self.assertEqual(nitro.nitro_stage, "yellow")
        self.assertGreater(nitro.nitro_fill, 0.65)
        self.assertLess(nitro.nitro_fill, 0.80)

        prog = TDProgressReader(tpl_path).read_raw(frame, bgr=True)
        self.assertEqual(prog.raw_progress, 6)
        self.assertGreaterEqual(prog.confidence, 0.80)

        mm = read_minimap_curve(frame, bgr=True)
        self.assertTrue(mm.valid)

    def test_project_td_coords_20_9_insets_brake_and_nitro_buttons(self):
        layout = ViewportLayout(1600, 720, 1600, 720, 0, 1600)
        coords = project_td_coords(layout)
        self.assertEqual(coords["brake_drift"], (250, 550))
        self.assertEqual(coords["nitro"], (1350, 550))
        self.assertEqual(coords["swipe_left_from"], (920, 360))
        self.assertEqual(coords["swipe_right_to"], (980, 360))

    def test_pure_a11y_actuator_uses_post_swipe_single_click_tap_cut_and_tolerates_transient_error(self):
        ctrl = _SingleTouchController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        act = MaaTDTouchActuator(ctrl, context=ctx, sleep=lambda _: None)

        # Route swipe uses post_swipe directly (never touch_down/move loop)
        act.apply(TDControlCommand(route_cmd="swipe_left"))
        self.assertTrue(act.last_swipe_ok)
        self.assertEqual(ctrl.events[-1][0], "swipe")
        self.assertFalse(any(ev[0] == "move" for ev in ctrl.events))

        # tap_cut uses single click (never 35ms touch_down/up)
        ctrl.events.clear()
        act.apply(TDControlCommand(drift_cmd="tap_cut"))
        self.assertEqual([ev[0] for ev in ctrl.events], ["click"])
        self.assertEqual(act.touch_counts["tap_cut"], 1)

        # Transient gesture failure in pure-a11y mode is recorded, clears drift_held, and does NOT crash race
        ctrl_bad = _SingleTouchController(fail_down=True)
        ctx_bad = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl_bad, stopping=False))
        act_bad = MaaTDTouchActuator(ctrl_bad, context=ctx_bad, sleep=lambda _: None)
        act_bad.apply(TDControlCommand(drift_cmd="hold"))
        self.assertFalse(act_bad.drift_held)
        self.assertEqual(len(act_bad._a11y_exceptions), 1)
        # Subsequent nitro tap still succeeds cleanly
        act_bad.apply(TDControlCommand(nitro_cmd="tap_1"))
        self.assertEqual(act_bad.touch_counts["nitro_tap"], 1)

    def test_wide_window_hud_across_19_9_and_21_9_cutout_insets(self):
        """Pause twin bars, pink badge, and progress% succeed across shifted 19:9..21:9 cutout insets."""
        tpl_path = resolve_progress_template_path(ROOT)
        with np.load(tpl_path) as data:
            digits = data["digits"].astype(np.float32)
            pct = data["pct"].astype(np.float32)
            y_lo, y_hi = int(data["y_slice"][0]), int(data["y_slice"][1])
            w_dig, w_pct = int(data["w_dig"]), int(data["w_pct"])

        def _u8(arr: np.ndarray) -> np.ndarray:
            lo, hi = float(arr.min()), float(arr.max())
            return np.clip(25.0 + 225.0 * (arr - lo) / max(hi - lo, 1e-6), 0, 255).astype(np.uint8)

        base = np.full((32, 86, 3), 25, dtype=np.uint8)
        for ch in range(3):
            base[y_lo:y_hi, 48 : 48 + w_dig, ch] = _u8(digits[8])
            base[y_lo:y_hi, 64 : 64 + w_pct, ch] = _u8(pct)
        scaled_p = cv2.resize(base, (103, 38), interpolation=cv2.INTER_CUBIC)
        reader = TDProgressReader(tpl_path)

        # Test both 0px inset (x=200) and 55px cutout inset (x=265) on 1520x720 (19:9) & 1680x720 (21:9)
        for fw, pause_x, pink_x, prog_x in ((1520, 48, 1210, 200), (1680, 130, 1380, 265)):
            f = np.full((720, fw, 3), 25, dtype=np.uint8)
            f[40:74, pause_x : pause_x + 11] = (250, 250, 250)
            f[40:74, pause_x + 20 : pause_x + 31] = (250, 250, 250)
            f[105:145, pink_x : pink_x + 210] = (85, 25, 238)
            f[65:103, prog_x : prog_x + 103] = scaled_p
            live = is_race_hud_alive(f, bgr=True)
            self.assertTrue(live.pause_hit, (fw, live))
            self.assertEqual(live.pink_hits, 4, (fw, live))
            self.assertTrue(live.entry_signal)
            prog = reader.read_raw(f, bgr=True)
            self.assertEqual(prog.raw_progress, 8, (fw, prog))

    def test_20_9_receipt_token_titles_and_classic_9_league_shields(self):
        """Verify 20:9 scaled +25 blue-token receipt clears risk and 9-shield Classic vs 5-shield Trial."""
        from ma9_agent.engine.common_pages import _token_titles, receipt
        from ma9_agent.engine.evidence import Observation, Risk, assess_risk
        from ma9_agent.models import League
        from ma9_agent.mp_classic_screen import mp_car_list_league

        # 1. 20:9 receipt blue-token card (dy=284 > 260, dx=-94) explains '蓝币' cleanly
        f_rec = np.full((720, 1600, 3), 20, dtype=np.uint8)
        rows = (
            dict(text="恭喜!", confidence=0.95, box=[732, 30, 111, 55]),
            dict(text="你获得了这些奖励", confidence=0.99, box=[695, 85, 212, 34]),
            dict(text="蓝币", confidence=0.97, box=[856, 202, 80, 32]),
            dict(text="25", confidence=0.99, box=[779, 484, 46, 36]),
            dict(text="继续", confidence=0.99, box=[1405, 623, 75, 43]),
        )
        obs = Observation(1, 0.0, f_rec, rows)
        self.assertEqual(len(_token_titles(obs)), 1)
        page = receipt(obs)
        self.assertIsNotNone(page)
        self.assertEqual(assess_risk(rows, f_rec, explained=page.explained).level, Risk.CLEAR)

        # 2. 20:9 9-tab Classic garage vs 5-tab Trial garage mutual exclusion & header/sweep guards
        f_classic = np.full((720, 1600, 3), 30, dtype=np.uint8)
        for cx in (704, 770, 836, 902, 968, 1035, 1101, 1167, 1233):
            f_classic[138:168, cx - 10 : cx + 10] = (90, 110, 210)
        f_classic[181:186, 1147:1187] = (90, 20, 240)  # index 7 = League.MASTER
        self.assertEqual(mp_car_list_league(f_classic), League.MASTER)
        # Pink emblem pixels at legacy 16:9 y=132 must NOT hijack 20:9 league detection
        f_pink132 = f_classic.copy()
        f_pink132[130:136, 715:725] = (90, 20, 240)
        self.assertEqual(mp_car_list_league(f_pink132), League.MASTER)
        # Bright y=124..176 header strip (even with dark y=85..123) must return None
        f_bright_hdr = f_classic.copy()
        f_bright_hdr[124:176, 670:1265] = (200, 200, 200)
        self.assertIsNone(mp_car_list_league(f_bright_hdr))
        # Pink sweep extending below underline into y=192..206 must return None
        f_sweep = f_classic.copy()
        f_sweep[192:206, 1149:1186] = (90, 20, 240)
        self.assertIsNone(mp_car_list_league(f_sweep))
        # Remove left 4 shields -> becomes 5-tab Trial garage -> mp_car_list_league MUST return None
        f_trial = f_classic.copy()
        f_trial[124:176, 680:930] = 30
        self.assertIsNone(mp_car_list_league(f_trial))

        # 3. 20:9 daily.loot start_zero normalization handles icon glyph + 'o' inside template zero_box
        from ma9_agent.engine.mp_pages import _normalize_zero_start_rows
        uw_layout = ViewportLayout(1600, 720, 1600, 720, 0, 1600)
        z_box = (1368, 605, 73, 60)
        norm = _normalize_zero_start_rows(uw_layout, (
            dict(text="开始😂", confidence=0.74, box=[1292, 602, 142, 63]),
            dict(text="o", confidence=0.57, box=[1412, 621, 21, 24]),
        ), z_box)
        self.assertIsNotNone(norm)
        self.assertEqual([r["text"] for r in norm], ["开始"])
        # Paid ticket digit ('2') must still be rejected even inside zero_box
        self.assertIsNone(_normalize_zero_start_rows(uw_layout, (
            dict(text="开始", confidence=0.99, box=[1300, 612, 72, 42]),
            dict(text="2", confidence=0.95, box=[1412, 621, 21, 24]),
        ), z_box))

        # 4. 20:9 TD ON/OFF fallback without OCR '开'/'关' must NOT sample 1.25x Start button at x=1215..1525
        from ma9_agent.mp_classic_screen import read_mp_detail_status
        f_td = np.full((720, 1600, 3), 25, dtype=np.uint8)
        f_td[636:684, 1021:1100] = (35, 245, 195)  # 20:9 TD ON lit lime
        f_td[608:688, 1215:1525] = (35, 245, 195)  # 20:9 1.25x Start button lit lime (overlaps 16:9 off_roi=1212..1280!)
        st_on = read_mp_detail_status(f_td, ())
        self.assertIs(st_on.touchdrive_on, True)
        f_td_off = np.full((720, 1600, 3), 25, dtype=np.uint8)
        f_td_off[636:684, 1106:1185] = (35, 245, 195)  # 20:9 TD OFF lit lime
        f_td_off[608:688, 1215:1525] = (35, 245, 195)
        st_off = read_mp_detail_status(f_td_off, ())
        self.assertIs(st_off.touchdrive_on, False)

        # 5. solo_result remains recognizable even when the floating pill occludes '比赛结果'
        from ma9_agent.engine.common_pages import solo_result
        f_solo = np.full((720, 1600, 3), 25, dtype=np.uint8)
        solo_rows = (
            dict(text="你的用时 00:27:833", confidence=0.98, box=[290, 140, 310, 36]),
            dict(text="车名", confidence=0.99, box=[680, 200, 60, 24]),
            dict(text="隐藏", confidence=0.99, box=[260, 610, 80, 38]),
            dict(text="继续", confidence=0.99, box=[1275, 615, 78, 42]),
        )
        sr = solo_result(Observation(1, 0.0, f_solo, solo_rows))
        self.assertIsNotNone(sr)
        self.assertIn("继续", sr.controls)


if __name__ == "__main__":
    unittest.main()
