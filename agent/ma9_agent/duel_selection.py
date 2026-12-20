"""Offline five-track Duel planning; no game input or purchase actions."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Iterable


ZONES = ("五区", "四区")
CLASS_ORDER = ("R", "S", "A", "B", "C", "D")


def _star_ranks(row, cap, top):
    """Reject incomplete or contradictory curves, including legacy CSV rows."""
    if not cap or cap > 6 or row.get("max_stars") != str(cap):
        return ()
    try:
        ranks = tuple(int(row[f"star_{i}_rank"]) for i in range(1, cap + 1))
    except (KeyError, TypeError, ValueError):
        return ()
    if ranks[0] <= 0 or ranks[-1] != top or any(a >= b for a, b in zip(ranks, ranks[1:])):
        return ()
    return ranks


def stock_floor(row):
    raw = row.get("rank_base", "")
    return max(100, int(raw)) if raw and raw.isdigit() else 100


def duel_limits(root: Path, *, include_base=False) -> dict:
    """Use only unique CN catalog titles. A card's denominator is tier-specific."""
    from .mp_car_selection import _cn_rank_catalog_path
    path = _cn_rank_catalog_path(root)
    if not path.is_file():
        return {}
    limits = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["title"]
            top = int(row["score"])
            cap = row["stars_symbol"].count("★") or None
            entry = (top, cap, row["class"], _star_ranks(row, cap, top))
            if include_base:
                entry += (stock_floor(row),)
            limits[key] = None if key in limits else entry
    return limits


def duel_strength(card, limits, *, rating=None):
    """Report observed upgrades without assigning hypothetical equivalent stars."""
    vehicle = card["vehicle"]
    bound = limits.get(vehicle.get("title"))
    raw = card.get("performance") or []
    current = rating if rating is not None else raw[0] if raw else None
    tier = raw[1] if len(raw) > 1 else None
    lit, slots = card.get("stars_lit"), card.get("star_slots")
    result = dict(current=current, tier_limit=tier, stars_lit=lit, star_slots=slots,
                  full_rank=None, full_stars=None, gap_to_full=None, gap_to_tier=None,
                  catalog_tier_limit=None, gap_to_catalog_tier=None)
    if not bound or bound[2] != card["class"]:
        return dict(result, status="catalog_unknown")
    top, cap, _ = bound[:3]
    ranks = bound[3] if len(bound) > 3 else ()
    result.update(full_rank=top, full_stars=cap)
    if type(current) is not int or not 100 <= current <= top:
        return dict(result, status="rating_unverified")
    result["gap_to_full"] = top - current
    if tier is not None:
        if type(tier) is not int or not current <= tier <= top:
            return dict(result, status="tier_conflict")
        result["gap_to_tier"] = tier - current
    if not cap or type(lit) is not int or type(slots) is not int:
        return dict(result, status="stars_unverified")
    if slots != cap or not 1 <= lit <= slots:
        return dict(result, status="stars_conflict")
    if ranks:
        expected = ranks[lit - 1]
        result["catalog_tier_limit"] = expected
        if current > expected or (tier is not None and tier != expected):
            return dict(result, status="tier_conflict")
        result["gap_to_catalog_tier"] = expected - current
    if lit == cap:
        return dict(result, status="full_rank" if current == top else "full_stars_below_max")
    return dict(result, status="partial_stars")


def _repair_descending_ratings(cards: list[dict[str, Any]]) -> list[int] | None:
    """Recover a clipped leading thousands digit using the UI's sort order.

    The Duel garage is authoritative and sorted from high to low. OCR
    occasionally reads 1,827 as 827.  Treat a sub-1000 reading as ambiguous
    and choose the least correction that makes the complete sequence
    non-increasing. Genuine low ratings remain unchanged when order permits.
    """
    states: dict[int, tuple[tuple[int, int], list[int]]] = {}
    for index, card in enumerate(cards):
        performance = card.get("performance")
        if not performance or not isinstance(performance[0], int):
            return None
        raw = performance[0]
        maximum = performance[1] if len(performance) > 1 else None
        candidates = [raw]
        if raw < 1000:
            candidates.extend(raw + 1000 * prefix for prefix in range(1, 10)
                              if raw + 1000 * prefix <= (maximum or 10000))
        next_states: dict[int, tuple[tuple[int, int], list[int]]] = {}
        for candidate in dict.fromkeys(candidates):
            correction = candidate - raw
            step_cost = (int(correction != 0), correction)
            if index == 0:
                next_states[candidate] = (step_cost, [candidate])
                continue
            choices = [
                ((cost[0] + step_cost[0], cost[1] + step_cost[1]), [*path, candidate])
                for previous, (cost, path) in states.items() if previous >= candidate
            ]
            if choices:
                next_states[candidate] = min(choices, key=lambda item: item[0])
        states = next_states
        if not states:
            return None
    return min(states.values(), key=lambda item: item[0])[1]


def load_reference(path: Path) -> dict[str, Any]:
    reference = json.loads(path.read_text(encoding="utf-8"))
    if reference.get("schema_version") != 1 or reference.get("candidate_tier") != "自动":
        raise ValueError(f"unsupported Duel reference: {path}")
    return reference


def _dominates(left: tuple[int, ...], right: tuple[int, ...]) -> bool:
    return all(a <= b for a, b in zip(left, right)) and any(
        a < b for a, b in zip(left, right))


def plan_attack(
    tracks: Iterable[tuple[str, str]],
    zone: str,
    owned_ids: set[str],
    reference: dict[str, Any],
    catalog: dict[str, Any],
    *,
    unavailable_ids: set[str] | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Rank mutually exclusive assignments from the source's Auto lists.

    A returned full plan is an offline candidate, not permission to press Start:
    the live UI still has to verify ownership, fuel and each selected slot.
    """
    if zone not in ZONES:
        raise ValueError(f"unsupported Duel zone: {zone}")
    requested = list(tracks)
    if len(requested) != 5:
        raise ValueError("Duel attack requires exactly five tracks")
    if limit < 1:
        raise ValueError("limit must be positive")
    excluded = unavailable_ids or set()
    track_index = {(row["big"], row["small"]): row for row in reference["tracks"]}
    vehicles = {row["id"]: row for row in catalog["vehicles"]}
    groups: list[list[tuple[str, int]]] = []
    gaps: list[dict[str, Any]] = []
    for slot, pair in enumerate(requested, 1):
        row = track_index.get(pair)
        if row is None:
            gaps.append({"slot": slot, "track": pair, "reason": "unknown_track"})
            groups.append([])
            continue
        ranked = row["zones"].get(zone, [])
        if not ranked:
            gaps.append({"slot": slot, "track": pair, "reason": "no_auto_candidates"})
        available = [(vehicle_id, priority) for priority, vehicle_id in enumerate(ranked)
                     if vehicle_id in owned_ids and vehicle_id not in excluded]
        if ranked and not available:
            gaps.append({"slot": slot, "track": pair, "reason": "no_confirmed_available_car"})
        groups.append(available)

    # A missing slot is still represented in the plan. This lets callers show
    # precisely which track needs more garage evidence or human intervention.
    schemes: list[tuple[tuple[str | None, ...], tuple[int, ...]]] = []
    chosen: list[str | None] = [None] * 5
    vector: list[int] = [99] * 5
    used: set[str] = set()

    def search(slot: int) -> None:
        if slot == 5:
            schemes.append((tuple(chosen), tuple(vector)))
            return
        for vehicle_id, priority in groups[slot]:
            if vehicle_id in used:
                continue
            chosen[slot], vector[slot] = vehicle_id, priority
            used.add(vehicle_id)
            search(slot + 1)
            used.remove(vehicle_id)
        chosen[slot], vector[slot] = None, 99
        search(slot + 1)

    search(0)
    # Retain only solutions that fill the greatest possible number of slots.
    # Pareto filtering then preserves different tradeoffs between the five maps.
    max_filled = max(sum(car is not None for car in cars) for cars, _ in schemes)
    front: list[tuple[tuple[str | None, ...], tuple[int, ...]]] = []
    for scheme in schemes:
        cars, priorities = scheme
        if sum(car is not None for car in cars) != max_filled:
            continue
        if any(_dominates(other[1], priorities) for other in front):
            continue
        front = [other for other in front if not _dominates(priorities, other[1])]
        front.append(scheme)
    front.sort(key=lambda item: (sum(item[1]), item[1],
                                 tuple(car or "" for car in item[0])))
    if max_filled < 5 and front:
        known_gap_slots = {gap["slot"] for gap in gaps}
        for slot, vehicle_id in enumerate(front[0][0], 1):
            if vehicle_id is None and slot not in known_gap_slots:
                gaps.append({"slot": slot, "track": requested[slot - 1],
                             "reason": "mutual_exclusion_shortage"})
    plans = []
    for cars, priorities in front[:limit]:
        plans.append({
            "slots": [
                {"track": {"big": big, "small": small},
                 "vehicle_id": vehicle_id,
                 "vehicle": vehicles[vehicle_id]["title"] if vehicle_id else None,
                 "priority": priority if vehicle_id else None}
                for (big, small), vehicle_id, priority in zip(requested, cars, priorities)
            ],
            "priority_sum": sum(priorities),
        })
    return {
        "zone": zone,
        "candidate_tier": "自动",
        "complete": max_filled == 5,
        "filled_slots": max_filled,
        "gaps": gaps,
        "plans": plans,
        "requires_live_vehicle_and_fuel_verification": True,
    }


def plan_weak_defense(
    catalog: dict[str, Any], owned_ids: set[str], score_csv: Path,
    *, min_d_cars: int = 3,
) -> dict[str, Any]:
    """Choose five confirmed-owned low-score D cars for pre-group defense.

    Scores are catalog maxima used only to rank weak cars. This does not
    estimate race times or assert that a car currently has fuel.
    """
    if min_d_cars < 0 or min_d_cars > 5:
        raise ValueError("min_d_cars must be between zero and five")
    with score_csv.open(encoding="utf-8-sig", newline="") as stream:
        scores = {row["title"].casefold(): int(row["score"])
                  for row in csv.DictReader(stream) if row["score"]}
    candidates = [row for row in catalog["vehicles"]
                  if row["id"] in owned_ids and row["class"] == "D"
                  and row["title"].casefold() in scores]
    candidates.sort(key=lambda row: (scores[row["title"].casefold()], row["title"]))
    selected = candidates[:5]
    return {
        "complete": len(selected) == 5 and len(selected) >= min_d_cars,
        "min_d_cars": min_d_cars,
        "confirmed_d_cars": len(selected),
        "slots": [{"vehicle_id": row["id"], "vehicle": row["title"],
                   "max_performance": scores[row["title"].casefold()]}
                  for row in selected],
        "requires_live_vehicle_and_fuel_verification": True,
    }


def plan_live_weak_defense(
    tracks: dict[str, Any], scan: dict[str, Any], *, vehicle_class: str = "D",
    preferred_ids: tuple[str, ...] = (), limits=None, expert_slots=(),
) -> dict[str, Any]:
    """Pair verified weak cars with all maps or the first three of a mixed defense.

    The game's current rating is authoritative here. Garage profiles and the
    static score CSV may be stale, so neither is used to exclude a visible car.
    This is a proposal only; each detail must still be checked before assignment.
    """
    if not tracks.get("complete") or len(tracks.get("tracks", [])) != 5:
        raise ValueError("five defense tracks were not verified")
    if vehicle_class not in CLASS_ORDER:
        raise ValueError("unsupported Duel vehicle class")
    if scan.get("status") not in {"edge_reached", "class_boundary",
                                  "class_ladder_complete"}:
        raise ValueError(f"{vehicle_class}-class garage scan did not reach its end")
    if expert_slots:
        if (vehicle_class != "D" or len(expert_slots) != 2
                or len({s["vehicle_id"] for s in expert_slots}) != 2
                or any(s.get("tier") != "高手" or s["slot"] != i or not s["vehicle_id"]
                       or s["class"] not in CLASS_ORDER or s["class"] == "D"
                       or any(s["track"][k] != tracks["tracks"][i-1][k] for k in ("big", "small"))
                       for i, s in enumerate(expert_slots, 4))):
            raise ValueError("擂台后两场的高手档配车与赛道不符")
    required = 5 - len(expert_slots)
    reserved = {s["vehicle_id"] for s in expert_slots}
    allowed_classes = CLASS_ORDER[CLASS_ORDER.index(vehicle_class):]
    candidates: dict[str, dict[str, Any]] = {}
    for card in scan.get("vehicles", []):
        vehicle = card.get("vehicle") or {}
        vehicle_id = vehicle.get("id")
        if card.get("class") not in allowed_classes or not vehicle_id or vehicle_id in reserved:
            continue
        candidates.setdefault(vehicle_id, card)
    if len(candidates) < required:
        if expert_slots:
            raise ValueError("下防需要三辆不同的 D 级车")
        raise ValueError(f"fewer than five distinct {vehicle_class}-or-lower cars were scanned")
    # Prefer the requested class, then fill any shortage from the next lower
    # classes.  Within each class the Duel list is already descending; repair
    # clipped OCR ratings per class before taking its weakest tail.
    weakest_pairs: list[tuple[dict[str, Any], int]] = []
    for candidate_class in allowed_classes:
        ordered = [card for card in candidates.values()
                   if card.get("class") == candidate_class]
        if not ordered:
            continue
        repaired = _repair_descending_ratings(ordered)
        if repaired is None:
            raise ValueError(
                f"{candidate_class}-class ratings contradict the game's ordering")
        needed = required - len(weakest_pairs)
        pairs = list(reversed(list(zip(ordered, repaired))))
        if preferred_ids and candidate_class == vehicle_class:
            # Apply preferences after repairing the original in-game sort.
            priority = {vid: i for i, vid in enumerate(preferred_ids)}
            pairs.sort(key=lambda pair: priority.get(pair[0]["vehicle"]["id"], len(priority)))
        weakest_pairs.extend(pairs[:needed])
        if len(weakest_pairs) == required:
            break
    weakest = [card for card, _rating in weakest_pairs]
    ratings = [rating for _card, rating in weakest_pairs]
    if any(rating < 100 for rating in ratings):
        raise ValueError(f"a weakest {vehicle_class} car has no trusted live rating")
    return {
        "strategy": ("three_d_two_expert" if expert_slots else "personal_then_weakest" if preferred_ids else
                     f"live_lowest_current_performance_{vehicle_class}_with_lower_fallback"),
        "preferred_ids": list(preferred_ids),
        "missing_preferred_ids": [vid for vid in preferred_ids if vid not in candidates],
        "vehicle_class": vehicle_class,
        "complete": True,
        "scan_status": scan["status"],
        "scanned_vehicles": len(candidates),
        "classes_used": list(dict.fromkeys(card["class"] for card in [*weakest, *expert_slots])),
        "slots": [
            {"slot": index, "track": {"big": track["big"], "small": track["small"]},
             "vehicle_id": card["vehicle"]["id"],
             "vehicle": card["vehicle"]["title"],
             "class": card["class"], "performance": rating,
             "max_performance": card["performance"][1],
             "scan_page": card.get("page"),
             "rating_repaired": rating != card["performance"][0],
             "stars_lit": card.get("stars_lit"),
             "star_slots": card.get("star_slots"),
             "strength": duel_strength(card, limits or {}, rating=rating),
             "requires_detail_verification": True}
            for index, (track, card, rating) in enumerate(
                zip(tracks["tracks"], weakest, ratings), 1)
        ] + list(expert_slots),
        "starts_race": False,
    }
