"""Read a single numbered Gauntlet result from the upper left title line."""
from __future__ import annotations

import re

from .gauntlet_guard import compact
from .gauntlet_controls import credible

_OUTCOME = r"获胜|胜利|失利|失败|已完成|WON|VICTORY|LOST|DEFEAT|COMPLETED"
_TITLE = re.compile(rf"(?:比赛|RACE)#?(\d+)({_OUTCOME})?")
_OUTCOME_ONLY = re.compile(_OUTCOME)
BANNER_HINT = re.compile(rf"(?:比赛|\bRACE)\s*#?\s*(?:\d+|{_OUTCOME})")


def _box(row, width, height):
    box = row.get("box")
    if isinstance(box, (tuple, list)) and len(box) == 4 and all(type(n) in (int, float) for n in box):
        x, y, w, h = box
        if 0 <= x < x + w <= width and 0 <= y < y + h <= height:
            return x, y + h / 2, w, h
    return None


def read_banner(words, image_size):
    """Maa may return separate title and outcome boxes in arbitrary order.

    Only combine adjacent boxes on the same line. A weak conflicting read can
    veto the result, but cannot establish an index or outcome on its own.
    """
    unknown = None, None, None
    width, height = image_size
    rows = [(row, compact(row.get("text", ""))) for row in words if isinstance(row, dict)]
    titles = [(row, match) for row, text in rows if (match := _TITLE.fullmatch(text))]
    if len(titles) != 1:
        return unknown
    title, match = titles[0]
    box = _box(title, width, height)
    if not credible(title) or not box or match[1] not in {"1", "2", "3", "4", "5"}:
        return unknown
    x, cy, w, h = box
    if x + w / 2 > .38 * width or not .035 * height <= cy <= .23 * height:
        return unknown
    outcome = match[2]
    for row, text in rows:
        if not _OUTCOME_ONLY.fullmatch(text):
            continue
        other = _box(row, width, height)
        if not other:
            return unknown
        ox, ocy, ow, oh = other
        if abs(cy - ocy) > .45 * min(h, oh) or not -.4 * min(w, ow) <= ox - x - w <= .04 * width:
            continue
        if outcome is not None or not credible(row):
            return unknown
        outcome = text
    if not outcome:
        return unknown
    if outcome in ("已完成", "COMPLETED"):
        return int(match[1]), None, "qualification"
    return int(match[1]), outcome in ("获胜", "胜利", "WON", "VICTORY"), "attack"
