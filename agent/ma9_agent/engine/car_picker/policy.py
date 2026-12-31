"""Pure car selection from current cards and scan history."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from typing import Mapping, Protocol, Sequence
import unicodedata

from .priority_selector import MpCarPolicy, PriorityRule, is_blacklisted, match_priority_rank, parse_rule, trial_pool, trial_rule
from .slot_ranges import decide_by_slot_order
from .types import CarCandidate, PolicyAction, ScanSummary

_REASONS = frozenset("""
    garage_cards_unreadable no_car_with_fuel no_fuel uncertain_cards_seen scan_not_at_end max_swipes_exceeded
    detail_identity_mismatch detail_not_confirmed selected_ready fuel_skip_budget fuel_return_unconfirmed
    pass_close_unconfirmed pass_return_unconfirmed detail_back_failed garage_unexpected_page
    swipe_opened_detail_recovered d_grade_bound_reached short_list_origin car_not_ready score_below_threshold
    wait_selected touchdrive_switch_failed seeking_target seeking_priority scan_next survey_highest trial_survey probe_fuel
""".split())


def picker_counts(policy, visible, summary):
    return dict(ready_count=sum(policy.is_eligible(c) for c in visible),
                no_fuel_count=sum(c.reason == "no_fuel" for c in visible),
                locked_count=sum(c.reason == "locked_or_upgrade" for c in visible),
                higher_league_count=sum(c.reason == "higher_league" for c in visible),
                uncertain=sum(c.uncertain for c in visible), swipes=summary.swipes, rewinds=summary.rewinds)


def picker_diagnostics(reason, counts=None):
    key, _, suffix = (reason or "").partition(":")
    fields = dict(ready_count=0, no_fuel_count=0, locked_count=0, higher_league_count=0,
                  uncertain=0, swipes=0, rewinds=0)
    fields.update({k: v for k, v in (counts or {}).items() if k in fields})
    if key == "garage_unexpected_page" and suffix:
        fields["unexpected_page"] = suffix
    if key == "event_no_available_car":
        key = "no_car_with_fuel"
    if key == "event_no_recommended_car":
        key = "score_below_threshold"
    fields["reason"] = key if key in _REASONS else "car_not_ready"
    return fields


DEFAULT_LOOT_PRIORITY: tuple[str, ...] = ("ktm", "leaf", "ds", "zl1")
DEFAULT_LOOT_FULL_STAR: frozenset[str] = frozenset(DEFAULT_LOOT_PRIORITY)
DEFAULT_LOOT_TITLES: Mapping[str, str] = {
    "ktm": "KTM X-Bow GTX",
    "leaf": "Nissan Leaf Nismo RC",
    "zl1": "Chevrolet Camaro ZL1 50th Edition",
    "ds": "DS Automobiles DS E-Tense",
}


def _alnum_key(value: str | None) -> str:
    if not value:
        return ""
    cleaned = unicodedata.normalize("NFKD", value)
    ascii_str = "".join(ch for ch in cleaned if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]", "", ascii_str.casefold())


_LOOT_ALIASES: Mapping[str, str] = {
    "ktm": "ktm",
    _alnum_key("KTM X-Bow GTX"): "ktm",
    _alnum_key("KTM X BOW GTX"): "ktm",
    "leaf": "leaf",
    "rc": "leaf",
    _alnum_key("Nissan Leaf Nismo RC"): "leaf",
    "zl1": "zl1",
    _alnum_key("Chevrolet Camaro ZL1 50th Edition"): "zl1",
    "ds": "ds",
    _alnum_key("DS Automobiles DS E-Tense"): "ds",
    _alnum_key("DS E-Tense"): "ds",
}


def canonical_car_key(value: str | None) -> str:
    """Normalize a short alias, vehicle_id, or full car title into a stable key."""
    raw = _alnum_key(value)
    return _LOOT_ALIASES.get(raw, raw)


def candidate_keys(candidate: CarCandidate) -> frozenset[str]:
    keys = {canonical_car_key(candidate.vehicle_id), canonical_car_key(candidate.title)} - {""}
    return frozenset(keys)


def exclude_cards(cards, dry, blocked_skipped, tap_skipped, fuel_skipped):
    for c in cards:
        keys = candidate_keys(c)
        if keys & dry:
            yield replace(c, playable=False, uncertain=False, fuel=0, reason="no_fuel")
        elif keys & blocked_skipped:
            yield replace(c, playable=False, uncertain=False, reason="locked_or_upgrade")
        elif keys & tap_skipped:
            yield replace(c, playable=False, reason="tap_skipped")
        elif keys & fuel_skipped:
            yield replace(c, playable=False, reason="fuel_temporarily_skipped")
        else:
            yield c


def comparison_card(policy, card, detail=None):
    """Adapt full/pass displays for event plans that compare raw counts across pages."""
    if (not isinstance(policy, DailyEventCarPolicy) or not getattr(policy, "plan", None)
            or not card.capacity or not card.fuel or card.fuel < card.capacity):
        return card
    # The caller retains the original card for logging and fuel history.
    return replace(card, fuel=1, capacity=detail.tank if detail else card.capacity)


def _fuel_consistent(card, current, tank):
    """Full/pass and overflow displays can normalize on landing. Partial tanks must agree."""
    if type(current) is not int or current < 1 or tank is not None and tank <= 0:
        return False
    if tank is None or card.capacity is None or card.fuel >= card.capacity:
        return True
    return tank == card.capacity and current >= card.fuel


class CarSelectionPolicy(Protocol):
    """Pure decision protocol shared across Daily Car Loot, MP Series, MP Classic, and Cups."""

    def decide(self, visible: Sequence[CarCandidate], summary: ScanSummary) -> tuple[PolicyAction, CarCandidate | None, str]: ...


def _greedy_pick(policy, visible, ready, summary, targets):
    """Use history to stop searching, never as a tap coordinate."""
    budget = policy.greedy_after_swipes or 0
    current = {key: c for c in ready for key in candidate_keys(c)}
    for target in targets:
        if target in current:
            return PolicyAction.PICK, current[target], f"priority:{target}"
    dry = {canonical_car_key(k) for k in policy.drained_ids}
    dry.update(k for c in (*summary.candidates_seen, *visible) if c.fuel == 0 for k in candidate_keys(c))
    end = summary.at_right_edge or summary.swept_to_end or summary.swipes >= summary.max_swipes
    exhausted = bool(targets or getattr(policy, "priority_ids", ())) and set(targets) <= dry
    if ready and policy.allow_any_fallback and (end or summary.swipes >= budget or exhausted):
        return PolicyAction.PICK, max(ready, key=lambda c: (c.score or 0, c.fuel)), "highest_score"
    if not end:
        return PolicyAction.SCROLL_NEXT, None, "seeking_priority"
    if summary.fuelled_seen_ids or any(policy.is_eligible(c) for c in summary.candidates_seen):
        return PolicyAction.UNSURE, None, "car_not_ready"
    return policy._finish_without_pick(summary)


@dataclass(frozen=True)
class LootCarPolicy:
    """Only verified free entries qualify. Full stars and rank are preferences."""
    priority_ids: tuple[str, ...] = DEFAULT_LOOT_PRIORITY
    full_detail_read = False
    slot_order: tuple[int, ...] = ()
    drained_ids: frozenset[str] = frozenset()
    allow_any_fallback: bool = True
    absent_ids: frozenset[str] = frozenset()
    priority_swipes: int = 3
    greedy_after_swipes: int | None = field(default=None, kw_only=True)

    def is_eligible(self, candidate: CarCandidate) -> bool:
        return (candidate.playable and not candidate.uncertain
                and type(candidate.fuel) is int and candidate.fuel > 0)

    def outside_d_grade(self, visible, swipes):
        if self.slot_order or not swipes or not visible:
            return False
        if any(c.tier == "D" or (c.tier == "C" and getattr(self, "allow_cross_grade", False))
               or candidate_keys(c).intersection(DEFAULT_LOOT_PRIORITY) for c in visible):
            return False
        return (all(c.tier in ("C", "B", "A", "S") for c in visible)
                or sum((c.score or 0) >= 3500 for c in visible) >= 2)

    def preferred(self, candidate: CarCandidate) -> bool:
        numbers = (candidate.stars, candidate.max_stars, candidate.score, candidate.max_score)
        return (self.is_eligible(candidate) and all(type(value) is int and value > 0 for value in numbers)
                and candidate.stars == candidate.max_stars
                and 9 * candidate.max_score < 10 * candidate.score <= 10 * candidate.max_score)

    def matches_recheck(self, target: CarCandidate, fresh: CarCandidate) -> bool:
        return (self.is_eligible(target) and self.is_eligible(fresh) and bool(candidate_keys(target) & candidate_keys(fresh))
                and _fuel_consistent(target, fresh.fuel, fresh.capacity)
                and (None in (fresh.score, target.score) or fresh.score == target.score))

    def detail_facts(self, candidate, car):
        # Card and showroom OCR have different scales. Only live fuel matters here;
        # the launch permit separately verifies a free race on the detail page.
        if type(getattr(car, "fuel", None)) is not int or car.fuel < 1:
            return None
        return {"preferred": self.preferred(candidate), "max_score": candidate.max_score}

    def _finish_without_pick(self, summary: ScanSummary) -> tuple[PolicyAction, None, str]:
        if summary.swept_to_end and not summary.uncertain_count:
            return PolicyAction.EMPTY, None, "no_car_with_fuel"
        reason = "uncertain_cards_seen" if summary.uncertain_count > 0 else "scan_not_at_end"
        return PolicyAction.UNSURE, None, reason

    def _ordered_targets(self, refuelled: set[str]) -> tuple[str, ...]:
        skip = {canonical_car_key(k) for k in self.absent_ids | self.drained_ids} - refuelled
        keys = (canonical_car_key(k) for k in self.priority_ids)
        return tuple(dict.fromkeys(k for k in keys if k and k not in skip))

    @staticmethod
    def beyond_priority_rank(car: CarCandidate) -> bool:
        # The D-only reader can still read a rank on an unidentified later card.
        return (car.reason != "score_conflict" and not candidate_keys(car).intersection(DEFAULT_LOOT_PRIORITY)
                and ((car.score or 0) >= 2200 or (car.max_score or 0) > 2200))

    def priority_complete(self, summary: ScanSummary, visible: Sequence[CarCandidate] = ()) -> bool:
        """Stop ranking at the D-car window. Only a real sweep can prove EMPTY."""
        if summary.swept_to_end or summary.priority_bound or summary.swipes >= self.priority_swipes:
            return True
        # Include earlier frames so that a rewind cannot restart the forward search.
        return (set(self.priority_ids) <= set(DEFAULT_LOOT_PRIORITY)
                and any(self.beyond_priority_rank(c) for c in (*visible, *summary.candidates_seen)))

    def decide(self, visible: Sequence[CarCandidate], summary: ScanSummary) -> tuple[PolicyAction, CarCandidate | None, str]:
        if self.slot_order:
            return decide_by_slot_order(self.slot_order, visible, summary, is_eligible=self.is_eligible, prefer=self.preferred)

        eligible_visible = [c for c in visible if self.is_eligible(c)]
        targets = self._ordered_targets({key for car in eligible_visible for key in candidate_keys(car)}
                                        | {canonical_car_key(key) for key in summary.fuelled_seen_ids})
        # The loot host already opts into fast farming via credit_sink_mode.
        if self.greedy_after_swipes is not None or getattr(self, "credit_sink_mode", False):
            return _greedy_pick(self, visible, eligible_visible, summary, targets)
        if not self.priority_ids:
            if eligible_visible:
                return PolicyAction.PICK, max(eligible_visible, key=self.preferred), "first_eligible"
            if summary.swept_to_end or summary.at_right_edge:
                return self._finish_without_pick(summary)
            if summary.swipes >= summary.max_swipes:
                return PolicyAction.UNSURE, None, "max_swipes_exceeded"
            return PolicyAction.SCROLL_NEXT, None, "scan_next"

        # Unknown high-rank cards drop out of resolved_candidates on the way back.
        done = bool(summary.rewinds) or self.priority_complete(summary, visible) or summary.swipes >= summary.max_swipes
        seen_set = {canonical_car_key(s) for s in summary.seen_ids}
        ineligible_visible = {
            k for cand in visible
            if not cand.uncertain and not self.is_eligible(cand)
            for k in candidate_keys(cand)
        }
        current = {k: c for c in eligible_visible for k in candidate_keys(c)}
        seen_set.update(ineligible_visible, current)
        fuelled = {canonical_car_key(s) for s in summary.fuelled_seen_ids} - ineligible_visible
        starters = {k for c in summary.candidates_seen if not self.preferred(c) for k in candidate_keys(c)}
        # Don't reverse the survey for a starter passed over for a preferred car.
        # A currently visible starter only waits for genuinely higher priorities.
        prefer = any(self.preferred(c) for c in eligible_visible)
        passed_preferred = any(self.preferred(c) for c in summary.candidates_seen)
        for target in targets:
            car = current.get(target)
            if car is not None:
                if not prefer or self.preferred(car):
                    return PolicyAction.PICK, car, f"priority:{target}"
            elif target in fuelled:
                if not summary.at_left_edge and (target not in starters or not (prefer or passed_preferred)):
                    return PolicyAction.SCROLL_PREV, None, f"rewind:{target}"
            elif target not in seen_set and not done:
                break

        if (not done and not summary.at_right_edge and not set(targets) <= seen_set
                and summary.swipes < summary.max_swipes):
            return PolicyAction.SCROLL_NEXT, None, "seeking_priority"

        if self.allow_any_fallback:
            # ViewportMemory preserves first encounter order and refreshes facts on overlap.
            # Never tap a remembered coordinate: rewind, find the same car and re-read it.
            pool = (*summary.candidates_seen, *eligible_visible)
            for first in sorted(pool, key=lambda c: not self.preferred(c)):
                if not self.is_eligible(first):
                    continue
                keys = candidate_keys(first)
                if keys & ineligible_visible:
                    continue
                match = next((c for c in eligible_visible if keys & candidate_keys(c)), None)
                if match is not None:
                    return PolicyAction.PICK, match, "fallback_eligible"
                if not summary.at_left_edge:
                    return PolicyAction.SCROLL_PREV, None, "rewind_fallback"
                # If rewinding is exhausted, only a freshly visible alternative may be picked.
                continue
            if not done and not summary.at_right_edge:
                return PolicyAction.SCROLL_NEXT, None, "seek_fallback"
        return self._finish_without_pick(summary)


TRIAL_TIER_ORDER: tuple[str, ...] = ("小白", "菜鸟", "职业", "精英", "大师")


@dataclass(frozen=True)
class TrialCarPolicy:
    """Survey all unlocked trial tiers before relocating the best car."""
    player_league: str
    allow_weak: bool = True
    rule: PriorityRule = field(default_factory=trial_rule, kw_only=True)

    def __post_init__(self):
        object.__setattr__(self, "rule", parse_rule(self.rule))

    @property
    def max_tier_idx(self) -> int:
        eff = TRIAL_TIER_ORDER[0] if self.player_league == "未排名" else self.player_league
        return TRIAL_TIER_ORDER.index(eff) if eff in TRIAL_TIER_ORDER else -1

    def _within_league(self, candidate: CarCandidate) -> bool:
        if self.max_tier_idx < 0:
            return False
        return candidate.tier in TRIAL_TIER_ORDER and TRIAL_TIER_ORDER.index(candidate.tier) <= self.max_tier_idx

    def scope_card(self, candidate: CarCandidate) -> CarCandidate:
        """Only a positively identified higher league is outside this survey."""
        if (candidate.uncertain and self.max_tier_idx >= 0 and candidate.tier in TRIAL_TIER_ORDER
                and not self._within_league(candidate)):
            return replace(candidate, playable=False, uncertain=False, reason="higher_league")
        return candidate

    def _is_fuelled_valid(self, candidate: CarCandidate) -> bool:
        return (
            not candidate.uncertain
            and candidate.playable
            and type(candidate.fuel) is int and candidate.fuel > 0
            and type(candidate.score) is int and type(candidate.max_score) is int
            and 0 < candidate.score <= candidate.max_score
            and self._within_league(candidate)
        )

    @staticmethod
    def pass_exit(page, text, controls):
        """Only a named dismissal can distinguish a pass restriction from a purchase action."""
        if page == "purchase" and "通行证" in text and "X" in controls:
            return "X"
        if not re.search(r"购买(?:传奇|赛季|至尊)?通行证|通行证(?:专属|限定|解锁)|(?:需要|解锁|开通)(?:传奇|赛季)?通行证", text):
            return None
        if page in ("offer", "notice", "detail") and "X" in controls:
            return "X"
        if page in ("detail", "pass") and "返回" in controls:
            return "返回"
        return None

    def _preferred(self, candidate: CarCandidate) -> bool:
        # A prescribed car in a confirmed league is supplied by the event.
        return (candidate.regulated and self.player_league in TRIAL_TIER_ORDER
                or candidate.score * 10 > candidate.max_score * 9)

    def is_eligible(self, candidate: CarCandidate) -> bool:
        return self._is_fuelled_valid(candidate) and (self.allow_weak or self._preferred(candidate))

    def _rank_pool(self, pool: Sequence[CarCandidate]) -> tuple[list[CarCandidate], bool]:
        valid = [c for c in pool if self._is_fuelled_valid(c)]
        strong = [c for c in valid if self._preferred(c)]
        chosen = strong if strong else (valid if self.allow_weak else [])
        ranked = sorted(chosen, key=lambda c: (-(c.score or 0), -(c.fuel or 0), c.vehicle_id or ""))
        return ranked, bool(valid and not strong)

    def can_probe(self, card: CarCandidate) -> bool:
        """Only the fuel reading may be missing from a trial choice."""
        return (not is_blacklisted(card, self.rule) and card.uncertain and card.reason == "fuel_unverified" and card.fuel is None
                and bool(card.vehicle_id) and self._within_league(card)
                and type(card.score) is int and type(card.max_score) is int
                and 0 < card.score <= card.max_score and (self.allow_weak or self._preferred(card)))

    def probe_choice(self, probes, visible, at_left):
        def key(c):
            rank = match_priority_rank(c, self.rule)
            return (rank if rank is not None else len(self.rule.ordered), -c.score)
        best = min(probes, key=key)
        if best in visible:
            return PolicyAction.PICK, best, "probe_fuel"
        if not at_left:
            return PolicyAction.SCROLL_PREV, None, "probe_fuel"
        return PolicyAction.UNSURE, None, "event_relocation_failed"

    @staticmethod
    def verified(candidate, car):
        return replace(candidate, fuel=car.fuel, capacity=car.tank, uncertain=False, playable=True, reason="ready")

    def matches_recheck(self, target: CarCandidate, fresh: CarCandidate) -> bool:
        """A different car occupying the same point is never a confirmed trial choice."""
        probe = self.can_probe(target)
        return ((probe or self.is_eligible(target)) and bool(target.vehicle_id)
                and (self.is_eligible(fresh) or probe and self.can_probe(fresh))
                and fresh.vehicle_id == target.vehicle_id and fresh.tier == target.tier
                and fresh.regulated == target.regulated and fresh.score == target.score
                and fresh.max_score == target.max_score
                and (probe or _fuel_consistent(target, fresh.fuel, fresh.capacity)))

    def detail_facts(self, candidate, car):
        if self.can_probe(candidate):
            candidate = self.verified(candidate, car)
        if (not self.is_eligible(candidate) or type(car.score) is not int or car.score != candidate.score
                or not _fuel_consistent(candidate, car.fuel, car.tank)):
            return None
        return {"tier": candidate.tier, "regulated": candidate.regulated}

    def decide(self, visible: Sequence[CarCandidate], summary: ScanSummary) -> tuple[PolicyAction, CarCandidate | None, str]:
        if self.max_tier_idx < 0:
            return PolicyAction.UNSURE, None, "league_unverified"
        survey_done = bool(summary.swept_to_end or summary.at_right_edge or summary.locked_tier_reached)
        if not survey_done:
            if summary.swipes >= summary.max_swipes:
                return PolicyAction.UNSURE, None, "max_swipes_exceeded"
            return PolicyAction.SCROLL_NEXT, None, "trial_survey"

        by_key = {key: c for c in (*summary.candidates_seen, *visible)
                  if (key := canonical_car_key(c.vehicle_id or c.title))}
        pool = tuple(by_key.values())
        if self.rule:
            pool, wait = trial_pool(self, pool)
            if wait:
                return PolicyAction.EMPTY, None, "wait_selected"
        ranked, had_weak_only = self._rank_pool(pool)
        if not ranked:
            if summary.uncertain_count:
                return PolicyAction.UNSURE, None, "uncertain_cards_seen"
            if survey_done:
                reason = "event_no_recommended_car" if had_weak_only else "event_no_available_car"
                return PolicyAction.EMPTY, None, reason
            return PolicyAction.UNSURE, None, "event_no_available_car"

        best = ranked[0]
        best_keys = candidate_keys(best)
        vis_match = next(
            (c for c in visible if self.is_eligible(c) and (candidate_keys(c) & best_keys)),
            None,
        )
        if vis_match is not None:
            return PolicyAction.PICK, vis_match, "trial_best"
        if not summary.at_left_edge:
            return PolicyAction.SCROLL_PREV, None, f"rewind:{best.vehicle_id or best.title}"
        if not summary.at_right_edge and not summary.locked_tier_reached:
            return PolicyAction.SCROLL_NEXT, None, f"seek:{best.vehicle_id or best.title}"
        return PolicyAction.UNSURE, None, "event_relocation_failed"


@dataclass(frozen=True)
class DailyEventCarPolicy:
    """Daily event selection with optional strict ordering, slot and goal filters."""
    priority_cars: tuple[str, ...] = ()
    slot_order: tuple[int, ...] = ()
    drained_ids: frozenset[str] = frozenset()
    allow_any_fallback: bool = True
    prefer_highest_score: bool = True
    strict_priority_order: bool = True
    min_score: int = 0
    required_keys: frozenset[str] | None = None
    greedy_after_swipes: int | None = field(default=None, kw_only=True)

    def _ordered_targets(self) -> tuple[str, ...]:
        drained = {canonical_car_key(k) for k in self.drained_ids}
        norm = [canonical_car_key(k) for k in self.priority_cars if canonical_car_key(k)]
        fresh = [k for k in norm if k not in drained]
        tail = [k for k in norm if k in drained]
        return tuple(dict.fromkeys((*fresh, *tail)))

    def is_eligible(self, candidate: CarCandidate) -> bool:
        if candidate.uncertain or not candidate.playable:
            return False
        if type(candidate.fuel) is not int or candidate.fuel <= 0:
            return False
        if self.min_score and (type(candidate.score) is not int or candidate.score < self.min_score):
            return False
        if self.required_keys is not None and not candidate_keys(candidate).intersection(self.required_keys):
            return False
        if not self.slot_order and not self.allow_any_fallback and self.priority_cars:
            targets = {canonical_car_key(k) for k in self.priority_cars if canonical_car_key(k)}
            return bool(candidate_keys(candidate) & targets)
        return True

    def matches_recheck(self, target: CarCandidate, fresh: CarCandidate) -> bool:
        keys = candidate_keys(target)
        return (self.is_eligible(target) and self.is_eligible(fresh)
                and (not keys or bool(keys & candidate_keys(fresh)))
                and fresh.score == target.score and _fuel_consistent(target, fresh.fuel, fresh.capacity))

    def _finish_without_pick(self, summary: ScanSummary) -> tuple[PolicyAction, None, str]:
        if summary.swept_to_end and not summary.uncertain_count:
            return PolicyAction.EMPTY, None, "no_car_with_fuel"
        reason = "uncertain_cards_seen" if summary.uncertain_count > 0 else "scan_not_at_end"
        return PolicyAction.UNSURE, None, reason

    def _decide_priority(
        self,
        visible: Sequence[CarCandidate],
        eligible_visible: Sequence[CarCandidate],
        summary: ScanSummary,
        targets: tuple[str, ...],
    ) -> tuple[PolicyAction, CarCandidate | None, str] | None:
        visible_by_key: dict[str, CarCandidate] = {}
        for cand in eligible_visible:
            for key in candidate_keys(cand):
                visible_by_key.setdefault(key, cand)

        if not self.strict_priority_order:
            for target in targets:
                if target in visible_by_key:
                    return PolicyAction.PICK, visible_by_key[target], f"target:{target}"
            if not summary.swept_to_end and not summary.at_right_edge:
                if summary.swipes >= summary.max_swipes:
                    return PolicyAction.UNSURE, None, "max_swipes_exceeded"
                return PolicyAction.SCROLL_NEXT, None, "seeking_target"
            return None if self.allow_any_fallback else self._finish_without_pick(summary)

        seen_set = {canonical_car_key(s) for s in summary.seen_ids}
        ineligible_visible = {
            k for cand in visible
            if not cand.uncertain and not self.is_eligible(cand)
            for k in candidate_keys(cand)
        }
        fuelled_seen = {canonical_car_key(s) for s in summary.fuelled_seen_ids} - ineligible_visible

        for idx, target in enumerate(targets):
            higher = targets[:idx]
            unresolved = [
                h for h in higher
                if (h in fuelled_seen) or (h not in seen_set and not summary.swept_to_end)
            ]
            if target in visible_by_key and not unresolved:
                return PolicyAction.PICK, visible_by_key[target], f"priority:{target}"

        if not summary.at_left_edge:
            for target in targets:
                if target in fuelled_seen and target not in visible_by_key:
                    higher_unseen = any(
                        h not in seen_set and not summary.swept_to_end
                        for h in targets[:targets.index(target)]
                    )
                    if not higher_unseen:
                        return PolicyAction.SCROLL_PREV, None, f"rewind:{target}"

        if not summary.swept_to_end and not summary.at_right_edge:
            if summary.swipes >= summary.max_swipes:
                return PolicyAction.UNSURE, None, "max_swipes_exceeded"
            return PolicyAction.SCROLL_NEXT, None, "seeking_priority"
        return None if self.allow_any_fallback else self._finish_without_pick(summary)

    def _decide_general(
        self,
        visible: Sequence[CarCandidate],
        eligible_visible: Sequence[CarCandidate],
        summary: ScanSummary,
    ) -> tuple[PolicyAction, CarCandidate | None, str]:
        if not self.prefer_highest_score:
            if eligible_visible:
                return PolicyAction.PICK, eligible_visible[0], "first_eligible"
            if not summary.swept_to_end and not summary.at_right_edge:
                if summary.swipes >= summary.max_swipes:
                    return PolicyAction.UNSURE, None, "max_swipes_exceeded"
                return PolicyAction.SCROLL_NEXT, None, "scan_next"
            return self._finish_without_pick(summary)

        if not (summary.swept_to_end or summary.at_right_edge):
            if summary.swipes >= summary.max_swipes:
                return PolicyAction.UNSURE, None, "max_swipes_exceeded"
            return PolicyAction.SCROLL_NEXT, None, "survey_highest"

        by_key: dict[str, CarCandidate] = {}
        for cand in (*summary.candidates_seen, *visible):
            key = canonical_car_key(cand.vehicle_id or cand.title)
            if key:
                by_key[key] = cand
        drained = {canonical_car_key(k) for k in self.drained_ids}
        pool = [c for c in by_key.values() if self.is_eligible(c)]
        if not pool:
            return self._finish_without_pick(summary)
        pool.sort(key=lambda c: (
            int(bool(candidate_keys(c) & drained)),
            -(c.score or 0),
            -(c.fuel or 0),
            c.vehicle_id or c.title or "",
        ))
        best = pool[0]
        best_keys = candidate_keys(best)
        vis_match = next((c for c in eligible_visible if candidate_keys(c) & best_keys), None)
        if vis_match is not None:
            return PolicyAction.PICK, vis_match, "highest_score"
        if not summary.at_left_edge:
            return PolicyAction.SCROLL_PREV, None, f"rewind:{best.vehicle_id or best.title}"
        if not summary.at_right_edge:
            return PolicyAction.SCROLL_NEXT, None, f"seek:{best.vehicle_id or best.title}"
        return PolicyAction.UNSURE, None, "relocation_failed"

    def decide(self, visible: Sequence[CarCandidate], summary: ScanSummary) -> tuple[PolicyAction, CarCandidate | None, str]:
        if self.slot_order:
            return decide_by_slot_order(self.slot_order, visible, summary, is_eligible=self.is_eligible)
        eligible_visible = [c for c in visible if self.is_eligible(c)]
        targets = self._ordered_targets()
        if self.greedy_after_swipes is not None:
            return _greedy_pick(self, visible, eligible_visible, summary, targets)
        if targets:
            verdict = self._decide_priority(visible, eligible_visible, summary, targets)
            if verdict is not None:
                return verdict
        return self._decide_general(visible, eligible_visible, summary)
