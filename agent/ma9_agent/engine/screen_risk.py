"""Geometric evidence for noninteractive gallery copy and receipt controls."""
from dataclasses import replace
import re

import cv2
import numpy as np

from ..popup_vision import modal_close_evidence
from ..screen_evidence import back_arrow_point, center, compact, confidence, only
from ..screen_risk import SPEND, TRADE_CAPTION, receipt_control_veto, spend_text, store_grid
from ..viewport import action_layout, layout_of_frame
from .evidence import Control, Observation, PageRead, Risk, assess_risk
from .gallery_semantics import carousel_slots
from .gallery_ticket import _TRIAL_INTRO
from .menu_evidence import _button_face, _two_buttons, button_risk, positive_spend_modal, trial_poster_tail
from .receipt_trade import _rows_matching_words, passive_trade_pairs, single_receipt_continue


def league_glyph_only(obs, button, classify):
    """Verify the same rank-change action without a single stray HUD glyph."""
    from ..popup_model import CommonPopupKind

    layout = action_layout(obs.frame)
    if (not button or not layout or positive_spend_modal(obs) or _two_buttons(obs.frame, layout)
            or modal_close_evidence(obs.frame).candidate or assess_risk(obs.rows, obs.frame).level != Risk.ASK):
        return False
    body = replace(obs, rows=tuple(r for r in obs.rows if compact(r.get("text")) != button.label))
    if len(body.rows) != len(obs.rows)-1 or button_risk(body, button.point, label=button.label):
        return False
    glyph = only(w for w in obs.evidence.words if re.fullmatch("[¥￥$€£]", w.text)
                 and w.score < .5 and w.y < layout.canvas_height*.08)
    if not glyph or sum(bool(re.search("[¥￥$€£]", w.text)) for w in obs.evidence.words) != 1:
        return False
    stray = _rows_matching_words(obs, (glyph,))
    rest = tuple(r for r in obs.rows if r not in stray)
    result = classify(replace(obs, rows=rest))
    return bool(result and result.kind == CommonPopupKind.SETTLEMENT_CONTINUE
                and result.reason == "settlement_league_rank_change_confirm" and result.target == button.point)


def reveal_awards(obs):
    """Only isolated card titles above an unpriced prompt can be explained."""
    layout = action_layout(obs.frame)
    if (not layout or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or any(re.search(r"\d", text) and text != "M9" for text in
                   (compact(r.get("text")).upper() for r in obs.rows))
            or modal_close_evidence(obs.frame).candidate):
        return ()
    return tuple(row for row in obs.rows if compact(row.get("text")) in {"蓝币", "门票"}
                 and (p := center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height))
                 and layout.active_left <= p[0] < layout.active_right
                 and layout.canvas_height*.15 < p[1] < layout.y_to_canvas(600, "bottom"))


def reveal_body(obs):
    layout = action_layout(obs.frame)
    if (not layout or positive_spend_modal(obs) or _two_buttons(obs.frame, layout)
            or store_grid(obs.rows, frame=obs.frame)):
        return None
    awards = obs.once(reveal_awards)
    clean = replace(obs, rows=tuple(r for r in obs.rows if not any(r is a for a in awards))) if awards else obs
    cues = clean.text + "|" + spend_text(clean.rows, frame=obs.frame)
    if (receipt_control_veto(clean.rows, obs.frame) or SPEND.search(cues)
            or re.search(r"消费|交易|补充|使用|再抽|续购|订阅|刷新|付款|USD|CNY|EUR|元|円|售价|购入|买入", cues)):
        return None
    return clean


def pass_unlock_veto(obs, layout):
    """Ignore only the pass upsell and its left reward label for a verified close, never a price."""
    from .channel_login_overlay import spend_veto

    mid = layout.x_to_canvas(640, "center")
    h = layout.canvas_height
    upsell = only(w for w in obs.evidence.words if w.text == "购买赛季通行证"
                  and w.x > mid and .68*h < w.y < .86*h)
    award = only(w for w in obs.evidence.words if w.text == "蓝币" and w.x < mid and .28*h < w.y < .38*h)
    labels = _rows_matching_words(obs, (w for w in (upsell, award) if w))
    rest = tuple(r for r in obs.rows if not any(r is label for label in labels))
    return re.search(r"[¥￥$€£元円]", obs.text) or spend_veto(replace(obs, rows=rest))


def _blue_card(frame, title, value, scale):
    """Measure the card below the ribbon, away from both the footer and the next column."""
    x = value.x if value.text.isdecimal() else title.x - 45*scale
    left, right = round(x-52*scale), round(x+52*scale)
    top, bottom = round(title.y+24*scale), round(430*scale)
    if left < 0 or right > frame.shape[1] or top >= bottom:
        return False
    b, _, r = cv2.split(frame[top:bottom, left:right, :3].astype(np.int16))
    return ((b-r > 35) & (b > 80)).mean() >= .45


def token_awards(obs):
    """Pair each isolated ribbon with one quantity. Weak reads and corner counts need blue artwork."""
    words = obs.evidence.words
    layout = layout_of_frame(obs.frame)
    scale = layout.active_width/1280 if layout.is_ultrawide else layout.canvas_height/720
    horizontal = scale if layout.is_ultrawide else 1.
    pairs = []
    for t in words:
        if t.text != "蓝币" or t.score < .40 or not layout.y_to_canvas(150, "center") <= t.y <= 310*scale:
            continue
        column = [w for w in words if -110*horizontal <= w.x-t.x <= 20*horizontal and w.score >= .75]
        value = only(w for w in column if (
            160*scale <= w.y-t.y <= 270*scale and re.fullmatch(r"[1-9]\d{0,4}|[1-9]\d{0,2}(?:,\d{3})+", w.text)
            or 15*scale <= w.y-t.y <= 65*scale and re.fullmatch(r"[xX×][1-9]\d{0,3}", w.text)))
        if not value or any(w is not t and w is not value and w.text != "M9" and abs(w.y-t.y) <= 16*scale
                            and abs(w.x-t.x) < (w.width+t.width)/2 + 60*scale for w in words):
            continue
        # A vertically cropped wide capture can shift the ribbon up. Require the card paint there.
        strong = t.y >= 150*scale and min(t.score, value.score) >= .85 and 190 <= value.y-t.y <= round(260*scale)
        if strong or ("," not in value.text and _blue_card(obs.frame, t, value, scale)):
            pairs.append((t, value))
    return tuple((t, value) for t, value in pairs if sum(v is value for _, v in pairs) == 1)


def _earned_heading(obs):
    """A short heading needs independent evidence of a blue award card below it."""
    if not obs.complete or obs.ocr_reused or obs.reused_from is not None or not action_layout(obs.frame):
        return False
    h, w = obs.frame.shape[:2]
    if not any(t.score >= .90 and t.y < .20*h and .25*w < t.x < .75*w
               and re.fullmatch(r"(?:恭喜|(?:你)?(?:获得了这些奖励|获得奖励|已获得))[!！]?", t.text)
               for t in obs.evidence.words):
        return False
    awards = obs.once(token_awards)
    return bool(awards) and all(min(t.score, v.score) >= .85 and _blue_card(obs.frame, t, v, h/720)
                                for t, v in awards)


def token_showcase(obs):
    """Verify one unpriced reward footer without reading the car, rarity or blueprint count."""
    if "蓝币" not in obs.text or not obs.once(_earned_heading) or obs.once(positive_spend_modal):
        return None
    h, w = obs.frame.shape[:2]
    exit_word = only(t for t in obs.evidence.words if t.y > .83*h)
    if (not exit_word or exit_word.score < .90 or exit_word.text not in {"继续", "收下", "确定"}
            or not .70*w < exit_word.x < .97*w or not .84*h < exit_word.y < .97*h):
        return None
    button = Control(exit_word.text, exit_word.point)
    if button.label == "继续" and not single_receipt_continue(obs, button):
        return None
    face = _button_face(obs.frame, *button.point)
    if not face or _two_buttons(obs.frame, layout_of_frame(obs.frame)):
        return None
    x, y, width, height = face
    if np.mean(np.min(obs.frame[y:y+height, x:x+width, :3], axis=2) > 200) < .60:
        return None
    awards = obs.once(token_awards)
    titles = _rows_matching_words(obs, (title for title, _ in awards))
    caption = _rows_matching_words(obs, (exit_word,)) if button.label == "确定" else ()
    body = replace(obs, rows=tuple(r for r in obs.rows if r not in caption)) if caption else obs
    if (assess_risk(body.rows, obs.frame, explained=titles).level != Risk.CLEAR
            or token_receipt_veto(body, button, titles)):
        return None
    identity = tuple((round(t.x / 20), t.text, v.text) for t, v in awards)
    return PageRead((button.label, *identity), controls={"继续": button}, explained=(*titles, *caption))


def showcase_identity(image, rows, target):
    read = token_showcase(Observation(1, 0., image, tuple(rows)))
    if read and read.controls["继续"].point == target and read.controls["继续"].label == "继续":
        return read.identity
    return None


def token_receipt_veto(obs, button, explained):
    """Check residual sale cues and the measured contact, independent of card count."""
    trades = ()
    if "交易价格" in obs.text:
        from ..mp_event_rewards import _trade_strip

        trades = passive_trade_pairs(obs, is_passive=True, button=button)
        if not trades:
            # A verified conversion strip remains passive even if payout artwork is missing.
            trades = _rows_matching_words(obs, tuple(w for w in obs.evidence.words
                if TRADE_CAPTION.fullmatch(w.text) and _trade_strip(obs.frame, obs.evidence, w, min_x=48)))
        explained = (*explained, *trades)
    awards = obs.once(token_awards)
    explained = (*explained, *_rows_matching_words(obs, (t for t, _ in awards)))
    rest = [r for r in obs.rows if not any(r is item for item in explained)]
    conversion = bool(trades) and "获得了这些奖励" in obs.text
    if (receipt_control_veto(rest, obs.frame) or re.search("消费|票券|特惠|解锁|商店|补充|刷新|元|円", obs.text)
            or (not conversion and ("恭喜" in obs.text) != ("获得了这些奖励" in obs.text)
                and not obs.once(_earned_heading))
            or obs.once(positive_spend_modal)):
        return True
    # A second amount printed inside the card above its earned quantity is ambiguous.
    # Blueprint quantities belong to their own column, not to a neighbouring token title.
    blueprints = [w for w in obs.evidence.words if conversion and w.text == "图纸" and w.score >= .85]
    for title, quantity in awards:
        for w in obs.evidence.words:
            if w is quantity:
                continue
            distance = abs(w.x-title.x)
            if not (0 < w.y-title.y < 190 and distance < 3*title.width and re.fullmatch(r"[0-9,]+", w.text)):
                continue
            if not any(0 < w.y-b.y < 2*b.height and abs(w.x-b.x) < min(b.width/2, distance) for b in blueprints):
                return True
    face = _button_face(obs.frame, *button.point)
    if not face:
        return True
    x, y, w, h = face
    if button_risk(obs, button.point, button_rect=face):
        return True
    # Gold and lime symbols may be absent from OCR even on a white button.
    blue, green, _ = cv2.split(obs.frame[y:y+h, x:x+w].astype(np.int16))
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
    from .gallery_background import clipped_timer
    layout = action_layout(frame)
    if not layout or not (parts := _trial_lines(rows, layout)):
        return ()
    obs = Observation(0, 0., frame, tuple(rows))
    x, y, _, h = parts[0]["box"]
    right = max(a+w for a, _, w, _ in (r["box"] for r in parts))
    bottom = max(b+height for _, b, _, height in (r["box"] for r in parts))
    passive = (*parts, *obs.once(clipped_timer))
    rest = tuple(r for r in rows if not any(r is part for part in passive))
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
