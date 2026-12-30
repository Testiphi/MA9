"""Classic multiplayer viewport geometry and per-card evidence."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Any, Iterable, Mapping, Sequence

import cv2
import numpy as np

from .mp_classic_screen import (
    MP_BLUEPRINT_CLOSE_ROI_720P, MP_OWNED_TOGGLE_ROI_720P, _parse_comma_int, selected_league,
)
from .vehicle_screen import card_patch, card_region, card_roi, car_row_tops, fuel_fraction, visible_card_boxes
from .screen_evidence import Evidence
from .viewport import to_height_720p, try_to_height_720p


# ---------------------------------------------------------------------------
# Visual car-list card scanner & league divider detector (1280x720)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class MPCardVisual:
    """Visual features of one car card on the Multiplayer car selection grid."""

    row: int
    box: tuple[int, int, int, int]
    fully_visible: bool
    fuel_status: str  # "HAS_OIL" | "NO_OIL" | "UNKNOWN"
    fuel_lime_px: int
    gold_max: bool
    is_event_free_try: bool
    stars_lit: int
    stars_total: int
    rating: int | None
    safe_target: tuple[int, int]
    vehicle_id: str | None = None
    vehicle_title: str | None = None
    priority_index: int | None = None

    @property
    def is_full_star(self) -> bool:
        """True when gold-maxed or all visible star slots (>=3) are lit."""
        return bool(self.gold_max or (self.stars_total >= 3 and self.stars_lit >= self.stars_total))

    def rank_sort_key(self) -> tuple[int, int, int, int, int]:
        """Sort descending: HAS_OIL -> custom priority -> current rating -> rightmost."""
        has_prio = 1 if self.priority_index is not None else 0
        prio_score = -int(self.priority_index) if self.priority_index is not None else -10_000
        return (
            1 if self.fuel_status == "HAS_OIL" else 0,
            has_prio,
            prio_score,
            self.rating if self.rating is not None else 0,
            self.box[0],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "row": self.row,
            "box": list(self.box),
            "fully_visible": self.fully_visible,
            "fuel_status": self.fuel_status,
            "fuel_lime_px": self.fuel_lime_px,
            "gold_max": self.gold_max,
            "is_full_star": self.is_full_star,
            "is_event_free_try": self.is_event_free_try,
            "stars_lit": self.stars_lit,
            "stars_total": self.stars_total,
            "rating": self.rating,
            "safe_target": list(self.safe_target),
            "vehicle_id": self.vehicle_id,
            "vehicle_title": self.vehicle_title,
            "priority_index": self.priority_index,
        }


def _norm_car_key(text: str | None, aliases: Mapping[str, str] | None = None) -> str:
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", str(text))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[™®©]", "", s).upper()
    s = re.sub(r"[^A-Z0-9]+", " ", s).strip()
    if aliases:
        for src, dst in aliases.items():
            src_u = re.sub(r"[^A-Z0-9]+", " ", str(src).upper()).strip()
            dst_u = re.sub(r"[^A-Z0-9]+", " ", str(dst).upper()).strip()
            if src_u and src_u in s:
                s = s.replace(src_u, dst_u)
    return re.sub(r"\s+", " ", s).strip()




def match_priority_car_index(
    card_title: str | None,
    league_priorities: Sequence[str],
    *,
    aliases: Mapping[str, str] | None = None,
) -> int | None:
    """Return 0-based priority index if ``card_title`` matches an entry in ``league_priorities``."""
    norm_title = _norm_car_key(card_title, aliases)
    if not norm_title or not league_priorities:
        return None
    title_compact = norm_title.replace(" ", "")
    title_is_lego = "LEGO" in norm_title or "TECHNIC" in norm_title

    for idx, entry in enumerate(league_priorities):
        norm_entry = _norm_car_key(entry, aliases)
        if not norm_entry:
            continue
        entry_is_lego = "LEGO" in norm_entry or "TECHNIC" in norm_entry
        if entry_is_lego != title_is_lego:
            continue
        match_entry = (
            re.sub(r"\b(?:LEGO|TECHNIC)\b", " ", norm_entry).strip()
            if entry_is_lego
            else norm_entry
        )
        match_entry = re.sub(r"\s+", " ", match_entry).strip()
        entry_compact = match_entry.replace(" ", "")
        # Require exact token-boundary match for very short codes (<=3 chars like S7, D8, 9X8, B95, FP1, 21C)
        if len(entry_compact) <= 3:
            tokens = set(norm_title.split())
            if match_entry in tokens or re.search(rf"\b{re.escape(match_entry)}\b", norm_title):
                return idx
        elif entry_compact and entry_compact in title_compact:
            return idx
    return None


def _parse_card_title_from_ocr(
    ocr_words: Iterable[Mapping[str, Any]],
    card_box: tuple[int, int, int, int],
) -> str | None:
    x, y, w, h = card_box
    # Nameplate sits on the right-side blueprint/class sub-card: x in [x+265..x+455], y in [y+95..y+190]
    tx0, ty0, _, ty1 = card_region(card_box, 255, 95, 454, 190)
    tx1 = x + w
    hits: list[tuple[float, str]] = []
    for item in ocr_words:
        box = item.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        if not (tx0 <= cx <= tx1 and ty0 <= cy <= ty1):
            continue
        txt = unicodedata.normalize("NFKC", str(item.get("text", ""))).strip()
        if not txt or txt in ("D", "C", "B", "A", "S", "R", "最高", "图纸"):
            continue
        if re.fullmatch(r"\d+\s*/\s*\d+", txt):
            continue
        hits.append((cy, txt))
    if not hits:
        return None
    hits.sort(key=lambda pair: pair[0])
    return " ".join(txt for _, txt in hits)


def find_league_dividers(frame: np.ndarray, *, bgr: bool = True) -> list[int]:
    """Detect x-positions of vertical dotted league dividers between rank sections."""
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]
    height, width = f.shape[:2]
    y0 = max(0, int(round(layout.y_to_canvas(200, "center"))))
    y1 = min(height, int(round(layout.y_to_canvas(640, "center"))))
    from .vision import control_pixels
    band = f[y0:y1]
    dark = cv2.inRange(band, (0, 0, 0), (94, 64, 44))
    # Test only the sampled columns for white dashes. Preserve the raw dark
    # channel and both density tests, including their exact integer cutoffs.
    sampled = control_pixels(f, band[:, 40:width-40:4])
    white = cv2.inRange(sampled, (221, 221, 221), (255, 255, 255))
    hits = ((np.count_nonzero(dark[:, 40:width-40:4], axis=0) * 100 >= 55 * band.shape[0])
            & (np.count_nonzero(white, axis=0) >= 10))
    candidates = []
    for col in np.flatnonzero(hits):
        x = 40 + int(col) * 4
        if cv2.countNonZero(dark[:, x-20:x+20]) * 100 >= 45 * 40 * band.shape[0]:
            candidates.append(x)

    # Cluster adjacent hits within 30px into divider centers
    dividers: list[int] = []
    for x in candidates:
        if not dividers or (x - dividers[-1]) > 36:
            dividers.append(x)
        else:
            dividers[-1] = (dividers[-1] + x) // 2
    return dividers


def _detect_visible_card_boxes(frame_bgr: np.ndarray) -> list[tuple[int, int, int, int, bool]]:
    return visible_card_boxes(frame_bgr, partial=True)


def _count_card_stars(frame_bgr: np.ndarray, left: int, top: int, card_height=227) -> tuple[int, int]:
    height, width = frame_bgr.shape[:2]
    lit = slots = 0
    for idx in range(6):
        sx, sy = card_roi((left, top, 0, card_height), 18 + 20 * idx, 18, 0, 0)[:2]
        if not (4 <= sx < width - 4 and 4 <= sy < height - 4):
            break
        patch = frame_bgr[sy - 4 : sy + 5, sx - 4 : sx + 5]
        r = patch[:, :, 2].astype(np.int16)
        g = patch[:, :, 1].astype(np.int16)
        b = patch[:, :, 0].astype(np.int16)
        gold_px = int(np.sum((r >= 200) & (g >= 160) & (b <= 120)))
        gray_px = int(np.sum((r >= 100) & (r <= 175) & (np.abs(r - g) < 20) & (np.abs(g - b) < 25)))
        if gold_px >= 6:
            lit += 1
            slots += 1
        elif gray_px >= 6:
            slots += 1
    return lit, slots


def _parse_card_rating_from_ocr(
    ocr_words: Iterable[Mapping[str, Any]],
    card_box: tuple[int, int, int, int],
) -> int | None:
    x, y, w, h = card_box
    # Rating box sits at top-left of card: (x+10..x+195, y+30..y+80)
    rx0, ry0, rx1, ry1 = card_region(card_box, 10, 30, 200, 85)
    for item in ocr_words:
        box = item.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        if not (rx0 <= cx <= rx1 and ry0 <= cy <= ry1):
            continue
        txt = unicodedata.normalize("NFKC", str(item.get("text", "")))
        # Current rating appears before '/' if present (e.g. "3,561/3,601" -> 3561)
        head = txt.split("/")[0].split("／")[0]
        val = _parse_comma_int(head, lo=500, hi=6000)
        if val is not None:
            return val
    return None


def recheck_gold_card_rating(frame, card, catalog, read_line):
    """A three-digit suffix is not a score. Accept only two exact numeric reads."""
    if (not card.fully_visible or not card.gold_max or card.is_event_free_try
            or type(card.rating) is not int or not 500 <= card.rating <= 999 or not catalog):
        return card
    key = _norm_car_key(card.vehicle_title)
    matches = [maximum for name, maximum, _ in catalog if name == key]
    disputed = not matches and re.search(r"[A-Za-z]I[a-z]", card.vehicle_title or "")
    if not disputed and (len(matches) != 1 or not 1000 <= matches[0] <= 6000 or matches[0] % 1000 != card.rating):
        return card
    from .viewport import action_layout
    if not action_layout(frame):
        return card
    roi = card_roi(card.box, 24, 34, 69, 32)
    values = []
    for model in ("", "english_v4"):
        lines = read_line(frame, roi, model)
        if len(lines) != 1 or lines[0].get("confidence", 0) < .95:
            return card
        text = unicodedata.normalize("NFKC", str(lines[0].get("text") or "")).strip()
        if not re.fullmatch("[1-6],?[0-9]{3}", text):
            return card
        values.append(int(text.replace(",", "")))
    if values[0] != values[1] or values[0] % 1000 != card.rating or values[0] > 6000:
        return card
    if disputed:
        from .mp_detail_match import confirms_list_rating
        if not confirms_list_rating(frame, card.to_dict(), catalog, values[0],
                                    lambda pixels, rect: read_line(pixels, rect, "english_v4")):
            return card
    elif values[0] != matches[0]:
        return card
    from dataclasses import replace
    return replace(card, rating=values[0])


def _fuel_status(evidence, box, lime_px):
    fractions = {fuel_fraction(word.text) for word in evidence.region(card_region(box, 6, 177, 97, 224), 0)
                 if re.search(r"\d", word.text)}
    if len(fractions) > 1:
        return "UNKNOWN"
    if fractions and None not in fractions:
        return "HAS_OIL" if fractions.pop()[0] else "NO_OIL"
    scale = (box[3] / 227) ** 2
    if lime_px >= 350 * scale:
        return "HAS_OIL"
    return "NO_OIL" if lime_px <= 120 * scale else "UNKNOWN"


def scan_mp_viewport(
    frame: np.ndarray,
    *,
    ocr_words: Iterable[Mapping[str, Any]] = (),
    league_priorities: Sequence[str] = (),
    name_aliases: Mapping[str, str] | None = None,
    bgr: bool = True,
) -> dict[str, Any]:
    """Scan the current Multiplayer car-selection viewport for league, dividers, and cards."""
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]
    row_split = int(round(layout.y_to_canvas(300, "center")))

    league = selected_league(f)
    dividers = find_league_dividers(f, bgr=True)
    raw_boxes = _detect_visible_card_boxes(f)
    ocr_list = list(ocr_words or ())
    evidence = Evidence.for_frame(ocr_list, f)

    cards: list[MPCardVisual] = []
    for x, y, w, h, full in raw_boxes:
        row = 0 if y < row_split else 1
        box = (x, y, w, h)
        pill = card_patch(f, box, 10, 185, 75, 30)
        b, g, r = pill[:, :, 0], pill[:, :, 1], pill[:, :, 2]
        lime_px = int(np.sum((g >= 180) & (r >= 110) & (b <= 90)))
        fuel_status = _fuel_status(evidence, box, lime_px)

        top_strip = card_patch(f, box, 150, 8, 100, 8)
        gold_max = bool(
            top_strip.size > 0
            and top_strip[:, :, 2].mean() >= 190
            and top_strip[:, :, 1].mean() >= 135
            and top_strip[:, :, 0].mean() <= 80
        )

        edge = card_patch(f, box, 50, 2, 150, 4)
        is_event_free_try = bool(
            edge.size > 0
            and edge[:, :, 2].mean() >= 180
            and edge[:, :, 1].mean() <= 60
            and 40 <= edge[:, :, 0].mean() <= 120
        )

        stars_lit, stars_total = _count_card_stars(f, x, y, h)
        rating = _parse_card_rating_from_ocr(ocr_list, (x, y, w, h)) if ocr_list else None
        title = _parse_card_title_from_ocr(ocr_list, (x, y, w, h)) if ocr_list else None
        prio_idx = (
            match_priority_car_index(title, league_priorities, aliases=name_aliases)
            if (title and league_priorities)
            else None
        )
        # Match main_card_point on the measured body, never the blueprint area.
        tap_x, tap_y = x + round(.34 * w), y + round(.61 * h)

        cards.append(
            MPCardVisual(
                row=row,
                box=(x, y, w, h),
                fully_visible=full,
                fuel_status=fuel_status,
                fuel_lime_px=lime_px,
                gold_max=gold_max,
                is_event_free_try=is_event_free_try,
                stars_lit=stars_lit,
                stars_total=stars_total,
                rating=rating,
                safe_target=(tap_x, tap_y),
                vehicle_title=title,
                priority_index=prio_idx,
            )
        )

    return {
        "selected_league": league.label if league is not None else None,
        "selected_league_enum": league,
        "row_tops": tuple(next((c.box[1] for c in cards if c.row == r and c.fully_visible), ref)
                          for r, ref in enumerate(car_row_tops(layout))),
        "dividers": dividers,
        "cards": cards,
    }


def filter_cards_left_of_divider(
    cards: Sequence[MPCardVisual],
    dividers: Sequence[int],
    *,
    min_divider_x: int = 360,
    margin_x: int = 20,
) -> list[MPCardVisual]:
    """Keep only cards strictly left of the first right-side league divider."""
    right_div = next((d for d in sorted(dividers) if d >= min_divider_x), None)
    if right_div is None:
        return list(cards)
    return [c for c in cards if (c.box[0] + c.box[2] // 2) <= (right_div - margin_x)]


def is_owned_filter_enabled_visual(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Check whether the top-right 'owned only' car toggle is active (dark bg vs white bg)."""
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]
    x, y, w, h = layout.roi_xywh_to_canvas(MP_OWNED_TOGGLE_ROI_720P, "right", v_anchor="top")
    from .vision import control_pixels
    patch = control_pixels(f, f[y : y + h, x : x + w])
    # When OFF: broad bright white tile (mean luminance > 170).
    # When ON: dark navy interior with white car outline (mean luminance < 130).
    white_frac = float(np.mean(np.all(patch >= 220, axis=2)))
    return white_frac < 0.45




def is_blueprint_modal_open(frame: np.ndarray, *, bgr: bool = True) -> bool:
    """Detect the accidental '从哪里能获得图纸?' modal via its top-right pink close triangle."""
    f, layout = to_height_720p(frame)
    if not bgr:
        f = f[:, :, ::-1]
    if selected_league(f) is not None:
        return False
    x, y, w, h = layout.roi_xywh_to_canvas(MP_BLUEPRINT_CLOSE_ROI_720P, "center", v_anchor="center")
    patch = f[y : y + h, x : x + w]
    r = patch[:, :, 2].astype(np.int16)
    g = patch[:, :, 1].astype(np.int16)
    b = patch[:, :, 0].astype(np.int16)
    pink_frac = float(np.mean((r >= 195) & (g <= 70) & (b >= 45) & (b <= 135)))
    white_frac = float(np.mean((r >= 225) & (g >= 225) & (b >= 225)))
    return pink_frac >= 0.35 and white_frac >= 0.02




def _same_ordered_card(before, after, card):
    """On a repeated OCR match, independently verify the complete card and tap area."""
    if before is None or not card.fully_visible:
        return False
    before_c, _ = try_to_height_720p(before)
    after_c, _ = try_to_height_720p(after)
    if before_c is None or after_c is None or after_c.shape != before_c.shape:
        return False
    canvas_h, canvas_w = before_c.shape[:2]
    x, y, w, h = card.box
    tx, ty = card.safe_target
    if (w < 430 or h < 220 or x < 0 or y < 0 or x+w > canvas_w or y+h > canvas_h
            or not (x+40 <= tx < x+w-40 and y+35 <= ty < y+h-35)):
        return False
    if (x, y, w, h, True) not in _detect_visible_card_boxes(after_c):
        return False
    # Animated highlights on neighboring cards can flip the six page pixels.
    # Require aligned content at identity, rank, fuel and touch regions.
    for left, top, width, height, minimum in (
            (x, y, w, h, .99), (*card_roi(card.box, 280, 34, 150, 150), .985),
            (*card_roi(card.box, 5, 25, 120, 55), .995), (*card_roi(card.box, 5, 184, 90, 35), .995),
            (tx-40, ty-35, 80, 70, .995)):
        a = before_c[top:top+height, left:left+width]
        b = after_c[top:top+height, left:left+width]
        if a.std(axis=(0, 1)).max() < 8 or not cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] >= minimum:
            return False
    return True
