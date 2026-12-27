"""Local evidence for a closed daily ranking's highlighted row and passive reward labels."""
from __future__ import annotations

from dataclasses import dataclass
import re

import cv2
import numpy as np

from ..screen_evidence import Word, only
from ..viewport import ViewportLayout, capture_overlay
from .evidence import Observation


@dataclass(frozen=True)
class RankBand:
    center: int
    claimed: bool
    top: int
    bottom: int
    clipped: bool


@dataclass(frozen=True)
class RankPrize:
    tokens: int
    coins: int
    pack: str | None


def highlighted_band(obs: Observation, layout: ViewportLayout) -> RankBand | None:
    """The player's tier has one red (ready) or green (claimed) vertical field."""
    left, top, right, _ = layout.bounds_ltrb_to_canvas((88, 242, 210, 620), "left")
    bottom = round(layout.y_to_canvas(620, "bottom"))
    overlay = capture_overlay(obs.frame)
    if overlay and overlay[0] < right and overlay[2] > left and overlay[1] < bottom and overlay[3] > top:
        return None
    area = obs.frame[top:bottom, left:right]
    if not area.size:
        return None
    bands = []
    scale = max(1., layout.canvas_height / 720)
    kernel = np.ones((round(19 * scale), 1), np.uint8)
    for claimed, low, high in ((False, (0, 0, 214), (127, 53, 255)), (True, (0, 146, 93), (66, 255, 255))):
        votes = (cv2.inRange(area, low, high) > 0).mean(axis=1) > .44
        line = cv2.morphologyEx(votes.astype(np.uint8)[:, None], cv2.MORPH_CLOSE, kernel)
        for _, y, _, height, _ in cv2.connectedComponentsWithStats(line)[2][1:]:
            if height < 25:
                continue
            if not 93 <= height <= 163 * scale:
                return None
            first, last = top + int(y), top + int(y + height)
            clipped = min(first - top, bottom - last) <= .20 * int(height)
            bands.append(RankBand((first + last) // 2, claimed, first, last, clipped))
    return only(bands)


def _start(word: Word) -> float:
    return word.x - word.width / 2


def _column(layout, word, anchor):
    x = layout.x_from_canvas(_start(word), anchor)
    return only(i for i, origin in enumerate((683, 1013)) if abs(x - origin) < 15)


def _paired_amount(obs: Observation, label: Word):
    """Read just the column above this caption, rejecting competing digits even at low confidence."""
    start, y = _start(label), label.y
    if not (.83 <= label.score and 18 <= label.width <= 72 and 10 <= label.height <= 40):
        return None
    field = (start - 10, y - 41, start + 177, y - 11)
    amount = only(obs.evidence.region(field, 0))
    if (amount is None or amount.score < .83 or abs(_start(amount) - start) > 24
            or not 15 <= y - amount.y <= 38):
        return None
    captions = obs.evidence.region((start - 10, y - 10, start + 118, y + 10), 0)
    if only(captions) is not label:
        return None
    pattern = r"[1-9]\d{0,3}枚" if label.text == "蓝币" else r"[1-9]\d{0,2}(?:,\d{3}){1,2}"
    return amount if re.fullmatch(pattern, amount.text) else None


def _tier(obs, layout, y):
    left = layout.x_to_canvas(48, "left")
    right = layout.x_to_canvas(253, "left")
    return only(w for w in obs.evidence.region((left, y - 24, right, y + 24), .85)
                if re.fullmatch(r"前(?:[1-9]\d{0,5}|(?:[1-9]\d?|100)%)", w.text))


def _pack(obs, layout, anchor, y):
    left, right = (layout.x_to_canvas(x, anchor) for x in (644, 879))
    return only(w for w in obs.evidence.region((left, y - 22, right, y + 22), .85)
                if w.text in ("寻车赛事包", "寻车赛事包+"))


def _empty_last_slot(obs, layout, anchor, cy):
    """An unreadable printed amount is never evidence of an empty reward column."""
    left, right = (round(layout.x_to_canvas(x, anchor)) for x in (915, 1200))
    if any(obs.evidence.region((left, cy - 57, right, cy + 57), .24)):
        return False
    area = obs.frame[cy - 46:cy + 46, left + 4:right - 5]
    if not area.size:
        return False
    lo, hi, _, _ = cv2.minMaxLoc(cv2.cvtColor(area, cv2.COLOR_BGR2GRAY))
    return hi - lo < 37


def _columns(obs, layout, band, kind, anchor):
    top, bottom = 254, layout.y_to_canvas(612, "bottom")
    explained, highlighted = [], {}
    for row, label in zip(obs.rows, obs.evidence.words):
        if label.text not in ("蓝币", "金币"):
            continue
        slot = _column(layout, label, anchor)
        if slot is None or not top < label.y < bottom:
            return None
        selected = (band.top < label.y < band.bottom if band.clipped else 3 <= label.y - band.center <= 36)
        if label.text == "金币" and not selected:
            continue  # There is no currency-word exception to make for this other row.
        amount = _paired_amount(obs, label)
        if amount is None:
            return None
        pack = _pack(obs, layout, anchor, amount.y) if kind == "hunt_rank" else None
        if selected:
            if slot in highlighted:
                return None
            if band.clipped:
                # A footer fade can crop the coloured strip. The two rows must
                # still overlap the field and an actual printed tier must agree.
                if not band.top < amount.y < band.bottom or not _tier(obs, layout, amount.y):
                    return None
            elif not -31 <= amount.y - band.center <= 3:
                return None
            highlighted[slot] = label.text, int(amount.text.rstrip("枚").replace(",", "")), pack and pack.text
        if label.text == "蓝币":
            if (not selected or kind == "hunt_rank") and not _tier(obs, layout, amount.y):
                return None
            if kind == "hunt_rank" and (slot != 1 or not pack):
                return None
            explained.append(row)
    amounts = {label: value for label, value, _ in highlighted.values()}
    if kind == "hunt_rank":
        award = highlighted.get(1)
        if set(highlighted) == {1} and award[0] == "蓝币" and award[2]:
            return RankPrize(award[1], 0, award[2]), tuple(explained)
    elif (set(amounts) == {"金币", "蓝币"}
          or set(highlighted) == {0} and set(amounts) == {"蓝币"}
          and _empty_last_slot(obs, layout, anchor, band.center)):
        return RankPrize(amounts["蓝币"], amounts.get("金币", 0), None), tuple(explained)
    return None


def ranked_prize(obs: Observation, layout: ViewportLayout, band: RankBand, kind: str):
    """Read the selected prize and retain only the corroborated token captions."""
    if len(obs.rows) != len(obs.evidence.words):
        return None
    for anchor in (("right", "stretch") if layout.is_ultrawide else ("right",)):
        result = _columns(obs, layout, band, kind, anchor)
        if result:
            return result
    return None


def passive_labels(obs: Observation, layout: ViewportLayout, band: RankBand, kind: str):
    prize = ranked_prize(obs, layout, band, kind)
    return prize[1] if prize else None
