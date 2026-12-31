"""Multi-column Trial Challenge (``series.trial``) vision and local-ROI card reader."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any, Callable, Literal, Sequence

import cv2
import numpy as np

from ...fuel_ocr import trial_fuel
from ...garage_ticket_timer import without_ticket_refill_timer
from ...mp_event_screen import TRIAL_TIERS
from ...screen_evidence import Evidence, only, words_in
from ...screen_risk import risk_words
from ...td_hud_ultrawide import ultrawide_shield_centers
from ...vehicle_screen import (
    _ultrawide_card_boxes, card_region, card_roi, current_score,
    detect_cards,
    filter_catalog_for_lego,
    is_lego_technic_card,
    match_vehicle,
    selected_league,
)
from ...viewport import layout_of_frame, to_height_720p
from .card_reader import (
    CardReader,
    _card_warning_ribbon,
    _locked,
    _read_card_score,
    is_regulated_ribbon,
)
from .types import CarCandidate

_TRIAL_TAB_REF_XS: tuple[int, ...] = (784, 839, 894, 949, 1004)
_CLASSIC_LEFT_TAB_XS: tuple[int, ...] = (560, 616, 671, 727)


@dataclass(frozen=True)
class TrialTabBar:
    """Observation of the top-right 5-shield tier shortcut bar on Trial garages."""

    present: bool
    active_index: int | None
    active_tier: str | None
    tab_centers: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class TrialDivider:
    """One vertical dotted-line + tier-shield divider observed in a Trial viewport."""

    x: int
    tier: str | None
    has_dots: bool
    kind: Literal["left", "gap", "right"]


def _probe_trial_tabs(
    canvas: np.ndarray,
    centers: tuple[tuple[int, int], ...],
    left_xs: Sequence[int],
    icon_band: tuple[int, int],
    pink_band: tuple[int, int],
) -> TrialTabBar | None:
    fh, fw = canvas.shape[:2]
    iy0, iy1 = icon_band
    py0, py1 = pink_band
    if any(cx - 15 < 0 or cx + 15 >= fw for cx, _ in centers) or fh < py1:
        return None
    if not all(float((canvas[iy0:iy1, cx - 15:cx + 15, 2] > 110).mean()) > 0.06 for cx, _ in centers):
        return None
    classic_left_icons = sum(
        1 for lx in left_xs
        if lx - 15 >= 0 and lx + 15 < fw and float((canvas[iy0:iy1, lx - 15:lx + 15, 2] > 110).mean()) > 0.06
    )
    if classic_left_icons >= 3:
        return None
    active: list[int] = []
    for idx, (cx, _) in enumerate(centers):
        bar = canvas[py0:py1, max(0, cx - 22):min(fw, cx + 22)]
        b, g, r = bar[:, :, 0], bar[:, :, 1], bar[:, :, 2]
        if float(((r >= 190) & (g < 80) & (b >= 55)).mean()) >= 0.08:
            active.append(idx)
    active_idx = active[0] if len(active) == 1 else None
    active_tier = TRIAL_TIERS[active_idx] if active_idx is not None else None
    return TrialTabBar(True, active_idx, active_tier, centers)


def read_trial_top_tabs(frame: np.ndarray) -> TrialTabBar:
    """Detect the 5 Trial tier shield tabs (excluding 9-tab Classic) and pink underline."""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return TrialTabBar(False, None, None, ())
    canvas, layout = to_height_720p(frame)
    canvas = without_ticket_refill_timer(canvas, layout)
    centers = tuple((round(layout.x_to_canvas(x, "center")), 104) for x in _TRIAL_TAB_REF_XS)
    left_xs = [round(layout.x_to_canvas(x, "center")) for x in _CLASSIC_LEFT_TAB_XS]
    hit = _probe_trial_tabs(canvas, centers, left_xs, (83, 124), (126, 142))
    if hit is not None:
        return hit
    if layout.is_ultrawide:
        shields = ultrawide_shield_centers(canvas, layout)
        uw_centers = tuple((x, 152) for x in shields[4:])
        uw_hit = _probe_trial_tabs(canvas, uw_centers, shields[:4], (124, 176), (176, 192))
        if uw_hit is not None:
            return uw_hit
        # A cutout can compress the entire icon strip. A potential Trial bar
        # without a verified underline must still exclude a solo garage.
        safe = layout.canvas_width - layout.safe_inset_left - layout.safe_inset_right
        if 0 < safe < layout.canvas_width:
            mid = layout.canvas_width / 2 + (layout.safe_inset_left - layout.safe_inset_right) / 2
            xs = [round(mid + (x-mid)*safe/layout.canvas_width) for x in shields]
            probe = _probe_trial_tabs(canvas, tuple((x, 152) for x in xs[4:]), xs[:4], (124, 176), (176, 192))
            if probe and probe.active_index is None:
                return probe
    return TrialTabBar(False, None, None, centers)


def is_trial_garage_frame(frame: np.ndarray, ev: Evidence) -> tuple[bool, str | None]:
    """Return ``(True, active_tier)`` when ``frame`` is a Trial 5-tab car selection list."""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return False, None
    layout = layout_of_frame(frame)
    title_bounds = (65, 65, 360, 178) if layout.is_ultrawide else (65, 65, 285, 128)
    title_area = layout.bounds_ltrb_to_canvas(title_bounds, "left")
    if not any(t == "车辆选择" for t, _, _ in words_in(ev, title_area, 0.7)):
        return False, None
    weekend_area = layout.bounds_ltrb_to_canvas((0, 351, 289, 508), "left", v_anchor="center")
    if any(t == "周末对决" for t, _, _ in words_in(ev, weekend_area, 0.8)):
        return False, None
    bar = read_trial_top_tabs(frame)
    return (True, bar.active_tier) if bar.present else (False, None)


def detect_trial_cards(frame: np.ndarray) -> list[tuple[int, int, int, int]]:
    """Share the measured garage grid and return complete cards in column order."""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return []
    boxes = detect_cards(frame)
    canvas, layout = to_height_720p(frame)
    # A shifted grid can yield only the bottom row in the standard windows.
    if layout.is_ultrawide and boxes and max(b[1] for b in boxes) - min(b[1] for b in boxes) < boxes[0][3]:
        wide = [b[:4] for b in _ultrawide_card_boxes(canvas, False) if b[4]]
        if len(wide) > len(boxes) and all(any(abs(x-a) < 16 and abs(y-b) < h*.1
                                             for a, b, _, _ in wide) for x, y, _, h in boxes):
            boxes = wide
    return sorted(boxes, key=lambda b: (b[0] // 40, b[1]))


def _count_vertical_dots(frame: np.ndarray, cx: int, y0: int, y1: int) -> int:
    fh, fw = frame.shape[:2]
    band = frame[max(0, y0):min(fh, y1), max(0, cx - 10):min(fw, cx + 11)]
    if band.size == 0:
        return 0
    mask = (band.min(axis=2) > 175).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    return sum(1 for _, _, dw, dh, area in stats[1:] if 1 <= dw <= 8 and 1 <= dh <= 8 and 2 <= area <= 45)


def _read_shield_ink(
    frame: np.ndarray,
    cx: int,
    cy: int,
    read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None,
) -> str | None:
    if read_line is None or frame is None:
        return None
    fh, fw = frame.shape[:2]
    left, top = max(0, cx - 26), max(0, cy - 14)
    patch = frame[top:min(fh, top + 28), left:min(fw, left + 52), :3]
    if patch.shape[0] < 20 or patch.shape[1] < 40:
        return None
    ys, xs = np.where(patch.min(axis=2) > 145)
    if not 75 <= len(xs) <= 360:
        return None
    w, h = int(np.ptp(xs)) + 1, int(np.ptp(ys)) + 1
    if not (24 <= w <= 42 and 13 <= h <= 22):
        return None
    x0, y0 = left + int(xs.min()), top + int(ys.min())
    vals: list[str] = []
    for roi in ((x0 - 4, y0 - 2, w + 7, h + 4), (x0 - 5, y0 - 3, w + 8, h + 5)):
        lines = read_line(roi) or ()
        if risk_words(lines):
            return None
        lbl = lines[0].get("text") if len(lines) == 1 else None
        conf = lines[0].get("confidence", 0.0) if len(lines) == 1 else 0.0
        if lbl not in TRIAL_TIERS or conf < 0.92:
            return None
        vals.append(lbl)
    return vals[0] if vals[0] == vals[1] else None


def _shield_stars(frame, cx, cy):
    """Count compact, evenly spaced stars in the strip above a dotted tier shield."""
    patch = frame[cy-17:cy-6, cx-32:cx+32, :3]
    if patch.shape[:2] != (11, 64):
        return 0
    mask = (patch.min(axis=2) > 100).astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(mask)[2]
    centers = sorted(x + w / 2 for x, _, w, h, area in stats[1:]
                     if 4 <= w <= 9 and 4 <= h <= 9 and 12 <= area <= 50)
    if (not centers or abs(sum(centers)/len(centers) - 32) > 3
            or any(not 10 <= b-a <= 17 for a, b in zip(centers, centers[1:]))):
        return 0
    return len(centers)


def _read_divider_tier(
    frame: np.ndarray,
    ev: Evidence,
    cx: int,
    cy: int,
    reread: Callable[[tuple[int, int, int, int]], list[dict]] | None,
    read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None,
    dotted_gap=False,
) -> str | None:
    fh, fw = frame.shape[:2]
    area = (max(0, cx - 52), max(0, cy - 34), min(fw, cx + 52), min(fh, cy + 34))
    seen = {w.text for w in ev.region(area, 0.0) if w.text in TRIAL_TIERS}
    if len(seen) > 1:
        return None
    strong = only(w.text for w in ev.region(area, 0.85) if w.text in TRIAL_TIERS)
    if strong:
        return strong
    if reread is not None:
        crop = (max(0, cx - 44), max(0, cy - 22), min(88, fw - max(0, cx - 44)), min(44, fh - max(0, cy - 22)))
        rows = reread(crop) or ()
        if risk_words(rows):
            return None
        local = Evidence.for_frame(rows, frame)
        local_seen = {w.text for w in local.region(area, 0.0) if w.text in TRIAL_TIERS}
        if len(seen | local_seen) > 1:
            return None
        local_strong = only(w.text for w in local.region(area, 0.88) if w.text in TRIAL_TIERS)
        if local_strong:
            return local_strong
        seen |= local_seen
    # A weak label alone must never turn a divider into an unlocked column.
    if dotted_gap and len(seen) == 1:
        label = only(w.text for w in ev.region(area, .70) if w.text in TRIAL_TIERS)
        if label and _shield_stars(frame, cx, cy) == TRIAL_TIERS.index(label) + 1:
            return label
    direct = _read_shield_ink(frame, cx, cy, read_line)
    return direct if direct and (not seen or seen == {direct}) else None


def detect_trial_dividers(
    frame: np.ndarray,
    ev: Evidence,
    boxes: Sequence[tuple[int, int, int, int]],
    *,
    reread: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
    read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
) -> tuple[TrialDivider, ...]:
    """Locate vertical dotted-line + tier-shield dividers left of, between, and right of columns."""
    if not boxes or frame is None:
        return ()
    fh, fw = frame.shape[:2]
    layout = layout_of_frame(frame)
    dy = layout.extra_height // 2
    card_w = max(b[2] for b in boxes)
    scale = max(b[3] for b in boxes) / 227.0
    cols = sorted({b[0] for b in boxes})
    # Cluster card x positions within 16px into column left edges.
    col_xs: list[int] = []
    for x in cols:
        if not col_xs or x - col_xs[-1] > 16:
            col_xs.append(x)

    probes: list[tuple[Literal["left", "gap", "right"], int]] = []
    if col_xs[0] >= round(100 * scale):
        # Use the same band for both 16:9 and the wider 20:9 divider gap.
        probes.append(("left", col_xs[0] - round(84 * scale)))
        probes.append(("left", col_xs[0] - round(68 * scale)))
    for a, b in zip(col_xs, col_xs[1:]):
        if b - (a + card_w) >= round(80 * scale):
            probes.append(("gap", (a + card_w + b + 1) // 2))
    if fw - (col_xs[-1] + card_w) >= round(85 * scale):
        probes.append(("right", col_xs[-1] + card_w + round(68 * scale)))

    shield_y = round(406 + dy)
    top_y0, top_y1 = round(215 + dy), round(365 + dy)
    bot_y0, bot_y1 = round(495 + dy), round(645 + dy)
    found: list[TrialDivider] = []
    for kind, cx in probes:
        if kind == "left" and found and found[0].tier:
            continue
        dots_top = _count_vertical_dots(frame, cx, top_y0, top_y1)
        dots_bot = _count_vertical_dots(frame, cx, bot_y0, bot_y1)
        has_dots = dots_top >= 4 and dots_bot >= 4
        tier = _read_divider_tier(frame, ev, cx, shield_y, reread, read_line, dotted_gap=has_dots and kind == "gap")
        # A toast may occlude the dotted line. Require both shield stars and
        # a matching label before treating the next column as a higher tier.
        if tier is None and kind == "gap" and dots_top and dots_bot:
            stars = _shield_stars(frame, cx, shield_y)
            labels = {w.text for w in ev.region((cx-52, shield_y-34, cx+52, shield_y+34), 0)
                      if w.text in TRIAL_TIERS}
            if stars > 1:
                tier = _read_divider_tier(frame, ev, cx, shield_y + round(scale * 14), reread, read_line)
                if tier is None and stars <= len(TRIAL_TIERS) and labels == {TRIAL_TIERS[stars-1]}:
                    tier = TRIAL_TIERS[stars-1]
        if tier is not None or has_dots:
            if kind == "left" and found:
                has_dots |= found.pop().has_dots
            found.append(TrialDivider(cx, tier, has_dots, kind))
    if read_trial_top_tabs(frame).active_tier == "小白" and any(
        d.kind == "left" and d.has_dots or d.kind == "gap" and d.tier == "菜鸟" for d in found
    ):
        found = [TrialDivider(max(0, col_xs[0] - round(84 * scale)), "小白", any(d.has_dots and d.kind == "left" for d in found),
                              "left"), *(d for d in found if d.kind != "left")]
    return tuple(found)


def is_trial_left_origin(
    frame: np.ndarray,
    ev: Evidence,
    *,
    reread: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
    read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
) -> bool:
    """Return True when the leftmost complete column is preceded by the ``小白`` origin divider."""
    boxes = detect_trial_cards(frame)
    if not boxes:
        return False
    divs = detect_trial_dividers(frame, ev, boxes, reread=reread, read_line=read_line)
    left_div = next((d for d in divs if d.kind == "left"), None)
    return left_div is not None and left_div.tier == TRIAL_TIERS[0]


def is_trial_right_tail(
    frame: np.ndarray,
    boxes: Sequence[tuple[int, int, int, int]],
    dividers: Sequence[TrialDivider] = (),
) -> bool:
    """Return True when empty dark space past the last card exceeds a full divider gap."""
    if not boxes or any(d.kind == "right" for d in dividers):
        return False
    layout = layout_of_frame(frame)
    dy = layout.extra_height // 2
    scale = max(b[3] for b in boxes) / 227.0
    right = max(x + w for x, _, w, _ in boxes)
    if right >= layout.active_right - round(155 * scale):
        return False
    band = frame[199 + dy:652 + dy, right + 6:layout.active_right]
    return bool(band.size and float((band.max(axis=2) < 90).mean()) > 0.985)


def trial_swipe_points(
    frame: np.ndarray,
    direction: Literal["next", "prev"],
    wide: bool = False,
) -> tuple[tuple[int, int], tuple[int, int], int]:
    """Compute adaptive horizontal drag points from actual card geometry (zero hardcoded pitch)."""
    layout = layout_of_frame(frame)
    fw = int(frame.shape[1])
    boxes = detect_trial_cards(frame)
    card_w = max((b[2] for b in boxes), default=round(454 * layout.canvas_height / 720.0))
    col_xs: list[int] = []
    for x in sorted({b[0] for b in boxes}):
        if not col_xs or x - col_xs[-1] > 16:
            col_xs.append(x)
    from ..canvas_gestures import garage_gutter
    y_mid = garage_gutter(layout, boxes)
    target_left = round(layout.x_to_canvas(140, "center"))
    if direction == "next":
        if len(col_xs) >= 2:
            raw_shift = col_xs[1] - target_left
        elif len(col_xs) == 1 and col_xs[0] > target_left + 120:
            raw_shift = col_xs[0] - target_left
        else:
            raw_shift = round(card_w * 1.05)
        shift = max(round(card_w * 0.78), min(round(card_w * 1.35), raw_shift))
        start_x = min(fw - 110, max(shift + 120, round(layout.x_to_canvas(980, "center"))))
        end_x = max(90, start_x - shift)
        return (start_x, y_mid), (end_x, y_mid), 410
    shift = round(card_w * (1.55 if wide else 1.15))
    start_x = max(110, round(layout.x_to_canvas(240, "center")))
    end_x = min(fw - 110, start_x + shift)
    return (start_x, y_mid), (end_x, y_mid), 340 if wide else 390


def _read_trial_score(
    ev: Evidence, box: tuple[int, int, int, int], max_score: int | None,
    read_num: Callable[[tuple[int, int, int, int]], str], regulated: bool,
) -> tuple[int | None, bool]:
    local: list[str] = []

    def read_pill(roi):
        text = read_num(roi) or ""
        local.append(text)
        return text

    limit = max_score if type(max_score) is int else None
    score, bad = _read_card_score(ev, box, limit, read_pill)
    if bad:
        return None, True
    if score is None or score < 1000:
        # Widen the shared reader's crop slightly to recover clipped leading digits.
        reread = current_score(read_pill(card_roi(box, 22, 33, 73, 33)))
        if reread is not None:
            if (score is not None and score != reread) or (limit and reread > limit):
                return None, True
            score = reread
    badge = card_region(box, 370, 180, 454, 227)
    if not (regulated and limit is not None and limit >= 1000
            and any(w.text in ("最高", "MAX") for w in ev.region(badge))):
        return score, False
    if score is not None and score < 1000 and str(limit).endswith(str(score)):
        score = None  # A partial gold pill still needs every observed suffix to agree.
    if score is not None and score != limit:
        return None, True
    # Missing leading white digits on gold are recoverable only with matching evidence.
    texts = [w.text for w in ev.region(card_region(box, 10, 28, 201, 86), 0.0)]
    for text in texts + local:
        digits = "".join(c for c in text if c.isdecimal())
        if len(digits) == 4 and digits != str(limit):
            return None, True
        if score is None and digits and not (2 <= len(digits) <= 3 and str(limit).endswith(digits)):
            return None, True
    return limit, False


class TrialCardReader(CardReader):
    """Multi-column Trial Challenge card reader with tier-divider binding and orange-ribbon support."""

    def __init__(self, root: Path, *, player_league: str):
        super().__init__(root, grade_filter=None, use_loot_templates=False, tap_offset=(144, 125))
        eff = TRIAL_TIERS[0] if player_league == "未排名" else player_league
        self.player_league = eff if eff in TRIAL_TIERS else None
        self.max_tier_idx = TRIAL_TIERS.index(eff) if eff in TRIAL_TIERS else -1
        self._carry_tier: str | None = None
        self._known_tiers: dict[str, str] = {}
        self.last_locked_tier_reached: bool = False
        self.last_at_origin = False
        self.last_at_tail: bool = False
        self.last_active_tier: str | None = None

    def _assign_column_tiers(
        self,
        boxes: Sequence[tuple[int, int, int, int]],
        dividers: Sequence[TrialDivider],
    ) -> dict[int, str | None]:
        """Map each column left-edge to its resolved tier (or ``None`` if divider unread)."""
        col_xs: list[int] = []
        for x in sorted({b[0] for b in boxes}):
            if not col_xs or x - col_xs[-1] > 16:
                col_xs.append(x)
        assigned: dict[int, str | None] = {}
        left_div = next((d for d in dividers if d.kind == "left"), None)
        first_gap = next((d for d in dividers if d.kind == "gap"), None)
        if left_div is not None:
            cur = left_div.tier
        elif (self._carry_tier in TRIAL_TIERS and first_gap is not None and first_gap.tier in TRIAL_TIERS
              and TRIAL_TIERS.index(self._carry_tier) >= TRIAL_TIERS.index(first_gap.tier)):
            cur = None
        else:
            cur = self._carry_tier
        for idx, cx in enumerate(col_xs):
            if idx > 0:
                prev_x = col_xs[idx - 1]
                gap_div = next((d for d in dividers if d.kind == "gap" and prev_x < d.x < cx), None)
                if gap_div is not None:
                    cur = gap_div.tier
            assigned[cx] = cur
        if cur is not None:
            self._carry_tier = cur
        return assigned

    def _col_key(self, x: int, col_tiers: dict[int, str | None]) -> str | None:
        for cx, tier in col_tiers.items():
            if abs(x - cx) <= 16:
                return tier
        return None

    def _read_one_card(
        self, frame: np.ndarray, ev: Evidence, row_list: list[dict],
        box: tuple[int, int, int, int], slot: int, col_tiers: dict[int, str | None],
        cat_values: list[dict[str, Any]], league_hint: Any,
        read_num: Callable[[tuple[int, int, int, int]], str],
        reread_roi: Callable[[tuple[int, int, int, int]], list[dict]] | None,
    ) -> CarCandidate:
        x, y, w, h = box
        tap_pt = tuple(card_roi(box, self.tap_offset[0], self.tap_offset[1], 0, 0)[:2])
        name_roi = card_roi(box, 305, 122, 135, 52)
        names = [r for r in row_list if _in_roi(r, name_roi)]
        card_cat = filter_catalog_for_lego(
            cat_values, True if is_lego_technic_card(row_list, box) else None
        )
        veh = match_vehicle(names, card_cat, league_hint)
        if not veh or veh["confidence"] < .87:
            # OCR often changes the final zero in a numeric model code to O.
            digits = [dict(r, text=re.sub(r"(?<=\d)[Oo]\b", "0", r["text"])) for r in names]
            if digits != names:
                veh = match_vehicle(digits, card_cat, league_hint) or veh
        if reread_roi is not None and (veh is None or veh["confidence"] < 0.98):
            local = match_vehicle(reread_roi(name_roi), card_cat, league_hint)
            if local is not None and (veh is None or local["confidence"] >= 0.90):
                veh = local
        if reread_roi is not None and (veh is None or veh["confidence"] < .87):
            model = reread_roi(card_roi(box, 316, 143, 113, 21))
            veh = match_vehicle(model, card_cat, league_hint) or veh
        vid = str(veh["id"]) if veh and veh.get("confidence", 0.0) >= 0.87 else None
        tier = self._col_key(x, col_tiers)
        if tier is None and vid is not None:
            tier = self._known_tiers.get(vid)
        elif tier is not None and vid is not None:
            self._known_tiers[vid] = tier
        pair = trial_fuel(ev, frame, box, read_num, reread_roi)
        fuel_cur, fuel_cap = pair or (None, None)
        if tier in TRIAL_TIERS and self.max_tier_idx >= 0 and TRIAL_TIERS.index(tier) > self.max_tier_idx:
            title = self.catalog.get(vid, {}).get("title") if vid else None
            return CarCandidate(
                vid, title, None, None, fuel_cur, fuel_cap, None, None, tap_pt, box,
                playable=False, uncertain=False, reason="higher_league", slot=slot, tier=tier,
            )
        if vid is None:
            return CarCandidate(
                None, None, None, None, None, None, None, None, tap_pt, box,
                playable=False, uncertain=True, reason="identity_unknown", slot=slot, tier=tier,
            )
        cat_entry = self.catalog.get(vid, {})
        title = cat_entry.get("title") or veh.get("title")
        max_score, max_stars = cat_entry.get("maximum"), cat_entry.get("max_stars")
        labels = "".join(t for t, _, _ in words_in(ev, (x, y, x + w, y + h), 0.0))
        regulated = is_regulated_ribbon(frame, box, labels)
        if _locked(ev, frame, box, labels, pair) or (not regulated and _card_warning_ribbon(frame, box)):
            return CarCandidate(
                vid, title, None, max_score, 0, None, None, max_stars, tap_pt, box,
                playable=False, uncertain=False, reason="locked_or_upgrade", slot=slot,
                tier=tier, regulated=regulated,
            )
        if tier is None or self.max_tier_idx < 0:
            return CarCandidate(
                vid, title, None, max_score, None, None, None, max_stars, tap_pt, box,
                playable=False, uncertain=True, reason="league_unverified", slot=slot,
                tier=tier, regulated=regulated,
            )
        score, score_bad = _read_trial_score(ev, box, max_score, read_num, regulated)
        if fuel_cur is None or score_bad or score is None:
            why = "score_conflict" if (score_bad or score is None) else "fuel_unverified"
            return CarCandidate(
                vid, title, score, max_score, fuel_cur, fuel_cap, None, max_stars, tap_pt, box,
                playable=False, uncertain=True, reason=why, slot=slot, tier=tier, regulated=regulated,
            )
        return CarCandidate(
            vid, title, score, max_score, fuel_cur, fuel_cap, None, max_stars, tap_pt, box,
            playable=(fuel_cur > 0), uncertain=False,
            reason="ready" if fuel_cur > 0 else "no_fuel", slot=slot, tier=tier, regulated=regulated,
        )

    def read_visible(
        self,
        frame: np.ndarray,
        rows: tuple[dict, ...] | list[dict],
        *,
        reread_roi: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        read_line: Callable[[tuple[int, int, int, int]], list[dict]] | None = None,
        slot_offset: int = 0,
    ) -> tuple[CarCandidate, ...]:
        if frame is None or not hasattr(frame, "shape"):
            return ()
        row_list = list(rows)
        ev = Evidence.for_frame(row_list, frame)
        read_num = self._number_reader(frame, reread_roi, read_line)
        self.last_at_origin = False
        self.last_active_tier = read_trial_top_tabs(frame).active_tier
        boxes = detect_trial_cards(frame)
        if not boxes:
            self.last_at_tail = False
            self.last_locked_tier_reached = False
            return ()
        dividers = detect_trial_dividers(frame, ev, boxes, reread=reread_roi, read_line=read_line)
        self.last_at_tail = is_trial_right_tail(frame, boxes, dividers)
        self.last_at_origin = any(d.kind == "left" and d.tier == "小白" for d in dividers)
        if self.last_at_tail and self.last_active_tier == "小白" and not any(d.kind == "left" for d in dividers):
            dividers = (TrialDivider(0, "小白", False, "left"), *dividers)
        self.last_locked_tier_reached = any(
            d.tier in TRIAL_TIERS and TRIAL_TIERS.index(d.tier) > self.max_tier_idx
            for d in dividers
        ) if self.max_tier_idx >= 0 else False
        col_tiers = self._assign_column_tiers(boxes, dividers)
        cat_values = list(self.catalog.values())
        league_hint = selected_league(frame)
        return tuple(
            self._read_one_card(
                frame, ev, row_list, box, slot_offset + idx, col_tiers, cat_values, league_hint, read_num, reread_roi,
            )
            for idx, box in enumerate(boxes, start=1)
        )


def _in_roi(item: dict[str, Any], roi: tuple[int, int, int, int]) -> bool:
    box = item.get("box")
    if not box or len(box) != 4:
        return False
    cx, cy = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
    return roi[0] <= cx <= roi[0] + roi[2] and roi[1] <= cy <= roi[1] + roi[3]
