"""Reobserve multiplayer milestone choice and confirmation on both hosts."""
from __future__ import annotations

from dataclasses import dataclass
import re

import cv2
import numpy as np

from .currency_guard import is_forbidden_purchase_visual
from .mp_control import click, stopping
from .popup_model import CommonPopupKind, PopupActionKind
from .screen_evidence import Evidence, compact, only
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, risk_words, spend_text, store_grid
from .viewport import action_layout, full_frame_roi, layout_of_frame, snapshot_canvas, template_scales
from .vision import stable_control


CHOICE = "settlement_dynamic_reward_pick_one"
_TITLE = "从这组奖励中选一个"
_DENY = re.compile("取消|另购|商店|立即|升级|升星|付费|抽取|再抽|领取|刷新|解锁|折扣|售价|兑换|确定|是否|购买")


def _green(patch):
    if not patch.size:
        return 0.
    b, g, r = cv2.split(patch[:, :, :3])
    return float(((b < 120) & (g > 180) & (r > 110)).mean())


def _trade_art(frame, center, cy, scales):
    """Small red caption above a hollow T. Different from the large prize-page T."""
    # Use separate connected components. A coloured price pill alone cannot pass.
    crop = frame[cy-14:cy+28, center-38:center+38, :3]
    if crop.shape != (42, 76, 3):
        return False
    # The unselected neighbours dim as soon as one card is enlarged.
    dimmed = cy <= layout_of_frame(frame).y_to_canvas(498, "center")
    mask = cv2.inRange(crop, (0,0,120 if dimmed else 171), (149,99,255))
    groups = sorted((g for g in cv2.connectedComponentsWithStats(mask)[2][1:].tolist()
                     if g[4] > 18), key=lambda g: g[1])
    if len(groups) != 2:
        return False
    a, b, w, h, n = groups[0]
    i, j, iw, ih, count = groups[1]
    if not any(abs(w-45*s) <= 3 and abs(h-12*s) <= 2.5
               and abs(iw-9*s) <= 1.7 and abs(ih-9*s) <= 1.7 for s in scales):
        return False
    if (abs(a+w/2-38) > 5 or abs(b+h/2-14) > 3 or not .75 < n/(w*h) < .99
            or abs(i+iw/2-31) > 4 or not 0 <= j-b-h <= 4 or not .54 <= count/(iw*ih) < .96):
        return False
    icon = cv2.resize(mask[j:j+ih,i:i+iw], (9,9), interpolation=cv2.INTER_NEAREST)
    return bool(icon[:2].mean() > 118 and icon[-2:].mean() > 130
                and np.any((icon[2:4,1:8] == 0).sum(axis=1) >= 4)
                and (icon[3:7,3:6] == 0).any())


def _static_labels(frame, words, line=None):
    layout = action_layout(frame)
    if not layout:
        return None
    rows = Evidence.for_frame(words, frame)
    text = rows.all_text
    if (sum(bool(compact(w.get("text"))) for w in words) != len(rows.words)
            or text.count("确认") != 1 or text.count("动态奖励") != 1
            or CRITICAL.search(text) or _DENY.search(text)
            or is_forbidden_purchase_visual(frame) or store_grid(words, frame=frame)):
        return None
    area = layout.bounds_ltrb_to_canvas
    title = rows.unique(area((40,65,253,155), "left", v_anchor="top"), {"动态奖励"}, .93)
    button = rows.unique(area((515,551,765,665), "center", v_anchor="bottom"), {"确认"}, .95)
    if not title or not button:
        return None
    question = area((453,171,826,275), "center", v_anchor="center")
    if not rows.unique(question, {_TITLE}, .93):
        # A rotating glow can split the instruction. Retry the whole line only.
        if not line or not any("从这组奖励" in w.text for w in rows.region(question, .85)):
            return None
        roi = layout.roi_xywh_to_canvas((520,211,239,39), "center", v_anchor="center")
        retry = line(frame, roi)
        if len(retry) != 1 or retry[0].get("text") != _TITLE or retry[0].get("confidence", 0) < .95:
            return None
    return rows, button


def wait_trade_glint(frame, words, popup):
    """Discard this whole frame with no action. Never reinterpret a currency as free."""
    if (not popup or popup.reason != "reward_spend_overlay" or tuple(risk_words(words)) != ("£",)
            or not _static_labels(frame, words)):
        return False
    layout = action_layout(frame)
    evidence = Evidence.for_frame(words, frame)
    weak = only(w for w in evidence.words if re.fullmatch("£[1-9][0-9]{0,2}", w.text))
    if (not weak or not .0 < weak.score < .85 or evidence.all_text.count("£") != 1
            or SPEND.search(evidence.all_text.replace("£",""))):
        return False
    scales = template_scales(layout.canvas_height)
    x,y = weak.point
    return any(abs(y-layout.y_to_canvas(513, "center")) <= 10
               and _trade_art(frame,x,y-dy,scales) for dy in (12,13,14))


@dataclass(frozen=True)
class Choice:
    point: tuple[int, int]
    button: tuple[int, int]
    label: str
    quantity: int
    trade: tuple[bool, ...]
    lit: bool


def _selected(frame, point, button, scale):
    """An enabled button needs a unique ticked frame around the exact chosen card."""
    x,y = point
    u,v = button
    patch = frame[v-21:v+21,u-96:u+96]
    if _green(patch) < .70:
        return False if patch.size and patch.mean() < 70 else None
    b,g,r = cv2.split(frame[:,:,:3])
    mask = ((b < 120) & (g > 170) & (r > 110)).astype(np.uint8)
    edges = [rect for rect in cv2.connectedComponentsWithStats(mask)[2][1:].tolist()
             if abs(rect[2]-198*scale) <= 12 and abs(rect[3]-253*scale) <= 14]
    if len(edges) != 1:
        return None
    left, top, w, h, count = edges[0]
    if (abs(left+w/2-x) > 10 or abs(top+h/2-y) > 18 or count < 900*scale
            or mask[top+h-26:top+h-3,left+w-32:left+w-3].mean() < .55):
        return None
    return True


def _choice(frame, words, det, line):
    if (not det or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE or det.reason != CHOICE
            or det.action != PopupActionKind.CHECK_AND_CONFIRM or not det.checkbox_target or not det.target):
        return None
    raw = spend_text(words, frame=frame)
    if risk_words(words) or SPEND.search(raw):
        return None
    labels = _static_labels(frame, words, line)
    if not labels:
        return None
    rows, button = labels
    if det.target != button.point or SPEND.search(rows.all_text):
        return None
    cards = det.metadata.get("dynamic_reward_candidates") or []
    index = only(i for i,c in enumerate(cards) if c["center"] == det.checkbox_target)
    if len(cards) != 5 or index is None:
        return None
    layout = action_layout(frame)
    scales = template_scales(layout.canvas_height)
    cy = layout.y_to_canvas(360, "center")
    x,y = det.checkbox_target
    # Differentiate the selected car from its neighbours even if the button lights early.
    # Use the projected card anchor. The last-moment checks never stretch pixels.
    scale = min(scales, key=lambda s: abs(y-cy-50*s))
    lit = _selected(frame, (x,y), button.point, scale)
    if lit is None:
        return None
    # Keep every price and confirmation veto except the proven earned control
    # and independently verified red trade strips on the other cards.
    allowed = {button}
    for card in cards:
        cx, _ = card["center"]
        if not card["has_red_trade_badge"]:
            continue
        tag = only(w for w in rows.words if abs(w.x-cx) <= 12 and abs(w.y-cy-140*scale) < 12
                   and re.fullmatch("交[一-龥]?价格:", w.text))
        value = only(w for w in rows.words if tag and abs(w.x-cx) <= 13 and 9 <= w.y-tag.y <= 17
                     and re.fullmatch(r"[T□]?[1-9][0-9]{0,3}", w.text))
        if tag and value and _trade_art(frame, cx, round(tag.y), scales):
            allowed.add(tag)
    other = [r for r in words if not any(w in allowed for w in Evidence.for_frame([r],frame).words)]
    if (len(other)+len(allowed) != len(rows.words) or PRICE_OR_CONFIRMATION.search(spend_text(other,frame=frame))
            or PRICE_OR_CONFIRMATION.search(Evidence.for_frame(other,frame).all_text)):
        return None
    quantity = only(w for w in rows.words if abs(w.x-x-49*scale) <= 18 and abs(w.y-cy+28*scale) <= 17
                    and w.score >= .8 and re.fullmatch("[Xx×][1-9][0-9]?", w.text))
    model = only(w for w in rows.words if abs(w.x-x) <= 60*scale and abs(w.y-cy-124*scale) < 9
                 and w.score >= .84 and re.search("[A-Z0-9]{2}",w.text))
    if not model or not quantity:
        return None
    return Choice((x,y),button.point,model.text,int(quantity.text[1:]),
                  tuple(card["has_red_trade_badge"] for card in cards),lit)

def _same(first, other):
    return bool(other and first.point == other.point and first.label == other.label
                and first.quantity == other.quantity and first.trade == other.trade
                and all(abs(a-b) <= 3 for a,b in zip(first.button,other.button)))


def _stationary(frames, choice):
    layout = action_layout(frames[0])
    x,y = choice.point
    u,v = choice.button
    if not layout or min(x,u) < 78 or min(y,v) < 114:
        return False
    areas = [(y-101,x-70,140,174), (y+41,x-70,140,40), (v-26,u-110,220,52)]
    if choice.lit:
        areas.append((y+88,x+42,56,34))
    for rect, horizontal, vertical in (((54,76,151,60),"left","top"),
                                        ((502,206,282,57),"center","center")):
        a,b,w,h = layout.roi_xywh_to_canvas(rect,horizontal,v_anchor=vertical)
        areas.append((b,a,w,h))
    return all(stable_control(frames, rect) for rect in areas)


def confirm_dynamic(context, det, *, capture_fn, ocr_fn, sleep, dynamic_reward_picker=None):
    """At most one card selection, then a separate, visibly ticked confirmation."""
    from .common_popups import classify_common_popup
    from .selection_runtime import read_ocr_region

    def line(frame, roi):
        return read_ocr_region(context, frame, roi, only_rec=True)

    picked = None
    if not det.checkbox_target:
        return "missing_reward_choice"
    for lit in (False, True):
        prior = saved = None
        for _ in range(10):
            if stopping(context):
                return "tasker_stopping"
            sleep(.26)
            image = capture_fn(context)
            if stopping(context) or not action_layout(image):
                return "reward_screen_changed_or_guarded"
            words = ocr_fn(context, image, full_frame_roi(image))
            fresh = classify_common_popup(words, frame=image, allow_settlement=True,
                                          dynamic_reward_picker=dynamic_reward_picker)
            if wait_trade_glint(image, words, fresh):
                prior = saved = None
                continue
            if not fresh or fresh.reason != CHOICE or fresh.checkbox_target != det.checkbox_target:
                return "reward_screen_changed_or_guarded"
            choice = _choice(image, words, fresh, line)
            if not choice or choice.lit != lit:
                prior = saved = None
                continue
            if picked and not _same(picked, choice):
                return "reward_choice_changed"
            if not prior or not _same(prior, choice):
                prior, saved = choice, snapshot_canvas(image)
                continue
            second = snapshot_canvas(image)
            if saved is None or second is None or stopping(context):
                return "reward_screen_changed_or_guarded"
            last = capture_fn(context)
            if not _stationary([saved, second, last], choice):
                prior = saved = None
                continue
            if stopping(context):
                return "tasker_stopping"
            if not click(context, *(choice.button if lit else choice.point)):
                return "confirm_click_failed" if lit else "selection_click_failed"
            picked = choice
            sleep(.47)
            break
        else:
            return "reward_confirm_unlit" if lit else "reward_choice_unverified"
    return None
