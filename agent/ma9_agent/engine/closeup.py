"""Reads several small places of one picture in a single OCR pass.

One pass for each place costs more than reading the whole frame, and a word at
the edge of a small crop is often misread. All places together, enlarged and
next to each other on one canvas, take less than half as long as the frame.
What one scale misses, another one mostly finds, and so does the difference to
an older picture, which is read in the same pass.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from ..screen_evidence import compact, confidence
from .evidence import Risk, assess_risk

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
    # Empty rows below the last place only cost time, but on a very low canvas the OCR overlooks whole words.
    used = max(y + h for (_, y), (_, h) in zip(corners, sizes))
    canvas = np.zeros((max(used, min(height, width * 9 // 16)), *frame.shape[1:]), frame.dtype)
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


def with_difference(before, after, places: list[Place], *, mute_diff: list[Place] = ()) -> tuple[Any, list[Place]]:
    """The newer picture, and below it only what these places gained or lost since the older one, enhanced, on grey.

    Pale print on the lines of an icon is hard to read in the picture itself. In the difference the icon is gone.
    ``mute_diff`` suppresses difference-panel double-exposure (e.g. a scrolling car-name marquee) while leaving the
    actual picture above completely untouched for normal 1.5x OCR.
    """
    import numpy as np

    below, height = np.full_like(after, 128), after.shape[0]
    for left, top, right, bottom in places:
        area = slice(top, bottom), slice(left, right)
        below[area] = np.clip(128 + 3 * (after[area].astype(np.float32) - before[area]), 0, 255).astype(np.uint8)
    for left, top, right, bottom in mute_diff:
        below[max(0, top):min(height, bottom), max(0, left):min(after.shape[1], right)] = 128
    return np.concatenate([after, below]), [*places, *((l, t + height, r, b + height) for l, t, r, b in places)]


NOISE = .3           # Same confidence floor as gateway.NOISE: below this is icon noise, never a word.
_NEW_WORD = re.compile(r"\d|[\u4e00-\u9fff]|[A-Za-z]{2,}")
_DIFF_MUST_KEEP = re.compile(
    r"\d|[¥￥$€£¢₩₽#]|[\u4e00-\u9fff]{2}|[买购币元円票油价费充礼券折惠钻金钱付支兑换确定认取消]|"
    r"(?:BUY|BUV|8UY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|ADS?|REFRESH|"
    r"USD|CNY|RMB|EUR|GBP|JPY|HKD|VIP|PRO|SALE|COST|PRICE|DEAL|PACK|PASS|FREE|SKIP|OPEN|GET|YES|OK|START|PLAY|NEXT|BACK|CLOSE|CLAIM)"
)


def _touches_any(box, places: tuple[Place, ...]) -> bool:
    if not box or len(box) != 4 or not places:
        return False
    x, y, w, h = box
    return any(l < x + w and x < r and t < y + h and y < b for l, t, r, b in places)


def read_difference(rows: list[dict], height: int, *, self_moving_places: tuple[Place, ...] = ()) -> list[dict]:
    """The rows of the picture, and with them what only the difference below it shows: any risk word, or any confident
    number or new word that is not already explained by the same word in the picture above."""
    shown = [r for r in rows if r["box"][1] < height]
    below = [dict(r, box=[r["box"][0], r["box"][1] - height, *r["box"][2:]]) for r in rows if r["box"][1] >= height]
    sure = lambda rows: [r for r in rows if confidence(r, 1.0) >= NOISE]
    if assess_risk(below).level is Risk.CLEAR:
        shown_sure = sure(shown)
        kept = []
        for row in sure(below):
            text = compact(row.get("text")).upper()
            if not _NEW_WORD.search(text):
                continue
            if (self_moving_places and _touches_any(row.get("box"), self_moving_places)
                    and assess_risk([row]).level is Risk.CLEAR
                    and not _DIFF_MUST_KEEP.search(text)
                    and len(re.findall(r"[A-Z]", text)) <= 3):
                continue
            over = [seen for seen in shown_sure if one_place(row, seen)]
            if any(text == compact(seen.get("text")).upper()
                   or (not re.search(r"\d", text) and (
                       any(ch in compact(seen.get("text")).upper() for ch in text)
                       or (len(text) == 1 and confidence(row, 1.0) < 0.5 and confidence(seen, 1.0) >= 0.9)))
                   for seen in over):
                continue
            kept.append(row)
        below = kept
    return add_rows(shown, below)


def one_place(a, b) -> bool:
    """Do two readings speak of the same word on the picture, whatever they make of it?"""
    (x, y, w, h), (left, top, wide, high) = a["box"], b["box"]
    common = max(0, min(x + w, left + wide) - max(x, left)) * max(0, min(y + h, top + high) - max(y, top))
    return common > .4 * min(w * h, wide * high)


def add_rows(rows: list[dict], more: list[dict]) -> list[dict]:
    """Both readings together. The same word at the same place counts once, two different ones both count."""
    same = lambda a, b: one_place(a, b) and compact(a["text"]) == compact(b["text"])
    return rows + [row for row in more if not any(same(row, seen) for seen in rows)]


__all__ = ["SCALES", "add_rows", "arrange", "one_place", "read_difference", "read_places", "with_difference"]
