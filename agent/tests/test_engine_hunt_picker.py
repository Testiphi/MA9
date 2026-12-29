"""Exercise hunt ranking and the two picker rechecks without authorizing a start."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import numpy as np

from engine_kit import FIGURES, VirtualClock
from ma9_agent.engine.car_picker import (
    CarCandidate, CarPicker, DailyEventCarPolicy, PickerStatus, PolicyAction, ScanSummary,
    ViewportMemory, canonical_car_key,
)
from ma9_agent.engine.evidence import Car, Observation, PageRead, Risk, RiskReport, Sighting
from ma9_agent.engine.hunt_picker import hunt_policy


def card(title, score, *, fuel=5, x=200):
    return CarCandidate("id-" + canonical_car_key(title), title, score, 4000, fuel, 5, 4, 5,
                        (x, 310), (x - 150, 196, 454, 227), fuel > 0, False)


VIPER = card("Dodge Viper ACR", 2827)
SARTHE = card("Vencer Sarthe", 3185)
ROMA = card("Ferrari Roma", 3061, x=700)
MIURA = card("Lamborghini Miura Concept", 3575, x=700)


def policy(*, targets=(VIPER.title, SARTHE.title, ROMA.title), drained=(), excluded=(),
           general=True, floor=None, verified=(), stop=False):
    # The hunt planner owns the score floor and exceptions. Use a spy to test delegation.
    allowed = {canonical_car_key(name) for name in targets}
    denied = frozenset(canonical_car_key(name) for name in excluded)

    def accepts(title, score):
        key = canonical_car_key(title)
        return (not stop and bool(key) and key not in denied and type(score) is int and score > 0
                and (general or key in allowed) and (floor is None or score > floor or key in verified))

    plan = NS(priority_cars=targets, excluded_keys=denied, min_score=floor, full_keys=frozenset(verified),
              allow_any_fallback=general, stop=stop, reason="hunt_stopped", accepts=Mock(side_effect=accepts))
    return hunt_policy(plan, drained)


def scan(rule, pages, *, swept=False, left=False, right=False):
    memory = ViewportMemory()
    for step, visible in enumerate(pages):
        unknown = memory.observe(step, visible, is_eligible=rule.is_eligible)
    summary = ScanSummary(step, left, right, swept, unknown, seen_ids=tuple(memory.resolved),
                          fuelled_seen_ids=tuple(memory.fuelled), candidates_seen=memory.resolved_candidates())
    return rule.decide(visible, summary)


class HuntPolicyTests(unittest.TestCase):
    def test_names_are_normalized_but_the_catalog_title_is_returned(self):
        rule = policy(targets=("DODGE VIPER ACR", "Ferrari ROMA"))
        self.assertIsInstance(rule, DailyEventCarPolicy)
        action, chosen, _ = scan(rule, [(ROMA, VIPER)], left=True)
        self.assertEqual((action, chosen), (PolicyAction.PICK, VIPER))
        self.assertEqual(chosen.title, "Dodge Viper ACR")
        rule.plan.accepts.assert_any_call("Dodge Viper ACR", 2827)

    def test_searches_for_higher_priority_and_rewinds_when_only_an_earlier_target_is_available(self):
        rule = policy()
        dry = replace(VIPER, fuel=0, playable=False)
        self.assertEqual(scan(rule, [(dry, ROMA)], left=True)[0], PolicyAction.SCROLL_NEXT)
        self.assertEqual(scan(rule, [(dry, ROMA), (SARTHE, MIURA)])[:2], (PolicyAction.PICK, SARTHE))
        prior = [(dry, ROMA), (MIURA,)]
        self.assertEqual(scan(rule, prior, swept=True, right=True)[0], PolicyAction.SCROLL_PREV)
        self.assertEqual(scan(rule, prior + [(ROMA,)], swept=True, left=True)[:2], (PolicyAction.PICK, ROMA))

    def test_failed_drained_and_low_ranked_cars_cannot_reappear_as_fallback(self):
        rule = policy(excluded=["DODGE VIPER ACR", MIURA.title], drained=["Vencer Sarthe"], floor=3050)
        self.assertEqual(scan(rule, [(VIPER, SARTHE, ROMA, MIURA)])[:2], (PolicyAction.PICK, ROMA))
        self.assertEqual(scan(rule, [(VIPER, SARTHE, MIURA)], swept=True)[0], PolicyAction.EMPTY)
        self.assertFalse(rule.is_eligible(replace(ROMA, score=3050)))
        exception = policy(floor=3200, verified={"dodgeviperacr"})
        self.assertTrue(exception.is_eligible(VIPER))
        self.assertFalse(exception.is_eligible(ROMA))

    def test_only_a_complete_unambiguous_survey_allows_general_ranking(self):
        rule = policy(targets=())
        self.assertEqual(scan(rule, [(MIURA,)], left=True)[0], PolicyAction.SCROLL_NEXT)
        self.assertEqual(scan(rule, [(MIURA,)], right=True)[0], PolicyAction.UNSURE)
        self.assertEqual(scan(rule, [()], swept=True, right=True)[0], PolicyAction.EMPTY)
        self.assertEqual(scan(rule, [(MIURA,), (ROMA,)], swept=True, right=True)[0], PolicyAction.SCROLL_PREV)
        self.assertEqual(scan(rule, [(ROMA,), (MIURA,)], swept=True, right=True)[:2], (PolicyAction.PICK, MIURA))
        for unreadable in (replace(VIPER, title=None), replace(VIPER, uncertain=True),
                           replace(VIPER, score=None), replace(VIPER, score=True)):
            with self.subTest(card=unreadable):
                self.assertEqual(scan(rule, [(unreadable, MIURA)], swept=True, right=True)[0], PolicyAction.UNSURE)

    def test_stop_or_target_only_plans_never_pick_a_general_car(self):
        self.assertEqual(scan(policy(stop=True), [(VIPER, MIURA)], swept=True)[0], PolicyAction.UNSURE)
        self.assertEqual(scan(policy(general=False), [(MIURA,)], swept=True)[0], PolicyAction.EMPTY)
        unknown = replace(VIPER, uncertain=True)
        self.assertEqual(scan(policy(), [(unknown, ROMA, MIURA)], swept=True)[0], PolicyAction.UNSURE)
        self.assertEqual(scan(policy(), [(VIPER, replace(MIURA, uncertain=True))])[:2], (PolicyAction.PICK, VIPER))

    def test_swipe_budget_does_not_force_fallback(self):
        rule = policy()
        action, chosen, _ = rule.decide((ROMA, MIURA), ScanSummary(8, False, False, False, 0))
        self.assertEqual((action, chosen), (PolicyAction.UNSURE, None))


class HuntSelectionEvidenceTests(unittest.TestCase):
    def pick(self, candidate, *, recheck=None, detail_score=None, general=False):
        rule = policy(targets=() if general else (candidate.title,))
        clock = VirtualClock()
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        garage = Sighting(Observation(1, 0., frame), "daily_event_garage")
        detail = Sighting(Observation(2, .1, frame), "detail", PageRead(facts=dict(
            score=candidate.score if detail_score is None else detail_score, figures=FIGURES,
            fuel=candidate.fuel, tank=candidate.capacity, touchdrive=True,
        )))
        tapped = []
        gateway = NS(look=lambda **kwargs: detail if tapped else garage, foreign_input=lambda: None,
                     tracker=NS(streak=2))
        reader = NS(last_at_tail=True, read_visible=Mock(side_effect=lambda *a, **kw: (candidate,)))
        if recheck is not None:
            reader.read_visible.side_effect = [(candidate,), (recheck,)] * 5
        scroller = NS(garage_pages={"daily_event_garage"}, ensure_origin=lambda *, arrival=None: (garage, True),
                      wait_settled_garage=lambda: garage)
        picker = CarPicker(gateway, clock, reader, scroller, rule, max_swipes=1,
                           tap_fn=lambda *point: tapped.append(point) or True)
        return picker.pick(), tapped

    def test_picker_exports_catalog_name_and_explicit_fallback_flag(self):
        for candidate, general in ((VIPER, False), (MIURA, True)):
            result, tapped = self.pick(candidate, general=general)
            self.assertEqual(result.status, PickerStatus.READY)
            self.assertEqual(result.facts["vehicle_title"], candidate.title)
            self.assertIs(result.facts["hunt_fallback"], general)
            self.assertEqual(tapped, [(candidate.box[0] + 154, 334)])

    def test_replaced_card_at_same_position_does_not_receive_a_tap(self):
        for changed in (SARTHE, replace(VIPER, score=2200), replace(VIPER, fuel=0)):
            with self.subTest(changed=changed):
                result, tapped = self.pick(VIPER, recheck=changed)
                self.assertEqual((result.status, tapped), (PickerStatus.UNSURE, []))

    def test_detail_rank_must_match_the_card(self):
        result, tapped = self.pick(VIPER, detail_score=3575)
        self.assertEqual((result.status, result.reason), (PickerStatus.UNSURE, "detail_identity_mismatch"))
        self.assertEqual(tapped, [(204, 334)])
        self.assertIsNone(policy().detail_facts(VIPER, Car(FIGURES, 2827, 5, 1)))
