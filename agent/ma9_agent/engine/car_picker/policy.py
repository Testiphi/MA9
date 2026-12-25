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

DEFAULT_LOOT_PRIORITY: tuple[str, ...] = ("ktm", "leaf", "zl1", "ds")
DEFAULT_LOOT_FULL_STAR: frozenset[str] = frozenset({"ktm", "leaf"})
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
    - Requires verified ``fuel > 0``, ``playable=True``, ``uncertain=False``, and full
      stars on ``full_star_ids`` (`ktm`, `leaf`).
    - Returns ``PolicyAction.EMPTY`` **only** when ``summary.swept_to_end`` is ``True``
      and ``summary.uncertain_count == 0``.
    """

    priority_ids: tuple[str, ...] = DEFAULT_LOOT_PRIORITY
    full_star_ids: frozenset[str] = DEFAULT_LOOT_FULL_STAR
    slot_order: tuple[int, ...] = ()
    drained_ids: frozenset[str] = frozenset()
    allow_any_fallback: bool = True

    def is_eligible(self, candidate: CarCandidate) -> bool:
        if candidate.uncertain or not candidate.playable:
            return False
        if type(candidate.fuel) is not int or candidate.fuel <= 0:
            return False
        keys = candidate_keys(candidate)
        req_full = {canonical_car_key(k) for k in self.full_star_ids}
        if keys & req_full:
            if type(candidate.stars) is not int or type(candidate.max_stars) is not int:
                return False
            if candidate.stars < candidate.max_stars:
                return False
        return True

    def _finish_without_pick(self, summary: ScanSummary) -> tuple[PolicyAction, None, str]:
        if summary.swept_to_end and summary.uncertain_count == 0:
            return PolicyAction.EMPTY, None, "no_car_with_fuel"
        reason = "uncertain_cards_seen" if summary.uncertain_count > 0 else "scan_not_at_end"
        return PolicyAction.UNSURE, None, reason

    def _decide_by_slots(
        self,
        visible: Sequence[CarCandidate],
        summary: ScanSummary,
    ) -> tuple[PolicyAction, CarCandidate | None, str]:
        by_slot = {c.slot: c for c in visible if c.slot is not None}
        for target_slot in self.slot_order:
            cand = by_slot.get(target_slot)
            if cand is not None and self.is_eligible(cand):
                return PolicyAction.PICK, cand, f"slot_{target_slot}_ready"
        if summary.swept_to_end or summary.at_right_edge:
            return self._finish_without_pick(summary)
        if summary.swipes >= summary.max_swipes:
            return PolicyAction.UNSURE, None, "max_swipes_exceeded"
        return PolicyAction.SCROLL_NEXT, None, "seek_slot"

    def _ordered_targets(self) -> tuple[str, ...]:
        drained = {canonical_car_key(k) for k in self.drained_ids}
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
        targets = self._ordered_targets()
        if not targets:
            if eligible_visible:
                return PolicyAction.PICK, eligible_visible[0], "first_eligible"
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
        fuelled_seen = {canonical_car_key(s) for s in summary.fuelled_seen_ids} - ineligible_visible
        visible_by_key: dict[str, CarCandidate] = {}
        for cand in eligible_visible:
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
                            return PolicyAction.UNSURE, None, "max_swipes_exceeded"
                        return PolicyAction.SCROLL_PREV, None, f"rewind:{target}"

        if not summary.swept_to_end and not summary.at_right_edge:
            if summary.swipes >= summary.max_swipes:
                return PolicyAction.UNSURE, None, "max_swipes_exceeded"
            return PolicyAction.SCROLL_NEXT, None, "seeking_priority"

        if self.allow_any_fallback and eligible_visible:
            return PolicyAction.PICK, eligible_visible[0], "fallback_eligible"
        return self._finish_without_pick(summary)
