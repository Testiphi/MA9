"""Same-event car-picker column memory with adjacent-column check and full-scan fallback."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .policy import candidate_keys
from .types import CarCandidate, PolicyAction, ScanSummary


@dataclass(frozen=True)
class ColumnBookmark:
    """Remembered garage landing spot for one car within a single event."""

    event_key: str
    car_keys: frozenset[str]
    swipes_from_origin: int
    col_x: int
    row_y: int
    col_width: int = 240
    survey_complete: bool = False
    candidate: CarCandidate | None = None


class EventColumnMemory:
    """In-memory per-event bookmark table (never shared across distinct events)."""

    def __init__(self) -> None:
        self._bookmarks: dict[str, list[ColumnBookmark]] = {}
        self._last: dict[str, ColumnBookmark] = {}

    def offset(self, event_key, snap):
        if snap.at_left_edge:
            return 0
        last = self._last.get(event_key)
        if last and any(last.car_keys & candidate_keys(c) and abs(c.point[0]-last.col_x) <= 14
                        and abs(c.point[1]-last.row_y) <= 14 for c in snap.candidates_seen):
            return last.swipes_from_origin
        return None

    def get(self, event_key: str) -> ColumnBookmark | None:
        rows = self._bookmarks.get(event_key)
        return rows[0] if rows else None

    def target(self, event_key, policy, skipped):
        """Rank hints with today's constraints. Only a live card may authorize a tap."""
        self.invalidate_car(set(getattr(policy, "drained_ids", ())) | skipped, event_key=event_key)
        first = self.get(event_key)
        if not first or not first.survey_complete:
            return first
        rows = self._bookmarks[event_key]
        pool = [b.candidate for b in rows if policy.is_eligible(b.candidate)]
        if pool:
            action, best, _ = policy.decide(pool, ScanSummary(0, True, True, True, 0, candidates_seen=tuple(pool)))
            if action is PolicyAction.PICK:
                return next((b for b in rows if b.candidate is best), None)
        return None

    def save_survey(self, event_key, policy, selected, offset, summary, positions):
        self.invalidate(event_key)
        complete = summary.swept_to_end and not summary.uncertain_count
        for car in reversed(summary.candidates_seen):
            keys = candidate_keys(car)
            if keys in positions and policy.is_eligible(car):
                self.remember(event_key, car, positions[keys], survey_complete=complete)
        self.remember(event_key, selected, offset, survey_complete=complete)

    def remember(self, event_key: str, candidate: CarCandidate, swipes_from_origin: int, *, survey_complete=False) -> None:
        if not event_key or candidate is None:
            return
        keys = frozenset(candidate_keys(candidate))
        if not keys:
            return
        self.invalidate_car(keys, event_key=event_key)
        bookmark = ColumnBookmark(event_key, keys, max(0, int(swipes_from_origin)), *candidate.point,
                                  max(140, candidate.box[2]), survey_complete, candidate)
        self._bookmarks.setdefault(event_key, []).insert(0, bookmark)
        self._last[event_key] = bookmark

    def invalidate(self, event_key: str) -> None:
        if event_key:
            self._bookmarks.pop(event_key, None)
            self._last.pop(event_key, None)

    def invalidate_car(self, car_keys: Iterable[str], *, event_key: str | None = None) -> None:
        target = set(car_keys)
        if not target:
            return
        keys_to_check = [event_key] if event_key else list(self._bookmarks)
        for ev in keys_to_check:
            if ev in self._bookmarks:
                self._bookmarks[ev] = [b for b in self._bookmarks[ev] if b.car_keys.isdisjoint(target)]


def match_in_columns(
    visible: Sequence[CarCandidate],
    bookmark: ColumnBookmark,
    *,
    allow_adjacent_viewport: bool = False,
) -> tuple[CarCandidate | None, str]:
    """Match remembered car in this column first, then adjacent ±1 column (or adjacent viewport).

    Returns ``(candidate, zone)`` where ``zone`` is ``"same_col"``, ``"adjacent_col"``,
    ``"adjacent_viewport"``, or ``""`` when no verified match is present.
    """
    col_tol = max(110, round(bookmark.col_width * 0.65))
    adj_tol = max(320, round(bookmark.col_width * 1.85))
    matches: list[tuple[int, int, CarCandidate, str]] = []
    for cand in visible:
        if cand.uncertain or not bookmark.car_keys.intersection(candidate_keys(cand)):
            continue
        if bookmark.candidate and bookmark.candidate.tier != cand.tier:
            continue
        dx = abs(int(cand.point[0]) - bookmark.col_x)
        dy = abs(int(cand.point[1]) - bookmark.row_y)
        if dx <= col_tol:
            matches.append((0, dx + dy // 4, cand, "same_col"))
        elif dx <= adj_tol:
            matches.append((1, dx + dy // 4, cand, "adjacent_col"))
        elif allow_adjacent_viewport:
            matches.append((2, dx + dy // 4, cand, "adjacent_viewport"))
    if not matches:
        return None, ""
    matches.sort(key=lambda item: (item[0], item[1]))
    _, _, best, zone = matches[0]
    return best, zone


__all__ = ["ColumnBookmark", "EventColumnMemory", "match_in_columns"]
