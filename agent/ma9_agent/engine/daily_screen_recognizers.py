"""Single-frame loot card, ticket pictogram and zero digit verification."""
from __future__ import annotations

import re
import unicodedata

import cv2
import numpy as np

from ..viewport import layout_of_frame, try_to_height_720p, template_scales
from ..vision import AmbiguousTemplate, best_template_peak
from .event_runtime import compact, region
from .gallery_semantics import _tall_scales, template_peak, timed_centers


def _unique_template_match(canvas, directory, name, rect, threshold):
    """A second distinct hit, including one at another scale, vetoes the choice."""
    try:
        peak = template_peak(canvas, directory, name, rect, unique_above=threshold)
    except AmbiguousTemplate:
        return None
    return peak.center if peak and peak.score >= threshold else None


_ZERO_TICKET_FORBIDDEN_CHARS = frozenset(
    "0123456789"
    "¥￥$€£₩¢₽₹฿₫₴₦₱₲₪₵₸₺₼₾₿"
    "元円币券购买充值付费折价金蓝红点钻解锁跳过广告礼包确认是否免费"
    "一二三四五六七八九十百千万亿两壹贰叁肆伍陆柒捌玖拾〇零"
    "+-.,/:;%@#&*=?!~"
)


def is_zero_ticket_badge_text(cost_text: str) -> bool:
    """Validate OCR text over a visually matched zero-ticket ``[icon]0`` card badge.

    Permits ``("", "0", "今0", "今0面")`` plus on-device PP-OCRv5 readings of the tilted
    white ticket icon joined to digit ``0`` and optional 1-char right-edge card-border bleed
    (e.g. ``△0``, ``◇0``, ``▲0``, ``令0``, ``A0``, ``令0工``, ``令0T``), while strictly rejecting
    any ``[1-9]`` digit, multi-digit number, letter ``O``, currency symbol/unit, Chinese numeral,
    or spend/price keyword (e.g. ``"今1"``, ``"¥0"``, ``"0元"``, ``"2"``, ``"10"``, ``"今O"``, ``"充值"``).
    """
    t = compact(cost_text or "")
    if t in ("", "0", "今0", "今0面"):
        return True
    if not 1 <= len(t) <= 3:
        return False
    zero_positions = [idx for idx, ch in enumerate(t) if ch == "0"]
    if len(zero_positions) != 1:
        return False
    z_idx = zero_positions[0]
    lead = t[:z_idx]
    tail = t[z_idx + 1:]
    if len(lead) > 1 or len(tail) > 1:
        return False
    for ch in lead + tail:
        if ch in _ZERO_TICKET_FORBIDDEN_CHARS or ch.isdigit():
            return False
        if unicodedata.category(ch) == "Sc":
            return False
    if lead and lead.isascii() and lead != "A":
        return False
    if tail and tail.isascii() and tail not in ("T", "I", "|", "]"):
        return False
    return True


def _single_zero(canvas, badge):
    x, y, w, h = badge.box
    s = h / 22.
    # The same template also has to contain a single tall hole in its
    # right-hand digit. An OCR reading of zero cannot establish this by itself.
    digit = canvas[y:y+h, x+round(w*.57):x+w]
    holes = cv2.connectedComponentsWithStats((digit.min(axis=2) <= 110).astype(np.uint8))[2][1:]
    interior = [(dw, dh, n) for l, t, dw, dh, n in holes
                if 0 < l and l+dw < digit.shape[1] and 0 < t and t+dh < h]
    if len(interior) != 1:
        return False
    dw, dh, n = interior[0]
    return (.13*h <= dw <= .32*h and .33*h <= dh <= .57*h
            and n >= 20*s*s and n >= .80*dw*dh)


_MARGIN_DIGEST = "72dda1944b75559c9c8e4ae83a225028290becb40f3c3f8fc77169ca3e446b86"


def _card_margin(canvas, rows, directory, words, badge, card, *, review=False):
    """Only separate an OCR box centred on the slanted print outside the ticket.

    Keep the original words for every screen-level veto. A merged OCR token,
    a second amount, or any change to the printed strip is not separable.
    """
    if len(words) != 2 or not badge or not _single_zero(canvas, badge):
        return False
    amount, extra = sorted(words, key=lambda v: v[1])
    x, y, w, h = badge.box
    s = h/22.
    if (not re.fullmatch(r"[A今令]?0", amount[2]) or not x <= amount[1] <= x+w*.74
            or abs(amount[0]-y-h/2) > 4*s):
        return False
    return _printed_margin(canvas, rows, directory, extra, badge, card, review=review)


def _printed_margin(canvas, rows, directory, extra, badge, card, *, review=False):
    """Prove the dark print outside the badge, independently of the amount."""
    x, y, w, h = badge.box
    s = h/22.
    # Only a second, independent digit + page check may resolve mixed-case
    # print. Keep the original token and coordinates for all evidence.
    if (not re.fullmatch(r"[A-Za-z]{4,6}" if review else r"[A-Z]{4,6}", extra[2])
            or not x+w-.44*h <= extra[1] < x+w+.4*h or abs(extra[0]-y-h/2) > 4*s):
        return False
    from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
    from ..vision import load_template

    token = extra[2].upper()
    if (PRICE_OR_CONFIRMATION.search(token) or SPEND.search(token)
            or re.search("COST|CASH|SALE|PAID|CNY|USD|RMB|EUR|HKD|GBP|PAY|COIN|GOLD|GEM|SHOP|STORE", token)):
        return False
    # Anchor to the card, not to the countdown or the text box. The print
    # stays put while the ticket moves left and right with timer width.
    ref = load_template(directory, "promo_loot_margin.png", _MARGIN_DIGEST)
    if ref is None:
        return False
    cx, cy = card
    scales = _tall_scales(canvas)
    area = (cx+54, cy-round(102*max(scales)), cx+round(97*max(scales)), cy-44)
    variants = ((k, cv2.resize(ref, None, fx=k, fy=k)) for k in scales)
    try:
        art = best_template_peak(canvas, area, ref, variants, smooth=True, unique_above=.94)
    except AmbiguousTemplate:
        return False
    if not art or art.score < .94:
        return False
    l,t,bw,bh = art.box
    if (l < x+w-1 or abs(l-cx-68*art.scale) > 3 or abs(t-cy+83*art.scale) > 3
            or canvas[t:t+bh,l:l+bw].max() > 180):
        return False
    boxes = [r["box"] for r in rows if compact(r.get("text")) == extra[2]
             and len(r.get("box") or []) == 4 and r["box"][0] == extra[1]
             and r["box"][1]+r["box"][3]/2 == extra[0]]
    if len(boxes) != 1:
        return False
    bx,by,rw,rh = boxes[0]
    return (l <= bx+rw/2 < l+bw and t <= by+rh/2 < t+bh and bx+rw <= l+bw+6*s
            and .6*bw <= rw <= 2*bw and 0 < rh <= bh)


def _notification_above_zero(canvas, words, badge, card, *, card_scale=None):
    """Split a separate notification from a verified [ticket]0, never split a number."""
    from ..vision import notification_glyph

    if not badge or len(words) not in (2, 3) or words[0][2] not in ("0", "!"):
        return False
    x, y, w, h = badge.box
    s = h/22.
    amounts = words[1:]
    label = "".join(t for _, _, t in amounts)
    if (not label or not is_zero_ticket_badge_text(label)
            or any(abs(cy-y-h/2) > 4*s or not x-4*s <= l <= x+w for cy, l, _ in amounts)
            or amounts[0][0]-words[0][0] < 16*s):
        return False
    if not _single_zero(canvas, badge):
        return False
    # The shield is attached to the corner of the card. The ticket row can
    # slide left or right with the width of the neighbouring countdown.
    cx, cy = card
    if card_scale is not None:
        s = card_scale
    sx, sy = cx+round(73*s), cy-round(95*s)
    radius = round(18*s)
    left, top = sx-radius, sy-radius
    if min(left, top) < 0 or sx+radius > canvas.shape[1] or sy+radius > canvas.shape[0]:
        return False
    notice = notification_glyph(canvas[top:sy+radius, left:sx+radius])
    if not notice:
        return False
    l, t, nw, nh = notice
    return (abs(left+l+nw/2-sx) <= 5*s and abs(top+t+nh/2-sy) <= 5*s
            and abs(top+t+nh/2-y+9*s) <= 5*s
            and abs(words[0][0] - (top+t+nh/2)) <= 5*s and abs(words[0][1]-left-l) <= 6*s)


def _short_loot_timer(frame, rows, card):
    """Short mm:ss strip on a 720p card. Do not widen the general gallery search."""
    cx, cy = card
    layout = layout_of_frame(frame)
    top = cy - round(.125 * layout.canvas_height)
    bottom = top + round(31 * layout.canvas_height / 720)
    mask = cv2.inRange(frame[top:bottom, :, :3], (0, 0, 181), (144, 104, 255))
    strips = [(x, w) for x, y, w, h, n in cv2.connectedComponentsWithStats(mask)[2][1:]
              if abs(x+81-cx) <= 4 and 100 <= w <= 110 and 24 <= h <= 31 and n >= 1500]
    if len(strips) != 1:
        return False
    x, w = strips[0]
    timers = region(rows, (x, top, x+w, top+31), 0)
    return (len(timers) == 1 and abs(timers[0][1]-x) <= 8 and abs(timers[0][0]-top-15) <= 4
            and re.fullmatch(r"[0-5]?[0-9]分[0-5][0-9]秒", timers[0][2]) is not None
            and timers == region(rows, (x, top, x+w, top+31), .90))


def _short_badge_review(frame, rows, directory, card, badge, icon, cost_text, *, direct=False):
    """The amount and the printed background must be two distinct, accounted-for boxes."""
    x, y, w, h = badge.box
    if (badge.score < .93 or icon.score < .88 or (w, h) != (44, 22)
            or abs(x-card[0]-24) > 3 or abs(y-card[1]+86) > 3 or not _single_zero(frame, badge)):
        return None
    words = region(rows, (x, y-h, x+w+h, y+h), 0)
    if direct:
        # A fresh unambiguous reading may replace a merged OCR token only
        # on the same badge. The raw digit and page still need two probes.
        if (len(words) != 2 or min(words, key=lambda word: word[1])[2] != cost_text
                or not _ticket_pair(frame, badge)
                or not _card_margin(frame, rows, directory, words, badge, card)):
            return None
        return card, badge.box
    if len(words) != 2 or "".join(word[2] for word in words) != cost_text:
        return None
    amount, extra = sorted(words, key=lambda word: word[1])
    # Short and full timers reveal the same print. Its pinned artwork and
    # location, not a list of OCR spellings, distinguish it from a second cost.
    if not _ticket_pair(frame, badge):
        return None
    if _card_margin(frame, rows, directory, words, badge, card, review=True):
        return card, badge.box
    if amount[2] != "40":
        return None
    if not _printed_margin(frame, rows, directory, extra, badge, card, review=True):
        return None
    # The first glyph must cover the pictogram, well left of the digit.
    hits = [r for r in rows if compact(r.get("text")) == "40" and len(r.get("box") or ()) == 4
            and r["box"][0] == amount[1] and r["box"][1]+r["box"][3]/2 == amount[0]]
    if len(hits) != 1 or not 0 < hits[0].get("confidence", 1) < .80:
        return None
    l, t, rw, rh = hits[0]["box"]
    if not (x+4 <= l <= x+12 and x+36 <= l+rw <= x+w+1 and abs(t-y) <= 4 and 15 <= rh <= 25):
        return None
    return card, badge.box


def ticket_edge_label(text):
    """Only route a disputed box to verification. A bare amount is never eligible."""
    return bool(text and (text == "40江" or (
        re.fullmatch(r"[A-Z一-龥](?:今0|40)", text) and text[0] not in _ZERO_TICKET_FORBIDDEN_CHARS)))


def _ticket_pair(frame, badge):
    """Two separated white components: a tilted ticket and one upright numeral."""
    x,y,w,h = badge.box
    ink = (frame[y:y+h,x:x+w,:3].min(axis=2) > 130).astype(np.uint8)
    if ink.shape != (h,w):
        return False
    components = sorted(v for v in cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
                        if v[4] > .02*h*h)
    if len(components) != 2:
        return False
    (a,b,u,v,count), (l,t,d,e,n) = components
    if (not .20*w < a < .31*w or not .48*h <= u <= .72*h or not .53*h <= v <= .78*h
            or not .10*h*h <= count <= .22*h*h or not .05*h <= l-a-u <= .25*h
            or not .60*w <= l <= .68*w or not .31*h <= d <= .49*h
            or not .54*h <= e <= .75*h or abs(b+v/2-t-e/2) > .12*h):
        return False
    top, bottom = np.array_split(ink[b:b+v,a:a+u], 2)
    upper = np.nonzero(top)[1]
    lower = np.nonzero(bottom)[1]
    return bool(upper.size and lower.size and upper.mean()-lower.mean() > .22*u)


def _ticket_edge(frame, rows, badge, cost_text, *, strong=False):
    """Verify a weak OCR box on the dark right edge of the ticket.

    This never strips OCR labels or establishes the amount. Callers must
    still verify the original digit and obtain a clean full-page re-read.
    """
    x, y, w, h = badge.box
    local = [row for row in rows if len(row.get("box") or ()) == 4
             and x-h/2 <= row["box"][0]+row["box"][2]/2 <= x+w+h
             and y-h/2 <= row["box"][1]+row["box"][3]/2 <= y+1.5*h]
    if cost_text == "40江":
        # The full word runs beyond the ticket into the same dark border.
        # Reject a separate number, anything bright on that border, or any
        # other nearby box, even a weak one. The digit still needs two crops.
        if (len(local) != 1 or compact(local[0].get("text")) != cost_text
                or not .4 <= local[0].get("confidence", 1) < .70 or not _single_zero(frame, badge)):
            return False
        ax, ay, aw, ah = local[0]["box"]
        if not all(isinstance(v, (int, np.integer)) for v in (ax, ay, aw, ah)):
            return False
        overhang = ax + aw - (x + w)
        if (not .10*w <= ax-x <= .26*w or not w <= aw <= 1.2*w
                or not .20*h <= overhang <= .50*h or not .8*h <= ah <= 1.25*h
                or abs(ay+ah/2-y-h/2) > .15*h):
            return False
        edge = frame[y:y+h, x+w:x+w+overhang, :3]
        return edge.shape == (h, overhang, 3) and 95 <= int(edge.max()) <= 175
    if len(local) != 2 or not _single_zero(frame, badge):
        return False
    amount, edge = sorted(local, key=lambda v: v["box"][0])
    # Both OCR engines can produce a separate detection on the same dark
    # margin. Its box and the original combined label must agree.
    glyph = compact(edge.get("text"))
    word = compact(amount.get("text"))
    numeric = word == "40"
    score = amount.get("confidence", 0)
    if (word not in ("今0", "40") or cost_text != glyph+word or len(glyph) != 1
            or not 0 < edge.get("confidence", 1) < {"J":.25, "T":.50}.get(glyph,.40)
            or not (.50 <= score < .70 if numeric else .60 <= score <= 1)):
        return False
    # OCR sometimes assigns the icon to the amount and the dark margin to a
    # separate glyph. Unknown glyphs or a weak word need actual ticket ink.
    need_pair = (glyph not in ("J","T") if numeric else
                 glyph not in ("J","江") or score < .80)
    if need_pair and (not strong or not _ticket_pair(frame, badge)):
        return False
    ax, ay, aw, ah = amount["box"]
    ex, ey, ew, eh = edge["box"]
    if (not all(isinstance(v, (int, np.integer)) for v in (ex,ey,ew,eh))
            or not .1*w <= ax-x <= .28*w or not .7*w <= aw <= .9*w
            or not .75*h <= ah <= 1.1*h or abs(ay+ah/2-y-h/2) > .15*h
            or not x+.82*w <= ex < ax+aw <= x+w
            or not x+w < ex+ew <= x+w+.35*h or not .3*h <= ew <= .75*h
            or not .3*h <= eh <= .65*h or abs(ey+eh/2-y-h/2) > .18*h):
        return False
    patch = frame[ey:ey+eh,ex:ex+ew,:3]
    if patch.shape != (eh,ew,3) or not 95 <= int(patch.max()) <= 175:
        return False
    if numeric or need_pair:
        blue, green, red = cv2.split(patch.astype(np.int16))
        if not np.all((blue > green) & (green > red) & (blue-red >= 20)):
            return False
    return True


def loot_zero_review(frame, rows, directory, cost_text, *, direct=False, peak=template_peak, centers=timed_centers):
    """Locate one ticket pictogram joined to the card border. This permits re-reading only."""
    from ..screen_risk import risk_words, store_grid, PRICE_OR_CONFIRMATION, spend_text
    h, w = frame.shape[:2]
    if direct and (h != 720 or not re.fullmatch(r"[A今令]?0", cost_text or "")):
        return None
    short = h == 720 and (direct or bool(re.fullmatch(
        r"(?:[A今令4]?0[A-Za-z]{4,6}|[A-Za-z]{4,6}[A今令4]?0)", cost_text or "")))
    if (not (short or (h > 730 and (cost_text in ("40正", "4") or ticket_edge_label(cost_text))))
            or risk_words(rows) or store_grid(rows, frame=frame)
            or PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=frame))):
        return None
    try:
        art = peak(frame, directory, "promo_loot_card", (60,470,w-60,h-10), unique_above=.88)
        if not art or art.score < .96:
            return None
        cx, cy = art.center
        if not 120 <= cx <= w-130:
            return None
        if short:
            if not _short_loot_timer(frame, rows, art.center):
                return None
        elif not any(abs(x-cx) <= 4 for x in centers(frame)):
            return None
        area = (cx+22, cy-round(104*h/720), cx+round(102*h/720), cy-42)
        badge, icon = [peak(frame, directory, name, area, unique_above=.85)
                       for name in ("promo_loot_zero","promo_free_ticket")]
    except AmbiguousTemplate:
        return None
    if (not badge or badge.score < .91 or not icon or icon.score < .85
            or max(abs(a-b) for a,b in zip(badge.center, icon.center)) > 2):
        return None
    if short:
        return _short_badge_review(frame, rows, directory, art.center, badge, icon, cost_text, direct=direct)
    x,y,bw,bh = badge.box
    if (abs(x-cx-1.95*bh)>4 or abs(y-cy+4*bh)>5 or abs(bw-2*bh)>3):
        return None
    if ticket_edge_label(cost_text):
        strong = badge.score >= .93 and icon.score >= .925
        if cost_text.endswith("40") and not strong:
            return None
        if (art.score < .98 or badge.score < .92 or icon.score < (.91 if cost_text == "40江" else .92)
                or not _ticket_edge(frame, rows, badge, cost_text, strong=strong)):
            return None
        return (cx,cy), badge.box
    # A genuine 4 or 40 in the amount column can never enter the retry.
    hits = [row for row in rows if compact(row.get("text")) == cost_text and len(row.get("box", ())) == 4
            and abs(row["box"][0]-x-.2*bh) <= 4 and abs(row["box"][1]-y) <= 5]
    if len(hits)!=1 or not 0 < hits[0].get("confidence", 1) < (.80 if cost_text=="40正" else .30):
        return None
    _,_,rw,rh = hits[0]["box"]
    if not (bw <= rw <= bw+bh*.6 and .8*bh <= rh <= 1.3*bh):
        return None
    return (cx,cy), badge.box


def read_loot_zero(frame, box, read_line, *, split_edge=False):
    """Verify the original numeral alone, independently of the ticket and artwork."""
    from ..screen_risk import risk_words
    x,y,w,h = box
    roi = x+round(.52*w), y+round(.05*h), round(.35*w), round(.87*h)
    l,t,rw,rh = roi
    patch = frame[t:t+rh,l:l+rw,:3]
    if patch.shape != (rh,rw,3):
        return False
    mask = (patch.min(axis=2)>135).astype(np.uint8)
    contours, hierarchy = cv2.findContours(mask,cv2.RETR_CCOMP,cv2.CHAIN_APPROX_SIMPLE)
    # One centred outline with a tall, open centre. Reject split or merged digits.
    ids = [i for i,c in enumerate(contours) if cv2.contourArea(c) > 2]
    if len(ids)!=2 or hierarchy[0,ids[1],3] != ids[0]:
        return False
    a,b,c,d = cv2.boundingRect(contours[ids[0]])
    if (not .42*rw<=c<=.76*rw or not .58*rh<=d<=.90*rh or abs(a+c/2-rw/2)>2
            or abs(b+d/2-rh/2)>2 or cv2.boundingRect(contours[ids[1]])[3]<.5*rh):
        return False
    # Keep the full original ring with one pixel of side bearing. The
    # pictogram must not enter the same recognition line as the amount.
    if frame.shape[0] == 720:
        if a < 1 or a+c >= rw or b < 1 or b+d >= rh:
            return False
        roi = l+a-1, t+b-1, c+2, y+h-(t+b-1)
    def exact_zero(bounds):
        lines = read_line(bounds)
        return (len(lines)==1 and not risk_words(lines) and lines[0].get("text") == "0"
                and tuple(lines[0].get("box") or ()) == bounds and lines[0].get("confidence",0) >= .90)
    if split_edge:
        # Keep the original digit contour. Give the ring a vertical margin,
        # then tighten horizontally while retaining the whole visible outline.
        return (frame.shape[0] > 730 and a >= 2 and a+c <= rw-2
                and exact_zero((l,t-1,rw,rh+2)) and exact_zero((l+1,t-1,rw-2,rh+2)))
    return exact_zero(roi)


def loot_badge_ocr_frame(frame, box, *, split_edge=False):
    """De-alias the badge for a second full-page OCR. Original pixels gate the digit."""
    x,y,w,h = box
    l,t = max(0,x-round(.87*h)),max(0,y-round(.65*h))
    r,b = x+w+round(.65*h),y+h+round(1.09*h)
    result = frame.copy()
    if frame.shape[0] == 720:
        # Preserve the complete ticket, numeral and printed margin. Grayscale
        # separates the white ring from the coloured pictogram in page OCR.
        r = x+w+round(1.09*h)
        gray = cv2.cvtColor(frame[t:b,l:r], cv2.COLOR_BGR2GRAY)
        # Stretch the upper three quarters of the luminance range. Keep
        # antialiased white edges below saturation, with one fixed mapping
        # for both hosts. All screen-level vetoes also see the original.
        contrast = cv2.convertScaleAbs(cv2.subtract(gray, 64), alpha=255/191)
        result[t:b,l:r] = cv2.cvtColor(contrast, cv2.COLOR_GRAY2BGR)
        return result
    result[t:b,l:r] = cv2.GaussianBlur(frame[t:b,l:r], (3,3), .5 if split_edge else .6)
    return result


def locate_loot_tile_points(frame, rows, directory, *, diag=None, peak=template_peak, timers=timed_centers):
    """Locate unselected zero-cost Daily Car Loot cards as exact ``(cx, cy)`` points."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return []
    canvas_h, canvas_w = canvas.shape[:2]
    ratio = canvas_h / 720.0 if canvas_h > 730 else 1.0
    badge_thr = .85 if ratio > 1.0 else (.80 if layout.is_ultrawide else .88)
    cost_rx = 86 if ratio > 1.0 else 98
    dy = int(round(481 * ratio - 481)) if ratio > 1.0 else int(round(layout.y_to_canvas(481, "bottom") - 481))
    centers = list(timers(canvas))
    if isinstance(diag, dict):
        diag.update(centers=len(centers), card_hit=0, cost_text=None, zero_badge=0)

    def verified_badge(cx, cy, *, scale=ratio):
        rect = (cx + int(42 * scale), cy - int(96 * scale), cx + int(cost_rx * scale), cy - int(44 * scale))
        area = (cx + 22, cy - round(104 * scale), cx + round(102 * scale), cy - 42)
        try:
            matches = [peak(canvas, directory, name, area, unique_above=badge_thr)
                       for name in ("promo_free_ticket", "promo_loot_zero")]
        except AmbiguousTemplate:
            return False
        hits = [m for m in matches if m and m.score >= badge_thr]
        if len(hits) == 2 and max(abs(u-v) for u, v in zip(hits[0].center, hits[1].center)) > 4:
            return False
        badge = max(hits, key=lambda m: m.score, default=None)
        if badge:
            x, y, w, h = badge.box
            rect = (min(rect[0], x), min(rect[1], y-h), max(rect[2], x+w+h), max(rect[3], y+h))
        words = region(rows, rect, 0)
        separated = _notification_above_zero(canvas, words, badge, (cx, cy))
        if not separated and layout.is_ultrawide and scale != 1.0:
            separated = _notification_above_zero(canvas, words, badge, (cx, cy), card_scale=scale)
        if (not separated and (canvas_h > 730 or layout.is_ultrawide) and len(hits) == 2
                and min(m.score for m in hits) >= .90 and len(words) in (2, 3) and words[0][2] in ("0", "!")):
            try:
                art = peak(canvas, directory, "promo_loot_card",
                                    (60, 440 if layout.is_ultrawide else 470, canvas_w-60, canvas_h-10), unique_above=.88)
            except AmbiguousTemplate:
                return False
            if (art and art.score >= .96 and art.center == (cx, cy)
                    and abs(art.scale-badge.scale) <= .10):
                separated = _notification_above_zero(canvas, words, badge, (cx, cy), card_scale=art.scale)
        if separated:
            words = words[1:]
        margin = len(hits) == 2 and _card_margin(canvas, rows, directory, words, badge, (cx, cy))
        if margin:
            words = [min(words, key=lambda v: v[1])]
        cost_text = "".join(t for _, _, t in words)
        if isinstance(diag, dict):
            diag.update(card_hit=1, cost_text=cost_text, zero_badge=int(bool(badge)),
                        notification=int(separated), margin=int(margin))
        return bool(badge and is_zero_ticket_badge_text(cost_text))

    found = []
    sr = 1.25 if (canvas_h <= 730 and layout.is_ultrawide) else ratio
    for x in centers:
        if not 120 <= x <= canvas_w - 130:
            continue
        card_box = (x - int(62 * sr), 450 if (canvas_h <= 730 and layout.is_ultrawide) else int(505 * ratio),
                    x + int(62 * sr), min(canvas_h - 10, 680 if (canvas_h <= 730 and layout.is_ultrawide) else int(640 * ratio)))
        card_hit = peak(canvas, directory, "promo_loot_card", card_box)
        if not card_hit or card_hit.score < .88:
            continue
        cx, cy = card_hit.center
        card_scale = card_hit.scale if (canvas_h <= 730 and layout.is_ultrawide) else ratio
        if verified_badge(cx, cy, scale=card_scale):
            found.append((x if card_scale == 1.0 else cx, 570 + dy if card_scale == 1.0 else cy))
    if found:
        return found

    strip = (60, 440 if layout.is_ultrawide else 470, max(61, canvas_w - 60), max(471, canvas_h - 10))
    try:
        card_hit = peak(canvas, directory, "promo_loot_card", strip, unique_above=.88)
    except AmbiguousTemplate:
        return []
    if card_hit and card_hit.score >= .88:
        cx, cy = card_hit.center
        card_scale = card_hit.scale if (canvas_h <= 730 and layout.is_ultrawide) else ratio
        if 120 <= cx <= canvas_w - 130 and verified_badge(cx, cy, scale=card_scale):
            return [(cx, cy)]
    return []



def _numerator_conflict(frame, icon, count):
    """Veto a clipped 10/10 or an extra glyph. Colour never supplies a count.

    On both the gallery and detail headers, the lime numerator starts about
    one icon width to the right of the ticket. The slash and limit are white,
    and the green plus lies beyond the sampled strip.
    """
    x, y = icon
    layout = layout_of_frame(frame)
    # The matched icon center already belongs to the normalized canvas.
    top, bottom = max(0, y-19), min(layout.canvas_height, y+20)
    left, right = x+18, min(layout.canvas_width, x+79)
    patch = frame[top:bottom, left:right]
    if not patch.size:
        return False
    b, g, r = cv2.split(patch)
    green = (g > 150) & (b < 90) & (r > 110)
    # Keep a hollow zero as one connected glyph. Two separated tall
    # components can veto "0/10" but cannot turn it into "10/10".
    _, _, stats, _ = cv2.connectedComponentsWithStats(green.astype(np.uint8))
    glyphs = sum(2 <= w <= 23 and h >= 15 and area >= 28 for _, _, w, h, area in stats[1:])
    return glyphs >= 2 and count != 10


def ticket_prompt_reader(spec, images):
    """A verified event panel is close-only even when the top-up buttons have prices."""
    from dataclasses import replace
    from ..event_ticket_panel import read_ticket_panel
    from .common_pages import _icon
    from .evidence import PageRead

    def read(obs):
        base = spec.read(obs)
        if (not base or base.identity not in (("ticket_prompt_unconfirmed",), ("event_tickets_empty",)) or not images
                or not obs.complete or obs.ocr_reused or obs.reused_from is not None):
            return base
        panel = read_ticket_panel(obs.frame, obs.rows, images=images)
        if not panel or not panel.close_point:
            return base
        # A refill panel is also reachable manually. Bind its fresh meter to the
        # stable modal identity so a full/unknown meter cannot vote for a refusal.
        return PageRead(("ticket_panel", panel.close_point, panel.tickets),
                        dict(reason="event_tickets_empty", ticket_panel_verified=True, tickets=panel.tickets),
                        {"X": _icon("X", panel.close_point)})

    return replace(spec, read=read)


def positive_fuel(current, capacity):
    """The pass can enlarge any tank. Only the known overflow sentinel may exceed it."""
    return (type(current) is int and type(capacity) is int and capacity > 0
            and (0 < current <= capacity or current == 65536))
