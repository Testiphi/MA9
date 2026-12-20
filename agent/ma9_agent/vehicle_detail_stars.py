"""Pure detail-row readers. Screen and vehicle identity belong to each caller."""
from __future__ import annotations

import re
from typing import Any, Mapping

import numpy as np

from .viewport import to_height_720p, try_to_height_720p, template_scales


def _eval_star_row(
    canvas: np.ndarray,
    layout,
    strategy: Mapping[str, Any],
    x_scale: float,
    y_scale: float | None = None,
) -> dict[str, Any]:
    ch, cw = canvas.shape[:2]
    ys = x_scale if y_scale is None else y_scale
    max_sc = max(x_scale, ys)
    r_half = 4 if max_sc == 1.0 else max(4, int(round(4 * max_sc)))
    states = []
    for x in (181, 205, 228, 252, 275, 299):
        if x_scale == 1.0 and ys == 1.0:
            sx, sy = layout.point_to_canvas((x, 96), "left", v_anchor="top")
        else:
            sx = int(round(layout.x_to_canvas(x, "left"))) if x_scale == 1.0 else int(round(x * x_scale))
            sy = int(round(96 * ys))
        patch = canvas[max(0, sy - r_half) : min(ch, sy + r_half + 1), max(0, sx - r_half) : min(cw, sx + r_half + 1)]
        if patch.size == 0:
            states.append("-")
            continue
        area_scale = (patch.shape[0] * patch.shape[1]) / 81.0
        min_full = 42 if max_sc == 1.0 else max(42, int(round(42 * area_scale)))
        min_weak = 15 if max_sc == 1.0 else max(15, int(round(15 * area_scale)))
        b, g, r = np.moveaxis(patch.astype(np.int16), 2, 0)
        gold = np.count_nonzero((r > 195) & (g > 155) & (b < 158))
        gray = np.count_nonzero((r > 85) & (r < 175) & (abs(g - r) < 24) & (abs(b - g) < 30))
        states.append("L" if gold >= min_full else "G" if gray >= min_full else "?" if max(gold, gray) >= min_weak else "-")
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


def detail_star_check(frame: np.ndarray, strategy: Mapping[str, Any]) -> dict[str, Any]:
    """Classify gold and grey patches separately from any mode-specific eligibility."""
    canvas, layout = to_height_720p(frame)
    primary = _eval_star_row(canvas, layout, strategy, 1.0, 1.0)
    if primary["reason"] != "stars_unverified" or canvas.shape[0] <= 730:
        return primary
    ratio = canvas.shape[0] / 720.0
    for xs, ys in ((1.0, ratio), (1.0, ratio ** 0.5), (ratio ** 0.5, ratio ** 0.5), (ratio, ratio)):
        scaled = _eval_star_row(canvas, layout, strategy, xs, ys)
        if scaled["reason"] != "stars_unverified":
            return scaled
    return primary


def detail_stars(frame: np.ndarray) -> tuple[int | None, int | None]:
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None, None
    observed = set()
    for scale in template_scales(layout.canvas_height):
        lit = slots = 0
        ended = False
        valid = True
        for index in range(6):
            if scale == 1.0:
                sx, sy = layout.point_to_canvas((180 + 24 * index, 95), "left", v_anchor="top")
            else:
                sx = layout.active_left + int(round((180 + 24 * index) * scale))
                sy = int(round(95 * scale))
            if not (0 <= sy < canvas.shape[0] and 0 <= sx < canvas.shape[1]):
                valid = False
                break
            blue, green, red = map(int, canvas[sy, sx])
            gold = red >= 190 and green >= 150 and blue < 160
            gray = 75 <= red <= 180 and max(abs(red - green), abs(green - blue)) < 20
            if not (gold or gray):
                ended = True
                continue
            if ended or (gold and lit != slots):
                valid = False
                break
            slots += 1
            lit += gold
        if valid and lit and slots >= 3:
            observed.add((lit, slots))
    return observed.pop() if len(observed) == 1 else (None, None)


def confirmed_star_row(frame, lit, slots):
    """Require agreement between centre pixels and the surrounding star patches for reuse."""
    if not lit or not slots:
        return False
    check = detail_star_check(frame, {"min_stars": 1})
    return (check["reason"] != "stars_unverified" and (check["lit"], check["total"]) == (lit, slots))
