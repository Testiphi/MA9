"""Verify a specific non-text club crest on the three-opponent board."""
from __future__ import annotations

import hashlib
import re

import cv2
import numpy as np

from .gauntlet_controls import _rows, center, challenge_ticket_target, credible, nearby
from .gauntlet_guard import Halt, Sample, compact, merged, require_clear
from .screen_evidence import confidence
from .screen_risk import isolated_symbols


# Only the 24x24 red car icon, excluding adjacent club lettering. A different
# crest, resolution, compression or overlay must go to the normal spend guard.
_CREST = "53ef4d7e85308a51b3c51f2224c8ba0be84048dcf4b37d5ad84f4a52f9ca4900"


def _read_plaque(io, sample):
    """Verify all three cards and re-read the entire icon-and-name strip."""
    from .gauntlet_daily_fsm import GauntletScreenState, observe_gauntlet_screen

    frame, words = sample.frame, sample.words
    marks = isolated_symbols(frame, words)
    if (len(marks) != 1 or compact(marks[0]["text"]) != "¥" or not 0 < confidence(marks[0]) < .4
            or sample.blue is None or sample.coins is None
            or re.search("升级|升星|再抽|领取|解锁|订阅|付费|开通|优惠", merged(words))
            or any("商店" in compact(r.get("text")) and not (
                compact(r["text"]) == "商店" and nearby(center(r), (1112, 31), 8)) for r in words)):
        return None
    mark = marks[0]
    x, y, w, h = mark["box"]
    if (not all(type(n) is int for n in mark["box"]) or (w, h) != (26, 24) or abs(y-366) > 2
            or hashlib.sha256(frame[y:y+24, x:x+24].tobytes()).hexdigest() != _CREST):
        return None
    titles = _rows(sample, (60, 145, 100, 28))
    if len(titles) != 1 or not credible(titles[0]) or compact(titles[0]["text"]) != "选择对手":
        return None
    names = []
    for col in (192, 597, 1001):
        labels = _rows(sample, (col-124, 324, 248, 42))
        if len(labels) != 1 or not credible(labels[0]) or not nearby(center(labels[0]), (col, 345), 10):
            return None
        names.append(compact(labels[0]["text"]))
    col = min((192, 597, 1001), key=lambda c: abs(x-c))
    strip = _rows(sample, (col-135, 366, 270, 34))
    if len(strip) != 2 or mark not in strip:
        return None
    club = next(r for r in strip if r is not mark)
    label = compact(club["text"])
    left, top, width, height = club["box"]
    right = left + width
    if (not all(type(n) is int for n in club["box"]) or not .95 <= confidence(club) <= 1
            or not re.fullmatch(r"[\u4e00-\u9fff]{2,10}", label)
            or not 19 <= left-x <= 29 or abs(top-y) > 3 or not 20 <= height <= 29
            or not 30 <= width <= 165 or abs((x+right)/2-col) > 7):
        return None
    # Detect both split prices and a mistaken original club label. The enlarged
    # OCR must find just the name to the right, with no glyph over the crest.
    for scale in (3, 4):
        io.check()
        image = cv2.resize(frame[y-4:y+29, x-2:right+1], None, fx=scale, fy=scale,
                           interpolation=cv2.INTER_CUBIC)
        rows = io.ocr_fn(io.context, image, (0, 0, image.shape[1], image.shape[0]))
        io.check()
        if (len(rows) != 1 or confidence(rows[0]) < .95 or compact(rows[0]["text"]) != label
                or not center(rows[0]) or rows[0]["box"][0] < 25*scale
                or not nearby(tuple(n/scale for n in center(rows[0])),
                              (left+width/2-x+2, top+height/2-y+4), 7)):
            return None
    # Keep the raw result for diagnostics. Only the independently verified
    # game graphic is non-text, never filter the caller's original word list.
    checked = Sample(frame, [dict(r, text="", original_text=r["text"], source="verified_club_crest")
                             if r is mark else r for r in words], sample.blue, sample.coins)
    require_clear(checked)
    board = observe_gauntlet_screen(checked.words, frame=frame)
    if (board.screen is not GauntletScreenState.CHALLENGE_OPPONENTS or board.tickets_max != 5
            or board.gloves_max != 22 or board.gloves_cur is None
            or not re.fullmatch(r"立即刷新[1-9]\d{4,5}金币", compact(board.refresh_button_text))):
        return None
    challenge_ticket_target(checked, board, (252, 536))  # checks all three prices and button colors
    return (sample.blue, sample.coins, board.tickets_cur, board.gloves_cur, board.refresh_button_text,
            tuple(names), label, x, y), checked


def review_crest(io, initial, stage):
    """No input. Only two new, identical verified boards can resolve the first alert."""
    first = _read_plaque(io, initial)
    if first is None:
        return initial
    previous = initial
    for delay in (.24, .43):
        io.wait(delay)
        fresh = io.read(stage, _review_crest=False)
        if np.shares_memory(fresh.frame, initial.frame) or np.shares_memory(fresh.frame, previous.frame):
            raise Halt("popup:unverified_spend")
        result = _read_plaque(io, fresh)
        if not result or result[0] != first[0]:
            raise Halt("popup:unverified_spend")
        previous = result[1]
    io.check()
    return previous
