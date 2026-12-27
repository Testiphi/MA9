"""Pure car-selection policy layer (zero cv2 / numpy / OCR / image dependencies).

Defines ``CarSelectionPolicy`` and the first concrete policy ``LootCarPolicy``.
Because this module operates strictly on ``CarCandidate`` and ``ScanSummary``,
every edge case (priority order, rewind to fallback, drained-tank rotation,
and the ``swept_to_end and uncertain_count == 0`` ``EMPTY`` invariant) is 100%
unit-testable without synthetic images.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Mapping, Protocol, Sequence
import unicodedata

from .types import CarCandidate, PolicyAction, ScanSummary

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


class CarSelectionPolicy(Protocol):
    """Pure decision protocol shared across Daily Car Loot, MP Series, MP Classic, and Cups."""

    def decide(
        self,
        visible: Sequence[CarCandidate],
        summary: ScanSummary,
    ) -> tuple[PolicyAction, CarCandidate | None, str]: ...


@dataclass(frozen=True)
class LootCarPolicy:
    """Zero-ticket Daily Car Loot policy.

    - Respects ``slot_order`` when explicit 1-based positions are configured, otherwise
      orders by ``priority_ids`` (pushing ``drained_ids`` behind fresh priority cars).
    - Full stars and over 90% performance are ranking preferences. A confirmed
      playable car with fuel remains eligible regardless of upgrade progress.
    - Returns ``PolicyAction.EMPTY`` **only** when ``summary.swept_to_end`` is ``True``
      and ``summary.uncertain_count == 0``.
    """

    priority_ids: tuple[str, ...] = DEFAULT_LOOT_PRIORITY
    full_detail_read = True
    slot_order: tuple[int, ...] = ()
    drained_ids: frozenset[str] = frozenset()
    allow_any_fallback: bool = True

    def is_eligible(self, candidate: CarCandidate) -> bool:
        return (candidate.playable and not candidate.uncertain
                and type(candidate.fuel) is int and candidate.fuel > 0)

    def preferred(self, candidate: CarCandidate) -> bool:
        numbers = (candidate.stars, candidate.max_stars, candidate.score, candidate.max_score)
        return (self.is_eligible(candidate) and all(type(value) is int and value > 0 for value in numbers)
                and candidate.stars == candidate.max_stars
                and 9 * candidate.max_score < 10 * candidate.score <= 10 * candidate.max_score)

    def matches_recheck(self, target: CarCandidate, fresh: CarCandidate) -> bool:
        return (self.is_eligible(target) and self.is_eligible(fresh) and bool(candidate_keys(target) & candidate_keys(fresh))
                and target.capacity == fresh.capacity and target.fuel <= fresh.fuel
                and (None in (fresh.score, target.score) or fresh.score == target.score))

    def detail_facts(self, candidate, car):
        if (not self.is_eligible(candidate) or (None not in (car.score, candidate.score) and car.score != candidate.score)
                or type(car.fuel) is not int or car.fuel < candidate.fuel
                or candidate.capacity is not None and car.tank != candidate.capacity):
            return None
        return {"preferred": self.preferred(candidate), "max_score": candidate.max_score}

    def _finish_without_pick(self, summary: ScanSummary) -> tuple[PolicyAction, None, str]:
        if summary.swept_to_end and summary.uncertain_count == 0:
            if not summary.seen_ids and not summary.candidates_seen:
                return PolicyAction.UNSURE, None, "garage_cards_unreadable"
            return PolicyAction.EMPTY, None, "no_car_with_fuel"
        reason = "uncertain_cards_seen" if summary.uncertain_count > 0 else "scan_not_at_end"
        return PolicyAction.UNSURE, None, reason

    def _decide_by_slots(
        self,
        visible: Sequence[CarCandidate],
        summary: ScanSummary,
    ) -> tuple[PolicyAction, CarCandidate | None, str]:
        by_slot = {c.slot: c for c in visible if c.slot is not None}
        slots = [s for s in self.slot_order if s in by_slot]
        for target_slot in sorted(slots, key=lambda s: not self.preferred(by_slot[s])):
            cand = by_slot.get(target_slot)
            if cand is not None and self.is_eligible(cand):
                return PolicyAction.PICK, cand, f"slot_{target_slot}_ready"
        if summary.swept_to_end or summary.at_right_edge:
            return self._finish_without_pick(summary)
        if summary.swipes >= summary.max_swipes:
            return PolicyAction.UNSURE, None, "max_swipes_exceeded"
        return PolicyAction.SCROLL_NEXT, None, "seek_slot"

    def _ordered_targets(self, refuelled: set[str]) -> tuple[str, ...]:
        drained = {canonical_car_key(k) for k in self.drained_ids} - refuelled
        norm = [canonical_car_key(k) for k in self.priority_ids if canonical_car_key(k)]
        fresh = [k for k in norm if k not in drained]
        tail = [k for k in norm if k in drained]
        return tuple(dict.fromkeys((*fresh, *tail)))

    def decide(
        self,
        visible: Sequence[CarCandidate],
        summary: ScanSummary,
    ) -> tuple[PolicyAction, CarCandidate | None, str]:
        if self.slot_order:
            return self._decide_by_slots(visible, summary)

        eligible_visible = [c for c in visible if self.is_eligible(c)]
        targets = self._ordered_targets({key for car in eligible_visible for key in candidate_keys(car)}
                                        | {canonical_car_key(key) for key in summary.fuelled_seen_ids})
        if not targets:
            if eligible_visible:
                return PolicyAction.PICK, max(eligible_visible, key=self.preferred), "first_eligible"
            if summary.swept_to_end or summary.at_right_edge:
                return self._finish_without_pick(summary)
            if summary.swipes >= summary.max_swipes:
                return PolicyAction.UNSURE, None, "max_swipes_exceeded"
            return PolicyAction.SCROLL_NEXT, None, "scan_next"

        seen_set = {canonical_car_key(s) for s in summary.seen_ids}
        ineligible_visible = {
            k for cand in visible
            if not cand.uncertain and not self.is_eligible(cand)
            for k in candidate_keys(cand)
        }
        nonpreferred = {k for c in (*summary.candidates_seen, *visible) if not self.preferred(c)
                        for k in candidate_keys(c)}
        fuelled_seen = {canonical_car_key(s) for s in summary.fuelled_seen_ids} - nonpreferred
        visible_by_key: dict[str, CarCandidate] = {}
        for cand in eligible_visible:
            if not self.preferred(cand):
                continue
            for key in candidate_keys(cand):
                visible_by_key.setdefault(key, cand)

        for idx, target in enumerate(targets):
            higher = targets[:idx]
            unresolved_higher = [
                h for h in higher
                if (h in fuelled_seen) or (h not in seen_set and not summary.swept_to_end)
            ]
            if target in visible_by_key and not unresolved_higher:
                return PolicyAction.PICK, visible_by_key[target], f"priority:{target}"

        # Rewind left if a higher-priority car we already passed was fuelled while later ones are dry/absent.
        if not summary.at_left_edge:
            for target in targets:
                if target in fuelled_seen and target not in visible_by_key:
                    higher_unseen = any(
                        h not in seen_set and not summary.swept_to_end
                        for h in targets[:targets.index(target)]
                    )
                    if not higher_unseen:
                        if summary.swipes >= summary.max_swipes:
                            break
                        return PolicyAction.SCROLL_PREV, None, f"rewind:{target}"

        if (not summary.swept_to_end and not summary.at_right_edge and not set(targets) <= seen_set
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
                if not summary.at_left_edge and summary.swipes < summary.max_swipes:
                    return PolicyAction.SCROLL_PREV, None, "rewind_fallback"
                # If rewinding is exhausted, only a freshly visible alternative may be picked.
                continue
            if not summary.swept_to_end and not summary.at_right_edge and summary.swipes < summary.max_swipes:
                return PolicyAction.SCROLL_NEXT, None, "seek_fallback"
        return self._finish_without_pick(summary)


TRIAL_TIER_ORDER: tuple[str, ...] = ("小白", "菜鸟", "职业", "精英", "大师")


@dataclass(frozen=True)
class TrialCarPolicy:
    """Pure selection policy for ``series.trial`` (multi-column & unlocked-tier bounded).

    - Surveys all unlocked tiers (``<= player_league``) left-to-right until hitting a
      locked higher-tier divider, the right list tail, or right scroll boundary.
    - Prefers strong fuelled cars (``score * 10 > max_score * 9``); falls back to weaker
      fuelled cars only when ``allow_weak=True``.
    - Ranks candidates by ``(-score, -fuel, vehicle_id)`` and rewinds left when the
      strongest eligible car was seen on an earlier viewport.
    - Never returns ``EMPTY`` unless the unlocked range was completely swept with 0
      uncertain cards.
    """

    player_league: str
    allow_weak: bool = True

    @property
    def max_tier_idx(self) -> int:
        eff = TRIAL_TIER_ORDER[0] if self.player_league == "未排名" else self.player_league
        return TRIAL_TIER_ORDER.index(eff) if eff in TRIAL_TIER_ORDER else -1

    def _within_league(self, candidate: CarCandidate) -> bool:
        if self.max_tier_idx < 0:
            return False
        return candidate.tier in TRIAL_TIER_ORDER and TRIAL_TIER_ORDER.index(candidate.tier) <= self.max_tier_idx

    def _is_fuelled_valid(self, candidate: CarCandidate) -> bool:
        return (
            not candidate.uncertain
            and candidate.playable
            and type(candidate.fuel) is int and candidate.fuel > 0
            and type(candidate.score) is int and type(candidate.max_score) is int
            and 0 < candidate.score <= candidate.max_score
            and self._within_league(candidate)
        )

    def is_eligible(self, candidate: CarCandidate) -> bool:
        if not self._is_fuelled_valid(candidate):
            return False
        if not self.allow_weak and candidate.score * 10 <= candidate.max_score * 9:
            return False
        return True

    def _rank_pool(self, pool: Sequence[CarCandidate]) -> tuple[list[CarCandidate], bool]:
        valid = [c for c in pool if self._is_fuelled_valid(c)]
        strong = [c for c in valid if c.score * 10 > c.max_score * 9]
        chosen = strong if strong else (valid if self.allow_weak else [])
        ranked = sorted(chosen, key=lambda c: (-(c.score or 0), -(c.fuel or 0), c.vehicle_id or ""))
        return ranked, bool(valid and not strong)

    def matches_recheck(self, target: CarCandidate, fresh: CarCandidate) -> bool:
        """A different car occupying the same point is never a confirmed trial choice."""
        return (self.is_eligible(target) and self.is_eligible(fresh) and bool(target.vehicle_id)
                and fresh.vehicle_id == target.vehicle_id and fresh.tier == target.tier
                and fresh.regulated == target.regulated and fresh.score == target.score
                and fresh.max_score == target.max_score and fresh.capacity == target.capacity
                and fresh.fuel >= target.fuel)

    def detail_facts(self, candidate, car):
        if (not self.is_eligible(candidate) or type(car.score) is not int or car.score != candidate.score
                or type(car.fuel) is not int or car.fuel < candidate.fuel or car.tank != candidate.capacity):
            return None
        return {"tier": candidate.tier, "regulated": candidate.regulated}

    def decide(
        self,
        visible: Sequence[CarCandidate],
        summary: ScanSummary,
    ) -> tuple[PolicyAction, CarCandidate | None, str]:
        if self.max_tier_idx < 0:
            return PolicyAction.UNSURE, None, "league_unverified"
        survey_done = bool(summary.swept_to_end or summary.at_right_edge or summary.locked_tier_reached)
        if not survey_done:
            if summary.swipes >= summary.max_swipes:
                return PolicyAction.UNSURE, None, "max_swipes_exceeded"
            return PolicyAction.SCROLL_NEXT, None, "trial_survey"

        # Merge cumulative seen candidates with fresh visible observations.
        by_key: dict[str, CarCandidate] = {}
        for cand in summary.candidates_seen:
            key = canonical_car_key(cand.vehicle_id or cand.title)
            if key:
                by_key[key] = cand
        for cand in visible:
            key = canonical_car_key(cand.vehicle_id or cand.title)
            if key:
                by_key[key] = cand

        ranked, had_weak_only = self._rank_pool(tuple(by_key.values()))
        if not ranked:
            if summary.swept_to_end and summary.uncertain_count == 0:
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
        if summary.swipes >= summary.max_swipes:
            return PolicyAction.UNSURE, None, "max_swipes_exceeded"
        if not summary.at_left_edge:
            return PolicyAction.SCROLL_PREV, None, f"rewind:{best.vehicle_id or best.title}"
        if not summary.at_right_edge and not summary.locked_tier_reached:
            return PolicyAction.SCROLL_NEXT, None, f"seek:{best.vehicle_id or best.title}"
        return PolicyAction.UNSURE, None, "event_relocation_failed"


@dataclass(frozen=True)
class DailyEventCarPolicy:
    """Pure selection policy for Daily Cups, Daily Car Hunt, and Daily Condition Events.

    - ``priority_cars``: ordered target titles/IDs (e.g. pending cup goal cars or
      unlocked ``car_timed`` condition cars). Drained cars move to the tail.
    - ``strict_priority_order``: when ``False`` (Cups), any visible eligible target is
      picked immediately; when ``True`` (Condition), waits/rewinds for higher priority.
    - ``allow_any_fallback``: ``False`` for Cups (never race a non-goal car); ``True``
      for Car Hunt and general Condition goals.
    - ``prefer_highest_score``: sweeps to select the strongest fuelled car in general pool.
    - Strictly enforces ``EMPTY`` only when ``swept_to_end and uncertain_count == 0``.
    """

    priority_cars: tuple[str, ...] = ()
    drained_ids: frozenset[str] = frozenset()
    allow_any_fallback: bool = True
    prefer_highest_score: bool = True
    strict_priority_order: bool = True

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
        if not self.allow_any_fallback and self.priority_cars:
            targets = {canonical_car_key(k) for k in self.priority_cars if canonical_car_key(k)}
            return bool(candidate_keys(candidate) & targets)
        return True

    def _finish_without_pick(self, summary: ScanSummary) -> tuple[PolicyAction, None, str]:
        if summary.swept_to_end and summary.uncertain_count == 0:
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
                        if summary.swipes >= summary.max_swipes:
                            return PolicyAction.UNSURE, None, "max_swipes_exceeded"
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
        if summary.swipes >= summary.max_swipes:
            return PolicyAction.UNSURE, None, "max_swipes_exceeded"
        if not summary.at_left_edge:
            return PolicyAction.SCROLL_PREV, None, f"rewind:{best.vehicle_id or best.title}"
        if not summary.at_right_edge:
            return PolicyAction.SCROLL_NEXT, None, f"seek:{best.vehicle_id or best.title}"
        return PolicyAction.UNSURE, None, "relocation_failed"

    def decide(
        self,
        visible: Sequence[CarCandidate],
        summary: ScanSummary,
    ) -> tuple[PolicyAction, CarCandidate | None, str]:
        eligible_visible = [c for c in visible if self.is_eligible(c)]
        targets = self._ordered_targets()
        if targets:
            verdict = self._decide_priority(visible, eligible_visible, summary, targets)
            if verdict is not None:
                return verdict
        return self._decide_general(visible, eligible_visible, summary)
