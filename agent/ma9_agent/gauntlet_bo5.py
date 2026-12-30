"""Read a single numbered Gauntlet result from the upper left title line."""
from __future__ import annotations

import re

from .gauntlet_guard import compact, merged
from .gauntlet_controls import credible, history_headers
from .viewport import action_layout, layout_of_frame

_DEFENSE = ("未能提升", "已提升")
_OUTCOME = r"获胜|胜利|失利|失败|已完成|WON|VICTORY|LOST|DEFEAT|COMPLETED|" + "|".join(_DEFENSE)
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


def attack_receipt(words, *, frame=None):
    """Read the local player's right side of a numbered attack result."""
    return _race_receipt(words, attack=True, frame=frame)


def qualification_receipt(words, *, frame=None):
    return _race_receipt(words, attack=False, frame=frame)


def _race_receipt(words, *, attack, frame):
    from .gauntlet_controls import center, inside
    layout = layout_of_frame(frame)
    def region(box, anchor="center"):
        roi = layout.roi_xywh_to_canvas(box, anchor, v_anchor="top")
        return [r for r in words if inside(center(r, frame=frame), roi) and r.get("confidence", 0) >= .70]
    def single(box, pattern, anchor="center"):
        hits = [compact(r["text"]) for r in region(box, anchor) if re.fullmatch(pattern, compact(r["text"]))]
        return hits[0] if len(hits) == 1 else None
    clock = r"\d{2}:[0-5]\d[.]\d{3}"
    if not attack:
        return dict(race_time=single((420,200,215,65), clock),
                    city=single((45,100,185,35), r"[一-龥]+", "left"),
                    track=single((235,100,300,35), r"[一-龥]+", "left"),
                    car_words=region((535,145,325,61)))
    return dict(race_time=single((695,200,240,65), clock),
                opponent_time=single((325,200,240,65), clock),
                city=single((45,100,185,35), r"[一-龥]+", "left"),
                track=single((235,100,300,35), r"[一-龥]+", "left"),
                car_words=region((845,145,305,60)))


def result_problem(words, *, frame=None):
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
        # A column ending in “挑战” and the next row's “失败” do not form a race title.
        # Preserve incomplete/conflicting results, genuine titles, and every price cue.
        headers = history_headers(frame, words)
        if headers and not titles[0].search("".join(
                compact(r["text"]) + (" " if r in headers else "") for r in words)):
            return None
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
        # A shared digit may occur in both overlapping OCR boxes.
        repeated = re.fullmatch(rf"([1-5])({_OUTCOME})", text)
        if not repeated and not _OUTCOME_ONLY.fullmatch(text):
            continue
        other = _box(row, width, height)
        if not other:
            return unknown
        ox, ocy, ow, oh = other
        if abs(cy - ocy) > .45 * min(h, oh) or not -.4 * min(w, ow) <= ox - x - w <= .04 * width:
            continue
        if repeated:
            if repeated[1] != match[1] or ox >= x + w:
                return unknown
            text = repeated[2]
        if outcome is not None or not credible(row):
            return unknown
        outcome = text
    if not outcome:
        return unknown
    if outcome in ("已完成", "COMPLETED"):
        return int(match[1]), None, "qualification"
    if outcome in _DEFENSE:
        return int(match[1]), outcome != "未能提升", "ranked_defense"
    return int(match[1]), outcome in ("获胜", "胜利", "WON", "VICTORY"), "attack"


def winning_prefix(frame, index):
    """Read only fully won prefixes on the centred, numbered finish panel."""
    import cv2
    import numpy as np
    layout = action_layout(frame)
    if index not in (2, 3) or not layout:
        return False
    x, y = layout.point_to_canvas((428, 625), "center", "bottom")
    b, g, r = cv2.split(frame[y:y+60, x:x+424])
    ink = ((g > 200) & (r > 140) & (b < 105)).astype(np.uint8)
    mask = np.zeros((41, 41), np.uint8)
    cv2.fillConvexPoly(mask, np.array([[0,20],[20,0],[40,20],[20,40]]), 1)
    cv2.line(mask, (20,10), (20,31), 0, 2)
    cv2.polylines(mask, [np.array([[11,19],[20,10],[29,19]])], False, 0, 2)
    for i, x in enumerate((68, 141, 214, 287, 360)):
        piece = ink[:, x-25:x+26]
        if i >= index:
            if piece.sum() > 40:
                return False
            continue
        if not 635 <= piece.sum() <= 802 or cv2.matchTemplate(
                piece, mask, cv2.TM_CCOEFF_NORMED).max() < .79:
            return False
    return True
