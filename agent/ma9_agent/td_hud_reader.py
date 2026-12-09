"""Pure-NumPy zero-OCR race progress reader, 14px nitro-bar detector, and TD HUD facade.

Designed for millisecond-level race perception on canonical 16:9 frames
(``1280x720`` or ``1920x1080``, BGR by default to match MaaFramework/OpenCV):
  - ``TDProgressReader`` & ``MonotonicProgressTracker``: zero-mean NCC digit
    template matching in the top-left progress counter ROI (``y=54..86, x=168..254``),
    requiring no OCR engine, PyTorch, PIL, or SciPy.
  - ``read_nitro_bar``: 14px nitro bar strip (``y=38..52, x=438..842``) plus
    shockwave pink-border detector (``y=30..35`` & ``y=55..60``), classifying
    fill ratio, ``sw_ready``, ``nitro_stage``, and ``in_perfect_blue_zone``.
  - ``TDRouteIconDetector``: optional pure-NumPy 2-slot / 3-slot TouchDrive
    route icon counter and selected-slot detector.
  - ``TDHudReader``: unified facade emitting ``TDHudSnapshot`` for
    ``StrategyV2Controller``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .race_controller import ScreenState, StrategyV2Controller, TDControlCommand, TDHudSnapshot
from .race_strategy_schema import MAX_PROGRESS_JUMP, progress_is_acceptable

DEFAULT_PROGRESS_TEMPLATE_NPZ = (
    Path(__file__).resolve().parents[2] / "data" / "generated" / "td_progress_digits.npz"
)

_Y_IDX_1080 = (np.arange(720) * 1080 // 720).astype(np.intp)
_X_IDX_1080 = (np.arange(1280) * 1920 // 1280).astype(np.intp)


def resolve_progress_template_path(project_root: str | Path | None = None) -> Path:
    """Locate ``td_progress_digits.npz`` under an explicit root or the repository root."""
    if project_root is not None:
        candidate = Path(project_root) / "data" / "generated" / "td_progress_digits.npz"
        if candidate.is_file():
            return candidate
    if DEFAULT_PROGRESS_TEMPLATE_NPZ.is_file():
        return DEFAULT_PROGRESS_TEMPLATE_NPZ
    raise FileNotFoundError(f"Progress digit template archive not found: {DEFAULT_PROGRESS_TEMPLATE_NPZ}")


def _crop_roi_720p_rgb(
    frame: np.ndarray,
    y0: int,
    y1: int,
    x0: int,
    x1: int,
    *,
    bgr: bool = True,
) -> np.ndarray:
    """Extract a canonical 1280x720 RGB crop directly from a 720p, 1080p, or arbitrary 16:9 frame."""
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected HxWx3 image frame, got shape={arr.shape}")
    h, w = arr.shape[:2]
    if (w, h) == (1280, 720):
        roi = arr[y0:y1, x0:x1, :3]
    elif (w, h) == (1920, 1080):
        roi = arr[_Y_IDX_1080[y0:y1]][:, _X_IDX_1080[x0:x1], :3]
    else:
        resized = cv2.resize(arr[:, :, :3], (1280, 720), interpolation=cv2.INTER_LINEAR)
        roi = resized[y0:y1, x0:x1, :3]
    return roi[:, :, ::-1] if bgr else roi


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


# ---------------------------------------------------------------------------
# Zero-OCR race progress reader & monotonic tracker
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ProgressReadResult:
    raw_progress: int | None
    confidence: float
    pct_score: float
    ones_score: float
    tens_score: float
    x_pct: int


class TDProgressReader:
    """Sub-millisecond template-NCC reader for the top-left ``路程 XX%`` counter."""

    # Canonical 1280x720 crop window: y=54..86 (h=32), x=168..254 (w=86)
    ROI_Y0, ROI_Y1 = 54, 86
    ROI_X0, ROI_X1 = 168, 254

    def __init__(self, template_npz: str | Path | None = None) -> None:
        tpl_path = Path(template_npz) if template_npz is not None else resolve_progress_template_path()
        if not tpl_path.is_file():
            raise FileNotFoundError(f"Progress digit templates not found: {tpl_path}")
        with np.load(tpl_path) as data:
            digits = data["digits"].astype(np.float32)  # (10, H, W_dig)
            pct = data["pct"].astype(np.float32)        # (H, W_pct)
            y_slice = data["y_slice"]
            self.y_lo = int(y_slice[0])
            self.y_hi = int(y_slice[1])
            self.h_tpl = self.y_hi - self.y_lo
            self.w_dig = int(data["w_dig"])
            self.w_pct = int(data["w_pct"])

        d_flat = digits.reshape(10, -1)
        d_zm = d_flat - d_flat.mean(axis=1, keepdims=True)
        self._dig_mat = (d_zm / (np.linalg.norm(d_zm, axis=1, keepdims=True) + 1e-6)).astype(np.float32)

        p_flat = pct.reshape(-1)
        p_zm = p_flat - p_flat.mean()
        self._pct_vec = (p_zm / (np.linalg.norm(p_zm) + 1e-6)).astype(np.float32)

    def _match_digit_slot(
        self,
        fg: np.ndarray,
        y0: int,
        x_center: int,
        dxs: tuple[int, ...],
    ) -> tuple[int, float, float]:
        h_roi, w_roi = fg.shape
        y1 = y0 + self.h_tpl
        if y0 < 0 or y1 > h_roi:
            return -1, -1.0, 0.0
        best_d, best_sc, best_c = -1, -1.0, 0.0
        for dx in dxs:
            x0 = x_center + dx
            x1 = x0 + self.w_dig
            if x0 < 0 or x1 > w_roi:
                continue
            vec, contrast = _norm_vec(fg[y0:y1, x0:x1])
            if contrast < 28.0:
                continue
            scores = self._dig_mat @ vec
            d = int(np.argmax(scores))
            sc = float(scores[d])
            if sc > best_sc:
                best_d, best_sc, best_c = d, sc, contrast
        return best_d, best_sc, best_c

    def read_raw(self, frame: np.ndarray, *, bgr: bool = True) -> ProgressReadResult:
        """Read raw integer progress% [0..100] from a single 16:9 frame."""
        roi = _crop_roi_720p_rgb(
            frame, self.ROI_Y0, self.ROI_Y1, self.ROI_X0, self.ROI_X1, bgr=bgr
        ).astype(np.float32)
        cmin = roi.min(axis=2)
        cmax = roi.max(axis=2)
        sat = cmax - cmin
        # Pure neutral-white foreground emphasis (suppresses bright sky/neon backgrounds)
        fg = np.clip(cmin - 0.55 * sat, 0.0, 255.0)

        # 1. Locate '%' anchor horizontally across x=32..64 (1-digit, 2-digit, and 100%)
        y0_nom = self.y_lo
        best_xp, best_yp, best_psc = -1, y0_nom, -1.0
        for xp in range(32, 65):
            if xp + self.w_pct > fg.shape[1]:
                break
            vec, contrast = _norm_vec(fg[y0_nom : y0_nom + self.h_tpl, xp : xp + self.w_pct])
            if contrast < 32.0:
                continue
            sc = float(self._pct_vec @ vec)
            if sc > best_psc:
                best_psc = sc
                best_xp = xp

        # Refine vertical offset +-1px around best '%' anchor
        if best_xp >= 0:
            for dy in (-1, 1):
                yy = y0_nom + dy
                if 0 <= yy and yy + self.h_tpl <= fg.shape[0]:
                    vec, contrast = _norm_vec(fg[yy : yy + self.h_tpl, best_xp : best_xp + self.w_pct])
                    if contrast >= 32.0:
                        sc = float(self._pct_vec @ vec)
                        if sc > best_psc:
                            best_psc = sc
                            best_yp = yy

        if best_xp < 0 or best_psc < 0.52:
            return ProgressReadResult(None, 0.0, round(max(best_psc, 0.0), 3), 0.0, 0.0, best_xp)

        # 2. Match ones digit immediately left of '%' (offset = -16px)
        d_ones, sc_ones, c_ones = self._match_digit_slot(fg, best_yp, best_xp - 16, (-1, 0, 1))
        if d_ones < 0 or sc_ones < 0.56 or c_ones < 32.0:
            return ProgressReadResult(None, 0.0, round(best_psc, 3), round(max(sc_ones, 0.0), 3), 0.0, best_xp)

        # 3. Check tens digit immediately left of ones (offset = -32px)
        x_tens_nom = best_xp - 32
        d_tens, sc_tens, c_tens = -1, 0.0, 0.0
        if x_tens_nom >= 1:
            patch_t = fg[best_yp : best_yp + self.h_tpl, max(0, x_tens_nom) : x_tens_nom + self.w_dig]
            bg_t = float(np.percentile(patch_t, 25))
            fg_t = np.clip(patch_t - bg_t, 0.0, 255.0)
            n_bright = int((fg_t > 45.0).sum())
            if n_bright >= 18:
                d_tens, sc_tens, c_tens = self._match_digit_slot(fg, best_yp, x_tens_nom, (-2, -1, 0, 1))

        if d_tens >= 0 and sc_tens >= 0.56 and c_tens >= 35.0:
            val = 10 * d_tens + d_ones
            if val == 0 and best_xp - 45 >= 0:
                d_h, sc_h, c_h = self._match_digit_slot(fg, best_yp, best_xp - 45, (-2, -1, 0, 1))
                if d_h == 1 and sc_h >= 0.62 and c_h >= 35.0:
                    val = 100
            conf = min(best_psc, sc_ones, sc_tens)
        else:
            val = d_ones
            conf = min(best_psc, sc_ones)

        return ProgressReadResult(
            raw_progress=int(val),
            confidence=round(float(conf), 3),
            pct_score=round(float(best_psc), 3),
            ones_score=round(float(sc_ones), 3),
            tens_score=round(float(sc_tens), 3),
            x_pct=int(best_xp),
        )


class MonotonicProgressTracker:
    """Monotonic race progress tracker with outlier rejection & 2-frame large-jump confirmation."""

    def __init__(
        self,
        reader: TDProgressReader | None = None,
        *,
        max_jump: int = MAX_PROGRESS_JUMP,
        min_confidence: float = 0.62,
        large_jump_confirm_thresh: int = 6,
    ) -> None:
        self.reader = reader or TDProgressReader()
        self.max_jump = int(max_jump)
        self.min_confidence = float(min_confidence)
        self.large_jump_confirm_thresh = int(large_jump_confirm_thresh)
        self.reset()

    def reset(self) -> None:
        self.accepted: int = 0
        self.has_valid_read: bool = False
        self.last_accepted_t: float = 0.0
        self.n_accepted: int = 0
        self.n_rejected: int = 0
        self._pending_jump_val: int | None = None

    def update_from_result(self, res: ProgressReadResult, t_s: float) -> tuple[int, ProgressReadResult, bool]:
        """Update tracker from an already-computed ``ProgressReadResult``."""
        raw = res.raw_progress
        if raw is None or res.confidence < self.min_confidence:
            self.n_rejected += 1
            self._pending_jump_val = None
            return self.accepted, res, False

        if not progress_is_acceptable(self.accepted, raw, max_jump=self.max_jump):
            self.n_rejected += 1
            self._pending_jump_val = None
            return self.accepted, res, False

        delta = raw - self.accepted
        if delta > self.large_jump_confirm_thresh:
            if self._pending_jump_val is not None and abs(raw - self._pending_jump_val) <= 2:
                self.accepted = raw
                self.has_valid_read = True
                self.last_accepted_t = t_s
                self.n_accepted += 1
                self._pending_jump_val = None
                return self.accepted, res, True
            self._pending_jump_val = raw
            return self.accepted, res, False

        self._pending_jump_val = None
        if raw >= self.accepted:
            self.accepted = raw
            self.has_valid_read = True
            self.last_accepted_t = t_s
            self.n_accepted += 1
            return self.accepted, res, True
        return self.accepted, res, False

    def update(self, frame: np.ndarray, t_s: float, *, bgr: bool = True) -> tuple[int, ProgressReadResult, bool]:
        """Read progress from ``frame`` and update tracker state."""
        res = self.reader.read_raw(frame, bgr=bgr)
        return self.update_from_result(res, t_s)


# ---------------------------------------------------------------------------
# Pure-NumPy 14px nitro bar detector
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class NitroBarReading:
    nitro_fill: float                 # [0.0, 1.0]
    sw_ready: bool                    # full bar + pink/magenta shockwave glow border
    nitro_stage: str                  # empty / partial / sw_ready / yellow / orange / blue_perfect / purple_sw
    in_perfect_blue_zone: bool        # cyan-blue perfect nitro segment visible inside active bar
    debug_info: dict[str, float] = field(default_factory=dict)


def read_nitro_bar(frame: np.ndarray, *, bgr: bool = True) -> NitroBarReading:
    """Inspect the 14px top-center nitro bar strip and SW glow borders in canonical 1280x720."""
    # Crop minimal bounding box y=30..60, x=438..842 (30x404) once for speed
    band = _crop_roi_720p_rgb(frame, 30, 60, 438, 842, bgr=bgr).astype(np.float32)

    # Inside trapezoidal nitro bar: local y=8..22 (global y=38..52), x=0..404 (global x=438..842)
    strip = band[8:22, :]
    col = np.median(strip, axis=0)  # (404, 3) R, G, B
    r, g, b = col[:, 0], col[:, 1], col[:, 2]
    cmax = col.max(axis=1)
    cmin = col.min(axis=1)
    sat = cmax - cmin

    # Filled columns: vivid colored nitro OR hot bright white-gold SW center
    filled = (cmax > 180.0) & ((sat > 42.0) | ((r > 220.0) & (g > 205.0) & (b > 140.0)))
    if filled.any():
        rightmost = int(np.flatnonzero(filled)[-1]) + 1
        density = float(filled[:rightmost].mean())
        fill_ratio = float(rightmost / len(filled)) if density > 0.72 else float(filled.mean())
    else:
        fill_ratio = 0.0

    # Pink/magenta SW glow on top & bottom borders: global y=30..35 & y=55..60, x=450..830 (local x=12..392)
    bdr = np.concatenate([band[0:5, 12:392], band[25:30, 12:392]], axis=0)
    pink_m = (bdr[:, :, 0] > 195.0) & (bdr[:, :, 2] > 155.0) & ((bdr[:, :, 0] - bdr[:, :, 1]) > 40.0)
    pink_frac = float(pink_m.mean())

    # Perfect blue nitro zone vs active Blue Perfect Nitro stage
    blue_m = (b > 185.0) & (g > 150.0) & ((b - r) > 60.0)
    blue_frac = float(blue_m.mean())
    blue_in_filled = float(blue_m[filled].mean()) if filled.any() else 0.0
    is_blue_active = (blue_frac > 0.35) or (fill_ratio >= 0.05 and blue_in_filled >= 0.62)
    in_perfect_zone = (not is_blue_active) and (0.04 <= blue_frac <= 0.35)

    sw_ready = (fill_ratio >= 0.92) and (pink_frac >= 0.06)
    purple_m = (r > 180.0) & (b > 175.0) & ((r - g) > 45.0) & ((b - g) > 35.0)
    purple_in_filled = float(purple_m[filled].mean()) if filled.any() else 0.0

    if fill_ratio < 0.03:
        stage = "empty"
    elif purple_in_filled >= 0.42:
        stage = "purple_sw"
    elif sw_ready:
        stage = "sw_ready"
    elif is_blue_active:
        stage = "blue_perfect"
    else:
        fc = col[filled].mean(axis=0) if filled.any() else np.zeros(3)
        if fc[0] > 210.0 and fc[1] < 145.0 and fc[2] < 80.0:
            stage = "orange"
        elif fc[0] > 215.0 and fc[1] > 165.0 and fc[2] < 85.0:
            stage = "yellow"
        else:
            stage = "partial"

    return NitroBarReading(
        nitro_fill=round(float(np.clip(fill_ratio, 0.0, 1.0)), 4),
        sw_ready=sw_ready,
        nitro_stage=stage,
        in_perfect_blue_zone=in_perfect_zone,
        debug_info={
            "nitro_pink_bdr": round(pink_frac, 4),
            "nitro_blue_frac": round(blue_frac, 4),
            "nitro_blue_in_filled": round(blue_in_filled, 4),
            "nitro_purple_in_filled": round(purple_in_filled, 4),
        },
    )


# ---------------------------------------------------------------------------
# Optional lightweight pure-NumPy TouchDrive route-icon detector
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class TDRouteIcon:
    slot_idx: int
    cx: int
    cy: int
    radius: int
    selected: bool
    kind: str
    ring_score: float
    blue_score: float
    glyph_stats: dict[str, float] = field(default_factory=dict)


class TDRouteIconDetector:
    """Pure-NumPy detector for canonical 2-slot and 3-slot TouchDrive route icons."""

    _TWO_SLOT_XS = (601, 678)
    _THREE_SLOT_XS = (563, 640, 717)
    _ICON_CY = 127
    _BAND_X0, _BAND_X1 = 520, 760
    _BAND_Y0, _BAND_Y1 = 85, 170

    def __init__(self) -> None:
        yy, xx = np.mgrid[-42:43, -42:43]
        rr = np.hypot(xx, yy)
        self._ring_sel = (rr >= 33.0) & (rr <= 35.5)
        self._ring_unsel = (rr >= 28.0) & (rr <= 30.5)
        self._interior_sel = rr <= 32.0
        self._interior_unsel = rr <= 27.5
        self._glyph_disk = rr <= 22.0
        self._glyph_center = rr <= 8.0
        self._glyph_mid_ring = (rr >= 9.5) & (rr <= 18.0)
        self._xx = xx
        self._yy = yy

    def _classify_glyph(self, glyph: np.ndarray) -> tuple[str, dict[str, float]]:
        n_px = int(glyph.sum())
        if n_px < 35:
            return "unknown", {"n_px": float(n_px)}
        xs = self._xx[glyph].astype(np.float32)
        ys = self._yy[glyph].astype(np.float32)
        w = float(xs.max() - xs.min() + 1.0)
        h = float(ys.max() - ys.min() + 1.0)
        aspect = h / max(w, 1.0)
        cx_rel = float(xs.mean()) / max(w, 1.0)
        cy_rel = float(ys.mean()) / max(h, 1.0)
        center_fill = float(glyph[self._glyph_center].mean())
        ring_fill = float(glyph[self._glyph_mid_ring].mean())
        bot_frac = float((ys > 0).mean())
        x_c = xs - xs.mean()
        y_c = ys - ys.mean()
        denom = float(np.sqrt((x_c ** 2).sum() * (y_c ** 2).sum())) + 1e-5
        diag_corr = float((x_c * y_c).sum() / denom)
        top_w = float((xs[ys < ys.mean()]).std()) if (ys < ys.mean()).any() else 0.0
        bot_w = float((xs[ys >= ys.mean()]).std()) if (ys >= ys.mean()).any() else 0.0
        tbw_ratio = top_w / max(bot_w, 0.5)

        stats = {
            "n_px": float(n_px),
            "w": round(w, 1),
            "h": round(h, 1),
            "aspect": round(aspect, 2),
            "center_fill": round(center_fill, 3),
            "ring_fill": round(ring_fill, 3),
            "bot_frac": round(bot_frac, 3),
            "diag_corr": round(diag_corr, 3),
            "cx_rel": round(cx_rel, 3),
            "cy_rel": round(cy_rel, 3),
            "top_bot_w_ratio": round(tbw_ratio, 2),
        }

        if center_fill <= 0.36 and ring_fill >= 0.16 and 0.72 <= aspect <= 1.35 and abs(diag_corr) < 0.42:
            return "barrel_roll", stats
        if aspect <= 1.30 and (bot_frac >= 0.62 or tbw_ratio < 0.72):
            return "flat_ramp", stats
        if abs(diag_corr) >= 0.45 and 1.15 <= aspect <= 2.35 and tbw_ratio >= 0.75 and n_px <= 320:
            return "nitro_bottle", stats
        if aspect >= 1.55 and abs(diag_corr) < 0.30 and center_fill >= 0.45:
            return "straight_arrow", stats
        if abs(cx_rel) >= 0.06:
            return ("right_arrow" if cx_rel > 0 else "left_arrow"), stats
        if aspect >= 1.25:
            return "straight_arrow", stats
        return "unknown", stats

    def _eval_slot(self, band: np.ndarray, cx: int) -> TDRouteIcon | None:
        lx = cx - self._BAND_X0
        ly = self._ICON_CY - self._BAND_Y0
        x0, x1 = lx - 42, lx + 43
        y0, y1 = ly - 42, ly + 43
        if x0 < 0 or y0 < 0 or x1 > band.shape[1] or y1 > band.shape[0]:
            return None
        patch = band[y0:y1, x0:x1]
        r, g, b = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
        cmax = patch.max(axis=2)
        cmin = patch.min(axis=2)
        white_m = (cmin > 195.0) & ((cmax - cmin) < 55.0)
        ring_gray_m = (cmin > 145.0) & ((cmax - cmin) < 60.0)
        blue_m = (b > 155.0) & ((b - r) > 85.0) & (r < 95.0) & (g > 75.0) & (g < 205.0)
        dark_m = (cmax < 118.0) & ((cmax - cmin) < 45.0)

        ring_sel_score = float(white_m[self._ring_sel].mean())
        ring_unsel_score = float(ring_gray_m[self._ring_unsel].mean())
        blue_in_sel = float(blue_m[self._interior_sel].mean())
        dark_in_unsel = float(dark_m[self._interior_unsel].mean())
        white_in_unsel = float(white_m[self._interior_unsel].mean())
        bimod_unsel = dark_in_unsel + white_in_unsel

        is_selected = (blue_in_sel >= 0.45) and (ring_sel_score >= 0.24)
        is_unselected = (
            (not is_selected)
            and (dark_in_unsel >= 0.55)
            and (bimod_unsel >= 0.75)
            and (white_in_unsel >= 0.04)
            and (ring_unsel_score >= 0.20)
            and (blue_in_sel < 0.20)
        )
        if not (is_selected or is_unselected):
            return None

        glyph = ((cmin > 210.0) & ((cmax - cmin) < 48.0)) & self._glyph_disk
        kind, gstats = self._classify_glyph(glyph)
        return TDRouteIcon(
            slot_idx=-1,
            cx=cx,
            cy=self._ICON_CY,
            radius=37 if is_selected else 29,
            selected=is_selected,
            kind=kind,
            ring_score=round(ring_sel_score if is_selected else bimod_unsel, 3),
            blue_score=round(blue_in_sel, 3),
            glyph_stats=gstats,
        )

    def detect(self, frame: np.ndarray, *, bgr: bool = True) -> tuple[list[TDRouteIcon], int]:
        """Detect visible TouchDrive route icons and return ``(icons, selected_idx)``."""
        band = _crop_roi_720p_rgb(
            frame, self._BAND_Y0, self._BAND_Y1, self._BAND_X0, self._BAND_X1, bgr=bgr
        ).astype(np.float32)

        cand3 = [ic for x in self._THREE_SLOT_XS if (ic := self._eval_slot(band, x)) is not None]
        cand2 = [ic for x in self._TWO_SLOT_XS if (ic := self._eval_slot(band, x)) is not None]

        chosen: list[TDRouteIcon] = []
        if len(cand3) >= 2 and any(c.selected for c in cand3):
            s3 = sum(c.ring_score for c in cand3)
            s2 = sum(c.ring_score for c in cand2) if (len(cand2) >= 2 and any(c.selected for c in cand2)) else -1.0
            chosen = cand3 if s3 >= s2 else cand2
        elif len(cand2) >= 2 and any(c.selected for c in cand2):
            chosen = cand2

        chosen.sort(key=lambda item: item.cx)
        numbered: list[TDRouteIcon] = []
        sel_idx = -1
        for idx, ic in enumerate(chosen):
            numbered.append(
                TDRouteIcon(
                    slot_idx=idx,
                    cx=ic.cx,
                    cy=ic.cy,
                    radius=ic.radius,
                    selected=ic.selected,
                    kind=ic.kind,
                    ring_score=ic.ring_score,
                    blue_score=ic.blue_score,
                    glyph_stats=ic.glyph_stats,
                )
            )
            if ic.selected:
                sel_idx = idx
        return numbered, sel_idx


# ---------------------------------------------------------------------------
# Unified HUD reader -> StrategyV2Controller adapter
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class TDHudFrameReading:
    progress_for_controller: int | None
    accepted_progress: int
    progress_accepted_now: bool
    progress_result: ProgressReadResult
    nitro: NitroBarReading
    icons: list[TDRouteIcon]
    selected_icon_idx: int
    hud_snapshot: TDHudSnapshot


class TDHudReader:
    """Combines zero-OCR progress tracking, 14px nitro bar detection, and optional route icons."""

    def __init__(
        self,
        template_npz: str | Path | None = None,
        *,
        detect_icons: bool = False,
        max_jump: int = MAX_PROGRESS_JUMP,
        min_progress_confidence: float = 0.62,
        large_jump_confirm_thresh: int = 6,
    ) -> None:
        self.progress_reader = TDProgressReader(template_npz)
        self.progress_tracker = MonotonicProgressTracker(
            self.progress_reader,
            max_jump=max_jump,
            min_confidence=min_progress_confidence,
            large_jump_confirm_thresh=large_jump_confirm_thresh,
        )
        self.detect_icons = bool(detect_icons)
        self.icon_detector = TDRouteIconDetector() if self.detect_icons else None

    def reset(self) -> None:
        self.progress_tracker.reset()

    def read_frame(self, frame: np.ndarray, t_s: float, *, bgr: bool = True) -> TDHudFrameReading:
        accepted, res, accepted_now = self.progress_tracker.update(frame, t_s, bgr=bgr)
        nitro = read_nitro_bar(frame, bgr=bgr)
        icons: list[TDRouteIcon] = []
        sel_idx = -1
        if self.icon_detector is not None:
            icons, sel_idx = self.icon_detector.detect(frame, bgr=bgr)

        hud = TDHudSnapshot(
            nitro_fill=nitro.nitro_fill,
            sw_ready=nitro.sw_ready,
            nitro_stage=nitro.nitro_stage,
            in_perfect_blue_zone=nitro.in_perfect_blue_zone,
            icon_count=len(icons),
            selected_icon_idx=sel_idx,
        )
        progress_for_ctrl = accepted if self.progress_tracker.has_valid_read else None
        return TDHudFrameReading(
            progress_for_controller=progress_for_ctrl,
            accepted_progress=accepted,
            progress_accepted_now=accepted_now,
            progress_result=res,
            nitro=nitro,
            icons=icons,
            selected_icon_idx=sel_idx,
            hud_snapshot=hud,
        )

    def step_controller(
        self,
        controller: StrategyV2Controller,
        frame: np.ndarray,
        t_s: float,
        *,
        bgr: bool = True,
        screen: ScreenState = ScreenState.RACE,
    ) -> tuple[TDControlCommand, TDHudFrameReading]:
        """Read HUD from ``frame`` and advance ``StrategyV2Controller`` in one call."""
        reading = self.read_frame(frame, t_s, bgr=bgr)
        cmd = controller.step(t_s, reading.progress_for_controller, reading.hud_snapshot, screen=screen)
        return cmd, reading
