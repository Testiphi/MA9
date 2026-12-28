"""Shared desktop and Android capture, storage and input ports."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
import time
from threading import RLock
from typing import Any, Callable, Mapping, Protocol, runtime_checkable

import numpy as np

from .settlement_watch import before_delivery
from .viewport import REF_HEIGHT, REF_WIDTH, Anchor, VAnchor, ViewportLayout, capture_canvas, captured_layout, input_point


page_observation = ContextVar("page_observation", default=False)


def capture_page(capture, context):
    """Request one new menu frame. Scope the wait budget to this call only."""
    token = page_observation.set(True)
    try:
        return capture(context)
    finally:
        page_observation.reset(token)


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


class CaptureOverlay:
    """Own one temporary hide request. A caller already observing a clean frame keeps ownership."""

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

    def clean_panel(self, frame, capture, locate):
        """Observe an unobscured panel before OCR; the dirty frame never authorizes input."""
        from .viewport import action_layout, capture_overlay

        if not callable(self.toggle) or self.hidden or capture_overlay(frame) is None:
            return frame
        panel = locate(frame)
        if panel is None:
            return frame
        geometry = action_layout(frame)
        if geometry is None or not self.hide():
            return None
        fresh = capture()
        if (capture_overlay(fresh) is not None or action_layout(fresh) != geometry
                or locate(fresh) != panel):
            return None
        return fresh


class ReceiptOverlay(CaptureOverlay):
    """Keep the capsule hidden only for the frames used to identify and settle a race."""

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

    def ocr(self, image: np.ndarray, roi: tuple[int, int, int, int] | None = None, *,
            model: str = "", only_rec: bool = False) -> list[dict[str, Any]]:
        """Run OCR on ``image`` within ``(x, y, w, h)`` and return ``{text, confidence, box}`` dicts."""

    def tap(self, x: int, y: int, *,
            contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        """Tap ``(x, y)`` (or project from 1280x720 reference space when ``anchor`` is given)."""

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 400, *,
              contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        """Swipe from ``(x1, y1)`` to ``(x2, y2)`` over ``duration_ms``."""

    def touch_down(self, x: int, y: int, *,
                   contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        """Press and hold ``contact`` at ``(x, y)``."""

    def touch_move(self, x: int, y: int, *,
                   contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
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
        from .mp_control import stopping
        return stopping(self.context)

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
        canvas, self._last_layout = capture_canvas(
            raw, safe_inset_left=self._safe_inset_left, safe_inset_right=self._safe_inset_right)
        return canvas

    def layout_of(self, frame: np.ndarray | None = None) -> ViewportLayout:
        if frame is not None:
            return captured_layout(frame, self._safe_inset_left, self._safe_inset_right)
        return self._last_layout or ViewportLayout.from_frame(None)

    def ocr(self, image: np.ndarray, roi: tuple[int, int, int, int] | None = None, *,
            model: str = "", only_rec: bool = False) -> list[dict[str, Any]]:
        from .selection_runtime import read_ocr_region

        target_roi = roi if roi is not None else (0, 0, int(image.shape[1]), int(image.shape[0]))
        return read_ocr_region(self.context, image, target_roi, model=model, only_rec=only_rec)

    def _to_controller_xy(
        self,
        x: int,
        y: int,
        anchor: Anchor | None,
        v_anchor: VAnchor = "top",
    ) -> tuple[int, int]:
        return input_point(self.layout_of(), x, y, anchor, v_anchor, to_raw=True)

    def tap(self, x: int, y: int, *,
            contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        if self.stopping():
            return False
        before_delivery("tap")
        self.action_epoch += 1
        x, y = self._to_controller_xy(x, y, anchor, v_anchor)
        ctrl = self.context.tasker.controller
        if contact:
            return bool(ctrl.post_click(int(x), int(y), contact=int(contact)).wait().succeeded)
        return bool(ctrl.post_click(int(x), int(y)).wait().succeeded)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 400, *,
              contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        if self.stopping():
            return False
        before_delivery("swipe")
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

    def touch_down(self, x: int, y: int, *,
                   contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        if self.stopping():
            return False
        before_delivery("swipe")
        x, y = self._to_controller_xy(x, y, anchor, v_anchor)
        return bool(
            self.context.tasker.controller.post_touch_down(int(x), int(y), contact=int(contact)).wait().succeeded
        )

    def touch_move(self, x: int, y: int, *,
                   contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        if self.stopping():
            return False
        x, y = self._to_controller_xy(x, y, anchor, v_anchor)
        return bool(
            self.context.tasker.controller.post_touch_move(int(x), int(y), contact=int(contact)).wait().succeeded
        )

    def touch_up(self, *, contact: int = 0) -> bool:
        return bool(self.context.tasker.controller.post_touch_up(contact=int(contact)).wait().succeeded)


def _with_contact(callback, coordinate_count):
    """Choose legacy arity before dispatch, never by retrying a real input."""
    from inspect import signature

    if callback is None:
        return lambda *args: False
    try:
        params = signature(callback)
    except (ValueError, TypeError):
        # Native callables without introspection must implement the full API.
        return callback
    sample = (0,) * coordinate_count
    try:
        params.bind(*sample, 0)
    except TypeError:
        try:
            params.bind(*sample, contact=0)
        except TypeError:
            params.bind(*sample)
            return lambda *args: callback(*args[:-1])
        return lambda *args: callback(*args[:-1], contact=args[-1])
    return callback


class CallableDevicePort:
    """Pure-Python ``DevicePort`` for Android native bridges and offline tests (zero ``maa`` import)."""

    def __init__(
        self,
        *,
        capture_fn: Callable[[], np.ndarray],
        ocr_fn: Callable[..., list[dict[str, Any]]],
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
        self._tap_fn = _with_contact(tap_fn, 2)
        self._swipe_fn = _with_contact(swipe_fn, 5)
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
        self._contact_lock = RLock()
        self._active_contacts: set[int] = set()
        self._pending_down: set[int] = set()
        self._pending_move: set[int] = set()
        self._acc_swipes: dict[int, list[Any]] = {}
        self._interrupted: set[int] = set()
        self._capture_failed = False
        self.action_epoch: int = 0

    def update_safe_insets(self, left: int, right: int) -> None:
        """Consume current-frame cutout measurements, including a 180-degree rotation."""
        self._safe_inset_left = max(0, int(left))
        self._safe_inset_right = max(0, int(right))

    def interrupt_contacts(self):
        with self._contact_lock:
            # Deferred accessibility swipes still own a native slot until cancelled.
            self._active_contacts.update(self._acc_swipes)
            self._interrupted.update(self._pending_down | self._active_contacts)
            self._acc_swipes.clear()
            # A late native move must never land after its compensating up.
            # Its owner drains the slot on return even if the stop flag clears.
            for slot in self._active_contacts - self._pending_move:
                self._active_contacts.discard(slot)
                try:
                    if self._touch_up_fn:
                        self._touch_up_fn(slot)
                except Exception:
                    continue  # A failed slot must not prevent release of its peers.

    def _wait_if_paused(self) -> bool:
        return self.stopping(wait=True)

    @property
    def supports_multitouch(self) -> bool:
        return self._supports_multitouch

    def stopping(self, *, wait=False) -> bool:
        stop = True
        try:
            stop = bool(self._stop_fn() or (wait and self._pause_wait_fn and self._pause_wait_fn()))
            return stop
        finally:
            if stop:
                self.interrupt_contacts()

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
        previous, self._last_layout = self._last_layout, None
        self._capture_failed = True
        try:
            if self._wait_if_paused():
                raise RuntimeError("stopped")
            raw = self._capture_fn()
            canvas, self._last_layout = capture_canvas(
                raw, safe_inset_left=self._safe_inset_left, safe_inset_right=self._safe_inset_right)
            self._capture_failed = False
            return canvas
        finally:
            with self._contact_lock:
                if (self._capture_failed or self._acc_swipes or (self._pending_down and not self._supports_multitouch)
                        or (previous and previous != self._last_layout)):
                    self.interrupt_contacts()

    def layout_of(self, frame: np.ndarray | None = None) -> ViewportLayout:
        if frame is not None:
            return captured_layout(frame, self._safe_inset_left, self._safe_inset_right)
        return self._last_layout or ViewportLayout.from_frame(None)

    def ocr(self, image: np.ndarray, roi: tuple[int, int, int, int] | None = None, *,
            model: str = "", only_rec: bool = False) -> list[dict[str, Any]]:
        if self._wait_if_paused():
            raise RuntimeError("stopped")
        from .ocr_pipeline import request_roi
        from .vision import ocr_rows
        roi = request_roi(image, roi, model=model, only_rec=only_rec)
        options = {"model": model, "only_rec": only_rec} if model or only_rec else {}
        rows = self._ocr_fn(image, roi, **options)
        if self._wait_if_paused():
            raise RuntimeError("stopped")
        return ocr_rows(rows)

    def _to_target_xy(self, x: int, y: int, anchor: Anchor | None, v_anchor: VAnchor = "top") -> tuple[int, int]:
        return input_point(self.layout_of(), x, y, anchor, v_anchor, to_raw=self._map_inputs_to_raw)

    def _valid_target(self, x, y, anchor, vertical):
        if self._capture_failed:
            return False
        layout = self._last_layout
        if anchor is not None or vertical != "top":
            if not (0 <= x < REF_WIDTH and 0 <= y < REF_HEIGHT):
                return False
            if layout is not None:
                x = round(layout.x_to_canvas(x, anchor or "left"))
                y = round(layout.y_to_canvas(y, vertical))
        return layout is None or (0 <= x < layout.canvas_width and 0 <= y < layout.canvas_height)

    def tap(self, x: int, y: int, *,
            contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        if not self._valid_target(x, y, anchor, v_anchor) or not before_delivery("tap", wait=self._wait_if_paused):
            return False
        self.action_epoch += 1
        tx, ty = self._to_target_xy(x, y, anchor, v_anchor)
        return bool(self._tap_fn(tx, ty, int(contact)))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 400, *,
              contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        if (not self._valid_target(x1, y1, anchor, v_anchor) or not self._valid_target(x2, y2, anchor, v_anchor)
                or not before_delivery("swipe", wait=self._wait_if_paused)):
            return False
        self.action_epoch += 1
        sx1, sy1 = self._to_target_xy(x1, y1, anchor, v_anchor)
        sx2, sy2 = self._to_target_xy(x2, y2, anchor, v_anchor)
        return bool(self._swipe_fn(sx1, sy1, sx2, sy2, int(duration_ms), int(contact)))

    def touch_down(self, x: int, y: int, *, contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        slot = int(contact)
        if self._wait_if_paused() or not self._valid_target(x, y, anchor, v_anchor):
            return False
        tx, ty = self._to_target_xy(x, y, anchor, v_anchor)
        before_delivery("swipe")
        with self._contact_lock:
            if slot in self._pending_down or slot in self._active_contacts or slot in self._acc_swipes:
                return False
            self._interrupted.discard(slot)
            self._pending_down.add(slot)
        try:
            pressed = self._touch_down_fn is None or self._touch_down_fn(tx, ty, slot)
            stopped = self.stopping()
        except BaseException:
            with self._contact_lock:
                self._pending_down.discard(slot)
                self._active_contacts.add(slot)
                self.interrupt_contacts()
            raise
        with self._contact_lock:
            self._pending_down.discard(slot)
            if pressed:
                self._active_contacts.add(slot)
            elif not self._supports_multitouch:
                self._acc_swipes[slot] = [tx, ty, tx, ty, time.monotonic()]
            if stopped or slot in self._interrupted:
                self.interrupt_contacts()
                return False
            return bool(pressed or slot in self._acc_swipes)

    def touch_move(self, x: int, y: int, *, contact: int = 0, anchor: Anchor | None = None, v_anchor: VAnchor = "top") -> bool:
        slot = int(contact)
        if self._wait_if_paused() or not self._valid_target(x, y, anchor, v_anchor):
            self.interrupt_contacts()
            return False
        tx, ty = self._to_target_xy(x, y, anchor, v_anchor)
        with self._contact_lock:
            if slot in self._acc_swipes:
                self._acc_swipes[slot][2:4] = tx, ty
                return True
            if slot not in self._active_contacts or slot in self._pending_move or slot in self._interrupted:
                return False
            self._pending_move.add(slot)
        completed = False
        try:
            moved = self._touch_move_fn is None or self._touch_move_fn(tx, ty, slot)
            completed = bool(moved and not self.stopping())
        finally:
            with self._contact_lock:
                self._pending_move.discard(slot)
                if not completed or slot in self._interrupted:
                    self.interrupt_contacts()
                active = slot in self._active_contacts
        return completed and active

    def touch_up(self, *, contact: int = 0) -> bool:
        slot = int(contact)
        with self._contact_lock:
            if slot in self._pending_down or slot in self._pending_move:
                self._interrupted.add(slot)
                return False
            if slot in self._interrupted:
                return False
            if slot in self._acc_swipes:
                if self.stopping():
                    return False
                x1, y1, x2, y2, t0 = self._acc_swipes.pop(slot)
                if abs(x2 - x1) + abs(y2 - y1) < 16:
                    return False
                self.action_epoch += 1
                ms = max(120, min(1600, int((time.monotonic() - t0) * 1000)))
                return bool(self._swipe_fn(x1, y1, x2, y2, ms, slot))
            try:
                ok = self._touch_up_fn is None or self._touch_up_fn(slot)
                if ok:
                    self._active_contacts.discard(slot)
                return bool(ok)
            finally:
                if slot in self._active_contacts:
                    self.interrupt_contacts()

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

    def run_recognition(self, name, image):
        from .vision_nodes import recognize
        return recognize(self, name, image)

    def match_template(
        self,
        image: np.ndarray,
        template_rel: str,
        roi: tuple[int, int, int, int] | None = None,
        threshold: float = 0.9,
    ) -> tuple[bool, float, tuple[int, int, int, int] | None]:
        from .vision import match_template
        if self.storage is None:
            return False, 0.0, None
        return match_template(image, self.storage.image_root, template_rel, roi, threshold)


def as_device_port(context_or_port: Any, **kwargs: Any) -> DevicePort:
    """Accept a ``DevicePort``, an ``AndroidContextBridge``, or a desktop MaaFramework ``context``."""
    if isinstance(context_or_port, DevicePort):
        return context_or_port
    if isinstance(context_or_port, AndroidContextBridge):
        return context_or_port.port
    return MaaDeviceAdapter(context_or_port, **kwargs)
