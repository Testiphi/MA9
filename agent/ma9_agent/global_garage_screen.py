"""Offline, read-only parser for the 1280x720 Global Garage "current page".

Pure offline: a frame, an injected OCR observation list
(``{"text", "confidence", "box"}`` with ``box = [x, y, width, height]``) and a
read-only catalog in, structured observations out.  No controller, device, ADB
connection or Maa pipeline is opened, and every result carries
``executable: false`` -- no click target and no operation instruction is emitted.
Page detection ignores file names, image hashes and the private car count (293).

Field geometry is calibrated against the real frames of
``captures/global_garage`` (OpenCV measurement plus a visual pass over cropped
cards; see the 05AJ evidence ``calibration.json`` and ``repair1/``):

* two card rows at y ``225..423`` and ``441..640``, card width ~400-420 on a
  ~420 px pitch, horizontal origin moving with the scroll -- columns are never
  assumed to be at fixed x;
* the blueprint thumbnail occupies the card's right ~125 px (``x+w-126 ..
  x+w-4``); its lower-left carries the class badge square (``x+w-118, y+78 ..
  x+w-84, y+124`` -> letter), the vehicle name sits just below it
  (``y+110 .. y+162``), the performance plate is top-left (``x+10, y+24 ..
  x+168, y+58``), fuel is bottom-left (``x+4, y+156 .. x+58, y+192``) and the
  blueprint count/marker is bottom-right (``x+w-128, y+150 .. x+w-4, y+186``);
* star-region diagnostics search at most six positions with the first centre
  at ``x+14`` and pitch ~``16.6`` px; this does not establish the actual number
  of slots. Numeric stars remain unknown until total-slot evidence is validated;
* on every garage-list frame the header band ``[100, 86, 1116, 56]`` is a bright
  uniform strip (mean BGR ~= [161, 155, 147]) that is much brighter than the top
  strip, while the filter panel darkens it (~= [82, 36, 9]) over a darkened
  backdrop and draws flat card bands (no horizontal texture at y=300/520);
* the "已拥有" checkbox at ``[314, 188, 47, 48]`` is filled yellow-green when
  checked (green fraction 0.67 measured) and, when unchecked, shows a clear
  empty outline (border-vs-interior gap ~83) -- absence of green alone is never
  read as ``off``.
"""

from __future__ import annotations

import re
import hashlib
from copy import deepcopy
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Iterable, Sequence

import cv2
import numpy as np

from . import garage_labels
from .vehicle_screen import _key


SUPPORTED_SIZE = (1280, 720)

#: Vertical bands of the two card rows on the 1280x720 garage list.
ROW_BANDS = ((225, 423), (441, 640))
#: Calibrated pitch of one card; the x origin moves with the scroll.
CARD_WIDTH = 420

#: Header strip used only as a page-kind anchor (x, y, width, height).
HEADER_BAND = (100, 86, 1116, 56)
#: "已拥有" checkbox cell inside the filter panel.
CHECKBOX_ROI = (314, 188, 47, 48)

#: Right margin of a card that carries the blueprint thumbnail and its texts.
THUMBNAIL_MARGIN = 126

#: Search at most six positions; this is not proof of six actual star slots.
STAR_BAND = (6, 26)
STAR_FIRST_CENTER = 14
STAR_PITCH = 16.6
STAR_SLOTS = 6
STAR_MIN_AREA = 12
STAR_MAX_WIDTH = 22
#: A single gold blob at least this wide is the card background, not a glyph.
STAR_BACKGROUND_WIDTH = 40

#: Card-relative field boxes (x0, y0, x1, y1).  A negative edge is measured from
#: the card's right/bottom edge, so the right-hand fields track the card width.
FIELD_ROIS = {
    "performance": (10, 24, 168, 58),
    "fuel": (4, 156, 58, 192),
    "blueprints": (-128, 150, -4, 186),
    "name": (-126, 110, -4, 162),
    "badge": (-118, 78, -84, 124),
}

#: A class letter is evidence only above this OCR confidence.
CLASS_MIN_CONFIDENCE = .6
#: Minimum spread inside the checkbox cell before its body counts as visible.
CHECKBOX_MIN_STRUCTURE = 8.0
#: Minimum border-vs-interior gap for an empty checkbox outline.
CHECKBOX_MIN_OUTLINE = 15.0

PAGE_HOME = "home"
PAGE_GARAGE_LIST = "garage_list"
PAGE_FILTER_PANEL = "filter_panel"
PAGE_UNKNOWN = "unknown"
PAGE_UNSUPPORTED = "unsupported"

OWNED_ON = "on"
OWNED_OFF = "off"
OWNED_UNKNOWN = "unknown"

PLACEHOLDER_TEXTS = ("即将推出",)
UPGRADE_READY_TEXTS = ("升星就绪",)
UNLOCKABLE_TEXTS = ("已可解锁",)
KEY_REQUIRED_TEXTS = ("你需要钥匙", "才能永久解锁")
BLUEPRINT_MAX_TEXTS = ("最高",)

CLASS_LABELS = ("D", "C", "B", "A", "S", "R")

#: Fuzzy full-name floor.  A static, fully drawn name is expected to read
#: near-exactly; anything looser is a different name, not a spelling.
NAME_MIN_RATIO = .88
NAME_MIN_MARGIN = .05
NAME_MIN_LENGTH = 5

#: Card-span acceptance inside one row band.
SPAN_MIN_WIDTH = 90
SPAN_MAX_WIDTH = 520
SPAN_FULL_MIN = 380
SPAN_FULL_MAX = 430
#: A span touching this close to a frame edge is a clipped card.
EDGE_MARGIN = 8


# --------------------------------------------------------------------------- #
# frame helpers
# --------------------------------------------------------------------------- #
def normalize(image: np.ndarray) -> np.ndarray:
    """Accept only native 1280x720 so image and injected OCR share coordinates."""
    height, width = image.shape[:2]
    if (width, height) != SUPPORTED_SIZE:
        raise ValueError(f"expected a native 1280x720 game frame, got {width}x{height}")
    return image


def _trusted(item: dict[str, Any], minimum: float = .85) -> bool:
    value = item.get("confidence")
    return type(value) in (int, float) and minimum <= value <= 1


def _gray(image: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.int16)


def _texture(frame: np.ndarray, y: int, threshold: int = 40) -> int:
    """Number of sharp horizontal brightness changes along one row."""
    return int((np.abs(np.diff(_gray(frame)[y])) > threshold).sum())


def _inside(item: dict[str, Any], roi: Sequence[int]) -> bool:
    x, y, width, height = item["box"]
    left, top, right, bottom = roi
    return left <= x + width / 2 <= right and top <= y + height / 2 <= bottom


def _resolve(value: int, size: int) -> int:
    """Absolute offset in a card: negative values count back from the far edge."""
    return size + value if value < 0 else int(value)


def _field_roi(box: Sequence[int], name: str) -> tuple[int, int, int, int]:
    x, y, width, height = box
    x0, y0, x1, y1 = FIELD_ROIS[name]
    return (x + _resolve(x0, width), y + _resolve(y0, height),
            x + _resolve(x1, width), y + _resolve(y1, height))


def _panel_edge(frame: np.ndarray, y0: int, y1: int) -> float:
    """Strongest horizontal boundary found between ``y0`` and ``y1``."""
    strip = _gray(frame[y0:y1, 40:1240])
    return float(np.abs(np.diff(strip, axis=0)).max(axis=0).mean()) if strip.size else 0.0


# --------------------------------------------------------------------------- #
# page kind
# --------------------------------------------------------------------------- #
def _partial_filter_over_garage(frame):
    """Positive partial-panel pixels; never an owned or complete-panel verdict."""
    hsv=cv2.cvtColor(frame[52:86,40:1240],cv2.COLOR_BGR2HSV)
    cyan=((hsv[:,:,0]>=75)&(hsv[:,:,0]<=110)&(hsv[:,:,1]>=10)
          &(hsv[:,:,1]<=100)&(hsv[:,:,2]>=175))
    bar_rows=(cyan.mean(axis=1)>=.9)
    early_bright_bar = None
    if int(bar_rows.sum())<6:
        # The opening edge can be a thin near-white highlight before the wide
        # cyan panel arrives. It must span the existing six class controls.
        bright=((hsv[:,:,1]<=100)&(hsv[:,:,2]>=175)).astype(np.uint8)
        _,_,stats,_=cv2.connectedComponentsWithStats(bright,8)
        spanning=[tuple(map(int,part)) for part in stats[1:]
                  if part[0]+40<=737 and part[0]+40+part[2]>=1057 and part[3]>=6]
        if not spanning:return False,None
        px,py,pw,ph,_=max(spanning,key=lambda part:part[4])
        early_bright_bar=[px+40,py+52,pw,ph]
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    toolbar=[]
    for left in (737,794,851,908,965,1022):
        cell=gray[92:132,left:left+35]
        white=float((cell>100).mean());ink=float((cell<75).mean())
        if white<.45 or not .08<=ink<=.55:return False,None
        toolbar.append({'white_fraction':white,'ink_fraction':ink})
    complete=[card for card in detect_card_boxes(frame)
              if not card['geometry_uncertain'] and not card.get('clipped_left') and not card.get('clipped_right')]
    rows={row:sum(card['row']==row for card in complete) for row in (0,1)}
    if any(count<2 for count in rows.values()):return False,None
    evidence={'cyan_bar_rows':int(bar_rows.sum()),'class_toolbar':toolbar,'complete_cards_by_row':rows}
    if early_bright_bar is not None:
        evidence.update(transition_kind='early_low_saturation_bright_bar',
                        early_bright_bar_xywh=early_bright_bar)
    return True,evidence


def classify_page(image: np.ndarray, ocr: Iterable[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Classify one frame as home / garage list / filter panel / unknown.

    Every verdict needs positive, interpretable evidence: a garage list needs a
    bright header that is clearly brighter than the top strip *and* textured
    cards; the filter panel needs flat card bands, a darkened header, a darkened
    backdrop ring and a visible panel border.  A flat grey or white frame
    matches none of them and stays ``unknown``.
    """
    try:
        frame = normalize(image)
    except ValueError as exc:
        return {"page": PAGE_UNSUPPORTED, "supported": False, "reasons": [str(exc)],
                "evidence": {}, "executable": False}

    x, y, band_w, band_h = HEADER_BAND
    header = frame[y:y + band_h, x:x + band_w].reshape(-1, 3).mean(axis=0)
    header_mean = float(header.mean())
    top_gray = float(_gray(frame[:40]).mean())
    texture_150 = _texture(frame, 150)
    texture_300 = _texture(frame, 300)
    texture_520 = _texture(frame, 520)
    ring = np.concatenate([frame[:52].reshape(-1, 3), frame[668:].reshape(-1, 3),
                           frame[:, :37].reshape(-1, 3), frame[:, 1243:].reshape(-1, 3)]).mean()
    inner = frame[52:668, 37:1243].reshape(-1, 3).mean()
    darkening = float(inner - ring)
    top_edge = _panel_edge(frame, 46, 60)
    bottom_edge = _panel_edge(frame, 660, 676)

    evidence = {
        "header_bgr": [round(float(v), 1) for v in header],
        "header_mean": round(header_mean, 1),
        "top_gray": round(top_gray, 1),
        "texture_y150": texture_150,
        "texture_y300": texture_300,
        "texture_y520": texture_520,
        "backdrop_darkening": round(darkening, 1),
        "panel_top_edge": round(top_edge, 1),
        "panel_bottom_edge": round(bottom_edge, 1),
    }

    if (header_mean >= 120 and texture_150 <= 2 and texture_300 >= 10
            and header_mean - top_gray >= 30):
        page, reasons = PAGE_GARAGE_LIST, ["bright_distinct_header_with_textured_cards"]
    elif (texture_300 <= 1 and texture_520 <= 1 and header_mean < 120
          and darkening >= 10 and top_edge >= 3 and bottom_edge >= 3):
        page, reasons = PAGE_FILTER_PANEL, ["flat_card_bands_over_darkened_backdrop_with_panel_border"]
    elif (texture_300 <= 3 and texture_520 <= 3 and header_mean < 65 and top_gray < 65
          and darkening >= 10 and top_edge >= 25 and bottom_edge >= 25
          and float(frame[574:632, 72:346, 1].mean()) > 190
          and float(frame[65:102, 1194:1229, 2].mean()) > 190):
        # Native 1600x900 resampling adds two edges to the card bands.
        # Also require the Done button, pink close and both panel borders.
        page, reasons = PAGE_FILTER_PANEL, ["resampled_panel_with_done_and_close"]
    elif header_mean < 120 and texture_300 >= 10 and top_gray <= 110:
        transition,transition_evidence=_partial_filter_over_garage(frame)
        if transition:
            page,reasons=PAGE_UNKNOWN,['partial_filter_panel_over_garage']
            evidence['partial_filter_transition']=transition_evidence
        else:
            page, reasons = PAGE_HOME, ["textured_card_band_without_garage_header"]
    else:
        page, reasons = PAGE_UNKNOWN, ["no_positive_page_evidence"]

    # OCR cannot turn an unverified page into a filter session. A label can
    # appear on unrelated dialogs; the visual page context must stand alone.
    height, width = frame.shape[:2]
    if (width, height) != SUPPORTED_SIZE:
        reasons.append(f"resized_from_{width}x{height}")
    return {"page": page, "supported": True, "reasons": reasons,
            "evidence": evidence, "executable": False}


def read_owned_filter(image: np.ndarray, ocr: Iterable[dict[str, Any]] | None = None,
                      page: str | None = None) -> dict[str, Any]:
    """Read the filter panel's "已拥有" checkbox state.

    Only a confirmed filter-panel frame may report ``on``/``off``, and only once
    the checkbox body itself is visible.  ``off`` needs the empty outline to be
    seen -- a missing green fill on its own is not evidence of "off".
    """
    observed_page = classify_page(image, ocr)["page"]
    if page is not None and page != observed_page:
        return {"state": OWNED_UNKNOWN, "page": observed_page,
                "reasons": ["caller_page_disagrees_with_visual_context"], "executable": False}
    return _filter_on_observed_page(image, observed_page)


def _filter_on_observed_page(image, page):
    """Reuse the visual classification of this frame only, never a caller's page hint."""
    if page != PAGE_FILTER_PANEL:
        return {"state": OWNED_UNKNOWN, "page": page,
                "reasons": ["owned_filter_only_readable_inside_the_filter_panel"],
                "executable": False}
    frame = normalize(image)
    left, top, width, height = CHECKBOX_ROI
    patch = frame[top:top + height, left:left + width]
    gray = _gray(patch).astype(np.float32)
    structure = float(gray.std())
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    green = ((hsv[:, :, 0] >= 25) & (hsv[:, :, 0] <= 70)
             & (hsv[:, :, 1] >= 90) & (hsv[:, :, 2] >= 130))
    fraction = float(green.mean())
    border = np.concatenate([gray[:5].ravel(), gray[-5:].ravel(),
                             gray[:, :5].ravel(), gray[:, -5:].ravel()])
    outline_gap = float(border.mean() - gray[8:40, 8:40].mean())

    result = {"page": page, "roi": list(CHECKBOX_ROI),
              "green_fraction": round(fraction, 3), "structure": round(structure, 1),
              "outline_gap": round(outline_gap, 1), "executable": False}
    if structure < CHECKBOX_MIN_STRUCTURE:
        result.update(state=OWNED_UNKNOWN, reasons=["checkbox_body_not_confirmed"])
    elif fraction >= .35:
        result.update(state=OWNED_ON, reasons=["checkbox_filled_yellow_green"])
    elif fraction <= .08 and outline_gap >= CHECKBOX_MIN_OUTLINE:
        result.update(state=OWNED_OFF, reasons=["checkbox_outline_visible_and_empty"])
    else:
        result.update(state=OWNED_UNKNOWN, reasons=["checkbox_body_ambiguous"])
    return result


# --------------------------------------------------------------------------- #
# card geometry
# --------------------------------------------------------------------------- #
def _card_spans(frame: np.ndarray, top: int, bottom: int,
                threshold: int = 20) -> list[tuple[int, int]]:
    """Paired top/bottom borders, independent of the card body's brightness.

    Dark unowned cards still have borders. Both horizontal boundaries must be
    present at the same x; isolated image texture is not enough for a card.
    """
    top_edge = np.max(np.abs(frame[top].astype(np.int16)
                             - frame[top - 3].astype(np.int16)), axis=1) > threshold
    bottom_edge = np.max(np.abs(frame[bottom - 1].astype(np.int16)
                                - frame[bottom + 2].astype(np.int16)), axis=1) > threshold
    mask = (top_edge & bottom_edge).astype(np.uint8).reshape(1, -1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((1, 9), np.uint8)).ravel()
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for index, flag in enumerate(mask):
        if flag and start is None:
            start = index
        elif not flag and start is not None:
            spans.append((start, index))
            start = None
    if start is not None:
        spans.append((start, len(mask)))
    return spans


def card_coverage(image: np.ndarray) -> dict[str, Any]:
    """Per-row card spans plus the regions left unexplained.

    A card whose contrast is too low, or whose visible part is too narrow to be
    a full card, is reported as an unresolved region instead of being silently
    dropped, so a dark or clipped card always leaves a coverage gap.
    """
    frame = normalize(image)
    rows = []
    unresolved_total = 0
    for row, (top, bottom) in enumerate(ROW_BANDS):
        spans = _card_spans(frame, top, bottom)
        cards, unresolved = [], []
        for start, end in spans:
            width = end - start
            if width < SPAN_MIN_WIDTH or width > SPAN_MAX_WIDTH:
                unresolved.append({"start": start, "end": end, "width": width,
                                   "kind": "border_run_not_a_card"})
                continue
            cards.append({"start": start, "end": end, "width": width,
                          "geometry_uncertain": not (SPAN_FULL_MIN <= width <= SPAN_FULL_MAX)})
        gaps = []
        cursor = 0
        for card in cards:
            if card["start"] - cursor >= SPAN_MIN_WIDTH:
                gaps.append((cursor, card["start"]))
            cursor = card["end"]
        if SUPPORTED_SIZE[0] - cursor >= SPAN_MIN_WIDTH:
            gaps.append((cursor, SUPPORTED_SIZE[0]))
        for start, end in gaps:
            band = cv2.cvtColor(frame[top:bottom, start:end], cv2.COLOR_BGR2HSV)[:, :, 2]
            gaps_entry = {"start": start, "end": end, "width": end - start,
                          "mean_v": round(float(band.mean()), 1) if band.size else None,
                          "kind": "possible_dark_or_clipped_card"}
            unresolved.append(gaps_entry)
        unresolved_total += len(unresolved)
        rows.append({"row": row, "band": [top, bottom], "cards": cards,
                     "unresolved": unresolved})
    return {"rows": rows, "unresolved_count": unresolved_total, "executable": False}


def detect_card_boxes(image: np.ndarray) -> list[dict[str, Any]]:
    """Best-effort card geometry for a garage list frame.

    The two row bands are calibrated constants; horizontal spans come from
    paired top/bottom borders rather than brightness of the card body. A span too narrow to be a full card is still
    returned -- flagged ``geometry_uncertain`` and clipped -- so a clipped edge
    card is diagnosed rather than dropped; :func:`card_coverage` reports the
    regions the detector could not explain.
    """
    frame = normalize(image)
    boxes: list[dict[str, Any]] = []
    for row, (top, bottom) in enumerate(ROW_BANDS):
        for start, end in _card_spans(frame, top, bottom):
            width = end - start
            if width < SPAN_MIN_WIDTH or width > SPAN_MAX_WIDTH:
                continue
            boxes.append({
                "box": [start, top, width, bottom - top],
                "row": row,
                "clipped_left": start <= EDGE_MARGIN,
                "clipped_right": end >= SUPPORTED_SIZE[0] - EDGE_MARGIN,
                "geometry_uncertain": not (SPAN_FULL_MIN <= width <= SPAN_FULL_MAX),
            })
    return boxes


# --------------------------------------------------------------------------- #
# card fields
# --------------------------------------------------------------------------- #
def _number(text: str) -> int | None:
    match = re.search(r"\d[\d,.\s]*", text)
    if not match:
        return None
    digits = re.sub(r"[^\d]", "", match.group())
    return int(digits) if digits else None


def _fraction(text: str, allow_exceed: bool = False) -> tuple[int, int] | None:
    """Parse ``current/max`` with optional thousands separators.

    ``4,046/4,046`` and ``5,368/5,664`` occur on the real frames, so commas and
    the full-width slash are normalised first.  Blueprint counts may exceed their
    target (``30/27``, ``32/85``), so only that field passes ``allow_exceed``.
    """
    value = text.translate(str.maketrans("，／．", ",/."))
    match = re.search(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)", value.replace(".", ","))
    if not match:
        return None
    current, maximum = (int(part.replace(",", "")) for part in match.groups())
    if maximum <= 0:
        return None
    if not allow_exceed and not 0 <= current <= maximum:
        return None
    return current, maximum


def _name_items(items: Sequence[dict[str, Any]], box: Sequence[int], *,
                allow_single_model_n: bool = False) -> list[dict[str, Any]]:
    """Letter/digit OCR items on the card's name block (below the class badge)."""
    roi = _field_roi(box, "name")
    return [item for item in items
            if _trusted(item, .7)
            and (re.search(r"[A-Za-z0-9]{2}", str(item.get("text", "")))
                 or (allow_single_model_n and str(item.get("text", "")).strip().upper() == "N"
                     and _trusted(item, .9)))
            and _inside(item, roi)]


def _class_observation(items: Sequence[dict[str, Any]], box: Sequence[int]) -> dict[str, Any]:
    """Independent class badge read from the thumbnail's badge square.

    Only a single letter inside the calibrated badge box, at or above
    :data:`CLASS_MIN_CONFIDENCE`, counts; two different letters in that box are a
    conflict and yield no value.
    """
    roi = _field_roi(box, "badge")
    tokens = []
    for item in items:
        if not _trusted(item, CLASS_MIN_CONFIDENCE) or not _inside(item, roi):
            continue
        token = str(item.get("text", "")).strip().upper()
        if token in CLASS_LABELS:
            tokens.append({"value": token, "confidence": round(float(item["confidence"]), 3),
                           "box": list(item["box"])})
    if not tokens:
        return {"value": None, "source": "none", "confidence": None, "box": None,
                "reason": "no_confident_badge_letter_in_roi"}
    values = {token["value"] for token in tokens}
    if len(values) > 1:
        return {"value": None, "source": "ocr_badge", "confidence": None, "box": None,
                "reason": "conflicting_badge_letters", "tokens": tokens}
    best = max(tokens, key=lambda token: token["confidence"])
    return {"value": best["value"], "source": "ocr_badge",
            "confidence": best["confidence"], "box": best["box"], "tokens": tokens}



def _pixel_d_badge(frame: np.ndarray, box: Sequence[int]) -> dict[str, Any]:
    """Read only a white D on the card's red square, independently of OCR.

    Uses the section-marker reader's single-component/enclosed-counter test
    with reversed ink polarity, plus a straight left stem to reject round O.
    Unsupported letters remain unknown; this is not a font classifier.
    """
    left, top, right, bottom = _field_roi(box, "badge")
    patch = frame[top:bottom, left:right]
    result: dict[str, Any] = {"value": None, "source": "pixel_badge",
                              "confidence": None, "box": None, "evidence": {}}
    if patch.size == 0:
        return result
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    red = (((hsv[:, :, 0] < 10) | (hsv[:, :, 0] > 165))
           & (hsv[:, :, 1] > 130) & (hsv[:, :, 2] > 130)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(red, 8)
    squares = [(int(x), int(y), int(w), int(h)) for x, y, w, h, area in stats[1:]
               if 17 <= w <= 25 and 17 <= h <= 25 and abs(w-h) <= 3
               and area / (w*h) >= .5]
    if len(squares) != 1:
        result["evidence"] = {"reason": "red_badge_square_unverified"}
        return result
    x, y, w, h = squares[0]
    glyph = (patch[y:y+h, x:x+w].min(axis=2) > 180).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(glyph, 8)
    parts = [i for i in range(1, count) if stats[i][4] >= 8]
    # The red square's antialiased side may contain a disconnected one-pixel
    # white rail. It is border paint, not a second letter: retain all other
    # components and still require one complete interior D below.
    border_rails = [i for i in parts
                    if stats[i][2] == 1 and stats[i][3] >= h / 2
                    and stats[i][0] in (0, w - 1)]
    parts = [i for i in parts if i not in border_rails]
    if len(parts) != 1:
        result["evidence"] = {"reason": "white_glyph_not_single_component"}
        return result
    gx, gy, gw, gh, _ = map(int, stats[parts[0]])
    if not (8 <= gw <= 15 and 11 <= gh <= 18 and gx >= 2 and gy >= 2
            and gx+gw < w and gy+gh < h):
        result["evidence"] = {"reason": "white_glyph_bounds_unverified"}
        return result
    ink = (labels == parts[0]).astype(np.uint8)
    n, _, holes, _ = cv2.connectedComponentsWithStats(1-ink, 8)
    counters = [tuple(map(int, v)) for v in holes[1:]
                if v[0] > 0 and v[1] > 0 and v[0]+v[2] < w and v[1]+v[3] < h
                and v[4] >= 8]
    # An antialiased cap can protrude one pixel left of the vertical stem.
    # Require an uninterrupted full-height column, rather than averaging that
    # protrusion with the actual stem. Round O and broken stems do not qualify.
    stem_columns = ink[gy:gy+gh, gx:gx+2].mean(axis=0)
    stem_offset = int(np.argmax(stem_columns))
    stem = float(stem_columns[stem_offset])
    ratio = counters[0][3] / gh if len(counters) == 1 else None
    valid = len(counters) == 1 and ratio >= .6 and stem == 1.0
    result["evidence"] = {"reason": "single_tall_counter_and_straight_left_stem",
                          "red_square": [left+x, top+y, w, h],
                          "glyph_box": [gx, gy, gw, gh], "counter_count": len(counters),
                          "counter_height_ratio": ratio, "left_stem_fraction": stem,
                          "left_stem_column_offset": stem_offset}
    if border_rails:
        result["evidence"].update(
            ignored_border_rails=[list(map(int, stats[i])) for i in border_rails],
            mask_sha256=hashlib.sha256(ink.tobytes()).hexdigest())
    if valid:
        result.update(value="D", box=[left+x, top+y, w, h])
    return result

def _c_glyph_features(tile: np.ndarray, threshold: int) -> dict[str, Any]:
    mask=(tile.min(axis=2)>threshold).astype(np.uint8)
    n, labels, stats, _=cv2.connectedComponentsWithStats(mask,8)
    parts=[i for i in range(1,n) if stats[i,4]>=8]
    result={'parts':len(parts),'threshold':threshold,'accepted':False}
    if len(parts)!=1: return result
    x,y,w,h,area=map(int,stats[parts[0]])
    result['glyph_box']=[x,y,w,h]
    if not (8<=w<=15 and 11<=h<=18 and x>=2 and y>=2 and x+w<tile.shape[1] and y+h<tile.shape[0]): return result
    ink=(labels==parts[0]).astype(np.uint8)
    local=ink[y:y+h,x:x+w]
    nc,_,holes,_=cv2.connectedComponentsWithStats(1-ink,8)
    counters=[list(map(int,v)) for v in holes[1:] if v[0]>0 and v[1]>0 and v[0]+v[2]<tile.shape[1] and v[1]+v[3]<tile.shape[0] and v[4]>=8]
    stems=local[:,:3].mean(axis=0)
    # The cap of this small rounded C may shift by one pixel at high thresholds.
    # Require the same column to span the entire body and connect both caps;
    # no missing interior row is allowed, and no fractional/voting fallback.
    stem_body=local[1:-1,:3].mean(axis=0)
    stem_caps=[bool(local[0,max(0,c-1):c+2].any()
                    and local[-1,max(0,c-1):c+2].any()) for c in range(3)]
    connected_stem_columns=[c for c in range(3) if stem_body[c]==1 and stem_caps[c]]
    # A low-contrast terminal pixel attached only to the upper cap is cap
    # antialiasing, not an interior spur. Keep the full glyph for all structural
    # checks; exclude only that measured cap fringe from the opening/profile
    # domain. Middle-arm pixels and closed right stems are never removed.
    opening=local.copy()
    values=tile.min(axis=2)[y:y+h,x:x+w]
    cap_fringe=[]
    for yy in range(max(2,int(np.ceil(h*.25))),int(np.floor(h*.4))+1):
        for xx in range(int(np.ceil(w*.6)),w):
            if (local[yy,xx] and values[yy,xx]<threshold+10 and local[yy-1,xx]
                    and values[yy-1,xx]>=threshold+10 and not local[yy+1,xx]
                    and not local[yy,xx-1] and not (xx+1<w and local[yy,xx+1])):
                opening[yy,xx]=0
                cap_fringe.append([xx,yy])
    empty_right=(opening[:,int(np.ceil(w*.4)):].sum(axis=1)==0)
    runs=[]; start=None
    for i,v in enumerate([*empty_right,False]):
        if v and start is None: start=i
        elif not v and start is not None: runs.append([start,i]); start=None
    # Runs use integer half-open pixel rows. Quantize only the end boundary;
    # a 14-row glyph may have the complete five-row opening [4, 9).
    gap_end_min_row=int(np.floor(h*.65))
    gap=[r for r in runs if r[0]<=h*.4 and r[1]>=gap_end_min_row and r[1]-r[0]>=h*.35]
    constant_stem=False
    if len(gap)==1:
        start,end=gap[0]; rows=opening[start:end]
        # All actual accepted saved C samples have an uninterrupted, identical
        # left-stem profile across the open interior. A short G/E middle spur
        # changes that profile even when it does not reach the right 60%.
        constant_stem=bool(np.all(rows==rows[0]))
    top_reaches=bool(local[:max(2,int(h*.25)),w-3:].any())
    bottom_reaches=bool(local[h-max(2,int(h*.25)):,w-3:].any())
    result.update(counter_count=len(counters),stem_fraction=float(stems.max()),right_empty_runs=runs,
                  gap_end_min_row=gap_end_min_row,
                  stem_body_fractions=[float(v) for v in stem_body],
                  stem_cap_connections=stem_caps,connected_stem_columns=connected_stem_columns,
                  constant_open_stem_profile=constant_stem,
                  opening_cap_fringe=cap_fringe,
                  opening_view_mask_sha256=hashlib.sha256(opening.tobytes()).hexdigest(),
                  top_reaches_right=top_reaches,bottom_reaches_right=bottom_reaches,
                  mask_sha256=hashlib.sha256(mask.tobytes()).hexdigest())
    result['accepted']=bool(not counters and connected_stem_columns and len(gap)==1 and constant_stem and top_reaches and bottom_reaches)
    return result

def _measure_c_badge(frame: np.ndarray, box: Sequence[int]) -> dict[str, Any]:
    x,y,w,h=box; left,top=x+w-120,y+76
    right,bottom=x+w-82,y+126
    if left<0 or top<0 or right>frame.shape[1] or bottom>frame.shape[0]:
        return {'roi':[left,top,right,bottom],'roi_padding_px':2,'squares':[],'accepted':False,'reason':'badge_roi_out_of_bounds'}
    patch=frame[top:bottom,left:right]
    hsv=cv2.cvtColor(patch,cv2.COLOR_BGR2HSV)
    red=(((hsv[:,:,0]<10)|(hsv[:,:,0]>165))&(hsv[:,:,1]>130)&(hsv[:,:,2]>130)).astype(np.uint8)
    _,_,stats,_=cv2.connectedComponentsWithStats(red,8)
    squares=[list(map(int,(a,b,c,d))) for a,b,c,d,area in stats[1:] if 17<=c<=25 and 17<=d<=25 and abs(c-d)<=3 and area/(c*d)>=.5]
    r={'roi':[left,top,right,bottom],'roi_padding_px':2,'squares':squares,'accepted':False}
    if len(squares)!=1:return r
    a,b,c,d=squares[0]; tile=patch[b:b+d,a:a+c]
    if a==0 or b==0 or a+c>=patch.shape[1] or b+d>=patch.shape[0]:
        r['reason']='square_touches_roi_boundary';return r
    features=[_c_glyph_features(tile,t) for t in (170,180,190)]
    r.update(square=[left+a,top+b,c,d],tile_sha256=hashlib.sha256(tile.tobytes()).hexdigest(),features=features,
             accepted=all(v['accepted'] for v in features))
    return r

def _pixel_c_badge(frame: np.ndarray, box: Sequence[int]) -> dict[str, Any]:
    """05CL v3: card-local C only; no name, catalog or historical evidence."""
    normalize(frame)
    evidence = _measure_c_badge(frame, box)
    evidence["method_version"] = "05CL-card-c-v3"
    return {"value": "C" if evidence["accepted"] else None,
            "source": "pixel_badge_c", "confidence": None,
            "box": evidence.get("square") if evidence["accepted"] else None,
            "evidence": evidence}


# 05ED: fixed 720p badge font, independently labelled foreground masks.
# C is a negative-only contrast; this helper never consumes C/D/R.
_BAS_GLYPH_MASK_BITS = {
    "B": "1111111111111111000011111111111111110000111111111111111111001111111111111111110011110000000000111100111100000000001111001111000000000011110011110000000000111100111100000000001111001111000000000011110011110000000000111100111100000000001111001111111111111111000011111111111111110000111111110011111111001111111100111111110011110000000000001100111100000000000011001111000000000000111111110000000000001111111100000000000011001111000000000000110011111100000000111100111111000000001111001111111111111111110011111111111111111100",
    "A": "0000000001111100000000000000011111000000000000011111110000000000000111111100000000000001111111100000000000011111111000000000000111111110000000000001111111100000000001111100111000000000011111001110000000000111100011111000000001111000111110000000011110000011100000000111100000111000000011111000001110000000111110000011100000001111100000111110000011111000001111100000111111111111111000001111111111111110001111111111111111100011111111111111111000111110000000011111001111100000000111111111100000000001111111111000000000011111",
    "S": "0000111111111110000000001111111111100000001111111111111110000011111111111111100011111100000001111110111111000000011111101111110000000001111011111100000000011110111111000000000000001111110000000000000011111100000000000000111111000000000000000011111111111111100000111111111111111000000011111111111111100000111111111111111000000000000001111110000000000000011111100000000000000001111100000000000000011111111111000000000111111111110000000001111111111111111111111110111111111111111111100011111111111111100000111111111111111000",
    "C": "0000111111111111110000001111111111111100001111111111111111110011111111111111111111111100000000111111111111000000001111111111110000000000111111111100000000001111111111000000000000001111110000000000000011111100000000000000111111000000000000001111110000000000000011111100000000000000111111000000000000001111110000000000000011111100000000000000111111000000000000001111110000000000111111111100000000001111111111000000000011111111110000000000111100111111111111111111001111111111111111110011111111111111110000111111111111111100",
}
_BAS_GLYPH_SOURCE_SHA256 = {
    "B": "d6622d0a46f85512462020a02ae621cbe1ff51fcad6023b748b67902602fc559",
    "A": "2004e31a1b87ae9f03067433ce5e3f2a97a76325c26f5149f377f62ddf316a3c",
    "S": "da1fbed15d67d4de03eb9daedb5abdef83bf00bb8f59f1ba152ef3bfcf5daf28",
    "C": "b66ecfb5717a42481a40c48269745300f1cd4bb08ff73a5e73c0fa86c9dccb3e",
}


def _bas_glyph_mask(tile: np.ndarray, threshold: int):
    mask = (tile.min(axis=2) > threshold).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    parts = [i for i in range(1, n) if stats[i, 4] >= 8]
    result = {"threshold": threshold, "parts": len(parts)}
    if len(parts) != 1:
        return None, result
    x, y, width, height, area = map(int, stats[parts[0]])
    result.update(glyph_box=[x, y, width, height], area=area)
    if not (8 <= width <= 15 and 11 <= height <= 18 and x >= 2 and y >= 2
            and x + width < tile.shape[1] and y + height < tile.shape[0]):
        return None, result
    ink = (labels == parts[0]).astype(np.uint8)
    _, _, holes, _ = cv2.connectedComponentsWithStats(1 - ink, 8)
    counters = [list(map(int, v)) for v in holes[1:]
                if v[0] > 0 and v[1] > 0
                and v[0] + v[2] < tile.shape[1] and v[1] + v[3] < tile.shape[0]
                and v[4] >= 8]
    local = ink[y:y + height, x:x + width]
    result.update(counters=counters, counter_count=len(counters),
                  left_stem_fraction=float(local[:, :2].mean(axis=0).max()))
    foreground = cv2.resize(local, (20, 26), interpolation=cv2.INTER_NEAREST)
    result["mask_sha256"] = hashlib.sha256(foreground.tobytes()).hexdigest()
    return foreground, result


def _pixel_bas_badge(frame: np.ndarray, box: Sequence[int]) -> dict[str, Any]:
    """Limited B/A/S only, independent of OCR, name, catalog and old frames."""
    measurement = _measure_c_badge(frame, box)
    evidence = {"method_version": "05ED-card-bas-v1", "roi": measurement["roi"],
                "squares": measurement["squares"], "thresholds": []}
    result = {"value": None, "source": "pixel_badge_bas", "confidence": None,
              "box": None, "evidence": evidence}
    square = measurement.get("square")
    if square is None:
        return result
    x, y, width, height = square
    tile = frame[y:y + height, x:x + width]
    evidence["square"] = square
    evidence["tile_sha256"] = hashlib.sha256(tile.tobytes()).hexdigest()
    templates = {letter: np.fromiter((int(bit) for bit in bits), np.uint8).reshape(26, 20)
                 for letter, bits in _BAS_GLYPH_MASK_BITS.items()}
    values = []
    for threshold in (170, 180, 190):
        foreground, features = _bas_glyph_mask(tile, threshold)
        value = None
        if foreground is not None:
            scores = {letter: float(2 * np.logical_and(foreground, template).sum()
                                   / (foreground.sum() + template.sum()))
                      for letter, template in templates.items()}
            features["foreground_dice"] = scores
            count = features["counter_count"]
            # Pure Dice confuses real small B with D. Two complete counters
            # and the old D-style straight stem are independent B evidence.
            if count == 2 and features["left_stem_fraction"] == 1 and scores["B"] >= .83:
                value = "B"
            elif count == 1 and scores["A"] >= .75:
                value = "A"
            elif count == 0 and scores["S"] >= .80 and scores["S"] > scores["C"]:
                value = "S"
        features["value"] = value
        evidence["thresholds"].append(features)
        values.append(value)
    if values[0] is not None and len(set(values)) == 1:
        result.update(value=values[0], box=square)
    return result


def _refute_r_with_current_b(pixel_b, original_class, raw_badge_ocr):
    """Only a bound, complete two-counter B can invalidate this OCR R.

    No name, catalog, prior frame or competing-score selection participates.
    An unproved conflict keeps its original observation unchanged.
    """
    if (original_class.get("source") != "ocr_badge" or original_class.get("value") != "R"
            or original_class.get("reason") == "conflicting_badge_letters"
            or pixel_b.get("value") != "B" or not raw_badge_ocr):
        return None
    evidence = pixel_b["evidence"]
    square = evidence.get("square")
    features = evidence.get("thresholds", [])
    if square is None or len(features) != 3 or [f.get("threshold") for f in features] != [170, 180, 190]:
        return None
    sx, sy, sw, sh = square
    for feature in features:
        if (feature.get("value") != "B" or feature.get("parts") != 1
                or feature.get("left_stem_fraction") != 1
                or feature.get("foreground_dice", {}).get("B", 0) < .83):
            return None
        gx, gy, gw, gh = feature["glyph_box"]
        holes = sorted(feature.get("counters", []), key=lambda h: h[1])
        if len(holes) != 2:
            return None
        if not all(gx < hx and gy < hy and hx + hw < gx + gw and hy + hh < gy + gh
                   for hx, hy, hw, hh, _ in holes):
            return None
        upper, lower = holes
        if (upper[1] + upper[3] >= lower[1]
                or max(upper[0], lower[0]) >= min(upper[0] + upper[2], lower[0] + lower[2])):
            return None
        for word in raw_badge_ocr:
            if str(word.get("text", "")).strip().upper() != "R":
                return None
            wx, wy, ww, wh = word["box"]
            if not (sx <= wx and sy <= wy and wx + ww <= sx + sw and wy + wh <= sy + sh
                    and sx + gx <= wx + ww / 2 < sx + gx + gw
                    and sy + gy <= wy + wh / 2 < sy + gy + gh):
                return None
    return {**deepcopy(pixel_b), "source": "pixel_badge_b_revalidated",
            "original_class_observation": deepcopy(original_class),
            "original_badge_ocr": deepcopy(raw_badge_ocr),
            "ocr_revalidation": {
                "method_version": "05EK-current-b-refutes-r-v1", "original_value": "R",
                "status": "refuted_by_current_glyph",
                "reason": "two_internal_vertically_separated_overlapping_x_counters_in_bound_b_glyph",
                "thresholds_all_agree": True, "token_binding": "same_square_single_glyph"},
            "source_adoption_receipt": {
                "adopted_value": "B", "adopted_source": "current_pixel_badge_bas",
                "original_ocr_retained": True, "identity_decision": "original_resolver"}}


def _digit_three_seven_geometry(ink):
    """Limited observed 720p 3/7 contrast, not a general character reader."""
    h,w=ink.shape
    result={'value':None,'mask_sha256':hashlib.sha256(ink.tobytes()).hexdigest()}
    if not (5<=w<=9 and 8<=h<=14):return result
    padded=np.pad(ink,1)
    n,_,stats,_=cv2.connectedComponentsWithStats(1-padded,8)
    counters=[v for v in stats[1:] if v[0]>0 and v[1]>0 and v[0]+v[2]<w+2 and v[1]+v[3]<h+2 and v[4]>=2]
    def longest(row):
        best=run=0
        for value in row:
            run=run+1 if value else 0;best=max(best,run)
        return best
    wide=[i for i,row in enumerate(ink) if longest(row)>=w*.6]
    top=[i for i in wide if i<h*.3];bottom=[i for i in wide if i>=h*.7]
    body_start=max(top)+1 if top else h
    body_end=min(bottom) if bottom else h
    length=max(2,int(np.ceil(h*.25)))
    upper=ink[body_start:body_start+length,-2:]
    lower=ink[max(body_start,body_end-length):body_end,-2:]
    right_columns=[c for c in range(2) if len(upper)==length and len(lower)==length and np.all(upper[:,c]) and np.all(lower[:,c])]
    centres=[float(np.where(row)[0].mean()) if row.any() else None for row in ink[body_start:]]
    diagonal=bool(len(centres)>=5 and all(c is not None for c in centres)
                  and all(b<=a for a,b in zip(centres,centres[1:])) and centres[0]-centres[-1]>=w*.3)
    three=bool(not counters and top and bottom and right_columns)
    # A narrow 7 can lose one pixel immediately under the cap at the
    # darkest threshold. Keep the entire descending stroke monotone below
    # that joint and require the other thresholds to see a normal 7.
    cap_joint = bool(not counters and not bottom and top == [0, 1] and len(centres) >= 8
                     and all(c is not None for c in centres)
                     and centres[1] == centres[0] + .5
                     and centres[1] >= w - 2 and centres[-1] <= w * .35
                     and centres[1] - centres[-1] >= w * .45
                     and all(0 <= a-b <= 1 for a, b in zip(centres[1:], centres[2:])))
    seven=bool(not counters and top and not bottom and diagonal)
    result.update(counter_count=len(counters),top_cap_rows=top,bottom_cap_rows=bottom,right_bowl_columns=right_columns,
                  body_row_centres=centres,down_left_diagonal=diagonal,seven_cap_joint=cap_joint)
    if three!=seven:result['value']='3' if three else '7'
    return result


def _same_class_numeric_glyph_identity(frame,names,box,catalog,identity,grade):
    """Corroborate an exact 4-glyph name against its sole 3/7 sibling."""
    evidence={'method_version':'05GH-same-class-3-7-glyph-v1','adopted':False}
    if set(identity['candidates'])!={'car_ba4451ff38e651a6','car_226a14aa4d1d233f'}:
        return None,evidence
    ordered=sorted(names,key=lambda item:item['box'][1])
    if len(ordered)!=2 or not all(_trusted(item,.9) for item in ordered) or grade.get('value')!='A':return None,evidence
    family=[entry for entry in catalog if entry['id'] in identity['candidates']]
    if len(family)!=2 or any(entry['class']!='A' for entry in family):return None,evidence
    keys=[_key(entry['title']) for entry in family]
    if len(keys[0])!=len(keys[1]):return None,evidence
    difference=[i for i,(a,b) in enumerate(zip(*keys)) if a!=b]
    model=ordered[1];model_key=_key(model['text']);observed=_key(' '.join(item['text'] for item in ordered))
    if len(difference)!=1 or {keys[0][difference[0]],keys[1][difference[0]]}!={'3','7'} or len(model_key)!=4 or observed not in keys:return None,evidence
    selected=next(entry for entry,key in zip(family,keys) if key==observed)
    offset=len(observed)-len(model_key);position=difference[0]-offset
    if position!=2:return None,evidence
    complete=_complete_name_pixels(frame,ordered,box)
    if not complete['complete'] and complete.get('reason') == 'white_name_panel_unverified':
        original_width_proxy=complete
        complete=_bounded_name_panel_pixels(frame,ordered,box)
        complete['original_width_proxy_evidence']=original_width_proxy
    evidence['name_completeness']=complete
    if not complete['complete']:return None,evidence
    checks=[]
    for threshold,parts in _model_word_glyphs(frame,model):
        check={'threshold':float(threshold),'component_count':len(parts),'value':None}
        if len(parts)==4:
            glyph_box,glyph=parts[position]
            check.update(_digit_three_seven_geometry(glyph),glyph_box=glyph_box)
        checks.append(check)
    evidence.update(checks=checks,original_name_ocr=[dict(item) for item in ordered],independent_grade=dict(grade),expected_OCR_digit=model_key[position])
    digit = model_key[position]
    if len(checks) != 3:
        return None, evidence
    if (digit == '7' and checks[0]['value'] is None and checks[0].get('seven_cap_joint')
            and all(check['value'] == '7' for check in checks[1:])):
        evidence['cap_joint_corroborated'] = True
    elif not all(check['value'] == digit for check in checks):
        return None, evidence
    confidence=min(identity['confidence'],*(float(item['confidence']) for item in ordered))
    result={**identity,'status':'unique','reasons':[],'candidates':[selected['id']],
            'basis':'exact_name_with_same_class_numeric_glyph',
            'confidence':confidence,'candidate':{'id':selected['id'],'title':selected['title'],'class':selected['class'],
            'basis':'exact_name_with_same_class_numeric_glyph','confidence':confidence}}
    evidence['adopted']=True
    return result,evidence


def _model_word_glyphs(frame,word):
    """The existing GH independent wordbox segmentation, shared verbatim."""
    mx,my,mw,mh=word['box'];gray=cv2.cvtColor(frame[my:my+mh,mx:mx+mw],cv2.COLOR_BGR2GRAY)
    level,_=cv2.threshold(gray,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
    for threshold in (max(1,level-10),level,min(254,level+10)):
        ink=(gray<threshold).astype(np.uint8)
        n,labels,stats,_=cv2.connectedComponentsWithStats(ink,8)
        pieces=sorted([(i,*map(int,v)) for i,v in enumerate(stats[1:],1) if v[4]>=4 and v[3]>=5],key=lambda v:v[1])
        yield threshold,[([mx+gx,my+gy,gw,gh],(labels[gy:gy+gh,gx:gx+gw]==idx).astype(np.uint8)) for idx,gx,gy,gw,gh,_ in pieces]


def _roman_i_v_geometry(ink):
    """Limited actual MK suffix I/V strokes, no text/template scoring."""
    h,w=ink.shape;result={'value':None,'mask_sha256':hashlib.sha256(ink.tobytes()).hexdigest()}
    if not (1<=w<=10 and 8<=h<=14):return result
    if w<=3 and np.any(np.all(ink,axis=0)):
        result['value']='I';return result
    if w<5 or not all(row.any() for row in ink):return result
    bounds=[[int(np.where(row)[0][0]),int(np.where(row)[0][-1])] for row in ink]
    spans=[right-left+1 for left,right in bounds]
    top_split=all(len(np.where(np.diff(np.r_[False,row.astype(bool),False].astype(int))==1)[0])==2 for row in ink[:2])
    bottom_joined=all(len(np.where(np.diff(np.r_[False,row.astype(bool),False].astype(int))==1)[0])==1 for row in ink[-2:])
    inward=bool(all(b[0]>=a[0] and b[1]<=a[1] for a,b in zip(bounds,bounds[1:])))
    convergence=bool(bounds[-1][0]>bounds[0][0] and bounds[-1][1]<bounds[0][1] and spans[0]-spans[-1]>=w*.3)
    broad_join=bool(min(spans[int(h*.5):max(int(h*.5)+1,int(h*.8))])>=w*.4)
    result.update(row_bounds=bounds,row_spans=spans,top_two_arms=top_split,bottom_joined=bottom_joined,inward=inward,convergence=convergence,broad_join=broad_join)
    if top_split and bottom_joined and inward and convergence and broad_join:result['value']='V'
    return result


def _same_class_mkiv_glyph_identity(frame,names,box,catalog,identity,grade):
    evidence={'method_version':'05GK-exact-MKIV-I-V-v1','adopted':False}
    if set(identity['candidates'])!={'car_114f5f6bcdbf2ae1','car_cb9081d6524bec97'} or grade.get('value')!='B':return None,evidence
    ordered=sorted(names,key=lambda item:item['box'][1])
    if len(ordered)!=2 or not all(_trusted(item,.9) for item in ordered):return None,evidence
    selected=next(entry for entry in catalog if entry['id']=='car_cb9081d6524bec97')
    if _key(' '.join(item['text'] for item in ordered))!=_key(selected['title']) or _key(ordered[1]['text'])!='gtmkiv':return None,evidence
    complete=_complete_name_pixels(frame,ordered,box)
    if not complete['complete'] and complete.get('reason') == 'name_panel_or_ocr_box_clipped':
        original_proxy=complete
        complete=_complete_name_pixels(frame,ordered,box,allow_exact_model_panel=True)
        complete['original_proxy_evidence']=original_proxy
    evidence['name_completeness']=complete
    if not complete['complete']:return None,evidence
    checks=[]
    for threshold,parts in _model_word_glyphs(frame,ordered[1]):
        check={'threshold':float(threshold),'component_count':len(parts),'suffix':[]}
        if len(parts)==6:
            for glyph_box,glyph in parts[-2:]:check['suffix'].append({**_roman_i_v_geometry(glyph),'glyph_box':glyph_box})
        checks.append(check)
    evidence.update(checks=checks,original_name_ocr=[dict(item) for item in ordered],independent_grade=dict(grade))
    if not all([glyph['value'] for glyph in check['suffix']]==['I','V'] for check in checks):return None,evidence
    confidence=min(identity['confidence'],*(float(item['confidence']) for item in ordered));basis='exact_name_with_same_class_roman_glyph'
    result={**identity,'status':'unique','reasons':[],'candidates':[selected['id']],'basis':basis,'confidence':confidence,
            'candidate':{'id':selected['id'],'title':selected['title'],'class':selected['class'],'basis':basis,'confidence':confidence}}
    evidence['adopted']=True;return result,evidence


_MKII_FULL_LABEL_SOURCE = garage_labels.source('ford_gt_mkii_label')
_MKII_FULL_LABEL_TEMPLATE = garage_labels.picture('ford_gt_mkii_label')


def _mkii_complete_label_image_identity(frame, names, box, catalog, identity, grade):
    """Independent complete-label fallback; never change raw OCR or the HS gate."""
    evidence = dict(method_version='05IO-complete-MKII-label-and-roman-v1', adopted=False)
    target = 'car_114f5f6bcdbf2ae1'
    pair = {target, 'car_cb9081d6524bec97'}
    if (identity.get('status') != 'ambiguous' or set(identity['candidates']) != pair
            or identity['reasons'] != ['same_class_one_character_sibling']
            or identity.get('basis') not in ('exact_full_name', 'fuzzy_full_name')
            or grade.get('value') != 'B' or grade.get('source') in (None, 'none')
            or grade.get('source_conflict')):
        return None, evidence
    ordered = sorted(names, key=lambda item: (item['box'][1], item['box'][0]))
    if len(ordered) != 2:
        return None, evidence
    brand, model = ordered
    # Brand retains .9. Model is only an unchanged probe cue under the existing
    # photo-panel .7 contract; the image, not its OCR score, must prove the label.
    if (not _trusted(brand, .9) or not _trusted(model, .7)
            or not re.fullmatch(r'[A-Za-z]{4}', str(brand['text']))
            or len(_key(brand['text'])) != 4
            or sum(a != b for a, b in zip(_key(brand['text']), 'ford')) > 1
            or not re.fullmatch(r'[A-Za-z0-9 ]+', str(model['text']))
            or _key(model['text']) != 'gtmkii'):
        return None, evidence
    if _key(brand['text']) != 'ford' and any(
            _key(brand['text']) == _key(' '.join(str(row['title']).split()[:boundary]))
            for row in catalog for boundary in range(1, len(str(row['title']).split()))):
        return None, evidence
    resolved = resolve_identity(' '.join(str(word['text']) for word in ordered), 'B', catalog)
    if (resolved.get('status') != 'ambiguous' or set(resolved['candidates']) != pair
            or resolved['candidates'][0] != target or resolved['reasons'] != identity['reasons']
            or resolved.get('basis') != identity.get('basis')
            or resolved.get('confidence') != identity.get('confidence')):
        return None, evidence
    rows = [row for row in catalog if row['id'] == target and row.get('class') == 'B'
            and _key(row['title']) == 'fordgtmkii']
    if len(rows) != 1:
        return None, evidence
    panel = _complete_name_pixels(frame, ordered, box, photo_corroboration=True,
                                  allow_exact_model_panel=True)
    evidence.update(original_guarded_identity=deepcopy(identity), original_name_ocr=deepcopy(ordered),
                    independent_grade=deepcopy(grade), name_panel_geometry=panel,
                    template_source=deepcopy(_MKII_FULL_LABEL_SOURCE))
    if not panel.get('name_panel_complete'):
        return None, evidence
    l, t, r, b = _field_roi(box, 'name')
    template = _MKII_FULL_LABEL_TEMPLATE
    th, tw = template.shape[:2]
    region = frame[t:b, l:r]
    if region.shape[0] < th or region.shape[1] < tw:
        return None, evidence
    _, score, _, location = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    hx, hy = location
    hit = [l+hx, t+hy, tw, th]
    px, py, pw, ph = panel['panel']
    bx, by, _, _ = brand['box']
    mx, my, mw, mh = model['box']
    aligned = (px <= hit[0] and py <= hit[1] and hit[0]+tw <= px+pw and hit[1]+th <= py+ph
               and abs(hit[0]-bx) <= 2 and abs(hit[1]-by) <= 2
               and mx-2 <= hit[0]+5 and hit[0]+tw <= mx+mw+2
               and my-2 <= hit[1]+13 and hit[1]+th <= my+mh+2)
    current = region[hy:hy+th, hx:hx+tw]
    parts = {'brand': [0, 0, 30, 13], 'model': [5, 13, 55, 26], 'II': [48, 13, 55, 26]}
    scores = {key: float(cv2.matchTemplate(current[y0:y1, x0:x1], template[y0:y1, x0:x1],
                        cv2.TM_CCOEFF_NORMED)[0, 0]) for key, (x0, y0, x1, y1) in parts.items()}
    checks = []
    for threshold, glyphs in _model_word_glyphs(frame, model):
        checks.append(dict(threshold=float(threshold), component_count=len(glyphs),
            suffix=[_roman_i_v_geometry(ink) for _, ink in glyphs[-2:]] if len(glyphs) == 6 else []))
    evidence.update(image_full_label=dict(score=float(score), threshold=.9, parts=scores,
                    part_threshold=.9, hit=hit, aligned=bool(aligned)), roman_checks=checks)
    if (score < .9 or not aligned or any(value < .9 for value in scores.values())
            or len(checks) != 3 or not all(
                [glyph['value'] for glyph in check['suffix']] == ['I', 'I'] for check in checks)):
        return None, evidence
    basis = 'complete_MKII_label_image_and_roman_with_independent_b'
    confidence = min(identity['confidence'], *(float(word['confidence']) for word in ordered),
                     float(score), *scores.values())
    result = {**identity, 'status': 'unique', 'reasons': [], 'candidates': [target],
              'basis': basis, 'confidence': confidence,
              'candidate': dict(id=target, title=rows[0]['title'], **{'class': 'B'},
                                basis=basis, confidence=confidence)}
    evidence.update(adopted=True, complete=True, identity_basis=basis)
    return result, evidence


def _same_class_mkii_glyph_identity(frame, names, box, catalog, identity, grade):
    """Preserve a passed full-name resolver basis, disambiguating only II/IV."""
    evidence = dict(method_version='05HS-full-name-MKII-I-I-v1', adopted=False)
    pair = {'car_114f5f6bcdbf2ae1', 'car_cb9081d6524bec97'}
    target = 'car_114f5f6bcdbf2ae1'
    if (set(identity['candidates']) != pair or grade.get('value') != 'B'
            or identity['reasons'] != ['same_class_one_character_sibling']
            or identity.get('basis') not in ('exact_full_name', 'fuzzy_full_name')):
        return None, evidence
    ordered = sorted(names, key=lambda item: item['box'][1])
    if len(ordered) != 2 or not all(_trusted(item, .9) for item in ordered):
        return None, evidence
    brand, model = ordered
    brand_key = _key(str(brand['text']))
    if (len(brand_key) != 4 or sum(a != b for a, b in zip(brand_key, 'ford')) > 1
            or not re.fullmatch(r'[A-Za-z]{4}', str(brand['text']))
            or not re.fullmatch(r'[A-Za-z0-9 ]+', str(model['text']))
            or _key(str(model['text'])) != 'gtmkii'):
        return None, evidence
    if brand_key != 'ford' and any(
            brand_key == _key(' '.join(str(entry['title']).split()[:boundary]))
            for entry in catalog for boundary in range(1, len(str(entry['title']).split()))):
        return None, evidence
    # The unchanged resolver already applies full-catalog .88/.05, family,
    # grade and sibling guard. First candidate is its unique anchor before
    # that guard appends the one-character sibling; no fuzzy rule is relaxed.
    resolved = resolve_identity(' '.join(str(item['text']) for item in ordered), grade['value'], catalog)
    if (resolved['status'] != 'ambiguous' or set(resolved['candidates']) != pair
            or resolved['candidates'][0] != target
            or resolved['reasons'] != ['same_class_one_character_sibling']
            or resolved.get('basis') != identity.get('basis')
            or resolved.get('confidence') != identity.get('confidence')):
        return None, evidence
    selected = [entry for entry in catalog if entry['id'] == target
                and _key(entry['title']) == 'fordgtmkii' and entry.get('class') == 'B']
    if len(selected) != 1:
        return None, evidence
    selected = selected[0]
    complete = _complete_name_pixels(frame, ordered, box)
    evidence.update(name_completeness=complete, original_guarded_identity=dict(identity),
                    original_resolver_revalidated=resolved, original_name_ocr=[dict(item) for item in ordered],
                    independent_grade=dict(grade))
    if not complete['complete']:
        return None, evidence
    checks = []
    for threshold, parts in _model_word_glyphs(frame, model):
        check = dict(threshold=float(threshold), component_count=len(parts), suffix=[])
        if len(parts) == 6:
            for glyph_box, glyph in parts[-2:]:
                check['suffix'].append({**_roman_i_v_geometry(glyph), 'glyph_box': glyph_box})
        checks.append(check)
    evidence['checks'] = checks
    if len(checks) != 3 or not all([glyph['value'] for glyph in check['suffix']] == ['I', 'I'] for check in checks):
        return None, evidence
    basis = identity['basis']
    confidence = min(identity['confidence'], *(float(item['confidence']) for item in ordered))
    result = {**identity, 'status': 'unique', 'reasons': [], 'candidates': [target],
              'basis': basis, 'confidence': confidence,
              'candidate': dict(id=target, title=selected['title'], **{'class': selected['class']},
                                basis=basis, confidence=confidence)}
    evidence.update(adopted=True, resolver_basis_preserved=basis, roman_suffix=['I', 'I'])
    return result, evidence


def _explicit_state(texts: Sequence[str]) -> tuple[str, list[str]]:
    joined = " ".join(texts)
    flags = []
    if any(token in joined for token in PLACEHOLDER_TEXTS):
        flags.append("placeholder")
    if any(token in joined for token in UPGRADE_READY_TEXTS):
        flags.append("upgrade_ready")
    if any(token in joined for token in UNLOCKABLE_TEXTS):
        flags.append("unlockable")
    if any(token in joined for token in KEY_REQUIRED_TEXTS):
        flags.append("key_required")
    if len(flags) > 1:
        return "conflict", flags
    return (flags[0] if flags else "normal"), flags


def _guard_similar_siblings(result: dict[str, Any],
                             catalog: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Only withhold confirmation for same-class one-character siblings.

    Exact OCR text and glyph counts do not distinguish 003S/007S or MK II/MK IV.
    This guard adds no alternate selection path and does not rewrite a reading.
    """
    candidate = result.get("candidate")
    if result["status"] != "unique" or candidate is None:
        return result
    key = _key(candidate["title"])
    siblings = [row["id"] for row in catalog
                if row["id"] != candidate["id"] and row.get("class") == candidate["class"]
                and (other := _key(row["title"])) and len(other) == len(key)
                and sum(a != b for a, b in zip(key, other)) == 1]
    if siblings:
        result = {**result, "status": "ambiguous",
                  "candidates": list(dict.fromkeys([candidate["id"], *siblings])),
                  "reasons": [*result["reasons"], "same_class_one_character_sibling"]}
        result.pop("candidate", None)
    return result


@lru_cache(maxsize=1024)
def _catalog_key(title):
    return _key(title)


@lru_cache(maxsize=1024)
def _catalog_letters(key):
    return tuple(Counter(key).items())


def _best_title_matches(observed, rows):
    """Prune by the multiset upper bound on SequenceMatcher, preserving the margin."""
    counts = Counter(observed)
    def upper(key):
        common = sum(min(counts.get(c, 0), n) for c, n in _catalog_letters(key))
        return 2 * common / (len(observed) + len(key))

    ranked = sorted(((upper(key), row, key) for row, key in rows), key=lambda item: -item[0])
    best, second = None, 0.
    for bound, row, key in ranked:
        # Any remaining candidate cannot change either the winner or the
        # decision to reject a close runner-up. Keep exact best confidence.
        if best and bound < best[0] - NAME_MIN_MARGIN:
            break
        score = SequenceMatcher(None, observed, key).ratio()
        if best is None or score > best[0]:
            if best:
                second = best[0]
            best = (score, row, key)
        else:
            second = max(second, score)
    return best, second


def resolve_identity(observed_name: str, class_value: str | None,
                     catalog: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Resolve one complete name plus its independent class badge.

    The candidate set is built on the *normalised candidate family* -- the
    catalog titles whose key equals the reading's key or extends it -- never on
    the raw reading, so a worse OCR read can never buy a higher confirmation
    level.  A family spanning several keys is a prefix family: an observed,
    independent class badge may exclude siblings of a *different* class, but
    same-class siblings keep the reading unresolved, because one frame cannot
    tell a finished short name from a truncated long one.
    """
    result: dict[str, Any] = {"status": "unknown", "reasons": [], "candidates": [],
                              "basis": None, "confidence": None}
    observed = _key(observed_name)
    if not observed or len(observed) < NAME_MIN_LENGTH:
        result["reasons"].append("no_readable_complete_name")
        return result
    rows = [(row, key) for row in catalog if (key := _catalog_key(str(row.get("title", ""))))]
    if not rows:
        result["reasons"].append("empty_catalog")
        return result

    exact = [row for row, key in rows if key == observed]
    if exact:
        anchor_key = observed
        result["basis"] = "exact_full_name"
        result["confidence"] = 1.0
    else:
        (score, row, key), runner_up = _best_title_matches(observed, rows)
        result["confidence"] = round(score, 3)
        if score < NAME_MIN_RATIO or score - runner_up < NAME_MIN_MARGIN:
            result["reasons"].append("no_confident_catalog_match")
            return result
        anchor_key = key
        exact = [row]
        result["basis"] = "fuzzy_full_name"

    family = [(row, key) for row, key in rows
              if key == anchor_key or key.startswith(anchor_key)]
    family_keys = {key for _row, key in family}

    if len(family_keys) > 1:
        if class_value is not None:
            shrunk = [(row, key) for row, key in family if row.get("class") == class_value]
            if len(shrunk) == 1 and shrunk[0][1] == anchor_key:
                result.update(status="unique", candidate={
                    "id": shrunk[0][0]["id"], "title": shrunk[0][0].get("title"),
                    "class": shrunk[0][0].get("class"), "basis": result["basis"],
                    "confidence": result["confidence"]})
                result["candidates"] = [row["id"] for row, _key_value in family]
                result["reasons"].append("class_badge_excluded_differently_classed_siblings")
                return _guard_similar_siblings(result, catalog)
        result["status"] = "ambiguous"
        result["candidates"] = [row["id"] for row, _key_value in family]
        result["reasons"].append("name_is_prefix_of_longer_title")
        return result

    if len(family) != 1:
        result["status"] = "ambiguous"
        result["candidates"] = [row["id"] for row, _key_value in family]
        result["reasons"].append("multiple_titles_match_the_name")
        return result

    row = family[0][0]
    if class_value is None:
        result["status"] = "ambiguous"
        result["candidates"] = [row["id"]]
        result["reasons"].append("class_badge_unobserved")
        return result
    if row.get("class") != class_value:
        result["status"] = "ambiguous"
        result["candidates"] = [row["id"]]
        result["reasons"].append("class_badge_disagrees_with_catalog")
        result["conflict"] = {"observed": class_value, "catalog": row.get("class")}
        return result
    result["status"] = "unique"
    result["candidates"] = [row["id"]]
    result["candidate"] = {"id": row["id"], "title": row.get("title"),
                           "class": row.get("class"), "basis": result["basis"],
                           "confidence": result["confidence"]}
    return _guard_similar_siblings(result, catalog)


_USER_DISPLAY_ALIASES = ({
    "display": "TECHRULES AT96", "id": "car_b4dee8fac1ff50af", "class": "A",
    "canonical_title": "Techrules AT96 Track Version",
    "display_source": "user_exact_game_display_2026-10-11",
    "canonical_binding": "inference_from_existing_unique_non_dragonboat_AT96_catalog_entry",
}, {
    "display": "NIO EP9 ANNIVERSARY EDITION", "id": "car_64411e6f1d500fba", "class": "A",
    "canonical_title": "Nio EP9 Anniversary Special Edition",
    "contract": "exact_full_name",
    "display_source": "saved_full_display_and_user_anniversary_variant_clarification_2026-10-11",
    "canonical_binding": "inference_from_existing_unique_anniversary_EP9_catalog_entry",
}, {
    "display": "MERCEDES-BENZ 2011 CONCEPT SILVER LIGHTNING",
    "id": "car_a6acdd201446a26e", "class": "R",
    "canonical_title": "Mercedes-Benz Silver Lightning",
    "contract": "exact_full_name", "name_box_count": 3,
    "display_source": "saved_complete_three_lines_and_user_Silver_Lightning_clarification_2026-10-11",
    "canonical_binding": "existing_unique_Silver_Lightning_catalog_entry;2011_CONCEPT_preserved_in_display",
})


def _exact_full_display_alias_context(observed, catalog):
    """Resolve an exact full display spelling with the original name guards."""
    namespace = list(catalog)
    matches = []
    for alias in _USER_DISPLAY_ALIASES:
        canonical = [entry for entry in catalog if entry['id'] == alias['id']
                     and entry['title'] == alias['canonical_title'] and entry['class'] == alias['class']]
        if len(canonical) != 1:
            continue
        namespace.append({**canonical[0], 'title': alias['display']})
        if alias.get('contract') == 'exact_full_name' and _key(observed) == _key(alias['display']):
            matches.append((alias, canonical[0]))
    if len(matches) != 1:
        return None
    alias, canonical = matches[0]
    spellings = {_key(entry['title']) for entry in namespace if entry['id'] == alias['id']}
    others = [_key(entry['title']) for entry in namespace if entry['id'] != alias['id']]
    if any(other.startswith(name) or (len(other) == len(name)
           and sum(a != b for a,b in zip(other,name)) == 1)
           for name in spellings for other in others):
        return None
    return {'alias': alias, 'canonical': canonical, 'namespace': namespace,
            'selected_spellings': sorted(spellings)}


def _bounded_name_panel_pixels(frame, names, box):
    """Prove a short label's physical extent and every observed glyph/dash.

    This optional path does not lower the original minimum-width proxy. The
    same actual white component must remain unchanged across a wider domain.
    """
    result = {"complete": False, "reason": "unsupported_bounded_name_layout",
              "method_version": "05GT-bounded-name-panel-v1"}
    ordered = sorted(names, key=lambda word: word["box"][1])
    if len(ordered) != 2 or not all(_trusted(word, .9) for word in ordered):
        return result
    brand, model = ordered
    token = str(model["text"]).strip()
    if not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)?", token) or not 3 <= len(_key(token)) <= 30:
        return result
    x, y, width, height = box
    if not (SPAN_FULL_MIN <= width <= SPAN_FULL_MAX and 190 <= height <= 210
            and 0 <= x and x+width <= 1280 and 0 <= y and y+height <= 720):
        return result
    original_left, top, right, bottom = _field_roi(box, "name")
    mx, my, mw, mh = model["box"]
    bx, by, bw, bh = brand["box"]
    # Keep the original multi-component refusal before any domain expansion.
    hsv = cv2.cvtColor(frame[top:bottom, original_left:right], cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 1] < 65) & (hsv[:, :, 2] > 175)).astype(np.uint8)
    _, _, original_stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if sum(part[2] >= 85 and part[3] >= 22 for part in original_stats[1:]) > 1:
        result["reason"] = "multiple_original_name_panels"
        return result

    def component_in(left, end):
        hsv = cv2.cvtColor(frame[top:bottom, left:end], cv2.COLOR_BGR2HSV)
        mask = ((hsv[:, :, 1] < 65) & (hsv[:, :, 2] > 175)).astype(np.uint8)
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        overlap = [int(np.sum(labels[max(0,my-top):min(bottom-top,my+mh-top),
                                     max(0,mx-left):min(end-left,mx+mw-left)] == index))
                   for index in range(1, count)]
        if not overlap or max(overlap) == 0 or overlap.count(max(overlap)) != 1:
            return None
        index = overlap.index(max(overlap)) + 1
        px, py, pw, ph, area = map(int, stats[index])
        component = (labels[py:py+ph, px:px+pw] == index).astype(np.uint8)
        return {"bbox": [left+px, top+py, pw, ph], "area": area,
                "mask_sha256": hashlib.sha256(component.tobytes()).hexdigest(),
                "margins": [px, py, end-left-px-pw, bottom-top-py-ph]}

    local = component_in(max(x, original_left-4), right)
    wide = component_in(x, x+width)
    result.update(local_panel=local, wide_panel=wide)
    if local is None or wide is None:
        result["reason"] = "physical_name_component_unverified"
        return result
    if any(local[key] != wide[key] for key in ("bbox", "area", "mask_sha256")):
        result["reason"] = "horizontal_name_component_not_stable"
        return result
    px, py, pw, ph = local["bbox"]
    if ph < 22 or min(local["margins"][0], local["margins"][2], local["margins"][3]) < 2:
        result["reason"] = "name_component_touches_measurement_boundary"
        return result
    if any(not (px <= xx and py <= yy and xx+ww <= px+pw and yy+hh <= py+ph)
           for xx, yy, ww, hh in (brand["box"], model["box"])):
        result["reason"] = "observed_words_outside_physical_name_panel"
        return result
    if my < by+bh-2:
        return result
    left, audit_top, audit_right = px+3, by+bh, x+width-4
    if audit_top >= py+ph-1:
        return result
    narrow = cv2.cvtColor(frame[audit_top:py+ph-1, left:px+pw-3], cv2.COLOR_BGR2GRAY)
    threshold, _ = cv2.threshold(narrow, 0, 255, cv2.THRESH_BINARY+cv2.THRESH_OTSU)
    audit = frame[audit_top:bottom, left:audit_right]
    gray = cv2.cvtColor(audit, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(audit, cv2.COLOR_BGR2HSV)
    checks = []
    for level in (max(1, threshold-10), threshold, min(254, threshold+10)):
        # Neutral printed ink remains visible on white paper or the wider gold
        # area. Chromatic card decoration is not black name text.
        ink = ((gray < level) & (hsv[:, :, 1] < 65)).astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
        parts = sorted([list(map(int, part)) for part in stats[1:] if part[4] >= 4],
                       key=lambda part: part[0])
        valid, kinds = True, []
        for gx, gy, gw, gh, area in parts:
            if not (mx-2 <= left+gx and left+gx+gw <= mx+mw+2
                    and my-2 <= audit_top+gy and audit_top+gy+gh <= my+mh+2):
                valid = False
            kinds.append("glyph" if 4 <= gh <= 16 and gw <= 14 else
                         "dash" if gh < 4 and gw > gh and gw <= 14 else "extra")
        if kinds != ["dash" if char == "-" else "glyph" for char in token]:
            valid = False
        if valid and "-" in token:
            index = token.index("-")
            dash = parts[index]
            centre_y = dash[1]+dash[3]/2
            valid = all(part[1]+part[3]/3 <= centre_y <= part[1]+2*part[3]/3
                        for part in (parts[index-1], parts[index+1]))
        checks.append({"threshold": float(level), "components": parts,
                       "ordered_types": kinds, "passed": bool(valid)})
    result.update(complete=sum(check["passed"] for check in checks) >= 2,
                  reason="bounded_name_panel_and_ordered_ink_coverage", checks=checks,
                  audit_roi=[left,audit_top,audit_right,bottom], observed_model_token=token,
                  original_name_ocr=[dict(word) for word in ordered])
    return result


def _observed_hyphen_pixels(frame, model, *, box, brand, panel):
    """Keep the actual dash and its order; never erase it as small noise."""
    token = str(model['text']).strip()
    evidence = {'complete': False, 'checks': [], 'source_box': list(model['box'])}
    if not re.fullmatch(r'[A-Za-z0-9]+-[A-Za-z0-9]+', token):
        return evidence
    mx, my, mw, mh = model['box']
    gray = cv2.cvtColor(frame[my:my+mh, mx:mx+mw], cv2.COLOR_BGR2GRAY)
    level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY+cv2.THRESH_OTSU)
    for threshold in (max(1,level-10), level, min(254,level+10)):
        _, _, stats, _ = cv2.connectedComponentsWithStats((gray<threshold).astype(np.uint8), 8)
        parts = sorted([list(map(int,v))for v in stats[1:] if v[4]>=4], key=lambda v:v[0])
        letters = [v for v in parts if 5<=v[3]<=16 and v[2]<=14]
        passed = len(letters)==len(_key(token))
        dashes = []
        if passed:
            top=max(v[1]for v in letters);bottom=min(v[1]+v[3]for v in letters)
            dashes=[v for v in parts if v[3]<4 and v[2]>v[3] and v[2]<=14
                    and top+(bottom-top)/3<=v[1]+v[3]/2<=top+2*(bottom-top)/3]
            index=token.index('-')
            passed=(len(dashes)==1 and 0<index<len(letters)
                    and letters[index-1][0]+letters[index-1][2]<=dashes[0][0]
                    and dashes[0][0]+dashes[0][2]<=letters[index][0])
        exterior = []
        if passed:
            # The existing paper-only count excludes corner background. Check
            # the whole same-card text row too, so letters on gold cannot hide
            # in that excluded component. Keep the lower blueprint UI separate.
            px,py,pw,ph=panel
            ink_top=my+min(v[1]for v in letters)
            ink_bottom=my+max(v[1]+v[3]for v in letters)
            at=max(brand['box'][1]+brand['box'][3],ink_top-3)
            ab=min(_field_roi(box,'name')[3],_field_roi(box,'blueprints')[1],ink_bottom+3)
            al,ar=px+3,box[0]+box[2]-4
            tile=frame[at:ab,al:ar]
            ag=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
            ah=cv2.cvtColor(tile,cv2.COLOR_BGR2HSV)
            mask=((ag<threshold)&(ah[:,:,1]<65)).astype(np.uint8)
            _,_,outside_stats,_=cv2.connectedComponentsWithStats(mask,8)
            for gx,gy,gw,gh,area in outside_stats[1:]:
                ax,ay=al+int(gx),at+int(gy)
                is_dash=(gh<4 and gw>gh and gw<=14
                         and ink_top+(ink_bottom-ink_top)/3<=ay+gh/2<=ink_top+2*(ink_bottom-ink_top)/3)
                if area<4 or not (gh>=5 or is_dash):
                    continue
                inside=(mx-2<=ax and ax+gw<=mx+mw+2
                        and my-2<=ay and ay+gh<=my+mh+2)
                # A thin blueprint edge continues above the whole brand row;
                # a model glyph must not be removed merely for touching top.
                above=frame[brand['box'][1]:at,ax:ax+int(gw)]
                rail=False
                if (not inside and gw<=2 and gy==0 and ax>=px+pw
                        and above.shape[0]>=8 and above.size):
                    bg=cv2.cvtColor(above,cv2.COLOR_BGR2GRAY)
                    bs=cv2.cvtColor(above,cv2.COLOR_BGR2HSV)[:,:,1]
                    rail=bool(np.all((bg<threshold)&(bs<65)))
                if not inside and not rail:
                    passed=False
                exterior.append({'box':[ax,ay,int(gw),int(gh)],
                                 'inside_original_model_box':bool(inside),
                                 'verified_upper_brand_rail':rail})
        evidence['checks'].append({'threshold':float(threshold),'letters':letters,
                                   'midline_dashes':dashes,'same_card_row_components':exterior,
                                   'passed':bool(passed)})
    evidence['complete']=sum(c['passed']for c in evidence['checks'])>=2
    return evidence


def _complete_name_pixels(frame: np.ndarray, names: Sequence[dict[str, Any]],
                           box: Sequence[int], *, brand_min_confidence: float = .9,
                           allow_model_two_lines: bool = False,
                           allow_short_model: bool = False,
                           photo_corroboration: bool = False,
                           allow_exact_model_panel: bool = False,
                           allow_single_model_n: bool = False,
                           allow_single_line_projection: bool = False,
                           projection_seed_drop: int = 10,
                           allow_model_terminal_period: bool = False,
                           allow_chromatic_boundary_exclusion: bool = False,
                           allow_observed_hyphen: bool = False) -> dict[str, Any]:
    """Conservative completeness check for a two-line static name panel.

    This verifies a narrow layout, not arbitrary OCR accuracy: one brand line,
    one ASCII model line, an uncut white label, all model glyphs inside the OCR
    box, and a glyph count agreeing at two nearby contrast thresholds. Missing
    suffix boxes and truncated text with a retained wide OCR box both fail.
    Unsupported typography/line splitting stays unresolved.
    """
    result: dict[str, Any] = {"complete": False, "reason": "unsupported_name_layout"}
    three_line = bool(allow_model_two_lines and len(names) == 3)
    if len(names) != 2 and not three_line:
        return result
    ordered = sorted(names, key=lambda item: item["box"][1])
    brand, models = ordered[0], ordered[1:]
    model = models[0]
    if three_line:
        if (any(not _trusted(item, .9) or not re.fullmatch(r"[A-Za-z0-9 ]+", str(item["text"])) for item in models)
                or models[1]["box"][1] < models[0]["box"][1] + models[0]["box"][3] - 2
                or abs(models[0]["box"][0] - models[1]["box"][0]) > 6):
            return result
        x0, y0 = min(item['box'][0] for item in models), min(item['box'][1] for item in models)
        x1, y1 = max(item['box'][0]+item['box'][2] for item in models), max(item['box'][1]+item['box'][3] for item in models)
        model = dict(text=' '.join(str(item['text']) for item in models),
                     confidence=min(float(item['confidence']) for item in models), box=[x0,y0,x1-x0,y1-y0])
    if not _trusted(brand, brand_min_confidence) or not _trusted(model, .7 if photo_corroboration else .9):
        return result
    model_pattern = (r"[A-Za-z0-9 -]+\.?" if photo_corroboration and allow_model_terminal_period
                     else r"[A-Za-z0-9 -]+" if photo_corroboration or allow_observed_hyphen else r"[A-Za-z0-9 ]+")
    if not re.fullmatch(model_pattern, str(model["text"])):
        return result
    expected = len(_key(model["text"]))
    single_n = bool(allow_single_model_n and not three_line and _key(model['text']) == _key('N'))
    if not (1 if single_n else 2 if allow_short_model and not three_line else 3) <= expected <= 30:
        return result
    x, y, width, height = box
    if not (SPAN_FULL_MIN <= width <= SPAN_FULL_MAX and 190 <= height <= 210
            and 0 <= x and x + width <= 1280 and 0 <= y and y + height <= 720):
        return result
    x0, y0, x1, y1 = _field_roi(box, "name")
    panel = frame[y0:y1, x0:x1]
    hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)
    paper = ((hsv[:, :, 1] < 65) & (hsv[:, :, 2] > 175)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(paper, 8)
    panel_width_min = 84 if allow_exact_model_panel else 85
    labels = [tuple(map(int, s)) for s in stats[1:] if s[2] >= panel_width_min and s[3] >= 22]
    if not labels:
        # Recover the measured four-pixel left crop only for a missing panel.
        # Existing valid panels retain their original glyph measurement domain.
        x0 = max(x, x0 - 4)
        panel = frame[y0:y1, x0:x1]
        hsv = cv2.cvtColor(panel, cv2.COLOR_BGR2HSV)
        paper = ((hsv[:, :, 1] < 65) & (hsv[:, :, 2] > 175)).astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(paper, 8)
        labels = [tuple(map(int, s)) for s in stats[1:] if s[2] >= panel_width_min and s[3] >= 22]
    if len(labels) != 1:
        result["reason"] = "white_name_panel_unverified"
        return result
    px, py, pw, ph, _ = labels[0]
    bx, by, bw, bh = brand["box"]
    mx, my, mw, mh = model["box"]
    ordering_overlap = my < by + bh - 2
    if (py + ph >= panel.shape[0] - 1 or (ordering_overlap and not allow_exact_model_panel)
            or mx < x0 + px - 2 or mx + mw > x0 + px + pw + 2
            or my + mh > y0 + py + ph + 2):
        result["reason"] = "name_panel_or_ocr_box_clipped"
        return result
    if three_line and any(item['box'][0] < x0+px-2 or item['box'][0]+item['box'][2] > x0+px+pw+2
                          or item['box'][1]+item['box'][3] > y0+py+ph+2 for item in models):
        result['reason'] = 'model_line_not_inside_same_name_panel'
        return result
    if allow_exact_model_panel:
        if (three_line or bx < x0+px-2 or bx+bw > x0+px+pw+2
                or by < y0+py-2 or by+bh > y0+py+ph+2):
            result['reason']='brand_not_inside_same_name_panel';return result
        result.update(name_panel_width_minimum=84, brand_and_model_boxes_inside_panel=True,
                      original_name_ocr=[dict(item) for item in ordered])
    if photo_corroboration:
        # This geometry evidence does not prove OCR letters/counts. The photo
        # branch requires its own bound model image and raw-name corroboration.
        if three_line or (bx < x0+px-2 or bx+bw > x0+px+pw+2
                          or by < y0+py-2 or by+bh > y0+py+ph+2):
            result['reason']='brand_not_inside_same_name_panel'
            return result
        result.update(name_panel_complete=True, complete=False,
                      reason='uncut_name_panel_geometry_only_glyph_identity_unverified',
                      method_version='05CZ-photo-name-panel-v1',
                      panel=[x0+px,y0+py,pw,ph], observed_name_ocr=[dict(item) for item in ordered])
        return result
    left, right = x0 + px + 3, x0 + px + pw - 3
    top, bottom = by + bh, y0 + py + ph - 1
    if top >= bottom:
        return result
    line_edges = [top, bottom]
    expected_lines = [len(_key(str(item['text']))) for item in models]
    if three_line:
        if any(not 3 <= count <= 30 for count in expected_lines):
            return result
        midpoint = round(((models[0]['box'][1]+models[0]['box'][3]/2)
                         +(models[1]['box'][1]+models[1]['box'][3]/2))/2)
        if not top < midpoint < bottom:
            return result
        line_edges = [top, midpoint, bottom]
    gray = cv2.cvtColor(frame[top:bottom, left:right], cv2.COLOR_BGR2GRAY)
    threshold, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if three_line or allow_single_line_projection:
        # Fixed low-contrast projection separates actual character columns even
        # when a small glyph fragments vertically or adjacent glyphs touch at T.
        # Derive spans from pixels alone; expected text never steers segmentation.
        def runs(values):
            values = np.asarray(values, dtype=bool)
            starts = np.where(values & ~np.r_[False, values[:-1]])[0]
            ends = np.where(values & ~np.r_[values[1:], False])[0] + 1
            return list(zip(starts.tolist(), ends.tolist()))

        background_exclusions = []
        chromatic_boundary_exclusions = []

        def ink_at(level, *, exclude_top_background=True):
            ink = (gray < level).astype(np.uint8)
            _, labels, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
            for index, (gx, gy, gw, gh, area) in enumerate(stats[1:], 1):
                if gy == 0 and (gx == 0 or gx + gw == gray.shape[1]):
                    ink[labels == index] = 0  # original corner-background exclusion
            if allow_chromatic_boundary_exclusion and not three_line:
                # One zero-seed chromatic pixel at the measurement's lower
                # boundary is card decoration, not neutral printed name ink.
                # Never erase pixels inside any original OCR model box.
                saturation = cv2.cvtColor(frame[top:bottom, left:right], cv2.COLOR_BGR2HSV)[:, :, 1]
                for index, (gx, gy, gw, gh, area) in enumerate(stats[1:], 1):
                    if gw != 1 or gh != 1 or area != 1 or gy+gh != gray.shape[0]:
                        continue
                    absolute_x, absolute_y = left+int(gx), top+int(gy)
                    if (saturation[gy, gx] <= 65 or gray[gy, gx] < seed_level
                            or mx-2 <= absolute_x < mx+mw+2 and my-2 <= absolute_y < my+mh+2):
                        continue
                    ink[labels == index] = 0
                    if exclude_top_background:
                        chromatic_boundary_exclusions.append(dict(threshold=float(level),
                            box=[absolute_x, absolute_y, 1, 1], area=1, seed_pixels=0,
                            saturation=int(saturation[gy, gx]), saturation_gate_gt=65,
                            outside_original_model_box=True, touches_measurement_bottom=True,
                            rule='zero_seed_single_chromatic_lower_boundary_pixel'))
            # Narrow top boundary background beside the observed brand box.
            # Never erase a supported seed or a glyph-shaped zero-seed component.
            seed_raw = gray < seed_level
            if exclude_top_background and top > 0:
                above = cv2.cvtColor(frame[top-1:top,left:right],cv2.COLOR_BGR2GRAY)[0]
                _, boundary_labels, boundary_stats, _ = cv2.connectedComponentsWithStats(ink, 8)
                for index,(gx,gy,gw,gh,area) in enumerate(boundary_stats[1:],1):
                    component=boundary_labels==index
                    if (gy==0 and gw>14 and gh<4 and left+gx>=bx+bw-2
                            and not np.any(component & seed_raw)
                            and np.all(above[gx:gx+gw] < level)):
                        ink[component]=0
                        background_exclusions.append(dict(threshold=float(level),
                            box=[left+int(gx),top+int(gy),int(gw),int(gh)],
                            seed_pixels=0, rule='top_boundary_wide_thin_brand_background',
                            above_dark_connected=True))
            return ink

        seed_level = max(1, threshold - projection_seed_drop)
        seed = ink_at(seed_level)
        bands = [(a-top, b-top) for a,b in zip(line_edges, line_edges[1:])]
        spans = [runs(seed[a:b].any(axis=0)) for a,b in bands]
        checks = []
        for level in (threshold, min(254, threshold + 10)):
            ink = ink_at(level)
            raw_ink = ink_at(level, exclude_top_background=False)
            lines = []
            for index, (a,b) in enumerate(bands):
                row = ink[a:b]
                raw_row = raw_ink[a:b]
                xx,yy = np.meshgrid(np.arange(row.shape[1])+left, np.arange(a,b)+top)
                lx,ly,lw,lh = models[index]['box']
                uncovered = bool(np.any(raw_row.astype(bool) & ~((xx >= lx-2) & (xx < lx+lw+2)
                                          & (yy >= ly-2) & (yy < ly+lh+2))))
                coverage = np.zeros(row.shape[1], dtype=bool)
                support = []
                for start,end in spans[index]:
                    coverage[max(0,start-1):min(row.shape[1],end+1)] = True
                    ys,_ = np.where(row[:,start:end])
                    height = int(ys.max()-ys.min()+1) if len(ys) else 0
                    support.append({'span':[start,end], 'area':int(len(ys)), 'height':height,
                                    'passed':bool(len(ys)>=4 and 4<=height<=16 and end-start<=14)})
                original_extra_mask=row.astype(bool) & ~coverage[None,:]
                accepted_extra=np.zeros(row.shape,dtype=bool)
                association=[]
                if np.any(original_extra_mask):
                    _, high_labels, high_stats, _ = cv2.connectedComponentsWithStats(row, 8)
                    for high_index,(gx,gy,gw,gh,area) in enumerate(high_stats[1:],1):
                        component=high_labels==high_index
                        if not np.any(component & original_extra_mask):continue
                        owners=[i for i,(start,end) in enumerate(spans[index])
                                if np.any(component[:,start:end] & seed[a:b,start:end].astype(bool))]
                        accepted=bool(len(owners)==1 and gw<=14 and 4<=gh<=16)
                        association.append(dict(component_box=[int(gx),int(gy),int(gw),int(gh)],
                            seed_span_owners=owners,accepted=accepted))
                        if accepted:accepted_extra |= component & original_extra_mask
                extra = bool(np.any(original_extra_mask & ~accepted_extra))
                ink_bands = runs(row.any(axis=1))
                line_evidence = {'count':len(spans[index]), 'supports':support,
                                 'uncovered':uncovered, 'extra_ink':extra, 'ink_bands':ink_bands,
                                 'passed':bool(not uncovered and not extra and len(ink_bands)==1
                                               and all(v['passed'] for v in support))}
                if np.any(accepted_extra):
                    line_evidence.update(original_extra_ink=True, component_association=association)
                lines.append(line_evidence)
            invalid = not all(v['passed'] for v in lines)
            checks.append({'threshold':float(level), 'glyphs':sum(len(v) for v in spans),
                           'model_line_glyphs':[len(v) for v in spans],
                           'expected_model_line_glyphs':expected_lines,
                           'uncovered_or_merged':invalid, 'model_line_uncovered_or_merged':invalid,
                           'projection_support':lines})
        result.update(complete=all(not c['uncovered_or_merged'] and c['model_line_glyphs']==expected_lines
                                   for c in checks), reason='model_projection_count_and_coverage',
                      method_version=('05CM-three-line-projection-v1' if three_line else
                                      '05GT-single-model-line-projection-v1'), expected_glyphs=expected,
                      checks=checks, panel=[x0+px,y0+py,pw,ph],
                      layout='brand_two_model_lines' if three_line else 'brand_one_model_line',
                      observed_model_lines=[dict(item) for item in models], model_line_edges=line_edges,
                      observed_model_joined=str(model['text']), projection_seed_threshold=float(seed_level),
                      projection_seed_spans=spans)
        consumed_association = any('component_association' in line
            for check in checks for line in check['projection_support'])
        if background_exclusions or consumed_association:
            result.update(method_version=('05DC-three-line-seed-component-mask-v1' if three_line else
                                          '05GT-single-model-line-seed-component-mask-v1'),
                          previous_method_version=('05CM-three-line-projection-v1' if three_line else
                                                   '05GT-single-model-line-projection-v1'),
                          background_exclusions=background_exclusions,
                          raw_uncovered_checked_before_background_mask=True)
        if chromatic_boundary_exclusions:
            result.update(method_version='05IY-single-model-projection-chromatic-boundary-v1',
                          previous_method_version=result['method_version'],
                          chromatic_boundary_exclusions=chromatic_boundary_exclusions,
                          original_OCR_model_box=list(model['box']), original_name_ocr=[dict(item) for item in ordered],
                          neutral_model_ink_and_original_seed_spans_preserved=True)
        return result
    n_shape = None
    if single_n:
        # Shape is measured from the actual observed model box, independently
        # of the wider label's background contrast. The full model-line scan
        # below still checks every glyph and uncovered ink at its own levels.
        model_gray = cv2.cvtColor(frame[my:my+mh, mx:mx+mw], cv2.COLOR_BGR2GRAY)
        seed, _ = cv2.threshold(model_gray,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
        forms = []
        for level in (max(1,seed-10),seed,min(254,seed+10)):
            _, labels, stats, _ = cv2.connectedComponentsWithStats((model_gray<level).astype(np.uint8),8)
            parts = [i for i in range(1,len(stats)) if stats[i,4]>=4]
            form = dict(threshold=float(level), parts=len(parts), passed=False)
            if len(parts)==1:
                gx,gy,gw,gh,area=map(int,stats[parts[0]])
                local=(labels[gy:gy+gh,gx:gx+gw]==parts[0]).astype(np.uint8)
                centers=[float(np.flatnonzero(line[1:-1]).mean())
                         if np.any(line[1:-1]) else None for line in local]
                left_stem=float(local[:,:min(2,gw)].mean(axis=0).max())
                right_stem=float(local[:,max(0,gw-2):].mean(axis=0).max())
                occupancy=local.mean(axis=0)
                left_columns=[i for i in range(min(2,gw)) if occupancy[i]>=.8]
                right_columns=[i for i in range(max(0,gw-2),gw) if occupancy[i]>=.8]
                inner_left=max(left_columns)+1 if left_columns else 0
                inner_right=min(right_columns) if right_columns else gw
                # Remove the actual measured stems, including their second
                # pixel. A fixed one-column trim left solid stems in the
                # diagonal centroid when antialiasing thickened this N.
                diagonal_centers=[float(np.flatnonzero(line[inner_left:inner_right]).mean())
                    if np.any(line[inner_left:inner_right]) else None for line in local]
                upper=[v for v in diagonal_centers[:max(2,gh//3)] if v is not None]
                lower=[v for v in diagonal_centers[-max(2,gh//3):] if v is not None]
                body_rows=sum(v is not None for v in centers)/gh
                shift=float(np.mean(lower)-np.mean(upper)) if upper and lower else 0.
                passed=bool(4<=gw<=12 and 6<=gh<=16 and left_stem>=.8 and right_stem>=.8
                            and body_rows>=.7 and shift>=max(1.,(inner_right-inner_left)*.3))
                form.update(glyph_box=[gx,gy,gw,gh],left_stem=left_stem,right_stem=right_stem,
                    body_rows=body_rows,diagonal_shift=shift,passed=passed,
                    measured_left_stem_columns=left_columns,measured_right_stem_columns=right_columns,
                    diagonal_domain=[inner_left,inner_right],
                    diagonal_shift_minimum=max(1.,(inner_right-inner_left)*.3),
                    mask_sha256=hashlib.sha256(local.tobytes()).hexdigest())
            forms.append(form)
        n_shape=dict(passed=all(f['passed'] for f in forms),source_box=list(model['box']),
                     threshold_basis='observed_model_box_Otsu_fixed_offsets',contrasts=forms,
                     method_version='05FV-single-N-measured-stem-domain-v2')
    checks = []
    for level in (max(1, threshold - 10), threshold, min(254, threshold + 10)):
        _, glyph_labels, glyphs, _ = cv2.connectedComponentsWithStats((gray < level).astype(np.uint8), 8)
        count, invalid = 0, False
        model_top_deltas = []
        line_counts = [0 for _ in models]
        line_invalid = False
        for component_index, (gx, gy, gw, gh, area) in enumerate(glyphs[1:], 1):
            # The blueprint's diagonal/brand background enters at a crop corner.
            if area < 4 or (gy == 0 and (gx == 0 or gx + gw == gray.shape[1])):
                continue
            if gh < 4:
                continue
            if gw > 14 or gh > 16:
                invalid = True
                continue
            cx, cy = left + gx + gw / 2, top + gy + gh / 2
            if not (mx - 2 <= cx <= mx + mw + 2 and my - 2 <= cy <= my + mh + 2):
                invalid = True
            if three_line:
                rows = [index for index in range(2) if line_edges[index] <= top+gy
                        and top+gy+gh <= line_edges[index+1]]
                if len(rows) != 1:
                    line_invalid = True
                else:
                    index = rows[0]
                    lx,ly,lw,lh = models[index]['box']
                    if not (lx-2 <= cx <= lx+lw+2 and ly-2 <= cy <= ly+lh+2):
                        line_invalid = True
                    line_counts[index] += 1
            model_top_deltas.append(int(gy))
            count += 1
        check = {"threshold": float(level), "glyphs": count, "uncovered_or_merged": invalid}
        if three_line:
            check.update(model_line_glyphs=line_counts, expected_model_line_glyphs=expected_lines,
                         model_line_uncovered_or_merged=line_invalid)
        if allow_exact_model_panel and ordering_overlap:
            check.update(real_model_top_deltas=model_top_deltas,
                         model_glyph_touches_scan_top=any(delta==0 for delta in model_top_deltas))
        checks.append(check)
    result.update(complete=sum(c["glyphs"] == expected and not c["uncovered_or_merged"]
                               and not c.get("model_glyph_touches_scan_top", False)
                               and (not three_line or (c['model_line_glyphs'] == expected_lines
                                   and not c['model_line_uncovered_or_merged']))
                               for c in checks) >= 2,
                  reason="model_glyph_count_and_coverage", expected_glyphs=expected,
                  checks=checks, panel=[x0 + px, y0 + py, pw, ph])
    if single_n:
        result.update(complete=bool(result['complete'] and all(c['glyphs']==1
            and not c['uncovered_or_merged'] for c in checks) and n_shape['passed']),
            method_version='05FS-single-model-N-pixels-v1', observed_model_ocr=dict(model),
            single_model_N_shape=n_shape)
    if allow_exact_model_panel and ordering_overlap:
        physical_separation = all(not c['model_glyph_touches_scan_top'] for c in checks)
        result['complete'] = bool(result['complete'] and physical_separation)
        result.update(line_separation_all_contrasts_passed=physical_separation,
                      ocr_model_top_ordering_failed=True, model_scan_top=top,
                      line_separation_basis='actual_glyph_below_brand_box',
                      original_model_box=list(model['box']))
    if three_line:
        result.update(layout='brand_two_model_lines', observed_model_lines=[dict(item) for item in models],
                      model_line_edges=line_edges, observed_model_joined=str(model['text']))
    if allow_observed_hyphen:
        dash = _observed_hyphen_pixels(frame, model, box=box, brand=brand,
                                       panel=[x0+px,y0+py,pw,ph])
        result.update(complete=bool(result['complete'] and dash['complete']),
                      observed_hyphen_evidence=dash)
    return result



# Fixed thumbnail brand pictures, independent of model/catalog/class. Frozen from
# reviewed frames; never a model, an OCR alias or an inventory donor.
_LOGOS = {
    'DODGE': ('dodge_logo', '05CT-dodge-logo-v1'),
    'Ford': ('ford_logo', '05HC-ford-logo-v1'),
}


def _observe_logo(frame: np.ndarray, box: Sequence[int], brand: str) -> dict[str, Any]:
    name, method = _LOGOS[brand]
    logo = garage_labels.picture(name)
    x, y, width, _ = box
    roi = [x+width-122, y+14, x+width-48, y+44]
    left, top, right, bottom = roi
    result = dict(observed=False, value=None, source='pixel_thumbnail_brand',
                  method_version=method, roi=roi, threshold=.9,
                  score=None, template=garage_labels.source(name))
    if left < 0 or top < 0 or right > frame.shape[1] or bottom > frame.shape[0]:
        return result
    score, location = garage_labels.find(frame[top:bottom, left:right], logo)
    result.update(score=float(score), box=[left+location[0], top+location[1], logo.shape[1], logo.shape[0]])
    if score >= .9:
        result.update(observed=True, value=brand)
    return result


def _short_model_image_brand_identity(frame,names,box,catalog,grade):
    """A brand image narrows the family; original OCR and pixels prove its model."""
    if len(names)!=2:return None,None
    ordered=sorted(names,key=lambda word:word['box'][1]);brand,model=ordered
    if (not all(_trusted(word,.9) for word in ordered)
            or not re.fullmatch(r'[A-Za-z0-9]{2}',str(model['text']))):
        return None,None
    brand_key=_key(str(brand['text']));prefix=_key('Ford')
    if (len(brand_key)!=len(prefix) or sum(a!=b for a,b in zip(brand_key,prefix))>1
            or any(brand_key==_key(' '.join(str(row['title']).split()[:boundary]))
                   and brand_key!=prefix for row in catalog
                   for boundary in range(1,len(str(row['title']).split())))):
        return None,None
    image_brand=_observe_logo(frame,box,'Ford')
    evidence=dict(method_version='05HC-short-model-image-brand-v1',
        original_name_ocr=[dict(word) for word in ordered],
        image_brand_observation=image_brand,independent_grade=dict(grade))
    if not image_brand['observed']:return None,evidence
    complete=_complete_name_pixels(frame,ordered,box,allow_short_model=True)
    evidence['name_completeness']=complete
    if not complete['complete']:return None,evidence
    model_key=_key(str(model['text']));matches=[]
    for row in catalog:
        words=str(row['title']).split()
        if any(_key(' '.join(words[:boundary]))==_key(image_brand['value'])
               and _key(' '.join(words[boundary:]))==model_key
               for boundary in range(1,len(words))):matches.append(row)
    evidence['image_brand_exact_model_candidates']=[row['id'] for row in matches]
    if (len(matches)!=1 or grade.get('value')!=matches[0].get('class')
            or grade.get('source') in (None,'none')):
        return None,evidence
    row=matches[0];basis='complete_short_model_with_image_brand_and_independent_class'
    confidence=min(float(brand['confidence']),float(model['confidence']),image_brand['score'])
    identity=dict(status='unique',candidates=[row['id']],reasons=[],basis=basis,
        confidence=confidence,candidate=dict(id=row['id'],title=row['title'],
            **{'class':row['class']},basis=basis,confidence=confidence))
    evidence.update(complete=True,identity_basis=basis,
        scope='image_brand_only;complete_current_model_pixels_exclude_unread_suffix')
    return _guard_similar_siblings(identity,catalog),evidence


# Specific model photograph, not a brand logo or a same-card association.
_SALEEN_MODEL_SOURCE = garage_labels.source('saleen_s1_photo')
_SALEEN_MODEL_TEMPLATE = garage_labels.picture('saleen_s1_photo')


def _observe_model_photo(frame, box, template, title, method_version, provenance):
    """One fixed card-local NCC measurement shared by the two supported photos."""
    x,y,width,height=box
    roi=[x+width-122,y+30,x+width-17,y+100]
    left,top,right,bottom=roi
    if (not SPAN_FULL_MIN<=width<=SPAN_FULL_MAX or not 190<=height<=210
            or left<0 or top<0 or right>frame.shape[1] or bottom>frame.shape[0]):
        return None
    _,score,_,location=cv2.minMaxLoc(cv2.matchTemplate(frame[top:bottom,left:right],
                                  template,cv2.TM_CCOEFF_NORMED))
    height,width=template.shape[:2]
    return dict(observed=bool(score>=.9),value=title if score>=.9 else None,
                source='pixel_blueprint_model',method_version=method_version,score=float(score),threshold=.9,
                roi=roi,box=[left+location[0],top+location[1],width,height],template=dict(provenance))


def _saleen_model_image_identity(frame, items, box, independent_class, catalog):
    names = sorted(_name_items(items, box), key=lambda word: (word['box'][1],word['box'][0]))
    brands = [word for word in names if _key(str(word['text'])) == 'saleen' and _trusted(word,.85)]
    if len(brands) != 1 or names[0] is not brands[0]:
        return None, None
    original_models = names[1:]
    observed_model = _key(' '.join(str(word['text']) for word in original_models))
    row = next((row for row in catalog if row.get('id') == _SALEEN_MODEL_SOURCE['source_model_id']), None)
    evidence = dict(identity_gate='unresolved', original_name_ocr=[dict(word) for word in names],
                    independent_class_value=independent_class)
    if row is None or _key(row['title']) != 'saleens1':
        evidence['identity_gate']='source_model_catalog_binding_missing';return None,evidence
    if observed_model and any(observed_model == _key(' '.join(str(entry.get('title','')).split()[:boundary]))
            and not observed_model.startswith('saleen') for entry in catalog
            for boundary in range(1,len(str(entry.get('title','')).split()))):
        evidence['identity_gate']='observed_other_brand_conflict';return None,evidence
    # A reliable other model observation cannot be replaced by a high image score.
    if observed_model and observed_model != 's1' and any(
            observed_model == suffix or (len(observed_model)>=2 and suffix.startswith(observed_model))
            for entry in catalog for boundary in range(1,len(str(entry.get('title','')).split()))
            if (suffix := _key(' '.join(str(entry['title']).split()[boundary:])))):
        evidence['identity_gate']='observed_other_model_conflict';return None,evidence
    # Preserve same-brand extending/near-title ambiguity instead of using the
    # source ID to bypass family or sibling protection.
    target = _key(row['title'])
    if any(entry.get('id') != row['id'] and _key(entry.get('title','')).startswith('saleen')
           and (target.startswith(_key(entry['title'])) or _key(entry['title']).startswith(target)
                or SequenceMatcher(None,target,_key(entry['title'])).ratio() >= NAME_MIN_RATIO)
           for entry in catalog):
        evidence['identity_gate']='source_model_family_not_unique';return None,evidence
    if independent_class is None or independent_class != row.get('class'):
        evidence['identity_gate']='independent_class_not_confirmed';return None,evidence
    observed=_observe_model_photo(frame,box,_SALEEN_MODEL_TEMPLATE,'Saleen S1',
                                  '05CV-saleen-s1-v1',_SALEEN_MODEL_SOURCE)
    if observed is None:
        evidence['identity_gate']='model_image_geometry_unsupported';return None,evidence
    score=observed['score']
    evidence['image_model_observation']=observed
    if not observed['observed']:
        evidence['identity_gate']='model_image_not_observed';return None,evidence
    basis='model_image_with_ocr_brand_and_independent_class'
    identity=dict(status='unique',candidates=[row['id']],reasons=[],basis=basis,
                  confidence=min(float(brands[0]['confidence']),float(score)),
                  candidate=dict(id=row['id'],title=row['title'],**{'class':row['class']},basis=basis,
                                 confidence=min(float(brands[0]['confidence']),float(score))))
    evidence.update(identity_gate='passed',identity_basis=basis,observed_brand=str(brands[0]['text']),
                    observed_model_ocr=' '.join(str(word['text']) for word in original_models))
    return _guard_similar_siblings(identity,catalog),evidence


_R1_MODEL_SOURCE = garage_labels.source('praga_r1_photo')
_R1_MODEL_TEMPLATE = garage_labels.picture('praga_r1_photo')


def _r1_model_image_identity(frame, items, box, independent_class, catalog):
    names=sorted(_name_items(items,box),key=lambda word:(word['box'][1],word['box'][0]))
    if (len(names)!=2 or not re.fullmatch(r'[A-Za-z0-9]{2}',str(names[1]['text']))
            or _key(str(names[1]['text']))!='r1' or not _trusted(names[0],.7) or not _trusted(names[1],.9)):
        return None,None
    brand,model=names
    evidence=_complete_name_pixels(frame,names,box,brand_min_confidence=.7,allow_short_model=True)
    evidence.update(original_name_ocr=[dict(word) for word in names],independent_class_value=independent_class)
    if not evidence['complete']:
        return None,evidence
    # The photo is a specific old Praga R1 observation. OCR stays raw; known
    # other manufacturers (including SIN) still conflict with that observation.
    brand_key=_key(str(brand['text']))
    if brand_key!='praga' and any(brand_key==_key(' '.join(str(row.get('title','')).split()[:boundary]))
            for row in catalog for boundary in range(1,len(str(row.get('title','')).split()))):
        evidence['identity_gate']='observed_brand_conflicts_with_model_image';return None,evidence
    matches=[];nearby=set()
    for row in catalog:
        words=str(row.get('title','')).split()
        for boundary in range(1,len(words)):
            suffix=_key(' '.join(words[boundary:]));prefix=_key(' '.join(words[:boundary]))
            if not suffix:continue
            if suffix=='r1':matches.append(row)
            elif (suffix.startswith('r1') or 'r1'.startswith(suffix) or SequenceMatcher(None,'r1',suffix).ratio()>=NAME_MIN_RATIO):
                if len(prefix)==5 and sum(a!=b for a,b in zip(prefix,'praga'))<=1:nearby.add(row['id'])
    if (len(matches)!=1 or nearby or matches[0]['id']!=_R1_MODEL_SOURCE['source_model_id']
            or _key(matches[0]['title'])!='pragar1'):
        evidence['identity_gate']='model_suffix_not_unique_or_has_nearby_titles';return None,evidence
    row=matches[0]
    if independent_class is None or independent_class!=row.get('class'):
        evidence['identity_gate']='independent_class_not_confirmed';return None,evidence
    observed=_observe_model_photo(frame,box,_R1_MODEL_TEMPLATE,'Praga R1','05CX-praga-r1-v1',_R1_MODEL_SOURCE)
    if observed is None:
        evidence['identity_gate']='model_image_geometry_unsupported';return None,evidence
    evidence['image_model_observation']=observed
    if not observed['observed']:
        evidence['identity_gate']='model_image_not_observed';return None,evidence
    basis='exact_short_model_with_model_image_and_independent_class'
    confidence=min(float(model['confidence']),observed['score'])
    identity=dict(status='unique',candidates=[row['id']],reasons=[],basis=basis,confidence=confidence,
                  candidate=dict(id=row['id'],title=row['title'],**{'class':row['class']},basis=basis,confidence=confidence))
    evidence.update(identity_gate='passed',identity_basis=basis,observed_brand=str(brand['text']),
                    observed_model_ocr=str(model['text']),exact_suffix_scope='all_catalog',
                    near_scope='photo_observed_brand_compatible_model_suffixes')
    return _guard_similar_siblings(identity,catalog),evidence



_AMG_MODEL_SOURCE = garage_labels.source('amg_black_series_photo')
_AMG_MODEL_TEMPLATE = garage_labels.picture('amg_black_series_photo')


def _amg_thin_model_name_panel(frame, names, box):
    """Geometry only for the AMG photo branch's split tall/thin label."""
    result = dict(complete=False, name_panel_complete=False,
                  reason="amg_split_label_unverified", method_version="05HR-amg-split-label-v1")
    if len(names) != 2:
        return result
    brand, model = sorted(names, key=lambda item: item["box"][1])
    if (not _trusted(brand, .9) or not _trusted(model, .7)
            or not re.fullmatch(r"[A-Za-z0-9 -]+", str(model["text"]))):
        return result
    x, y, width, height = box
    if not (SPAN_FULL_MIN <= width <= SPAN_FULL_MAX and 190 <= height <= 210
            and 0 <= x and x+width <= 1280 and 0 <= y and y+height <= 720):
        return result
    x0, y0, x1, y1 = _field_roi(box, "name")
    def masks(left):
        hsv = cv2.cvtColor(frame[y0:y1, left:x1], cv2.COLOR_BGR2HSV)
        white = ((hsv[:, :, 1] < 65) & (hsv[:, :, 2] > 175)).astype(np.uint8)
        _, _, stats, _ = cv2.connectedComponentsWithStats(white, 8)
        return hsv, white, [tuple(map(int, z)) for z in stats[1:] if z[2] >= 85 and z[3] >= 22]
    hsv, white, labels = masks(x0)
    if not labels:
        x0 = max(x, x0-4)
        hsv, white, labels = masks(x0)
    if len(labels) != 1:
        return result
    px, py, pw, ph, _ = labels[0]
    bx, by, bw, bh = brand["box"]
    mx, my, mw, mh = model["box"]
    # Keep every old ordering/bottom/brand/left test. Only the measured tall
    # component's right bound may be replaced by the connected thin label.
    if (py+ph >= white.shape[0]-1 or my < by+bh-2 or mx < x0+px-2
            or my+mh > y0+py+ph+2 or bx < x0+px-2 or bx+bw > x0+px+pw+2
            or by < y0+py-2 or by+bh > y0+py+ph+2
            or not (x0 <= mx and mx+mw <= x1 and y0 <= my and my+mh <= y1)):
        return result
    stop = min(y1-4, my+mh+2)
    if stop <= my:
        return result
    # V>175 remains the original white test. Neutral dark glyphs are recorded
    # separately; their union only measures a connected label body, not white.
    neutral = (hsv[my-y0:stop-y0, :, 1] < 65).astype(np.uint8)
    _, _, strips, _ = cv2.connectedComponentsWithStats(neutral, 8)
    strips = [tuple(map(int, z)) for z in strips[1:]
              if z[2] >= 85 and z[3] >= mh-2
              and z[0] <= px+3 < z[0]+z[2]]
    if len(strips) != 1:
        return result
    sx, sy, sw, sh, _ = strips[0]
    left, top, right, bottom = x0+sx, my+sy, x0+sx+sw, my+sy+sh
    if (mx < left-2 or mx+mw > right+2 or my < top-2 or my+mh > bottom+2
            or right >= x1-1 or bottom >= stop):
        return result
    # Inspect the whole remaining name field for unread right/lower neutral
    # ink, stopping before its fixed four-row overlap with the status field.
    field_hsv = hsv[my-y0:y1-y0-4]
    ink = ((field_hsv[:, :, 1] < 65) & (field_hsv[:, :, 2] < 175)).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
    ink_boxes = [[int(ix+x0), int(iy+my), int(iw), int(ih), int(area)]
                 for ix, iy, iw, ih, area in stats[1:] if area >= 3 and ih >= 2]
    if not ink_boxes or any(ix < mx-2 or ix+iw > mx+mw+2 or iy+ih > my+mh+2
                            for ix, iy, iw, ih, _ in ink_boxes):
        result.update(reason="amg_unread_model_ink", ink_boxes=ink_boxes)
        return result
    if (min(z[0] for z in ink_boxes)-left < 2
            or right-max(z[0]+z[2] for z in ink_boxes) < 2
            or bottom-max(z[1]+z[3] for z in ink_boxes) < 1):
        return result
    result.update(name_panel_complete=True, reason="amg_connected_thin_label_geometry_only",
                  brand_panel=[x0+px,y0+py,pw,ph], model_label=[left,top,sw,sh],
                  observed_name_ocr=[dict(brand),dict(model)], white_threshold=dict(saturation_lt=65,value_gt=175),
                  neutral_ink_boxes=ink_boxes, model_field_bounds=[x0,y0,x1,y1])
    return result


def _amg_model_image_identity(frame, items, box, independent_class, catalog):
    """One damaged long name corroborated by its independently bound photo.

    The .8 name ratio only corroborates this .9 photo observation; the general
    OCR resolver remains .88. Neither a brand nor a best image score suffices.
    """
    names=sorted(_name_items(items,box),key=lambda word:(word['box'][1],word['box'][0]))
    if len(names)!=2 or not _trusted(names[0],.9) or not _trusted(names[1],.7):
        return None,None
    brand,model=names
    brand_key=_key(str(brand['text']));expected_brand='mercedesbenz'
    if not (brand_key==expected_brand or (len(brand_key)==len(expected_brand)
            and sum(a!=b for a,b in zip(brand_key,expected_brand))==1)):
        return None,None
    evidence=dict(original_name_ocr=[dict(word) for word in names],
                  independent_class_value=independent_class,identity_gate='unresolved',
                  ocr_corroboration_scope='AMG Black Series photo cross-check only',
                  ocr_corroboration_min_ratio=.8,ocr_corroboration_min_margin=NAME_MIN_MARGIN)
    row=next((entry for entry in catalog if entry.get('id')==_AMG_MODEL_SOURCE['source_model_id']),None)
    if row is None or _key(row['title'])!='mercedesbenzmercedesamggtblackseries':
        evidence['identity_gate']='source_model_catalog_binding_missing';return None,evidence
    name_pixels=_complete_name_pixels(frame,names,box,brand_min_confidence=.9,
                                      photo_corroboration=True)
    if (not name_pixels.get('name_panel_complete')
            and name_pixels.get('reason') == 'name_panel_or_ocr_box_clipped'):
        split_panel = _amg_thin_model_name_panel(frame, names, box)
        if split_panel.get('name_panel_complete'):
            split_panel['original_tall_panel_evidence'] = name_pixels
            name_pixels = split_panel
    evidence['name_panel_observation']=name_pixels
    if not name_pixels.get('name_panel_complete'):
        evidence['identity_gate']='name_panel_geometry_unverified';return None,evidence
    observed_model=_key(str(model['text']));target=_key(row['title'])
    target_model='mercedesamggtblackseries'
    if (not re.fullmatch(r'[A-Za-z0-9 -]+',str(model['text']))
            or model['box'][1]<brand['box'][1]+brand['box'][3]-2):
        evidence['identity_gate']='unsupported_name_layout';return None,evidence
    # Known other brands/models and a shortened target cannot be donated a
    # model identity by the photo. Check raw text before taking a photo score.
    if brand_key!=expected_brand and any(brand_key==_key(' '.join(str(entry['title']).split()[:boundary]))
            for entry in catalog for boundary in range(1,len(str(entry['title']).split()))):
        evidence['identity_gate']='observed_other_brand_conflict';return None,evidence
    for entry in catalog:
        for boundary in range(1,len(str(entry['title']).split())):
            suffix=_key(' '.join(str(entry['title']).split()[boundary:]))
            if not observed_model or not suffix:continue
            if entry['id']!=row['id'] and (observed_model==suffix or suffix.startswith(observed_model)):
                evidence['identity_gate']='observed_other_model_conflict';return None,evidence
    if observed_model!=target_model and target_model.startswith(observed_model):
        evidence['identity_gate']='observed_target_model_prefix';return None,evidence
    if any(entry.get('id')!=row['id'] and _key(entry.get('title','')).startswith(expected_brand)
           and (target.startswith(_key(entry['title'])) or _key(entry['title']).startswith(target)
                or SequenceMatcher(None,target,_key(entry['title'])).ratio()>=NAME_MIN_RATIO)
           for entry in catalog):
        evidence['identity_gate']='source_model_family_not_unique';return None,evidence
    observed=_key(' '.join(str(word['text']) for word in names))
    scored=sorted(((SequenceMatcher(None,observed,_key(str(entry['title']))).ratio(),entry)
                   for entry in catalog),key=lambda pair:pair[0],reverse=True)
    ratio=scored[0][0] if scored else 0.0
    margin=ratio-(scored[1][0] if len(scored)>1 else 0.0)
    evidence.update(ocr_corroboration_ratio=ratio,ocr_corroboration_margin=margin,
                    ocr_corroboration_catalog_scope='all_catalog')
    if not scored or scored[0][1]['id']!=row['id'] or ratio<.8 or margin<NAME_MIN_MARGIN:
        evidence['identity_gate']='model_ocr_not_corroborated';return None,evidence
    if independent_class is None or independent_class!=row.get('class'):
        evidence['identity_gate']='independent_class_not_confirmed';return None,evidence
    photo=_observe_model_photo(frame,box,_AMG_MODEL_TEMPLATE,row['title'],
                               '05CZ-amg-black-series-v1',_AMG_MODEL_SOURCE)
    if photo is None:
        evidence['identity_gate']='model_image_geometry_unsupported';return None,evidence
    evidence['image_model_observation']=photo
    if not photo['observed']:
        evidence['identity_gate']='model_image_not_observed';return None,evidence
    basis='model_image_with_damaged_long_name_and_independent_class'
    confidence=min(float(brand['confidence']),float(model['confidence']),float(photo['score']))
    identity=dict(status='unique',candidates=[row['id']],reasons=[],basis=basis,confidence=confidence,
                  candidate=dict(id=row['id'],title=row['title'],**{'class':row['class']},
                                 basis=basis,confidence=confidence))
    evidence.update(identity_gate='passed',identity_basis=basis,
                    observed_brand=str(brand['text']),observed_model_ocr=str(model['text']))
    return _guard_similar_siblings(identity,catalog),evidence



_HALLOWEEN_LABEL_SOURCE = garage_labels.source('corvette_halloween_label')
_HALLOWEEN_LABEL_TEMPLATE = garage_labels.picture('corvette_halloween_label')

def _halloween_complete_model_image_identity(frame, items, box, independent_class, catalog):
    """One full edition-label proof, retaining actual original OCR words."""
    if independent_class != 'A':
        return None, None
    names = sorted(_name_items(items, box), key=lambda word: (word['box'][1], word['box'][0]))
    if len(names) != 2 or not _trusted(names[0], .9) or not _trusted(names[1], .7):
        return None, None
    brand, model = names
    if _key(brand['text']) != 'chevroletcorvette':
        return None, None
    observed = _key(model['text'])
    if (len(observed) < 12 or sum(a != b for a,b in zip(observed[:5], 'grand')) > 1
            or not re.fullmatch(r'[A-Za-z0-9 ]+', str(model['text']))):
        return None, None
    source = _HALLOWEEN_LABEL_SOURCE
    rows = [row for row in catalog if row['id'] == source['source_model_id']
            and row['title'] == source['source_model_title'] and row.get('class') == 'A']
    if len(rows) != 1:
        return None, None
    target_key = _key(source['complete_model_label'])
    for row in catalog:
        for boundary in range(1, len(str(row['title']).split())):
            suffix = _key(' '.join(str(row['title']).split()[boundary:]))
            if suffix and (observed == suffix or suffix.startswith(observed)):
                if row['id'] != source['source_model_id'] or observed != target_key:
                    return None, None
    original = resolve_identity(' '.join(word['text'] for word in names), 'A', catalog)
    if original['status'] != 'unknown' or original['reasons'] != ['no_confident_catalog_match']:
        return None, None
    panel = _complete_name_pixels(frame, names, box, brand_min_confidence=.9, photo_corroboration=True)
    if not panel.get('name_panel_complete'):
        return None, None
    l,t,r,b = _field_roi(box,'name');template = _HALLOWEEN_LABEL_TEMPLATE;th,tw=template.shape[:2]
    region = frame[t:b,l:r]
    if region.shape[0]<th or region.shape[1]<tw:
        return None, None
    _,score,_,location=cv2.minMaxLoc(cv2.matchTemplate(region,template,cv2.TM_CCOEFF_NORMED))
    hx,hy=location;hit=[l+hx,t+hy,tw,th];current=region[hy:hy+th,hx:hx+tw]
    parts={key:float(cv2.matchTemplate(current[:,a:z],template[:,a:z],cv2.TM_CCOEFF_NORMED)[0,0])
           for key,(a,z) in source['parts'].items()}
    px,py,pw,ph=panel['panel'];mx,my,mw,mh=model['box'];ix,iy,ir,ib=source['ink_body']
    aligned=(px<=hit[0] and py<=hit[1] and hit[0]+tw<=px+pw and hit[1]+th<=py+ph
             and mx-2<=hit[0]+ix and hit[0]+ir<=mx+mw+2
             and my-2<=hit[1]+iy and hit[1]+ib<=my+mh+2)
    if score<.9 or not aligned or any(value<.9 for value in parts.values()):
        return None, None
    final=resolve_identity(str(brand['text'])+' '+source['complete_model_label'],'A',catalog)
    if final['status']!='unique' or final['candidate']['id']!=source['source_model_id']:
        return None, None
    basis='complete_Halloween_model_and_version_image_with_exact_brand_and_independent_a'
    confidence=min(float(brand['confidence']),float(model['confidence']),float(score),*parts.values())
    final=deepcopy(final);final.update(basis=basis,confidence=confidence);final['candidate'].update(basis=basis,confidence=confidence)
    return final,dict(complete=True,identity_gate='passed',method_version='05JM-complete-Halloween-model-version-v1',
        original_name_ocr=deepcopy(names),independent_class_value='A',name_panel_observation=panel,
        template_source=deepcopy(source),image_complete_model_label=dict(score=float(score),threshold=.9,parts=parts,
            part_threshold=.9,hit=hit,aligned=bool(aligned),full_version_required=True),identity_basis=basis,
        raw_model_text=str(model['text']),OCR_words_unchanged=True)


def _model_image_identity(frame, items, box, independent_class, catalog):
    identity,evidence=_saleen_model_image_identity(frame,items,box,independent_class,catalog)
    if identity is not None or evidence is not None:
        return identity,evidence
    identity,evidence=_r1_model_image_identity(frame,items,box,independent_class,catalog)
    if identity is not None or evidence is not None:
        return identity,evidence
    identity,evidence=_amg_model_image_identity(frame,items,box,independent_class,catalog)
    if identity is not None:
        return identity,evidence
    edition_identity,edition_evidence=_halloween_complete_model_image_identity(frame,items,box,independent_class,catalog)
    return (edition_identity,edition_evidence) if edition_identity is not None else (identity,evidence)


# Reviewed complete model-name image, reused from the existing navigation asset.
# Limited asset support is data provenance, not a raw OCR typo alias or a bank
# inferred from filenames. The full Performance label is part of the template.
_MODEL_NAME_SOURCE = garage_labels.source('ds_etense_label')
_MODEL_NAME_TEMPLATE = garage_labels.picture('ds_etense_label')



# New bounded AF8 support from an existing accepted frame; no OCR alias.
_ARASH_MODEL_NAME_SOURCE = garage_labels.source('arash_af8_label')
_ARASH_MODEL_NAME_TEMPLATE = garage_labels.picture('arash_af8_label')

def _model_name_image_identity(frame, names, box, catalog):
    """Cross-check a raw missing-class candidate against a reviewed full label.

    Panel geometry alone remains incomplete evidence. A bound, whole-label
    image and the independent C observation are required by the caller; the
    original raw string is resolved again, never replaced by a catalog title.
    """
    raw_name = ' '.join(str(word['text']) for word in names)
    original = resolve_identity(raw_name, None, catalog)
    model_source, model_template = _MODEL_NAME_SOURCE, _MODEL_NAME_TEMPLATE
    if original['candidates'] == [_ARASH_MODEL_NAME_SOURCE['source_model_id']]:
        model_source, model_template = _ARASH_MODEL_NAME_SOURCE, _ARASH_MODEL_NAME_TEMPLATE
    if (original['basis'] != 'fuzzy_full_name'
            or original['reasons'] != ['class_badge_unobserved']
            or original['candidates'] != [model_source['source_model_id']]):
        return None, None
    evidence = dict(identity_gate='unresolved', original_full_name_identity=original,
                    original_name_ocr=[dict(word) for word in names],
                    method_version=('05DR-arash-complete-model-name-cross-evidence-v1'
                        if model_source is _ARASH_MODEL_NAME_SOURCE
                        else '05DN-complete-model-name-cross-evidence-v1'),
                    template=dict(model_source))
    ordered = sorted(names, key=lambda word:(word['box'][1],word['box'][0]))
    if len(ordered) != 2 or not _trusted(ordered[0],.7) or not _trusted(ordered[1],.9):
        evidence['identity_gate']='two_trusted_name_fields_required';return None,evidence
    brand, model = ordered
    row = next((entry for entry in catalog if entry['id']==model_source['source_model_id']),None)
    if row is None or row['title'] != model_source['source_model_title']:
        evidence['identity_gate']='reviewed_template_catalog_binding_changed';return None,evidence
    prefix=_key(model_source['observed_brand_prefix'])
    brand_key=_key(str(brand['text']))
    if any(brand_key==_key(' '.join(str(entry['title']).split()[:boundary]))
           and brand_key!=prefix for entry in catalog
           for boundary in range(1,len(str(entry['title']).split()))):
        evidence['identity_gate']='observed_brand_conflicts_with_known_other_prefix';return None,evidence
    if (len(prefix)!=len(brand_key) or sum(a!=b for a,b in zip(prefix,brand_key))>2
            or SequenceMatcher(None,brand_key,prefix).ratio()<.6):
        evidence['identity_gate']='observed_brand_incompatible';return None,evidence
    model_key=_key(model_source['complete_model_label'])
    competing=set()
    shorter=set()
    for entry in catalog:
        if entry['id']==row['id']:continue
        words=str(entry['title']).split()
        for boundary in range(1,len(words)):
            suffix=_key(' '.join(words[boundary:]))
            if suffix and model_key.startswith(suffix) and suffix!=model_key:
                shorter.add(entry['id'])
            elif suffix and (suffix.startswith(model_key)
                    or SequenceMatcher(None,model_key,suffix).ratio()>=NAME_MIN_RATIO):
                competing.add(entry['id'])
    evidence.update(competing_model_ids=sorted(competing),shorter_model_ids=sorted(shorter),
                    model_conflict_scope='all_catalog_model_suffixes')
    if competing:
        evidence['identity_gate']='reviewed_full_model_has_near_or_extending_titles';return None,evidence
    panel=_complete_name_pixels(frame,ordered,box,brand_min_confidence=.7,photo_corroboration=True)
    evidence['name_panel_geometry']=panel
    if not panel.get('name_panel_complete'):
        evidence['identity_gate']='name_panel_geometry_not_complete';return None,evidence
    left,top,right,bottom=_field_roi(box,'name')
    template=model_template
    _,score,_,location=cv2.minMaxLoc(cv2.matchTemplate(frame[top:bottom,left:right],template,cv2.TM_CCOEFF_NORMED))
    th,tw=template.shape[:2]
    hit=[left+location[0],top+location[1],tw,th]
    px,py,pw,ph=panel['panel'];mx,my,mw,mh=model['box']
    aligned=(px<=hit[0] and py<=hit[1] and hit[0]+tw<=px+pw and hit[1]+th<=py+ph
             and abs(hit[0]-mx)<=2 and abs(hit[1]-my)<=2
             and hit[1]+th<=my+mh+2)
    evidence['complete_model_name_image']=dict(observed=bool(score>=.9 and aligned),
        score=float(score),threshold=.9,roi=[left,top,right,bottom],box=hit,
        whole_template_inside_panel_and_model_row_aligned=bool(aligned),
        source='pixel_complete_model_name',full_model_label=model_source['complete_model_label'],
        full_suffix_image_required=True)
    if score<.9 or not aligned:
        evidence['identity_gate']='complete_model_name_image_not_confirmed';return None,evidence
    final=resolve_identity(raw_name,'C',catalog)
    evidence['raw_name_with_independent_class_identity']=final
    if final['status']!='unique' or final['candidate']['id']!=row['id']:
        evidence['identity_gate']='raw_name_and_independent_class_not_unique';return None,evidence
    # The whole longer label, not the C badge, supplies evidence against a
    # shorter model. The original resolver and sibling rejection still apply.
    evidence.update(identity_gate='passed',shorter_models_excluded_by_complete_model_image=sorted(shorter),
                    independent_class_value='C',identity_basis='raw_name_with_complete_model_image_and_independent_c')
    final=dict(final)
    final['basis']=evidence['identity_basis']
    final['candidate']={**final['candidate'],'basis':final['basis']}
    return final,evidence


# 05EG: one independently reviewed complete model label; never an OCR alias.
_COUNTACH_MODEL_NAME_SOURCE = garage_labels.source('countach_25th_label')
_COUNTACH_MODEL_NAME_TEMPLATE = garage_labels.picture('countach_25th_label')


def _bound_complete_model_image_identity(frame, names, box, catalog, original, independent_class):
    """Observe a complete label image for one unresolved D model, keeping raw OCR."""
    source = _COUNTACH_MODEL_NAME_SOURCE
    if (original['status'] != 'unknown' or original['reasons'] != ['no_confident_catalog_match']
            or independent_class.get('value') != 'D'
            or independent_class.get('source') in (None, 'none')
            or independent_class.get('source_conflict')):
        return None, None
    ordered = sorted(names, key=lambda word: (word['box'][1], word['box'][0]))
    if len(ordered) != 2 or not all(_trusted(word, .7) for word in ordered):
        return None, None
    brand, model = ordered
    if _key(str(brand['text'])) != _key(source['observed_brand_prefix']):
        return None, None
    # A general leading-stem cue limits the image probe. The complete suffix
    # image, not this one-character OCR cue, supplies model identity.
    raw_stem = re.match(r'[A-Za-z]+', str(model['text']).strip())
    expected_stem = _key(source['complete_model_label'].split()[0])
    observed_stem = _key(raw_stem.group(0)) if raw_stem else ''
    if (len(observed_stem) != len(expected_stem)
            or sum(a != b for a, b in zip(observed_stem, expected_stem)) > 1):
        return None, None
    evidence = dict(method_version='05EG-complete-model-image-with-independent-d-v1',
                    identity_gate='unresolved', template=dict(source),
                    original_full_name_identity=deepcopy(original),
                    original_name_ocr=deepcopy(ordered),
                    independent_class_observation=deepcopy(independent_class),
                    weak_model_stem_cue=dict(observed=observed_stem, expected=expected_stem,
                        differences=sum(a != b for a, b in zip(observed_stem, expected_stem)),
                        identity_evidence=False))
    row = next((entry for entry in catalog if entry['id'] == source['source_model_id']), None)
    if row is None or row['title'] != source['source_model_title']:
        evidence['identity_gate'] = 'reviewed_template_catalog_binding_changed'
        return None, evidence
    observed_model = _key(str(model['text']))
    model_key = _key(source['complete_model_label'])
    conflicting, competing = set(), set()
    for entry in catalog:
        if entry['id'] == row['id']:
            continue
        words = str(entry['title']).split()
        for boundary in range(1, len(words)):
            suffix = _key(' '.join(words[boundary:]))
            if suffix and observed_model == suffix:
                conflicting.add(entry['id'])
            if suffix and (suffix.startswith(model_key)
                    or SequenceMatcher(None, model_key, suffix).ratio() >= NAME_MIN_RATIO):
                competing.add(entry['id'])
    evidence.update(conflicting_observed_model_ids=sorted(conflicting),
                    competing_complete_model_ids=sorted(competing))
    if conflicting or competing:
        evidence['identity_gate'] = 'observed_model_or_reviewed_label_conflicts'
        return None, evidence
    panel = _complete_name_pixels(frame, ordered, box, brand_min_confidence=.7,
                                  photo_corroboration=True)
    evidence['name_panel_geometry'] = panel
    if not panel.get('name_panel_complete'):
        evidence['identity_gate'] = 'name_panel_geometry_not_complete'
        return None, evidence
    left, top, right, bottom = _field_roi(box, 'name')
    template = _COUNTACH_MODEL_NAME_TEMPLATE
    th, tw = template.shape[:2]
    region = frame[top:bottom, left:right]
    if region.shape[0] < th or region.shape[1] < tw:
        evidence['identity_gate'] = 'model_name_roi_too_small'
        return None, evidence
    _, score, _, location = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    hit = [left + location[0], top + location[1], tw, th]
    px, py, pw, ph = panel['panel']
    mx, my, mw, mh = model['box']
    aligned = (px <= hit[0] and py <= hit[1] and hit[0] + tw <= px + pw
               and hit[1] + th <= py + ph and abs(hit[0] - mx) <= 2
               and abs(hit[1] - my) <= 2 and hit[1] + th <= my + mh + 2)
    evidence['image_model_observation'] = dict(observed=bool(score >= .9 and aligned),
        source='pixel_complete_model_name', score=float(score), threshold=.9,
        roi=[left, top, right, bottom], box=hit,
        whole_template_inside_panel_and_model_row_aligned=bool(aligned),
        full_model_label=source['complete_model_label'], full_suffix_image_required=True,
        template_sha256=source['template_sha256'])
    if score < .9 or not aligned:
        evidence['identity_gate'] = 'complete_model_name_image_not_confirmed'
        return None, evidence
    # Only independently observed brand + image label + current D are mapped.
    # The catalog title is never copied into the raw observed name fields.
    final = resolve_identity(str(brand['text']) + ' ' + source['complete_model_label'], 'D', catalog)
    evidence['image_label_with_brand_and_independent_class_identity'] = deepcopy(final)
    if final['status'] != 'unique' or final['candidate']['id'] != row['id']:
        evidence['identity_gate'] = 'independent_image_label_not_unique'
        return None, evidence
    final = deepcopy(final)
    final['basis'] = 'complete_model_image_with_exact_brand_and_independent_d'
    final['candidate']['basis'] = final['basis']
    evidence.update(identity_gate='passed', identity_basis=final['basis'],
                    adoption_receipt=dict(candidate_id=final['candidate']['id'],
                        basis=final['basis'], raw_model_text=str(model['text']),
                        observed_brand_text=str(brand['text']), independent_class='D',
                        image_model_label=source['complete_model_label'],
                        template_sha256=source['template_sha256'], hit_box=hit))
    return final, evidence


# 05IE: source-bound native full RTR label; never an OCR alias.
_RTR_MODEL_NAME_SOURCE = garage_labels.source('mustang_rtr_label')
_RTR_MODEL_NAME_TEMPLATE = garage_labels.picture('mustang_rtr_label')



# Same reviewed complete label in a separately passed saved-frame rendering.
_RTR_SAVED_RENDERING_SOURCE = garage_labels.source('mustang_rtr_saved_label')
_RTR_SAVED_RENDERING_TEMPLATE = garage_labels.picture('mustang_rtr_saved_label')

def _review_small_label(current, template, parts):
    """Compare a subpixel-rendered label at the original alignment, including every version token."""
    def scores(a, b):
        return {key: float(cv2.matchTemplate(a[:, start:end], b[:, start:end],
                                             cv2.TM_CCOEFF_NORMED)[0, 0])
                for key, (start, end) in {"whole": (0, None), **parts}.items()}

    def smooth(tile):
        return cv2.GaussianBlur(tile.astype(np.float32), (5, 5), 1.15, sigmaY=.5)

    raw = scores(current, template)
    filtered = scores(smooth(current), smooth(template))
    return {"raw": raw, "filtered": filtered, "passed": bool(parts)
            and min(raw.values()) >= .82 and min(filtered.values()) >= .90}


# Directional contrasts from the car body on the original 05IE reference.
# 1920x1080 -> 1280x720 INTER_AREA, card (440,441,399,199). This excludes
# the account, numbers, badge, label, blueprint overlay and card background.
_RTR_BODY_EDGES = bytes.fromhex(
    "f7065fc0e7f13c3fcf2f51e3fc3c7f93a7fe247700d00028fcc77fe3f0ff0127f006007270")


def _rtr_body_edges(frame, box):
    x, y, w, h = box
    if (not SPAN_FULL_MIN <= w <= SPAN_FULL_MAX or not 190 <= h <= 210
            or x < 0 or y < 0 or x+w > frame.shape[1] or y+h > frame.shape[0]):
        return None
    gray = cv2.cvtColor(frame[y+96:y+136, x+64:x+184], cv2.COLOR_BGR2GRAY)
    tile = cv2.resize(gray, (20, 8), interpolation=cv2.INTER_AREA)
    return np.packbits(np.concatenate(((tile[:, 1:] > tile[:, :-1]).ravel(),
                                       (tile[1:] > tile[:-1]).ravel()))).tobytes()


def _rtr_body_errors(frame, box):
    edges = _rtr_body_edges(frame, box)
    if edges:
        errors = sum((a ^ b).bit_count() for a, b in zip(edges, _RTR_BODY_EDGES, strict=True))
        if errors <= 14:  # 19*8 + 7*20 comparisons, at least 95% must agree.
            return errors


def _rtr_saved_version_review(frame, box, brand, model, grade, current, *, ink_template=None):
    """Check tiny captions against the entire registered label and an independent body view."""
    template = _RTR_SAVED_RENDERING_TEMPLATE if ink_template is None else ink_template
    source = _RTR_MODEL_NAME_SOURCE
    parts = {**source["version_parts"], "suffix": (source["suffix_start_x"], None)}
    observed = _key(model["text"])
    if (current.shape != template.shape or grade.get("value") != "B"
            or grade.get("source") != "ocr_badge" or grade.get("source_conflict")
            or not _trusted(grade, .9) or not _trusted(brand, .9) or _key(brand["text"]) != "ford"
            or not _trusted(model, .8) or "fd" in observed
            or not re.fullmatch(r"mustang[a-z]{3}spec[5s][1il][0oe]tha[a-z]n[a-z]?v", observed)
            or sum(a != b for a, b in zip(observed[7:10], "rtr")) > 1):
        return None
    errors = _rtr_body_errors(frame, box)
    if errors is None:
        return None
    original = _review_small_label(current, template, parts)
    detail = {}
    if ink_template is not None:
        # The moving magenta highlight tints the paper. In the blue channel
        # the paper stays bright. Equalize the entire row, never a single word.
        if min(original["raw"][k] for k in ("whole", "suffix")) < .82:
            return None
        detail["original_bgr"] = original
        blue = cv2.equalizeHist(current[:, :, 0])
        reference = cv2.equalizeHist(template[:, :, 0])
        original = _review_small_label(blue, reference, parts)
    if min(original["raw"].values()) < .82:
        return None
    # Registration is a single translation applied to the whole reference.
    # Individual version tokens cannot move or pass at different alignments.
    h, w = template.shape[:2]
    for dx in (0, -.25, .25):
        for dy in (0, -.25, .25):
            transform = np.float32([[1, 0, dx], [0, 1, dy]])
            aligned = cv2.warpAffine(template, transform,
                                     (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            check = _review_small_label(current, aligned, parts)
            if ink_template is not None:
                # Require every token on the unmodified colour pixels at
                # exactly the offset used for the independent ink test.
                if min(check["raw"].values()) < .82:
                    continue
                detail["registered_bgr"] = check
                aligned_blue = cv2.warpAffine(reference, transform, (w, h), flags=cv2.INTER_LINEAR,
                                              borderMode=cv2.BORDER_REPLICATE)
                check = _review_small_label(blue, aligned_blue, parts)
            if check["passed"]:
                return {"body_edge_errors": errors, "body_reference": _RTR_MODEL_NAME_SOURCE["source_png_sha256"],
                        "offset": [dx, dy], "original": original, "registered": check, **detail}
    return None


def _rtr_complete_model_image_identity(frame, names, box, catalog, original, independent_class, *,
                                       _saved_rendering=False, review_small_label=False, review_ink=False):
    """Local unresolved B RTR full-label proof; preserve all actual OCR words."""
    source = ({**_RTR_MODEL_NAME_SOURCE, **_RTR_SAVED_RENDERING_SOURCE}
              if _saved_rendering else _RTR_MODEL_NAME_SOURCE)
    if (original['status'] != 'unknown' or (original['reasons'] != ['no_confident_catalog_match']
            and not (review_small_label and original['reasons'] == ['no_readable_complete_name']))
            or independent_class.get('value') != 'B'
            or independent_class.get('source') in (None, 'none')
            or independent_class.get('source_conflict')):
        return None, None
    ordered = sorted(names, key=lambda word: (word['box'][1], word['box'][0]))
    if len(ordered) != 2 or not all(_trusted(word, .7) for word in ordered):
        return None, None
    brand, model = ordered
    if _key(str(brand['text'])) != _key(source['observed_brand_prefix']):
        return None, None
    # A short observed leading stem is only a probe cue, never a version label.
    observed = _key(str(model['text']))
    stem = _key(source['complete_model_label'].split()[0])
    if len(observed) <= len(stem) or sum(a != b for a, b in zip(observed[:len(stem)], stem)) > 1:
        return None, None
    row = next((entry for entry in catalog if entry['id'] == source['source_model_id']), None)
    if row is None or row.get('class') != 'B' or _key(row['title']) != _key(source['source_model_title']):
        return None, None
    model_key = _key(source['complete_model_label'])
    conflicting, competing = set(), set()
    for entry in catalog:
        if entry['id'] == row['id']:
            continue
        parts = str(entry['title']).split()
        for boundary in range(1, len(parts)):
            suffix = _key(' '.join(parts[boundary:]))
            if suffix and observed == suffix:
                conflicting.add(entry['id'])
            if suffix and (suffix.startswith(model_key)
                           or SequenceMatcher(None, model_key, suffix).ratio() >= NAME_MIN_RATIO):
                competing.add(entry['id'])
    evidence = dict(method_version='05IE-complete-RTR-model-and-version-image-v1',
                    template_source=deepcopy(source), original_name_ocr=deepcopy(ordered),
                    independent_class_observation=deepcopy(independent_class),
                    conflicting_observed_model_ids=sorted(conflicting),
                    competing_complete_model_ids=sorted(competing), identity_gate='unresolved')
    if conflicting or competing:
        evidence['identity_gate'] = 'observed_model_or_reviewed_label_conflicts'
        return None, evidence
    panel = _complete_name_pixels(frame, ordered, box, brand_min_confidence=.7,
                                  photo_corroboration=True, allow_model_terminal_period=True)
    evidence['name_panel_geometry'] = panel
    if not panel.get('name_panel_complete'):
        evidence['identity_gate'] = 'name_panel_geometry_not_complete'
        return None, evidence
    left, top, right, bottom = _field_roi(box, 'name')
    template = _RTR_SAVED_RENDERING_TEMPLATE if _saved_rendering else _RTR_MODEL_NAME_TEMPLATE
    th, tw = template.shape[:2]
    region = frame[top:bottom, left:right]
    if region.shape[0] < th or region.shape[1] < tw:
        return None, evidence
    _, score, _, location = cv2.minMaxLoc(cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED))
    hx, hy = location
    hit = [left+hx, top+hy, tw, th]
    px, py, pw, ph = panel['panel']
    mx, my, mw, mh = model['box']
    aligned = (px <= hit[0] and py <= hit[1] and hit[0]+tw <= px+pw
               and hit[1]+th <= py+ph and abs(hit[0]-mx) <= 2
               and abs(hit[1]-my) <= 2 and hit[1]+th <= my+mh+2)
    suffix_x = source['suffix_start_x']
    current = region[hy:hy+th, hx:hx+tw]
    suffix_score = float(cv2.matchTemplate(current[:,suffix_x:], template[:,suffix_x:],
                                          cv2.TM_CCOEFF_NORMED)[0,0])
    version_parts = {label: float(cv2.matchTemplate(current[:,start:end], template[:,start:end],
                                                     cv2.TM_CCOEFF_NORMED)[0,0])
                     for label, (start, end) in source['version_parts'].items()}
    observed_image = bool(score >= .9 and suffix_score >= .9 and aligned
                          and all(value >= .9 for value in version_parts.values()))
    evidence['image_model_observation'] = dict(observed=observed_image,
        source='pixel_complete_model_name_and_version_suffix', score=float(score), threshold=.9,
        suffix_score=suffix_score, suffix_threshold=.9, version_parts=version_parts,
        version_part_threshold=.9, box=hit,
        roi=[left,top,right,bottom], whole_template_inside_panel_and_model_row_aligned=bool(aligned),
        full_model_label=source['complete_model_label'], full_suffix_image_required=True,
        template_sha256=source['template_sha256'])
    if review_ink:
        # Only the extra saved-image OCR pass can use ink registration.
        # Never let it fall through to the less specific whole-label path.
        review = (_rtr_saved_version_review(frame, box, brand, model, independent_class, current,
                                            ink_template=template)
                  if aligned and review_small_label else None)
        if not review:
            evidence["identity_gate"] = "registered_ink_and_version_not_confirmed"
            return None, evidence
        evidence["registered_ink_and_body_review"] = review
        observed_image = True
    if (not observed_image and _saved_rendering and review_small_label and aligned
            and observed.startswith('mustang') and 'spec5' in observed and '1oth' in observed.replace('0', 'o')
            and not observed.endswith('fd')):
        review = _review_small_label(current, template, {**source['version_parts'], 'suffix': (suffix_x, None)})
        evidence['independent_model_row_review'] = review
        observed_image = review['passed']
    if not observed_image and _saved_rendering and review_small_label and aligned:
        review = _rtr_saved_version_review(frame, box, brand, model, independent_class, current)
        if review:
            evidence["registered_version_and_body_review"] = review
            observed_image = True
    if not observed_image:
        evidence['identity_gate'] = 'complete_model_or_version_image_not_confirmed'
        if not _saved_rendering:
            alternate, detail = _rtr_complete_model_image_identity(
                frame, names, box, catalog, original, independent_class, _saved_rendering=True,
                review_small_label=review_small_label)
            if alternate is not None:
                detail['original_reviewed_template_attempt'] = evidence
                return alternate, detail
            evidence['saved_rendering_attempt'] = detail
        return None, evidence
    final = resolve_identity(str(brand['text'])+' '+source['complete_model_label'], 'B', catalog)
    if final['status'] != 'unique' or final['candidate']['id'] != row['id']:
        return None, evidence
    final = deepcopy(final)
    final['basis'] = 'complete_RTR_model_and_version_image_with_exact_brand_and_independent_b'
    final['candidate']['basis'] = final['basis']
    evidence.update(identity_gate='passed', identity_basis=final['basis'], complete=True,
                    adoption_receipt=dict(candidate_id=row['id'], raw_model_text=str(model['text']),
                        observed_brand_text=str(brand['text']), independent_class='B',
                        image_model_label=source['complete_model_label'], template_sha256=source['template_sha256']))
    return final, evidence



# Complete model images from passed old consumers; labels only, never owned/job evidence.
_WHOLE_LABELS = garage_labels.whole_labels()

def _remaining_complete_label_image_identity(frame, names, box, catalog, grade, *, review_small_label=False):
    """Reuse complete model-image evidence; raw OCR is only an unchanged cue."""
    ordered=sorted(names,key=lambda w:(w['box'][1],w['box'][0]))
    if grade.get('source') in (None,'none') or grade.get('source_conflict'):
        return None,None
    for cfg in _WHOLE_LABELS:
        if grade.get('value')!=cfg['grade'] or len(ordered)!=cfg['name_rows']:
            continue
        brand,models=ordered[0],ordered[1:]
        if not all(_trusted(w,.7)for w in ordered):
            continue
        prefix=_key(cfg['brand']);raw_brand=_key(brand['text'])
        if (len(raw_brand)!=len(prefix)
                or sum(a!=b for a,b in zip(raw_brand,prefix))>cfg['brand_slips']
                or not _trusted(brand,cfg['brand_confidence'])):
            continue
        if any(raw_brand==_key(' '.join(str(v['title']).split()[:n])) and raw_brand!=prefix
               for v in catalog for n in range(1,len(str(v['title']).split()))):
            continue
        cue=_key(models[-1]['text'])
        stem=cfg['cue']
        if len(cue)<=len(stem) or sum(a!=b for a,b in zip(cue[:len(stem)],stem))>cfg['cue_slips']:
            continue
        rows=[v for v in catalog if v['id']==cfg['id'] and v['title']==cfg['title'] and v.get('class')==cfg['grade']]
        if len(rows)!=1:
            continue
        raw_model=_key(' '.join(str(w['text'])for w in models));canonical=_key(cfg['model'])
        conflicts=set()
        for v in catalog:
            if v['id']==cfg['id']:
                continue
            tokens=str(v['title']).split()
            for n in range(1,len(tokens)):
                suffix=_key(' '.join(tokens[n:]))
                if suffix and (raw_model==suffix or suffix.startswith(canonical)
                               or SequenceMatcher(None,canonical,suffix).ratio()>=NAME_MIN_RATIO):
                    conflicts.add(v['id'])
        evidence=dict(method_version='05KQ-complete-bound-model-image-v1',identity_gate='unresolved',
            target_id=cfg['id'],original_name_ocr=deepcopy(ordered),
            independent_class_observation=deepcopy(grade),conflicting_model_ids=sorted(conflicts),attempts=[])
        if conflicts:
            return None,evidence
        # This call measures the shared paper only. Full model identity below
        # must cover BOTH Charger rows, not just the last row used for geometry.
        panel=_complete_name_pixels(frame,[brand,models[-1]],box,brand_min_confidence=.7,
                                    photo_corroboration=True)
        evidence['name_panel_geometry']=panel
        evidence['geometry_only_words']=[deepcopy(brand),deepcopy(models[-1])]
        if not panel.get('name_panel_complete'):
            return None,evidence
        px,py,pw,ph=panel['panel'];left,top,right,bottom=_field_roi(box,'name')
        region=frame[top:bottom,left:right]
        for reference in cfg['views']:
            template=reference['core_pixels'];th,tw=template.shape[:2]
            if region.shape[0]<th or region.shape[1]<tw:
                continue
            _,score,_,(hx,hy)=cv2.minMaxLoc(cv2.matchTemplate(region,template,cv2.TM_CCOEFF_NORMED))
            x,y=left+hx,top+hy
            outer_bound=(left<=x-2 and top<=y-2 and x+tw+2<=right and y+th+2<=bottom)
            if not outer_bound:
                continue
            current=region[hy:hy+th,hx:hx+tw]
            outer=frame[y-2:y+th+2,x-2:x+tw+2]
            outer_score=float(cv2.matchTemplate(outer,reference['outer_pixels'],cv2.TM_CCOEFF_NORMED)[0,0])
            parts={k:float(cv2.matchTemplate(current[:,a:b],template[:,a:b],cv2.TM_CCOEFF_NORMED)[0,0])
                   for k,(a,b)in reference['parts'].items()}
            aligned=(px<=x and py<=y and x+tw<=px+pw and y+th<=py+ph
                and all(abs(x+offset[0]-word['box'][0])<=2 and abs(y+offset[1]-word['box'][1])<=2
                        and x-2<=word['box'][0] and word['box'][0]+word['box'][2]<=x+tw+2
                        and y-2<=word['box'][1] and word['box'][1]+word['box'][3]<=y+th+2
                        for offset,word in zip(reference['row_offsets'],models)))
            brand_score=None;brand_hit=None
            if 'brand_pixels' in reference:
                bt=reference['brand_pixels'];bh,bw=bt.shape[:2]
                _,brand_score,_,bl=cv2.minMaxLoc(cv2.matchTemplate(region,bt,cv2.TM_CCOEFF_NORMED))
                brand_hit=[left+bl[0],top+bl[1],bw,bh]
                aligned=(aligned and abs(brand_hit[0]-brand['box'][0])<=2
                         and abs(brand_hit[1]-brand['box'][1])<=2
                         and px<=brand_hit[0] and py<=brand_hit[1]
                         and brand_hit[0]+bw<=px+pw and brand_hit[1]+bh<=py+ph)
            attempt=dict(source=reference['source'],reference_roi=reference['reference_roi'],
                core_sha256=reference['core_sha256'],outer_sha256=reference['outer_sha256'],
                score=float(score),outer_score=outer_score,parts=parts,threshold=.9,
                brand_score=None if brand_score is None else float(brand_score),brand_hit=brand_hit,
                hit=[x,y,tw,th],aligned=bool(aligned),full_model_label=cfg['model'])
            evidence['attempts'].append(attempt)
            if not (aligned and outer_score >= .9 and (brand_score is None or brand_score >= .9)):
                continue
            # The complete label, and each version region the row lists, must agree.
            if not (score >= .9 and all(value >= .9 for value in parts.values())):
                if not review_small_label or not garage_labels.allows_small_text(cfg, raw_model):
                    continue
                attempt['independent_model_row_review'] = _review_small_label(current, template, reference['parts'])
                if not attempt['independent_model_row_review']['passed']:
                    continue
            final=resolve_identity(cfg['brand']+' '+cfg['model'],cfg['grade'],catalog)
            if final['status']!='unique' or final['candidate']['id']!=cfg['id']:
                continue
            basis='complete_bound_model_image_with_independent_'+cfg['grade'].lower()
            confidence=min(*(float(w['confidence'])for w in ordered),float(score),outer_score,
                           *parts.values(),*([float(brand_score)]if brand_score is not None else []))
            result={**deepcopy(final),'basis':basis,'confidence':confidence}
            result['candidate'].update(basis=basis,confidence=confidence)
            evidence.update(complete=True,identity_gate='passed',identity_basis=basis,
                            model_image_value=cfg['model'],raw_words_unchanged=True)
            return result,evidence
        return None,evidence
    return None,None


def _low_brand_identity(frame: np.ndarray, names: Sequence[dict[str, Any]],
                        box: Sequence[int], class_value: str | None,
                        catalog: Sequence[dict[str, Any]], *,
                        allow_model_two_lines: bool = False,
                        allow_short_model: bool = False,
                        allow_image_brand: bool = False,
                        allow_exact_model_grade: bool = False) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """A weak first line can only corroborate a complete, unique model suffix.

    The catalog has no brand field. Enumerate every title word boundary rather
    than asserting that its first word is a brand. The unmatched title prefix
    is only a compatibility check; it never replaces the observed first line.
    Colliding, near or extending model suffixes are rejected across all classes.
    """
    three_line = bool(allow_model_two_lines and len(names) == 3)
    if len(names) != 2 and not three_line:
        return None, None
    ordered = sorted(names, key=lambda item: item['box'][1])
    brand, models = ordered[0], ordered[1:]
    model = models[0] if not three_line else dict(text=' '.join(str(item['text']) for item in models),
        confidence=min(float(item['confidence']) for item in models))
    short_model = bool(allow_short_model and not three_line
                       and re.fullmatch(r"[A-Za-z0-9]{2}",str(model['text'])))
    exact_field = bool(allow_exact_model_grade and not three_line and not short_model
                       and len(_key(str(model['text']))) >= 3)
    if allow_exact_model_grade and not exact_field:
        return None,None
    brand_key = _key(str(brand['text']))
    def compatible_short_brand(prefix):
        return (len(prefix)>=5 and len(prefix)==len(brand_key)
                and sum(a!=b for a,b in zip(prefix,brand_key))<=1)
    if exact_field:
        trusted = _trusted(brand,.7) and _trusted(model,.9)
    elif short_model:
        trusted = _trusted(brand,.7) and _trusted(model,.9)
    else:
        trusted = (_trusted(brand,.6) and not _trusted(brand,.8 if three_line else .7)
                   and all(_trusted(item,.9) for item in models))
    if not trusted:
        return None, None
    evidence = _complete_name_pixels(frame, names, box, brand_min_confidence=.7 if (short_model or exact_field) else .6,
                                     allow_model_two_lines=three_line, allow_short_model=short_model,
                                     allow_exact_model_panel=exact_field)
    if not evidence["complete"]:
        return None, evidence
    model_key = _key(str(model["text"]))
    matches = []
    nearby = set()
    for row in catalog:
        words = str(row.get("title", "")).split()
        for boundary in range(1, len(words)):
            suffix = _key(" ".join(words[boundary:]))
            if not suffix:
                continue
            if suffix == model_key:
                matches.append((row, _key(" ".join(words[:boundary]))))
            elif ((suffix.startswith(model_key) or model_key.startswith(suffix)
                   or SequenceMatcher(None, model_key, suffix).ratio() >= NAME_MIN_RATIO)
                  and (not short_model or compatible_short_brand(_key(" ".join(words[:boundary]))))):
                nearby.add(row["id"])
    if exact_field and len(matches) == 1:
        # A later word boundary of the exact row is not a competing vehicle.
        # Other IDs still block exact-field confirmation across every class.
        nearby.discard(matches[0][0]['id'])
    if len(matches) != 1 or nearby:
        evidence["identity_gate"] = "model_suffix_not_unique_or_has_nearby_titles"
        return None, evidence
    row, prefix = matches[0]
    brand_key = _key(str(brand["text"]))
    if (three_line or short_model or exact_field) and any(brand_key == _key(' '.join(str(item.get('title','')).split()[:boundary]))
                         and brand_key != prefix for item in catalog
                         for boundary in range(1,len(str(item.get('title','')).split()))):
        evidence['identity_gate'] = 'observed_brand_conflicts_with_known_other_prefix'
        return None, evidence
    image_brand = None
    if (len(prefix) < 5 or len(prefix) != len(brand_key)
            or sum(a != b for a, b in zip(prefix, brand_key)) > (1 if short_model else 2)
            or SequenceMatcher(None, brand_key, prefix).ratio() < .6):
        evidence["identity_gate"] = "low_confidence_brand_incompatible"
        if not (allow_image_brand and three_line):
            return None, evidence
        image_brand = _observe_logo(frame, box, 'DODGE')
        evidence['image_brand_observation'] = image_brand
        if not image_brand['observed'] or prefix != _key(image_brand['value']):
            return None, evidence
        if class_value is None or class_value != row.get('class'):
            evidence['identity_gate'] = 'independent_class_not_confirmed'
            return None, evidence
        identity = dict(status='unique',candidates=[row['id']],reasons=[],
                        confidence=min(float(model['confidence']), image_brand['score']),
                        candidate=dict(id=row['id'],title=row['title'],**{'class':row['class']}))
        basis = 'exact_model_two_lines_with_image_brand'
        identity.update(basis=basis)
        identity['candidate'].update(basis=basis,confidence=identity['confidence'])
        evidence.update(identity_gate='passed',observed_brand=str(brand['text']),
                        brand_confidence=float(brand['confidence']),observed_model=str(model['text']),
                        model_confidence=float(model['confidence']),
                        original_name_ocr=[dict(item) for item in ordered],
                        independent_class_value=class_value,exact_suffix_scope='all_catalog',
                        identity_basis=basis)
        return _guard_similar_siblings(identity, catalog), evidence
    original_identity = resolve_identity(f"{brand['text']} {model['text']}", class_value, catalog)
    if short_model or exact_field:
        evidence.update(original_full_name_identity=original_identity,
                        near_scope=('all_catalog_model_suffixes' if exact_field else
                                    'observed_brand_compatible_model_suffixes'), exact_suffix_scope='all_catalog')
        if class_value is None or class_value != row.get('class'):
            evidence['identity_gate']='independent_class_not_confirmed'
            return None,evidence
        # Independent field evidence above selects this row, not candidate_ids
        # or a catalog-corrected raw string passed back through fuzzy matching.
        identity = dict(status='unique',candidates=[row['id']],reasons=[],
                        confidence=min(float(brand['confidence']),float(model['confidence'])),
                        candidate=dict(id=row['id'],title=row['title'],**{'class':row['class']}))
    else:
        identity = original_identity
        if identity["status"] != "unique" or identity["candidate"]["id"] != row["id"]:
            evidence["identity_gate"] = "full_title_or_class_not_confirmed"
            return None, evidence
    confidence = min(float(brand["confidence"]), float(model["confidence"]), identity["confidence"])
    basis = ('exact_model_with_brand_pixels_and_independent_c' if exact_field else
             'exact_short_model_with_brand_corroboration' if short_model else
             'exact_model_two_lines_with_brand_corroboration' if three_line else 'exact_model_with_brand_corroboration')
    identity.update(basis=basis, confidence=confidence)
    identity["candidate"].update(basis=basis, confidence=confidence)
    evidence.update(identity_gate="passed", observed_brand=str(brand["text"]),
                    brand_confidence=float(brand["confidence"]),
                    observed_model=str(model["text"]), model_confidence=float(model["confidence"]))
    if exact_field:
        evidence.update(method_version='05DG-exact-model-pixel-c-v1',
                        independent_class_value=class_value, identity_basis=basis)
    return _guard_similar_siblings(identity,catalog) if (short_model or exact_field) else identity, evidence


def _read_stars(frame: np.ndarray, box: Sequence[int]) -> tuple[tuple[int, int] | None, str | None]:
    """Diagnose the star region without inventing a total-slot count.

    Gold components establish neither complete star shapes nor gray/empty
    slots. Numeric output stays unknown; region diagnostics are retained for
    a separate validated reader, including on gold card backgrounds.
    """
    x, y, _width, _height = box
    top, bottom = STAR_BAND
    left = max(0, x)
    right = min(SUPPORTED_SIZE[0], x + int(STAR_FIRST_CENTER + STAR_PITCH * STAR_SLOTS) + 10)
    if right - left < 20 or y + bottom > SUPPORTED_SIZE[1] or y + top < 0:
        return None, "star_row_outside_the_frame"
    band = frame[y + top:y + bottom, left:right]
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    gold = ((hsv[:, :, 0] >= 15) & (hsv[:, :, 0] <= 40)
            & (hsv[:, :, 1] >= 130) & (hsv[:, :, 2] >= 175)).astype(np.uint8)
    count, _labels, stats, centroids = cv2.connectedComponentsWithStats(gold, 8)
    glyphs, slots = [], set()
    for index in range(1, count):
        _cx, _cy, width, _height2, area = stats[index]
        if area < STAR_MIN_AREA:
            continue
        if width >= STAR_BACKGROUND_WIDTH:
            # A gold field or a solid banner merges into one wide blob.
            return None, "star_row_background_not_separable"
        if width > STAR_MAX_WIDTH:
            return None, "star_row_glyph_too_wide_for_a_star"
        centre = float(centroids[index][0])
        position = round((centre - STAR_FIRST_CENTER) / STAR_PITCH)
        if (not 0 <= position < STAR_SLOTS
                or abs(centre - (STAR_FIRST_CENTER + STAR_PITCH * position)) > 6):
            return None, "star_row_glyphs_not_aligned_to_slots"
        glyphs.append(centre)
        slots.add(position)
    if not glyphs:
        return None, "star_row_no_lit_glyph"
    # Gold components alone establish neither star shapes nor the number of
    # gray/empty slots. Do not turn a partial row into a fabricated N/6.
    # Numeric star output is deferred until total-slot evidence is implemented.
    return None, "star_total_slots_unverified"


def _parse_fields(items: Sequence[dict[str, Any]], box: Sequence[int]) -> dict[str, Any]:
    """Read performance, blueprints and fuel from three disjoint regions.

    The regions never overlap, so a blueprint or fuel reading can never be
    presented as the performance score.
    """
    fields: dict[str, Any] = {"performance": None, "blueprints": None, "fuel": None,
                              "blueprint_maxed": False}
    for name in ("performance", "blueprints", "fuel"):
        roi = _field_roi(box, name)
        found = None
        for item in items:
            if not _trusted(item, .7) or not _inside(item, roi):
                continue
            pair = _fraction(str(item.get("text", "")), allow_exceed=(name == "blueprints"))
            if pair is None and name == "performance":
                current = _number(str(item.get("text", "")))
                if current is not None and current >= 100:
                    pair = (current, None)
            if pair is None:
                continue
            if found is not None and tuple(found) != tuple(pair):
                found = None
                break
            found = list(pair)
        if name == "fuel" and found is not None:
            found = found[0]
        fields[name] = found
    blueprint_roi = _field_roi(box, "blueprints")
    fields["blueprint_maxed"] = any(
        any(token in str(item.get("text", "")) for token in BLUEPRINT_MAX_TEXTS)
        and _trusted(item, .85) and _inside(item, blueprint_roi) for item in items)
    return fields


def _ownership(state: str, declared: dict[str, Any] | None) -> tuple[str, list[str]]:
    """Three-state ownership; never ``owned`` without explicit evidence."""
    if state in ("key_required", "unlockable", "placeholder"):
        return "not_owned", [f"explicit_{state}"]
    if state == "conflict":
        return OWNED_UNKNOWN, ["conflicting_explicit_states"]
    if state == "upgrade_ready":
        return "owned", ["explicit_upgrade_ready_banner"]
    if declared is not None and declared.get("state") == OWNED_ON:
        return "owned", [f"caller_assumed_owned_filter:{declared.get('source')}"]
    return OWNED_UNKNOWN, ["no_ownership_evidence"]


def _observed_name_fields(names):
    """Adopt only observed text and boxes, preserving the existing sort order."""
    ordered = sorted(names, key=lambda item: (item["box"][1], item["box"][0]))
    return ordered, [str(item["text"]) for item in ordered], [list(item["box"]) for item in ordered]


def _pixel_c_consumption(class_value, pixel_c, original_class, original_ocr, source_conflict=False):
    """Attach the independent measurement and original source without deciding identity."""
    return {**class_value, "pixel_c_observation": pixel_c,
            "original_class_observation": original_class,
            "original_badge_ocr": original_ocr, "source_conflict": source_conflict}


def read_card(image: np.ndarray, ocr: Sequence[dict[str, Any]],
              catalog: Sequence[dict[str, Any]], box: Sequence[int],
              *, row: int | None = None, clipped_left: bool = False,
              clipped_right: bool = False,
              geometry_uncertain: bool = False,
              declared_owned_filter: dict[str, Any] | None = None,
              enable_pixel_badge_c: bool = False,
              enable_pixel_badge_bas: bool = False,
              enable_badge_r_refutation: bool = False,
              enable_short_model_identity: bool = False,
              enable_image_brand_identity: bool = False,
              enable_model_image_identity: bool = False,
              enable_single_model_n: bool = False) -> dict[str, Any]:
    """Parse one card slot into observations; ``executable`` is always false.

    A clipped or out-of-bounds card can never carry a confirmed identity: its
    name block may be truncated, so the reading is downgraded to ``ambiguous``.
    """
    frame = normalize(image)
    x, y, width, height = (int(v) for v in box)
    items = [item for item in ocr if _inside(item, (x, y, x + width, y + height))]

    names = _name_items(items, box, allow_single_model_n=enable_single_model_n)
    order, name_text, name_boxes = _observed_name_fields(names)
    identity_probe_observations = []

    def record_probe(branch, result, evidence, *, identity_adopted=False,
                     class_adopted=False, evidence_adopted=False, name_fields_adopted=False):
        # Diagnostics describe this call/consumption only, not final confirmation.
        identity_probe_observations.append({
            "branch": branch, "identity_status": result.get("status") if result is not None else None,
            "identity_basis": result.get("basis") if result is not None else None,
            "identity_reasons": list(result.get("reasons", [])) if result is not None else None,
            "evidence": deepcopy(evidence),
            "detail": "helper_returned" if result is not None or evidence is not None else "no_identity_or_evidence_returned",
            "identity_adopted": identity_adopted, "class_adopted": class_adopted,
            "evidence_adopted": evidence_adopted, "name_fields_adopted": name_fields_adopted,
        })
    class_observation = _class_observation(items, box)
    if class_observation["source"] == "none":
        pixel_badge = _pixel_d_badge(frame, box)
        if pixel_badge["value"] is not None:
            class_observation = pixel_badge
    if (enable_pixel_badge_bas and class_observation["source"] == "none"
            and not (clipped_left or clipped_right or geometry_uncertain)
            and x >= 0 and y >= 0
            and x + width <= SUPPORTED_SIZE[0] and y + height <= SUPPORTED_SIZE[1]):
        pixel_bas = _pixel_bas_badge(frame, box)
        if pixel_bas["value"] is not None:
            class_observation = pixel_bas
    identity = resolve_identity(" ".join(name_text), class_observation["value"], catalog)
    out_of_bounds = x < 0 or y < 0 or x + width > SUPPORTED_SIZE[0] or y + height > SUPPORTED_SIZE[1]
    if (enable_badge_r_refutation and identity["status"] != "unique"
            and class_observation["source"] == "ocr_badge" and class_observation["value"] == "R"
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)):
        raw_badge_ocr = [dict(item) for item in items
                         if _inside(item, _field_roi(box, "badge"))
                         and str(item.get("text", "")).strip().upper() in CLASS_LABELS]
        revalidated = _refute_r_with_current_b(
            _pixel_bas_badge(frame, box), class_observation, raw_badge_ocr)
        if revalidated is not None:
            class_observation = revalidated
            identity = resolve_identity(" ".join(name_text), class_observation["value"], catalog)
    class_source_conflict = False
    pixel_c = None
    if enable_pixel_badge_c and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain):
        # Measurement is independent of name/source. Only consuming a missing
        # class is exact-only; otherwise a trusted cross-source clash must reach
        # the refusal below, even with unreadable names.
        pixel_c = _pixel_c_badge(frame, box)
        original_class = deepcopy(class_observation.get("original_class_observation", class_observation))
        original_ocr = [dict(item) for item in items
                        if _inside(item, _field_roi(box, "badge"))
                        and str(item.get("text", "")).strip().upper() in CLASS_LABELS]
        class_source_conflict = (pixel_c["value"] == "C" and
            (class_observation["value"] not in (None, "C")
             or class_observation.get("reason") == "conflicting_badge_letters"))
        if (pixel_c["value"] == "C" and class_observation["source"] == "none"
                and identity["basis"] == "exact_full_name"
                and identity["reasons"] == ["class_badge_unobserved"]):
            class_observation = pixel_c.copy()
            identity = resolve_identity(" ".join(name_text), "C", catalog)
            record_probe("exact_full_name_pixel_c", identity, pixel_c,
                         identity_adopted=True, class_adopted=True)
        class_observation = _pixel_c_consumption(
            class_observation, pixel_c, original_class, original_ocr, class_source_conflict)
    name_evidence = None
    if identity["status"] != "unique" and not clipped_left and not clipped_right and not geometry_uncertain:
        raw_names = [item for item in items if _trusted(item, .6)
                     and re.search(r"[A-Za-z0-9]{2}", str(item.get("text", "")))
                     and _inside(item, _field_roi(box, "name"))]
        low_identity, name_evidence = _low_brand_identity(
            frame, raw_names, box, class_observation["value"], catalog,
            allow_short_model=enable_short_model_identity)
        record_probe("low_brand", low_identity, name_evidence,
                     identity_adopted=low_identity is not None,
                     evidence_adopted=True, name_fields_adopted=low_identity is not None)
        if (low_identity is None and enable_pixel_badge_c and len(raw_names) == 3
                and pixel_c is not None and pixel_c['value'] == 'C'
                and not class_source_conflict and original_class['source'] == 'none'):
            low_identity, name_evidence = _low_brand_identity(frame, raw_names, box, 'C', catalog,
                                                             allow_model_two_lines=True)
            record_probe("model_two_lines_pixel_c", low_identity, name_evidence,
                         identity_adopted=low_identity is not None, evidence_adopted=True,
                         name_fields_adopted=low_identity is not None,
                         class_adopted=low_identity is not None and low_identity['basis'] == 'exact_model_two_lines_with_brand_corroboration')
            if low_identity is not None and low_identity['basis'] == 'exact_model_two_lines_with_brand_corroboration':
                class_observation = _pixel_c_consumption(pixel_c, pixel_c, original_class, original_ocr)
        if low_identity is not None:
            identity = low_identity
            order, name_text, name_boxes = _observed_name_fields(raw_names)
        if (identity['status'] != 'unique' and enable_image_brand_identity and len(raw_names) == 3
                and not out_of_bounds and not class_source_conflict):
            image_class = class_observation['value']
            use_pixel_c = (image_class is None and pixel_c is not None and pixel_c['value'] == 'C'
                           and original_class['source'] == 'none')
            image_identity, image_evidence = _low_brand_identity(frame, raw_names, box,
                'C' if use_pixel_c else image_class, catalog, allow_model_two_lines=True, allow_image_brand=True)
            image_adopted = image_identity is not None and image_identity['basis'] == 'exact_model_two_lines_with_image_brand'
            record_probe("image_brand", image_identity, image_evidence,
                         identity_adopted=image_adopted, name_fields_adopted=image_adopted,
                         class_adopted=image_adopted and use_pixel_c,
                         evidence_adopted=image_evidence is not None and 'image_brand_observation' in image_evidence)
            if image_evidence is not None and 'image_brand_observation' in image_evidence:
                name_evidence = image_evidence
            if image_identity is not None and image_identity['basis'] == 'exact_model_two_lines_with_image_brand':
                identity = image_identity
                # Original OCR text/boxes remain observations; no corrected title
                # is submitted to resolve_identity or returned as OCR text.
                order, name_text, name_boxes = _observed_name_fields(raw_names)
                if use_pixel_c:
                    class_observation = _pixel_c_consumption(pixel_c, pixel_c, original_class, original_ocr)
    if ("name_is_prefix_of_longer_title" in identity["reasons"]
            and not clipped_left and not clipped_right and not geometry_uncertain):
        name_evidence = _complete_name_pixels(frame, order, box, allow_short_model=enable_short_model_identity)
        if (enable_model_image_identity and not name_evidence["complete"]
                and name_evidence["reason"] == "model_glyph_count_and_coverage"):
            # Preserve successful component counts; reuse the existing seed
            # projection only when touching glyphs defeated this exact prefix.
            component_evidence = name_evidence
            name_evidence = _complete_name_pixels(
                frame, order, box, allow_short_model=enable_short_model_identity,
                allow_single_line_projection=True)
            name_evidence["original_component_evidence"] = component_evidence
        if (enable_model_image_identity and not name_evidence['complete']
                and name_evidence['reason'] == 'model_projection_count_and_coverage'
                and ((set(identity['candidates']) == {'car_ad3713da36d5a513', 'car_3a01ec165d1b76ca'}
                      and len(order)==2 and _key(order[1]['text'])=='lykanhypersport')
                     or (set(identity['candidates']) == {'car_baf60c33b3c3e4cc', 'car_5fcceffe4d877af4'}
                         and len(order)==2 and _key(order[1]['text'])=='fenyrsupersport'))
                and class_observation.get('value') == 'S'
                and class_observation.get('source') not in (None, 'none')
                and not class_source_conflict
                and len(order) == 2 and all(_trusted(word, .9) for word in order)
                and _key(order[0]['text']) == 'wmotors'):
            original_projection = name_evidence
            name_evidence = _complete_name_pixels(frame, order, box,
                allow_short_model=enable_short_model_identity, allow_single_line_projection=True,
                allow_chromatic_boundary_exclusion=True)
            name_evidence['original_projection_evidence'] = original_projection
            # Anti-aliasing can connect adjacent letters of the short name.
            # Re-segment the dark cores at two fixed contrasts, still checking
            # the entire original panel for uncovered suffix ink at both levels.
            if (not name_evidence["complete"] and name_evidence.get("checks")
                    and all(not check["uncovered_or_merged"]
                            and check["glyphs"] < name_evidence["expected_glyphs"]
                            for check in name_evidence["checks"])):
                cores = [_complete_name_pixels(
                    frame, order, box, allow_single_line_projection=True,
                    allow_chromatic_boundary_exclusion=True, projection_seed_drop=drop)
                    for drop in (25, 30)]
                if all(item["complete"] for item in cores):
                    name_evidence = {**cores[1], "additional_projection": cores[0],
                                     "original_projection_evidence": name_evidence,
                                     "method_version": "two_contrast_complete_model_projection_v1"}
        if (enable_model_image_identity and not name_evidence["complete"]
                and name_evidence["reason"] in ("unsupported_name_layout", "white_name_panel_unverified")):
            original_evidence = name_evidence
            name_evidence = _bounded_name_panel_pixels(frame, order, box)
            name_evidence["original_width_proxy_evidence"] = original_evidence
        if (enable_model_image_identity and not name_evidence['complete']
                and set(identity['candidates']) == {'car_ead2f75dd447226c', 'car_2435a5b81d6c1730'}
                and len(order)==2 and _key(order[0]['text'])=='zenvo'
                and str(order[1]['text']).strip()=='TSR-S'
                and class_observation.get('value')=='S'
                and class_observation.get('source') not in (None,'none')
                and not class_source_conflict and all(_trusted(w,.9)for w in order)):
            prior_hyphen = name_evidence
            name_evidence = _complete_name_pixels(frame, order, box, allow_observed_hyphen=True)
            name_evidence['original_bounded_name_evidence'] = prior_hyphen
        exact = [entry for entry in catalog
                 if _key(entry["title"]) == _key(" ".join(name_text))
                 and entry.get("class") == class_observation["value"]]
        if name_evidence["complete"] and len(exact) == 1:
            selected = exact[0]
            identity.update(status="unique", candidates=[selected["id"]],
                            basis="exact_static_name_with_pixel_coverage", reasons=[],
                            candidate={"id": selected["id"], "title": selected["title"],
                                       "class": selected["class"],
                                       "basis": "exact_static_name_with_pixel_coverage",
                                       "confidence": identity["confidence"]})
        record_probe("prefix_name_completeness", identity, name_evidence,
                     identity_adopted=name_evidence["complete"] and len(exact) == 1,
                     evidence_adopted=True)

    if (identity['status'] != 'unique' and enable_short_model_identity
            and enable_image_brand_identity
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain or class_source_conflict)):
        short_identity,short_evidence=_short_model_image_brand_identity(
            frame,raw_names,box,catalog,class_observation)
        if short_evidence is not None:
            record_probe('short_model_image_brand',short_identity,short_evidence,
                identity_adopted=short_identity is not None,evidence_adopted=short_identity is not None)
        if short_identity is not None:
            identity,name_evidence=short_identity,short_evidence
            order,name_text,name_boxes=_observed_name_fields(raw_names)

    if (identity['status'] != 'unique' and enable_model_image_identity
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and not class_source_conflict):
        independent_class = class_observation['value']
        use_model_pixel_c = (independent_class is None and pixel_c is not None and pixel_c['value'] == 'C'
                             and original_class['source'] == 'none')
        model_identity, model_evidence = _model_image_identity(frame, items, box,
            'C' if use_model_pixel_c else independent_class, catalog)
        record_probe("model_image", model_identity, model_evidence,
                     identity_adopted=model_identity is not None,
                     class_adopted=model_identity is not None and use_model_pixel_c,
                     evidence_adopted=model_evidence is not None)
        if model_evidence is not None:
            name_evidence = model_evidence
        if model_identity is not None:
            identity = model_identity
            if use_model_pixel_c:
                class_observation = _pixel_c_consumption(pixel_c, pixel_c, original_class, original_ocr)

    if (identity['status'] != 'unique' and enable_pixel_badge_c
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and not class_source_conflict and class_observation['source']=='none'
            and pixel_c is not None and pixel_c['value']=='C' and original_class['source']=='none'):
        field_names=sorted(_name_items(items,box),key=lambda word:(word['box'][1],word['box'][0]))
        if len(field_names)==2 and len(_key(str(field_names[1]['text'])))>=3:
            field_identity,field_evidence=_low_brand_identity(frame,field_names,box,'C',catalog,
                                                             allow_exact_model_grade=True)
            field_adopted = field_identity is not None and field_identity['status']=='unique'
            record_probe("exact_model_pixel_c", field_identity, field_evidence,
                         identity_adopted=field_adopted, class_adopted=field_adopted,
                         evidence_adopted=field_adopted)
            # Failed probes leave the original unresolved observation/evidence intact.
            if field_identity is not None and field_identity['status']=='unique':
                identity=field_identity
                name_evidence=field_evidence
                class_observation = _pixel_c_consumption(pixel_c, pixel_c, original_class, original_ocr)

    if (identity['status'] != 'unique' and enable_pixel_badge_c and enable_model_image_identity
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and not class_source_conflict and class_observation['source']=='none'
            and pixel_c is not None and pixel_c['value']=='C' and original_class['source']=='none'):
        image_names=sorted(_name_items(items,box),key=lambda word:(word['box'][1],word['box'][0]))
        image_identity,image_evidence=_model_name_image_identity(frame,image_names,box,catalog)
        image_adopted=image_identity is not None and image_identity['status']=='unique'
        record_probe('complete_model_name_pixel_c',image_identity,image_evidence,
                     identity_adopted=image_adopted,class_adopted=image_adopted,
                     evidence_adopted=image_adopted)
        if image_adopted:
            identity=image_identity
            name_evidence=image_evidence
            class_observation=_pixel_c_consumption(pixel_c,pixel_c,original_class,original_ocr)

    image_model_observation = None
    if (enable_model_image_identity and identity["status"] == "unknown"
            and identity["reasons"] == ["no_confident_catalog_match"]
            and class_observation["value"] == "D" and not class_source_conflict
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)):
        bound_names = _name_items(items, box)
        bound_identity, bound_evidence = _bound_complete_model_image_identity(
            frame, bound_names, box, catalog, identity, class_observation)
        if bound_evidence is not None:
            adopted = bound_identity is not None and bound_identity["status"] == "unique"
            record_probe("complete_model_image_independent_d", bound_identity, bound_evidence,
                         identity_adopted=adopted, evidence_adopted=adopted)
            if adopted:
                identity = bound_identity
                name_evidence = bound_evidence
                image_model_observation = bound_evidence["image_model_observation"]
    if (enable_model_image_identity and identity['status'] == 'unknown'
            and identity['reasons'] == ['no_confident_catalog_match']
            and class_observation['value'] == 'B' and not class_source_conflict
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)):
        rtr_names = _name_items(items, box)
        rtr_identity, rtr_evidence = _rtr_complete_model_image_identity(
            frame, rtr_names, box, catalog, identity, class_observation)
        if rtr_evidence is not None:
            adopted = rtr_identity is not None and rtr_identity['status'] == 'unique'
            record_probe('complete_RTR_model_and_version_image_independent_b', rtr_identity, rtr_evidence,
                         identity_adopted=adopted, evidence_adopted=adopted)
            if adopted:
                identity = rtr_identity
                name_evidence = rtr_evidence
                image_model_observation = rtr_evidence['image_model_observation']
    identity = _guard_similar_siblings(identity, catalog)
    out_of_bounds = x < 0 or y < 0 or x + width > SUPPORTED_SIZE[0] or y + height > SUPPORTED_SIZE[1]
    if clipped_left or clipped_right or out_of_bounds or geometry_uncertain:
        if identity["status"] == "unique":
            identity["status"] = "ambiguous"
            identity.pop("candidate", None)
        identity["reasons"] = list(identity["reasons"]) + [
            "card_geometry_uncertain" if geometry_uncertain else
            "card_geometry_out_of_bounds" if out_of_bounds
            else "card_geometry_clipped_no_complete_name_evidence"]

    state, state_flags = _explicit_state([str(item["text"]) for item in items if _trusted(item)])
    owned, owned_reasons = _ownership(state, declared_owned_filter)
    conflicts: list[str] = []
    if (declared_owned_filter is not None
            and declared_owned_filter.get("state") == OWNED_ON
            and state in ("key_required", "unlockable")):
        conflicts.append("declared_owned_filter_conflicts_with_not_owned_evidence")
        owned, owned_reasons = OWNED_UNKNOWN, ["unresolved_owned_filter_conflict"]
    if "class_badge_disagrees_with_catalog" in identity["reasons"]:
        conflicts.append("class_badge_conflicts_with_name_candidate")
    if class_observation.get("reason") == "conflicting_badge_letters":
        conflicts.append("conflicting_class_badge_letters")

    if class_source_conflict:
        identity["status"] = "ambiguous"
        identity.pop("candidate", None)
        identity["reasons"] = [*identity["reasons"], "independent_class_sources_conflict"]
        conflicts.append("independent_class_sources_conflict")

    if (enable_model_image_identity and not conflicts
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and identity['reasons']==['same_class_one_character_sibling']
            and set(identity['candidates'])=={'car_ba4451ff38e651a6','car_226a14aa4d1d233f'}
            and identity.get('basis')=='exact_full_name' and state!='placeholder'):
        glyph_identity,glyph_evidence=_same_class_numeric_glyph_identity(frame,order,box,catalog,identity,class_observation)
        adopted=glyph_identity is not None
        record_probe('same_class_numeric_glyph',glyph_identity,glyph_evidence,identity_adopted=adopted,evidence_adopted=adopted)
        if adopted:identity=glyph_identity;name_evidence=glyph_evidence
    if (enable_model_image_identity and not conflicts
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and identity['reasons']==['same_class_one_character_sibling'] and identity.get('basis')=='exact_full_name'
            and set(identity['candidates'])=={'car_114f5f6bcdbf2ae1','car_cb9081d6524bec97'} and state!='placeholder'):
        roman_identity,roman_evidence=_same_class_mkiv_glyph_identity(frame,order,box,catalog,identity,class_observation)
        adopted=roman_identity is not None
        record_probe('same_class_MKIV_roman_glyph',roman_identity,roman_evidence,identity_adopted=adopted,evidence_adopted=adopted)
        if adopted:identity=roman_identity;name_evidence=roman_evidence
    if (enable_model_image_identity and not conflicts
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and identity['reasons'] == ['same_class_one_character_sibling']
            and identity.get('basis') in ('exact_full_name', 'fuzzy_full_name')
            and set(identity['candidates']) == {'car_114f5f6bcdbf2ae1', 'car_cb9081d6524bec97'}
            and state != 'placeholder' and len(order) == 2 and _key(str(order[1]['text'])) == 'gtmkii'):
        roman_identity, roman_evidence = _same_class_mkii_glyph_identity(frame, order, box, catalog, identity, class_observation)
        adopted = roman_identity is not None
        record_probe('same_class_MKII_roman_glyph', roman_identity, roman_evidence,
                     identity_adopted=adopted, evidence_adopted=adopted)
        if adopted: identity = roman_identity; name_evidence = roman_evidence
        else:
            image_identity, image_evidence = _mkii_complete_label_image_identity(
                frame, order, box, catalog, identity, class_observation)
            image_adopted = image_identity is not None
            record_probe('same_class_MKII_complete_label_image', image_identity, image_evidence,
                         identity_adopted=image_adopted, evidence_adopted=image_adopted)
            if image_adopted: identity = image_identity; name_evidence = image_evidence
    if (enable_model_image_identity and identity['status'] != 'unique' and not conflicts
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and len(order) == 2 and all(_trusted(word, .9) for word in order)
            and state != 'placeholder'):
        display = _key(' '.join(name_text))
        for alias in _USER_DISPLAY_ALIASES:
            if alias.get('contract') == 'exact_full_name':
                continue
            if display != _key(alias['display']) or class_observation['value'] != alias['class']:
                continue
            matches = [entry for entry in catalog if entry['id'] == alias['id']
                       and entry['class'] == alias['class'] and entry['title'] == alias['canonical_title']]
            if len(matches) != 1:
                continue
            proof = _complete_name_pixels(frame, order, box)
            if not proof['complete'] and proof['reason'] == 'white_name_panel_unverified':
                proof = _bounded_name_panel_pixels(frame, order, box)
            if not proof['complete']:
                continue
            selected = matches[0]
            confidence = min(float(word['confidence']) for word in order)
            basis = 'exact_user_display_name_with_complete_pixels'
            mapped = dict(status='unique', candidates=[selected['id']], reasons=[],
                          basis=basis, confidence=confidence,
                          candidate=dict(id=selected['id'], title=selected['title'],
                                         **{'class': selected['class']}, basis=basis, confidence=confidence))
            mapped = _guard_similar_siblings(mapped, catalog)
            if mapped['status'] != 'unique':
                continue
            proof.update(display_alias=dict(alias), original_observed_name=list(name_text),
                         independent_class_observation=deepcopy(class_observation))
            identity, name_evidence = mapped, proof
            record_probe('exact_user_display_alias', mapped, proof,
                         identity_adopted=True, evidence_adopted=True)
            break
    if (enable_model_image_identity and not conflicts
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and all(_trusted(word, .7) for word in order)
            and state != 'placeholder' and any(alias.get('contract') == 'exact_full_name'
                and len(order) == alias.get('name_box_count', 2)
                and _key(' '.join(name_text)) == _key(alias['display']) for alias in _USER_DISPLAY_ALIASES)):
        alias_context = _exact_full_display_alias_context(' '.join(name_text), catalog)
        if alias_context is not None:
            resolved = resolve_identity(' '.join(name_text), class_observation['value'],
                                        alias_context['namespace'])
            if resolved.get('basis') == 'exact_full_name':
                if resolved.get('candidate') is not None:
                    resolved['candidate']['title'] = alias_context['canonical']['title']
                identity = resolved
                name_evidence = {
                    'exact_full_display_alias': dict(alias_context['alias']),
                    'original_name_ocr': [dict(word) for word in order],
                    'original_independent_grade': deepcopy(class_observation),
                    'namespace_guard_scope': 'canonical_and_display_spellings_excluding_same_id_synonyms',
                    'selected_spellings': alias_context['selected_spellings'],
                    'contract': 'existing_exact_full_name_with_original_0.7_word_gate'}
                record_probe('exact_full_display_alias', identity, name_evidence,
                             identity_adopted=True, evidence_adopted=True)
        else:
            identity = dict(status='ambiguous', candidates=[], candidate=None,
                            reasons=['display_alias_canonical_or_namespace_not_unique'],
                            basis=None, confidence=None)
    if (enable_model_image_identity and identity['status']!='unique' and not conflicts
            and not (clipped_left or clipped_right or out_of_bounds or geometry_uncertain)
            and state!='placeholder' and not class_source_conflict):
        image_grade=class_observation
        if (pixel_c is not None and pixel_c.get('value')=='C'
                and class_observation.get('source')=='none'):
            image_grade=_pixel_c_consumption(pixel_c,pixel_c,original_class,original_ocr)
        bound_identity,bound_evidence=_remaining_complete_label_image_identity(
            frame,order,box,catalog,image_grade)
        adopted=bound_identity is not None
        record_probe('complete_bound_remaining_label_image',bound_identity,bound_evidence,
                     identity_adopted=adopted,evidence_adopted=adopted,
                     class_adopted=adopted and class_observation.get('value') is None)
        if adopted:
            identity,name_evidence=bound_identity,bound_evidence
            class_observation=image_grade
    fields = _parse_fields(items, box)
    stars, stars_reason = _read_stars(frame, box)

    return {
        "card": [x, y, width, height],
        "row": row,
        "clipped": {"left": bool(clipped_left), "right": bool(clipped_right)},
        "out_of_bounds": bool(out_of_bounds),
        "geometry_uncertain": bool(geometry_uncertain),
        "name_text": name_text,
        "name_boxes": name_boxes,
        "name_completeness_evidence": name_evidence,
        "identity_probe_observations": identity_probe_observations,
        **({"image_model_observation": image_model_observation} if image_model_observation is not None else {}),
        "class_observation": class_observation,
        "candidate": identity.get("candidate"),
        "candidate_ids": identity["candidates"],
        "identity_status": identity["status"],
        "identity_reasons": identity["reasons"],
        "identity_basis": identity["basis"],
        "explicit_state": state,
        "explicit_flags": state_flags,
        "performance": fields["performance"],
        "blueprints": fields["blueprints"],
        "blueprint_maxed": fields["blueprint_maxed"],
        "fuel": fields["fuel"],
        "stars": {"lit": stars[0], "slots": stars[1], "basis": "separated_gold_glyphs"} if stars else None,
        "stars_unknown_reason": stars_reason,
        "owned": owned,
        "owned_reasons": owned_reasons,
        "conflicts": conflicts,
        "executable": False,
    }


# --------------------------------------------------------------------------- #
# page entry point
# --------------------------------------------------------------------------- #
def selective_roi_fields(card):
    """At most one request per missing field on an unresolved complete card."""
    if (card.get("identity_status") == "unique" or card.get("out_of_bounds")
            or card.get("geometry_uncertain") or any(card.get("clipped", {}).values())
            or card.get("conflicts")):
        return []
    grade = card["class_observation"]
    if grade.get("reason") == "conflicting_badge_letters":
        return []
    fields = []
    if grade.get("value") is None:
        fields.append("badge")
    if card.get("identity_status") == "unknown" and card.get("identity_reasons") == ["no_confident_catalog_match"]:
        fields.append("name")
    return fields


def adopt_selective_roi(image, words, catalog, card, field, local_words, *, parser_flags):
    """Pure same-frame alternative; preserve primary fields and reject conflicts."""
    receipt = {"method_version": "05EP-current-field-roi-v1", "field": field,
               "adopted": False, "reason": "ineligible_primary"}
    if field not in selective_roi_fields(card):
        return card, receipt
    frame = normalize(image)
    box = card["card"]
    roi = _field_roi(box, field)
    receipt["roi"] = list(roi)
    if any(not (roi[0] <= word["box"][0] and roi[1] <= word["box"][1]
                    and word["box"][0]+word["box"][2] <= roi[2]
                    and word["box"][1]+word["box"][3] <= roi[3]) for word in local_words):
        receipt["reason"] = "roi_output_not_bound_to_field"
        return card, receipt
    candidate_words = list(words)
    if field == "badge":
        letters = [dict(word) for word in local_words
                   if str(word.get("text", "")).strip().upper() in CLASS_LABELS]
        value = _class_observation(letters, box)
        measurement = _measure_c_badge(frame, box)
        square = measurement.get("square")
        receipt.update(badge_observation=value, square_measurement=measurement)
        if value.get("value") is None or square is None:
            receipt["reason"] = "no_bound_independent_grade"
            return card, receipt
        sx, sy, sw, sh = square
        _, glyph = _bas_glyph_mask(frame[sy:sy+sh, sx:sx+sw], 180)
        receipt["glyph_measurement"] = glyph
        if glyph.get("parts") != 1 or "mask_sha256" not in glyph:
            # Reuse the independent D reader for the same square's isolated
            # border rail; no threshold selection or OCR-only grade rescue.
            pixel_d = _pixel_d_badge(frame, box) if value["value"] == "D" else {}
            receipt["independent_d_measurement"] = pixel_d
            evidence = pixel_d.get("evidence", {})
            if pixel_d.get("value") != "D" or pixel_d.get("box") != square:
                receipt["reason"] = "grade_glyph_not_single_complete"
                return card, receipt
            glyph = {"parts": 1, "glyph_box": evidence["glyph_box"],
                     "mask_sha256": evidence["mask_sha256"],
                     "source": "independent_d_same_square"}
            receipt["glyph_measurement"] = glyph
        gx, gy, gw, gh = glyph["glyph_box"]
        for word in letters:
            wx, wy, ww, wh = word["box"]
            # OCR rectangles can include one pixel of the square's outer edge;
            # the observed token centre must still lie in its measured glyph.
            if not (sx-1 <= wx and sy-1 <= wy and wx+ww <= sx+sw+1 and wy+wh <= sy+sh+1
                    and sx+gx <= wx+ww/2 < sx+gx+gw and sy+gy <= wy+wh/2 < sy+gy+gh):
                receipt["reason"] = "grade_token_not_bound_to_current_square_glyph"
                return card, receipt
        # Non-letter OCR returned by the badge ROI never enters name parsing.
        candidate_words += letters
    elif field == "name":
        names = _name_items(local_words, box)
        completeness = _complete_name_pixels(frame, names, box)
        receipt["name_completeness"] = completeness
        if not completeness["complete"]:
            receipt["reason"] = "local_name_not_complete"
            return card, receipt
        primary_names = _name_items(words, box)
        old_order = sorted(primary_names, key=lambda word: (word["box"][1], word["box"][0]))
        new_order = sorted(names, key=lambda word: (word["box"][1], word["box"][0]))
        if (old_order and new_order and _trusted(old_order[0])
                and any(_key(str(entry["title"])).startswith(_key(str(old_order[0]["text"]))) for entry in catalog)
                and _key(str(old_order[0]["text"])) != _key(str(new_order[0]["text"]))):
            receipt["reason"] = "existing_valid_brand_field_conflict"
            return card, receipt
        # A trusted existing model line cannot be replaced with a different model.
        if (len(old_order) >= 2 and len(new_order) >= 2
                and _trusted(old_order[-1])
                and _key(str(old_order[-1]["text"])) != _key(str(new_order[-1]["text"]))):
            receipt["reason"] = "existing_valid_model_field_conflict"
            return card, receipt
        candidate_words = [word for word in candidate_words if not _inside(word, roi)] + names
    else:
        raise ValueError("unsupported_selective_roi_field")
    alternative = read_card(frame, candidate_words, catalog, box, row=card["row"], **parser_flags)
    if (field == "badge" and value.get("value") == "C"
            and all(_trusted(word, .9) for word in letters)
            and alternative["identity_status"] != "unique" and not alternative.get("conflicts")
            and alternative["class_observation"].get("value") == "C"):
        # Reuse the exact model/complete pixels contract with this independently
        # observed ROI badge after its square and glyph binding passed above.
        field_identity, field_evidence = _low_brand_identity(
            frame, _name_items(candidate_words, box), box,
            alternative["class_observation"]["value"], catalog,
            allow_exact_model_grade=True)
        receipt["exact_model_with_bound_roi_grade"] = {
            "identity": field_identity, "name_evidence": field_evidence,
            "grade_observation": deepcopy(alternative["class_observation"])}
        if field_identity is not None and field_identity["status"] == "unique":
            alternative.update(candidate=field_identity["candidate"],
                               candidate_ids=field_identity["candidates"],
                               identity_status=field_identity["status"],
                               identity_reasons=field_identity["reasons"],
                               identity_basis=field_identity["basis"],
                               name_completeness_evidence=field_evidence)
    if alternative["identity_status"] != "unique" or alternative.get("conflicts"):
        receipt["reason"] = "local_candidate_not_unique_without_conflict"
        return card, receipt
    previous_candidates = set(card.get("candidate_ids", []))
    if previous_candidates and alternative["candidate"]["id"] not in previous_candidates:
        receipt["reason"] = "existing_name_candidate_conflict"
        return card, receipt
    if card["class_observation"].get("value") is not None and alternative["class_observation"] != card["class_observation"]:
        receipt["reason"] = "existing_valid_grade_conflict"
        return card, receipt
    # Preserve all unrelated primary fields, including raw state/ownership/stars.
    result = deepcopy(card)
    keys = ["candidate", "candidate_ids", "identity_status", "identity_reasons", "identity_basis"]
    if field == "name":
        keys += ["name_text", "name_boxes", "name_completeness_evidence"]
    else:
        keys += ["class_observation"]
        if receipt.get("exact_model_with_bound_roi_grade", {}).get("identity") is not None:
            keys += ["name_completeness_evidence"]
    for key in keys:
        result[key] = deepcopy(alternative[key])
    receipt.update(adopted=True, reason="same_frame_field_supported_original_identity_contract",
                   original_name_text=deepcopy(card["name_text"]),
                   original_class_observation=deepcopy(card["class_observation"]),
                   candidate_id=result["candidate"]["id"])
    result.setdefault("selective_roi_adoption_receipts", []).append(deepcopy(receipt))
    return result, receipt


def read_page(image: np.ndarray, ocr: Iterable[dict[str, Any]] | None,
              catalog: Sequence[dict[str, Any]], *,
              card_boxes: Sequence[dict[str, Any]] | Sequence[Sequence[int]] | None = None,
              declared_owned_filter: dict[str, Any] | None = None,
              enable_pixel_badge_c: bool = False,
              enable_pixel_badge_bas: bool = False,
              enable_badge_r_refutation: bool = False,
              enable_short_model_identity: bool = False,
              enable_image_brand_identity: bool = False,
              enable_model_image_identity: bool = False) -> dict[str, Any]:
    """Read one 1280x720 global-garage frame; the production entry point.

    ``declared_owned_filter`` is an *optional caller assumption*, e.g.
    ``{"state": "on", "source": "previous_verified_filter_session"}``.  It is
    never treated as a verified UI session and never overrides an explicit
    not-owned observation.
    """
    observations = list(ocr or [])
    try:
        frame = normalize(image)
    except ValueError as exc:
        height, width = image.shape[:2]
        return {"page": PAGE_UNSUPPORTED, "supported": False, "size": [int(width), int(height)],
                "owned_filter": {"state": OWNED_UNKNOWN, "reasons": [str(exc)], "executable": False},
                "cards": [], "placeholders": [], "diagnostics": [str(exc)],
                "coverage": None, "executable": False}

    page = classify_page(frame, observations)
    owned_filter = _filter_on_observed_page(frame, page["page"])
    height, width = frame.shape[:2]
    result: dict[str, Any] = {
        "page": page["page"], "supported": True, "size": [int(width), int(height)],
        "page_evidence": page["evidence"], "page_reasons": page["reasons"],
        "owned_filter": owned_filter, "cards": [], "placeholders": [],
        "diagnostics": [], "coverage": None, "executable": False,
    }
    if page["page"] != PAGE_GARAGE_LIST:
        result["diagnostics"].append(f"cards_not_read_on_page:{page['page']}")
        return result

    result["coverage"] = card_coverage(frame)
    if result["coverage"]["unresolved_count"]:
        result["diagnostics"].append(
            f"unresolved_geometry_regions:{result['coverage']['unresolved_count']}")
    slots = _normalize_card_boxes(frame, card_boxes)
    for slot in slots:
        card = read_card(frame, observations, catalog, slot["box"], row=slot.get("row"),
                         clipped_left=slot.get("clipped_left", False),
                         clipped_right=slot.get("clipped_right", False),
                         geometry_uncertain=slot.get("geometry_uncertain", False),
                         declared_owned_filter=declared_owned_filter,
                         enable_pixel_badge_c=enable_pixel_badge_c,
                         enable_pixel_badge_bas=enable_pixel_badge_bas,
                         enable_badge_r_refutation=enable_badge_r_refutation,
                         enable_short_model_identity=enable_short_model_identity,
                         enable_image_brand_identity=enable_image_brand_identity,
                         enable_model_image_identity=enable_model_image_identity)
        card["geometry_uncertain"] = bool(slot.get("geometry_uncertain", False))
        if "placeholder" in card["explicit_flags"] or card["explicit_state"] == "placeholder":
            result["placeholders"].append({"card": card["card"], "name_text": card["name_text"],
                                           "reason": "placeholder_not_a_vehicle"})
            continue
        result["cards"].append(card)
    if not slots:
        result["diagnostics"].append("card_geometry_unresolved")
    return result


def _normalize_card_boxes(frame: np.ndarray,
                          card_boxes: Sequence[dict[str, Any]] | Sequence[Sequence[int]] | None
                          ) -> list[dict[str, Any]]:
    if card_boxes is None:
        return detect_card_boxes(frame)
    slots: list[dict[str, Any]] = []
    for entry in card_boxes:
        if isinstance(entry, dict):
            box = [int(v) for v in entry["box"]]
            slots.append({"box": box, "row": entry.get("row"),
                          "clipped_left": entry.get("clipped_left", box[0] <= EDGE_MARGIN),
                          "clipped_right": entry.get(
                              "clipped_right", box[0] + box[2] >= SUPPORTED_SIZE[0] - EDGE_MARGIN),
                          "geometry_uncertain": entry.get("geometry_uncertain", False)})
        else:
            box = [int(v) for v in entry]
            slots.append({"box": box, "row": None, "clipped_left": box[0] <= EDGE_MARGIN,
                          "clipped_right": box[0] + box[2] >= SUPPORTED_SIZE[0] - EDGE_MARGIN,
                          "geometry_uncertain": False})
    return slots
