"""Independent same-capture proof for activity tickets on the selected car's detail page.

The page reader proposes the count. Geometry can veto it, never replace a
competing number or grant permission to refill.
"""
from __future__ import annotations

from ..daily_event_screen import meter_fields, template_peak
from ..event_ticket_entry import _digit_matches, _digit_shape, find_ticket_plus
from ..ocr_regions import ink_components, verified_lines
from ..viewport import action_layout, capture_overlay
from ..vision import AmbiguousTemplate
from .evidence import Observation, Risk, assess_risk


def _holes(mask):
    """Positions of enclosed counters in a green digit, ignoring speckle."""
    import cv2
    import numpy as np

    h, w = mask.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats((~np.pad(mask, 1)).astype(np.uint8))
    return sorted(((t-1+dh/2)/h, dh/h) for i, (_, t, _, dh, area) in enumerate(stats)
                  if i and i != labels[0, 0] and area >= .03*h*w)


def _compatible(mask, count):
    """The two closed loops of 8 must never serve as a 3, even if OCR repeats that error."""
    h, w = mask.shape
    if not .40*h <= w <= .90*h or not .15 < mask.mean() < .80:
        return False
    holes = _holes(mask)
    if count == 8:
        return (len(holes) == 2 and holes[0][0] < .45 and holes[1][0] > .55
                and all(.15 <= height <= .45 for _, height in holes))
    if count in (6, 9):
        return (len(holes) == 1 and .15 <= holes[0][1] <= .48
                and (holes[0][0] > .55 if count == 6 else holes[0][0] < .45))
    if count == 4:
        return not holes or (len(holes) == 1 and holes[0][0] < .55 and holes[0][1] < .68)
    return count in (2, 3, 5, 7) and not holes


def _fraction_shape(frame, bare, count):
    import cv2
    import numpy as np

    x, y, w, h = bare
    patch = frame[y:y+h, x:x+w]
    if patch.shape[:2] != (h, w) or (patch.max(axis=2) < 80).mean() < .55:
        return False
    b, g, r = cv2.split(patch)
    green = (g > 150) & (b < 90) & (r > 110)
    white = (g > 140) & (b > 123) & (r > 169)
    digits, limit = ink_components(green, 0, 0), ink_components(white, 0, 0)
    if len(digits) != (2 if count == 10 else 1) or len(limit) != 3:
        return False
    boxes = digits + limit
    if (any(not .60*h <= dh <= h or abs(t+dh/2-h/2) > h*.16 for _, t, _, dh, _ in boxes)
            or any(not 0 < v-u-width <= h*.55 for (u, _, width, _, _), (v, *_) in zip(boxes, boxes[1:]))
            or not 0 < digits[0][0] < h*.50 or not 0 < w-limit[-1][0]-limit[-1][2] < h*.40):
        return False

    def glyph(mask, box):
        u, v, width, height, _ = box
        return mask[v:v+height, u:u+width]

    slash, one, zero = (glyph(white, box) for box in limit)
    sy, sx = np.nonzero(slash)
    top, bottom = sx[sy < slash.shape[0]/2], sx[sy >= slash.shape[0]/2]
    if (not top.size or not bottom.size or top.mean()-bottom.mean() < slash.shape[1]*.25
            or not _digit_shape(one, 1) or not _digit_shape(zero, 0)):
        return False
    if count == 10:
        return all(_digit_matches(glyph(green, box), ref, n) for box, ref, n in zip(digits, (one, zero), (1, 0)))
    return _compatible(glyph(green, digits[0]), count)


def confirm_detail_count(obs: Observation, images, count, read_line):
    """Require the existing ticket icon, a unique green cross and independent full and bare fraction reads."""
    if (type(count) is not int or not 0 <= count <= 10 or not callable(read_line)
            or not obs.complete or obs.ocr_reused or obs.reused_from is not None):
        return None
    layout = action_layout(obs.frame)
    if layout is None or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR:
        return None
    if count < 2:
        # Use the stricter low-meter proof, including comparison with this frame's white /10.
        # This function never sends an input or exposes a refill target.
        return count if find_ticket_plus(obs.frame, obs.rows, images=images, tickets=count, read_line=read_line) else None
    rect = layout.bounds_ltrb_to_canvas((988, 146, 1110, 218), "right", v_anchor="top")
    try:
        icon = template_peak(obs.frame, images / "daily_events", "detail_tickets", rect, unique_above=.90)
    except AmbiguousTemplate:
        return None
    fields = meter_fields(obs.frame, icon.center) if icon and icon.score >= .90 else None
    if not fields or not _fraction_shape(obs.frame, fields[1], count):
        return None
    if overlay := capture_overlay(obs.frame):
        l, t, r, b = overlay
        x, y, w, h = fields[0]
        if l < x+w and r > icon.box[0] and t < y+h and b > y:
            return None
    lines = verified_lines(lambda roi: read_line(obs.frame, roi), fields)
    return count if lines in ((f"{count}/10+", f"{count}/10"), (f"{count}/10十", f"{count}/10")) else None
