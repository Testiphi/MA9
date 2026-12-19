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
import base64
import zlib
from collections import Counter
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Iterable, Sequence

import cv2
import numpy as np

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


_MKII_FULL_LABEL_SOURCE = {'reference': 'MA9-evidence\\20261013-05II-cumulative333-user-acceptance\\input\\live-labels\\Ford-GT-MK-II.png', 'reference_sha256': '3a7e4cb67f825bc083db85f012f0dbff622b03c3b26898be3618da3ed2b8eea8', 'source_roi': [1195, 833, 1278, 872], 'template_shape': [26, 55, 3], 'template_sha256': 'af39309ed682978c8c4cac153d210ea2fa3a165e72aa7835eb181e660587293d', 'scale': '2/3 INTER_AREA', 'full_brand_and_model_reference': True, 'source_model_id': 'car_114f5f6bcdbf2ae1', 'source_model_title': 'Ford GT MK II', 'complete_label': 'FORD / GT MK II', 'reference_role': 'label_pixels_only_no_grade_owned_or_capture_job'}
_MKII_FULL_LABEL_BYTES = zlib.decompress(base64.b85decode(b'c%0Ri>r+~19>?357oBNmx2}^lYs3pAX__Klfn;)N11W4ZnaxD2rZIwYI2>*&nnVrW##9Z029c{5Py_`Pyda<^L1oFT4#wERI%-5EaQ=@Sq;**{vy)z4?0)C->O9YRexLb0=Q-zWZ*RA@wnD!)43I%9D8767Zv~jY0@z&jy;jHlK}VU!!BIOnng#BFgR60HH7^c$&QZ^^`{vnw&uX;ujl=e;L0g$-mfJte>9ezYZR{Rv7+$}%W?-gv!16#n$x=;mdORLaPEO9LQ>T)XlP_PsoRgD7CX>_B($1bed*#ZN?Ck8TSFfT_C?pa|CX=(Xvk3&k=bwL`oSb~=(xvR|Y%+<Ik(M4G8~5iw#Gp@}d2)mIyj-(zU%ODISqOQmpR@a)bJWi{>Svt(uwe*p|6H|pj<2^@4cIunR#uOdshVM`EKH?^shno1rr4@UmTHovoM47nUth=L@gIEf!O4>+*=+WM2M-Dg3eKNDkH_OHDk?w_tgEZT;c!SKQYw{JR#w*3)R0J|q@<+s^74v`3O1Wfp-|%E<3IfH!@vCTL<1SJfr|MG&9kb(c~1W<)Ek1?JIm?`!Bp9P#>(ln)oE?@T1#c$G*dp!lua?^lT7&}B%gp}W=Ljc$V{MY9F&fO(nCoE0>R_)Zr!?d>eQ*|=;&LwZn4>H6bjYQ&`?-dn3|e8G&DpY5a@JzNl6I?gQ>5tzkdDt)vH%|JYH&QYE)EI+@E3_vZ3i>v5ldcEmzM~4cMSw8`xuIsBDnZ1}UwOat2a_U@B)S`z__YA;U+SsS4#3B%OeyW=04TC>aMO<8;Xwy~}t&q-1q<b!lm7YHDgsOiX@$K7~R#e*Ac4WhI3|Nl#BV8jW}F-sSW8MMXtleDOtXZ7l|a`RudLxLj^#X6EtZ#}Nob$Aian_ti5rc}R@iYc1=uf~pz1Vum5NFl5u9%)*dcm<mfp?=)961<I#D*+iLQ@<H!JnPME2jMBwnjDXkxh)3w+5l}qB5JyTre*9P{6jCUZ#KgpJzx}qjxHwYMZnt-LcdJw?5{ZODp=xVuQ&LhQB@+@76jJ#s)8cc!b_SGA)4C@avPq`g40KP>C1K3;?g_5k%#xYu5))lAP8S>LPe(c3<2;3t)nx!WM}W>@T8FMwq@#(3fQ}*PsgC;}o#b-4L?ZFyk3atCqmOcPb0G*iapFW>U0qR8QCeD>Mx(iT^X9{c4+#VU5{cyV`FK1&D=Uk~<7H%IL`6j<BqXR*D&N){kA3+?qs~H?ny6wkz1z%`nL&w}-eqP;%v`ydEi=)&#(}4!z*8g8VE{TtfDR+8%gB?Cu*4%khn^-HDiwwRJBHX|9sA#%jE|3pAn4-7i^q-~i;9Z6cI}!#AgHgeS1OeR0^$7m^F2L1nVFe18tvY_duTLTAP@+J!tcNT{{H>@NF?&uv14J$y}iBtE#GUibG~lSRQhzB+Br@ak3*rRjkCMQm|df#9it_k#?lT$sc5)V7=k9$(}X&xQ_qv=nVs4a!5~F2NNXQtiU!$2EvMthAAckgiP6!~adB~3Sy`t~pN>9Aa&q!F-+V)*Qg7b8nUIixKp;pYQbIyPN=gbIk4K?UWHOmbrGEF_cNZ>Ph>eZ?^wUq#XtY|b-rwJcgYf?L?yE`XOm)v_iO@)CH_$qa46%Xnbc8AxK0r?u=%|9B5Kpw!Cxeu>0czVIL#SnU4gl>M>Jtr1q-M3N*-!eJZJV2$j~+cL{5`^Evu!rp+qZ9F7>0xJ-sa9fM&`}s-3DsAp+sl^I*pKcq_lmwq<y&Lz>pHwdon<2(@<J9)YgzEy?u}^(v)>*s>GU#&VG(SMQ;uS0$#88_3sgn#}jHJ3<rPC{?6_{U#_i;zj&#ebq&qB^mDG^S=W%=rJH@JpLK<>yY%+IAK*O1FzYnUJICgoV{;3`R)>Bja?Rf!_(+0qz#s7Y_V(ZG9%bi%cd!36v=^SR_a+4V|CzP5HG{z*m&+9j#l*zK#>U3}{=UQEP%4$OpVQORGdDLE2m}uA+Su68Xf!&VZhd_{d}Vuk+iW%~mCB{1r9dFCwY4=mI_h${U>JV;_O09P)@rqji;Izq_<TOA)oQcZd_LdK&d$Wdgw19PKSGgNUtec17+5U!%9SgZE?vUo@l8!lZns+^kr0W*jEs!9xHvQ#O(K!n+S(#-fA;Jd8jZ$aFnxV}!C){D2w1IF91a&BAK%i_;`8}jF4y(z*W26MVHjRsUWOp(#*G^mizQNWZEXzz049_9`t|G8)z#a#Z-XGXxw&~n(qge(xNxDUs7SBZ>vX!?w{K&ySi9Z6va(__nfQEuY-}t50ApigFJHbqTt65L+H5ui0ug@s`~Cji-CeO*91|1s$tR!i`TU)ooyEn)jEs!N#>QYUD3wYv7))(#t;geutnPNZ^YinIii%cOS65b62n0f5Vd2Kc#t})qUXR6MB@)Tr-k#s@mq;XEfBm)1W(zlGXlN)gF|nnkWp{Ts@|c7r)6&ui1VUb3p2Okrdc6PuoI7{!^y$;}_4S96b#--CtCdV97Zw)2diCnaS$j`Oolb|vVigL-{y~<Pm#3$v52xvLy2Ql9*4EY|&q-J^Gc%Jyp^!)<nM~$%I&*V#3knKSQ&S@)Aqe7fxnF(tl~$|u`~63%|5C}dwKb_!%IEW2T3S|DSKm{T&*$H{bB9KwH8wWp<>g5vlJxZSLrF9mosyCg7Z;b4le4(Ec%<~NkX%|?Dk&*Bd-iN%Vxrk>eosk}NK{i(^W~Rc;_-MEi>1|SBPCHNRBUW427|%jaN*7REs}D%d~0iKX=#bYVj&QSv9YoDl<ey2nwpv-5{XGkNm8lQU@$~Vo;!CgKR@4UwNk0nYuB#5c=6(=Z|E<S92ptGVzDBT$mjFz?(Wvt*CUZglgV@_nUs|D-zB|XZ)<BS000XM3nr5(QZhX~ozLe7gTaA;0UQojU0v<<dVhta!{Hzh2p2D2<n#GeRaH0~jzl6kozC#+@bK`NGiL+>!Ml=nyFDu_EBspU`Fz{k+kU^_Y&NH-r#Cb-ge5aGGn<;4U>Np#y$>Hg#A2~Wj*r{zE+{BClq3>~ckbMIS8{W6QzQ}<78d3mq`0_PqtWc_?1V?>=jW+Zs$Q=@vQ01yyId|11V=|l4~qtaL5ITu06=eV@7~^?+wBHHu)n`Q{KauPopd@~AP^ib4#Tj=<7sMYYHn`!csxJ+@Iz%~Wpi`$n>TOZ|BD3Q`E~i<%fA5i4o9y'))
assert hashlib.sha256(_MKII_FULL_LABEL_BYTES).hexdigest() == _MKII_FULL_LABEL_SOURCE['template_sha256']
_MKII_FULL_LABEL_TEMPLATE = np.frombuffer(_MKII_FULL_LABEL_BYTES, dtype=np.uint8).reshape(_MKII_FULL_LABEL_SOURCE['template_shape'])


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



# A fixed thumbnail brand observation, independent of model/catalog/class.
# Frozen from old CP's confirmed frame; never learned from failing CR inputs.
_DODGE_LOGO_PROVENANCE = {'source_png': 'MA9-evidence/20261004-05CP-mainline-package/package/MA9-preview/debug/global_garage_segmented/5ac6afaf73fb49299dbaffc3ac0277db/segment-6/46c8e23c7c9940029fe2b07cee57dab0/frame-011.png', 'source_png_sha256': 'd844b0012a9715e7f7972edbc379b385f06cf992b9f4a86d5c207cbc8c8c5c4b', 'source_page_sha256': '96935dc9c123063614c2bd8e8b49bbf622d5df367b0bc332ecd98af46ec95317', 'source_roi': [769, 462, 819, 474], 'bgr_sha256': '33b5ed6fff5114287f814b5c3f8f8384664f2c0a1c385a006fe00cb0dbdfc391', 'shape': [12, 50, 3], 'source_identity': 'Dodge Challenger 392 Hemi Scat Pack', 'source_identity_basis': 'fuzzy_full_name+ocr_badge; confirmed old CP input, not current failing frame'}
_DODGE_LOGO_BYTES = zlib.decompress(base64.b64decode('eJwtzgtXkmkCAOD35fs+QkRAsxm1smZyqp2yMyf3zJ7dmbNnds9s426teckLGioJCChyEfgAFdNMxfsFvCCi3G+CCiICYqRljqHpWP2ePdie8/yAZ/IhmHyUMl0Cph+D6cdwuhTqywgzFchsFTZbic5UwLkncK4SzlcRFhjEBQZmqIYLNdDIgIu10MRELM9IFhbJXI8sM+EyE1oaMWsT0cIiWBqBvekcB3UJ0lx8oleY7pfSfW0Ub8sFvyh9TZLhbyN7WjC/OH1DeXEDz9pQ0DfwlOkSoCsB+sdAXwr0ZWC2HMxXAEMlwcggGqoRQxXBUAWNNXCRQVh6SjQxiYu1hMVauFQHl5nA0oDYmtLs7DQbC7GxoP0ZdLBRZzPJ1oTYzj8ODnByoZuHrghJqxLKqogclNE2ZPTVVmxViKy2oQEpeQPPDMmpAQkxKCGGJFiKFJsrA/Pnk1TmCVioBMYqaKrFTLWoiQGXUsByHbQ0XDDXY+an0MyEFia01EMbC3VxyU5OmpONOpugiw08zZiHT3JzCG4OcHOBhws8zdDfQlwXkwMySkBGCSloGxLSFk7fVNBDckpITtmQU8I4NazICOMZW0pqRP1FRmryBBgrwWIlWKwCpmq4VIea69BlBjTXAnMdsDwlWBuINhbRWk+wNUBHI3CwoKMJcfPSvHyyi4O42KmSmwv9rWkrAtTbDLw8uMKDK3y41kZaF5ED4vQt5cWA+sa66la449qm8kqg8/5G951IZ+ZWBzWSQot2Zca6s+K9l+K92fGei0sM4nI93VxPMzfSLCy67Rnd3kiyMxF7I8nGzrBx6U7+JRc/280hudmYq5ni5tO9LVk+cY5PfMnfmr7CI6zwUW8rxSeirskurcmyfWKqT0RZldDW5V8FFbkh/HJIdd2h/HtDxai0Tmluf6x+KmypGZyVMKLPaWE1FlGj0Q40ooIRJYyqUmIqYG+97RgRml802Pvrnf1MR0+5XfQnJyfLhf/F+bLaMVjv1Da6BxhuvMjbfsPeU+Ia5fknOP5Jjmeozqv52S+k+Nrz3f2lzkGGY4TlGGlyDjd4B8tWxup9upbVKf6aXmQdlqlbtf9+4BFUT7WUa+/fDbXV9LuU918N5CaGru5q8/a0OfHn5O1ONN6FxLuQnS50Wfzn+dHnJtVDs/COVfyDtZ+1PCp39ZbZhgWOl1VW6V2L9J6l87e5IdwzWGMYEBj6mlyqIqf8++XeCuOI3Ku8bRmodw43rgz8xzPJdUy1O3S4Ryc2TveZdC99esniSK9CqOeyTGpWD7d0rKhwm/Grbl1ZdDB+c68/e3/0+rvhnDd95P3+jIPRnIPxywfjeQejOdbm/Bm81KAsmZf/ZpA/sHU88Mru+AWZfvyuubt0XvGvOfmvRnWxp/NvQdV39ufFC5pyk+a/pq6HS92PfJofQ7KMYGeBp6/Y2vvI2ldq769wDlT4hspsgzWmnidjSh6z2sgotw22v2gqGS8q3OJV6jb7/nnw4uuDwa8PJwoORq4eTlw/nLhyOPrV4VjugZb27gW634ussdE1LnGNi66y4f9xCAE+McjHNgTwi6AAhoRYWJoWlpI2RUhYRAiLYUQCIxIQaQdRGYjJQEwOYgr4RVyFverODHUWcB52/ONHd0eDpoet/rloreyXuVDfLyezN0/0Bcmxy4fDuUf628mp/KO5W8cLhUnd1fdj9ORkzpE+P8jDgnxisJkQ4IIAFwR5MNRK3GzFQgIYFp5rg2ExGpWnxWSkiASJSggxKYy1w20Z2JaDbQWI4+eUYEcFdtQg0QF2u2BCQ9rpzbMpiq2Sn6KagnXNX214caDnp0/G7z8abn403jmZ+S45nH08ceXUeC85nXNquvvBkJ+cIBzp0o9naCEeEuIRNlvQTQEhxCdstRGjIiwmJkbFWEQEIyIYk2JxnBxXkOIyZEcOUxRwBwevcJDAQUIJEiqwqwK7HWCvE+x1gTcasKeBexr4pht5P5KXnPj2937qkTbjTH/lbO6bP2byPy/fO9XnH41kvtdSk1rq8XTuH0uFR7N5J4vfnCzmfZjLOJmjbvHhlgBstcCYCIuKL8SlxG0RIS5G4lJsR4bsyNCEMu21ipzAkYQCJnCYwMFrJXitArtqsKcGe+eZN53grQa87Qb73WD/OXjbA/Z7wLtekNSmfZjKO9FdOxvP+qzP+Wz49qPhxsfZa6cT2UdDtOMh2odh+ukk/Wz+8idr4elS/pnz9qeV+59ct/4Hm0zpBg=='))
assert hashlib.sha256(_DODGE_LOGO_BYTES).hexdigest() == '33b5ed6fff5114287f814b5c3f8f8384664f2c0a1c385a006fe00cb0dbdfc391'
_DODGE_LOGO = np.frombuffer(_DODGE_LOGO_BYTES, dtype=np.uint8).reshape(12, 50, 3)


def _observe_dodge_logo(frame: np.ndarray, box: Sequence[int]) -> dict[str, Any]:
    x, y, width, height = box
    roi = [x+width-122, y+14, x+width-48, y+44]
    left, top, right, bottom = roi
    result = dict(observed=False, value=None, source='pixel_thumbnail_brand',
                  method_version='05CT-dodge-logo-v1', roi=roi, threshold=.9,
                  score=None, template=dict(_DODGE_LOGO_PROVENANCE))
    if left < 0 or top < 0 or right > frame.shape[1] or bottom > frame.shape[0]:
        return result
    scores = cv2.matchTemplate(frame[top:bottom,left:right], _DODGE_LOGO, cv2.TM_CCOEFF_NORMED)
    _, score, _, location = cv2.minMaxLoc(scores)
    result.update(score=float(score), box=[left+location[0],top+location[1],50,12])
    if score >= .9:
        result.update(observed=True, value='DODGE')
    return result


# 05HC: reviewed pure brand pixels; no model, OCR alias or inventory donor.
_FORD_LOGO_PROVENANCE = {'source_png': 'MA9-evidence/20261011-05GU-name-recovery-package/package/MA9-preview/debug/global_garage_raw_evidence/07e3b115383a4c768c7581533fa5379b/segment-20/179b95c1ed724203a0516f337974cef9/frame-004.png', 'source_png_sha256': '2b5f7ca8ee1f93e8d0cec71937e620aa764f9fc62a5722f943194a259cd8a643', 'source_scan_id': 'b295628bf4a14e9da868fe63f50054f8', 'source_native_job_id': 100003256, 'source_session_id': '179b95c1ed724203a0516f337974cef9', 'source_observation_id': 'frame-0156:c3', 'source_roi': [451, 463, 486, 477], 'bgr_sha256': '84f2f95b357c6230e6ee495fa5765b7ee26e34ae9316ce216f536b130979f0de', 'shape': [14, 35, 3], 'source_identity': 'Ford GT', 'source_identity_basis': 'existing_parser:exact_static_name_with_pixel_coverage', 'role': 'brand_pixels_only_not_current_scan_support'}
_FORD_LOGO_BYTES = zlib.decompress(base64.b64decode('eJxVkutTUgkYh49mVjZtu7XrVtbUzmztNLUJKigiqBzuaiJi5rXQMJC8IJdz4HA9CgJeQJQMFARE4o4I3jI3K6tptg/7af+eHbR2dmee+X17f8+8877Be0PB34fW7g2vlY6slY6ESkdDGEkII3mJGYtgpZEy2VfKZdFyWbwCSuCgBA5O4OE4PpeJSmWyUpWqQpKEHCmCOkXQpKs1aaImTdRuEHUbRF2mRp8lo+HS0a9gxiIYaRQrjWJlUaw8hpXHyuVxHBTPNUMxvCxSNbRGeBIk9PoIDzzVHBeJ7aplumtZS2S2h9jkJXL95I612r4oeShZK8uQ1ZtkwxYJ3SKhO3XGnXpzFDsWxY7FsNJ4mTxeJk+WQ8kK6DgTeHmo6ukSqdFFbfC1dsZEwzvjE5tGfVIvieoGfGreEty4pGB6oKYg0hXWCVIm2bZ1fEtneNnX52GwlusZgdq2eP2zbRDdBc3xMnki169I4aAUDkriFfHK0UityMVgzrEJK4PtcZtyYZRs7v7VIa5e0fL8+nafludBOIsS0DFYZRvA2p+Wzz+rdg6TX0hpbgVrYajG2nXT3HLFNViTnYVjKoGrlejnNKQqoPUKKI2D1/FwCg+FSHwHlRBWCBLWYbsAa+2+NicstXaXzInKwzPCvfDsq9DMH/GFnVVz0PTYLsTpOD8irCKEdQZhnTE9vD7RVgJRABUlXw+eMjdfmu/HLo5U+rWNGzPibBVyhCpGFnvvt/iVHVGryNR5Q3v/vIpZCIN5KkZh0Niz4VZN8+9aH902tFyyCSqiU+JVoyg1D+1HF9+llz9srR5m/a/Ds88ldTA1H6YAcP0RlDwVvUDTcNbAOb9JUG8SkGTNyEoHNwB3zQkrTQ+vK+kFEAjkoADaxu92g9b43PCiBPTp2iZ4V4Noj1/zYFFUN8W7YeGWmHnXZvruWXt/m2i7omk4Cx9NQRRASc23Prqt51yAQEBFB3aJuixJttLU5FNyZwVYBZj3VfFNpGk4t74IfTlIvUu/SC1IMi7kVWAy6RhZ0/VMsC8iZACpBxB6DiUVgMEjKAACFsw/xb2JO20DWAgElDRgnzSepAlDkm57H0bFPPU/Cwio2UUTbVdsA2V+3f2ItXs3YPi46Q1buiLWHkd/mYlzWUcrcooqnWLMvPDu5MMSFbNwsvPGwiDB/rj09drMSxNf2/yDgpqr2ieNx9j8zBQ83vQTTM3/r8XALQ4aexfHQCX9JNpctCQnHWaWvSqGV0lPzosdT8rWHdJVbfvWsv7Lm8T7tGsnYPTrH6Sc0pDp0cdsYC84beSWQNS8Y9HbelOGKQ5Lex0CPPJtIwU1h11YsReasfTcgmknbH13dnxo0i5ZEBO2fRPLqubpx3cOs77QJD/jVv/916eoffBVyPJpO7Akr11FeX8ebDhlDWj7L0rGKYgCKEDgkGLZBzURbmdydnROhFezi44tCipgE5Z/2g2nnDKvuuXD5upecMrYfDkyJXqbXnaO1AfQrvjciBtqeB21B829CadkJ4B+3PS6JFVvYrZ1Dzo7RHHKWJrG88eiD6D1EJzcY0AxMT85OeiW1U3xbyHM0zAFQLnFkWnh+8zKQcqVcWvsfRhT69WwVZD16GO2oZClf4p/Z0XXFrL2aznn9dwLLjm4H5lJL0oPEgsZL7qk4WlaLkFH54DpJz/TZz/TbZ8Z9vcMNN3YvYUMpCz9flWrexg0sL9X0k6i3GIDt1hJO3H8URAIaBrPobyflfRCGMxHWKf/vayKUWDgXtQ1f4fyik0d1xHmaRW90NJ706Nsej5G+weoJWxE'))
assert hashlib.sha256(_FORD_LOGO_BYTES).hexdigest() == '84f2f95b357c6230e6ee495fa5765b7ee26e34ae9316ce216f536b130979f0de'
_FORD_LOGO = np.frombuffer(_FORD_LOGO_BYTES, dtype=np.uint8).reshape(14,35,3)


def _observe_ford_logo(frame, box):
    """Reuse the bounded thumbnail-brand NCC contract, independently of names."""
    x,y,width,height=box
    left,top,right,bottom=x+width-122,y+14,x+width-48,y+44
    evidence=dict(observed=False,value=None,source='pixel_thumbnail_brand',
        method_version='05HC-ford-logo-v1',roi=[left,top,right,bottom],threshold=.9,
        score=None,template=dict(_FORD_LOGO_PROVENANCE))
    if left<0 or top<0 or right>frame.shape[1] or bottom>frame.shape[0]:
        return evidence
    _,score,_,location=cv2.minMaxLoc(cv2.matchTemplate(
        frame[top:bottom,left:right],_FORD_LOGO,cv2.TM_CCOEFF_NORMED))
    evidence.update(score=float(score),box=[left+location[0],top+location[1],35,14])
    if score>=.9:evidence.update(observed=True,value='Ford')
    return evidence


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
    image_brand=_observe_ford_logo(frame,box)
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
_SALEEN_MODEL_SOURCE = {'source_png': 'captures/多人游戏_选车_白银_Saleen S1完整可见_仅拥有关闭.png', 'source_png_sha256': '564eb46d58dd59bf0b502da52579c5d34eb9f20cb71357541526eca96142cace', 'source_roi': [199, 478, 308, 537], 'source_scale': 0.8807947019867549, 'template_bgr_sha256': '4a1d91cd3fb2b4fa9c17f2d39353189e0e2b33472ec7370ff4e8255b5d619771', 'template_shape': [52, 96, 3], 'reviewed_name_asset': 'assets/resource/image/navigation/loop/car_9a2a3be9e7c943c0_list.png', 'reviewed_name_asset_sha256': 'b376c7f09ad45853489b9161d3611f4e415fa79b62c69eb1058a337929953f70', 'source_name_roi': [190, 557, 244, 598], 'source_name_asset_pixel_equal': True, 'source_model_id': 'car_9a2a3be9e7c943c0', 'source_model_title': 'Saleen S1', 'review': 'data/generated/multiplayer_loop_manifest.json/variants/白银/list_template_checks/Saleen S1', 'review_sha256': '7c121b27351913e24c0113480c7d06f6cf2864df8f8dee8e543cd0300fab786a'}
_SALEEN_MODEL_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_SALEEN_MODEL_BYTES).hexdigest() == '4a1d91cd3fb2b4fa9c17f2d39353189e0e2b33472ec7370ff4e8255b5d619771'
_SALEEN_MODEL_TEMPLATE = np.frombuffer(_SALEEN_MODEL_BYTES, dtype=np.uint8).reshape(52,96,3)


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


_R1_MODEL_SOURCE = {'source_png': 'MA9-evidence/20261004-05CP-mainline-package/package/MA9-preview/debug/global_garage_segmented/5ac6afaf73fb49299dbaffc3ac0277db/segment-4/41ce08abe6ce4c56848749b2f0104556/frame-012.png', 'source_png_sha256': '1948f650bd73d924ba6cc87c0f8839c7d7eda5fca0eb978b1fab13c562c55f87', 'source_page': 'MA9-evidence/20261004-05CP-mainline-package/package/MA9-preview/debug/global_garage_segmented/5ac6afaf73fb49299dbaffc3ac0277db/segment-4/41ce08abe6ce4c56848749b2f0104556/frame-012.page.json', 'source_page_sha256': 'e2b85db8d54fb19cc2a463a975f6ede6031b752c3281c2fcf0378bfe00a9e361', 'source_roi': [887, 480, 977, 530], 'template_bgr_sha256': '33e3b23b6cd06ab3849df30da1c577679bf6ffed5c3d9d1c7af26b506d659e21', 'template_shape': [50, 90, 3], 'source_model_id': 'car_bf0b9d4a4fcaaaa0', 'source_model_title': 'Praga R1', 'accepted_source_bridge': {'segment_number': 5, 'confirmed': True, 'anchors': [{'vehicle_id': 'car_1dc72a284bbae843', 'reference_card': [185, 441, 398, 199], 'current_card': [185, 441, 398, 199]}, {'vehicle_id': 'car_a48957c910f5fc20', 'reference_card': [599, 225, 399, 198], 'current_card': [599, 225, 399, 198]}, {'vehicle_id': 'car_a6143c5995d3b2e0', 'reference_card': [185, 225, 399, 198], 'current_card': [185, 225, 399, 198]}, {'vehicle_id': 'car_bf0b9d4a4fcaaaa0', 'reference_card': [599, 441, 399, 199], 'current_card': [599, 441, 399, 199]}]}, 'source_identity_basis': 'exact_short_model_with_brand_corroboration'}
_R1_MODEL_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_R1_MODEL_BYTES).hexdigest() == '33e3b23b6cd06ab3849df30da1c577679bf6ffed5c3d9d1c7af26b506d659e21'
_R1_MODEL_TEMPLATE = np.frombuffer(_R1_MODEL_BYTES,dtype=np.uint8).reshape(50,90,3)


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



_AMG_MODEL_SOURCE = {
    'source_png': 'captures/多人游戏_选车_白银_Mercedes-Benz Mercedes-AMG GT Black Series完整可见_仅拥有关闭.png',
    'source_png_sha256': 'b780c6dccfd6327ddd80914413f74f904bec37ff3f16cf59a89032d146ebcfec',
    'source_model_id': 'car_0cc8beed8f36ae89',
    'source_roi': [1109,253,1200,312],
    'normalization': '399/453 INTER_AREA; photo only, excluding class/name',
    'template_shape': [52,80,3],
    'template_sha256': 'b1dc56f9b8c4b7549b78bdcaf32816052bb73c7714dd2105dcea5d6d6a86ec06',
}
_AMG_MODEL_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_AMG_MODEL_BYTES).hexdigest() == _AMG_MODEL_SOURCE['template_sha256']
_AMG_MODEL_TEMPLATE = np.frombuffer(_AMG_MODEL_BYTES,dtype=np.uint8).reshape(52,80,3)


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



_HALLOWEEN_LABEL_SOURCE = {'reference_png': 'MA9-evidence\\20261011-05HD-ha-ford-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\2dbb51dc6c2e4f229f01a5243ff43012\\segment-46\\5be1831c28a4453d9cf60c47d4392811\\frame-005.png', 'reference_png_sha256': '3da18cf20afc156d766bdb78da6346a99980617e416c452dc83c098d75430a52', 'source_crop': [751, 572, 845, 584], 'template_shape': [12, 94, 3], 'template_sha256': '8c658a8999cd978fd1bb3248e1b2ecc8c2709a3bc6323d640ab526042e70658a', 'parts': {'GRAND_SPORT': [0, 38], 'HALLOWEEN_EDITION': [38, 94]}, 'ink_body': [3, 5, 92, 9], 'source_model_id': 'car_555fe6f70f0fb8c4', 'source_model_title': 'Chevrolet Corvette Grand Sport Halloween Edition', 'complete_model_label': 'GRAND SPORT HALLOWEEN EDITION', 'observed_brand': 'CHEVROLET CORVETTE', 'review': 'HQ HD365 accepted natural name/A; IJ full-label confirmed; label pixels only no grade/owned/job donor'}
_HALLOWEEN_LABEL_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_HALLOWEEN_LABEL_BYTES).hexdigest() == _HALLOWEEN_LABEL_SOURCE['template_sha256']
_HALLOWEEN_LABEL_TEMPLATE = np.frombuffer(_HALLOWEEN_LABEL_BYTES,dtype=np.uint8).reshape(_HALLOWEEN_LABEL_SOURCE['template_shape'])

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
_MODEL_NAME_SOURCE = {'source_png': 'captures/多人游戏_选车_黄金_DS Automobiles DS E-Tense Performance完整可见_仅拥有开启.png', 'source_png_sha256': '35868722fd934fc2a0a03de89c941b0120fa9e04f375b24bb8ac0b76dbbb24be', 'source_roi': [605, 582, 710, 596], 'reviewed_name_asset': 'assets/resource/image/navigation/loop/car_3ac6edf946988969_list.png', 'reviewed_name_asset_sha256': '59c1facc450568f0e93b2837021dc965239813fe49bf85d7e0a2751f686738ae', 'source_scale': 0.8807947019867549, 'template_sha256': '4eebd02aacbee0d7219d453badf67908ffbdca7118e61d9c928c98dca350651a', 'template_shape': [12, 92, 3], 'source_model_id': 'car_3ac6edf946988969', 'source_model_title': 'DS Automobiles DS E-Tense Performance', 'observed_brand_prefix': 'DS Automobiles', 'complete_model_label': 'DS E-Tense Performance', 'review': 'tools/prepare_multiplayer_loop.py:CROPS and data/generated/multiplayer_loop_manifest.json:list_template_checks'}
_MODEL_NAME_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_MODEL_NAME_BYTES).hexdigest() == _MODEL_NAME_SOURCE['template_sha256']
_MODEL_NAME_TEMPLATE = np.frombuffer(_MODEL_NAME_BYTES, dtype=np.uint8).reshape(_MODEL_NAME_SOURCE['template_shape'])



# New bounded AF8 support from an existing accepted frame; no OCR alias.
_ARASH_MODEL_NAME_SOURCE = {'source_png': 'MA9-evidence/20261005-05DK-mainline-package/package/MA9-preview/debug/global_garage_segmented/d0da2974e8a44fb990e3d5f39ef23f35/segment-14/c814d3af5fa748f58792d6a0940ae7ba/frame-007.png', 'source_png_sha256': 'd0753a643389532f0428ff5d28075d6134dfbf0fec00684e4efd2c17b76ece3f', 'source_page': 'MA9-evidence/20261005-05DK-mainline-package/package/MA9-preview/debug/global_garage_segmented/d0da2974e8a44fb990e3d5f39ef23f35/segment-14/c814d3af5fa748f58792d6a0940ae7ba/frame-007.page.json', 'source_page_sha256': '3bac78f6a0e0d202aa404fc08b3256364a07e2b83fa9fac46d5a0f0ef5533c86', 'source_roi': [622, 355, 710, 368], 'source_scale': 1.0, 'template_sha256': '4580f3524a7327018248444df9b764d95b4636f499d33aaf5f85df0cb088fa0d', 'template_shape': [13, 88, 3], 'source_model_id': 'car_d7336c9c6f659088', 'source_model_title': 'Arash AF8 Falcon Edition', 'observed_brand_prefix': 'Arash', 'complete_model_label': 'AF8 Falcon Edition', 'review': '05DR new bound full label from old DK14 accepted page3/frame7; raw exact name plus independent pixel C; visually reviewed; not preexisting AF8 navigation asset'}
_ARASH_MODEL_NAME_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_ARASH_MODEL_NAME_BYTES).hexdigest() == _ARASH_MODEL_NAME_SOURCE['template_sha256']
_ARASH_MODEL_NAME_TEMPLATE = np.frombuffer(_ARASH_MODEL_NAME_BYTES, dtype=np.uint8).reshape(_ARASH_MODEL_NAME_SOURCE['template_shape'])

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
_COUNTACH_MODEL_NAME_SOURCE = {'source_png': 'MA9-evidence/20261007-05DZ-raw-evidence-package/package-repaired/MA9-preview/debug/global_garage_raw_evidence/1a472539feb847de92b19b89aa8fcd99/segment-4/ae06cd82da2d4446b919c9180a9c6016/frame-007.png', 'source_png_sha256': 'b258d172dc8617ed37d68d8defebd07df15a663ac23beab10740a8ca41e59e66', 'source_roi': [907, 357, 999, 368], 'template_shape': [11, 92, 3], 'template_sha256': '45f13ac11f1150813216e550b015b439713f2eead2a72a3fa6a6a47b825efedd', 'source_model_id': 'car_a48957c910f5fc20', 'source_model_title': 'Lamborghini Countach 25th Anniversary', 'observed_brand_prefix': 'LAMBORGHINI', 'complete_model_label': 'COUNTACH 25TH ANNIVERSARY', 'review': '05EF EB0031 independently read complete model label; no brand/grade/photo pixels in template'}
_COUNTACH_MODEL_NAME_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_COUNTACH_MODEL_NAME_BYTES).hexdigest() == _COUNTACH_MODEL_NAME_SOURCE['template_sha256']
_COUNTACH_MODEL_NAME_TEMPLATE = np.frombuffer(_COUNTACH_MODEL_NAME_BYTES, dtype=np.uint8).reshape(_COUNTACH_MODEL_NAME_SOURCE['template_shape'])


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
_RTR_MODEL_NAME_SOURCE = {'source_png': 'MA9-evidence/20261012-05IE-rtr-native-reference/input/RTR-garage-native-01.png', 'source_png_sha256': '7b5a2f9652ec7129d1cf86dc4d5e2cf49e93d3635fb5d4f8e6682e3a0b1a6256', 'native_size': [1920, 1080], 'source_roi': [1083, 864, 1224, 874], 'scale': '2/3 native gallery to1280x720', 'interpolation': 'INTER_AREA', 'template_shape': [7, 94, 3], 'template_sha256': 'fd9ad07e0ef60b089d6ccfa180d49579e1bcb3d3ef9f2b6bb0b4eee6ac8806f6', 'source_model_id': 'car_034bc4bec211f3f7', 'source_model_title': 'Ford Mustang RTR Spec 5 10th Anniv.', 'observed_brand_prefix': 'FORD', 'complete_model_label': 'MUSTANG RTR SPEC 5 10TH ANNIV.', 'suffix_start_x': 38, 'version_parts': {'5': [54, 60], '10TH': [59, 74], 'ANNIV': [73, 92]}, 'review': 'user-provided original full screenshot; complete label visually verified; reference supplies no current grade, owned or capturejob'}
_RTR_MODEL_NAME_BYTES = zlib.decompress(base64.b64decode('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'))
assert hashlib.sha256(_RTR_MODEL_NAME_BYTES).hexdigest() == _RTR_MODEL_NAME_SOURCE['template_sha256']
_RTR_MODEL_NAME_TEMPLATE = np.frombuffer(_RTR_MODEL_NAME_BYTES, dtype=np.uint8).reshape(_RTR_MODEL_NAME_SOURCE['template_shape'])



# Same reviewed complete label in a separately passed saved-frame rendering.
_RTR_SAVED_RENDERING_SOURCE = {'source_png': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-21\\a7930cc727904eb1ad07814459902fab\\frame-003.png', 'source_png_sha256': '460e8080d28e3edcbe2d91c4902c945bad790a63df8e598f6acd88f434801bdd', 'source_roi': [369, 576, 463, 583], 'template_shape': [7, 94, 3], 'template_sha256': '3cec5b9d504ed5e72ef33f25df2cbdac286325adf85f1c691c315df08581286b', 'reference_source': 'old passed KB/GU163 complete label observed by original RTR image contract', 'reference_role': 'label pixels only; no current grade owned or source-job donation'}
_RTR_SAVED_RENDERING_BYTES = zlib.decompress(base64.b85decode(b'c$}@2OLN+27KVS)EPI#5bT(7H$W&#Qs!63Qsh&yq#N{4*i4BPjE=9HhV{qIMUjzo*X$O!U;vjL8LFj_GNXSS?Ab~EQ^gpH==F+QK%~Q|rEKb#1=e(}#ilW%*bTm!tbUNc1x~}s)uW1@h(<Dhsl0=duj^m;zs;bIyoUZGNq6~*aP16Q5s?}<@+cizoaU4mKN~IFVah*=5TrS_;-LWi-VOYIhpH8Q)>*~7RY&I#1(si96h*GJ<^SmGkIF3^kH5!eYGsfew>$(5{Ns?q)wr$&WUB_`WO|vY^G|g74RjbuxS*B^aR4TD7tLwUDS+Xq87a4}pZnp=6fn`}d&+EEA7z{*F<au6E6j_!hlga)4y)4TB07X$O%W`KBU(2rRA_(&K?OPnjy<RUdgJGD1gM)IpytA_d!!Uv%D2i@xZ@1g+a=GmBcuJ)bilX6gxL&VkGMUTE%Sa>=3<kU1E&!lbtL^XaM<S7YJ|7B&&d$yfiNxC4n%C<kNz%6MYPAZ(u;1@56bg%ri=j{mf}q30!>z5Y`Szouqmz@9o0}T|!2SI_1VPbgR8>{SaeBR8AP|_R9SjEd_V!ApQngy$*w`o(3e9FylB8TN$Md}Fx*W$XEG#6GNl_Hn*Vn7n>cz!HDwTp^IG4+P`t*t8xXa7S+uPetr&FudG)<c)0|0Pc7lz?y&z{9%F|XHqeSLj%b5p5QR##V16kT3kPN&n=YL#J_Xf!H{;^pP#lP6CQ1UWf5dG+em@$oSPL5V~nl}e!~Iu9Sm@!j2BpU-!DdwXzjP$(3_;qZ?$FbuP8`}60|OG`_sREnnQM~@ys5cJ~3i`CUtpU*cO4(s(gilTxb@H`Iy=yW;|1VthdMNu5bk!2Z%;X<K+VVKY7J3l`!7K^H?ZftCjBzcWqS1Z-%ew3zZ*LA;s{rcUXz6%9Ije6tzXWuV*mfk_{cD8rE{o}VjuP+vj)rop0ojE-@{dw_cG=~~f!v*fYblp%W<oEj*7Z(u(xw*MPQM6bruB@yu43o`fJswXi7HhZLhlhtWP4DmT`+UB$8PRC;@#Dwq>+2sre3%~|P168?VzK!0<;zeg#IkHW9xoP)dwY9NpFZ8%+G@30j^l`;cy)EPu&{7(aq-~6gNF|vzJC4M@Aoe+FZcWXySuwDU%re+qxq4js#>X3a=9EuQ2>DHbc!GdhG964Z*Fd8vsoO+bzO%bh+&wkU$1i6TsRnJD8{jz3Rdy1tjG3ZSOMEu+xYSM%YfG(dKY^Bm*;<f{?o31r%`Scu0HPucE9<<H~I7YSRA{W<Bn&}zNuI&QWRCI)d+&fX0!2lJP-(A7zV?z&*zIqqk<r0GMRe44nffI@o_vJPo+{gj)y{_SS*%ICL@u^n>TM*mIVM%6qQb=-@kv~Xf)2x&k2G!Jv|KugD?z}BnbeR|LNM=+Q*L{JsuB15SC>j2(q)Y!*LwTvdLsJlgZ@sc>qAa-%qF0nM|hLZUX=e!$47#Y>*U1g~Q=QJaI?dS%!6bbjou)Nst46kiW?D46om7*i|um^yvsrlrFIIy>$LCyT1}i@17;MkRxv*4W&BQ9CJY-zT<!Vd9i^I+3hQvFx`snmVfIsp67?dp<x)K8NFT)!!VkrRaLFkYB-Mf`~B&3DhR@8G-|ios;YKosH!>`47%Me&-2A%k*4YCbm}<Hcs!OQiQ_m$QTqM9s;a$SuhnWX3^N=K9mg4sM)N{b6on+odD9AlfMFQRvhxNeNpk)^mSr^>jb^iHn&!L#WLX}M#}j?RGHjiwtFr1CPQTrsNYim&GbB@LN|W});HLMOIIgHdUXanD@UcI<QaT@c{ISrB^ZmFe9QMb^SdEW_u*ht-l(5<h@J7@yBbFJlCeyk0|8V;M)|lFcVViT!-)Y!}Vf{z*zy3D0ey?F$lYgt()(BWCFhyYU!0du4116+BsoC1CsiEfhS4&9&`NWZb0rH+DhfQhQ90bh4rg`r*1&=vcvBgEJ|C8DK!Qg)|`M=rxU+sSa>I9l!'))
assert hashlib.sha256(_RTR_SAVED_RENDERING_BYTES).hexdigest() == _RTR_SAVED_RENDERING_SOURCE['template_sha256']
_RTR_SAVED_RENDERING_TEMPLATE = np.frombuffer(_RTR_SAVED_RENDERING_BYTES, dtype=np.uint8).reshape(_RTR_SAVED_RENDERING_SOURCE['template_shape'])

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
_BOUND_REMAINING_LABELS = [{'id': 'car_a578bd2790839920', 'title': 'Dodge Charger SRT Hellcat Redeye Widebody', 'grade': 'C', 'brand': 'DODGE', 'model': 'CHARGER SRT HELLCAT REDEYE WIDEBODY', 'name_rows': 3, 'templates': [{'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8', 'frame_ordinal': 128, 'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-16\\cdcea846be9a412dad7a66aace3358ac\\frame-008.png', 'png_sha256': 'adcd6e99f6cb85dd35097db42e6b61f52b6396dc6ab2a8e0ea5af66b10cd40c7', 'card_index': 2, 'native_job_id': 100002795, 'session_id': 'cdcea846be9a412dad7a66aace3358ac', 'card': [692, 225, 399, 198], 'page_cache': 'cache/frame-0128.page.json'}, 'reference_roi': [974, 350, 1065, 368], 'outer_roi': [972, 348, 1067, 370], 'core_shape': [18, 91, 3], 'core_sha256': '4df8b00bbba320954a8844656bbedac9a52005e93b7cc60178c522379199bc57', 'outer_shape': [22, 95, 3], 'outer_sha256': '017af727d958c412295794c0c67195de9670cc0c83fc242dd50893dd3c0c82f5', 'brand_roi': [972, 338, 1005, 350], 'brand_shape': [12, 33, 3], 'brand_sha256': '3d6de23cdba423a11551de3a200cf69825fd85b3b13dc919d090f2745c059fcd', 'row_offsets': [[0, 0, 46, 9], [0, 6, 91, 12]], 'parts': {}, 'raw_reference_words': ['DOOGE', 'CHARGERSRT', 'HELLCAT REOEYEWIDEBOOY'], 'scope': 'complete label pixels from independently passed old consumer; not current grade owned or native job', 'core_z85': 'c$}@5>2DindcZ&VL$=@hVYmGgT40+EM_Cs^(d=$wCq^76K2+CEYQ)>r3k67gs8J5dk|k5JM2ZnjN-`;m$55nr>b6MgpeWwrF}y{Jw<wYlZ}A+G!(upg>NMyU1@^%YF9r`d9K64I-sd5!)xTI&ej52ItUamRHXQ%+M(nKo@a*&O*+u`^wb1W2qkq^s{QYM1C6SkF`1hOPKdgA)0WJT;(Bl|}H~2Q3)B`X~II#;5djPf-x8egh7C_|0EqVaZ0?b(fh7sUFIEkwRGy(HAU>*V_PC)7e#124Y2SheNYy%{AH2DGtAaR^saJ(+H{WZ(@3%dTyGabsb?#v`g>n|6`Pos$-)kag7sxSkEANF%3PnP6Llk6vx-t3ewJNZ*6`)RW4nBqxI?x!am$>H6=C4uz~)*epe!ZA!ZkqZ#J0k#FV<mq6W0g(f@-~r}P4*<&qa4k5ovx8#>#7;l}p-zN06oCzOBF1pE6*&O09VfN}Qu~`y``^z)zhdpZMr#Y1(w>>ro|)8Odr2mfE|)793|6bvbUK~S=ZnQ+I-PE{TBoO{(P*?>E?28nzuyl*5caWrKJRwB_xJZJmCDJ<3Dk~ECX+}cAPDmLeC2W(vs5e=-EOzn>n)W^)oRt{aygyOOeT{`r5p~2&1O41JaoI=0)fD6Hp4KC-qmVB>GGu|H;!q>(f4oy2f(+z$uM+q%^h?-09tS&2U-|X7r?auTr;|Tt_gkn;&w3zZD?(@%L6B};Y1Md0vk>Y;o8X#A@rsY`i%hk8>aEErZs1%>NAtOXQ;caR;ymGPft&ej*e2PRHxIqxVWg%XslN2($Z3^)za(rJv}`ZizO0?^!E0Sj*e0&6bOP?EY`@#2#G{88jV7s@c#Y#R4UbOw@ancp`oFN4<BkYnr5?EtJO><)9~;x9*@`S_2F>%(W6IrJRaMAZ*Ol;PtVrY7Msm}|NZxgL}D(N!`>0xM4m@-*Oomvni0pgbkOy`rRe~k72reYso|J`IV)NrXvT^b1K0fGn1~(!E#w6+Y+%<o5rh+1aRMtKu%b@pEq}{2yf&pdLq&xk2$IX?zWnmbjg5_+ogD~*CMG8MeE!<n8ktP4R4M|2;H|gbVzF3uyZzR!TPl@`LZR^a{Et5RXnA?rU@)lFY65}K-`^h$29J)8_<a8I@^W`~_w@91tyVidJzZK_nwXdni9|-D(d~9qsZ<V!)7#s7baX_eQpsd;EEb!epa0;455~vG^ZERbXRzKx%qOLPUEP0^VeFvmJ6L<|!{SD3fCm8_6Y7EAJ|iMKz_+011yx~3^OzGM=E2$q0>luSY1_brpiTtV-|#KJn$iDaQhkP^LJ;KS<mADF2R56nR4Nq;g}%PNix)56ym_;)uP+jbJbn7KtE+2bVnVOiU%Ytn`t|FdfBv~lCj0Qi4>=sp@bK{B;^NrY*xPTvefRENyWLKuQm<UOa_Q2gwY4>@Ley&Y?c2BS-MhE9x94`duU@^{+1W`VkxHe~?Ck8!%uJzB@OV6IHrrq@)M~Z=(V8}+`Hz=eZ!-5f*n1ry+CTt_3vCxXD==pPc$T&h+e;zsYwQ98tqm(6v;ZOty3SjHc?<3p0KOUEoBxip_e+}gH7Y73lgZq_e_yFos?}<X#X=wuh(sctP9GZ^+uq*(_~Van-n@C|&K-q9ar5R)0)g<=S6^wh+ACMCNTpJdNc8O4vnNlUbai#fWU^o|2!bGyNc`rTZ?sx1f*{pu6@nm<NYvNY2ZA63L4$*X1OkD{WWq3v38_>n&1MsZ;YOqJ^Ii=%5l6awZPjyj&eAqu1%!4~i^z_uz=Q~G=uUr>Ag}_$Hdt*4Er8Gr2+Y7dy7yNwq3}#Np6Lyq>DOH2FKK8~tyZgpgM(Bmb!uwLU@&kv9JySs(P)@V=KA{jqeqW48V!+1R4SF<e)}!fJya@HUtizE!~~5-TU%SB)9DW$Jdj8v`}_NAYil~4jzXcVuC6v3jY_4W)9J`$^1#5r($bRG>y=8S3WZ{3W~Nvyip64~P*|;2|NQ)FAjtM%{+7afPHIP4u%BCYom+OJ>!SVKqT}3>6TMh+pr9EnX+O7YLs_z)TeO{9Kso;^(ifbQLgysVds67Fc{BFJbUGaf1Y)sRtyaTEOu1anX0wGtA(zV`2$Icai^XCxnXK3Ar!ONA2!zAoTCJANX1(pm=ktX^0n22w*=DoZYPHJcav%^0g+k?W8N0n)E~io{7={b&KoI2rp6RXDQL!cqXJz4xER;dlXci^%BbgV3Us+#G{+!TH38!V@4EDH_lao@Zgl#jE$@u;LU@(YDz@}%T(a7iX*i0;yN}*6F7z|<?%w#h0c)U`n93LMa931%leoO@n!?9S*@An@a9l<c1N~L^0UnmqR7K=wmM_#Wt7K@e3W$ba`a5&wLYPI^K{DXsoSS$v^F!n|=*<2=HNSvhe#ZoMhER@P8nQWm{jvU23zJu^#tk!6za(S26=MROmh0|ap>hk)+hp|$%mMfNg!H_Qy%$*i9`GVIUaC?2pR62KBN~Y4~T0L=+%AFQ#4fG8*8Vwqa=5o0V27^+m6bgj|0%3i9{ovq0uh-k{b_7An<+4mBOQ+L~MnkDoQmIsI_@>ioCX<QB<AcGV&*vkP$s`gf5C}Az&1^Q?-``K8(HIOyAP^9X#bh#hYirBv^-fJq&CSh`$z-)!Ef$N}Z1(2nrqk&Zi^Ud;h0Eo7Jf8Xac^;2vG#bn0G7Q6ui;El%XJKJsY;4S6FicEL`2GHcg$0kt!{u^kW@d;)Vk{O@tJRZ}lPZ<U<MH(N_HwygHk)m+SU?b@)9D}xE-Wl46bd4dC=du342IEYWHOm%vzf(WdA;5jT?>Z0ySp_S&C1FOpU)p3A14xthlhvhbb5Jtd1q$_L6AbBFgrUNkH<@;5|_&bL2zwtO{>)g0)gS-;r{-9gTYWLl^6`h<m6<jR6-CWnM~feabsm=g~?>@?(SmK_W1bN<M9j*4nhz_B9XXU?)dol=H_NR9?$3VEEbE)<qi)IyIiiBnHj6qn#<)HjRp+ETrT(S-Md3WLzgdK7K_DSfBm(?;lO4eolbxL{Q1L&4|O`-`ue(1C`_l*PN(zw_3IXkh0o`U#p156uGQ65tyViUG{j^w$H&KgK3{)-|MvFwqeqYK-MdGjP~!3Uk3ue8x^&^fh0B*OPft%jdGh3)ci!pl?shmFKNnIc6hIJMUtiDVa#-tl{P;1QPFE-t2!e=2A`k?zuT3Np@4ffl`Sa&*-MZ!X`$tDd&!0b!$Ky>V)5yq3JRWB-7$69ajEr2pdUa%Eq*klxbh;ZiZZMh5Kp@cD+uPaMDV0j=^*Vwe8ja?YPd*tK7`T1=Hl0qVQmHPNi%cf#^?DA6V>B8^M@N-PB?y8SE?l5esXCqR-FM%;cCEAPi!bDI`RAYihtX*C`vU_51GBTtXU}M-r>8?hLk@>iB9UCVa%FRCyIyZ%%?yU&J9qBTXtarm2@Z!tAP{<bdUkhr<MH^?(vn;*uT(0zT#iPg1%ts{E(e03L?W@-Y)+?BqtX2FkAM8`yYD~{ESJl#3P~oDot>Q{BO~42-HAlv>C>mf!^38?+39rR@%TU>Fg-nuRmkk@tjT0*G#b%p^wUp2-QM1gL?TowRU{GxgF&n_yWQ^3KKtzP<HzIU<GsDTd_Ldf@lYrfgTcUNv(;)f9*<Y6)yvDvB+?H~rwg*#uU-2Wp-4iZPKhMaJAdlh-rj+1&PRifXPGPtbt)b|?jIO(y7o;bXpBH|d3<oA1-Hk3y<Q(18?#!iJ3BkipFd|ZnS+Caa=HBA;9zBCg+ifdG@4i}hMhaN+r7NJJT^8qGBP5Q$)r*#m&@JQ*kCXi(P&gIm#?g>U_vsPOixdb!C(*yg&vQG!{K1F+vRc*i9{ZcH#$11P$=f+=D1w0TCL9K^SN9OkH<Tm&SWyl<ME_Ysm*4qR4T1j>-hMXL?UrG9H-Oy-S^*bZ*PagVWCjybh$u~%VM!do{WY<k?kGzG;LO=H`yJY?ytY+2^Xg5pnOwHB-4MGWYL&{XR`vnL^gmYvv{kI2{g!aWOhbDk;3Lp9%WmH*%$v(9S%o2olYbYu~^LO^{%h4V^8$^{W6(Mr_-fUshyo2xm=D-hpnxxjg5_DG8qU25{X1UpZ9n?`FuVWiya;wVnV9bs>x)^WHPZ>ESXGVKT%XFRWg~}+uM`N<pzTxlgR{wL8Ve@Fc@;VT&-4fI-R*(u2QME-EO5)X}8-kA+=f!oARYn39{Le$H&D|DHMrja(T$^*x1=Mn4v<o;R?qWHg;uN3lupKtM+D|tH51oD^`%~9}{GIV=@!hotlD@-4a8W(C|<dnexHo&T^0D81JY)@wM>YR;^Zne-4aNgDbUKdxfk2e`<doxDLOhj?$>t|5sj#CQ7{x+-z3s%}TvltT!{YW~$aqRGWbkvR^`Mr-=3x*(xAQIb<${&`%I@5*bY*LrLU66Ud#T*1yM)&PeN0v~@Au`kk-!kHOY&gDqU3_4+|eqvU9npjydQE9Z81c)LoTYKN~<&8t-NJ1T*4N2pW@l`0X+u4H>xvZY?Y*hE>})GTjkSK6#@Xjc`wwU<0s=++gwb-8|Bu9v+;E;q;(#*Ho0_AaE++Vuw4p3!YKc`T-VtJw=#d^W4k4*485zsv4-IRkE2(Bld3?}vT9$bm2F4;%&qu}~-;2_>T8<Y6!o3nk-$<HUY4=}sQIj#K7DMwiTOCvvOFyf~R>$4_a|(hrf+lW1iiTKzU!{UTEPw=jG&RQoX4crVy|*WWzrX};lWz3y%OgSYkT{nmd0H#%3Y', 'outer_z85': 'c$~GCc~F{Zn!x{Zs=DX@-Kv?{f3|j~c57#*+9ZCT8E3McNgpxs$eox>%rTvwbY{{s>8M0JQ1C#!TLm?uqJW}+c*Q7Qh#-d?AGaVNDk>@nD5o4-A0+AY_U=?|)$CKhdg}El;p6*#&-*@KG#WJ+3=bYWNK8yjNl8gdOS^pea#~v2>C>kZ6B9rF_~Z2S^o)#*vuDqqJbCiWnKKy~8J8|yI)DEB>C>lAojP^)?AeTrjP&&Ml$4YcCr*6&>8F=3U(U?TJa_I~V&aKke3W<+M?S%}CbF%kCO1xv7?Z}#N$ky}Y3o}yVb~in){~~zfe~YJ4+K(_AVmqZih!5PK$jF4)BxQOz*+%WE6HRCm@oo;3V^Nw`V{~L0!H;9RRQ)X;6M8nz^EP=(*wg=kgfz7Dv+rLhtwcT3y$c3VJ%!A)+P^YP7SGlMuk4;T23H}6Nt+R9b%Z5aYQifqG&W~x7#NtCkOr?qK`JvvZP7lZl9Qf4V;=>PZ~8QO{~G|m=J)y0ZgsOup~{w0FxGA#E{&%oQz*e!t;{amXi7)V0Z=WmH|ULa7dTjD+gY!0u(vG&;TqgNLmI5lwcnO(v-lE1|&<s0R=dsg<)xu>562!0%WRSSZd%c;E?(>OMQ}|{716nM?_&lM~s)kgmz&<+jm5x(Qr8I|NDjS`{D8jm-c**M7zJ6v8J#$Q(jwAMvN&FYoE++d^WfF>FmZ^*578!r?ZyN#`T|5WFL14fi6)JO#!fUV3!17YCxtA?3DxK29PWR8ERle2U28UpB(HGgZ&UNq)Dd4<P1QuZc)Qd7)p?#0GSGKNC_9;paO?fDZ{FhEX6<ch(9C>6J82n+64)%?^ufdy(9Ad2uC9RP*||<BbnUat~eWY2aOtgqjIlRf6!()X#GC;6??O07q8oIU9q>SY*mY<D}(Z+o@Ka6x+DNY12VN>uM8N~CHG1}h6)(gfqk$Outx$?WdKv1OqRm?Xb^(^&=oL)3fK=bPOOFCy`}`1N|2>I%~Jkq0Qzaq@&_F;Ic-Y`txE~5d>8`%{rj@nY#NQmY&QG-e!Jc7a=DI<j_h`OG#WiTJlxpW@Or&|zu#yyLJ$=HH<!z$)oNE(R(w9+-rgP*3x~t8v$F$1kilT^dcARDM@L6mtyZtsdpsV$->=bV)M~ZE;n?5bSE*DAg<^AaQ>)bu4h~AC(qJ$Me<~V<?A|M*T7V=4h|9pB3ZyAccZrgz(qy6#q{sk<3T_yd2BgYBsuWg1mB3xWj5P^e0ryO-Z2*P>U_js-6aW(fV#Q=SbeayG8iamE692fJpFrRxv@RwP78CF=@5~$@AGf!+*VNPy2n4lSJu))F=kw)q`RM3qG#V8Og-9e)CX=nNucJ_?nwlCs9uGlKPfrgHhihzX6pO`lIz2Zxmp~vWl}Z+iRZ&q<T3X8I^TXkAAP|s9Bvn;aSS(g36k05nva&KP78_TALZOgI<lNj`Z*Ol}T3UU5z0>K8|Egd(@_OBQYfJ}ph=E>NGEw;J4guIN2Wb$zv&d4gPY!nuT#>^~LY2PRN=(&va^CR9OneP6AYf1q49dYlIqYXZ_D>|y2W@=V3}G>$1?Jsea5|mOo;{nHnORs^fFP);sfk9TO-xKQH#hryzQMu4GiT29^z<l|%7+gha=BbQ9#5muu3o)5HZ~>_iFiC-U0od-jW(OjTU%Q+8f|QB41qwjx3>oZfy2YY(b3VSrX~i1Ar_0ZS}lP<Ad|@`6l!a0i$EYWH#b|Y)`5Y6%*@P&h6b0*_1#koN2Gh6-@jTp-6c*Y3X^-5V;f2f_eMVipTL6(*wp|8JE6(oJq2q~!u7ZxdfbUT1_Ux8xDqoHmjnA5l%Jx>e%dMgu$7m9=fbpb-^tnA+sn(#Qz#T3kH_tHmz0!Tx^yW!JG-Q$WPN?TrKRQR)2B^MO+umY(xppx?%a9&`0>=#)aA>U$z*a>Rn^GINNsKHxpU{9KYy-NDhUL_jT<+vT)8qaF%j<^9*_6v(W9K4oaN<ZtyX*U=FP0Etj5MhkH^#9-QC&Q>2|wyI$dvXuSg^c1Oor<D4X4IT^rS$CM_rTE+<pq0|y+^z{g9!9PE>U{j!)G#alVCb$k&A?io2qmw^l!oCoCKfDCvKkR}Cb(qEF7f6}q^0fC#)vXIcic_+u=aOCFZayT3wk0+DK>gww1>+6X`Vr^~h{QUg2YuB=~v!6V9GCe(=ot<4*SNF{~-z+UH-MDds#bPlSjF&H8R##U)efo52YRYUjQz(@B`uc)`f~BRUNF?I-`ymKoFc>8zB@_w;f}ry9^18Y@5{VQH2IF#kK3_N-4hDmvQ0Rx}d@vkQ*}b=3=~DV+F&pwXuQ3cItR*gou7L0QosdB}NRJWk8M+LlOTj@YH~@Qi4+%`a1n8F}^-B_|;-7TzKg2KmsOgQIXf*2g`^(GA2?Ro0TboEEB9qB%Hk;4qlSrh=$;q;^GCrSQUtiDRa0&|x<EIUm%PlD>X=-Zf=;)Z3m>?2~d3kw5LqjVoD-#nF0)YUJ$G>{@DijL&d_I9d(A?aN!C*#5NA-F=i^ZCrp6=}IJUTjJGMRKb-S7AR?Kv2VMCLbL52y91EG5jaGIdOoI;Ms5h%$9Vl{%`17o#c|xDqcaQ^yoAqsr6~Md~ojh4*2-A(aKC4nY@L(3t`0&$|Ube%m?mu-ok>lgVne1_FWjsPcNf2L}gkx7+D-Mk0}egM*`^Bb&{3e0+TPHcTdy#bOBr0tW{N`dGMJF1OnquN)j4gu~%zH0t$wO(xUY+M3tvjep$h_3rQQ2ZKR(EFzJ}-<A`fUt33kDa*l>#WA(!fb+%y%=$YVZ?L?V-!J}<weMrGPgxv&I@@PV`TLjN+uQSaJn>t0I2=Z!(QG!yg~TUvC=_zJT=6;U@p#tO*34#e{AL{v$M*KN&*$6S-CbQ>H5!d^Ex};WYPA}T#;vWbU@*A9zi%)Y*4EaJj*hmrw)A?v)oS&6z46OgEEan#{C@wt2eG=kYPDK}!C?I9I1Zc+mwRW=?mF^VcWiEtch7O)_ITH~wsnS8%ceCD3hz5z8oj}|W;t*ln%6fpdV^)t>hTAhM;?QD&0sP+504x!x87*d>J7GiyYtXv+qZiI$2)ub&cmZXDC|8B&u<)j*R-KfM@NT7qY;Tj91e$0r`OfhO-@d(uC5A&LZwm}iA20!@6^<k-EI$sLL3f<Kp?~iy4`Lkkw{o9)@(K#42I_B=ElZGlgShghYt=8&}ei=M@Lszm&s&eGMUZI&2w{edcD4_t*x)GuerII$Kx@X%--JK+1XjOTFqoKWilC+O4aFf0|Nv7{rzIG*z5HMgTaxJ5i*%PJUm=mTPqTYnwpx7M&t1Cuui9=QmLJto%QwgR;!iA<F&T7a=BccPKQFFs8niiZ?8-yqfjVBB9TI&3=a=aPfyp^*AEU3c6D`$#bOePB$Y~gdV2JF{kvWK-H8_rA`l2ZpFci6PNUHp8XD^B>o+$y?RNXv*x16tLL?G#yWQR0-P_yS9*>7grBW!AiHV7&r6rTeR8>`lMx#X{k;mid>gsB3ZS{COkx0a5v)#RWcYJ)DL?SINF2*PL?(VKmrz<Znhajl2v5`upHZ(NM&dzRcZ@XNso}L~mm0DF*rO{|QJ3Hlaxzp(kg+jq#kV>UKfBw9pqT>4X>r5syKR;ikQpIN|kw|>~`gLh(sX!o@oSdZ7>2|watybT;b4MnV(P%U#llk=N(^s!vEiEloR8){iq=tqDgTa7Cqvz-6%gV}fa&qu^{Py<t|1b`M!7Ep;q^GA}zka>Fy}i1+`t#2}M<5U?mFkCb+-^68LYbVLbUK~!qo%U5l1L;@Pftf85e9=np-|#qyR)-%@#4h`7cM+}_|RxH*3{HoxNrfB#Y!X+91gd=z1`K-MWIk|INZ&fH*q*zAP^7;1b6S=C6P!blL>`FWo2ctSghmY<47dJ=kxE~yNAJG9zA+QBoYY(f<~ihZf+I|g=8{WEEd<))NnW)3WbuMo=zYT1OmbN^XG5f%6j_s*K9WX@#C+=VzJR^!eB7n-K3W<I}Q&ID=I2fD)rFN(2W~6X6NRQkHe8jG|u~So;-Qd(b3V=)I=te>+0%|NaW(;;`a9T=;$b$&Gz|xPN%b@qr+@AJDpAng)%fWq);f-YBitF|MJT(i;9XU6pGjDeP52vX3NUT!r^cT1Y&1rr=_K(s;WvVm8#WhEEa1rncCai<DJvp-7S$wLZQ&c#>V~o_vh#5*Voqx1OkJ>Fq_TsQ(ddoe(}W@m6eqZ4Gkz1ibkX9bUHj9FA|A*dwY329u|w`@pxlnV~vg9s?{1up}ckLHk~nqC$uq!SWo`+bbfvTQmD(yE4xWOctYFu_AVMzq1LQOBv5T#qef>4hN3XXFz@2{__(&VRxXz>EG)c!{hCA~m6w;Z+3eNT)$#FhJRZ;I^Q~5Ee4lEy+Oe^*+S*zi4mUM5#bU9jRO-ykOjlRe#>NJl%^n{gkAJPh;XophB9Vwrr|Wb&GMOBIAJAwt_4W1r{rxpHHPh46eSLjYDwW6Mxm+%%(}~4m)oQiPX6x_oXR%lcg~I3aMWfN(-QC8<MlzYKR;!DOi|6O(Efx!%PFHI*6biMcrx#aUv$nQAzrbtn=oSbiN|g?gU))b0ZX;6IvrF~O#BW=BI!J>ry9a4QQy6S>PyegRx(-OUB~@=w7}E;9ZR;Sqc@VWaqFat=I06%Y4^*jCcDsFNXUA%_>h=1`$;tTDjYi|t)RaIV*x%n@SXf}Q+3_heH#avkGh?&aOeWLL&W_9F(&=<Am&<CkZf<VI<@o)6iA3UXIILEy&1Q?g0&%%qo6WYoyv$~^MIw>I;V_%c91ce$5;>jDKp>!2tDR1#&*#%>wHyvdsZ_@01OkEhn}f&WffNec?(UJtv$nqBaJnF+YGz?kB!%4mkjAn-JhM2pB!kxXnB3*g*IddXG-q`Wt?brKE!R#-sM`HD$c7jaJ*A6Ex$A9)V1wF=<nLlt{%S)MtB+Rc;e6zA`TU+hz!&@>L6|_$7YM|1(EooY@V5yb2j6lG6FNTrUwJRWFvl^1;jsTW>^lx09fuu(@O~h?;}4rWkrhuwaTr-TjLf+sqs~a*euTIeX|_dbY>^6E<i$?p$yW4_)=1WR^vXu`k|p|yA^ID0^w;JnV2Ykxjh<MICay+>+&(^s%;%7oI20a-%H#AcF7z*Q`nd}<E_Z;-9a!KFau(<uE}g?=z$^~UFAmM|hU3h_jLh=KW|qcdyqZ~hH7%HU%j;>u<g{RtEu3Tvr{2P5i`diRnK{Y)BE(-(3PqY_u~sV4$s{XssUDIU6mo+SGN=?rjnb%5o3t9UPG?zJu^0^NtA-7uY13@7uB~maukCDDY@6mC>zZxbw7aunvuSO+n%#ZrjzeH`&hI#1*<4JUt9SdbW5e_9x~F=>huQEKZuq}m4?M60v)2Nb&7q6t@Ofi6MHfyoL{I9YC-l+8mFP#h=&y9qZwtVN0<bPWxej@{wjiaZ@VC{4XR3?-6Ic8(uK0IV#pkfapHvooQc?U_Me*n5sMNBO3uUEg7<2{(or%U=D#ctzVXmOct`(QvC@#NQRDP?lBCD|Cc0uJGB=#;6n~lWY%g5f!ue|@F^1+MB2YJ{(AgaDV;J!puKStI*K{Y)?x8#-)UX-^XE7}Un+X~CtiptuG%G--7+KVgOi?K1P+EFlVvD}WrwU<=CEQM(=t!^)g<<gpVG_Ji2*9KFGFDq-opqnwp-=dL?=)8J#ZY}0nP3hOT(m!KMzN$bysz5y`FTIZ`{e21MRx##g5&CKYCbOVC16h`tkIBqOXTB)Scu`XO*MF}0>%Ub0<zK6x{T%n~->RPdJNBFZz<%?K%ICkV%=uMC&PNr`KdN}1Se|pDEaxO9=M*{*K<9yIL~<!2x%5R!$&25h@_$>Lf2Jt^<Kq0Yg~;C(AkQHSK0y|IiY)vbS#&<XF!cq@1w`S6yuypQ1!=j3X}Luixy6}zsLL-(ue~U}k&nKWkI6!o-N`Sz^P=ny0t06l%xwhvHlp<Qi_+VOlG}MDw-KdxU`n#`P`C3?w-KnUJk+h+qFXtIH**Va<{)F_U(Z3@_y%$PuX)%0l5_Rz=U4yy?CPKXa^+87U;gT8<{$r@@y90_Uw)PT=&Q^}k24;Anfc(0%=>@Hxc49<`+oY}`)S$tE@t0L&CX7}d-wc*0j+vFWB', 'brand_z85': 'c$~G-K}aKK6u|Mgpux2y5yTinP!cg<#x`FvnJ|uqe9=rTWM(opU_yeLR3S_dR7NzWiISP3WMa~^1oTp<R+k2)(1Tzv+p@B<OM9uZyWl~3@UX4f<5C)AN=;d8Z(Zo0cmMI;ljXm<xw)zR_g?=|ds_Ydqo1ycA71u<{~LJtEB5fE<Iy#GQnjB{?T@bQC)eoXSF$YEYPGAYs~2z8+4C1)JpMWO?T_7Go*H+aAiJmU?w$7UKk0w)v_7`)evxJQ^73+FVd4F^ZI~oc=xuX)?%Ule%%j1e+5y#=r#|LSzmaA6{QMk3s8lMAMkB*8fk1$wD3i(5+}w<!D8n!;%VHR&(P$6^85<i51Oi^Kx4XN$wYAmZaIh>(Gk&uLX}bRoKIHmvJoo`cTiyfrnw0mNl*Y`qEX!wSX9Phg6bh0g_xJac$z-Wi;y6yL)oyKVZEkLUa+}#~<~VM9dpncK<n#IQ@o@w}BuNrQF_+6_v)T6c_EM>|v$Ml-+~D9~Lqmf?p)h`2zDsyKo@_R&)9FH?kRS*Mf*c$ikR*v=m>>vFr!$dAOiWDl^z=+mPsihNm&;Ww76AYjizO0?w6(RZudhd=QMFp#*x0DJ&6xTJ0U=DM(<+sUrfESC005Or1;_EezP{Df)q#P5L?RIk26Z}JI2?}0;}Akgk{E_br_-V+8VrVVxqNhVluoCuR%@N;TKeo?TVygBjYi}5`vpO;TCJ5zg&+t7LEaFdP)M)WM<S6rk<aIG9G{$=JUl$??d>fT3L6_6Zns;j)z%5aV(Bh1GBQ#u7Ket0=H}*BR#r?V)85`*EEWp{0-`7a06320d7dOmp66q+nA7Pj6bdZMPEAei?(TMVbxD$xOeO&Uot>S36U(39B~TO<MUm(ER4PT1WJ^m6$8o7tYI%7%7K?RsbWjwvwzjsoxHvyQPY{G&ub-KjSz203CX?ZCSfx_U&d%m?xp+MO=G}(dLtR{4M59pv06`EwpO0l(pU;QmH~_%yc2g8Z(=>$8ZnwK!E}EwOe*fs`D30SOib4o!nx-g<APAey=Jk46mSq@bcz7598)60a+*h(JSF6?I<KxQz(1Wil<<n<>0;$Cho&'}]}, {'id': 'car_00bbb8ac1279e6f9', 'title': 'Formula E Gen 3 EVO Championship Edition', 'grade': 'A', 'brand': 'FORMULA E', 'model': 'GEN 3 EVO CHAMPIONSHIP EDITION', 'name_rows': 2, 'templates': [{'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8', 'frame_ordinal': 355, 'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-45\\0a5b5257916345909cde55dfa94ed88e\\frame-003.png', 'png_sha256': '3d2be407aa0ccd2ab91aff0f6036b5c55209950ccb81fcccd932403214972964', 'card_index': 1, 'native_job_id': 100006508, 'session_id': '0a5b5257916345909cde55dfa94ed88e', 'card': [454, 225, 399, 198], 'page_cache': 'cache/frame-0355.page.json'}, 'reference_roi': [735, 358, 829, 367], 'outer_roi': [733, 356, 831, 369], 'core_shape': [9, 94, 3], 'core_sha256': 'ed06b2e542372922e0d279d5e3cda309e3c53c1aa89e36699cf33c798060bc44', 'outer_shape': [13, 98, 3], 'outer_sha256': '54237255427ca68e82dd25f409df91a5bbe8401978cd68189a42aa793b3e78ee', 'brand_roi': [734, 338, 784, 349], 'brand_shape': [11, 50, 3], 'brand_sha256': 'db4227d27f6bd72bfa0a5f575fb42e5964ba8de4962bd67f426fc91eb06488e5', 'row_offsets': [[0, 0, 94, 9]], 'parts': {'GEN_3_EVO': [0, 27], 'CHAMPIONSHIP': [27, 70], 'EDITION': [70, 94]}, 'raw_reference_words': ['FORMULA E', 'GEN 3 EVO CHAMFIONSHP EOITION'], 'scope': 'complete label pixels from independently passed old consumer; not current grade owned or native job', 'core_z85': 'c$~%6Yf~Co8VB(2v0q_pCc71}=FQetWvxtVlS;DLnGvGVjTyXPQc<H(qydGj3d$W7T5UkNC>O=%B9{gfq!AEMR8XXWhCbh83&`GHOx3)bfBmYfFXzR1o<7|NfZrgc3aLetfBLlh?eO-45&Z*}{=ul>!HE8kEd9e#{lih+Ll*Log>*D+JsjQY7~bd@Y8in$hP53-+Kyo@jj5qA*S>nUN_(fK{j8=9sG8oYXz!G?pIhE3Xafpbzk=4MpuJJh-pD)qWM93J{#UQ0vsdz6pX|Fn*#o-xcTf1gMPmR(fy-iL$r9@qxqcMv|1j@p64-wf*t>;}ZlS$fVEgKejV`d#=d29AmBHVm&+XFZcDv_x>3j>L$;9BbaE&cH4Cvo@+f9(6Y1Y7C8yGWfdInp^VC!Db=w44ZF{Tkl^VmFjJ%jYl>R-?3{xYa+&6BEBD&=ySAPABq%jI&lT5U8Ml}e>vuh(j|b~z+TRw|YMTvjR-f*@+GP!!c3Nf1P(QfV|A0DyYEPP9^Qg`y~uB<uA$Ns<IXP!x52TRJ_zK2F{EV%gByl|P>Ion}L4`A{MsI?D&*Isa(}OI(J}@)&**KD!FWbD_kgKbG-D&qImJz-cCOmdE0`5PlI(T=-+>zGymlnmJBh9Vf4RCn<k49l~=VJm)(}1!Cusv&%sAJb0QpiX?-vOyDFPj^_d=Y5#F57|UR%*<dUaiswS{+{szq6FG0!xW2y5<MBiyk>Br!AV{Op<Z?NwR2mEh&1Q4Ed=y31YW2av0RW)UXh@|}KA&&1+015hxm?CD%xpG`L?W3?mQJSu062~>FE0y)!dNU83<itEqSxz9BoZEvXMTRZSS+r!l1`@~2nvV8N~My|=eu04gM$OV->*<8_<X+AYHiN}$MLPLt;54ZZYxJeM<S63$8nR%<a9a%fq+;n=J9x1t@i%@zEmnrPEHDi!o$NukH-T+kW#74WHJ(oWOH+KY-|jM;V)mlc)ebsP{`$SH#ax8x3_n8c6>gc%jF^nqW$)Z#p0`1uT(0PQmHf;3@jGQ?RFOmg_kd1j*X3pL?VJ9N~MxWBwAZr<8V0b^#DPTLZQHM+-x?hR4TPvEtN{`cDuvja5|j;08=Z$V9@P$Z*6U%D5_8>P!tskg&YnC!!QVfy1Kf?$H$*MdE#(5mY0`zc6O{*t5hmQ5QN2Ina$>njSU!v$HvBtMkAZe)@U>k1T8Eq*ladBosJ*~pU+=kUpJf0<KyG&>+5Q@I-O46+}u2R^k{W;HJMC#JYJnnx45{3Vc5ryAMJL#P$)!QE+&%+!!Vsrm&@gBHk-qNe)@^Nv?PLI`1ba$K{Y#5C={MPeJT(L1_uXW7=H2Mg;*@kWHJK-13f)Gd_JEbh-$SO2m}@u7N(}A+MO908R_ZiNu^RYo9*%A$8&RYtE;P6D-MSP0AMf}+-~>n?d{3Q$>QQ-e}6xd$+X+;@87@Ya=9v%YH@M#`&OPkd$zy7FBXgSdcDi#QYw}0&iMU)1VJ<!jZ7w+o}PvvXm4+CczAelaL{70bai!gcXzW`ER9BEwpb=6CRW$hHa0f$`TWhzO;=af(9p2Q;|&Bb=OHSQ%KZUsVq(hU@hO$+aO8Msn6<8f>5SgZP5t!DESnAW_WomVh^11m-xNwUve}utySssb0S<>VIXQ_S2$RXQSS<N`9)ci=M8ae;@9*z#Z*OO3XN5xH)YKG3QH@4}&1NqwEF=;Mo6XkQ*{RiP4F-c;E?-?;Jvur905}|um6a8lOlGlIj7H<d#f8CO&}cMtI{o?c=MxhXQmJ%lX-TKkjgF3@D5_Ga5{X2$TGi=vX0v&6a#AjrBM4$LnH&xWhr{9Vcs83&CX+FlOrz2G;ll?E!{iDDf*>}Voy+AN9HRGSf~<q9>%xn_{UB4U1;bJMzWd9fWd5HkN7(77nfU{ENT%BI1Wt!O%&4>`df(_YS3CuYr+F(2l8yeM&x<nT^!z@1)7&OVl0;EdAP~SX9F0cj=jWG~m(S17?RI-45-}Q$wOXxOt+v;p$z*E(wAE_$=g*(LUN4U0FbpS?$#^_27K`O_`PJ1G0O0cSQYw`S1cGcf8;iwCrBWmkaXOtIj|azb6h%EAPaqH|6bgHLd#O|k!?5-T9*IN}iG<Z^U0GT2`~AseGMCF`vstIp8I4AjN~Kn-#c|wdGG%i)ug@0>A4lV7d;88*E`LXYLKS3+#GFJuAzV@K9&Wh8Z~0>O)}G<4$Tpzr$i=MvcsYDMu(tonk@&lG@6V97dn4Grf%R?27>1MAJMqtv8aoE=YjuMB^%}o?|5y4txKeLa|6i@G@xQ2AgCc(k)qGm1Q$(FAlGJsLx~fsxDitqNCuPcC0{bPfdj~cPKzR+s*Fca5oJ;WO61>fUzAWg?fahuO*EHx#fzBkLoq>)7_(KAG69?bm;P(meFKmmf!T', 'outer_z85': 'c$~%5>r+~H8o=@Q+3maCH~V6D+TESqX)Y##lV-MU(q^4BP0}PylZc7Y#sn{@jT()jM^VVCpxjZpC>KS%0E!^W<p2@nE}&c$<$iwu#|{v)?aX$j@AAxN&YW{NFPQH<^FzT0m}oM~-|&CgqpEnhi0NFq*s*xNU0(6id_`-~g|>OjOF8DJc}&|JrcH)vlNPl~v8@tpn*`e;!M2F81TnT*jBT8O8bwfp2-_&cHVL5y0o1_9;`tDMy6D9e^kNcv!GrKTsDTGHOhR}r^qd3Lv!Q2f=*JUvY^aU})v>ToS=gt{i#5zoAJP8s&Cu_z!l$nGo%)J+>S`bQAu1J6G?L6vmz`htuAFO?SG340+U6?S=FSmh70t2>t#idbtujoj6w@NXoMgeYiLtG-n3frAiwH{)7B!a2-~|w#4>gqH6tk4dyx>9gT<CcTo>TOK1J!d*vamlZt7Uyw%eqv{y!5mPs$oD+8JFvrf4?{K$I8Kvt`bjO={fa9&j+bgo@6>F(0adowREm&uA*65L6BCo$SRtp7YI^JOQ{b*j3JcPhA@k1nZ-7Vu#F|nLTr-&+bF;`mHObP-g!O=JwNGF&xM|qHs?jjb9Qls>ex^%8+yuyo|ej#J!Sk)4gFFL{c<hyaxJq0NBh$a(nnW%PksI&E1@XZPo&2d9d%UQL-Oi_VRaE%^^mNpqNuAVsw%Sboi|Dxc?CDLQcYT^CN1NJmT*H$RYOZS(qeVdLiJ$DfV^bB8a^>NR|Lz7`efBaS#@ujw3;ZXCQ2UnN*?zVRriRii`U}K<6d!1pY(CB<lhaPKi?es{m*s@MbUIReSCbJN~LnS-0|^oCX*=?3h8t@pU-Er+45((TrQnXzkf`p)2UP{TN)Ha%U`BasdPGBC=>ty`FuWAntW+c6wT#w`FuW?%cW8&6h)&4$(`NkTVKrJ2wFT5qcddK30gd1i#u%bgiX$naVLPd_pP2V;@Y!%B4%gE;@&qp0tWl8#l3IZ3D`Vg#2K=<_N?wbqhr@#_nUVDZ@rPX-iTq_XSDk*u8_qQGHm-yj$NB)-(=r4?*z7NUb7=$+V)$WA=9?s_||831dyGe*%7cfLl$Rf+Y{E?c3;y~fBTM%o@7d=)6>(_gM))qD%EH-!Z6I|^FyH!gTXMH%?gF0oI<PB@_4+pwYB2$QYbJO3=)Z?R4Nq;#qsemf*=Zof=Z<_nM}Xm4*+nvT;t>86bi-RaG1^JL?W@dx#@Ph^?LpA@NgoLm@19m?}uU7YPE7W91@A7)9KdM){I6Yo6RPXNGmHV<^SMvxn^f)*VoqvO0%`KMWs?*F4w}sf<~h;nM^bqZE$c<AP^iK9VL^=uC6W$g|fcBuGi~f80K&|fk1#xr_apHw70hlg~B&)-fV7eQYe&xfq|KsnYp>S`T2Q+!JyOWQmGUGU@w}iACSGTlt?7*-@ni0aycB1OeP}`2pbz4@p$~+y?gEL?Nll?l}aU(Nh*~(H8s`W-(TJn7>3zww#(&GC=^^Sm&fBV7z~w4rB<so8Vvwop)_W*d1GT^c6L^))w0=atyW8+Q2P7(5d?u@xU#acqod=-jT>sUdVG9*etv#sWre|Dh{a+8fuK+*L?V$;C~R+Um&@fuB9YJM!!SHDGNM!}aX6e<EGCgi)6>%mg`%UQV|sd;$K(0^{#Yz_?b@};$w{x*r`K;vB$Cn5F$6(gzI>@tsVEeRR;R<`@j{^xhr_X0EFzKE-w!`}gc}>93WdUhgTn#}3Mg>x#@<(o$K$td-6E684Gj%Kq44hAyEGat5D3)Q*FSmkghV2xQmITPV=|dWMn<~3yUUfDo133JdE)c=luG6G>(_^dh9)N`k<zHuY5;&tCfnH9I5;@i-rgP^9j&XY!{hNPm8!M1bzoqC%jJ%aj($^`+qZA8uCCH(G^tdo)9E-IPPvlNXcUXZd_JGaWcKv*z%abLyxi2()X>ndxVTtZSy@$8MIaFPe7<6Fv9q&ta%xH>5{1LzSS(gqS=rdwq}OknOo(P(OJ}f*CZw~oTdy~8I6SNEZDSK*nlHpv*UZdFdwTnbM7XBr$A(4%mp2`YC$l+_&4E;=@V?UF;bDD!eSd#{S67!<EXL#Ui;Iila2SSRI-QQk<ByJx4h|0b`uZpoN_TfRilT)=fk-5djEuP5ZlzLr>Cz>EKp>OJSS;4$<mA@Y763r4R!>Y!FqzE7#YMSXzPGn0lgapeJ`RVwbLUQHXD5Tf7#katNF*&SEn2OX%jLS=?o1{lkw_E@MORlBi^UR)#S04yYPGt*zkhIWP^nZhnM^z$FPF>P+S(8VVX@g_u~?~84Gavft!s~tQ@K2dMB{hAf52o<nXPu!>c*Q<`tW}ywve4yy~Ar87AALAZ`x^W>*Wd-aJ4Nx1GH|K)-yOULKoFFz8+<YcXp40F%XP_Kn&zdONFAvV_B=!lF4MDP-wT?hlhv9$H#YfcU3Bt&1RF!<=JdDlgX5KbzxzleBkqVyw|T^Z*Fe7TrQzd==FM?PA82<W3gC~NCW_|zrW95Fvw(bFc@?=9LZ$TX0vHD8ogfca=ElxtzNG;nN0C`e0h1<=kp;5Qa%uDHk;e+URhb0n3ymcjb5)e6bc1{L5)UZx7#@!jzA!Axm@yvg<vSOX)su<Z|zRc@~Xxc3LoY`JOcuW)DWH5Ntxg+t&4QlXCxYNc3I|05M^4PZLd%DcHA1RpIUvTcK^Uwz6uMfMCK|HQak6UmTf<tcfPh|i4IV<ca)8%b4S^HD)-wJe*OJ#^zP$yzL5E)Y+2#w&};$C{Tj6RYdVjn@@OK5Mzd%niv}~O^BCPeMvY0ZngmOSU?vVYQ9z3Vav1dQgID|DSqRhyK}`VM@q?RwQ0W7gya4h5tQ(wngR@R>)&)+xi_Ule$LwdAybPn~7fhbw%M;A^%wCq+%R+oC#QXpFiY!I!6Yn2SZu})aj>XTl?((+-lAX}JYfs_XS9ropp763Ktn@}yzR0RSy5^6r@5Z!&m@XL8hhkfyxN$FG+Djn&2}}6U7CGFGChf7LJ$6)PjUFS>6cS6BVkuoDqmE=0k?d?VI~C2+_i`h_+(01L8_0JA@=bv}&R=-wE8O=Mu6xmIUi1qOTHylcoZzejoV9~9c5vDb{!!)tXQ}GbW2$$ks?${UX{!1RO?75mb!L3^%=lXII<b0oVy%c?!g%K#W3{Y;xmLkkJI~gfXO*yvF0eHhI6qT-T))6szsOm?$X&;9wGdDDuc?i%1)G&KTQ|gpZ^ee2V#Bu*!%d0tmc)2lV*E~GydyE)k(lmEP4}dx@1>^iWv2U5(+^VfgE{2k9P&_RejqbHEJ7X?S*m2#Dw*}6%=&}GdQWV<Gh@9avVJ49R0^!u_|~tcEmwG!&$-BD4uWA@E-)?U8J05>)=$T+|D@UeI%fN1)b`1U?c)*K$8T&Ozp?(MjAHpOKD)*L', 'brand_z85': 'c$}q@?N3@)0LCvb^<JbnY>`17Rk^%)Ksg9pc@wU5p_iAbq4tBercE2o1w}0{f@n?Pj!~6PZPqfRO~$ZW*ClSN>(XWEvc6<nmn_*wlYLpT^!^`9p=r7{*@y0zCnqP*m-EY$!?Nttr%(TWBmVgFua6$?dv|_^AOEJ`d;+gN>AU)?aqAbj@iYAJF}(a3UVa3N58(PwaP3F9b|0?ZhpRupweO#0^&TvI2S2zA^WVbv_aJiz=I+4UH!%A(%<i%*yT8Bx=#6;r@ZsJ24^p*zw&GXsEZ)Y`w{^KMbt|_)<_oZR3#4z=&(A^nGmyFo(l<eB2P}LFQdO{61?f*f@&-uU0P*V}b{$-3qyjE%gZVPcvb9=`{2w^nq_%&cMQ3Z)SX;EV7M-=F+uEXi9+9^H-yuXALZq?OV}5>7H)4JfmSu~@B8s9Ih7kl23<fERf)KX1w_B~&Kp^1tdT|^V3WavNePm?B@AsQbCV@bp*XxfTKQ5Qc#bPnhZ?!oGT3QclfWG}`Cngjf?NlD^QoeQQS<`yBjmvN1@SB<hLUp&!>Tn)vlh&I99R2}b6Y6x6{`ZDR&%27wu13kS?CR<&f*?E|FP%;o3WYOg&N!V;x7(e~X6NVUQ>oO<%#2hj&E;~%VsT|<C7;iW#bTPK_xARDKA&E%zjp0fsZ`QvG&D^I0s)Cc5(<SzM@Kap&GhtiPfrhr!$A;4B9Y9_&Q_~cyWP&^a*;YHif(Rh=JWaS@$v5N?ne2t)!f|N@bEB(VJM1vz1~<X*3r??-`~$Lj8dsgCX+)$LmrQ3eSN*Xy*(0%?Ck7BB9TBKP%4$KT)CpvYH6Ad27?lb<iv>+Cr_T#YPHd5w70jnVTI#(B9YkM-VTLAJRYwhfMMA3@-j)10)gN~`LfmW@^ZOcP9~EB0|S1)e`aPzB9Z8HI)-6XDpjFSs8*|$N+p}k3WdUOILt82Qk_gDv$eJL-&PzBha|~FA`y$lQmGV*qA#pUrBb<Eo|>AH%jK_IC6med`FX3=s!%8>ii$>~QmM43r-xw}9LHByRu&f*H#RoL$H#d*9!=AYC)U>1CMPEwR^f1XXlO_(m5$bFSV0JRJRYCV9~&FX<#OS0xLhua#p1?*7=~TCbcv>ElgT6$3SYO1Mxzu(Aqc|da!HcRWHN5Idt_u}X=zEJP{iYLilQbaCKeVJnwy(xnx34TBnaZzv11fPZEkL=RH}35&V|Eax7*zqO|4dEGMP{)1OQMfl@~8wtkr78VsUqO*XeXN=0Z`FVVJS8F|AhH+S>Yx6_?8$9v-$>EC_;dI2@Hqb^iSMNFATgClZN9M@P+Ov(acgd-iNwTU#&~^m@Gq4<5uY3;;mWv`i**I2_Z{(~(GIYHA7qAd|^vXJ_N__^DH;1_uWxCME_42fMnuPM<#Q@pv!{LlA_|=g-Z}C6mcletV@->8)e8+X;eb-23|aTrQW-=kt2K1VI=K28Y8z5QNEOa=Bb4lgZ(5*lad~!O+{=Yc`wRZnx2Bv{)>S={z2f(P-?}8?@#D4dKB}t|K}^4$Q5cdf^dun+m?I=@TAN3uJh+9PcpLGz5v8Tx}{Skl_Nk@*nAB4p;'}, {'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8', 'frame_ordinal': 357, 'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-45\\0a5b5257916345909cde55dfa94ed88e\\frame-005.png', 'png_sha256': '17085f41085160cf020c53800d31415c442a618d72581215a899e2f9e2392017', 'card_index': 1, 'native_job_id': 100006546, 'session_id': '0a5b5257916345909cde55dfa94ed88e', 'card': [125, 225, 399, 198], 'page_cache': 'cache/frame-0357.page.json'}, 'reference_roi': [406, 358, 500, 368], 'outer_roi': [404, 356, 502, 370], 'core_shape': [10, 94, 3], 'core_sha256': 'e4178998e216cc4f450de7c32b341b3074052b70e10d4503cbfce148e2d6e672', 'outer_shape': [14, 98, 3], 'outer_sha256': 'dfa123937626276d785710add03c0791e643acd4237709c326c07fd500ffb3bc', 'brand_roi': [405, 339, 456, 350], 'brand_shape': [11, 51, 3], 'brand_sha256': 'ee9b2734b06b659d0fd31ebbfc950f87ab9ab65057725d7ccf0a1b05435d3da4', 'row_offsets': [[0, 0, 94, 10]], 'parts': {'GEN_3_EVO': [0, 27], 'CHAMPIONSHIP': [27, 70], 'EDITION': [70, 94]}, 'raw_reference_words': ['FORMULA E', 'GEN 3EW CHAMPIONSHIP EOITON'], 'scope': 'complete label pixels from independently passed old consumer; not current grade owned or native job', 'core_z85': 'c$~%6+ix1#9S86~r2jyr?IvmyR@;YtNmZ$86{(fdY)IlXiHVcgNh&9HeTgwKHW=RkbH5l2!z~_@F%S$h+;0Qez;GRW!Nb7Jod2T&(x|%+Rp0ijkIuvIoH;skH0KNezf9zZ`CD@b*Iq)`U)Zis+OEH{Uwdi$?WFC-l<mgU{=lU5=A`B3l;y@N%gxC>-h`R=!hG|&>E;XL&F2Q*vk^V-nT|K1<Be;1<C=k|>MzDsJi*Y@UEY&j-s4@~qg~$EF7J`@y8-#Y*nfGr^WDRp@5kidKT=%(apPBi68%CO1M25p4N`a{3)~eWcRqOUh(FyCd+&<9KMov@+IwR7-rC`htB3p*m@k6)9}eyfe7q;}+!J~DA~#>;;x9Y-%P#(slP?@vatuLyA;e#X_(D5>$<AN2^B3&=`Jn~d&^~{D|Nh(n{|hUB&iY_}|KXzT{@niGrcI-D_WON`qG+0CS(c)xZnxX-_i37D7>1^4j^h9T48x4-0055TXqu)dsyEE&snH}9MKKHm0AN|R+wG3VjHc>#yDZE0dcDz@i>q#?)J&W-(Hs#kHn1FlW{C)1ix(U5LOqtRVL2j#R};lXBv*|W{!`3WA~_;?(nu8RsncdGUrQ7l(Hs%WSJ89{%a&8cMtV@MVwrM$(3a5jDV8ZE3bi<1jpi!h)JZg3N#tt@yc)|^BI!~*M<fgN*svJKtC^E#`lLB}g=jRova({aSZcMJOeRw(6yb2#Y&J)uQJc+1k|fKri9}*^a}!0;e!owWq|s>H*w}z!*x_)To}NmjQorB7va%u;i<8MD0H9nhZ*Ol)BoYKcAPB;7T&-5uYBdBw*4NjI#Ug?rJ3Bka$Hx+hB$-UgWU{5DC7n(ei9~!ppVR3Si^VFHDv?O&bh^)<KL>-sgM$N!M50ou3WY)@lj(Fi2!h}^ZZ?|_4-e<(=eM@DTCG;E*Fz9wZEelx^R2C|EiNu@Y;0t+*+3uwLD1CHl-X>?aU8=i2!htu*1TSCKA*SQZ1H$J7z}>>uqlc<IyyoS#N+Yg^ZE7l^@D?hP$)D$K0aD4K@c=eXEGU=%LPGDyWJ)TLMoLyoz8qdFO^D<kB@~yq0{M9C=@c842EHj<C4jwMx*h1y*{5$EEYo$G&wn$OeW1{^TUS^eLkPjXcP*C5Cpw`{o3dAt*)+)x*QJ2&d!d-VsX3O)6>&14Bx(e`}OPBR;zVu7>~yjkH;Yh3Wvj6TU((}Xnua)<#MUj>NjuR;5bfE)W?q>O(s)1ogNz-)9dw{o11pK-Dot$<B2zK-bACZTrOuY7+fw_GMQAX)d+I*^5xXV#-_<^<~YC(P6@cWy7K$|E|*Iv6h<Nufj}@fH;1C=?Ck8!%*@2Z1VIoC!?fFNo6V-tXwJ^gs@3Y!($c$k?*f5<)oT4TOdt@j*=#zU&g=DZ9G6O^>~?##T0K2Iot>S1{`~oa2M-Vgk;!BNfdGbKi^ZZI#$YgvcF$-u&d<+#Jf7|CZ3u!;6rGuw@%#OE?%d(?`9`DBZnwXE`&J|pg~Q>6g$02?@UOYKP$;ypu;6mJluG5w%1WtJy1JqaM&r0Z;C6fd@%V|`^HHtV?OFEqMsuN9T3i$sPfl^Xpw{XS;7^TaTcy^bXjHr^ef(rxrP22o&>P$tpxf;t2%^{PwOVa5nG}n~R;%^s=t!kfNu|=KPoGw+Rhp*5;jmt>cRHQzcDr7$%jI&1!%-|2Q>m0lBr26kqZ6^Zx*7}yIgZQaa!RFgb8~Zle_x}~#N+V~A3nI<?q|=Qjg5`%?(Uk+W*COmYW49j3WWm0FplFe4Abd!7K=rtQoVowJ{%59B$D^<-*0bk+wFF%)oL=Cd_G?&96mcg-?LaE(b($R+M)N;#{;-?)nyoP+36m@h*rOcMv{VwSIa9h(dwqd?bDf@DV$hbmL;;4XsV<(y46Ov!Fsr<wED5ULg$?L=koHpmS_W_4Y=VwlTN3_VzI~LIXgR($z)Qg6vMDkC{!#KVHm!+xL{c}7K_PbvQQ}0>-8=#FJTy#%jFn`wOTEc$<%JQ8;yoer!yD~1VI1*NRosg$Y?ZXv)OPsOb~?E>&;{`7={r95ekJ+6eUTr+wE3{iAJL&Ndf=}f=H!O!C+9SRC>MMN~Lmqd>jgeB9TZcmC|ap4u_*!t(GelilXC*RE4M=`2*R)DPF3a^#DnOdZ+L5V{gS<I{5Rl*8WtqJ*~ByGmWj!IcxD^+J3CeTx_MzXMN?zd*NHlrYBH(7QJ|WSibMb-Q7<w=D<Q0bb1Wc|G#tx*e@8C9_le{k7fHT*Jn9~<5+I+9~=J4{#Upmb~v8l2G4%gW7(hjN$=0l4A&j%^to1#YtUSY;_xdjeZ^syobM8NF2NoNR4uU80xNZ}R0lJ4AgF;y1h`)Te<^`Km%$$k;P(Z<D}oyZaJ>M&#RtC0gPm~UD>+(FpanTvl%qujHlU0YmBV&7QdCDzw6POi{M3*r?WM~5nTj)4Jt)+UN{wTJjMvX|<YncOYEg8j$Mo639X8mfp9e4;M>FhYk0GgE<$}t$JMqRjRyzw-$sj=n$}NAnbyRNo%B?_!{7ejrp(=^h+L2m2RzFKL&Qs0vbn_z9x=gn&Gp$aB?4-#~taTM@QE0OpXm&p}yRIf}Y4$YDo}B1QD*fe3f3CtzSD2R-=0S=1`zia^6ZQ`$+^rMt2b}vI4zA(g+Z^~!X5gC)_;m*S8)vSpt^', 'outer_z85': 'c$~%7`Ewfg-3RcW>$bl=GtVTBk7n8?j$%<;;Hlej+~%12N$Vs{l*Gi68(T=Wb+tYep%Z}wLKh$qw?MFfkXC3pECI_6;*t;xk^r5YyZe7Uv!JR?r!(zO?Pp%|nc2^NcW384dtn&<A1(~Xb0?)4Q|!Y*h}6B<@O<goGvhD*Vjy+t2%Wm?-MWS|UD}2&&8cn;xqE@!xj^nzlRMN6?JCOSdCFsDm4f_KL1~knYL${(WfYo(LYt$s%u!m;h$t;W%A;Az!&%C=Re!2=0p)>!(kvi12^yODZ+|)Qzjv5Fygl%P+XLrr_no`lkNw9}!f_nMu$_a#<Z|TZb0eu!SKp~4bpfO<EvZ9GYS&)x1RA=kI<*a*8gd7b3At0<(5WVOs>mHGa=WsDpddd{P}&rfHaU^ZlWHujVggM}gwrBA)heXWgs1sblezIXf*TJ6H=6l1<R(73nMY~jz4bZwe?A=k(e1u-w|dXrqW@P?IxF5v^!?uD`lkTtiH6j!A$4l&pK7kPYZ^K<4IK-Fb~U-3NT#7vMQ)#`v?(c1l;p<>@)J4vv5eAMBc-%TC~Xo-OD&u^$|KRKmTEq<zq@}P%u<?XDG#dQJm3+U|4!4)ji#AjHuHY@fKU2*;`|-PkKd!8`*rVsH>I6}!W<NPz_oqFf*MCmjjYv1mgy^&>1)DDt>0sT_r_Mf9$ld_K`H~Jjx66JEZt)m?=g&2#v+wrpbqP)!v^Z0o;p-DsH*~~LjZLcpblxNgIa38mfEMK(yRJ3RSQ)5!Z*DH>M1p~SACzp(A2N_rg!0w&lGR`ZurOFPpMok=kxhuv52B*KA$fX3gvRSSS(g5m141oRhL#OmD-$m!(dpkSj^}1rE1lVs+}aC&sQoH;^9KkLZMJwQ#)0mP(V?%R4Uch9G(<Hi9O%uo->Si<GXMeac&^4NZK3U^~QEQ(KH-JT#=M7zUvC7ys^IyH<GR};@{l$#diW*d!A_87vFV<5l=Mb3?|@>?Ld4tNX%1kXxmHlgfqAWhZ4S6+8ar^!%0VA)4h@OMbo}W%CnJl1ry#d;*afkszYxi724bjZtjiAUXi{WKT8QkQMcR8WHMDMRXUyKa=Cmy-{Ej5l}fkUt<h+**({2pKA&%La?<H^mdoXAHY=CQCnhF95Y*{(TU%Qk4##S>GMP*ki{<zGaU9>?-kzSGX0zE41OWgLi9|#qQ97N5AZUDiJRXlj5HvG0v%bF0X0!c%KbOlL92}HLBrccBVzKD;dKQZ%6bgMlpF|>g_3G8y+S>B+GMmj73Wc#)EEEbIA0I;y6p2KXO6AJR3Y|`$nwrXFGNn=pf}pXnF^k1AHa6DZ-#;-iv9YmXv)KRu=;-KBDwUB)1cqS%0LI3~OeRw_8r5htUaxm;ZLJo|;Yo2??Kn#*pU<1kW(b0eMq@M@9UmWGUS77_?JX@WwJS#uq*yG5LLq~}002NPmqQSQ!{O-l`e-!D;c(X1*N29N^m;v?&*yTvAP8a@=J)&O=H^T$lf`0Tu~+~Aw70kW{eGoV+0@izu~_7C`Owf1003QGT^5UFbab?~OQ+M#%*?1%s>Q{{XV0F2Ab9ug-L9@KwOTz@Eu+!s^?CsSa5x-OQ&V=kold743<i-%)ZN`3iA3`G{L<2rLZJu-gU!v&QmJ%ua#E|+%H;~L*Vo<M?RI;@;jm05GZ+khzh5L0L6G_B(~gOWNrh60VK`cKbW%D?>Ez_ZYPA{+hM}P$m&-+?(RzD(ola*@PtVJjFWcJM5Co}ID!E)vqtVRG&F$~+r&6iG!NC_VUf66lwOYMeEt}1z(P$(RiOFQbFf0%VXtml@Dz&w>)zj1S`0?ZW_wPdx#N~2nG#UtkDwRr9EtyPKOHwYE)9G}h(KtOl4FG`C>3sR}rPXR}Y;2@bsdBkotJOY#{+z*JI2?|?zCId__FZqU-EQye>oXV(0)c?ZWF``clastmE^ndH78i|w`u5?XaY-bS%&Qipa%C)@=<gqjZ*D~*F_Boh46g3(<%A-!)9Gf7a=v}oBAk<!DtM_(D3<ZFlnR9c1VK`%R4f+z{eBjUrB<uWX0uQz<Zw8T9z9B>QpIA?;c!T$QoUZE%jI@<c6dCVPN$2<<AFec!C)j3iP}>$Iy$<xwuWI?I2;xT1e24K3kwT#b8}v=cVuK_adEM=wY9mqd3JVIsZ@d>C=!X*tHtN@VHn0R42EHeM50oughJuKz<|TyV6)i+0|V33(^{=otyU`(3X8>JcR2PB4(3%Vm)kQsHnw6~U0Mc@PYRU^eso+|1|hL@-s$qw+B%1sT*m06ZqXu9=mQa?f0*mrNV)?Fk$h1kUzDj=CIxCM9OX;&ZGRpf9v34yoRGy6nbVsJtG<_l!61vpG8&Eh`}<rjm&4(}Fl@Km<MB8Mf`^BPD2jSK9xj(_x7$ml($Uco2!cEw4~F4PCZkX&a=F~@?yf{4k;!BTg5Wrw&1L}rkjv#88ygOX13?gz$rK8OU>HUa#BR4coz84FTPPHg)pEPt*=!caaRfmEfxz0@nm`~hnM}!Ka(#W>ZnwK!u0S9l7K?Q{T`HB@PA2pDqSqHlB5AYLwh`NkB$E3jJX^$fj>`rs{G2r<0bdP^wT~Fn&%|0~Xm{#WSRFrnrd=0=4yOVKJ(lfn=N<14D;@&D9_QiXmF;hI;jb2g{b9Us<5c>%n9G-sOO<^2-%=o;rz&W%s#HNsC|X9bGKy6&48@4=;lKRHz^c&d`U*xId!~e<-}k+}|DagG3RTBtEK|aEi&!F$MNY8b2?ifwmLuGFgwJPjVFsVd;LII-a0h?6gVWOZ0|fsjiT^%<f4q%<6vJ=Ea7r9+h~cCdel<d<i{f>0{M{Hn3vcqA@fk<#49^+kJ7YX&oac=5VS>OF7gYPKD=u<xianbW@0QG$m=A0(gp&GjYB`oRCwAA7tas-ioIOe&<um!>aj8;9Q6h?eQg{W!iWT&zRLSN`$-{g!ckJCgfYbZ-RCW!?+O{*+?TmRlW7*EwlG#@XF|?<$a60Eo=R7<6zTJbs-a&BhFqAn8W{yIc<52cEm_7DnPCS{sbFX0AE3EDn40}b@UTJQx#6!yLWO+DQ?oC#nB`Z&pmHUaxms{v(o9G9d*!!E<tq68Kg4ajzt6}`z5TP!Fza7Hg+91@8gYR&b-)1jgA%Iud#AaR1I9SI4>&92=xGV2+SFRFF^%Ex2r0Lq!YQr>ig9qIdnBNmw-WOZ{Prml)y!~qp+zhyAi{1{<{{jlpEgK_iQI0b{<=PZ@5(3XQ&%MQkH<|Vr-5UPOYVau-XkGF@T=X>S-S+_3S6bKS3-G5Z$K83yALi|Un77|m+CNd+Kbg0GI`1H;2%o8(e^fcYP{E(8oP>Gj7b@o$YPeAiH>zBXD%TfE*JpCqCvw;CW$rst*N0Nq2Xn69h+MaX@UI1~n*tYw2Va|UlcwEQC*4=L?knT&w>X|R*`CXz-pixjOQYUPEbk?j=Mu|vk?Fq3bf0G|z0NSc&M=;57|)L^ogZ0xW5jrYuykQ$`N9Zzfl0W?1TT&(Ut)rnSm5Q+mCIu*Z?a84Wv~2<v+@?#^v=X;{WNr)XQl|OH)n0PL~FOj>mNw$AIa=@6poLT@W)E$$4dB)!ugTR@ms0=J@NXlM6YfLY?N6WSzv1rSg-S~*Z9_J0_!jMR?>{6{>-$wej2JFO_@o=rlo$0n3JmNr>Z8Q`YDL$ljiyfsD8qHm1}u-+)~Fezr%*Eu%Wj{p`Wv$pEIGKjX*ygS$&gX`pNL><ss<O!0M%b=wcsqfeyXV3%&jw;kEBpU+aOYR$qI$`r3=t{|B7MiMa', 'brand_z85': 'c$}@$+fy1>0LO7amW!12f?z~J2<*yob+bocHXsX>#5i79B$sVuNHvpaP}sr<E<`j@ld7XWR2@>=s5FEoGkxkyAAD%?kUt{t`+szl)?}tLooT1P`OZF^r_Y={JkNjp`0>Ms5AXl|-o1PO>*??1*S~qb{YAg<)>L?7Ex)xczp-*ZV~cgHP(S~^#tJp8@CwVn!WMqQ@>MK<f)$Rj!V$LcBbGbFvWM6=hZuW^vEQGSd4aJn?8O?-^OZ_ve0)6cUw73XK!~fb&D)H6V2c;FdSJ{0_noEuGxw*^fxiNuLVyw>E^5O=m%m=+d46eWsk^&dCX-n#mS{9OGBSc;m|Cs&`~Abi!{Kn)U@)||x4Yf$v9Yn?;bEuK+0xQtwOWJ0ph~4uDwS6V06bo0Yn!%5k78CxCbzr#&8S7Cxzv9J$iGmE#1f%c(j<}EoUTDC)X{nA`~(t;A-JvGLtY&k9-+ct_UH|eOfFSvdna-{&lihDwOS295W_GB2M04VGXz24I9{z*bGh8w+S=sgB#NRO$E~ca6bglGHfuJUr>3Ur^}5&V)#-HG+uOUly9R?H5{W!~_)wuxa2z)^H3a}zTU+bw>=X)x0)ap-mv3xrRIAlUBq9=t1m{B#WPN>oadGkP-Ma{aKoBHp)#zi{3z$SAiN#{cWU{TTO)i)Fe7;((W;7ZZhRI|ycDp^DPLm`_5JWbc#c@25NE{s<B@zh$!2bUJ=H{lsV7PYeS_4)pmG0la-+*;>bqR$+kx10p*?D+)ST2{7$)rM|Xuwbu&E;}-yIm%eH8nK}1cJZACMPHB_4?DNPi;0^C=@zAKJMt~h(@C<%Q_s6a=BcoRQC7xbGe*eub-HhSY2J^I4+e+J$v?y<G6o@Nu^Ss&-eWK^Jp}hPN#c&doN&HTU)!kyQx&Fr>93K6iQk&`sg>G!*1QWwY<C>3WYQpO&}0BIXTg2G_hE$0b5vDn46nhSy@RW5-<$YG|jSXsZ`qA+skA!*=)7}o1LA7VfgXm$J5i(0D$%Nb*)w_5{Y0KP9~G3QYjvfmr5lZ#~c3_MbUD(%rFc9K&e!o-B^oSKhAy*qiLF97@15a7K;G@wOTD03_g1FXl7={YPHVK&kqa?L?V$?Dy7%!X_`(ZlRlp>9*>WVjIb=L)9EORT3T8nNpfRj<IbHs1VQZV>;!{Bi^XEI*`7Rkvc0{%xw*Nww>LUE3PDf<#&O(@8#gQ#OKWSZNF+Lgjb$!iVzHPcNs6K%2oef~TCFyp&!<wUbUHmaIH=WX$H&JJ1TmRRG))_gMxW0Y4u=&AMRRkr)9IvXTBTB<D9W<z?Cfmgl1(O4KA)ePn`0Oz5D476cMrobqtO_RMk$JtN~HpUpu4;K!Gj0sbo$fdZ&CM-&htFKv$Ny(`yCF4+wJyvJdX3ZT&}^v!Ryzrhr?k2K!1OK<K^QxPLd=5z~k|Fy<Vr&>2Npz03=DeTrM2PL!r>n&=5sY{rz~K-DLqjWPmbV@poZFmlY^``V?A3ZFZ^6E`=76UoyeEKAqi-4g}1Ezr*BIXw5J}T)ti8dH(eD^ySN!FaGaUDwUn@4yKD+y%R-4ylA}18E$gM+nh1JXq@=G!dbC`F_u4X!Ti;dBlp7}GsOn%'}]}]
for _label_config in _BOUND_REMAINING_LABELS:
    for _label_template in _label_config["templates"]:
        for _label_part in ("core", "outer", "brand"):
            _label_bytes = zlib.decompress(base64.b85decode(_label_template[_label_part+"_z85"]))
            assert hashlib.sha256(_label_bytes).hexdigest() == _label_template[_label_part+"_sha256"]
            _label_template[_label_part+"_pixels"] = np.frombuffer(_label_bytes, dtype=np.uint8).reshape(_label_template[_label_part+"_shape"])

def _remaining_complete_label_image_identity(frame, names, box, catalog, grade, *, review_small_label=False):
    """Reuse complete model-image evidence; raw OCR is only an unchanged cue."""
    ordered=sorted(names,key=lambda w:(w['box'][1],w['box'][0]))
    if (grade.get('source') in (None,'none') or grade.get('source_conflict')
            or grade.get('value') not in ('C','A')):
        return None,None
    for cfg in _BOUND_REMAINING_LABELS:
        if grade['value']!=cfg['grade'] or len(ordered)!=cfg['name_rows']:
            continue
        brand,models=ordered[0],ordered[1:]
        if not all(_trusted(w,.7)for w in ordered):
            continue
        prefix=_key(cfg['brand']);raw_brand=_key(brand['text'])
        if (len(raw_brand)!=len(prefix)
                or sum(a!=b for a,b in zip(raw_brand,prefix))>(1 if cfg['grade']=='C' else 0)
                or (cfg['grade']=='A' and not _trusted(brand,.9))):
            continue
        if any(raw_brand==_key(' '.join(str(v['title']).split()[:n])) and raw_brand!=prefix
               for v in catalog for n in range(1,len(str(v['title']).split()))):
            continue
        cue=_key(models[-1]['text'])
        stem='hellcat' if cfg['grade']=='C' else 'gen'
        if len(cue)<=len(stem) or sum(a!=b for a,b in zip(cue[:len(stem)],stem))>(0 if cfg['grade']=='C' else 1):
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
        for reference in cfg['templates']:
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
            if cfg['grade']=='C':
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
            # Charger uses one complete two-line image. Formula E also
            # requires each of its separately calibrated version regions.
            if not (score >= .9 and all(value >= .9 for value in parts.values())):
                if (not review_small_label or cfg['grade'] != 'A' or prefix != 'formulae'
                        or '2' in raw_model or 'evo' not in raw_model and 'evg' not in raw_model
                        or 'champ' not in raw_model):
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
        image_brand = _observe_dodge_logo(frame, box)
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
