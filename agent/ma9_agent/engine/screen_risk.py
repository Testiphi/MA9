"""Geometric evidence for noninteractive gallery copy and receipt controls."""
import re

import cv2
import numpy as np

from ..popup_vision import modal_close_evidence
from ..screen_evidence import back_arrow_point, center, compact, confidence, only
from ..screen_risk import SPEND, receipt_control_veto
from ..viewport import action_layout
from .evidence import Observation
from .gallery_semantics import carousel_slots
from .gallery_ticket import _TRIAL_INTRO
from .menu_evidence import _button_face, _two_buttons, button_risk, positive_spend_modal, trial_poster_tail
from .receipt_trade import passive_trade_pairs


def token_receipt_veto(obs, button, explained):
    """Check residual sale cues and the measured contact, independent of card count."""
    if "交易价格" in obs.text:
        explained = (*explained, *passive_trade_pairs(obs, is_passive=True, button=button))
    rest = [r for r in obs.rows if not any(r is item for item in explained)]
    if (receipt_control_veto(rest, obs.frame) or re.search("消费|票券|特惠|解锁|商店", obs.text)
            or ("恭喜" in obs.text) != ("获得了这些奖励" in obs.text)
            or obs.once(positive_spend_modal)):
        return True
    # A second amount printed inside the card above its earned quantity is ambiguous.
    for title in obs.evidence.words:
        if title.text == "蓝币" and any(re.fullmatch(r"[0-9,]+", w.text)
                and 0 < w.y-title.y < 190 and abs(w.x-title.x) < 3*title.width for w in obs.evidence.words):
            return True
    face = _button_face(obs.frame, *button.point)
    if not face:
        return True
    x, y, w, h = face
    pad = h//3
    left, top = max(0, x-pad), max(0, y-pad)
    roi = left, top, x+w+pad-left, y+h+pad-top
    if button_risk(obs, button.point, button_rect=roi):
        return True
    # Gold and lime symbols may be absent from OCR even on a white button.
    blue, green, _ = cv2.split(obs.frame[top:y+h+pad, left:x+w+pad].astype(np.int16))
    return bool(cv2.erode(((green > 130) & (green-blue > 45)).astype(np.uint8), None).any())


def _trial_lines(rows, layout):
    """Join only consecutive left-aligned lines of the known event description."""
    top, bottom = (layout.y_to_canvas(y, "center") for y in (220, 420))
    candidates = []
    for row in rows:
        text = compact(row.get("text")).rstrip("。.")
        box = row.get("box")
        if (not text or text not in _TRIAL_INTRO or confidence(row) < .75
                or not center(box, max_width=layout.canvas_width, max_height=layout.canvas_height)):
            continue
        x, y, w, h = box
        if (layout.active_left <= x < x+w <= layout.active_left+.7*layout.active_width
                and top <= y < y+h <= bottom and 0.02*layout.canvas_height <= h <= .08*layout.canvas_height):
            candidates.append((row, text))
    parts, copy = [], ""
    for row, text in sorted(candidates, key=lambda item: item[0]["box"][1]):
        x, y, _, h = row["box"]
        if not parts and not _TRIAL_INTRO.startswith(text):
            continue
        if parts:
            a, b, _, height = parts[-1]["box"]
            if abs(x-a) > height/2:
                continue
            if not .65*height <= y-b <= 1.45*height or not .7*height <= h <= 1.35*height:
                return ()
        parts.append(row)
        copy += text
    return tuple(parts) if copy == _TRIAL_INTRO else ()


def wrapped_trial_rows(rows, frame):
    """Explain the matched lines only, leaving all button and modal evidence intact."""
    layout = action_layout(frame)
    if not layout or not (parts := _trial_lines(rows, layout)):
        return ()
    obs = Observation(0, 0., frame, tuple(rows))
    x, y, _, h = parts[0]["box"]
    right = max(a+w for a, _, w, _ in (r["box"] for r in parts))
    bottom = max(b+height for _, b, _, height in (r["box"] for r in parts))
    rest = tuple(r for r in rows if not any(r is part for part in parts))
    local = Observation(0, 0., frame, rest)
    if (not any(t.text.endswith("试驾赛事") and t.score >= .8 and x <= t.x <= right
                and h < y-t.y < 3*h for t in obs.evidence.words)
            or not any(t.text == "精选奖励" and t.score >= .8 and t.x > right and 0 < y-t.y < 5*h
                       for t in obs.evidence.words)
            or receipt_control_veto(rest, frame) or positive_spend_modal(obs) or _two_buttons(frame, layout)
            or modal_close_evidence(frame).candidate or not back_arrow_point(frame) or len(carousel_slots(obs)) < 3):
        return ()
    band = (x-h, y-h/2, layout.active_left+.7*layout.active_width, bottom+h/2)
    if re.search("消费|票券|特惠|解锁|商店", obs.text) or any(
            w.text.isdecimal() or w.text in {"进入", "领取", "继续", "开始"} for w in local.evidence.region(band, 0)):
        return ()
    for row in parts:
        a, b, width, height = rect = tuple(map(round, row["box"]))
        cy = b + height//2
        if (button_risk(local, (a+width//2, cy), button_rect=rect)
                or any(_button_face(frame, cx, cy) for cx in range(a, a+width, height))):
            return ()
    # Keep the currency noun visible when the purchase line is independently verified.
    tail = trial_poster_tail(rows, frame)
    if tail is not None and any(tail is part for part in parts):
        return (tail,)
    return tuple(r for r in parts if SPEND.search(compact(r.get("text"))))


def wrapped_trial_row(rows, frame):
    """Return the original purchase line for callers inspecting a single OCR row."""
    return only(r for r in wrapped_trial_rows(rows, frame) if "购买" in compact(r.get("text")))
