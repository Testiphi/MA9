"""Recheck an incomplete five-car profile without changing the full-screen OCR or its vetoes."""
from __future__ import annotations

import math
import re

import cv2
import numpy as np

from .gauntlet_counters import review_lines
from .ocr_regions import ink_components
from .screen_evidence import compact, confidence
from .vision import load_template
from .viewport import layout_of_frame, template_scales


def plaques(frame):
    """Find five aligned white score frames, each paired with its own grade square."""
    layout = layout_of_frame(frame)
    scales = template_scales(layout.canvas_height)
    _, top, _, bottom = layout.bounds_ltrb_to_canvas((0, 432, 1280, 492), "center", v_anchor="center")
    bottom = min(frame.shape[0], bottom+round((scales[-1]-1)*132))
    white = frame[top:bottom].min(axis=2) > 180
    boxes = ink_components(white, 0, top)
    letters = [(x, y, w, h) for x, y, w, h, n in boxes
               if .88 <= w/h <= 1.10 and .45 <= n/(w*h) <= .90]
    result = []
    for x, y, w, h, n in boxes:
        s = h/32
        if not any(.88 <= s/scale <= 1.12 for scale in scales) or not .18 <= n/(w*h) <= .47:
            continue
        if not (2.03 <= w/h <= 2.26 or 2.60 <= w/h <= 2.90):
            continue
        badges = [b for b in letters if 2*s <= b[0]-x-w <= 8*s
                  and abs(b[1]-y) <= 2*s and abs(b[3]-h) <= 2*s]
        if len(badges) != 1:
            return ()
        result.append(((x, y, w, h), badges[0]))
    if len(result) != 5:
        return ()
    x0, y0, _, h0 = result[0][0]
    scale = h0/32
    if (abs(x0+535*scale-frame.shape[1]/2) > 25*scale
            or abs(y0+h0/2-frame.shape[0]/2-104*scale) > 22*scale):
        return ()
    for i, ((x, y, w, h), _) in enumerate(result):
        if abs(x-x0-i*219*scale) > 16*scale or abs(y-y0) > 2*scale or abs(h-h0) > 2*scale:
            return ()
    return tuple(result)


_CAPTION_SCORE = re.compile(r"[\u3400-\u9fff]([3-9]\d{2})[0O□口〇○]")


def _matching_legend(frame, fields, rect):
    """The vertical caption is printed identically on neighbouring rating frames."""
    def strip(bounds):
        x, y, _, h = bounds
        inset = round(h/16)
        return cv2.resize(frame[y+inset:y+h-inset, x+inset:x+round(h*18/32)], (16, 28))
    patch = strip(rect)
    if patch.std() < 32:
        return False
    return sum(cv2.matchTemplate(patch, strip(other), cv2.TM_CCOEFF_NORMED).item() >= .85
               for other, _ in fields if other != rect) >= 2


def review_short_fields(io, frame, rows):
    """Read the caption, score and class as distinct physical fields.

    Only use on the verified opponent modal. Never discard a competing
    standalone number, a price marker or a low-confidence second reading.
    """
    from .screen_evidence import center
    from .screen_risk import event_menu_warning, price_near, risk_words
    from .vision_nodes import recognition_storage

    # Already legible four-digit plaques and intact pairs need no extra pass.
    if not any(_CAPTION_SCORE.fullmatch(s) or re.fullmatch(r"[3-9]\d{2}", s)
               for s in (compact(r.get("text")) for r in rows)):
        return rows
    storage = recognition_storage(getattr(io, "context", None))
    if storage is None or risk_words(rows) or event_menu_warning(frame, rows):
        return rows
    fields = plaques(frame)
    if not fields:
        return rows
    bank = None
    reviewed = list(rows)
    for rect, badge in fields:
        x, y, w, h = rect
        l, t, bw, bh = badge
        if w/h >= 2.4:
            continue
        cells = [r for r in rows if (pt := center(r.get("box"), max_width=frame.shape[1],
                                                   max_height=frame.shape[0]))
                 and x-h/3 <= pt[0] < l+bw+h/3 and y <= pt[1] < y+h]
        if len(cells) not in (1, 2):
            continue
        cells.sort(key=lambda r: r["box"][0])
        first, last = cells[0], cells[-1]
        a, b, width, height = first["box"]
        if abs(b+height/2-y-h/2) > h/5:
            continue
        text = compact(first["text"])
        if len(cells) == 1:
            # A fused vertical legend is not a valid number. Its complete
            # score and adjacent badge must also be readable as a single line.
            match = _CAPTION_SCORE.fullmatch(text)
            if (not match or text[0] in "元円币票价折券费充购买售付耗换补金钱卖款返减"
                    or not .55 <= confidence(first) < .85 or price_near(rows, first, frame=frame)
                    or abs(a-x) > h/4 or abs(a+width-l-bw) > h/4 or not .85*h < height < 1.35*h
                    or not _matching_legend(frame, fields, rect)):
                continue
            digits = match[1]
        else:
            # The score and class may already be correct but in separate boxes.
            if (not re.fullmatch(r"[3-9]\d{2}", text) or compact(last["text"]) not in ("C", "D")
                    or confidence(first) < .9 or confidence(last) < .7
                    or not .60*w < width < 1.25*w or not .7*h < height < 1.35*h
                    or not .6*bw < last["box"][2] < 1.4*bw or not .6*bh < last["box"][3] < 1.4*bh
                    or abs(last["box"][1]+last["box"][3]/2-t-bh/2) > bh/5
                    or abs(last["box"][0]+last["box"][2]/2-l-bw/2) > bw/4
                    or abs(a+width/2-x-w/2) > h/2):
                continue
            digits = text
        if bank is None:
            bank = grade_bank(storage.image_root)
        grade = grade_tile(frame, badge, bank)
        if grade not in ("C", "D") or (len(cells) == 2 and compact(last["text"]) != grade):
            continue
        left, gap, d = x+round(h*18/32), round(h/8), max(1, round(h/32))
        crops = [(left, y+gap, x+w-left-padding, h-2*gap) for padding in (d, 2*d)]
        if review_lines(io, frame, rows, crops) != (digits, digits):
            continue
        if len(cells) == 1:
            pair = [(left, y, l+bw-left-d, h), (left, y, l+bw-left, h-d)]
            letter = [(l+n, t+n, bw-2*n, bh-2*n) for n in (d, 2*d)]
            if (review_lines(io, frame, rows, pair) != (digits+grade,)*2
                    or review_lines(io, frame, rows, letter) != (grade,)*2):
                continue
        reviewed = [r for r in reviewed if all(r is not c for c in cells)]
        reviewed.append(dict(text=digits+grade, box=[left, y, l+bw-left, h], confidence=.90,
                             source="verified_score_fields", original_text=" ".join(r["text"] for r in cells)))
    return reviewed


def _evidence(rows, rect, badge, value):
    """Do not replace a plausible competing score, price, count or class even if faint."""
    x, y, w, h = rect
    right = badge[0]+badge[2]
    supported = False
    grades = set()
    for row in rows:
        box = row.get("box") or ()
        if len(box) != 4:
            continue
        l, t, bw, bh = box
        if not (x-h/3 <= l+bw/2 <= right+h/3 and abs(t+bh/2-y-h/2) <= h/2):
            continue
        label = compact(row["text"]).upper()
        digits = re.sub("[,.]", "", label)
        runs = re.findall("[0-9]+", digits)
        if runs:
            if len(runs) != 1 or value not in runs[0] or len(runs[0]) > len(value)+1:
                return None
            if runs[0] != value:
                # A 3-digit plaque has a physically shorter frame. A plausible
                # fourth digit always vetoes, even when the last glyph overlaps D.
                if re.fullmatch("[1-6][0-9]{3}", runs[0]):
                    return None
                if not ((runs[0].endswith(value) and l <= x) or
                        (runs[0].startswith(value) and l+bw >= x+w)):
                    return None
            supported |= confidence(row) >= .70
        if (re.fullmatch(r"(?:[0-9]{3,4})?[RSDCBA]", digits) and l+bw >= badge[0]+badge[2]/2
                and l <= badge[0]+badge[2]/2):
            grades.add((label[-1], confidence(row) >= .55))
    if not supported or len({g for g, _ in grades}) > 1:
        return None
    return next((g for g, strong in grades if strong), "")


def review_scores(io, sample):
    """Use the existing card parser for final grades, including its two-reference rule."""
    fields = plaques(sample.frame)
    if not fields:
        return None
    verified = []
    for rect, badge in fields:
        x, y, w, h = rect
        s = h/32
        left, top = x+round(18*s), y+round(4*s)
        crops = [(left, top, x+w-left-round(d*s), h-2*round(4*s)) for d in (1, 2)]
        lines = review_lines(io, sample.frame, sample.words, crops)
        if not lines or lines[0] != lines[1]:
            return None
        pattern = r"[3-9][0-9]{2}" if w/h < 2.4 else r"[1-5][,.]?[0-9]{3}"
        if not re.fullmatch(pattern, lines[0]):
            return None
        value = re.sub("[,.]", "", lines[0])
        grade = _evidence(sample.words, rect, badge, value)
        if grade is None:
            return None
        verified.append((int(value), grade, badge))
    return verified


_GRADE_ORDER = "ABCDRS"
_GRADE_HASH = "43460f3de3f1dd638a0620aabaa94808a5eb4755f57a0171c38f4ef51e557bce"


def grade_bank(image_root):
    """One 24x26 ink reference per grade, from the same read-only asset on both hosts."""
    atlas = load_template(image_root, "gauntlet/grade_tiles.png", _GRADE_HASH)
    if atlas is None or atlas.shape != (26, 24*len(_GRADE_ORDER), 3):
        return None
    return dict(zip(_GRADE_ORDER, np.hsplit(atlas[:, :, 0].copy(), len(_GRADE_ORDER))))


def tile_ink(patch):
    """Canonicalize a measured white badge. The border and adjacent score are excluded."""
    gray = cv2.resize(patch, (32, 32), interpolation=cv2.INTER_AREA).max(axis=2)
    return np.clip((240-gray.astype(np.int16))*(255./205.), 0, 255).astype(np.uint8)


def grade_tile(frame, badge, bank):
    """No decision on missing, damaged, low-contrast or ambiguous letters."""
    x, y, w, h = badge
    if (not bank or set(bank) != set(_GRADE_ORDER)
            or not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3
            or frame.dtype != np.uint8 or min(x, y) < 0 or min(w, h) < 23 or not .88 <= w/h <= 1.10
            or x+w > frame.shape[1] or y+h > frame.shape[0]):
        return None
    patch = frame[y:y+h, x:x+w]
    if (patch.min(axis=2) > 180).mean() < .45:
        return None
    field = tile_ink(patch)[1:31, 2:30]
    scores = []
    for g, ref in bank.items():
        _, score, _, pos = cv2.minMaxLoc(cv2.matchTemplate(field, ref, cv2.TM_CCOEFF_NORMED))
        if not math.isfinite(score):
            return None
        scores.append((score, g, pos))
    scores.sort(reverse=True)
    best, grade, (dx, dy) = scores[0]
    if best < .95 or best-scores[1][0] < .045:
        return None
    # A missing stroke can turn a B into a D or a D into a C with a high
    # global correlation. Reject concentrated defects even on the best match.
    diff = cv2.absdiff(field[dy:dy+26, dx:dx+24], bank[grade])
    if cv2.blur(diff, (5, 5), borderType=cv2.BORDER_CONSTANT).max() > 50:
        return None
    return grade


def _letter_support(rows, badge, grade):
    """A weak single letter may corroborate a glyph but can also veto it."""
    x, y, w, h = badge
    cx, cy = x+w/2, y+h/2
    support = False
    for row in rows:
        box = row.get("box") or ()
        if len(box) != 4:
            continue
        l, t, bw, bh = box
        if abs(t+bh/2-cy) > h/2 or l+bw <= x or l >= x+w:
            continue
        text = compact(row["text"]).upper()
        if not l <= cx <= l+bw and not re.fullmatch("[RSDCBA]", text):
            continue
        if not re.fullmatch(r"(?:[0-9][,.]?[0-9]{2,3})?[RSDCBA]", text):
            if text and not re.fullmatch(r"[0-9][,.]?[0-9]{2,3}□?|□", text):
                return None
            continue
        if text[-1] != grade:
            return None
        if text == grade and confidence(row) >= .4 and abs(l+bw/2-cx) <= .4*w:
            support = True
    return support


def corroborate_grades(frame, rows, profile, scores, bank):
    """Two independent cues per missing grade. Never infer a rating from a letter."""
    if (not bank or not scores or len(scores) != 5 or len(profile.grades) != 5
            or tuple(v for v, _, _ in scores) != profile.ranks):
        return None
    measured, supports = [], []
    for (_, label, badge), known in zip(scores, profile.grades):
        observed = grade_tile(frame, badge, bank)
        if not observed or (label and label != observed) or (known and known != observed):
            return None
        support = _letter_support(rows, badge, observed)
        if support is None:
            return None
        measured.append(observed)
        supports.append(support)
    # Only original, independently read grades may serve as references.
    # Two blanks must never vouch for each other.
    for i, (known, grade) in enumerate(zip(profile.grades, measured)):
        if known:
            continue
        if not supports[i] and not any(j != i and label == grade and profile.grades[j] == grade
                                       for j, (_, label, _) in enumerate(scores)):
            return None
    return tuple(measured)
