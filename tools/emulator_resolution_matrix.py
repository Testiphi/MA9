#!/usr/bin/env python3
"""Multi-resolution & high-DPI 1:1 device-replication matrix verifier for MA9.

Replicates mobile / tablet screen profiles (including the 360dp-tall
vivo V2507A 2800x1260@560dpi profile and 19.5:9 cutout safe-inset cases):
  - ``vivo_1_5k_20_9`` : 2800x1260 @ 560dpi (vivo V2507A 1:1, 360dp landscape height)
  - ``fhd_plus_20_9``  : 2400x1080 @ 480dpi (mainstream 20:9 phone)
  - ``fhd_2408`` / ``fhd_2376``: 2408 / 2376 x 1080 @ 480dpi
  - ``hd_720p_*``      : 1280x720 @ 240 / 255 / 320dpi
  - ``fhd_19_5_9``     : 2340x1080 @ 480dpi (mainstream 19.5:9 phone, safe_inset_left=0/48/72)
  - ``fhd_16_9``       : 1920x1080 @ 480dpi (standard 1080p 16:9)
  - ``qhd_16_9``       : 2560x1440 @ 560dpi (standard 2K 16:9)
  - ``y700_16_10``     : 3040x1904 @ 320dpi (16:10 tablet)

Modes:
  1. ``--offline-verify`` (zero-device, runs offline anywhere):
     Verifies isotropic 720p normalized canvas geometry, MediaProjection surface parity,
     floating overlay capsule / dock-ball / expanded-panel physical bounds and non-occlusion
     of top-bar wallet / top-left back arrow / bottom-right start button ROIs at target DPI,
     plus ``PageRoiProvider`` L1 ROI validity and 32px-aligned atlas packing across core pages.
  2. ``--live-adb --serial <ip:port>`` (one-click MuMu / emulator live matrix sweep):
     Applies ``adb shell wm size`` + ``wm density`` per preset, captures a PNG frame,
     runs ``tools/diagnose_screenshot.py`` for JSON + annotated visualization output, and
     guarantees ``wm size reset; wm density reset`` in ``try...finally`` even on errors.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import importlib.util
import json
from math import ceil, floor
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = REPO_ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from ma9_agent.engine.page_rois import (  # noqa: E402
    DEFAULT_ROI_PROVIDER,
    PAGE_ROI_TABLE,
    WALLET_ROI,
    AnchorRoi,
    PageRoiProvider,
    Rect,
    build_roi_atlas,
)
from ma9_agent.viewport import (  # noqa: E402
    REF_ASPECT,
    REF_HEIGHT,
    REF_WIDTH,
    ViewportLayout,
    action_layout,
    capture_canvas,
)

# Android overlay layout constants mirrored 1:1 from:
#   - android/app/src/main/java/com/ma9/host/overlay/FloatingOverlayController.kt
#   - android/app/src/main/java/com/ma9/host/overlay/OverlayDockViews.kt
#   - android/app/src/main/java/com/ma9/host/overlay/OverlayPrefs.kt
#   - android/app/src/main/java/com/ma9/host/overlay/OverlayTheme.kt
PILL_MAX_WIDTH_DP = 260.0
PILL_HEIGHT_DP = 36.0
BALL_SIZE_DP = 40.0
BALL_EDGE_MARGIN_DP = 6.0
BALL_DEFAULT_Y_RATIO = 0.24
BALL_MIN_Y_DP = 44.0
BALL_BOTTOM_GUARD_DP = 24.0
PANEL_LAND_WIDTH_RATIO = 0.86
PANEL_LAND_MAX_WIDTH_DP = 740.0
PANEL_LAND_MIN_WIDTH_DP = 440.0
PANEL_LAND_HEIGHT_RATIO = 0.85
PANEL_LAND_SHORT_HEIGHT_RATIO = 0.92
PANEL_LAND_SHORT_SCREEN_DP = 420.0
PANEL_LAND_MAX_HEIGHT_DP = 465.0
PANEL_LAND_MIN_HEIGHT_DP = 240.0
PANEL_COMPACT_CHROME_MAX_DP = 360.0
PANEL_HEADER_FOOTER_DP = 88.0  # 42dp header + 46dp footer
PANEL_COMPACT_HEADER_FOOTER_DP = 76.0  # 36dp header + 40dp footer
MIN_USABLE_PANEL_BODY_DP = 180.0

HOT_SINGLE_DECISION_PAGES: tuple[str, ...] = (
    "home",
    "detail",
    "standings",
    "rewards",
    "offer",
    "menu",
    "loot_hub",
)
HOT_PAGE_MAX_PIXEL_RATIO = 0.26

PROTECTED_ROIS: tuple[AnchorRoi, ...] = (
    WALLET_ROI,
    AnchorRoi("back_arrow", (0, 0, 58, 48), "left", "top"),
    AnchorRoi("start_btn", (988, 610, 1228, 690), "right", "bottom"),
    AnchorRoi("detail_start", (1024, 614, 1196, 692), "right", "bottom"),
    AnchorRoi("continue_btn", (940, 608, 1245, 694), "right", "bottom"),
)
TOP_BAR_PROTECTED_NAMES: frozenset[str] = frozenset({"wallet", "back_arrow"})


@dataclass(frozen=True, slots=True)
class ResolutionPreset:
    """One device display profile in the multi-resolution / high-DPI test matrix."""

    key: str
    label: str
    width: int
    height: int
    dpi: int
    safe_inset_left_cases: tuple[int, ...] = (0,)
    safe_inset_right_cases: tuple[int, ...] = ()

    @property
    def safe_inset_cases(self) -> tuple[tuple[int, int], ...]:
        """Synthetic canvas insets for opposite rotations, independent of display width."""
        return tuple((left, 0) for left in self.safe_inset_left_cases) + tuple(
            (0, right) for right in self.safe_inset_right_cases
        )

    @property
    def density(self) -> float:
        return self.dpi / 160.0

    @property
    def width_dp(self) -> float:
        return self.width / self.density

    @property
    def height_dp(self) -> float:
        return self.height / self.density

    @property
    def aspect(self) -> float:
        return self.width / max(1, self.height)


PRESET_MATRIX: tuple[ResolutionPreset, ...] = (
    ResolutionPreset(
        key="vivo_1_5k_20_9",
        label="vivo V2507A 1:1 (1.5K 20:9, 360dp 横屏高)",
        width=2800,
        height=1260,
        dpi=560,
        safe_inset_left_cases=(0,),
    ),
    ResolutionPreset(
        key="fhd_plus_20_9",
        label="主流 20:9 手机 (FHD+)",
        width=2400,
        height=1080,
        dpi=480,
        safe_inset_left_cases=(0,),
    ),
    ResolutionPreset(
        key="fhd_2408", label="2408 FHD+ (90° / 270°)", width=2408, height=1080, dpi=480,
        safe_inset_left_cases=(0, 44), safe_inset_right_cases=(44,),
    ),
    ResolutionPreset(key="fhd_2376", label="2376 FHD+", width=2376, height=1080, dpi=480),
    ResolutionPreset(key="hd_720p_240", label="720p 240dpi", width=1280, height=720, dpi=240),
    ResolutionPreset(
        key="hd_720p_255", label="720p 255dpi (90° / 270°)", width=1280, height=720, dpi=255,
        safe_inset_left_cases=(0, 35), safe_inset_right_cases=(35,),
    ),
    ResolutionPreset(key="hd_720p_320", label="720p 320dpi", width=1280, height=720, dpi=320),
    ResolutionPreset(
        key="fhd_19_5_9",
        label="主流 19.5:9 手机 (含挖孔安全黑边 0/48/72)",
        width=2340,
        height=1080,
        dpi=480,
        safe_inset_left_cases=(0, 48, 72),
    ),
    ResolutionPreset(
        key="fhd_16_9",
        label="1080p 标准屏 (16:9)",
        width=1920,
        height=1080,
        dpi=480,
        safe_inset_left_cases=(0,),
    ),
    ResolutionPreset(
        key="qhd_16_9",
        label="2K 标准屏 (16:9)",
        width=2560,
        height=1440,
        dpi=560,
        safe_inset_left_cases=(0,),
    ),
    ResolutionPreset(
        key="y700_16_10",
        label="16:10 平板 (Y700)",
        width=3040,
        height=1904,
        dpi=320,
        safe_inset_left_cases=(0,),
    ),
)

PRESETS_BY_KEY: Mapping[str, ResolutionPreset] = {p.key: p for p in PRESET_MATRIX}


@dataclass(frozen=True, slots=True)
class OverlayGeometry:
    """Computed physical pixel rectangles for collapsed pill, dock ball, and expanded panel."""

    screen_width: int
    screen_height: int
    dpi: int
    width_dp: float
    height_dp: float
    pill_phys: Rect
    ball_phys: Rect
    panel_phys: Rect
    panel_body_dp: float


def dp_to_px(dp_value: float, dpi: int) -> int:
    """Convert Android density-independent pixels (dp) to physical pixels (matches OverlayTheme.dp)."""
    if dpi <= 0:
        raise ValueError(f"dpi must be positive, got {dpi}")
    return int(dp_value * (dpi / 160.0))


def _round_half_up(value: float) -> int:
    return int(floor(value + 0.5))


def capture_surface_size(width: int, height: int) -> tuple[int, int]:
    """Exact mirror of Android ``CaptureGeometry.surfaceSize(w, h)`` (even-rounded MediaProjection size)."""
    if width <= 0 or height <= 0:
        raise ValueError(f"invalid display size: {width}x{height}")

    def even_up(v: float) -> int:
        return max(2, ((_round_half_up(v) + 1) // 2) * 2)

    if width < height:
        if width <= REF_HEIGHT:
            return width, height
        return REF_HEIGHT, max(2, (_round_half_up(height * REF_HEIGHT / width) // 2) * 2)
    if (width / height) >= REF_ASPECT - 0.01:
        if height <= REF_HEIGHT:
            return width, height
        return even_up(width * REF_HEIGHT / height), REF_HEIGHT
    if width <= REF_WIDTH:
        return width, height
    return REF_WIDTH, even_up(height * REF_WIDTH / width)


def expected_canvas_size(width: int, height: int) -> tuple[int, int]:
    """Expected isotropic 720p Expand canvas size ``(canvas_width, canvas_height)``."""
    ratio = width / max(1, height)
    if abs(ratio - REF_ASPECT) <= 0.03:
        return REF_WIDTH, REF_HEIGHT
    if ratio < REF_ASPECT:
        return REF_WIDTH, max(REF_HEIGHT, int(round(height * (REF_WIDTH / width))))
    return max(REF_WIDTH, int(round(width * (REF_HEIGHT / height)))), REF_HEIGHT


def _clamp_overlay_xy(x: int, y: int, view_w: int, view_h: int, sw: int, sh: int, dpi: int) -> tuple[int, int]:
    pad = dp_to_px(4.0, dpi)
    eff_w = max(view_w, dp_to_px(40.0, dpi))
    eff_h = max(view_h, dp_to_px(34.0, dpi))
    max_x = max(pad, sw - eff_w - pad)
    max_y = max(pad, sh - eff_h - pad)
    return max(pad, min(max_x, x)), max(pad, min(max_y, y))


def compute_overlay_geometry(width: int, height: int, dpi: int) -> OverlayGeometry:
    """Compute default landscape physical bounds for CompactPill, DockBall, and ExpandedConsole."""
    if width <= 0 or height <= 0 or dpi <= 0:
        raise ValueError(f"invalid display parameters: {width}x{height}@{dpi}")
    density = dpi / 160.0
    sw, sh = int(width), int(height)
    is_land = sw >= sh
    long_side, short_side = max(sw, sh), min(sw, sh)

    # 1. Compact status pill (FloatingOverlayController.resolveInitialPillPosition + clampToScreen)
    pill_w = dp_to_px(PILL_MAX_WIDTH_DP, dpi)
    pill_h = dp_to_px(PILL_HEIGHT_DP, dpi)
    y_ratio = 0.086 if (long_side / max(1, short_side)) >= 1.75 else 0.080
    raw_pill_x = max(int(long_side * 0.24), dp_to_px(12.0, dpi)) if is_land else dp_to_px(12.0, dpi)
    raw_pill_y = max(int(short_side * y_ratio), dp_to_px(36.0, dpi))
    pill_x, pill_y = _clamp_overlay_xy(raw_pill_x, raw_pill_y, pill_w, pill_h, sw, sh, dpi)
    pill_phys: Rect = (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h)

    # 2. Edge-snapping dock ball (FloatingOverlayController.computeBallPosition, default right edge)
    ball_px = dp_to_px(BALL_SIZE_DP, dpi)
    ball_margin = dp_to_px(BALL_EDGE_MARGIN_DP, dpi)
    ball_x = max(ball_margin, sw - ball_px - ball_margin)
    min_by = dp_to_px(BALL_MIN_Y_DP, dpi)
    max_by = max(min_by, sh - ball_px - dp_to_px(BALL_BOTTOM_GUARD_DP, dpi))
    ball_y = max(min_by, min(max_by, int(sh * BALL_DEFAULT_Y_RATIO)))
    ball_phys: Rect = (ball_x, ball_y, ball_x + ball_px, ball_y + ball_px)

    # 3. Expanded 5-tab console (OverlayDisplayGeometry.computeExpandedRect)
    margin_px = dp_to_px(16.0, dpi)
    max_w = max(1, sw - margin_px)
    max_h = max(1, sh - margin_px)
    height_dp = sh / density
    if is_land:
        target_w = min(int(sw * PANEL_LAND_WIDTH_RATIO), dp_to_px(PANEL_LAND_MAX_WIDTH_DP, dpi))
        min_w = min(dp_to_px(PANEL_LAND_MIN_WIDTH_DP, dpi), max_w)
        panel_w = max(min_w, min(max_w, target_w))

        height_ratio = PANEL_LAND_SHORT_HEIGHT_RATIO if height_dp <= PANEL_LAND_SHORT_SCREEN_DP else PANEL_LAND_HEIGHT_RATIO
        target_h = min(int(sh * height_ratio), dp_to_px(PANEL_LAND_MAX_HEIGHT_DP, dpi))
        min_h = min(dp_to_px(PANEL_LAND_MIN_HEIGHT_DP, dpi), max_h)
        panel_h = max(min_h, min(max_h, target_h))
    else:
        target_w = min(int(sw * 0.94), dp_to_px(460.0, dpi))
        min_w = min(dp_to_px(300.0, dpi), max_w)
        panel_w = max(min_w, min(max_w, target_w))

        target_h = min(int(sh * 0.76), dp_to_px(600.0, dpi))
        min_h = min(dp_to_px(360.0, dpi), max_h)
        panel_h = max(min_h, min(max_h, target_h))
    pad = dp_to_px(8.0, dpi)
    panel_x = max(pad, min(max(pad, sw - panel_w - pad), (sw - panel_w) // 2))
    panel_y = max(pad, min(max(pad, sh - panel_h - pad), (sh - panel_h) // 2))
    panel_phys: Rect = (panel_x, panel_y, panel_x + panel_w, panel_y + panel_h)

    compact_chrome = is_land and (panel_h / density) <= PANEL_COMPACT_CHROME_MAX_DP
    chrome_dp = PANEL_COMPACT_HEADER_FOOTER_DP if compact_chrome else PANEL_HEADER_FOOTER_DP
    panel_body_dp = round((panel_h / density) - chrome_dp, 2)
    return OverlayGeometry(
        screen_width=sw,
        screen_height=sh,
        dpi=dpi,
        width_dp=round(sw / density, 2),
        height_dp=round(height_dp, 2),
        pill_phys=pill_phys,
        ball_phys=ball_phys,
        panel_phys=panel_phys,
        panel_body_dp=panel_body_dp,
    )


def phys_rect_to_canvas(rect: Rect, layout: ViewportLayout) -> Rect:
    """Project a physical-screen rect ``(l, t, r, b)`` onto the normalized 720p canvas (outward-safe)."""
    sx, sy = layout.raw_per_canvas_pixel
    l, t, r, b = rect
    return (
        max(0, int(floor(l / sx))),
        max(0, int(floor(t / sy))),
        min(layout.canvas_width, int(ceil(r / sx))),
        min(layout.canvas_height, int(ceil(b / sy))),
    )


def rect_in_bounds(rect: Rect, width: int, height: int) -> bool:
    l, t, r, b = rect
    return 0 <= l < r <= width and 0 <= t < b <= height


def rects_intersect(a: Rect, b: Rect) -> bool:
    return not (a[2] <= b[0] or a[0] >= b[2] or a[3] <= b[1] or a[1] >= b[3])


def resolve_presets(preset_keys: Sequence[str] | None = None) -> tuple[ResolutionPreset, ...]:
    """Return validated presets in request order, defaulting to the entire matrix."""
    if not preset_keys:
        return PRESET_MATRIX
    resolved: list[ResolutionPreset] = []
    seen: set[str] = set()
    for raw in preset_keys:
        key = raw.strip()
        if not key:
            continue
        if key not in PRESETS_BY_KEY:
            raise ValueError(f"unknown preset {key!r}; valid presets: {', '.join(PRESETS_BY_KEY)}")
        if key not in seen:
            seen.add(key)
            resolved.append(PRESETS_BY_KEY[key])
    if not resolved:
        raise ValueError("no valid presets selected")
    return tuple(resolved)


def verify_case(
    preset: ResolutionPreset,
    *,
    safe_inset_left: int = 0,
    safe_inset_right: int = 0,
    roi_provider: PageRoiProvider = DEFAULT_ROI_PROVIDER,
    pages: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run full offline geometry, overlay DPI bounds, protected-ROI, and PageRoiProvider verification."""
    errors: list[str] = []
    sw, sh, dpi = preset.width, preset.height, preset.dpi
    insets = dict(safe_inset_left=int(safe_inset_left), safe_inset_right=int(safe_inset_right))

    # 1. Surface & 720p normalized canvas geometry
    surf_w, surf_h = capture_surface_size(sw, sh)
    exp_cw, exp_ch = expected_canvas_size(sw, sh)

    raw_frame = np.full((sh, sw, 3), 32, dtype=np.uint8)
    canvas, layout = capture_canvas(raw_frame, **insets)
    surf_frame = np.full((surf_h, surf_w, 3), 32, dtype=np.uint8)
    _, surf_layout = capture_canvas(surf_frame, **insets)

    if surf_w % 2 != 0 or surf_h % 2 != 0:
        errors.append(f"MediaProjection surface not even-aligned: {surf_w}x{surf_h}")
    if (layout.canvas_width, layout.canvas_height) != (exp_cw, exp_ch):
        errors.append(
            f"canvas mismatch: got {layout.canvas_width}x{layout.canvas_height}, expected {exp_cw}x{exp_ch}"
        )
    # Android rounds the expanded axis up to even (e.g. 1605 -> 1606).
    expected_surface = (exp_cw + exp_cw % 2, exp_ch + exp_ch % 2)
    if (surf_layout.canvas_width, surf_layout.canvas_height) != expected_surface:
        errors.append(
            f"surface->canvas mismatch: surface={surf_layout.canvas_width}x{surf_layout.canvas_height} "
            f"vs expected={expected_surface}"
        )
    if action_layout(canvas) is None:
        errors.append(
            f"action_layout rejected normalized canvas ({layout.canvas_width}x{layout.canvas_height}, {insets})"
        )
    aspect_err = abs((layout.canvas_width / max(1, layout.canvas_height)) - (sw / max(1, sh)))
    if aspect_err > 0.015:
        errors.append(f"aspect ratio drift too large: {aspect_err:.4f}")

    tl_raw = layout.point_to_raw((0, 0), "left", "top")
    br_raw = layout.point_to_raw((REF_WIDTH - 1, REF_HEIGHT - 1), "right", "bottom")
    if not (0 <= tl_raw[0] < sw and 0 <= tl_raw[1] < sh and 0 <= br_raw[0] < sw and 0 <= br_raw[1] < sh):
        errors.append(f"point_to_raw out of physical bounds: tl={tl_raw}, br={br_raw}")

    # 2. Floating overlay physical bounds & protected-ROI non-occlusion at target DPI
    ov = compute_overlay_geometry(sw, sh, dpi)
    pill_in = rect_in_bounds(ov.pill_phys, sw, sh)
    ball_in = rect_in_bounds(ov.ball_phys, sw, sh)
    panel_in = rect_in_bounds(ov.panel_phys, sw, sh)
    if not pill_in:
        errors.append(f"pill_phys out of bounds: {ov.pill_phys} on {sw}x{sh}")
    if not ball_in:
        errors.append(f"ball_phys out of bounds: {ov.ball_phys} on {sw}x{sh}")
    if not panel_in:
        errors.append(f"panel_phys out of bounds: {ov.panel_phys} on {sw}x{sh}")
    if ov.panel_body_dp < MIN_USABLE_PANEL_BODY_DP:
        errors.append(
            f"expanded panel usable body too short: {ov.panel_body_dp}dp < {MIN_USABLE_PANEL_BODY_DP}dp"
        )

    pill_canvas = phys_rect_to_canvas(ov.pill_phys, layout)
    ball_canvas = phys_rect_to_canvas(ov.ball_phys, layout)
    panel_canvas = phys_rect_to_canvas(ov.panel_phys, layout)

    protected_projected: dict[str, list[int]] = {}
    pill_collisions: list[str] = []
    ball_collisions: list[str] = []
    panel_top_collisions: list[str] = []

    for anchor_roi in PROTECTED_ROIS:
        proj = anchor_roi.project(layout, canvas.shape)
        if proj is None:
            errors.append(f"protected ROI failed to project: {anchor_roi.name}")
            continue
        protected_projected[anchor_roi.name] = list(proj)
        if rects_intersect(pill_canvas, proj):
            pill_collisions.append(anchor_roi.name)
            errors.append(f"pill occludes protected ROI {anchor_roi.name}: pill={pill_canvas}, roi={proj}")
        if rects_intersect(ball_canvas, proj):
            ball_collisions.append(anchor_roi.name)
            errors.append(f"dock ball occludes protected ROI {anchor_roi.name}: ball={ball_canvas}, roi={proj}")
        if anchor_roi.name in TOP_BAR_PROTECTED_NAMES and rects_intersect(panel_canvas, proj):
            panel_top_collisions.append(anchor_roi.name)
            # Expanded console auto-collapses on run; on tall tablets (>420dp high) it also clears the top bar.
            if ov.height_dp > PANEL_LAND_SHORT_SCREEN_DP:
                errors.append(
                    f"expanded panel occludes top-bar ROI {anchor_roi.name}: panel={panel_canvas}, roi={proj}"
                )

    # 3. PageRoiProvider L1 ROI checks across all declared core pages
    target_pages = tuple(pages) if pages is not None else tuple(PAGE_ROI_TABLE.keys())
    page_summaries: dict[str, dict[str, Any]] = {}
    for page in target_pages:
        if not roi_provider.has_page(page):
            errors.append(f"PageRoiProvider missing page: {page}")
            continue
        rects = roi_provider.rois_for(page, canvas)
        if not rects:
            errors.append(f"PageRoiProvider returned empty ROIs for page: {page}")
            continue
        invalid_rects = [
            list(r)
            for r in rects
            if not (
                0 <= r[0] < r[2] <= layout.canvas_width
                and 0 <= r[1] < r[3] <= layout.canvas_height
                and (r[2] - r[0]) >= 8
                and (r[3] - r[1]) >= 8
            )
        ]
        if invalid_rects:
            errors.append(f"invalid L1 ROI rect(s) on {page}: {invalid_rects}")
        atlas, mapping = build_roi_atlas(canvas, rects)
        atlas_h, atlas_w = int(atlas.shape[0]), int(atlas.shape[1])
        if atlas_h % 32 != 0 or atlas_w % 32 != 0 or len(mapping) != len(rects):
            errors.append(
                f"invalid ROI atlas on {page}: shape={atlas_w}x{atlas_h}, mapped={len(mapping)}/{len(rects)}"
            )
        ratio = round(float(roi_provider.pixel_ratio(page, canvas)), 4)
        if not (0.0 < ratio < 1.0):
            errors.append(f"pixel_ratio out of (0, 1) on {page}: {ratio}")
        if page in HOT_SINGLE_DECISION_PAGES and ratio > HOT_PAGE_MAX_PIXEL_RATIO:
            errors.append(f"hot page {page} pixel_ratio {ratio} exceeds {HOT_PAGE_MAX_PIXEL_RATIO}")
        page_summaries[page] = {
            "roi_count": len(rects),
            "pixel_ratio": ratio,
            "atlas_size": [atlas_w, atlas_h],
        }

    return {
        "preset": preset.key,
        "label": preset.label,
        **insets,
        "ok": not errors,
        "errors": errors,
        "display": {
            "raw_size": [sw, sh],
            "dpi": dpi,
            "density": round(preset.density, 3),
            "dp_size": [ov.width_dp, ov.height_dp],
            "aspect": round(preset.aspect, 4),
        },
        "geometry": {
            "surface_size": [surf_w, surf_h],
            "canvas_size": [layout.canvas_width, layout.canvas_height],
            "expected_canvas_size": [exp_cw, exp_ch],
            "aspect_error": round(aspect_err, 5),
            "is_ultrawide": layout.is_ultrawide,
            "is_tall_tablet": layout.is_tall_tablet,
            "is_standard_16_9": layout.is_standard_16_9,
        },
        "overlay": {
            "pill_phys": list(ov.pill_phys),
            "pill_canvas": list(pill_canvas),
            "pill_in_bounds": pill_in,
            "pill_collisions": pill_collisions,
            "ball_phys": list(ov.ball_phys),
            "ball_canvas": list(ball_canvas),
            "ball_in_bounds": ball_in,
            "ball_collisions": ball_collisions,
            "panel_phys": list(ov.panel_phys),
            "panel_canvas": list(panel_canvas),
            "panel_in_bounds": panel_in,
            "panel_body_dp": ov.panel_body_dp,
            "panel_top_collisions": panel_top_collisions,
            "protected_rois_canvas": protected_projected,
        },
        "roi_pages": {
            "checked_count": len(page_summaries),
            "pages": page_summaries,
        },
    }


def run_offline_verify(
    *,
    preset_keys: Sequence[str] | None = None,
    safe_insets_override: Sequence[int] | None = None,
    roi_provider: PageRoiProvider = DEFAULT_ROI_PROVIDER,
) -> dict[str, Any]:
    """Verify all selected resolution presets (and cutout inset variants) offline."""
    presets = resolve_presets(preset_keys)
    results: list[dict[str, Any]] = []
    for preset in presets:
        insets = preset.safe_inset_cases if safe_insets_override is None else tuple(
            (int(left), 0) for left in safe_insets_override
        )
        for left, right in insets:
            results.append(verify_case(preset, safe_inset_left=left, safe_inset_right=right, roi_provider=roi_provider))
    passed = sum(1 for item in results if item["ok"])
    return {
        "mode": "offline_verify",
        "ok": passed == len(results),
        "preset_count": len(presets),
        "case_count": len(results),
        "passed_count": passed,
        "failed_count": len(results) - passed,
        "cases": results,
    }


# ---------------------------------------------------------------------------
# Live ADB Emulator Matrix Mode (guarded with guaranteed wm size/density reset)
# ---------------------------------------------------------------------------
AdbRunner = Callable[[Sequence[str], float], subprocess.CompletedProcess[bytes]]
DiagnoseHook = Callable[..., dict[str, Any]]


def _default_adb_runner(cmd: Sequence[str], timeout_s: float) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        list(cmd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout_s,
        check=False,
    )


class AdbDisplayController:
    """Thin ADB display/screencap wrapper with explicit reset support and injectable runner."""

    def __init__(
        self,
        serial: str,
        *,
        adb_bin: str = "adb",
        runner: AdbRunner | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        clean_serial = str(serial or "").strip()
        if not clean_serial:
            raise ValueError("--serial is required for --live-adb mode")
        self.serial = clean_serial
        self.adb_bin = str(adb_bin or "adb").strip() or "adb"
        self._runner = runner or _default_adb_runner
        self.timeout_s = float(timeout_s)

    def _run(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        cmd = [self.adb_bin, "-s", self.serial, *args]
        proc = self._runner(cmd, self.timeout_s)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            out = proc.stdout.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"adb command failed ({proc.returncode}): {' '.join(cmd)} | {err or out}")
        return proc

    def set_size(self, width: int, height: int) -> None:
        self._run("shell", "wm", "size", f"{int(width)}x{int(height)}")

    def set_density(self, dpi: int) -> None:
        self._run("shell", "wm", "density", str(int(dpi)))

    def reset_display(self) -> dict[str, Any]:
        """Force ``wm size reset; wm density reset``; retry individually if chained command fails."""
        attempts: list[dict[str, Any]] = []
        try:
            self._run("shell", "wm size reset; wm density reset")
            return {"ok": True, "command": "wm size reset; wm density reset", "attempts": attempts}
        except Exception as exc:
            attempts.append({"command": "wm size reset; wm density reset", "error": str(exc)})
        ok_all = True
        for sub in (("shell", "wm", "size", "reset"), ("shell", "wm", "density", "reset")):
            try:
                self._run(*sub)
                attempts.append({"command": " ".join(sub), "ok": True})
            except Exception as exc:
                ok_all = False
                attempts.append({"command": " ".join(sub), "ok": False, "error": str(exc)})
        return {"ok": ok_all, "command": "wm size reset; wm density reset", "attempts": attempts}

    def screencap_png(self) -> bytes:
        proc = self._run("exec-out", "screencap", "-p")
        data = proc.stdout
        if not data or not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError(f"adb screencap did not return valid PNG bytes (len={len(data)})")
        return data


def _load_diagnose_screenshot_fn() -> DiagnoseHook | None:
    """Dynamically load ``tools/diagnose_screenshot.py:diagnose_image`` when present (post-merge)."""
    diag_path = REPO_ROOT / "tools" / "diagnose_screenshot.py"
    if not diag_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("ma9_tools_diagnose_screenshot", diag_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    fn = getattr(module, "diagnose_image", None)
    return fn if callable(fn) else None


def _builtin_fallback_diagnose(
    image_path: Path,
    *,
    safe_inset_left: int = 0,
    safe_inset_right: int = 0,
    out_vis: Path | None = None,
) -> dict[str, Any]:
    """Minimal fallback screenshot diagnosis used only if ``tools/diagnose_screenshot.py`` is absent."""
    raw_bytes = np.fromfile(image_path, dtype=np.uint8)
    raw = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR) if raw_bytes.size else None
    if raw is None or raw.ndim != 3:
        raise ValueError(f"failed to decode PNG screenshot: {image_path}")
    raw_h, raw_w = int(raw.shape[0]), int(raw.shape[1])
    canvas, layout = capture_canvas(raw, safe_inset_left=safe_inset_left, safe_inset_right=safe_inset_right)
    vis_saved: str | None = None
    if out_vis is not None:
        vis = canvas.copy()
        for roi in PROTECTED_ROIS:
            proj = roi.project(layout, canvas.shape)
            if proj is not None:
                cv2.rectangle(vis, (proj[0], proj[1]), (proj[2], proj[3]), (0, 220, 255), 2)
        out_vis.parent.mkdir(parents=True, exist_ok=True)
        ok, enc = cv2.imencode(".png", vis)
        if ok:
            out_vis.write_bytes(enc.tobytes())
            vis_saved = str(out_vis)
    return {
        "diagnose_source": "builtin_fallback",
        "image": str(image_path),
        "geometry": {
            "raw_size": [raw_w, raw_h],
            "canvas_size": [layout.canvas_width, layout.canvas_height],
        },
        "viewport": {
            "supported": True,
            "safe_insets": {"left": layout.safe_inset_left, "right": layout.safe_inset_right},
        },
        "out_vis": vis_saved,
    }


def run_live_adb_matrix(
    serial: str,
    *,
    preset_keys: Sequence[str] | None = None,
    out_dir: Path | None = None,
    adb_bin: str = "adb",
    settle_seconds: float = 1.5,
    models_dir: Path | None = None,
    adb_runner: AdbRunner | None = None,
    diagnose_fn: DiagnoseHook | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Sweep emulator through presets via ADB, capture + diagnose each, and ALWAYS reset display."""
    presets = resolve_presets(preset_keys)
    target_dir = Path(out_dir) if out_dir is not None else Path(tempfile.mkdtemp(prefix="ma9_res_matrix_"))
    target_dir.mkdir(parents=True, exist_ok=True)

    adb = AdbDisplayController(serial, adb_bin=adb_bin, runner=adb_runner)
    resolved_diag = diagnose_fn or _load_diagnose_screenshot_fn()
    diag_source = "injected" if diagnose_fn is not None else (
        "diagnose_screenshot" if resolved_diag is not None else "builtin_fallback"
    )

    entries: list[dict[str, Any]] = []
    sweep_error: str | None = None
    reset_status: dict[str, Any] = {"ok": False, "command": "not_run"}

    try:
        for preset in presets:
            adb.set_size(preset.width, preset.height)
            adb.set_density(preset.dpi)
            if settle_seconds > 0:
                sleep_fn(float(settle_seconds))
            png_bytes = adb.screencap_png()
            raw_path = target_dir / f"{preset.key}_{preset.width}x{preset.height}_{preset.dpi}dpi.png"
            raw_path.write_bytes(png_bytes)

            arr = cv2.imdecode(np.frombuffer(png_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
            cap_size = [int(arr.shape[1]), int(arr.shape[0])] if arr is not None else [0, 0]

            inset_reports: list[dict[str, Any]] = []
            for left, right in preset.safe_inset_cases:
                insets = dict(safe_inset_left=left, safe_inset_right=right)
                suffix = f"right{right}" if right else str(left)
                vis_path = target_dir / f"{preset.key}_inset{suffix}_vis.png"
                if resolved_diag is not None:
                    diag = resolved_diag(
                        raw_path,
                        root=REPO_ROOT,
                        **insets,
                        models_dir=models_dir,
                        out_vis=vis_path,
                    )
                else:
                    diag = _builtin_fallback_diagnose(raw_path, **insets, out_vis=vis_path)
                offline_check = verify_case(preset, **insets)
                inset_reports.append(
                    {
                        **insets,
                        "vis_path": str(vis_path),
                        "offline_ok": offline_check["ok"],
                        "offline_errors": offline_check["errors"],
                        "diagnosis": diag,
                    }
                )

            entries.append(
                {
                    "preset": preset.key,
                    "label": preset.label,
                    "requested_size": [preset.width, preset.height],
                    "requested_dpi": preset.dpi,
                    "captured_size": cap_size,
                    "size_matched": cap_size == [preset.width, preset.height],
                    "image_path": str(raw_path),
                    "insets": inset_reports,
                    "ok": cap_size == [preset.width, preset.height]
                    and all(r["offline_ok"] for r in inset_reports),
                }
            )
    except BaseException as exc:
        sweep_error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        reset_status = adb.reset_display()
        summary_snapshot = {
            "mode": "live_adb",
            "serial": adb.serial,
            "diagnose_source": diag_source,
            "out_dir": str(target_dir),
            "reset": reset_status,
            "error": sweep_error,
            "completed_presets": len(entries),
            "results": entries,
        }
        (target_dir / "matrix_report.json").write_text(
            json.dumps(summary_snapshot, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    ok_all = bool(reset_status.get("ok")) and all(item["ok"] for item in entries)
    report = {
        "mode": "live_adb",
        "ok": ok_all,
        "serial": adb.serial,
        "diagnose_source": diag_source,
        "out_dir": str(target_dir),
        "reset": reset_status,
        "preset_count": len(presets),
        "completed_presets": len(entries),
        "results": entries,
    }
    (target_dir / "matrix_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def format_offline_report(report: Mapping[str, Any]) -> str:
    """Format offline matrix verification into a concise, readable summary table."""
    lines = [
        f"=== MA9 Multi-Resolution / High-DPI Matrix Offline Verify ({'PASS' if report['ok'] else 'FAIL'}) ===",
        f"Presets: {report['preset_count']} | Cases: {report['passed_count']}/{report['case_count']} passed",
        "",
    ]
    for case in report["cases"]:
        disp = case["display"]
        geom = case["geometry"]
        ov = case["overlay"]
        tag = "PASS" if case["ok"] else "FAIL"
        lines.append(
            f"[{tag}] {case['preset']} (insets={case['safe_inset_left']},{case['safe_inset_right']}) | "
            f"{disp['raw_size'][0]}x{disp['raw_size'][1]}@{disp['dpi']}dpi "
            f"({disp['dp_size'][0]:.0f}x{disp['dp_size'][1]:.0f}dp) -> "
            f"canvas {geom['canvas_size'][0]}x{geom['canvas_size'][1]} | "
            f"pill={ov['pill_canvas']} panel_body={ov['panel_body_dp']}dp | "
            f"L1_pages={case['roi_pages']['checked_count']}"
        )
        for err in case["errors"]:
            lines.append(f"       ERROR: {err}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="emulator_resolution_matrix.py",
        description="MA9 multi-resolution & high-DPI 1:1 device-replication matrix inspector.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--offline-verify",
        action="store_true",
        help="Offline verification of 720p canvas, DPI overlay bounds, protected ROIs, and PageRoiProvider",
    )
    mode.add_argument(
        "--live-adb",
        action="store_true",
        help="Live ADB sweep on an emulator (changes wm size/density per preset and ALWAYS resets in finally)",
    )
    parser.add_argument("--serial", help="ADB device serial for --live-adb (e.g. 127.0.0.1:16384)")
    parser.add_argument("--adb", default="adb", help="Path to adb executable (default: adb)")
    parser.add_argument(
        "--presets",
        help=f"Comma-separated preset keys (default all: {','.join(PRESETS_BY_KEY)})",
    )
    parser.add_argument(
        "--safe-insets",
        help="Optional comma-separated safe_inset_left override in --offline-verify (e.g. 0,48,72)",
    )
    parser.add_argument("--settle-seconds", type=float, default=1.5, help="Wait seconds after wm size/density")
    parser.add_argument("--out-dir", type=Path, help="Output directory for --live-adb captures/vis/report")
    parser.add_argument("--models", type=Path, help="Optional PP-OCR models dir forwarded to diagnose_screenshot")
    parser.add_argument("--out-json", type=Path, help="Optional path to write full JSON report")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON report to stdout")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    preset_keys = [s.strip() for s in args.presets.split(",") if s.strip()] if args.presets else None
    safe_insets = (
        [int(s.strip()) for s in args.safe_insets.split(",") if s.strip()]
        if args.safe_insets
        else None
    )

    try:
        if args.offline_verify:
            report = run_offline_verify(preset_keys=preset_keys, safe_insets_override=safe_insets)
        else:
            if not args.serial:
                parser.error("--live-adb requires --serial <ip:port>")
            report = run_live_adb_matrix(
                args.serial,
                preset_keys=preset_keys,
                out_dir=args.out_dir,
                adb_bin=args.adb,
                settle_seconds=args.settle_seconds,
                models_dir=args.models,
            )
    except Exception as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.offline_verify:
        print(format_offline_report(report))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
