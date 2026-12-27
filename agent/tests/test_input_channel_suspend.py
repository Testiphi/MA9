"""Unit tests for graceful input-channel disconnect suspension and zero-client-restart guard."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

from engine_kit import Rig, Screen, spec
from ma9_agent.android_host_ext import bind_bridge_runtime_hooks
from ma9_agent.engine.campaign import Campaign, Plan, Report, SystemClock
from ma9_agent.engine.chart import Budget, Chart, Engine, Finish, State, Wait
from ma9_agent.engine.cycle_bridge import map_bridge_stop_code
from ma9_agent.engine.dashboard_diag import human_stop_advice
from ma9_agent.engine.gateway import Stopped
from ma9_agent.engine.host import Host
from ma9_agent.engine.input_guard import (
    INPUT_DISCONNECTED_PROMPT,
    InputChannelGuard,
    is_input_channel_ready,
    make_host_clock,
)
from ma9_agent.engine.recovery import HARD, LADDERS, Fault, FaultError, Recovery, Step

ROOT = Path(__file__).resolve().parents[2]
EPOCH = 1_700_000_000.0


class InputChannelSuspendTests(unittest.TestCase):
    def test_recovery_ladder_for_fault_input_never_restarts_client(self) -> None:
        self.assertIn(Fault.INPUT, LADDERS)
        self.assertIn(Fault.INPUT, HARD)
        self.assertNotIn(Step.RESTART, [r.step for r in LADDERS[Fault.INPUT]])
        for open_start in (False, True):
            for finished_start in (False, True):
                rec = Recovery()
                plan = rec.plan(
                    "series.trial",
                    Fault.INPUT,
                    EPOCH,
                    open_start=open_start,
                    finished_start=finished_start,
                )
                self.assertEqual(plan.step, Step.HALT, (open_start, finished_start))

    def test_input_guard_suspends_freezes_monotonic_clock_and_resumes_on_reconnect(self) -> None:
        wall = [100.0]
        ready = [False]
        events: list[tuple[str, dict]] = []
        gui_logs: list[str] = []
        resumed_callbacks: list[bool] = []

        def fake_sleep(dt: float) -> None:
            wall[0] += dt
            if wall[0] >= 160.0:
                ready[0] = True

        ctx = SimpleNamespace(
            input_ready_fn=lambda: ready[0],
            emit_gui_log=gui_logs.append,
        )
        clock = SystemClock(
            stopping=lambda: False,
            raw_monotonic=lambda: wall[0],
            raw_wall=lambda: wall[0],
            raw_sleep=fake_sleep,
        )
        guard = InputChannelGuard(
            ctx,
            clock,
            journal=lambda ev, **kw: events.append((ev, kw)),
            on_resume=lambda: resumed_callbacks.append(True),
            timeout_s=300.0,
            poll_s=10.0,
            wait_sleep=fake_sleep,
            wall_monotonic=lambda: wall[0],
        )

        t_before = clock.monotonic()
        self.assertTrue(guard.ensure_ready())
        t_after = clock.monotonic()

        # 60s of real wait passed, yet engine monotonic clock stayed frozen (0 budget burned!).
        self.assertGreaterEqual(wall[0] - 100.0, 60.0)
        self.assertAlmostEqual(t_after, t_before, places=6)
        self.assertEqual(resumed_callbacks, [True])
        self.assertEqual([ev for ev, _ in events], ["input_suspended", "input_resumed"])
        self.assertEqual(events[0][1]["message"], INPUT_DISCONNECTED_PROMPT)
        self.assertTrue(any(INPUT_DISCONNECTED_PROMPT in ln for ln in gui_logs))

    def test_host_pause_that_ends_before_the_guard_still_invalidates_page_hints(self) -> None:
        external = [0.0]
        callbacks = []
        context = SimpleNamespace(input_ready_fn=lambda: True)
        clock = SystemClock(stopping=lambda: False, suspended_seconds=lambda: external[0])
        guard = InputChannelGuard(context, clock, on_resume=lambda: callbacks.append(True))
        self.assertTrue(guard.ensure_ready())
        self.assertEqual(callbacks, [])

        external[0] = 30.0
        self.assertTrue(guard.ensure_ready())
        self.assertTrue(guard.ensure_ready())
        self.assertEqual(callbacks, [True])

    def test_no_double_subtraction_when_external_suspended_tracks_same_60s_disconnect(self) -> None:
        """Android bridge + InputChannelGuard sharing a 60s suspend must NOT freeze clock after recovery."""
        for label, ext_ratio in (("full_overlap", 1.0), ("partial_overlap", 0.7)):
            with self.subTest(label=label):
                wall = [200.0]
                ext_suspended = [0.0]
                ready = [False]

                def fake_sleep(dt: float) -> None:
                    wall[0] += dt
                    if not ready[0]:
                        ext_suspended[0] += dt * ext_ratio
                    if wall[0] >= 260.0:
                        ready[0] = True

                ctx = SimpleNamespace(
                    input_ready_fn=lambda: ready[0],
                    suspended_seconds_fn=lambda: ext_suspended[0],
                )
                clock = SystemClock(
                    stopping=lambda: False,
                    suspended_seconds=ctx.suspended_seconds_fn,
                    raw_monotonic=lambda: wall[0],
                    raw_wall=lambda: wall[0],
                    raw_sleep=fake_sleep,
                )
                guard = InputChannelGuard(
                    ctx,
                    clock,
                    timeout_s=300.0,
                    poll_s=10.0,
                    wait_sleep=fake_sleep,
                    wall_monotonic=lambda: wall[0],
                )

                t0 = clock.monotonic()
                self.assertTrue(guard.ensure_ready())
                self.assertAlmostEqual(clock.monotonic(), t0, places=6)

                # Immediately after reconnect, +1.0s wall time advances monotonic() by EXACTLY +1.0s!
                wall[0] += 1.0
                self.assertAlmostEqual(clock.monotonic(), t0 + 1.0, places=6)

                # And clock.sleep(1.0) finishes in exactly 1.0s of raw wall time (never W + 1s).
                raw_before_sleep = wall[0]
                clock.sleep(1.0)
                self.assertAlmostEqual(wall[0] - raw_before_sleep, 1.0, places=6)

        # Also verify the real Android path where pause_wait_fn blocks synchronously for 60s
        # while EmergencyStopBus accumulates ext_suspended += 60s and recovers ready=True.
        wall = [300.0]
        ext = [0.0]
        ready = [False]

        def host_pause_wait() -> bool:
            if not ready[0]:
                wall[0] += 60.0
                ext[0] += 60.0
                ready[0] = True
            return False

        ctx = SimpleNamespace(
            input_ready_fn=lambda: ready[0],
            pause_wait_fn=host_pause_wait,
            suspended_seconds_fn=lambda: ext[0],
        )
        clk = SystemClock(
            stopping=lambda: False,
            pause_wait=host_pause_wait,
            suspended_seconds=ctx.suspended_seconds_fn,
            raw_monotonic=lambda: wall[0],
            raw_wall=lambda: wall[0],
            raw_sleep=lambda dt: wall.__setitem__(0, wall[0] + dt),
        )
        guard = InputChannelGuard(ctx, clk, timeout_s=300.0, poll_s=1.0, wall_monotonic=lambda: wall[0])
        t0 = clk.monotonic()
        self.assertTrue(guard.ensure_ready())
        self.assertAlmostEqual(clk.monotonic(), t0, places=6)
        wall[0] += 1.0
        self.assertAlmostEqual(clk.monotonic(), t0 + 1.0, places=6)

    def test_input_guard_timeout_halts_campaign_with_zero_client_restarts(self) -> None:
        wall = [500.0]
        events: list[tuple[str, dict]] = []
        restarts: list[bool] = []

        def fake_sleep(dt: float) -> None:
            wall[0] += dt

        clock = SystemClock(
            stopping=lambda: False,
            raw_monotonic=lambda: wall[0],
            raw_wall=lambda: wall[0],
            raw_sleep=fake_sleep,
        )
        ctx = SimpleNamespace(input_ready_fn=lambda: False)
        guard = InputChannelGuard(
            ctx,
            clock,
            journal=lambda ev, **kw: events.append((ev, kw)),
            timeout_s=30.0,
            poll_s=5.0,
            wait_sleep=fake_sleep,
            wall_monotonic=lambda: wall[0],
        )

        rig = Rig([spec("home")], lambda: Screen("home"))
        self.addCleanup(rig.close)
        # Attach our guard directly into a Chart/Engine run driven by Campaign.
        chart = Chart(
            "demo",
            "wait_home",
            states={
                "wait_home": State(
                    "wait_home",
                    on={"home": lambda run, now: (guard.ensure_ready() and Finish("goal")) or Wait()},
                    budget=Budget(seconds=20.0, polls=10),
                ),
            },
        )
        engine = Engine(chart, rig.gateway, clock, journal=rig.journal)

        class Job:
            name = "series.trial"

            def run(self):
                return engine.run(self.name)

        campaign = Campaign(
            [Plan(Job())],
            rig.ledger,
            clock,
            rig.folder / "board.json",
            restart=lambda: restarts.append(True) or True,
            stopping=lambda: False,
            journal=rig.journal,
        )
        report = campaign.run(seconds=600.0)

        self.assertEqual(report.status, "halted")
        self.assertEqual(report.reason, "input: input_channel_timeout")
        self.assertEqual(restarts, [])
        self.assertEqual([ev for ev, _ in events], ["input_suspended", "input_suspend_timeout"])
        self.assertFalse(any(ev == "client_restart" for ev, _ in rig.events))

    def test_input_guard_raises_stopped_when_user_cancels_during_wait(self) -> None:
        wall = [0.0]
        stop = [False]

        def fake_sleep(dt: float) -> None:
            wall[0] += dt
            if wall[0] >= 1.0:
                stop[0] = True

        clock = SystemClock(stopping=lambda: stop[0], raw_monotonic=lambda: wall[0], raw_sleep=fake_sleep)
        guard = InputChannelGuard(
            SimpleNamespace(input_ready_fn=lambda: False),
            clock,
            timeout_s=300.0,
            poll_s=0.5,
            wait_sleep=fake_sleep,
            wall_monotonic=lambda: wall[0],
        )
        with self.assertRaises(Stopped):
            guard.ensure_ready()

    def test_host_restart_strictly_refuses_game_restart_when_input_offline(self) -> None:
        with TemporaryDirectory() as td:
            root = Path(td)
            ready = [False]
            ctx = SimpleNamespace(
                tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(post_shell=lambda *a: None)),
                input_ready_fn=lambda: ready[0],
            )
            host = Host(ctx, ROOT, folder=root / "engine", modes=("series.trial",))
            self.assertFalse(is_input_channel_ready(ctx))

            with mock.patch("ma9_agent.game_client.restart_current") as m_restart, \
                 mock.patch("ma9_agent.game_client.wake") as m_wake:
                self.assertFalse(host.restart())
                m_restart.assert_not_called()
                m_wake.assert_not_called()

            journal_lines = (root / "engine/journal.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertTrue(any('"client_restart"' in ln and '"input_disconnected"' in ln for ln in journal_lines))

    def test_bind_bridge_runtime_hooks_and_suspended_clock_integration(self) -> None:
        ready = [True]
        suspended_ms = [0]
        bridge = SimpleNamespace(
            isInputReady=lambda: ready[0],
            getSuspendedMillis=lambda: suspended_ms[0],
            inspectCurrentGame=lambda: "com.aligames.kuang.kybc.huawei",
        )
        session = SimpleNamespace(context=SimpleNamespace(port=SimpleNamespace(_pause_wait_fn=lambda: False)))
        bind_bridge_runtime_hooks(session, bridge, "multiplayer", ("multiplayer", "daily_loot"))

        self.assertTrue(is_input_channel_ready(session.context))
        ready[0] = False
        self.assertFalse(is_input_channel_ready(session.context))
        self.assertEqual(session.context.daily_game_port.inspect(), "com.aligames.kuang.kybc.huawei")
        self.assertFalse(hasattr(session.context.daily_game_port, "close"))
        self.assertFalse(hasattr(session.context.daily_game_port, "reopen"))

        # Clock subtracts Kotlin suspended milliseconds cleanly
        raw_t = [100.0]
        clk = make_host_clock(session.context, lambda: False)
        clk._raw_monotonic = lambda: raw_t[0]
        t0 = clk.monotonic()
        raw_t[0] = 145.0
        suspended_ms[0] = 45_000
        self.assertAlmostEqual(clk.monotonic(), t0, places=6)

    def test_bridge_stop_code_and_dashboard_advice_for_input_disconnect(self) -> None:
        ok, code = map_bridge_stop_code(
            Report("halted", "input: input_channel_timeout", {}),
            terminal="",
            booked_rounds=0,
            preview=False,
            max_rounds=1,
        )
        self.assertFalse(ok)
        self.assertEqual(code, "input_channel_disconnected")

        level, reason_zh, next_zh = human_stop_advice(code, "input")
        self.assertEqual(level, "出现异常")
        self.assertEqual(reason_zh, INPUT_DISCONNECTED_PROMPT)
        self.assertIn("无障碍", next_zh)


if __name__ == "__main__":
    unittest.main()
