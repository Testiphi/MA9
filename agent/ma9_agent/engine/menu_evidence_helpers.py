"""Passive menu readings. No controls are issued here."""
from dataclasses import replace
import re

from ..screen_evidence import back_arrow_point, center, compact, confidence
from ..popup_vision import modal_close_evidence
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND, spend_text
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
_COST = re.compile(r"RMB|[¥￥$€£]|\d[元円]|立即购买|确认(?:支付|购买|充值)|支付|付款|消耗|花费")
_CTA = re.compile(r"充值|购买|蓝币|代币|点券|TOKENS?|PURCHASE|\bBUY\b")
_BUTTON = re.compile(r"(?:[+＋]?充值[+＋]?|购买|PURCHASE|BUY|元|(?:\d+)?(?:蓝币|代币|点券|TOKENS?)(?:[:：]?\d+)?)")
_CONFIRM = re.compile(r"确认|确定|取消|是否|CONFIRM|CANCEL")


def tablet_layout(layout):
    return layout is not None and 1.57 <= layout.active_width/layout.canvas_height <= 1.63


def tablet_checkout(obs, layout, raw, bounds):
    """Full rows and split OCR lines both vote, including a lone central CTA."""
    if not tablet_layout(layout):
        return False
    cues = raw.upper() + "|" + "|".join(compact(r.get("text")).upper() for r in obs.rows)
    if _COST.search(cues) or (_CONFIRM.search(cues) and _CTA.search(cues)):
        return True
    left, top, right, bottom = bounds
    body = []
    for row in obs.rows:
        p = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if not p or left <= p[0] < right and top <= p[1] < bottom:
            body.append(row)
    # A paragraph mentioning buying is common poster copy. A button or a
    # token amount stands on its own. Evaluate both split and original boxes.
    labels = spend_text(body, frame=obs.frame).split("|")
    labels.extend(compact(r.get("text")).upper() for r in body)
    return any(_BUTTON.fullmatch(text) for text in labels)


def tablet_background(seen, catalog, modal, two_buttons):
    """Only the navigation vote changes. Start permits always retain raw risk."""
    if (seen.page not in {"lobby", "garage", "hub", "menu", "series"} or not seen.spec
            or seen.spec.modal or seen.spec.hazard or seen.read.provisional or seen.facts.get("price")
            or not Risk.CLEAR < seen.risk.level <= Risk.OFFER or seen.raw.level > Risk.OFFER):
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
        if (_BALANCE.fullmatch(text) and x >= left + .48*(right-left)
                and w <= 210 and y+h <= layout.y_to_canvas(70, "stretch")):
            explained.append(row)
        elif (seen.page in {"lobby", "hub", "series"} and _PROMOTION.fullmatch(text)
              and w <= 220 and y >= 78 and y+h <= layout.y_to_canvas(150, "stretch")):
            explained.append(row)
        elif (seen.page == "garage" and text == "未解锁礼包" and w <= 190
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
