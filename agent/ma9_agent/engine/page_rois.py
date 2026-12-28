"""Declarative 9-grid anchor ROI table and compact batch ROI crop OCR for MA9.

Defines wide-buffered (20~30% margin) semantic ROIs for core gameplay pages
and the global center modal guard on canonical 1280x720 coordinates, projected
onto 16:9, 16:10/3:2 tablets, and 20:9 ultrawide phones via ``viewport.py``.

Keeping page names and reference rectangles here preserves the anti-backflow
invariant on ``observer.py``, ``gateway.py``, and ``chart.py``.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import ceil
from typing import Any, Callable, Mapping, Protocol, Sequence

import numpy as np

from ..currency_guard import is_forbidden_purchase_visual
from ..viewport import Anchor, VAnchor, ViewportLayout, capture_overlay, layout_of_frame
from .panel_layout import menu_panel_layout
from .closeup import add_rows

Rect = tuple[int, int, int, int]  # Half-open (left, top, right, bottom) on canvas.
ATLAS_GAP = 12
ATLAS_PAD = 6
DET_STRIDE = 32


@dataclass(frozen=True, slots=True)
class AnchorRoi:
    """One semantic ROI declared on 1280x720 with dual-axis Unity Expand anchors."""

    name: str
    bounds: Rect
    anchor: Anchor = "left"
    v_anchor: VAnchor = "top"
    ultrawide_stretch: bool = False
    ultrawide_pad: tuple[int, int, int, int] = (0, 0, 0, 0)  # (left, top, right, bottom) delta on ultrawide
    cutout_shift: float = 0.0  # horizontal shift fraction of safe_inset_left on ultrawide cutout screens

    def project(self, layout: ViewportLayout, shape: tuple[int, ...]) -> Rect | None:
        h, w = int(shape[0]), int(shape[1])
        if w <= 0 or h <= 0:
            return None
        l, t, r, b = layout.bounds_ltrb_to_canvas(self.bounds, self.anchor, v_anchor=self.v_anchor)
        if layout.is_ultrawide:
            if self.ultrawide_stretch:
                sl, _, sr, _ = layout.bounds_ltrb_to_canvas(self.bounds, "stretch", v_anchor=self.v_anchor)
                l, r = min(l, sl), max(r, sr)
            pl, pt, pr, pb = self.ultrawide_pad
            l, t, r, b = l - pl, t - pt, r + pr, b + pb
            if self.cutout_shift > 0 and layout.safe_inset_left > 0:
                shift = int(round(layout.safe_inset_left * self.cutout_shift))
                l, r = l + shift, r + shift
        cl = max(0, min(w - 1, int(round(l))))
        ct = max(0, min(h - 1, int(round(t))))
        cr = max(cl + 1, min(w, int(round(r))))
        cb = max(ct + 1, min(h, int(round(b))))
        return (cl, ct, cr, cb) if (cr - cl >= 8 and cb - ct >= 8) else None


@dataclass(frozen=True, slots=True)
class PageRoiSet:
    """Declarative ROI bundle for one recognized page."""

    page: str
    rois: tuple[AnchorRoi, ...]
    include_modal_guard: bool = True


class PageRoiProvider(Protocol):
    """Generic ROI provider contract consumed by ``Observer`` without naming pages."""

    def has_page(self, page: str) -> bool: ...

    def rois_for(self, page: str, frame: Any) -> tuple[Rect, ...]: ...

    def needs_full_scan(self, frame: Any) -> bool: ...

    def pixel_ratio(self, page: str, frame: Any) -> float: ...


# Shared top-bar wallet & always-on center popup intercept ROIs (1280x720 reference).
WALLET_ROI = AnchorRoi("wallet", (640, 10, 1002, 50), "right", "top", ultrawide_stretch=True, ultrawide_pad=(0, 0, -40, 6))
_UW_WALLET_ROIS: tuple[AnchorRoi, ...] = (
    AnchorRoi("wallet_blue", (640, 10, 804, 56), "stretch", "top"),
    AnchorRoi("wallet_coins", (830, 10, 1008, 56), "stretch", "top"),
)


def _wallet_slots(layout: ViewportLayout, shape: tuple[int, ...]) -> tuple[Rect, ...]:
    """The currency bar flexes inside the safe span, unlike the bottom action buttons."""
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width - layout.safe_inset_right)
    if left >= right:
        return ()
    safe = replace(layout, active_left=left, active_right=right)
    return tuple(rect for slot in _UW_WALLET_ROIS if (rect := slot.project(safe, shape)))


MODAL_GUARD_ROIS: tuple[AnchorRoi, ...] = (
    AnchorRoi("modal_body", (440, 272, 840, 410), "center", "center"),
    AnchorRoi("modal_cta", (370, 518, 990, 580), "center", "center"),
)

_TABS_ROI = AnchorRoi("bottom_tabs", (92, 634, 1258, 708), "center", "bottom", ultrawide_stretch=True, ultrawide_pad=(0, 28, 0, 0))
_CONTINUE_ROI = AnchorRoi("continue_btn", (952, 614, 1238, 690), "right", "bottom")
_START_ROI = AnchorRoi("start_btn", (988, 610, 1228, 690), "right", "bottom")
_RESULT_HDR_ROI = AnchorRoi("result_header", (12, 36, 495, 162), "left", "top", ultrawide_stretch=True, ultrawide_pad=(-12, 0, 10, 28))
_RESULT_COINS_ROI = AnchorRoi("result_coins", (56, 464, 288, 606), "left", "bottom", ultrawide_stretch=True, ultrawide_pad=(4, 24, 10, 0))
_OFFER_BANNER_ROI = AnchorRoi("offer_banner", (520, 212, 784, 266), "center", "center")
_OFFER_AD_ROI = AnchorRoi("offer_ad_btn", (1026, 498, 1156, 548), "right", "bottom")


PAGE_ROI_TABLE: Mapping[str, PageRoiSet] = {
    "home": PageRoiSet("home", (
        WALLET_ROI,
        replace(_TABS_ROI, ultrawide_pad=(0, 28, 0, -4)),
        AnchorRoi("daily_cta", (950, 480, 1245, 585), "right", "bottom"),
    )),
    "hub": PageRoiSet("hub", (
        WALLET_ROI,
        _TABS_ROI,
        AnchorRoi("hub_clocks", (140, 62, 920, 128), "center", "center",
                  ultrawide_stretch=True, ultrawide_pad=(30, 8, 50, 12)),
        AnchorRoi("hub_weekend_badge", (710, 175, 860, 275), "center", "center", ultrawide_stretch=True),
        AnchorRoi("hub_cards", (140, 392, 1135, 502), "center", "center",
                  ultrawide_stretch=True, ultrawide_pad=(40, 32, 60, 18)),
    )),
    "lobby": PageRoiSet("lobby", (
        WALLET_ROI,
        AnchorRoi("lobby_header", (52, 84, 330, 254), "left", "top", ultrawide_stretch=True, ultrawide_pad=(0, 0, 32, 0)),
        AnchorRoi("lobby_rating", (88, 276, 255, 424), "left", "top", ultrawide_stretch=True, ultrawide_pad=(0, 0, 42, 0)),
        AnchorRoi("lobby_scores", (62, 520, 465, 624), "left", "bottom", ultrawide_stretch=True, ultrawide_pad=(0, 0, 40, 0)),
        AnchorRoi("lobby_tabs", (82, 624, 735, 686), "left", "bottom", ultrawide_stretch=True),
        _START_ROI,
    )),
    "series": PageRoiSet("series", (
        WALLET_ROI,
        AnchorRoi("series_header", (45, 76, 465, 216), "left", "top", ultrawide_stretch=True, ultrawide_pad=(0, 12, 32, 60)),
        AnchorRoi("series_rating", (56, 272, 355, 354), "left", "top", ultrawide_stretch=True, ultrawide_pad=(0, 0, 42, 70)),
        AnchorRoi("series_scores", (62, 542, 525, 624), "left", "bottom", ultrawide_stretch=True, ultrawide_pad=(0, 22, 40, 0)),
        AnchorRoi("series_tabs", (82, 626, 750, 686), "left", "bottom", ultrawide_stretch=True, ultrawide_pad=(32, 24, 48, 24)),
        replace(_START_ROI, ultrawide_pad=(88, 8, 48, 20)),
    )),
    # Garage car-selection carousels: cover the 2-row car-card text bands (including
    # orange 规定车辆 headers, bottom-row fuel pills, and left/right tier shields)
    # while skipping car-body photo strips and outer bezel.
    "garage": PageRoiSet("garage", (
        WALLET_ROI,
        AnchorRoi("garage_header", (65, 68, 314, 174), "left", "top", ultrawide_stretch=True),
        AnchorRoi("garage_r0_top", (8, 180, 1272, 260), "stretch", "center"),
        AnchorRoi("garage_r0_bot", (8, 286, 1272, 428), "stretch", "center", ultrawide_pad=(0, 0, 0, 14)),
        AnchorRoi("garage_r1_top", (8, 428, 1272, 512), "stretch", "center", ultrawide_pad=(0, -14, 0, 10)),
        AnchorRoi("garage_r1_bot", (8, 532, 1272, 684), "stretch", "center"),
    )),
    "loot_garage": PageRoiSet("loot_garage", (
        WALLET_ROI,
        AnchorRoi("garage_header", (65, 68, 390, 204), "left", "top", ultrawide_stretch=True),
        AnchorRoi("garage_r0_top", (8, 180, 1272, 260), "stretch", "center"),
        AnchorRoi("garage_r0_bot", (8, 286, 1272, 428), "stretch", "center", ultrawide_pad=(0, 0, 0, 14)),
        AnchorRoi("garage_r1_top", (8, 428, 1272, 512), "stretch", "center", ultrawide_pad=(0, -14, 0, 10)),
        AnchorRoi("garage_r1_bot", (8, 532, 1272, 684), "stretch", "center"),
    )),
    "detail": PageRoiSet("detail", (
        WALLET_ROI,
        AnchorRoi("detail_title", (164, 108, 412, 176), "left", "top", ultrawide_pad=(0, 0, 0, 6)),
        AnchorRoi("detail_captions_hi", (118, 230, 230, 344), "left", "center", ultrawide_stretch=True, ultrawide_pad=(0, 0, -14, 0), cutout_shift=1.15),
        AnchorRoi("detail_captions_lo", (118, 360, 230, 476), "left", "center", ultrawide_stretch=True, ultrawide_pad=(0, 0, -24, 4), cutout_shift=1.15),
        AnchorRoi("detail_values_hi", (304, 230, 426, 344), "left", "center", ultrawide_stretch=True, ultrawide_pad=(0, 0, -56, 4), cutout_shift=0.75),
        AnchorRoi("detail_values_lo", (304, 360, 426, 476), "left", "center", ultrawide_stretch=True, ultrawide_pad=(0, 0, -56, 4), cutout_shift=0.75),
        AnchorRoi("detail_score", (848, 102, 1050, 176), "right", "top", ultrawide_pad=(16, 0, 0, 0)),
        AnchorRoi("detail_tickets", (1070, 150, 1218, 216), "right", "top", ultrawide_pad=(52, 0, -40, 8)),
        AnchorRoi("detail_fuel", (502, 634, 594, 688), "center", "bottom", ultrawide_stretch=True, ultrawide_pad=(4, 4, -20, -6)),
        AnchorRoi("detail_td", (814, 610, 960, 688), "right", "bottom", ultrawide_stretch=True, ultrawide_pad=(8, 24, -8, 8)),
        AnchorRoi("detail_start", (1024, 614, 1196, 692), "right", "bottom", ultrawide_stretch=True, ultrawide_pad=(0, 16, -12, -8)),
    )),
    "standings": PageRoiSet("standings", (
        AnchorRoi("standings_stats", (24, 554, 452, 698), "left", "bottom", ultrawide_stretch=True, ultrawide_pad=(-16, 36, 12, 0)),
        _CONTINUE_ROI,
    )),
    "solo_result": PageRoiSet("solo_result", (
        _RESULT_HDR_ROI,
        AnchorRoi("solo_stats", (24, 554, 452, 698), "left", "bottom", ultrawide_stretch=True, ultrawide_pad=(-16, 0, 12, 0)),
        _CONTINUE_ROI,
    )),
    "rewards": PageRoiSet("rewards", (
        _RESULT_HDR_ROI,
        _RESULT_COINS_ROI,
        _OFFER_BANNER_ROI,
        _OFFER_AD_ROI,
        _CONTINUE_ROI,
    )),
    "offer": PageRoiSet("offer", (
        _RESULT_HDR_ROI,
        _RESULT_COINS_ROI,
        _OFFER_BANNER_ROI,
        _OFFER_AD_ROI,
        _CONTINUE_ROI,
    )),
    "triple_offer": PageRoiSet("triple_offer", (
        _RESULT_HDR_ROI,
        _RESULT_COINS_ROI,
        replace(_OFFER_BANNER_ROI, ultrawide_pad=(46, 0, 0, 52)),
        AnchorRoi("triple_payout", (505, 474, 880, 566), "center", "center", ultrawide_pad=(42, 46, 0, 0)),
        replace(_OFFER_AD_ROI, ultrawide_pad=(82, 48, 0, 0)),
        _CONTINUE_ROI,
    )),
    "weekend_reward_card": PageRoiSet("weekend_reward_card", (
        AnchorRoi("reward_card_hdr", (48, 18, 620, 200), "left", "top"),
        AnchorRoi("reward_card_center", (460, 210, 820, 515), "center", "center"),
        AnchorRoi("reward_card_rank", (56, 598, 412, 692), "left", "bottom"),
        _CONTINUE_ROI,
    )),
    "menu": PageRoiSet("menu", (
        WALLET_ROI,
        AnchorRoi("menu_title", (46, 58, 455, 170), "left", "top", ultrawide_pad=(0, 0, 12, 34)),
        AnchorRoi("menu_top_right", (1030, 8, 1272, 56), "right", "top"),
    )),
    # Daily Events gallery: reads header/rules + right featured-rewards anchor + bottom CTA bar + modal guard,
    # deliberately excluding decorative tile artwork corners where '¥' is hallucinated.
    "daily_gallery": PageRoiSet("daily_gallery", (
        WALLET_ROI,
        AnchorRoi("gallery_title", (48, 64, 670, 326), "left", "top", ultrawide_stretch=True, ultrawide_pad=(48, 0, 0, 0)),
        # Keep the full description around the modal guard. Its right-hand
        # fragment alone cannot distinguish prize text from a currency offer.
        AnchorRoi("gallery_rules", (48, 260, 845, 429), "left", "center",
                  ultrawide_stretch=True, ultrawide_pad=(45, 0, 0, 0)),
        AnchorRoi("gallery_featured", (1040, 116, 1266, 290), "right", "center", ultrawide_stretch=True),
        AnchorRoi("gallery_card_tickets", (8, 454, 1272, 515), "stretch", "bottom", ultrawide_pad=(-52, 36, -44, 8)),
        AnchorRoi("gallery_enter", (80, 624, 1200, 704), "stretch", "bottom"),
    )),
    "loot_hub": PageRoiSet("loot_hub", (
        WALLET_ROI,
        # Include the entire left-anchored veto region used by hub_ticket_conflict, including its bottom edge.
        AnchorRoi("loot_hub_header", (48, 96, 482, 260), "left", "top", ultrawide_pad=(44, 0, 0, 0)),
        AnchorRoi("loot_hub_tabs", (780, 173, 1130, 244), "right", "top", ultrawide_stretch=True),
        AnchorRoi("loot_hub_play", (955, 614, 1240, 708), "right", "bottom", ultrawide_stretch=True),
    )),
    "condition_event_hub": PageRoiSet("condition_event_hub", (
        WALLET_ROI,
        AnchorRoi("cond_header", (32, 108, 988, 182), "left", "top", ultrawide_stretch=True),
        AnchorRoi("cond_tickets", (1015, 76, 1265, 168), "right", "top"),
        AnchorRoi("cond_cards_band", (20, 450, 1260, 622), "stretch", "center"),
        AnchorRoi("cond_play", (955, 610, 1250, 708), "right", "bottom"),
    )),
    "daily_hunt_hub": PageRoiSet("daily_hunt_hub", (
        WALLET_ROI,
        AnchorRoi("hunt_header", (32, 108, 988, 182), "left", "top", ultrawide_stretch=True),
        AnchorRoi("hunt_tickets", (1015, 76, 1265, 168), "right", "top"),
        AnchorRoi("hunt_solo_tab", (960, 165, 1180, 235), "right", "top", ultrawide_stretch=True),
        AnchorRoi("hunt_cards_band", (24, 260, 920, 575), "stretch", "center"),
        AnchorRoi("hunt_rank_footer", (36, 616, 851, 710), "left", "bottom", ultrawide_stretch=True),
        AnchorRoi("hunt_play", (955, 610, 1250, 708), "right", "bottom"),
    )),
    "daily_cups_hub": PageRoiSet("daily_cups_hub", (
        WALLET_ROI,
        AnchorRoi("cups_header", (32, 108, 420, 182), "left", "top", ultrawide_stretch=True),
        AnchorRoi("cups_tickets", (1015, 76, 1265, 168), "right", "top"),
        AnchorRoi("cups_tabs", (665, 162, 1228, 242), "right", "top", ultrawide_stretch=True),
        AnchorRoi("cups_cards_band", (55, 252, 1085, 608), "stretch", "center"),
        AnchorRoi("cups_rank_footer", (50, 620, 330, 712), "left", "bottom", ultrawide_stretch=True),
        AnchorRoi("cups_play", (955, 610, 1250, 708), "right", "bottom"),
    )),
    "daily_event_garage": PageRoiSet("daily_event_garage", (
        WALLET_ROI,
        AnchorRoi("ev_garage_header", (65, 68, 420, 186), "left", "top", ultrawide_stretch=True),
        AnchorRoi("ev_garage_tickets", (880, 68, 1265, 168), "right", "top"),
        AnchorRoi("ev_garage_r0_top", (8, 180, 1272, 260), "stretch", "center"),
        AnchorRoi("ev_garage_r0_bot", (8, 286, 1272, 428), "stretch", "center", ultrawide_pad=(0, 0, 0, 14)),
        AnchorRoi("ev_garage_r1_top", (8, 428, 1272, 512), "stretch", "center", ultrawide_pad=(0, -14, 0, 10)),
        AnchorRoi("ev_garage_r1_bot", (8, 532, 1272, 684), "stretch", "center"),
    )),
}


# Four-card phone layout. Crop text columns inside the expanded search bands,
# leaving out artwork and the gaps between tabs, never the shared modal guard.
# Each slot is (centre x, width, top, bottom) on a 1600-wide safe span.
_HUB_SLOTS = {
    "bottom_tabs": ((238, 128, 628, 700), (500, 80, 606, 708), (742, 80, 606, 708),
                    (982, 88, 606, 708), (1202, 128, 628, 700)),
    "hub_cards": ((280, 220, 360, 520), (626, 184, 360, 520),
                  (974, 220, 360, 520), (1320, 112, 360, 470)),
    "hub_clocks": ((280, 162, 80, 130), (626, 162, 80, 130), (974, 162, 80, 130)),
    "hub_weekend_badge": ((976, 188, 184, 248),),
}


def _centered_hub(frame, layout):
    """A three-card rotation has a clock centred 285px left of centre, between the four-card clocks."""
    if frame.ndim != 3 or frame.shape[2] < 2:
        return False
    def edges(x):
        band = frame[68:120, x-68:x+68, 1].astype(np.int16)
        return np.count_nonzero(np.abs(np.diff(band, axis=1)) > 60)
    center = round(layout.x_to_canvas(640, "center"))
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width - layout.safe_inset_right)
    first = round(left + (right-left)*280/1600)
    return edges(center-285) > max(100, 2*edges(first)) and edges(center) > 100


def _three_card_regions(frame, layout):
    """Three centered cards can grow with the display. Locate clock strips, never tap their pixels."""
    import cv2
    band = frame[65:145, :, :3]
    red = cv2.inRange(band, (0, 0, 180), (170, 95, 255))
    stats = cv2.connectedComponentsWithStats(red)[2][1:]
    xs = sorted(int(x + w//2) for x, y, w, h, area in stats if 85 <= w <= 180 and 15 <= h <= 40 and area > 600)
    if len(xs) != 3 or abs(xs[1] - layout.canvas_width//2) > 90:
        return {}
    if not all(310 <= b-a <= 400 for a, b in zip(xs, xs[1:])):
        return {}
    return {
        "bottom_tabs": [(xs[1]-800+x-w//2, t, xs[1]-800+x+w//2, b)
                        for x, w, t, b in _HUB_SLOTS["bottom_tabs"]],
        "hub_cards": [(x-115, 388, x+115, 512) for x in xs],
        "hub_clocks": [(x-85, 72, x+85, 139) for x in xs],
        "hub_weekend_badge": [(xs[2]-98, 180, xs[2]+98, 263)],
    }


def _hub_slots(frame, layout, name, bounds):
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width - layout.safe_inset_right)
    scale = (right - left) / 1600
    l, t, r, b = bounds
    for cx, width, top, bottom in _HUB_SLOTS[name]:
        x0 = max(l, round(left + (cx - width/2)*scale))
        x1 = min(r, round(left + (cx + width/2)*scale))
        if x1 <= x0:
            continue
        if name == "hub_clocks" and frame.ndim == 3 and frame.shape[2] >= 2:
            # Locate the high-contrast digit row throughout the padded clock band.
            band = frame[t:b, x0:x1, 1].astype(np.int16)
            ink = (np.abs(np.diff(band, axis=1)) > 60).sum(axis=1)
            if ink.sum():
                mid = round(np.average(np.arange(t, b), weights=ink))
                top = max(t, min(b-50, mid-25))
                bottom = top+50
        yield x0, max(t, top), x1, min(b, bottom)


def roi_union_pixels(rects: Sequence[Rect], shape: tuple[int, ...]) -> int:
    """Exact union pixel area of ``rects`` clamped to ``shape`` (no double counting)."""
    h, w = int(shape[0]), int(shape[1])
    if w <= 0 or h <= 0 or not rects:
        return 0
    mask = np.zeros((h, w), dtype=np.uint8)
    for l, t, r, b in rects:
        mask[max(0, t):min(h, b), max(0, l):min(w, r)] = 1
    return int(mask.sum())


def _align_up(value: int, stride: int = DET_STRIDE) -> int:
    return max(stride, int(ceil(value / stride)) * stride)


def _pack_shelf(rects: Sequence[Rect], max_width: int) -> tuple[list[tuple[int, int]], int, int] | None:
    """Tallest-first shelf packer (always succeeds whenever ``max_width >= min_w``)."""
    order = sorted(range(len(rects)), key=lambda i: (-(rects[i][3] - rects[i][1]), -(rects[i][2] - rects[i][0])))
    x, y, row_h, max_x = ATLAS_PAD, ATLAS_PAD, 0, ATLAS_PAD
    slots: list[tuple[int, int]] = [(0, 0)] * len(rects)
    for idx in order:
        l, t, r, b = rects[idx]
        rw, rh = r - l, b - t
        if rw + 2 * ATLAS_PAD > max_width:
            return None
        if x > ATLAS_PAD and x + rw + ATLAS_PAD > max_width:
            x, y, row_h = ATLAS_PAD, y + row_h + ATLAS_GAP, 0
        slots[idx] = (x, y)
        x += rw + ATLAS_GAP
        max_x = max(max_x, x - ATLAS_GAP + ATLAS_PAD)
        row_h = max(row_h, rh)
    return slots, _align_up(max_x), _align_up(y + row_h + ATLAS_PAD)


def _pack_guillotine(rects: Sequence[Rect], bin_w: int, bin_h: int) -> tuple[list[tuple[int, int]], int, int] | None:
    """2D guillotine free-rect packer minimizing atlas whitespace."""
    order = sorted(range(len(rects)), key=lambda i: (-(rects[i][3] - rects[i][1]), -(rects[i][2] - rects[i][0])))
    free: list[list[int]] = [[ATLAS_PAD, ATLAS_PAD, bin_w - ATLAS_PAD, bin_h - ATLAS_PAD]]
    slots: list[tuple[int, int]] = [(0, 0)] * len(rects)
    max_x = max_y = ATLAS_PAD
    for idx in order:
        l, t, r, b = rects[idx]
        rw, rh = r - l, b - t
        best_i, best_key = -1, None
        for fi, (fx, fy, fr, fb) in enumerate(free):
            fw, fh = fr - fx, fb - fy
            if rw <= fw and rh <= fh:
                key = (fy + rh, min(fw - rw, fh - rh), fx)
                if best_key is None or key < best_key:
                    best_i, best_key = fi, key
        if best_i < 0:
            return None
        fx, fy, fr, fb = free.pop(best_i)
        slots[idx] = (fx, fy)
        max_x, max_y = max(max_x, fx + rw + ATLAS_PAD), max(max_y, fy + rh + ATLAS_PAD)
        rx, by = fx + rw + ATLAS_GAP, fy + rh + ATLAS_GAP
        right_w, bot_h = fr - rx, fb - by
        if right_w >= 16 and bot_h >= 16:
            if right_w >= bot_h:
                free.append([rx, fy, fr, fb])
                free.append([fx, by, rx - ATLAS_GAP, fb])
            else:
                free.append([fx, by, fr, fb])
                free.append([rx, fy, fr, by - ATLAS_GAP])
        elif right_w >= 16:
            free.append([rx, fy, fr, fb])
        elif bot_h >= 16:
            free.append([fx, by, fr, fb])
    return slots, _align_up(max_x), _align_up(max_y)


def build_roi_atlas(frame: np.ndarray, rects: Sequence[Rect]) -> tuple[np.ndarray, list[tuple[Rect, tuple[int, int]]]]:
    """Pack cropped ROIs into the smallest 32px-aligned BGR atlas for 1-pass OCR."""
    fh, fw = frame.shape[:2]
    clean: list[Rect] = []
    for l, t, r, b in rects:
        cl, ct = max(0, min(fw - 1, int(l))), max(0, min(fh - 1, int(t)))
        cr, cb = max(cl + 1, min(fw, int(r))), max(ct + 1, min(fh, int(b)))
        if cr - cl >= 8 and cb - ct >= 8:
            clean.append((cl, ct, cr, cb))
    if not clean:
        return frame, []
    min_w = max(r - l for l, _, r, _ in clean) + 2 * ATLAS_PAD
    max_h = sum(b - t + ATLAS_GAP for _, t, _, b in clean) + 2 * ATLAS_PAD
    widths = sorted({
        w for w in (512, 640, 704, 768, 832, 896, 960, 1024, 1152, 1280, _align_up(min_w), _align_up(fw))
        if w >= min_w
    })
    best: tuple[int, list[tuple[int, int]], int, int] | None = None
    for width in widths:
        for packed in (_pack_guillotine(clean, width, max_h), _pack_shelf(clean, width)):
            if packed is None:
                continue
            slots, aw, ah = packed
            area = aw * ah
            if best is None or area < best[0]:
                best = (area, slots, aw, ah)
    assert best is not None
    _, slots, aw, ah = best
    atlas = np.zeros((ah, aw, frame.shape[2]), dtype=frame.dtype)
    mapping: list[tuple[Rect, tuple[int, int]]] = []
    overlay = capture_overlay(frame)
    for rect, (sx, sy) in zip(clean, slots):
        l, t, r, b = rect
        atlas[sy:sy + (b - t), sx:sx + (r - l)] = frame[t:b, l:r]
        if overlay is not None:
            x0, y0, x1, y1 = max(l, overlay[0]), max(t, overlay[1]), min(r, overlay[2]), min(b, overlay[3])
            if x0 < x1 and y0 < y1:
                atlas[sy+y0-t:sy+y1-t, sx+x0-l:sx+x1-l] = 0
        mapping.append((rect, (sx, sy)))
    return atlas, mapping


class UnmappedRegion(ValueError):
    """An OCR result fell in atlas padding and cannot be attributed to a source region."""


def read_roi_batch(recognize: Callable[[Any], list], frame: np.ndarray, rects: Sequence[Rect]) -> list[dict]:
    """Run 1-pass batch OCR on a compact ROI atlas and project boxes back onto ``frame``."""
    atlas, mapping = build_roi_atlas(frame, rects)
    if not mapping:
        return list(recognize(frame) or ())
    raw_rows = list(recognize(atlas) or ())
    mapped: list[dict] = []
    meta: list[tuple[int, bool]] = []
    for row in raw_rows:
        box = row.get("box") if isinstance(row, Mapping) else None
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            raise UnmappedRegion()
        bx, by, bw, bh = box
        cx, cy = bx + bw / 2.0, by + bh / 2.0
        for slot_idx, ((l, t, r, b), (sx, sy)) in enumerate(mapping):
            rw, rh = r - l, b - t
            if sx <= cx < sx + rw and sy <= cy < sy + rh:
                ox = max(l, min(r - 1, l + int(round(bx - sx))))
                oy = max(t, min(b - 1, t + int(round(by - sy))))
                ow = max(1, min(r - ox, int(round(bw))))
                oh = max(1, min(b - oy, int(round(bh))))
                clipped = (ox - l <= 4) or (r - (ox + ow) <= 4) or (oy - t <= 4) or (b - (oy + oh) <= 4)
                prev_len = len(mapped)
                mapped = add_rows(mapped, [dict(row, box=[ox, oy, ow, oh])])
                if len(mapped) > prev_len:
                    meta.append((slot_idx, clipped))
                break
        else:
            raise UnmappedRegion()
    if len(mapped) <= 1 or len(mapped) != len(meta):
        return mapped
    keep: list[dict] = []
    for i, item in enumerate(mapped):
        slot_i, clipped_i = meta[i]
        if clipped_i:
            ti = str(item.get("text", "")).strip()
            xi, yi, wi, hi = item["box"]
            area_i = max(1, wi * hi)
            if ti and any(
                j != i and meta[j][0] != slot_i and ti in str(other.get("text", "")).strip()
                and len(ti) < len(str(other.get("text", "")).strip())
                and (max(0, min(xi + wi, other["box"][0] + other["box"][2]) - max(xi, other["box"][0]))
                     * max(0, min(yi + hi, other["box"][1] + other["box"][3]) - max(yi, other["box"][1]))) >= 0.8 * area_i
                for j, other in enumerate(mapped)
            ):
                continue
        keep.append(item)
    return keep


def read_roi_list(roi_fn: Callable[[Any, tuple[int, int, int, int]], list],
                  frame: np.ndarray, rects: Sequence[Rect]) -> list[dict]:
    """Run per-ROI OCR calls via ``roi_fn(frame, (x, y, w, h))`` and deduplicate rows."""
    merged: list[dict] = []
    for l, t, r, b in rects:
        if r - l < 8 or b - t < 8:
            continue
        found = list(roi_fn(frame, (l, t, r - l, b - t)) or ())
        if found:
            merged = add_rows(merged, found)
    return merged


class DefaultRoiProvider:
    """Declarative anchor-ROI table provider with modal visual fast-escalation."""

    def __init__(self, table: Mapping[str, PageRoiSet] = PAGE_ROI_TABLE,
                 modal_guard: tuple[AnchorRoi, ...] = MODAL_GUARD_ROIS):
        self._table = table
        self._modal_guard = modal_guard

    def has_page(self, page: str) -> bool:
        return page in self._table

    def rois_for(self, page: str, frame: Any) -> tuple[Rect, ...]:
        spec = self._table.get(page)
        if spec is None or frame is None or not hasattr(frame, "shape") or getattr(frame, "ndim", 0) < 2:
            return ()
        layout = menu_panel_layout(frame) if page == "detail" else layout_of_frame(frame)
        items = spec.rois + (self._modal_guard if spec.include_modal_guard else ())
        centered = page == "hub" and layout.is_ultrawide and _centered_hub(frame, layout)
        three = _three_card_regions(frame, layout) if centered else {}
        projected: list[Rect] = []
        for item in items:
            if item is WALLET_ROI and layout.is_ultrawide:
                for slot in _wallet_slots(layout, frame.shape):
                    if slot not in projected:
                        projected.append(slot)
                continue
            rect = item.project(layout, frame.shape)
            if item.name in three:
                projected.extend(three[item.name])
            elif centered and item.name in _HUB_SLOTS:
                projected.append(layout.bounds_ltrb_to_canvas(item.bounds, item.anchor, v_anchor=item.v_anchor))
            elif rect and page == "hub" and layout.is_ultrawide and item.name in _HUB_SLOTS:
                projected.extend(_hub_slots(frame, layout, item.name, rect))
            elif rect is not None and rect not in projected:
                projected.append(rect)
        return tuple(
            rect for i, rect in enumerate(projected)
            if not any(
                j != i and ol <= rect[0] and ot <= rect[1] and or_ >= rect[2] and ob >= rect[3]
                for j, (ol, ot, or_, ob) in enumerate(projected)
            )
        )

    def needs_full_scan(self, frame: Any) -> bool:
        if (frame is None or getattr(frame, "ndim", 0) != 3
                or str(getattr(frame, "dtype", "")) != "uint8"):
            return False
        return bool(is_forbidden_purchase_visual(frame, bgr=True))

    def pixel_ratio(self, page: str, frame: Any) -> float:
        if frame is None or not hasattr(frame, "shape") or getattr(frame, "ndim", 0) < 2:
            return 1.0
        h, w = int(frame.shape[0]), int(frame.shape[1])
        total = max(1, h * w)
        rects = self.rois_for(page, frame)
        return roi_union_pixels(rects, frame.shape) / float(total) if rects else 1.0


DEFAULT_ROI_PROVIDER = DefaultRoiProvider()

__all__ = [
    "ATLAS_GAP",
    "AnchorRoi",
    "DEFAULT_ROI_PROVIDER",
    "DefaultRoiProvider",
    "MODAL_GUARD_ROIS",
    "PAGE_ROI_TABLE",
    "PageRoiProvider",
    "PageRoiSet",
    "Rect",
    "WALLET_ROI",
    "build_roi_atlas",
    "read_roi_batch",
    "read_roi_list",
    "roi_union_pixels",
]
