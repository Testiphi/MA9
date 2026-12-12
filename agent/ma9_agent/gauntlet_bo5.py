"""Read a single numbered Gauntlet result from the upper left title line."""
from __future__ import annotations

import re

from .gauntlet_guard import compact, merged
from .gauntlet_controls import credible

_OUTCOME = r"获胜|胜利|失利|失败|已完成|WON|VICTORY|LOST|DEFEAT|COMPLETED"
_TITLE = re.compile(rf"(?:比赛|RACE)#?(\d+)({_OUTCOME})?")
_OUTCOME_ONLY = re.compile(_OUTCOME)
BANNER_HINT = re.compile(rf"(?:比赛|\bRACE)\s*#?\s*(?:\d+|{_OUTCOME})")


_WON = re.compile("挑战获胜|挑战胜利")
_LOST = re.compile("挑战失利|挑战失败")
_QUALIFIED = re.compile("资格赛结果|完成资格赛|FINISHQUALIFICATION")
_INCOMPLETE = re.compile(
    r"未完成|未完赛|中途退出|比赛中断|放弃比赛|取消资格|未能完成|00:00[.]000|"
    r"DNF|DIDNOTFINISH|NOTFINISHED|INCOMPLETE|DISQUALIFIED|FORFEIT"
)


def result_problem(words):
    """An abandoned attack can have a regular loss heading and a Continue button."""
    text = merged(words)
    titles = [pattern for pattern in (_WON, _LOST, _QUALIFIED) if pattern.search(text)]
    if not titles and not BANNER_HINT.search(text) and "下一场比赛" not in text and "NEXTRACE" not in text:
        return None
    if _INCOMPLETE.search(text):
        return "bo5_result_incomplete"
    if len(titles) > 1:
        return "bo5_result_conflicting_titles"
    if titles and not titles[0].search(merged(row for row in words if credible(row))):
        return "bo5_result_weak_title"
    return None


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
