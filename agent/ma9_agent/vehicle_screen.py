"""Read car names and fuel from a multiplayer list with one OCR call per page."""

from __future__ import annotations

from difflib import SequenceMatcher
import re
import unicodedata
from typing import Any, Callable

import cv2
import numpy as np

from .fuel_ocr import card_fuel, fuel_pair
from .screen_evidence import Evidence
from .garage_ticket_timer import without_ticket_refill_timer
from .models import League, Rect
from .viewport import capture_overlay, template_scales, to_height_720p


LEAGUE_CENTERS = (560, 616, 671, 727, 782, 837, 893, 948, 1003)


def score_parts(text):
    """The first number is current performance. The optional second number is the star cap."""
    clean = unicodedata.normalize("NFKC", str(text)).strip()
    number = r"(?:[1-9][,.]?\d{3}|[1-9]\d{2})"
    if not re.fullmatch(rf"{number}(?:\s*/\s*{number})?", clean):
        return ()
    parts = tuple(int(n.replace(",", "").replace(".", "")) for n in clean.split("/"))
    if not parts[0] <= parts[-1] <= 6000:
        return ()
    return parts


def current_score(text):
    parts = score_parts(text)
    # A loose three-digit token can be the tail of a split thousands group.
    return parts[0] if parts and (len(parts) == 2 or parts[0] >= 1000) else None


def normalize(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    if abs(width / height - 16 / 9) > .03:
        raise ValueError(f"expected a 16:9 game frame, got {width}x{height}")
    return image if (width, height) == (1280, 720) else cv2.resize(image, (1280, 720))


def classic_shield_strip(image: np.ndarray) -> bool:
    """Prove the nine-icon strip without guessing which league is selected."""
    from .td_hud_ultrawide import ultrawide_shield_centers
    frame, layout = to_height_720p(image)
    frame = without_ticket_refill_timer(frame, layout)
    if layout.is_ultrawide:
        centers = ultrawide_shield_centers(frame, layout)
        top, bottom = layout.y_to_canvas(124, "top"), layout.y_to_canvas(176, "top")
    else:
        centers = [layout.point_to_canvas((x, 104), "center", v_anchor="top")[0] for x in LEAGUE_CENTERS]
        top = layout.y_to_canvas(83, "top")
        bottom = min(layout.y_to_canvas(124, "stretch"), layout.y_to_canvas(129, "top"))
    half = round((centers[-1] - centers[0]) / 8 * .23)

    def lit(cx):
        if not half <= cx < frame.shape[1] - half:
            return 0
        patch = frame[round(top):round(bottom), cx-half:cx+half]
        return float((patch[..., 2] > 110).mean())
    hits = [lit(x) > .06 for x in centers]
    gaps = [lit((a+b)//2) < .06 for a, b in zip(centers, centers[1:])]
    return sum(hits[:4]) >= 3 and sum(hits) >= 7 and sum(gaps) >= 5


def selected_league(image: np.ndarray) -> League | None:
    frame, layout = to_height_720p(image)
    frame = without_ticket_refill_timer(frame, layout)
    if layout.is_ultrawide:
        from .td_hud_ultrawide import has_ultrawide_league_underline, selected_league_ultrawide
        if has_ultrawide_league_underline(frame):
            return selected_league_ultrawide(frame)
    # Bound the mixed-scale shift well above the first row of car cards.
    radius = min(11, 4 + round((layout.y_to_canvas(132, "stretch") - 132) / 2))
    matches = []
    for league, x in zip(League, LEAGUE_CENTERS):
        px, py = layout.point_to_canvas((x, 132), "center", v_anchor="top")
        b, g, r = frame[py-radius:py+radius+1, px-32:px+33, :3].transpose(2, 0, 1)
        pink = (r >= 190) & (g < 80) & (b >= 55)
        rows = pink[:, 22:-22].sum(axis=1)
        # Retain the reference probe. The bar spans one full tab pitch; check beyond both edges.
        anchored = pink[radius, 32] and (not layout.is_tall or rows[radius] >= 9)
        strong = np.flatnonzero(rows >= 12)
        shifted = (layout.is_tall and 2 <= len(strong) <= 8 and strong[-1]-strong[0]+1 == len(strong)
                   and rows.max() >= 14 and not pink[strong, 0].any() and not pink[strong, -1].any())
        if anchored or shifted:
            matches.append(league)
    return matches[0] if len(matches) == 1 else None


def car_row_tops(layout):
    return tuple(round(layout.y_to_canvas(y, "center")) for y in (195, 432))


def card_roi(box, left, top, width, height):
    """Project a local 454 x 227 card field. Never use the clipped width as scale."""
    x, y, _, h = box[:4]
    s = h / 227
    x0, y0 = round(left * s), round(top * s)
    return x + x0, y + y0, round((left + width) * s) - x0, round((top + height) * s) - y0


def card_region(box, left, top, right, bottom):
    x, y, w, h = card_roi(box, left, top, right - left, bottom - top)
    return x, y, x + w, y + h


def card_patch(frame, box, left, top, width, height):
    x, y, w, h = card_roi(box, left, top, width, height)
    return frame[y:y+h, x:x+w]


def _tall_card_boxes(frame, layout, partial):
    """Measure the card at the central gutter. Both long edges must be present."""
    fh, fw = frame.shape[:2]
    # Unity interpolates between the reference and height scales. The actual
    # edges give a better scale than snapping the entire viewport to a preset.
    scales = template_scales(fh)
    upper, lower = car_row_tops(layout)
    ceiling = round(227 * max(scales))
    rows = []
    for index, ref in enumerate((upper, lower)):
        start = ref + 227 - ceiling - 2 if index == 0 else ref
        if start < 7 or ref + 232 >= fh:
            continue
        band = np.subtract(frame[start:ref+3], frame[start-7:ref-4], dtype=np.int16)
        mask = (np.linalg.norm(band, axis=2) > 70).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))
        row = []
        for top, line in enumerate(mask, start):
            edges = np.diff(np.r_[0, line, 0].astype(np.int8))
            for l, r in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
                l, r = int(l), int(r)
                w = r - l
                if l < 2 or w < 340 or w > ceiling * 2 + 6:
                    continue
                complete = r <= fw - 2 and w >= 446
                if not complete and not (partial and r >= fw - 4):
                    continue
                if complete:
                    h = 227 if w <= 460 else (w+1)//2
                elif row or rows:
                    h = (row or rows)[0][3]
                else:
                    h = 227 if index else upper + 227 - top
                gutter_hi = max(3, round((fh - 720) * 0.08))
                if not 225 <= h <= ceiling + 3 or (index == 0 and not (-3 <= top + h - upper - 227 <= gutter_hi)):
                    continue
                if any(abs(l - box[0]) < 8 for box in row):
                    continue
                if top + h + 5 >= fh:
                    continue
                a, b = (l+60, r-60) if complete else (l+50, min(fw-5, r-20))
                edge = np.subtract(frame[top+h-2, a:b], frame[top+h+5, a:b], dtype=np.int16)
                if edge.size and float(np.median(np.linalg.norm(edge, axis=1))) >= 45:
                    row.append((l, top, w, h, complete))
        rows.extend(sorted(row))
    sizes = [b[3] for b in rows if b[4]]
    if sizes and max(sizes) - min(sizes) > 3:
        return []
    return rows


def _ultrawide_card_boxes(frame, partial, *, paired_layout=None):
    """Search shifted rows. Only a verified loot grid can use the lower-contrast four-edge test."""
    fh, fw = frame.shape[:2]
    windows = ((195, 228), (430, 466))
    max_width, contrast = 466, 70
    if paired_layout:
        upper, lower = car_row_tops(paired_layout)
        max_width = max(466, round(454 * max(template_scales(fh))) + 6)
        windows = ((upper-(max_width-454)//2-3, upper+33), (lower-3, lower+34))
        contrast = 34
    rows: list[tuple[int, int, int, int, bool]] = []
    for y_start, y_end in windows:
        row: list[tuple[int, int, int, int, bool]] = []
        for top in range(y_start, min(y_end, fh - 215)):
            if top < 7:
                continue
            delta = np.subtract(frame[top], frame[top - 7], dtype=np.int16)
            mask = (np.linalg.norm(delta, axis=1) > contrast).astype(np.uint8)
            mask = cv2.morphologyEx(mask[None, :], cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))[0]
            edges = np.diff(np.r_[0, mask, 0].astype(np.int8))
            for l, r in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
                l, r = int(l), int(r)
                w = r - l
                if l < 2 or w < 320 or w > max_width + 4 or any(abs(l - b[0]) < 16 for b in row):
                    continue
                # The falling edge of the upper card must not become the next row's top.
                if delta[l + 20:r - 20].mean() <= (6 if paired_layout else 30):
                    continue
                complete = 412 <= w <= max_width and r <= fw - 2
                if not complete and not (partial and r >= fw - 28 and 320 <= w < 412):
                    continue
                h_cands = ((w + 1) // 2, 218) if complete else (((row or rows)[0][3],) if (row or rows) else (218,))
                if paired_layout:
                    nominal = (w + 1)//2
                    h_cands = sorted(range(nominal-3, nominal+round(nominal*.05)+1), key=lambda h: abs(h-nominal))
                a, b = (l + 50, r - 50) if complete else (l + 40, min(fw - 5, r - 20))
                matched_h = None
                for cand_h in h_cands:
                    if top + cand_h + 5 >= fh:
                        continue
                    edge = np.subtract(frame[top + cand_h - 2, a:b], frame[top + cand_h + 5, a:b], dtype=np.int16)
                    if paired_layout:
                        if not _clear_card_edges(frame, (l, top, w, cand_h)):
                            continue
                    elif not edge.size or float(np.median(np.linalg.norm(edge, axis=1))) < 45:
                        continue
                    matched_h = cand_h
                    break
                if matched_h is not None:
                    row.append((l, top, w, matched_h, complete))
        rows.extend(sorted(row))
    sizes = [b[3] for b in rows if b[4]]
    if sizes and max(sizes) - min(sizes) > 5:
        return []
    return rows


def visible_card_boxes(image: np.ndarray, *, partial=False) -> list[tuple[int, int, int, int, bool]]:
    """Measure each row on the normalized canvas, retaining a partial right edge on request."""
    frame, layout = to_height_720p(image)
    height, canvas_w = frame.shape[:2]
    if height > 730:
        return _tall_card_boxes(frame, layout, partial)
    # A shifted upper card's bottom border can look like a complete lower
    # card in the standard windows. Prefer a measured wide grid on these screens.
    wide = _ultrawide_card_boxes(frame, partial) if layout.is_ultrawide else []
    if any(full and y < height // 2 for _, y, _, _, full in wide):
        return wide
    boxes = []
    for ref in (194, 435):
        center = round(layout.y_to_canvas(ref, "center"))
        row = []
        for top in range(center - 10, center + 11):
            delta = np.subtract(frame[top], frame[top-7], dtype=np.int16)
            mask = (np.linalg.norm(delta, axis=1) > 34).astype(np.uint8)
            mask = cv2.morphologyEx(mask[None, :], cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))[0]
            boundaries = np.diff(np.r_[0, mask, 0].astype(np.int8))
            for left, right in zip(np.flatnonzero(boundaries == 1), np.flatnonzero(boundaries == -1)):
                left, right = int(left), int(right)
                width = right - left
                full = 412 <= width <= 472 and right <= canvas_w - 2
                if left < 2 or not (full or partial and right >= canvas_w - 4 and 340 <= width <= 472):
                    continue
                if any(abs(left - other[0]) < 14 for other in row):
                    continue
                # Reject the falling edge of the previous row. Measure the lower edge
                # independently so rounded or clipped corners do not set the ROI scale.
                if delta[left+45:right-45].mean() <= 6:
                    continue
                nominal = (width+1)//2 if full else next((b[3] for b in row or boxes), 227)
                lo, hi = max(215, nominal-12), min(238, nominal+12)
                band = frame[top+lo-1:top+hi+1, left+50:right-50]
                steps = cv2.absdiff(band[1:], band[:-1]).max(axis=2)
                strength = (steps > 28).mean(axis=1)
                h = lo + int(np.argmax(strength - .025 * abs(np.arange(lo, hi+1) - nominal)))
                if (full and abs(width - 2*h) > .06*width) or strength[h-lo] < .5:
                    continue
                row.append((left, top, width, h, full))
        boxes.extend(sorted(row))
    return boxes or wide


def detect_cards(image: np.ndarray) -> list[tuple[int, int, int, int]]:
    return [box[:4] for box in visible_card_boxes(image) if box[4]]


def fuel_fraction(text):
    """Fraction-only API. Non-numeric empty markers have no denominator."""
    current, tank = fuel_pair(text)
    return (current, tank) if tank is not None else None


def column_pitch(boxes):
    """Use only neighbouring, complete cards in the same row."""
    gaps = [b[0]-a[0] for a in boxes for b in boxes
            if abs(a[1]-b[1]) <= 5 and a[2] <= b[0]-a[0] <= 1.12*a[2]]
    return round(float(np.median(gaps))) if gaps else None


def _clear_card_edges(frame, box):
    """A measured full card must have four visible edges and an unobscured body."""
    x, y, w, h = box
    fh, fw = frame.shape[:2]
    if min(x, y, fw - x - w, fh - y - h) < 4 or abs(w - 2*h) > .055*w:
        return False
    overlay = capture_overlay(frame)
    if overlay:
        l, t, r, b = overlay
        if l < x+w and r > x and t < y+h and b > y:
            return False
    cols, rows = slice(x+6, x+w-6), slice(y+5, y+h-5)
    edges = ((frame[y+2, cols], frame[y-4, cols]),
             (frame[y+h-3, cols], frame[y+h+3, cols]),
             (frame[rows, x+2], frame[rows, x-3]),
             (frame[rows, x+w-3], frame[rows, x+w+3]))
    if any((cv2.absdiff(inner, outer).max(axis=1) > 26).mean() < .94 for inner, outer in edges):
        return False
    body = card_patch(frame, box, 146, 91, 68, 54)
    return bool(body.size and cv2.meanStdDev(body)[1].max() > 12)


def event_card_boxes(frame, ocr):
    """An event garage can end with a single upper card. Require four edges and a local name."""
    from .screen_evidence import Evidence

    canvas, layout = to_height_720p(frame)
    words = Evidence.for_frame(ocr, canvas)
    if "车辆选择" not in words.all_text or "选择参与此赛事的车辆" not in words.all_text:
        return []
    if selected_league(canvas) is not None:
        return []
    boxes = _ultrawide_card_boxes(canvas, partial=False, paired_layout=layout)
    return [box[:4] for box in boxes if box[4] and
            any(w.text for w in words.region(card_region(box[:4], 300, 120, 445, 176), .55))]


def _paired_loot_boxes(frame, ocr):
    """Recover complete columns only. A clipped or unpaired row cannot name a slot."""
    from .screen_evidence import Evidence

    _, layout = to_height_720p(frame)
    boxes = [b[:4] for b in _ultrawide_card_boxes(frame, partial=False, paired_layout=layout) if b[4]]
    if not boxes or len(boxes) % 2:
        return []
    n = len(boxes) // 2
    ev = Evidence.for_frame(ocr, frame)
    for upper, lower in zip(boxes[:n], boxes[n:]):
        if any(abs(upper[i] - lower[i]) > 3 for i in (0, 2, 3)):
            return []
        if not .02 * upper[3] <= lower[1] - upper[1] - upper[3] <= .10 * upper[3]:
            return []
        if not any(ev.value(card_region(box, 10, 28, 201, 86), current_score, .70)
                   for box in (upper, lower)):
            return []
    for row in (boxes[:n], boxes[n:]):
        if any(abs(b[1] - row[0][1]) > 3 for b in row):
            return []
    return boxes


CAR_BRAND_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("scuderiacameronglickenhaus", "glickenhaus", "scg"),
    ("dsautomobiles", "ds"),
    ("mercedesbenz", "mercedesamg"),
    ("automobilipininfarina", "pininfarina"),
    ("fvfrangivento", "fv"),
    ("infernoautomobili", "inferno"),
    ("spaniagta", "gta"),
    ("artmachinesbyjannarelly", "jannarelly"),
    ("bxr", "bailey"),
    ("acura", "honda"),
)

OCR_VEHICLE_KEY_FIXES: dict[str, str] = {
    "proqor1": "pragar1",
    "progor1": "pragar1",
    "proggr1": "pragar1",
    "hyundailoniq5n": "hyundaiioniq5n",
}


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", value).casefold())


def normalize_vehicle_key(value: str) -> str:
    """Accent- and trademark-stripped alphanumeric key for vehicle name matching."""
    cleaned = re.sub(r"[™®©]", "", value)
    decomposed = "".join(
        ch for ch in unicodedata.normalize("NFKD", cleaned)
        if unicodedata.category(ch) != "Mn"
    )
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", decomposed).casefold())


def _brand_alias_variants(key: str) -> tuple[str, ...]:
    """Return canonical key plus equivalent manufacturer-prefix variants."""
    if not key:
        return ()
    variants: list[str] = [key]
    for group in CAR_BRAND_ALIAS_GROUPS:
        for prefix in sorted(group, key=len, reverse=True):
            if key.startswith(prefix) and len(key) > len(prefix):
                rest = key[len(prefix):]
                for alt in group:
                    if alt != prefix:
                        candidate = alt + rest
                        if candidate not in variants:
                            variants.append(candidate)
                return tuple(variants)
    return tuple(variants)


def is_lego_technic_title(title: str) -> bool:
    """Return True if a catalog title represents a LEGO Technic twin car."""
    k = _key(title)
    return "lego" in k or "technic" in k


def is_lego_technic_card(
    ocr: list[dict[str, Any]],
    card_box: tuple[int, int, int, int],
    *,
    min_confidence: float = 0.65,
) -> bool:
    """Detect whether a vehicle card carries the LEGO Technic badge in its upper band."""
    x, y, width, height = card_box
    badge_roi = (x, y, width, max(1, int(round(height * 0.55))))
    for item in ocr:
        if item.get("confidence", 0.0) < min_confidence:
            continue
        if not _inside(item, badge_roi):
            continue
        tok = _key(str(item.get("text", "")))
        if "lego" in tok or "technic" in tok:
            return True
    return False


def filter_catalog_for_lego(
    catalog: list[dict[str, Any]],
    card_is_lego: bool | None,
) -> list[dict[str, Any]]:
    """Filter catalog to LEGO Technic or non-LEGO cars when the card badge state is known."""
    if card_is_lego is True:
        filtered = [car for car in catalog if is_lego_technic_title(car["title"])]
        return filtered or catalog
    if card_is_lego is False:
        filtered = [car for car in catalog if not is_lego_technic_title(car["title"])]
        return filtered or catalog
    return catalog


def match_vehicle(ocr: list[dict[str, Any]], catalog: list[dict[str, Any]],
                  league: League | None = None) -> dict[str, Any] | None:
    parts = [item["text"] for item in sorted(ocr, key=lambda item: item["box"][1])
             if item["confidence"] >= .7 and re.search(r"[A-Za-z0-9]", item["text"])]
    observed = _key(" ".join(parts))
    observed = OCR_VEHICLE_KEY_FIXES.get(observed, observed)
    if not observed or not catalog:
        return None
    observed_ascii = OCR_VEHICLE_KEY_FIXES.get(
        normalize_vehicle_key(" ".join(parts)),
        normalize_vehicle_key(" ".join(parts)),
    )
    variants = _brand_alias_variants(observed)
    def _best_ratio(title: str) -> float:
        target_key = _key(title)
        best = SequenceMatcher(None, observed, target_key).ratio()
        if best < 1.0:
            if len(variants) > 1:
                for alt in variants[1:]:
                    r = SequenceMatcher(None, alt, target_key).ratio()
                    if r > best:
                        best = r
            target_ascii = normalize_vehicle_key(title)
            if observed_ascii != observed or target_ascii != target_key:
                for alt in _brand_alias_variants(observed_ascii):
                    r = SequenceMatcher(None, alt, target_ascii).ratio()
                    if r > best:
                        best = r
        return best

    scored = sorted(((_best_ratio(car["title"]), car)
                     for car in catalog), key=lambda pair: pair[0], reverse=True)
    score, car = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    # A unique complete name outranks a near-named variant (Nevera/Nevera R).
    # Keep the ambiguity margin for every non-exact reading and exact ties.
    unique_exact = score == 1.0 and second < 1.0
    if league is None and not unique_exact and len(observed) >= 6:
        # The badge can be pure artwork. Match the entire model across the supplied
        # catalog, including near matches below the picker's confidence threshold.
        suffixes = [row for row in catalog if _key(row["title"]).endswith(observed)]
        if len(suffixes) > 1:
            return None
        if suffixes:
            car = suffixes[0]
            return {"id": car["id"], "title": car["title"], "confidence": .90}
    if score < .78 or (score - second < .05 and not unique_exact):
        if len(observed) < 6:
            return None
        matches = [row for row in catalog if league is not None and row["league"] == league.label
                   and any(_key(row["title"]).startswith(v) for v in variants)]
        if len(matches) == 1:
            car, score = matches[0], .8
        else:
            # Brand logos are often read poorly (e.g. Praga -> Proqo) while
            # the distinctive model line remains legible. Require an exact,
            # unique model suffix within the applicable catalog.
            model = _key(parts[-1]) if len(parts) >= 2 else ""
            suffix_matches = ([row for row in catalog if (league is None or row["league"] == league.label)
                               and _key(row["title"]).endswith(model)]
                              if len(model) >= 6 else [])
            if len(suffix_matches) != 1:
                return None
            car, score = suffix_matches[0], .90 if league is None else .85
    return {"id": car["id"], "title": car["title"], "confidence": round(score, 3)}


def _inside(item: dict[str, Any], roi: tuple[int, int, int, int]) -> bool:
    x, y, width, height = item["box"]
    center_x, center_y = x + width / 2, y + height / 2
    return roi[0] <= center_x <= roi[0] + roi[2] and roi[1] <= center_y <= roi[1] + roi[3]


def parse_fuel(items: list[dict[str, Any]]) -> int | None:
    values = {fuel_pair(item["text"])[0] for item in items} - {None}
    if 0 in values:
        return 0
    return values.pop() if len(values) == 1 else None


def read_page(image: np.ndarray, ocr: list[dict[str, Any]],
              catalog: list[dict[str, Any]],
              retry_ocr: Callable[[tuple[int, int, int, int]], list[dict[str, Any]]] | None = None,
              ) -> list[dict[str, Any]]:
    """The public garage reader retains its original four-argument contract."""
    return read_card_records(image, ocr, catalog, retry_ocr)


def read_card_records(image, ocr, catalog, retry_ocr=None, *, boxes=None, paired_loot=False, retry_fuel=True):
    """Read measured cards once. A dedicated fuel reader can own all fraction retries."""
    frame, layout = to_height_720p(image)
    league = selected_league(frame)
    result = []
    if boxes is None:
        boxes = detect_cards(frame)
    if not boxes and paired_loot and league is None:
        boxes = _paired_loot_boxes(frame, ocr)
    for x, y, width, height in boxes:
        box = x, y, width, height
        name_roi = card_roi(box, 305, 122, 135, 52)
        fuel_roi = card_roi(box, 8, 177, 118, 48)
        names = [item for item in ocr if _inside(item, name_roi)]
        fuels = [item for item in ocr if _inside(item, fuel_roi)]
        card_catalog = filter_catalog_for_lego(
            catalog,
            True if is_lego_technic_card(ocr, (x, y, width, height)) else None,
        )
        vehicle = match_vehicle(names, card_catalog, league)
        fuel = parse_fuel(fuels)
        if retry_fuel and fuel is None:
            # A bare "717" needs both a green pill and visible slash ink.
            pair = card_fuel(Evidence.for_frame(fuels, frame), frame, box)
            if pair:
                fuel = pair[0]
        if retry_ocr is not None and (vehicle is None or vehicle["confidence"] < .98):
            local = match_vehicle(retry_ocr(name_roi), card_catalog, league)
            if local is not None and (vehicle is None or local["confidence"] >= .9):
                vehicle = local
        if fuel is None and retry_ocr is not None and retry_fuel:
            fuel = parse_fuel(retry_ocr(fuel_roi))
        result.append({"vehicle": vehicle,
                       "fuel": fuel,
                       "card": [x, y, width, height],
                       "target": list(Rect(x, y, width, height).safe_vehicle_point())})
    return result
