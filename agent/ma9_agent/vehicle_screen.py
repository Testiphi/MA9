"""Read car names and fuel from a multiplayer list with one OCR call per page."""

from __future__ import annotations

from difflib import SequenceMatcher
import re
import unicodedata
from typing import Any, Callable

import cv2
import numpy as np

from .models import League, Rect
from .viewport import to_height_720p


LEAGUE_CENTERS = (560, 616, 671, 727, 782, 837, 893, 948, 1003)


def normalize(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    if abs(width / height - 16 / 9) > .03:
        raise ValueError(f"expected a 16:9 game frame, got {width}x{height}")
    return image if (width, height) == (1280, 720) else cv2.resize(image, (1280, 720))


def selected_league(image: np.ndarray) -> League | None:
    frame, layout = to_height_720p(image)
    matches = []
    for league, x in zip(League, LEAGUE_CENTERS):
        px, py = layout.point_to_canvas((x, 132), "center", v_anchor="top")
        blue, green, red = map(int, frame[py, px])
        if red >= 190 and green < 80 and blue >= 55:
            matches.append(league)
    return matches[0] if len(matches) == 1 else None


def detect_cards(image: np.ndarray) -> list[tuple[int, int, int, int]]:
    canvas, layout = to_height_720p(image)
    frame = canvas.astype(np.int16)
    height, canvas_w = frame.shape[:2]
    boxes = []
    for ref_top in (195, 432):
        top = int(round(layout.y_to_canvas(ref_top, "center")))
        if top < 7 or top + 232 >= height:
            continue
        difference = np.linalg.norm(frame[top] - frame[top - 7], axis=1)
        mask = (difference > 70).astype(np.uint8)
        mask = cv2.morphologyEx(mask[None, :], cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))[0]
        boundaries = np.diff(np.r_[0, mask, 0].astype(np.int8))
        for left, right in zip(np.flatnonzero(boundaries == 1), np.flatnonzero(boundaries == -1)):
            width = int(right - left)
            if not 446 <= width <= 460 or left < 2 or right > canvas_w - 2:
                continue
            inside = frame[top + 225, left + 60:right - 60]
            outside = frame[top + 232, left + 60:right - 60]
            if float(np.median(np.linalg.norm(inside - outside, axis=1))) < 45:
                continue
            boxes.append((int(left), top, width, 227))
    return sorted(boxes, key=lambda box: (box[1], box[0]))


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
    if score < .78 or (score - second < .05 and not unique_exact):
        if league is None or len(observed) < 6:
            return None
        matches = [row for row in catalog if row["league"] == league.label
                   and any(_key(row["title"]).startswith(v) for v in variants)]
        if len(matches) == 1:
            car, score = matches[0], .8
        else:
            # Brand logos are often read poorly (e.g. Praga -> Proqo) while
            # the distinctive model line remains legible. Require an exact,
            # unique model suffix within this league before accepting it.
            model = _key(parts[-1]) if len(parts) >= 2 else ""
            suffix_matches = ([row for row in catalog if row["league"] == league.label
                               and _key(row["title"]).endswith(model)]
                              if len(model) >= 6 else [])
            if len(suffix_matches) != 1:
                return None
            car, score = suffix_matches[0], .85
    return {"id": car["id"], "title": car["title"], "confidence": round(score, 3)}


def _inside(item: dict[str, Any], roi: tuple[int, int, int, int]) -> bool:
    x, y, width, height = item["box"]
    center_x, center_y = x + width / 2, y + height / 2
    return roi[0] <= center_x <= roi[0] + roi[2] and roi[1] <= center_y <= roi[1] + roi[3]


def parse_fuel(items: list[dict[str, Any]]) -> int | None:
    for item in items:
        match = re.search(r"(-?\d+)\s*[/／]\s*(-?\d+)", item["text"])
        if match:
            current, maximum = map(int, match.groups())
            if 0 <= current <= maximum and maximum > 0:
                return current
    return None


def read_page(image: np.ndarray, ocr: list[dict[str, Any]],
              catalog: list[dict[str, Any]],
              retry_ocr: Callable[[tuple[int, int, int, int]], list[dict[str, Any]]] | None = None
              ) -> list[dict[str, Any]]:
    frame, _ = to_height_720p(image)
    league = selected_league(frame)
    result = []
    for x, y, width, height in detect_cards(frame):
        name_roi = (x + 305, y + 122, 135, 52)
        fuel_roi = (x + 8, y + 177, 90, 48)
        names = [item for item in ocr if _inside(item, name_roi)]
        fuels = [item for item in ocr if _inside(item, fuel_roi)]
        card_catalog = filter_catalog_for_lego(
            catalog,
            True if is_lego_technic_card(ocr, (x, y, width, height)) else None,
        )
        vehicle = match_vehicle(names, card_catalog, league)
        fuel = parse_fuel(fuels)
        if retry_ocr is not None and (vehicle is None or vehicle["confidence"] < .98):
            local = match_vehicle(retry_ocr(name_roi), card_catalog, league)
            if local is not None and (vehicle is None or local["confidence"] >= .9):
                vehicle = local
        if fuel is None and retry_ocr is not None:
            fuel = parse_fuel(retry_ocr(fuel_roi))
        result.append({"vehicle": vehicle,
                       "fuel": fuel,
                       "card": [x, y, width, height],
                       "target": list(Rect(x, y, width, height).safe_vehicle_point())})
    return result
