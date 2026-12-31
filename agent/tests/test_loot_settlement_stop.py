"""Run the real loot chart, ledger, scheduler and Android adapter against virtual screens."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from engine_kit import FIGURES, Rig, Screen, car, spec
from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.engine.bridge import execute_bridged_job, run_android_bridged_task
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.evidence import Car
from ma9_agent.engine.loot_cycle_bridge import make_loot_progress_hook
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.engine.recovery import Fault, FaultError


class LootSettlementStopTests(unittest.TestCase):
    def setUp(self):
        pages = DEFAULT_REGISTRY.catalog_for(("daily.loot",)).pages.values()
        self.rig = Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages], self.screen, self.tap)
        self.addCleanup(self.rig.close)
        self.rig.stopping = lambda: False
        self.rig.start_tap_wrapper = None
        self.rig.restart = Mock(return_value=False)
        self.page = "loot_hub"
        self.number = 0
        self.fail_at = None
        self.wallet = (500, 10000)
        self.receipt = dict(passive_blue=28, passive_coins=88000)
        self.reward_ack = True
        self.reward_delta = (28, 88000)
        self.callbacks = []
        self.session = NS(context=NS(), storage=NS(bundle_root=self.rig.folder, data_root=self.rig.folder),
                          _emit_log=lambda _: None, _loot_progress_fn=lambda *args: self.callbacks.append(args))
        self.port = NS(route_info={}, last_error_facts={}, choose=self.choose, drive=self.drive)
        for target, value in (("ma9_agent.engine.bridge.Host", self.rig),
                              ("ma9_agent.engine.loot_host.LootHost", self.port),
                              ("ma9_agent.runtime_config.load_resolved_strategies", {})):
            replacement = patch(target, return_value=value)
            replacement.start()
            self.addCleanup(replacement.stop)

    def screen(self):
        if self.page == "loot_hub":
            facts = dict(nav_node="daily.loot_hub", blue_tokens=self.wallet[0], coins=self.wallet[1])
            if self.rig.ledger.in_flight and self.fail_at == self.number:
                facts.pop("coins")  # The result exists but a banner masks the post-race coins.
            return Screen(self.page, facts, buttons=("比赛#选车",))
        if self.page == "detail":
            return car(self.wallet, buttons=("开始#发车",), price=0, zero_ticket_verified=True)
        if self.page == "rewards":
            return Screen(self.page, dict(coins_earned=4200, race_time=f"00:31.00{self.number}"), ("继续",))
        if self.page == "receipt":
            return Screen(self.page, self.receipt, ("继续",))
        return Screen(self.page)

    def tap(self, x, y):
        if self.page == "loot_hub":
            self.page = "loot_garage"
        elif self.page == "detail":
            self.number += 1
            self.page = "race"
        elif self.page == "rewards" and self.number == 1 and self.receipt is not None:
            self.page = "receipt"
        elif self.page in ("rewards", "receipt"):
            received = self.page == "receipt"
            blue, coins = self.reward_delta if self.number == 1 else (0, 0)
            self.wallet = (self.wallet[0] + blue, self.wallet[1] + 4200 + coins)
            self.page = "loot_hub"
            return self.reward_ack if received else True
        return True

    def choose(self, run):
        self.page = "detail"
        return PickerResult(PickerStatus.READY, car=Car(FIGURES, 3229, 3, 3))

    def drive(self, entered, *, joining):
        entered()
        self.page = "rewards"
        return Drive.FINISHED

    def run_task(self, rounds):
        return run_android_bridged_task(self.session, "daily_loot", dict(mode="race", rounds=rounds),
                                        0., AndroidTaskResult)

    def test_blank_menu_before_blueprint_receipt_does_not_end_last_round(self):
        def delayed_receipt():
            if self.page == "receipt" and not flashed:
                flashed.append(True)
                return Screen("menu")
            return self.screen()

        flashed = []
        self.rig.screen = delayed_receipt
        self.receipt = {}
        self.reward_delta = (0, 0)
        result = self.run_task(1)
        self.assertTrue(result.ok)
        self.assertEqual((flashed, self.page), ([True], "loot_hub"))
        self.assertEqual(self.rig.ledger.income()["daily.loot"], (1, 4200))

    def test_missing_wallet_is_counted_without_inventing_the_race_amount(self):
        self.fail_at = 1
        result = self.run_task(2)
        self.assertEqual((result.ok, result.status), (True, "completed"))
        self.assertEqual(self.number, 2)
        self.assertEqual([v[1:3] for v in self.callbacks], [(1, 0), (2, 4200)])
        self.assertEqual(result.report["unknown_coin_rounds"], 1)
        self.assertFalse(result.report["race_in_flight"])
        self.assertIsNone(self.rig.ledger.entries[1].facts["coins"])
        self.assert_snapshot(result)
        self.rig.restart.assert_not_called()

    def test_missing_middle_amount_does_not_break_the_last_callback(self):
        self.fail_at = 2
        result = self.run_task(3)
        self.assertEqual(self.number, 3)
        self.assertTrue(result.ok)
        self.assertEqual(self.rig.ledger.income()["daily.loot"], (3, 8400))
        self.assertEqual([v[1:3] for v in self.callbacks], [(1, 4200), (2, 4200), (3, 8400)])
        self.assert_snapshot(result)
        self.rig.restart.assert_not_called()

    def test_unbounded_continues_to_deadline_through_missing_stats(self):
        self.fail_at = 1
        summary = execute_bridged_job(self.session.context, self.rig.folder, mode_key="daily.loot",
                                      module_label="车辆战利品", preview=False, max_rounds=None, hours=.1)
        self.assertEqual(summary.report.status, "deadline")
        self.assertEqual(summary.starts_sent, summary.booked_rounds)
        self.assertGreater(summary.booked_rounds, 2)
        self.rig.restart.assert_not_called()

    def test_two_confirmed_rounds_count_only_race_coins(self):
        result = self.run_task(2)
        self.assertEqual((result.ok, result.status), (True, "completed"), result)
        self.assertEqual(self.number, 2)
        self.assertEqual([e.phase for e in self.rig.ledger.entries.values()], ["booked", "booked"])
        self.assertEqual(result.report["balance_after"], [528, 106400])
        self.assertEqual([row[1:3] for row in self.callbacks], [(1, 4200), (2, 8400)])
        self.assertEqual(self.callbacks[0][0], self.callbacks[1][0])
        self.assert_snapshot(result)
        journal = [(row["session"], row["rounds_settled"], row["coins_earned"], row["coins_per_hour"])
                   for event, row in self.rig.events if event == "loot_progress"]
        self.assertEqual(journal, self.callbacks)
        self.assertEqual(self.rig.ledger.entries[1].facts["passive_awards"], [28, 88000])
        self.assertEqual(self.rig.ledger.entries[2].facts["passive_awards"], [0, 0])

    def assert_rejected_reward(self):
        result = self.run_task(2)
        self.assertTrue(result.ok)
        self.assertEqual(self.number, 2)
        self.assertIsNone(self.rig.ledger.entries[1].facts["coins"])
        self.assertEqual([v[1:3] for v in self.callbacks], [(1, 0), (2, 4200)])
        self.assertFalse(self.rig.ledger.in_flight)

    def assert_only_race_coins(self):
        result = self.run_task(2)
        self.assertTrue(result.ok)
        self.assertEqual(self.number, 2)
        self.assertEqual([entry[1:3] for entry in self.callbacks], [(1, 4200), (2, 8400)])
        self.assertEqual(result.report["coins_earned"], 8400)
        self.assertEqual(self.rig.ledger.entries[1].facts["net"], 4200 + self.reward_delta[1])

    def test_displayed_pack_amount_is_informational(self):
        self.reward_delta = 27, 88000
        self.assert_only_race_coins()

    def test_extra_tokens_are_not_race_coins(self):
        self.receipt = None
        self.assert_only_race_coins()

    def test_coin_pack_difference_does_not_block_verified_race(self):
        self.reward_delta = 28, 87999
        self.assert_only_race_coins()

    def test_unconfirmed_tap_cannot_authorize_wallet_increase(self):
        self.reward_ack = False
        self.assert_rejected_reward()

    def test_unconfirmed_tap_and_no_award_cannot_hide_a_missing_pack(self):
        self.reward_ack = False
        self.reward_delta = 0, 0
        self.assert_rejected_reward()

    def test_additional_coins_never_inflate_the_race_result(self):
        self.reward_delta = 28, 165776
        result = self.run_task(1)
        self.assertTrue(result.ok)
        self.assertEqual(result.report["coins_earned"], 4200)
        self.assertEqual(self.rig.ledger.entries[1].facts["net"], 169976)

    def assert_snapshot(self, result):
        report = result.report
        self.assertIs(type(report["coins_per_hour"]), int)
        self.assertEqual((report["sessions"][0], report["rounds_settled"], report["coins_earned"],
                          report["coins_per_hour"]), self.callbacks[-1])

    def test_rejected_callback_halts_after_booking_without_restarting_or_resending(self):
        self.session._loot_progress_fn = Mock(side_effect=FaultError(Fault.TRANSIENT, "callback rejected"))
        result = self.run_task(2)
        self.assertEqual((result.ok, result.status), (False, "safety_stopped"))
        self.assertEqual(self.number, 1)
        self.assertEqual((result.report["rounds_settled"], result.report["coins_earned"]), (1, 4200))
        self.assertFalse(any(event == "loot_progress" for event, _ in self.rig.events))
        self.rig.restart.assert_not_called()

    def test_unknown_income_stays_unknown_on_the_next_invocation(self):
        self.fail_at = 1
        self.assertTrue(self.run_task(2).ok)
        result = self.run_task(2)
        self.assertEqual((result.ok, result.status), (True, "completed"))
        self.assertEqual([e.phase for e in self.rig.ledger.entries.values()],
                         ["booked"] * 4)
        self.assertEqual(result.report["starts_sent"], 2)
        self.assert_snapshot(result)

    def test_history_does_not_override_current_in_flight_state(self):
        ledger = self.rig.ledger
        permit = ledger.reserve("daily.loot", session="old", before=self.wallet)
        ledger.arm(permit)
        ledger.advance("unresolved")
        with self.assertRaisesRegex(RuntimeError, "尚未核对结算"):
            self.run_task(2)
        self.assertEqual(self.rig.taps, [])
        ledger.release(permit.entry.id, reason="fixture")
        result = self.run_task(2)
        self.assertTrue(result.ok)
        self.assertFalse(result.report["race_in_flight"])

    def test_missing_race_coins_never_credits_wallet_delta(self):
        notify, meta = make_loot_progress_hook(session_id="s", on_progress=self.session._loot_progress_fn)
        notify(dict(before=[500, 10000], after=[528, 102200], coins=None))
        self.assertEqual((meta["settled"], meta["earned"], meta["unknown_coin_rounds"]), (1, 0, 1))
        self.assertEqual(self.callbacks[0][1:3], (1, 0))
