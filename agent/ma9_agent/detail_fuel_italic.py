"""Shared pixel-slant verifier for italic-slash fuel fractions on car detail screens.

Used by both ``engine/mp_pages.py`` (Multiplayer & Gateway) and ``daily_events.py``
(Daily/Hunt detail checks) when Y700 16:10 OCR reads ``7/7`` or ``7/8`` as ``717``/``718``.
Searches strictly inside ``FUEL_READ_ROI`` (below the ``16分39秒后补充`` regen timer caption)
and requires: white numerator, right-slanted non-red ``/``, bright yellow/white denominator,
lit yellow or white fuel can, zero risk/price words, and exact agreement from a fresh local crop.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence

from .screen_evidence import Evidence, center, compact, confidence, merged
from .screen_risk import PRICE_OR_CONFIRMATION, risk_words
from .viewport import layout_of_frame

# Tight numeric-only crop avoiding the left yellow fuel can (x<=501) and upper pink regen caption.
_ITALIC_RECHECK_ROI: tuple[int, int, int, int] = (502, 634, 108, 54)
_TIMER_RE = re.compile(r"小时|分|秒|补充")


def fuel_crops(layout):
    """Two independent numeric crops. Wide multiplayer scales the footer horizontally."""
    from .mp_classic_screen import FUEL_READ_ROI

    x, y, w, h = _ITALIC_RECHECK_ROI
    if layout.is_ultrawide:
        areas = ((x-12, y-4, w+2, h+2), (x-8, y, w-2, h))
        return tuple(layout.roi_xywh_to_canvas(area, "stretch", v_anchor="bottom") for area in areas)
    return tuple(layout.roi_xywh_to_canvas(area, "center", v_anchor="bottom")
                 for area in (FUEL_READ_ROI, (x-1, y+1, w, h+2)))


def verified_fuel_crops(frame, layout, read_roi, prior):
    """A weak crop needs both a strong explicit fraction and independent glyph evidence."""
    from .fuel_ocr import fuel_pair

    found = []
    cur = None
    for roi in fuel_crops(layout):
        local = list(read_roi(roi) or ())
        if risk_words(local) or PRICE_OR_CONFIRMATION.search(merged(local)):
            return []
        if not local:
            continue
        digits = [r for r in local if re.search(r"\d", compact(r.get("text")))]
        if len(digits) != 1 or any(fuel_pair(r.get("text"))[0] == 0 for r in local if r is not digits[0]):
            return []
        word = digits[0]
        pt = center(word.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        left, top, width, height = roi
        if not pt or not (left <= pt[0] < left+width and top <= pt[1] < top+height):
            return []
        text = compact(word.get("text"))
        cur, cap = fuel_pair(text)
        if cur is None or not cap or prior and not re.fullmatch(fr"{cur}[0-9]?{cap}", prior[0]):
            return []
        if found and ((cur, cap) != found[0][0] or max(abs(a-b) for a, b in zip(pt, found[0][1])) > 8):
            return []
        found.append(((cur, cap), pt, word))
    if len(found) == 2 and all(confidence(w) >= .90 for _, _, w in found):
        return [found[-1][2]]
    # The detector sometimes includes the can, or renders the slash as a digit.
    # Never infer a count from the refill banner, button or a lit can alone.
    if not found or not cur or any(confidence(w) < .80 for _, _, w in found):
        return []
    best = max((w for _, _, w in found), key=confidence)
    if len(found) == 1 and (not prior or not re.fullmatch(fr"{cur}[0-9]{cap}", prior[0])):
        return []
    if confidence(best) >= .95 and detail_fuel_glyph_proof(frame, *best["box"]):
        return [best]
    return []


def _recheck_italic_crop(
    read_roi: Callable[[tuple[int, int, int, int]], list],
    rois: Sequence[tuple[int, int, int, int]],
    pair: tuple[int, int],
    parse_fn: Callable[[str], tuple[tuple[int, int] | None, bool]],
) -> bool:
    """Confirm italic fuel on oil-can-free ``_ITALIC_RECHECK_ROI`` first, then fallback ROI."""
    for crop_roi in rois:
        local = list(read_roi(crop_roi) or ())
        if risk_words(local) or PRICE_OR_CONFIRMATION.search(" ".join(str(r.get("text", "")) for r in local)):
            return False
        loc_nums = [
            r for r in local
            if re.search(r"\d", compact(r.get("text"))) and not _TIMER_RE.search(compact(r.get("text")))
        ]
        if len(loc_nums) != 1 or float(loc_nums[0].get("confidence", 0.0)) < 0.85:
            continue
        loc_pair, _ = parse_fn(compact(loc_nums[0].get("text")))
        if loc_pair == pair:
            return True
        if loc_pair is not None:
            return False
    return False


def detail_fuel_glyph_proof(frame, bx: int, by: int, bw: int, bh: int) -> bool:
    """Verify white numerator, non-red right-slanted `/`, white/yellow denominator, and lit can."""
    import cv2
    import numpy as np

    fh_img, fw_img = frame.shape[:2]
    x0 = max(0, bx - 1)
    patch = frame[max(0, by - 4):min(fh_img, by + bh + 4), x0:min(fw_img, bx + bw + 4)]
    if patch.size == 0:
        return False
    bright = (patch.max(axis=2) >= 140).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(bright)
    comps = sorted((int(x), int(y), int(w), int(h)) for x, y, w, h, a in stats[1:] if h >= 10 and a >= 14)
    # Ignore a thin left-border yellow fuel-can edge clipped into the tight OCR box (e.g. x=0, w<=5).
    while len(comps) > 3 and comps[0][0] <= 1 and comps[0][2] <= 5:
        comps.pop(0)
    # A merged white can is taller than the numerals and separated by a clear gap.
    if len(comps) == 4:
        x, _, w, h = comps[0]
        if h > 1.25*max(c[3] for c in comps[1:]) and comps[1][0]-x-w >= .25*h:
            comps.pop(0)
    if len(comps) < 3:
        return False

    def _mean_bgr(comp: tuple[int, int, int, int]) -> tuple[float, float, float]:
        cx, cy, cw, ch = comp
        pix = patch[cy:cy + ch, cx:cx + cw][bright[cy:cy + ch, cx:cx + cw] > 0]
        return tuple(float(v) for v in pix.mean(axis=0))

    # 1) Left numerator must be bright white (never red empty-tank text).
    lb, lg, lr = _mean_bgr(comps[0])
    if not (lr >= 165 and lg >= 165 and lb >= 150):
        return False
    # 2) Right denominator must be bright yellow/gold or white (never red).
    rb, rg, rr = _mean_bgr(comps[-1])
    if not (rr >= 165 and rg >= 145):
        return False
    # 3) Inner slash must be white/yellow and right-slanted (top_x - bot_x >= 3.0px).
    has_slash = False
    for cx, cy, cw, ch in comps[1:-1]:
        sb, sg, sr = _mean_bgr((cx, cy, cw, ch))
        if not (sr >= 165 and sg >= 145):
            continue
        ys, xs = np.where(bright[cy:cy + ch, cx:cx + cw] > 0)
        tm, bm = ys < ch * 0.35, ys > ch * 0.65
        if tm.any() and bm.any() and float(xs[tm].mean() - xs[bm].mean()) >= 3.0:
            has_slash = True
            break
    if not has_slash:
        return False
    digit = x0 + comps[0][0]
    can = frame[max(0, by-4):min(fh_img, by+bh+4), max(0, digit-46):max(0, digit-4)]
    if not can.size:
        return False
    yellow = (can[:, :, 2] >= 170) & (can[:, :, 1] >= 150) & (can[:, :, 0] <= 90)
    white = (can.min(axis=2) >= 170).astype(np.uint8)
    if yellow.mean() >= .15:
        return True
    blobs = cv2.connectedComponentsWithStats(white)[2]
    return any(.5 < w/h < .95 and h >= comps[0][3] and .45 < area/(w*h) < .92
               for _, _, w, h, area in blobs[1:] if area >= .15*white.size)


def detail_italic_fuel_rows(
    frame,
    rows: Sequence[Mapping[str, Any]],
    seen,
    read_roi: Callable[[tuple[int, int, int, int]], list] | None,
    *,
    pulse: bool = False,
) -> list[dict]:
    """Verify an italic-slash fuel fraction (e.g. ``7/8`` OCR'd as ``718``) via pixel slant + local crop."""
    from .engine.car_picker.card_reader import _parse_fuel_detail
    from .mp_classic_screen import FUEL_READ_ROI

    btn = (seen.play_button_text or "").strip().upper()
    if (read_roi is None or frame is None or seen.blocked_reason or seen.fuel_cur is not None
            or seen.touchdrive_on is None or not (seen.play_button_lit or pulse)
            or btn not in ("开始", "开始比赛", "PLAY")
            or risk_words(rows) or PRICE_OR_CONFIRMATION.search(merged(rows))):
        return []
    layout = layout_of_frame(frame)
    roi = layout.roi_xywh_to_canvas(FUEL_READ_ROI, "stretch" if layout.is_ultrawide else "center", v_anchor="bottom")
    rx, ry, rw, rh = roi
    ev = Evidence.for_frame(rows, frame)
    hits = [w for w in ev.region((rx, ry, rx + rw + 1, ry + rh + 1), 0.0)
            if re.search(r"\d", w.text) and not _TIMER_RE.search(w.text)]
    if len(hits) != 1 or hits[0].score < 0.85:
        return []
    word = hits[0]
    pair, inferred = _parse_fuel_detail(word.text)
    if pair is None or not inferred or pair[0] <= 0:
        return []
    bx = max(0, round(word.x - word.width / 2))
    by = max(0, round(word.y - word.height / 2))
    bw, bh = round(word.width), round(word.height)
    if not detail_fuel_glyph_proof(frame, bx, by, bw, bh):
        return []
    tight_roi = layout.roi_xywh_to_canvas(_ITALIC_RECHECK_ROI, "center", v_anchor="bottom")
    recheck_rois = fuel_crops(layout) if layout.is_ultrawide else (tight_roi, roi)
    if not _recheck_italic_crop(read_roi, recheck_rois, pair, _parse_fuel_detail):
        return []
    return [dict(text=f"{pair[0]}/{pair[1]}", confidence=1.0, box=[bx, by, bw, bh])]


def detail_fuel_or_italic_rows(
    frame,
    rows: Sequence[Mapping[str, Any]],
    seen,
    read_roi: Callable[[tuple[int, int, int, int]], list] | None,
    *,
    pulse: bool = False,
) -> list[dict]:
    """Read explicit slash fuel via ``detail_fuel_rows`` first, then verified italic-slash fallback."""
    from .mp_classic_screen import detail_fuel_rows

    if read_roi is None:
        return []
    found = detail_fuel_rows(frame, rows, read_roi, detail=seen, pulse=pulse)
    return found or detail_italic_fuel_rows(frame, rows, seen, read_roi, pulse=pulse)


__all__ = ["detail_fuel_glyph_proof", "detail_fuel_or_italic_rows", "detail_italic_fuel_rows"]
