"""Stateful action scheduler for a multiplayer race."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping

from .td_action_trace import ActionTrace


class ScreenState(str, Enum):
    ADVERTISEMENT = "advertisement"
    CONNECTION_ERROR = "connection_error"
    SERVER_ERROR = "server_error"
    RESULT = "result"
    REWARD = "reward"
    AD_OPPORTUNITY = "ad_opportunity"
    RANK_CHANGE = "rank_change"
    HALL_REWARD = "hall_reward"
    RACE = "race"
    UNKNOWN = "unknown"


class ActionKind(str, Enum):
    CLOSE_AD = "close_ad"
    RETRY_CONNECTION = "retry_connection"
    CLOSE_SERVER_ERROR = "close_server_error"
    CONTINUE = "continue"
    SKIP_AD_OPPORTUNITY = "skip_ad_opportunity"
    NITRO_PAIR = "nitro_pair"
    TAP = "tap"
    WAIT = "wait"


@dataclass(frozen=True, slots=True)
class ScheduledAction:
    action_id: str
    kind: ActionKind
    pair_delay_ms: int = 750
    target: tuple[int, int] | None = None
    source: str = "strategy"


_INTERRUPTS = {
    ScreenState.ADVERTISEMENT: ActionKind.CLOSE_AD,
    ScreenState.CONNECTION_ERROR: ActionKind.RETRY_CONNECTION,
    ScreenState.SERVER_ERROR: ActionKind.CLOSE_SERVER_ERROR,
    ScreenState.RESULT: ActionKind.CONTINUE,
    ScreenState.REWARD: ActionKind.CONTINUE,
    ScreenState.AD_OPPORTUNITY: ActionKind.SKIP_AD_OPPORTUNITY,
    ScreenState.RANK_CHANGE: ActionKind.CONTINUE,
    ScreenState.HALL_REWARD: ActionKind.CONTINUE,
}


class RaceController:
    def __init__(
        self,
        actions: Iterable[dict[str, Any]] = (),
        *,
        fallback_interval_ms: int = 10_000,
        nitro_pair_delay_ms: int = 750,
    ) -> None:
        self.actions = list(actions)
        self.fallback_interval_ms = fallback_interval_ms
        self.nitro_pair_delay_ms = nitro_pair_delay_ms
        self._completed: set[str] = set()
        self._last_fallback_ms: int | None = None

    def reset(self) -> None:
        self._completed.clear()
        self._last_fallback_ms = None

    def next_action(
        self,
        screen: ScreenState,
        *,
        progress: int | None = None,
        elapsed_ms: int = 0,
    ) -> ScheduledAction:
        if screen in _INTERRUPTS:
            return ScheduledAction(
                action_id=f"interrupt:{screen.value}",
                kind=_INTERRUPTS[screen],
                source="interrupt",
            )
        if screen is not ScreenState.RACE:
            return ScheduledAction("wait:unknown", ActionKind.WAIT, source="guard")

        awaiting_progress = False
        for index, config in enumerate(self.actions):
            action_id = str(config.get("id", f"action-{index}"))
            if action_id in self._completed:
                continue
            condition = config.get("when", {})
            progress_due = "progress_gte" not in condition or (
                progress is not None and progress >= int(condition["progress_gte"])
            )
            time_due = "elapsed_ms_gte" not in condition or elapsed_ms >= int(condition["elapsed_ms_gte"])
            if not progress_due:
                # A missing progress reading is not the same as an unmet
                # threshold. Track it so the caller can tell "not yet" from
                # "no data", instead of silently losing the whole track plan.
                if progress is None and "progress_gte" in condition:
                    awaiting_progress = True
                continue
            if not time_due:
                continue

            kind = ActionKind(config["action"])
            target_value = config.get("target")
            target = tuple(target_value) if target_value is not None else None
            if config.get("once", True):
                self._completed.add(action_id)
            return ScheduledAction(
                action_id=action_id,
                kind=kind,
                pair_delay_ms=int(config.get("pair_delay_ms", self.nitro_pair_delay_ms)),
                target=target,
            )

        if awaiting_progress:
            # Do not fall through to the generic nitro fallback: a strategy
            # action is still pending on data we never received. Reporting the
            # stall keeps progress-gated plans visible to logs and callers.
            return ScheduledAction(
                "wait:progress-unavailable",
                ActionKind.WAIT,
                source="guard:no_progress",
            )

        if self._last_fallback_ms is None or elapsed_ms - self._last_fallback_ms >= self.fallback_interval_ms:
            self._last_fallback_ms = elapsed_ms
            return ScheduledAction(
                action_id=f"fallback:{elapsed_ms}",
                kind=ActionKind.NITRO_PAIR,
                pair_delay_ms=self.nitro_pair_delay_ms,
                source="fallback",
            )
        return ScheduledAction("wait:fallback-interval", ActionKind.WAIT, source="guard")


# ---------------------------------------------------------------------------
# Strategy Format v2 pure-stdlib runtime controller
# ---------------------------------------------------------------------------

TD_TOUCH_COORDS_720P: dict[str, tuple[int, int]] = {
    "brake_drift": (198, 545),
    "nitro": (1082, 545),
    "swipe_left_from": (760, 360),
    "swipe_left_to": (460, 360),
    "swipe_right_from": (520, 360),
    "swipe_right_to": (820, 360),
}


TD_ROUTE_ICON_PRIORITY: dict[str, int] = {
    "barrel_roll": 5,
    "flat_ramp": 4,
    "nitro_bottle": 3,
    "straight_arrow": 1,
    "left_arrow": 1,
    "right_arrow": 1,
    "unknown": 0,
}


@dataclass(frozen=True, slots=True)
class TDHudSnapshot:
    """Minimal HUD observation consumed by StrategyV2Controller (zero vision deps)."""

    nitro_fill: float = 0.0           # [0.0, 1.0]
    sw_ready: bool = False            # full bar + pink/magenta shockwave glow
    nitro_stage: str = "empty"        # empty / partial / sw_ready / yellow / orange / blue_perfect / purple_sw
    in_perfect_blue_zone: bool = False
    icon_count: int = 0               # visible TouchDrive route icon count (0..4)
    selected_icon_idx: int = -1       # currently highlighted route icon index (-1 when none)
    hud_alive: bool = True            # fast 3-way pixel HUD liveness flag
    minimap_valid: bool = False       # minimap player arrow detected
    minimap_tilt: float = 0.0         # signed arrow tilt score for curve detection
    minimap_sharp_road: bool = False  # lookahead sharp turn detected on minimap
    icon_kinds: tuple[str, ...] = ()  # per-slot classified TD icon kinds (e.g. barrel_roll, flat_ramp)


@dataclass
class TDControlCommand:
    """Discrete low-level TouchDrive command emitted for a single control tick."""

    interrupt: ActionKind | None = None
    route_cmd: str = "none"                  # "none" | "swipe_left" | "swipe_right" | "tap"
    route_target: tuple[int, int] | None = None
    drift_cmd: str = "release"               # "release" | "hold" | "double_tap_360" | "tap_cut"
    nitro_cmd: str = "none"                  # "none" | "tap_1" | "double_tap"
    reasons: list[str] = field(default_factory=list)
    source: str = "strategy_v2"


# (event, action id) -> required slots, zero-based goal, direction
_ROUTE_TARGETS = {
    (33, "center_left"): (3, 1, "swipe_left"),
    (38, "n74_furai_left_80"): (3, 0, "swipe_left"),
    (41, "n74_nanjing_left_30"): (3, 0, "swipe_left"),
    (335, "n74_leaps_right_27"): (3, 2, "swipe_right"),
    (335, "n74_leaps_left_89"): (2, 0, "swipe_left"),
    (379, "n74_long_right_59"): (3, 2, "swipe_right"),
    (520, "n74_icy_left_29"): (3, 0, "swipe_left"),
    (520, "n74_fenyr_left_31"): (3, 0, "swipe_left"),
    (608, "barrel2_lane_left_tight"): (4, 2, "swipe_left"),
    (1856, "x2b_right"): (3, 2, "swipe_right"),
}

# These short forks only support one move from the adjacent lane.
# Never repeat a swipe on a frozen highlight.
_SINGLE_SWIPE_ICONS = {
    "n74_furai_left_80": ("flat_ramp", "straight_arrow", "straight_arrow"),
    "n74_nanjing_left_30": ("flat_ramp", "straight_arrow", "flat_ramp"),
    "n74_leaps_right_27": ("nitro_bottle", "straight_arrow", "flat_ramp"),
    "n74_leaps_left_89": ("flat_ramp", "straight_arrow"),
    "n74_long_right_59": ("nitro_bottle", "straight_arrow", "nitro_bottle"),
    "n74_icy_left_29": ("flat_ramp", "straight_arrow", "nitro_bottle"),
    "n74_fenyr_left_31": ("flat_ramp", "straight_arrow", "nitro_bottle"),
}


def _valid_highlight(hud):
    return (hud.icon_count >= 2 and type(hud.selected_icon_idx) is int
            and 0 <= hud.selected_icon_idx < hud.icon_count
            and (not hud.icon_kinds or len(hud.icon_kinds) == hud.icon_count))


@dataclass(slots=True)
class _RouteCheck:
    direction: str
    issued: float
    deadline: int
    aid: str
    count: int
    goal: int
    origin: int
    kinds: tuple[str, ...]
    explicit_edge: bool
    retries: int = 2
    gap: bool = False
    tap: tuple[int, int] | None = None

    def active(self, now, progress):
        return progress <= self.deadline and self.issued <= now <= self.issued + .75

    def observe(self, now, progress, hud, fresh):
        if not self.active(now, progress):
            return "stop"
        if (hud.icon_count or self.direction == "tap") and hud.icon_count != self.count:
            return "stop"
        due = now >= self.issued + .28
        if not fresh or not _valid_highlight(hud):
            self.gap |= due
            return "wait"
        selected = hud.selected_icon_idx
        if self.direction == "tap":
            if self.gap or selected == self.goal or not hud.hud_alive:
                return "stop"
            if not due:
                return "wait"
            self.retries = 0
            return "retry"
        sign = -1 if self.direction == "swipe_left" else 1
        if (self.goal - selected) * sign <= 0 or (selected - self.origin) * sign < 0:
            return "stop"
        if not due:
            return "wait"
        kinds = tuple(hud.icon_kinds)
        if self.gap and not (self.explicit_edge and self.origin == 0 and selected == 1
                             and len(self.kinds) == len(kinds) == 3
                             and self.kinds[1] == kinds[1] not in ("unknown", "", None)):
            return "stop"
        if selected == self.origin and kinds != self.kinds:
            return "stop"
        self.issued, self.origin, self.kinds = now, selected, kinds
        self.gap = False
        self.retries -= 1
        return "retry"


@dataclass(slots=True)
class _LeftFork:
    index: int
    start: int
    end: int
    slots: int
    first: float | None = None
    last: float | None = None
    closed: bool = False
    already_left: bool = False

    @classmethod
    def bind(cls, doc, actions):
        if not doc or doc.get("city_asset") != "HIMALAYA_TRACK":
            return None
        window = {
            (19, "LANDSLIDE"): (57, 62, 3),
            (372, "CLIFFHANGER"): (58, 62, 3),
            (117, "THE LAND OF SNOW"): (91, 95, 3),
            (228, "CAVE HEAT"): (39, 43, 2),
        }.get((doc.get("event_id"), doc.get("en_route_name")))
        indices = [i for i, a in enumerate(actions) if a.get("id") == "target_left_fork"]
        if not window or len(indices) != 1:
            return None
        point = actions[indices[0]]
        if (point["action"] == "swipe_left" and
                (point["progress_gte"], point.get("not_after")) == window[:2]):
            return cls(indices[0], *window)
        return None

    def observe(self, now, hud, blocked):
        if self.closed:
            return None
        if blocked or (self.first is not None and
                       (now < self.last or now > self.last + .75 or now > self.first + 1.45)):
            self.closed = True
            return None
        kinds = hud.icon_kinds
        if not kinds or len(kinds) != hud.icon_count:
            return None
        matches = (len(kinds) == self.slots and
                   (kinds[1] == "barrel_roll" if self.slots == 3 else
                    tuple(kinds) == ("left_arrow", "right_arrow")))
        if not matches:
            self.closed = self.first is not None
            return None
        selected = hud.selected_icon_idx
        if type(selected) is not int or not 0 <= selected < self.slots:
            return None
        self.last = now
        if selected == 0:
            self.closed = True
            self.already_left = self.first is None
            return "already_left" if self.already_left else None
        if self.first is None:
            self.first = now
            # Only a start at the right of a three-way fork permits a second swipe.
            self.closed = selected != 2
            return "first"
        if selected == 1 and now >= self.first + .28:
            self.closed = True
            return "confirmed_middle"
        return None


_INDUSTRIAL_RAMP = "industrial_second_ramp"


@dataclass
class _IndustrialRamp:
    """The second right in industrialtour(59) belongs to a different fork."""
    after: float | None = None
    seen: float | None = None

    def observe(self, now: float, progress: int, kinds: tuple[str, ...], selected: int, valid: bool) -> bool:
        previous, self.seen = self.seen, None
        if (not valid or not 64 <= progress <= 66 or self.after is None or now < self.after
                or kinds != ("nitro_bottle", "straight_arrow", "flat_ramp")):
            return False
        if selected == 2:
            # Already on the right ramp. Never chase a later highlight.
            self.after = None
            return False
        if selected != 1:
            return False
        self.seen = now
        return previous is not None and 0 < now - previous <= .40


@dataclass
class _SerialDrift:
    """Opt-in for converted break2 actions. Never sleep in the HUD loop.

    A positive post_delay_ms reserves the brake/nitro channels from brake
    down through release, the script's pause and its exit input. Route actions
    keep their original windows. Older, unmarked strategies use the old path.
    """
    index: int
    kind: str
    delay_ms: int
    due: float | None = None
    busy_until: float | None = None

    # A marked adjacent swipe at the release threshold may also carry
    # a dwell. Keep the swipe in its authored window, then send the exit.
    route_delay_ms: int = 0
    route_start: int = 0
    route_seen: float | None = None

    @classmethod
    def start(cls, index: int, actions: list[dict[str, Any]]) -> _SerialDrift:
        action = actions[index]
        seq = cls(index, action.get("exit_nitro", "none"), action["post_delay_ms"])
        if index + 1 < len(actions):
            route = actions[index + 1]
            if (route["action"] in ("swipe_left", "swipe_right")
                    and route["progress_gte"] == action.get("until_progress_gte")):
                seq.route_delay_ms = route.get("post_delay_ms", 0)
                seq.route_start = route["progress_gte"]
        return seq

    def route_sent(self, index: int, now: float) -> None:
        if self.route_delay_ms and index == self.index + 1:
            if self.due is None:
                # Late start at the route threshold, still wait for brake up.
                self.delay_ms += self.route_delay_ms
            else:
                self.due = max(self.due, now) + self.route_delay_ms / 1000.0
            self.route_delay_ms = 0

    def release(self, now: float) -> None:
        self.due = now + self.delay_ms / 1000.0

    def advance(self, now: float, progress: int, fresh: bool) -> str:
        if self.due is None or now + 1e-9 < self.due:
            return "waiting"
        if self.route_delay_ms:
            # The lane gate can arrive several seconds after a timed
            # release on a slow car. Only start the icon timeout at its gate.
            if progress < self.route_start:
                return "waiting"
            if self.route_seen is None:
                self.route_seen = now
            return "expired" if now - self.route_seen > 0.850 else "waiting"
        if self.busy_until is not None:
            return "done" if now + 1e-9 >= self.busy_until else "waiting"
        if self.kind == "none":
            return "done"
        # Do not replay an old exit on a later corner after a HUD gap.
        if now - self.due > 0.850:
            return "expired"
        if not fresh:
            return "waiting"
        # Original nitro1/2 occupy 180/360 ms. A blue second tap is
        # handled by the existing visual lock, not by another action here.
        self.busy_until = now + (0.180 if self.kind == "yellow" else 0.360)
        return "emit"


@dataclass
class _AdaptiveTD:
    start: tuple[float, int] | None = None
    waits: dict[int, float] = field(default_factory=dict)
    tracking: bool = False
    route_p: int = -100
    seen: bool = False
    kind: str = ""
    air_until: float = -1
    charge_until: float = -1
    charge_index: int | None = None

    def observe(self, now, p, hud, score):
        # Average accepted progress to smooth 1% HUD quantization.
        if self.start is None or self.start[1] == p == 0:
            self.start = now, p
        t0, p0 = self.start
        self.icons(hud, p)
        return (type(score) is int and score < 3600) or (now - t0 >= .8 and p - p0 < 2.6 * (now - t0))

    def icons(self, hud, p):
        if not self.tracking:
            return
        if self.seen and not hud.icon_count:
            self.tracking = False
        elif hud.icon_count:
            self.seen, self.route_p = True, p
            if _valid_highlight(hud) and hud.icon_kinds:
                self.kind = hud.icon_kinds[hud.selected_icon_idx]

    def wait(self, idx, now, p, pt, end, hud):
        if idx not in self.waits:
            self.waits[idx] = now
            self.tracking, self.route_p, self.seen, self.kind = True, pt["progress_gte"], False, ""
            self.icons(hud, p)
        return not hud.icon_count and p < end and now < self.waits[idx] + 1.3

    def flat(self, point, hud):
        # A fork can veto only its next jump. Unknown highlights are not evidence of a flat road.
        recent = point["progress_gte"] - self.route_p <= 6
        self.tracking, self.route_p = False, -100
        non_ramp = self.kind not in ("", "unknown", "flat_ramp", "barrel_roll")
        return recent and not hud.icon_count and (not self.seen or non_ramp)


class StrategyV2Controller:
    """Stateful progress%-driven Strategy v2 controller + nitro-bar micro-rules.

    Accepts a validated ``TrackStrategyV2`` dict (or ``None`` for safe fallback
    only), enforces ``ScreenState`` interrupt priority and monotonic progress
    guards, and emits hardware-independent ``TDControlCommand`` ticks.
    """

    def __init__(
        self,
        strategy_doc: Mapping[str, Any] | None = None,
        *,
        adaptive_td: bool = False,
        car_score: int | None = None,
        wait_for_icons: bool = False,
        max_progress_jump: int = 25,
        enable_aerial_guard: bool = False,
        late_drift_guard: bool = False,
        low_fill_drift_guard: bool = False,
        drift_deadline_guard: bool = False,
        smart_drive_fallback: bool = False,
    ) -> None:
        from .race_strategy_schema import NitroPolicyV2, validate_track_strategy_v2

        self.doc: dict[str, Any] | None = None
        if strategy_doc is not None:
            doc_dict = dict(strategy_doc)
            validate_track_strategy_v2(doc_dict)
            self.doc = doc_dict
            self.policy = NitroPolicyV2.from_dict(doc_dict.get("nitro_policy"))
            self.actions: list[dict[str, Any]] = list(doc_dict.get("actions", []))
        else:
            self.policy = NitroPolicyV2()
            self.actions = []

        self.adaptive_td, self.car_score = adaptive_td, car_score
        self.wait_for_icons = bool(wait_for_icons)
        self.max_progress_jump = int(max_progress_jump)
        self.enable_aerial_guard = bool(enable_aerial_guard)
        self.late_drift_guard = late_drift_guard
        self.low_fill_drift_guard = low_fill_drift_guard
        self.drift_deadline_guard = drift_deadline_guard
        self.smart_drive_fallback = bool(smart_drive_fallback)
        self.reset()

    def reset(self) -> None:
        self._adaptive = _AdaptiveTD() if self.adaptive_td else None
        self._done_idx: set[int] = set()
        self._left_fork = _LeftFork.bind(self.doc, self.actions)
        self._missed_idx: set[int] = set()
        self.accepted_progress: int = 0
        self.has_accepted_progress: bool = False
        self.drift_active: bool = False
        self.drift_candidates: list[dict[str, Any]] = []
        self._exit_only: tuple[int, float, float, str, int] | None = None
        self._drift_skips = 0
        self._drift_start_p = 0
        self._drift_last_t: float | None = None
        self._drift_start_t: float = -1.0
        self._drift_until_p: int | None = None
        self._drift_deadline_s: float = -1.0
        self._drift_exit_nitro: str = "none"
        self._serial_drift: _SerialDrift | None = None
        self._industrial_ramp = _IndustrialRamp() if (
            self.doc and self.doc.get("event_id") == 2232
            and any(a.get("id") == _INDUSTRIAL_RAMP for a in self.actions)
        ) else None
        self._pending_nitro: list[tuple[float, str, str, int]] = []
        self._drift_index: int | None = None
        self.trace = ActionTrace()
        self._blue_visual_t = self._blue_fallback_t = self._blue_expire_t = -1.0
        self._last_nitro_t: float = -10.0
        self._verify_route: _RouteCheck | None = None
        event = self.doc.get("event_id") if self.doc else None
        self._targets = {i: target for i, action in enumerate(self.actions)
                         if (target := _ROUTE_TARGETS.get((event, action.get("id"))))}
        self._route_skips: dict[str, int] = {}
        # Aerial ramp guard & visual smart-drive fallback state
        self.smart_drive_takeover_active: bool = False
        self._prev_had_icons: bool = False
        self._pending_ramp_kind: str = ""
        self._drift_lock_until_t: float = -1.0
        self._aerial_nitro_until_t: float = -1.0
        self._smart_curve_streak = self._smart_straight_streak = 0
        self._smart_drift_active: bool = False
        self._last_smart_swipe_t: float = -10.0
        self._route_candidate = None
        self._route_candidate_t = -10.0
        self._route_lock = None
        self._route_missing_since = None
        self._last_smart_direction = 0
        self.events_log: list[dict[str, Any]] = []

    def activate_smart_drive_takeover(self) -> None:
        """Switch into visual smart-drive takeover (e.g., when race progress stalls)."""
        if self._serial_drift is not None:
            self._serial_drift = None
            self.drift_active = False
            self._drift_exit_nitro = "none"
            self._blue_expire_t = -1.0
        self.smart_drive_takeover_active = True
        self.enable_aerial_guard = True

    @property
    def has_target_fork(self) -> bool:
        return self._left_fork is not None

    @property
    def needs_route_icons(self) -> bool:
        return self.has_target_fork or bool(self._targets) or self._industrial_ramp is not None

    @property
    def needs_four_slots(self) -> bool:
        return any(target[0] == 4 for target in self._targets.values())

    def note_route_gap(self, now: float) -> None:
        """A skipped HUD tick cannot authorize a retry on the next group."""
        self._drift_last_t = None
        if self._industrial_ramp is not None:
            self._industrial_ramp.seen = None
        check = self._verify_route
        if check is not None and (check.tap or now >= check.issued + .28):
            check.gap = True

    def _emit_nitro_kind(
        self,
        nkind: str,
        hud: TDHudSnapshot,
        t_s: float,
        cmd: TDControlCommand,
        reason: str,
        *,
        blue_fallback_ms: int = 480,
        require_sw: bool = False,
        index: int | None = None,
    ) -> None:
        if nkind == "none":
            return
        if nkind in ("yellow", "orange"):
            cmd.nitro_cmd = "tap_1" if nkind == "yellow" else "double_tap"
            self._last_nitro_t = t_s
            cmd.reasons.append(reason)
        elif nkind == "sw":
            if hud.sw_ready or not require_sw:
                cmd.nitro_cmd = "double_tap"
                self._last_nitro_t = t_s
                cmd.reasons.append(reason if hud.sw_ready else f"{reason}_orange_fallback")
            else:
                self.trace.skip(index, "sw_not_ready")
                return
        elif nkind == "blue":
            if hud.nitro_stage in ("blue_perfect", "purple_sw"):
                self.trace.skip(index, "blue_already_active" if hud.nitro_stage == "blue_perfect" else "blue_during_sw")
                return
            delay = self.actions[index].get("pair_delay_ms", 0) if index is not None else 0
            cmd.nitro_cmd = "tap_1"
            self._last_nitro_t = t_s
            if hud.in_perfect_blue_zone and not delay:
                self._blue_expire_t = -1.0
                cmd.reasons.append(f"{reason}_instant")
            else:
                self._blue_visual_t = t_s + (delay or 160) / 1000.0
                self._blue_fallback_t = t_s + (delay or blue_fallback_ms) / 1000.0
                self._blue_expire_t = self._blue_fallback_t + .24 if delay else t_s + 1.25
                cmd.reasons.append(f"{reason}_arm")
        self.trace.write(index, "nitro", cmd.nitro_cmd)

    def _guard_brake(self, t_s: float) -> str:
        # A lost progress sample must not extend an explicitly timed brake.
        if self.drift_active and self._serial_drift is not None and t_s >= self._drift_deadline_s:
            self.drift_active = False
            self._drift_exit_nitro = "none"
            self._serial_drift.release(t_s)
        return "hold" if self.drift_active else "release"

    def _smart_route(self, t_s, hud, cmd):
        """Debounce the highlighted slot and hold one destination per fork."""
        n, cur, kinds = hud.icon_count, hud.selected_icon_idx, hud.icon_kinds
        if n < 2:
            self._route_candidate = None
            if self._route_missing_since is None:
                self._route_missing_since = t_s
            elif t_s - self._route_missing_since >= 0.22:
                self._route_lock = None
            return
        self._route_missing_since = None
        if (n not in (2, 3) or len(kinds) != n or not 0 <= cur < n or
                cmd.route_cmd != "none" or t_s < self._drift_lock_until_t):
            self._route_candidate = None
            return
        priorities = [TD_ROUTE_ICON_PRIORITY.get(k, 0) for k in kinds]
        top = max(priorities)
        if top < 3 or priorities[cur] == top:
            self._route_candidate = None
            if self._route_lock and cur == self._route_lock[1]:
                self._route_lock = (n, cur, cur)
            return
        best = min((i for i, score in enumerate(priorities) if score == top), key=lambda i: abs(i-cur))
        direction = 1 if best > cur else -1
        if self._route_lock is not None:
            count, goal, origin = self._route_lock
            # A three-slot fork may need a second step. No retry on stale
            # selection, flicker, a changed icon count or a different target.
            if count != n or best != goal or abs(goal-origin) != 2 or cur != 1:
                self._route_candidate = None
                return
        candidate = (n, cur, best, kinds[best])
        stable = self._route_candidate == candidate and 0 < t_s - self._route_candidate_t <= .65
        self._route_candidate, self._route_candidate_t = candidate, t_s
        wait = 1.6 if direction == -self._last_smart_direction else .30
        if not stable or t_s - self._last_smart_swipe_t < wait:
            return
        self._last_smart_swipe_t, self._last_smart_direction = t_s, direction
        self._route_lock = (n, best, cur)
        self._route_candidate = None
        side = "right" if direction > 0 else "left"
        cmd.route_cmd = "swipe_" + side
        cmd.reasons.append(f"smart_icon_{side}:{kinds[best]}")

    def step(
        self,
        t_s: float,
        progress: int | None,
        hud: TDHudSnapshot | None = None,
        *,
        screen: ScreenState = ScreenState.RACE,
        tick: int | None = None,
        progress_accepted_now: bool = True,
        route_retry_pending: bool = False,
    ) -> TDControlCommand:
        """Advance one tick with screen interrupts taking precedence over strategy actions."""
        from .race_strategy_schema import (
            DEFAULT_BLUE_FALLBACK_MS, DEFAULT_MAX_DRIFT_MS, DEFAULT_NOT_AFTER_MARGIN,
            DEFAULT_PAIR_DELAY_MS, DEFAULT_POST_360_DELAY_MS, TDActionKind,
            action_window_status, progress_in_ranges, progress_is_acceptable,
        )
        self.trace.begin(tick)
        if screen is not ScreenState.RACE:
            if self._industrial_ramp is not None:
                self._industrial_ramp = _IndustrialRamp()
            self._serial_drift = self._exit_only = self._verify_route = None
            self._blue_expire_t = -1.0
            self.drift_active = False
            if screen in _INTERRUPTS:
                return TDControlCommand(interrupt=_INTERRUPTS[screen], source="interrupt",
                                        reasons=[f"interrupt:{screen.value}"])
            return TDControlCommand(interrupt=ActionKind.WAIT, reasons=["guard:non_race_screen"], source="guard")

        hud_state = hud if hud is not None else TDHudSnapshot()
        smart_mode = (self.doc is None and self.smart_drive_fallback) or self.smart_drive_takeover_active
        if progress is None:
            if self.actions and not smart_mode:
                self.note_route_gap(t_s)
                return TDControlCommand(drift_cmd=self._guard_brake(t_s), reasons=["guard:no_progress"],
                                        source="guard:no_progress")
            cur_progress = self.accepted_progress
        elif not progress_is_acceptable(self.accepted_progress, progress, max_jump=self.max_progress_jump):
            self.note_route_gap(t_s)
            return TDControlCommand(drift_cmd=self._guard_brake(t_s), source="guard:jump_rejected",
                                    reasons=[f"guard:progress_rejected:{self.accepted_progress}->{progress}"])
        else:
            self.accepted_progress = cur_progress = progress
            self.has_accepted_progress = True

        source = "strategy_v2" if self.doc is not None else "smart_drive" if smart_mode else "fallback"
        cmd = TDControlCommand(source="smart_drive_takeover" if self.smart_drive_takeover_active else source)
        adaptive = self._adaptive if not smart_mode else None
        slow = adaptive and adaptive.observe(t_s, cur_progress, hud_state, self.car_score)
        airborne = adaptive and t_s < adaptive.air_until
        burning = hud_state.nitro_stage in ("purple_sw", "orange")
        # Reserve the input window before dispatch, regardless of action order.
        # A double tap would delay the swipe and invalidate a pending TD retry.
        sw_reserved = hud_state.sw_ready and (
            route_retry_pending or (self._verify_route is not None and self._verify_route.active(t_s, cur_progress))
            or (self._left_fork is not None and not self._left_fork.closed
                and self._left_fork.start <= cur_progress <= self._left_fork.end)
            or any(i not in self._done_idx and i not in self._missed_idx
                   and a["action"] in ("swipe_left", "swipe_right", "tap", "hold_drift", "double_tap_360", "nitro_cut")
                   and not (airborne and a["action"] == "nitro_cut" and a.get("id", "").startswith("air_cut_p"))
                   and action_window_status(a, cur_progress) == "due"
                   for i, a in enumerate(self.actions))
        )

        # 0. Aerial ramp guard: detect selected ramp/barrel launch -> stop drift & burst aerial nitro
        if self.enable_aerial_guard or smart_mode:
            if hud_state.icon_count >= 2 and hud_state.icon_kinds:
                self._prev_had_icons = True
                sel_i = hud_state.selected_icon_idx
                if 0 <= sel_i < len(hud_state.icon_kinds):
                    sel_kind = hud_state.icon_kinds[sel_i]
                    self._pending_ramp_kind = sel_kind if sel_kind in ("barrel_roll", "flat_ramp") else ""
            elif self._prev_had_icons:
                self._prev_had_icons = False
                if self._pending_ramp_kind:
                    is_barrel = self._pending_ramp_kind == "barrel_roll"
                    self._pending_ramp_kind = ""
                    if self.drift_active or self._smart_drift_active:
                        cmd.reasons.append("aerial_release_drift")
                    self._drift_lock_until_t = t_s + (3.0 if is_barrel else 2.6)
                    self._aerial_nitro_until_t = t_s + (2.8 if is_barrel else 2.4)
                    self._smart_curve_streak = self._smart_straight_streak = 0
                    cmd.reasons.append("aerial_barrel_launch" if is_barrel else "aerial_ramp_launch")

            if t_s < self._aerial_nitro_until_t:
                if self._serial_drift is not None:
                    self._serial_drift = None
                    self._blue_expire_t = -1.0
                self.drift_active = self._smart_drift_active = False
                if (
                    cmd.nitro_cmd == "none"
                    and not sw_reserved
                    and not (smart_mode and hud_state.sw_ready and hud_state.icon_count >= 2)
                    and not burning and not (adaptive and (t_s <= adaptive.charge_until or
                        (hud_state.nitro_fill < .12 and not hud_state.sw_ready)))
                    and (t_s - self._last_nitro_t) >= 0.32
                ):
                    cmd.nitro_cmd = "double_tap"
                    self._last_nitro_t = t_s
                    self._blue_expire_t = -1.0
                    cmd.reasons.append("aerial_nitro_burst")

        # Observe in shadow mode unless a specific experiment was requested.
        valid = (not smart_mode and progress_accepted_now and progress is not None
                 and hud is not None and hud_state.hud_alive and t_s >= self._drift_lock_until_t)
        held = self._drift_index if self.drift_active else None
        previous = self._drift_last_t
        self._drift_last_t = t_s if valid else None

        # A skipped brake still owns its scheduled exit spray.
        if self._exit_only is not None:
            end_p, start, deadline, spray, origin = self._exit_only
            if smart_mode or t_s < self._drift_lock_until_t or (not valid and t_s >= deadline):
                self._exit_only = None
            elif valid and (cur_progress >= end_p or t_s >= deadline):
                self._exit_only = None
                if spray == "sw" and sw_reserved:
                    self.trace.skip(origin, "sw_yield")
                else:
                    self._emit_nitro_kind(spray, hud_state, t_s, cmd, f"exit_{spray}", index=origin)

        # 1. A full bar never ends a planned drift.
        if self.drift_active:
            p_done = self._drift_until_p is not None and cur_progress >= self._drift_until_p
            t_done = t_s >= self._drift_deadline_s
            early = False
            remaining = self._drift_deadline_s - t_s
            duration = self._drift_deadline_s - self._drift_start_t
            if (valid and not (p_done or t_done) and previous is not None
                    and held is not None and self._serial_drift is None and self._drift_exit_nitro == "sw"
                    and self._drift_until_p is not None and cur_progress > self._drift_start_p
                    and .300 - 1e-9 <= t_s - previous <= .850 + 1e-9
                    and 0 < remaining <= min(.100, duration * .05) + 1e-9
                    and not self._pending_nitro and self._blue_expire_t < 0
                    and not any(i not in self._done_idx and i not in self._missed_idx
                                and action["progress_gte"] <= self._drift_until_p
                                for i, action in enumerate(self.actions))):
                early = self.drift_deadline_guard
                self.drift_candidates.append(dict(kind="near_deadline", tick=tick, idx=held,
                                                  id=self.actions[held].get("id", f"a{held}"),
                                                  p=cur_progress, remaining_ms=round(remaining * 1000),
                                                  applied=early))
            if p_done or t_done or early:
                self.drift_active = False
                cmd.drift_cmd = "release"
                why = "drift_release_progress" if p_done else "drift_release_timeout"
                cmd.reasons.append("drift_release_near_deadline" if early else why)
                if self._serial_drift is not None:
                    self._serial_drift.release(t_s)
                elif self._drift_exit_nitro == "sw" and sw_reserved:
                    self.trace.skip(self._drift_index, "sw_yield")
                elif self._drift_exit_nitro != "none":
                    self._emit_nitro_kind(
                        self._drift_exit_nitro, hud_state, t_s, cmd, f"exit_{self._drift_exit_nitro}",
                        index=self._drift_index,
                    )
                self._drift_exit_nitro = "none"
            else:
                cmd.drift_cmd = "hold"

        sequence = self._serial_drift
        if sequence is not None:
            state = sequence.advance(t_s, cur_progress, progress_accepted_now and hud_state.hud_alive)
            if state == "emit" and sequence.kind == "sw" and sw_reserved:
                self.trace.skip(sequence.index, "sw_yield")
                self._serial_drift = None
            elif state == "emit":
                self._emit_nitro_kind(sequence.kind, hud_state, t_s, cmd, f"exit_{sequence.kind}", index=sequence.index)
                if (self._industrial_ramp is not None and sequence.kind == "orange"
                        and self.actions[sequence.index].get("id") == "mp_13_drift_p59"):
                    # Complete the reference double (360 ms), then its 1 s pause.
                    self._industrial_ramp.after = t_s + 1.360
            elif state in ("expired", "done"):
                if state == "expired":
                    cmd.reasons.append("drift_exit_expired")
                    self.trace.skip(sequence.index, "drift_exit_expired")
                self._serial_drift = None

        # 2. Fire scheduled delayed nitro commands (post-360 nitro or nitro_pair 2nd tap)
        remaining_pending = []
        for due_t, nkind, reason, origin in self._pending_nitro:
            if t_s >= due_t:
                if adaptive and nkind in ("orange", "none") and self.actions[origin]["action"] == "double_tap_360":
                    if hud_state.nitro_fill < .12 and not hud_state.sw_ready:
                        adaptive.charge_index, adaptive.charge_until = origin, due_t + 1.6
                        continue
                    if burning or nkind == "none":
                        continue
                if nkind == "sw" and sw_reserved:
                    self.trace.skip(origin, "sw_yield")
                elif self._serial_drift is None and not self.drift_active and cmd.nitro_cmd == "none":
                    self._emit_nitro_kind(nkind, hud_state, t_s, cmd, reason, index=origin)
                else:
                    self.trace.skip(origin, "deferred_drift" if self.drift_active else "deferred_busy")
            else:
                remaining_pending.append((due_t, nkind, reason, origin))
        self._pending_nitro = remaining_pending
        if adaptive and adaptive.charge_index is not None and t_s <= adaptive.charge_until:
            if (not burning and not self.drift_active and not self._serial_drift and cmd.nitro_cmd == "none"
                    and (hud_state.nitro_fill >= .15 or hud_state.sw_ready)):
                self._emit_nitro_kind("orange", hud_state, t_s, cmd, "aerial_360_refill", index=adaptive.charge_index)
                adaptive.charge_index = None

        # 3. Dispatch due Strategy v2 progress_gte actions
        starting_serial_drift = False
        dispatched = False
        for idx, pt in enumerate(self.actions):
            if idx in self._done_idx or idx in self._missed_idx:
                continue
            status = action_window_status(pt, cur_progress)
            if status == "pending":
                continue
            if status == "missed":
                self._missed_idx.add(idx)
                self.events_log.append(dict(t_s=round(t_s, 3), p=cur_progress, idx=idx,
                                            status="missed", action=pt["action"]))
                continue

            act = pt["action"]
            if act == "nitro_sw" and (sw_reserved or self.drift_active):
                # Try again only inside the authored progress window.
                continue
            # Leave deferred actions unconsumed. The original not_after
            # check above still expires them, even during a long brake.
            if (self._serial_drift is not None or starting_serial_drift) and act not in ("swipe_left", "swipe_right", "tap"):
                continue
            serial_ms = pt.get("post_delay_ms", 0) if act == "hold_drift" else 0
            if (serial_ms and t_s >= self._drift_lock_until_t
                    and (cmd.route_cmd != "none" or cmd.nitro_cmd != "none" or t_s - self._last_nitro_t < .180)):
                # An earlier swipe in the same source block must be sent
                # before brake down. The actuator applies brake before route.
                starting_serial_drift = True
                continue
            aid = pt.get("id", f"a{idx}")
            if aid == "target_left_fork":
                continue
            not_after_p = int(pt.get("not_after", min(100, int(pt["progress_gte"]) + DEFAULT_NOT_AFTER_MARGIN)))

            swipe = act in ("swipe_left", "swipe_right")
            if adaptive:
                if swipe or (act == "tap" and 480 <= pt["target"][0] <= 800 and 70 <= pt["target"][1] <= 190):
                    if adaptive.wait(idx, t_s, cur_progress, pt, not_after_p, hud_state):
                        continue
                if act == "double_tap_360":
                    if slow and cur_progress < min(pt["progress_gte"] + 1, not_after_p):
                        continue
                    if adaptive.flat(pt, hud_state):
                        self._done_idx.add(idx)
                        self.trace.skip(idx, "flat_360")
                        self._emit_nitro_kind("yellow", hud_state, t_s, cmd, f"{aid}:flat_nitro", index=idx)
                        continue
                if t_s < adaptive.air_until and act == "nitro_cut" and aid.startswith("air_cut_p"):
                    self._done_idx.add(idx)
                    self.trace.skip(idx, "aerial_lock")
                    self._drift_skips += 1
                    cmd.reasons.append(f"{aid}:aerial_lock")
                    continue
            target = self._targets.get(idx)
            check = None
            if aid == _INDUSTRIAL_RAMP:
                # Exactly one adjacent swipe. A frozen highlight is not a retry cue.
                if self._industrial_ramp is None or not self._industrial_ramp.observe(
                    t_s, cur_progress, tuple(hud_state.icon_kinds), hud_state.selected_icon_idx,
                    valid and hud_state.icon_count == 3 and act == "swipe_right" and not self.drift_active
                    and cmd.route_cmd == "none",
                ):
                    continue
            elif swipe and (target or (self.wait_for_icons and (not adaptive or hud_state.icon_count))):
                if smart_mode or not progress_accepted_now or not _valid_highlight(hud_state):
                    continue
                count, origin = hud_state.icon_count, hud_state.selected_icon_idx
                sign = -1 if act == "swipe_left" else 1
                if target:
                    expected, goal, direction = target
                    if count != expected or act != direction:
                        continue
                    icons = _SINGLE_SWIPE_ICONS.get(aid)
                    if icons and (not valid or not hud_state.hud_alive or self.drift_active
                                  or cmd.route_cmd != "none" or abs(goal - origin) > 1
                                  or tuple(hud_state.icon_kinds) != icons):
                        continue
                    if (goal - origin) * sign <= 0:
                        reason = "route_already_reached" if origin == goal else "route_past_goal"
                        self._route_skips[reason] = self._route_skips.get(reason, 0) + 1
                        self._done_idx.add(idx)
                        self._verify_route = None
                        self.trace.skip(idx, reason)
                        cmd.reasons.append(f"{aid}:{reason}")
                        self.events_log.append(dict(t_s=round(t_s, 3), p=cur_progress, idx=idx,
                                                    id=aid, action=act, status=reason))
                        continue
                else:
                    goal = min(count - 1, max(0, origin + sign))
                if not (target and aid in _SINGLE_SWIPE_ICONS):
                    check = _RouteCheck(act, t_s, not_after_p, aid, count, goal, origin,
                                        tuple(hud_state.icon_kinds), bool(target and sign == 1))

            if pt.get("once", True):
                self._done_idx.add(idx)
                candidate = None
                if valid and not self._pending_nitro and cmd.nitro_cmd == "none":
                    unlock = t_s - self._drift_lock_until_t
                    if (act == "hold_drift" and held is None and not self.drift_active
                            and self._drift_lock_until_t >= 0 and unlock <= .200 + 1e-9
                            and cur_progress > pt["progress_gte"] and pt.get("until_progress_gte") is not None):
                        gap = pt["until_progress_gte"] - cur_progress
                        if gap in (0, 1):
                            candidate = dict(kind="late_drift", unlock_ms=round(unlock * 1000),
                                             gap=gap, applied=self.late_drift_guard and gap == 1)
                    elif (act in ("nitro_yellow", "nitro_orange") and held is not None
                          and held == self._drift_index and self.drift_active and cmd.drift_cmd == "hold"
                          and not hud_state.sw_ready and 0 <= hud_state.nitro_fill < .05):
                        candidate = dict(kind="low_fill", fill=hud_state.nitro_fill,
                                         applied=self.low_fill_drift_guard)
                # Preserve combinations regardless of action ordering, including
                # a later swipe that is still waiting for its HUD observation.
                if candidate and not dispatched and not any(
                    j != idx and j not in self._done_idx and j not in self._missed_idx
                    and action_window_status(other, cur_progress) == "due"
                    for j, other in enumerate(self.actions)
                ):
                    candidate.update(tick=tick, idx=idx, id=aid, p=cur_progress)
                    self.drift_candidates.append(candidate)
                    if candidate["applied"]:
                        reason = candidate["kind"]
                        if reason == "late_drift":
                            duration_ms = int(pt.get("max_duration_ms", DEFAULT_MAX_DRIFT_MS))
                            self._exit_only = (pt["until_progress_gte"], t_s, t_s + duration_ms / 1000,
                                               pt.get("exit_nitro", "none"), idx)
                        self._drift_skips += 1
                        self.trace.skip(idx, reason)
                        cmd.reasons.append(f"{aid}:skip_{reason}")
                        self.events_log.append(dict(t_s=round(t_s, 3), p=cur_progress, idx=idx,
                                                    id=aid, action=act, status=reason))
                        continue
            dispatched = True
            self.events_log.append(dict(t_s=round(t_s, 3), p=cur_progress, idx=idx, id=aid, status="fired", action=act))

            if swipe:
                self.trace.write(idx, "route", act)
                cmd.route_cmd = act
                if self._serial_drift is not None:
                    self._serial_drift.route_sent(idx, t_s)
                cmd.reasons.append(f"{aid}:{act}")
                self._verify_route = check
            elif act == TDActionKind.TAP.value:
                self._verify_route = None
                cmd.route_cmd = "tap"
                cmd.route_target = (int(pt["target"][0]), int(pt["target"][1]))
                if adaptive and idx in adaptive.waits and hud_state.icon_count == 3:
                    goal = min(range(3), key=lambda i: abs(563 + 77*i - cmd.route_target[0]))
                    self._verify_route = _RouteCheck("tap", t_s, not_after_p, aid, 3, goal,
                                                     hud_state.selected_icon_idx, (), False, tap=cmd.route_target)
                self.trace.write(idx, "route", cmd.route_target)
                cmd.reasons.append(f"{aid}:tap@{cmd.route_target}")
            elif act == TDActionKind.HOLD_DRIFT.value:
                if t_s < self._drift_lock_until_t:
                    cmd.reasons.append(f"{aid}:hold_drift_suppressed_aerial")
                    self.trace.skip(idx, "aerial_lock")
                else:
                    if self.drift_active and self._drift_index is not None and cmd.drift_cmd == "hold":
                        self.trace.skip(idx, "drift_extended")
                    self._exit_only = None
                    self._drift_start_p = cur_progress
                    self._drift_index = idx
                    self.trace.write(idx, "brake", "hold")
                    self.drift_active = True
                    self._drift_start_t = t_s
                    self._drift_until_p = pt.get("until_progress_gte")
                    max_ms = int(pt.get("max_duration_ms", DEFAULT_MAX_DRIFT_MS))
                    self._drift_deadline_s = t_s + max_ms / 1000.0
                    self._drift_exit_nitro = str(pt.get("exit_nitro", "none"))
                    if serial_ms:
                        self._smart_drift_active = False
                        self._serial_drift = _SerialDrift.start(idx, self.actions)
                    self._blue_expire_t = -1.0
                    cmd.drift_cmd = "hold"
                    cmd.reasons.append(f"{aid}:hold_drift")
            elif act == TDActionKind.DOUBLE_TAP_360.value:
                self.drift_active = False
                self._blue_expire_t = -1.0
                self.trace.write(idx, "brake", "double_tap_360")
                self._exit_only = None
                cmd.drift_cmd = "double_tap_360"
                cmd.reasons.append(f"{aid}:360")
                post_n = str(pt.get("post_nitro", "none"))
                if adaptive:
                    adaptive.air_until = t_s + 1.3 if slow else -1
                    adaptive.charge_index, adaptive.charge_until = None, -1
                if post_n != "none" or adaptive:
                    delay_ms = int(pt.get("post_delay_ms", DEFAULT_POST_360_DELAY_MS))
                    self._pending_nitro.append((t_s + delay_ms / 1000.0, post_n, f"{aid}:post_{post_n}", idx))
            elif act in ("nitro_yellow", "nitro_blue", "nitro_orange", "nitro_sw"):
                self._emit_nitro_kind(act.removeprefix("nitro_"), hud_state, t_s, cmd, f"{aid}:{act}", index=idx,
                                      blue_fallback_ms=int(pt.get("blue_fallback_ms", DEFAULT_BLUE_FALLBACK_MS)),
                                      require_sw=bool(pt.get("require_sw", False)))
            elif act == TDActionKind.NITRO_CUT.value:
                self.drift_active = False
                self._blue_expire_t = -1.0
                self.trace.write(idx, "brake", "tap_cut")
                self._exit_only = None
                cmd.drift_cmd = "tap_cut"
                cmd.reasons.append(f"{aid}:nitro_cut")
            elif act == TDActionKind.NITRO_PAIR.value:
                self._emit_nitro_kind("yellow", hud_state, t_s, cmd, f"{aid}:nitro_pair_1", index=idx)
                p_ms = int(pt.get("pair_delay_ms", DEFAULT_PAIR_DELAY_MS))
                self._pending_nitro.append((t_s + p_ms / 1000.0, "yellow", f"{aid}:nitro_pair_2", idx))

        fork = self._left_fork
        if fork is not None and fork.start <= cur_progress <= fork.end:
            self._verify_route = None
            decision = None
            if progress_accepted_now:
                decision = fork.observe(t_s, hud_state, smart_mode or cmd.route_cmd not in ("none", "swipe_left"))
            if decision:
                reason = f"target_left_fork:{decision}"
                cmd.reasons.append(reason)
                if decision != "already_left":
                    cmd.route_cmd = "swipe_left"
                    self.trace.write(fork.index, "route", cmd.route_cmd)
                else:
                    self.trace.skip(fork.index, reason)
                self._done_idx.add(fork.index)
                self.events_log.append(dict(t_s=round(t_s, 3), p=cur_progress, idx=fork.index,
                                            id="target_left_fork", action="swipe_left", reason=reason,
                                            status="fired" if decision == "first" else decision))

        # A fresh route command owns this frame. Never retry across a takeover.
        check = self._verify_route
        if smart_mode:
            self._verify_route = None
        elif check is not None and cmd.route_cmd == "none":
            decision = check.observe(t_s, cur_progress, hud_state, progress_accepted_now)
            if decision == "retry":
                cmd.route_cmd = check.direction
                cmd.route_target = check.tap
                cmd.reasons.append(f"{check.aid}:{check.direction}_verify_retry")
            if decision == "stop" or not check.retries:
                self._verify_route = None

        # 4. Complete an armed nitro_blue 2nd tap on cyan perfect zone or fallback timer
        if not self.drift_active and self._blue_expire_t > 0.0:
            if hud_state.nitro_stage in ("blue_perfect", "purple_sw") or t_s > self._blue_expire_t:
                self._blue_expire_t = -1.0
            elif cmd.nitro_cmd == "none":
                if hud_state.in_perfect_blue_zone and t_s >= self._blue_visual_t:
                    cmd.nitro_cmd = "tap_1"
                    self._last_nitro_t = t_s
                    self._blue_expire_t = -1.0
                    cmd.reasons.append("nitro_blue_lock_visual")
                elif t_s >= self._blue_fallback_t and hud_state.nitro_fill >= 0.12:
                    cmd.nitro_cmd = "tap_1"
                    self._last_nitro_t = t_s
                    self._blue_expire_t = -1.0
                    cmd.reasons.append("nitro_blue_lock_fallback")

        # 4b. Visual smart-drive fallback (priority route icon pick + minimap curve drift)
        if smart_mode:
            self._smart_route(t_s, hud_state, cmd)

            if (hud_state.minimap_valid and t_s >= self._drift_lock_until_t
                    and not self.drift_active and self._serial_drift is None):
                abs_tilt = abs(hud_state.minimap_tilt)
                enter_weak = abs_tilt >= 22.0
                enter_strong = (abs_tilt >= 28.0) or hud_state.minimap_sharp_road
                hold_curve = (abs_tilt >= 12.0) or hud_state.minimap_sharp_road
                if not self._smart_drift_active:
                    if enter_strong or enter_weak:
                        self._smart_curve_streak += 1
                        self._smart_straight_streak = 0
                        allow_drift = (hud_state.nitro_stage != "purple_sw") or (abs_tilt >= 38.0)
                        if allow_drift and (enter_strong or self._smart_curve_streak >= 2):
                            self._smart_drift_active = True
                            self._drift_start_t = t_s
                            self._smart_curve_streak = 0
                            cmd.drift_cmd = "hold"
                            cmd.reasons.append("smart_minimap_drift_enter")
                    else:
                        self._smart_curve_streak = 0
                else:
                    if hold_curve and (t_s - self._drift_start_t) < 3.2:
                        self._smart_straight_streak = 0
                        cmd.drift_cmd = "hold"
                    else:
                        self._smart_straight_streak += 1
                        if self._smart_straight_streak >= 2 or (t_s - self._drift_start_t) >= 3.2:
                            self._smart_drift_active = False
                            self._smart_straight_streak = 0
                            self._smart_curve_streak = 0
                            cmd.drift_cmd = "release"
                            if cmd.nitro_cmd == "none" and not (hud_state.sw_ready and cmd.route_cmd != "none"):
                                cmd.nitro_cmd = "double_tap"
                                self._last_nitro_t = t_s
                                cmd.reasons.append("smart_minimap_drift_exit_nitro")
                            else:
                                cmd.reasons.append("smart_minimap_drift_exit")
                        else:
                            cmd.drift_cmd = "hold"

        # 5. Lightweight nitro-bar micro-rules when idle
        any_drift_active = self.drift_active or self._smart_drift_active
        if (not starting_serial_drift and self._serial_drift is None and self._exit_only is None and not any_drift_active
                and cmd.nitro_cmd == "none" and (cur_progress >= 1 or t_s >= 1.80)):
            sw_blocked = not smart_mode and not airborne and progress_in_ranges(cur_progress, self.policy.sw_suppress_ranges)
            blue_blocked = not smart_mode and progress_in_ranges(cur_progress, self.policy.blue_suppress_ranges)
            elapsed = t_s - self._last_nitro_t
            fallback = (hud_state.nitro_stage in ("partial", "yellow") and not hud_state.in_perfect_blue_zone
                        if self.adaptive_td else hud_state.nitro_stage == "partial")
            if (self.policy.auto_sw and hud_state.sw_ready and not sw_reserved and not sw_blocked
                    and cmd.drift_cmd == "release" and cmd.route_cmd == "none"
                    and not (adaptive and burning) and hud_state.nitro_stage != "purple_sw" and elapsed >= .70):
                cmd.nitro_cmd, self._last_nitro_t = "double_tap", t_s
                self._blue_expire_t = -1.0
                cmd.reasons.append("auto_sw")
            elif (self.policy.auto_perfect_blue and hud_state.in_perfect_blue_zone and not blue_blocked
                  and hud_state.nitro_stage not in ("purple_sw", "blue_perfect") and elapsed >= .35):
                cmd.nitro_cmd, self._last_nitro_t = "tap_1", t_s
                cmd.reasons.append("auto_perfect_blue")
            elif (fallback and not sw_blocked and elapsed >= self.policy.fallback_nitro_interval_ms / 1000.0
                  and hud_state.nitro_fill >= self.policy.min_nitro_for_fallback):
                cmd.nitro_cmd, self._last_nitro_t = "tap_1", t_s
                cmd.reasons.append("fallback_nitro")

        self.trace.finish(cmd)
        return cmd

    def summary_stats(self) -> dict[str, Any]:
        already = int(self._left_fork is not None and self._left_fork.already_left)
        return {
            "total_actions": len(self.actions),
            "fired_actions": len(self._done_idx) - self._drift_skips - already - sum(self._route_skips.values()),
            **self._route_skips,
            **({"already_left": already} if self._left_fork else {}),
            "missed_actions": len(self._missed_idx),
            "accepted_progress": self.accepted_progress,
            "events": list(self.events_log),
        }
