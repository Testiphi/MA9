"""Ultrawide (20:9 / 1600x720) in-race HUD geometry & pure-accessibility TouchDrive helpers.

Asphalt 9 CN on 20:9 ultrawide viewports (2400x1080 -> 1600x720) renders the race HUD at
~1.20x scale with horizontal safe-area insets (~28-52px inward from left/right edges).
These helpers inverse-map the measured 20:9 HUD regions back into canonical 1280x720
template space without altering 16:9 or Y700 16:10 behavior.
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from .viewport import REF_WIDTH, ViewportLayout, layout_of_frame, to_height_720p

_UW_HUD_SCALE = 1.20


def _hud_layout(scaled):
    # The HUD reader passes a full [:, :, :3] view. Preserve its capture insets
    # without transferring geometry to a crop, flip or resized image.
    layout = layout_of_frame(scaled)
    if layout.safe_inset_left or layout.safe_inset_right:
        return layout
    source = scaled.base
    if isinstance(source, np.ndarray) and source.shape == scaled.shape and source.strides == scaled.strides:
        return layout_of_frame(source)
    return layout


def crop_ultrawide_hud_720p(
    scaled: np.ndarray,
    y0: int,
    y1: int,
    x0: int,
    x1: int,
    *,
    anchor: str,
) -> np.ndarray | None:
    """Inverse-map a 20:9 scaled HUD crop back to canonical ``(y1-y0, x1-x0)`` 1.0x BGR pixels."""
    sh = scaled.shape[0]
    tw, th = x1 - x0, y1 - y0
    if sh < 700 or tw <= 0 or th <= 0:
        return None
    layout = _hud_layout(scaled)
    if not layout.is_ultrawide or layout.active_width <= layout.safe_inset_left + layout.safe_inset_right:
        return None
    left = round(layout.x_to_canvas(0, "left"))
    right = round(layout.x_to_canvas(REF_WIDTH, "right"))
    sc = _UW_HUD_SCALE
    w_src, h_src = max(1, round(tw * sc)), max(1, round(th * sc))
    if anchor == "center":
        cx = layout.x_to_canvas(REF_WIDTH / 2, "center") + (x0 + x1 - REF_WIDTH) * sc / 2
        lx0 = round(cx - w_src / 2.0)
        ly0 = max(0, round(y0 * sc) - (4 if y0 <= 35 else 0))
    elif anchor == "left":
        if x0 >= 150 and y1 <= 100:
            # Keep the glyph search width constant even on longer displays.
            lx0, lx1 = left + 185, min(right, left + 385)
            ly0 = max(0, min(sh - h_src, round(y0 * sc)))
            crop = scaled[ly0 : ly0 + h_src, lx0:lx1, :3]
            if crop.shape[0] < 2 or crop.shape[1] < 2:
                return None
            out_w = max(tw, round(crop.shape[1] / sc))
            return cv2.resize(crop, (out_w, th), interpolation=cv2.INTER_AREA)
        elif y0 >= 150 and x0 <= 60:
            # The artwork has its own minimum margin even on an uncut display.
            lx0 = max(left, layout.active_left + 40) + round(x0 * sc)
            ly0 = max(0, round(y0 * sc) - 6)
        else:
            lx0, ly0 = left + round(x0 * sc), round(y0 * sc)
    elif anchor == "right":
        lx0 = min(right, layout.active_right - 45) - round((REF_WIDTH - x0) * sc)
        ly0 = round(y0 * sc)
    else:
        return None
    if right - left < w_src:
        return None
    lx0 = max(left, min(right - w_src, lx0))
    ly0 = max(0, min(sh - h_src, ly0))
    crop = scaled[ly0 : ly0 + h_src, lx0 : lx0 + w_src, :3]
    if crop.shape[0] < 2 or crop.shape[1] < 2:
        return None
    return cv2.resize(crop, (tw, th), interpolation=cv2.INTER_AREA)


def ultrawide_minimap_rim_hits(frame: np.ndarray, *, bgr: bool = True) -> int:
    """Count red-rimmed yellow player-arrow strength (0..6) across the 19:9..21:9 minimap band."""
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3 or arr.shape[0] <= 0 or arr.shape[1] / arr.shape[0] <= 1.82:
        return 0
    scaled, layout = to_height_720p(arr)
    if not layout.is_ultrawide:
        return 0
    x0, x1 = (round(layout.x_to_canvas(x, "left")) for x in (70, 280))
    patch = scaled[220:330, x0:x1, :3]
    if patch.size == 0:
        return 0
    rgb = patch[:, :, ::-1].astype(np.int16) if bgr else patch.astype(np.int16)
    red_mask = ((rgb[:, :, 0] >= 185) & (rgb[:, :, 1] <= 75) & ((rgb[:, :, 0] - rgb[:, :, 2]) >= 75)).astype(np.uint8)
    yellow_mask = (rgb[:, :, 0] >= 190) & (rgb[:, :, 1] >= 135) & (rgb[:, :, 2] <= 80)
    _, _, stats, _ = cv2.connectedComponentsWithStats(red_mask)
    best_cnt = 0
    for lx, ly, cw, ch, area in stats[1:]:
        if 24 <= cw <= 70 and 14 <= ch <= 55 and area >= 90 and (area / max(1, cw * ch)) <= 0.55:
            if int(yellow_mask[ly : ly + ch, lx : lx + cw].sum()) >= 120 and area > best_cnt:
                best_cnt = int(area)
    return min(6, best_cnt // 12)


def _scan_uw_pause_bars(rgb: np.ndarray, layout: ViewportLayout) -> bool:
    """Scan top-left y=34..84, x=16..200 for twin vertical white pause bars + dark center gap."""
    x0, x1 = (round(layout.x_to_canvas(x, "left")) for x in (16, 200))
    band = rgb[34:84, x0:x1]
    white_col = (band.min(axis=2) >= 205).mean(axis=0)
    runs: list[tuple[int, int]] = []
    in_run, start = False, 0
    for i, frac in enumerate(white_col):
        if frac >= 0.45 and not in_run:
            in_run, start = True, i
        elif frac < 0.45 and in_run:
            in_run = False
            if 4 <= i - start <= 22:
                runs.append((start, i))
    if in_run and 4 <= len(white_col) - start <= 22:
        runs.append((start, len(white_col)))
    for i in range(len(runs) - 1):
        l1, r1 = runs[i]
        l2, r2 = runs[i + 1]
        gap_w = l2 - r1
        if 3 <= gap_w <= 18 and abs((r1 - l1) - (r2 - l2)) <= 6:
            row_white = (
                (band[:, l1:r1].min(axis=2).mean(axis=1) >= 200.0)
                & (band[:, l2:r2].min(axis=2).mean(axis=1) >= 200.0)
            )
            if int(row_white.sum()) < 22:
                continue
            sub = band[row_white]
            min_bar = min(float(sub[:, l1:r1].mean(axis=(0, 1)).min()),
                          float(sub[:, l2:r2].mean(axis=(0, 1)).min()))
            max_gap = float(sub[:, r1:l2].mean(axis=(0, 1)).max())
            if min_bar >= 205.0 and max_gap <= (min_bar - 40.0):
                return True
    return False


def _scan_uw_pink_badge(rgb: np.ndarray, layout: ViewportLayout) -> int:
    """Scan top-right y=85..175, x=sw-380..sw-16 for the pink speed/time badge pixel cluster."""
    x0, x1 = (round(layout.x_to_canvas(REF_WIDTH - d, "right")) for d in (380, 16))
    band = rgb[85:175, x0:x1]
    pink = ((band[:, :, 0] >= 190) & (band[:, :, 1] <= 65)
            & (band[:, :, 2] >= 50) & (band[:, :, 2] <= 150)).astype(np.uint8)
    closed = cv2.morphologyEx(pink, cv2.MORPH_CLOSE, np.ones((5, 11), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(closed)
    for lx, ly, cw, ch, _ in stats[1:]:
        if cw >= 175 and 30 <= ch <= 58:
            raw_pink = int(pink[ly : ly + ch, lx : lx + cw].sum())
            if raw_pink >= 3600 and (raw_pink / max(1, cw * ch)) >= 0.45:
                return 4 if raw_pink >= 4200 else 3
    return 0


def is_race_hud_alive_ultrawide(
    frame: np.ndarray,
    *,
    bgr: bool = True,
    base_pause: bool = False,
    base_pink: int = 0,
    base_rim: int = 0,
) -> tuple[bool, bool, int, int]:
    """Detect ultrawide (19:9..21:9) pause bars, top-right pink speed badge, and minimap arrow."""
    arr = np.asarray(frame)
    scaled, layout = to_height_720p(arr)
    if not layout.is_ultrawide:
        return base_pause or base_pink >= 3 or base_rim >= 4, base_pause, base_pink, base_rim
    scaled = scaled if scaled.shape[2] == 3 else scaled[:, :, :3]
    rgb = scaled[:, :, ::-1].astype(np.int16) if bgr else scaled.astype(np.int16)

    pause_hit = bool(base_pause) or _scan_uw_pause_bars(rgb, layout)
    if not pause_hit:
        a, gap, b = (layout.point_to_canvas((x, 53), "left")[0] for x in (51, 60, 71))
        min_bar = int(min(rgb[53, a].min(), rgb[53, b].min()))
        pause_hit = min_bar >= 205 and int(rgb[53, gap].max()) <= (min_bar - 40)
    unscaled_pink = 0
    for ref in ((1071, 98), (1071, 127), (1255, 98), (1255, 127)):
        px, py = layout.point_to_canvas(ref, "right")
        r, g, b = rgb[py, px]
        if r >= 190 and g <= 65 and 50 <= b <= 150:
            unscaled_pink += 1
    pink_hits = max(int(base_pink), _scan_uw_pink_badge(rgb, layout), unscaled_pink)
    rim_hits = max(int(base_rim), ultrawide_minimap_rim_hits(scaled, bgr=bgr))
    alive = pause_hit or (pink_hits >= 3) or (rim_hits >= 4)
    return alive, pause_hit, pink_hits, rim_hits


_CLASSIC_UW_CENTERS: tuple[int, ...] = (704, 770, 836, 902, 968, 1035, 1101, 1167, 1233)
# Legacy tap references consumed by mp_classic_screen.league_tab_point only.
_CLASSIC_UW_CUTOUT_CENTERS: tuple[int, ...] = (744, 807, 871, 934, 998, 1061, 1125, 1188, 1252)


def ultrawide_shield_centers(frame: np.ndarray, layout: ViewportLayout) -> tuple[int, ...]:
    """Anchor the strip on the safe center, then refine with five regularly spaced icons."""
    left, right = layout.safe_inset_left, layout.safe_inset_right
    mid = layout.x_to_canvas(REF_WIDTH / 2, "center") + (left - right) / 2
    # Relative to the measured HUD center. Extra screen width does not stretch icons.
    projected = tuple(round(mid + (x - 800)) for x in _CLASSIC_UW_CENTERS)
    pitch = (projected[-1] - projected[0]) / 8
    # Cropped recordings can lack OS inset metadata. Use only a complete, regular
    # right group, shared by Trial and Classic. Never infer selection from icon color.
    icons = (frame[124:176, :, 2] > 110).mean(axis=0) > .18
    edges = np.flatnonzero(np.diff(np.r_[False, icons, False]))
    xs = [int(a + b) // 2 for a, b in edges.reshape(-1, 2) if .12 * pitch <= b - a <= .8 * pitch]
    groups = []
    for i in range(len(xs) - 4):
        group = xs[i:i + 5]
        if abs(group[0] - projected[4]) > .8 * pitch:
            continue
        if all(.85 * pitch <= b - a <= 1.15 * pitch for a, b in zip(group, group[1:])):
            if i >= 4 and all(.85 * pitch <= b - a <= 1.15 * pitch for a, b in zip(xs[i-4:i], xs[i-3:i+1])):
                return tuple(xs[i-4:i+5])
            groups.append(group)
    if len(groups) != 1:
        return projected
    tabs = groups[0]
    step = (tabs[-1] - tabs[0]) / 4
    return tuple(round(tabs[0] - i * step) for i in range(4, 0, -1)) + tuple(tabs)


def _underlines(frame, centers):
    for i, cx in enumerate(centers):
        if cx < 22 or cx + 22 >= frame.shape[1]:
            continue
        bar = frame[176:192, cx - 20:cx + 21]
        b, g, r = bar[:, :, 0], bar[:, :, 1], bar[:, :, 2]
        if float(((r >= 190) & (g < 80) & (b >= 55)).mean()) >= .08:
            yield i


def has_ultrawide_league_underline(frame: np.ndarray) -> bool:
    """Guard both the Classic strip and the shorter Trial strip."""
    layout = layout_of_frame(frame)
    if frame.shape[0] < 200 or not layout.is_ultrawide:
        return False
    return next(_underlines(frame, ultrawide_shield_centers(frame, layout)), None) is not None


def _selected_league_ultrawide_pair(frame: np.ndarray, layout=None) -> tuple[Any, tuple[int, ...]] | None:
    from .models import League

    layout = layout or layout_of_frame(frame)
    if frame.shape[0] < 200 or not layout.is_ultrawide:
        return None
    centers = ultrawide_shield_centers(frame, layout)
    # Require at least three left icons to exclude the five-tab Trial strip.
    left_icons = sum(1 for cx in centers[:4] if 16 <= cx < frame.shape[1] - 16
                     and float((frame[124:176, cx - 15:cx + 15, 2] > 110).mean()) > .06)
    matches = list(_underlines(frame, centers))
    if left_icons >= 3 and len(matches) == 1:
        return list(League)[matches[0]], centers
    return None


def selected_league_ultrawide(frame: np.ndarray) -> Any:
    """Detect the active pink underline among the 9 scaled Classic league shields on 20:9 frames."""
    found = _selected_league_ultrawide_pair(frame)
    return found[0] if found is not None else None


def mp_car_list_league_ultrawide(
    frame_bgr: np.ndarray,
    layout: ViewportLayout,
    lime_fn: Any,
    play_btn_roi: tuple[int, int, int, int],
) -> Any:
    """Hardened 20:9 Classic 9-league detector with dark header, sweep guard, and no Start button."""
    found = _selected_league_ultrawide_pair(frame_bgr, layout)
    if found is None:
        return None
    lg, centers = found
    fw = frame_bgr.shape[1]
    bx0, bx1 = max(0, centers[0] - 34), min(fw, centers[-1] + 34)
    bar = frame_bgr[124:176, bx0:bx1]
    if bar.size == 0:
        return None
    dark_frac = float(np.mean((bar[:, :, 2] <= 55) & (bar[:, :, 1] <= 75) & (bar[:, :, 0] <= 110)))
    if dark_frac < 0.50:
        return None
    lx = centers[int(lg)]
    below = frame_bgr[192:206, max(0, lx - 18) : min(fw, lx + 19)]
    if below.size:
        b, g, r = below.transpose(2, 0, 1)
        if float(((r >= 190) & (g < 80) & (b >= 55)).mean()) >= 0.50:
            return None
    px, py, pw, ph = layout.roi_xywh_to_canvas(play_btn_roi, "right", v_anchor="bottom")
    if lime_fn(frame_bgr[py : py + ph, px : px + pw]) >= 0.45:
        return None
    return lg


def project_td_coords_ultrawide(
    layout: ViewportLayout,
    projected: dict[str, tuple[int, int]],
) -> dict[str, tuple[int, int]]:
    """Inset 20:9 brake/drift and nitro touch targets inward onto the measured on-screen circles."""
    if not layout.is_ultrawide or layout.safe_inset_left > 0 or layout.safe_inset_right > 0:
        return projected
    inset = 52  # Normalized HUD art, independent of the width added by Expand.
    out = dict(projected)
    if "brake_drift" in out:
        bx, by = out["brake_drift"]
        out["brake_drift"] = (min(layout.canvas_width - 40, bx + inset), min(layout.canvas_height - 40, by + 5))
    if "nitro" in out:
        nx, ny = out["nitro"]
        out["nitro"] = (max(40, nx - inset), min(layout.canvas_height - 40, ny + 5))
    return out


def record_single_touch_exception(actuator: Any, exc: Exception) -> None:
    """Safely record a transient Accessibility gesture error without crashing the whole race."""
    bucket = getattr(actuator, "_a11y_exceptions", None)
    if isinstance(bucket, list) and len(bucket) < 32:
        bucket.append([0, "a11y_input_error", str(exc)[:48]])
    actuator.drift_held = False
    try:
        actuator._touch_up(contact=1)
    except Exception:
        pass
