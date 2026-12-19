"""Pure detail-row readers. Screen and vehicle identity belong to each caller."""
from __future__ import annotations

import re
from typing import Any, Mapping

import numpy as np

from .vehicle_screen import normalize


def detail_star_check(frame: np.ndarray, strategy: Mapping[str, Any]) -> dict[str, Any]:
    """Classify gold and grey patches separately from any mode-specific eligibility."""
    frame = normalize(frame)
    states = []
    for x in (181, 205, 228, 252, 275, 299):
        b, g, r = np.moveaxis(frame[92:101, x-4:x+5].astype(np.int16), 2, 0)
        gold = np.count_nonzero((r > 195) & (g > 155) & (b < 158))
        gray = np.count_nonzero((r > 85) & (r < 175) & (abs(g-r) < 24) & (abs(b-g) < 30))
        states.append("L" if gold >= 42 else "G" if gray >= 42 else "?" if max(gold, gray) >= 15 else "-")
    pattern = "".join(states)
    lit = pattern.count("L")
    slots = lit + pattern.count("G")
    minimum = max(1, min(6, int(strategy.get("min_stars", 3))))
    missing = max(0, min(1, int(strategy.get("max_missing_stars", 1))))
    required = max(minimum, slots - missing)
    if slots < 3 or not re.fullmatch("L*G*-*", pattern):
        reason = "stars_unverified"
    elif lit < required:
        reason = "below_star_floor"
    else:
        reason = None
    return dict(lit=lit, total=slots, required=required, reason=reason)


def detail_stars(frame: np.ndarray) -> tuple[int | None, int | None]:
    lit = slots = 0
    ended = False
    for index in range(6):
        blue, green, red = map(int, frame[95, 180 + 24 * index])
        gold = red >= 190 and green >= 150 and blue < 160
        gray = 75 <= red <= 180 and max(abs(red - green), abs(green - blue)) < 20
        if not (gold or gray):
            ended = True
            continue
        if ended or (gold and lit != slots):
            return None, None
        slots += 1
        lit += gold
    return (lit, slots) if lit and slots >= 3 else (None, None)


def confirmed_star_row(frame, lit, slots):
    """Require agreement between centre pixels and the surrounding star patches for reuse."""
    if not lit or not slots:
        return False
    check = detail_star_check(frame, {"min_stars": 1})
    return (check["reason"] != "stars_unverified" and (check["lit"], check["total"]) == (lit, slots))
