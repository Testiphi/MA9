"""Loot round state, garage selection and zero-ticket launch checks."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping, Protocol
from ..screen_probe import detail_vehicle
from ..viewport import layout_of_frame
from .car_picker.slot_ranges import decide_by_slot_order
from .solo_memo_and_priority import SoloCards
from .car_picker import (CarPicker, LootCarPolicy, PickerResult, PickerStatus, PolicyAction,
                         candidate_keys, canonical_car_key)
from .car_picker.card_reader import _read_card_fuel
from .car_picker.types import SwipeOpenedDetail
from .chart import Fail, Finish, Go, Press, Run, Wait
from .evidence import Car, Control, Sighting
from .gallery_navigation import GalleryRecovery
from .gateway import Effect
from .loot_cycle_bridge import RoundBoundary
from .loot_ticket_policy import TICKETS_PER_RACE, start_barrier
from .mp_flow import Drive
from .recovery import Fault


class LootPort(Protocol):
    event_context_verified: bool

    def seek_gallery(self) -> bool: ...
    def choose(self, run: Run) -> PickerResult: ...
    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive: ...
    def on_settled(self, facts: Mapping[str, Any]) -> None: ...


@dataclass
class LootRound:
    port: LootPort
    preview: bool = False
    before_launch: Callable[..., str | None] | None = None
    on_settled: Callable[[Mapping[str, Any]], None] | None = None
    garage_request_input: int | None = None  # Input count before the first attempt to open the garage.
    garage_arrival: Sighting | None = None  # Discovery only. The picker must recheck before tapping.
    legacy_hub_entry: bool = False
    auto_claim_dispatched: bool = False
    auto_claim_attempts: int = 0
    auto_claim_at: float = float("-inf")
    auto_claim_reward_seen: bool = False
    auto_claim_done: bool = False
    reveal_sample: tuple[int, Control] | None = None
    reveal_attempts: int = 0
    reveal_at: float = float("-inf")
    gallery_sweeps: int = 0
    mid_right_entry: bool = False
    recovery: GalleryRecovery = field(default_factory=GalleryRecovery)
    leaving_club: bool = False
    solo_at: float | None = None
    gallery_since: float | None = None
    preview_requested: bool = False
    preview_target: Control | None = None
    entry_attempts: int = 0
    claim_attempts: int = 0
    inspected: list = field(default_factory=list)
    preview_uncertain: bool = False
    preview_retries: int = 0
    preview_uncertain_at: float | None = None
    selection: PickerResult | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)
    driven: bool = False
    checked_late_receipt: bool = False
    _awards: set[tuple[int, int]] = field(default_factory=set)
    _unconfirmed: set[tuple[int, int]] = field(default_factory=set)
    boundary: RoundBoundary | None = None

    @property
    def has_remaining_goal(self):
        return not self.preview and getattr(self.port, "options", {}).get("credit_sink_mode") is True

    def reset_approach(self):
        self.garage_request_input = self.garage_arrival = self.gallery_since = None
        self.legacy_hub_entry = self.leaving_club = self.mid_right_entry = False
        self.solo_at = self.preview_target = self.preview_uncertain_at = None
        self.preview_requested = self.preview_uncertain = False
        self.entry_attempts = self.preview_retries = 0
        self.inspected.clear()
        if getattr(self.port, "event_context_verified", None) is True:
            self.port.event_context_verified = False

    @property
    def awards_uncertain(self) -> bool:
        return bool(self._unconfirmed - self._awards)

    @property
    def passive_awards(self) -> tuple[int, int]:
        return sum(row[0] for row in self._awards), sum(row[1] for row in self._awards)

    def record_award(self, facts: Mapping[str, Any], sent: bool) -> None:
        blue, coins = facts.get("passive_blue"), facts.get("passive_coins")
        if type(blue) is int and type(coins) is int and blue >= 0 and coins >= 0:
            # A lingering receipt may acknowledge the same button twice. Never count it twice.
            (self._awards if sent else self._unconfirmed).add((blue, coins))
            self.result["passive_awards"] = list(self.passive_awards)

def choose_loot(run: Run) -> Any:
    began = run.clock.monotonic() if isinstance(run, Run) else None
    try:
        picked = run.memo.selection = run.memo.port.choose(run)
    finally:
        run.memo.garage_arrival = None
    score = picked.car.score if picked.car is not None else (
        picked.candidate.score if picked.candidate is not None else None
    )
    model = canonical_car_key(picked.facts.get("vehicle_title") or picked.facts.get("vehicle_id"))
    if began is not None:
        run.log("stage_result", stage="business", page="loot_garage", method="ocr",
                confirmed=picked.status is PickerStatus.READY, elapsed_ms=round((run.clock.monotonic()-began)*1000))
    from .car_picker.picker import picker_diagnostics
    run.log("choice", choice=picked.status.value, **picker_diagnostics(picked.reason, picked.facts.get("picker_counts")), score=score,
            model=model if model in ("ktm", "leaf", "ds", "zl1") else "other",
            fuel=picked.car.fuel if picked.car else None, capacity=picked.car.tank if picked.car else None)
    if picked.status is PickerStatus.READY:
        if isinstance(run, Run) and picked.detail_sighting is not None:
            run.carry_sighting(picked.detail_sighting)
        return Go("launch")
    if picked.status is PickerStatus.EMPTY:
        return Finish("empty", dict(picked.facts, reason=picked.reason or "no_car_with_fuel"))
    if picked.fault is Fault.TRANSIENT and (picked.reason.startswith("detail_not_confirmed:page=detail,")
                                            or picked.reason == "detail_identity_mismatch"):
        return Fail(Fault.HOST, "loot_detail_unconfirmed")
    if picked.reason in ("uncertain_cards_seen", "scan_not_at_end", "max_swipes_exceeded"):
        return Fail(Fault.TRANSIENT, picked.reason)
    return Fail(picked.fault, "choice:" + (picked.reason or "picker_unsure"))


def _wrong_model(seen, candidate, catalog):
    if not candidate:
        return False
    expected = candidate_keys(candidate)
    actual_id = seen.facts.get("vehicle_id")
    if str(actual_id).startswith("car_") and str(candidate.vehicle_id).startswith("car_"):
        return canonical_car_key(actual_id) not in expected
    if not isinstance(catalog, Mapping) or not catalog:
        return False
    if not candidate.title and candidate.vehicle_id not in catalog:
        return False
    # The detail ROI already contains the two name strips. Only a unique,
    # high-confidence catalogue match can contradict the selected vehicle.
    actual = catalog.get(actual_id)
    if not actual and (title := seen.facts.get("vehicle_title")):
        matches = [v for v in catalog.values() if v["title"].casefold() == title.casefold()]
        if len(matches) == 1:
            actual = matches[0]
    if not actual:
        actual = detail_vehicle(seen.obs, catalog)
    return bool(actual and not (expected & {
        canonical_car_key(actual.get("id")), canonical_car_key(actual["title"])}))


def at_loot_detail(run: Run, now) -> Any:
    """Treat vehicle statistics as telemetry. A free launch still needs fresh control evidence."""
    memo: LootRound = run.memo
    facts = now.facts
    picked = memo.selection
    balance = run.purse.monitor(facts)
    if isinstance(run, Run):
        run.log("loot_start_check", zero_ticket=facts.get("zero_ticket_verified") is True,
                figures_read=bool(facts.get("figures")), fuel_read=type(facts.get("fuel")) is int,
                td_on=facts.get("touchdrive") is True,
                playable=facts.get("playable") is True, ready=balance is not None,
                blue_read=type(facts.get("blue_tokens")) is int, coins_read=type(facts.get("coins")) is int,
                samples=run.purse.samples, rechecked=bool(facts.get("wallet_rechecked")))
    if barrier := start_barrier(facts):
        return barrier
    if (type(facts.get("fuel")) is not int or facts["fuel"] < 1
            or (not memo.preview and facts.get("touchdrive") is not True)):
        return Fail(Fault.HOST, "car_not_ready")
    chosen = picked.car if picked is not None else None
    car = Car.of(facts)
    if chosen is None:
        return Fail(Fault.HOST, "chosen_car_not_identified")
    if facts.get("playable") is not True:
        return Wait("start_not_lit")
    reader = getattr(memo.port, "_card_reader", None)
    if picked.facts.get("loot_target") and _wrong_model(now, picked.candidate, getattr(reader, "catalog", None)):
        return Fail(Fault.HOST, "loot_detail_unconfirmed")
    score = car.score or chosen.score or picked.facts.get("score")
    memo.detail = dict(facts)
    sel_facts = dict(picked.facts) if picked is not None else {}
    if memo.preview:
        return Finish("preview", dict(facts, selection=sel_facts, balance=balance, car_score=score))
    # Garage inspection can cross the deadline. Yield before reserving a cycle start.
    if memo.boundary and (reason := memo.boundary.reason()):
        return Finish("goal", dict(reason=reason))
    check_routes = getattr(memo.port, "preflight_routes", None)
    if check_routes is not None and not check_routes():
        return Fail(Fault.HOST, "route_missing")
    if memo.before_launch is not None:
        if veto := memo.before_launch({}, picked, facts, balance):
            return Finish("cycle_withheld", dict(facts, phase=veto))
    return Press("发车", Effect.START_RACE, then="drive", facts=dict(
        before=balance, car=car.or_else(chosen), score=score, price=TICKETS_PER_RACE,
        zero_ticket_verified=True, vehicle_title=sel_facts.get("vehicle_title")))


def dry_keys(keys, score):
    return set(keys) | ({f"score:{score}"} if type(score) is int and score > 0 else set())


class _LootCards(SoloCards):
    """Retain independent score and fuel readings even when the small name is missing."""

    def _candidates(self, frame, ev, records, tmpl_hits, read_num, slot_offset):
        cards = super()._candidates(frame, ev, records, tmpl_hits, read_num, slot_offset)
        return tuple(self._resolve(c, frame, ev, read_num) for c in cards)

    def _resolve(self, card, frame, ev, read_num):
        if card.reason != "identity_unknown":
            return card if card.tier else replace(card, tier=self.catalog.get(card.vehicle_id, {}).get("class"))
        if not card.score or card.box[0] < 0:
            return card
        pair, conflict = _read_card_fuel(ev, frame, card.box, read_num)
        if conflict or not pair:
            return card
        # Never assign a model or route by score. The same box, score and fuel
        # must survive the picker's fresh-frame recheck before a garage tap.
        return replace(card, fuel=pair[0], capacity=pair[1], playable=pair[0] > 0,
                       uncertain=False, reason="ready" if pair[0] else "no_fuel")


@dataclass(frozen=True)
class _LootPolicy(LootCarPolicy):
    allow_cross_grade: bool = False
    min_score: int = 0
    required_keys: frozenset[str] | None = None
    credit_sink_mode: bool = False
    repeat: bool = False
    explicit_priority: bool = False

    @property
    def swipe_budget(self):
        return 24 if self.slot_order or self.explicit_priority or getattr(self, "solo", None) else 2

    def targets(self, candidate):
        if self.slot_order:
            return False
        if priority := getattr(self, "solo", None):
            return priority.rank(candidate) is not None
        return self.explicit_priority and bool(candidate_keys(candidate).intersection(self.priority_ids))

    def is_eligible(self, candidate):
        if not super().is_eligible(candidate):
            return False
        if not self.credit_sink_mode and candidate.tier not in (None, "D"):
            priority = getattr(self, "solo", None)
            requested = priority and priority.rank(candidate) is not None
            if not self.allow_cross_grade or not requested and not self.repeat and candidate.tier not in ("C", "B"):
                return False
        if self.min_score and (type(candidate.score) is not int or candidate.score < self.min_score):
            return False
        if self.required_keys is not None and not candidate_keys(candidate).intersection(self.required_keys):
            return False
        if self.drained_ids and self.cooling(candidate):
            return False
        return True

    def cooling(self, car):
        keys = candidate_keys(car) or dry_keys((), car.score)
        return bool(keys & self.drained_ids)

    def matches_recheck(self, target, fresh):
        if candidate_keys(target):
            return super().matches_recheck(target, fresh)
        return (self.is_eligible(target) and self.is_eligible(fresh)
                and type(target.score) is int and target.score > 0 and target.score == fresh.score
                and target.box == fresh.box and target.tier == fresh.tier
                and target.capacity == fresh.capacity and target.fuel == fresh.fuel)

    def preferred(self, candidate):
        if not self.slot_order and candidate_keys(candidate).intersection(self.priority_ids):
            return self.is_eligible(candidate)
        return super().preferred(candidate)

    def decide(self, visible, summary):
        if self.slot_order:
            # A tuned car must not outrank an earlier user slot.
            action, car, reason = decide_by_slot_order(self.slot_order, visible, summary, is_eligible=self.is_eligible)
            if action == PolicyAction.SCROLL_PREV and (summary.at_left_edge or not summary.swipes):
                return PolicyAction.UNSURE, None, "scan_not_at_end"
            return action, car, reason
        if self.greedy_after_swipes is not None:
            return super().decide(visible, summary)
        ready = [c for c in visible if self.is_eligible(c)]
        for key in self.priority_ids:
            for car in ready:
                if key in candidate_keys(car):
                    return PolicyAction.PICK, car, "selected_ready"
        if ready and self.allow_any_fallback:
            def rank(car):
                return (car.tier == "D", 598 <= (car.score or 0) <= 1992, self.preferred(car))
            return PolicyAction.PICK, max(ready, key=rank), "first_eligible"
        if summary.swept_to_end or summary.at_right_edge or summary.swipes >= summary.max_swipes:
            return self._finish_without_pick(summary)
        return PolicyAction.SCROLL_NEXT, None, "scan_next"


class LootPicker(CarPicker):
    """Default to forward-only farming. Explicit model priorities may need a full survey."""

    def _begin(self, run, arrival):
        if getattr(self.policy, "solo", None):
            return super()._begin(run, arrival)
        seen = arrival
        if not seen or seen.page not in self.scroller.garage_pages or not self._clean(seen):
            seen = self.scroller.wait_settled_garage()
        if isinstance(seen, SwipeOpenedDetail):
            return seen
        origin = self.scroller.at_origin(seen)
        if self.policy.slot_order and not origin:
            # A stationary prev drag proves the physical edge even if the cutout
            # has shifted the dark-margin probe into the first card.
            rewind = self.scroller.ensure_origin(max_rewinds=2, arrival=seen)
            if isinstance(rewind, SwipeOpenedDetail):
                return rewind
            seen, origin = rewind
        # A dry detail may bring us back here within the same pick.
        moves = getattr(self.scroller, "moves", {})
        used = moves.get("next", 0) if isinstance(moves, dict) else 0
        self.max_swipes = max(0, min(self.max_swipes, self.policy.swipe_budget - used))
        return self._survey(run, seen, origin, discovery=True)

    def _survey(self, run, seen, saw_left, *, initial=None, direct=False, recovered=False, discovery=False):
        cards = self._visible(seen) if initial is None else initial
        retried = not cards
        if retried:
            seen = self.scroller.wait_settled_garage()
            if isinstance(seen, SwipeOpenedDetail):
                return seen
            cards = self._read_all(seen)
            if (not cards and not recovered and self.max_swipes > 0 and self._clean(seen)
                    and seen.page in self.scroller.garage_pages and not seen.facts.get("price")):
                step = self.scroller.step("next", before=seen)
                if isinstance(step, SwipeOpenedDetail):
                    return step
                self.max_swipes -= 1
                seen = self.scroller.last_settled or self.scroller.wait_settled_garage()
                moved, at_left, _ = step
                saw_left = at_left or (saw_left and not moved)
                cards = self._read_all(seen)
        policy = self.policy
        unanchored = bool(policy.slot_order and not saw_left)
        if (retried or policy.slot_order) and (log := run.log if run is not None else self.journal):
            log("loot_origin", slots=bool(policy.slot_order), origin=saw_left, cards=len(cards),
                recaptured=retried, safe_left=layout_of_frame(seen.obs.frame).safe_inset_left,
                fallback=unanchored and policy.allow_any_fallback)
        # Two moving swipes do not prove that the next local card is global slot 1.
        if unanchored:
            if not policy.allow_any_fallback:
                return PickerResult(PickerStatus.UNSURE, "loot_origin_unconfirmed")
            self.policy = replace(policy, slot_order=())
        try:
            return super()._survey(run, seen, saw_left, initial=cards, direct=direct, recovered=recovered,
                                   discovery=discovery or retried)
        finally:
            self.policy = policy

    def _visible(self, seen):
        if self.policy.slot_order or getattr(self.policy, "solo", None):
            return self._read_all(seen)
        cards = self.reader.read_visible(seen.obs.frame, seen.obs.rows, priority_only=True,
                                         read_line=self.read_line)
        if not any(c.uncertain for c in cards) or any(self.policy.is_eligible(c) for c in self._exclude(cards)):
            return cards
        return self._read_all(seen)

    def _read_all(self, seen):
        return self.reader.read_visible(seen.obs.frame, seen.obs.rows, reread_roi=self.reread_roi,
                                        read_line=self.read_line)

    def _exclude(self, cards):
        for card in super()._exclude(cards):
            if card.playable and self.policy.cooling(card):
                yield replace(card, playable=False, fuel=0, reason="no_fuel")
            else:
                yield card

    def _confirm_detail_landing(self, candidate, summary):
        result = super()._confirm_detail_landing(candidate, summary)
        if result.status is not PickerStatus.READY or not self.policy.targets(candidate):
            return result
        seen = result.detail_sighting or getattr(self.gateway.tracker, "last", None)
        if seen and _wrong_model(seen, candidate, getattr(self.reader, "catalog", None)):
            return PickerResult(PickerStatus.UNSURE, "detail_identity_mismatch", candidate, summary=summary)
        return replace(result, facts=dict(result.facts, loot_target=True))

    def _reconfirm_and_tap_card(self, before, candidate, **kwargs):
        return super()._reconfirm_and_tap_card(before, candidate, discovery=True, same_column=True)


_CreditSinkPicker = LootPicker
