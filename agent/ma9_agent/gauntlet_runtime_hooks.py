"""Production runtime hooks wiring ``run_gauntlet_daily_loop`` to MA9 execution modules.

Connects the three execution boundaries of the Gauntlet daily state machine:
  1. ``make_defense_setup_hook`` -> ``duel_defense_setup.run_defense_setup``
     (daily qualifier assignment, never starts a race on its own).
  2. ``make_attack_lineup_hook`` -> ``MEAStrategyPlanner.plan_td_auto_first`` +
     guarded challenge slot assignment and independent same-slot readback.
  3. ``make_td_race_runner_hook`` -> ``td_race_adapter.run_td_strategy_race``
     bound to MA9's 83-track Strategy v2 catalog (``gauntlet_strategies_v2.json``),
     tracking BO5 race index and respecting ``control_score_idle`` after 3 wins.

Every device call, planner, scanner, and race runner is injectable so the entire
hook layer is 100% testable offline without an emulator.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import time
from typing import Any, Callable, Iterable, Mapping

from .duel_defense_setup import run_defense_setup
from .duel_qualifier import ExpertDefense
from .duel_attack_lineup import AttackSlotRunner, LineupBlocked
from .duel_position import DuelPositionIndex, load_position_index
from .duel_vehicle_runtime import CLASS_X, scan as scan_duel_vehicles
from .garage_profile import load_profile, owned_vehicle_ids
from .gauntlet_daily_fsm import (
    GauntletScreenState,
    GauntletActionKind,
    GauntletObservation,
    GauntletStepDecision,
)
from .gauntlet_guard import FULL, DailyGuard, GuardedHook, Halt, reject_risk
from .gauntlet_race_guard import RaceMonitor
from .mp_control import stopping
from .viewport import full_frame_roi
from .device_port import ReceiptOverlay, session_roots
from .mea_strategy import MEAStrategyPlanner
from .race_strategy_schema import DEFAULT_ALLOWED_LIVE_STATUSES, RaceStrategyCatalog
from .selection_runtime import frame_of, ocr_roi
from .td_hud_reader import TDHudReader, resolve_progress_template_path
from .td_race_adapter import TDRaceRunSummary, run_td_strategy_race


# Legacy geometry references only. Actions use the observed cell and button.
ATTACK_SLOT_CLICK_X_720P: tuple[int, ...] = (120, 846, 960, 1074, 1188)
ATTACK_SLOT_CLICK_Y_720P = 394
ATTACK_SELECT_BTN_X_720P: tuple[int, ...] = (600, 712, 827, 941, 1056)
ATTACK_SELECT_BTN_Y_720P = 515


def add_td_reserves(planner, root, catalog, owned):
    """Supplement missing five-zone reserves without inventing any MEA times."""
    titles = {"Nio EP9": "ep9", "Ferrari F8 Tributo": "f8",
              "Lamborghini Countach LPI 800-4": "新康塔什",
              "Techrules AT96 Track Version": "腾风", "Maserati MC20": "mc20"}
    for vid in sorted(owned):
        row = planner.cars_by_id.get(vid, {})
        title = row.get("title")
        nick = titles.get(title)
        if not nick or row.get("nickname") or nick in planner.nick_to_id:
            continue
        if not any(v["id"] == vid and v["title"] == title for v in catalog):
            continue
        meta = dict(row, nickname=nick, zones=["五区"])
        planner.cars_by_id[vid] = planner.cars_by_nick[nick] = meta
        planner.nick_to_id[nick] = planner.title_to_id[title] = vid
        planner.id_to_nick[vid] = nick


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
    expert: ExpertDefense | None = None,
    runner: Callable[..., dict[str, Any]] = run_defense_setup,
    report_sink: list[dict[str, Any]] | None = None,
) -> Callable[[Any, GauntletObservation], bool]:
    """Build a ``defense_setup_hook`` delegating to ``duel_defense_setup.run_defense_setup``."""
    accepted = {"five_assigned", "already_configured"} if mode == "apply" else {"planned", "already_configured"}

    def _hook(context: Any, obs: GauntletObservation) -> bool:
        params = {
            "mode": mode,
            "class": vehicle_class,
            "strategy": "weakest_current", "weak_tail": True,
            "max_pages": int(max_pages),
        }
        if expert is None:
            report = runner(context, root, params)
        else:
            zone = obs.selected_zone or expert.zone
            report = runner(context, root, params, expert=replace(expert, zone=zone))
        if report_sink is not None:
            report_sink.append(report)
        return report.get("status") in accepted

    return _hook


@dataclass
class AttackLineupHookState:
    """Inspectable execution trace for the 5-slot attack lineup hook."""

    last_plan: dict[str, Any] | None = None
    pending_models: bool = False
    assigned_slots: list[dict[str, Any]] = field(default_factory=list)
    failed_reason: str | None = None
    used_auto_select_fallback: bool = False
    slot_reports: list[dict[str, Any]] = field(default_factory=list)
    guard: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "targets": (self.last_plan or {}).get("plans", [{}])[0].get("slots", []) if (self.last_plan or {}).get("plans") else [],
            "slot_reports": list(self.slot_reports),
            "guard": self.guard,
            "starts_race": False,
            "assigned_count": len(self.assigned_slots),
            "assigned_slots": list(self.assigned_slots),
            "failed_reason": self.failed_reason,
            "used_auto_select_fallback": self.used_auto_select_fallback,
        }


def preview_attack_lineup(obs: GauntletObservation, *, planner: MEAStrategyPlanner,
                          vehicle_catalog: list[dict[str, Any]], owned_ids: Iterable[str],
                          zone_default: str = "五区", td_live_scores=None, stars_map=None,
                          star_hints=None,
                          check_cancelled: Callable[[], None] | None = None) -> dict[str, Any]:
    """Plan without a controller. Validate all pending targets before any slot is opened."""
    snap = obs.attack_snapshot or {}
    tracks = snap.get("tracks") or []
    owned = set(owned_ids)
    result = {"plan": None, "targets": [], "requires_live_verification": True}

    def fail(reason):
        return dict(result, failed_reason=reason)

    if len(tracks) != 5:
        return fail("missing_five_track_snapshot")
    if not all(isinstance(t, (tuple, list)) and len(t) == 2 and all(t) for t in tracks):
        return fail("unresolved_track")
    outcomes = snap.get("slot_outcomes") or ["pending"] * 5
    if len(outcomes) != 5 or any(o not in ("win", "loss", "pending") for o in outcomes):
        return fail("invalid_slot_outcomes")
    if "pending" not in outcomes or outcomes.count("win") >= 3:
        return fail("no_pending_slots")
    reserved = set(snap.get("round_used_cars") or ())
    slot_used = snap.get("slot_used_cars") or [None] * 5
    if len(slot_used) != 5:
        return fail("invalid_used_slots")
    reserved.update(car for car in slot_used if car)
    if not owned:
        return fail("no_owned_garage_profile")
    plan = planner.plan_td_auto_first(
        [tuple(t) for t in tracks], obs.selected_zone or zone_default, owned - reserved,
        opponent_times=snap.get("opponent_times"), slot_outcomes=snap.get("slot_outcomes"),
        round_used_cars=reserved, slot_used_cars=slot_used, check_cancelled=check_cancelled,
        td_live_scores=td_live_scores, stars_map=stars_map, star_hints=star_hints, limit=3,
    )
    result["plan"] = plan
    if not plan.get("plans"):
        return fail("no_feasible_attack_plan")
    slots = plan["plans"][0].get("slots") or []
    if (any(type(s.get("slot")) is not int for s in slots)
            or [s.get("slot") for s in slots] != [1, 2, 3, 4, 5]):
        return fail("invalid_slot_order")
    classes = {r["id"]: r.get("class") for r in vehicle_catalog if r.get("id")}
    if len(classes) != len(vehicle_catalog):
        return fail("ambiguous_catalog")
    reserved.update(s["vehicle_id"] for s in slots
                    if s.get("outcome") in ("win", "loss") and s.get("vehicle_id"))
    targets, seen = [], set(reserved)
    for entry, track, observed in zip(slots, tracks, outcomes):
        n = entry["slot"]
        if entry.get("track") != {"big": track[0], "small": track[1]}:
            return fail(f"slot_{n}_track_mismatch")
        outcome = entry.get("outcome", "pending")
        if outcome != observed:
            return fail(f"slot_{n}_outcome_mismatch")
        if outcome in ("win", "loss"):
            continue
        vid = entry.get("vehicle_id")
        if outcome != "pending" or not vid or vid not in owned or classes.get(vid) not in CLASS_X:
            return fail(f"slot_{n}_unavailable_vehicle")
        if vid in seen:
            return fail(f"slot_{n}_duplicate_vehicle")
        seen.add(vid)
        targets.append(dict(entry, vehicle_class=classes[vid]))
    if not targets:
        return fail("no_pending_slots")
    return dict(result, targets=targets, failed_reason=None)


def _attack_words(context, image, roi, *, ocr, guard, stage):
    """Honor the old full-screen sentinel and the actual expanded canvas equally."""
    canvas = full_frame_roi(image)
    full = roi is None or tuple(roi) in (FULL, canvas)
    words = ocr(context, image, canvas if full else roi)
    if full and guard is not None:
        from .gauntlet_guard import garage_edge_words
        sample = guard.observe(image, words, "attack_" + stage)
        if stage == "scan":
            words = garage_edge_words(image, words)
        reject_risk(sample, words=words)
    return words


def make_attack_lineup_hook(
    *,
    planner: MEAStrategyPlanner,
    vehicle_catalog: list[dict[str, Any]],
    owned_ids: Iterable[str],
    strategy_catalog: RaceStrategyCatalog | None = None,
    zone_default: str = "五区",
    max_pages: int = 25,
    allow_auto_select_fallback: bool = False,
    verify_slot_geometry: bool = True,
    evidence_dir: Path | None = None,
    position_index: DuelPositionIndex | None = None,
    scan_fn: Callable[..., dict[str, Any]] = scan_duel_vehicles,
    capture_fn: Callable[[Any], Any] = frame_of,
    ocr_fn: Callable[[Any, Any, tuple[int, int, int, int]], list[dict[str, Any]]] = ocr_roi,
    sleep: Callable[[float], None] = time.sleep,
    state: AttackLineupHookState | None = None,
) -> Callable[[Any, GauntletObservation, GauntletStepDecision], bool]:
    """Bind the verified challenge path. Legacy switches cannot bypass proof.

    A game-generated lineup cannot be credited as five verified assignments.
    Missing plans therefore stop before input even if an older caller requested
    automatic selection. Geometry is mandatory for all callers.
    """
    del allow_auto_select_fallback, verify_slot_geometry
    if type(max_pages) is not int or not 1 <= max_pages <= 50:
        raise ValueError("max_pages must be 1..50")
    hook_state = state if state is not None else AttackLineupHookState()
    owned_set = set(owned_ids)
    if position_index is not None and owned_set != set(position_index.cars):
        raise ValueError("position index belongs to a different garage")
    # A hook is bound to one run/account. Never write observed stars to a
    # user profile or import them into the next account's allocation.
    live_stars = {}
    td_live_scores = (
        strategy_catalog.extract_td_live_scores(allowed_statuses=("verified_live", "scouted"))
        if strategy_catalog is not None
        else None
    )

    @GuardedHook
    def _hook(context: Any, obs: GauntletObservation, decision: GauntletStepDecision, *, guard=None) -> bool:
        del decision
        hook_state.pending_models = False
        hook_state.assigned_slots.clear()
        hook_state.failed_reason = None
        hook_state.used_auto_select_fallback = False

        hook_state.last_plan = None
        hook_state.guard = None
        failure = None

        def capture(ctx):
            if guard is None:
                return capture_fn(ctx)
            return guard.capture("attack_" + runner.stage, source=capture_fn)

        def read(ctx, image, roi):
            nonlocal failure
            try:
                # A digit reread covers its entire magnified patch, never a
                # second screen. Only a previously guarded capture may supply it.
                if (runner.frame is not None and image is not runner.frame
                        and runner.full_rows and roi is not None
                        and tuple(roi) == full_frame_roi(image) and roi[2] < 1280 and roi[3] < 720):
                    return ocr_fn(ctx, image, roi)
                return _attack_words(ctx, image, roi, ocr=ocr_fn, guard=guard, stage=runner.stage)
            except Halt as exc:
                # Even a nested scanner that catches the exception must not retry.
                failure = exc
                runner.block(exc.reason)

        runner = AttackSlotRunner(
            context, catalog=vehicle_catalog, owned=owned_set, scan_fn=scan_fn,
            capture_fn=capture, ocr_fn=read, sleep=sleep, max_pages=max_pages,
            evidence_dir=evidence_dir if guard is None else None, position_index=position_index)
        hook_state.slot_reports = runner.trace
        try:
            runner.check()
            if obs.screen is not GauntletScreenState.ATTACK_SQUAD or obs.popup is not None:
                runner.block("not_attack_squad")
            snap = obs.attack_snapshot or {}
            times = snap.get("opponent_times") or ()
            runner.active_challenge = (obs.tickets_cur == 0 and snap.get("layout") == "challenge"
                                       and snap.get("complete") is True and len(times) == 5
                                       and all(type(t) in (int, float) and 5 <= t <= 180 for t in times)
                                       and "mea_map_layout" in obs.evidence_sources)
            if obs.tickets_cur is not None and obs.tickets_cur <= 0 and not runner.active_challenge:
                runner.block("no_tickets")
            # The solver can visit thousands of branches. Poll the native
            # tasker at most once per 40 ms while it is computing.
            next_poll = 0.0
            def check_planning():
                nonlocal next_poll
                now = time.monotonic()
                if now >= next_poll:
                    runner.check()
                    next_poll = now + .04

            measured, hints = position_index.star_maps(live_stars) if position_index else ({}, {})
            preview = preview_attack_lineup(obs, planner=planner, vehicle_catalog=vehicle_catalog,
                                            owned_ids=owned_set, zone_default=zone_default,
                                            td_live_scores=td_live_scores, check_cancelled=check_planning,
                                            stars_map=measured, star_hints=hints)
            hook_state.last_plan = preview["plan"]
            runner.check()
            if preview["failed_reason"]:
                runner.block(preview["failed_reason"])
            for target in preview["targets"]:
                runner.check()
                vid = target["vehicle_id"]
                if vid in measured:
                    target.update(planning_stars=measured[vid], expected_stars=measured[vid],
                                  star_source="detail" if vid in live_stars else "configured")
                elif vid in hints:
                    target.update(planning_stars=hints[vid],
                                  star_source="band" if position_index.cars[vid].band_stars else "tier")
                runner.assign(target)
                runner.check()
                # scan() has already checked the two detail frames and all
                # three vehicle identities. A pre-filled slot has no such read.
                report = runner.trace[-1]
                if (position_index and report.get("scan_status") == "assigned"
                        and report.get("stars_rechecked") is True):
                    lit = position_index.checked_stars(vid, report.get("stars_lit"), report.get("star_slots"))
                    if lit is not None:
                        live_stars[vid] = lit
                hook_state.assigned_slots.append({
                    "slot": target["slot"], "vehicle_id": target["vehicle_id"],
                    "vehicle_class": target["vehicle_class"], "track": target["track"],
                    "status": runner.trace[-1]["status"],
                })
            hook_state.pending_models = True
            return True
        except Exception as exc:
            reason = str(exc) if isinstance(exc, LineupBlocked) else f"lineup_error:{type(exc).__name__}"
            if stopping(context):
                reason = "stopped"
            hook_state.failed_reason = reason
            hook_state.guard = runner.evidence(reason)
            if guard is not None:
                if failure is not None:
                    raise failure
                raise Halt("attack_lineup:" + reason, "stop_hook_failed") from exc
            return False

    return _hook


@dataclass
class TDRaceHookState:
    """Inspectable trace of every race run executed by the Gauntlet race hook."""

    # Zero-based last verified race within this series. None never implies slot 1.
    current_race_slot: int | None = None
    plan_identity: tuple = ()
    planned_tracks: list[tuple[str, str] | None] = field(default_factory=list)
    summaries: list[dict[str, Any]] = field(default_factory=list)

    trial_models: dict[int, str] = field(default_factory=dict)

    def reset_series(self) -> None:
        self.trial_models.clear()
        self.current_race_slot = None
        self.plan_identity = ()
        self.planned_tracks.clear()


def _slot_plan(items):
    """Use explicit one-based keys. Missing or duplicate slots invalidate the binding."""
    if not isinstance(items, list) or len(items) != 5:
        return []
    pairs = {}
    for item in items:
        if not isinstance(item, dict):
            return []
        slot = item.get("slot")
        if type(slot) is not int or not 1 <= slot <= 5 or slot in pairs:
            return []
        track = item.get("track")
        pairs[slot] = None
        if item.get("strategy_found") is True and isinstance(track, str) and track.count("/") == 1:
            city, leaf = track.split("/")
            if city.strip() and leaf.strip():
                pairs[slot] = (city, leaf)
    return [pairs[i] for i in range(1, 6)]


def _bind_race_strategy(decision, state, catalog, allowed):
    """A new series or any disagreement invalidates the previous route plan."""
    meta = decision.metadata
    action = decision.action
    slot = meta.get("race_slot")
    if action is not GauntletActionKind.ADVANCE_BO5_NEXT_RACE:
        state.reset_series()
    # Improvement races compare the player's previous and new defenses.
    # Never bind a ranked defense to ordinary qualification or attack receipts.
    ranked = meta.get("series_kind") == "ranked_defense" and "ranked_defense" in meta
    if type(slot) is not int or not 1 <= slot <= 5 or (not ranked and meta.get("series_kind") != "attack"):
        state.reset_series()
        return None, "no_attack_slot"
    plan = _slot_plan(meta.get("strategies"))
    identity = tuple(tuple(i.get(k) for k in ("slot","track","event_id","strategy_hash","status"))
                     for i in sorted(meta["strategies"], key=lambda i:i["slot"])) if plan else ()
    if ranked:
        from .gauntlet_ranked_defense import lineup_identity
        lineup = lineup_identity(meta["ranked_defense"], plan)
        if not lineup or action not in (GauntletActionKind.START_QUALIFICATION_RACES,
                                        GauntletActionKind.ADVANCE_BO5_NEXT_RACE):
            state.reset_series()
            return None, "unverified_continuation"
        identity += (lineup,)
    if ranked and action is GauntletActionKind.START_QUALIFICATION_RACES:
        if slot != 1 or meta.get("result_slot") is not None:
            return None, "unverified_continuation"
        state.planned_tracks = plan
        state.plan_identity = identity
    elif action is GauntletActionKind.START_ATTACK_RACE:
        advice = meta.get("attack_advice") or {}
        if (not plan or advice.get("unplayed_slots") != list(range(slot, 6))
                or advice.get("unknown_slots") != []):
            return None, "unverified_attack_order"
        state.planned_tracks = plan
        state.plan_identity = identity
    elif (not plan or identity != state.plan_identity or plan != state.planned_tracks or type(meta.get("result_slot")) is not int
          or not 2 <= slot <= 5 or meta["result_slot"] != slot - 1 or state.current_race_slot != slot - 2):
        state.reset_series()
        return None, "unverified_continuation"
    if meta.get("control_score_idle") is True:
        return None, "control_score_idle"
    pair = plan[slot - 1]
    if pair is None:
        return None, "missing_strategy"
    doc = catalog.get(*pair, allowed_statuses=allowed, allow_leaf_fallback=False)
    if ranked and doc is not None:
        from .gauntlet_trial import fingerprint
        item = next(i for i in meta["strategies"] if i["slot"]==slot)
        if (item.get("strategy_hash") != fingerprint(doc)[:12]
                or item.get("status") != doc.get("status") or item.get("event_id") != doc.get("event_id")):
            state.reset_series()
            return None, "strategy_not_allowed_or_unmatched"
    return (doc, "matched") if doc is not None else (None, "strategy_not_allowed_or_unmatched")


def _verified_trial_models(rows, identity):
    """Bind only a complete, independently read-back lineup to this exact series."""
    names = {"car_3e780fbcb818eaa2": "PEUGEOT 9X8", "car_db01e0aad4ce9a8f": "MCLAREN SPEEDTAIL"}
    if len(identity) != 5 or len(rows) != 5 or len({r["vehicle_id"] for r in rows}) != 5:
        return {}
    result = {}
    for row, (slot, track, *_) in zip(rows, identity):
        actual = row["track"]
        if (row["slot"] != slot or row["status"] not in ("assigned", "already_verified")
                or track != f"{actual['big']}/{actual['small']}"):
            return {}
        if row["vehicle_id"] in names:
            result[slot] = names[row["vehicle_id"]]
    return result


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
    attack_state: AttackLineupHookState | None = None,
    capture_fn=frame_of,
    ocr_fn=ocr_roi,
    sleep=time.sleep,
    evidence_dir: Path | None = None,
) -> Callable[[Any, GauntletStepDecision], bool]:
    """Build a ``race_runner_hook`` dispatching each BO5 race to ``run_td_strategy_race``."""
    hook_state = state if state is not None else TDRaceHookState()

    from uuid import uuid4
    from .training_tape import TrainingTape
    session = uuid4().hex

    def _build_reader(assets) -> TDHudReader:
        if hud_reader_factory is not None:
            return hud_reader_factory()
        tpl_path = resolve_progress_template_path(assets)
        return TDHudReader(
            tpl_path,
            detect_icons=wait_for_icons or enable_aerial_guard or smart_drive_fallback,
            detect_minimap=smart_drive_fallback,
        )

    @GuardedHook
    def _hook(context: Any, decision: GauntletStepDecision, *, guard=None, verify_return=None) -> bool:
        io = guard or DailyGuard(context, capture_fn, ocr_fn, sleep, evidence_dir)
        monitor = RaceMonitor(io, decision)
        assets, data = session_roots(context, root)
        overlay = ReceiptOverlay(context, io.wait)
        slot = decision.metadata.get("race_slot")
        if type(slot) is not int or not 1 <= slot <= 5:
            slot = None
        control_idle = decision.metadata.get("control_score_idle") is True
        trace = dict(race_slot=slot, action=decision.action.value,
                     control_score_idle=control_idle, verified=False)
        hook_state.summaries.append(trace)
        tape = None
        try:
            io.check()
            if decision.action not in (GauntletActionKind.START_ATTACK_RACE,
                                       GauntletActionKind.START_QUALIFICATION_RACES,
                                       GauntletActionKind.ADVANCE_BO5_NEXT_RACE):
                raise Halt("not_a_race_action")
            doc, trace["binding"] = _bind_race_strategy(
                decision, hook_state, strategy_catalog, allowed_strategy_statuses)
            io.check()
            if attack_state and attack_state.pending_models:
                attack_state.pending_models = False
                if decision.action is GauntletActionKind.START_ATTACK_RACE and slot == 1:
                    hook_state.trial_models = _verified_trial_models(
                        attack_state.assigned_slots, hook_state.plan_identity)
            from .gauntlet_trial import trial_strategy
            item = next((i for i in decision.metadata.get("strategies") or []
                         if isinstance(i, dict) and i.get("slot") == slot), {})
            details = {k: item.get(k) for k in ("track","event_id","status","strategy_hash","catalog_found","status_allowed")}
            details.update(slot=slot, binding=trace["binding"])
            if trace["binding"] == "missing_strategy":
                details["reason"] = ("unrecognized_track" if not item.get("track") else
                                     "status_blocked" if item.get("catalog_found") else "no_strategy")
            trace["pre_race"] = details
            if trace["binding"] == "matched":
                doc = trial_strategy(data, doc, details, arena_model=hook_state.trial_models.get(slot))
            reader = _build_reader(assets)
            io.check()
            capture = monitor.capture
            drive = None
            if root is not None and race_fn is run_td_strategy_race:
                tape = TrainingTape(doc, keep_images=False, wait_for_icons=wait_for_icons,
                                    smart_drive_fallback=smart_drive_fallback and not control_idle,
                                    enable_aerial_guard=enable_aerial_guard and not control_idle)
                if decision.metadata.get("series_kind") in ("attack", "qualification", "ranked_defense") and not control_idle:
                    from .gauntlet_drive import AttackDriveCheck, drive_label
                    drive = trace["drive_check"] = tape.settings["drive_check"] = {}
                    capture = AttackDriveCheck(monitor, drive_label(assets), drive, tape).capture
            summary = race_fn(
                context, doc, **({"training_tape": tape} if tape is not None else {}), hud_reader=reader, wait_for_icons=wait_for_icons,
                enable_aerial_guard=enable_aerial_guard and not control_idle,
                smart_drive_fallback=smart_drive_fallback and not control_idle,
                max_duration_s=max_duration_s, start_timeout_s=start_timeout_s,
                post_race_missing_s=post_race_missing_s,
                capture_fn=capture, on_hud_gap=lambda frame: overlay.gap(
                    frame, lambda: monitor.capture(context), monitor.on_hud_gap), sleep=io.wait,
                zero_progress_grace_s=45.0, verify_settlement=True,
            )
            monitor.check()
            trace.update(summary.to_dict())
            if overlay.hide() and monitor.inspected is None and monitor.frame is not None:
                monitor.capture(context)
            monitor.verify(summary)
            if verify_return is not None:
                verify_return(monitor.check_result)
            io.check()
            hook_state.current_race_slot = slot - 1 if slot is not None else None
            trace["verified"] = True
            if drive is not None:
                from .gauntlet_drive import record_drive_feedback
                record_drive_feedback(io, tape, drive, details.get("track"))
            return True
        except Exception as exc:
            hook_state.reset_series()
            if stopping(context):
                failure = Halt("tasker_stopping", "stopped")
            elif isinstance(exc, Halt):
                failure = exc
            else:
                failure = Halt("race_runner_error:" + type(exc).__name__, "stop_hook_failed")
            if "status" in trace:
                trace.update(driver_status=trace["status"], driver_reason=trace["stop_reason"])
            trace.update(status=failure.status, stop_reason=failure.reason)
            if guard is not None:
                raise failure
            if failure.status != "stopped":
                trace["guard"] = io.evidence(failure.status, failure.reason)
            return False
        finally:
            overlay.restore()
            if tape is not None and not stopping(context):
                ok = trace["verified"]
                row = dict(round=slot, tape_id=uuid4().hex, race_summary=trace,
                           entered=trace.get("race_started") is True, race_finished=ok,
                           result_confirmed=ok, returned=ok, settled=ok,
                           status="completed" if ok else "unverified",
                           strategy_decision=trace.get("binding"),
                           result_evidence=dict(action=trace["action"], slot=slot, pre_race=trace.get("pre_race"),
                               results={k.value: v for k, v in monitor.results.items()},
                               reason=trace.get("stop_reason"), **getattr(io, "race_evidence", {})))
                evidence = row["result_evidence"]
                if ok and verify_return is not None and evidence.get("won") is True and trace.get("drive_check", {}).get("blocked"):
                    trace["certification_skipped"] = "unresponsive_controls"
                elif ok and verify_return is not None and evidence.get("won") is True:
                    from .gauntlet_certification import record_win
                    try:
                        trace["route_promoted"] = record_win(data, doc, evidence, trace)
                    except (OSError, ValueError, TypeError, KeyError) as exc:
                        trace["certification_error"] = type(exc).__name__
                if evidence.get("series") in ("attack", "qualification", "ranked_defense") and ok:
                    row["settlement_rewards"] = dict(race_time=evidence.get("race_time"))
                    row["recognized_track"] = dict(city=evidence.get("city"), track=evidence.get("track"),
                                                   method=evidence["series"] + "_result")
                    if evidence.get("car_words"):
                        from .vehicle_screen import match_vehicle
                        try:
                            vehicles = json.loads((assets / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
                            car = match_vehicle(evidence["car_words"], vehicles)
                            if car and car["confidence"] >= .98:
                                row["selection"] = dict(card=dict(vehicle_id=car["id"], vehicle_title=car["title"]))
                        except (OSError, ValueError, KeyError, TypeError):
                            evidence["car_unverified"] = True
                if (decision.metadata.get("series_kind")=="ranked_defense" and slot
                        and decision.metadata.get("ranked_defense") and trace.get("binding")=="matched"):
                    row["result_evidence"]["planned_slot"] = decision.metadata["ranked_defense"][slot-1]
                elif decision.metadata.get("series_kind") == "qualification" and slot:
                    try:
                        plan = json.loads((data / "debug/duel_defense_plan_live.json").read_bytes())
                        assigned = plan["slots"][slot - 1]
                        if assigned["slot"] == slot:
                            row["result_evidence"]["planned_slot"] = assigned
                    except (OSError, KeyError, IndexError, ValueError, TypeError):
                        pass
                trace["tape"] = tape.save(context, data / "debug", session, "gauntlet", row)

    return _hook


def build_default_gauntlet_hooks(
    root: Path,
    *,
    strategy_data: dict[str, Any],
    strategy_catalog: RaceStrategyCatalog,
    vehicle_class: str = "D",
    mixed_defense: bool = True,
    zone_default: str = "五区",
    allow_auto_select_fallback: bool = False,
    allowed_strategy_statuses: tuple[str, ...] = DEFAULT_ALLOWED_LIVE_STATUSES,
    wait_for_icons: bool = False,
    enable_aerial_guard: bool = True,
    smart_drive_fallback: bool = True,
    garage_path: Path | None = None,
    garage_account_label: str | None = None,
    garage_scan_id: str | None = None,
    check_stopping: Callable[[], bool] = lambda: False,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Assemble all three production hooks ready to pass to ``run_gauntlet_daily_loop``."""
    vehicle_catalog = json.loads(
        (root / "data/generated/vehicle_catalog.json").read_text(encoding="utf-8")
    )["vehicles"]
    state_root = data_root if data_root is not None else root
    mobile = state_root != root
    if mobile:
        if garage_account_label or garage_scan_id or garage_path is not None or allow_auto_select_fallback:
            raise ValueError("移动端仅使用本机核验的车辆")
        garage_path = state_root / "config/garage.json"
        if not garage_path.is_file():
            raise ValueError("当前设备没有已核验车库，未刷新或扣券")
    position_index = load_position_index(
        root, vehicle_catalog, garage_path=garage_path, account_label=garage_account_label,
        scan_id=garage_scan_id, stopping=check_stopping)
    owned_ids = set(position_index.cars)
    # The qualifier uses only timed expert entries, without the attack-only TD reserves.
    expert = (ExpertDefense(MEAStrategyPlanner(strategy_data, respect_garage_stars=True), position_index, zone_default)
              if mixed_defense and vehicle_class == "D" else None)
    planner = MEAStrategyPlanner(strategy_data, respect_garage_stars=True)
    add_td_reserves(planner, root, vehicle_catalog, owned_ids)

    defense_reports: list[dict[str, Any]] = []
    attack_state = AttackLineupHookState()
    race_state = TDRaceHookState()

    return {
        "defense_setup_hook": None if mobile else make_defense_setup_hook(
            root,
            vehicle_class=vehicle_class,
            mode="apply",
            report_sink=defense_reports,
            expert=expert,
        ),
        "attack_lineup_hook": make_attack_lineup_hook(
            planner=planner,
            vehicle_catalog=vehicle_catalog,
            owned_ids=owned_ids,
            strategy_catalog=strategy_catalog,
            zone_default=zone_default,
            allow_auto_select_fallback=allow_auto_select_fallback,
            state=attack_state,
            position_index=position_index,
            evidence_dir=state_root / "debug" / "gauntlet-guards",
        ),
        "race_runner_hook": make_td_race_runner_hook(
            root=root,
            strategy_catalog=strategy_catalog,
            allowed_strategy_statuses=allowed_strategy_statuses,
            wait_for_icons=wait_for_icons,
            enable_aerial_guard=enable_aerial_guard,
            smart_drive_fallback=smart_drive_fallback,
            attack_state=attack_state, state=race_state, start_timeout_s=210.0, max_duration_s=480.0,
            evidence_dir=state_root / "debug" / "gauntlet-guards",
        ),
        "defense_reports": defense_reports,
        "attack_state": attack_state,
        "race_state": race_state,
        "owned_count": len(owned_ids),
    }
