"""Offline unit tests for P0-3/P0-4 in-race robustness: HUD liveness, minimap curve, aerial nitro, smart-drive."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.race_controller import ScreenState, StrategyV2Controller, TDHudSnapshot
from ma9_agent.td_hud_reader import (
    HudLivenessReading,
    NitroBarReading,
    ProgressReadResult,
    TDHudFrameReading,
    _MM_PAIRS10_720P,
    _MM_PLAYER_X_720P,
    _MM_PLAYER_Y_720P,
    _MM_RIM6_720P,
    _MM_SAMPLE_YS_720P,
    is_race_hud_alive,
    read_minimap_curve,
)
from ma9_agent.td_race_adapter import run_td_strategy_race


def _blank_bgr(h: int = 720, w: int = 1280) -> np.ndarray:
    return np.zeros((h, w, 3), dtype=np.uint8)


def _paint_minimap_red_rim(bgr: np.ndarray) -> None:
    for dx, dy in _MM_RIM6_720P:
        px, py = _MM_PLAYER_X_720P + dx, _MM_PLAYER_Y_720P + dy
        bgr[py, px] = (20, 30, 220)  # BGR -> RGB(220,30,20)


class HudLivenessAndMinimapTest(unittest.TestCase):
    def test_is_race_hud_alive_three_independent_cues(self) -> None:
        self.assertFalse(is_race_hud_alive(_blank_bgr()).alive)

        # Cue 1: pause two white bars with dark center gap
        img_pause = _blank_bgr()
        img_pause[53, 51] = (240, 240, 240)
        img_pause[53, 71] = (240, 240, 240)
        img_pause[53, 60] = (30, 30, 30)
        res_p = is_race_hud_alive(img_pause)
        self.assertTrue(res_p.alive)
        self.assertTrue(res_p.pause_hit)

        # Cue 2: top-right pink speed/position accent badge
        img_pink = _blank_bgr()
        for x, y in ((1071, 98), (1071, 127), (1255, 98), (1255, 127)):
            img_pink[y, x] = (95, 30, 225)  # RGB(225,30,95)
        res_pk = is_race_hud_alive(img_pink)
        self.assertTrue(res_pk.alive)
        self.assertEqual(res_pk.pink_hits, 4)

        # Cue 3: minimap red rim
        img_mm = _blank_bgr()
        _paint_minimap_red_rim(img_mm)
        res_mm = is_race_hud_alive(img_mm)
        self.assertTrue(res_mm.alive)
        self.assertEqual(res_mm.minimap_rim_hits, 6)

    def test_read_minimap_curve_tilt_and_sharp_road(self) -> None:
        img = _blank_bgr()
        _paint_minimap_red_rim(img)
        # Set asymmetric green channel along tilt pairs to produce strong positive tilt
        for sgn, dx, dy in _MM_PAIRS10_720P:
            py = _MM_PLAYER_Y_720P + dy
            if sgn > 0:
                img[py, _MM_PLAYER_X_720P + dx] = (40, 220, 40)
                img[py, _MM_PLAYER_X_720P - dx] = (40, 20, 40)
            else:
                img[py, _MM_PLAYER_X_720P - dx] = (40, 220, 40)
                img[py, _MM_PLAYER_X_720P + dx] = (40, 20, 40)
        # Paint a sharp right-curving bright white road across the 4 lookahead scanlines
        # row_xs in read_minimap_curve start at global x = 45 + 5 = 50 step 10 -> 136 is near 140
        road_xs = (150, 170, 190, 200)  # dxs ~ +14, +34, +54, +64 -> sharp_road=True!
        for gy, gx in zip(_MM_SAMPLE_YS_720P, road_xs):
            img[gy, gx - 2 : gx + 3] = (235, 235, 235)

        mm = read_minimap_curve(img)
        self.assertTrue(mm.valid)
        self.assertGreater(mm.tilt_score, 40.0)
        self.assertTrue(mm.sharp_road)


class AerialGuardAndSmartDriveControllerTest(unittest.TestCase):
    def test_aerial_ramp_launch_releases_drift_locks_drift_and_bursts_nitro(self) -> None:
        doc = {
            "schema_version": 2,
            "city": "冰火岛",
            "track": "地心之外",
            "status": "verified_live",
            "nitro_policy": {},
            "actions": [
                {"id": "d1", "progress_gte": 10, "action": "hold_drift", "max_duration_ms": 2000},
                {"id": "d2", "progress_gte": 14, "action": "hold_drift", "max_duration_ms": 1500},
            ],
        }
        ctrl = StrategyV2Controller(doc, enable_aerial_guard=True)
        # Start drift at p=10
        cmd1 = ctrl.step(1.0, 10, TDHudSnapshot(icon_count=2, selected_icon_idx=0, icon_kinds=("barrel_roll", "straight_arrow")))
        self.assertEqual(cmd1.drift_cmd, "hold")
        # Icons vanish at t=1.2s -> car launches off barrel roll ramp!
        cmd2 = ctrl.step(1.2, 12, TDHudSnapshot(icon_count=0, selected_icon_idx=-1, nitro_stage="partial", nitro_fill=0.7))
        self.assertEqual(cmd2.drift_cmd, "release")
        self.assertEqual(cmd2.nitro_cmd, "double_tap")
        self.assertIn("aerial_barrel_launch", cmd2.reasons)
        self.assertIn("aerial_nitro_burst", cmd2.reasons)

        # Mid-air hold_drift at p=14 (t=2.0s < 4.2s lock) must be suppressed!
        cmd3 = ctrl.step(2.0, 14, TDHudSnapshot(icon_count=0, nitro_stage="orange", nitro_fill=0.5))
        self.assertEqual(cmd3.drift_cmd, "release")
        self.assertIn("d2:hold_drift_suppressed_aerial", cmd3.reasons)

    def test_smart_drive_fallback_picks_highest_priority_icon_and_minimap_drifts(self) -> None:
        ctrl = StrategyV2Controller(None, smart_drive_fallback=True)
        # 3 icons: straight (sel=0), nitro_bottle (1), barrel_roll (2) -> swipe_right toward barrel_roll
        cmd_ic = ctrl.step(
            2.0,
            15,
            TDHudSnapshot(
                icon_count=3,
                selected_icon_idx=0,
                icon_kinds=("straight_arrow", "nitro_bottle", "barrel_roll"),
                minimap_valid=True,
                minimap_tilt=2.0,
            ),
        )
        self.assertEqual(cmd_ic.route_cmd, "none")
        second = ctrl.step(2.15, 15, TDHudSnapshot(icon_count=3, selected_icon_idx=0,
                          icon_kinds=("straight_arrow", "nitro_bottle", "barrel_roll")))
        self.assertEqual(second.route_cmd, "swipe_right")

        # Sharp curve on minimap -> enters drift
        cmd_enter = ctrl.step(
            2.5,
            18,
            TDHudSnapshot(minimap_valid=True, minimap_tilt=34.0, minimap_sharp_road=True, nitro_stage="partial"),
        )
        self.assertEqual(cmd_enter.drift_cmd, "hold")
        self.assertIn("smart_minimap_drift_enter", cmd_enter.reasons)

        # Still curving -> stays holding drift
        cmd_hold = ctrl.step(
            3.0,
            20,
            TDHudSnapshot(minimap_valid=True, minimap_tilt=20.0, minimap_sharp_road=False),
        )
        self.assertEqual(cmd_hold.drift_cmd, "hold")

        # 2 consecutive straight frames -> releases drift & fires exit double-tap nitro
        cmd_s1 = ctrl.step(3.2, 21, TDHudSnapshot(minimap_valid=True, minimap_tilt=4.0))
        self.assertEqual(cmd_s1.drift_cmd, "hold")
        cmd_exit = ctrl.step(3.4, 22, TDHudSnapshot(minimap_valid=True, minimap_tilt=2.0, nitro_stage="partial"))
        self.assertEqual(cmd_exit.drift_cmd, "release")
        self.assertEqual(cmd_exit.nitro_cmd, "double_tap")
        self.assertIn("smart_minimap_drift_exit_nitro", cmd_exit.reasons)


class SmartRoutingTests(unittest.TestCase):
    def test_same_fork_does_not_ping_pong(self):
        ctrl = StrategyV2Controller(None, smart_drive_fallback=True)
        left = TDHudSnapshot(icon_count=2, selected_icon_idx=1, icon_kinds=("nitro_bottle", "straight_arrow"))
        right = TDHudSnapshot(icon_count=2, selected_icon_idx=0, icon_kinds=("straight_arrow", "nitro_bottle"))
        blank = TDHudSnapshot()
        sequence = [right, right, left, left, blank, right, right, left, left, left, left, left, left]
        actions = [ctrl.step(i*.25, 5, h).route_cmd for i,h in enumerate(sequence)]
        self.assertEqual([a for a in actions if a != "none"], ["swipe_right"])
        for t in [3.5, 3.8]:
            ctrl.step(t, 6, blank)
        self.assertEqual(ctrl.step(4.0, 7, left).route_cmd, "none")
        self.assertEqual(ctrl.step(4.2, 7, left).route_cmd, "swipe_left")

    def test_second_step_requires_visible_movement_and_same_goal(self):
        ctrl = StrategyV2Controller(None, smart_drive_fallback=True)
        actions = []
        for i, selection in enumerate([0, 0, 0, 0, 1, 1, 1, 1]):
            h = TDHudSnapshot(icon_count=3, selected_icon_idx=selection,
                              icon_kinds=("straight_arrow", "flat_ramp", "barrel_roll"))
            if ctrl.step(i*.22, 8, h).route_cmd != "none":
                actions.append(i)
        self.assertEqual(actions, [1, 5])


class FakeJob:
    succeeded = True

    def wait(self) -> "FakeJob":
        return self


class FakeMultiTouchController:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def post_click(self, x: int, y: int, *, contact: int = 0) -> FakeJob:
        self.events.append(("click", contact, x, y))
        return FakeJob()

    def post_touch_down(self, x: int, y: int, *, contact: int = 0) -> FakeJob:
        self.events.append(("down", contact, x, y))
        return FakeJob()

    def post_touch_up(self, *, contact: int = 0) -> FakeJob:
        self.events.append(("up", contact))
        return FakeJob()

    def post_swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int, *, contact: int = 0) -> FakeJob:
        self.events.append(("swipe", contact, x1, y1, x2, y2, duration))
        return FakeJob()


class FakeStalledHudReader:
    """Emits live HUD with stalled progress to test liveness continuity & smart-drive takeover."""

    def __init__(self, readings: list[TDHudFrameReading]) -> None:
        self._readings = list(readings)
        self._idx = 0

    def reset(self) -> None:
        self._idx = 0

    def read_frame(self, _frame: np.ndarray, _t_s: float, *, bgr: bool = True) -> TDHudFrameReading:
        del bgr
        r = self._readings[min(self._idx, len(self._readings) - 1)]
        self._idx += 1
        return r


class TDRaceAdapterRobustnessTest(unittest.TestCase):
    def _simulate(self, timeline, *, threshold=9.):
        # Raw HUD, explicit RACE, and loading all go through the actual adapter.
        ctrl = FakeMultiTouchController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        doc = {
            "schema_version": 2, "city": "冰火岛", "track": "地心之外",
            "status": "verified_live", "nitro_policy": {},
            "actions": [{"id": "a1", "progress_gte": 50, "action": "nitro_orange"}],
        }
        readings = []
        progress = 0
        for _, screen, raw in timeline:
            alive = screen == ScreenState.RACE
            if raw is not None:
                progress = raw
            readings.append(TDHudFrameReading(
                progress_for_controller=raw, accepted_progress=progress, progress_accepted_now=raw is not None,
                progress_result=ProgressReadResult(raw, .9, .9, .9, .0, 48),
                nitro=NitroBarReading(.4, False, "partial", False), icons=[], selected_icon_idx=-1,
                hud_snapshot=TDHudSnapshot(nitro_fill=.4, nitro_stage="partial", hud_alive=alive),
                hud_liveness=HudLivenessReading(alive=alive, pause_hit=alive, pink_hits=0, minimap_rim_hits=0),
            ))
        times = iter([0., *(t for t, _, _ in timeline), timeline[-1][0]])
        screens = iter(screen for _, screen, _ in timeline)
        frame = _blank_bgr()
        result = run_td_strategy_race(
            ctx, doc, hud_reader=FakeStalledHudReader(readings),
            smart_drive_fallback=True, progress_stall_fallback_s=threshold,
            interrupt_check_interval_s=0., tick_interval_s=0.,
            screen_classifier=lambda *_: next(screens), capture_fn=lambda _: frame,
            monotonic=lambda: next(times), sleep=lambda _: None,
        )
        self.assertEqual(result.status, "finished_race")
        self.assertEqual(result.ticks, len(timeline))
        return result.to_dict()

    def _after_loading(self, driving):
        return self._simulate([(0., ScreenState.UNKNOWN, None), (11., ScreenState.UNKNOWN, None),
                               *((12. + t, ScreenState.RACE, p) for t, p in driving),
                               (13. + driving[-1][0], ScreenState.RESULT, None)])

    def test_loading_time_is_not_progress_stall(self):
        for first in (None, 0):
            with self.subTest(first=first):
                result = self._after_loading([(0, first), (8.99, None)])
                self.assertFalse(result["fallback_takeover_triggered"])
                self.assertNotIn("takeover_detail", result)

    def test_progress_advance_restarts_stall_clock_only_once_per_new_value(self):
        result = self._after_loading([(0, 0), (8, 7), (16, 7), (17, None), (19, None)])
        self.assertTrue(result["fallback_takeover_triggered"])
        self.assertEqual(result["takeover_detail"], dict(
            tick=6, race_ms=17000, stalled_ms=9000, threshold_ms=9000, reason="progress_stalled"))
        self.assertEqual(len([e for e in result["control_events"] if e[2] == "TK"]), 1)

    def test_no_accepted_progress_after_start_still_times_out(self):
        result = self._after_loading([(0, None), (9, None), (11, 5)])
        self.assertTrue(result["fallback_takeover_triggered"])
        self.assertEqual(result["takeover_detail"], dict(
            tick=4, race_ms=9000, stalled_ms=9000, threshold_ms=9000, reason="progress_unseen"))

    def test_progress_advance_at_threshold_wins(self):
        result = self._after_loading([(0, None), (9, 0), (18, 3), (27, 7), (36, 8)])
        self.assertFalse(result["fallback_takeover_triggered"])
        self.assertNotIn("takeover_detail", result)

    def test_hud_liveness_prevents_false_exit_and_triggers_stall_takeover(self) -> None:
        ctrl = FakeMultiTouchController()
        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl, stopping=False))
        doc = {
            "schema_version": 2,
            "city": "冰火岛",
            "track": "地心之外",
            "status": "verified_live",
            "nitro_policy": {},
            "actions": [{"id": "a1", "progress_gte": 50, "action": "nitro_orange"}],
        }

        def make_reading(raw_p: int | None, alive: bool, *, tilt: float = 0.0, sharp: bool = False) -> TDHudFrameReading:
            return TDHudFrameReading(
                progress_for_controller=5 if raw_p is not None else None,
                accepted_progress=5,
                progress_accepted_now=raw_p is not None,
                progress_result=ProgressReadResult(raw_p, 0.9 if raw_p is not None else 0.0, 0.9, 0.9, 0.0, 48),
                nitro=NitroBarReading(0.6, False, "partial", False),
                icons=[],
                selected_icon_idx=-1,
                hud_snapshot=TDHudSnapshot(
                    nitro_fill=0.6,
                    nitro_stage="partial",
                    hud_alive=alive,
                    minimap_valid=alive,
                    minimap_tilt=tilt,
                    minimap_sharp_road=sharp,
                ),
                hud_liveness=HudLivenessReading(alive=alive, pause_hit=alive, pink_hits=0, minimap_rim_hits=6 if alive else 0),
            )

        # Frame 0: progress=5; Frames 1..5: digits occluded (None) but pixel HUD alive -> stays in race & triggers stall takeover at t>=2.0s!
        # Frame 6: result screen -> finishes cleanly
        readings = [
            make_reading(5, True),
            make_reading(None, True),
            make_reading(None, True),
            make_reading(None, True, tilt=35.0, sharp=True),
            make_reading(None, True, tilt=2.0, sharp=False),
            make_reading(None, False),
        ]
        times = iter([0.0, 0.0, 1.0, 2.0, 3.0, 3.5, 4.0, 4.5, 5.0])
        call_i = {"n": 0}

        def classifier(_ctx, _frame):
            call_i["n"] += 1
            return ScreenState.RESULT if call_i["n"] >= 5 else ScreenState.UNKNOWN

        summary = run_td_strategy_race(
            ctx,
            doc,
            hud_reader=FakeStalledHudReader(readings),  # type: ignore[arg-type]
            smart_drive_fallback=True,
            progress_stall_fallback_s=2.0,
            interrupt_check_interval_s=0.5,
            tick_interval_s=0.0,
            screen_classifier=classifier,
            capture_fn=lambda _c: _blank_bgr(),
            monotonic=lambda: next(times),
            sleep=lambda _s: None,
        )
        self.assertEqual(summary.status, "finished_race")
        self.assertGreaterEqual(summary.hud_liveness_hits, 4)
        self.assertTrue(summary.fallback_takeover_triggered)
        # Ensure any held drift was cleanly released in finally/interrupt!
        downs = sum(1 for ev in ctrl.events if ev[0] == "down")
        ups = sum(1 for ev in ctrl.events if ev[0] == "up")
        self.assertEqual(downs, ups)


if __name__ == "__main__":
    unittest.main()
