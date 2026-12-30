"""Pure Gauntlet attack lineup planning and validation."""
from __future__ import annotations

import time
from typing import Any, Callable, Iterable

from .duel_vehicle_runtime import CLASS_X
from .gauntlet_daily_fsm import GauntletObservation
from .mea_strategy import MEAStrategyPlanner


def planning_checkpoint(check):
    """Poll cancellation during the search without calling the device every branch."""
    next_poll = 0.0

    def checkpoint():
        nonlocal next_poll
        now = time.monotonic()
        if now >= next_poll:
            check()
            next_poll = now + .04

    return checkpoint


def preview_attack_lineup(obs: GauntletObservation, *, planner: MEAStrategyPlanner,
                          vehicle_catalog: list[dict[str, Any]], owned_ids: Iterable[str],
                          zone_default: str = "五区", td_live_scores=None, stars_map=None,
                          star_hints=None, telemetry_store=None,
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
    if telemetry_store is not None:
        try:
            targets = _annotate(targets, vehicle_catalog, owned - reserved, telemetry_store)
        except Exception:
            pass  # Optional personal history cannot invalidate a verified lineup.
    return dict(result, targets=targets, failed_reason=None)


def _annotate(targets, catalog, available, store):
    """Advisory alternatives only. Do not substitute or reorder the verified BO5 slots."""
    from .engine.gauntlet_telemetry import recommend_gauntlet_cars

    records = list(store.read())
    assigned = {target["vehicle_id"] for target in targets}
    cars = [car for car in catalog if car["id"] in available and car.get("class") in CLASS_X]
    annotated = []
    for target in targets:
        track = target["track"]
        blocked = assigned - {target["vehicle_id"]}
        choices = recommend_gauntlet_cars((track["big"], track["small"]),
                                          (car for car in cars if car["id"] not in blocked), records)
        best = choices[0]
        annotated.append(dict(target, recommendations=choices,
                              recommendation_summary=f"{best['vehicle_id']} · {best['reason']}"))
    return annotated
