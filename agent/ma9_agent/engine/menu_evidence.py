"""Use a measured display white for menu controls, retaining the original OCR and risk evidence."""
from __future__ import annotations

from dataclasses import replace
import re

import cv2
import numpy as np

from ..currency_guard import has_blue_token_pixels
from ..popup_vision import is_modal_top_bar_dimmed
from ..screen_evidence import back_arrow_point, compact
from ..screen_risk import SPEND, dialog_conflict, event_menu_warning
from ..viewport import action_layout, bind_capture, capture_overlay
from .evidence import Observation, purchase_visual


def menu_pixels(frame):
    """Require the back chevron, dark ink and independent white regions on the active surface.

    This is a channel gain only. A modal, tinted artwork or system handle cannot provide a
    reference. Never swap channels or modify the source used by the catalog and gateway.
    """
    layout = action_layout(frame)
    if not layout:
        return frame
    view = frame[:, layout.active_left:layout.active_right]
    # Test the two possible back corners before the more expensive distribution checks.
    top = view[:60, :max(140, layout.safe_inset_left+100)]
    if not top.size or not 145 <= int(top[:, :, 2].max()) < 250:
        return frame
    sample = view[::4, ::4]
    b, g, r = peak = tuple(int(x) for x in sample.max(axis=(0, 1)))
    if (not 110 <= b <= g+3 or not g <= r+3 or b < .63*r or g < .78*r or r >= 250
            or int(sample.min(axis=(0, 1)).max()) > 14 or is_modal_top_bar_dimmed(frame, bgr=True)):
        return frame
    ceiling = cv2.inRange(view, (0, 0, 0), peak)
    if cv2.countNonZero(ceiling) != ceiling.size:
        return frame
    bright = cv2.inRange(view, (b-4, g-4, r-4), peak)
    h, w = bright.shape
    if (cv2.countNonZero(bright[:h//5, :w//4]) < 256
            or cv2.countNonZero(bright[:h//4, 3*w//4:]) < 48
            or cv2.countNonZero(bright[h//3:]) < 128
            or cv2.countNonZero(bright) > h*w//4):
        return frame
    curve = np.rint(np.arange(256, dtype=np.float32)[:, None] * (255/np.asarray(peak, np.float32)))
    adjusted = cv2.LUT(frame, curve.clip(0, 255).astype(np.uint8).reshape(256, 1, 3))
    bind_capture(adjusted, layout=layout, overlay=capture_overlay(frame))
    return adjusted if back_arrow_point(adjusted) else frame


def menu_observation(obs: Observation) -> Observation:
    adjusted = menu_pixels(obs.frame)
    if adjusted is obs.frame or purchase_visual(obs.frame) or purchase_visual(adjusted):
        return obs
    return replace(obs, frame=adjusted)


def button_risk(obs, point):
    """Inspect the whole button, including weak numeric fragments and a blue token without a label."""
    frame = obs.frame
    layout = action_layout(frame)
    if not layout or event_menu_warning(frame, obs.rows) or dialog_conflict(obs.rows, frame):
        return True
    x, y = point
    scale = max(layout.canvas_height/720, layout.active_width/1280)
    dx, dy = round(127*scale), round(43*scale)
    if (box := capture_overlay(frame)) and box[0] < x+dx and box[2] > x-dx and box[1] < y+dy and box[3] > y-dy:
        return True
    for word in obs.evidence.words:
        if abs(word.x-x) > dx + word.width/2 or abs(word.y-y) > dy + word.height/2:
            continue
        text = compact(word.text).upper()
        if SPEND.search(text) or re.search(r"\d|广告|领取|解锁|升星|价格|支付|订阅|费用|付费", text):
            return True
    return has_blue_token_pixels(frame, (x-dx, y-dy, 2*dx, 2*dy), min_hits=5)[0]


def hub_ticket_conflict(obs, images=None):
    """A printed nonzero ticket is a veto even when artwork or a second OCR row suggests zero."""
    layout = action_layout(obs.frame)
    if not layout:
        return True
    area = layout.bounds_ltrb_to_canvas((120, 148, 470, 257), "left")
    badge = None
    for word in obs.evidence.region(area, 0):
        value = compact(word.text)
        if re.search("天|小时|分钟|分|秒|战利品", value):
            continue
        if re.fullmatch(r"[今令又A票]?\d{1,3}", value) and not re.fullmatch(r"[今令又A票]?0", value):
            # A clipped pictogram can produce a tiny numeral, or a prefix merged into the zero.
            # Require the complete icon AND digit at that very position, never ignore a standalone fare.
            if images is None or word.score >= .90 or not value.isdigit():
                return True
            from ..daily_event_screen import template_peak
            if badge is None:
                badge = template_peak(obs.frame, images / "daily_loot", "hub_zero", area, unique_above=.94)
            if not badge or badge.score < .94:
                return True
            x, y, w, h = badge.box
            if x < word.x < x+w and y < word.y < y+h:
                if word.x < x+.52*w and word.height < .3*h:
                    continue
                if word.x > x+.55*w and re.fullmatch(r"\d0", value):
                    continue
            return True
    return False
