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
from .td_hud_ultrawide import crop_ultrawide_hud_720p, is_race_hud_alive_ultrawide, ultrawide_minimap_rim_hits


def _default_progress_template(module: Path) -> Path:
    # PyInstaller nests ma9_agent inside agent/ma9-agent/_internal. Resolve
    # only that marked package, never the caller's cwd or another checkout.
    base = module.resolve().parents[1]
    if (base.name == "_internal" and base.parent.name == "ma9-agent"
            and base.parent.parent.name == "agent"
            and (base.parents[2] / ".ma9-portable-root").is_file()):
        base = base.parent.parent
    return base.parent / "data" / "generated" / "td_progress_digits.npz"


DEFAULT_PROGRESS_TEMPLATE_NPZ = _default_progress_template(Path(__file__))

_Y_IDX_1080 = (np.arange(720) * 1080 // 720).astype(np.intp)
_X_IDX_1080 = (np.arange(1280) * 1920 // 1280).astype(np.intp)


def resolve_progress_template_path(project_root: str | Path | None = None) -> Path:
    """Locate the digit templates under an explicit root or the module's own distribution."""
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
    anchor: str = "stretch",
    v_anchor: str = "top",
) -> np.ndarray:
    """Extract a canonical 1280x720 RGB crop from 16:9, ultrawide (18:9..21:9), or tall (16:10/3:2) frames."""
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"Expected HxWx3 image frame, got shape={arr.shape}")
    h, w = arr.shape[:2]
    if (w, h) == (1280, 720):
        roi = arr[y0:y1, x0:x1, :3]
    elif (w, h) == (1920, 1080):
        roi = arr[_Y_IDX_1080[y0:y1]][:, _X_IDX_1080[x0:x1], :3]
    elif h > 0 and (w / h) < 1.72:
        # < 16:9 tall tablet (e.g. 16:10 1280x802, 3:2 1280x882): Unity Expand keeps width=1280 1:1
        # unstretched glyphs; shift vertically by v_anchor instead of squashing to 720!
        from .viewport import to_height_720p

        scaled, _vp = to_height_720p(arr[:, :, :3])
        sh, sw = scaled.shape[:2]
        if v_anchor == "bottom":
            dy = max(0, sh - 720)
        elif v_anchor == "center":
            dy = max(0, (sh - 720) // 2)
        else:
            dy = 0
        sy0 = max(0, min(sh, y0 + dy))
        sy1 = sy0 + (y1 - y0)
        if sy1 <= sh and x1 <= sw:
            roi = scaled[sy0:sy1, x0:x1, :3]
        else:
            resized = cv2.resize(arr[:, :, :3], (1280, 720), interpolation=cv2.INTER_LINEAR)
            roi = resized[y0:y1, x0:x1, :3]
    elif anchor != "stretch" and h > 0 and (w / h) > 1.82:
        from .viewport import to_height_720p

        scaled, _vp = to_height_720p(arr[:, :, :3])
        roi = crop_ultrawide_hud_720p(scaled, y0, y1, x0, x1, anchor=anchor)
        if roi is None:
            roi = cv2.resize(arr[:, :, :3], (1280, 720), interpolation=cv2.INTER_LINEAR)[y0:y1, x0:x1, :3]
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

    # Fallback top row when a single-player mode has no ``排名`` row above ``路程 %``
    ALT_Y0, ALT_Y1 = 22, 54

    def _read_roi_band(self, frame: np.ndarray, y0: int, y1: int, *, bgr: bool) -> ProgressReadResult:
        roi = _crop_roi_720p_rgb(
            frame, y0, y1, self.ROI_X0, self.ROI_X1, bgr=bgr, anchor="left"
        ).astype(np.float32)
        cmin = roi.min(axis=2)
        cmax = roi.max(axis=2)
        sat = cmax - cmin
        # Pure neutral-white foreground emphasis (suppresses bright sky/neon backgrounds)
        fg = np.clip(cmin - 0.55 * sat, 0.0, 255.0)

        # 1. Locate '%' anchor horizontally across x=32..64 (wider band on ultrawide cutout insets)
        y0_nom = self.y_lo
        best_xp, best_yp, best_psc = -1, y0_nom, -1.0
        for xp in range(32, max(65, fg.shape[1] - self.w_pct + 1)):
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

    def read_raw(self, frame: np.ndarray, *, bgr: bool = True) -> ProgressReadResult:
        """Read raw integer progress% [0..100] from a 16:9 or ultrawide frame (with no-rank top-row fallback)."""
        primary = self._read_roi_band(frame, self.ROI_Y0, self.ROI_Y1, bgr=bgr)
        if primary.raw_progress is not None or primary.pct_score >= 0.52:
            return primary
        alt = self._read_roi_band(frame, self.ALT_Y0, self.ALT_Y1, bgr=bgr)
        return alt if alt.raw_progress is not None else primary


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
    band = _crop_roi_720p_rgb(frame, 30, 60, 438, 842, bgr=bgr, anchor="center").astype(np.float32)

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
    """TouchDrive circles, with optional outer slots at the same 77 px pitch."""

    _TWO_SLOT_XS = (601, 678)
    _THREE_SLOT_XS = (563, 640, 717)
    _ICON_CY = 127
    _BAND_X0, _BAND_X1 = 520, 760
    _BAND_Y0, _BAND_Y1 = 85, 170

    def __init__(self, *, four_slots: bool = False) -> None:
        self.four_slots = four_slots
        if four_slots:
            self._BAND_X0, self._BAND_X1 = 480, 800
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

    def has_outer_slot(self, frame: np.ndarray, *, bgr: bool = True) -> bool:
        """Veto a binary retry if either outer icon of a four-way menu is visible.

        A separate four-slot detector probes the same frame without changing the
        slots seen by the original controller or its dedicated route handlers.
        """
        if not self.four_slots:
            raise ValueError("An outer-slot probe requires a four-slot detector")
        band = _crop_roi_720p_rgb(
            frame, self._BAND_Y0, self._BAND_Y1, self._BAND_X0, self._BAND_X1, bgr=bgr, anchor="center"
        ).astype(np.float32)
        return any(self._eval_slot(band, x) is not None for x in (524, 755))

    def detect(self, frame: np.ndarray, *, bgr: bool = True) -> tuple[list[TDRouteIcon], int]:
        """Detect visible TouchDrive route icons and return ``(icons, selected_idx)``."""
        band = _crop_roi_720p_rgb(
            frame, self._BAND_Y0, self._BAND_Y1, self._BAND_X0, self._BAND_X1, bgr=bgr, anchor="center"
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

        if self.four_slots and len(cand2) == 2:
            outer = [self._eval_slot(band, x) for x in (524, 755)]
            if all(outer):
                chosen = cand2 + outer
        if sum(ic.selected for ic in chosen) != 1:
            return [], -1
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
# Sub-millisecond 3-way pixel HUD liveness & minimap curve lookahead
# ---------------------------------------------------------------------------

# Minimap player-arrow red rim offsets & symmetric tilt pairs (1280x720 scaled)
_MM_PLAYER_X_720P = 136
_MM_PLAYER_Y_720P = 238
_MM_RIM6_720P: tuple[tuple[int, int], ...] = (
    (-10, -7), (10, -7), (12, 5), (0, 8), (-6, 9), (12, 0),
)
_MM_PAIRS10_720P: tuple[tuple[int, int, int], ...] = (
    (1, 6, 4), (1, 3, 3), (1, 9, 3), (-1, 10, -2), (-1, 8, -4),
    (1, 8, 6), (-1, 11, 1), (1, 3, -7), (1, 5, 1), (1, 4, 6),
)
_MM_SAMPLE_YS_720P: tuple[int, ...] = (217, 204, 190, 177)


@dataclass(frozen=True, slots=True)
class HudLivenessReading:
    """Fast 3-cue pixel HUD presence check (pause bars, pink badge, minimap rim)."""

    alive: bool
    pause_hit: bool
    pink_hits: int
    minimap_rim_hits: int

    @property
    def entry_signal(self) -> bool:
        """Red scenery can match every rim pixel before the race HUD appears."""
        return self.alive and (self.pause_hit or self.pink_hits >= 3)


def is_race_hud_alive(frame: np.ndarray, *, bgr: bool = True) -> HudLivenessReading:
    """Sub-millisecond 3-way pixel check verifying an active race HUD on 16:9 or ultrawide frames."""
    left_band = _crop_roi_720p_rgb(frame, 0, 260, 0, 260, bgr=bgr, anchor="left").astype(np.int16)
    right_band = _crop_roi_720p_rgb(frame, 0, 150, 1050, 1280, bgr=bgr, anchor="right").astype(np.int16)

    # Cue 1: Top-left pause icon two bright white bars with darker center gap
    p0 = left_band[53, 51]
    p1 = left_band[53, 71]
    p2 = left_band[53, 60]
    min_bar = int(min(p0.min(), p1.min()))
    pause_hit = min_bar >= 205 and int(p2.max()) <= (min_bar - 40)

    # Cue 2: Top-right pink speed/position accent badge
    pink_pts = ((1071, 98), (1071, 127), (1255, 98), (1255, 127))
    pink_hits = 0
    for x, y in pink_pts:
        rx = x - 1050
        r, g, b = int(right_band[y, rx, 0]), int(right_band[y, rx, 1]), int(right_band[y, rx, 2])
        if r >= 190 and g <= 65 and 50 <= b <= 150:
            pink_hits += 1

    # Cue 3: Minimap player arrow red rim
    rim_hits = 0
    for dx, dy in _MM_RIM6_720P:
        px = _MM_PLAYER_X_720P + dx
        py = _MM_PLAYER_Y_720P + dy
        r, g, b = int(left_band[py, px, 0]), int(left_band[py, px, 1]), int(left_band[py, px, 2])
        if r >= 185 and g <= 75 and (r - b) >= 75:
            rim_hits += 1

    alive = pause_hit or (pink_hits >= 3) or (rim_hits >= 4)
    arr = np.asarray(frame)
    if arr.ndim == 3 and arr.shape[0] > 0 and (arr.shape[1] / arr.shape[0]) > 1.82:
        alive, pause_hit, pink_hits, rim_hits = is_race_hud_alive_ultrawide(
            arr, bgr=bgr, base_pause=pause_hit, base_pink=pink_hits, base_rim=rim_hits,
        )
    return HudLivenessReading(
        alive=alive,
        pause_hit=pause_hit,
        pink_hits=pink_hits,
        minimap_rim_hits=rim_hits,
    )


@dataclass(frozen=True, slots=True)
class MinimapCurveReading:
    """Pure-NumPy minimap arrow tilt & 4-row lookahead sharp-curve detector."""

    valid: bool
    rim_hits: int
    tilt_score: float
    sharp_road: bool
    road_dxs: tuple[int, int, int, int] = (0, 0, 0, 0)


def read_minimap_curve(frame: np.ndarray, *, bgr: bool = True) -> MinimapCurveReading:
    """Estimate curve tilt and sharp upcoming turns from the top-left race minimap."""
    mm = _crop_roi_720p_rgb(frame, 170, 255, 45, 230, bgr=bgr, anchor="left").astype(np.int16)
    px0 = _MM_PLAYER_X_720P - 45
    py0 = _MM_PLAYER_Y_720P - 170

    rim_hits = 0
    for dx, dy in _MM_RIM6_720P:
        p = mm[py0 + dy, px0 + dx]
        if int(p[0]) >= 185 and int(p[1]) <= 75 and (int(p[0]) - int(p[2])) >= 75:
            rim_hits += 1
    valid = rim_hits >= 4
    arr = np.asarray(frame)
    if not valid and arr.ndim == 3 and arr.shape[0] > 0 and (arr.shape[1] / arr.shape[0]) > 1.82:
        rim_hits = max(rim_hits, ultrawide_minimap_rim_hits(arr, bgr=bgr))
        valid = rim_hits >= 4

    tilt_sum = 0
    for sgn, dx, dy in _MM_PAIRS10_720P:
        g_r = int(mm[py0 + dy, px0 + dx, 1])
        g_l = int(mm[py0 + dy, px0 - dx, 1])
        tilt_sum += sgn * (g_r - g_l)
    tilt_score = round(tilt_sum / 25.5, 2)

    row_xs = list(range(5, 180, 10))
    dxs = [0, 0, 0, 0]
    prev_x = px0
    for ri, gy in enumerate(_MM_SAMPLE_YS_720P):
        ly = gy - 170
        bright_cnt = 0
        scores: list[int] = []
        for lx in row_xs:
            r, g, b = int(mm[ly, lx, 0]), int(mm[ly, lx, 1]), int(mm[ly, lx, 2])
            mn = min(r, g, b)
            mx = max(r, g, b)
            sat = mx - mn
            if mn >= 150:
                bright_cnt += 1
            scores.append(mn - max(0, sat - 25) * 2)
        if bright_cnt >= 10:
            dxs[ri] = 0
            continue
        win_half = 30 if ri == 0 else 43
        med = sorted(scores)[len(scores) // 2]
        best_v = -999
        best_x = prev_x
        for lx, sc in zip(row_xs, scores):
            if abs(lx - prev_x) > win_half:
                continue
            if sc > best_v:
                best_v = sc
                best_x = lx
        if best_v >= med + 28 and best_v >= 85:
            dxs[ri] = int(best_x - px0)
            prev_x = best_x
        else:
            dxs[ri] = 0

    sharp_road = (dxs[1] * dxs[2] > 0) and (abs(dxs[1]) >= 28) and (abs(dxs[2]) >= 46)
    return MinimapCurveReading(
        valid=valid,
        rim_hits=rim_hits,
        tilt_score=tilt_score,
        sharp_road=sharp_road,
        road_dxs=(dxs[0], dxs[1], dxs[2], dxs[3]),
    )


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
    hud_liveness: HudLivenessReading = field(default_factory=lambda: HudLivenessReading(True, False, 0, 0))
    minimap: MinimapCurveReading | None = None


class TDHudReader:
    """Combines zero-OCR progress tracking, 14px nitro bar detection, HUD liveness, and optional icons/minimap."""

    def __init__(
        self,
        template_npz: str | Path | None = None,
        *,
        detect_icons: bool = False,
        detect_minimap: bool = False,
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
        self.detect_minimap = bool(detect_minimap)
        self.icon_detector = TDRouteIconDetector() if self.detect_icons else None

    def enable_route_icons(self, *, four_slots: bool) -> None:
        self.detect_icons = True
        if self.icon_detector is None or self.icon_detector.four_slots != four_slots:
            self.icon_detector = TDRouteIconDetector(four_slots=four_slots)

    def reset(self) -> None:
        self.progress_tracker.reset()

    def read_frame(self, frame: np.ndarray, t_s: float, *, bgr: bool = True) -> TDHudFrameReading:
        accepted, res, accepted_now = self.progress_tracker.update(frame, t_s, bgr=bgr)
        nitro = read_nitro_bar(frame, bgr=bgr)
        liveness = is_race_hud_alive(frame, bgr=bgr)
        icons: list[TDRouteIcon] = []
        sel_idx = -1
        if self.icon_detector is not None:
            icons, sel_idx = self.icon_detector.detect(frame, bgr=bgr)
        minimap = read_minimap_curve(frame, bgr=bgr) if self.detect_minimap else None

        hud = TDHudSnapshot(
            nitro_fill=nitro.nitro_fill,
            sw_ready=nitro.sw_ready,
            nitro_stage=nitro.nitro_stage,
            in_perfect_blue_zone=nitro.in_perfect_blue_zone,
            icon_count=len(icons),
            selected_icon_idx=sel_idx,
            hud_alive=liveness.alive or (res.raw_progress is not None),
            minimap_valid=bool(minimap.valid) if minimap is not None else False,
            minimap_tilt=float(minimap.tilt_score) if minimap is not None else 0.0,
            minimap_sharp_road=bool(minimap.sharp_road) if minimap is not None else False,
            icon_kinds=tuple(ic.kind for ic in icons),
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
            hud_liveness=liveness,
            minimap=minimap,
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
        cmd = controller.step(t_s, reading.progress_for_controller, reading.hud_snapshot, screen=screen,
                              progress_accepted_now=reading.progress_accepted_now)
        return cmd, reading
