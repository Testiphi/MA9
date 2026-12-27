"""Locate the local HUD percent glyph before decoding its adjacent digit slots."""
from __future__ import annotations

import cv2
import numpy as np

from .viewport import to_height_720p


def _norm_vec(patch: np.ndarray) -> tuple[np.ndarray, float]:
    """Zero-mean unit-norm flattened vector plus foreground contrast range."""
    bg = float(np.percentile(patch, 25))
    fg = np.clip(patch - bg, 0.0, 255.0)
    contrast = float(fg.max())
    flat = fg.reshape(-1)
    zm = flat - float(flat.mean())
    norm = float(np.linalg.norm(zm))
    if norm < 1e-4:
        return np.zeros_like(zm, dtype=np.float32), contrast
    return (zm / norm).astype(np.float32), contrast


def fixed_anchor(fg, y_lo, h_tpl, w_pct, pct_vec):
    """Keep the original aligned 16:9 / tablet counter and its contrast veto."""
    # 1. Locate '%' anchor horizontally across x=32..64 (wider band on ultrawide cutout insets)
    y0_nom = y_lo
    best_xp, best_yp, best_psc = -1, y0_nom, -1.0
    for xp in range(32, max(65, fg.shape[1] - w_pct + 1)):
        if xp + w_pct > fg.shape[1]:
            break
        vec, contrast = _norm_vec(fg[y0_nom : y0_nom + h_tpl, xp : xp + w_pct])
        if contrast < 32.0:
            continue
        sc = float(pct_vec @ vec)
        if sc > best_psc:
            best_psc = sc
            best_xp = xp

    # Refine vertical offset +-1px around best '%' anchor
    if best_xp >= 0:
        for dy in (-1, 1):
            yy = y0_nom + dy
            if 0 <= yy and yy + h_tpl <= fg.shape[0]:
                vec, contrast = _norm_vec(fg[yy : yy + h_tpl, best_xp : best_xp + w_pct])
                if contrast >= 32.0:
                    sc = float(pct_vec @ vec)
                    if sc > best_psc:
                        best_psc = sc
                        best_yp = yy
    return fg, best_xp, best_yp, best_psc


def wide_anchor(frame, row_top, y_lo, h_tpl, w_pct, pct_vec):
    """Find % in one HUD row. Insets translate the counter independently of screen width."""
    canvas, layout = to_height_720p(frame)
    # Cover the number plus its glyph, with room for symmetric margins and the notch.
    # Bound the search to the left HUD panel and one of the two possible text lines.
    left = 140
    right = min(canvas.shape[1] // 3, 360 + max(100, layout.safe_inset_left))
    y = row_top + y_lo
    top = max(0, y - 5)
    bottom = round(1.28 * (y + h_tpl)) + 5
    panel = canvas[top:bottom, left:right, :3].astype(np.float32)
    white = np.clip(panel.min(axis=2) - 0.55 * np.ptp(panel, axis=2), 0, 255)
    pct = pct_vec.reshape(h_tpl, w_pct)
    best = (white, -1, 0, -1.0)
    # Resize the small crop, not the screen. The same transform aligns the adjacent digits.
    for scale in (1.0, 1.075, 1.15, 1.225, 1.275):
        fg = cv2.resize(white, None, fx=1/scale, fy=1/scale, interpolation=cv2.INTER_AREA)
        match = cv2.matchTemplate(fg, pct, cv2.TM_CCOEFF_NORMED)
        _, score, _, (x, line) = cv2.minMaxLoc(match[:, 32:])
        x += 32
        if score <= best[3]:
            continue
        vec, contrast = _norm_vec(fg[line:line+h_tpl, x:x+w_pct])
        if contrast >= 32:
            refined = float(pct_vec @ vec)
            if refined > best[3]:
                best = fg, x, line, refined
    return best
