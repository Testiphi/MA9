"""Verify announcement and reward controls without changing the observation."""
import re

import cv2
import numpy as np

from .currency_guard import has_blue_token_pixels
from .engine.evidence import Control, PageRead
from .engine.menu_evidence import _two_buttons, button_risk, positive_spend_modal
from .engine.receipt_trade import single_receipt_continue
from .popup_vision import _pink_mask, modal_close_evidence
from .screen_evidence import compact, confidence, only
from .screen_risk import receipt_control_veto, risk_words
from .viewport import action_layout, capture_overlay


def _clean_reward_exit(obs, label):
    """Inspect the white face around the caption, plus the surrounding footer for prices."""
    frame = obs.frame
    h, w = frame.shape[:2]
    x, y = label.point
    if not (.79*w < x < .95*w and .84*h < y < .95*h and .05*h < label.width < .14*h):
        return False
    left, top = round(x-.25*h), round(y-.13*h)
    area = (left, top, w-left, h-top)
    if (not single_receipt_continue(obs, Control("继续", label.point))
            or button_risk(obs, label.point, button_rect=area)
            or has_blue_token_pixels(frame, area, step_x=1, step_y=1)[0]):
        return False
    # A coloured currency icon or a printed amount can survive an OCR miss.
    b, g, _ = cv2.split(frame[top:, left:].astype(np.int16))
    if cv2.erode(((g > 130) & (g-b > 45)).astype(np.uint8), np.ones((3, 3), np.uint8)).any():
        return False
    dx, dy = round(.135*h), round(.045*h)
    face = frame[y-dy:y+dy, x-dx:x+dx]
    if face.shape[:2] != (2*dy, 2*dx):
        return False
    ink = face.min(axis=2) < 200
    gap = round(label.width / 2)
    sides = np.hstack((ink[:, :dx-gap], ink[:, dx+gap:]))
    return bool(ink[:, dx-gap:dx+gap].any() and not cv2.erode(sides.astype(np.uint8), None).any())


def unverified_token_receipt(obs):
    """Veto an unsafe single-card receipt before ordinary navigation scopes risk to the tap."""
    if not obs.has("蓝币", "继续") or not ("恭喜" in obs.text or "获得了这些奖励" in obs.text):
        return False
    layout = action_layout(obs.frame)
    if not layout:
        return False
    h, mid = layout.canvas_height, (layout.active_left + layout.active_right) / 2
    words = obs.evidence.words
    tags = [w for w in words if "蓝币" in w.text and .06*h < w.x-mid < .2*h and .23*h < w.y < .38*h]
    # A separate blueprint conversion card belongs to the mixed receipt reader.
    if not tags or (obs.has("图纸", "交易价格") and any(
            w.text == "图纸" and w.x < mid-.2*h and w.score >= .85 for w in words)):
        return False
    greeting = only(w for w in words if w.text in {"恭喜!", "恭喜"} and w.score >= .8)
    heading = only(w for w in words if w.text == "你获得了这些奖励" and w.score >= .9)
    count = only(w for w in words if re.fullmatch(r"[1-9]\d{0,2}", w.text) and abs(w.x-mid) < .06*h
                 and .58*h < w.y < .77*h and w.score >= .85)
    label = only(w for w in words if w.text == "继续")
    if (not obs.complete or len(words) != len(obs.rows) or len(tags) != 1
            or tags[0].text != "蓝币" or tags[0].score < .85
            or not (greeting and heading and count and label and label.score >= .89)
            or not (greeting.y < heading.y < .21*h and max(abs(w.x-mid) for w in (greeting, heading)) < .1*h)):
        return True
    rest = [row for row, w in zip(obs.rows, words) if w is not tags[0]]
    if receipt_control_veto(rest, obs.frame) or obs.once(positive_spend_modal) or _two_buttons(obs.frame, layout):
        return True
    for w in words:
        if w in (greeting, heading, count, label, tags[0]):
            continue
        # Floating capture controls at either edge are well above the button.
        edge = min(w.x-layout.active_left, layout.active_right-w.x)
        if not (edge < .13*h and .2*h < w.y < .71*h
                and (w.text == "M9" or w.score < .4 and len(w.text) == 1)):
            return True
    return not _clean_reward_exit(obs, label)


def activity_notice(obs):
    """Explain only the two lines surrounding a dated schedule entry."""
    frame = obs.frame
    layout = action_layout(frame)
    if (not layout or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or capture_overlay(frame) or "活动公告" not in obs.text
            or risk_words(obs.rows) != ("充值", "充值")):
        return None
    words = obs.evidence.words
    if len(words) != len(obs.rows):
        return None
    cross = modal_close_evidence(frame).point
    if not cross or button_risk(obs, cross, label="X") or positive_spend_modal(obs) or _two_buttons(frame, layout):
        return None
    x, y = cross
    width, height = layout.active_width, layout.canvas_height
    if not (.81 < (x-layout.active_left)/width < .96 and .09 < y/height < .26):
        return None
    tag, event, plan, title, mark = (only(w for w in words if w.text == text and w.score >= score)
                                     for text, score in (("通知", .9), ("活动", .9), ("计划", .9),
                                                         ("狂飙寻宝活动公告", .9), ("X", .75)))
    if not (tag and event and plan and title and mark and abs(mark.x-x)+abs(mark.y-y) < 9
            and tag.x < event.x < title.x < x and abs(plan.x-event.x) < title.height
            and tag.y < y < title.y < event.y < plan.y and min(plan.height, event.height) > 2*title.height):
        return None
    for cx, cy in (tag.point, cross):
        patch = frame[cy-9:cy+9, cx-17:cx+17, ::-1]
        if not patch.size or cv2.countNonZero(_pink_mask(patch)) < .35*patch.shape[0]*patch.shape[1]:
            return None
    if any(w != mark and abs(w.x-x) < 32+w.width/2 and abs(w.y-y) < 32+w.height/2 for w in words):
        return None
    heading, body = "限时充值活动", "充值达到指定档次,即可领取海量限定福利,实际奖励以具体活动为准。"
    copy = tuple(r for r in obs.rows if compact(r.get("text")) in (heading, body))
    rest = [r for r in obs.rows if r not in copy]
    if (len(copy) != 2 or any(confidence(r) < .9 for r in copy) or receipt_control_veto(rest, frame)
            or re.search(r"立即|前往|开通|费用|解锁|补充|消费|票券|买入|USD|CNY|EUR|RMB|[₩₽]", obs.text)
            or any(w.text in {"领取", "继续", "同意", "开赛", "开始", "PAY"} for w in words)):
        return None
    a, b = (only(w for w in words if w.text == text) for text in (heading, body))
    left = round(title.x-title.width/2)
    if not (a and b and plan.y < a.y < b.y and 1.4*a.height < b.y-a.y < 2.6*a.height
            and a.width > 4*a.height and b.width > 16*b.height):
        return None
    date = only(w for w in words if a.y < w.y < b.y and w.score >= .9 and
                re.fullmatch(r"活动时间:\d{4}年\d+月\d+日\d+:\d+-\d{4}年\d+月\d+日\d+:\d+", w.text))
    if not date or any(abs(w.x-w.width/2-left) > a.height/2 or not .7*a.height <= w.height <= 1.3*a.height
                       or w.x+w.width/2 > x for w in (a, date, b)):
        return None
    # A price or button face can survive even when OCR loses its currency symbol.
    top = round(title.y+title.height)
    if (not 0 < left < x or not 0 < top < height
            or any(w.y > y and re.fullmatch(r"[+\d.,]+", w.text) for w in words)):
        return None
    if has_blue_token_pixels(frame, (left, top, x-left, height-top), step_x=2, step_y=2)[0]:
        return None
    bright = frame[top:, left:x, 1] > 145
    if cv2.erode(bright.astype(np.uint8), np.ones((9, 24), np.uint8)).any():
        return None
    return PageRead(("activity_notice", title.text, cross), {"kind": "activity_notice"},
                    {"关闭": Control("X", cross, (44, 44))}, copy)
