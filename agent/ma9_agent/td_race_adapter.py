"""MaaFramework multi-touch execution adapter for TouchDrive Strategy Format v2."""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass, field
from functools import partial
import time
from typing import Any, Callable, Mapping

import numpy as np

from .engine.route_recorder import LiveRouteActions
from .huawei_overlay import candidate as huawei_candidate
from .ma9_log import log as event_log
from .mp_control import cancellable_sleep, stopping, touch_swipe
from .race_controller import ActionKind, ScreenState, StrategyV2Controller, TDControlCommand, TD_TOUCH_COORDS_720P
from .race_strategy_schema import DEFAULT_ALLOWED_LIVE_STATUSES, RaceStrategyCatalog
from .selection_runtime import frame_of
from .settlement_watch import ResultConnection
from .td_action_trace import compute_strategy_fingerprint
from .td_hud_reader import TDHudFrameReading, TDHudReader, TDProgressReader, TDRouteIconDetector
from .td_hud_ultrawide import project_td_coords_ultrawide, record_single_touch_exception
from .td_route_retry import RetryGuard, frame_for, route_retry_enabled, with_retry
from .track_recognizer import stretch_dark_roi
from .training_tape import TrainingTape
from .vision_nodes import has_recognizer, recognize
from .viewport import Anchor, VAnchor, ViewportLayout, bind_capture, to_height_720p

CONTACT_BRAKE = 1
CONTACT_NITRO = 2
CONTACT_ROUTE = 3

TD_TOUCH_ANCHORS: dict[str, tuple[Anchor, VAnchor]] = {
    "brake_drift": ("left", "bottom"),
    "nitro": ("right", "bottom"),
    "swipe_left_from": ("center", "center"),
    "swipe_left_to": ("center", "center"),
    "swipe_right_from": ("center", "center"),
    "swipe_right_to": ("center", "center"),
}


def project_td_coords(
    layout: ViewportLayout,
    base_coords: Mapping[str, tuple[int, int]] = TD_TOUCH_COORDS_720P,
) -> dict[str, tuple[int, int]]:
    """Project canonical 1280x720 TouchDrive coordinates onto a normalized Expand canvas."""
    if layout.is_standard_16_9:
        return dict(base_coords)
    projected: dict[str, tuple[int, int]] = {}
    for key, pt in base_coords.items():
        h_anchor, v_anchor = TD_TOUCH_ANCHORS.get(key, ("center", "center"))
        projected[key] = layout.point_to_canvas(pt, h_anchor, v_anchor=v_anchor)
    return project_td_coords_ultrawide(layout, projected) if layout.is_ultrawide else projected

DEFAULT_SWIPE_DURATION_MS = 140
DEFAULT_DOUBLE_TAP_GAP_S = 0.06
DEFAULT_NITRO_CUT_HOLD_S = 0.035
HUD_AGE_LIMIT_MS = 250


class DriveCaptureError(RuntimeError):
    """No safe driving time remains even before HUD recognition."""


def check_drive_capture(context, capture, record, *, clock=time.perf_counter_ns):
    """A slow capture alone can consume the whole driving deadline. Never count OCR time here."""
    samples = []
    for _ in range(5):
        start = clock()
        frame = capture(context)
        elapsed = clock() - start
        if frame is None or elapsed < 0:
            raise DriveCaptureError("发车前截图无效，未开赛")
        samples.append(elapsed)
    median = sorted(samples)[2]
    record("capture_preflight", samples_us=[n // 1000 for n in samples],
           median_ms=round(median / 1e6, 2), limit_ms=HUD_AGE_LIMIT_MS)
    if median >= HUD_AGE_LIMIT_MS * 1_000_000:
        raise DriveCaptureError(f"截图中位耗时 {median / 1e6:.0f} 毫秒，已超过驾驶时限，请检查截图方式，未开赛")


# Ordered screen-recognition checks matching MA9's race_screens.json nodes.
_SCREEN_RECOGNITION_ORDER: tuple[tuple[str, ScreenState], ...] = (
    ("多人结算_关闭广告", ScreenState.ADVERTISEMENT),
    ("多人结算_通行证升级关闭", ScreenState.ADVERTISEMENT),
    ("多人结算_成绩继续", ScreenState.RESULT),
    ("多人结算_奖励继续", ScreenState.REWARD),
    ("多人结算_点击错失机会", ScreenState.AD_OPPORTUNITY),
    ("多人结算_名人堂奖励继续", ScreenState.HALL_REWARD),
    ("多人段位_升级继续", ScreenState.RANK_CHANGE),
    ("多人段位_降级确定", ScreenState.RANK_CHANGE),
    ("多人结算_已返回系列赛", ScreenState.UNKNOWN),
    ("局内识别_多人HUD", ScreenState.RACE),
)


def _wait_job(job: Any) -> bool:
    if job is None:
        return True
    wait_fn = getattr(job, "wait", None)
    if callable(wait_fn):
        res = wait_fn()
        return bool(getattr(res, "succeeded", True))
    return bool(getattr(job, "succeeded", True))


class _InputCancelled(Exception):
    pass


class MaaTDTouchActuator:
    """Translates ``TDControlCommand`` into MaaFramework multi-touch calls."""

    def __init__(
        self,
        controller: Any,
        *,
        context: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        swipe_duration_ms: int = DEFAULT_SWIPE_DURATION_MS,
        double_tap_gap_s: float = DEFAULT_DOUBLE_TAP_GAP_S,
        nitro_cut_hold_s: float = DEFAULT_NITRO_CUT_HOLD_S,
        coords: Mapping[str, tuple[int, int]] = TD_TOUCH_COORDS_720P,
    ) -> None:
        self._observer = None
        self._controller = controller
        self._context = context
        self._movable = context is not None and callable(getattr(controller, "post_touch_move", None))
        self._use_direct = not self._movable and callable(getattr(context, "run_action_direct", None))
        self._sleep = cancellable_sleep(context, sleep)
        self.swipe_duration_ms = int(swipe_duration_ms)
        self.double_tap_gap_s = float(double_tap_gap_s)
        self.nitro_cut_hold_s = float(nitro_cut_hold_s)
        self.reference_coords = dict(coords)
        self._custom_coords = coords is not TD_TOUCH_COORDS_720P and dict(coords) != dict(TD_TOUCH_COORDS_720P)
        self.coords = self.reference_coords
        self.drift_held: bool = False
        self.last_swipe_ok = False
        self._a11y_exceptions: list[list[Any]] = []
        self.touch_counts: dict[str, int] = dict.fromkeys((
            "drift_down", "drift_up", "double_tap_360", "tap_cut",
            "nitro_tap", "nitro_double_tap", "route_swipe_left", "route_swipe_right", "route_tap",
            "route_swipe_failed", "release_failed",
        ), 0)

    @property
    def controller(self):
        # AgentServer controller proxies can expire after other reverse RPCs
        # (captures, recognition). Resolve a new proxy at each submission.
        return self._context.tasker.controller if self._context is not None else self._controller

    @property
    def supports_multitouch(self) -> bool:
        return bool(getattr(self.controller, "supports_multitouch", True))

    def sync_viewport(self, frame_or_layout: np.ndarray | ViewportLayout | None) -> None:
        """Dynamically align TD brake/nitro/route touch coordinates to full-screen mobile aspect ratios."""
        if self._custom_coords or frame_or_layout is None:
            return
        if isinstance(frame_or_layout, ViewportLayout):
            layout = frame_or_layout
        else:
            from .device_port import AndroidContextBridge, DevicePort

            if isinstance(self._context, AndroidContextBridge):
                layout = self._context.port.layout_of(frame_or_layout)
            elif isinstance(self._context, DevicePort):
                layout = self._context.layout_of(frame_or_layout)
            else:
                _canvas, layout = to_height_720p(frame_or_layout)
        self.coords = project_td_coords(layout, self.reference_coords)

    def _check_active(self) -> None:
        if stopping(self._context):
            raise _InputCancelled

    def trace_inputs(self, tape):
        self._observer = tape.submitted
        tape.input_config = dict(
            backend="touch_move" if self._movable else "direct" if self._use_direct else "post",
            contacts=[CONTACT_BRAKE, CONTACT_NITRO, CONTACT_ROUTE], coords=self.coords,
            swipe_ms=self.swipe_duration_ms, double_gap_us=round(self.double_tap_gap_s * 1e6),
            cut_hold_us=round(self.nitro_cut_hold_s * 1e6))

    def _submit(self, op, slot, submit, *args, **kwargs):
        if self._observer is not None:
            self._observer(op, slot)
        return submit(*args, **kwargs)

    def _click(self, x: int, y: int, *, contact: int) -> None:
        if self._use_direct:
            from maa.pipeline import JActionType, JClick

            self._check_active()
            self._submit("click", contact, self._context.run_action_direct,
                JActionType.Click,
                JClick(target=(int(x), int(y), 1, 1), contact=int(contact), pressure=1),
            )
            return
        self._check_active()
        if not _wait_job(self._submit("click", contact, self.controller.post_click, int(x), int(y), contact=contact)):
            raise RuntimeError("td_click_failed")

    def _touch_down(self, x: int, y: int, *, contact: int) -> None:
        if self._use_direct:
            from maa.pipeline import JActionType, JTouch

            self._check_active()
            self._submit("down", contact, self._context.run_action_direct,
                JActionType.TouchDown,
                JTouch(contact=int(contact), target=(int(x), int(y), 1, 1), pressure=1),
            )
            return
        self._check_active()
        if not _wait_job(self._submit("down", contact, self.controller.post_touch_down, int(x), int(y), contact=contact)):
            self._touch_up(contact=contact)
            raise RuntimeError("td_touch_down_failed")

    def _touch_up(self, *, contact: int) -> bool:
        if self._use_direct:
            from maa.pipeline import JActionType, JTouchUp

            result = self._submit("up", contact, self._context.run_action_direct,
                JActionType.TouchUp,
                JTouchUp(contact=int(contact)),
            )
            return getattr(result, "success", False) is True
        return _wait_job(self._submit("up", contact, self.controller.post_touch_up, contact=contact))

    def _swipe(self, x1: int, y1: int, x2: int, y2: int, *, contact: int) -> bool:
        if self._movable and (self.supports_multitouch or not callable(getattr(self.controller, "post_swipe", None))):
            if not touch_swipe(self._context, (x1, y1), (x2, y2), self.swipe_duration_ms,
                               contact=contact, sleep=self._sleep, observer=self._observer):
                self._check_active()
                raise RuntimeError("route_swipe_failed")
            return True
        if self._use_direct:
            from maa.pipeline import JActionType, JSwipe

            self._check_active()
            result = self._submit("swipe", contact, self._context.run_action_direct,
                JActionType.Swipe,
                JSwipe(
                    begin=(int(x1), int(y1), 1, 1),
                    end=[(int(x2), int(y2), 1, 1)],
                    duration=[int(self.swipe_duration_ms)],
                    contact=int(contact),
                    pressure=1,
                ),
            )
            return getattr(result, "success", False) is True
        self._check_active()
        job = self._submit("swipe", contact, self.controller.post_swipe,
            int(x1), int(y1), int(x2), int(y2), self.swipe_duration_ms, contact=contact
        )
        result = job.wait() if callable(getattr(job, "wait", None)) else job
        return getattr(result, "succeeded", False) is True

    def _release_drift_if_held(self) -> None:
        if self.drift_held:
            released = self._touch_up(contact=CONTACT_BRAKE)
            self.drift_held = False
            self.touch_counts["drift_up" if released else "release_failed"] += 1

    def release_all(self) -> None:
        """Guarantee no multi-touch contact remains pressed."""
        self._release_drift_if_held()

    def apply(self, cmd: TDControlCommand) -> None:
        self.last_swipe_ok = False
        try:
            self._check_active()
            self._apply(cmd)
        except _InputCancelled:
            self.release_all()
        except Exception as exc:
            if self.supports_multitouch or stopping(self._context):
                raise
            record_single_touch_exception(self, exc)

    def _apply(self, cmd: TDControlCommand) -> None:
        if cmd.interrupt is not None:
            self.release_all()
            return

        bx, by = self.coords["brake_drift"]
        nx, ny = self.coords["nitro"]

        # A single contact cannot hold the brake over a second gesture.
        # If both begin on this tick, do not start and immediately cancel a hold.
        extra = cmd.nitro_cmd != "none" or cmd.route_cmd in ("swipe_left", "swipe_right") or (
            cmd.route_cmd == "tap" and cmd.route_target is not None
        )
        defer = extra and not self.supports_multitouch and (
            cmd.drift_cmd == "hold" or self.drift_held and cmd.drift_cmd == "none"
        )
        if defer:
            self._release_drift_if_held()
        elif cmd.drift_cmd == "hold" and not self.drift_held:
            self._touch_down(bx, by, contact=CONTACT_BRAKE)
            self.drift_held = True
            self.touch_counts["drift_down"] += 1
        elif cmd.drift_cmd == "release":
            self._release_drift_if_held()
        elif cmd.drift_cmd == "double_tap_360":
            self._release_drift_if_held()
            self._click(bx, by, contact=CONTACT_BRAKE)
            self._sleep(self.double_tap_gap_s)
            self._click(bx, by, contact=CONTACT_BRAKE)
            self.touch_counts["double_tap_360"] += 1
        elif cmd.drift_cmd == "tap_cut":
            self._release_drift_if_held()
            if not self.supports_multitouch:
                self._click(bx, by, contact=CONTACT_BRAKE)
            else:
                self._touch_down(bx, by, contact=CONTACT_BRAKE)
                try:
                    self._sleep(self.nitro_cut_hold_s)
                finally:
                    self._touch_up(contact=CONTACT_BRAKE)
            self.touch_counts["tap_cut"] += 1

        # 2. Nitro channel (contact=2)
        if cmd.nitro_cmd == "tap_1":
            self._click(nx, ny, contact=CONTACT_NITRO)
            self.touch_counts["nitro_tap"] += 1
        elif cmd.nitro_cmd == "double_tap":
            self._click(nx, ny, contact=CONTACT_NITRO)
            self._sleep(self.double_tap_gap_s)
            self._click(nx, ny, contact=CONTACT_NITRO)
            self.touch_counts["nitro_double_tap"] += 1

        # 3. Route channel (contact=3)
        if cmd.route_cmd == "swipe_left":
            x1, y1 = self.coords["swipe_left_from"]
            x2, y2 = self.coords["swipe_left_to"]
            self.last_swipe_ok = self._swipe(x1, y1, x2, y2, contact=CONTACT_ROUTE)
            self.touch_counts["route_swipe_left" if self.last_swipe_ok else "route_swipe_failed"] += 1
        elif cmd.route_cmd == "swipe_right":
            x1, y1 = self.coords["swipe_right_from"]
            x2, y2 = self.coords["swipe_right_to"]
            self.last_swipe_ok = self._swipe(x1, y1, x2, y2, contact=CONTACT_ROUTE)
            self.touch_counts["route_swipe_right" if self.last_swipe_ok else "route_swipe_failed"] += 1
        elif cmd.route_cmd == "tap" and cmd.route_target is not None:
            tx, ty = cmd.route_target
            self._click(int(tx), int(ty), contact=CONTACT_ROUTE)
            self.touch_counts["route_tap"] += 1

        if defer:
            self._touch_down(bx, by, contact=CONTACT_BRAKE)
            self.drift_held = True
            self.touch_counts["drift_down"] += 1


def default_race_screen_classifier(context: Any, frame: np.ndarray) -> ScreenState:
    """Classify a frame using MA9's existing ``race_screens.json`` recognition nodes."""
    if not has_recognizer(context):
        return ScreenState.UNKNOWN
    for node_name, state in _SCREEN_RECOGNITION_ORDER:
        if stopping(context):
            break
        try:
            detail = recognize(context, node_name, frame)
        except Exception:
            continue
        if detail is not None and getattr(detail, "hit", False):
            return state
    return ScreenState.UNKNOWN


_NITRO_STAGE_CODES: dict[str, str] = {
    "empty": "E",
    "partial": "P",
    "sw_ready": "S",
    "yellow": "Y",
    "orange": "O",
    "blue_perfect": "B",
    "purple_sw": "W",
}


@dataclass
class TDRaceRunSummary:
    status: str
    stop_reason: str
    last_screen: str
    ticks: int
    accepted_progress: int
    strategy_track: str | None
    strategy_status: str | None
    fired_actions: int
    missed_actions: int
    elapsed_s: float
    touch_counts: dict[str, int] = field(default_factory=dict)
    race_started: bool = False
    hud_liveness_hits: int = 0
    fallback_takeover_triggered: bool = False
    strategy_sha256_12: str | None = None
    planned_actions: int = 0
    progress_splits: list[list[Any]] = field(default_factory=list)
    control_events: list[list[Any]] = field(default_factory=list)
    takeover_detail: dict[str, Any] | None = None
    action_exceptions: list[list[Any]] = field(default_factory=list)
    action_exceptions_dropped: int = 0
    drift_candidates: list[dict[str, Any]] = field(default_factory=list)

    lifecycle: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "lifecycle": self.lifecycle,
            "stop_reason": self.stop_reason,
            "last_screen": self.last_screen,
            "ticks": self.ticks,
            "accepted_progress": self.accepted_progress,
            "strategy_track": self.strategy_track,
            "strategy_status": self.strategy_status,
            "strategy_sha256_12": self.strategy_sha256_12,
            "planned_actions": self.planned_actions,
            "fired_actions": self.fired_actions,
            "missed_actions": self.missed_actions,
            "elapsed_s": round(self.elapsed_s, 3),
            "touch_counts": dict(self.touch_counts),
            "race_started": self.race_started,
            "hud_liveness_hits": self.hud_liveness_hits,
            "fallback_takeover_triggered": self.fallback_takeover_triggered,
            "progress_splits": list(self.progress_splits),
            "control_events": list(self.control_events),
            **({"takeover_detail": dict(self.takeover_detail)} if self.takeover_detail else {}),
            **({"drift_candidates": self.drift_candidates} if self.drift_candidates else {}),
            "action_exceptions": list(self.action_exceptions),
            "action_exceptions_dropped": self.action_exceptions_dropped,
        }


_RECORDER_OP_MAP: dict[str, str] = {
    "D+": "hold_drift", "36": "double_tap_360", "TC": "nitro_cut",
    "N1": "nitro_yellow", "N2": "nitro_sw", "RL": "swipe_left", "RR": "swipe_right", "RT": "tap",
}


def _emit_recorder_start(context: Any, doc: Mapping[str, Any] | None) -> None:
    fn = getattr(context, "race_recorder_start", None)
    if callable(fn) and isinstance(doc, Mapping):
        city, track = str(doc.get("city") or "").strip(), str(doc.get("track") or "").strip()
        if city and track:
            fn(city, track)


def _emit_recorder_event(context: Any, op: str, progress: int, duration_ms: int = 0, target=None) -> None:
    action = _RECORDER_OP_MAP.get(op)
    fn = getattr(context, "race_recorder_action", None) if action else None
    if callable(fn):
        args = max(0, min(100, int(progress))), action, max(0, int(duration_ms))
        if action != "tap":
            fn(*args)
        elif target is not None:
            fn(*args, tuple(target))


@dataclass
class _ProgressWithContrast:
    """Retry the percent band before the tracker consumes its one reading per tick."""
    reader: TDProgressReader

    def read_raw(self, frame, *, bgr=True):
        r = self.reader
        primary = r.read_raw(frame, bgr=bgr)
        if primary.raw_progress is not None:
            return primary
        canvas, layout = to_height_720p(frame)
        top, bottom = r.ROI_Y0, r.ROI_Y1
        left, right = layout.active_left + r.ROI_X0, layout.active_left + r.ROI_X1
        if layout.is_ultrawide or layout.safe_inset_left:
            # Mirror td_progress_anchor.wide_anchor's scaled percent search window.
            left, right = 140, min(canvas.shape[1] // 3, 360 + max(100, layout.safe_inset_left))
            top, bottom = max(0, top + r.y_lo - 5), round(1.28 * (top + r.y_hi)) + 5
        band = np.s_[top:bottom, left:right, :3]
        roi = stretch_dark_roi(canvas[band], bgr=bgr)
        if roi is None:
            return primary
        # The existing matcher uses absolute canvas coordinates. Populate only its crop.
        scratch = np.zeros_like(canvas)
        scratch[band] = roi
        bind_capture(scratch, layout=layout)
        retry = r._read_roi_band(scratch, r.ROI_Y0, r.ROI_Y1, bgr=bgr)
        return retry if retry.raw_progress is not None else primary


def run_td_strategy_race(
    context: Any,
    strategy_doc: Mapping[str, Any] | None = None,
    *,
    hud_reader: TDHudReader | None = None,
    wait_for_icons: bool = False,
    adaptive_td: bool | None = None,
    car_score: int | None = None,
    enable_route_retry: bool | None = None,
    enable_aerial_guard: bool = False,
    late_drift_guard: bool = False,
    low_fill_drift_guard: bool = False,
    drift_deadline_guard: bool = False,
    reject_stale_hud: bool = False,
    smart_drive_fallback: bool = False,
    join_in_progress: bool = False,
    progress_stall_fallback_s: float = 9.0,
    max_duration_s: float = 150.0,
    start_timeout_s: float = 25.0,
    zero_progress_grace_s: float = 0.0,
    on_enter: Callable[[], None] | None = None,
    verify_settlement: bool = False,
    on_hud_gap: Callable[[np.ndarray], str | None] | None = None,
    training_tape: TrainingTape | None = None,
    on_drive_tick: Callable | None = None,
    manual_replay: Any = None,
    post_race_missing_s: float = 2.5,
    tick_interval_s: float = 0.05,
    interrupt_check_interval_s: float = 0.8,
    screen_classifier: Callable[[Any, np.ndarray], ScreenState] = default_race_screen_classifier,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> TDRaceRunSummary:
    """Run one race, release held contacts and leave settlement to the caller's Pipeline."""
    if join_in_progress and (strategy_doc is not None or manual_replay is not None
                             or not smart_drive_fallback or not verify_settlement or on_hud_gap is None):
        raise ValueError("mid-race entry requires unscripted smart driving and settlement checks")
    if adaptive_td is None:
        adaptive_td = bool(verify_settlement)
    controller = StrategyV2Controller(
        strategy_doc, adaptive_td=adaptive_td, car_score=car_score,
        wait_for_icons=wait_for_icons, enable_aerial_guard=enable_aerial_guard,
        late_drift_guard=late_drift_guard, low_fill_drift_guard=low_fill_drift_guard,
        drift_deadline_guard=drift_deadline_guard, smart_drive_fallback=smart_drive_fallback)
    retry_requested = route_retry_enabled(context, enable_route_retry)
    retry = RetryGuard.for_controller(controller, manual_replay) if retry_requested else None
    check_age = reject_stale_hud and strategy_doc is not None and manual_replay is None
    awaiting_progress = False
    outer_probe = TDRouteIconDetector(four_slots=True) if retry is not None else None
    reader = hud_reader if hud_reader is not None else TDHudReader(
        detect_icons=adaptive_td or wait_for_icons or enable_aerial_guard or smart_drive_fallback,
        detect_minimap=smart_drive_fallback,
    )
    if controller.needs_route_icons and isinstance(reader, TDHudReader):
        reader.enable_route_icons(four_slots=controller.needs_four_slots)
    if (retry is not None or adaptive_td) and isinstance(reader, TDHudReader) and not reader.detect_icons:
        # Keep an externally supplied reader reusable for a subsequent off race.
        reader = copy(reader)
        reader.enable_route_icons(four_slots=False)
    sleep = cancellable_sleep(context, sleep)
    reader.reset()
    actuator = MaaTDTouchActuator(context.tasker.controller, context=context, sleep=sleep)
    if training_tape is not None:
        for flag in ("late_drift_guard", "low_fill_drift_guard", "drift_deadline_guard"):
            if getattr(controller, flag):
                training_tape.settings[flag] = True
        # Record an explicit opt-out too, so replay never has to infer it from a default.
        training_tape.settings.update(enable_route_retry=retry_requested, route_retry_active=retry is not None)
        if check_age:
            training_tape.settings["hud_age_limit_ms"] = HUD_AGE_LIMIT_MS
        if retry is not None:
            training_tape.settings.update(detect_icons=True, route_retry_count=0)
        actuator.trace_inputs(training_tape)

    track_label = f"{controller.doc['city']}/{controller.doc['track']}" if controller.doc is not None else None
    strategy_status = controller.doc.get("status") if controller.doc is not None else None
    strategy_fp = compute_strategy_fingerprint(controller.doc)
    planned_actions = len(controller.actions)

    t0 = monotonic()
    race_start_t: float | None = None
    race_started, consecutive_pixel_hud = False, 0
    last_hud_seen_t = t0
    last_progress_advance_t: float | None = None
    takeover_detail = None
    last_progress_seen, last_split_p = -1, -10
    heartbeat = getattr(context, "on_race_action", None)
    recording = LiveRouteActions(partial(_emit_recorder_event, context))
    reported_p, last_beat = -1, -float("inf")
    progress_splits: list[list[Any]] = []
    control_events: list[list[Any]] = []
    last_screen_probe_t = -10.0
    last_gap_probe = -10.0
    resume_until = None
    last_screen = ScreenState.UNKNOWN
    ticks = 0
    hud_liveness_hits = 0
    phases = []
    first_hud = confirmed = None
    peak_streak = recoveries = 0
    max_gap = 0.
    receipt = None
    result_pending = server_hold = False

    def phase(name):
        if not phases or phases[-1][1] != name:
            if len(phases) >= 48:
                phases.pop(24)
            phases.append([round(elapsed, 3), name])

    stop_status = "max_duration"
    stop_reason = "max_duration_exceeded"

    def _rec_event(t_ms: int, p: int, op: str, nitro_pct: int, src: str, tag: str, target=None) -> None:
        nonlocal reported_p
        if op in _RECORDER_OP_MAP and callable(getattr(context, "race_recorder_action", None)):
            reported_p = max(reported_p, p)
        if len(control_events) < 160:
            control_events.append([t_ms, p, op, nitro_pct, src, tag[:24]])
        recording.record(t_ms, p, op, target)

    tracker = reader.progress_tracker if isinstance(reader, TDHudReader) else None
    original = tracker.reader if tracker is not None and isinstance(tracker.reader, TDProgressReader) else None
    if original is not None:
        tracker.reader = _ProgressWithContrast(original)
    try:
        while True:
            now = monotonic()
            elapsed = now - t0
            if getattr(context.tasker, "stopping", False):
                stop_status = "stopped"
                stop_reason = "tasker_stopping"
                break
            if elapsed >= max_duration_s:
                stop_status = "max_duration"
                stop_reason = "max_duration_exceeded"
                break

            if training_tape is not None:
                capture_ns = time.perf_counter_ns()
            frame = capture_fn(context)
            if training_tape is not None:
                acquired_ns = time.perf_counter_ns()
                training_tape.tick = ticks + 1
            ticks += 1
            if huawei_candidate(frame):
                # Yield only after finally releases held controls. Navigation
                # must independently verify the HMS task and both controls.
                stop_status = "interrupt"
                stop_reason = ResultConnection.UNKNOWN if server_hold else "huawei_overlay"
                last_screen = ScreenState.UNKNOWN
                break
            reading: TDHudFrameReading = reader.read_frame(frame, elapsed, bgr=True)
            has_live_progress = reading.progress_result.raw_progress is not None
            pixel_hud_alive = bool(getattr(reading, "hud_liveness", None) and reading.hud_liveness.alive)
            if pixel_hud_alive:
                hud_liveness_hits += 1
            strong = pixel_hud_alive and reading.hud_liveness.entry_signal
            positive = reading.progress_accepted_now and reading.accepted_progress > 0
            consecutive_pixel_hud = consecutive_pixel_hud + 1 if strong else 0
            peak_streak = max(peak_streak, consecutive_pixel_hud)
            if first_hud is None and (strong or has_live_progress):
                first_hud = round(elapsed, 3)
            # A sustained HUD can run without digits. A lone glyph or brief countdown cannot.
            has_live_hud = positive or (race_started and (strong or has_live_progress)) or (
                consecutive_pixel_hud >= 5 and reading.hud_liveness.pause_hit and reading.hud_liveness.pink_hits >= 3
            )
            if not race_started and not positive and elapsed >= max(start_timeout_s, zero_progress_grace_s):
                stop_status, stop_reason = "start_timeout", "race_hud_not_detected"
                break

            need_screen_probe = not race_started or not has_live_hud or elapsed-last_screen_probe_t >= interrupt_check_interval_s
            # Before the first HUD, throttle only template RPCs. Read HUD every tick.
            if (not race_started and not has_live_hud and not pixel_hud_alive
                    and screen_classifier is default_race_screen_classifier
                    and elapsed - last_screen_probe_t < 0.35):
                screen = ScreenState.UNKNOWN
            elif need_screen_probe:
                last_screen_probe_t = elapsed
                screen = screen_classifier(context, frame)
                if screen is ScreenState.UNKNOWN and has_live_hud:
                    screen = ScreenState.RACE
            else:
                screen = ScreenState.RACE
            if stopping(context):
                stop_status, stop_reason = "stopped", "tasker_stopping"
                break
            # The pipeline RACE node requires BOTH pause and TouchDrive
            # templates. Cross-check its pause position before accepting it.
            if screen is ScreenState.RACE and strong and reading.hud_liveness.pause_hit:
                has_live_hud = True
            if screen is ScreenState.RACE and not has_live_hud:
                screen = ScreenState.UNKNOWN
            if screen in (ScreenState.RESULT, ScreenState.REWARD, ScreenState.AD_OPPORTUNITY,
                          ScreenState.HALL_REWARD, ScreenState.RANK_CHANGE):
                if has_live_hud:
                    screen = ScreenState.RACE
                elif verify_settlement or not race_started:
                    result_pending = True
                    screen = ScreenState.UNKNOWN
            if server_hold:
                # A result obscured by a server message must never revive the
                # driving cursor, even if the HUD classifier flickers.
                screen = ScreenState.UNKNOWN
            last_screen = screen

            if screen is ScreenState.RACE:
                if race_started and phases and phases[-1][1] in ("hud_gap", "finish_animation", "settlement_probe"):
                    recoveries += 1
                    # Exclude the obscured interval from smart-drive stall timing.
                    last_progress_advance_t += now - last_hud_seen_t
                receipt = None
                result_pending = False
                phase("driving")
                resume_until = None
                if not race_started:
                    # Loading time is not a stall, even without first-frame digits.
                    last_progress_advance_t = now
                    confirmed = round(elapsed, 3)
                    race_start_t = now
                    if training_tape is not None:
                        training_tape.origin_ns = capture_ns
                    if on_enter is not None:
                        on_enter()
                    _emit_recorder_start(context, manual_replay.plan if manual_replay is not None else controller.doc)
                if reading.progress_accepted_now and reading.accepted_progress > last_progress_seen:
                    last_progress_seen = reading.accepted_progress
                    last_progress_advance_t = now
                race_started = True
                last_hud_seen_t = now
                race_t_ms = max(0, int(round((now - (race_start_t if race_start_t is not None else t0)) * 1000.0)))
                snap = reading.hud_snapshot
                nitro_pct = max(0, min(100, int(round(float(getattr(snap, "nitro_fill", 0.0)) * 100.0))))
                stage_code = _NITRO_STAGE_CODES.get(str(getattr(snap, "nitro_stage", "empty")), "E")
                cur_p = int(reading.accepted_progress)
                if (reading.progress_accepted_now and len(progress_splits) < 60
                        and (cur_p >= last_split_p + 2 or cur_p >= 98) and cur_p > last_split_p):
                    progress_splits.append([race_t_ms, cur_p, nitro_pct, stage_code])
                    last_split_p = cur_p

                if (smart_drive_fallback and controller.doc is not None and not controller.smart_drive_takeover_active
                        and last_progress_advance_t is not None
                        and (now - last_progress_advance_t) >= progress_stall_fallback_s):
                    controller.activate_smart_drive_takeover()
                    takeover_detail = dict(
                        tick=ticks, race_ms=race_t_ms,
                        stalled_ms=round((now - last_progress_advance_t) * 1000),
                        threshold_ms=round(progress_stall_fallback_s * 1000),
                        reason="progress_unseen" if last_progress_seen < 0 else "progress_stalled",
                    )
                    _rec_event(race_t_ms, cur_p, "TK", nitro_pct, "F", "stall_takeover")
                if join_in_progress and positive and not controller.has_accepted_progress:
                    # Only the initial two-frame reading may be far from zero.
                    # No route actions exist to replay. Restore normal jump checks immediately.
                    controller.accepted_progress = reading.accepted_progress
                    reader.progress_tracker.max_jump = controller.max_progress_jump
                # Elapsed is sampled before capture. If capture or recognition
                # stalls, a new brake can otherwise time out before it touches
                # the screen. Release, invalidate the fork and require a fresh
                # progress reading. Never issue a delayed command as a retry.
                if check_age:
                    age_ms = (monotonic() - now) * 1000
                    smart_no_progress = (
                        (controller.doc is None and smart_drive_fallback)
                        or controller.smart_drive_takeover_active
                    )
                    fresh = (
                        reading.progress_accepted_now and reading.progress_for_controller is not None
                    ) or (smart_no_progress and pixel_hud_alive and age_ms < HUD_AGE_LIMIT_MS)
                    awaiting_progress = (age_ms >= HUD_AGE_LIMIT_MS
                                         or (awaiting_progress and not fresh))
                if awaiting_progress:
                    controller.note_route_gap(elapsed)
                    if retry is not None:
                        retry.reset()
                    cmd = controller.step(elapsed, None, screen=ScreenState.UNKNOWN,
                                          tick=ticks, progress_accepted_now=False)
                    cmd.source = "guard:stale_hud"
                    cmd.reasons = ["guard:stale_hud"]
                elif manual_replay is not None and not controller.smart_drive_takeover_active:
                    cmd = manual_replay.step(race_t_ms, cur_p, pixel_hud_alive and has_live_progress, actuator)
                else:
                    cmd = controller.step(
                        elapsed,
                        reading.progress_for_controller,
                        snap,
                        screen=ScreenState.RACE, tick=ticks, progress_accepted_now=reading.progress_accepted_now,
                        route_retry_pending=retry is not None and retry.pending is not None,
                    )
                prev_drift = actuator.drift_held
                if retry is not None and not awaiting_progress:
                    # Reuse this capture. A partial four-slot menu may look binary
                    # to the normal reader, so veto it without changing that reader.
                    blocked = len(reading.icons) == 2 and outer_probe.has_outer_slot(frame)
                    age_ms = round((monotonic() - now) * 1000)
                    observation = frame_for(
                        controller, cmd, tick=ticks, now=race_t_ms + age_ms, age_ms=age_ms,
                        progress=reading.progress_for_controller, fresh=reading.progress_accepted_now,
                        hud=snap, icons=reading.icons, held=prev_drift, blocked=blocked,
                    )
                    proposal = retry.before_apply(observation)
                    cmd = with_retry(cmd, proposal)
                if training_tape is not None:
                    applying_ns = time.perf_counter_ns()
                if hasattr(actuator, "sync_viewport"):
                    actuator.sync_viewport(frame)
                actuator.apply(cmd)
                if stopping(context):
                    stop_status, stop_reason = "stopped", "tasker_stopping"
                    break
                if retry is not None and not awaiting_progress:
                    retry.applied(ticks, actuator.last_swipe_ok)
                    if proposal is not None and actuator.last_swipe_ok and training_tape is not None:
                        training_tape.settings["route_retry_count"] += 1
                if on_drive_tick is not None:
                    on_drive_tick(race_t_ms, reading, cmd, actuator.touch_counts)
                if training_tape is not None:
                    training_tape.record(
                        ticks, race_t_ms, reading, cmd, prev_drift, actuator.drift_held,
                        actuator.touch_counts, frame, (acquired_ns - capture_ns) // 1000,
                        (applying_ns - acquired_ns) // 1000,
                        (time.perf_counter_ns() - applying_ns) // 1000, controller.smart_drive_takeover_active)
                src_code = (
                    "F"
                    if ("fallback" in str(cmd.source) or "smart_drive" in str(cmd.source) or controller.smart_drive_takeover_active)
                    else ("G" if "aerial" in str(cmd.source) else "S")
                )
                tag = ",".join(str(r) for r in cmd.reasons[:2]) if cmd.reasons else ""
                if actuator.drift_held and not prev_drift:
                    _rec_event(race_t_ms, cur_p, "D+", nitro_pct, src_code, tag)
                elif prev_drift and not actuator.drift_held:
                    _rec_event(race_t_ms, cur_p, "D-", nitro_pct, src_code, tag)
                if cmd.drift_cmd == "double_tap_360":
                    _rec_event(race_t_ms, cur_p, "36", nitro_pct, src_code, tag)
                elif cmd.drift_cmd == "tap_cut":
                    _rec_event(race_t_ms, cur_p, "TC", nitro_pct, src_code, tag)
                if cmd.nitro_cmd == "tap_1":
                    _rec_event(race_t_ms, cur_p, "N1", nitro_pct, src_code, tag)
                elif cmd.nitro_cmd == "double_tap":
                    _rec_event(race_t_ms, cur_p, "N2", nitro_pct, src_code, tag)
                if cmd.route_cmd == "swipe_left":
                    _rec_event(race_t_ms, cur_p, "RL", nitro_pct, src_code, tag)
                elif cmd.route_cmd == "swipe_right":
                    _rec_event(race_t_ms, cur_p, "RR", nitro_pct, src_code, tag)
                elif cmd.route_cmd == "tap" and cmd.route_target is not None:
                    _rec_event(race_t_ms, cur_p, "RT", nitro_pct, src_code, tag, cmd.route_target)
                if (callable(heartbeat) and reading.progress_accepted_now and reported_p < cur_p == last_progress_seen
                        and (at := monotonic()) - last_beat >= .25):
                    reported_p, last_beat = cur_p, at
                    try:
                        heartbeat(min(cur_p, 100), "", 0)
                    except Exception:
                        heartbeat = None  # Optional telemetry must not interrupt driving.
            elif screen is not ScreenState.UNKNOWN:
                # Advertisement, result, reward, rank change, or error popup ->
                # emit controller interrupt (releases drift) and hand back to Pipeline.
                cmd = controller.step(elapsed, reading.progress_for_controller, reading.hud_snapshot, screen=screen)
                actuator.apply(cmd)
                if screen is ScreenState.RESULT:
                    stop_status = "finished_race"
                    stop_reason = f"screen:{screen.value}"
                else:
                    stop_status = "interrupt"
                    stop_reason = f"screen:{screen.value}"
                break
            else:
                # Unknown screen (loading or transition)
                actuator.release_all()
                recording.release(round((now - (race_start_t or t0)) * 1000))
                controller.note_route_gap(elapsed)
                if retry is not None:
                    retry.reset()
                gap = now - last_hud_seen_t
                if race_started:
                    max_gap = max(max_gap, gap)
                    phase("settlement_probe" if result_pending else
                          "finish_animation" if last_progress_seen >= 99 else "hud_gap")
                else:
                    phase("countdown" if reading.progress_result.raw_progress == 0 else
                          "hud_candidate" if strong or has_live_progress else
                          "opening" if first_hud is not None else "loading")
                if (race_started or (verify_settlement and first_hud is not None and not has_live_progress and not strong and elapsed - first_hud >= .4)) and on_hud_gap is not None:
                    # No touch may remain held during interruption OCR. Only a
                    # fresh HUD re-enables driving after a resume/reconnect.
                    if resume_until is not None:
                        if now >= resume_until:
                            stop_status = "interrupt"
                            stop_reason = "hud_not_restored"
                            break
                        sleep(.15)
                        continue
                    finish = last_progress_seen >= 98 and not pixel_hud_alive and not has_live_progress
                    if (result_pending or gap >= (.25 if finish else .4)) and now-last_gap_probe >= (.25 if result_pending or finish else 1.1):
                        last_gap_probe = now
                        outcome = on_hud_gap(frame)
                        if stopping(context):
                            stop_status, stop_reason = "stopped", "tasker_stopping"
                            break
                        if outcome == "bo5_receipt":
                            result_pending = True
                            outcome = "verified_result" if gap >= post_race_missing_s else None
                        if outcome and outcome.startswith("receipt:"):
                            new = outcome
                            outcome = "verified_result" if receipt == new else "result_candidate"
                            receipt = new
                        else:
                            receipt = None
                        if outcome == ResultConnection.WAIT:
                            server_hold = result_pending = True
                        elif outcome == "result_candidate":
                            result_pending = True
                        elif outcome == "verified_result":
                            if race_started:
                                last_screen = ScreenState.RESULT
                                stop_status, stop_reason = "finished_race", "screen:result"
                            else:
                                stop_status, stop_reason = "interrupt", "result_before_entry"
                            break
                        elif outcome == "wait_hud":
                            resume_until = monotonic() + 8.0
                            continue
                        elif outcome:
                            stop_status = "interrupt"
                            stop_reason = outcome
                            break
                # Absence has no authority to settle. Continue with this same
                # controller, action cursor and tape until a verified receipt.
                gap_limit = max(15., post_race_missing_s)
                if last_progress_seen <= 0:
                    gap_limit = max(gap_limit, zero_progress_grace_s, start_timeout_s)
                if race_started and gap >= gap_limit:
                    stop_status = "interrupt" if server_hold else "unconfirmed"
                    stop_reason = ResultConnection.UNKNOWN if server_hold else "hud_lost_without_result"
                    break

            if tick_interval_s > 0:
                step_cost = monotonic() - now
                remaining = tick_interval_s - step_cost
                if remaining > 0:
                    sleep(remaining)
    finally:
        if original is not None:
            tracker.reader = original
        actuator.release_all()
        if recording.down is not None:
            recording.release(round((monotonic() - (race_start_t or t0)) * 1000))

    phase("result_confirmed" if stop_status == "finished_race" else
          "unknown" if stop_status in ("max_duration", "start_timeout", "unconfirmed") else "interrupted")
    stats = controller.summary_stats()
    if manual_replay is not None:
        planned_actions=len(manual_replay.gestures)
        stats=dict(accepted_progress=last_progress_seen,fired_actions=manual_replay.fired,
                   missed_actions=planned_actions-manual_replay.fired)
        strategy_status=manual_replay.plan["status"]
        strategy_fp=compute_strategy_fingerprint(manual_replay.plan)
        if training_tape is not None:
            training_tape.settings["replay_events"]=manual_replay.log
    event_log("RCR", 1, "race_exit", status=stop_status, ticks=ticks)
    return TDRaceRunSummary(
        status=stop_status, stop_reason=stop_reason, last_screen=last_screen.value, ticks=ticks,
        accepted_progress=stats["accepted_progress"],
        strategy_track=track_label, strategy_status=strategy_status, strategy_sha256_12=strategy_fp,
        planned_actions=planned_actions,
        fired_actions=stats["fired_actions"],
        missed_actions=stats["missed_actions"],
        elapsed_s=monotonic() - t0,
        touch_counts=dict(actuator.touch_counts),
        race_started=race_started,
        hud_liveness_hits=hud_liveness_hits,
        lifecycle=dict(phases=phases, first_hud_s=first_hud, confirmed_s=confirmed,
                       max_streak=peak_streak, last_progress=last_progress_seen,
                       max_gap_s=round(max_gap, 3), recoveries=recoveries,
                       result_confirmed=stop_status == "finished_race", exit=stop_reason),
        fallback_takeover_triggered=controller.smart_drive_takeover_active,
        progress_splits=progress_splits,
        control_events=control_events,
        takeover_detail=takeover_detail,
        drift_candidates=controller.drift_candidates,
        action_exceptions=list(controller.trace.exceptions) + list(getattr(actuator, "_a11y_exceptions", ())),
        action_exceptions_dropped=controller.trace.dropped,
    )


def resolve_track_strategy_from_params(
    catalog: RaceStrategyCatalog,
    params: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Resolve an optional Strategy v2 track document from CustomAction params."""
    if not params or not (track := params.get("track")):
        return None
    raw_statuses = params.get("allowed_statuses", DEFAULT_ALLOWED_LIVE_STATUSES)
    allowed = tuple(raw_statuses) if raw_statuses is not None else None
    return catalog.get(params.get("city"), track, allowed_statuses=allowed)
