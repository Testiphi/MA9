"""Independent single-player finish proof, wallet safeguards, and known-only income totals."""
from __future__ import annotations

from dataclasses import replace
import json
import unittest

from engine_kit import FIGURES, Rig, Screen, car, spec
from ma9_agent.daily_event_screen import Goal
from ma9_agent.engine import ledger as L
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.daily_condition_parser import ConditionCard
from ma9_agent.engine.daily_event_flow import ConditionEventJob, CupsEventJob, HuntEventJob
from ma9_agent.engine.dashboard_data import _build_timeline, _parse_ledger
from ma9_agent.engine.evidence import Car
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.engine.recovery import Fault, game_day
from ma9_agent.engine.solo_finish import SoloFinish, clock_mark
from test_loot_accounting_path import ScriptedLoot


class ResultSequence(ScriptedLoot):
    def __init__(self, wallets, results, *, uncertain="", enter=True, route=None):
        super().__init__(wallets)
        self.results, self.uncertain, self.enter = results, uncertain, enter
        self.route_info = dict(route or {})

    def screen(self):
        if self.page == "rewards":
            return Screen("rewards", self.results[self.launches - 1], buttons=("继续",))
        return super().screen()

    def tap(self, *args):
        page = self.page
        return super().tap(*args) and page != self.uncertain

    def drive(self, entered, *, joining):
        if self.enter:
            entered()
        self.page = "rewards"
        return Drive.FINISHED


class NativeLootTests(unittest.TestCase):
    def script(self, wallets, results, **kwargs):
        script = ResultSequence(wallets, results, **kwargs)
        self.addCleanup(script.rig.close)
        return script

    def test_missing_short_and_known_rewards_with_mixed_wallet_preserve_only_known_amount(self):
        script = self.script(
            [(933, 104000), (933, 104399), (933, 108599)],
            [dict(race_time="00:30:916"), dict(race_time="02:13.426", coins_earned=400),
             dict(race_time="00:30.120", coins_earned=4200)],
        )
        result = script.execute()
        self.assertEqual((result[0], result[2], script.launches), (True, "completed", 3))
        self.assertEqual([p[1:3] for p in script.progress], [(1, 0), (2, 0), (3, 4200)])
        report = result[-1]
        self.assertEqual((report["rounds_settled"], report["coins_earned"]), (3, 4200))
        self.assertEqual((report["coins_known"], report["unknown_coin_rounds"]), (False, 2))
        self.assertIn("另有 2 局", result[3])
        self.assertEqual((report["session"], 3, 4200, report["coins_per_hour"]), script.progress[-1])
        records = list(script.rig.ledger.entries.values())
        self.assertEqual([e.phase for e in records], [L.BOOKED] * 3)
        self.assertEqual([e.facts["coins"] for e in records], [None, None, 4200])
        self.assertEqual([e.facts["coins_known"] for e in records], [False, False, True])
        self.assertEqual([e.facts["net"] for e in records], [88000, 399, 4200])
        self.assertEqual([e.facts["marks"][0] for e in records], ["0030916", "0213426", "0030120"])
        self.assertEqual(len({p[0] for p in script.progress}), 1)
        self.assertFalse(script.rig.ledger.in_flight)

    def test_all_unknown_never_claims_zero_or_net_race_income(self):
        for amount in (None, 93000):
            with self.subTest(amount=amount):
                script = self.script([(933, 200000)], [dict(race_time="00:32.567", coins_earned=amount)])
                result = script.execute()
                self.assertTrue(result[0])
                self.assertIn("金币数未确认", result[3])
                self.assertNotIn("+0", result[3])
                facts = result[-1]["facts"]
                self.assertIsNone(facts["coins"])
                self.assertIsNone(facts["coins_earned"])
                self.assertFalse(facts["coins_known"])
                self.assertTrue(facts["solo_finish"])
                self.assertEqual(script.rig.ledger.income(), {"daily.loot": (1, 0)})
                self.assertEqual(script.rig.ledger.unknown_coin_rounds(), 1)

    def test_known_base_race_amount_excludes_pack_net_from_dashboard(self):
        script = self.script([(933, 104000), (933, 197000)],
                             [dict(race_time="00:30:916"), dict(race_time="02:13.426", coins_earned=4200)])
        self.assertTrue(script.execute()[0])
        ledger = script.rig.ledger
        parsed = _parse_ledger(ledger.path, game_day(script.rig.clock.wall()))
        self.assertFalse(parsed["damaged"])
        self.assertEqual((parsed["today_rounds"], parsed["today_coins_net"]), (2, 4200))
        self.assertEqual(parsed["unknown_coin_rounds"], 1)
        self.assertEqual(parsed["by_mode"]["daily.loot"]["unknown_coin_rounds"], 1)
        timeline = json.dumps(_build_timeline(parsed["entries"], []), ensure_ascii=False)
        self.assertIn("本局比赛金币未确认", timeline)
        self.assertIn("比赛金币 +4,200", timeline)
        self.assertNotIn("88,000", timeline)
        self.assertNotIn("93,000", timeline)

    def test_reload_compaction_and_crash_after_verification_preserve_unknown_counts(self):
        script = self.script([(933, 104000), (933, 104001), (933, 104401)],
                             [dict(race_time="00:31:200"), dict(race_time="00:32.301", coins_earned=400),
                              dict(race_time="00:33.404", coins_earned=400)])
        self.assertTrue(script.execute()[0])
        path = script.rig.ledger.path
        for limit in (2**20, 1, 1):
            ledger = L.StartLedger(path, script.rig.clock.wall, keep=1, limit=limit)
            self.assertEqual(ledger.income(), {"daily.loot": (3, 400)})
            self.assertEqual(ledger.unknown_coin_rounds("daily.loot"), 2)
            self.assertEqual(ledger.unknown_coin_rounds("classic"), 0)
            self.assertFalse(_parse_ledger(path, game_day(script.rig.clock.wall()))["damaged"])
        single = self.script([(905, 16000)], [dict(race_time="00:33.224")])
        self.assertTrue(single.execute()[0])
        rows = single.rig.ledger.path.read_bytes().splitlines(keepends=True)
        self.assertEqual(json.loads(rows[-2])["phase"], L.VERIFIED)
        crash_path = single.rig.folder / "interrupted.jsonl"
        crash_path.write_bytes(b"".join(rows[:-1]))
        reloaded = L.StartLedger(crash_path, single.rig.clock.wall)
        self.assertFalse(reloaded.in_flight)
        self.assertEqual(reloaded.unknown_coin_rounds(), 1)
        self.assertIsNone(reloaded.last("daily.loot").facts["coins"])

    def test_partial_timers_still_count_each_entered_race_once(self):
        for timer in (None, "00:00.000", "00:60:000", "00:01:241 extra"):
            with self.subTest(timer=timer):
                script = self.script([(905, 16400), (905, 16800)], [dict(race_time=timer, coins_earned=400)] * 2)
                result = script.execute()
                self.assertEqual((result[0], result[2], script.launches), (True, "completed", 2))
                self.assertEqual([e.facts["marks"] for e in script.rig.ledger.entries.values()], [[1], [2]])
                self.assertEqual([p[1:3] for p in script.progress], [(1, 0), (2, 0)])
                self.assertEqual(script.rig.ledger.unknown_coin_rounds(), 2)

    def test_no_entry_or_unconfirmed_start_cannot_earn_income(self):
        for changes in (dict(enter=False), dict(uncertain="detail")):
            script = self.script([(905, 16400)], [dict(race_time="00:31.467", coins_earned=400)], **changes)
            script.execute()
            self.assertEqual((script.launches, script.progress), (1, []))
            self.assertFalse(script.rig.ledger.in_flight)
            self.assertEqual(script.rig.ledger.entries[1].phase, L.UNCREDITED)

    def test_smart_takeover_and_counter_noise_are_independent_of_completion(self):
        for route in ({"takeover": True}, {"input_failures": 1}, {"progress": 0}):
            for final_wallet in ((905, 16800), (904, 16800), (905, None)):
                with self.subTest(route=route, balance=final_wallet):
                    script = self.script([(905, 16400), final_wallet],
                                         [dict(race_time="00:31.467", coins_earned=400)] * 2, route=route)
                    result = script.execute()
                    if final_wallet[0] < 905:
                        self.assertEqual((script.launches, len(script.progress)), (2, 1))
                        self.assertEqual(result[2], "safety_stopped")
                        self.assertIn("blue_tokens_dropped", result[4])
                        self.assertTrue(script.rig.ledger.in_flight)
                        continue
                    self.assertEqual((script.launches, len(script.progress)), (2, 2))
                    self.assertTrue(result[0])
                    self.assertFalse(script.rig.ledger.in_flight)

    def test_missed_optional_action_is_not_failed_input(self):
        script = self.script([(905, 16000)], [dict(race_time="00:30:916")],
                             route={"input_failures": 0, "takeover": False, "missed": 1})
        self.assertTrue(script.execute()[0])
        self.assertEqual(script.rig.ledger.unknown_coin_rounds(), 1)

    def test_same_time_is_not_a_duplicate_and_does_not_inflate_income(self):
        for final, earned, total in (((905, 24400), 4200, 8400), ((905, 29400), 4200, 13400),
                                     ((905, 24400), None, 8400), ((905, None), 4200, 4200),
                                     ((906, 29400), 4200, 8400), ((906, 24400), None, 4200),
                                     ((905, 2000), 4200, 4200), ((904, 24400), 4200, 4200)):
            with self.subTest(after=final, coins=earned):
                script = self.script([(905, 20200), final],
                                     [dict(race_time="00:31:467", coins_earned=4200),
                                      dict(race_time="00:31.467", coins_earned=earned)])
                result = script.execute()
                if final[0] < 905:
                    self.assertEqual(result[2], "safety_stopped")
                    self.assertIn("blue_tokens_dropped", result[4])
                    self.assertEqual(script.rig.ledger.income()["daily.loot"], (1, total))
                    self.assertTrue(script.rig.ledger.in_flight)
                    continue
                self.assertTrue(result[0])
                self.assertEqual([p[1] for p in script.progress], [1, 2])
                self.assertEqual(script.rig.ledger.income()["daily.loot"], (2, total))
                self.assertFalse(script.rig.ledger.in_flight)
                self.assertEqual(script.rig.ledger.used(), 2)

    def test_unknown_same_time_and_rank_use_the_new_entry_identity(self):
        script = self.script([(905, 16000)] * 3, [dict(race_time="00:32:567", finish_rank=1),
                                                   dict(race_time="00:32.567"), dict(race_time="00:33.000")])
        result = script.execute()
        self.assertEqual((result[0], result[4], script.launches), (True, None, 3))
        self.assertEqual([p[1:3] for p in script.progress], [(1, 0), (2, 0), (3, 0)])
        self.assertEqual(result[-1]["unknown_coin_rounds"], 3)

    def test_three_native_loot_rounds_with_no_wallet_timer_digits_or_figures(self):
        for price in (0, 1):
            with self.subTest(price=price):
                script = self.script([(905, 20200)] * 3, [{}] * 3)
                script.price = price
                def obscured():
                    screen = script.screen()
                    facts = dict(screen.facts)
                    for key in ("blue_tokens", "coins", "figures"):
                        facts.pop(key, None)
                    return replace(screen, facts=facts)
                script.rig.screen = obscured
                result = script.execute()
                self.assertEqual(script.launches, 3 if price == 0 else 0)
                self.assertEqual(result[0], price == 0)
                self.assertFalse(script.rig.ledger.in_flight)
                if not price:
                    self.assertEqual([p[1:3] for p in script.progress], [(1, 0), (2, 0), (3, 0)])
                    self.assertEqual(result[-1]["unknown_coin_rounds"], 3)
                    self.assertTrue(all(e.facts["coins"] is None for e in script.rig.ledger.entries.values()))


class NativeDailyTests(unittest.TestCase):
    def run_event(self, job, *, after_tickets=None, on_settled=None):
        pages = DEFAULT_REGISTRY.catalog_for((job,)).pages
        cost = 1 if job == "daily.cups" else 2
        hub = {"daily.cups": "daily_cups_hub", "daily.condition": "condition_event_hub"}.get(job, "daily_hunt_hub")
        state = dict(page=hub, tickets=7)
        label = "Dodge Viper ACR"

        def current():
            wallet = dict(blue_tokens=2000, coins=50000)
            if state["page"] == hub:
                return Screen(hub, dict(wallet, grade="D", goals=(Goal(label, 0, 1, 1),),
                                        title="event", car_title="Nissan Z GT4", pending_count=3,
                                        cards=(ConditionCard("完美氮气:3", 0, 3, "perfect", False, None, None),),
                                        ticket_cost=cost, tickets=state["tickets"]), buttons=("比赛#选车", "返回"))
            if state["page"] == "detail":
                return car((2000, 50000), price=cost, tickets=state["tickets"], buttons=("开始#票券发车",))
            if state["page"] == "solo_result":
                return Screen("solo_result", dict(race_time="02:13.426"), buttons=("继续",))
            if state["page"] == "rewards":
                return Screen("rewards", dict(coins_earned=4200), buttons=("继续",))
            return Screen(state["page"], wallet, buttons=("返回",))

        def tap(*_):
            old = state["page"]
            state["page"] = {hub: "daily_event_garage", "detail": "racing",
                             "solo_result": "rewards", "rewards": hub}[old]
            if old == "detail":
                state["tickets"] = 7 - cost if after_tickets is None else after_tickets
            return True

        class Port:
            def choose(self, *args):
                state["page"] = "detail"
                return PickerResult(PickerStatus.READY, car=Car(FIGURES, 3229, 3, 3), facts={"vehicle_title": label})

            def drive(self, entered, **kwargs):
                entered()
                state["page"] = "solo_result"
                return Drive.FINISHED

        rig = Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()], current, tap)
        self.addCleanup(rig.close)
        cls = {"daily.cups": CupsEventJob, "daily.condition": ConditionEventJob}.get(job, HuntEventJob)
        engine = cls(rig.gateway, rig.clock, Port(), name=job, on_settled=on_settled, journal=rig.journal)
        return rig, engine.run()

    def test_daily_round_counts_even_when_return_meter_changes(self):
        for job in ("daily.cups", "daily.hunt", "daily.hunt_native", "daily.condition"):
            with self.subTest(job=job):
                receipts = []
                rig, result = self.run_event(job, on_settled=receipts.append)
                self.assertEqual((result.kind, result.result), ("finished", "round"), rig.events[-10:])
                self.assertEqual(len(receipts), 1)
                self.assertTrue(receipts[0]["ticket_reconciled"])
                self.assertIsNone(receipts[0]["coins"])
                self.assertFalse(receipts[0]["coins_known"])
                self.assertEqual(rig.ledger.unknown_coin_rounds(job), 1)
                bad, failed = self.run_event(job, after_tickets=3)
                self.assertEqual((failed.kind, failed.result), ("finished", "round"))
                self.assertFalse(bad.ledger.in_flight)
                self.assertEqual(bad.ledger.income(), {job: (1, 0)})

    def test_ticketed_callback_error_after_booking_is_non_retryable(self):
        def error(facts):
            raise RuntimeError("provider failed")
        rig, result = self.run_event("daily.cups", on_settled=error)
        self.assertEqual((result.kind, result.fault), ("failed", Fault.HOST))
        self.assertEqual(rig.ledger.income(), {"daily.cups": (1, 0)})


class DirectReceiptTests(unittest.TestCase):
    def test_no_optional_receipt_escape_for_other_modes_wrong_session_or_missing_evidence(self):
        proof = SoloFinish("rewards", "00:30:916", "loot_hub", True, True, None, None, False)
        for job, session, solo, why in (("classic", "s", proof, "wrong_finish_mode"),
                                       ("series.trial", "s", proof, "wrong_finish_mode"),
                                       ("season.special", "s", proof, "wrong_finish_mode"),
                                       ("daily.loot", "other", proof, "another_session"),
                                       ("daily.loot", "s", None, "no_result"),
                                       ("daily.loot", "s", replace(proof, hub="loading"), "return_unconfirmed"),
                                       ("daily.loot", "s", replace(proof, safe=False), "return_unconfirmed"),
                                       ("daily.loot", "s", replace(proof, page="purchase"), "finish_unconfirmed")):
            with self.subTest(job=job, why=why):
                rig = Rig([])
                self.addCleanup(rig.close)
                ledger = rig.ledger
                permit = ledger.reserve(job, session="s", before=(100, 5000), price=0, zero_ticket_verified=True)
                ledger.arm(permit)
                ledger.advance(L.PRESSED)
                ledger.advance(L.ENTERED, solo_start_sent=True)
                ledger.advance(L.FINISHED, witness="rewards")
                entry = ledger.settle(L.Receipt(job, session, permit.entry.id, None, (100, 5000),
                                                (clock_mark("00:30.916"), 1), solo=solo))
                self.assertEqual((entry.phase, entry.facts["reason"]), (L.UNCREDITED, why))
