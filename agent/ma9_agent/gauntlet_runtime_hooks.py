"""Production runtime hooks wiring ``run_gauntlet_daily_loop`` to MA9 execution modules.

Connects the three execution boundaries of the Gauntlet daily state machine:
  1. ``make_defense_setup_hook`` -> ``duel_defense_setup.run_defense_setup``
     (live-verified 5-car weak defense setup, never starts a race on its own).
  2. ``make_attack_lineup_hook`` -> ``MEAStrategyPlanner.plan_td_auto_first`` +
     5-slot sequential assignment via ``duel_vehicle_runtime.scan`` (with
     optional opt-in ``自动选车`` fallback when no personal garage is present).
  3. ``make_td_race_runner_hook`` -> ``td_race_adapter.run_td_strategy_race``
     bound to MA9's 83-track Strategy v2 catalog (``gauntlet_strategies_v2.json``),
     tracking BO5 race index and respecting ``control_score_idle`` after 3 wins.

Every device call, planner, scanner, and race runner is injectable so the entire
hook layer is 100% testable offline without an emulator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import time
from typing import Any, Callable, Iterable, Mapping

from .duel_defense_setup import run_defense_setup
from .duel_lineup_slot import observe_lineup_slot
from .duel_vehicle_runtime import scan as scan_duel_vehicles
from .garage_profile import load_profile, owned_vehicle_ids
from .gauntlet_daily_fsm import (
    GAUNTLET_COORDS_720P,
    GauntletActionKind,
    GauntletObservation,
    GauntletStepDecision,
)
from .mea_strategy import MEAStrategyPlanner
from .race_strategy_schema import DEFAULT_ALLOWED_LIVE_STATUSES, RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import TDHudReader, resolve_progress_template_path
from .td_race_adapter import TDRaceRunSummary, run_td_strategy_race


# Canonical 1280x720 attack-slot strip coordinates (calibrated to 114px slot pitch)
ATTACK_SLOT_CLICK_X_720P: tuple[int, ...] = (120, 846, 960, 1074, 1188)
ATTACK_SLOT_CLICK_Y_720P = 394
ATTACK_SELECT_BTN_X_720P: tuple[int, ...] = (600, 712, 827, 941, 1056)
ATTACK_SELECT_BTN_Y_720P = 515


def _wait_job(job: Any) -> bool:
    if job is None:
        return True
    wait_fn = getattr(job, "wait", None)
    if callable(wait_fn):
        res = wait_fn()
        return bool(getattr(res, "succeeded", True))
    return bool(getattr(job, "succeeded", True))


def load_owned_garage_ids(root: Path, *, garage_path: Path | None = None) -> set[str]:
    """Load confirmed owned vehicle IDs from ``config/garage.json`` if available."""
    path = garage_path if garage_path is not None else (root / "config/garage.json")
    if not path.is_file():
        return set()
    profile = load_profile(path)
    return owned_vehicle_ids(profile)


def make_defense_setup_hook(
    root: Path,
    *,
    vehicle_class: str = "D",
    mode: str = "apply",
    max_pages: int = 25,
    runner: Callable[[Any, Path, dict[str, Any]], dict[str, Any]] = run_defense_setup,
    report_sink: list[dict[str, Any]] | None = None,
) -> Callable[[Any, GauntletObservation], bool]:
    """Build a ``defense_setup_hook`` delegating to ``duel_defense_setup.run_defense_setup``."""
    accepted = {"five_assigned", "already_configured"} if mode == "apply" else {"planned", "already_configured"}

    def _hook(context: Any, obs: GauntletObservation) -> bool:
        del obs
        params = {
            "mode": mode,
            "class": vehicle_class,
            "strategy": "weakest_current",
            "max_pages": int(max_pages),
        }
        report = runner(context, root, params)
        if report_sink is not None:
            report_sink.append(report)
        return report.get("status") in accepted

    return _hook


@dataclass
class AttackLineupHookState:
    """Inspectable execution trace for the 5-slot attack lineup hook."""

    last_plan: dict[str, Any] | None = None
    assigned_slots: list[dict[str, Any]] = field(default_factory=list)
    failed_reason: str | None = None
    used_auto_select_fallback: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "assigned_count": len(self.assigned_slots),
            "assigned_slots": list(self.assigned_slots),
            "failed_reason": self.failed_reason,
            "used_auto_select_fallback": self.used_auto_select_fallback,
        }


def make_attack_lineup_hook(
    *,
    planner: MEAStrategyPlanner,
    vehicle_catalog: list[dict[str, Any]],
    owned_ids: Iterable[str],
    strategy_catalog: RaceStrategyCatalog | None = None,
    zone_default: str = "五区",
    max_pages: int = 25,
    allow_auto_select_fallback: bool = False,
    verify_slot_geometry: bool = False,
    scan_fn: Callable[..., dict[str, Any]] = scan_duel_vehicles,
    capture_fn: Callable[[Any], Any] = frame_of,
    ocr_fn: Callable[[Any, Any, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
    state: AttackLineupHookState | None = None,
) -> Callable[[Any, GauntletObservation, GauntletStepDecision], bool]:
    """Build an ``attack_lineup_hook`` fusing MEA TD-first planning & Duel vehicle assignment."""
    hook_state = state if state is not None else AttackLineupHookState()
    owned_set = set(owned_ids)
    catalog_by_id = {row["id"]: row for row in vehicle_catalog if isinstance(row, dict) and row.get("id")}
    td_live_scores = (
        strategy_catalog.extract_td_live_scores(allowed_statuses=("verified_live", "scouted"))
        if strategy_catalog is not None
        else None
    )

    def _hook(context: Any, obs: GauntletObservation, decision: GauntletStepDecision) -> bool:
        del decision
        hook_state.assigned_slots.clear()
        hook_state.failed_reason = None
        hook_state.used_auto_select_fallback = False

        snap = obs.attack_snapshot
        if snap is None or len(snap.get("tracks") or ()) != 5:
            if allow_auto_select_fallback:
                ok = _wait_job(context.tasker.controller.post_click(*GAUNTLET_COORDS_720P["qual_auto_select"]))
                sleep(0.8)
                hook_state.used_auto_select_fallback = ok
                if not ok:
                    hook_state.failed_reason = "auto_select_click_failed"
                return ok
            hook_state.failed_reason = "missing_five_track_snapshot"
            return False

        if not owned_set:
            if allow_auto_select_fallback:
                ok = _wait_job(context.tasker.controller.post_click(*GAUNTLET_COORDS_720P["qual_auto_select"]))
                sleep(0.8)
                hook_state.used_auto_select_fallback = ok
                if not ok:
                    hook_state.failed_reason = "auto_select_click_failed"
                return ok
            hook_state.failed_reason = "no_owned_garage_profile"
            return False

        zone = obs.selected_zone or zone_default
        plan = planner.plan_td_auto_first(
            list(snap["tracks"]),
            zone,
            owned_set,
            opponent_times=snap.get("opponent_times"),
            slot_outcomes=snap.get("slot_outcomes"),
            td_live_scores=td_live_scores,
            limit=3,
        )
        hook_state.last_plan = plan
        plans = plan.get("plans") or []
        if not plans:
            if allow_auto_select_fallback:
                ok = _wait_job(controller.post_click(*GAUNTLET_COORDS_720P["qual_auto_select"]))
                sleep(0.8)
                hook_state.used_auto_select_fallback = ok
                return ok
            hook_state.failed_reason = "no_feasible_attack_plan"
            return False

        best_plan = plans[0]
        planned_slots = best_plan.get("slots") or []
        for slot_entry in planned_slots:
            slot_no = int(slot_entry["slot"])
            outcome = slot_entry.get("outcome", "pending")
            if outcome in ("win", "loss"):
                continue
            vid = slot_entry.get("vehicle_id")
            if not vid:
                hook_state.failed_reason = f"slot_{slot_no}_missing_vehicle_id"
                return False
            cat_row = catalog_by_id.get(vid)
            v_class = (cat_row or {}).get("class") or slot_entry.get("class")
            if not v_class:
                hook_state.failed_reason = f"slot_{slot_no}_missing_vehicle_class"
                return False

            # 1. Expand target slot column (slot 1..5)
            idx0 = slot_no - 1
            if not _wait_job(context.tasker.controller.post_click(ATTACK_SLOT_CLICK_X_720P[idx0], ATTACK_SLOT_CLICK_Y_720P)):
                hook_state.failed_reason = f"slot_{slot_no}_expand_click_failed"
                return False
            sleep(0.45)

            # 2. Optional calibrated slot geometry check (duel_lineup_slot)
            select_xy = (ATTACK_SELECT_BTN_X_720P[idx0], ATTACK_SELECT_BTN_Y_720P)
            if verify_slot_geometry:
                frame = capture_fn(context)
                title_ocr = ocr_fn(context, frame, (62, 86, 110, 52))
                slot_obs = observe_lineup_slot(frame, ocr=title_ocr)
                if (
                    slot_obs.get("slot_verified") is not True
                    or slot_obs.get("expanded_slot") != slot_no
                    or slot_obs.get("page_title") != "挑战"
                ):
                    hook_state.failed_reason = f"slot_{slot_no}_geometry_not_verified"
                    return False
                btn_box = (slot_obs.get("evidence") or {}).get("button", {}).get("box")
                if isinstance(btn_box, (list, tuple)) and len(btn_box) >= 4:
                    select_xy = (
                        int(round(btn_box[0] + btn_box[2] / 2.0)),
                        int(round(btn_box[1] + btn_box[3] / 2.0)),
                    )

            # 3. Click the slot's green "选择车辆" button to enter Duel vehicle selection
            if not _wait_job(context.tasker.controller.post_click(*select_xy)):
                hook_state.failed_reason = f"slot_{slot_no}_enter_garage_click_failed"
                return False
            sleep(0.8)

            # 4. Run MA9's bounded Duel vehicle locator with choose=True
            scan_res = scan_fn(
                context,
                v_class,
                vehicle_catalog,
                target_id=vid,
                choose=True,
                max_pages=int(max_pages),
            )
            if scan_res.get("status") != "assigned":
                hook_state.failed_reason = f"slot_{slot_no}_assign_failed:{scan_res.get('status')}"
                return False

            hook_state.assigned_slots.append({
                "slot": slot_no,
                "vehicle_id": vid,
                "vehicle_class": v_class,
                "track": slot_entry.get("track"),
                "status": "assigned",
            })
            sleep(0.6)

        return True

    return _hook


@dataclass
class TDRaceHookState:
    """Inspectable trace of every race run executed by the Gauntlet race hook."""

    current_race_slot: int = 0
    planned_tracks: list[tuple[str, str] | None] = field(default_factory=list)
    summaries: list[dict[str, Any]] = field(default_factory=list)

    def reset_series(self) -> None:
        self.current_race_slot = 0
        self.planned_tracks.clear()


def make_td_race_runner_hook(
    *,
    root: Path | None = None,
    strategy_catalog: RaceStrategyCatalog,
    allowed_strategy_statuses: tuple[str, ...] = DEFAULT_ALLOWED_LIVE_STATUSES,
    wait_for_icons: bool = False,
    enable_aerial_guard: bool = True,
    smart_drive_fallback: bool = True,
    max_duration_s: float = 150.0,
    start_timeout_s: float = 25.0,
    post_race_missing_s: float = 2.5,
    race_fn: Callable[..., TDRaceRunSummary] = run_td_strategy_race,
    hud_reader_factory: Callable[[], TDHudReader] | None = None,
    state: TDRaceHookState | None = None,
) -> Callable[[Any, GauntletStepDecision], bool]:
    """Build a ``race_runner_hook`` dispatching each BO5 race to ``run_td_strategy_race``."""
    hook_state = state if state is not None else TDRaceHookState()

    def _build_reader() -> TDHudReader:
        if hud_reader_factory is not None:
            return hud_reader_factory()
        tpl_path = resolve_progress_template_path(root)
        return TDHudReader(
            tpl_path,
            detect_icons=wait_for_icons or enable_aerial_guard or smart_drive_fallback,
            detect_minimap=smart_drive_fallback,
        )

    def _resolve_doc_for_slot(slot_idx_0: int, decision: GauntletStepDecision) -> dict[str, Any] | None:
        if decision.metadata.get("control_score_idle"):
            return None
        # Refresh track list whenever START_ATTACK_RACE provides it
        raw_strats = decision.metadata.get("strategies")
        if isinstance(raw_strats, list) and raw_strats:
            parsed: list[tuple[str, str] | None] = []
            for item in raw_strats:
                trk = item.get("track") if isinstance(item, dict) else None
                if isinstance(trk, str) and "/" in trk:
                    c, t = trk.split("/", 1)
                    parsed.append((c, t))
                else:
                    parsed.append(None)
            hook_state.planned_tracks = parsed

        if 0 <= slot_idx_0 < len(hook_state.planned_tracks):
            pair = hook_state.planned_tracks[slot_idx_0]
            if pair is not None:
                return strategy_catalog.get(
                    pair[0], pair[1], allowed_statuses=allowed_strategy_statuses
                )
        return None

    def _hook(context: Any, decision: GauntletStepDecision) -> bool:
        if decision.action in (
            GauntletActionKind.START_ATTACK_RACE,
            GauntletActionKind.START_QUALIFICATION_RACES,
        ):
            hook_state.current_race_slot = 0
        elif decision.action is GauntletActionKind.ADVANCE_BO5_NEXT_RACE:
            hook_state.current_race_slot += 1

        control_idle = bool(decision.metadata.get("control_score_idle", False))
        strategy_doc = _resolve_doc_for_slot(hook_state.current_race_slot, decision)
        reader = _build_reader()
        summary = race_fn(
            context,
            strategy_doc,
            hud_reader=reader,
            wait_for_icons=wait_for_icons,
            enable_aerial_guard=enable_aerial_guard and not control_idle,
            smart_drive_fallback=smart_drive_fallback and not control_idle,
            max_duration_s=max_duration_s,
            start_timeout_s=start_timeout_s,
            post_race_missing_s=post_race_missing_s,
        )
        hook_state.summaries.append({
            "race_slot": hook_state.current_race_slot + 1,
            "action": decision.action.value,
            "control_score_idle": control_idle,
            **summary.to_dict(),
        })
        return summary.status == "finished_race"

    return _hook


def build_default_gauntlet_hooks(
    root: Path,
    *,
    strategy_data: dict[str, Any],
    strategy_catalog: RaceStrategyCatalog,
    vehicle_class: str = "D",
    zone_default: str = "五区",
    allow_auto_select_fallback: bool = False,
    allowed_strategy_statuses: tuple[str, ...] = DEFAULT_ALLOWED_LIVE_STATUSES,
    wait_for_icons: bool = False,
    enable_aerial_guard: bool = True,
    smart_drive_fallback: bool = True,
    garage_path: Path | None = None,
) -> dict[str, Any]:
    """Assemble all three production hooks ready to pass to ``run_gauntlet_daily_loop``."""
    vehicle_catalog = json.loads(
        (root / "data/generated/vehicle_catalog.json").read_text(encoding="utf-8")
    )["vehicles"]
    owned_ids = load_owned_garage_ids(root, garage_path=garage_path)
    planner = MEAStrategyPlanner(strategy_data)

    defense_reports: list[dict[str, Any]] = []
    attack_state = AttackLineupHookState()
    race_state = TDRaceHookState()

    return {
        "defense_setup_hook": make_defense_setup_hook(
            root,
            vehicle_class=vehicle_class,
            mode="apply",
            report_sink=defense_reports,
        ),
        "attack_lineup_hook": make_attack_lineup_hook(
            planner=planner,
            vehicle_catalog=vehicle_catalog,
            owned_ids=owned_ids,
            strategy_catalog=strategy_catalog,
            zone_default=zone_default,
            allow_auto_select_fallback=allow_auto_select_fallback,
            state=attack_state,
        ),
        "race_runner_hook": make_td_race_runner_hook(
            root=root,
            strategy_catalog=strategy_catalog,
            allowed_strategy_statuses=allowed_strategy_statuses,
            wait_for_icons=wait_for_icons,
            enable_aerial_guard=enable_aerial_guard,
            smart_drive_fallback=smart_drive_fallback,
            state=race_state,
        ),
        "defense_reports": defense_reports,
        "attack_state": attack_state,
        "race_state": race_state,
        "owned_count": len(owned_ids),
    }
