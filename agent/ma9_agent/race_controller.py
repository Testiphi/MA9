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
    icon_count: int = 0               # visible TouchDrive route icon count (0..3)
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
        wait_for_icons: bool = False,
        max_progress_jump: int = 25,
        enable_aerial_guard: bool = False,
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

        self.wait_for_icons = bool(wait_for_icons)
        self.max_progress_jump = int(max_progress_jump)
        self.enable_aerial_guard = bool(enable_aerial_guard)
        self.smart_drive_fallback = bool(smart_drive_fallback)
        self.reset()

    def reset(self) -> None:
        self._done_idx: set[int] = set()
        self._missed_idx: set[int] = set()
        self.accepted_progress: int = 0
        self.has_accepted_progress: bool = False
        self.drift_active: bool = False
        self._drift_start_t: float = -1.0
        self._drift_until_p: int | None = None
        self._drift_deadline_s: float = -1.0
        self._drift_exit_nitro: str = "none"
        self._pending_nitro: list[tuple[float, str, str, int]] = []
        self._drift_index: int | None = None
        self.trace = ActionTrace()
        self._blue_arm_t: float = -10.0
        self._blue_fallback_t: float = -1.0
        self._blue_expire_t: float = -1.0
        self._last_nitro_t: float = -10.0
        self._verify_route: tuple[str, float, int, int, str] | None = None
        # Aerial ramp guard & visual smart-drive fallback state
        self.smart_drive_takeover_active: bool = False
        self._prev_had_icons: bool = False
        self._pending_ramp_kind: str = ""
        self._drift_lock_until_t: float = -1.0
        self._aerial_nitro_until_t: float = -1.0
        self._smart_curve_streak: int = 0
        self._smart_straight_streak: int = 0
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
        self.smart_drive_takeover_active = True
        self.enable_aerial_guard = True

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
        if nkind == "yellow":
            cmd.nitro_cmd = "tap_1"
            self._last_nitro_t = t_s
            cmd.reasons.append(reason)
        elif nkind == "orange":
            cmd.nitro_cmd = "double_tap"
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
            if hud.in_perfect_blue_zone:
                cmd.nitro_cmd = "tap_1"
                self._last_nitro_t = t_s
                self._blue_expire_t = -1.0
                cmd.reasons.append(f"{reason}_instant")
            else:
                cmd.nitro_cmd = "tap_1"
                self._last_nitro_t = t_s
                self._blue_arm_t = t_s
                self._blue_fallback_t = t_s + blue_fallback_ms / 1000.0
                self._blue_expire_t = t_s + 1.25
                cmd.reasons.append(f"{reason}_arm")
        self.trace.write(index, "nitro", cmd.nitro_cmd)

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
    ) -> TDControlCommand:
        """Advance state machine by one tick.

        Enforces interrupt precedence, monotonic progress validation, action
        windows, drift release, delayed/blue nitro handling, and nitro_policy.
        """
        from .race_strategy_schema import (
            DEFAULT_BLUE_FALLBACK_MS,
            DEFAULT_MAX_DRIFT_MS,
            DEFAULT_NOT_AFTER_MARGIN,
            DEFAULT_PAIR_DELAY_MS,
            DEFAULT_POST_360_DELAY_MS,
            TDActionKind,
            action_window_status,
            progress_in_ranges,
            progress_is_acceptable,
        )

        self.trace.begin(tick)
        if screen in _INTERRUPTS:
            self.drift_active = False
            return TDControlCommand(
                interrupt=_INTERRUPTS[screen],
                drift_cmd="release",
                reasons=[f"interrupt:{screen.value}"],
                source="interrupt",
            )
        if screen is not ScreenState.RACE:
            self.drift_active = False
            return TDControlCommand(
                interrupt=ActionKind.WAIT,
                drift_cmd="release",
                reasons=["guard:non_race_screen"],
                source="guard",
            )

        hud_state = hud if hud is not None else TDHudSnapshot()
        smart_mode = (self.doc is None and self.smart_drive_fallback) or self.smart_drive_takeover_active
        if progress is None:
            if self.actions and not smart_mode:
                return TDControlCommand(
                    drift_cmd="hold" if self.drift_active else "release",
                    reasons=["guard:no_progress"],
                    source="guard:no_progress",
                )
            # Empty/fallback-only or smart-drive-takeover controller runs visual/nitro rules
            cur_progress = self.accepted_progress
        elif not progress_is_acceptable(self.accepted_progress, progress, max_jump=self.max_progress_jump):
            return TDControlCommand(
                drift_cmd="hold" if self.drift_active else "release",
                reasons=[f"guard:progress_rejected:{self.accepted_progress}->{progress}"],
                source="guard:jump_rejected",
            )
        else:
            self.accepted_progress = progress
            self.has_accepted_progress = True
            cur_progress = progress

        cmd = TDControlCommand(
            source=(
                "smart_drive_takeover"
                if self.smart_drive_takeover_active
                else ("strategy_v2" if self.doc is not None else ("smart_drive" if smart_mode else "fallback"))
            )
        )

        # 0. Aerial ramp guard: detect selected ramp/barrel launch -> stop drift & burst aerial nitro
        if self.enable_aerial_guard or smart_mode:
            if hud_state.icon_count >= 2 and hud_state.icon_kinds:
                self._prev_had_icons = True
                sel_i = hud_state.selected_icon_idx
                if 0 <= sel_i < len(hud_state.icon_kinds):
                    sel_kind = hud_state.icon_kinds[sel_i]
                    if sel_kind in ("barrel_roll", "flat_ramp"):
                        self._pending_ramp_kind = sel_kind
                    else:
                        self._pending_ramp_kind = ""
            elif self._prev_had_icons:
                self._prev_had_icons = False
                if self._pending_ramp_kind:
                    is_barrel = self._pending_ramp_kind == "barrel_roll"
                    self._pending_ramp_kind = ""
                    if self.drift_active or self._smart_drift_active:
                        self.drift_active = False
                        self._smart_drift_active = False
                        cmd.drift_cmd = "release"
                        cmd.reasons.append("aerial_release_drift")
                    self._drift_lock_until_t = t_s + (3.0 if is_barrel else 2.6)
                    self._aerial_nitro_until_t = t_s + (2.8 if is_barrel else 2.4)
                    self._smart_curve_streak = 0
                    self._smart_straight_streak = 0
                    cmd.reasons.append("aerial_barrel_launch" if is_barrel else "aerial_ramp_launch")

            if t_s < self._aerial_nitro_until_t:
                if self.drift_active or self._smart_drift_active:
                    self.drift_active = False
                    self._smart_drift_active = False
                    cmd.drift_cmd = "release"
                if (
                    cmd.nitro_cmd == "none"
                    and hud_state.nitro_stage not in ("purple_sw", "orange")
                    and (t_s - self._last_nitro_t) >= 0.32
                ):
                    cmd.nitro_cmd = "double_tap"
                    self._last_nitro_t = t_s
                    self._blue_expire_t = -1.0
                    cmd.reasons.append("aerial_nitro_burst")

        # 1. Check active hold_drift release (progress threshold, max_duration_ms, or sw_ready)
        if self.drift_active:
            p_done = self._drift_until_p is not None and cur_progress >= self._drift_until_p
            t_done = t_s >= self._drift_deadline_s
            sw_done = (
                self._drift_exit_nitro == "sw"
                and hud_state.sw_ready
                and (t_s - self._drift_start_t) >= 0.25
            )
            if p_done or t_done or sw_done:
                self.drift_active = False
                cmd.drift_cmd = "release"
                why = (
                    "drift_release_progress"
                    if p_done
                    else ("drift_release_sw_ready" if sw_done else "drift_release_timeout")
                )
                cmd.reasons.append(why)
                if self._drift_exit_nitro != "none":
                    self._emit_nitro_kind(
                        self._drift_exit_nitro, hud_state, t_s, cmd, f"exit_{self._drift_exit_nitro}",
                        index=self._drift_index,
                    )
                self._drift_exit_nitro = "none"
            else:
                cmd.drift_cmd = "hold"

        # 2. Fire scheduled delayed nitro commands (post-360 nitro or nitro_pair 2nd tap)
        remaining_pending = []
        for due_t, nkind, reason, origin in self._pending_nitro:
            if t_s >= due_t:
                if not self.drift_active and cmd.nitro_cmd == "none":
                    self._emit_nitro_kind(nkind, hud_state, t_s, cmd, reason, index=origin)
                else:
                    self.trace.skip(origin, "deferred_drift" if self.drift_active else "deferred_busy")
            else:
                remaining_pending.append((due_t, nkind, reason, origin))
        self._pending_nitro = remaining_pending

        # 3. Dispatch due Strategy v2 progress_gte actions
        for idx, pt in enumerate(self.actions):
            if idx in self._done_idx or idx in self._missed_idx:
                continue
            status = action_window_status(pt, cur_progress)
            if status == "pending":
                continue
            if status == "missed":
                self._missed_idx.add(idx)
                self.events_log.append({
                    "t_s": round(t_s, 3),
                    "p": cur_progress,
                    "idx": idx,
                    "status": "missed",
                    "action": pt["action"],
                })
                continue

            act = pt["action"]
            aid = pt.get("id", f"a{idx}")
            not_after_p = int(pt.get("not_after", min(100, int(pt["progress_gte"]) + DEFAULT_NOT_AFTER_MARGIN)))

            if self.wait_for_icons and act in (TDActionKind.SWIPE_LEFT.value, TDActionKind.SWIPE_RIGHT.value):
                if hud_state.icon_count < 2 and cur_progress < not_after_p:
                    continue

            if pt.get("once", True):
                self._done_idx.add(idx)
            self.events_log.append({
                "t_s": round(t_s, 3),
                "p": cur_progress,
                "idx": idx,
                "id": aid,
                "status": "fired",
                "action": act,
            })

            if act == TDActionKind.SWIPE_LEFT.value:
                self.trace.write(idx, "route", "swipe_left")
                cmd.route_cmd = "swipe_left"
                cmd.reasons.append(f"{aid}:swipe_left")
                if self.wait_for_icons:
                    self._verify_route = ("swipe_left", t_s + 0.28, not_after_p, 2, aid)
            elif act == TDActionKind.SWIPE_RIGHT.value:
                self.trace.write(idx, "route", "swipe_right")
                cmd.route_cmd = "swipe_right"
                cmd.reasons.append(f"{aid}:swipe_right")
                if self.wait_for_icons:
                    self._verify_route = ("swipe_right", t_s + 0.28, not_after_p, 2, aid)
            elif act == TDActionKind.TAP.value:
                cmd.route_cmd = "tap"
                cmd.route_target = (int(pt["target"][0]), int(pt["target"][1]))
                self.trace.write(idx, "route", cmd.route_target)
                cmd.reasons.append(f"{aid}:tap@{cmd.route_target}")
            elif act == TDActionKind.HOLD_DRIFT.value:
                if t_s < self._drift_lock_until_t:
                    cmd.reasons.append(f"{aid}:hold_drift_suppressed_aerial")
                    self.trace.skip(idx, "aerial_lock")
                else:
                    if self.drift_active and self._drift_index is not None and cmd.drift_cmd == "hold":
                        self.trace.skip(idx, "drift_extended")
                    self._drift_index = idx
                    self.trace.write(idx, "brake", "hold")
                    self.drift_active = True
                    self._drift_start_t = t_s
                    self._drift_until_p = pt.get("until_progress_gte")
                    max_ms = int(pt.get("max_duration_ms", DEFAULT_MAX_DRIFT_MS))
                    self._drift_deadline_s = t_s + max_ms / 1000.0
                    self._drift_exit_nitro = str(pt.get("exit_nitro", "none"))
                    self._blue_expire_t = -1.0
                    cmd.drift_cmd = "hold"
                    cmd.reasons.append(f"{aid}:hold_drift")
            elif act == TDActionKind.DOUBLE_TAP_360.value:
                self.drift_active = False
                self._blue_expire_t = -1.0
                self.trace.write(idx, "brake", "double_tap_360")
                cmd.drift_cmd = "double_tap_360"
                cmd.reasons.append(f"{aid}:360")
                post_n = str(pt.get("post_nitro", "none"))
                if post_n != "none":
                    delay_ms = int(pt.get("post_delay_ms", DEFAULT_POST_360_DELAY_MS))
                    self._pending_nitro.append((t_s + delay_ms / 1000.0, post_n, f"{aid}:post_{post_n}", idx))
            elif act == TDActionKind.NITRO_YELLOW.value:
                self._emit_nitro_kind("yellow", hud_state, t_s, cmd, f"{aid}:nitro_yellow", index=idx)
            elif act == TDActionKind.NITRO_BLUE.value:
                self._emit_nitro_kind(
                    "blue",
                    hud_state,
                    t_s,
                    cmd,
                    f"{aid}:nitro_blue",
                    index=idx,
                    blue_fallback_ms=int(pt.get("blue_fallback_ms", DEFAULT_BLUE_FALLBACK_MS)),
                )
            elif act == TDActionKind.NITRO_ORANGE.value:
                self._emit_nitro_kind("orange", hud_state, t_s, cmd, f"{aid}:nitro_orange", index=idx)
            elif act == TDActionKind.NITRO_SW.value:
                self._emit_nitro_kind(
                    "sw",
                    hud_state,
                    t_s,
                    cmd,
                    f"{aid}:nitro_sw",
                    index=idx,
                    require_sw=bool(pt.get("require_sw", False)),
                )
            elif act == TDActionKind.NITRO_CUT.value:
                self.drift_active = False
                self._blue_expire_t = -1.0
                self.trace.write(idx, "brake", "tap_cut")
                cmd.drift_cmd = "tap_cut"
                cmd.reasons.append(f"{aid}:nitro_cut")
            elif act == TDActionKind.NITRO_PAIR.value:
                self._emit_nitro_kind("yellow", hud_state, t_s, cmd, f"{aid}:nitro_pair_1", index=idx)
                p_ms = int(pt.get("pair_delay_ms", DEFAULT_PAIR_DELAY_MS))
                self._pending_nitro.append((t_s + p_ms / 1000.0, "yellow", f"{aid}:nitro_pair_2", idx))

        # 3b. Closed-loop route highlight retry when wait_for_icons is enabled
        if self.wait_for_icons and self._verify_route is not None and cmd.route_cmd == "none":
            v_cmd, v_t, v_na, v_rem, v_aid = self._verify_route
            if cur_progress > v_na or v_rem <= 0:
                self._verify_route = None
            elif t_s >= v_t:
                n_ic = hud_state.icon_count
                if n_ic < 2:
                    self._verify_route = None
                elif v_cmd == "swipe_left" and hud_state.selected_icon_idx == 0:
                    self._verify_route = None
                elif v_cmd == "swipe_right" and hud_state.selected_icon_idx == n_ic - 1:
                    self._verify_route = None
                else:
                    cmd.route_cmd = v_cmd
                    cmd.reasons.append(f"{v_aid}:{v_cmd}_verify_retry")
                    self._verify_route = (v_cmd, t_s + 0.28, v_na, v_rem - 1, v_aid)

        # 4. Complete an armed nitro_blue 2nd tap on cyan perfect zone or fallback timer
        if not self.drift_active and self._blue_expire_t > 0.0:
            if hud_state.nitro_stage in ("blue_perfect", "purple_sw") or t_s > self._blue_expire_t:
                self._blue_expire_t = -1.0
            elif cmd.nitro_cmd == "none":
                if hud_state.in_perfect_blue_zone and (t_s - self._blue_arm_t) >= 0.16:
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

            if hud_state.minimap_valid and t_s >= self._drift_lock_until_t and not self.drift_active:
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
                            if cmd.nitro_cmd == "none":
                                cmd.nitro_cmd = "double_tap"
                                self._last_nitro_t = t_s
                                cmd.reasons.append("smart_minimap_drift_exit_nitro")
                            else:
                                cmd.reasons.append("smart_minimap_drift_exit")
                        else:
                            cmd.drift_cmd = "hold"

        # 5. Lightweight nitro-bar micro-rules when idle
        any_drift_active = self.drift_active or self._smart_drift_active
        if not any_drift_active and cmd.nitro_cmd == "none" and (cur_progress >= 1 or t_s >= 1.80):
            sw_blocked = progress_in_ranges(cur_progress, self.policy.sw_suppress_ranges)
            blue_blocked = progress_in_ranges(cur_progress, self.policy.blue_suppress_ranges)
            if (
                self.policy.auto_sw
                and hud_state.sw_ready
                and hud_state.nitro_stage != "purple_sw"
                and not sw_blocked
                and (t_s - self._last_nitro_t) >= 0.70
            ):
                cmd.nitro_cmd = "double_tap"
                self._last_nitro_t = t_s
                self._blue_expire_t = -1.0
                cmd.reasons.append("auto_sw")
            elif (
                self.policy.auto_perfect_blue
                and hud_state.in_perfect_blue_zone
                and hud_state.nitro_stage not in ("purple_sw", "blue_perfect")
                and not blue_blocked
                and (t_s - self._last_nitro_t) >= 0.35
            ):
                cmd.nitro_cmd = "tap_1"
                self._last_nitro_t = t_s
                cmd.reasons.append("auto_perfect_blue")
            elif (
                (t_s - self._last_nitro_t) >= (self.policy.fallback_nitro_interval_ms / 1000.0)
                and hud_state.nitro_fill >= self.policy.min_nitro_for_fallback
                and hud_state.nitro_stage == "partial"
                and not sw_blocked
            ):
                cmd.nitro_cmd = "tap_1"
                self._last_nitro_t = t_s
                cmd.reasons.append("fallback_nitro")

        self.trace.finish(cmd)
        return cmd

    def summary_stats(self) -> dict[str, Any]:
        return {
            "total_actions": len(self.actions),
            "fired_actions": len(self._done_idx),
            "missed_actions": len(self._missed_idx),
            "accepted_progress": self.accepted_progress,
            "events": list(self.events_log),
        }
