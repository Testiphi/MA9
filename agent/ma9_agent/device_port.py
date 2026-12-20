"""Platform-neutral device, multi-touch, OCR, and sandbox storage ports for desktop & Android hosts.

Isolates low-level capture, OCR, single/multi-touch input, cancellation, viewport projection,
and read-only bundle vs. writable sandbox paths behind minimal pure-Python contracts so MA9
workflows and TouchDrive actuators can run on Android hosts (Chaquopy / embedded Python over
Shizuku / MaaTouch or AccessibilityService + MediaProjection) without importing ``maa.*``.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

import cv2
import numpy as np

from .viewport import Anchor, VAnchor, ViewportLayout, template_scales, to_height_720p


@dataclass(frozen=True, slots=True)
class StoragePaths:
    """Separates read-only bundled assets from mutable runtime state for Android sandboxes.

    - Desktop portable packages share one directory (``bundle_root == data_root``).
    - Android apps keep ``data/`` and ``assets/resource/image/`` inside a read-only asset bundle
      while writing ``config/``, ``debug/``, ``output/``, and ``logs/`` under ``filesDir`` /
      ``externalFilesDir``.
    """

    bundle_root: Path
    data_root: Path

    @classmethod
    def desktop(cls, root: str | Path) -> "StoragePaths":
        resolved = Path(root)
        return cls(bundle_root=resolved, data_root=resolved)

    @classmethod
    def android(cls, bundle_root: str | Path, data_root: str | Path) -> "StoragePaths":
        return cls(bundle_root=Path(bundle_root).resolve(), data_root=Path(data_root).resolve())

    @property
    def image_root(self) -> Path:
        packaged = self.bundle_root / "resource/image"
        if packaged.is_dir():
            return packaged
        return self.bundle_root / "assets/resource/image"

    @property
    def static_data_dir(self) -> Path:
        return self.bundle_root / "data"

    @property
    def config_dir(self) -> Path:
        return self.data_root / "config"

    @property
    def debug_dir(self) -> Path:
        return self.data_root / "debug"

    @property
    def output_dir(self) -> Path:
        return self.data_root / "output"

    @property
    def logs_dir(self) -> Path:
        return self.data_root / "logs"

    def resolve_read(self, relative: str | Path) -> Path:
        rel = Path(relative)
        override = self.data_root / rel
        if override.exists():
            return override
        return self.bundle_root / rel

    def resolve_write(self, relative: str | Path) -> Path:
        return self.data_root / Path(relative)

    def ensure_writable_dirs(self) -> None:
        for folder in (self.config_dir, self.debug_dir, self.output_dir, self.logs_dir):
            folder.mkdir(parents=True, exist_ok=True)


def session_roots(context, root: Path) -> tuple[Path, Path]:
    """Resolve immutable game assets and mutable journals without changing desktop paths."""
    storage = getattr(context, "storage", None)
    if isinstance(storage, StoragePaths):
        return storage.bundle_root, storage.data_root
    return root, root


class ReceiptOverlay:
    """Keep the capsule hidden only for the frames used to identify and settle a race."""

    def __init__(self, context, sleep):
        self.toggle = getattr(context, "set_overlay_stealth", None)
        self.sleep = sleep
        self.hidden = False

    def hide(self):
        if not self.hidden and callable(self.toggle):
            self.hidden = bool(self.toggle(True))
            if self.hidden:
                self.sleep(.08)
        return self.hidden

    def restore(self):
        if self.hidden:
            self.hidden = False
            self.toggle(False)

    def gap(self, frame, capture, observe):
        result = None
        try:
            if self.hide():
                frame = capture()
            result = observe(frame)
            return result
        finally:
            if not (isinstance(result, str) and (result.startswith("receipt:") or result == "bo5_receipt")):
                self.restore()


@runtime_checkable
class DevicePort(Protocol):
    """Minimal host-independent device capability surface (desktop ADB & Android local)."""

    @property
    def supports_multitouch(self) -> bool:
        """True when multiple contact slots (e.g. brake + route swipe) can stay down concurrently."""

    def capture(self) -> np.ndarray:
        """Capture and return a 720p-height BGR frame (1280x720 on 16:9, Wx720 on ultrawide)."""

    def ocr(
        self,
        image: np.ndarray,
        roi: tuple[int, int, int, int] | None = None,
    ) -> list[dict[str, Any]]:
        """Run OCR on ``image`` within ``(x, y, w, h)`` and return ``{text, confidence, box}`` dicts."""

    def tap(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        """Tap ``(x, y)`` (or project from 1280x720 reference space when ``anchor`` is given)."""

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 400,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        """Swipe from ``(x1, y1)`` to ``(x2, y2)`` over ``duration_ms``."""

    def touch_down(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        """Press and hold ``contact`` at ``(x, y)``."""

    def touch_move(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        """Move held ``contact`` to ``(x, y)``."""

    def touch_up(self, *, contact: int = 0) -> bool:
        """Release held ``contact``."""

    def stopping(self) -> bool:
        """Return True when the user or host requested immediate cancellation."""

    def sleep(self, seconds: float) -> bool:
        """Cancellable wait. Returns False immediately if ``stopping()`` triggers."""

    def layout_of(self, frame: np.ndarray | None = None) -> ViewportLayout:
        """Return the ``ViewportLayout`` for ``frame`` (or the most recent capture)."""


class MaaDeviceAdapter:
    """Default desktop adapter wrapping a MaaFramework ``context`` without altering legacy behavior."""

    def __init__(
        self,
        context: Any,
        *,
        stop_fn: Callable[[], bool] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        safe_inset_left: int = 0,
        safe_inset_right: int = 0,
    ) -> None:
        self.context = context
        self._stop_fn = stop_fn
        self._sleep_fn = sleep_fn
        self._safe_inset_left = safe_inset_left
        self._safe_inset_right = safe_inset_right
        self._last_layout: ViewportLayout | None = None
        self.action_epoch: int = 0

    @property
    def supports_multitouch(self) -> bool:
        ctrl = getattr(getattr(self.context, "tasker", None), "controller", None)
        return bool(getattr(ctrl, "supports_multitouch", True))

    def stopping(self) -> bool:
        if self._stop_fn is not None and self._stop_fn():
            return True
        tasker = getattr(self.context, "tasker", None)
        return bool(getattr(tasker, "stopping", False))

    def sleep(self, seconds: float) -> bool:
        self.action_epoch += 1
        remaining = max(0.0, float(seconds))
        while remaining > 0.0:
            if self.stopping():
                return False
            step = min(0.1, remaining)
            self._sleep_fn(step)
            remaining -= step
        return not self.stopping()

    def capture(self) -> np.ndarray:
        raw = self.context.tasker.controller.post_screencap().get(wait=True)
        canvas, raw_layout = to_height_720p(raw)
        if self._safe_inset_left or self._safe_inset_right:
            self._last_layout = ViewportLayout(
                raw_width=raw_layout.raw_width,
                raw_height=raw_layout.raw_height,
                canvas_width=raw_layout.canvas_width,
                canvas_height=raw_layout.canvas_height,
                active_left=raw_layout.active_left,
                active_right=raw_layout.active_right,
                safe_inset_left=self._safe_inset_left,
                safe_inset_right=self._safe_inset_right,
            )
        else:
            self._last_layout = raw_layout
        return canvas

    def layout_of(self, frame: np.ndarray | None = None) -> ViewportLayout:
        if frame is not None:
            return ViewportLayout.from_frame(
                frame,
                safe_inset_left=self._safe_inset_left,
                safe_inset_right=self._safe_inset_right,
            )
        return self._last_layout or ViewportLayout.from_frame(None)

    def ocr(
        self,
        image: np.ndarray,
        roi: tuple[int, int, int, int] | None = None,
    ) -> list[dict[str, Any]]:
        from .selection_runtime import ocr_roi

        target_roi = roi if roi is not None else (0, 0, int(image.shape[1]), int(image.shape[0]))
        return ocr_roi(self.context, image, target_roi)

    def _to_controller_xy(
        self,
        x: int,
        y: int,
        anchor: Anchor | None,
        v_anchor: VAnchor = "top",
    ) -> tuple[int, int]:
        layout = self.layout_of()
        raw_matches_canvas = (layout.raw_width, layout.raw_height) == (
            layout.canvas_width,
            layout.canvas_height,
        )
        if anchor is not None or v_anchor != "top":
            eff_anchor: Anchor = anchor or "left"
            if raw_matches_canvas:
                return layout.point_to_canvas((x, y), eff_anchor, v_anchor=v_anchor)
            return layout.point_to_raw((x, y), eff_anchor, v_anchor=v_anchor)
        if not raw_matches_canvas:
            return layout.canvas_point_to_raw((x, y))
        return int(x), int(y)

    def tap(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self.stopping():
            return False
        self.action_epoch += 1
        x, y = self._to_controller_xy(x, y, anchor, v_anchor)
        ctrl = self.context.tasker.controller
        if contact:
            return bool(ctrl.post_click(int(x), int(y), contact=int(contact)).wait().succeeded)
        return bool(ctrl.post_click(int(x), int(y)).wait().succeeded)

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 400,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self.stopping():
            return False
        self.action_epoch += 1
        x1, y1 = self._to_controller_xy(x1, y1, anchor, v_anchor)
        x2, y2 = self._to_controller_xy(x2, y2, anchor, v_anchor)
        ctrl = self.context.tasker.controller
        if contact:
            return bool(
                ctrl.post_swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms), contact=int(contact))
                .wait()
                .succeeded
            )
        return bool(ctrl.post_swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms)).wait().succeeded)

    def touch_down(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self.stopping():
            return False
        x, y = self._to_controller_xy(x, y, anchor, v_anchor)
        return bool(
            self.context.tasker.controller.post_touch_down(int(x), int(y), contact=int(contact)).wait().succeeded
        )

    def touch_move(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self.stopping():
            return False
        x, y = self._to_controller_xy(x, y, anchor, v_anchor)
        return bool(
            self.context.tasker.controller.post_touch_move(int(x), int(y), contact=int(contact)).wait().succeeded
        )

    def touch_up(self, *, contact: int = 0) -> bool:
        return bool(self.context.tasker.controller.post_touch_up(contact=int(contact)).wait().succeeded)


class CallableDevicePort:
    """Pure-Python ``DevicePort`` for Android native bridges and offline tests (zero ``maa`` import)."""

    def __init__(
        self,
        *,
        capture_fn: Callable[[], np.ndarray],
        ocr_fn: Callable[[np.ndarray, tuple[int, int, int, int]], list[dict[str, Any]]],
        tap_fn: Callable[..., bool] | None = None,
        swipe_fn: Callable[..., bool] | None = None,
        touch_down_fn: Callable[[int, int, int], bool] | None = None,
        touch_move_fn: Callable[[int, int, int], bool] | None = None,
        touch_up_fn: Callable[[int], bool] | None = None,
        stop_fn: Callable[[], bool] | None = None,
        pause_wait_fn: Callable[[], bool] | None = None,
        overlay_stealth_fn: Callable[[bool], None] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        map_inputs_to_raw: bool = False,
        supports_multitouch: bool = True,
        safe_inset_left: int = 0,
        safe_inset_right: int = 0,
    ) -> None:
        self._capture_fn = capture_fn
        self._ocr_fn = ocr_fn
        self._tap_fn = tap_fn or (lambda _x, _y, *_a: False)
        self._swipe_fn = swipe_fn or (lambda _x1, _y1, _x2, _y2, _ms, *_a: False)
        self._touch_down_fn = touch_down_fn
        self._touch_move_fn = touch_move_fn
        self._touch_up_fn = touch_up_fn
        self._stop_fn = stop_fn or (lambda: False)
        self._pause_wait_fn = pause_wait_fn
        self._overlay_stealth_fn = overlay_stealth_fn
        self._sleep_fn = sleep_fn
        self._map_inputs_to_raw = map_inputs_to_raw
        self._supports_multitouch = bool(supports_multitouch)
        self._safe_inset_left = safe_inset_left
        self._safe_inset_right = safe_inset_right
        self._last_layout: ViewportLayout | None = None
        self._held_points: dict[int, tuple[int, int]] = {}
        self.action_epoch: int = 0

    def update_safe_insets(self, left: int, right: int) -> None:
        """Consume current-frame cutout measurements, including a 180-degree rotation."""
        self._safe_inset_left = max(0, int(left))
        self._safe_inset_right = max(0, int(right))

    def _wait_if_paused(self) -> bool:
        """Block cooperatively while host is paused; return True if stopping was triggered."""
        if self._pause_wait_fn is not None and self._pause_wait_fn():
            return True
        return self.stopping()

    @property
    def supports_multitouch(self) -> bool:
        return self._supports_multitouch

    def stopping(self) -> bool:
        return bool(self._stop_fn())

    def sleep(self, seconds: float) -> bool:
        self.action_epoch += 1
        remaining = max(0.0, float(seconds))
        while remaining > 0.0:
            if self._wait_if_paused():
                return False
            step = min(0.1, remaining)
            self._sleep_fn(step)
            remaining -= step
        return not self._wait_if_paused()

    def capture(self) -> np.ndarray:
        if self._wait_if_paused():
            raise RuntimeError("stopped")
        raw = self._capture_fn()
        canvas, raw_layout = to_height_720p(raw)
        self._last_layout = ViewportLayout(
            raw_width=raw_layout.raw_width,
            raw_height=raw_layout.raw_height,
            canvas_width=raw_layout.canvas_width,
            canvas_height=raw_layout.canvas_height,
            active_left=raw_layout.active_left,
            active_right=raw_layout.active_right,
            safe_inset_left=self._safe_inset_left,
            safe_inset_right=self._safe_inset_right,
        )
        return canvas

    def layout_of(self, frame: np.ndarray | None = None) -> ViewportLayout:
        if frame is not None:
            return ViewportLayout.from_frame(
                frame,
                safe_inset_left=self._safe_inset_left,
                safe_inset_right=self._safe_inset_right,
            )
        return self._last_layout or ViewportLayout.from_frame(None)

    def ocr(
        self,
        image: np.ndarray,
        roi: tuple[int, int, int, int] | None = None,
    ) -> list[dict[str, Any]]:
        if self._wait_if_paused():
            raise RuntimeError("stopped")
        h, w = int(image.shape[0]), int(image.shape[1])
        x, y, rw, rh = roi if roi is not None else (0, 0, w, h)
        x0 = max(0, min(w - 1, int(x)))
        y0 = max(0, min(h - 1, int(y)))
        x1 = max(x0 + 1, min(w, int(x + rw)))
        y1 = max(y0 + 1, min(h, int(y + rh)))
        return list(self._ocr_fn(image, (x0, y0, x1 - x0, y1 - y0)))

    def _to_target_xy(self, x: int, y: int, anchor: Anchor | None, v_anchor: VAnchor = "top") -> tuple[int, int]:
        layout = self.layout_of()
        if anchor is not None or v_anchor != "top":
            eff_anchor: Anchor = anchor or "left"
            if self._map_inputs_to_raw:
                return layout.point_to_raw((x, y), eff_anchor, v_anchor=v_anchor)
            return layout.point_to_canvas((x, y), eff_anchor, v_anchor=v_anchor)
        if self._map_inputs_to_raw and (layout.raw_width, layout.raw_height) != (
            layout.canvas_width,
            layout.canvas_height,
        ):
            return layout.canvas_point_to_raw((x, y))
        return int(x), int(y)

    def tap(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self._wait_if_paused():
            return False
        self.action_epoch += 1
        tx, ty = self._to_target_xy(x, y, anchor, v_anchor)
        try:
            return bool(self._tap_fn(tx, ty, int(contact)))
        except TypeError:
            return bool(self._tap_fn(tx, ty))

    def swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration_ms: int = 400,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self._wait_if_paused():
            return False
        self.action_epoch += 1
        sx1, sy1 = self._to_target_xy(x1, y1, anchor, v_anchor)
        sx2, sy2 = self._to_target_xy(x2, y2, anchor, v_anchor)
        try:
            return bool(self._swipe_fn(sx1, sy1, sx2, sy2, int(duration_ms), int(contact)))
        except TypeError:
            return bool(self._swipe_fn(sx1, sy1, sx2, sy2, int(duration_ms)))

    def touch_down(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self.stopping():
            return False
        tx, ty = self._to_target_xy(x, y, anchor, v_anchor)
        slot = int(contact)
        self._held_points[slot] = (tx, ty)
        if self._touch_down_fn is not None:
            return bool(self._touch_down_fn(tx, ty, slot))
        return True

    def touch_move(
        self,
        x: int,
        y: int,
        *,
        contact: int = 0,
        anchor: Anchor | None = None,
        v_anchor: VAnchor = "top",
    ) -> bool:
        if self.stopping():
            return False
        tx, ty = self._to_target_xy(x, y, anchor, v_anchor)
        slot = int(contact)
        self._held_points[slot] = (tx, ty)
        if self._touch_move_fn is not None:
            return bool(self._touch_move_fn(tx, ty, slot))
        return True

    def touch_up(self, *, contact: int = 0) -> bool:
        slot = int(contact)
        self._held_points.pop(slot, None)
        if self._touch_up_fn is not None:
            return bool(self._touch_up_fn(slot))
        return True

    def set_overlay_stealth(self, stealth: bool) -> bool:
        if self._overlay_stealth_fn is not None:
            try:
                self._overlay_stealth_fn(bool(stealth))
                return True
            except Exception:
                return False
        return False


class _DoneJob:
    """Synchronous job receipt matching MaaFramework ``Job.wait()`` / ``.get(wait=True)``."""

    __slots__ = ("succeeded", "_payload")

    def __init__(self, succeeded: bool = True, payload: Any = None) -> None:
        self.succeeded = bool(succeeded)
        self._payload = payload

    def wait(self) -> "_DoneJob":
        return self

    def get(self, wait: bool = True) -> Any:
        del wait
        return self._payload


class _PortControllerProxy:
    """Controller shim translating legacy ``context.tasker.controller.post_*`` onto ``DevicePort``."""

    def __init__(self, port: DevicePort) -> None:
        self._port = port

    @property
    def supports_multitouch(self) -> bool:
        return self._port.supports_multitouch

    def post_screencap(self) -> _DoneJob:
        frame = self._port.capture()
        return _DoneJob(frame is not None, frame)

    def post_click(self, x: int, y: int, contact: int = 0) -> _DoneJob:
        return _DoneJob(self._port.tap(int(x), int(y), contact=int(contact)))

    def post_swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 400, contact: int = 0) -> _DoneJob:
        return _DoneJob(
            self._port.swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms), contact=int(contact))
        )

    def post_touch_down(self, x: int, y: int, contact: int = 0, pressure: int = 1) -> _DoneJob:
        del pressure
        return _DoneJob(self._port.touch_down(int(x), int(y), contact=int(contact)))

    def post_touch_move(self, x: int, y: int, contact: int = 0, pressure: int = 1) -> _DoneJob:
        del pressure
        return _DoneJob(self._port.touch_move(int(x), int(y), contact=int(contact)))

    def post_touch_up(self, contact: int = 0) -> _DoneJob:
        return _DoneJob(self._port.touch_up(contact=int(contact)))


class _PortTaskerProxy:
    def __init__(self, port: DevicePort) -> None:
        self._port = port
        self.controller = _PortControllerProxy(port)

    @property
    def stopping(self) -> bool:
        return self._port.stopping()


class AndroidContextBridge:
    """Drop-in ``context`` adapter allowing MA9 sessions to run on Android without ``maa`` installed."""

    def __init__(
        self,
        port: DevicePort,
        *,
        storage: StoragePaths | None = None,
        node_data: Mapping[str, dict[str, Any]] | None = None,
        gui_log_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.port = port
        self.storage = storage
        self.tasker = _PortTaskerProxy(port)
        self._node_data: dict[str, dict[str, Any]] = dict(node_data or {})
        self._gui_log_fn = gui_log_fn

    def get_node_data(self, name: str) -> dict[str, Any] | None:
        return self._node_data.get(name)

    def emit_gui_log(self, message: str) -> None:
        if self._gui_log_fn is not None:
            self._gui_log_fn(message)

    def set_overlay_stealth(self, stealth: bool) -> bool:
        fn = getattr(self.port, "set_overlay_stealth", None)
        if callable(fn):
            return bool(fn(bool(stealth)))
        return False

    def match_template(
        self,
        image: np.ndarray,
        template_rel: str,
        roi: tuple[int, int, int, int] | None = None,
        threshold: float = 0.9,
    ) -> tuple[bool, float, tuple[int, int, int, int] | None]:
        """Pure-OpenCV template matcher replacing ``JTemplateMatch`` when ``maa`` is absent."""
        if self.storage is None:
            return False, 0.0, None
        tpl_path = self.storage.image_root / template_rel
        if not tpl_path.is_file():
            return False, 0.0, None
        tpl = cv2.imread(str(tpl_path), cv2.IMREAD_COLOR)
        if tpl is None:
            return False, 0.0, None
        h, w = image.shape[:2]
        x, y, rw, rh = roi if roi is not None else (0, 0, w, h)
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(w, int(x + rw)), min(h, int(y + rh))
        patch = image[y0:y1, x0:x1]
        if x1 <= x0 or y1 <= y0:
            return False, 0.0, None
        best_score, box = -1.0, None
        for scale in template_scales(h if w == 1280 else 720):
            sample = tpl if scale == 1.0 else cv2.resize(tpl, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
            th, tw = sample.shape[:2]
            if patch.shape[0] < th or patch.shape[1] < tw:
                continue
            result = cv2.matchTemplate(patch, sample, cv2.TM_CCOEFF_NORMED)
            _, score, _, (cx, cy) = cv2.minMaxLoc(result)
            if score > best_score:
                best_score, box = float(score), (x0 + cx, y0 + cy, tw, th)
        if box is None:
            return False, 0.0, None
        if best_score < threshold:
            return False, best_score, None
        return True, best_score, box


def as_device_port(context_or_port: Any, **kwargs: Any) -> DevicePort:
    """Accept a ``DevicePort``, an ``AndroidContextBridge``, or a desktop MaaFramework ``context``."""
    if isinstance(context_or_port, DevicePort):
        return context_or_port
    if isinstance(context_or_port, AndroidContextBridge):
        return context_or_port.port
    return MaaDeviceAdapter(context_or_port, **kwargs)
