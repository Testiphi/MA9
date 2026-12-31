"""Daily event flow, refill service, quota and race ledger with virtual game screens."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from engine_kit import FIGURES, Rig, Screen, car, spec
from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.daily_event_screen import Goal
from ma9_agent.engine.bridge import run_android_bridged_task
from ma9_agent.engine.car_picker import CarCandidate, PickerResult, PickerStatus
from ma9_agent.engine.daily_condition_parser import ConditionCard
from ma9_agent.engine.daily_event_host import DailyEventHost, resolve_daily_event_route
from ma9_agent.engine.evidence import Car
from ma9_agent.engine.hunt_objectives import HuntObjective
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.event_refill import TicketRefillError, ticket_refill_for
from ma9_agent.event_refill_budget import pending_event_refill


class Scenario:
    """A real Android daily flow between the virtual event hub and a settled race."""

    def __init__(self, event="D"):
        self.event = event
        self.key = resolve_daily_event_route(event)[0]
        self.hub = {"hunt": "daily_hunt_hub", "condition": "condition_event_hub"}.get(event, "daily_cups_hub")
        pages = DEFAULT_REGISTRY.catalog_for((self.key,)).pages.values()
        self.page = self.hub
        self.cost = 2 if event in ("hunt", "condition") else 1
        self.tickets = self.cost - 1
        self.balance = (500, 10000)
        self.result = "ok"
        self.rig = rig = Rig([spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages], self.screen, self.tap)
        rig.input_guard = NS(is_ready=lambda: True)
        rig.observer = rig.gateway.observer
        rig.read = rig._read
        rig.read_line = Mock(return_value=[])
        rig.root = rig.data_root = rig.folder
        rig.restart = Mock(return_value=False)
        rig.stopping = lambda: rig.stop
        rig.start_tap_wrapper = None
        self.session = NS(context=NS(), storage=NS(bundle_root=rig.folder, data_root=rig.folder), _emit_log=Mock())
        rig.context = self.session.context
        self.refill = Mock()
        self.transition = Mock()
        self.factory = Mock(side_effect=self.make_service)
        self.button = Mock(side_effect=self.confirm_offer)
        self.fuel = 3
        self.car_title = "Ferrari J50"
        self.launches = 0
        self.detail_captures = 0
        self.post_refill_captures = 0
        self.sample_counts = []
        self.hub_overrides = {}
        self.detail_overrides = {}
        self.detail_warning = ()
        self.candidate = CarCandidate("j50", self.car_title, 3229, None, 3, 3, None, None,
                                      (100, 100), (50, 50, 100, 100), True, False)

    def screen(self):
        if self.page == "ticket_panel":
            return Screen("purchase", {"reason": "event_tickets_empty"}, buttons=("X",))
        if self.page == self.hub:
            common = dict(blue_tokens=self.balance[0], coins=self.balance[1], tickets=self.tickets,
                          ticket_cost=self.cost, pass_locked=False)
            if self.event == "condition":
                common.update(title="试驾赛事", cards=(ConditionCard("完赛", 0, 2, "finish"),))
            elif self.event == "hunt":
                common.update(car_title=self.car_title, pending_count=2, event_kind="hunt")
            else:
                common.update(grade=self.event, goals=(Goal("Ferrari J50", self.launches, 3, 10),))
            return Screen(self.hub, {**common, **self.hub_overrides}, buttons=("比赛#选车", "返回"))
        if self.page == "detail":
            self.detail_captures += 1
            if self.tickets >= self.cost:
                self.post_refill_captures += 1
            facts = dict(price=self.cost, tickets=self.tickets, fuel=self.fuel, tank=3, score=3229)
            if self.result == "settling" and self.post_refill_captures in (1, 2):
                facts["tickets"] = None
            buttons = ("开始#票券发车",) if self.tickets >= self.cost else ()
            return car(self.balance, *self.detail_warning, buttons=buttons, **{**facts, **self.detail_overrides})
        if self.page == "rewards":
            return Screen("rewards", dict(coins_earned=400, race_time=f"00:39.00{self.launches}"), ("继续",))
        return Screen(self.page)

    def tap(self, x, y):
        if self.page == "ticket_panel":
            self.page = self.hub
        elif self.page == self.hub and self.rig.taps[-1] == "返回":
            self.page = "daily_gallery"
        elif self.page == self.hub:
            # The optional top-bar number cannot end the next round on its own.
            self.page = "ticket_panel" if self.result == "unsettled" and self.launches else "daily_event_garage"
        elif self.page == "detail":
            self.sample_counts.append(self.post_refill_captures)
            self.tickets -= self.cost
            self.launches += 1
            self.page = "race"
        elif self.page == "rewards":
            self.balance = self.balance[0], self.balance[1] + 400
            if self.result == "unsettled":
                self.tickets = 0
            self.page = self.hub
        return True

    def choose(self, run, *args):
        self.page = "detail"
        if self.result == "no_car":
            return PickerResult(PickerStatus.EMPTY, "no_car_with_fuel")
        if self.result == "natural":
            self.tickets = self.cost
        return PickerResult(PickerStatus.READY, candidate=self.candidate, car=Car(FIGURES, 3229, 3, self.fuel),
                            facts={"vehicle_title": self.car_title})

    def drive(self, entered, **kwargs):
        entered()
        self.page = "rewards"
        return Drive.FINISHED

    def make_service(self, *args):
        service = ticket_refill_for(*args)
        if service is not None:
            self.refill.side_effect = service.refill
            self.transition.side_effect = service.consume_transition if self.result != "no_receipt" else None
            self.transition.return_value = False
            service.refill = self.refill
            service.consume_transition = self.transition
            self.service = service
        return service

    def virtual_screen(self, capture, read_line, tap, identify, check, images, sleep):
        self.check = check
        self.inspect = lambda: identify(*capture())
        self.outside = lambda: identify(replace(self.screen(), page="daily_event_garage"), ())
        return NS(open=self.open, offer=self.offer_panel, press=self.button, returned=self.returned)

    def open(self, before):
        self.detail_before_callback = self.detail_captures
        self.offer = before
        self.entry_before_payment = self.rig.ledger.current
        self.check()
        self.current_detail = self.inspect()
        self.wrong_detail = self.outside()
        if self.result == "recovered_at_entry":
            self.tickets = self.cost
            return self.inspect()
        if self.result == "uncertain":
            raise TicketRefillError("回执无法确认")
        if self.result == "interrupted":
            self.rig.stop = True
            self.check()
        if self.result == "channel":
            self.rig.input_guard.is_ready = lambda: False
            self.check()
        if self.result == "expired":
            self.rig.ledger.veto = lambda: "deadline"
            self.check()
        if self.result == "day_changed":
            self.rig.clock.offset += 86400
            self.check()
        if self.result == "timeout":
            self.rig.clock.sleep(121)
            self.check()

    def offer_panel(self, before, budget):
        self.price = 45 if before.tickets else 50
        paid = self.result in ("paid", "denied", "no_receipt")
        kind, price = ("paid", self.price) if paid else ("free_full", None)
        if not budget.can_use(kind, price):
            return None
        return self.screen(), NS(left=kind, price=price, left_point=(450, 500),
                                 close_point=(1160, 190), right_point=None)

    def confirm_offer(self, frame, point):
        self.intent_saved = pending_event_refill(self.rig.folder)
        if self.result == "uncertain_after_tap":
            raise TicketRefillError("待核对")
        if self.result == "wallet_conflict":
            self.balance = (self.balance[0], self.balance[1] - 1)
        if self.result in ("paid", "no_receipt"):
            self.balance = (self.balance[0] - self.price, self.balance[1])
        self.tickets = 10

    def returned(self, before):
        after = replace(before, tickets=self.tickets, balance=self.balance)
        if self.result == "wrong_identity":
            return replace(after, identity=("other",))
        if self.result == "changed_car":
            self.detail_overrides["figures"] = ("other",)
        if self.result == "changed_cost":
            self.detail_overrides["price"] = 1
        if self.result == "old_meter":
            self.tickets = self.cost - 1
        return after

    def read_board(self, port, title):
        # Symbolic hub pages include an independent read of the full objective strip.
        left = self.hub_overrides.get("pending_count", 2)
        if left is None or self.page != self.hub or title != self.car_title:
            return (), False
        return (HuntObjective("car_timed", self.car_title, 42000, min(2, 2-left+self.launches),
                              2, reward="blueprint"),), True

    def execute(self, mode="race", configured=True, **opts):
        params = dict(event=self.event, mode=mode, rounds=1)
        if configured:
            paid = self.result in ("paid", "no_receipt")
            params["ticket_refill"] = dict(event=self.event, mode="blue" if paid else "free", limit=int(paid))
        params.update(opts)
        # One independent account per scenario. A prior maxed hunt must not short-circuit this refill.
        with patch.dict("os.environ", MA9_ACCOUNT_MEMO_PATH=str(self.rig.folder/"state/account_memo.json")), \
                patch("ma9_agent.engine.bridge.Host", return_value=self.rig), \
                patch("ma9_agent.engine.hunt_session.read_hunt_board", side_effect=self.read_board), \
                patch("ma9_agent.runtime_config.load_resolved_strategies", return_value={}), \
                patch.object(DailyEventHost, "choose", self.choose), patch.object(DailyEventHost, "drive", self.drive), \
                patch("ma9_agent.event_refill.ticket_refill_for", self.factory), \
                patch("ma9_agent.event_refill._Screen", side_effect=self.virtual_screen):
            return run_android_bridged_task(self.session, "daily_events", params, 0., AndroidTaskResult)


class DailyTicketRefillTests(unittest.TestCase):
    def case(self, event="D"):
        trial = Scenario(event)
        self.addCleanup(trial.rig.close)
        return trial

    def test_all_seven_events_recheck_a_real_detail_before_issuing_a_ticket_start(self):
        for event in (*"DCBAS", "hunt", "condition"):
            with self.subTest(event=event):
                s = self.case(event)
                result = s.execute()
                self.assertTrue(result.ok, s.rig.events[-10:])
                self.assertEqual((result.status, result.report["rounds_settled"]), ("completed", 1))
                self.assertEqual(result.report["ticket_refill"],
                                 dict(event=event, mode="free", limit=0, free_used=1, paid_used=0,
                                      blue_spent=0, pending=False))
                self.assertEqual(s.factory.call_count, 1)
                self.assertEqual(s.refill.call_count, 1)
                self.assertEqual(s.button.call_count, 1)
                self.assertTrue(s.intent_saved)
                self.assertFalse(pending_event_refill(s.rig.folder))
                self.assertIsNone(s.entry_before_payment)
                self.assertEqual(s.offer.identity[0], event)
                self.assertEqual(s.offer, s.current_detail)
                self.assertIsNone(s.wrong_detail)
                self.assertGreaterEqual(s.detail_before_callback, 3)
                self.assertGreaterEqual(s.sample_counts[0], 3)
                self.assertEqual(s.rig.taps, ["比赛#选车", "开始#票券发车", "继续"])
                self.assertEqual(s.rig.ledger.entries[1].facts["tickets"], 10)
                self.assertTrue(result.report["ticket_reconciliations"][0]["ok"])

    def test_normal_entry_refuses_old_refill_flag_and_does_not_inherit_caller_objects(self):
        s = self.case()
        with self.assertRaises(ValueError):
            s.execute(refill=True)
        result = s.execute(configured=False, ticket_refiller=NS(refill=s.refill))
        self.assertEqual(result.status, "skipped")
        self.assertEqual(s.rig.taps, [])
        s.refill.assert_not_called()

    def test_preview_sufficient_tickets_natural_recovery_or_no_vehicle_never_refills(self):
        for case in ("preview", "sufficient", "natural", "no_car", "denied_by_policy"):
            with self.subTest(case=case):
                s = self.case()
                s.result = case
                if case == "sufficient":
                    s.tickets = 2
                if case == "denied_by_policy":
                    s.factory.side_effect = None
                    s.factory.return_value = None
                result = s.execute(mode="preview" if case == "preview" else "race")
                s.refill.assert_not_called()
                self.assertEqual(s.launches, int(case in ("natural", "sufficient")))
                if case == "preview":
                    s.factory.assert_not_called()
                    self.assertFalse(result.report["starts_sent"])

    def test_locked_or_completed_or_ambiguous_goals_never_open_a_refill(self):
        for event, updates in (
            ("D", dict(goals=())), ("B", dict(goals=(Goal("Ferrari J50", 2, 2, 10),))),
            ("D", dict(ticket_cost=None)), ("C", dict(ticket_cost=True)),
            ("hunt", dict(pending_count=0)), ("hunt", dict(pending_count=None)),
            ("hunt", dict(pass_locked=True)), ("hunt", dict(car_title=None)),
            ("condition", dict(cards=())), ("condition", dict(cards=(ConditionCard("锁定", 0, 1, "finish", True),))),
            ("condition", dict(title=None)), ("condition", dict(ticket_cost=None, tickets=0)),
        ):
            with self.subTest(event=event, overrides=updates):
                s = self.case(event)
                s.hub_overrides = updates
                s.execute()
                s.refill.assert_not_called()
                # Rotation leaves a confirmed maxed or pass-only hunt, never an ambiguous one.
                exit_hunt = event == "hunt" and updates in ({"pending_count": 0}, {"pass_locked": True})
                self.assertEqual((s.launches, s.rig.taps), (0, ["返回"] if exit_hunt else []))
                self.assertFalse(s.rig.ledger.entries)
                s.button.assert_not_called()

    def test_changed_or_blocked_car_detail_never_calls_the_service(self):
        for bad in (dict(fuel=0), dict(figures=("other",)), dict(price=2), dict(touchdrive=False),
                    dict(blocked="currency_guard"), dict(tickets=None), dict(price=None)):
            with self.subTest(bad=bad):
                s = self.case()
                s.detail_overrides = bad
                s.execute()
                s.refill.assert_not_called()
                self.assertEqual(s.launches, 0)

    def test_mismatched_or_uncertain_vehicle_cannot_spend_a_refill(self):
        for change in (None, dict(uncertain=True), dict(playable=False), dict(title="Ford GT", vehicle_id="gt")):
            with self.subTest(change=change):
                s = self.case()
                s.candidate = replace(s.candidate, **change) if change else None
                result = s.execute()
                self.assertFalse(result.ok)
                s.refill.assert_not_called()
                self.assertEqual(s.launches, 0)

    def test_cross_event_grant_is_refused_before_input(self):
        s = self.case("A")
        with self.assertRaises(TicketRefillError):
            s.execute(ticket_refill={"event": "D", "mode": "blue", "limit": 2})
        self.assertEqual(s.rig.taps, [])
        s.refill.assert_not_called()

    def test_condition_requiring_another_vehicle_is_not_an_actionable_goal(self):
        s = self.case("condition")
        s.hub_overrides = dict(cards=(ConditionCard("使用 Ford GT 完赛", 0, 1, "car_finish", car="Ford GT"),))
        s.execute()
        self.assertEqual(s.launches, 0)
        s.refill.assert_not_called()

    def test_natural_recovery_during_refill_check_never_consumes_the_quota(self):
        s = self.case("condition")
        s.result = "recovered_at_entry"
        result = s.execute()
        self.assertTrue(result.ok, s.rig.events[-10:])
        self.assertEqual(result.report["ticket_refill"]["free_used"], 0)
        s.button.assert_not_called()
        self.assertEqual(s.launches, 1)
        self.assertGreaterEqual(s.sample_counts[0], 3)

    def test_temporarily_unreadable_meter_after_refill_does_not_repeat_a_purchase(self):
        s = self.case()
        s.result = "settling"
        result = s.execute()
        self.assertTrue(result.ok, s.rig.events[-10:])
        self.assertEqual((s.refill.call_count, s.button.call_count, s.launches), (1, 1, 1))

    def test_active_grant_is_reused_until_the_goal_is_complete(self):
        s = self.case()
        s.result = "paid"
        result = s.execute(rounds=5)
        self.assertTrue(result.ok, s.rig.events[-10:])
        self.assertEqual((s.factory.call_count, s.refill.call_count, s.launches), (1, 1, 3))
        self.assertEqual(result.report["rounds_settled"], 3)
        self.assertEqual(result.report["ticket_refill"]["paid_used"], 1)
        self.assertTrue(all(r["ok"] for r in result.report["ticket_reconciliations"]))

    def test_returned_hub_with_suspect_meter_counts_the_race_without_a_second_refill(self):
        s = self.case("condition")
        s.result = "unsettled"
        result = s.execute(rounds=5)
        self.assertTrue(result.ok)
        self.assertEqual((s.refill.call_count, s.button.call_count, s.launches), (1, 1, 1))
        self.assertEqual(result.report["rounds_settled"], 1)
        self.assertFalse(result.report["race_in_flight"])
        self.assertEqual(len(s.rig.ledger.entries), 1)
        self.assertEqual(s.page, s.hub)
        s.rig.restart.assert_not_called()

    def test_refill_failure_or_mismatched_postcondition_never_restores_authority(self):
        for case in ("uncertain", "interrupted", "channel", "expired", "day_changed", "timeout", "wrong_identity",
                     "no_receipt", "changed_car", "changed_cost", "old_meter", "wallet_conflict", "denied",
                     "uncertain_after_tap"):
            with self.subTest(case=case):
                s = self.case("hunt")
                s.result = case
                result = s.execute()
                self.assertNotEqual(result.status, "completed")
                self.assertEqual(s.refill.call_count, 1)
                if case in ("wrong_identity", "uncertain_after_tap", "wallet_conflict"):
                    self.assertTrue(pending_event_refill(s.rig.folder))
                    self.assertTrue(result.report["ticket_refill"]["pending"])
                if case == "denied":
                    s.button.assert_not_called()
                self.assertEqual(s.launches, 0)
                self.assertEqual(s.rig.ledger.entries, {})
                s.rig.restart.assert_not_called()

    def test_prior_in_flight_start_blocks_any_refill(self):
        s = self.case()
        permit = s.rig.ledger.reserve(s.key, session="old", before=s.balance)
        s.rig.ledger.arm(permit)
        with self.assertRaisesRegex(RuntimeError, "尚未核对结算"):
            s.execute()
        self.assertEqual(s.rig.taps, [])
        s.refill.assert_not_called()

    def test_paid_ticket_cost_is_not_charged_to_the_race(self):
        for event, debit in (("D", 50), ("hunt", 45)):
            with self.subTest(event=event):
                s = self.case(event)
                s.result = "paid"
                result = s.execute()
                self.assertTrue(result.ok, s.rig.events)
                self.assertEqual(tuple(s.rig.ledger.entries[1].facts["before"]), (500 - debit, 10000))
                self.assertEqual(s.transition.call_count, 1)
                self.assertFalse(s.service.consume_transition(*s.transition.call_args.args))
                self.assertEqual(result.report["ticket_refill"]["blue_spent"], debit)
                self.assertEqual(result.report["ticket_refill"]["paid_used"], 1)
                self.assertEqual(result.report["ticket_reconciliations"][0]["blue_delta"], 0)
                self.assertEqual(result.report["coins_earned"], 400)
