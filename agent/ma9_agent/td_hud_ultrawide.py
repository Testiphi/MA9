"""Ultrawide (20:9 / 1600x720) in-race HUD geometry & pure-accessibility TouchDrive helpers.

Asphalt 9 CN on 20:9 ultrawide viewports (2400x1080 -> 1600x720) renders the race HUD at
~1.20x scale with horizontal safe-area insets (~28-52px inward from left/right edges).
These helpers inverse-map the measured 20:9 HUD regions back into canonical 1280x720
template space without altering 16:9 or Y700 16:10 behavior.
"""
from __future__ import annotations

from typing import Any, Mapping

import cv2
import numpy as np

from .viewport import ViewportLayout, to_height_720p

_UW_HUD_SCALE = 1.20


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
    sh, sw = scaled.shape[:2]
    tw, th = x1 - x0, y1 - y0
    if sw <= 1320 or sh < 700 or tw <= 0 or th <= 0:
        return None
    sx = sw / 1600.0
    sc = _UW_HUD_SCALE
    w_src, h_src = max(1, round(tw * sc)), max(1, round(th * sc))
    if anchor == "center":
        cx = sw / 2.0 + ((x0 + x1) / 2.0 - 640.0) * sc
        lx0 = round(cx - w_src / 2.0)
        ly0 = max(0, round(y0 * sc) - (4 if y0 <= 35 else 0))
    elif anchor == "left":
        if x0 >= 150 and y1 <= 100:
            # Wide horizontal progress band covering 0..75px cutout insets across 19:9..21:9.
            lx0 = max(0, round(185.0 * sx))
            lx1 = min(sw, round(385.0 * sx))
            ly0 = max(0, min(sh - h_src, round(y0 * sc)))
            crop = scaled[ly0 : ly0 + h_src, lx0:lx1, :3]
            if crop.shape[0] < 2 or crop.shape[1] < 2:
                return None
            out_w = max(tw, round(crop.shape[1] / sc))
            return cv2.resize(crop, (out_w, th), interpolation=cv2.INTER_AREA)
        elif y0 >= 150 and x0 <= 60:
            # Left minimap crop: 1.20x + 40px safe inset -> [198:300, 94:316]
            lx0 = round(x0 * sc + 40.0 * sx)
            ly0 = max(0, round(y0 * sc) - 6)
        else:
            lx0, ly0 = round(x0 * sc), round(y0 * sc)
    elif anchor == "right":
        lx0 = sw - round((1280 - x0) * sc) - round(45.0 * sx)
        ly0 = round(y0 * sc)
    else:
        return None
    lx0 = max(0, min(sw - w_src, lx0))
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
    scaled, _ = to_height_720p(arr[:, :, :3])
    sh, sw = scaled.shape[:2]
    sx = sw / 1600.0
    x0, x1 = max(0, round(70 * sx)), min(sw, round(280 * sx))
    y0, y1 = max(0, 220), min(sh, 330)
    patch = scaled[y0:y1, x0:x1]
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


def _scan_uw_pause_bars(rgb: np.ndarray, sx: float) -> bool:
    """Scan top-left y=34..84, x=16..200 for twin vertical white pause bars + dark center gap."""
    sh, sw = rgb.shape[:2]
    x0, x1 = max(0, round(16 * sx)), min(sw, round(200 * sx))
    if sh < 84 or x1 - x0 < 30:
        return False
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


def _scan_uw_pink_badge(rgb: np.ndarray, sx: float) -> int:
    """Scan top-right y=85..175, x=sw-380..sw-16 for the pink speed/time badge pixel cluster."""
    sh, sw = rgb.shape[:2]
    x0, x1 = max(0, sw - round(380 * sx)), max(1, sw - round(16 * sx))
    if sh < 175 or x1 - x0 < 160:
        return 0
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
    scaled, _ = to_height_720p(arr[:, :, :3])
    sx = scaled.shape[1] / 1600.0
    rgb = scaled[:, :, ::-1].astype(np.int16) if bgr else scaled.astype(np.int16)

    pause_hit = bool(base_pause) or _scan_uw_pause_bars(rgb, sx)
    if not pause_hit and rgb.shape[0] > 53 and rgb.shape[1] > 71:
        min_bar = int(min(rgb[53, 51].min(), rgb[53, 71].min()))
        pause_hit = min_bar >= 205 and int(rgb[53, 60].max()) <= (min_bar - 40)
    unscaled_pink = 0
    dx = rgb.shape[1] - 1280
    if dx > 0 and rgb.shape[0] > 127:
        for px, py in ((1071, 98), (1071, 127), (1255, 98), (1255, 127)):
            r, g, b = int(rgb[py, px + dx, 0]), int(rgb[py, px + dx, 1]), int(rgb[py, px + dx, 2])
            if r >= 190 and g <= 65 and 50 <= b <= 150:
                unscaled_pink += 1
    pink_hits = max(int(base_pink), _scan_uw_pink_badge(rgb, sx), unscaled_pink)
    rim_hits = max(int(base_rim), ultrawide_minimap_rim_hits(scaled, bgr=bgr))
    alive = pause_hit or (pink_hits >= 3) or (rim_hits >= 4)
    return alive, pause_hit, pink_hits, rim_hits


_CLASSIC_UW_CENTERS: tuple[int, ...] = (704, 770, 836, 902, 968, 1035, 1101, 1167, 1233)
_CLASSIC_UW_CUTOUT_CENTERS: tuple[int, ...] = (744, 807, 871, 934, 998, 1061, 1125, 1188, 1252)


def has_ultrawide_league_underline(frame: np.ndarray) -> bool:
    """Return True if any 20:9 1.25x league/trial shield slot has a pink underline at y=176..192."""
    fh, fw = frame.shape[:2]
    if fh < 200 or fw <= 1320:
        return False
    sx = fw / 1600.0
    for centers in (_CLASSIC_UW_CENTERS, _CLASSIC_UW_CUTOUT_CENTERS):
        for ref_x in centers:
            cx = round(ref_x * sx)
            if cx < 22 or cx + 22 >= fw:
                continue
            bar = frame[176:192, cx - 20 : cx + 21]
            b, g, r = bar[:, :, 0], bar[:, :, 1], bar[:, :, 2]
            if float(((r >= 190) & (g < 80) & (b >= 55)).mean()) >= 0.08:
                return True
    return False


def _selected_league_ultrawide_pair(frame: np.ndarray) -> tuple[Any, tuple[int, ...]] | None:
    """Detect the active pink underline among the 9 scaled Classic league shields on 20:9 frames."""
    from .models import League

    fh, fw = frame.shape[:2]
    if fh < 200 or fw <= 1320:
        return None
    sx = fw / 1600.0
    for centers in (_CLASSIC_UW_CENTERS, _CLASSIC_UW_CUTOUT_CENTERS):
        # Require >=3 of the left-4 Classic shield icons so 5-tab Trial garages never false-match.
        left_icons = sum(
            1 for ref_x in centers[:4]
            if (cx := round(ref_x * sx)) >= 16 and cx + 16 < fw
            and float((frame[124:176, cx - 15 : cx + 15, 2] > 110).mean()) > 0.06
        )
        if left_icons < 3:
            continue
        matches: list[League] = []
        for league, ref_x in zip(League, centers):
            cx = round(ref_x * sx)
            if cx < 22 or cx + 22 >= fw:
                continue
            bar = frame[176:192, cx - 20 : cx + 21]
            b, g, r = bar[:, :, 0], bar[:, :, 1], bar[:, :, 2]
            if float(((r >= 190) & (g < 80) & (b >= 55)).mean()) >= 0.08:
                matches.append(league)
        if len(matches) == 1:
            return matches[0], centers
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
    found = _selected_league_ultrawide_pair(frame_bgr)
    if found is None:
        return None
    lg, centers = found
    fh, fw = frame_bgr.shape[:2]
    sx = fw / 1600.0
    bx0, bx1 = max(0, round((centers[0] - 34) * sx)), min(fw, round((centers[-1] + 34) * sx))
    bar = frame_bgr[124:176, bx0:bx1]
    if bar.size == 0:
        return None
    dark_frac = float(np.mean((bar[:, :, 2] <= 55) & (bar[:, :, 1] <= 75) & (bar[:, :, 0] <= 110)))
    if dark_frac < 0.50:
        return None
    lx = round(centers[int(lg)] * sx)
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
    inset = round(52.0 * layout.canvas_width / 1600.0)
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
