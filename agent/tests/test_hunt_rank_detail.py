"""Selection-only ranking hunt checks. No touch channel or race controller is used."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import numpy as np

from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.chart import Fail, Go, Press, Wait
from ma9_agent.engine.daily_event_flow import HuntRound, _at_ticketed_detail, _handle_picker_outcome
from ma9_agent.engine.daily_event_refill import RefillRequest, check_detail
from ma9_agent.engine.evidence import Control, Observation, PageRead, Risk, RiskReport, Sighting
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.hunt_rank_detail import HuntRankDetail
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.viewport import bind_capture, layout_of_frame


TITLE = "Nissan GTR-50 Italdesign"
HEAD = "GTR-50 ITALDESIG"
TAIL = "TR-50 ITALDESIGN"
WHOLE = "GTR-50 ITALDESIGN"
WALLET = (2500, 80000)
FINGERPRINT = ("347.4", "84.95", "70.94", "62.08")


def observation(seq, model, *, make="NISSAN", rating="3,920/4,127", label_score=.995,
                at=None, paint=True, page="detail", **changes):
    f = np.full((800, 1280, 3), 26, dtype=np.uint8)
    rows = []

    def label(text, box, confidence=.998):
        x, y, w, h = box
        rows.append(dict(text=text, box=list(box), confidence=confidence))
        if paint:
            f[y:y+h, x:x+w] = 236
            f[y+3:y+h-3, x+3:x+w-3:3] = 18

    label(make, (171, 118, 92, 25))
    if isinstance(model, tuple):
        label(model[0], (171, 143, 88, 31), label_score)
        label(model[1], (308, 143, 96, 31), label_score)
    else:
        label(model, (171, 143, 235, 31), label_score)
    label("性能分", (978, 119, 62, 25))
    label(rating, (856, 138, 187, 34))
    facts = dict(blue_tokens=WALLET[0], coins=WALLET[1], fuel=5, tank=5, touchdrive=True,
                 score=3920, figures=FINGERPRINT, price=2, tickets=5, playable=True, pulse=False)
    facts.update(changes)
    controls = {"票券发车": Control("开始", (1100, 720))} if facts.get("tickets") in (2, 3, 4, 5, 6) else {}
    stamp = 2.+1.5*seq if at is None else at
    return Sighting(Observation(seq, stamp, f, tuple(rows), done=stamp+.1, ocr_done=stamp+1.0), page,
                    PageRead((3920,), facts, controls))


def context(tickets=5):
    vehicles = (dict(id="one", title=TITLE, **{"class": "A"}),
                dict(id="other", title="Lamborghini Miura Concept", **{"class": "B"}))
    port = NS(_vehicles=vehicles, ticket_refiller=Mock(), host=Mock(), event_arg="hunt_rank",
              hunt_session=NS(ranked=True, entered=False, stopped=""))
    memo = HuntRound(port, hub_seen=True, event_identity=TITLE, car_title=TITLE, ticket_cost=2, tickets_before=tickets)
    purse = Purse()
    purse.known = WALLET
    run = NS(memo=memo, purse=purse, log=Mock(), last_input_at=1., inputs=1, state_visits=1,
             launched=False, race=None, permit=None)
    if tickets < 2:
        memo.refill_request = RefillRequest("hunt_rank", TITLE, 2, tickets, WALLET, purse.session, port.ticket_refiller)
    return run


class HuntRankDetailTests(unittest.TestCase):
    def test_adjacent_overlap_yields_the_current_score_and_preserves_launch_checks(self):
        run, probe = context(), HuntRankDetail()
        for i, label in enumerate((HEAD, TAIL), 1):
            seen = observation(i, label)
            run.purse.watch(seen)
            picked = probe.observe(run, seen)
            if i == 1:
                self.assertIsInstance(picked, Wait)
        self.assertIs(picked.status, PickerStatus.READY)
        self.assertEqual((picked.candidate.title, picked.candidate.max_score), (TITLE, 4127))
        self.assertEqual((picked.car.score, picked.car.figures, picked.car.fuel, picked.car.tank),
                         (3920, FINGERPRINT, 5, 5))
        run.memo.selection = picked
        self.assertEqual(_handle_picker_outcome(run, picked), Go("launch"))
        self.assertEqual(_at_ticketed_detail(run, seen), Wait("balance_unsteady"))
        third = observation(3, WHOLE)
        run.purse.watch(third)
        decision = _at_ticketed_detail(run, third)
        self.assertIsInstance(decision, Press)
        self.assertIs(decision.effect, Effect.START_RACE)
        self.assertEqual(decision.facts["vehicle_title"], TITLE)
        self.assertEqual(decision.facts["price"], 2)
        self.assertIsInstance(_at_ticketed_detail(run, observation(4, WHOLE, score=3600)), Fail)
        run.memo.port.host.tap.assert_not_called()

    def test_exact_stable_plate_and_wrap_both_require_two_fresh_frames(self):
        for first, last in ((WHOLE, WHOLE), (TAIL, HEAD), (("ESIGN", "GTR-50"), HEAD)):
            with self.subTest(first=first):
                run, probe = context(), HuntRankDetail()
                self.assertIsInstance(probe.observe(run, observation(1, first)), Wait)
                self.assertIsInstance(probe.observe(run, observation(2, last)), PickerResult)

    def test_rating_or_shared_suffix_never_reconstructs_a_name(self):
        for first, last in ((HEAD, HEAD), (TAIL, TAIL), ("O ITALDESIGN", "50 ITALDESIGN"),
                            ("GTR-50 ITA", "LDESIGN"), ("GTR-60 ITALDESIG", TAIL),
                            ("GTR-50 ITALDESIG", "TR-5O ITALDESIGN"), ("", WHOLE)):
            with self.subTest(first=first, last=last):
                run, probe = context(), HuntRankDetail()
                self.assertIsInstance(probe.observe(run, observation(1, first)), Wait)
                self.assertIsInstance(probe.observe(run, observation(2, last)), Wait)

    def test_foreign_brand_and_nonunique_model_do_not_pass(self):
        run, probe = context(), HuntRankDetail()
        for i in (1, 2):
            self.assertIsInstance(probe.observe(run, observation(i, WHOLE, make="OTHER")), Wait)
        run.memo.port._vehicles += (dict(id="more", title="Nissan GTR-50 Italdesign Edition"),)
        self.assertIsInstance(probe.observe(run, observation(3, HEAD)), Wait)
        self.assertIsInstance(probe.observe(run, observation(4, TAIL)), Wait)
        run.memo.port._vehicles += (dict(id="copy", title=TITLE),)
        self.assertIsInstance(probe.observe(run, observation(5, WHOLE)), Fail)

    def test_first_or_second_frame_ambiguity_invalidates_the_pair(self):
        for changes in (dict(make="LAMBORGHINI"), dict(label_score=.72), dict(rating="4,127/3,920"),
                        dict(rating="3,920/4,300"), dict(score=3900), dict(fuel=4), dict(tank=6), dict(tickets=6),
                        dict(figures=("347.4", "84.95", "70.95", "62.08")), dict(figures=(WHOLE,)),
                        dict(paint=False), dict(blocked="price"), dict(pulse=True), dict(touchdrive=False),
                        dict(playable=False), dict(page="purchase"), dict(blue_tokens=None), dict(tickets=None)):
            with self.subTest(changes=changes):
                run, probe = context(), HuntRankDetail()
                probe.observe(run, observation(1, HEAD))
                self.assertIsInstance(probe.observe(run, observation(2, TAIL, **changes)), Wait)
                self.assertIsInstance(probe.observe(run, observation(3, TAIL)), Wait)

    def test_sequence_gap_partial_frame_overlay_or_reconnect_cannot_complete_a_name(self):
        for issue in ("same", "gap", "delay", "before", "session", "input", "incomplete", "reused", "overlay", "edge"):
            with self.subTest(issue=issue):
                run, probe = context(), HuntRankDetail()
                probe.observe(run, observation(1, HEAD))
                row = observation(2, TAIL)
                change = dict(same=dict(seq=1), gap=dict(seq=3), delay=dict(at=36., done=36.1),
                              before=dict(at=.2), incomplete=dict(complete=False), reused=dict(ocr_reused=True))
                if issue == "overlay":
                    bind_capture(row.obs.frame, layout=layout_of_frame(row.obs.frame), overlay=(180, 122, 250, 175))
                if issue == "edge":
                    bind_capture(row.obs.frame, layout=layout_of_frame(row.obs.frame), overlay=(165, 141, 178, 173))
                if issue == "session":
                    run.purse.reconnect()
                    run.purse.known = WALLET
                if issue == "input":
                    run.inputs += 1
                row = replace(row, obs=replace(row.obs, **change.get(issue, {})))
                self.assertIsInstance(probe.observe(run, row), Wait)

    def test_no_hub_or_guard_bypass(self):
        for change in ("not_seen", "identity", "unsent", "permit", "launched", "open", "risk", "price", "tickets"):
            with self.subTest(change=change):
                run, probe = context(), HuntRankDetail()
                probe.observe(run, observation(1, HEAD))
                row = observation(2, TAIL)
                if change == "not_seen": run.memo.hub_seen = False
                if change == "identity": run.memo.event_identity = "Other"
                if change == "unsent": run.inputs = 0
                if change == "permit": run.permit = object()
                if change == "launched": run.launched = True
                if change == "open": run.race = object()
                if change == "risk": row = replace(row, raw=RiskReport(Risk.OFFER))
                if change == "price": row = observation(2, TAIL, price=1)
                if change == "tickets": row = observation(2, TAIL, tickets=4)
                self.assertIsInstance(probe.observe(run, row), Fail)
                run.memo.port.host.tap.assert_not_called()

    def test_verified_balance_decrease_keeps_wallet_fault(self):
        run, probe = context(), HuntRankDetail()
        for i in (1, 2, 3):
            row = observation(i, WHOLE, blue_tokens=WALLET[0]-1)
            run.purse.watch(row)
            if i < 3:
                self.assertIsInstance(probe.observe(run, row), Wait)
        with self.assertRaises(FaultError) as caught:
            probe.observe(run, row)
        self.assertIs(caught.exception.fault, Fault.WALLET)

    def test_low_tickets_only_enter_existing_refill_check_for_this_hunt(self):
        for remaining in (0, 1):
            run, probe = context(remaining), HuntRankDetail()
            for i in (1, 2):
                row = observation(i, WHOLE, tickets=remaining)
                run.purse.watch(row)
                result = probe.observe(run, row)
            self.assertIsInstance(result, PickerResult)
            run.memo.selection = result
            self.assertEqual(_handle_picker_outcome(run, result), Go("refill_check"))
            third = observation(3, WHOLE, tickets=remaining)
            run.purse.watch(third)
            self.assertEqual(check_detail(run, third), Go("refill"))
            run.memo.port.ticket_refiller.refill.assert_not_called()
            run.memo.port.host.tap.assert_not_called()

    def test_shortfall_without_exact_request_is_not_an_eligible_car(self):
        for issue in ("missing", "event", "identity", "cost", "session", "balance", "preview", "spent"):
            run, probe = context(1), HuntRankDetail()
            bad = dict(event="hunt", identity="Another car", cost=1, session="another", balance=(15, 80))
            if issue in bad:
                run.memo.refill_request = replace(run.memo.refill_request, **{issue: bad[issue]})
            if issue == "missing": run.memo.refill_request = None
            if issue == "preview": run.memo.preview = True
            if issue == "spent": run.memo.refill_attempted = True
            self.assertIsInstance(probe.observe(run, observation(1, WHOLE, tickets=1)), Fail, issue)
            run.memo.port.ticket_refiller.refill.assert_not_called()
