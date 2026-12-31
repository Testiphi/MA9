"""Apply a single hunt plan to the regular daily-event picker, without input authority."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable, Sequence

from .car_picker.picker import CarPicker
from .car_picker.slot_ranges import decide_by_slot_order
from .car_picker.policy import DailyEventCarPolicy, candidate_keys, canonical_car_key
from .car_picker.types import CarCandidate, PolicyAction, ScanSummary
from .evidence import Car

if TYPE_CHECKING:
    from .hunt_efficiency import HuntPlan


class HuntGaragePicker(CarPicker):
    """Reacquire a surveyed target once after the carousel settles, never replay input."""

    def _reconfirm_and_tap_card(self, before, candidate, **kwargs):
        if super()._reconfirm_and_tap_card(before, candidate, **kwargs):
            return True
        # foreign_input clears tracker.last even if the tap was not acknowledged.
        last = getattr(self.gateway.tracker, "last", None)
        if (not last or last.obs.seq <= before.obs.seq or last.page not in self.scroller.garage_pages
                or not self._clean(last) or last.facts.get("price") or not candidate.vehicle_id
                or self.policy.slot_order or candidate.uncertain):
            return False
        settled = self.scroller.wait_settled_garage()
        if (settled.page not in self.scroller.garage_pages or not self._clean(settled)
                or settled.facts.get("price") or settled.obs.seq <= last.obs.seq):
            return False
        matches = [card for card in self._exclude(self._visible(settled))
                   if card.vehicle_id == candidate.vehicle_id and self.policy.matches_recheck(candidate, card)]
        return len(matches) == 1 and super()._reconfirm_and_tap_card(settled, matches[0], discovery=True)


def _seek(summary: ScanSummary, target: str = ""):
    if summary.swipes >= summary.max_swipes:
        return PolicyAction.UNSURE, None, "max_swipes_exceeded"
    if target and not summary.at_left_edge:
        return PolicyAction.SCROLL_PREV, None, f"rewind:{target}"
    if not summary.at_right_edge:
        return PolicyAction.SCROLL_NEXT, None, f"seek:{target}" if target else "survey_hunt"
    return PolicyAction.UNSURE, None, "hunt_scan_incomplete"


@dataclass(frozen=True)
class _HuntPolicy(DailyEventCarPolicy):
    plan: HuntPlan = field(kw_only=True)
    _anchors: dict = field(default_factory=dict, init=False, compare=False, repr=False)

    def _slot_choice(self, visible, summary):
        # SlotIndexTracker may number an unanchored window. Require an origin or
        # a matching, unique overlap with a window already traced to that origin.
        if summary.at_left_edge:
            self._anchors.clear()
        current, slots = {}, set()
        for card in visible:
            if type(card.slot) is not int or card.slot < 1 or card.slot in slots:
                return PolicyAction.UNSURE, None, "hunt_slot_unconfirmed"
            slots.add(card.slot)
            if card.vehicle_id and card.title and not card.uncertain:
                current[card.slot] = (card.vehicle_id, canonical_car_key(card.title))
        if not summary.at_left_edge:
            overlap = self._anchors.keys() & current.keys()
            if not overlap or any(self._anchors[k] != current[k] for k in overlap):
                return PolicyAction.UNSURE, None, "hunt_slot_unanchored"
        if len(set(current.values())) != len(current):
            return PolicyAction.UNSURE, None, "hunt_slot_ambiguous"
        if slots.intersection(self.slot_order) - current.keys():
            return PolicyAction.UNSURE, None, "hunt_slot_unconfirmed"
        self._anchors.update(current)

        def eligible(card):
            return (self._anchors.get(card.slot) == (card.vehicle_id, canonical_car_key(card.title))
                    and self.is_eligible(card))

        return decide_by_slot_order(self.slot_order, visible, summary, is_eligible=eligible)


    def is_eligible(self, candidate: CarCandidate) -> bool:
        return (super().is_eligible(candidate)
                and not candidate_keys(candidate).intersection(self.drained_ids)
                and self.plan.accepts(candidate.title, candidate.score))

    def matches_recheck(self, chosen: CarCandidate, fresh: CarCandidate) -> bool:
        """A card at the same position alone cannot identify a blueprint car."""
        return (self.is_eligible(chosen) and self.is_eligible(fresh) and fresh.vehicle_id == chosen.vehicle_id
                and canonical_car_key(fresh.title) == canonical_car_key(chosen.title)
                and fresh.score == chosen.score and fresh.capacity == chosen.capacity
                and fresh.fuel >= chosen.fuel)

    def detail_facts(self, chosen: CarCandidate, car: Car) -> dict[str, bool] | None:
        if (not self.is_eligible(chosen) or not self.plan.accepts(chosen.title, car.score)
                or car.score != chosen.score or car.tank != chosen.capacity
                or type(car.fuel) is not int or type(chosen.capacity) is not int
                or car.fuel < min(chosen.fuel, chosen.capacity)):
            return None
        return {"hunt_fallback": canonical_car_key(chosen.title) not in self._ordered_targets()}

    def decide(self, visible: Sequence[CarCandidate], summary: ScanSummary):
        if self.plan.stop:
            return PolicyAction.UNSURE, None, self.plan.reason or "hunt_stopped"
        if self.slot_order:
            return self._slot_choice(visible, summary)
        eligible = [c for c in visible if self.is_eligible(c)]
        on_screen = {canonical_car_key(c.title): c for c in eligible}
        seen = {canonical_car_key(key) for key in summary.seen_ids}
        available = {canonical_car_key(key) for key in summary.fuelled_seen_ids}
        uncertain = bool(summary.uncertain_count) or not (summary.candidates_seen or visible)
        if (summary.swept_to_end or summary.at_right_edge) and not available and not eligible:
            return self._finish_without_pick(summary)
        for card in (*summary.candidates_seen, *visible):
            title = canonical_car_key(card.title)
            if (card.uncertain or not title
                    or (card.playable and (type(card.score) is not int or card.score <= 0))):
                uncertain = True
                seen.discard(title)
                available.discard(title)
                continue
            seen.add(title)
            if self.is_eligible(card):
                available.add(title)
            else:
                available.discard(title)

        for target in self._ordered_targets():
            if target in on_screen:
                return PolicyAction.PICK, on_screen[target], f"priority:{target}"
            if target in available:
                return _seek(summary, target)
            if target not in seen:
                if not summary.swept_to_end:
                    return _seek(summary)
                if uncertain:
                    return PolicyAction.UNSURE, None, "hunt_priority_unconfirmed"

        # Reaching the right edge without the origin, or missing a rank, cannot
        # establish either the strongest available car or a verified empty list.
        if not summary.swept_to_end:
            return _seek(summary)
        if uncertain:
            return PolicyAction.UNSURE, None, "hunt_cards_unconfirmed"
        if not self.allow_any_fallback:
            return self._finish_without_pick(summary)
        return self._decide_general(visible, eligible, summary)


def hunt_policy(plan: HuntPlan, drained_ids: Iterable[str]) -> DailyEventCarPolicy:
    """Only titles verified by the card reader are candidates for hunt objectives."""
    drained = frozenset(canonical_car_key(value) for value in drained_ids)
    excluded = drained | plan.excluded_keys
    targets = tuple(name for name in plan.priority_cars if canonical_car_key(name) not in excluded)
    return _HuntPolicy(plan=plan, priority_cars=targets, drained_ids=drained,
                       allow_any_fallback=plan.allow_any_fallback, prefer_highest_score=True,
                       strict_priority_order=True)
