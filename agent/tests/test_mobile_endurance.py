"""Offline Android endurance checks. No game input, real player config or network."""
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from ma9_agent import android_host, daily_loot
from ma9_agent.account_conflict import AccountConflictInterruption
from ma9_agent.android_host import AndroidHostSession
from ma9_agent.daily_loot import Loot


class MobileEnduranceTests(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.bundle, self.data = self.root / "bundle", self.root / "data"
        for name in ("generated/vehicle_catalog.json", "generated/all_261_strategies_v2.json",
                     "generated/td_progress_digits.npz", "sources/cn_max_rank_catalog.csv"):
            path = self.bundle / "data" / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
        self.time = 1000
        self.starts = []
        self.wallet = (300, 50000)
        self.logs = []
        self.credits = []
        self.session = AndroidHostSession(self.bundle, self.data, supports_multitouch=True,
                                          log_fn=self.logs.append,
                                          loot_progress_fn=lambda *values: self.credits.append(values))
        self.clock = SimpleNamespace(monotonic=lambda: self.time, sleep=lambda _: None)
        for module in (android_host, daily_loot):
            stack.enter_context(patch.object(module, "time", self.clock))
        stack.enter_context(redirect_stdout(io.StringIO()))
        self.reconnect = stack.enter_context(patch.object(
            android_host, "handle_account_conflict_reconnect", return_value=(True, "reconnected")))
        stack.enter_context(patch("ma9_agent.webhook_notifier.notify_periodic_if_due"))
        stack.enter_context(patch("ma9_agent.car_slots.choose_hint", return_value=None))
        stack.enter_context(patch("ma9_agent.player_workflow.stage"))
        frame = np.zeros((802, 1280, 3), np.uint8)

        def tap(_, x, y, why):
            self.assertEqual((x, y, why), (1060, 732, "start zero tickets"))
            self.starts.append(self.time)

        def drive(s, _):
            s.start_race()
            self.time += 9
            return True

        def settle(s, before):
            self.assertEqual(before, self.wallet)
            self.wallet = (before[0], before[1] + 4200)
            return s.stable_hub_balance(before)

        self.drive = drive
        self.settle = settle
        for name, value in dict(read=lambda s, *_: setattr(s, "frame", frame),
                                guard=lambda s: None, garage=lambda s: None, hub=lambda s: True,
                                amounts=lambda s: self.wallet, verify=lambda *_: 4,
                                choose=lambda s, order: order[0], drive=drive, settle=settle, tap=tap,
                                navigate=lambda *args, **kwargs: None, prepare_tracks=lambda s: None,
                                save=lambda s: None).items():
            stack.enter_context(patch.object(Loot, name, value))

    def run_loot(self, rounds=1, **params):
        return self.session.run_task("daily_loot", dict(
            mode="race", rounds=rounds, account_conflict_policy="immediate",
            use_state_engine=False, **params))

    def test_two_hours_bounded_by_monotonic_time(self):
        result = self.run_loot(-1, budget_minutes=120)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.elapsed_s, 7200)
        self.assertEqual(len(self.starts), 800)
        self.assertEqual(result.report["rounds_settled"], 800)
        self.assertEqual(result.report["coins_earned"], 3360000)
        self.assertEqual(len(self.credits), 800)
        self.assertEqual(self.credits[-1], (result.report["sessions"][0], 800, 3360000, 1680000))
        self.assertEqual(result.report["coins_per_hour"], self.credits[-1][-1])
        self.assertFalse(result.report["race_in_flight"])
        self.assertEqual(result.report["balance_after"], self.wallet)
        self.assertIn("时限", result.report["limit_reason"])
        run, = (self.data / "debug/android_runs").glob("*.json")
        self.assertEqual(json.loads(run.read_text("utf8"))["report"]["balance_before"], [300, 50000])
        log, = (self.data / "debug/daily_loot").glob("*/events.jsonl")
        records = [json.loads(line) for line in log.read_text("utf8").splitlines()]
        self.assertEqual(sum(r["event"] == "settled" for r in records), 800)
        self.assertEqual(records[-1]["event"], "queue_handoff")
        self.assertFalse((self.bundle / "debug").exists())

    def test_pre_start_reconnect_retains_budget_counts_and_wallet(self):
        first = [True]
        def choose(s, order):
            if len(self.starts) == 1 and first:
                first.pop()
                self.time += 887
                raise AccountConflictInterruption("concurrent_login")
            return order[0]
        def online(*args, **kw):
            kw["on_stable_wallet"](self.wallet)
            return True, "already_online"

        self.reconnect.side_effect = online
        with patch.object(Loot, "choose", choose):
            result = self.run_loot(5, budget_minutes=15)
        self.reconnect.assert_called_once()
        self.assertEqual(self.starts, [1000, 1896])
        self.assertEqual(result.elapsed_s, 905)
        self.assertEqual(result.report["rounds_requested"], 5)
        self.assertEqual(result.report["rounds_settled"], 2)
        self.assertEqual(result.report["coins_earned"], 8400)
        self.assertEqual(len(set(result.report["sessions"])), 2)
        session = result.report["sessions"][0]
        self.assertEqual(self.credits, [(session, 1, 4200, 1680000), (session, 2, 8400, round(3600*8400/905))])
        self.assertTrue(any("完成 2 局，累计 8400 金币" in line for line in self.logs))
        self.assertEqual(sum("完成 1 局，累计" in line for line in self.logs), 1)
        self.assertEqual(result.report["conflict_detections"], 1)
        self.assertEqual(result.status, "completed")

    def test_reconnect_longer_than_budget_never_reopens_the_event(self):
        def offline(*args, **kw):
            self.time += 1800
            kw["on_stable_wallet"](self.wallet)
            return True, "reconnected"

        self.reconnect.side_effect = offline
        with patch.object(Loot, "read", side_effect=AccountConflictInterruption("concurrent_login")) as read:
            result = self.session.run_task("daily_loot", dict(mode="race", rounds=2,
                account_conflict_policy="30m", budget_minutes=15, skip_cooldown=True,
                use_state_engine=False))
        self.reconnect.assert_called_once()
        read.assert_called_once()
        self.assertTrue(result.ok)
        self.assertEqual((result.status, result.elapsed_s), ("skipped", 1800))
        self.assertEqual(result.report["rounds_settled"], 0)
        self.assertEqual(result.report["conflict_detections"], 1)
        self.assertIn("时限", result.report["limit_reason"])
        self.assertEqual(self.starts, [])
        self.assertEqual(self.credits, [])
        records = []
        for folder in result.report["sessions"]:
            raw = (self.data / "debug/daily_loot" / folder / "events.jsonl").read_text("utf8")
            records.append([json.loads(line)["event"] for line in raw.splitlines()])
        self.assertEqual(records, [["stopped"], ["start_budget_reached", "queue_handoff"]])

    def test_reconnect_never_repeats_in_flight_race(self):
        def settle(s, before):
            if len(self.starts) == 2:
                raise AccountConflictInterruption("concurrent_login")
            return self.settle(s, before)
        with patch.object(Loot, "settle", settle):
            result = self.run_loot(-1, budget_minutes=15)
        self.reconnect.assert_called_once()
        self.assertEqual(result.status, "safety_stopped")
        self.assertEqual(len(self.starts), 2)
        self.assertEqual(result.report["rounds_settled"], 1)
        self.assertEqual(result.report["coins_earned"], 4200)
        self.assertTrue(result.report["race_in_flight"])
        self.assertEqual(len(self.credits), 1)
        self.assertEqual(self.credits[0][1:3], (1, 4200))

    def test_invalid_payout_is_not_counted_but_does_not_strand_a_finished_race(self):
        def malicious(s, before):
            return before[0], before[1]+20001
        with patch.object(Loot, "settle", malicious):
            result = self.run_loot(2)
        self.assertTrue(result.ok, result.summary)
        self.assertFalse(result.report["race_in_flight"])
        self.assertEqual(result.report["coins_earned"], 0)
        self.assertEqual(result.report["rounds_settled"], 2)
        self.assertEqual(len(self.starts), 2)

    def test_confirmation_sink_failure_never_replays_a_confirmed_race(self):
        def failed(*_):
            raise RuntimeError("stats_failed")
        self.session._loot_progress_fn = failed
        result = self.run_loot(2)
        self.assertFalse(result.ok)
        self.assertEqual(result.report["rounds_settled"], 1)
        self.assertEqual(result.report["coins_earned"], 4200)
        self.assertFalse(result.report["race_in_flight"])
        self.assertEqual(len(self.starts), 1)

    def test_attempt_may_have_reached_device_when_input_throws(self):
        with patch.object(Loot, "tap", side_effect=AccountConflictInterruption("concurrent_login")) as tap:
            result = self.run_loot(3)
        tap.assert_called_once()
        self.assertEqual(result.status, "safety_stopped")
        self.assertTrue(result.report["race_in_flight"])
        self.assertEqual(result.report["rounds_settled"], 0)
        self.assertFalse(self.credits)

    def test_verified_reconnect_excludes_offline_spending_and_wait_time(self):
        def choose(s, order):
            if len(self.starts) == 1 and not self.reconnect.called:
                raise AccountConflictInterruption("concurrent_login")
            return order[0]

        def offline(*args, **kw):
            self.time += 1800
            self.wallet = (220, 1000)
            kw["on_stable_wallet"](self.wallet)
            return True, "reconnected"

        self.reconnect.side_effect = offline
        with patch.object(Loot, "choose", choose):
            result = self.run_loot(2)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(self.starts, [1000, 2809])
        self.assertEqual(result.report["coins_earned"], 8400)
        self.assertEqual(result.report["balance_after"], (220, 5200))
        self.assertEqual(result.report["coins_per_hour"], 1680000)
        self.assertEqual(result.report["wallet_rebases"], [dict(wallet=(220, 1000), offline_seconds=1800)])

    def _optional_reconnect_sample(self, copies):
        def choose(s, order):
            if not self.reconnect.called:
                raise AccountConflictInterruption("concurrent_login")
            return order[0]

        def online(*args, **kw):
            for _ in range(copies):
                kw["on_stable_wallet"](self.wallet)
            return True, "already_online"

        self.reconnect.side_effect = online
        with patch.object(Loot, "choose", choose):
            result = self.run_loot(2)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(self.starts), 2)
        self.assertEqual(len(self.credits), 2)
        self.assertEqual(len(result.report.get("wallet_rebases", [])), int(bool(copies)))

    def test_clean_reconnect_does_not_require_a_wallet(self):
        self._optional_reconnect_sample(0)

    def test_duplicate_wallet_callbacks_set_just_one_baseline(self):
        self._optional_reconnect_sample(2)

    def test_missing_reconnect_wallet_retains_budget_and_starts_only_the_remaining_round(self):
        first = [True]
        def choose(s, order):
            if len(self.starts) == 1 and first:
                first.pop()
                self.wallet = (299, self.wallet[1])
                raise AccountConflictInterruption("concurrent_login")
            return order[0]
        with patch.object(Loot, "choose", choose):
            result = self.run_loot(2)
        self.reconnect.assert_called_once()
        self.assertEqual(len(self.starts), 2)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.report["rounds_settled"], 2)

    def test_report_io_failure_halts_queue_and_invalid_rounds_do_not_start(self):
        for rounds in (True, "3", 0, 1000, -2):
            self.assertFalse(self.run_loot(rounds).ok)
        self.assertEqual(self.starts, [])
        with patch.object(self.session, "_save_run_report", return_value=None):
            result = self.run_loot()
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "report_write_failed")
        self.assertEqual(result.report["rounds_settled"], 1)
