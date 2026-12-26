"""Unit tests for Android multiplayer continue-after-milestone opt-in option."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ma9_agent.engine.bridge import run_android_bridged_task
from ma9_agent.engine.cycle_bridge import mp_goal_for_android
from ma9_agent.engine.mp_flow import Goal
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_event_screen import CLASSIC_LIMIT, LIMITS


class ContinueAfterMilestoneTests(unittest.TestCase):
    def test_default_still_enforces_milestone_cap_on_live_multiplayer(self):
        self.assertEqual(
            mp_goal_for_android("classic", live=True, cycle=None, pilot=None),
            (Goal(milestone=CLASSIC_LIMIT), False),
        )
        self.assertEqual(
            mp_goal_for_android("trial", live=True, cycle=None, pilot=None),
            (Goal(milestone=LIMITS[Event.TRIAL]), True),
        )
        self.assertEqual(
            mp_goal_for_android("weekend", live=True, cycle=None, pilot=None),
            (Goal(milestone=LIMITS[Event.WEEKEND]), True),
        )

    def test_opt_in_disables_milestone_cap_for_single_run_only(self):
        for event in ("classic", "trial", "weekend"):
            self.assertEqual(
                mp_goal_for_android(event, live=True, cycle=None, pilot=None, continue_after_milestone=True),
                (Goal(), False),
            )

    def test_basic_cycle_always_keeps_milestone_cap_even_if_flag_true(self):
        ordinary_cycle = SimpleNamespace(protected=False, preview=False)
        self.assertEqual(
            mp_goal_for_android("classic", live=True, cycle=ordinary_cycle, pilot=None, continue_after_milestone=True),
            (Goal(milestone=CLASSIC_LIMIT), False),
        )
        self.assertEqual(
            mp_goal_for_android("trial", live=True, cycle=ordinary_cycle, pilot=None, continue_after_milestone=True),
            (Goal(milestone=LIMITS[Event.TRIAL]), True),
        )

    def test_run_android_bridged_task_forwards_strict_opt_in_flag(self):
        captured: list[tuple[Goal, bool]] = []

        def fake_execute(context, root, **kwargs):
            captured.append((kwargs["goal"], kwargs["use_default_series_goal"]))
            return SimpleNamespace(
                ok=True,
                status_code="completed",
                terminal="round_limit",
                booked_rounds=1,
                booked_coins=2400,
                starts_sent=1,
                facts={},
                report=SimpleNamespace(status="finished", reason=""),
                port_error={},
            )

        session = SimpleNamespace(
            context=SimpleNamespace(basic_cycle=None, mp_single_trial=None),
            storage=SimpleNamespace(bundle_root=Path("."), data_root=Path(".")),
            _emit_log=lambda _msg: None,
        )

        with patch("ma9_agent.engine.bridge.execute_bridged_job", side_effect=fake_execute), \
             patch("ma9_agent.engine.bridge.format_android_mp_result", return_value="OK"):
            # Explicit bool True -> uncapped
            run_android_bridged_task(
                session, "multiplayer", {"event": "classic", "mode": "race", "continue_after_milestone": True},
                0.0, dict,
            )
            # Explicit stop_rule="none" -> uncapped
            run_android_bridged_task(
                session, "multiplayer", {"event": "classic", "mode": "race", "stop_rule": "none"},
                0.0, dict,
            )
            # Default / non-bool truthy string -> stays capped at CLASSIC_LIMIT
            run_android_bridged_task(
                session, "multiplayer", {"event": "classic", "mode": "race", "continue_after_milestone": "yes"},
                0.0, dict,
            )

        self.assertEqual(captured, [
            (Goal(), False),
            (Goal(), False),
            (Goal(milestone=CLASSIC_LIMIT), False),
        ])

    def test_no_inertia_swipe_uses_post_swipe_on_single_touch_accessibility_controller(self):
        from ma9_agent.mp_car_selection import no_inertia_swipe

        calls: list[tuple] = []

        class _Job:
            def __init__(self, ok=True):
                self.succeeded = ok

            def wait(self):
                return self

        class _A11yCtrl:
            supports_multitouch = False

            def post_swipe(self, x1, y1, x2, y2, duration_ms=400):
                calls.append(("post_swipe", x1, y1, x2, y2, duration_ms))
                return _Job(True)

            def post_touch_move(self, *args, **kwargs):
                raise AssertionError("single-touch accessibility controller must not use sliced touch_move")

        ctx = SimpleNamespace(tasker=SimpleNamespace(controller=_A11yCtrl(), stopping=False))
        self.assertTrue(no_inertia_swipe(ctx, 240, 360, 1020, 360, duration_ms=340, after_s=0.0, sleep=lambda _: None))
        self.assertEqual(calls, [("post_swipe", 240, 360, 1020, 360, 340)])


if __name__ == "__main__":
    unittest.main()
