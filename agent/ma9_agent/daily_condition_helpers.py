"""Helper policies for reusable Daily Condition Events (每日条件赛事).

Kept in a compact, zero-``maa`` module (<=300 lines, <=90 lines/function) so
``daily_condition_event.py`` stays strictly under its shrink-only legacy caps.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from . import daily_event_screen as screen
from .n74_cards import badge, condition_count
from .screen_risk import PRICE_OR_CONFIRMATION, SPEND


_REPEAT_ARROW_PREFIXES = ("2", "3", "5", "6")


def sort_ocr_lines(words: Iterable[tuple[float, float, str]], *, line_tol: float = 10.0) -> list[tuple[float, float, str]]:
    """Cluster OCR fragments by visual row, then sort left-to-right within each row.

    Prevents same-line multi-box headings or multi-line captions from reversing order when
    the right-hand OCR box has a slightly smaller vertical center (0.5-2 px) than the left.
    """
    ordered = sorted(words, key=lambda item: (item[0], item[1]))
    lines: list[list[tuple[float, float, str]]] = []
    for item in ordered:
        if not lines or abs(item[0] - lines[-1][0][0]) > line_tol:
            lines.append([item])
        else:
            lines[-1].append(item)
    return [word for line in lines for word in sorted(line, key=lambda item: item[1])]


def read_header_text(rows: list[dict], rect: tuple[float, float, float, float], minimum: float = 0.78) -> str:
    """Read a single- or multi-box event title left-to-right without vertical jitter inversion."""
    words = screen.region(rows, rect, minimum)
    if not words:
        return ""
    return "".join(text for _, _, text in sort_ocr_lines(words, line_tol=14.0))


def parse_daily_counter(
    raw: str,
    frame,
    directory,
    column: float,
    tick_band: tuple[int, int],
    *,
    counter_y: float | None = None,
) -> tuple[int, int] | None:
    """Parse one daily condition counter pill while tolerating repeat-arrow OCR prefixes.

    Delegates first to ``n74_cards.condition_count(..., daily=True)``. Only when that returns
    ``None`` and the raw text has no price/spend keywords does it strip a single leading
    repeat-arrow misread digit (``2``/``3``/``5``/``6``, e.g. ``20/10`` -> ``0/10``,
    ``60/1`` -> ``0/1``), requiring a verified ``blue`` or ``red`` pill chroma when ``frame``
    is present.
    """
    pair = condition_count(raw, frame, directory, column, tick_band, daily=True)
    if pair is not None:
        return pair
    upper = raw.upper()
    if SPEND.search(upper) or PRICE_OR_CONFIRMATION.search(upper):
        return None
    m = re.fullmatch(r"[^\d]*(\d{1,3})/(\d{1,3})", raw)
    if not m:
        return None
    num_str, total_str = m.groups()
    done, total = int(num_str), int(total_str)
    if total < 1 or done <= total or len(num_str) < 2 or num_str[0] not in _REPEAT_ARROW_PREFIXES:
        return None
    trimmed = int(num_str[1:])
    if trimmed > total:
        return None
    if frame is not None and badge(frame, round(column), counter_y=counter_y) not in ("blue", "red"):
        return None
    return trimmed, total


def apply_perfect_nitro_policy(variant: dict[str, Any], targets: set[str]) -> bool:
    """Enable ``auto_perfect_blue`` for ``perfect`` targets without adding 360s or heavy drifts.

    Preserves the track's original actions so both ``完美驾驶`` and timed-record pace stay intact.
    When ``shockwave`` is also targeted, purple Shockwave retains priority over blue nitro.
    Returns ``True`` when the policy was applied for ``perfect``.
    """
    if "perfect" not in targets or "shockwave" in targets:
        return False
    variant.setdefault("nitro_policy", {}).update(
        auto_perfect_blue=True,
        blue_suppress_ranges=[],
    )
    return True


def has_pending_car_timed_goal(
    car: str | None,
    goals: Mapping[str, list[int]],
    goal_meta: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Return True when ``car`` has at least one unlocked unfinished ``car_timed`` goal."""
    if not car:
        return False
    for label, pair in goals.items():
        if len(pair) != 2 or pair[0] >= pair[1]:
            continue
        meta = goal_meta.get(label) or {}
        if not meta.get("locked") and meta.get("kind") == "car_timed" and meta.get("car") == car:
            return True
    return False


class CarTimedStopLoss:
    """Track per-car pure-speed misses to stop burning tickets on under-starred timed cars.

    If a car runs ``max_misses`` (default 2) consecutive pure-speed races while it still has
    unlocked unfinished ``car_timed`` goals and advances none of its own ``car_timed`` goals
    (even if general goals like ``完成比赛`` advance), that car is removed from the current
    round's priority car pool so other cars with unfinished packs are driven first.
    """

    def __init__(self, max_misses: int = 2) -> None:
        if type(max_misses) is not int or max_misses < 1:
            raise ValueError("max_misses must be a positive integer")
        self.max_misses = max_misses
        self._misses: dict[str, int] = {}
        self.blocked_cars: set[str] = set()

    def reset(self) -> None:
        self._misses.clear()
        self.blocked_cars.clear()

    def is_blocked(self, car: str | None) -> bool:
        return bool(car and car in self.blocked_cars)

    def misses_of(self, car: str | None) -> int:
        return self._misses.get(car, 0) if car else 0

    def observe_race(
        self,
        car: str | None,
        *,
        pure_speed: bool,
        before_goals: Mapping[str, list[int]],
        gained: Iterable[str],
        goal_meta: Mapping[str, Mapping[str, Any]],
    ) -> bool:
        """Record one settled race. Returns ``True`` if ``car`` newly triggered stop-loss."""
        if not car or not pure_speed:
            return False
        if not has_pending_car_timed_goal(car, before_goals, goal_meta):
            return False
        advanced_own_timed = any(
            (goal_meta.get(label) or {}).get("car") == car
            and (goal_meta.get(label) or {}).get("kind") == "car_timed"
            for label in gained
        )
        if advanced_own_timed:
            self._misses[car] = 0
            return False
        count = self._misses.get(car, 0) + 1
        self._misses[car] = count
        if count >= self.max_misses and car not in self.blocked_cars:
            self.blocked_cars.add(car)
            return True
        return False


def record_post_race_adaptation(
    session: Any,
    *,
    had_stunts: bool,
    actual_ms: int | None,
    post_target_ms: int | None,
    before_goals: Mapping[str, list[int]],
    gained: Iterable[str],
    before_meta: Mapping[str, Mapping[str, Any]],
) -> None:
    """Update per-car speed-only fallback and pure-speed timed stop-loss after a settled race."""
    car = getattr(session, "assigned", None)
    if not car:
        return
    if had_stunts and post_target_ms is not None and actual_ms is not None and actual_ms > post_target_ms:
        session.speed_only_cars.add(car)
        session.record("switch_car_to_speed_only", car=car, race_time=getattr(session, "race_time", None))
    tracker = getattr(session, "car_stop_loss", None)
    if tracker is not None and tracker.observe_race(
        car,
        pure_speed=not had_stunts,
        before_goals=before_goals,
        gained=gained,
        goal_meta=before_meta,
    ):
        session.record("car_timed_stop_loss", car=car, misses=tracker.misses_of(car))
