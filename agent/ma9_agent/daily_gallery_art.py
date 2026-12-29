"""Daily event gallery artwork false-positive filters (strictly fail-closed)."""
from __future__ import annotations

import re

from .screen_evidence import Evidence, center, compact, confidence, only
from .screen_risk import (
    CRITICAL,
    PRICE_OR_CONFIRMATION,
    SPEND,
    auto_claim_footnote_rows,
    daily_loot_bg_risk_rows,
    dialog_conflict,
    event_menu_warning,
    garage_logo_rows,
    price_near,
    risk_words,
    spend_text,
)
from .viewport import capture_overlay, layout_of_frame

_LONE_GLYPH = frozenset({"¥", "￥", "$", "€", "£"})
_CLOCK_RE = re.compile(r"\d{2}天\d{2}小时|\d{2}小时\d{2}分")


def daily_tile_art_glyph_rows(rows, frame):
    """Drop a lone ultra-low-confidence (<0.25) currency glyph inside verified selected-tile art."""
    if frame is None or not hasattr(frame, "shape"):
        return rows
    marks = [r for r in rows if compact(r.get("text")) in _LONE_GLYPH and 0.0 < confidence(r, 1.0) < 0.25]
    if len(marks) != 1:
        return rows
    mark = marks[0]
    box = mark.get("box")
    mh, mw = frame.shape[:2]
    pt = center(box, max_width=mw, max_height=mh)
    if pt is None or box[2] > 64 or box[3] > 64 or price_near(rows, mark, frame=frame):
        return rows
    rest = [r for r in rows if r is not mark]
    if risk_words(rest) or event_menu_warning(frame, rows) or dialog_conflict(rows, frame):
        return rows
    from .currency_guard import is_forbidden_purchase_visual
    from .daily_event_screen import HUNT_TITLES
    from .mp_event_screen import _back_arrow
    from .mp_stats import parse_top_bar_currencies
    from .popup_vision import is_modal_top_bar_dimmed

    if (is_modal_top_bar_dimmed(frame, bgr=True)
            or is_forbidden_purchase_visual(frame, bgr=True)
            or not _back_arrow(frame)):
        return rows
    layout = layout_of_frame(frame)
    ev = Evidence.for_frame(rest, frame)
    controls = layout.bounds_ltrb_to_canvas((40, 620, 1240, 710), "stretch", v_anchor="bottom")
    enter = ev.unique(controls, {"进入"}, 0.90)
    if enter is None or ev.all_text.count("进入") != 1:
        return rows
    if not (abs(pt[0] - enter.x) <= 135 and mh - 320 <= pt[1] <= enter.y - 60):
        return rows
    if not any(label in ev.all_text for label in (*HUNT_TITLES, "精选奖励")):
        return rows
    balances = parse_top_bar_currencies(rest, frame=frame)
    if any(balances.get(key) is None for key in ("blue_tokens", "coins")):
        return rows
    clocks = [w for w in ev.region((0, mh - 320, mw, mh), 0.85) if _CLOCK_RE.fullmatch(w.text)]
    if len(clocks) < 2 or max(c.x for c in clocks) - min(c.x for c in clocks) < 120:
        return rows
    rest_spend = spend_text(rest, frame=frame)
    if any(rule.search(rest_spend) for rule in (PRICE_OR_CONFIRMATION, CRITICAL, SPEND)):
        return rows
    return rest


def filter_daily_gallery_rows(rows, frame):
    """Apply all verified daily-gallery art/footnote exclusions in order."""
    rows = garage_logo_rows(rows, frame)
    rows = daily_loot_bg_risk_rows(rows, frame)
    rows = auto_claim_footnote_rows(rows, frame)
    return daily_tile_art_glyph_rows(rows, frame)


def pulsed_detail_ticket_digit(patch, template, bounds) -> bool:
    """Confirm a detail Start ticket numeral during the bright lime-to-white button pulse."""
    import cv2

    a, b, r, d = bounds
    original, expected = patch[b:d, a:r], template[b:d, a:r]
    if original.size == 0 or int(original.max()) - int(original.min()) < 24:
        return False
    if cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED).item() < 0.985:
        return False
    pb, pg, pr = (patch[:, :, i].astype(float) for i in range(3))
    pulse_bg = (pb >= 18) & (pg >= 235) & (abs(pr - 195 - (pb - 18) * 60 / 237) <= 18)
    # Only a bright, neutralising lime pulse can soften the numeral edges.
    minimum = .97 if (pulse_bg & (pb >= 110)).mean() >= .45 else .98
    return bool(pulse_bg.mean() >= .45 and not ((pb > 155) & (pb - pr > 90)).any()
                and cv2.matchTemplate(original, expected, cv2.TM_CCOEFF_NORMED).item() >= minimum)




def ticket_start_bounds(layout):
    bounds = (972, 595, 1205, 692) if layout.is_ultrawide else (1030, 613, 1200, 689)
    return layout.bounds_ltrb_to_canvas(bounds, "right", v_anchor="bottom")


def ticket_start_scales(frame, layout, detail, uniform, *, single=False):
    """Measure additional X/Y scales from the anchored Start button surface."""
    if not (detail and layout.is_ultrawide):
        return uniform

    import cv2

    left, top, right, bottom = layout.bounds_ltrb_to_canvas((860, 564, 1255, 704), "right", v_anchor="bottom")
    patch = frame[top:bottom, left:right]
    if not patch.size:
        return uniform
    lime = cv2.inRange(patch, (0, 235, 175), (180, 255, 250))
    _, _, components, _ = cv2.connectedComponentsWithStats(lime)
    buttons = [
        (width, height) for x, y, width, height, area in components[1:]
        if (245 <= width <= 340 and 78 <= height <= 115 and area >= width * height * .80
            and x > 0 and y > 0 and 20 <= right - left - x - width <= 85 and y + height < bottom - top)
    ]
    if len(buttons) != 1:
        return uniform
    width, height = buttons[0]
    # Use the 720p Start button interior as the glyph scale reference.
    # Only geometry changes: the full template and its digit must still pass.
    # A pulse can light one extra antialiased column. Free starts still
    # require one independently measured prefix scale.
    widths = (int(width),) if single else (int(width), int(width) - 1)
    return uniform + tuple((w / 255, int(height) / 79) for w in widths)


def zero_ticket_cost(frame, rows: list[dict], directory: Path) -> bool:
    """Verify a lit lime ``开始 [ticket] 0`` button (e.g. Special Event Stage 1 free trial)."""
    import cv2

    from . import daily_event_screen as screen
    from .viewport import try_to_height_720p

    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    if screen.ticket_cost(canvas, directory, detail=True) is not None:
        return False
    btn_text = screen.text_in(rows, layout.bounds_ltrb_to_canvas((1030, 609, 1205, 688), "right", v_anchor="bottom"), 0.45)
    if re.search(r"[1-9]", btn_text):
        return False
    rx0, ry0, rx1, ry1 = ticket_start_bounds(layout)
    roi = canvas[ry0:ry1, rx0:rx1]
    matches = []
    uniform = screen._tall_scales(canvas)
    candidates = ticket_start_scales(canvas, layout, True, uniform, single=True)
    # A measured surface fixes the magnification independently of the numeral.
    for scale in candidates[len(uniform):] or uniform:
        sample = screen._scaled_template(directory, "start_one", scale)
        if sample is None:
            return False
        sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
        prefix = sample[:, :round(96 * sx)]
        if roi.shape[0] < prefix.shape[0] or roi.shape[1] < prefix.shape[1]:
            continue
        _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(roi, prefix, cv2.TM_CCOEFF_NORMED))
        if score >= 0.965:
            matches.append((sx, sy, rx0 + u, ry0 + v))
    if len(matches) != 1:
        return False
    sx, sy, x, y = matches[0]
    # Sample the digit at exactly the scale of the verified start prefix.
    # No partial crops. The PC masks and digit topology remain in 720p space.
    l, t, r, b = (round(value * axis) for value, axis in zip((99, 12, 120, 42), (sx, sy, sx, sy)))
    if (sx, sy) != (1.0, 1.0) and (x + r > rx1 or y + b > ry1):
        return False
    digit = canvas[y+t:y+b, x+l:x+r]
    if digit.shape != (b-t, r-l, 3):
        return False
    if (sx, sy) != (1.0, 1.0):
        digit = cv2.resize(digit, (21, 30), interpolation=cv2.INTER_AREA)
    lime_bg = (digit[:, :, 1] > 195) & (digit[:, :, 2] > 145) & (digit[:, :, 0] < 95)
    if float(lime_bg.mean()) < 0.45:
        return False
    dark = ((digit[:, :, 1] < 130) & (digit[:, :, 2] < 130)).astype("uint8")
    dark_px = int(dark.sum())
    if not (95 <= dark_px <= 245):
        return False
    rx, ry, rw, rh = cv2.boundingRect(dark)
    if not (10 <= rw <= 20 and 17 <= rh <= 28):
        return False
    contours, hierarchy = cv2.findContours(dark, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    if hierarchy is None:
        return False
    outer = 0
    holes = 0
    for idx, node in enumerate(hierarchy[0]):
        area = cv2.contourArea(contours[idx])
        if node[3] == -1:
            if area >= 25:
                outer += 1
        elif area >= 9:
            holes += 1
    return outer == 1 and holes == 1


def gallery_line(rows, first, minimum):
    """Join only touching fragments to the right of the anchor on its baseline."""
    x, y, w, h = first["box"]
    right, top, bottom = x+w, y, y+h
    parts = [first]
    for row in sorted((r for r in rows if len(r.get("box") or ()) == 4), key=lambda r: r["box"][0]):
        a, b, width, height = row["box"]
        if row is first or a <= x or abs(b+height/2-y-h/2) > .4*min(h, height):
            continue
        if not -.8*h <= a-right <= h or not .5*h <= height <= 1.6*h or confidence(row) < minimum:
            continue
        parts.append(row)
        right, top, bottom = max(right, a+width), min(top, b), max(bottom, b+height)
    return "".join(compact(r["text"]) for r in parts), (x, top, right-x, bottom-top), parts


def gallery_reward_caption(frame, rows, directory, read_line):
    """Verify one noninteractive reward sentence. This never identifies a playable event."""
    from .daily_event_screen import HUNT_PREFIX, gallery_ticket, region
    from .ocr_regions import verified_lines

    if not callable(read_line) or not any("币" in str(r.get("text", "")) for r in rows):
        return None
    if event_menu_warning(frame, rows) or dialog_conflict(rows, frame):
        return None
    layout = layout_of_frame(frame)
    left = layout.x_to_canvas(85, "left")
    first = only(r for r in rows if len(r.get("box") or ()) == 4 and abs(r["box"][0]-left) <= 22
                 and compact(r.get("text", "")).startswith("奖励") and confidence(r) >= .97)
    if not first:
        return None
    value, (x, y, w, h), parts = gallery_line(rows, first, .97)
    if not re.fullmatch("奖励:豪华车辆零件包、大量金币和蓝币[。.]?", value):
        return None
    # Leave every other original OCR row visible to the caller and the raw start guard.
    row = next(r for r in reversed(parts) if "币" in r["text"])
    if risk_words(r for r in rows if r is not row):
        return None
    x0, y0, x1, y1 = layout.bounds_ltrb_to_canvas((50, 342, 808, 445), "left", v_anchor="center")
    cover = capture_overlay(frame)
    if (not (x0 <= x and x+w <= x1 and y0 <= y+h/2 <= y1)
            or cover and cover[0] < x+w and cover[2] > x and cover[1] < y+h and cover[3] > y
            or not 21 <= h <= 42 or not 390 <= w <= 620 or not 12 <= w/h <= 24):
        return None

    def above(pattern, low, high):
        return sum(bool(re.fullmatch(pattern, gallery_line(rows, r, .85)[0]))
                   for r in rows if confidence(r) >= .85 and len(r.get("box") or ()) == 4
                   and abs(r["box"][0]-x) <= 18 and low*h <= y-r["box"][1] <= high*h) == 1

    featured = layout.bounds_ltrb_to_canvas((984, 152, 1262, 252), "right", v_anchor="center")
    # The auto-claim status is immediately above this heading on some layouts.
    labels = [text for _, _, text in region(rows, featured, .9)]
    if (not above(r"巅峰赛事:[A-Za-z0-9 .()'\-]+", 4.3, 8.3)
            or not above("寻车竞赛", 2.2, 4.0)
            or not above(r"规则:使用在" + HUNT_PREFIX + r"中收集的车辆比赛,.*", 1.4, 2.8)
            or labels.count("精选奖励") != 1 or not gallery_ticket(frame, directory)):
        return None

    fields = [(x, y, w, h), (x+1, y+1, w-2, h-2)]
    readings = verified_lines(read_line, fields)
    if not readings or any(compact(t).rstrip("。.") != value.rstrip("。.") for t in readings):
        return None
    return row
