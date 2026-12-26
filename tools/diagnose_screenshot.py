"""Offline single-screenshot X-ray diagnostic CLI for multi-device MA9 debugging.

Given a raw phone/tablet/emulator screenshot, mirrors Android's ``CaptureGeometry``
downscaling and ``ViewportLayout`` 720p normalization, runs on-device-equivalent
``AndroidReplayOcr`` (or injected ``--ocr-json`` / graceful image-only fallback),
evaluates ``PageCatalog`` L2 + every registered L1 ROI page, probes key templates
(``free``, ``promo_loot_card``, ``promo_loot_zero``, ``home``, ``back_arrow_point``,
and ``daily_gallery`` ``tile_diag``), and optionally renders an annotated visual
overlay image via ``--out-vis``.

Strictly offline and read-only: never connects to devices, never sends input, and
never writes files unless ``--out-vis`` is explicitly supplied by the caller.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys
from typing import Any, Callable, Mapping, Sequence

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ma9_agent.daily_event_screen import (
    _tall_scales,
    image_folder,
    locate_loot_tile_points,
    selected_loot,
    template_peak,
)
from ma9_agent.engine.evidence import Observation, Sighting
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import (
    DEFAULT_ROI_PROVIDER,
    MODAL_GUARD_ROIS,
    PAGE_ROI_TABLE,
    WALLET_ROI,
    _UW_WALLET_ROIS,
    read_roi_batch,
)
from ma9_agent.screen_evidence import back_arrow_point, home_icon_point, navigation_template
from ma9_agent.viewport import (
    REF_ASPECT,
    ViewportLayout,
    capture_canvas,
    layout_of_frame,
    template_scales,
)
from ma9_agent.vision import best_template_peak

Rect = tuple[int, int, int, int]
_MODEL_FILES = ("det.onnx", "rec.onnx", "keys.txt")


def _round_half_up(value: float) -> int:
    return int(math.floor(value + 0.5))


def capture_geometry_surface_size(width: int, height: int) -> tuple[int, int]:
    """Mirror Android ``CaptureGeometry.surfaceSize(w, h)`` exactly."""
    if width <= 0 or height <= 0:
        raise ValueError(f"invalid raw dimensions: {width}x{height}")

    def even_up(v: float) -> int:
        return max(2, (_round_half_up(v) + 1) // 2 * 2)

    if width < height:
        if width <= 720:
            return width, height
        return 720, max(2, _round_half_up(height * 720.0 / width) // 2 * 2)
    if width / height >= REF_ASPECT - 0.01:
        if height <= 720:
            return width, height
        return even_up(width * 720.0 / height), 720
    if width <= 1280:
        return width, height
    return 1280, even_up(height * 1280.0 / width)


def resize_to_capture_surface(raw_bgr: np.ndarray) -> tuple[np.ndarray, tuple[int, int]]:
    """Resize raw BGR screenshot to Android MediaProjection isotropic surface size."""
    h, w = int(raw_bgr.shape[0]), int(raw_bgr.shape[1])
    sw, sh = capture_geometry_surface_size(w, h)
    bgr = raw_bgr[:, :, :3] if raw_bgr.shape[2] > 3 else raw_bgr
    if (w, h) == (sw, sh):
        return bgr.copy(), (sw, sh)
    interp = cv2.INTER_AREA if (w > sw or h > sh) else cv2.INTER_LINEAR
    return cv2.resize(bgr, (sw, sh), interpolation=interp), (sw, sh)


def compute_three_zone_stats(frame_bgr: np.ndarray) -> dict[str, dict[str, float]]:
    """Compute Left / Center / Right third average RGB and Rec.601 luminance."""
    h, w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    x1 = max(1, w // 3)
    x2 = max(x1 + 1, (2 * w) // 3) if w >= 3 else w
    zones = {
        "left": (0, x1),
        "center": (x1, min(w, x2)),
        "right": (min(w - 1, x2), w),
    }
    stats: dict[str, dict[str, float]] = {}
    for name, (za, zb) in zones.items():
        patch = frame_bgr[:, za:max(za + 1, zb), :3]
        mean_b, mean_g, mean_r = (float(v) for v in patch.reshape(-1, 3).mean(axis=0))
        luma = 0.299 * mean_r + 0.587 * mean_g + 0.114 * mean_b
        stats[name] = {
            "x_span": [int(za), int(max(za + 1, zb))],
            "avg_r": round(mean_r, 1),
            "avg_g": round(mean_g, 1),
            "avg_b": round(mean_b, 1),
            "avg_luma": round(luma, 1),
        }
    return stats


def _filter_rows_by_rects(rows: Sequence[Mapping[str, Any]], rects: Sequence[Rect]) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for row in rows:
        box = row.get("box") if isinstance(row, Mapping) else None
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        cx = float(box[0]) + float(box[2]) / 2.0
        cy = float(box[1]) + float(box[3]) / 2.0
        if any(l <= cx <= r and t <= cy <= b for l, t, r, b in rects):
            matched.append(dict(row))
    return matched


@dataclass
class OcrBackend:
    mode: str  # "android_replay_ocr" | "ocr_json" | "unavailable"
    warning: str | None
    models_dir: str | None
    full_frame: Callable[[np.ndarray], list[dict[str, Any]]]
    l1_batch: Callable[[np.ndarray, Sequence[Rect], str], list[dict[str, Any]]]
    read_line: Callable[..., list[dict[str, Any]]] | None
    read_part: Callable[[np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]] | None


def _has_model_files(directory: Path) -> bool:
    return directory.is_dir() and all((directory / fname).is_file() for fname in _MODEL_FILES)


def discover_models_dir(root: Path, explicit: Path | None = None) -> Path | None:
    if explicit is not None:
        return explicit if _has_model_files(explicit) else None
    candidates = [
        root / "assets/resource/model/ocr",
        root / "resource/model/ocr",
    ]
    if root.parent.name == "worktrees" and len(root.parents) >= 3:
        candidates.append(root.parents[2] / "assets/resource/model/ocr")
    for candidate in candidates:
        if _has_model_files(candidate):
            return candidate
    return None


def _load_ocr_json(path: Path) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return [dict(r) for r in payload if isinstance(r, Mapping)], {}
    if isinstance(payload, Mapping):
        rows = payload.get("rows", payload.get("l2", []))
        l1_map: dict[str, list[dict[str, Any]]] = {}
        raw_l1 = payload.get("l1")
        if isinstance(raw_l1, Mapping):
            for page_name, page_rows in raw_l1.items():
                if isinstance(page_rows, list):
                    l1_map[str(page_name)] = [dict(r) for r in page_rows if isinstance(r, Mapping)]
        return [dict(r) for r in rows if isinstance(r, Mapping)], l1_map
    raise ValueError("--ocr-json 内容必须为 OCR 行数组或包含 rows/l2 的 JSON 对象")


def load_ocr_backend(
    root: Path,
    *,
    models_dir: Path | None = None,
    ocr_json: Path | None = None,
    replay_cls: Any = None,
) -> OcrBackend:
    """Load injected JSON OCR, live ``AndroidReplayOcr``, or graceful unavailable fallback."""
    if ocr_json is not None:
        rows, l1_map = _load_ocr_json(ocr_json)

        def _read_part(_frame: np.ndarray, roi: tuple[int, int, int, int]) -> list[dict[str, Any]]:
            rx, ry, rw, rh = roi
            return _filter_rows_by_rects(rows, [(rx, ry, rx + rw, ry + rh)])

        def _read_line(
            frame: np.ndarray, roi: tuple[int, int, int, int], *, model: str = ""
        ) -> list[dict[str, Any]]:
            _ = model
            return _read_part(frame, roi)

        return OcrBackend(
            mode="ocr_json",
            warning=None,
            models_dir=None,
            full_frame=lambda _frame: [dict(r) for r in rows],
            l1_batch=lambda _frame, rects, page: (
                [dict(r) for r in l1_map[page]] if page in l1_map else _filter_rows_by_rects(rows, rects)
            ),
            read_line=_read_line,
            read_part=_read_part,
        )

    resolved_models = discover_models_dir(root, models_dir)
    if resolved_models is None:
        checked = str(models_dir) if models_dir is not None else str(root / "assets/resource/model/ocr")
        return OcrBackend(
            mode="unavailable",
            warning=(
                f"未找到完整 PP-OCR 模型目录（{checked} 缺少 det.onnx/rec.onnx/keys.txt），"
                "已降级为纯图像几何与模板诊断；可通过 --models 指定模型目录或 --ocr-json 注入 OCR 结果。"
            ),
            models_dir=None,
            full_frame=lambda _frame: [],
            l1_batch=lambda _frame, _rects, _page: [],
            read_line=None,
            read_part=None,
        )

    try:
        if replay_cls is None:
            from tools.replay_android_ocr import AndroidReplayOcr

            replay_cls = AndroidReplayOcr
        engine = replay_cls(resolved_models)
    except ImportError as exc:
        return OcrBackend(
            mode="unavailable",
            warning=(
                f"当前 Python 环境缺少依赖（{exc}），已降级为纯图像几何与模板诊断；"
                "可安装 onnxruntime 或使用 --ocr-json 注入 OCR 结果。"
            ),
            models_dir=str(resolved_models),
            full_frame=lambda _frame: [],
            l1_batch=lambda _frame, _rects, _page: [],
            read_line=None,
            read_part=None,
        )
    except Exception as exc:  # pragma: no cover - defensive runtime fallback
        return OcrBackend(
            mode="unavailable",
            warning=f"加载 AndroidReplayOcr 失败（{type(exc).__name__}: {exc}），已降级为纯图像几何与模板诊断。",
            models_dir=str(resolved_models),
            full_frame=lambda _frame: [],
            l1_batch=lambda _frame, _rects, _page: [],
            read_line=None,
            read_part=None,
        )

    return OcrBackend(
        mode="android_replay_ocr",
        warning=None,
        models_dir=str(resolved_models),
        full_frame=lambda frame: list(engine(frame) or ()),
        l1_batch=lambda frame, rects, _page: read_roi_batch(lambda img: engine(img), frame, rects),
        read_line=lambda frame, roi, model="": list(engine(frame, roi, only_rec=True, model=model) or ()),
        read_part=lambda frame, roi: list(engine(frame, roi) or ()),
    )


def named_rois_for(page: str, frame: np.ndarray) -> list[tuple[str, Rect]]:
    """Mirror ``DEFAULT_ROI_PROVIDER.rois_for(page, frame)`` while retaining ROI names."""
    spec = PAGE_ROI_TABLE.get(page)
    if spec is None or frame is None or getattr(frame, "ndim", 0) < 2:
        return []
    layout = layout_of_frame(frame)
    items = list(spec.rois) + (list(MODAL_GUARD_ROIS) if spec.include_modal_guard else [])
    if layout.is_ultrawide and any(item is WALLET_ROI for item in items):
        expanded = []
        for item in items:
            if item is WALLET_ROI:
                expanded.extend(_UW_WALLET_ROIS)
            else:
                expanded.append(item)
        items = expanded
    projected: list[tuple[str, Rect]] = []
    seen: set[Rect] = set()
    for item in items:
        rect = item.project(layout, frame.shape)
        if rect is not None and rect not in seen:
            seen.add(rect)
            projected.append((item.name, rect))
    return [
        (name, rect)
        for i, (name, rect) in enumerate(projected)
        if not any(
            j != i and ol <= rect[0] and ot <= rect[1] and or_ >= rect[2] and ob >= rect[3]
            for j, (_, (ol, ot, or_, ob)) in enumerate(projected)
        )
    ]


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in value]
    if hasattr(value, "_asdict"):
        return _json_safe(value._asdict())
    return str(value)


def _summarize_sighting(sighting: Sighting) -> dict[str, Any]:
    controls = {
        name: {
            "label": ctrl.label,
            "point": [int(ctrl.point[0]), int(ctrl.point[1])],
            "size": [int(ctrl.size[0]), int(ctrl.size[1])],
            "navigates": bool(ctrl.navigates),
        }
        for name, ctrl in sighting.read.controls.items()
    }
    return {
        "page": sighting.page,
        "ident": _json_safe(sighting.read.identity),
        "note": sighting.note,
        "provisional": bool(sighting.read.provisional),
        "facts": _json_safe(dict(sighting.read.facts)),
        "controls": controls,
        "risk": {
            "level": int(sighting.risk.level),
            "name": sighting.risk.level.name,
            "words": list(sighting.risk.words),
        },
        "raw_risk": {
            "level": int(sighting.raw.level),
            "name": sighting.raw.level.name,
            "words": list(sighting.raw.words),
        },
        "explained_count": len(sighting.read.explained),
    }


def _peak_dict(peak: Any, search_rect: Rect, **extra: Any) -> dict[str, Any]:
    if peak is None:
        return {"score": None, "scale": None, "box": None, "center": None, "search_rect": list(search_rect), **extra}
    return {
        "score": round(float(peak.score), 4),
        "scale": round(float(peak.scale), 4),
        "box": [int(v) for v in peak.box],
        "center": [int(peak.center[0]), int(peak.center[1])],
        "search_rect": [int(v) for v in search_rect],
        **extra,
    }


def _probe_templates(
    canvas: np.ndarray,
    layout: ViewportLayout,
    l2_rows: Sequence[Mapping[str, Any]],
    root: Path,
) -> dict[str, Any]:
    ch, cw = int(canvas.shape[0]), int(canvas.shape[1])
    images = image_folder(root)
    daily_loot_dir = images / "daily_loot"
    daily_events_dir = images / "daily_events"

    # 1. back_arrow_point
    back_pt = back_arrow_point(canvas)

    # 2. free (daily_loot/free.png) aligned with daily_event_screen.selected_loot
    tall = layout.canvas_height > 730
    dy = layout.extra_height // 2
    free_ref = (80, 110, 410, 210 + dy) if tall else (
        (90, 115, 450, 210) if layout.is_ultrawide else (90, 115, 380, 192 + dy)
    )
    free_rect = layout.bounds_ltrb_to_canvas(free_ref, "left")
    if layout.is_ultrawide:
        free_rect = (min(max(0, layout.active_left + free_ref[0]), free_rect[0]), *free_rect[1:])
    try:
        free_peak = template_peak(canvas, daily_loot_dir, "free", free_rect)
        free_info = _peak_dict(free_peak, free_rect)
        try:
            free_info["selected_loot_point"] = (
                list(pt)
                if (pt := selected_loot(canvas, "每日车辆战利品活动规则", images)) is not None
                else None
            )
        except RuntimeError as exc:
            free_info["selected_loot_error"] = str(exc)
    except Exception as exc:
        free_info = {"score": None, "scale": None, "search_rect": list(free_rect), "error": str(exc)}

    # 3. promo_loot_card (daily_events/promo_loot_card.png)
    card_strip: Rect = (
        60,
        440 if layout.is_ultrawide else 470,
        max(61, cw - 60),
        max(471, ch - 10),
    )
    card_peak = None
    try:
        card_peak = template_peak(canvas, daily_events_dir, "promo_loot_card", card_strip)
        card_info = _peak_dict(card_peak, card_strip)
    except Exception as exc:
        card_info = {"score": None, "scale": None, "search_rect": list(card_strip), "error": str(exc)}

    # 4. promo_loot_zero (daily_events/promo_loot_zero.png)
    zero_band: Rect = (
        0,
        max(0, int(round(layout.y_to_canvas(380, "bottom")))),
        cw,
        min(ch, max(1, int(round(layout.y_to_canvas(600, "bottom"))))),
    )
    try:
        local_peak = None
        local_rect: Rect | None = None
        if card_peak is not None:
            cx, cy = card_peak.center
            card_scale = card_peak.scale if (ch <= 730 and layout.is_ultrawide) else (ch / 720.0 if ch > 730 else 1.0)
            local_rect = (
                max(0, min(cw - 1, cx + 22)),
                max(0, min(ch - 1, cy - round(104 * card_scale))),
                max(1, min(cw, cx + round(102 * card_scale))),
                max(1, min(ch, cy - 42)),
            )
            if local_rect[2] - local_rect[0] >= 16 and local_rect[3] - local_rect[1] >= 16:
                local_peak = template_peak(canvas, daily_events_dir, "promo_loot_zero", local_rect)
        band_peak = template_peak(canvas, daily_events_dir, "promo_loot_zero", zero_band)
        if local_peak is not None and (band_peak is None or local_peak.score >= band_peak.score):
            assert local_rect is not None
            zero_info = _peak_dict(local_peak, local_rect, scope="card_badge")
        else:
            zero_info = _peak_dict(band_peak, zero_band, scope="gallery_band")
        if local_peak is not None and local_rect is not None and zero_info.get("scope") != "card_badge":
            zero_info["card_badge_score"] = round(float(local_peak.score), 4)
            zero_info["card_badge_scale"] = round(float(local_peak.scale), 4)
    except Exception as exc:
        zero_info = {"score": None, "scale": None, "search_rect": list(zero_band), "error": str(exc)}

    # 5. home (navigation/home.png)
    home_tpl = navigation_template(root)
    hx, _hy = layout.point_to_canvas((1250, 30), "right", v_anchor="top")
    if layout.is_ultrawide:
        home_rect: Rect = (max(0, hx - 120), 0, min(cw, hx + 30), min(ch, 76))
    else:
        home_rect = (max(0, hx - 42), 0, min(cw, hx + 30), min(ch, 60))
    if home_tpl is not None:
        samples: dict[float, np.ndarray] = {1.0: home_tpl}
        extra = (1.25,) if layout.is_ultrawide else ()
        for sc in (*template_scales(ch, rounded=True)[1:], *extra):
            if sc not in samples:
                samples[sc] = cv2.resize(
                    home_tpl, (round(47 * sc), round(46 * sc)), interpolation=cv2.INTER_LINEAR
                )
        home_peak = best_template_peak(canvas, home_rect, home_tpl, samples.items(), fixed_centers=True)
        strict_pt = home_icon_point(canvas, home_tpl, discovery=False)
        disc_pt = home_icon_point(canvas, home_tpl, discovery=True)
        home_info = _peak_dict(
            home_peak,
            home_rect,
            strict_point=list(strict_pt) if strict_pt else None,
            discovery_point=list(disc_pt) if disc_pt else None,
        )
    else:
        home_info = {"score": None, "scale": None, "search_rect": list(home_rect), "error": "missing home.png"}

    # 6. daily_gallery tile_diag
    tile_diag: dict[str, Any] = {}
    tile_points: list[list[int]] = []
    tile_error: str | None = None
    try:
        pts = locate_loot_tile_points(canvas, l2_rows, daily_events_dir, diag=tile_diag)
        tile_points = [[int(p[0]), int(p[1])] for p in pts]
    except Exception as exc:
        tile_error = str(exc)

    return {
        "back_arrow_point": [int(back_pt[0]), int(back_pt[1])] if back_pt is not None else None,
        "templates": {
            "free": free_info,
            "promo_loot_card": card_info,
            "promo_loot_zero": zero_info,
            "home": home_info,
        },
        "daily_gallery_tile_diag": {
            "points": tile_points,
            "diag": _json_safe(tile_diag),
            **({"error": tile_error} if tile_error else {}),
        },
        "tall_scales": list(_tall_scales(canvas)),
    }


def _draw_dashed_vline(img: np.ndarray, x: int, color: tuple[int, int, int], step: int = 12) -> None:
    h, w = img.shape[:2]
    if not (0 <= x < w):
        return
    for y in range(0, h, step * 2):
        cv2.line(img, (x, y), (x, min(h - 1, y + step)), color, 2)


def _draw_crosshair(
    img: np.ndarray,
    point: tuple[int, int],
    label: str,
    color: tuple[int, int, int] = (230, 40, 255),
) -> None:
    h, w = img.shape[:2]
    px = max(0, min(w - 1, int(point[0])))
    py = max(0, min(h - 1, int(point[1])))
    cv2.circle(img, (px, py), 10, color, 2)
    cv2.line(img, (max(0, px - 16), py), (min(w - 1, px + 16), py), color, 2)
    cv2.line(img, (px, max(0, py - 16)), (px, min(h - 1, py + 16)), color, 2)
    tx = min(max(4, px + 12), max(4, w - 180))
    ty = max(16, py - 10)
    cv2.putText(img, label, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(img, label, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.48, color, 1, cv2.LINE_AA)


def render_diagnostic_vis(
    canvas: np.ndarray,
    report: Mapping[str, Any],
    l2_rows: Sequence[Mapping[str, Any]],
    out_path: Path,
) -> Path:
    """Render active_span, safe_insets, L1 ROI boxes, OCR boxes, and control crosshairs."""
    vis = canvas.copy()
    h, w = vis.shape[:2]
    vp = report.get("viewport") or {}

    # 1. active_span & safe_insets
    span = vp.get("active_span")
    if isinstance(span, list) and len(span) == 2:
        al, ar = int(span[0]), int(span[1])
        cv2.line(vis, (al, 0), (al, h - 1), (255, 220, 0), 2)
        cv2.line(vis, (max(0, ar - 1), 0), (max(0, ar - 1), h - 1), (255, 220, 0), 2)
        cv2.putText(
            vis, f"active:[{al},{ar}]", (max(4, al + 4), 22),
            cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 220, 0), 1, cv2.LINE_AA,
        )
    insets = vp.get("safe_insets") or {}
    il = int(insets.get("left", 0) or 0)
    ir = int(insets.get("right", 0) or 0)
    if il > 0:
        _draw_dashed_vline(vis, il, (0, 140, 255))
    if ir > 0:
        _draw_dashed_vline(vis, max(0, w - ir - 1), (0, 140, 255))

    # 2. L1 ROI boxes for matched L2 page (or first hitting L1 page, or fallback guard/wallet)
    l2 = report.get("l2") or {}
    l1_pages = report.get("l1") or {}
    roi_page = l2.get("page") if l2.get("page") in PAGE_ROI_TABLE else None
    if roi_page is None:
        for pname, pdata in l1_pages.items():
            if isinstance(pdata, Mapping) and pdata.get("hit"):
                roi_page = pname
                break
    rois_to_draw: list[tuple[str, Rect]] = []
    if roi_page is not None:
        rois_to_draw = named_rois_for(roi_page, canvas)
    elif vp.get("supported", True):
        layout = layout_of_frame(canvas)
        for item in (*(_UW_WALLET_ROIS if layout.is_ultrawide else (WALLET_ROI,)), *MODAL_GUARD_ROIS):
            rect = item.project(layout, canvas.shape)
            if rect is not None:
                rois_to_draw.append((item.name, rect))
    for roi_name, (rl, rt, rr, rb) in rois_to_draw:
        cv2.rectangle(vis, (rl, rt), (rr, rb), (0, 215, 255), 2)
        cv2.putText(
            vis, roi_name, (rl + 3, max(14, rt + 15)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 2, cv2.LINE_AA,
        )
        cv2.putText(
            vis, roi_name, (rl + 3, max(14, rt + 15)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 215, 255), 1, cv2.LINE_AA,
        )

    # 3. OCR text boxes
    for idx, row in enumerate(l2_rows):
        box = row.get("box") if isinstance(row, Mapping) else None
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        bx, by, bw, bh = (int(round(float(v))) for v in box)
        cv2.rectangle(vis, (bx, by), (bx + bw, by + bh), (60, 230, 80), 1)
        conf = row.get("confidence")
        tag = f"#{idx} {float(conf):.2f}" if isinstance(conf, (int, float)) else f"#{idx}"
        cv2.putText(
            vis, tag, (bx, max(12, by - 3)),
            cv2.FONT_HERSHEY_SIMPLEX, 0.36, (60, 230, 80), 1, cv2.LINE_AA,
        )

    # 4. Recognized control click crosshairs
    controls = l2.get("controls") or {}
    for idx, (cname, cdata) in enumerate(controls.items()):
        pt = cdata.get("point") if isinstance(cdata, Mapping) else None
        if isinstance(pt, list) and len(pt) == 2:
            ascii_name = cname.encode("ascii", "ignore").decode("ascii").strip() or f"ctrl{idx}"
            _draw_crosshair(vis, (int(pt[0]), int(pt[1])), f"{ascii_name}({pt[0]},{pt[1]})")

    probes = report.get("probes") or {}
    back_pt = probes.get("back_arrow_point")
    if isinstance(back_pt, list) and len(back_pt) == 2 and "返回" not in controls:
        _draw_crosshair(vis, (int(back_pt[0]), int(back_pt[1])), f"back({back_pt[0]},{back_pt[1]})", (255, 120, 60))

    # Legend bar at bottom-left
    legend = (
        f"L2={l2.get('page') or 'None'} | ROI={roi_page or 'guard'} "
        f"| OCR={len(l2_rows)} | CTRLS={len(controls)}"
    )
    cv2.rectangle(vis, (4, max(0, h - 26)), (min(w - 4, 520), h - 4), (0, 0, 0), -1)
    cv2.putText(vis, legend, (10, h - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (255, 255, 255), 1, cv2.LINE_AA)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(".png", vis)
    if not ok:
        raise RuntimeError(f"无法编码可视化图片: {out_path}")
    out_path.write_bytes(encoded.tobytes())
    return out_path


def diagnose_image(
    image_path: Path | str,
    *,
    root: Path | str = ROOT,
    safe_inset_left: int = 0,
    safe_inset_right: int = 0,
    ocr_json: Path | str | None = None,
    models_dir: Path | str | None = None,
    out_vis: Path | str | None = None,
    ocr_backend: OcrBackend | None = None,
) -> dict[str, Any]:
    """Run full offline X-ray diagnosis on one screenshot image."""
    img_path = Path(image_path)
    root_path = Path(root)
    raw_bytes = np.fromfile(img_path, dtype=np.uint8)
    raw = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR) if raw_bytes.size else None
    if raw is None or raw.ndim != 3:
        raise ValueError(f"无法读取图片文件: {img_path}")

    raw_h, raw_w = int(raw.shape[0]), int(raw.shape[1])
    surface, (surf_w, surf_h) = resize_to_capture_surface(raw)

    backend = ocr_backend or load_ocr_backend(
        root_path,
        models_dir=Path(models_dir) if models_dir else None,
        ocr_json=Path(ocr_json) if ocr_json else None,
    )

    try:
        canvas, layout = capture_canvas(
            surface,
            safe_inset_left=int(safe_inset_left),
            safe_inset_right=int(safe_inset_right),
        )
        supported = True
        viewport_error = None
    except ValueError as exc:
        canvas = surface
        layout = None
        supported = False
        viewport_error = str(exc)

    zones = compute_three_zone_stats(canvas)
    report: dict[str, Any] = {
        "image": str(img_path),
        "ocr": {
            "mode": backend.mode,
            "models_dir": backend.models_dir,
            "warning": backend.warning,
        },
        "geometry": {
            "raw_size": [raw_w, raw_h],
            "raw_aspect": round(raw_w / max(1, raw_h), 4),
            "surface_size": [surf_w, surf_h],
            "canvas_size": [int(canvas.shape[1]), int(canvas.shape[0])],
            "canvas_aspect": round(canvas.shape[1] / max(1, canvas.shape[0]), 4),
        },
        "viewport": {
            "supported": supported,
            "error": viewport_error,
            "effective_aspect": (
                round(layout.active_width / max(1, layout.canvas_height), 4) if layout is not None else None
            ),
            "active_span": [int(layout.active_left), int(layout.active_right)] if layout is not None else None,
            "active_width": int(layout.active_width) if layout is not None else None,
            "safe_insets": {
                "left": int(layout.safe_inset_left) if layout is not None else int(safe_inset_left),
                "right": int(layout.safe_inset_right) if layout is not None else int(safe_inset_right),
            },
            "is_standard_16_9": bool(layout.is_standard_16_9) if layout is not None else False,
            "is_ultrawide": bool(layout.is_ultrawide) if layout is not None else False,
            "is_tall_tablet": bool(layout.is_tall_tablet) if layout is not None else False,
            "zones": zones,
        },
    }

    if not supported or layout is None:
        report["l2"] = None
        report["l1"] = {}
        report["l1_hits"] = []
        report["probes"] = {}
        if out_vis is not None:
            saved = render_diagnostic_vis(canvas, report, (), Path(out_vis))
            report["out_vis"] = str(saved)
        return report

    l2_rows = backend.full_frame(canvas)
    report["ocr"]["l2_row_count"] = len(l2_rows)
    report["ocr"]["l2_rows"] = _json_safe(l2_rows)

    catalog = DEFAULT_REGISTRY.catalog_for(
        root=root_path,
        read_line=backend.read_line,
        read_part=backend.read_part,
    )
    l2_sighting = catalog.read(Observation(seq=1, at=0.0, frame=canvas, rows=tuple(l2_rows)))
    report["l2"] = _summarize_sighting(l2_sighting)

    l1_results: dict[str, dict[str, Any]] = {}
    l1_hits: list[str] = []
    for page_name in PAGE_ROI_TABLE:
        rects = DEFAULT_ROI_PROVIDER.rois_for(page_name, canvas)
        pixel_ratio = round(float(DEFAULT_ROI_PROVIDER.pixel_ratio(page_name, canvas)), 4)
        l1_rows = backend.l1_batch(canvas, rects, page_name)
        l1_sighting = catalog.read(Observation(seq=2, at=0.0, frame=canvas, rows=tuple(l1_rows)))
        hit = l1_sighting.page == page_name
        if hit:
            l1_hits.append(page_name)
        l1_results[page_name] = {
            "roi_count": len(rects),
            "pixel_ratio": pixel_ratio,
            "ocr_row_count": len(l1_rows),
            "hit": hit,
            "matched_page": l1_sighting.page,
            "ident": _json_safe(l1_sighting.read.identity),
            "note": l1_sighting.note,
            "risk": {
                "level": int(l1_sighting.risk.level),
                "name": l1_sighting.risk.level.name,
                "words": list(l1_sighting.risk.words),
            },
            "controls": list(l1_sighting.read.controls.keys()),
        }

    report["l1_needs_full_scan"] = bool(DEFAULT_ROI_PROVIDER.needs_full_scan(canvas))
    report["l1_hits"] = l1_hits
    report["l1"] = l1_results
    report["probes"] = _probe_templates(canvas, layout, l2_rows, root_path)

    if out_vis is not None:
        saved = render_diagnostic_vis(canvas, report, l2_rows, Path(out_vis))
        report["out_vis"] = str(saved)
    return report


def format_report(report: Mapping[str, Any]) -> str:
    """Format diagnostic dict into a compact human-readable X-ray report."""
    geom = report["geometry"]
    vp = report["viewport"]
    ocr = report["ocr"]
    lines: list[str] = [
        f"=== MA9 Screenshot X-Ray: {report['image']} ===",
        (
            f"[Geometry] raw={geom['raw_size'][0]}x{geom['raw_size'][1]} (aspect={geom['raw_aspect']:.4f})"
            f" -> surface={geom['surface_size'][0]}x{geom['surface_size'][1]}"
            f" -> canvas={geom['canvas_size'][0]}x{geom['canvas_size'][1]}"
        ),
    ]
    if vp["supported"]:
        span = vp["active_span"]
        insets = vp["safe_insets"]
        regime = "ultrawide" if vp["is_ultrawide"] else ("tall_tablet" if vp["is_tall_tablet"] else "16:9")
        lines.append(
            f"[Viewport] regime={regime} eff_aspect={vp['effective_aspect']:.4f} "
            f"active_span=[{span[0]}, {span[1]}] (w={vp['active_width']}) "
            f"safe_insets=(L={insets['left']}, R={insets['right']})"
        )
    else:
        lines.append(f"[Viewport] UNSUPPORTED: {vp['error']}")

    zone_parts = []
    for name in ("left", "center", "right"):
        z = vp["zones"][name]
        zone_parts.append(
            f"{name}=RGB({z['avg_r']:.0f},{z['avg_g']:.0f},{z['avg_b']:.0f})/Y={z['avg_luma']:.1f}"
        )
    lines.append("[Zones] " + " | ".join(zone_parts))

    ocr_line = f"[OCR] mode={ocr['mode']} l2_rows={ocr.get('l2_row_count', 0)}"
    if ocr.get("models_dir"):
        ocr_line += f" models={ocr['models_dir']}"
    lines.append(ocr_line)
    if ocr.get("warning"):
        lines.append(f"[OCR Warning] {ocr['warning']}")

    l2 = report.get("l2")
    if l2 is not None:
        ctrl_desc = ", ".join(
            f"{k}:{v['label']}@{v['point'][0]},{v['point'][1]}" for k, v in l2["controls"].items()
        ) or "(none)"
        lines.append(
            f"[PageCatalog L2] page={l2['page']} ident={l2['ident']} note={l2['note'] or '-'} "
            f"risk={l2['risk']['name']}({l2['risk']['words']}) raw_risk={l2['raw_risk']['name']}"
        )
        lines.append(f"  controls: {ctrl_desc}")
        lines.append(f"  facts: {json.dumps(l2['facts'], ensure_ascii=False)}")

        l1_hits = report.get("l1_hits") or []
        lines.append(
            f"[PageCatalog L1] needs_full_scan={report.get('l1_needs_full_scan')} "
            f"hits={l1_hits or '(none)'}"
        )
        for pname, pdata in (report.get("l1") or {}).items():
            mark = "HIT" if pdata["hit"] else "miss"
            lines.append(
                f"  - {pname:14s} [{mark:4s}] matched={str(pdata['matched_page']):14s} "
                f"rois={pdata['roi_count']:2d} ratio={pdata['pixel_ratio']:.3f} "
                f"rows={pdata['ocr_row_count']:2d} note={pdata['note'] or '-'}"
            )

        probes = report.get("probes") or {}
        lines.append(f"[Probes] back_arrow_point={probes.get('back_arrow_point')}")
        for tname, tinfo in (probes.get("templates") or {}).items():
            if tinfo.get("error"):
                lines.append(f"  - {tname:16s} error={tinfo['error']}")
            else:
                lines.append(
                    f"  - {tname:16s} score={tinfo.get('score')} scale={tinfo.get('scale')} "
                    f"center={tinfo.get('center')} box={tinfo.get('box')}"
                )
        td = probes.get("daily_gallery_tile_diag") or {}
        lines.append(f"  - daily_gallery.tile_diag: points={td.get('points')} diag={td.get('diag')}")

    if report.get("out_vis"):
        lines.append(f"[Vis] saved={report['out_vis']}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="MA9 多机型离线原图一键 X 光诊断工具（ViewportLayout + PageCatalog L2/L1 + 模板峰值 + 可视化）"
    )
    parser.add_argument("--image", required=True, type=Path, help="待诊断的原始截图或 720p 画布 PNG/JPG 路径")
    parser.add_argument("--safe-inset-left", type=int, default=0, help="720p 画布坐标系下的左侧刘海/挖孔安全区像素")
    parser.add_argument("--safe-inset-right", type=int, default=0, help="720p 画布坐标系下的右侧刘海/挖孔安全区像素")
    parser.add_argument("--out-vis", type=Path, default=None, help="可选：输出标注可视化 PNG 路径（切勿写入仓库目录）")
    parser.add_argument("--ocr-json", type=Path, default=None, help="可选：注入离线 OCR 结果 JSON（无 onnxruntime 时可用）")
    parser.add_argument("--models", type=Path, default=None, help="可选：指定 PP-OCR 模型目录（含 det.onnx/rec.onnx/keys.txt）")
    parser.add_argument("--root", type=Path, default=ROOT, help="可选：指定 MA9 资源根目录")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON（默认输出人类可读诊断报告）")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    report = diagnose_image(
        args.image,
        root=args.root,
        safe_inset_left=args.safe_inset_left,
        safe_inset_right=args.safe_inset_right,
        ocr_json=args.ocr_json,
        models_dir=args.models,
        out_vis=args.out_vis,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
