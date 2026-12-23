"""Reads several small places of one picture in a single OCR pass.

One pass for each place costs more than reading the whole frame, and a word at
the edge of a small crop is often misread. All places together, enlarged and
next to each other on one canvas of the size of the frame, take less than half
as long as the frame. What one scale misses, another one mostly finds.
"""
from __future__ import annotations

from typing import Any, Callable

from ..screen_evidence import compact

SCALES = 1.5, 2.5    # The first always fits on a car page. Together they missed the fewest words there.
GAP = 16             # Pixels between two places, so that no word seems to run from one into the other.

Place = tuple[int, int, int, int]     # Left, top, right, bottom.


def arrange(sizes: list[tuple[int, int]], width: int, height: int) -> list[tuple[int, int]] | None:
    """Where each rectangle goes, in rows with the tallest first. None when they do not fit."""
    x = y = row = 0
    corners: list[tuple[int, int]] = [(0, 0)] * len(sizes)
    for i in sorted(range(len(sizes)), key=lambda i: -sizes[i][1]):
        w, h = sizes[i]
        if x and x + w > width:
            x, y, row = 0, y + row + GAP, 0
        if w > width or y + h > height:
            return None
        corners[i] = x, y
        x, row = x + w + GAP, max(row, h)
    return corners


def read_places(read: Callable[[Any], list[dict]], frame, places: list[Place], scale: float) -> list[dict] | None:
    """The rows of these places, with their boxes on ``frame``. None when the places do not fit so large.

    ``read`` is what reads a complete frame.
    """
    import cv2
    import numpy as np

    height, width = frame.shape[:2]
    sizes = [(round((right - left) * scale), round((bottom - top) * scale)) for left, top, right, bottom in places]
    corners = arrange(sizes, width, height)
    if corners is None:
        return None
    canvas = np.zeros_like(frame)
    for (left, top, right, bottom), (x, y), size in zip(places, corners, sizes):
        canvas[y:y + size[1], x:x + size[0]] = cv2.resize(frame[top:bottom, left:right], size,
                                                          interpolation=cv2.INTER_CUBIC)
    rows = []
    for row in read(canvas):
        bx, by, bw, bh = row["box"]
        for (left, top, _, _), (x, y), (w, h) in zip(places, corners, sizes):
            if x <= bx + bw / 2 < x + w and y <= by + bh / 2 < y + h:
                rows.append(dict(row, box=[left + round((bx - x) / scale), top + round((by - y) / scale),
                                           max(1, round(bw / scale)), max(1, round(bh / scale))]))
                break
    return rows


def add_rows(rows: list[dict], more: list[dict]) -> list[dict]:
    """Both readings together. The same word at the same place counts once, two different ones both count."""
    def same(a, b):
        (x, y, w, h), (left, top, wide, high) = a["box"], b["box"]
        common = max(0, min(x + w, left + wide) - max(x, left)) * max(0, min(y + h, top + high) - max(y, top))
        return common > .4 * min(w * h, wide * high) and compact(a["text"]) == compact(b["text"])
    return rows + [row for row in more if not any(same(row, seen) for seen in rows)]


__all__ = ["SCALES", "add_rows", "arrange", "read_places"]
