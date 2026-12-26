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
        # 3. Left minimap red player arrow rim (BGR: B=20, G=35, R=230 at x=188..218, y=272..294)
        frame[272:294, 188:218] = (20, 35, 230)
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


if __name__ == "__main__":
    unittest.main()
