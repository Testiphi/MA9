"""End-only hunt recovery uses normal receipts and grants neither credit nor another start."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from ma9_agent.engine.daily_event_flow import HuntRound, _at_ticketed_detail
from ma9_agent.engine.hunt_return import close_finished_hunt
from ma9_agent.engine.ledger import ENTERED, FINISHED, PRESSED, UNCREDITED, StartLedger
from ma9_agent.engine.purse import Purse


class ReturnTests(unittest.TestCase):
    def scenario(self, *, finished=True):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        folder = base / "debug" / "engine"
        logs = folder.parent / "android_runs"
        logs.mkdir(parents=True)
        epoch = 1798347300.
        clock = NS(wall=lambda: epoch)
        book = StartLedger(folder / "starts.jsonl", clock.wall)
        permit = book.reserve("daily.hunt", before=(500, 1000), tickets=3, price=2,
                              event_identity="Objective", vehicle_title="Chosen", session="previous")
        book.arm(permit)
        book.advance(PRESSED, delivered=True)
        epoch += 3
        book.advance(ENTERED)
        epoch += 39
        if finished:
            book.advance(FINISHED)
        reason = "wallet: ticket_reconcile_mismatch:3->6:cost=2; start 1 of daily.hunt is finished."
        events = [
            dict(event="job", at=epoch-43, name="daily.hunt"),
            dict(event="dispatch", at=epoch-42, page="detail", control="票券发车", verdict="sent"),
            dict(event="race", at=epoch-1, status="finished_race", reason="screen:result", progress=100,
                 takeover=False, input_failures=0),
            *(dict(event="dispatch", at=epoch+i, page=page, control=control, verdict="sent")
              for i, (page, control) in enumerate([("solo_result", "继续"), ("rewards", "继续"),
                                                   ("triple_offer", "错失机会"), ("receipt", "继续")])),
            dict(event="page", at=epoch+5, page="daily_hunt_hub"),
            dict(event="end", at=epoch+6, fault="wallet", state="settle", result="ticket_reconcile_mismatch:3->6:cost=2"),
            dict(event="campaign_end", at=epoch+7, reason=reason, status="halted"),
        ]
        (folder / "journal.jsonl").write_text("\n".join(json.dumps(r) for r in events), encoding="utf-8")
        epoch += 8
        report = dict(ok=False, task_id="daily_events", status="safety_stopped", stop_reason=reason,
                      report=dict(event="hunt", mode="race", engine="state_machine", terminal="halted",
                                  starts_sent=1, rounds_settled=0, race_in_flight=True,
                                  session=f"engine-{int(epoch)*10**9}"))
        (logs / "recent_daily_events.json").write_text(json.dumps(report), encoding="utf-8")
        return NS(clock=clock, gateway=NS(purse=Purse()), ledger=book, folder=folder, data_root=base,
                  stopping=lambda: False, observer=Mock(), journal=Mock(), tap=Mock())

    def test_recovered_terminal_does_not_change_income_or_history(self):
        h = self.scenario()
        prior = h.ledger.path.read_bytes()
        with patch("ma9_agent.engine.hunt_return._observe_return", return_value=(500, 1000)):
            self.assertIs(close_finished_hunt(h)["credited"], False)
            self.assertIsNone(close_finished_hunt(h))
        self.assertTrue(h.ledger.path.read_bytes().startswith(prior))
        book = StartLedger(h.ledger.path, h.clock.wall)
        self.assertEqual(book.income(), {})
        self.assertFalse(book.in_flight)
        self.assertEqual((len(book.entries), book.entries[1].phase), (1, UNCREDITED))
        h.tap.assert_not_called()

    def test_no_recovery_of_real_inflight_or_later_task_or_mismatching_history(self):
        for problem in ("inflight", "lost", "changed", "used", "expired"):
            with self.subTest(problem=problem):
                h = self.scenario(finished=problem != "inflight")
                log = h.folder / "journal.jsonl"
                if problem == "lost":
                    log.write_text(log.read_text("utf8").replace('"sent"', '"unsure"', 1), encoding="utf8")
                if problem == "changed":
                    log.write_text(log.read_text("utf8").replace("3->6", "4->6"), encoding="utf8")
                if problem == "used":
                    (h.folder.parent / "android_runs" / "zzz_other.json").write_text("{}", encoding="utf8")
                if problem == "expired":
                    h.clock.wall = lambda: 1798351300.
                with patch("ma9_agent.engine.hunt_return._observe_return") as confirm:
                    with self.assertRaises(ValueError):
                        close_finished_hunt(h)
                    confirm.assert_not_called()
                self.assertTrue(h.ledger.in_flight)
                h.tap.assert_not_called()

    def test_verified_ticket_button_still_requires_sufficient_stock(self):
        from ma9_agent.engine.evidence import Car, Observation, PageRead, Sighting
        from ma9_agent.engine.gateway import Effect

        memo = HuntRound(NS(), hub_seen=True, event_identity="Objective", tickets_before=8, ticket_cost=2)
        memo.selection = NS(car=Car(None, 3100, 4, 3), facts={})
        run = NS(memo=memo, purse=Mock())
        for meter in (None, 3, 0, 1, 2, 10):
            facts = dict(tickets=meter, price=2, touchdrive=True, playable=True, score=3100, tank=4, fuel=3)
            observed = Sighting(Observation(1, 0., None, ()), "detail",
                                PageRead(facts=facts, controls={"票券发车": object()}))
            decision = _at_ticketed_detail(run, observed)
            if meter is None:
                self.assertEqual(decision.reason, "ticket_count_unconfirmed")
            elif meter < 2:
                self.assertEqual(decision.facts["reason"], "tickets_exhausted")
            else:
                self.assertEqual((decision.effect, decision.facts["price"]), (Effect.START_RACE, 2))
            facts["price"] = 3
            self.assertEqual(_at_ticketed_detail(run, observed).reason, "unexpected_ticket_cost")
