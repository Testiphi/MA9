"""Event-specific ticket budgets use only synthetic homes and disposable local storage."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from ma9_agent.event_refill_budget import (
    TicketBudget, TicketHome, TicketRefillError, pending_event_refill, refill_budget_for,
)


class EventRefillBudgetTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.before = TicketHome(("D", object()), 2, 1, (100, 1000))
        self.after = replace(self.before, tickets=10, balance=(55, 1000))

    def budget(self, mode="blue", limit=1, *, task="daily_events", event="D", **options):
        opts = dict(mode="race", event=event, ticket_refill=dict(event=event, mode=mode, limit=limit))
        opts.update(options)
        return refill_budget_for(opts, task, event, self.root)

    def test_no_opt_in_has_no_budget_or_files(self):
        for task, mode in (("daily_events", "race"), ("season_events", "preview"), ("daily_loot", "race")):
            self.assertIsNone(refill_budget_for(dict(mode=mode, refill=False), task, "D", self.root))
        self.assertFalse(pending_event_refill(self.root))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_only_exact_supported_event_and_task_pairs(self):
        for task, choices in (("daily_events", (*"DCBAS", "hunt", "condition")),
                              ("season_events", ("special", "rampage"))):
            for event in choices:
                with self.subTest(task=task, event=event):
                    budget = self.budget(task=task, event=event)
                    self.assertIsInstance(budget, TicketBudget)
                    self.assertEqual((budget.mode, budget.limit, budget.report()["event"]), ("blue", 1, event))
        for task, event in (("daily_loot", "D"), ("season_events", "hunt"), ("daily_events", "special"),
                            ("daily_events", "d"), ("daily_events", "D "), ("daily_events", "cups"),
                            ("multiplayer", "trial"), ("daily_events", "fuel"), ("season_events", "stage")):
            with self.subTest(task=task, event=event), self.assertRaises(TicketRefillError):
                self.budget(task=task, event=event)
        for stage in (1, 25):
            self.assertIsInstance(self.budget(event="special", task="season_events", stage=stage), TicketBudget)
        for stage in (0, 26, True, "1"):
            with self.assertRaises(TicketRefillError):
                self.budget(event="special", task="season_events", stage=stage)
        with self.assertRaises(TicketRefillError):
            self.budget(stage=2)

    def test_refuses_legacy_preview_and_mismatched_or_malformed_grants(self):
        opt = dict(mode="race", event="D", ticket_refill=dict(event="D", mode="blue", limit=1))
        for override in (dict(refill=True), dict(mode="preview"), dict(mode="settle"), dict(event="C"),
                         dict(task_id="season_events"),
                         dict(ticket_refill=True), dict(ticket_refill=[]), dict(ticket_refill={}),
                         dict(ticket_refill=dict(event="C", mode="blue", limit=1)),
                         dict(ticket_refill=dict(event="D", mode="blue", limit=1, side="right")),
                         dict(ticket_refill=dict(event="D", mode="blue", limit=1, fuel=True))):
            with self.subTest(override=override), self.assertRaises(TicketRefillError):
                refill_budget_for(dict(opt, **override), "daily_events", "D", self.root)
        with self.assertRaises(TicketRefillError):
            refill_budget_for(dict(mode="race", refill=True), "daily_events", "D", self.root)
        for mode, limit in (("blue", 0), ("free", 1), ("free", -1), ("blue", 10000), ("blue", -2),
                            ("blue", 1.0), ("blue", "1"), ("free", False), ("blue", True), ("paid", 1)):
            with self.subTest(mode=mode, limit=limit), self.assertRaises(TicketRefillError):
                self.budget(mode, limit)
        for limit in (1, 99, 100, 1500, 9999, -1):
            self.assertEqual(self.budget("blue", limit).limit, limit)

    def test_only_left_all_tickets_kinds_and_integer_prices(self):
        free, blue = self.budget("free", 0), self.budget()
        for budget in (free, blue):
            self.assertTrue(budget.can_use("free_full", None))
            self.assertTrue(budget.can_use("free_full", 0))
            for kind in ("free", "right", "right_free", "free_one", "ad", "fuel", "oil", "pass", ""):
                self.assertFalse(budget.can_use(kind, 0))
                self.assertFalse(budget.can_use(kind, 5))
            for price in (False, True, 0.0, "0", 5):
                self.assertFalse(budget.can_use("free_full", price))
        for price in range(5, 51, 5):
            self.assertTrue(blue.can_use("paid", price))
            self.assertFalse(free.can_use("paid", price))
        for price in (None, 0, True, 4, 6, 9, -5, 55, 5.0, "5"):
            self.assertFalse(blue.can_use("paid", price))
        for kind, price in (("free_full", 5), ("right", 0), ("fuel", 10), ("paid", 5)):
            with self.assertRaises(TicketRefillError):
                free.reserve(self.before, kind, price)
        self.assertFalse(pending_event_refill(self.root))

    def test_need_confirmed_shortage_and_funds_before_any_reservation(self):
        budget = self.budget()
        for invalid in (dict(cost=0), dict(cost=3), dict(cost=True), dict(cost=1), dict(tickets=-1),
                        dict(tickets=2), dict(tickets=11), dict(tickets=False), dict(tickets=1.0),
                        dict(identity=None), dict(identity=""), dict(balance=(44, 1000)),
                        dict(balance=(100, -1)), dict(balance=(100, True)), dict(balance=(100,)),
                        dict(balance=(100, None)), dict(balance=[100, 1000])):
            with self.subTest(invalid=invalid), self.assertRaises(TicketRefillError):
                budget.reserve(replace(self.before, **invalid), "paid", 45)
        self.assertFalse(pending_event_refill(self.root))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_ticket_top_up_is_not_bound_to_a_particular_tariff(self):
        budget = self.budget("blue", 2)
        first = budget.reserve(self.before, "paid", 30)
        budget.confirm(first, replace(self.after, tickets=3, balance=(75, 1020)))
        self.assertEqual(budget.report(), dict(event="D", mode="blue", limit=2, free_used=0,
                                               paid_used=1, blue_spent=25, pending=False))
        self.assertTrue(budget.can_use("paid", 50))
        before = replace(self.before, tickets=0, balance=(75, 1020))
        second = budget.reserve(before, "paid", 50)
        budget.confirm(second, replace(self.after, balance=(76, 1020)))
        self.assertEqual((budget.report()["paid_used"], budget.report()["blue_spent"]), (2, 25))
        self.assertFalse(budget.can_use("paid", 5))
        self.assertTrue(budget.can_use("free_full", 0))
        with self.assertRaises(TicketRefillError):
            budget.reserve(before, "paid", 5)

    def test_free_does_not_spend_paid_quota_and_unlimited_is_still_single_flight(self):
        budget = self.budget("blue", -1)
        home = self.before
        for index, (kind, price) in enumerate((("free_full", None), ("paid", 10), ("paid", 15))):
            handle = budget.reserve(home, kind, price)
            self.assertTrue(pending_event_refill(self.root))
            self.assertTrue(budget.report()["pending"])
            self.assertFalse(budget.can_use("free_full", 0))
            self.assertFalse(budget.can_use("paid", 5))
            for duplicate in (budget, self.budget(event="condition"), self.budget("free", 0)):
                with self.assertRaises(TicketRefillError):
                    duplicate.reserve(home, "free_full", None)
            after = replace(home, tickets=10, balance=(home.balance[0] - (price or 0), 1000 + index))
            budget.confirm(handle, after)
            self.assertFalse(pending_event_refill(self.root))
            with self.assertRaises(TicketRefillError):
                budget.confirm(handle, after)
            home = replace(after, tickets=0)
        self.assertEqual(budget.report(), dict(event="D", mode="blue", limit=-1, free_used=1,
                                               paid_used=2, blue_spent=25, pending=False))

    def test_unconfirmed_paid_remains_blocked_for_all_events_and_other_handles(self):
        budget = self.budget()
        handle = budget.reserve(self.before, "paid", 45)
        for invalid in (dict(identity="C"), dict(cost=1), dict(tickets=1), dict(tickets=2),
                        dict(tickets=11), dict(tickets=True), dict(balance=(54, 1000)),
                        dict(balance=(55, 999)), dict(balance=(None, 1000)), dict(balance=(True, 1000))):
            with self.subTest(invalid=invalid), self.assertRaises(TicketRefillError):
                budget.confirm(handle, replace(self.after, **invalid))
            self.assertTrue(pending_event_refill(self.root))
            self.assertEqual(budget.report()["paid_used"], 0)
        other = self.budget(task="season_events", event="special", stage=2)
        with self.assertRaises(TicketRefillError):
            other.confirm(handle, self.after)
        with self.assertRaises(TicketRefillError):
            budget.confirm(object(), self.after)
        self.assertTrue(other.report()["pending"])
        self.assertFalse(other.can_use("free_full", 0))
        budget.confirm(handle, self.after)
        self.assertFalse(pending_event_refill(self.root))
        self.assertEqual(budget.report()["blue_spent"], 45)

    def test_mutation_of_nested_identity_cannot_change_the_reserved_stage(self):
        budget = self.budget(task="season_events", event="special", stage=4)
        first = replace(self.before, identity=(object(), {"stage": [4]}))
        handle = budget.reserve(first, "paid", 30)
        first.identity[1]["stage"][0] = 5
        with self.assertRaises(TicketRefillError):
            budget.confirm(handle, replace(first, tickets=10, balance=(70, 1000)))
        self.assertTrue(budget.report()["pending"])

    def test_old_handle_cannot_unlock_a_later_transaction_on_the_same_budget(self):
        budget = self.budget("blue", 1)
        first = budget.reserve(self.before, "free_full", 0)
        budget.confirm(first, replace(self.before, tickets=10))
        self.assertTrue(budget.can_use("paid", 45))
        second = budget.reserve(self.before, "paid", 45)
        with self.assertRaises(TicketRefillError):
            budget.confirm(first, self.after)
        self.assertTrue(pending_event_refill(self.root))
        budget.confirm(second, self.after)
        self.assertEqual(budget.report(), dict(event="D", mode="blue", limit=1, free_used=1,
                                               paid_used=1, blue_spent=45, pending=False))

    def test_later_legacy_intent_blocks_confirmation_and_all_future_reservations(self):
        budget = self.budget()
        handle = budget.reserve(self.before, "paid", 45)
        legacy = self.root / "config/daily-event-tickets/refill-2.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"{")
        with self.assertRaises(TicketRefillError):
            budget.confirm(handle, self.after)
        self.assertTrue(budget.report()["pending"])
        self.assertFalse(self.budget("free", 0).can_use("free_full", 0))

    def test_free_rejects_debit_and_single_natural_recovery(self):
        budget = self.budget("free", 0)
        home = replace(self.before, cost=1, tickets=0, balance=(5, 0))
        handle = budget.reserve(home, "free_full", 0)
        for after in (replace(home, tickets=10, balance=(4, 0)), replace(home, tickets=1)):
            with self.assertRaises(TicketRefillError):
                budget.confirm(handle, after)
            self.assertTrue(pending_event_refill(self.root))
        budget.confirm(handle, replace(home, tickets=10, balance=(7, 2)))
        self.assertEqual(budget.report()["free_used"], 1)
        self.assertEqual(budget.report()["blue_spent"], 0)

    def test_pending_legacy_refill_has_priority_even_if_new_budget_was_already_created(self):
        budget = self.budget()
        original = self.root / "config/daily-event-tickets/refill-1.json"
        original.parent.mkdir(parents=True)
        original.write_text(json.dumps(dict(blue=100, price=45, coins=1000)), encoding="utf-8")
        self.assertTrue(pending_event_refill(self.root))
        for kind, price in (("paid", 45), ("free_full", None)):
            self.assertFalse(budget.can_use(kind, price))
            with self.assertRaises(TicketRefillError):
                budget.reserve(self.before, kind, price)
        receipt = original.with_suffix(".verified")
        receipt.write_text(json.dumps(dict(blue=55, tickets=10, coins=1000)), encoding="utf-8")
        self.assertFalse(pending_event_refill(self.root))
        self.assertTrue(budget.can_use("paid", 45))

    def test_torn_or_changed_intent_is_not_a_receipt(self):
        budget = self.budget()
        handle = budget.reserve(self.before, "paid", 45)
        path = self.root / "config/event-ticket-refills/pending.json"
        before = json.loads(path.read_bytes())
        self.assertNotIn("identity", before)
        path.write_bytes(b"{")
        with self.assertRaises(TicketRefillError):
            budget.confirm(handle, self.after)
        self.assertTrue(pending_event_refill(self.root))
        self.assertFalse(self.budget("free", 0).can_use("free_full", None))

    def test_failed_durability_never_returns_a_permission_or_clears_pending(self):
        budget = self.budget()
        with patch("ma9_agent.event_refill_budget.os.fsync", side_effect=OSError("full")):
            with self.assertRaises(TicketRefillError):
                budget.reserve(self.before, "paid", 45)
        self.assertTrue(pending_event_refill(self.root))
        self.assertEqual(budget.report()["paid_used"], 0)

    def test_failed_receipt_write_keeps_the_original_intent(self):
        budget = self.budget("free", 0)
        handle = budget.reserve(self.before, "free_full", None)
        with patch("ma9_agent.event_refill_budget.os.fsync", side_effect=OSError("full")):
            with self.assertRaises(TicketRefillError):
                budget.confirm(handle, replace(self.after, balance=self.before.balance))
        self.assertTrue(pending_event_refill(self.root))
        self.assertEqual(budget.report()["free_used"], 0)

    def test_two_workers_cannot_acquire_the_same_global_permission(self):
        gate = threading.Barrier(2)

        def attempt(event):
            budget = self.budget("free", 0, event=event)
            gate.wait(timeout=5)
            try:
                return budget.reserve(self.before, "free_full", None)
            except TicketRefillError:
                return None

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(attempt, ("B", "hunt")))
        self.assertEqual(sum(handle is not None for handle in results), 1)
        self.assertTrue(pending_event_refill(self.root))
