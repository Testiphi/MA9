"""Evidence for ticketed solo events. The rotation never authorizes a car or a start."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from .ocr_regions import verified_lines
from .engine import event_runtime as events
from .vehicle_screen import card_region, event_card_boxes, normalize_vehicle_key as key, visible_card_boxes
from .vision import AmbiguousTemplate, best_template_peak
from .engine.semantic_catalog import catalog as semantics, screen_attribute as __getattr__
from .viewport import layout_of_frame, try_to_height_720p, template_scales

MACH = "Ford Mustang Mach-E1400"

from .engine.event_runtime import (
    GTR50, compact, region, text_in,
    vehicle_key, identify,
)
from .engine.gallery_semantics import (
    GRADES, _template, _tall_scales, _scaled_template, template_peak,
    match, image_folder, selected_loot, _live_loot_clock,
    selected_claim_tile, ticket_icon_roi, gallery_ticket, gallery_reward_caption, gallery,
    timed_centers, gallery_cards as _cards,
)
from .engine.daily_screen_recognizers import (
    _numerator_conflict, _unique_template_match, _ZERO_TICKET_FORBIDDEN_CHARS, is_zero_ticket_badge_text, _single_zero,
    _MARGIN_DIGEST, _card_margin, _printed_margin, _notification_above_zero,
    _short_loot_timer, _short_badge_review, ticket_edge_label, _ticket_pair,
    _ticket_edge, read_loot_zero, loot_badge_ocr_frame, positive_fuel,
    loot_zero_review as _review, locate_loot_tile_points as _locate,
)


def loot_zero_review(frame, rows, directory, cost_text, *, direct=False):
    return _review(frame, rows, directory, cost_text, direct=direct, peak=template_peak, centers=timed_centers)


def locate_loot_tile_points(frame, rows, directory, *, diag=None):
    return _locate(frame, rows, directory, diag=diag, peak=template_peak, timers=timed_centers)


def gallery_cards(frame, directory, kind):
    return _cards(frame, directory, kind, timers=timed_centers)


def overview_scale(rows, layout):
    """Locate the top-left panel by the baseline of a label, never by the value of the counter."""
    scales = template_scales(layout.canvas_height)
    if len(scales) == 1:
        return 1.
    band = layout.bounds_ltrb_to_canvas((40, 75, 602, round(192 * scales[-1])), "left", v_anchor="top")
    words = region(rows, band, .78)
    for anchor, pattern in ((110, "进程"), (141, r"[0-9.]+%"), (162, r"[>》]?\d{1,3}/\d{2,4}条件")):
        lines = [y for y, x, text in words if re.fullmatch(pattern, text)
                 and (x < 200 if anchor < 162 else x >= 180)]
        if len(lines) == 1:
            return min(scales, key=lambda scale: abs(anchor * scale - lines[0]))
    return 1.


def overview_area(rows, layout, rect):
    sc = overview_scale(rows, layout)
    return layout.bounds_ltrb_to_canvas(tuple(round(v * sc) for v in rect), "left", v_anchor="top")


@lru_cache(maxsize=4)
def catalog(root, data_root=None):
    rows = json.loads((Path(root)/"data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
    return events.VehicleCatalog(rows, root, data_root or root)


def _hunt_heading_line(words):
    """Read a single visual baseline left-to-right. Adjacent boxes may share one glyph."""
    words = sorted(words, key=lambda w: w.x-w.width/2)
    if len(words) >= 2:
        a, b = words[:2]
        overlap = (a.x+a.width/2) - (b.x-b.width/2)
        # Two independently recognised boxes can both cover the first
        # Latin letter. No missing letter or partial car name is inferred.
        if (re.fullmatch(semantics().hunt_prefix + r":[A-Z]", a.text) and b.text.startswith(a.text[-1])
                and not b.text.startswith(a.text[-1]*2) and min(a.score, b.score) >= .9
                and .35*min(a.height, b.height) <= overlap <= min(a.height, b.height)):
            return a.text.removesuffix(b.text[0]) + "".join(w.text for w in words[1:])
    return "".join(w.text for w in words)


def _single_hunt_line(rows, vehicles, frame, rect):
    from .screen_evidence import Evidence

    words = list(Evidence.for_frame(rows, frame).region(rect, .70))
    if not 2 <= len(words) <= 8 or any(w.score < .8 for w in words):
        return None
    if max(w.y for w in words)-min(w.y for w in words) > min(12, .4*min(w.height for w in words)):
        return None
    match = re.fullmatch(semantics().hunt_prefix + r":?([^\u3400-\u9fff]+)", _hunt_heading_line(words))
    return identify(match[1], vehicles) if match else None


def _wrapped_hunt(rows, vehicles, frame, rect, height):
    """A wrapped gallery heading may straddle the fixed title/body boundary."""
    from .screen_evidence import Evidence

    left, top, right, bottom = rect
    area = left, top, right, (bottom + 72 if height <= 730 else round(bottom * max(template_scales(height))))
    words = sorted(Evidence.for_frame(rows, frame).region(area, .70), key=lambda w: w.y)
    if not words or words[0].y >= bottom:
        return None
    lines = []
    for w in words:
        if not lines or w.y - lines[-1][0].y > min(12, .4*min(w.height, lines[-1][0].height)):
            lines.append([])
        lines[-1].append(w)
    if len(lines) != 2:
        return None
    lines = [sorted(line, key=lambda w: w.x - w.width/2) for line in lines]
    head, tail = (line[0] for line in lines)
    if (not .7*head.height <= tail.y-head.y <= 1.55*head.height
            or abs((head.x-head.width/2)-(tail.x-tail.width/2)) > .55*head.height
            or any(w.score < .8 or not .7*head.height <= w.height <= 1.55*head.height for w in words)):
        return None
    first, second = map(_hunt_heading_line, lines)
    match = re.fullmatch(semantics().hunt_prefix + r":?((?:.*[A-Za-z0-9])?)", first)
    if not match or re.search(r"[\u3400-\u9fff]", match[1]+second):
        return None
    return identify(match[1]+second, vehicles)


def event_heading_bounds(layout, gallery):
    return layout.bounds_ltrb_to_canvas(
        (50, 192, 810, 278) if gallery else (37, 118, 978, 171), "left", v_anchor="top"
    )


def event_title(rows, vehicles, gallery=False, *, frame=None):
    layout = layout_of_frame(frame)
    rect = event_heading_bounds(layout, gallery)
    title = text_in(rows, rect)
    rules = semantics()
    if title in rules.cup_titles:
        return title[0]
    if frame is not None and any(prefix in title for prefix in rules.hunt_titles):
        heading = _single_hunt_line(rows, vehicles, frame, rect)
        if heading:
            return heading
    if gallery and (layout.canvas_height > 730 or layout.is_ultrawide or title.rstrip(":") in rules.hunt_titles):
        wrapped = _wrapped_hunt(rows, vehicles, frame, rect, layout.canvas_height)
        if wrapped:
            return wrapped
    match = re.fullmatch(rules.hunt_prefix + r":?(.+)", title)
    if not match or re.search(r"[\u3400-\u9fff]", match[1]):
        return None
    car = identify(match[1], vehicles)
    if gallery and not car:
        captions = (
            compact(
                text_in(rows, layout.bounds_ltrb_to_canvas((x, 360, x + 125, 413), "right", v_anchor="center")),
            ) for x in (857, 990))
        return events.corroborated_heading(match[1], captions, vehicles)
    return car


@dataclass(frozen=True)
class Goal:
    car: str
    done: int
    total: int
    tokens: int

    @property
    def pending(self):
        return self.done < self.total


def rotation(grade, goals):
    if grade not in tuple(GRADES) or len(goals) != 3:
        return None
    hits = []
    for group in semantics().rotations:
        track, *models = group[GRADES.index(grade)]
        if sum(bool(model) for model in models) >= 2 and all(
                not model or model == goal.car for model, goal in zip(models, goals)):
            hits.append(track)
    return hits[0] if len(hits) == 1 else None


def fraction(rows, rect, maximum=None, minimum=.70):
    values = set()
    for _, _, text in region(rows, rect, minimum):
        match = re.fullmatch(r"[:：]?(\d{1,2})/(\d{1,2})[+十]?", text)
        if match:
            values.add((int(match[1]), int(match[2])))
    if len(values) == 1:
        a, b = values.pop()
        if 0 <= a <= b and b and (maximum is None or b == maximum):
            return a, b
    return None


def button(rows, text, rect, *, frame=None):
    """One exact, well-formed label. A broken duplicate must never break a tie."""
    from .screen_evidence import center, confidence, only
    from .viewport import ocr_bounds_for_frame

    left, top, right, bottom = rect
    width, height = ocr_bounds_for_frame(frame) if frame is not None else (max(1280, right), max(720, bottom))
    points = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str) or row["text"].strip() != text:
            continue
        score = confidence(row)
        point = center(row.get("box"), max_width=width, max_height=height)
        if point is None or score < 0:
            return None
        x, y = point
        if score >= .82 and left < x < right and top < y < bottom:
            points.append((round(x), round(y)))
    return only(points)


def ranked_reward_labels(rows, layout=None, *, closed=False, read_line=None):
    """Exclude only the token captions paired with counts in a ranking table."""
    if not closed:
        rx0, ry0, rx1, ry1 = layout.bounds_ltrb_to_canvas((1000, 261, 1070, 602), "right", v_anchor="center")
        if layout.is_ultrawide:
            sl, _, sr, _ = layout.bounds_ltrb_to_canvas((1000, 261, 1070, 602), "stretch", v_anchor="center")
            rx0, rx1 = min(rx0, sl - 12), max(rx1, sr)

    def coin_caption(y):
        left, right = (layout.x_to_canvas(x, "right") for x in (675, 840))
        labels = region(rows, (left, y+5, right, y+33), .70)
        if len(labels) != 1:
            return False
        cy, x, label = labels[0]
        if label == "金币":
            return True
        if not read_line or not re.fullmatch("金[一-龥]", label) or abs(x-left-9) > 6:
            return False
        # The bottom fade can obscure the last two strokes. Use two tight
        # crops centred on the printed label, not fuzzy whole-screen text.
        cx, cy = round(left+33), int(cy)
        fields = [(cx-half, cy-11, 2*half-1, 23) for half in (22, 23)]
        return verified_lines(read_line, fields) == ("金币", "金币")

    def tall_row(y):
        # A scrolling table fills the space between the fixed tabs and
        # footer. A partial row must still prove its tier and both columns.
        if not layout.is_tall or not 261 < y < layout.y_to_canvas(602, "bottom"):
            return False
        def field(x0, x1, y0, y1, anchor, minimum=.8):
            left, right = (layout.x_to_canvas(x, anchor) for x in (x0, x1))
            return text_in(rows, (left, y+y0, right, y+y1), minimum)
        return (re.fullmatch(r"前(?:[1-9]\d?|100)%", field(59, 245, -49, -5, "left"))
                and re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){1,2}", field(675, 856, -30, 4, "right"))
                and coin_caption(y)
                and text_in(rows, layout.bounds_ltrb_to_canvas((58, 625, 321, 711), "left",
                                                               v_anchor="bottom"), .85) == "排行榜"
                and text_in(rows, layout.bounds_ltrb_to_canvas((954, 164, 1226, 233), "right",
                                                               v_anchor="top"), .85) == "排名奖励")

    def label(row):
        if compact(row["text"]) != "蓝币":
            return False
        x, y, w, h = row["box"]
        if closed:
            # Completed special events can put tokens before the coins.
            return (18 <= w <= 65 and 10 <= h <= 38 and 254 < y+h/2 < 612
                    and min(abs(x-683), abs(x-1013)) < 14
                    and re.fullmatch(r"\d{1,4}枚", text_in(rows, (x-9, y-29, x+123, y+5), .80)))
        if not (rx0 < x+w/2 < rx1 and 0 < w < 65 and 0 < h < 40):
            return False
        words = region(rows, (rx0-6, y-30, rx1+20, y+5))
        if ry0 < y < ry1:
            return any(re.fullmatch(r"\d{1,3}枚", t) for _, _, t in words)
        return (18 <= w and 10 <= h and row.get("confidence", 0) >= .85 and len(words) == 1
                and len(region(rows, (rx0, y+5, rx1, y+34), .50)) == 1
                and abs(x-words[0][1]) <= 6 and re.fullmatch(r"[1-9]\d{0,2}枚", words[0][2])
                and text_in(rows, (rx0-6, y-30, rx1+20, y+5), .90) == words[0][2] and tall_row(y))

    return [row for row in rows if not label(row)]


def solo_hub_button(frame, rows, text, title):
    """Shared Cup / Car Hunt entry evidence. Authorizing a start needs a separate check."""
    if title and "单人奖励" in text:
        rect = layout_of_frame(frame).bounds_ltrb_to_canvas((965, 615, 1228, 706), "right", v_anchor="bottom")
        return button(rows, "比赛", rect, frame=frame)


def dark_art_patch(frame, box):
    """The disputed area must remain dark and free of sharp lettering on every read."""
    if (not isinstance(box, (tuple, list)) or len(box) != 4
            or any(type(n) is not int for n in box)):
        return False
    x, y, w, h = box
    height, width = frame.shape[:2]
    # Keep all ticket, wallet, carousel and action bands outside the review.
    if (not 12 <= h <= 46 or not 10 <= w <= h * 1.5 or x < 8 or x + w + 8 > width
            or y < height * .32 or y + h > height - 312):
        return False
    patch = frame[y-6:y+h+6, x-6:x+w+6]
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    return (patch.max() < 100 and gray.max() < 40 and gray.std() < 8
            and cv2.absdiff(gray[:-1], gray[1:]).max() < 16
            and cv2.absdiff(gray[:, :-1], gray[:, 1:]).max() < 16)


def disputed_background_amount(frame, rows):
    """Only identify a reason to wait. No row from this frame can authorize input."""
    from .screen_evidence import compact, confidence, only
    from .screen_risk import price_near, risk_words
    cues = risk_words(rows)
    if len(cues) != 1 or not re.fullmatch(r"0[元円]", cues[0]):
        return None
    mark = only(w for w in rows if cues[0] in compact(w.get("text")))
    if mark is None or not 0 < confidence(mark, 1.) < .45:
        return None
    text = compact(mark["text"])
    # Bare prices, numeric amounts and ordinary width labels remain hard vetoes.
    prefix = text[:-len(cues[0])]
    if (not text.endswith(cues[0])
            or not re.fullmatch(r"0+[\u4e00-\u9fff]+", prefix)
            or re.search(r"免费|限时|首充|特惠|折扣|立减|礼包|首付|首月|首购|优惠|活动", prefix)
            or not dark_art_patch(frame, mark.get("box"))
            or price_near(rows, mark, frame=frame)):
        return None
    return mark


def selected_zero_gallery(frame, words, images):
    """Independent positive evidence to bind passive rechecks to the same zero-ticket card."""
    from .mp_event_screen import _back_arrow
    from .screen_evidence import Evidence
    from .screen_risk import dialog_conflict, event_menu_warning
    rows = Evidence.for_frame(words, frame)
    text = rows.all_text
    if ("每日车辆战利品活动规则" not in text or text.count("进入") != 1
            or re.search("领取|精选奖励|俱乐部奖励|已结束|过期|已关闭|已截止", text)
            or event_menu_warning(frame, words) or dialog_conflict(words, frame)
            or not _back_arrow(frame)):
        return None
    badge = selected_loot(frame, text, images, minimum=.95)
    if badge and _live_loot_clock(rows, badge):
        return badge
    return None


def dimmed_guide_token(frame, rows, directory):
    """A small isolated glyph wholly inside the dimmed orange diamond. Recheck only."""
    from .screen_risk import isolated_symbols, weak_receipt_symbol
    from .vision import match_template

    if not weak_receipt_symbol(frame, rows):
        return None
    mark, = isolated_symbols(frame, rows)
    if mark["text"].strip() != "€" or not 0 < mark.get("confidence", 1) < .4:
        return None
    rect = layout_of_frame(frame).roi_xywh_to_canvas((467, 4, 79, 52), "right", v_anchor="top")
    ok, _, box = match_template(
        frame, directory.parent, "daily_events/guide_orange.png", rect, .975, unique=True,
        digest="7041374f61d586511b992fb1096a39e540a1fca4057647753415ab1ef5f84514")
    if not ok:
        return None
    x, y, w, h = box
    l, t, bw, bh = mark["box"]
    if (not 6 <= min(bw, bh) <= max(bw, bh) <= .58*w
            or abs(l+bw/2-x-w/2) > 4 or abs(t+bh/2-y-h/2) > 4):
        return None
    # The dimmed fill and negative space both matter. Correlation alone tolerates a recolour.
    crop = frame[y:y+h, x:x+w]
    orange = cv2.inRange(crop, (0, 32, 54), (16, 56, 85))
    if .29 <= cv2.countNonZero(orange) / (w*h) <= .5 and crop.max() < 94:
        return mark


def solo_panel(rows, layout):
    rect = layout.bounds_ltrb_to_canvas((660, 155, 1235, 238), "right")
    return "单人奖励" in text_in(rows, rect, .72)


def cup_loading_city(frame, rows, directory, grade):
    """Disambiguate 城市穿梭 only on a cup load with both Osaka landmarks."""
    canvas, layout = try_to_height_720p(frame)
    if grade not in tuple(GRADES) or canvas is None:
        return None
    if (text_in(rows, layout.bounds_ltrb_to_canvas((405, 80, 590, 230), "center", v_anchor="top"), .80) != "限时赛事"
            or text_in(rows, layout.bounds_ltrb_to_canvas((405, 230, 687, 290), "center", v_anchor="top"), .85) != grade + "级杯"
            or text_in(rows, layout.bounds_ltrb_to_canvas((405, 290, 917, 355), "center", v_anchor="top"), .80) != "城市穿梭"):
        return None
    def landmark(name, rect):
        area = layout.bounds_ltrb_to_canvas(rect, "center", v_anchor="center")
        return match(canvas, directory, name, area, .97, fixed_centers=True)

    if (landmark("osaka_top", (1006, 70, 1162, 171))
            and landmark("osaka_base", (925, 330, 1075, 429))):
        return "樱花港"
    if (landmark("osaka_bridge", (637, 208, 768, 326))
            and landmark("osaka_tower", (906, 149, 1064, 263))):
        return "樱花港"
    return None


def fenyr_nameplate(frame, directory, point, template_name):
    """Match both printed lines independently of the large blueprint image."""
    x, y = point
    template = _template(directory, template_name)
    for top, bottom, score in ((116, 134, .975), (138, 151, .95)):
        title = template[top:bottom, 1:119]
        patch = frame[y-77+top:y-77+bottom, x-59:x+59]
        if (patch.shape != title.shape or cv2.absdiff(patch, title).mean() > 12
                or cv2.matchTemplate(patch, title, cv2.TM_CCOEFF_NORMED)[0, 0] < score):
            return False
    return True


def clipped_ford_plate(frame, directory, x, y):
    """Require the visible artwork, Ford badge and both lines at one alignment."""
    canvas, _ = try_to_height_720p(frame)
    if canvas is None:
        return None
    canvas_w = canvas.shape[1]
    if not canvas_w - 116 <= x <= canvas_w - 60:
        return None
    source = _template(directory, "ford_gt_cny")
    for left in range(x-7, x-2):
        width = canvas_w - left
        if not 63 <= width < source.shape[1]:
            continue
        patch = canvas[y-134:y+20, left:]
        template = source[:, :width]
        if patch.shape != template.shape:
            continue
        for start, end, threshold in ((0, 116, .965), (116, 133, .95), (134, 154, .895)):
            a, b = patch[start:end], template[start:end]
            if (cv2.absdiff(a, b).mean() > 15
                    or cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] < threshold):
                break
        else:
            return left, y


def _ticket_digit(frame, patch, template, bounds, *, padded=None, detail=False, hub=False):
    """Keep the original pixel gate. A cast screen also needs two shape proofs.

    Projection can change both the channel ceiling and edge sharpness. Only a
    measured display cast permits a second comparison at the SAME position.
    Never search for a different numeral inside a matched ticket.
    """
    from .daily_gallery_art import pulsed_detail_ticket_digit
    from .vision import align_control_prefix, control_pixels
    a, b, r, d = bounds
    original = patch[b:d, a:r]
    expected = template[b:d, a:r]
    diff = cv2.absdiff(original, expected).mean()
    if diff < 11 or (detail and pulsed_detail_ticket_digit(patch, template, bounds)) or (hub and layout_of_frame(frame).is_ultrawide and diff < 22 and cv2.matchTemplate(original, expected, cv2.TM_CCOEFF_NORMED).item() >= .90):
        return True
    corrected = control_pixels(frame, patch)
    if corrected is patch or cv2.matchTemplate(original, expected, cv2.TM_CCOEFF_NORMED).item() < .96:
        return False
    def confirmed(aligned):
        digit = aligned[b:d, a:r]
        return (cv2.matchTemplate(aligned, template, cv2.TM_CCOEFF_NORMED).item() >= .985
                and cv2.matchTemplate(digit, expected, cv2.TM_CCOEFF_NORMED).item() >= .98
                and cv2.absdiff(digit, expected).mean() < 11)

    if confirmed(cv2.GaussianBlur(corrected, (3, 3), .60)):
        return True
    if padded is None:
        return False
    # A virtual display may sample between source pixels. Estimate the offset
    # from the fixed print, then test the unknown numeral at that same offset.
    aligned = align_control_prefix(control_pixels(frame, padded), template, a)
    return aligned is not None and confirmed(aligned)


def ticket_cost(frame, directory, detail=False):
    from .daily_gallery_art import ticket_start_bounds, ticket_start_scales
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    area = (
        ticket_start_bounds(layout)
        if detail
        else layout.bounds_ltrb_to_canvas((214, 160, 410 if layout.is_ultrawide else 345, 240 if layout.is_ultrawide else 220), "left", v_anchor="top")
    )
    prefix = "start_" if detail else "cost_"
    tall = canvas.shape[0] > 730
    if tall and not detail:
        area = layout.bounds_ltrb_to_canvas((214, 160, 345, round(220 * canvas.shape[0]/720)), "left", v_anchor="top")
    l, top, right, bottom = area
    found, crop = set(), canvas[top:bottom, l:right]
    scales = ticket_start_scales(canvas, layout, detail, _tall_scales(canvas))
    for n, name in enumerate(("one", "two"), 1):
        variants = [prefix + name]
        if tall and (directory / (prefix + name + "_tablet.png")).is_file():
            variants.append(prefix + name + "_tablet")
        for variant in variants:
            for scale in scales:
                template = _scaled_template(directory, variant, scale)
                h, w = template.shape[:2]
                if h > crop.shape[0] or w > crop.shape[1]:
                    continue
                _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(crop, template, cv2.TM_CCOEFF_NORMED))
                if score < (.978 if detail else .955):
                    continue
                box = (99, 12, 118, 42) if detail else (32, 5, 49, 30)
                sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
                a, b, r, d = (round(v * axis) for v, axis in zip(box, (sx, sy, sx, sy)))
                padded = (crop[y-1:y+h+1, x-1:x+w+1] if (tall or layout.is_ultrawide) and x and y else None)
                if _ticket_digit(canvas, crop[y:y+h, x:x+w], template, (a, b, r, d), padded=padded, detail=detail, hub=not detail):
                    found.add(n)
    return found.pop() if len(found) == 1 else None


def _meter_plus(frame, rows, rect, token):
    """A trailing OCR dash is only admissible at a separately located green plus."""
    y, x, text = token
    words = region(rows, rect, 0)
    if any(t not in (text, "+", "A", "今", "令") for _, _, t in words):
        return False
    plus = [(cy, cx) for cy, cx, t in region(rows, rect, .70)
            if t == "+" and abs(cy - y) <= 5 and 50 <= cx - x <= 105]
    if len(plus) != 1:
        return False
    cy, left = plus[0]
    candidates = [row["box"] for row in rows if compact(row.get("text", "")) == "+"
                  and len(row.get("box", ())) == 4 and row["box"][0] == left
                  and row["box"][1] + row["box"][3] / 2 == cy]
    if len(candidates) != 1:
        return False
    return _green_cross(frame, candidates[0])


def _green_cross(frame, box):
    l, t, w, h = map(int, box)
    if not (12 <= w <= 45 and 12 <= h <= 38):
        return False
    patch = frame[t:t+h, l:l+w]
    if patch.shape[:2] != (h, w):
        return False
    b, g, r = cv2.split(patch)
    bright = (g > 175) & (r > 125) & (b < 100)
    # Require a thin cross through the middle, not a minus sign or filled button.
    xs = np.flatnonzero(bright.sum(axis=0) >= h * .70)
    ys = np.flatnonzero(bright.sum(axis=1) >= w * .55)
    return bool(1 <= xs.size <= 5 and 1 <= ys.size <= 5 and
                abs(xs.mean() - w/2) <= 4 and abs(ys.mean() - h/2) <= 4 and
                bright.mean() < .35)


def _confirm_meter(layout, rect, token, reread, *, require_plus):
    raw = re.fullmatch(r"[A今令]?(10|[0-9])/10-", token[2])
    if not raw:
        return None
    allowed = (raw[1]+"/10+",) if require_plus else (raw[1]+"/10", raw[1]+"/10+")
    scans = [(1054, 74, 200, 84)]
    if require_plus:
        scans.append((1060, 58, 203, 104))
    for roi in scans:
        local = reread(layout.roi_xywh_to_canvas(roi, "right", v_anchor="top"))
        confirmed = [(x, y) for y, x, t in region(local, rect, .97 if require_plus else .90)
                     if t in allowed and abs(y - token[0]) <= 6 and abs(x - token[1]) <= 12]
        if (len(confirmed) != 1 or any(compact(r["text"]) not in (*allowed, "A", "令", "今", "+")
                                        for r in local)
                or sum(any(c.isdigit() for c in r["text"]) for r in local) != 1):
            return None
    return int(raw[1])


def meter_fields(frame, icon):
    """Find the one green plus beside a verified ticket. Both ROIs are read-only."""
    x, y = icon
    patch = frame[max(0, y-26):y+27, x+76:x+174]
    if not patch.size:
        return None
    b, g, r = cv2.split(patch)
    mask = ((g > 175) & (r > 125) & (b < 100)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    hits = []
    for u, v, width, height, pixels in stats[1:]:
        if not (15 <= width <= 38 and 15 <= height <= 38 and abs(width-height) <= 4 and pixels >= 40):
            continue
        left, top = int(x + 76 + u), int(max(0, y-26) + v)
        if _green_cross(frame, (left, top, width, height)):
            hits.append((left+int(width)//2, top+int(height)//2, int(height)))
    if len(hits) != 1:
        return None
    cx, cy, h = hits[0]
    # The cross is about 20px tall at reference scale. Derive both limits
    # from measured pixels, including the intermediate tablet UI scale.
    scale = h / 20
    if abs(cy-y) > 6 or not 93 <= (cx-x)/scale <= 134:
        return None
    fields = []
    for start, end, padding in ((20, 14, 16), (22, -13, 14)):
        left, right, dy = x + round(start*scale), cx + round(end*scale), round(padding*scale)
        if left >= right or right > frame.shape[1] or cy < dy or cy+dy > frame.shape[0]:
            return None
        fields.append((left, cy-dy, right-left, 2*dy))
    return tuple(fields)


def _ticket_icon_padding(canvas, icon, fields, row):
    """Prove OCR padding stops in the black gutter before the first lime digit."""
    x, y = icon
    bx, by, w, h = row["box"]
    left, top, width, height = fields[0]
    end = bx + w
    if (compact(row["text"]) != "4" or not 0 <= row.get("confidence", -1) < .5
            or not 34 <= w <= 44 or not 33 <= h <= 44
            or abs(bx+w/2-x) > 4 or abs(by+h/2-y) > 5
            or not left < end <= left+6 or x < 18 or y < 19):
        return False
    # The detected white A, a dark separator (including the OCR overhang)
    # and an independent green glyph must all exist. Never absorb a digit
    # touching the numerator. Both original field reads remain mandatory.
    glyph = canvas[y-19:y+20, x-18:x+18]
    white = (glyph.min(axis=2) > 180).astype("uint8")
    stats = cv2.connectedComponentsWithStats(white)[2][1:]
    if sum(25 <= cw <= 36 and 27 <= ch <= 39 and area >= 260 for _, _, cw, ch, area in stats) != 1:
        return False
    _, inner_top, _, inner_h = fields[1]
    gap = canvas[inner_top:inner_top+inner_h, left:end+1]
    if not gap.size or gap.max() >= 100:
        return False
    b, g, r = cv2.split(canvas[top:top+height, end+1:left+min(28, width)])
    return int(((g > 165) & (b < 90) & (r > 110)).sum()) >= 50


def _split_denominator_confirmed(canvas, icon, fields, rows, read_line, reread):
    """Confirm a 2..10 meter when background art splits only the white '/10' suffix."""
    if reread is None or read_line is None:
        return None
    x, y = icon
    full_x, full_y, full_w, full_h = fields[0]
    bare_x, _, bare_w, _ = fields[1]
    numerators = []
    suffix = []
    for row in rows:
        t = compact(row["text"])
        bx, by, w, h = row["box"]
        if not t:
            continue
        if (bx + w <= full_x and abs(bx + w / 2 - x) <= 4 and abs(by + h / 2 - y) <= 5
                and 12 <= w <= 44 and 12 <= h <= 44 and re.fullmatch("[0-9]", t)):
            continue
        m = re.fullmatch(r"[A今令]?(10|[2-9])", t)
        if m and full_x - 2 <= bx <= full_x + 24 and row.get("confidence", 0) >= .90 and abs(by + h / 2 - y) <= 6:
            numerators.append((bx, bx + w, int(m[1])))
        else:
            suffix.append((bx, by, w, h, t))
    if len(numerators) != 1 or not suffix:
        return None
    num_l, num_r, count = numerators[0]
    cleaned = []
    for idx, (bx, by, w, h, t) in enumerate(sorted(suffix)):
        # When count == 10, a second detector box '0/10' can share the trailing '0' of '10'.
        min_x = num_r - 8
        if idx == 0 and count == 10 and t.startswith("0/") and (num_l + num_r) / 2 - 3 <= bx <= num_r:
            t = t[1:]
            min_x = int((num_l + num_r) / 2) - 3
        if bx < min_x or by < full_y - 4 or by + h > full_y + full_h + 4:
            return None
        if not re.fullmatch(r"[/10+\-]+", t):
            return None
        if "-" in t and bx + w > bare_x + bare_w + 4:
            return None
        cleaned.append(t.replace("-", ""))
    joined = "".join(cleaned)
    it = iter("/10+")
    if not joined or not all(ch in it for ch in joined):
        return None
    if _numerator_conflict(canvas, icon, count):
        return None
    if verified_lines(read_line, fields) != (f"{count}/10+", f"{count}/10"):
        return None
    bare_det = [compact(r["text"]) for r in reread(fields[1]) if r.get("confidence", 0) >= .95]
    return count if bare_det == [f"{count}/10"] else None


def _verify_meter_field(canvas, icon, rows, read_line, reread=None):
    fields = meter_fields(canvas, icon)
    if not fields:
        return None
    x, y = icon
    # An A-shaped white icon sometimes produces a standalone digit. Separate
    # boxes by their physical extent, never by low confidence or OCR value.
    # A number touching the actual field remains a veto at any confidence.
    parts = []
    failed_strict = False
    for row in rows:
        t = compact(row["text"])
        bx, by, w, h = row["box"]
        if not re.search(r"[0-9/]", t):
            continue
        if len(rows) == 2 and _ticket_icon_padding(canvas, icon, fields, row):
            continue
        from .daily_start_label import is_ticket_icon_noise
        if is_ticket_icon_noise(icon, fields, row, t):
            continue
        if row.get("confidence", 0) < .90 or abs(by+h/2-y) > 6:
            failed_strict = True
            break
        parts.append((bx, t))
    uw = layout_of_frame(canvas).is_ultrawide
    if failed_strict or len(parts) not in (1, 2):
        res = _split_denominator_confirmed(canvas, icon, fields, rows, read_line, reread)
        if res is not None or not uw:
            return res
    parts.sort()
    split_ok = len(parts) != 2 or (parts[0][1].count("/") + parts[1][1].count("/") == 1
                                   and (parts[0][1].endswith("/") or parts[1][1].startswith("/"))
                                   and 12 <= parts[1][0]-parts[0][0] <= 75)
    native = None if (failed_strict or not split_ok) else re.fullmatch(r"[A今令]?(10|[2-9])/10[+]?", "".join(t for _, t in parts))
    if not native:
        r0, r1 = (read_line(fields[0]), read_line(fields[1])) if uw else ((), ())
        b_t = compact(r1[0].get("text", "")) if len(r1) == 1 and tuple(r1[0].get("box") or ()) == fields[1] and r1[0].get("confidence", 0) >= .97 else ""
        f_t = compact(r0[0].get("text", "")) if len(r0) == 1 and tuple(r0[0].get("box") or ()) == fields[0] and r0[0].get("confidence", 0) >= .93 else ""
        m = re.fullmatch(r"(10|[0-9])/10", b_t)
        from .daily_start_label import is_ticket_icon_noise
        clean_rows = [r for r in rows if re.search(r"[0-9/]", compact(r["text"])) and not (len(rows) == 2 and _ticket_icon_padding(canvas, icon, fields, r)) and not is_ticket_icon_noise(icon, fields, r, compact(r["text"]))]
        all_ok = clean_rows and all(r.get("confidence", 0) >= .85 and compact(r["text"]) in b_t for r in clean_rows)
        return int(m[1]) if m and f_t in (b_t + "+", b_t + "十") and not _numerator_conflict(canvas, icon, int(m[1])) and all_ok else None
    count = int(native[1])
    lines = verified_lines(read_line, fields)
    return None if _numerator_conflict(canvas, icon, count) else (count if lines in ((f"{count}/10+", f"{count}/10"), (f"{count}/10十", f"{count}/10")) else None)


def clipped_gallery_meter_box(frame, rows, directory, read_line):
    """Stationary evidence for browsing card bodies only. Never supplies a count.

    Occasionally detection begins between the 1 and 0 in a full meter. Check
    the shape of BOTH printed copies of '10', using the denominator on this
    frame, before asking for two exact local readings. A real zero, another
    fraction or a box covering the leading stroke cannot pass.
    """
    layout = layout_of_frame(frame)
    area = ticket_icon_roi(layout)
    icon = match(frame, directory, "tickets", area, .96)
    return _clipped_full_meter_box(frame, rows, icon, read_line)


def _clipped_full_meter_box(frame, rows, icon, read_line, *, detail=False):
    """A clipped suffix must begin strictly after the entire leading stroke."""
    from .ocr_regions import ink_components
    from .screen_evidence import Evidence

    fields = meter_fields(frame, icon) if icon else None
    if not fields:
        return None
    x, y, width, height = fields[1]
    words = sorted(Evidence.for_frame(rows, frame).region((x-4, y-8, x+width+44, y+height+8), 0),
                   key=lambda w: w.x-w.width/2)
    if detail and tuple(w.text for w in words) == ("0/10-", "+"):
        # The detector can split a single cross between two overlapping boxes.
        # A real dash, separate signs or a competing number cannot pass.
        end = words[0].x + words[0].width/2
        plus = words[1]
        cross_x = x+width+round(13*height/28)
        if (not cross_x-height*.36 <= end <= cross_x or end <= plus.x-plus.width/2
                or abs(plus.x-cross_x) > 6 or abs(plus.y-icon[1]) > 6
                or not 12 <= plus.width <= 38 or not 12 <= plus.height <= 38
                or abs(words[0].y-icon[1]) > 6 or any(w.score < .8 for w in words)):
            return None
    elif (not words or "".join(w.text for w in words) not in ("0/10", "0/10+")
          or any(w.text != "+" and (w.score < .90 or abs(w.y-icon[1]) > 6) for w in words)):
        return None
    b, g, r = cv2.split(frame[y:y+height, x:x+width])
    green = (g > 150) & (b < 90) & (r > 110)
    white = (g > 140) & (b > 123) & (r > 169)
    top, bottom = ink_components(green, 0, 0), ink_components(white, 0, 0)
    if len(top) != 2 or len(bottom) != 3:
        return None
    one, zero = top
    slash, ref_one, ref_zero = bottom
    begin = words[0].x - words[0].width/2 - x
    if (not one[0]+one[2] <= begin < zero[0] or not zero[0]+zero[2] < slash[0] < ref_one[0]
            or one[2] >= .75*zero[2] or any(h < height*.65 for _, _, _, h, _ in top+bottom)):
        return None
    for digit, ref in zip(top, (ref_one, ref_zero)):
        u, v, w, h, _ = digit
        i, j, rw, rh, _ = ref
        if max(abs(v-j), abs(w-rw), abs(h-rh)) > 1:
            return None
        a = green[v:v+h, u:u+w]
        other = cv2.resize(white[j:j+rh, i:i+rw].astype(np.uint8), (w, h)) > 0
        if np.count_nonzero(a & other) < .70 * np.count_nonzero(a | other):
            return None
    if detail:
        # Both original suffixes must actually be 0/10. Then read both full
        # fractions independently from the untouched pixels on this frame.
        left = round(x+begin)
        suffix = [(left, t, l+w-left, h) for l, t, w, h in fields]
        if verified_lines(read_line, suffix) != ("0/10+", "0/10"):
            return None
    if verified_lines(read_line, fields) == ("10/10+", "10/10"):
        l, t, w, h = fields[0]
        return t, l, w, h
    return None


def confirm_full_detail_meter(frame, rows, directory, read_line, *, previous):
    """Confirm only a previously full event meter, never infer a ticket gain or a refill."""
    from .screen_evidence import merged
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words, store_grid

    if type(previous) is not int or previous != 10 or read_line is None:
        return False
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or layout.canvas_height <= 730:
        return False
    if (risk_words(rows) or PRICE_OR_CONFIRMATION.search(merged(rows))
            or store_grid(rows, frame=canvas)):
        return False
    bounds = layout.bounds_ltrb_to_canvas((988, 146, 1110, 214), "right", v_anchor="top")
    local = layout.bounds_ltrb_to_canvas((1035, 154, 1210, 207), "right", v_anchor="top")
    labels = [t for _, _, t in region(rows, local, 0)]
    suffixes = ("0/10", "0/10+", "0/10-")
    if (sum(t in suffixes for t in labels) != 1
            or any(t not in (*suffixes, "A", "今", "令", "+") for t in labels)):
        return False
    # The old header crop can cut off the bottom edge of the ticket. Recover
    # only its outline, keeping the original hit and the high score threshold.
    original = match(canvas, directory, "detail_tickets", bounds, .85)
    if not original:
        return False
    l, t, r, b = bounds
    try:
        peak = template_peak(canvas, directory, "detail_tickets", (l, t, r, b+3), unique_above=.94)
    except AmbiguousTemplate:
        return False
    if (not peak or peak.score < .94 or max(abs(a-c) for a, c in zip(original, peak.center)) > 3
            or not _numerator_conflict(canvas, peak.center, 0)):
        return False
    return _clipped_full_meter_box(canvas, rows, peak.center, read_line, detail=True) is not None


def season_meter_crop(frame, rows, directory):
    """Anchor the enlarged season fraction on the icon without overriding a native read."""
    layout = layout_of_frame(frame)
    icon = match(frame, directory, "tickets", ticket_icon_roi(layout, 1030, 1153, 146))
    if not icon:
        return None
    wide = layout.is_ultrawide
    guard = layout.bounds_ltrb_to_canvas((1100, 82, 1245, 166 if wide else 135), "right", v_anchor="top")
    if any(re.search(r"\d+/\d+", t) for _, _, t in region(rows, guard, .65)):
        return None
    box = (1112, 77, 1239, 166 if wide else 141)
    x, y, r, b = layout.bounds_ltrb_to_canvas(box, "right", v_anchor="top")
    return frame[y:b, x:r], icon[1]-y if wide else 33


def tickets(frame, rows, directory, detail=False, *, reread=None, read_line=None):
    """Shared activity meter. No branch can override a competing number."""
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None

    def bounds(rect):
        return layout.bounds_ltrb_to_canvas(rect, "right", v_anchor="top")

    if detail:
        template, search = "detail_tickets", bounds((988, 146, 1110, 218))
        rect = bounds((1075, 154, 1203, 207))
        guard = bounds((1035, 154, 1210, 207))
    else:
        template, search = "tickets", ticket_icon_roi(layout, 1005 if layout.is_ultrawide else 1030, 1153)
        rect = guard = bounds((1085 if layout.is_ultrawide else 1100, 82, 1245, 166 if layout.is_ultrawide else 142))
    icon = match(canvas, directory, template, search, .85)
    if not icon:
        return None
    local = [row for row in rows if region([row], guard, 0)]
    if risk_words(local) or PRICE_OR_CONFIRMATION.search(text_in(local, guard, 0).upper()):
        return None
    tokens = [(y, x, t) for y, x, t in region(local, guard, 0) if re.search(r"[0-9/]", t)]
    count = None
    pair = fraction(local, rect, 10)
    if pair and len(tokens) == 1 and re.fullmatch(rf":?{pair[0]}/10[+十]?", tokens[0][2]):
        count = pair[0]
    elif detail and len(tokens) == 1 and tokens[0] in region(local, guard, .90):
        meter = re.fullmatch(r"[A今令]?(10|[0-9])/10[+十]?", tokens[0][2])
        if meter and match(canvas, directory, template, search, .94) == icon:
            count = int(meter[1])
    elif not pair and (layout.canvas_height > 730 or layout.is_ultrawide):
        count = _split_meter(canvas, layout, local, rect, tokens, detail, reread)
    if count is not None:
        return None if _numerator_conflict(canvas, icon, count) else count
    if read_line is None or any("-" in t for _, _, t in tokens):
        return None  # A weak/dashed meter still needs all of its existing proofs.
    # Never use a local read to resolve a disputed price, denominator or
    # complete fraction. The raw frame and all its vetoes remain unchanged.
    if match(canvas, directory, template, search, .90 if (layout.canvas_height > 730 or layout.is_ultrawide) else .96) != icon:
        return None
    return _verify_meter_field(canvas, icon, local, read_line, reread=reread)


def _split_meter(canvas, layout, rows, rect, tokens, detail, reread):
    # PP-OCR can split a single fraction into "10/" and "10" beside the +.
    strong = region(rows, rect, .90)
    # Only a split green plus can request a separate local OCR. Never repair a
    # digit, change the denominator, or accept the low-confidence read alone.
    if (not detail and reread is not None and len(tokens) == 1 and tokens[0] in region(rows, rect, .70)
            and tokens[0][2].endswith("-")):
        token = tokens[0]
        split = _meter_plus(canvas, rows, rect, token)
        if token not in strong and split:
            return _confirm_meter(layout, rect, token, reread, require_plus=False)
        if token in strong and not split:
            # The full meter shifts left. Never trust a weak standalone plus.
            # Verify the shape at its right-hand anchor, then require a complete
            # high-confidence fraction WITH plus in each of two different crops.
            words = region(rows, rect, 0)
            boxes = [r["box"] for r in rows if compact(r.get("text", "")) == "+" and region([r], rect, 0)]
            cx, cy = layout.point_to_canvas((1217, 112), "right", v_anchor="top")
            if (len(boxes) == 1 and all(t in (token[2], "+", "A", "今", "令") for _, _, t in words)
                    and abs(boxes[0][0] + boxes[0][2]/2 - cx) <= 5
                    and abs(boxes[0][1] + boxes[0][3]/2 - cy) <= 5
                    and abs(token[0] - cy) <= 5 and 50 <= boxes[0][0]-token[1] <= 105
                    and _green_cross(canvas, boxes[0])):
                return _confirm_meter(layout, rect, token, reread, require_plus=True)
    if not tokens or len(tokens) > 2 or any(token not in strong for token in tokens):
        return None
    tokens.sort(key=lambda token: token[1])
    if len(tokens) == 2 and (abs(tokens[0][0] - tokens[1][0]) > 5
                             or not 12 <= tokens[1][1] - tokens[0][1] <= 75
                             or not tokens[0][2].endswith("/")):
        return None
    text = "".join(t for _, _, t in tokens)
    if not detail and len(tokens) == 1 and text.endswith("-") and _meter_plus(canvas, rows, rect, tokens[0]):
        text = text.removesuffix("-")
    meter = re.fullmatch(r"[A今令]?(10|[0-9])/10[+]?", text)
    return int(meter[1]) if meter else None


def cup_column(layout, ref_center):
    # On tall tablets the strip grows from its left margin; on ultrawide 5-card hubs scale ~0.926x.
    ratio = layout.canvas_height / 720 if layout.canvas_height > 730 else 1.
    if layout.is_ultrawide and ratio == 1.:
        center = round(layout.x_to_canvas(269 + (ref_center - 224) * 0.926, "left"))
        return center, 0, 0
    center = round(layout.x_to_canvas(95 + (ref_center - 95) * ratio, "left"))
    header = round(layout.y_to_canvas(295, "center") - 295)
    return center, header, header + round(136 * (ratio - 1))


def earned_card(frame, rows, directory, center):
    """Completed cards shrink the reward and draw a tick before the fraction."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    _, header_dy, dy = cup_column(layout, 224)
    edge = canvas[295+dy:501+dy, max(0, center-128):max(0, center-87)]
    if edge.size == 0 or (edge[:, :, 1] > 190).mean() < .87:
        return None
    if not match(canvas, directory, "earned_token", (center-69, 315+dy, center+69, 426+dy), .92):
        return None
    if not match(canvas, directory, "earned_tick", (center-55, 456+dy, center+13, 513+dy), .90):
        return None
    header = text_in(rows, (center-110, 260+header_dy, center+110, 300+header_dy), .84)
    amount = text_in(rows, (center-58, 409+dy, center+58, 454+dy), .80)
    if not re.fullmatch(r"[1-9]\d{0,2}", amount) or header != amount+"蓝币":
        return None
    rect = (center-66, 460+dy, center+66, 506+dy)
    readings = region(rows, rect, .62)
    if len(readings) > 1:
        # A small overlapping box can repeat only the last digit of a complete
        # fraction. The tick, prize, full counter template and amount must still agree.
        if layout.canvas_height <= 730 or len(readings) != 2 or len(region(rows, rect, 0)) != 2:
            return None
        full, suffix = sorted(readings, key=lambda r: r[1])
        if (full[2], suffix[2]) not in (("1/1", "1"), ("2/2", "2")):
            return None
        boxes = {r[1]: row["box"] for row in rows for r in region([row], rect, .90)}
        if len(boxes) != 2:
            return None
        x, y, w, h = boxes[full[1]]
        u, v, a, b = boxes[suffix[1]]
        if not (x+w*.5 < u < x+w and u+a <= x+w+7 and 0 < a <= w*.6
                and y-3 <= v and v+b <= y+h+3 and abs(full[0] - suffix[0]) <= 4):
            return None
        readings = [full]
    # A tick followed by 2/2 is often OCRed as "/212". Verify the complete
    # counter visually and veto any legible, conflicting fraction.
    value = readings[0][2] if readings else ""
    counter = re.fullmatch(r"[√✓✔/V]?(\d)/(\d)", value)
    hits = [
        total for total, label in enumerate(("done_one", "done_two"), 1)
        if any(match(canvas, directory, v, (center - (56 if layout.canvas_height > 730 else 50), (452 if layout.is_ultrawide else 460)+dy, center + (56 if layout.canvas_height > 730 else 50), 511+dy), .84 if layout.is_ultrawide else .965, fixed_centers=True)
               for v in ([label, label + "_tablet"] if layout.canvas_height > 730 and (directory / (label + "_tablet.png")).is_file() else [label]))
    ]
    if len(hits) == 1:
        total = hits[0]
        if counter and (int(counter[1]), int(counter[2])) != (total, total):
            return None
        return total, int(amount)


def _half_cup_counter(canvas, rows, directory, rect, center, dy, reread):
    """Prove the fused repeat arrow and 1/2 separately on a tall cup card."""
    if canvas.shape[0] <= 730 or reread is None:
        return None
    raw = region(rows, rect, 0)
    if len(raw) != 1 or not region(rows, rect, .62):
        return None
    y, x, text = raw[0]
    # These readings start at the repeat arrow. A numeral starting inside
    # the digits area, a second line or another ratio is never repaired.
    if (text not in ("の1/2", "的1/2", "31/2") or abs(y-(485+dy)) > 6
            or not center-51 <= x <= center-29):
        return None
    peak = template_peak(canvas, directory, "one_of_two",
                         (center-55, 453+dy, center+55, 513+dy), fixed_centers=True)
    if not peak or peak.score < .90:
        return None
    px, py, w, h = peak.box
    if abs(px-x) > 6 or abs(py+h/2-y) > 5 or abs(px+w/2-center) > 10:
        return None
    from .vision import control_pixels
    target = _template(directory, "one_of_two")
    patch = control_pixels(canvas, canvas[py:py+h, px:px+w])
    if target.shape[:2] != (41, 78) or patch.shape[:2] != (h, w):
        return None

    def score(image, box):
        return float(cv2.matchTemplate(image[box], target[box], cv2.TM_CCOEFF_NORMED)[0, 0])

    # The two round ends may contain up to two extra edge pixels after
    # scaling. Register only on the fixed arrow, never on the fraction.
    arrow = np.s_[5:35, 6:31]
    candidates = (cv2.resize(patch[:, left:w-right], (78, 41), interpolation=cv2.INTER_AREA)
                  for left in range(3) for right in range(3))
    best = max(candidates, key=lambda image: score(image, arrow))
    if not all(score(best, box) >= .97 for box in (arrow, np.s_[5:35, 31:71], np.s_[:, :])):
        return None
    # Independent of the full-frame text. Exclude the repeat symbol but
    # retain the entire numerator, slash and denominator.
    local = reread((center-19, 454+dy, 70, 63))
    if len(local) != 1:
        return None
    digits = region(local, rect, .95)
    if (len(digits) == 1 and digits[0][2] == "1/2" and abs(digits[0][0]-y) <= 6
            and center-19 <= digits[0][1] <= center-6):
        return 1, 2
    return None


def _empty_cup_counter(canvas, rows, directory, rect, center, dy, reread):
    """The blue repeat arrow may join the 0. Require the full badge AND separate digits."""
    if canvas.shape[0] <= 730 or reread is None:
        return None
    raw = region(rows, rect, 0)
    if len(raw) > 1:
        return None
    if raw:
        y, x, text = raw[0]
        # Never repair a legible alternative fraction or an unexpected prefix.
        if (not re.fullmatch(r"[25]0/[12]?", text) or abs(y - (485+dy)) > 6
                or not center-47 <= x <= center-24):
            return None
    totals = [total for total in (1, 2) if match(canvas, directory, f"zero_of_{total}_tablet", rect, .985, fixed_centers=True)]
    if len(totals) != 1:
        return None
    total = totals[0]
    if raw and text[-1] != "/" and text[-1] != str(total):
        return None
    local = reread((center-19, 454+dy, 70, 63))
    if len(local) != 1:
        return None
    digits = region(local, rect, .95)
    if (len(digits) == 1 and digits[0][2] == f"0/{total}" and abs(digits[0][0] - (485+dy)) <= 6
            and center-19 <= digits[0][1] <= center-6):
        return 0, total
    return None


def _cup_model_from_line(canvas, rows, rect, vehicles, grade, original, reread):
    """Resolve overlapping boxes or independently reread a single condition line."""
    from .screen_evidence import Evidence, only
    from .screen_risk import PRICE_OR_CONFIRMATION, risk_words

    if identify(original, vehicles) or not original.isascii() or len(vehicle_key(original)) < 6:
        return None
    words = list(Evidence.for_frame(rows, canvas).region(rect, 0))
    # A box ending at the colon may duplicate the first stroke of the next
    # box. Only discard a single letter when the model boxes overlap it.
    if len(words) >= 2 and all(w.score >= .85 for w in words):
        head = only(w for w in words if re.fullmatch(r"使用该车辆赢得比赛:[A-Za-z]", w.text))
        if head and original.startswith(head.text[-1]):
            right = head.x+head.width/2
            first = only(w for w in words if w != head and abs(w.y-head.y) <= 6
                         and 0 <= right-(w.x-w.width/2) <= head.height)
            if first and original[1:].startswith(first.text):
                car = identify(original[1:], vehicles, grade)
                return car if car and len(car.split()) > 1 else None
    if not callable(reread):
        return None
    src = only(words)
    if not src or src.score < .85 or src.height > 37:
        return None
    x, y, r, b = rect
    view = list(reread((x+4, y+4, r-x-8, b-y-8)))
    line = only(Evidence.for_frame(view, canvas).region(rect, .90))
    if (not line or len(view) != 1 or abs(line.x-src.x) > 9 or abs(line.y-src.y) > 7
            or risk_words(view) or PRICE_OR_CONFIRMATION.search(line.text)):
        return None
    hit = re.fullmatch(r"使用该车辆赢得比赛:(.+)", line.text)
    car = identify(hit[1], vehicles, grade) if hit else None
    if not car:
        return None
    # Never guess by edit distance. A changed number, variant, or second
    # disagreement vetoes the independent reads, even if they found a car.
    a, c = vehicle_key(original), vehicle_key(hit[1])
    if (len(a) != len(c) or sum(u != v for u, v in zip(a, c)) != 1
            or any(not (u.isalpha() and v.isalpha()) for u, v in zip(a, c) if u != v)):
        return None
    # Isolate the gap between the fixed Chinese condition and the Latin name.
    left = round(line.x-line.width/2)
    right = round(line.x+line.width/2)
    top, bottom = round(line.y-line.height/2)-4, round(line.y+line.height/2)+4
    if left < x or right+3 > r or top < y or bottom > b:
        return None
    white = canvas[top:bottom, left:right].min(axis=2).max(axis=0) >= 120
    ink = np.flatnonzero(white)
    breaks = [(p, q) for p, q in zip(ink, ink[1:]) if 9 <= q-p <= 24 and 113 <= p <= 186]
    if len(breaks) != 1:
        return None
    start = int(left+sum(breaks[0])//2)
    field = (start, top, right+3, bottom)
    result = list(reread((start, top, right+3-start, bottom-top)))
    name = only(Evidence.for_frame(result, canvas).region(field, .91))
    if (not name or len(result) != 1 or abs(name.y-line.y) > 6
            or vehicle_key(name.text) != c or identify(name.text, vehicles, grade) != car
            or risk_words(result) or PRICE_OR_CONFIRMATION.search(name.text)):
        return None
    return car


def cup_goals(frame, rows, directory, vehicles, grade, *, issues=None, reread=None):
    """Bind the card image, prize, counter and win requirement within each column."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return ()
    _, header_dy, dy = cup_column(layout, 224)
    goals = []

    def reject(column, reason):
        if issues is not None:
            issues.append(f"第 {column} 栏{reason}")
        return ()

    from .engine.daily_condition_parser import sort_ocr_lines
    from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND
    line_tol = 6 * layout.canvas_height / 720
    for column, ref_center in enumerate((224, 523, 822), 1):
        center, _, dy = cup_column(layout, ref_center)
        rect = (center-138, 508+dy, center+138, 582+dy)
        raw = text_in(rows, rect, 0).upper()
        if CRITICAL.search(raw) or PRICE_OR_CONFIRMATION.search(raw) or SPEND.search(raw):
            return reject(column, "发现价格、确认或异常提示，未继续")
        # The model may sit a fraction of a pixel higher than the rule on the same line.
        desc = "".join(t for _, _, t in sort_ocr_lines(region(rows, rect), line_tol=line_tol))
        rule = re.fullmatch(r"使用该车辆赢得比赛[:：]?(.+)", desc)
        if not rule and callable(reread) and re.fullmatch(r"使该车辆赢得比赛[:：]?.+", desc):
            lx, ly, lr, lb = rect
            local_rows = list(reread((lx + 4, ly + 4, lr - lx - 8, lb - ly - 8)))
            if not (CRITICAL.search(text_in(local_rows, rect, 0).upper())
                    or PRICE_OR_CONFIRMATION.search(text_in(local_rows, rect, 0).upper())
                    or SPEND.search(text_in(local_rows, rect, 0).upper())):
                local_desc = "".join(t for _, _, t in sort_ocr_lines(region(local_rows, rect), line_tol=line_tol))
                rule = re.fullmatch(r"使用该车辆赢得比赛[:：]?(.+)", local_desc)
                if rule:
                    desc = local_desc
        car = identify(rule[1], vehicles, grade) if rule else None
        if not car and rule:
            car = _cup_model_from_line(canvas, rows, rect, vehicles, grade, rule[1], reread)
        if not car:
            return reject(column, f"获胜条件或车型未确认（{desc[:55] or '空'}）")
        if any(goal.car == car for goal in goals):
            return reject(column, f"车型重复（{car}）")
        earned = earned_card(canvas, rows, directory, center)
        if earned:
            goals.append(Goal(car, earned[0], earned[0], earned[1]))
            continue
        if not match(canvas, directory, "token", (center-78, 277+dy, center+78, 430+dy), .91):
            return reject(column, f" {car} 的蓝币图标或完成标记未确认")
        counter = (center-77, 453+dy, center+77, 513+dy)
        pair = fraction(rows, counter)
        if layout.canvas_height > 730:
            if pair and any(re.search(r"[0-9/]", t) and not re.fullmatch(rf"[:：]?{pair[0]}/{pair[1]}", t)
                            for _, _, t in region(rows, counter, 0)):
                return reject(column, f" {car} 的胜场读数冲突")
            if not pair:
                pair = (_empty_cup_counter(canvas, rows, directory, counter, center, dy, reread)
                        or _half_cup_counter(canvas, rows, directory, counter, center, dy, reread))
        # The repeat icon may be grouped with 1/2. Require one complete counter
        # and the whole yellow template, including the numerator and denominator.
        if (not pair and len(region(rows, counter, 0)) == 1
                and text_in(rows, counter, .62) in ("の1/2", "的1/2")
                and match(canvas, directory, "one_of_two", (center-55, 453+dy, center+55, 513+dy), .97, fixed_centers=True)):
            pair = (1, 2)
        amount = text_in(rows, (center-58, 409+dy, center+58, 454+dy), .83)
        if not pair or pair[0] == pair[1]:
            raw = text_in(rows, counter, .20)
            return reject(column, f" {car} 的胜场未确认（{raw[:16] or '空'}）")
        if not re.fullmatch(r"[1-9]\d{0,2}", amount):
            return reject(column, f" {car} 的蓝币数量未确认（{amount[:12] or '空'}）")
        goals.append(Goal(car, *pair, int(amount)))
    return tuple(goals)


def clipped_day_strip(frame, rows, read, *, scroll_only=False):
    """Corroborate a cut-off day next to a whole clock. Scroll evidence never permits a tap."""
    from .screen_evidence import confidence
    from .screen_risk import event_menu_warning, price_near

    hits = [r for r in rows if re.fullmatch("0[1-9]元", compact(r.get("text", "")))]
    if len(hits) != 1 or event_menu_warning(frame, rows):
        return None
    hit = hits[0]
    if (not .50 <= confidence(hit) < .93 or price_near(rows, hit, frame=frame)
            or len(hit.get("box") or ()) != 4):
        return None
    a, b, w, h = hit["box"]
    height, width = frame.shape[:2]
    if not 0 <= width-a-w <= 3:
        return None
    digits = compact(hit["text"])[:2]
    layout = layout_of_frame(frame)
    centers = sorted(timed_centers(frame))
    if len(centers) < 3:
        return None
    for scale in template_scales(height):
        def px(n):
            return round(n*scale)

        # The timer rail is bottom-aligned. Find its actual left edges, including
        # the one touching the screen edge, before measuring glyphs within them.
        top = round(layout.y_to_canvas(720, "bottom")) - px(239)
        bottom = top + px(29)
        if (abs(b+h/2-(top+bottom)/2) > px(4) or not px(20) <= h <= px(32)
                or not px(51) <= w <= px(62)):
            continue
        channel = frame[:, :, 1]
        bl, gr, red = cv2.split(frame[top:bottom])
        mask = ((red > 180) & (bl < 145) & (gr < 105)).astype(np.uint8)
        boxes = cv2.connectedComponentsWithStats(mask)[2][1:]
        right = [(int(x), int(rw)) for x, _, rw, rh, n in boxes
                 if x+rw == width and px(60) <= rw <= px(63)
                 and rh >= px(26) and n > rw*rh*.62]
        if len(right) != 1:
            continue
        x, edge_width = right[0]
        if (not 0 <= a-x <= px(6) or abs(centers[-1]-x+px(103)) > px(4)
                or any(abs(u-v-px(185)) > px(4) for u, v in zip(centers[1:], centers))
                or len(region(rows, (x, top-4, width, bottom+4), 0)) != 1):
            continue

        def same_ink(ref, low, high):
            y = slice(top+px(4), top+px(25))
            glyph = channel[y, x+low:x+high]
            sample = channel[y, ref+low:ref+high]
            return (glyph.std() > 40 and sample.std() > 40
                    and cv2.matchTemplate(glyph, sample, cv2.TM_CCOEFF_NORMED).item() >= .95
                    and cv2.absdiff(glyph, sample).mean() < 12)

        # The stopwatch and the visible fragment of 天 both need a reference.
        # A complete 元, a bare number and an unrelated red price cannot qualify.
        for ref in (cx-px(81) for cx in centers):
            if ref < 0 or not same_ink(ref, px(6), px(30)) or not same_ink(ref, px(55), edge_width):
                continue
            whole = region(rows, (ref, top-4, ref+px(122), bottom+4), .97)
            if len(whole) != 1 or not re.fullmatch(r"(?:0[1-9]|[12]\d|3[01])天(?:[01]\d|2[0-3])小时", whole[0][2]):
                continue
            checks = ((ref+px(33), top+px(7), px(87), px(14)),
                      (ref+px(32), top+px(5), px(88), px(18)),
                      (x+px(34), top+px(5), px(21), px(18)),
                      (x+px(33), top+px(6), px(55)-px(33), px(16)))
            if verified_lines(lambda roi: read(frame, roi), checks) != (whole[0][2],)*2 + (digits,)*2:
                return None
            if scroll_only:
                return hit, (x, top, edge_width, bottom-top), whole[0][2]
            # The red background is saturated. Check both polarities of the
            # high-contrast green channel, retaining the entire visible suffix.
            roi = (x+px(34), top+px(7), edge_width-px(34), px(14))
            field = channel[roi[1]:roi[1]+roi[3], roi[0]:width]
            local = (0, 0, field.shape[1], field.shape[0])
            for ink in (field, 255-field):
                words = read(cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR), local)
                if (not words or len(words) != 1 or tuple(words[0].get("box") or ()) != local
                        or confidence(words[0]) < .90 or compact(words[0].get("text", "")) != digits+"天"):
                    return None
            return hit, (x, top, edge_width, bottom-top), whole[0][2]
    return None


def loot_tiles(frame, rows, directory):
    """Unselected zero-cost Daily Car Loot cards only (image-driven, slot-order independent)."""
    for cx, _cy in locate_loot_tile_points(frame, rows, directory):
        yield cx


def _trial_body(canvas, rows, directory, layout, x):
    """Locate the PC trial banner after downsampling. Only the tile body is eligible."""
    if layout.canvas_height <= 730 or not rows:
        return None
    cy = round(layout.y_to_canvas(503, "bottom"))
    rect = (x-96, cy-27, x+64, cy+34)
    labels = region(rows, rect, .90)
    if len(labels) != 1 or labels[0][2] != "免费尝试!":
        return None
    # Symmetrical antialiasing reduces interpolation noise on small Chinese strokes.
    pos = match(canvas, directory, "trial", rect, .93, smooth=True, fixed_centers=True)
    if (not pos or abs(pos[1]-labels[0][0]) > 4 or not 32 <= pos[0]-labels[0][1] <= 56
            or not 10 <= x-pos[0] <= 35 or not 96 <= pos[0] <= canvas.shape[1]-96):
        return None
    return pos[0]


def verified_cup_shield_glyph(frame, rows, directory):
    """Prove a weak bare '€' is the center letter/bars of an official cup shield emblem."""
    from .screen_evidence import confidence
    from .screen_risk import price_near

    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    euros = [r for r in rows if compact(r.get("text", "")) == "€"]
    if len(euros) != 1:
        return None
    mark = euros[0]
    box = mark.get("box")
    if (not isinstance(box, (list, tuple)) or len(box) != 4
            or not 0 <= confidence(mark, 1.) < .50
            or price_near(rows, mark, frame=canvas)):
        return None
    bx, by, bw, bh = map(int, box)
    if not (10 <= bw <= 48 and 10 <= bh <= 48):
        return None
    dy = int(round(layout.y_to_canvas(509, "bottom") - 509))
    pad = round(layout.extra_height * .20)
    top_band, bot_band = 526 + dy - pad, 637 + dy + pad
    cx, cy = bx + bw // 2, by + bh // 2
    if not (top_band <= cy <= bot_band and 60 <= cx <= canvas.shape[1] - 60):
        return None
    search = (max(0, cx - 64), max(0, top_band - 6), min(canvas.shape[1], cx + 64), min(canvas.shape[0], bot_band + 6))
    for g in GRADES:
        peak = template_peak(canvas, directory, "cup_" + g.lower(), search, fixed_centers=True)
        if peak and peak.score >= .94:
            px, py, pw, ph = peak.box
            if bx >= px - 4 and bx + bw <= px + pw + 4 and by >= py - 4 and by + bh <= py + ph + 4:
                return mark
    return None


def gallery_choices(frame, directory, kind, inspected, *, allow_slots=False, rows=()):
    """Rank artwork first. A live slot is only a preview, never an event identity."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return
    canvas_w = canvas.shape[1]
    dy = int(round(layout.y_to_canvas(542, "bottom") - 542))
    condition = kind == "condition"
    targets = {x for x, _ in gallery_cards(canvas, directory, "hunt" if condition else kind)}
    active = set()
    for x in timed_centers(canvas):
        target = x
        if (kind in ("hunt", "condition") and x not in targets and 96 <= x <= canvas_w - 80):
            trial = _trial_body(canvas, rows, directory, layout, x)
            if trial:
                target = trial
                targets.add(target)
        if 96 <= target <= canvas_w - 96:
            active.add(target)
    # Prefer trials alongside a sibling with the same timer without excluding other candidates.
    preferred = targets
    if condition and rows and len(targets) >= 2:
        from .screen_evidence import Evidence

        groups = {}
        for word in Evidence.for_frame(rows, canvas).words:
            if (word.score >= .9 and 470+dy <= word.y <= 515+dy
                    and re.fullmatch(r"\d+天\d+小时", word.text)):
                groups.setdefault(word.text, set()).update(x for x in active if abs(x-word.x) < 56)
        preferred = {x for g in groups.values() if len(g & targets) >= 2 and g - targets for x in g & targets} or targets
    for x in sorted(active, key=lambda p: (p in preferred, p in targets, -p if condition else p), reverse=True):
        if x not in targets and not allow_slots:
            continue
        tile = canvas[542+dy:616+dy, x-56:x+56]
        if any(tile.shape == old.shape and cv2.absdiff(tile, old).mean() < 9 for old in inspected):
            continue
        yield x, x in preferred, tile


def hunt_pack_at(rows, x, y, *, size=(204, 62)):
    """Use the narrow badge crop by default, or the full slot for a panel inspection."""
    w, h = size
    left, top = x - w//2, y - h//2
    label = text_in(rows, (left, top, left+w, top+h))
    return bool(re.fullmatch(semantics().hunt_prefix + r"包[+十]?", label))


def hunt_badges(frame, rows):
    """Visible reward strips only. Never turn an inferred finish time into a pack count."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return {}
    canvas_w = canvas.shape[1]
    dy = int(round(layout.y_to_canvas(514, "center") - 514))
    badges = {}
    for row in rows:
        x, y, w, h = row["box"]
        center = x+w//2
        if not 514+dy < y+h/2 < 575+dy or row.get("confidence", 0) < .80 or not 108 < center < canvas_w - 108:
            continue
        label = compact(row["text"])
        if not re.fullmatch(r"(?:打破比赛用时纪?录:\d+秒|漂移米数:\d+)", label):
            continue
        if not hunt_pack_at(rows, center, 284+dy):
            continue
        b, g, r = cv2.split(canvas[467+dy:509+dy, center-48:center+48])
        if ((g > 185) & (r > 125) & (b < 100)).mean() > .31:
            badges[label] = True
        elif ((g > 64) & (r < 55) & (b > 112)).mean() > .30:
            badges[label] = False
    return badges


@dataclass(frozen=True)
class Card:
    x: int
    y: int
    title: str
    trial: bool


def measured_wide_cards(canvas, rows, layout):
    left = max(0, layout.active_left + layout.safe_inset_left)
    right = min(layout.canvas_width, layout.active_right - layout.safe_inset_right)
    boxes = visible_card_boxes(canvas) or event_card_boxes(canvas, rows)
    return [(x, y, w, h) for x, y, w, h, *full in boxes
            if all(full) and left <= x < x+w <= right and 0 <= y < y+h <= layout.canvas_height]


def fueled_cards(frame, rows):
    """The daily list has a different pitch from multiplayer. Anchor on fuel badges."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return []
    (canvas_h, canvas_w), cards = canvas.shape[:2], []
    if layout.is_ultrawide:
        boxes = measured_wide_cards(canvas, rows, layout)
    else:
        boxes = (visible_card_boxes(canvas, partial=True) or event_card_boxes(canvas, rows)) if layout.extra_height else ()
    bands = [(l, l+w, t+round((194 if t < canvas_h/2 else 200)*h/227), h)
             for l, t, w, h, *_ in boxes if layout.is_ultrawide or h > 227]
    if not layout.is_ultrawide and not bands:
        bands = [(0, canvas_w, round(layout.y_to_canvas(v, "center")), 227) for v in (389, 632)]
    for left, right, y, h in bands:
        scale = h / 227.0
        if y < 0 or y + round(25*scale) > canvas_h:
            continue
        b, g, r = cv2.split(canvas[y:y+round(25*scale), left:right])
        mask = ((g > 185) & (b < 115) & (r > 125) & (g.astype("int16") > r+15.))
        for x, _, width, _, pixels in cv2.connectedComponentsWithStats(mask.astype("uint8"))[2][1:]:
            x = left + int(x)
            if not (round(45*scale) <= width <= round(77*scale) and pixels > 260*scale**2 and x < canvas_w - 170*scale):
                continue
            if layout.is_ultrawide and x-left > round(100*scale):
                continue
            label = card_region((x, y, 0, h), 300, -64, 460, -15)
            if layout.is_ultrawide:
                label = (*label[:2], min(right, label[2]), label[3])
            name = text_in(rows, label, .46)
            trial = "免费试驾" in text_in(rows, card_region((x, y, 0, h), 0, -203, 235, -147))
            cards.append(Card(x+round(130*scale), y-round(75*scale), name, trial))
    return sorted(cards, key=lambda c: (-c.x, c.y))


def single_target(frame, rows, allowed, vehicles):
    """Only named events may inspect a lone card without a two-row origin."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    canvas_w = canvas.shape[1]
    y0 = int(round(layout.y_to_canvas(460, "center")))
    y1 = int(round(layout.y_to_canvas(640, "center")))
    if (canvas[y0:y1, 75:canvas_w-75].max(axis=2) < 130).mean() < .98:
        return False
    cards = fueled_cards(canvas, rows)
    expected_y = int(round(layout.y_to_canvas(314, "center")))
    return (len(cards) == 1 and cards[0].y == expected_y and 145 <= cards[0].x <= canvas_w - 340
            and identify(cards[0].title, vehicles) in allowed)


def clipped_card_identity(card, rows, vehicles, *, frame=None):
    """At the right edge both blueprint lines can end mid-word."""
    canvas_w = layout_of_frame(frame).canvas_width
    if not vehicles or not canvas_w - 303 <= card.x <= canvas_w - 200:
        return None
    parts = []
    for r in rows:
        x, y, w, h = r["box"]
        if card.x+170 <= x+w/2 and card.y+11 < y+h/2 < card.y+56:
            if x+w < canvas_w - 8 or r.get("confidence", 0) < .83:
                return None
            parts.append((y+h/2, key(r["text"])))
    if len(parts) != 2:
        return None
    (y1, brand), (y2, model) = sorted(parts)
    if len(brand) < 4 or len(model) < 5 or not 12 <= y2-y1 <= 25:
        return None
    matches = []
    for v in vehicles:
        make, _, rest = v["title"].partition(" ")
        if key(make).startswith(brand) and key(rest).startswith(model):
            matches.append(v["title"])
    return matches[0] if len(matches) == 1 else None


def candidate(frame, rows, car, hunt, vehicles=()):
    # A partial label may open a detail for inspection, never a race.
    from difflib import SequenceMatcher
    target = key(car)
    brand = key(car.split()[0])
    found = []
    for card in fueled_cards(frame, rows):
        name = vehicle_key(card.title)
        if not name or (name == brand and name != target):
            continue
        if name != target and vehicles and identify(card.title, vehicles) not in (None, car):
            continue
        if (target and (name == target or
                        clipped_card_identity(card, rows, vehicles, frame=frame) == car or
                        (len(name) >= 7 and len(target) >= 9
                         and SequenceMatcher(None, name, target).ratio() >= .84)
                        or (card.trial and identify(card.title, vehicles) == car))):
            found.append(card)
    if found:
        return found[0] if hunt or len(found) == 1 else None


def merged_score_hint(frame, rows, car, vehicles, directory, read):
    """Recognize a fused caption/score solely to wait for a new detail frame."""
    from .mp_detail_match import Nameplate, detail_score_field
    from .screen_evidence import Evidence, only
    from .screen_risk import event_menu_warning, risk_words

    layout = layout_of_frame(frame)
    area = layout.bounds_ltrb_to_canvas((841, 91, 1044, 167), "right", v_anchor="top")
    block = only(Evidence.for_frame(rows, frame).region(area, 0))
    if (not block or not 0 < block.score < .65 or not 54 <= block.height <= 79
            or not 73 <= block.width <= 129 or not block.inside(area)
            or not re.fullmatch(r"[1-5],[\u3400-\u9fff]{1,3}\$?", block.text)
            or event_menu_warning(frame, rows) or risk_words(rows) != (("$",) if "$" in block.text else ())):
        return None
    plate = Nameplate.read(rows, frame=frame)
    if plate.rating or plate.conflict:
        return None
    local = list(read(layout.roi_xywh_to_canvas((834, 104, 211, 62), "right", v_anchor="top")))
    local_ev = Evidence.for_frame(local, frame)
    caption = local_ev.unique(area, {"性能分"}, .94)
    score = detail_score_field(frame, local)
    if len(local) != 2 or not caption or len(score) != 1 or score[0]//1000 != int(block.text[0]):
        return None
    value = only(w for w in local_ev.region(area, .94) if w.text == f"{score[0]:,}")
    if (not value or not 14 <= value.y-caption.y <= 37 or abs(value.x-block.x) > 14
            or verified_name(frame, [*rows, *local], directory, car, vehicles) != score[0]):
        return None
    return score[0]


def verified_name(frame, rows, directory, car, vehicles):
    from .mp_detail_match import Nameplate
    canvas, layout = try_to_height_720p(frame)
    plate = Nameplate.read(rows, frame=canvas)
    if plate.conflict or not plate.rating:
        return None
    name = vehicle_key(events.alias_name("".join(s for _, _, s in sorted(plate.names)), vehicles))
    if name == key(car):
        return plate.rating
    if (canvas is not None and events.plate_matches(car, name, "mach") and
            match(canvas, directory, "mach_plate", layout.bounds_ltrb_to_canvas((65, 155, 178, 204), "left", v_anchor="top"), .976)):
        return plate.rating
    # The scrolling model name can clip on the right. Require a unique catalog
    # prefix AND the fixed blueprint caption in the upper left.
    small = key(text_in(rows, layout.bounds_ltrb_to_canvas((59, 167, 167, 200), "left", v_anchor="top"), .68))
    if (len(name) >= 10 and key(car).startswith(name)
            and sum(key(v["title"]).startswith(name) for v in vehicles) == 1
            and len(small) >= 4 and key(car).endswith(small)):
        return plate.rating


def title_rows(rows, layout):
    """Project the two name strips, ignoring stars above a taller detail panel."""
    scales = template_scales(layout.canvas_height)
    factor = 1.
    if len(scales) > 1:
        area = layout.bounds_ltrb_to_canvas((150, 99, 430, round(165*scales[-1])), "left", v_anchor="top")
        ys = [y for y, _, t in region(rows, area, .83) if len(key(t)) >= 2]
        # Anchor only on two distinct lines, not on one partial title or a
        # number underneath the model. Ambiguous positions keep the base ROI.
        fits = [(abs(a-119*k)+abs(b-146*k), k) for k in scales for a in ys for b in ys
                if 19*k <= b-a <= 35*k and abs(a-119*k) <= 7 and abs(b-146*k) <= 7]
        if fits:
            factor = min(fits)[1]
    return tuple(layout.bounds_ltrb_to_canvas((150, round(y0*factor), 480, round(y1*factor)),
                                              "left", v_anchor="top")
                 for y0, y1 in ((103,132), (132,163)))


class ScrollingTitle:
    """Require complete, overlapping text on one detail page at one rating."""
    def __init__(self):
        self.identity = None
        self.slices = set()
        self.proved = False

    @property
    def both_lines_moving(self):
        return self.identity is not None and self.identity[1] is None

    @staticmethod
    def _covered(spans, start, end):
        # No gaps or guesses at the join. Each extension shares at least
        # four characters with a fragment that has already been verified.
        cursor = start
        for left, right in sorted(spans):
            if left < start or right > end or right <= cursor:
                continue
            if left > (start if cursor == start else cursor-4):
                return False
            cursor = right
        return cursor == end

    @staticmethod
    def _blueprint(frame):
        if frame is None:
            return None
        from .vision import control_pixels
        layout = layout_of_frame(frame)
        l, t, r, b = layout.bounds_ltrb_to_canvas((78, 101, 147, 172), "left", v_anchor="top")
        photo = control_pixels(frame, frame[t:b, l:r])
        return photo if photo.size and photo.std() >= 18 else None

    def _partial_line(self, rows, boxes, car, vehicles, frame):
        """Collect exact spans while one line wraps. Never authorizes a detail."""
        if not self.both_lines_moving or self.proved or self._photo is None:
            return
        title = key(car)
        lines = [sorted((x, key(text)) for _, x, text in region(rows, area, .65)) for area in boxes]
        if sorted(map(len, lines)) != [1, 2]:
            return
        index = int(len(lines[1]) == 1)
        (_, piece), = lines[index]
        (left_x, tail), (right_x, head) = lines[1-index]
        # Both halves must actually be on the wrapping strip. The other
        # strip supplies the only new evidence, never a guessed join.
        layout = layout_of_frame(frame)
        if (left_x > layout.x_to_canvas(185, "left") or right_x < layout.x_to_canvas(245, "left")
                or not tail or not head or len(tail)+len(head) < 7
                or not any(len(t) >= 4 and title.count(t) == 1 for t in (tail, head))
                or len(piece) < (8 if index else 11) or title.count(piece) != 1
                or len(region(rows, boxes[index], .90)) != 1):
            return
        if index and [v["title"] for v in vehicles if piece in key(v["title"])] != [car]:
            return
        a = title.index(piece)
        b = a+len(piece)
        if ((index and a < max(end for _, end in self._lines[0]))
                or (not index and b > min(start for start, _ in self._lines[1]))):
            return
        self._lines[index].add((a, b))
        if index or len(tail) < 8 or len(head) < 2 or title.count(tail) != 1:
            return
        # A second exact proof is possible on the model line: its complete
        # suffix at the left edge, followed by the known start on the right.
        # No letters are joined across the blank between the two boxes.
        split = min(start for start, _ in self._lines[1])
        model = title[split:]
        if (split == max(end for _, end in self._lines[0])
                and model.endswith(tail) and model.startswith(head)
                and len(region(rows, boxes[1], .90)) == 2
                and [v["title"] for v in vehicles if tail in key(v["title"])] == [car]):
            self._lines[1].add((len(title)-len(tail), len(title)))

    def _same_plate(self, rows, frame, car, vehicles):
        """Retain an already proved moving title only on the identical blueprint."""
        layout = layout_of_frame(frame)
        split = max(end for _, end in self._lines[0])
        title = key(car)
        for index, (rect, target) in enumerate(zip(title_rows(rows, layout), (title[:split], title[split:]))):
            fields = [r for r in rows if region([r], rect, .65)]
            if len(fields) != 1 or fields[0].get("confidence", 0) < .90:
                return False
            field, = fields
            x, _, w, _ = field["box"]
            piece = key(field["text"])
            # Only the first/last glyph intersecting the marquee boundary
            # may be cut. Interior characters must be exact and consecutive.
            if piece not in target:
                left = x <= layout.x_to_canvas(175, "left")
                right = x+w >= layout.x_to_canvas(405, "left")
                piece = piece[1 if left else 0:-1 if right else None]
            if len(piece) < 10 or target.count(piece) != 1:
                return False
            if index and [v["title"] for v in vehicles if piece in key(v["title"])] != [car]:
                return False
        return True

    def _moving_brand(self, car, brand, part, rating, frame):
        title = key(car)
        if title.count(brand) != 1 or title.count(part) != 1:
            return None
        a, b = title.index(brand), title.index(part)
        if a+len(brand) > b:
            return None
        identity = car, None, rating
        if self.identity != identity:
            self.identity, self.slices, self.proved = identity, set(), False
            self._lines = set(), set()
            photo = self._blueprint(frame)
            self._photo = photo.copy() if photo is not None else None
        self._lines[0].add((a, a+len(brand)))
        self._lines[1].add((b, b+len(part)))
        self.slices.add(part)
        split = max(end for _, end in self._lines[0])
        if (split != min(start for start, _ in self._lines[1])
                or split not in (len(key(car[:i])) for i,c in enumerate(car) if c == " ")
                or not self._covered(self._lines[0], 0, split)
                or not self._covered(self._lines[1], split, len(title))):
            self.proved = False
            return None
        self.proved = True
        return rating

    def prove(self, rows, car, vehicles, *, frame=None):
        from .mp_detail_match import Nameplate
        layout = layout_of_frame(frame)
        plate = Nameplate.read(rows, frame=frame)
        if self.identity and (self.identity[0] != car or self.identity[2] != plate.rating or plate.conflict):
            self.identity, self.slices, self.proved = None, set(), False
        if not plate.rating or plate.conflict:
            return None
        if self.both_lines_moving and self._photo is not None:
            from .vision import changed_fraction
            photo = self._blueprint(frame)
            if photo is None or changed_fraction(self._photo, photo, 25) > .04:
                self.identity, self.slices, self.proved = None, set(), False
                return None
            if self.proved:
                return plate.rating if self._same_plate(rows, frame, car, vehicles) else None
        boxes = title_rows(rows, layout)
        top = [s for _, _, s in region(rows, boxes[0], .83)]
        bottom = sorted((x, s) for _, x, s in region(rows, boxes[1], .83))
        if len(top) != 1 or len(bottom) != 1:
            self._partial_line(rows, boxes, car, vehicles, frame)
            return None
        if len(plate.names) != 2:
            if (not layout.is_tall or sum(len(region(rows, area, .65)) for area in boxes) != 2
                    or any(len(key(t)) >= 2 for y, _, t in plate.names if not boxes[0][1] <= y < boxes[1][3])):
                return None
        brand, part = key(top[0]), key(bottom[0][1])
        if (len(key(car)) >= 32 and len(brand) >= 11 and len(part) >= 8
                and (self.identity == (car, None, plate.rating)
                     or not any(key(car[:i]) == brand for i,c in enumerate(car) if c == " "))):
            if (sum(len(region(rows, area, .90)) for area in boxes) != 2
                    or [v["title"] for v in vehicles if part in key(v["title"])] != [car]):
                return None
            return self._moving_brand(car, brand, part, plate.rating, frame)
        identity = car, brand, plate.rating
        if self.identity != identity:
            self.identity, self.slices, self.proved = identity, set(), False
        if (not brand or not key(car).startswith(brand)
                or not any(key(car[:i]) == brand for i, c in enumerate(car) if c == " ")):
            return None
        model = key(car)[len(brand):]
        if (not 8 <= len(part) < len(model) or model.count(part) != 1
                or [v["title"] for v in vehicles if part in key(v["title"])] != [car]):
            return None
        self.slices.add(part)
        self.proved = self.proved or any(
            model.startswith(left) and model.endswith(right) and left != right
            and len(left)+len(right) >= len(model)+4
            for left in self.slices for right in self.slices)
        return plate.rating if self.proved else None


def start_status(frame, rows, directory, expected_cost):
    """Permit only the exact ticket glyph and numeral. Leave the MP guard intact."""
    from .mp_classic_screen import read_mp_detail_status
    canvas, layout = try_to_height_720p(frame)
    if canvas is None or not expected_cost or ticket_cost(canvas, directory, True) != expected_cost:
        return None
    clean = verified_start_rows(layout, rows, expected_cost)
    if clean is not None:
        return read_mp_detail_status(canvas, clean, require_verified_fuel=True)


def _start_label_bounds(layout):
    from .daily_start_label import start_label_bounds
    return start_label_bounds(layout)


def obscured_single_ticket_label(layout, rows, expected_cost):
    """A fused OCR line can only delay Back. It cannot confirm a price or Start."""
    if type(expected_cost) is not int or expected_cost != 1:
        return False
    left, top, right, bottom = _start_label_bounds(layout)
    # The start word, ticket glyph and vertical stroke share one detection.
    # Extra fragments (including weak digits) or a misaligned line veto retry.
    seen = False
    for word in rows:
        x, y, w, h = word["box"]
        if x+w <= left or x >= right or y+h <= top or y >= bottom:
            continue
        if (seen or word.get("confidence", 0) < .65
                or not re.fullmatch(r"开始[今令又A]!", compact(word["text"]))
                or not (left <= x < left+42 and left+105 <= x+w <= right
                        and top <= y < y+h <= bottom)):
            return False
        seen = True
    return seen


def verified_start_rows(layout, rows, expected_cost):
    """Only remove the digit from a confirmed start label matching the measured ticket price."""
    from .daily_start_label import verified_start_rows as _verified_start_rows
    return _verified_start_rows(layout, rows, expected_cost)
