"""Same-event car-picker column memory with adjacent-column check and full-scan fallback."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .policy import candidate_keys
from .types import CarCandidate


@dataclass(frozen=True)
class ColumnBookmark:
    """Remembered garage landing spot for one car within a single event."""

    event_key: str
    car_keys: frozenset[str]
    swipes_from_origin: int
    col_x: int
    row_y: int
    col_width: int = 240


class EventColumnMemory:
    """In-memory per-event bookmark table (never shared across distinct events)."""

    def __init__(self) -> None:
        self._bookmarks: dict[str, ColumnBookmark] = {}

    def get(self, event_key: str) -> ColumnBookmark | None:
        return self._bookmarks.get(event_key) if event_key else None

    def remember(self, event_key: str, candidate: CarCandidate, swipes_from_origin: int) -> None:
        if not event_key or candidate is None:
            return
        keys = frozenset(candidate_keys(candidate))
        if not keys:
            return
        bx0, _, bx1, _ = candidate.box
        width = max(140, int(bx1 - bx0)) if bx1 > bx0 else 240
        self._bookmarks[event_key] = ColumnBookmark(
            event_key=event_key,
            car_keys=keys,
            swipes_from_origin=max(0, int(swipes_from_origin)),
            col_x=int(candidate.point[0]),
            row_y=int(candidate.point[1]),
            col_width=width,
        )

    def invalidate(self, event_key: str) -> None:
        if event_key:
            self._bookmarks.pop(event_key, None)

    def invalidate_car(self, car_keys: Iterable[str], *, event_key: str | None = None) -> None:
        target = set(car_keys)
        if not target:
            return
        keys_to_check = [event_key] if event_key else list(self._bookmarks)
        for ev in keys_to_check:
            bm = self._bookmarks.get(ev)
            if bm is not None and bm.car_keys.intersection(target):
                self._bookmarks.pop(ev, None)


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
