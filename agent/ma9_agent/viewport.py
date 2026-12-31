"""Unity Expand scales isotropically around 1280x720. Wide phones add X, tablets add Y.
Anchors operate on the active game surface inside any pillarbox margins.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import ceil, floor
from typing import Any, Literal
from weakref import ReferenceType, WeakKeyDictionary, ref

import cv2
import numpy as np

Anchor = Literal["left", "center", "right", "stretch"]
VAnchor = Literal["top", "center", "bottom", "stretch"]
REF_WIDTH = 1280
REF_HEIGHT = 720
REF_ASPECT = REF_WIDTH / REF_HEIGHT
MIN_LANDSCAPE_ASPECT = 1.02  # Unfolded phones can be almost square in landscape.
MAX_LANDSCAPE_ASPECT = 2.60  # Covers 18:9, 19.5:9, 20:9, and 21:9 full-screen phones


def template_scales(canvas_height: int, *, rounded: bool = False) -> tuple[float, ...]:
    """Unity panel scales on a normalized canvas. Raw display heights are not valid here.

    Width match, geometric mean and height match cover the three tablet
    panel types. Preserve desktop pixel checks and existing 4-decimal cache keys.
    """
    if canvas_height <= 730:
        return (1.0,)
    ratio = canvas_height / REF_HEIGHT
    if rounded:
        return (1.0, round(ratio ** 0.5, 4), round(ratio, 4))
    return (1.0, ratio ** 0.5, ratio)


def detect_pillarbox_span(frame: np.ndarray, *, max_luma: int = 10,
                          inset_left: int = 0, inset_right: int = 0) -> tuple[int, int]:
    """Find the active horizontal span using continuous, nearly black edge columns."""
    h, w = frame.shape[:2]
    if w <= 0 or h <= 0 or frame.ndim != 3 or frame.shape[2] < 3:
        return 0, max(0, w)
    ratio = w / h
    if ratio <= REF_ASPECT + 0.03:
        return 0, w
    excess = w - h * REF_ASPECT
    # A single cutout may account for all the extra width on a nearly 16:9 display.
    max_bar = round(min(excess + 1, max(excess * .65, 140 * h / REF_HEIGHT)))
    if max_bar <= 2:
        return 0, w
    edge_width = max_bar + 1
    left = _pillarbox_width(frame[:, :edge_width, :3], max_luma, inset_left)
    right = _pillarbox_width(frame[:, -edge_width:, :3], max_luma, inset_right, from_right=True)
    if left is None or right is None or (w - left - right) / h < REF_ASPECT - 0.04:
        return 0, w
    if left + right > round(excess):
        # Dark modal art can continue into a real bar. Only restore an exact black
        # boundary when the two independent transitions agree on a full 16:9 surface.
        active = np.any(frame[:, :, :3] != 0, axis=(0, 2))
        l, r = int(active.argmax()), int(active[::-1].argmax())
        if abs(l + r - excess) > 1:
            return 0, w
        left, right = l, r
    return left, w - right


def _pillarbox_width(edge: np.ndarray, max_luma: int, inset: int, *, from_right: bool = False) -> int | None:
    """Test the 88th percentile by counting above-threshold pixels, without sorting columns."""
    height = edge.shape[0]
    # Some compositors fill the OS inset with solid dark gray. Require an exact
    # full-height fill ending at the reported inset, never just a dark scene.
    if 0 < inset < edge.shape[1]:
        strip = edge[:, ::-1] if from_right else edge
        gray = int(strip[0, 0, 0])
        if (max_luma < gray <= 64 and np.all(strip[:, :inset] == gray)
                and np.count_nonzero(np.any(strip[:, inset] != gray, axis=1)) >= .9*height):
            return inset
    required = ceil(height * .12)
    if np.count_nonzero(np.any(edge[:, -1 if from_right else 0] > max_luma, axis=1)) >= required:
        return 0
    # A short game-assistant handle can cross the middle of either black bar.
    lit = cv2.inRange(edge, (0, 0, 0), (max_luma,) * 3) == 0
    if from_right:
        lit = lit[:, ::-1]
    visible = np.count_nonzero(lit, axis=0) >= required
    first = int(visible.argmax())
    if not visible[first]:
        return None
    # A full-width line continuing into the scene is not a local capsule.
    if first and np.any(lit[:, :first+1].all(axis=1)):
        return 0
    return first


@dataclass(frozen=True, slots=True)
class ViewportLayout:
    """Bidirectional coordinate mapper between canonical 1280x720 and a live device frame."""

    raw_width: int
    raw_height: int
    canvas_width: int
    canvas_height: int
    active_left: int
    active_right: int
    safe_inset_left: int = 0
    safe_inset_right: int = 0

    def __post_init__(self):
        # Constructor inputs are OS distances from canvas edges. Store only the
        # residual inside the game surface. Preserve invalid negatives for action_layout.
        if self.safe_inset_left > 0 and self.active_left:
            object.__setattr__(self, "safe_inset_left", max(0, self.safe_inset_left - self.active_left))
        margin = self.canvas_width - self.active_right
        if self.safe_inset_right > 0 and margin:
            object.__setattr__(self, "safe_inset_right", max(0, self.safe_inset_right - margin))

    @property
    def scale_to_720p(self) -> float:
        """Isotropic scale factor from raw pixels to the normalized reference canvas."""
        return self.canvas_height / self.raw_height if self.raw_height else 1.0

    @property
    def active_width(self) -> int:
        return max(1, self.active_right - self.active_left)

    @property
    def extra_width(self) -> int:
        return self.active_width - REF_WIDTH

    @property
    def extra_height(self) -> int:
        return self.canvas_height - REF_HEIGHT

    @property
    def is_standard_16_9(self) -> bool:
        return (self.canvas_width == REF_WIDTH and self.canvas_height == REF_HEIGHT
                and self.active_left == 0 and self.active_right == REF_WIDTH
                and self.safe_inset_left == self.safe_inset_right == 0)

    @property
    def is_ultrawide(self) -> bool:
        return (self.active_width / max(1, self.canvas_height)) > REF_ASPECT + 0.03

    @property
    def is_tall_tablet(self) -> bool:
        return (self.raw_width / max(1, self.raw_height)) < REF_ASPECT - 0.03

    @property
    def is_tall(self) -> bool:
        return self.is_tall_tablet

    @classmethod
    def from_frame(
        cls,
        frame: np.ndarray | None,
        *,
        safe_inset_left: int = 0,
        safe_inset_right: int = 0,
    ) -> "ViewportLayout":
        if frame is None or getattr(frame, "ndim", 0) < 2:
            return cls(REF_WIDTH, REF_HEIGHT, REF_WIDTH, REF_HEIGHT, 0, REF_WIDTH)
        h, w = int(frame.shape[0]), int(frame.shape[1])
        if h <= 0 or w <= 0:
            raise ValueError(f"invalid frame dimensions: {w}x{h}")
        ratio = w / h
        if abs(ratio - REF_ASPECT) <= 0.03:
            return cls(w, h, REF_WIDTH, REF_HEIGHT, 0, REF_WIDTH, safe_inset_left, safe_inset_right)
        if not (MIN_LANDSCAPE_ASPECT <= ratio <= MAX_LANDSCAPE_ASPECT):
            raise ValueError(f"unsupported landscape aspect ratio {ratio:.3f} ({w}x{h})")
        if ratio < REF_ASPECT:
            # Tablets and unfolded phones keep the reference width and expand vertically.
            scale = REF_WIDTH / w
            # Rounding at the lower bound must not turn a valid canvas into a rejected frame.
            ch = min(floor(REF_WIDTH / MIN_LANDSCAPE_ASPECT), max(REF_HEIGHT, round(h * scale)))
            return cls(w, h, REF_WIDTH, ch, 0, REF_WIDTH, safe_inset_left, safe_inset_right)
        # 18:9 .. 21:9 full-screen phones: Unity Expand fixes height=720 and expands width > 1280
        scale = REF_HEIGHT / h
        cw = max(REF_WIDTH, int(round(w * scale)))
        scale_x = cw / w
        raw_l, raw_r = detect_pillarbox_span(frame, inset_left=round(safe_inset_left / scale_x),
                                             inset_right=round(safe_inset_right / scale_x))
        al = min(cw - 1, max(0, int(round(raw_l * scale_x))))
        ar = min(cw, max(al + 1, int(round(raw_r * scale_x))))
        return cls(w, h, cw, REF_HEIGHT, al, ar, safe_inset_left, safe_inset_right)

    def safe_content_bounds(self) -> tuple[int, int]:
        """Half-open canvas span. Insets already exclude any detected pillarbox."""
        left = self.active_left + self.safe_inset_left
        right = self.active_right - self.safe_inset_right
        if not 0 <= self.active_left <= left < right <= self.active_right <= self.canvas_width:
            return 0, 0
        return left, right

    def x_to_canvas(self, x_ref: float, anchor: Anchor = "left") -> float:
        if anchor == "left":
            return self.safe_content_bounds()[0] + x_ref
        if anchor == "right":
            return self.safe_content_bounds()[1] - (REF_WIDTH - x_ref)
        if anchor == "center":
            return self.active_left + self.extra_width / 2.0 + x_ref
        return self.active_left + x_ref * (self.active_width / REF_WIDTH)

    def x_from_canvas(self, x_canvas: float, anchor: Anchor = "left") -> float:
        if anchor == "left":
            return x_canvas - self.safe_content_bounds()[0]
        if anchor == "right":
            return REF_WIDTH - (self.safe_content_bounds()[1] - x_canvas)
        if anchor == "center":
            return x_canvas - self.active_left - self.extra_width / 2.0
        return (x_canvas - self.active_left) * (REF_WIDTH / self.active_width)

    def y_to_canvas(self, y_ref: float, v_anchor: VAnchor = "top") -> float:
        if self.extra_height == 0 or v_anchor == "top":
            return float(y_ref)
        if v_anchor == "bottom":
            return self.canvas_height - (REF_HEIGHT - y_ref)
        if v_anchor == "center":
            return self.extra_height / 2.0 + y_ref
        return y_ref * (self.canvas_height / REF_HEIGHT)

    def y_from_canvas(self, y_canvas: float, v_anchor: VAnchor = "top") -> float:
        if self.extra_height == 0 or v_anchor == "top":
            return float(y_canvas)
        if v_anchor == "bottom":
            return REF_HEIGHT - (self.canvas_height - y_canvas)
        if v_anchor == "center":
            return y_canvas - self.extra_height / 2.0
        return y_canvas * (REF_HEIGHT / self.canvas_height)

    def point_to_canvas(
        self,
        pt_ref: tuple[int, int],
        anchor: Anchor = "left",
        v_anchor: VAnchor = "top",
    ) -> tuple[int, int]:
        x = int(round(self.x_to_canvas(pt_ref[0], anchor)))
        y = int(round(self.y_to_canvas(pt_ref[1], v_anchor)))
        return (
            max(0, min(self.canvas_width - 1, x)),
            max(0, min(self.canvas_height - 1, y)),
        )

    def point_to_raw(
        self,
        pt_ref: tuple[int, int],
        anchor: Anchor = "left",
        v_anchor: VAnchor = "top",
    ) -> tuple[int, int]:
        return self.canvas_point_to_raw(self.point_to_canvas(pt_ref, anchor, v_anchor=v_anchor))

    def canvas_point_to_raw(self, point: tuple[int, int]) -> tuple[int, int]:
        """Invert the actual resize on each axis. Do not apply reference anchors a second time."""
        x, y = point
        # Keep the historical inverse-factor rounding on exact-aspect desktop captures.
        sx, sy = self.raw_per_canvas_pixel
        return (max(0, min(self.raw_width - 1, int(round(x * sx)))),
                max(0, min(self.raw_height - 1, int(round(y * sy)))))

    @property
    def raw_per_canvas_pixel(self) -> tuple[float, float]:
        return 1.0 / (self.canvas_width / self.raw_width), 1.0 / self.scale_to_720p

    def roi_xywh_to_canvas(
        self,
        roi_ref: tuple[int, int, int, int],
        anchor: Anchor = "left",
        *,
        v_anchor: VAnchor = "top",
        pad_x: int = 0,
    ) -> tuple[int, int, int, int]:
        """Map a ``(x, y, w, h)`` 1280x720 ROI into the normalized Expand canvas."""
        x, y, w, h = roi_ref
        if anchor == "stretch":
            x0 = int(round(self.x_to_canvas(x, "stretch"))) - pad_x
            x1 = int(round(self.x_to_canvas(x + w, "stretch"))) + pad_x
        else:
            x0 = int(round(self.x_to_canvas(x, anchor))) - pad_x
            x1 = x0 + int(w) + 2 * pad_x
        if v_anchor == "stretch":
            y0 = int(round(self.y_to_canvas(y, "stretch")))
            y1 = int(round(self.y_to_canvas(y + h, "stretch")))
        else:
            y0 = int(round(self.y_to_canvas(y, v_anchor)))
            y1 = y0 + int(h)
        x0 = max(0, min(self.canvas_width - 1, x0))
        x1 = max(x0 + 1, min(self.canvas_width, x1))
        y0 = max(0, min(self.canvas_height - 1, y0))
        y1 = max(y0 + 1, min(self.canvas_height, y1))
        return x0, y0, x1 - x0, y1 - y0

    def bounds_ltrb_to_canvas(
        self,
        bounds_ref: tuple[int, int, int, int],
        anchor: Anchor = "left",
        *,
        v_anchor: VAnchor = "top",
        expand_right_for_inset: int = 0,
    ) -> tuple[int, int, int, int]:
        """Map half-open ``(left, top, right, bottom)`` bounds into the normalized Expand canvas."""
        left, top, right, bottom = bounds_ref
        x, y, w, h = self.roi_xywh_to_canvas(
            (left, top, right - left, bottom - top), anchor, v_anchor=v_anchor
        )
        r = min(self.canvas_width, x + w + max(0, int(expand_right_for_inset)))
        return x, y, r, y + h

    def canvas_roi_to_raw(self, roi_canvas: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        """Convert a ``(x, y, w, h)`` ROI on the normalized canvas into raw frame coordinates."""
        if (self.raw_width, self.raw_height) == (self.canvas_width, self.canvas_height):
            x, y, w, h = roi_canvas
            x0 = max(0, min(self.raw_width - 1, int(x)))
            y0 = max(0, min(self.raw_height - 1, int(y)))
            x1 = max(x0 + 1, min(self.raw_width, int(x + w)))
            y1 = max(y0 + 1, min(self.raw_height, int(y + h)))
            return x0, y0, x1 - x0, y1 - y0
        x, y, w, h = roi_canvas
        x0, y0 = self.canvas_point_to_raw((x, y))
        sx, sy = self.raw_per_canvas_pixel
        x1 = max(x0 + 1, min(self.raw_width, int(round((x + w) * sx))))
        y1 = max(y0 + 1, min(self.raw_height, int(round((y + h) * sy))))
        return x0, y0, x1 - x0, y1 - y0


@dataclass(frozen=True, slots=True)
class _Capture:
    owner: ReferenceType
    shape: tuple[int, ...]
    layout: ViewportLayout | None
    overlay: tuple[int, int, int, int] | None
    white: tuple[int, int, int] | None = None
    measured: bool = False


# An ndarray is unhashable. Keep only a weak identity reference, never pixels
# or OCR. Copies, resized crops and recycled object ids cannot inherit a mask.
_CAPTURES: dict[int, _Capture] = {}


def _capture_info(frame):
    item = _CAPTURES.get(id(frame))
    if item and item.owner() is frame and frame.shape == item.shape:
        return item
    return None


def bind_capture(frame, *, layout=None, overlay=None):
    """Attach capture-time geometry to exactly this array, until it is released."""
    key = id(frame)

    def discard(owner):
        current = _CAPTURES.get(key)
        if current and current.owner is owner:
            _CAPTURES.pop(key, None)

    _CAPTURES[key] = _Capture(ref(frame, discard), frame.shape, layout, overlay)
    return frame


def capture_white_point(frame, measure):
    """Memoize three channel ceilings for the current capture only, never a crop or a recycled frame."""
    item = _capture_info(frame)
    if item is None or item.layout is None:
        return measure(frame)
    if item.measured:
        return item.white
    white = measure(frame)
    if _capture_info(frame) is item:
        _CAPTURES[id(frame)] = replace(item, white=white, measured=True)
    return white


def capture_overlay(frame):
    item = _capture_info(frame)
    return item.overlay if item else None


def capture_canvas(frame, *, safe_inset_left=0, safe_inset_right=0):
    """Start a new observation. Re-measure even when a controller recycles its array."""
    layout = ViewportLayout.from_frame(frame, safe_inset_left=safe_inset_left, safe_inset_right=safe_inset_right)
    canvas = _resized_canvas(frame, layout)
    overlay = capture_overlay(frame)
    normalized = layout
    if (layout.raw_width, layout.raw_height) != (layout.canvas_width, layout.canvas_height):
        normalized = replace(layout, raw_width=layout.canvas_width, raw_height=layout.canvas_height,
                             safe_inset_left=safe_inset_left, safe_inset_right=safe_inset_right)
        if overlay is not None:
            sx, sy = layout.raw_per_canvas_pixel
            left, top, right, bottom = overlay
            overlay = (floor(left/sx), floor(top/sy), ceil(right/sx), ceil(bottom/sy))
    bind_capture(canvas, layout=normalized, overlay=overlay)
    return canvas, layout


def _resized_canvas(frame, layout):
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError(f"expected HxWx3 image frame, got shape={arr.shape}")
    bgr = arr if arr.shape[2] == 3 else arr[:, :, :3]
    if (arr.shape[1], arr.shape[0]) == (layout.canvas_width, layout.canvas_height):
        return bgr
    interp = cv2.INTER_AREA if arr.shape[0] > layout.canvas_height else cv2.INTER_LINEAR
    return cv2.resize(bgr, (layout.canvas_width, layout.canvas_height), interpolation=interp)


def to_height_720p(frame: np.ndarray) -> tuple[np.ndarray, ViewportLayout]:
    """Keep capture geometry for one observation. Arbitrary caller arrays are never cached."""
    item = _capture_info(frame)
    if item and item.layout is not None:
        return frame, item.layout
    layout = ViewportLayout.from_frame(frame)
    return _resized_canvas(frame, layout), layout


def try_to_height_720p(frame: np.ndarray | None) -> tuple[np.ndarray | None, ViewportLayout]:
    """Safely normalize ``frame`` to the Expand canvas, returning ``(None, default_layout)`` if invalid."""
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3:
        return None, ViewportLayout.from_frame(None)
    try:
        return to_height_720p(frame)
    except ValueError:
        return None, ViewportLayout.from_frame(None)


def to_canvas_rgb(frame: np.ndarray, *, bgr: bool = True) -> tuple[np.ndarray, ViewportLayout]:
    """Normalize ``frame`` isotropically onto the Expand canvas and return ``(rgb, layout)``."""
    canvas, layout = to_height_720p(frame)
    return (canvas[:, :, ::-1] if bgr else canvas), layout


def layout_of_frame(frame: np.ndarray | None) -> ViewportLayout:
    """Return ``ViewportLayout`` for ``frame``, falling back to canonical 1280x720 if absent or invalid."""
    if not isinstance(frame, np.ndarray) or frame.ndim < 2:
        return ViewportLayout.from_frame(None)
    item = _capture_info(frame)
    if item and item.layout is not None:
        return item.layout
    try:
        return ViewportLayout.from_frame(frame)
    except ValueError:
        return ViewportLayout.from_frame(None)


def captured_layout(frame: np.ndarray, left: int, right: int) -> ViewportLayout:
    """Use the geometry frozen with a capture, including after a change of orientation."""
    bound = _capture_info(frame)
    if bound is not None and bound.layout is not None:
        return bound.layout
    return ViewportLayout.from_frame(frame, safe_inset_left=left, safe_inset_right=right)


def input_point(layout: ViewportLayout, x: int, y: int, anchor: Anchor | None, vertical: VAnchor,
                *, to_raw: bool) -> tuple[int, int]:
    """Resolve an optional reference anchor once, then invert the resize used by the port."""
    if anchor is not None or vertical != "top":
        x, y = layout.point_to_canvas((x, y), anchor or "left", v_anchor=vertical)
    if to_raw and (layout.raw_width, layout.raw_height) != (layout.canvas_width, layout.canvas_height):
        return layout.canvas_point_to_raw((x, y))
    return int(x), int(y)


def action_layout(frame: np.ndarray | None) -> ViewportLayout | None:
    """Geometry of a normalized BGR observation. Never authorize a fallback layout."""
    if (not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3
            or frame.dtype != np.uint8):
        return None
    layout = layout_of_frame(frame)
    if frame.shape[:2] != (layout.canvas_height, layout.canvas_width):
        return None
    if layout.active_width < REF_WIDTH or layout.safe_content_bounds() == (0, 0):
        return None
    return layout


def snapshot_canvas(frame: np.ndarray | None) -> np.ndarray | None:
    """Keep this capture's pixels and geometry even if its array gets reused."""
    layout = action_layout(frame)
    if layout is None:
        return None
    return bind_capture(frame.copy(), layout=layout, overlay=capture_overlay(frame))


def full_frame_roi(frame: np.ndarray | None) -> tuple[int, int, int, int]:
    """Return full-frame ``(0, 0, w, h)`` OCR ROI for any aspect ratio (1280x720 fallback)."""
    if isinstance(frame, np.ndarray) and frame.ndim >= 2:
        h, w = int(frame.shape[0]), int(frame.shape[1])
        if w > 0 and h > 0:
            return (0, 0, w, h)
    return (0, 0, REF_WIDTH, REF_HEIGHT)


def ocr_bounds_for_frame(frame: np.ndarray | None) -> tuple[int, int]:
    """Return ``(max_width, max_height)`` accepting both raw and Expand-canvas OCR boxes."""
    if not isinstance(frame, np.ndarray) or frame.ndim < 2:
        return (REF_WIDTH, REF_HEIGHT)
    h, w = int(frame.shape[0]), int(frame.shape[1])
    layout = layout_of_frame(frame)
    return (max(REF_WIDTH, w, layout.canvas_width), max(REF_HEIGHT, h, layout.canvas_height))


def infer_row_bounds(rows: object, frame: np.ndarray | None = None, *,
                     cap_width: int = 2560, cap_height: int = 1440) -> tuple[int, int]:
    """Compute ``(max_width, max_height)`` for OCR box validation across 16:9 / 16:10 / 3:2 / 20:9."""
    mw, mh = ocr_bounds_for_frame(frame)
    if frame is None and rows is not None:
        for item in rows:
            box = item.get("box") if hasattr(item, "get") else None
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            try:
                x, y, w, h = float(box[0]), float(box[1]), float(box[2]), float(box[3])
            except (TypeError, ValueError):
                continue
            if w > 0 and h > 0 and x >= 0 and y >= 0:
                right, bottom = int(round(x + w)), int(round(y + h))
                if mw < right <= cap_width:
                    mw = right
                if mh < bottom <= cap_height:
                    mh = bottom
    return mw, mh


_CONTROLLER_LAYOUTS: WeakKeyDictionary[Any, ViewportLayout] = WeakKeyDictionary()
_CONTROLLER_HANDLE_LAYOUTS: dict[int, ViewportLayout] = {}
_MAX_CONTROLLER_HANDLES = 64


def _controller_handle_key(controller: Any) -> int | None:
    """Stable key for MaaFramework C++ controllers whose Python wrappers are transient."""
    d = getattr(controller, "__dict__", None)
    if isinstance(d, dict) and "_handle" in d:
        handle = d["_handle"]
    elif type(controller).__module__.startswith("maa."):
        try:
            handle = getattr(controller, "_handle", None)
        except (AttributeError, PermissionError):
            return None
    else:
        return None
    if handle is None:
        return None
    val = getattr(handle, "value", handle)
    if type(val) is int and val != 0:
        return val
    return None


def record_controller_layout(controller: Any, layout: ViewportLayout) -> None:
    """Remember the latest raw->canvas ``ViewportLayout`` observed from a desktop controller."""
    if controller is None:
        return
    hkey = _controller_handle_key(controller)
    if hkey is not None:
        if hkey not in _CONTROLLER_HANDLE_LAYOUTS and len(_CONTROLLER_HANDLE_LAYOUTS) >= _MAX_CONTROLLER_HANDLES:
            _CONTROLLER_HANDLE_LAYOUTS.pop(next(iter(_CONTROLLER_HANDLE_LAYOUTS)))
        _CONTROLLER_HANDLE_LAYOUTS[hkey] = layout
    try:
        _CONTROLLER_LAYOUTS[controller] = layout
    except TypeError:
        pass


def controller_layout(controller: Any) -> ViewportLayout | None:
    """Return the last ``ViewportLayout`` recorded for ``controller``, if any."""
    if controller is None:
        return None
    hkey = _controller_handle_key(controller)
    if hkey is not None and hkey in _CONTROLLER_HANDLE_LAYOUTS:
        return _CONTROLLER_HANDLE_LAYOUTS[hkey]
    try:
        return _CONTROLLER_LAYOUTS.get(controller)
    except TypeError:
        return None


def canvas_point_to_controller(controller: Any, x: int, y: int) -> tuple[int, int]:
    """Invert a desktop resize. Android ports already accept normalized canvas points."""
    layout = controller_layout(controller)
    if layout is None or (layout.raw_width, layout.raw_height) == (
        layout.canvas_width,
        layout.canvas_height,
    ):
        return int(x), int(y)
    return layout.canvas_point_to_raw((x, y))


def clamp_roi(
    roi: tuple[int, int, int, int],
    width: int,
    height: int,
) -> tuple[int, int, int, int]:
    """Clamp an ``(x, y, w, h)`` ROI to valid positive bounds inside ``width x height``."""
    x, y, w, h = (int(roi[0]), int(roi[1]), int(roi[2]), int(roi[3]))
    if width <= 0 or height <= 0:
        return x, y, max(1, w), max(1, h)
    x0 = max(0, min(width - 1, x))
    y0 = max(0, min(height - 1, y))
    x1 = max(x0 + 1, min(width, x + w))
    y1 = max(y0 + 1, min(height, y + h))
    return x0, y0, x1 - x0, y1 - y0
