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
            # Top-left progress counter ("路程 XX%"): 1.20x + 28px safe inset -> [65:103, 230:333]
            lx0 = round(x0 * sc + 28.0 * sx)
            ly0 = round(y0 * sc)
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
    """Count red player-arrow rim strength (0..6) in the 20:9 left minimap band."""
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3 or arr.shape[0] <= 0 or arr.shape[1] / arr.shape[0] <= 1.82:
        return 0
    scaled, _ = to_height_720p(arr[:, :, :3])
    sh, sw = scaled.shape[:2]
    sx = sw / 1600.0
    x0, x1 = max(0, round(180 * sx)), min(sw, round(228 * sx))
    y0, y1 = max(0, 266), min(sh, 306)
    patch = scaled[y0:y1, x0:x1]
    if patch.size == 0:
        return 0
    rgb = patch[:, :, ::-1].astype(np.int16) if bgr else patch.astype(np.int16)
    red_cnt = int(((rgb[:, :, 0] >= 185) & (rgb[:, :, 1] <= 75) & ((rgb[:, :, 0] - rgb[:, :, 2]) >= 75)).sum())
    return min(6, red_cnt // 12)


def is_race_hud_alive_ultrawide(
    frame: np.ndarray,
    *,
    bgr: bool = True,
    base_pause: bool = False,
    base_pink: int = 0,
    base_rim: int = 0,
) -> tuple[bool, bool, int, int]:
    """Detect 20:9 pause bars, top-right pink speed badge, and minimap red arrow rim."""
    arr = np.asarray(frame)
    scaled, _ = to_height_720p(arr[:, :, :3])
    sh, sw = scaled.shape[:2]
    sx = sw / 1600.0
    rgb = scaled[:, :, ::-1].astype(np.int16) if bgr else scaled.astype(np.int16)

    # Cue 1: Top-left pause '||' two bright white vertical bars with darker center gap
    pause_hit = bool(base_pause)
    if not pause_hit and sh >= 75 and sw >= round(135 * sx):
        y0, y1 = 45, 70
        l_bar = rgb[y0:y1, round(97 * sx) : round(105 * sx)]
        gap = rgb[y0:y1, round(109 * sx) : round(113 * sx)]
        r_bar = rgb[y0:y1, round(118 * sx) : round(126 * sx)]
        if l_bar.size and gap.size and r_bar.size:
            min_bar = min(float(l_bar.mean(axis=(0, 1)).min()), float(r_bar.mean(axis=(0, 1)).min()))
            max_gap = float(gap.mean(axis=(0, 1)).max())
            pause_hit = min_bar >= 205.0 and max_gap <= (min_bar - 40.0)

    # Cue 2: Top-right pink speed/time badge (measured 1310..1533, y=113..155 on 1600x720)
    pink_hits = int(base_pink)
    if sh >= 155 and sw >= 400:
        uw_pink = 0
        for dx_r, py in ((282, 118), (282, 148), (74, 118), (74, 148)):
            px = max(0, min(sw - 1, sw - round(dx_r * sx)))
            r, g, b = int(rgb[py, px, 0]), int(rgb[py, px, 1]), int(rgb[py, px, 2])
            if r >= 190 and g <= 65 and 50 <= b <= 150:
                uw_pink += 1
        pink_hits = max(pink_hits, uw_pink)

    # Cue 3: Left minimap player-arrow red rim
    rim_hits = max(int(base_rim), ultrawide_minimap_rim_hits(scaled, bgr=bgr))
    alive = pause_hit or (pink_hits >= 3) or (rim_hits >= 4)
    return alive, pause_hit, pink_hits, rim_hits


def project_td_coords_ultrawide(
    layout: ViewportLayout,
    projected: dict[str, tuple[int, int]],
) -> dict[str, tuple[int, int]]:
    """Inset 20:9 brake/drift and nitro touch targets inward onto the measured on-screen circles."""
    if not layout.is_ultrawide:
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
