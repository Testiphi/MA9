"""Offline contract between the Android task, scheduler, launch ledger and wallet."""
from types import SimpleNamespace as NS
from unittest.mock import patch
import unittest

from engine_kit import FIGURES, Rig, Screen, car, spec
from ma9_agent.engine import bridge, ledger
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.evidence import Car
from ma9_agent.engine.loot_cycle_bridge import run_android_loot_task
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive


class ScriptedLoot:
    """Probe the real chart, scheduler, ledger and final adapter with a simulated device and route."""

    def __init__(self, settlements, *, price=0, threat="", first_award=None):
        self.settlements = settlements
        self.price = price
        self.threat = threat
        self.first_award = first_award
        self.page = "loot_hub"
        self.wallet = 905, 16000
        self.launches = 0
        self.route_info = {}
        self.progress = []
        pages = DEFAULT_REGISTRY.catalog_for(("daily.loot",)).pages
        self.rig = Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()],
                       self.screen, self.tap)

    def screen(self):
        if self.launches and not self.rig.ledger.in_flight and None in self.wallet:
            # The next attempt would now see a readable wallet. It must never get that far.
            self.wallet = 905, 16400
        wallet = dict(zip(("blue_tokens", "coins"), self.wallet))
        if self.page == "loot_hub":
            return Screen("loot_hub", dict(wallet, nav_node="daily.loot_hub"), buttons=("比赛#选车", "返回"))
        if self.page == "loot_garage":
            return Screen("loot_garage", dict(wallet, nav_node="loot.garage"), buttons=("返回",))
        if self.page == "detail":
            return car(self.wallet, *([self.threat] if self.threat else []), buttons=("开始#发车",),
                       price=self.price, zero_ticket_verified=self.price == 0)
        if self.page == "rewards":
            return Screen("rewards", dict(coins_earned=400, race_time=f"00:3{self.launches % 10}.000"), buttons=("继续",))
        if self.page == "receipt":
            return Screen("receipt", self.first_award, buttons=("继续",))
        raise AssertionError(self.page)

    def choose(self, run):
        self.page = "detail"
        return PickerResult(PickerStatus.READY, "selected_ready", car=Car(FIGURES, 3229, 3, 3))

    def tap(self, *_):
        if self.page == "loot_hub":
            self.page = "loot_garage"
        elif self.page == "detail":
            self.launches += 1
        elif self.page == "rewards" and self.launches == 1 and self.first_award:
            self.page = "receipt"
        elif self.page in ("receipt", "rewards"):
            self.wallet = self.settlements[self.launches - 1]
            self.page = "loot_hub"
        else:
            raise AssertionError(self.page)
        return True

    def drive(self, entered, *, joining):
        entered()
        self.page = "rewards"
        return Drive.FINISHED

    def execute(self):
        rig = self.rig
        root = rig.folder
        session = NS(context=NS(), storage=NS(data_root=root, bundle_root=root), _emit_log=lambda *_: None,
                     _loot_progress_fn=lambda *args: self.progress.append(args))
        host = NS(gateway=rig.gateway, ledger=rig.ledger, clock=rig.clock, folder=root, journal=rig.journal,
                  restart=lambda: False, stopping=lambda: False, start_tap_wrapper=None)
        with (patch.object(bridge, "Host", return_value=host),
              patch("ma9_agent.runtime_config.load_resolved_strategies", return_value={}),
              patch("ma9_agent.engine.loot_host.LootHost", return_value=self)):
            return run_android_loot_task(session, dict(mode="race", rounds=len(self.settlements)), 0, "stop",
                                         bridge.execute_bridged_job, lambda *args: args)


class LootAccountingPathTests(unittest.TestCase):
    def script(self, *wallets, **changes):
        script = ScriptedLoot(wallets, **changes)
        self.addCleanup(script.rig.close)
        return script

    def test_fifty_rounds_reach_the_last_settlement_and_progress_line(self):
        from ma9_agent.android_host import _EngineProgressReporter

        script = self.script(*[(905, 16000 + 400*n) for n in range(1, 51)])
        result = script.execute()
        report = result[-1]
        self.assertEqual((result[2], script.launches, report["rounds_requested"], report["rounds_settled"]),
                         ("completed", 50, 50, 50))
        self.assertEqual([p[1] for p in script.progress], list(range(1, 51)))
        lines = []
        log = _EngineProgressReporter(lines.append, report["rounds_requested"])
        for _, n, *_ in script.progress:
            log("job", name="daily.loot")
            self.assertIn(f"第 {n}/50 局", lines[-1])
            log("choice", choice="ready", model="ktm", fuel=65536, capacity=7)
            self.assertIn("油 65536/7", lines[-1])
            log("end", result="round")
            self.assertIn(f"第 {n}/50 局结算完成", lines[-1])

    def test_normal_rounds_stop_at_two_and_income_excludes_extra_gold(self):
        script = self.script((933, 41400), (933, 41800), first_award=dict(passive_blue=28, passive_coins=25000))
        result = script.execute()
        self.assertEqual((result[0], result[2], script.launches), (True, "completed", 2))
        self.assertEqual([e.phase for e in script.rig.ledger.entries.values()], [ledger.BOOKED] * 2)
        self.assertEqual([p[1:3] for p in script.progress], [(1, 400), (2, 800)])
        payload = result[-1]
        self.assertEqual((payload["session"], payload["rounds_settled"], payload["coins_earned"],
                          payload["coins_per_hour"]), script.progress[-1])
        self.assertIs(type(payload["coins_per_hour"]), int)
        self.assertEqual(payload["balance_after"], [933, 41800])

    def test_drive_quality_is_not_a_second_receipt_gate(self):
        for quality in ("no_progress", "no_actions", "route_mismatch", "route_incomplete"):
            with self.subTest(quality=quality):
                script = self.script((905, 16400), (905, 16800))
                script.route_info.update(quality=quality, takeover=quality == "route_mismatch")
                result = script.execute()
                self.assertEqual((result[0], result[2], script.launches), (True, "completed", 2))
                self.assertEqual([p[1] for p in script.progress], [1, 2])
                self.assertFalse(script.rig.ledger.in_flight)

    def test_partial_wallet_does_not_block_the_next_safe_start(self):
        for after in ((None, None), (905, None)):
            with self.subTest(after=after):
                script = self.script(after, (905, 16800))
                result = script.execute()
                self.assertEqual(script.rig.taps.count("比赛#选车"), 2)
                self.assertEqual((script.launches, len(script.progress)), (2, 2))
                self.assertEqual([e.phase for e in script.rig.ledger.entries.values()], [ledger.BOOKED] * 2)
                self.assertEqual((result[0], result[2]), (True, "completed"))
                self.assertIsNone(script.rig.ledger.entries[1].facts["coins"])

    def test_one_unknown_receipt_keeps_prior_and_following_callbacks(self):
        script = self.script((905, 16400), (905, None), (905, 17200))
        result = script.execute()
        self.assertEqual((script.launches, len(script.progress)), (3, 3))
        self.assertEqual([e.phase for e in script.rig.ledger.entries.values()], [ledger.BOOKED]*3)
        self.assertEqual((result[0], result[2]), (True, "completed"))
        payload = result[-1]
        self.assertEqual((payload["session"], payload["rounds_settled"], payload["coins_earned"],
                          payload["coins_per_hour"]), script.progress[-1])
        self.assertEqual(payload["unknown_coin_rounds"], 1)

    def test_one_coin_discrepancy_counts_the_finish_without_inventing_income(self):
        for after, index in ((((905, 16399), (905, 16800)), 1),
                             (((905, 16400), (905, 16799), (905, 17200)), 2)):
            with self.subTest(round=index):
                script = self.script(*after)
                result = script.execute()
                self.assertTrue(result[0], result)
                self.assertEqual(script.launches, len(after))
                row = script.rig.ledger.entries[index]
                self.assertEqual(row.phase, ledger.BOOKED)
                self.assertIs(row.facts["solo_finish"], True)
                self.assertIsNone(row.facts["coins"])
                self.assertIs(result[-1]["coins_known"], False)
                self.assertEqual(result[-1]["unknown_coin_rounds"], 1)
                self.assertEqual(result[-1]["coins_earned"], 400*(len(after)-1))
                self.assertEqual(script.progress[-1][1:3], (len(after), 400*(len(after)-1)))

    def test_optional_pack_differences_do_not_block_or_inflate_verified_races(self):
        # A reward of 28 tokens and 25,000 coins is separate from the 400 race coins.
        for tokens, coins in ((932, 41400), (905, 41400), (933, 41399)):
            with self.subTest(tokens=tokens, coins=coins):
                script = self.script((tokens, coins), (tokens, coins + 400),
                                     first_award=dict(passive_blue=28, passive_coins=25000))
                result = script.execute()
                self.assertTrue(result[0])
                self.assertEqual([p[1:3] for p in script.progress], [(1, 400), (2, 800)])
                self.assertEqual([e.phase for e in script.rig.ledger.entries.values()], [ledger.BOOKED] * 2)

    def test_uncertain_continue_never_invents_an_award_or_restarts_the_race(self):
        # The page changed despite an unconfirmed gesture. Only race coins arrived.
        script = self.script((905, 16400), (905, 16800), first_award=dict(passive_blue=28, passive_coins=25000))

        def uncertain(*args):
            receipt = script.page == "receipt"
            sent = script.tap(*args)
            return False if receipt else sent

        script.rig.tap = uncertain
        result = script.execute()
        self.assertEqual((script.launches, len(script.progress)), (2, 2))
        self.assertTrue(result[0])
        self.assertIsNone(script.rig.ledger.entries[1].facts["coins"])

    def test_stable_race_only_wallet_does_not_wait_for_an_optional_reward_pack(self):
        script = self.script((933, 41400), (933, 41800), first_award=dict(passive_blue=28, passive_coins=25000))
        polls = 0

        def delayed():
            nonlocal polls
            if script.page == "loot_hub" and script.launches == 1 and polls < 10:
                polls += 1
                facts = dict(blue_tokens=905, coins=16400, nav_node="daily.loot_hub")
                return Screen("loot_hub", facts, buttons=("比赛#选车", "返回"))
            return script.screen()

        script.rig.screen = delayed
        result = script.execute()
        self.assertTrue(result[0])
        self.assertLess(polls, 10)
        self.assertEqual(script.rig.ledger.entries[1].facts["after"], [905, 16400])
        self.assertEqual([p[1:3] for p in script.progress], [(1, 400), (2, 800)])

    def test_blue_debit_stops_before_the_next_start(self):
        script = self.script((904, 16400), (905, 16800))
        result = script.execute()
        self.assertEqual((script.launches, script.progress), (1, []))
        self.assertEqual((result[0], result[2]), (False, "safety_stopped"))
        self.assertTrue(result[-1]["race_in_flight"])

    def test_other_counter_changes_do_not_lock_the_next_start(self):
        for wallet in ((906, 16400), (905, 15999)):
            with self.subTest(wallet=wallet):
                script = self.script(wallet, (wallet[0], 16800))
                result = script.execute()
                self.assertEqual((script.launches, len(script.progress)), (2, 2))
                self.assertFalse(script.rig.ledger.in_flight)
                self.assertTrue(result[0])
                self.assertFalse(result[-1]["race_in_flight"])

    def test_halt_after_first_booked_race_is_not_success(self):
        script = self.script((905, 16400), (905, 16800))
        script.preflight_routes = lambda: script.launches == 0
        result = script.execute()
        self.assertEqual((script.launches, len(script.progress)), (1, 1))
        self.assertEqual((result[0], result[2]), (False, "safety_stopped"))

    def test_positive_ticket_and_payment_veto_send_no_start(self):
        for options in (dict(price=1), dict(price=2), dict(threat="50蓝币"), dict(threat="支付")):
            with self.subTest(options=options):
                script = self.script((905, 16400), **options)
                result = script.execute()
                self.assertEqual((script.launches, script.progress), (0, []))
                self.assertFalse(result[0])

    def test_zero_ticket_proof_must_survive_final_recheck(self):
        for changed in (None, 1, 2):
            with self.subTest(changed=changed):
                script = self.script((905, 16400))

                def switch():
                    script.price = changed
                    script.rig.clock.sleep(.55)
                    return True

                script.preflight_routes = switch
                result = script.execute()
                self.assertEqual((script.launches, script.progress), (0, []))
                self.assertFalse(result[0])
