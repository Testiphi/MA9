"""Offline attribution and submission timing. No device, capture or file writes."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.race_controller import StrategyV2Controller, TDControlCommand, TDHudSnapshot
from ma9_agent.td_action_trace import ActionTrace
from ma9_agent.td_race_adapter import MaaTDTouchActuator


def controller(*steps):
    return StrategyV2Controller(dict(
        schema_version=2, city="冰火岛", track="地心之外", status="verified_live",
        nitro_policy={}, actions=[dict(id=f"a{i}", **step) for i, step in enumerate(steps)],
    ), enable_aerial_guard=True)


def action(name, progress=10, **kwargs):
    return dict(action=name, progress_gte=progress, **kwargs)


class AttributionTest(unittest.TestCase):
    def test_no_trigger_is_inferred_from_the_fired_count(self):
        for stage, reason in (("purple_sw", "blue_during_sw"), ("blue_perfect", "blue_already_active")):
            with self.subTest(stage=stage):
                c = controller(action("nitro_blue"), action("nitro_sw", 11, require_sw=True))
                cmd = c.step(5., 11, TDHudSnapshot(nitro_stage=stage), tick=124)
                self.assertEqual(cmd.nitro_cmd, "none")
                self.assertEqual(c.summary_stats()["fired_actions"], 2)
                self.assertEqual(c.trace.exceptions, [[124, 0, reason], [124, 1, "sw_not_ready"]])
                c.reset()
                self.assertFalse(c.trace.exceptions)

    def test_aerial_guard_only_suppresses_the_drift(self):
        c = controller(action("hold_drift", max_duration_ms=1200), action("nitro_orange", 11))
        c.step(.1, 5, TDHudSnapshot(icon_count=2, selected_icon_idx=0,
                                   icon_kinds=("flat_ramp", "straight_arrow")))
        cmd = c.step(.2, 11, TDHudSnapshot(), tick=65)
        self.assertEqual((cmd.drift_cmd, cmd.nitro_cmd), ("release", "double_tap"))
        self.assertEqual(c.trace.exceptions, [[65, 0, "aerial_lock"]])

    def test_overwritten_and_identical_requests_are_distinct(self):
        c = controller(action("nitro_orange"), action("nitro_orange", 11), action("nitro_yellow", 12),
                       action("swipe_left", 13), action("swipe_right", 14))
        cmd = c.step(0., 14, tick=37)
        self.assertEqual((cmd.nitro_cmd, cmd.route_cmd), ("tap_1", "swipe_right"))
        self.assertEqual(c.trace.exceptions, [[37, 0, "nitro_merged"], [37, 1, "nitro_overridden"],
                                              [37, 3, "route_overridden"]])
        self.assertEqual(c.summary_stats()["fired_actions"], 5)

    def test_deferred_component_has_original_index_and_actual_tick(self):
        c = controller(action("nitro_pair", pair_delay_ms=500), action("hold_drift", 12, max_duration_ms=1800))
        c.step(0., 10)
        c.step(.4, 12)
        c.step(.7, 14, tick=42)
        self.assertEqual(c.trace.exceptions, [[42, 0, "deferred_drift"]])

    def test_low_nitro_does_not_silently_change_the_strategy(self):
        c = controller(action("hold_drift", until_progress_gte=14, max_duration_ms=2300, exit_nitro="sw"),
                       action("nitro_orange", 11))
        c.step(0., 10)
        cmd = c.step(.445, 11, TDHudSnapshot(nitro_stage="empty", nitro_fill=.0223))
        self.assertEqual((cmd.drift_cmd, cmd.nitro_cmd), ("hold", "double_tap"))
        self.assertEqual(c.step(2.137, 13).drift_cmd, "hold")
        self.assertIn("drift_release_timeout", c.step(2.578, 13).reasons)
        self.assertFalse(c.trace.exceptions)

    def test_diagnostics_have_a_fixed_bound(self):
        trace = ActionTrace()
        for i in range(1, trace.LIMIT + 4):
            trace.begin(i)
            trace.skip(1, "aerial_lock")
        self.assertEqual(len(trace.exceptions), trace.LIMIT)
        self.assertEqual(trace.dropped, 3)


class TimingTest(unittest.TestCase):
    def test_double_tap_wait_begins_after_the_first_job(self):
        for latency_ms in (0, 10, 53, 150):
            with self.subTest(latency_ms=latency_ms):
                now = [0]
                calls = []

                def advance(seconds):
                    now[0] += round(seconds * 1000)

                def click(*_, contact):
                    calls.append((now[0], contact))
                    return SimpleNamespace(wait=lambda: advance(latency_ms / 1000) or SimpleNamespace(succeeded=True))

                actuator = MaaTDTouchActuator(SimpleNamespace(post_click=click), sleep=advance)
                actuator.apply(TDControlCommand(nitro_cmd="double_tap"))
                self.assertEqual(calls, [(0, 2), (60 + latency_ms, 2)])
                self.assertEqual(actuator.touch_counts["nitro_double_tap"], 1)
