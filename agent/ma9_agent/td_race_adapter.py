"""MaaFramework multi-touch execution adapter for TouchDrive Strategy Format v2.

Maps hardware-independent ``TDControlCommand`` ticks from
``StrategyV2Controller`` onto MaaFramework ``Controller`` multi-touch calls
using dedicated contact slots:
  - ``contact=1``: brake / drift button ``(198, 545)``
  - ``contact=2``: nitro button ``(1082, 545)``
  - ``contact=3``: route swipe / icon tap

All device calls, clock reads, sleeps, and screen classification hooks are
injectable so the entire race loop is 100% testable offline without an
emulator. Held touches are always released in a ``finally`` block.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Callable, Mapping

import numpy as np

from .race_controller import (
    ActionKind,
    ScreenState,
    StrategyV2Controller,
    TDControlCommand,
    TD_TOUCH_COORDS_720P,
)
from .race_strategy_schema import DEFAULT_ALLOWED_LIVE_STATUSES, RaceStrategyCatalog
from .selection_runtime import frame_of
from .td_hud_reader import TDHudFrameReading, TDHudReader

CONTACT_BRAKE = 1
CONTACT_NITRO = 2
CONTACT_ROUTE = 3

DEFAULT_SWIPE_DURATION_MS = 140
DEFAULT_DOUBLE_TAP_GAP_S = 0.06
DEFAULT_NITRO_CUT_HOLD_S = 0.035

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


class MaaTDTouchActuator:
    """Translates ``TDControlCommand`` into MaaFramework multi-touch calls."""

    def __init__(
        self,
        controller: Any,
        *,
        sleep: Callable[[float], None] = time.sleep,
        swipe_duration_ms: int = DEFAULT_SWIPE_DURATION_MS,
        double_tap_gap_s: float = DEFAULT_DOUBLE_TAP_GAP_S,
        nitro_cut_hold_s: float = DEFAULT_NITRO_CUT_HOLD_S,
        coords: Mapping[str, tuple[int, int]] = TD_TOUCH_COORDS_720P,
    ) -> None:
        self.controller = controller
        self._sleep = sleep
        self.swipe_duration_ms = int(swipe_duration_ms)
        self.double_tap_gap_s = float(double_tap_gap_s)
        self.nitro_cut_hold_s = float(nitro_cut_hold_s)
        self.coords = dict(coords)
        self.drift_held: bool = False
        self.touch_counts: dict[str, int] = {
            "drift_down": 0,
            "drift_up": 0,
            "double_tap_360": 0,
            "tap_cut": 0,
            "nitro_tap": 0,
            "nitro_double_tap": 0,
            "route_swipe_left": 0,
            "route_swipe_right": 0,
            "route_tap": 0,
        }

    def _release_drift_if_held(self) -> None:
        if self.drift_held:
            _wait_job(self.controller.post_touch_up(contact=CONTACT_BRAKE))
            self.drift_held = False
            self.touch_counts["drift_up"] += 1

    def release_all(self) -> None:
        """Guarantee no multi-touch contact remains pressed."""
        self._release_drift_if_held()

    def apply(self, cmd: TDControlCommand) -> None:
        """Apply one tick's ``TDControlCommand`` across dedicated contact slots."""
        if cmd.interrupt is not None:
            self.release_all()
            return

        bx, by = self.coords["brake_drift"]
        nx, ny = self.coords["nitro"]

        # 1. Drift / brake channel (contact=1)
        if cmd.drift_cmd == "hold":
            if not self.drift_held:
                _wait_job(self.controller.post_touch_down(bx, by, contact=CONTACT_BRAKE))
                self.drift_held = True
                self.touch_counts["drift_down"] += 1
        elif cmd.drift_cmd == "release":
            self._release_drift_if_held()
        elif cmd.drift_cmd == "double_tap_360":
            self._release_drift_if_held()
            _wait_job(self.controller.post_click(bx, by, contact=CONTACT_BRAKE))
            self._sleep(self.double_tap_gap_s)
            _wait_job(self.controller.post_click(bx, by, contact=CONTACT_BRAKE))
            self.touch_counts["double_tap_360"] += 1
        elif cmd.drift_cmd == "tap_cut":
            self._release_drift_if_held()
            _wait_job(self.controller.post_touch_down(bx, by, contact=CONTACT_BRAKE))
            self._sleep(self.nitro_cut_hold_s)
            _wait_job(self.controller.post_touch_up(contact=CONTACT_BRAKE))
            self.touch_counts["tap_cut"] += 1

        # 2. Nitro channel (contact=2)
        if cmd.nitro_cmd == "tap_1":
            _wait_job(self.controller.post_click(nx, ny, contact=CONTACT_NITRO))
            self.touch_counts["nitro_tap"] += 1
        elif cmd.nitro_cmd == "double_tap":
            _wait_job(self.controller.post_click(nx, ny, contact=CONTACT_NITRO))
            self._sleep(self.double_tap_gap_s)
            _wait_job(self.controller.post_click(nx, ny, contact=CONTACT_NITRO))
            self.touch_counts["nitro_double_tap"] += 1

        # 3. Route channel (contact=3)
        if cmd.route_cmd == "swipe_left":
            x1, y1 = self.coords["swipe_left_from"]
            x2, y2 = self.coords["swipe_left_to"]
            _wait_job(
                self.controller.post_swipe(
                    x1, y1, x2, y2, self.swipe_duration_ms, contact=CONTACT_ROUTE
                )
            )
            self.touch_counts["route_swipe_left"] += 1
        elif cmd.route_cmd == "swipe_right":
            x1, y1 = self.coords["swipe_right_from"]
            x2, y2 = self.coords["swipe_right_to"]
            _wait_job(
                self.controller.post_swipe(
                    x1, y1, x2, y2, self.swipe_duration_ms, contact=CONTACT_ROUTE
                )
            )
            self.touch_counts["route_swipe_right"] += 1
        elif cmd.route_cmd == "tap" and cmd.route_target is not None:
            tx, ty = cmd.route_target
            _wait_job(self.controller.post_click(int(tx), int(ty), contact=CONTACT_ROUTE))
            self.touch_counts["route_tap"] += 1


def default_race_screen_classifier(context: Any, frame: np.ndarray) -> ScreenState:
    """Classify a frame using MA9's existing ``race_screens.json`` recognition nodes."""
    run_rec = getattr(context, "run_recognition", None)
    if not callable(run_rec):
        return ScreenState.UNKNOWN
    for node_name, state in _SCREEN_RECOGNITION_ORDER:
        try:
            detail = run_rec(node_name, frame)
        except Exception:
            continue
        if detail is not None and getattr(detail, "hit", False):
            return state
    return ScreenState.UNKNOWN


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "stop_reason": self.stop_reason,
            "last_screen": self.last_screen,
            "ticks": self.ticks,
            "accepted_progress": self.accepted_progress,
            "strategy_track": self.strategy_track,
            "strategy_status": self.strategy_status,
            "fired_actions": self.fired_actions,
            "missed_actions": self.missed_actions,
            "elapsed_s": round(self.elapsed_s, 3),
            "touch_counts": dict(self.touch_counts),
        }


def run_td_strategy_race(
    context: Any,
    strategy_doc: Mapping[str, Any] | None = None,
    *,
    hud_reader: TDHudReader | None = None,
    wait_for_icons: bool = False,
    max_duration_s: float = 150.0,
    start_timeout_s: float = 25.0,
    post_race_missing_s: float = 2.5,
    tick_interval_s: float = 0.05,
    interrupt_check_interval_s: float = 0.8,
    screen_classifier: Callable[[Any, np.ndarray], ScreenState] = default_race_screen_classifier,
    capture_fn: Callable[[Any], np.ndarray] = frame_of,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> TDRaceRunSummary:
    """Execute one TouchDrive race using Strategy v2 + multi-touch MaaFramework adapter.

    Never clicks post-race/ad settlement buttons directly; instead releases all
    held contacts and exits cleanly so the caller's Pipeline handles settlement.
    """
    reader = hud_reader if hud_reader is not None else TDHudReader(detect_icons=wait_for_icons)
    reader.reset()
    controller = StrategyV2Controller(strategy_doc, wait_for_icons=wait_for_icons)
    actuator = MaaTDTouchActuator(context.tasker.controller, sleep=sleep)

    track_label = (
        f"{controller.doc['city']}/{controller.doc['track']}"
        if controller.doc is not None
        else None
    )
    strategy_status = controller.doc.get("status") if controller.doc is not None else None

    t0 = monotonic()
    race_started = False
    last_hud_seen_t = t0
    last_screen_probe_t = -10.0
    last_screen = ScreenState.UNKNOWN
    ticks = 0
    stop_status = "max_duration"
    stop_reason = "max_duration_exceeded"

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

            frame = capture_fn(context)
            ticks += 1
            reading: TDHudFrameReading = reader.read_frame(frame, elapsed, bgr=True)
            has_live_progress = reading.progress_result.raw_progress is not None

            # Fast path during active racing when progress digits are live;
            # probe screen recognition before race start, whenever digits vanish,
            # or periodically to catch sudden ads/connection popups.
            need_screen_probe = (
                not race_started
                or not has_live_progress
                or (elapsed - last_screen_probe_t) >= interrupt_check_interval_s
            )
            if need_screen_probe:
                last_screen_probe_t = elapsed
                screen = screen_classifier(context, frame)
                if screen is ScreenState.UNKNOWN and has_live_progress:
                    screen = ScreenState.RACE
            else:
                screen = ScreenState.RACE
            last_screen = screen

            if screen is ScreenState.RACE or has_live_progress:
                race_started = True
                last_hud_seen_t = now
                cmd = controller.step(
                    elapsed,
                    reading.progress_for_controller,
                    reading.hud_snapshot,
                    screen=ScreenState.RACE,
                )
                actuator.apply(cmd)
            elif screen is not ScreenState.UNKNOWN:
                # Advertisement, result, reward, rank change, or error popup ->
                # emit controller interrupt (releases drift) and hand back to Pipeline.
                cmd = controller.step(elapsed, reading.progress_for_controller, reading.hud_snapshot, screen=screen)
                actuator.apply(cmd)
                if screen in (
                    ScreenState.RESULT,
                    ScreenState.REWARD,
                    ScreenState.AD_OPPORTUNITY,
                    ScreenState.HALL_REWARD,
                    ScreenState.RANK_CHANGE,
                ):
                    stop_status = "finished_race"
                    stop_reason = f"screen:{screen.value}"
                else:
                    stop_status = "interrupt"
                    stop_reason = f"screen:{screen.value}"
                break
            else:
                # Unknown screen (loading or transition)
                actuator.release_all()
                if not race_started and elapsed >= start_timeout_s:
                    stop_status = "start_timeout"
                    stop_reason = "race_hud_not_detected"
                    break
                if race_started and (now - last_hud_seen_t) >= post_race_missing_s:
                    stop_status = "finished_race"
                    stop_reason = "hud_absent_after_race"
                    break

            if tick_interval_s > 0:
                step_cost = monotonic() - now
                remaining = tick_interval_s - step_cost
                if remaining > 0:
                    sleep(remaining)
    finally:
        actuator.release_all()

    stats = controller.summary_stats()
    return TDRaceRunSummary(
        status=stop_status,
        stop_reason=stop_reason,
        last_screen=last_screen.value,
        ticks=ticks,
        accepted_progress=stats["accepted_progress"],
        strategy_track=track_label,
        strategy_status=strategy_status,
        fired_actions=stats["fired_actions"],
        missed_actions=stats["missed_actions"],
        elapsed_s=monotonic() - t0,
        touch_counts=dict(actuator.touch_counts),
    )


def resolve_track_strategy_from_params(
    catalog: RaceStrategyCatalog,
    params: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Resolve an optional Strategy v2 track document from CustomAction params."""
    if not params:
        return None
    city = params.get("city")
    track = params.get("track")
    if not track:
        return None
    raw_statuses = params.get("allowed_statuses", DEFAULT_ALLOWED_LIVE_STATUSES)
    allowed = tuple(raw_statuses) if raw_statuses is not None else None
    return catalog.get(city, track, allowed_statuses=allowed)
