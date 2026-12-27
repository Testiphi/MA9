"""Locate a low activity-ticket meter on one verified event screen. No input or quote handling."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import re

from .screen_evidence import Evidence, compact, merged, only


_NOT_ENTRY = re.compile(
    r"补充票券|补充活动票|补充等待时间|立即补满|所有票券|每日免费补充|票券已满|票券不足|"
    r"通行证|擂台|资格赛|精选奖励|车辆选择|恢复燃油|油量不足|加满油|补充油|"
    r"打开商店|前往商店|立刻解锁|关闭窗口|退出游戏|重新连接|断开连接|点击继续"
)


def _safe_page(frame, rows, layout, directory):
    from .currency_guard import is_forbidden_purchase_visual
    from .daily_event_screen import match
    from .popup_vision import is_modal_top_bar_dimmed
    from .screen_evidence import back_arrow
    from .screen_risk import auto_claim_footnote_rows, receipt_control_veto

    if not rows or any(not isinstance(row, Mapping) for row in rows):
        return False
    if not back_arrow(frame) or is_modal_top_bar_dimmed(frame) or is_forbidden_purchase_visual(frame):
        return False
    clean = auto_claim_footnote_rows(rows, frame)
    if _NOT_ENTRY.search(merged(clean)) or receipt_control_veto(clean, frame):
        return False
    title = layout.bounds_ltrb_to_canvas((375, 106, 870, 260), "center", v_anchor="center")
    return not match(frame, directory, "refill_title", title, .90)


def _ticket_icon(frame, layout, directory):
    """The hub and car sheet are distinct slots, both below the currency bar."""
    from .daily_event_screen import template_peak

    hits = []
    for name, bounds in (("tickets", (982, 68, 1160, 167)), ("detail_tickets", (944, 143, 1145, 248))):
        rect = layout.bounds_ltrb_to_canvas(bounds, "right", v_anchor="top")
        peak = template_peak(frame, directory, name, rect, unique_above=.90)
        if peak and peak.score >= .93:
            hits.append(peak)
    return only(hits)


def _cross(frame, layout, icon, directory):
    """Locate the green cross by shape, independently require the known artwork at its center."""
    import cv2
    from .daily_event_screen import _green_cross, template_peak
    from .ocr_regions import ink_components

    x, y = icon.center
    left, top, right, bottom = layout.bounds_ltrb_to_canvas((942, 70, 1280, 248), "right", v_anchor="top")
    b, g, r = cv2.split(frame[top:bottom, left:right])
    lime = (g > 175) & (r > 125) & (b < 100)
    plus = only((l, t, w, h) for l, t, w, h, n in ink_components(lime, left, top)
                if 15 <= w <= 38 and 15 <= h <= 38 and abs(w-h) <= 4 and n >= 40
                and _green_cross(frame, (l, t, w, h)))
    if not plus:
        return None
    l, t, w, h = plus
    cx, cy = l + w//2, t + h//2
    # In the car-selection grid a filter control occupies the rightmost slot
    # and moves the same meter farther left. Never infer a hub from that meter.
    if cy < 155 and right-cx > 6.5*h:
        return None
    if (abs(cy-y) > 5 or not 3.6*h <= cx-x <= 6.7*h or l+w+4 >= right
            or not 72 <= cx-x <= 178):
        return None
    hit = template_peak(frame, directory, "refill_plus", (x+60, y-31, min(right, x+196), y+32), unique_above=.88)
    if not hit or hit.score < .90 or max(abs(hit.center[0]-cx), abs(hit.center[1]-cy)) > 2:
        return None
    return plus


def _digit_shape(mask, digit):
    """A zero has one tall counter, distinct from the small loops of 6, 8 and 9."""
    import cv2
    import numpy as np

    h, w = mask.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats((~np.pad(mask, 1)).astype(np.uint8))
    holes = [box for i, box in enumerate(stats) if i and i != labels[0, 0]]
    if digit == 1:
        return not holes and .19*h <= w <= .51*h and mask.mean() < .80
    return len(holes) == 1 and holes[0][3] >= .5*h and .44*h <= w <= .90*h


def _digit_matches(number, reference, tickets):
    """Compare a single visible numerator with the same printed digit in the denominator."""
    import cv2
    import numpy as np

    h, w = number.shape
    if max(abs(w-reference.shape[1]), abs(h-reference.shape[0])) > 2:
        return False
    if not _digit_shape(number, tickets):
        return False
    target = cv2.resize(reference.astype(np.uint8), (w, h), interpolation=cv2.INTER_LINEAR) > 0
    return np.count_nonzero(target & number) >= .62 * np.count_nonzero(target | number)


def _fraction_crop(frame, icon, plus, tickets):
    """Use the bar's own '/10' to reject a clipped 10/10 even when OCR reports 0/10."""
    import cv2
    import numpy as np
    from .ocr_regions import ink_components

    px, py, _, ph = plus
    cy = py + ph//2
    left = icon.box[0] + icon.box[2] + 2
    top, bottom = cy-round(.67*ph), cy+round(.67*ph)
    patch = frame[top:bottom, left:px-2]
    if not patch.size or np.mean(patch.max(axis=2) < 80) < .55:
        return None
    b, g, r = cv2.split(patch)
    lime = (g > 150) & (b < 90) & (r > 110)
    white = (g > 140) & (b > 123) & (r > 169)
    numerator = only(ink_components(lime, 0, 0))
    suffix = ink_components(white, 0, 0)
    if not numerator or len(suffix) != 3:
        return None
    slash, one, zero = suffix
    if any(not .65*ph <= h <= 1.35*ph or abs(y+h/2+top-cy) > 3
           for _, y, _, h, _ in (numerator, *suffix)):
        return None
    if not (numerator[0]+numerator[2] < slash[0] < one[0] < zero[0]
            and one[2] < .8*zero[2] and one[0]+one[2] < zero[0]):
        return None
    # A one-digit meter contracts between the ticket and slash. A dark
    # occluder hiding either half of "10" leaves a whole extra digit slot.
    middle = numerator[0] + numerator[2]/2
    if middle > 2*zero[2] or slash[0]-middle > 1.5*zero[2]:
        return None

    def glyph(mask, box):
        x, y, w, h, _ = box
        return mask[y:y+h, x:x+w]

    sy, sx = np.nonzero(glyph(white, slash))
    if (not _digit_shape(glyph(white, one), 1) or not _digit_shape(glyph(white, zero), 0)
            or np.mean(sx[sy < slash[3]/2]) - np.mean(sx[sy >= slash[3]/2]) < slash[2]*.25
            or not _digit_matches(glyph(lime, numerator), glyph(white, one if tickets else zero), tickets)):
        return None
    x = left + numerator[0]
    y = top + min(box[1] for box in (numerator, *suffix))
    end = left + zero[0] + zero[2]
    base = top + max(box[1]+box[3] for box in (numerator, *suffix))
    if not 2 <= px-end <= ph:
        return None
    return x, y, end-x, base-y


def _count_text(frame, rows, icon, plus, crop, tickets):
    """True for exact text, False for conflict, None for an omitted meter in an L1 atlas."""
    ix, iy = icon.center
    px, _, pw, ph = plus
    x, y, w, h = crop
    area = icon.box[0]-5, iy-ph, px+pw+10, iy+ph
    evidence = Evidence.for_frame(rows, frame)
    if len(evidence.words) != sum(bool(compact(row.get("text"))) for row in rows):
        return False
    parts, sign = [], False
    for word in sorted(evidence.region(area, 0), key=lambda item: item.x):
        if word.text in ("A", "今", "令") and abs(word.x-ix) <= 7 and abs(word.y-iy) <= 7:
            continue
        # A digit wholly inside the recognized ticket artwork is not a numerator.
        u, v, iw, ih = icon.box
        if (word.text.isdigit() and len(word.text) == 1 and word.score < .65
                and u <= word.x-word.width/2 and word.x+word.width/2 <= u+iw
                and v <= word.y-word.height/2 and word.y+word.height/2 <= v+ih):
            continue
        if (re.fullmatch("[a-zA-Z]", word.text) and word.score < .65 and abs(word.x-ix) < iw/2
                and abs(word.y-iy) <= 6 and word.x+word.width/2 < x):
            continue
        if word.text in ("+", "十") and abs(word.x-(px+pw/2)) <= 6 and abs(word.y-iy) <= 7:
            if sign:
                return False
            sign = True
            continue
        if word.score < .90 or abs(word.y-(y+h/2)) > .4*h:
            return False
        if word.x+word.width/2 < x or word.x-word.width/2 > x+w:
            return False
        parts.append(word)
    if not parts:
        return None
    text = "".join(word.text for word in parts)
    if not re.fullmatch(rf"[A今令]?{tickets}/10" + ("" if sign else r"[+十]?"), text):
        return False
    return parts[0].x-parts[0].width/2 <= x+4 and parts[-1].x+parts[-1].width/2 >= x+w-4


def _read_count(frame, rows, icon, plus, crop, tickets, read_line, read_part):
    from .ocr_regions import verified_lines
    from .screen_risk import receipt_control_veto

    seen = _count_text(frame, rows, icon, plus, crop, tickets)
    if seen is False:
        return False
    x, y, w, h = crop
    if seen is None and read_part and not read_line:
        area = x-5, y-6, plus[0]+plus[2]+5-(x-5), h+12
        local = tuple(read_part(frame, area) or ())
        if not local or any(not isinstance(row, Mapping) for row in local):
            return False
        if receipt_control_veto(local, frame) or _NOT_ENTRY.search(merged(local)):
            return False
        seen = _count_text(frame, local, icon, plus, crop, tickets)
        if seen is False:
            return False
    if not read_line:
        return seen is True
    fields = ((x-3, y-4, w+6, h+8), (x-4, y-6, w+8, h+12))
    labels = verified_lines(lambda field: read_line(frame, field), fields)
    return labels == (f"{tickets}/10",)*2


def find_ticket_plus(frame, rows, *, images, tickets: int, read_line=None, read_part=None) -> tuple[int, int] | None:
    """Return the ticket-meter plus on a normalized BGR canvas, never a purchase button.

    The caller owns event identity, opt-in, price, wallet, run-state and last-moment rechecks.
    Optional readers take (frame, canvas_xywh) and return rows from this same capture.
    """
    from .viewport import action_layout, capture_overlay
    from .vision import AmbiguousTemplate

    if type(tickets) is not int or tickets not in (0, 1) or images is None:
        return None
    layout = action_layout(frame)
    rows = tuple(rows or ())
    if layout is None:
        return None
    try:
        directory = Path(images) / "daily_events"
        if not _safe_page(frame, rows, layout, directory):
            return None
        icon = _ticket_icon(frame, layout, directory)
        if not icon or icon.box[0] < max(layout.active_left, layout.safe_inset_left):
            return None
        plus = _cross(frame, layout, icon, directory)
    except (AmbiguousTemplate, OSError, ValueError):
        return None
    if not plus:
        return None
    x, y, w, h = plus
    if overlay := capture_overlay(frame):
        l, t, r, b = overlay
        if l < x+w+8 and r > icon.box[0]-8 and t < icon.box[1]+icon.box[3]+6 and b > icon.box[1]-6:
            return None
    crop = _fraction_crop(frame, icon, plus, tickets)
    if not crop or not _read_count(frame, rows, icon, plus, crop, tickets, read_line, read_part):
        return None
    return x+w//2, y+h//2
