"""Locate complete Gauntlet counters by their ink. Pixels alone never supply a number."""
from __future__ import annotations

import re

import cv2
import numpy as np

from .ocr_regions import ink_components, verified_lines
from .screen_evidence import compact, confidence
from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, spend_text, store_grid
from .viewport import layout_of_frame, template_scales


def glove_field(frame, *, reward):
    """One orange glove followed by a baseline, a slash and two denominator digits."""
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
        return None
    layout = layout_of_frame(frame)
    h, w = frame.shape[:2]
    if (w, h) != (layout.canvas_width, layout.canvas_height):
        return None
    scales = template_scales(h)
    growth = scales[-1] - 1
    if reward:
        x, y, right, bottom = layout.bounds_ltrb_to_canvas((125, 333, 345, 427), "center", v_anchor="center")
        x, bottom = max(0, x-round(515*growth)), min(h, bottom+round(67*growth))
    else:
        x, y, right, bottom = layout.bounds_ltrb_to_canvas((8, 610, 260, 704), "left", v_anchor="bottom")
        y, right = max(0, y-round(110*growth)), min(w, right+round(260*growth))
    b, g, r = cv2.split(frame[y:bottom, x:right])
    orange = (r > 180) & (b < 90) & (g > 70) & (g < 200) & (r.astype(np.int16)-g > 38)
    parts = ink_components(orange, x, y)
    fields = []
    for ax, ay, aw, ah, pixels in parts:
        scale = ah / (50 if reward else 32)
        if (not any(.82 <= scale/s <= 1.20 for s in scales)
                or not .8 <= aw/ah <= 1.08 or not .30 <= pixels/(aw*ah) <= .56):
            continue
        ink = [(l, t, bw, bh) for l, t, bw, bh, _ in parts
               if ax+aw < l <= ax+aw+114*scale and abs(t+bh/2-ay-ah/2) <= 5*scale
               and 3*scale <= bw <= 19*scale and 14*scale <= bh <= 25*scale]
        if len(ink) not in (4, 5):
            continue
        size = max(rect[3] for rect in ink)
        if (not .16 <= (ink[0][0]-ax-aw)/size <= 1.95
                or any(height < size*.82 for _, _, _, height in ink)
                or any(not .57*size <= q[0]+q[2]/2-p[0]-p[2]/2 <= 1.19*size
                       for p, q in zip(ink, ink[1:]))
                or not .28 <= ink[-3][2]/size <= .62
                or not all(.43 <= rect[2]/size <= .84 for rect in ink[-2:])):
            continue
        fields.append(((ax, ay, aw, ah), ink))
    return fields[0] if len(fields) == 1 else None


def _crops(ink, *, ticket=False):
    """Read the same line at two margins without stretching the original image."""
    x = ink[0][0]
    y = min(p[1] for p in ink)
    right = ink[-1][0]+ink[-1][2]
    bottom = max(p[1]+p[3] for p in ink)
    scale = (bottom-y)/(24 if ticket else 19)
    for l, t, r in ((3, 4, 4), (6, 6, 5) if ticket else (5, 6, 6)):
        left, top = x-round(l*scale), y-round(t*scale)
        yield left, top, right+round(r*scale)-left, bottom+round(t*scale)-top


def review_lines(io, frame, rows, fields):
    if risk_words(rows) or PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=frame)) or store_grid(rows, frame=frame):
        return None
    h, w = frame.shape[:2]
    if any(x < 0 or y < 0 or x+rw > w or y+rh > h for x, y, rw, rh in fields):
        return None

    # Keep custom readers on their own transport. The public desktop
    # callback intentionally accepts exactly three positional arguments.
    from .selection_runtime import ocr_roi, read_ocr_region
    reader = read_ocr_region if io.ocr_fn is ocr_roi else io.ocr_fn

    def read(roi):
        io.check()
        words = reader(io.context, frame, roi, only_rec=True)
        io.check()
        return words

    return verified_lines(read, fields)


def _contains(box, glyph):
    x, y, w, h = box
    l, t, bw, bh = glyph
    return x <= l+bw/2 < x+w and y <= t+bh/2 < y+h


def glove_rows(rows, field):
    """Only rows touching the ink. A competing fragment at any score is evidence."""
    icon, ink = field
    parts = []
    for row in rows:
        text, box = compact(row.get("text")), row.get("box") or ()
        if not text or len(box) != 4 or not any(_contains(box, g) for g in ink):
            continue
        # A large label centered on the glove can overlap the first stroke.
        # Keep that row (and every risk cue) in the full-screen evidence.
        if (_contains(box, icon) and box[3] >= 2*ink[0][3] and box[0]+box[2] <= ink[1][0]
                and not re.search(r"[0-9/]", text)):
            continue
        parts.append(row)
    return parts


def review_gloves(io, frame, rows, field, fraction, pattern):
    """Disambiguate a clipped leading digit or an icon included by text detection."""
    icon, ink = field
    target = fraction["box"]
    parts = glove_rows(rows, field)
    label = compact(fraction["text"])
    if len(parts) == 2 and len(ink) == 5 and fraction in parts:
        first = next(r for r in parts if r is not fraction)
        prefix = compact(first["text"])
        if (not re.fullmatch("[0-9]", prefix) or min(map(confidence, parts)) < .90
                or not _contains(first["box"], ink[0]) or _contains(first["box"], ink[1])
                or _contains(target, ink[0]) or not all(_contains(target, glyph) for glyph in ink[1:])):
            return rows
        # A complete row may overlap a duplicate of its first glyph. It must agree.
        if len(label) == 4:
            label = prefix+label
        elif not label.startswith(prefix):
            return rows
    elif (parts == [fraction] and re.fullmatch("[A-HJ-NP-Z][0-9]{1,2}/22", label)
          and .70 <= confidence(fraction) < .90 and _contains(target, icon)
          and all(_contains(target, glyph) for glyph in ink)):
        # A non-numeric leading letter is only separable if the box also spans the glove.
        label = label[1:]
    else:
        return rows
    if not pattern.fullmatch(label) or len(label) != len(ink):
        return rows
    fields = tuple(_crops(ink))
    if review_lines(io, frame, rows, fields) != (label, label):
        return rows
    return [r for r in rows if r not in parts] + [
        dict(text=label, box=list(fields[0]), confidence=.97, source="verified_glove_field",
             original_text=[r["text"] for r in parts])]


def _leans_right(mask, box, origin):
    x, y, w, h = box[:4]
    x, y = x-origin[0], y-origin[1]
    crop = mask[y:y+h, x:x+w]
    top = np.where(crop[:h//3])[1]
    bottom = np.where(crop[-(h//3):])[1]
    return top.size and bottom.size and top.mean()-bottom.mean() > w*.16


def _ticket_ink(frame):
    """On the opponents header only: tilted orange ticket, red digit, white slash and cap."""
    layout = layout_of_frame(frame)
    scales = template_scales(layout.canvas_height)
    x, y, right, bottom = layout.bounds_ltrb_to_canvas((410, 119, 545, 177), "center", v_anchor="top")
    x, bottom = max(0, x-round(230*(scales[-1]-1))), round(bottom*scales[-1])
    b, g, r = cv2.split(frame[y:bottom, x:right])
    orange = (r > 200) & (g > 80) & (g < 185) & (b < 65)
    icons = [p for p in ink_components(orange, x, y)
             if any(25 <= p[3]/s <= 33 for s in scales) and .76 <= p[2]/p[3] <= 1.03
             and .40 <= p[4]/(p[2]*p[3]) <= .61 and _leans_right(orange, p, (x, y))]
    if len(icons) != 1:
        return None
    ax, ay, aw, ah, _ = icons[0]
    scale = ah/29
    x, y = ax+aw+round(4*scale), ay-round(scale)
    patch = frame[y:ay+ah+round(scale), x:ax+round(119*scale)]
    if (patch.max(axis=2) < 50).mean() < .67:
        return None
    b, g, r = cv2.split(patch)
    red = ink_components((r > 188) & (g < 70) & (b < 139), x, y)
    white = patch.min(axis=2) > 165
    cap = ink_components(white, x, y)
    if len(red) != 1 or len(cap) != 2 or not _leans_right(white, cap[0], (x, y)):
        return None
    ink = [rect[:4] for rect in red+cap]
    for (l, t, w, h), offset, low, high in zip(ink, (64, 82, 100), (7, 8, 11), (19, 15, 19)):
        if (not low <= w/scale <= high or not 19 <= h/scale <= 27
                or abs(t+h/2-ay-ah/2) > 4*scale or abs(l+w/2-ax-offset*scale) > 6*scale):
            return None
    return ink


def review_ticket_parts(io, frame, rows, header):
    """Review two fragments overlapping the *same* slash, never a complete fraction or zero."""
    if len(header) != 2 or any(
            r not in header and re.search(r"[0-9]+/5(?![0-9])", compact(r.get("text"))) for r in rows):
        return rows
    first, last = sorted(header, key=lambda r: r["box"][0])
    left, right = compact(first["text"]), compact(last["text"])
    missing = left == "/" and right == "/5" and 0 <= confidence(first) < .55 and confidence(last) >= .8
    clipped = (re.fullmatch(r"[1-5]/!?", left) and re.fullmatch(r"[0-9]5", right)
               and confidence(first) >= .70 and .55 <= confidence(last) < .80)
    if not (missing or clipped):
        return rows
    ink = _ticket_ink(frame)
    if not ink:
        return rows
    digit, slash, cap = ink
    a, b = first["box"], last["box"]
    overlap = a[0]+a[2]-b[0]
    if (not 0 < overlap <= slash[2]+3 or not slash[0] <= b[0] < slash[0]+slash[2]
            or not _contains(a, slash) or _contains(a, cap) or not _contains(b, cap)
            or _contains(b, digit) or _contains(a, digit) != bool(clipped)
            or abs(a[1]+a[3]/2-b[1]-b[3]/2) > 5):
        return rows
    fields = list(_crops(ink, ticket=True))
    x, y, w, h = digit
    fields.append((x-3, y-3, w+6, h+6))
    readings = review_lines(io, frame, rows, fields)
    if not readings:
        return rows
    full, again, numerator = readings
    if (not re.fullmatch(r"[1-5]/5", full) or full != again or numerator != full[0]
            or (clipped and left[0] != numerator)):
        return rows
    return [r for r in rows if r not in header] + [
        dict(text=full, box=list(fields[0]), confidence=.97, source="verified_ticket_field",
             original_text=[first["text"], last["text"]])]
