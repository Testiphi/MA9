"""Passive menu readings. No controls are issued here."""
from dataclasses import replace
import re

import cv2
import numpy as np

from ..currency_guard import has_blue_token_pixels
from ..screen_evidence import back_arrow_point, center, compact, confidence
from ..popup_vision import modal_close_evidence
from ..screen_risk import BUY_WORD, CONFIRM_WORD, PRICE_OR_CONFIRMATION, SPEND, spend_text
from ..viewport import action_layout, capture_overlay
from .evidence import Risk, assess_risk
from .page_rois import MODAL_GUARD_ROIS, PAGE_ROI_TABLE


def extract_garage_total_cars_from_texts(texts, frame=None) -> int | None:
    """Only accept an explicit label or a confident integer in the left counter slot."""
    layout = action_layout(frame) if frame is not None else None
    if frame is not None:
        h, w = frame.shape[:2]
        left = layout.active_left if layout else 0
        width = layout.active_right - left if layout else w
    counts = set()
    for word in ([texts] if isinstance(texts, str) else texts):
        if isinstance(word, dict):
            text = compact(word.get("text"))
            point = center(word.get("box"))
            score = confidence(word, 1. if not point else 0.)
        elif isinstance(word, str):
            text, point, score = compact(word), None, 1.
        else:
            text, point, score = word.text, word.point, word.score
        if score < .90:
            continue
        located = frame is not None and point is not None
        if located and not (.04 * width <= point[0]-left <= .23 * width and .022*h <= point[1] <= .075*h):
            continue
        label = re.fullmatch(r"(?:车库(?:总车数|车辆)?|车辆总数|拥有车辆|总车数)[:：]?([1-9]\d{0,2})辆?", text)
        if label:
            counts.add(int(label[1]))
        elif located and score >= .97 and re.fullmatch(r"[1-9]\d{0,2}", text):
            counts.add(int(text))
    return next(iter(counts)) if len(counts) == 1 and 3 <= min(counts) <= 350 else None


def home_garage_total(seen):
    if (seen.page == "home" or seen.page == "menu" and str(seen.facts.get("nav_node")).startswith("home.")):
        if not seen.read.provisional and seen.risk.level == seen.raw.level == Risk.CLEAR:
            return extract_garage_total_cars_from_texts(seen.obs.evidence.words, seen.obs.frame)
    return None


def complete_hub_crops(frame, rects):
    """Keep the modal crop from reading the top strokes of a card title as a second price."""
    layout = action_layout(frame)
    if not layout:
        return rects
    body = next(a for a in MODAL_GUARD_ROIS if a.name == "modal_body").project(layout, frame.shape)
    cards = next(a for a in PAGE_ROI_TABLE["hub"].rois if a.name == "hub_cards").project(layout, frame.shape)
    if not body or not cards or body not in rects or cards not in rects:
        return rects
    # Extend into the already covered card band. Preserve every guard pixel and OCR veto.
    if cards[0] <= body[0] < body[2] <= cards[2] and cards[1] < body[3] < cards[3]:
        return tuple((*body[:3], cards[3]) if r == body else r for r in rects)
    return rects


# A word can have two meanings only on a proved, unobscured surface. A
# payment amount, verb with a price, or unknown box is never a wallet label.
_BALANCE = re.compile(r"(?:蓝币|代币|金币)(?:[:：]?\d[\d,]*)?[+＋]?|[+＋]?充值[+＋]?")
_PROMOTION = re.compile(r"(?:多人|赛季|段位)?通行证礼包|段位礼包")
GARAGE_PAGES = frozenset({"garage", "loot_garage", "daily_event_garage"})
_COST = re.compile(r"RMB|[¥￥$€£]|\d[元円]|立即购买|确认(?:支付|购买|充值)|支付|付款|消耗|花费")
_CTA = re.compile(r"充值|购买|蓝币|代币|点券|TOKENS?|PURCHASE|\bBUY\b")
_BUTTON = re.compile(r"(?:[+＋]?充值[+＋]?|PURCHASE|BUY|元|代币|点券|TOKENS?|\d+(?:蓝币|代币|点券|TOKENS?)|(?:蓝币|代币|点券|TOKENS?)[:：]?\d+)")
_CONFIRM = re.compile(rf"{CONFIRM_WORD}|取消|是否|CANCEL")
_NEGATIVE = re.compile(r"(?:排名)?(?:未确定|不确定|待确定|未确认)")
_PAY = r"(?:购买|充值|花费|消耗|支付|付款)"
_ACTION = re.compile(rf"{_PAY}|使用|兑换|解锁|PURCHASE|{BUY_WORD.pattern}")
_CURRENCY = re.compile(r"金额|蓝币|代币|点券|[元円]|RMB|[¥￥$€£]|(?<![A-Z])TOKENS?(?![A-Z])")
_DEBIT = re.compile(rf"{_PAY}[:：+＋\s]*\d+(?![\dA-Za-z.\-])|(?<![\dA-Za-z.\-])\d+\s*{_PAY}")
_SHORT_CTA = re.compile(r"(?:使用|兑换|解锁)[:：+＋\s]*\d+|\d+\s*(?:使用|兑换|解锁)")


def tablet_layout(layout):
    return layout is not None and 1.57 <= layout.active_width/layout.canvas_height <= 1.63


def wallet_row(row, layout):
    if (not _BALANCE.fullmatch(compact(row.get("text"))) or confidence(row) < .90
            or not center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)):
        return False
    left, right = layout.safe_content_bounds()
    x, y, w, h = row["box"]
    return (left + .48*(right-left) <= x and x+w <= right and w <= 210
            and 0 < h <= 36 and y+h <= layout.y_to_canvas(70, "stretch"))


def _isolated_icon(mask, *, fill=.65):
    """Fill enclosed lettering before breaking thin strokes. Measure the ring on the original mask."""
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
    outlines = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    cv2.drawContours(closed, outlines, -1, 255, cv2.FILLED)
    core = cv2.morphologyEx(closed, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)),
                            borderType=cv2.BORDER_CONSTANT, borderValue=0)
    for x, y, w, h, area in cv2.connectedComponentsWithStats(core)[2][1:].tolist():
        if not (9 <= min(w, h) and max(w, h) <= 48 and .65*h <= w <= 1.55*h and area >= fill*w*h
                and 0 < x < x+w < mask.shape[1] and 0 < y < y+h < mask.shape[0]):
            continue
        pad = max(5, min(w, h)//2)
        outer = mask[max(0, y-pad):y+h+pad, max(0, x-pad):x+w+pad]
        ink = cv2.countNonZero(mask[y:y+h, x:x+w])
        if ink >= .45*w*h and cv2.countNonZero(outer)-ink < .25*(outer.size-w*h):
            return True
    return False


def token_icon(frame, bounds):
    """Inspect only the contact. A saturated icon can touch less saturated blue paint."""
    l, t, r, b = bounds
    if not has_blue_token_pixels(frame, (l, t, r-l, b-t), step_x=3, step_y=3, min_hits=4)[0]:
        return False
    patch = frame[max(0, t):b, max(0, l):r]
    blue, _, red = cv2.split(patch)
    chroma = cv2.subtract(blue, red)
    mask = cv2.inRange(patch, (165, 0, 0), (255, 255, 75))
    mask[chroma < 95] = 0
    if _isolated_icon(mask) or _isolated_icon(cv2.inRange(chroma, 210, 255)):
        return True
    # A flat price badge can merge with adjacent paint in both masks. Separate
    # dominant shades and require a nearly filled face for this fallback.
    palette = cv2.calcHist([patch], [0, 1, 2], mask, [32]*3, [0, 256]*3)
    for shade in np.argwhere(palette >= 12*12):
        low = (shade*8).tolist()
        if _isolated_icon(cv2.inRange(patch, tuple(low), tuple(v+7 for v in low)), fill=.85):
            return True
    return False


def _award_titles(obs):
    """Require receipt evidence for token titles and the red trade emblem misread as a pound sign."""
    from .overlay_pages import REVEAL_PROMPTS
    from .receipt_trade import single_receipt_continue, passive_trade_pairs
    from .screen_risk import reveal_awards

    if obs.button(REVEAL_PROMPTS, (420, 600, 860, 712), anchor="center", v_anchor="bottom", threshold=.84):
        return obs.once(reveal_awards)
    if (obs.complete and not obs.ocr_reused and obs.reused_from is None
            and obs.word({"恭喜", "恭喜!"}, (510, 22, 770, 68), anchor="center")
            and obs.word("你获得了这些奖励", (469, 64, 811, 140), anchor="center", threshold=.90)):
        button = obs.button("继续", (1020, 610, 1270, 714), anchor="right", v_anchor="bottom", threshold=.90)
        if button and single_receipt_continue(obs, button):
            from .common_pages import _token_titles
            trades = passive_trade_pairs(obs, is_passive=True, button=button, require_card=True, hollow=True)
            return (*_token_titles(obs), *trades)
    return ()


def _poster_copy(obs, layout, rows):
    """A measured carousel scopes static rule text, never a checkout or a button face."""
    from .gallery_semantics import loot_heading
    from .menu_evidence import _button_face, _gallery_poster, _two_buttons

    if not obs.once(_gallery_poster) or _two_buttons(obs.frame, layout) or modal_close_evidence(obs.frame).candidate:
        return ()
    end = layout.y_to_canvas(455, "bottom")
    copy = []
    lines = spend_text(rows, frame=obs.frame).split("|")
    headings = [w for w in obs.evidence.words if w.text == "奖励:" and w.score >= .90]
    for row in rows:
        p = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if not p or not 140 <= p[1] < end:
            continue
        text = compact(row.get("text")).upper()
        # Require the reward heading on this very line (OCR can split at the colon).
        caption = text.startswith("奖励:") or any(
            0 <= row["box"][0] - head.x - head.width/2 <= 48
            and abs(p[1]-head.y) <= .4*min(head.height, row["box"][3]) for head in headings)
        price = text in lines and re.fullmatch(r"售价[¥￥$€]\d+(?:\.\d+)?", text) and obs.once(loot_heading)
        reward = (caption and (text in lines or "奖励:" + text in lines)
                  and "蓝币" in text and not re.search(r"[¥￥$€£元円]|RMB", text)
                  and not _ACTION.search(text) and not _DEBIT.search(text) and not _SHORT_CTA.fullmatch(text))
        if (price or reward) and not _CONFIRM.search(text) and not _button_face(obs.frame, *map(round, p)):
            copy.append(row)
    return tuple(copy)


def tablet_checkout(obs, layout, raw, bounds):
    """Full rows and split OCR lines both vote, including a lone central CTA."""
    if not tablet_layout(layout):
        return False
    rows = [row for row in obs.rows if not wallet_row(row, layout)]
    if _CTA.search(raw) or _COST.search(raw):
        passive = obs.once(_award_titles) if "蓝币" in raw or "£" in raw else ()
        passive += _poster_copy(obs, layout, rows)
        rows = [row for row in rows if not any(row is p for p in passive)]
    lines = raw if len(rows) == len(obs.rows) else spend_text(rows, frame=obs.frame)
    blocks = lines.upper().split("|") + [compact(r.get("text")).upper() for r in rows]
    # Keep word boundaries in English originals as well as OCR's compact runs.
    blocks.extend(str(r.get("text") or "").upper() for r in rows)
    cues = "|".join(blocks)
    if (_COST.search(cues) or _DEBIT.search(cues) or _CONFIRM.search(cues) and _CTA.search(cues)
            or any(_SHORT_CTA.fullmatch(line) or _ACTION.search(line) and _CURRENCY.search(line) for line in blocks)):
        return True
    left, top, right, bottom = bounds
    body = []
    from .menu_evidence import _button_face
    for row in rows:
        p = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if not p or left <= p[0] < right and top <= p[1] < bottom:
            if compact(row.get("text")) in {"购买", "蓝币"} and (not p or _button_face(obs.frame, *map(round, p))):
                return True
            body.append(row)
    # A paragraph mentioning buying is common poster copy. A button or a
    # token amount stands on its own. Evaluate both split and original boxes.
    labels = spend_text(body, frame=obs.frame).split("|")
    labels.extend(compact(r.get("text")).upper() for r in body)
    return any(_BUTTON.fullmatch(text) for text in labels)


def tablet_background(seen, catalog, modal, two_buttons):
    """Only the navigation vote changes. Start permits always retain raw risk."""
    if seen.raw.level <= Risk.OFFER:
        return _scope_background(seen, catalog, modal, two_buttons)
    # The generic popup reader sees 确定 inside a negative rank status. Require
    # an independent lobby classification with every wallet and price row intact.
    if seen.page != "lobby" and not (seen.page == "purchase" and not seen.read.controls
                                     and seen.facts.get("reason") == "unresolved_spend_overlay"):
        return seen
    obs = seen.obs
    negatives = tuple(r for r in obs.rows if _NEGATIVE.fullmatch(compact(r.get("text"))))
    layout = action_layout(obs.frame)
    if not negatives or not tablet_layout(layout) or modal(seen):
        return seen
    retry = catalog.read(replace(obs, rows=tuple(r for r in obs.rows if r not in negatives)))
    if retry.page != "lobby" or retry.raw.level > Risk.OFFER:
        return seen
    scoped = _scope_background(retry, catalog, modal, two_buttons)
    if scoped.risk.level != Risk.CLEAR:
        return seen
    return replace(scoped, obs=obs, raw=seen.raw,
                   read=replace(scoped.read, explained=(*scoped.read.explained, *negatives)))


def _scope_background(seen, catalog, modal, two_buttons):
    if (seen.page not in GARAGE_PAGES | {"lobby", "hub", "menu", "series"} or not seen.spec
            or seen.spec.modal or seen.spec.hazard or seen.read.provisional or seen.facts.get("price")
            or not Risk.CLEAR < seen.risk.level <= Risk.OFFER):
        return seen
    obs = seen.obs
    layout = action_layout(obs.frame)
    if (not tablet_layout(layout)
            or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or capture_overlay(obs.frame) or PRICE_OR_CONFIRMATION.search(obs.text)
            or not back_arrow_point(obs.frame) or modal_close_evidence(obs.frame).candidate
            or modal(seen) or two_buttons(obs.frame, layout)):
        return seen
    from ..vehicle_screen import car_row_tops

    left, right = layout.safe_content_bounds()
    explained = []
    for row in obs.rows:
        text = compact(row.get("text")).upper()
        if not SPEND.search(text):
            continue
        if (confidence(row) < .90 or not center(row.get("box"), max_width=layout.canvas_width,
                                                max_height=layout.canvas_height)):
            return seen
        x, y, w, h = row["box"]
        if not (left <= x and x+w <= right and 0 < h <= 36):
            return seen
        if wallet_row(row, layout):
            explained.append(row)
        elif (seen.page in {"lobby", "hub", "series"} and _PROMOTION.fullmatch(text)
              and w <= 220 and y >= 78 and y+h <= layout.y_to_canvas(150, "stretch")):
            explained.append(row)
        elif (seen.page in GARAGE_PAGES and text == "未解锁礼包" and w <= 190
              and any(top <= y and y+h <= top+60 for top in car_row_tops(layout))):
            # The raw badge still vetoes the entire enclosing vehicle card.
            explained.append(row)
        else:
            return seen
    if not explained:
        return seen
    risk = assess_risk(obs.rows, obs.frame, explained=explained, visual=catalog.visual)
    if risk.level != Risk.CLEAR:
        return seen
    return replace(seen, risk=risk, read=replace(seen.read, explained=(*seen.read.explained, *explained)))
