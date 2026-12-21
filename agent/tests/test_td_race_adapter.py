"""Offline unit tests for MA9's MaaFramework multi-touch Strategy v2 race adapter."""

from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ma9_agent.race_controller import ActionKind, ScreenState, TDControlCommand
from ma9_agent.race_strategy_schema import RaceStrategyCatalog, STRATEGY_V2_SCHEMA_VERSION
from ma9_agent.td_hud_reader import TDHudReader
from ma9_agent.td_race_adapter import (
    CONTACT_BRAKE,
    CONTACT_NITRO,
    CONTACT_ROUTE,
    MaaTDTouchActuator,
    default_race_screen_classifier,
    resolve_track_strategy_from_params,
    run_td_strategy_race,
)
from test_td_hud_reader import _paint_nitro_bar, _paint_td_icons, _render_progress_frame


class FakeJob:
    def __init__(self, result=None, succeeded: bool = True) -> None:
        self._result = result
        self.succeeded = succeeded

    def wait(self) -> "FakeJob":
        return self

    def get(self, wait: bool = True):
        del wait
        return self._result


class FakeController:
    """In-memory mock of MaaFramework Controller multi-touch & screencap APIs."""

    def __init__(self, frames: list[np.ndarray] | None = None) -> None:
        self.frames = list(frames or [])
        self.frame_idx = 0
        self.events: list[tuple] = []

    def post_screencap(self) -> FakeJob:
        if not self.frames:
            raise RuntimeError("no frames queued")
        idx = min(self.frame_idx, len(self.frames) - 1)
        self.frame_idx += 1
        return FakeJob(self.frames[idx])

    def post_touch_down(self, x: int, y: int, contact: int = 0, pressure: int = 1) -> FakeJob:
        self.events.append(("touch_down", x, y, contact, pressure))
        return FakeJob()

    def post_touch_up(self, contact: int = 0) -> FakeJob:
        self.events.append(("touch_up", contact))
        return FakeJob()

    def post_click(self, x: int, y: int, contact: int = 0, pressure: int = 1) -> FakeJob:
        self.events.append(("click", x, y, contact, pressure))
        return FakeJob()

    def post_swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration: int,
        contact: int = 0,
        pressure: int = 1,
    ) -> FakeJob:
        self.events.append(("swipe", x1, y1, x2, y2, duration, contact, pressure))
        return FakeJob()


class FakeClock:
    def __init__(self, step_s: float = 0.20) -> None:
        self.now = 0.0
        self.step_s = step_s
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        val = self.now
        self.now += self.step_s
        return val

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeContext:
    def __init__(
        self,
        controller: FakeController,
        *,
        recognition_hits: dict[int, str] | None = None,
        stopping: bool = False,
    ) -> None:
        self.tasker = SimpleNamespace(controller=controller, stopping=stopping)
        self.recognition_hits = dict(recognition_hits or {})
        self._controller = controller

    def run_recognition(self, node_name: str, frame: np.ndarray):
        del frame
        idx = max(0, self._controller.frame_idx - 1)
        hit_node = self.recognition_hits.get(idx)
        return SimpleNamespace(hit=(hit_node == node_name))


class MaaTDTouchActuatorTest(unittest.TestCase):
    def test_contact_isolation_edge_triggered_drift_and_release_all(self) -> None:
        ctrl = FakeController()
        sleeps: list[float] = []
        act = MaaTDTouchActuator(ctrl, sleep=sleeps.append)

        # Hold drift (contact=1) + simultaneous swipe_left (contact=3)
        act.apply(TDControlCommand(drift_cmd="hold", route_cmd="swipe_left"))
        # Second hold tick must NOT emit duplicate touch_down
        act.apply(TDControlCommand(drift_cmd="hold", nitro_cmd="none"))
        # Release drift (contact=1) + exit SW double_tap (contact=2)
        act.apply(TDControlCommand(drift_cmd="release", nitro_cmd="double_tap"))

        self.assertEqual(
            ctrl.events,
            [
                ("touch_down", 198, 545, CONTACT_BRAKE, 1),
                ("swipe", 760, 360, 460, 360, 140, CONTACT_ROUTE, 1),
                ("touch_up", CONTACT_BRAKE),
                ("click", 1082, 545, CONTACT_NITRO, 1),
                ("click", 1082, 545, CONTACT_NITRO, 1),
            ],
        )
        self.assertFalse(act.drift_held)
        self.assertEqual(act.touch_counts["drift_down"], 1)
        self.assertEqual(act.touch_counts["drift_up"], 1)
        self.assertEqual(act.touch_counts["route_swipe_left"], 1)
        self.assertEqual(act.touch_counts["nitro_double_tap"], 1)

        # 360°, tap_cut, swipe_right, route tap
        act.apply(TDControlCommand(drift_cmd="double_tap_360", route_cmd="swipe_right"))
        act.apply(TDControlCommand(drift_cmd="tap_cut", route_cmd="tap", route_target=(640, 127)))
        self.assertEqual(act.touch_counts["double_tap_360"], 1)
        self.assertEqual(act.touch_counts["tap_cut"], 1)
        self.assertEqual(act.touch_counts["route_swipe_right"], 1)
        self.assertEqual(act.touch_counts["route_tap"], 1)

        # Interrupt releases held drift immediately
        act.apply(TDControlCommand(drift_cmd="hold"))
        self.assertTrue(act.drift_held)
        act.apply(TDControlCommand(interrupt=ActionKind.CLOSE_AD))
        self.assertFalse(act.drift_held)
        self.assertEqual(ctrl.events[-1], ("touch_up", CONTACT_BRAKE))


class TDRaceAdapterLoopTest(unittest.TestCase):
    def test_capture_budget_rejects_sustained_delay_before_race(self):
        from ma9_agent.td_race_adapter import check_drive_capture
        for durations, blocked in (((242, 292, 279, 305, 288), True), ((250, 250, 250, 11, 12), True),
                                   ((13, 12, 286, 11, 14), False)):
            ticks = iter(t for ms in durations for t in (0, ms * 1_000_000))
            rows = []
            def run():
                check_drive_capture(None, lambda ctx: object(), lambda k, **kw: rows.append(kw),
                                    clock=lambda: next(ticks))
            if blocked:
                with self.assertRaisesRegex(RuntimeError, "未开赛"):
                    run()
            else:
                run()
            self.assertEqual(rows[0]["median_ms"], sorted(durations)[2])
            self.assertEqual(rows[0]["samples_us"], [v*1000 for v in durations])
        with self.assertRaisesRegex(RuntimeError, "截图无效"):
            check_drive_capture(None, lambda ctx: None, None)

    def _sample_strategy(self) -> dict:
        return {
            "schema_version": STRATEGY_V2_SCHEMA_VERSION,
            "city": "沙漠高速",
            "track": "桥间争霸",
            "aliases": ["桥间测试"],
            "status": "verified_live",
            "nitro_policy": {
                "auto_sw": True,
                "auto_perfect_blue": True,
                "sw_suppress_ranges": [],
                "blue_suppress_ranges": [],
                "fallback_nitro_interval_ms": 5000,
                "min_nitro_for_fallback": 0.40,
            },
            "actions": [
                {"id": "launch", "progress_gte": 2, "not_after": 8, "action": "nitro_yellow"},
                {"id": "fork_l", "progress_gte": 10, "not_after": 16, "action": "swipe_left"},
                {
                    "id": "corner",
                    "progress_gte": 18,
                    "not_after": 24,
                    "action": "hold_drift",
                    "until_progress_gte": 24,
                    "max_duration_ms": 2000,
                    "exit_nitro": "sw",
                },
            ],
        }

    def test_full_race_loop_fires_actions_and_exits_cleanly_on_result(self) -> None:
        frames = [
            _render_progress_frame(None),  # 0: loading
            _paint_nitro_bar(_render_progress_frame(2), fill_ratio=0.45, fill_rgb=(245, 200, 30)),  # 1: launch
            _render_progress_frame(6),                                                              # 2: monotonic step
            _paint_td_icons(_render_progress_frame(10), (563, 640, 717), selected_idx=2),           # 3: swipe_left
            _render_progress_frame(14),                                                             # 4: monotonic step
            _render_progress_frame(18),                                                             # 5: hold_drift start
            _render_progress_frame(21),                                                             # 6: still drifting
            _paint_nitro_bar(_render_progress_frame(24), fill_ratio=1.0, fill_rgb=(245, 210, 40), pink_border=True),  # 7: release + exit SW
            _render_progress_frame(None),                                                           # 8: result screen
        ]
        ctrl = FakeController(frames)
        ctx = FakeContext(ctrl, recognition_hits={8: "多人结算_成绩继续"})
        clock = FakeClock(step_s=0.15)
        hud_reader = TDHudReader(detect_icons=True)

        summary = run_td_strategy_race(
            ctx,
            self._sample_strategy(),
            hud_reader=hud_reader,
            wait_for_icons=True,
            tick_interval_s=0.0,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )

        self.assertEqual(summary.status, "finished_race")
        self.assertEqual(summary.stop_reason, "screen:result")
        self.assertEqual(summary.strategy_track, "沙漠高速/桥间争霸")
        self.assertEqual(summary.fired_actions, 3)
        self.assertEqual(summary.missed_actions, 0)
        self.assertEqual(summary.accepted_progress, 24)
        self.assertEqual(summary.touch_counts["drift_down"], 1)
        self.assertEqual(summary.touch_counts["drift_up"], 1)
        self.assertEqual(summary.touch_counts["route_swipe_left"], 1)
        self.assertGreaterEqual(summary.touch_counts["nitro_tap"], 1)
        self.assertGreaterEqual(summary.touch_counts["nitro_double_tap"], 1)

    def delayed_drive(self, doc, progress, pauses, *, enabled=True, stop_at=None,
                      result="多人结算_成绩继续", read_delays=None, carried=()):
        from dataclasses import replace
        from ma9_agent.training_tape import TrainingTape

        frames = [_render_progress_frame(p) for p in [*progress, None]]
        ctrl = FakeController(frames)
        ctx = FakeContext(ctrl, recognition_hits={len(progress):result})
        clock = FakeClock(step_s=0)
        tape = TrainingTape(doc, keep_images=False)

        def capture(_):
            index = ctrl.frame_idx
            clock.now += pauses.get(index, 0)
            if index == stop_at:
                ctx.tasker.stopping = True
            return ctrl.post_screencap().get()

        class Reader(TDHudReader):
            def read_frame(self, *args, **kwargs):
                reading = super().read_frame(*args, **kwargs)
                index = ctrl.frame_idx - 1
                clock.now += (read_delays or {}).get(index, 0)
                if index in carried:
                    return replace(reading, progress_accepted_now=False)
                return reading

        summary = run_td_strategy_race(
            ctx, doc, hud_reader=Reader(), training_tape=tape, enable_route_retry=True,
            tick_interval_s=.05, capture_fn=capture, monotonic=clock.monotonic,
            sleep=clock.sleep, reject_stale_hud=enabled, max_duration_s=5.)
        self.assertIsNone(tape.error)
        return ctrl, summary, tape

    def test_delayed_capture_does_not_consume_a_new_drift_or_replay_the_action(self):
        doc = self._sample_strategy()
        doc["actions"] = [dict(doc["actions"][-1], progress_gte=3, not_after=4, until_progress_gte=5,
                                max_duration_ms=1000, exit_nitro="none")]
        progress = [2, 3, 3, 3, 4, 4, 5]
        for enabled in (True,False):
            ctrl, summary, tape = self.delayed_drive(doc, progress, {1:1.07}, enabled=enabled)
            self.assertEqual(summary.status, "finished_race")
            self.assertEqual(summary.fired_actions, 1)
            self.assertEqual(len(ctrl.events), 2)
            active = [r["tick"] for r in tape.rows if r["drift_after"]]
            if enabled:
                self.assertEqual(tape.settings["hud_age_limit_ms"], 250)
                self.assertEqual(tape.rows[1]["command"].source, "guard:stale_hud")
                self.assertEqual(active, [3,4,5,6])
            else:
                self.assertNotIn("hud_age_limit_ms", tape.settings)
                self.assertEqual(active, [2])

    def test_stale_hud_releases_and_cannot_trigger_a_swipe_or_mask_an_interrupt(self):
        doc = self._sample_strategy()
        doc["actions"] = [dict(doc["actions"][-1], progress_gte=2, not_after=3, until_progress_gte=6),
                          dict(doc["actions"][1], progress_gte=4, not_after=4)]
        for result, status in (("多人结算_成绩继续","finished_race"), ("多人结算_关闭广告","interrupt")):
            ctrl, summary, tape = self.delayed_drive(doc, [2,3,4,5], {2:.6,4:.7}, result=result)
            self.assertEqual(summary.status, status)
            self.assertEqual([e[0] for e in ctrl.events], ["touch_down","touch_up"])
            self.assertFalse(tape.rows[2]["drift_after"])
            self.assertEqual(tape.rows[2]["command"].source, "guard:stale_hud")
            self.assertEqual(summary.missed_actions, 1)
        ctrl, summary, _ = self.delayed_drive(doc, [2,3,4,5], {2:.6}, stop_at=2)
        self.assertEqual(summary.status, "stopped")
        self.assertEqual([e[0] for e in ctrl.events], ["touch_down","touch_up"])

    def test_repeated_delays_can_only_arm_a_route_on_a_fresh_in_window_frame(self):
        doc = self._sample_strategy()
        doc["actions"] = [dict(doc["actions"][1], progress_gte=3, not_after=4)]
        for final, count in ((4,1), (5,0)):
            ctrl, summary, tape = self.delayed_drive(doc, [2,3,4,final], {1:.3,2:.4})
            self.assertEqual(summary.status, "finished_race")
            self.assertEqual([e[0] for e in ctrl.events], ["swipe"]*count)
            self.assertEqual([r["tick"] for r in tape.rows if r["command"].source=="guard:stale_hud"], [2,3])
            self.assertEqual(summary.fired_actions, count)

    def test_slow_recognition_cannot_authorize_new_input_on_carried_progress(self):
        doc = self._sample_strategy()
        doc["actions"] = [dict(doc["actions"][0], progress_gte=3, not_after=4)]
        for final, count in ((4,1), (5,0)):
            ctrl, summary, tape = self.delayed_drive(
                doc, [2,3,3,4,final], {1:.11}, read_delays={1:.16}, carried=(2,3))
            self.assertEqual(summary.status, "finished_race")
            self.assertEqual([r["tick"] for r in tape.rows if r["command"].source=="guard:stale_hud"], [2,3,4])
            self.assertEqual([e[0] for e in ctrl.events], ["click"]*count)
            self.assertEqual(summary.fired_actions, count)

    def test_hud_gap_releases_touch_and_waits_for_real_return(self):
        for mode in ("resume", "lost", "account_conflict"):
            frames = [_render_progress_frame(p) for p in (18,18,None,None,None,None)]
            if mode == "resume":
                frames.extend([_render_progress_frame(21), _render_progress_frame(None)])
            ctrl = FakeController(frames)
            ctx = FakeContext(ctrl, recognition_hits={7:"多人结算_成绩继续"} if mode == "resume" else {})
            clock = FakeClock(step_s=.5)
            calls = []
            def interrupt(frame):
                self.assertEqual(ctrl.events[-1], ("touch_up", 1))
                calls.append(frame)
                return "account_conflict" if mode == "account_conflict" else "wait_hud"
            summary = run_td_strategy_race(ctx, self._sample_strategy(), tick_interval_s=0,
                on_hud_gap=interrupt, monotonic=clock.monotonic, sleep=clock.sleep)
            self.assertEqual(len(calls), 1)
            self.assertEqual(summary.stop_reason, {"resume":"screen:result", "lost":"hud_not_restored",
                                                   "account_conflict":"account_conflict"}[mode])

    def test_releases_held_drift_on_interrupt_or_capture_exception(self) -> None:
        # 1. Advertisement popup appears mid-drift -> releases contact=1 and returns interrupt
        # (Two confirming frames at 18% satisfy large_jump_confirm_thresh=6 from 0%)
        frames = [
            _render_progress_frame(18),    # 0: pending jump confirm
            _render_progress_frame(18),    # 1: confirmed -> starts hold_drift
            _render_progress_frame(None),  # 2: ad interrupts mid-drift
        ]
        ctrl = FakeController(frames)
        ctx = FakeContext(ctrl, recognition_hits={2: "多人结算_关闭广告"})
        clock = FakeClock(step_s=0.2)
        summary = run_td_strategy_race(
            ctx,
            self._sample_strategy(),
            tick_interval_s=0.0,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )
        self.assertEqual(summary.status, "interrupt")
        self.assertEqual(summary.stop_reason, "screen:advertisement")
        self.assertEqual(summary.touch_counts["drift_down"], 1)
        self.assertEqual(summary.touch_counts["drift_up"], 1)

        # 2. Capture raises mid-drift -> finally still emits post_touch_up(contact=1)
        ctrl2 = FakeController([_render_progress_frame(18)])
        ctx2 = FakeContext(ctrl2)
        calls = {"n": 0}

        def flaky_capture(_ctx):
            calls["n"] += 1
            if calls["n"] <= 2:
                return _render_progress_frame(18)
            raise RuntimeError("adb disconnected")

        with self.assertRaises(RuntimeError):
            run_td_strategy_race(
                ctx2,
                self._sample_strategy(),
                capture_fn=flaky_capture,
                tick_interval_s=0.0,
                monotonic=FakeClock().monotonic,
                sleep=lambda _: None,
            )
        self.assertEqual(ctrl2.events[0], ("touch_down", 198, 545, CONTACT_BRAKE, 1))
        self.assertEqual(ctrl2.events[-1], ("touch_up", CONTACT_BRAKE))

    def test_flyover_no_accepted_reading_yet(self):
        blank = _render_progress_frame(None)
        ctrl = FakeController([blank]*6 + [_render_progress_frame(5), blank])
        clock = FakeClock(step_s=1.5)
        summary = run_td_strategy_race(
            FakeContext(ctrl), None,
            screen_classifier=lambda *_: ScreenState.RACE if ctrl.frame_idx == 1 else ScreenState.UNKNOWN,
            zero_progress_grace_s=45, start_timeout_s=60, max_duration_s=90, post_race_missing_s=2,
            tick_interval_s=0, monotonic=clock.monotonic, sleep=clock.sleep)
        self.assertEqual(summary.accepted_progress, 5)
        self.assertEqual(summary.stop_reason, "hud_lost_without_result")

    def test_flyover_zero_progress_grace(self):
        blank = _render_progress_frame(None)
        frames = [_render_progress_frame(0)] * 7 + [blank] * 5 + [_render_progress_frame(5), blank]
        clock = FakeClock(step_s=1.5)
        summary = run_td_strategy_race(
            FakeContext(FakeController(frames)), None,
            zero_progress_grace_s=45, start_timeout_s=60, max_duration_s=90,
            tick_interval_s=0, monotonic=clock.monotonic, sleep=clock.sleep)
        self.assertEqual(summary.accepted_progress, 5)
        self.assertEqual(summary.stop_reason, "hud_lost_without_result")

    def test_red_scenery_before_hud_cannot_start_and_finish_a_race(self):
        red = _render_progress_frame(None)
        red[211:260, 110:163] = (0, 0, 255)
        from ma9_agent.td_hud_reader import is_race_hud_alive
        self.assertEqual(is_race_hud_alive(red).minimap_rim_hits, 6)
        frames = [red] * 3 + [_render_progress_frame(None)] * 3 + [_render_progress_frame(5)]
        ctrl = FakeController(frames)
        clock = FakeClock(step_s=1.5)
        starts = []
        run_td_strategy_race(
            FakeContext(ctrl), None, start_timeout_s=30, max_duration_s=40,
            tick_interval_s=0, monotonic=clock.monotonic, sleep=clock.sleep,
            on_enter=lambda: starts.append(ctrl.frame_idx),
        )
        self.assertEqual(starts, [7])

    def test_start_timeout_post_race_hud_absence_and_param_resolution(self) -> None:
        # Start timeout when only blank screens appear
        ctrl = FakeController([_render_progress_frame(None)])
        ctx = FakeContext(ctrl)
        clock = FakeClock(step_s=5.0)
        summary = run_td_strategy_race(
            ctx,
            None,
            start_timeout_s=10.0,
            tick_interval_s=0.0,
            monotonic=clock.monotonic,
            sleep=clock.sleep,
        )
        self.assertEqual(summary.status, "start_timeout")
        self.assertEqual(summary.stop_reason, "race_hud_not_detected")

        # HUD absence alone cannot prove a finish
        frames = [_render_progress_frame(5), _render_progress_frame(None), _render_progress_frame(None)]
        ctrl2 = FakeController(frames)
        ctx2 = FakeContext(ctrl2)
        clock2 = FakeClock(step_s=2.0)
        summary2 = run_td_strategy_race(
            ctx2,
            None,
            post_race_missing_s=2.5,
            tick_interval_s=0.0,
            monotonic=clock2.monotonic,
            sleep=clock2.sleep,
        )
        self.assertEqual(summary2.status, "unconfirmed")
        self.assertEqual(summary2.stop_reason, "hud_lost_without_result")

        # default_race_screen_classifier checks priority order cleanly
        ctx_ad = FakeContext(FakeController([_render_progress_frame(None)]), recognition_hits={0: "多人结算_关闭广告"})
        self.assertEqual(default_race_screen_classifier(ctx_ad, _render_progress_frame(None)), ScreenState.ADVERTISEMENT)

        # resolve_track_strategy_from_params supports aliases and allowed_statuses
        cat = RaceStrategyCatalog.from_payload(self._sample_strategy())
        doc = resolve_track_strategy_from_params(cat, {"city": "沙漠高速", "track": "桥间测试"})
        self.assertIsNotNone(doc)
        self.assertEqual(doc["track"], "桥间争霸")
        self.assertIsNone(resolve_track_strategy_from_params(cat, {"city": "沙漠高速", "track": "桥间测试", "allowed_statuses": ["scouted"]}))


if __name__ == "__main__":
    unittest.main()
