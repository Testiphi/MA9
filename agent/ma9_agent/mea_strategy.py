"""Pure-Python Gauntlet scoring, Pareto/Ranked lineup allocation, and BO5 matchup solver.
and BO5 Matchup (田忌赛马 Maximin) selection strategies for MA9.

Zero Node.js or third-party dependencies — safe to freeze inside ``ma9-agent.exe``.
Preserves exact semantics of MEA's ``race_scores.js``, ``selection_core.js``,
and ``allocator.js``, plus MA9-native vehicle-ID mapping and a TouchDrive-safe
``自动 → 高手(去特跑) → 理论(高氮高操)`` hybrid planner.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Iterable, Mapping


STAR_PENALTY_A = 0.00525
STAR_PENALTY_B = 0.001025
ZONES = ("五区", "四区")
TIERS = ("理论", "高手", "普通", "自动")
TIMED_TIERS = frozenset({"理论", "高手"})

_NUM_RE = re.compile(r"^\d+(?:\.\d+)?$")
_COLON_RE = re.compile(r"^(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")
_SUFFIX_RE = re.compile(r"\s*(?:s|sec|秒)$", re.IGNORECASE)


def _round_js(value: float, decimals: int = 3) -> float:
    """Decimal rounding for MA9's existing margin and display calculations."""
    quant = Decimal("1") if decimals <= 0 else Decimal("1." + "0" * decimals)
    return float(Decimal(str(value)).quantize(quant, rounding=ROUND_HALF_UP))


def _is_pos_finite(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def zone_key_of(zone: str | None) -> str:
    return "四区" if zone in ("zone4", "四区") else "五区"


# ---------------------------------------------------------------------------
# 1. race_scores.js port
# ---------------------------------------------------------------------------

def star_penalty(diff: float) -> float:
    return math.exp(STAR_PENALTY_A * diff + STAR_PENALTY_B * diff * diff)


def _star_time_seconds(value: float) -> float:
    """MEA race_scores.js uses +value.toFixed(3) on the binary result.

    Converting a float to its shortest string first can introduce an exact
    decimal tie. On the 2/6-star 25.79/24.80 curve the 5-star time must
    round to 25.047, not 25.048. Leave exact benchmark times untouched.
    """
    return float(Decimal.from_float(value).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def get_star_adjusted_score(
    data_points: Iterable[Mapping[str, Any]], user_stars: int | float
) -> float | None:
    pts = list(data_points or ())
    if not pts:
        return None
    pts.sort(key=lambda item: item["stars"])
    for item in pts:
        if item["stars"] == user_stars:
            return float(item["time"])
    lower = None
    upper = None
    for item in pts:
        if item["stars"] < user_stars:
            if lower is None or item["stars"] > lower["stars"]:
                lower = item
        elif item["stars"] > user_stars:
            if upper is None or item["stars"] < upper["stars"]:
                upper = item
    if lower is not None and upper is not None:
        ratio = (user_stars - lower["stars"]) / (upper["stars"] - lower["stars"])
        return _star_time_seconds(lower["time"] + (upper["time"] - lower["time"]) * ratio)
    if lower is not None:
        diff = user_stars - lower["stars"]
        return _star_time_seconds(lower["time"] / star_penalty(diff))
    if upper is not None:
        diff = upper["stars"] - user_stars
        return _star_time_seconds(upper["time"] * star_penalty(diff))
    return None


def _entry_car_name(raw: Mapping[str, Any]) -> str | None:
    if "name" in raw and isinstance(raw["name"], str):
        return raw["name"]
    cars = raw.get("cars")
    if isinstance(cars, list) and cars and isinstance(cars[0], dict):
        return cars[0].get("name")
    return None


def _entry_car_oc(raw: Mapping[str, Any]) -> bool:
    if "oc" in raw:
        return bool(raw["oc"])
    cars = raw.get("cars")
    if isinstance(cars, list) and cars and isinstance(cars[0], dict):
        return bool(cars[0].get("oc", False))
    return False


def _entry_car_stars(raw: Mapping[str, Any]) -> int:
    if "stars" in raw and raw["stars"] is not None:
        return int(raw["stars"])
    cars = raw.get("cars")
    if isinstance(cars, list) and cars and isinstance(cars[0], dict) and cars[0].get("stars") is not None:
        return int(cars[0]["stars"])
    return 6


def effective_time(
    entries: Iterable[Mapping[str, Any]],
    car_name: str,
    tier: str,
    user_stars: int,
    route_state: str = "all",
    only_sc: bool | None = None,
    oc_map: Mapping[str, bool] | None = None,
) -> float | None:
    routes: dict[str | None, list[dict[str, Any]]] = {}
    want_oc = bool((oc_map or {}).get(car_name) is True)
    for entry in entries or ():
        raw = entry.get("_raw", entry) if isinstance(entry, Mapping) else entry
        if not isinstance(raw, Mapping):
            continue
        if _entry_car_name(raw) != car_name or raw.get("time") is None:
            continue
        if _entry_car_oc(raw) != want_oc:
            continue
        sc = bool(raw.get("sc"))
        if only_sc is not None and sc != only_sc:
            continue
        if sc and (route_state == "off" or (route_state != "all" and raw.get("sc_type") != route_state)):
            continue
        rkey = (raw.get("sc_type") or "sc") if sc else None
        routes.setdefault(rkey, []).append({"stars": _entry_car_stars(raw), "time": float(raw["time"])})

    best: float | None = None
    for points in routes.values():
        if tier == "高手":
            t = get_star_adjusted_score(points, user_stars)
        else:
            highest = max(p["stars"] for p in points)
            t = min(p["time"] for p in points if p["stars"] == highest)
        if t is not None and (best is None or t < best):
            best = t
    return best


# ---------------------------------------------------------------------------
# 2. selection_core.js port
# ---------------------------------------------------------------------------

def star_range(rule: Mapping[str, Any] | None, zone: str) -> dict[str, int]:
    if not rule:
        return {"min": 1, "max": 6}
    z = "zone4" if zone in ("zone4", "四区") else "zone5"
    lo = int(rule.get("min") or 1)
    hi = int(rule.get("max") or 6)
    if z == "zone4" and rule.get("zone4Max") is not None:
        hi = int(rule["zone4Max"])
    return {"min": lo, "max": max(hi, lo)}


def car_stars(
    rule: Mapping[str, Any] | None,
    zone: str,
    saved: int | None = None,
    server: str = "cn",
) -> int:
    rng = star_range(rule, zone)
    if server == "global":
        return rng["max"]
    z = "zone4" if zone in ("zone4", "四区") else "zone5"
    if z == "zone5":
        fallback = rng["max"]
    else:
        fallback = int(rule["default"]) if (rule and rule.get("default") is not None) else 6
    if isinstance(saved, int) and not isinstance(saved, bool) and 1 <= saved <= 6:
        stars = saved
    else:
        stars = fallback
    return max(rng["min"], min(rng["max"], stars))


def build_original_groups(
    entries: Iterable[Mapping[str, Any]],
    *,
    tier: str,
    stars_for: Callable[[str], int],
    oc_map: Mapping[str, bool] | None = None,
    route_state: str = "off",
    include_times: bool = False,
) -> tuple[list[list[str]], dict[str, float | None]]:
    usable: list[Mapping[str, Any]] = []
    oc_lookup = oc_map or {}
    for entry in entries or ():
        raw = entry.get("_raw", entry) if isinstance(entry, Mapping) else entry
        if not isinstance(raw, Mapping):
            continue
        cname = _entry_car_name(raw)
        if not cname:
            continue
        if _entry_car_oc(raw) != (oc_lookup.get(cname) is True):
            continue
        if raw.get("sc") and (
            route_state == "off" or (route_state != "all" and raw.get("sc_type") != route_state)
        ):
            continue
        usable.append(raw)

    cars: list[str] = []
    seen: set[str] = set()
    for raw in usable:
        cname = _entry_car_name(raw)
        if cname and cname not in seen:
            seen.add(cname)
            cars.append(cname)

    times: dict[str, float | None] = {}
    scored: list[tuple[str, float | None]] = []
    for cname in cars:
        best = effective_time(
            usable,
            cname,
            tier,
            stars_for(cname),
            route_state,
            None,
            oc_lookup,
        )
        if include_times:
            times[cname] = best
        scored.append((cname, best))

    with_time = [item for item in scored if item[1] is not None]
    no_time = [item for item in scored if item[1] is None]
    with_time.sort(key=lambda item: item[1])  # Python Timsort is stable (matches JS Array.sort)
    groups = [[car] for car, _ in (*with_time, *no_time)]
    return groups, times


def prepare_map_candidates(
    tracks_entries: Iterable[Iterable[Mapping[str, Any]] | None],
    *,
    tier: str,
    stars_for: Callable[[str], int],
    oc_map: Mapping[str, bool] | None = None,
    route_states: Iterable[str] | None = None,
    include_times: bool = False,
) -> list[dict[str, Any]]:
    entries_list = list(tracks_entries)
    r_states = list(route_states) if route_states is not None else ["off"] * len(entries_list)
    maps_data: list[dict[str, Any]] = []
    for idx, entries in enumerate(entries_list):
        if entries is None:
            item: dict[str, Any] = {"groups": [], "car_to_priority": {}}
            if include_times:
                item["times"] = {}
            maps_data.append(item)
            continue
        rstate = r_states[idx] if idx < len(r_states) else "off"
        groups, times = build_original_groups(
            entries,
            tier=tier,
            stars_for=stars_for,
            oc_map=oc_map,
            route_state=rstate,
            include_times=include_times,
        )
        car_to_priority: dict[str, int] = {}
        for g_idx, group in enumerate(groups):
            for car in group:
                car_to_priority.setdefault(car, g_idx)
        item = {"groups": groups, "car_to_priority": car_to_priority}
        if include_times:
            item["times"] = times
        maps_data.append(item)
    return maps_data


# ---------------------------------------------------------------------------
# 3. allocator.js port (Pareto, Ranked Bitmask DP, Diagnostics, BO5 Matchup)
# ---------------------------------------------------------------------------

def dominates(a_vec: list[int] | tuple[int, ...], b_vec: list[int] | tuple[int, ...]) -> bool:
    at_least_one_better = False
    for a, b in zip(a_vec, b_vec):
        if a > b:
            return False
        if a < b:
            at_least_one_better = True
    return at_least_one_better


def generate_pareto_schemes(
    map_candidates: list[Mapping[str, Any]],
    owned_set: Iterable[str],
    max_schemes_limit: int = 20,
    no_car_priority: int = 99,
    *, check_cancelled: Callable[[], None] | None = None,
) -> list[dict[str, Any]]:
    n = len(map_candidates)
    if n == 0:
        return []
    owned = owned_set if isinstance(owned_set, (set, frozenset)) else set(owned_set)

    maps_data: list[tuple[list[list[str]], Mapping[str, int]]] = []
    optimistic: list[int] = []
    for cand in map_candidates:
        c2p = cand.get("car_to_priority") or cand.get("carToPriority") or {}
        fg = [[car for car in group if car in owned] for group in (cand.get("groups") or ())]
        maps_data.append((fg, c2p))
        best = no_car_priority
        for group in fg:
            for car in group:
                p = c2p.get(car, no_car_priority)
                if p < best:
                    best = p
        optimistic.append(best)

    pareto_front: list[dict[str, Any]] = []
    used_cars: set[str] = set()
    cur_assign: list[str | None] = [None] * n
    cur_vector: list[int] = [no_car_priority] * n

    def branch_dominated(idx: int) -> bool:
        for existing in pareto_front:
            ev = existing["vector"]
            strictly_better = False
            no_worse = True
            for i in range(n):
                bound = cur_vector[i] if i < idx else optimistic[i]
                if ev[i] > bound:
                    no_worse = False
                    break
                if ev[i] < bound:
                    strictly_better = True
            if no_worse and strictly_better:
                return True
        return False

    def backtrack(idx: int) -> None:
        nonlocal pareto_front
        if check_cancelled is not None:
            check_cancelled()
        if idx == n:
            for existing in pareto_front:
                if dominates(existing["vector"], cur_vector):
                    return
            pareto_front = [ex for ex in pareto_front if not dominates(cur_vector, ex["vector"])]
            pareto_front.append({"assignment": cur_assign.copy(), "vector": cur_vector.copy()})
            return
        if idx > 0 and branch_dominated(idx):
            return
        fg, c2p = maps_data[idx]

        cur_assign[idx] = None
        cur_vector[idx] = no_car_priority
        backtrack(idx + 1)

        for group in fg:
            if not group:
                continue
            for car in group:
                if car in used_cars:
                    continue
                used_cars.add(car)
                cur_assign[idx] = car
                cur_vector[idx] = c2p.get(car, no_car_priority)
                backtrack(idx + 1)
                used_cars.remove(car)
                cur_assign[idx] = None
                cur_vector[idx] = no_car_priority

    backtrack(0)
    if not pareto_front:
        return []
    pareto_front.sort(key=lambda item: (sum(item["vector"]), item["vector"]))
    return pareto_front[:max_schemes_limit]


def _scale_time_units(choices_list: list[dict[str, Any]]) -> None:
    """Assign exact integer ``units`` to every timed choice (matches JS ``timeUnits``)."""
    decimals = [Decimal(str(opt["time"])).normalize() for opt in choices_list]
    places = max((max(0, -d.as_tuple().exponent) for d in decimals), default=0)
    scale = Decimal(10) ** places
    for opt, dec in zip(choices_list, decimals):
        opt["units"] = int(dec * scale)


def generate_ranked_schemes(
    map_candidates: list[Mapping[str, Any]],
    owned_set: Iterable[str],
    limit: int = 20,
    no_car_priority: int = 99,
    *,
    allow_partial_timed: bool = False,
    check_cancelled: Callable[[], None] | None = None,
) -> list[dict[str, Any]]:
    n = len(map_candidates)
    if not n or limit <= 0:
        return []
    owned = owned_set if isinstance(owned_set, (set, frozenset)) else set(owned_set)

    by_car: dict[str, list[dict[str, Any]]] = {}
    for slot, cand in enumerate(map_candidates):
        c2p = cand.get("car_to_priority") or cand.get("carToPriority") or {}
        times = cand.get("times") or {}
        order = 0
        for group in cand.get("groups") or ():
            for car in group:
                order += 1
                if car not in owned:
                    continue
                by_car.setdefault(car, []).append(
                    {
                        "car": car,
                        "slot": slot,
                        "order": order,
                        "priority": c2p.get(car, no_car_priority),
                        "time": times.get(car),
                    }
                )
    full = (1 << n) - 1
    cars = list(by_car.values())

    def search(timed: bool) -> list[dict[str, Any]]:
        if timed:
            options = [[c for c in choices if _is_pos_finite(c["time"])] for choices in cars]
            flat = [c for choices in options for c in choices]
            _scale_time_units(flat)
        else:
            options = cars

        best: list[list[dict[str, Any]]] = [[] for _ in range(full + 1)]
        best[0].append(
            {
                "choices": [None] * n,
                "vector": [no_car_priority] * n,
                "seconds": 0,
                "priority": n * no_car_priority,
                "covered": 0,
            }
        )

        def rank_key(s: dict[str, Any]) -> tuple:
            orders = tuple(c["order"] if c is not None else 0 for c in s["choices"])
            if timed:
                return (s["seconds"], s["priority"], tuple(s["vector"]), orders)
            return (s["priority"], tuple(s["vector"]), orders)

        def keep_on_frontier(frontier: list[dict[str, Any]], nxt: dict[str, Any]) -> None:
            equal = 0
            worst_idx = -1
            worst_key = None
            nxt_vec = nxt["vector"]
            for i, existing in enumerate(frontier):
                if dominates(existing["vector"], nxt_vec):
                    return
                if existing["vector"] != nxt_vec:
                    continue
                equal += 1
                ek = rank_key(existing)
                if worst_idx == -1 or ek > worst_key:
                    worst_idx = i
                    worst_key = ek
            if equal == limit:
                if rank_key(nxt) >= worst_key:
                    return
                frontier.pop(worst_idx)
            for i in range(len(frontier) - 1, -1, -1):
                if dominates(nxt_vec, frontier[i]["vector"]):
                    frontier.pop(i)
            frontier.append(nxt)

        for choices in options:
            if check_cancelled is not None:
                check_cancelled()
            if not choices:
                continue
            for mask in range(full - 1, -1, -1):
                prev_list = best[mask]
                if not prev_list:
                    continue
                for choice in choices:
                    bit = 1 << choice["slot"]
                    if mask & bit:
                        continue
                    target = best[mask | bit]
                    for previous in prev_list:
                        assigned = previous["choices"].copy()
                        assigned[choice["slot"]] = choice
                        vector = previous["vector"].copy()
                        vector[choice["slot"]] = choice["priority"]
                        keep_on_frontier(
                            target,
                            {
                                "choices": assigned,
                                "vector": vector,
                                "seconds": (previous["seconds"] + choice["units"]) if timed else 0,
                                "priority": previous["priority"] + choice["priority"] - no_car_priority,
                                "covered": previous["covered"] + 1,
                            },
                        )

        if timed:
            return sorted(best[full], key=rank_key)[:limit]
        all_states = [s for bucket in best for s in bucket]
        coverage = max((s["covered"] for s in all_states), default=0)
        eligible = [s for s in all_states if s["covered"] == coverage]
        non_dom = [
            s for s in eligible if not any(dominates(other["vector"], s["vector"]) for other in eligible)
        ]
        return sorted(non_dom, key=rank_key)[:limit]

    timed_res = search(True) if (n == 5 or (allow_partial_timed and 1 <= n <= 5)) else []
    chosen = timed_res if timed_res else search(False)
    return [
        {
            "assignment": [c["car"] if c is not None else None for c in item["choices"]],
            "vector": item["vector"],
        }
        for item in chosen
    ]


def parse_opponent_time(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return _round_js(float(raw), 6) if _is_pos_finite(raw) else None
    if not isinstance(raw, str):
        return None
    cleaned = _SUFFIX_RE.sub("", raw.strip().replace("：", ":")).strip()
    if not cleaned:
        return None
    if _NUM_RE.fullmatch(cleaned):
        val = float(cleaned)
        return _round_js(val, 6) if _is_pos_finite(val) else None
    m = _COLON_RE.fullmatch(cleaned)
    if m:
        mins = int(m.group(1))
        secs = float(m.group(2))
        if not math.isfinite(secs) or secs >= 60:
            return None
        total = mins * 60.0 + secs
        return _round_js(total, 6) if total > 0 else None
    return None


def _track_tier_entries(track_data: Mapping[str, Any] | None, zone_key: str, tier: str) -> list[Mapping[str, Any]]:
    if not isinstance(track_data, Mapping):
        return []
    if "zones" in track_data and isinstance(track_data["zones"], Mapping):
        z = track_data["zones"].get(zone_key) or {}
        if isinstance(z, Mapping):
            return list(z.get(tier) or ())
    z = track_data.get(zone_key) or {}
    if isinstance(z, Mapping):
        return list(z.get(tier) or ())
    return []


def _filter_track_entries_by_route(
    entries: Iterable[Mapping[str, Any]],
    route_state: str = "off",
    oc_map: Mapping[str, bool] | None = None,
) -> list[Mapping[str, Any]]:
    result: list[Mapping[str, Any]] = []
    for entry in entries or ():
        raw = entry.get("_raw", entry) if isinstance(entry, Mapping) else entry
        if not isinstance(raw, Mapping):
            continue
        cname = _entry_car_name(raw)
        if not cname:
            continue
        entry_oc = _entry_car_oc(raw)
        if oc_map is not None:
            if entry_oc != (oc_map.get(cname) is True):
                continue
        elif entry_oc:
            continue
        if raw.get("sc") and (
            route_state == "off" or (route_state != "all" and raw.get("sc_type") != route_state)
        ):
            continue
        result.append(raw)
    return result


def _best_times_from_entries(
    entries: Iterable[Mapping[str, Any]], owned_set: set[str] | None
) -> dict[str, float]:
    out: dict[str, float] = {}
    for raw in entries:
        cname = _entry_car_name(raw)
        if not cname or (owned_set is not None and cname not in owned_set):
            continue
        t = raw.get("time")
        if not _is_pos_finite(t):
            continue
        tf = float(t)
        if cname not in out or tf < out[cname]:
            out[cname] = tf
    return out


def _format_signed_seconds(value: float, decimals: int = 2) -> str:
    rounded = _round_js(value, decimals)
    sign = "+" if rounded >= 0 else "-"
    return f"{sign}{abs(rounded):.{decimals}f}s"


def diagnose_opponent_track(
    track_data: Mapping[str, Any] | None,
    opponent_time: Any,
    *,
    zone: str = "五区",
    tier: str = "理论",
    owned_set: Iterable[str] | None = None,
    route_state: str = "off",
    oc_map: Mapping[str, bool] | None = None,
    candidate: Mapping[str, Any] | None = None,
    banned_set: Iterable[str] | None = None,
    threshold: float = 0.15,
    decimals: int = 2,
) -> dict[str, Any]:
    opp = parse_opponent_time(opponent_time)
    zkey = zone_key_of(zone)
    is_timed = tier in TIMED_TIERS
    dec = 3 if decimals == 3 else 2
    owned = None if owned_set is None else (owned_set if isinstance(owned_set, set) else set(owned_set))
    banned = None if banned_set is None else (banned_set if isinstance(banned_set, set) else set(banned_set))

    theory_raw = _track_tier_entries(track_data, zkey, "理论")
    tier_raw = _track_tier_entries(track_data, zkey, tier)

    normal_theory_times: list[float] = []
    sc_types_ordered: list[str] = []
    for raw in theory_raw:
        if raw.get("sc"):
            st = raw.get("sc_type") or "跳图"
            if st not in sc_types_ordered:
                sc_types_ordered.append(st)
        elif _is_pos_finite(raw.get("time")):
            normal_theory_times.append(float(raw["time"]))
    for raw in tier_raw:
        if raw.get("sc"):
            st = raw.get("sc_type") or "跳图"
            if st not in sc_types_ordered:
                sc_types_ordered.append(st)

    has_special_route = bool(sc_types_ordered) or bool((track_data or {}).get("has_special_route"))
    normal_theory_min = min(normal_theory_times) if normal_theory_times else None

    faster_than_normal = None
    anomaly = None
    anomaly_label = ""
    anomaly_detail = ""
    if opp is not None and normal_theory_min is not None:
        faster_than_normal = _round_js(normal_theory_min - opp, 3)
        if opp < normal_theory_min - threshold:
            anomaly = "suspected_jump" if has_special_route else "beyond_normal_limit"
            anomaly_label = "疑似跳图" if has_special_route else "超正常极限"
            anomaly_detail = f"快于正常理论 {faster_than_normal:.{dec}f}s"

    current_timed: dict[str, float] = {}
    if is_timed:
        if candidate is not None and isinstance(candidate.get("times"), Mapping):
            eligible = [car for g in (candidate.get("groups") or ()) for car in g]
            for car in eligible:
                if owned is not None and car not in owned:
                    continue
                t = candidate["times"].get(car)
                if _is_pos_finite(t):
                    current_timed[car] = float(t)
        else:
            usable = _filter_track_entries_by_route(tier_raw, route_state, oc_map)
            current_timed = _best_times_from_entries(usable, owned)

    best_car = None
    best_time = None
    for car, t in current_timed.items():
        if best_time is None or t < best_time:
            best_time = t
            best_car = car

    theory_usable = _filter_track_entries_by_route(theory_raw, route_state, oc_map)
    theory_times = _best_times_from_entries(theory_usable, owned)
    missing_cars: list[str] = []
    has_tier_gap = False
    tier_gap_kind = None
    tier_gap_msg = ""
    if not is_timed:
        has_tier_gap = True
        tier_gap_kind = "untimed_tier"
        for car, _ in sorted(theory_times.items(), key=lambda kv: kv[1]):
            if banned is None or car not in banned:
                missing_cars.append(car)
        tier_gap_msg = f"当前「{tier}」档无圈速秒数，无法计算安全余量，可切「理论」档评估"
    elif tier == "高手":
        for car, t_time in sorted(theory_times.items(), key=lambda kv: kv[1]):
            if banned is not None and car in banned:
                continue
            if car in current_timed:
                continue
            if best_time is not None and t_time > best_time + 0.15:
                continue
            missing_cars.append(car)
        if missing_cars:
            has_tier_gap = True
            tier_gap_kind = "track_missing_in_tier" if best_time is None else "partial_missing_in_tier"
            preview = "、".join(missing_cars[:4]) + ("等" if len(missing_cars) > 4 else "")
            tier_gap_msg = (
                f"高手档缺本图可用车秒数（缺 {preview}），可切理论档评估"
                if best_time is None
                else f"高手档缺 {preview} 秒数，可切理论档评估"
            )

    best_margin = _round_js(opp - best_time, 3) if (opp is not None and best_time is not None) else None

    status = "unentered"
    status_label = ""
    if opp is not None:
        if not is_timed:
            status = "tier_gap"
            status_label = "档位缺数据"
        elif best_time is None:
            status = "tier_gap" if has_tier_gap else "no_car"
            status_label = "档位缺数据" if has_tier_gap else "无可用车"
        elif best_margin >= 0.30:
            status = "solid_win"
            status_label = f"稳赢 ({_format_signed_seconds(best_margin, dec)})"
        elif best_margin >= -0.15:
            status = "close"
            status_label = f"胶着 ({_format_signed_seconds(best_margin, dec)})"
        elif best_margin >= -1.00:
            status = "disadvantage"
            status_label = f"劣势 ({_format_signed_seconds(best_margin, dec)})"
        else:
            status = "heavy_loss"
            status_label = f"大劣·建议弃 ({_format_signed_seconds(best_margin, dec)})"

    return {
        "opponent_time": opp,
        "normal_theory_min": normal_theory_min,
        "faster_than_normal_theory": faster_than_normal,
        "has_special_route": has_special_route,
        "sc_types": sc_types_ordered,
        "anomaly": anomaly,
        "anomaly_label": anomaly_label,
        "anomaly_detail": anomaly_detail,
        "best_car": best_car,
        "best_time": best_time,
        "best_margin": best_margin,
        "status": status,
        "status_label": status_label,
        "has_tier_gap": has_tier_gap,
        "tier_gap_kind": tier_gap_kind,
        "tier_gap_message": tier_gap_msg,
        "missing_cars_in_tier": missing_cars,
        "suggest_theory_tier": has_tier_gap,
    }


def detect_cliff_jump_track(
    track_data: Mapping[str, Any] | None, *, zone: str = "五区", threshold: float = 2.5
) -> dict[str, Any]:
    zkey = zone_key_of(zone)
    theory_raw = _track_tier_entries(track_data, zkey, "理论")
    normal_min: float | None = None
    sc_min: float | None = None
    sc_types: list[str] = []
    for raw in theory_raw:
        if not isinstance(raw, Mapping):
            continue
        t = raw.get("time")
        if raw.get("sc"):
            st = raw.get("sc_type") or "跳图"
            if st not in sc_types:
                sc_types.append(st)
            if _is_pos_finite(t):
                tf = float(t)
                if sc_min is None or tf < sc_min:
                    sc_min = tf
        elif _is_pos_finite(t):
            tf = float(t)
            if normal_min is None or tf < normal_min:
                normal_min = tf
    gap = _round_js(normal_min - sc_min, 3) if (normal_min is not None and sc_min is not None) else None
    return {
        "is_cliff_jump": gap is not None and gap >= threshold,
        "gap_seconds": gap,
        "normal_min": normal_min,
        "sc_min": sc_min,
        "sc_types": sc_types,
    }


def generate_matchup_schemes(
    map_candidates: list[Mapping[str, Any]],
    owned_set: Iterable[str],
    opponent_times: Iterable[Any] = (),
    *,
    zone: str = "五区",
    tier: str = "理论",
    limit: int = 25,
    no_car_priority: int = 99,
    slot_outcomes: Iterable[str | None] | None = None,
    round_used_cars: Iterable[str] | None = None,
    slot_used_cars: Iterable[str | None] | None = None,
    map_bans: list[Iterable[str] | None] | None = None,
    map_locks: list[str | None] | None = None,
    map_discards: list[bool] | None = None,
    tracks: list[Mapping[str, Any] | None] | None = None,
    route_states: list[str] | None = None,
    oc_map: Mapping[str, bool] | None = None,
    diagnostics_override: list[dict[str, Any]] | None = None,
    decimals: int = 2,
    check_cancelled: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Exact port of MEA's BO5 田忌赛马 (Maximin safety-margin) solver."""
    n = len(map_candidates)
    is_timed = tier in TIMED_TIERS
    owned = owned_set if isinstance(owned_set, set) else set(owned_set or ())
    bo5_win_target = 3

    if not n:
        return {
            "schemes": [],
            "diagnostics": [],
            "tier_gaps": [],
            "can_evaluate_margins": is_timed,
            "entered_count": 0,
            "pending_entered_count": 0,
            "max_win_count": 0,
            "played_wins": 0,
            "played_losses": 0,
            "played_count": 0,
            "need_wins": bo5_win_target,
            "early_win_ready": False,
        }

    raw_outcomes = list(slot_outcomes or ())
    outcomes = [
        (raw_outcomes[i] if i < len(raw_outcomes) and raw_outcomes[i] in ("win", "loss") else "pending")
        for i in range(n)
    ]
    played_flags = [o != "pending" for o in outcomes]
    played_wins = sum(1 for o in outcomes if o == "win")
    played_losses = sum(1 for o in outcomes if o == "loss")
    played_count = played_wins + played_losses
    need_wins = max(0, bo5_win_target - played_wins)
    early_win_ready = played_wins >= bo5_win_target

    round_used = set(round_used_cars or ())
    available_owned = owned - round_used if round_used else owned
    raw_used = list(slot_used_cars or ())
    s_used_cars = [
        (raw_used[i] if i < len(raw_used) and isinstance(raw_used[i], str) and raw_used[i] else None)
        for i in range(n)
    ]

    raw_disc = list(map_discards or ())
    manual_discards = [
        (not played_flags[i]) and (i < len(raw_disc) and bool(raw_disc[i]))
        for i in range(n)
    ]
    raw_opp = list(opponent_times or ())
    parsed_opp = [parse_opponent_time(raw_opp[i]) if i < len(raw_opp) else None for i in range(n)]

    # Per-slot bans
    banned_candidates: list[dict[str, Any]] = []
    for i, cand in enumerate(map_candidates):
        raw_ban = map_bans[i] if (map_bans and i < len(map_bans)) else None
        ban_set = set(raw_ban) if raw_ban else None
        if not ban_set:
            banned_candidates.append(dict(cand))
        else:
            copied = dict(cand)
            copied["groups"] = [[c for c in g if c not in ban_set] for g in (cand.get("groups") or ())]
            banned_candidates.append(copied)

    # Per-slot locks
    locked_set: set[str] = set()
    active_locks: list[str | None] = []
    for i, cand in enumerate(banned_candidates):
        if played_flags[i] or manual_discards[i]:
            active_locks.append(None)
            continue
        car = map_locks[i] if (map_locks and i < len(map_locks)) else None
        if not isinstance(car, str) or not car or car in locked_set or car not in available_owned:
            active_locks.append(None)
            continue
        if not any(car in g for g in (cand.get("groups") or ())):
            active_locks.append(None)
            continue
        if is_timed and parsed_opp[i] is not None:
            lock_time = (cand.get("times") or {}).get(car)
            if not _is_pos_finite(lock_time):
                active_locks.append(None)
                continue
        locked_set.add(car)
        active_locks.append(car)

    if locked_set:
        effective_candidates = []
        for i, cand in enumerate(banned_candidates):
            lock = active_locks[i]
            copied = dict(cand)
            copied["groups"] = [
                [c for c in g if (c == lock if lock else c not in locked_set)]
                for g in (cand.get("groups") or ())
            ]
            effective_candidates.append(copied)
    else:
        effective_candidates = banned_candidates

    # Diagnostics per slot
    diagnostics: list[dict[str, Any]] = []
    for i in range(n):
        if diagnostics_override and i < len(diagnostics_override) and diagnostics_override[i]:
            diagnostics.append(diagnostics_override[i])
            continue
        t_entry = tracks[i] if (tracks and i < len(tracks)) else None
        t_data = t_entry.get("track_data", t_entry) if isinstance(t_entry, Mapping) else None
        raw_ban = map_bans[i] if (map_bans and i < len(map_bans)) else None
        rstate = route_states[i] if (route_states and i < len(route_states)) else "off"
        diagnostics.append(
            diagnose_opponent_track(
                t_data,
                parsed_opp[i],
                zone=zone,
                tier=tier,
                owned_set=owned if played_flags[i] else available_owned,
                route_state=rstate,
                oc_map=oc_map,
                candidate=banned_candidates[i],
                banned_set=raw_ban,
                decimals=decimals,
            )
        )

    entered_slots = [i for i in range(n) if not played_flags[i] and not manual_discards[i] and parsed_opp[i] is not None]
    unentered_slots = [i for i in range(n) if not played_flags[i] and not manual_discards[i] and parsed_opp[i] is None]
    pending_entered_count = len(entered_slots)
    entered_count = played_count + pending_entered_count

    def build_tier_gaps(best_scheme: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if early_win_ready:
            return []
        gaps: list[dict[str, Any]] = []
        for i in range(n):
            if played_flags[i] or parsed_opp[i] is None:
                continue
            diag = diagnostics[i]
            if not diag.get("has_tier_gap"):
                continue
            t_entry = tracks[i] if (tracks and i < len(tracks)) else {}
            big = (t_entry or {}).get("big", "")
            small = (t_entry or {}).get("small", "")
            if diag.get("tier_gap_kind") == "untimed_tier":
                if not gaps:
                    gaps.append(
                        {
                            "slot": i,
                            "big": big,
                            "small": small,
                            "kind": diag["tier_gap_kind"],
                            "missing_cars": diag["missing_cars_in_tier"],
                            "message": diag["tier_gap_message"],
                        }
                    )
                continue
            if manual_discards[i] or not diag.get("missing_cars_in_tier"):
                continue
            is_disc = bool((best_scheme or {}).get("discarded", [False] * n)[i])
            is_anom = diag.get("anomaly") in ("suspected_jump", "beyond_normal_limit")
            if is_disc and (is_anom or bool((best_scheme or {}).get("reaches_win_target"))):
                continue
            gaps.append(
                {
                    "slot": i,
                    "big": big,
                    "small": small,
                    "kind": diag["tier_gap_kind"],
                    "missing_cars": diag["missing_cars_in_tier"],
                    "message": diag["tier_gap_message"],
                }
            )
        return gaps

    def discard_reason_for(slot: int, is_manual: bool) -> str:
        if is_manual:
            return "已手动弃图"
        diag = diagnostics[slot]
        if diag.get("anomaly") == "suspected_jump":
            return "对手疑似跳图"
        if diag.get("anomaly") == "beyond_normal_limit":
            return "对手超正常极限"
        if diag.get("status") == "tier_gap":
            return "当前档位缺数据"
        if diag.get("status") == "no_car":
            return "车库无可用车"
        if diag.get("status") == "heavy_loss" or (
            diag.get("best_margin") is not None and diag["best_margin"] < -0.5
        ):
            return "大劣 · 自动弃图"
        return "田忌赛马 · 留主力"

    # Case 1: Early win already achieved
    if early_win_ready:
        assignment = [s_used_cars[i] if played_flags[i] else None for i in range(n)]
        discarded = [not played_flags[i] for i in range(n)]
        discard_reasons = ["" if played_flags[i] else "已满 3 胜 · 无需再打" for i in range(n)]
        d_count = sum(discarded)
        scheme = {
            "assignment": assignment,
            "vector": [no_car_priority] * n,
            "discarded": discarded,
            "discard_reasons": discard_reasons,
            "outcomes": list(outcomes),
            "played": list(played_flags),
            "margins": [None] * n,
            "car_times": [None] * n,
            "opponent_times": list(parsed_opp),
            "win_count": played_wins,
            "remaining_win_count": 0,
            "played_wins": played_wins,
            "played_losses": played_losses,
            "played_count": played_count,
            "need_wins": 0,
            "early_win_ready": True,
            "entered_count": entered_count,
            "pending_entered_count": pending_entered_count,
            "active_count": n - d_count,
            "discard_count": d_count,
            "min_top3_margin": None,
            "sum_top3_margin": None,
            "backup4_margin": None,
            "min_target_margin": None,
            "sum_target_margin": None,
            "backup_next_margin": None,
            "reaches_win_target": True,
            "bo5_win_target": bo5_win_target,
            "mode": "matchup",
        }
        return {
            "schemes": [scheme],
            "diagnostics": diagnostics,
            "tier_gaps": [],
            "can_evaluate_margins": is_timed,
            "entered_count": entered_count,
            "pending_entered_count": pending_entered_count,
            "max_win_count": played_wins,
            "played_wins": played_wins,
            "played_losses": played_losses,
            "played_count": played_count,
            "need_wins": 0,
            "early_win_ready": True,
        }

    # Case 2: Untimed tier (普通 / 自动)
    if not is_timed:
        active_slots = [i for i in range(n) if not played_flags[i] and not manual_discards[i]]
        sub_cands = [effective_candidates[i] for i in active_slots]
        raw_schemes = (
            generate_pareto_schemes(sub_cands, available_owned, limit, no_car_priority,
                                    check_cancelled=check_cancelled)
            if active_slots
            else [{"assignment": [], "vector": []}]
        )
        schemes = []
        for raw in raw_schemes:
            assignment = [s_used_cars[i] if played_flags[i] else None for i in range(n)]
            vector = [no_car_priority] * n
            for idx, slot in enumerate(active_slots):
                assignment[slot] = raw["assignment"][idx]
                vector[slot] = raw["vector"][idx]
            d_reasons = ["已手动弃图" if d else "" for d in manual_discards]
            schemes.append(
                {
                    "assignment": assignment,
                    "vector": vector,
                    "discarded": list(manual_discards),
                    "discard_reasons": d_reasons,
                    "outcomes": list(outcomes),
                    "played": list(played_flags),
                    "margins": [None] * n,
                    "car_times": [None] * n,
                    "opponent_times": list(parsed_opp),
                    "win_count": played_wins,
                    "remaining_win_count": 0,
                    "played_wins": played_wins,
                    "played_losses": played_losses,
                    "played_count": played_count,
                    "need_wins": need_wins,
                    "early_win_ready": False,
                    "entered_count": entered_count,
                    "pending_entered_count": pending_entered_count,
                    "active_count": len(active_slots),
                    "discard_count": sum(manual_discards),
                    "min_top3_margin": None,
                    "sum_top3_margin": None,
                    "backup4_margin": None,
                    "min_target_margin": None,
                    "sum_target_margin": None,
                    "backup_next_margin": None,
                    "reaches_win_target": False,
                    "bo5_win_target": bo5_win_target,
                    "mode": "matchup",
                }
            )
        return {
            "schemes": schemes,
            "diagnostics": diagnostics,
            "tier_gaps": build_tier_gaps(schemes[0] if schemes else None),
            "can_evaluate_margins": False,
            "entered_count": entered_count,
            "pending_entered_count": pending_entered_count,
            "max_win_count": played_wins,
            "played_wins": played_wins,
            "played_losses": played_losses,
            "played_count": played_count,
            "need_wins": need_wins,
            "early_win_ready": False,
        }

    # Case 3: Timed tier, no pending opponent times entered yet
    if pending_entered_count == 0:
        active_slots = unentered_slots
        sub_cands = [effective_candidates[i] for i in active_slots]
        raw_schemes = (
            generate_ranked_schemes(
                sub_cands, available_owned, limit, no_car_priority, allow_partial_timed=True,
                check_cancelled=check_cancelled
            )
            if active_slots
            else [{"assignment": [], "vector": []}]
        )
        schemes = []
        for raw in raw_schemes:
            assignment = [s_used_cars[i] if played_flags[i] else None for i in range(n)]
            vector = [no_car_priority] * n
            car_times: list[float | None] = [None] * n
            for idx, slot in enumerate(active_slots):
                car = raw["assignment"][idx]
                assignment[slot] = car
                vector[slot] = raw["vector"][idx]
                car_times[slot] = (effective_candidates[slot].get("times") or {}).get(car) if car else None
            d_reasons = ["已手动弃图" if d else "" for d in manual_discards]
            schemes.append(
                {
                    "assignment": assignment,
                    "vector": vector,
                    "discarded": list(manual_discards),
                    "discard_reasons": d_reasons,
                    "outcomes": list(outcomes),
                    "played": list(played_flags),
                    "margins": [None] * n,
                    "car_times": car_times,
                    "opponent_times": list(parsed_opp),
                    "win_count": played_wins,
                    "remaining_win_count": 0,
                    "played_wins": played_wins,
                    "played_losses": played_losses,
                    "played_count": played_count,
                    "need_wins": need_wins,
                    "early_win_ready": False,
                    "entered_count": entered_count,
                    "pending_entered_count": 0,
                    "active_count": len(active_slots),
                    "discard_count": sum(manual_discards),
                    "min_top3_margin": None,
                    "sum_top3_margin": None,
                    "backup4_margin": None,
                    "min_target_margin": None,
                    "sum_target_margin": None,
                    "backup_next_margin": None,
                    "reaches_win_target": False,
                    "bo5_win_target": bo5_win_target,
                    "mode": "matchup",
                }
            )
        return {
            "schemes": schemes,
            "diagnostics": diagnostics,
            "tier_gaps": [],
            "can_evaluate_margins": True,
            "entered_count": entered_count,
            "pending_entered_count": 0,
            "max_win_count": played_wins,
            "played_wins": played_wins,
            "played_losses": played_losses,
            "played_count": played_count,
            "need_wins": need_wins,
            "early_win_ready": False,
        }

    # Case 4: Full BO5 Maximin matchup solver on pending entered slots
    slot_choices: dict[int, list[dict[str, Any]]] = {}
    slot_win_choices: dict[int, list[dict[str, Any]]] = {}
    for slot in entered_slots:
        cand = effective_candidates[slot]
        c2p = cand.get("car_to_priority") or cand.get("carToPriority") or {}
        times = cand.get("times") or {}
        opp_micro = round(parsed_opp[slot] * 1_000_000)
        seen: set[str] = set()
        lst: list[dict[str, Any]] = []
        order = 0
        for group in cand.get("groups") or ():
            for car in group:
                order += 1
                if car in seen or car not in available_owned:
                    continue
                seen.add(car)
                t = times.get(car)
                if not _is_pos_finite(t):
                    continue
                time_micro = round(float(t) * 1_000_000)
                margin_micro = opp_micro - time_micro
                lst.append(
                    {
                        "car": car,
                        "slot": slot,
                        "time": float(t),
                        "margin_micro": margin_micro,
                        "is_win": margin_micro > 0,
                        "priority": c2p.get(car, no_car_priority),
                        "order": order,
                    }
                )
        lst.sort(key=lambda item: (-item["margin_micro"], item["priority"], item["order"]))
        slot_choices[slot] = lst
        slot_win_choices[slot] = [item for item in lst if item["is_win"]]

    def cap_choices(lst: list[dict[str, Any]], max_count: int) -> list[dict[str, Any]]:
        if len(lst) <= max_count:
            return lst
        cutoff = lst[max_count - 1]["margin_micro"]
        end = max_count
        while end < len(lst) and end < max_count + 2 and lst[end]["margin_micro"] == cutoff:
            end += 1
        return lst[:end]

    NEG_INF = float("-inf")

    def evaluate_selection(chosen_list: list[dict[str, Any]]) -> dict[str, Any]:
        margins_desc = sorted((c["margin_micro"] for c in chosen_list), reverse=True)
        k = len(margins_desc)
        remaining_wins = sum(1 for c in chosen_list if c["is_win"])
        top_need = min(need_wins, k)
        bottleneck_micro = margins_desc[top_need - 1] if top_need > 0 else NEG_INF
        sum_top_need = sum(margins_desc[:top_need]) if top_need > 0 else 0
        top3 = min(3, k)
        sum_top3 = sum(margins_desc[:top3]) if top3 > 0 else 0
        cmp_b1 = margins_desc[need_wins] if k > need_wins else NEG_INF
        cmp_b2 = margins_desc[need_wins + 1] if k > need_wins + 1 else NEG_INF
        return {
            "chosen_list": chosen_list,
            "remaining_wins": remaining_wins,
            "win_count": played_wins + remaining_wins,
            "active_entered": k,
            "bottleneck_micro": bottleneck_micro,
            "min_target_micro": margins_desc[need_wins - 1] if k >= need_wins else None,
            "sum_target_micro": sum_top_need if k > 0 else None,
            "backup_next_micro": margins_desc[need_wins] if k > need_wins else None,
            "min_top3_micro": margins_desc[2] if k >= 3 else None,
            "sum_top3_micro": sum_top3 if k > 0 else None,
            "backup4_micro": margins_desc[3] if k >= 4 else None,
            "backup5_micro": margins_desc[4] if k >= 5 else None,
            "cmp_backup_next1": cmp_b1,
            "cmp_backup_next2": cmp_b2,
            "priority_sum": sum(c["priority"] for c in chosen_list),
        }

    def eval_sort_key(item: dict[str, Any]) -> tuple:
        bo5_wins = min(item["remaining_wins"], need_wins)
        sum_target = item["sum_target_micro"] if item["sum_target_micro"] is not None else NEG_INF
        tie_seq = tuple((c["slot"], c["order"]) for c in item["chosen_list"])
        return (
            -bo5_wins,
            -item["bottleneck_micro"],
            -sum_target,
            -item["remaining_wins"],
            -item["cmp_backup_next1"],
            -item["cmp_backup_next2"],
            -item["active_entered"],
            item["priority_sum"],
            tie_seq,
        )

    def search_subset(
        slots: list[int], win_only_for_unlocked: bool, collector: list[dict[str, Any]]
    ) -> None:
        k = len(slots)
        if k == 0:
            return
        cap = 6 if k >= 4 else 8
        per_slot: list[list[dict[str, Any]]] = []
        for slot in slots:
            locked = active_locks[slot] is not None
            raw = slot_win_choices[slot] if (win_only_for_unlocked and not locked) else slot_choices[slot]
            if not raw:
                return
            per_slot.append(cap_choices(raw, cap))
        used: set[str] = set()
        current: list[dict[str, Any] | None] = [None] * k

        def dfs(idx: int) -> None:
            if check_cancelled is not None:
                check_cancelled()
            if idx == k:
                collector.append(evaluate_selection(current.copy()))
                return
            for item in per_slot[idx]:
                car = item["car"]
                if car in used:
                    continue
                used.add(car)
                current[idx] = item
                dfs(idx + 1)
                used.remove(car)

        dfs(0)

    locked_entered = [slot for slot in entered_slots if active_locks[slot] is not None and slot_choices[slot]]
    win_candidates: list[dict[str, Any]] = []
    for mask in range(1, 1 << len(entered_slots)):
        subset = []
        ok_locks = True
        for b, slot in enumerate(entered_slots):
            if mask & (1 << b):
                subset.append(slot)
            elif active_locks[slot] is not None:
                ok_locks = False
                break
        if ok_locks:
            search_subset(subset, True, win_candidates)

    max_rem_wins = max((item["remaining_wins"] for item in win_candidates), default=0)
    target_floor = min(need_wins, pending_entered_count)

    if max_rem_wins >= target_floor:
        pool = [item for item in win_candidates if item["remaining_wins"] >= target_floor]
    else:
        fightable: list[int] = []
        for slot in entered_slots:
            if active_locks[slot] is not None or slot_win_choices[slot]:
                fightable.append(slot)
                continue
            if not slot_choices[slot]:
                continue
            diag = diagnostics[slot]
            rstate = route_states[slot] if (route_states and slot < len(route_states)) else "off"
            is_anom = diag.get("anomaly") in ("suspected_jump", "beyond_normal_limit")
            if is_anom and (rstate == "off" or (diag.get("best_margin") is not None and diag["best_margin"] < -1.0)):
                continue
            fightable.append(slot)
        max_desired = max(len(locked_entered), min(need_wins, len(fightable)))
        min_desired = max(1, len(locked_entered))
        fallback_cands: list[dict[str, Any]] = []
        for size in range(max_desired, min_desired - 1, -1):
            for mask in range(1, 1 << len(fightable)):
                if mask.bit_count() != size:
                    continue
                subset = []
                ok_locks = True
                for b, slot in enumerate(fightable):
                    if mask & (1 << b):
                        subset.append(slot)
                    elif active_locks[slot] is not None:
                        ok_locks = False
                        break
                if ok_locks:
                    search_subset(subset, False, fallback_cands)
            if fallback_cands:
                break
        pool = fallback_cands if fallback_cands else list(win_candidates)
        if not pool and locked_entered:
            search_subset(locked_entered, False, pool)
        max_rem_wins = max((item["remaining_wins"] for item in pool), default=max_rem_wins)

    max_win_count = played_wins + max_rem_wins
    pool.sort(key=eval_sort_key)

    unique: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, ...]] = set()
    for item in pool:
        slot_assign = [""] * n
        for c in item["chosen_list"]:
            slot_assign[c["slot"]] = c["car"]
        key = tuple(slot_assign)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique.append(item)
        if len(unique) >= limit:
            break
    if not unique:
        unique.append(evaluate_selection([]))

    def _micro_to_sec(val: int | None) -> float | None:
        return _round_js(val / 1_000_000.0, 3) if val is not None else None

    schemes = []
    for item in unique:
        assignment: list[str | None] = [s_used_cars[i] if played_flags[i] else None for i in range(n)]
        vector = [no_car_priority] * n
        discarded = list(manual_discards)
        margins: list[float | None] = [None] * n
        car_times: list[float | None] = [None] * n
        used_cars: set[str] = set()
        active_entered_set: set[int] = set()

        for c in item["chosen_list"]:
            slot = c["slot"]
            assignment[slot] = c["car"]
            vector[slot] = c["priority"]
            margins[slot] = _micro_to_sec(c["margin_micro"])
            car_times[slot] = c["time"]
            used_cars.add(c["car"])
            active_entered_set.add(slot)

        for slot in entered_slots:
            if slot not in active_entered_set:
                discarded[slot] = True

        if unentered_slots:
            remaining_owned = available_owned - used_cars
            sub_cands = [effective_candidates[slot] for slot in unentered_slots]
            sub_list = generate_ranked_schemes(
                sub_cands, remaining_owned, 1, no_car_priority, allow_partial_timed=True
            )
            if sub_list:
                sub = sub_list[0]
                for idx, slot in enumerate(unentered_slots):
                    car = sub["assignment"][idx]
                    assignment[slot] = car
                    vector[slot] = sub["vector"][idx]
                    car_times[slot] = (effective_candidates[slot].get("times") or {}).get(car) if car else None

        d_reasons = [discard_reason_for(slot, manual_discards[slot]) if is_d else "" for slot, is_d in enumerate(discarded)]
        d_count = sum(discarded)
        schemes.append(
            {
                "assignment": assignment,
                "vector": vector,
                "discarded": discarded,
                "discard_reasons": d_reasons,
                "outcomes": list(outcomes),
                "played": list(played_flags),
                "margins": margins,
                "car_times": car_times,
                "opponent_times": list(parsed_opp),
                "win_count": item["win_count"],
                "remaining_win_count": item["remaining_wins"],
                "played_wins": played_wins,
                "played_losses": played_losses,
                "played_count": played_count,
                "need_wins": need_wins,
                "early_win_ready": False,
                "entered_count": entered_count,
                "pending_entered_count": pending_entered_count,
                "active_count": n - d_count,
                "discard_count": d_count,
                "min_top3_margin": _micro_to_sec(item["min_top3_micro"]),
                "sum_top3_margin": _micro_to_sec(item["sum_top3_micro"]),
                "backup4_margin": _micro_to_sec(item["backup4_micro"]),
                "min_target_margin": _micro_to_sec(item["min_target_micro"]),
                "sum_target_margin": _micro_to_sec(item["sum_target_micro"]),
                "backup_next_margin": _micro_to_sec(item["backup_next_micro"]),
                "reaches_win_target": item["win_count"] >= bo5_win_target,
                "bo5_win_target": bo5_win_target,
                "mode": "matchup",
            }
        )

    return {
        "schemes": schemes,
        "diagnostics": diagnostics,
        "tier_gaps": build_tier_gaps(schemes[0] if schemes else None),
        "can_evaluate_margins": True,
        "entered_count": entered_count,
        "pending_entered_count": pending_entered_count,
        "max_win_count": max_win_count,
        "played_wins": played_wins,
        "played_losses": played_losses,
        "played_count": played_count,
        "need_wins": need_wins,
        "early_win_ready": False,
    }


# ---------------------------------------------------------------------------
# 4. MA9 Native Planner (bridges MA9 vehicle_ids, garage.json, & TD-safe hybrid)
# ---------------------------------------------------------------------------

DEFAULT_TD_MIN_THEORY_NITRO = 48.0
DEFAULT_TD_MIN_THEORY_HANDLING = 50.0
_TD_EXPERT_SPEED_TRACKS = frozenset({
    ("神山垭口", "冰封地堡"),
    ("明珠港口", "未来之路"),
    ("高地穿梭", "灯塔"),
    ("高地穿梭", "魔法岛屿"),
})


def load_mea_strategy(path: str | Path) -> dict[str, Any]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("schema_version") != 2 or not isinstance(doc.get("tracks"), list) or not isinstance(doc.get("cars"), list):
        raise ValueError(f"invalid MEA strategy snapshot: {path}")
    return doc


@dataclass
class MEAStrategyPlanner:
    """High-level Gauntlet planner backed by ``data/generated/duel_mea_strategy.json``."""

    doc: dict[str, Any]
    respect_garage_stars: bool = False

    def __post_init__(self) -> None:
        self.cars_by_id: dict[str, dict[str, Any]] = {
            c["vehicle_id"]: c for c in self.doc["cars"]
        }
        self.cars_by_nick: dict[str, dict[str, Any]] = {
            c["nickname"]: c for c in self.doc["cars"] if c.get("nickname")
        }
        self.nick_to_id: dict[str, str] = dict(self.doc.get("nickname_to_id") or {})
        self.id_to_nick: dict[str, str] = dict(self.doc.get("id_to_nickname") or {})
        self.title_to_id: dict[str, str] = dict(self.doc.get("title_to_id") or {})
        self.tracks_by_pair: dict[tuple[str, str], dict[str, Any]] = {
            (t["big"], t["small"]): t for t in self.doc["tracks"]
        }

    @classmethod
    def from_file(cls, path: str | Path) -> "MEAStrategyPlanner":
        return cls(load_mea_strategy(path))

    def resolve_to_nickname(self, car_ref: str | None) -> str | None:
        if not car_ref:
            return None
        if car_ref in self.cars_by_nick or car_ref in self.nick_to_id:
            return car_ref
        if car_ref in self.id_to_nick:
            return self.id_to_nick[car_ref]
        vid = self.title_to_id.get(car_ref)
        if vid and vid in self.id_to_nick:
            return self.id_to_nick[vid]
        return None

    def resolve_to_vehicle_id(self, car_ref: str | None) -> str | None:
        if not car_ref:
            return None
        if car_ref in self.cars_by_id:
            return car_ref
        if car_ref in self.nick_to_id:
            return self.nick_to_id[car_ref]
        return self.title_to_id.get(car_ref)

    def normalize_owned_nicknames(self, owned: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for item in owned or ():
            nick = self.resolve_to_nickname(item)
            if nick:
                out.add(nick)
        return out

    def normalize_stars_map(self, stars_map: Mapping[str, int] | None) -> dict[str, int]:
        out: dict[str, int] = {}
        for k, v in (stars_map or {}).items():
            nick = self.resolve_to_nickname(k)
            if nick and type(v) is int and 1 <= v <= 6:
                out[nick] = v
        return out

    def _stars_for(self, zone: str, stars_map: Mapping[str, int]) -> Callable[[str], int]:
        def lookup(nick: str) -> int:
            car = self.cars_by_nick.get(nick)
            rule = car.get("star_rule") if car else None
            saved = stars_map.get(nick)
            reference = car_stars(rule, zone, saved, server="cn")
            # The reference editor can have a six-star minimum for a car
            # actually owned at two stars. The local runner must not promote
            # that car to six stars. Keep zone caps and the editor defaults.
            if self.respect_garage_stars and saved is not None:
                return min(reference, saved)
            return reference

        return lookup

    def _decorate_slot(
        self,
        slot_index: int,
        track_pair: tuple[str, str] | None,
        nick: str | None,
        *,
        priority: int | None = None,
        time: float | None = None,
        margin: float | None = None,
        opponent_time: float | None = None,
        outcome: str = "pending",
        discarded: bool = False,
        discard_reason: str = "",
        tier_source: str | None = None,
    ) -> dict[str, Any]:
        vid = self.resolve_to_vehicle_id(nick) if nick else None
        meta = self.cars_by_id.get(vid) if vid else None
        return {
            "slot": slot_index,
            "track": {"big": track_pair[0], "small": track_pair[1]} if track_pair else None,
            "vehicle_id": vid,
            "title": meta["title"] if meta else None,
            "nickname": nick,
            "class": meta["class"] if meta else None,
            "score": meta["score"] if meta else None,
            "nitro": meta["nitro"] if meta else None,
            "handling": meta["handling"] if meta else None,
            "priority": priority,
            "time": time,
            "margin": margin,
            "opponent_time": opponent_time,
            "outcome": outcome,
            "discarded": discarded,
            "discard_reason": discard_reason,
            **({"tier_source": tier_source} if tier_source else {}),
        }

    def _prepare_standard_candidates(
        self,
        tracks: list[tuple[str, str] | None],
        zone: str,
        tier: str,
        *,
        stars_map: Mapping[str, int] | None = None,
        oc_map: Mapping[str, bool] | None = None,
        route_states: list[str] | None = None,
        include_times: bool = True,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any] | None]]:
        zkey = zone_key_of(zone)
        norm_stars = self.normalize_stars_map(stars_map)
        norm_oc = {
            nick: bool(v)
            for k, v in (oc_map or {}).items()
            if (nick := self.resolve_to_nickname(k)) is not None
        }
        track_objs: list[dict[str, Any] | None] = []
        entries_per_slot: list[list[dict[str, Any]] | None] = []
        for pair in tracks:
            t_obj = self.tracks_by_pair.get(pair) if pair else None
            track_objs.append(t_obj)
            entries_per_slot.append(
                _track_tier_entries(t_obj, zkey, tier) if t_obj is not None else None
            )
        candidates = prepare_map_candidates(
            entries_per_slot,
            tier=tier,
            stars_for=self._stars_for(zkey, norm_stars),
            oc_map=norm_oc,
            route_states=route_states,
            include_times=include_times,
        )
        return candidates, track_objs

    def plan_lineup(
        self,
        tracks: list[tuple[str, str] | None],
        zone: str,
        owned: Iterable[str],
        *,
        tier: str = "高手",
        stars_map: Mapping[str, int] | None = None,
        oc_map: Mapping[str, bool] | None = None,
        route_states: list[str] | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Standard MEA 5-track allocation for any tier (理论/高手/普通/自动)."""
        if zone_key_of(zone) not in ZONES:
            raise ValueError(f"unsupported zone: {zone}")
        if tier not in TIERS:
            raise ValueError(f"unsupported tier: {tier}")
        owned_nicks = self.normalize_owned_nicknames(owned)
        cands, _ = self._prepare_standard_candidates(
            tracks, zone, tier, stars_map=stars_map, oc_map=oc_map, route_states=route_states
        )
        if tier in TIMED_TIERS:
            raw_schemes = generate_ranked_schemes(cands, owned_nicks, limit=limit)
        else:
            raw_schemes = generate_pareto_schemes(cands, owned_nicks, max_schemes_limit=limit)

        plans = []
        for raw in raw_schemes:
            slots = [
                self._decorate_slot(
                    idx + 1,
                    tracks[idx],
                    nick,
                    priority=raw["vector"][idx] if nick else None,
                    time=(cands[idx].get("times") or {}).get(nick) if nick else None,
                )
                for idx, nick in enumerate(raw["assignment"])
            ]
            plans.append(
                {
                    "slots": slots,
                    "filled_slots": sum(1 for s in slots if s["vehicle_id"] is not None),
                    "priority_sum": sum(raw["vector"]),
                    "total_time": (
                        _round_js(sum(s["time"] for s in slots if s["time"] is not None), 3)
                        if all(s["time"] is not None for s in slots) and slots
                        else None
                    ),
                }
            )
        return {
            "zone": zone_key_of(zone),
            "tier": tier,
            "plans": plans,
            "complete": bool(plans and plans[0]["filled_slots"] == len(tracks)),
            "requires_live_vehicle_and_fuel_verification": True,
        }

    def plan_bo5_matchup(
        self,
        tracks: list[tuple[str, str] | None],
        zone: str,
        owned: Iterable[str],
        opponent_times: Iterable[Any],
        *,
        slot_outcomes: Iterable[str | None] | None = None,
        round_used_cars: Iterable[str] | None = None,
        slot_used_cars: Iterable[str | None] | None = None,
        tier: str = "高手",
        stars_map: Mapping[str, int] | None = None,
        oc_map: Mapping[str, bool] | None = None,
        route_states: list[str] | None = None,
        map_bans: list[Iterable[str] | None] | None = None,
        map_locks: list[str | None] | None = None,
        map_discards: list[bool] | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Full MEA BO5 attack matchup planner with MA9 vehicle_id enrichment."""
        zkey = zone_key_of(zone)
        owned_nicks = self.normalize_owned_nicknames(owned)
        used_nicks = self.normalize_owned_nicknames(round_used_cars or ())
        s_used_nicks = [self.resolve_to_nickname(c) for c in (slot_used_cars or ())]
        norm_bans = (
            [self.normalize_owned_nicknames(b) if b else None for b in map_bans]
            if map_bans
            else None
        )
        norm_locks = [self.resolve_to_nickname(c) for c in map_locks] if map_locks else None

        cands, track_objs = self._prepare_standard_candidates(
            tracks, zkey, tier, stars_map=stars_map, oc_map=oc_map, route_states=route_states
        )
        track_meta = [
            {"big": pair[0], "small": pair[1], "track_data": obj} if pair else None
            for pair, obj in zip(tracks, track_objs)
        ]
        raw = generate_matchup_schemes(
            cands,
            owned_nicks,
            opponent_times,
            zone=zkey,
            tier=tier,
            limit=limit,
            slot_outcomes=slot_outcomes,
            round_used_cars=used_nicks,
            slot_used_cars=s_used_nicks,
            map_bans=norm_bans,
            map_locks=norm_locks,
            map_discards=map_discards,
            tracks=track_meta,
            route_states=route_states,
            oc_map=oc_map,
        )

        plans = []
        for sch in raw["schemes"]:
            slots = [
                self._decorate_slot(
                    idx + 1,
                    tracks[idx],
                    sch["assignment"][idx],
                    priority=sch["vector"][idx] if sch["assignment"][idx] else None,
                    time=sch["car_times"][idx],
                    margin=sch["margins"][idx],
                    opponent_time=sch["opponent_times"][idx],
                    outcome=sch["outcomes"][idx],
                    discarded=sch["discarded"][idx],
                    discard_reason=sch["discard_reasons"][idx],
                )
                for idx in range(len(tracks))
            ]
            # Recommend the safest active pending slot to play next.
            playable = [
                s for s in slots if s["outcome"] == "pending" and not s["discarded"] and s["vehicle_id"]
            ]
            playable.sort(key=lambda s: (-(s["margin"] if s["margin"] is not None else -1e9), s["slot"]))
            plans.append(
                {
                    **sch,
                    "slots": slots,
                    "recommended_next_slot": playable[0]["slot"] if playable else None,
                }
            )
        return {
            **raw,
            "zone": zkey,
            "tier": tier,
            "plans": plans,
            "requires_live_vehicle_and_fuel_verification": True,
        }

    def plan_td_auto_first(
        self,
        tracks: list[tuple[str, str] | None],
        zone: str,
        owned: Iterable[str],
        *,
        opponent_times: Iterable[Any] | None = None,
        slot_outcomes: Iterable[str | None] | None = None,
        round_used_cars: Iterable[str] | None = None,
        slot_used_cars: Iterable[str | None] | None = None,
        stars_map: Mapping[str, int] | None = None,
        star_hints: Mapping[str, int] | None = None,
        td_live_scores: Mapping[tuple[str, str], Mapping[str, float]] | None = None,
        min_theory_nitro: float = DEFAULT_TD_MIN_THEORY_NITRO,
        min_theory_handling: float = DEFAULT_TD_MIN_THEORY_HANDLING,
        limit: int = 5,
        check_cancelled: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """TouchDrive-safe hybrid Gauntlet planner with empirical vehicle gates.

        Per-track candidate admission strictly follows:
        1. ``自动`` tier cars (priority band 0).
        2. ``高手`` tier non-special-route (``sc=False``) cars — admitted (band 1).
        3. ``理论`` tier non-special-route (``sc=False``) cars — admitted ONLY if
           ``nitro >= min_theory_nitro`` (default 48) AND ``handling >= min_theory_handling``
           (default 50), filtering out low-nitro manual-only cars (e.g. Bolide).

        Speed cars outside 自由落体 require a normal, non-OC 高手 time on
        a listed track in the current zone. They compete at the 高手 tier.
        Optional ``td_live_scores`` (keyed by ``(big, small) -> {nick_or_vid: seconds}``)
        overrides lap times with measured TouchDrive lap-time benchmarks.
        """
        zkey = zone_key_of(zone)
        owned_nicks = self.normalize_owned_nicknames(owned)
        norm_stars = self.normalize_stars_map(stars_map)
        # The hard five-star rule below reads only norm_stars. An estimate
        # from a saved card or tier ceiling can affect ordering only.
        planning_stars = {**self.normalize_stars_map(star_hints), **norm_stars}
        stars_fn = self._stars_for(zkey, planning_stars)
        slot_used_cars = list(slot_used_cars or ())
        round_used_cars = list(round_used_cars or ())
        reserved = self.normalize_owned_nicknames(round_used_cars + [k for k in slot_used_cars if k])
        available = owned_nicks - reserved

        def speed_car(nick: str) -> bool:
            meta = self.cars_by_nick.get(nick, {})
            return (nick in {"杰皇", "杰哥", "玻璃", "f5", "f5r", "恶魔", "cc850"}
                    or (meta.get("max_speed") or 0) >= 450)

        def untimed_shortfall(nick):
            # Two untimed cars in the same TD tier have no lap to adjust.
            # Defer a car below its own reference minimum, never invent a
            # time, compare different classes by raw star count, or ban it.
            if not self.respect_garage_stars or nick not in planning_stars:
                return 0
            rule = self.cars_by_nick.get(nick, {}).get("star_rule")
            return max(0, star_range(rule, zkey)["min"] - planning_stars[nick])

        candidates: list[dict[str, Any]] = []
        track_meta: list[dict[str, Any] | None] = []
        slot_sources: list[dict[str, str]] = []

        for pair in tracks:
            if check_cancelled is not None:
                check_cancelled()
            t_obj = self.tracks_by_pair.get(pair) if pair else None
            track_meta.append({"big": pair[0], "small": pair[1], "track_data": t_obj} if pair else None)
            if t_obj is None:
                candidates.append({"groups": [], "car_to_priority": {}, "times": {}})
                slot_sources.append({})
                continue

            auto_entries = _track_tier_entries(t_obj, zkey, "自动")
            expert_entries = _track_tier_entries(t_obj, zkey, "高手")
            theory_entries = _track_tier_entries(t_obj, zkey, "理论")

            # A TD observation can refine an eligible time, never unlock a car.
            expert_speed: set[str] = set()
            if pair in _TD_EXPERT_SPEED_TRACKS:
                # Keep the same valid samples for admission and star interpolation.
                usable = []
                for raw in _filter_track_entries_by_route(expert_entries, route_state="off"):
                    nick = _entry_car_name(raw)
                    if nick and speed_car(nick):
                        if nick not in available or not _is_pos_finite(raw.get("time")):
                            continue
                        expert_speed.add(nick)
                    usable.append(raw)
                expert_entries = usable

            live_map: dict[str, float] = {}
            if td_live_scores and pair in td_live_scores:
                for k, tval in td_live_scores[pair].items():
                    nk = self.resolve_to_nickname(k)
                    if nk and _is_pos_finite(tval):
                        live_map[nk] = float(tval)

            admitted: list[tuple[int, float, int, str]] = []
            seen: set[str] = set()
            times: dict[str, float | None] = {}
            sources: dict[str, str] = {}
            order = 0

            def _try_time(nick: str) -> tuple[float | None, str | None]:
                if nick in live_map:
                    return live_map[nick], "td_live"
                et = effective_time(expert_entries, nick, "高手", stars_fn(nick), route_state="off")
                if et is not None:
                    return et, None
                tt = effective_time(theory_entries, nick, "理论", stars_fn(nick), route_state="off")
                if tt is not None:
                    return tt, None
                return None, None

            # A dual-listed speed car must reach 高手 before deduplication.
            for raw in auto_entries:
                if raw.get("sc"):
                    continue
                nick = _entry_car_name(raw)
                if not nick or nick in seen or nick in expert_speed:
                    continue
                seen.add(nick)
                order += 1
                t, tsrc = _try_time(nick)
                times[nick] = t
                sources[nick] = tsrc or "自动"
                admitted.append((0, t if t is not None else 1e9, order, nick))

            # Band 1: 高手 (non-sc)
            for raw in expert_entries:
                if raw.get("sc") or _entry_car_oc(raw):
                    continue
                nick = _entry_car_name(raw)
                if not nick or nick in seen:
                    continue
                t = live_map.get(nick) or effective_time(
                    expert_entries, nick, "高手", stars_fn(nick), route_state="off"
                )
                if t is None:
                    continue
                seen.add(nick)
                order += 1
                times[nick] = t
                sources[nick] = "td_live" if nick in live_map else "高手"
                admitted.append((1, t, order, nick))

            # Band 2: 理论 (non-sc, TD-safe nitro & handling gate)
            for raw in theory_entries:
                if raw.get("sc") or _entry_car_oc(raw):
                    continue
                nick = _entry_car_name(raw)
                if not nick or nick in seen:
                    continue
                meta = self.cars_by_nick.get(nick)
                if not meta:
                    continue
                nitro = meta.get("nitro")
                handling = meta.get("handling")
                if nitro is None or handling is None:
                    continue
                if float(nitro) < min_theory_nitro or float(handling) < min_theory_handling:
                    continue
                t = live_map.get(nick) or effective_time(
                    theory_entries, nick, "理论", stars_fn(nick), route_state="off"
                )
                if t is None:
                    continue
                seen.add(nick)
                order += 1
                times[nick] = t
                sources[nick] = "td_live" if nick in live_map else "理论兜底"
                admitted.append((2, t, order, nick))

            # Balance fallback for standard five-map TouchDrive only. Never
            # import a shortcut time, nor claim the car is a per-map pick.
            td_preferred = ("9x8", "sgt", "英灵殿", "六子", "650s", "fp1", "sf90",
                            "西安", "塞纳", "499p", "t牛", "007s", "霓虹gtr", "fe3",
                            "小牛", "600lt", "mc20gt2", "ep9", "f8", "新康塔什", "腾风", "mc20", "速尾")
            def eligible(nick):
                if nick in {"21c", "c2", "肥龙"} and norm_stars.get(nick, 0) < 5:
                    return False
                return pair == ("神山垭口", "自由落体") or nick in expert_speed or not speed_car(nick)
            admitted = [item for item in admitted if eligible(item[3])]
            if len(tracks) == 5:
                for nick in td_preferred:
                    meta = self.cars_by_nick.get(nick, {})
                    if (not eligible(nick) or nick in seen or nick not in owned_nicks or zkey not in meta.get("zones", ())
                            or (meta.get("nitro") or 0) < min_theory_nitro
                            or (meta.get("handling") or 0) < min_theory_handling):
                        continue
                    order += 1
                    times[nick] = None
                    sources[nick] = "自动挡三维备选"
                    admitted.append((3, 1e9, order, nick))

            # The four expert exceptions compete with preferred cars at the
            # same tier, ahead of untimed reserves. Keep 自由落体 unchanged.
            def td_band(item):
                tier, _, _, nick = item
                meta = self.cars_by_nick.get(nick, {})
                if nick not in expert_speed and (
                        nick in {"杰皇", "f5", "f5r", "杰哥", "玻璃"} or (meta.get("max_speed") or 0) >= 480):
                    return 0 if tier == 0 else 8
                if tier == 3:
                    return 4
                balanced = nick in td_preferred or nick in expert_speed
                if nick in live_map:
                    return 0 if balanced else 1
                if balanced:
                    return 1 if tier == 0 else 2
                if tier == 0:
                    return 3
                suitable = ((meta.get("handling") or 0) >= min_theory_handling
                            and (meta.get("nitro") or 0) >= min_theory_nitro
                            and (meta.get("max_speed") or 0) < 450)
                return 5 if suitable else 5 + tier

            admitted.sort(key=lambda item: (
                td_band(item), item[0], item[1],
                untimed_shortfall(item[3]) if times.get(item[3]) is None else 0, item[2]))
            groups = [[nick] for _, _, _, nick in admitted]
            c2p = {item[3]: td_band(item) * 10 + min(i, 9) for i, item in enumerate(admitted)}
            candidates.append({"groups": groups, "car_to_priority": c2p, "times": times})
            slot_sources.append(sources)

        # Allocate unique TD choices before the BO5 margin optimizer.
        # Otherwise a faster manual lap can override every automatic tier.
        slot_outcomes = list(slot_outcomes or ())
        pending = [i for i in range(len(tracks))
                   if i >= len(slot_outcomes) or slot_outcomes[i] not in ("win", "loss")]
        ranked = generate_ranked_schemes(
            [dict(candidates[i], times={}) for i in pending], available, limit,
            check_cancelled=check_cancelled)
        if ranked and all(ranked[0]["assignment"]):
            for i, nick in zip(pending, ranked[0]["assignment"]):
                candidates[i] = dict(candidates[i], groups=[[nick]],
                                     times={nick: candidates[i]["times"].get(nick)},
                                     car_to_priority={nick: candidates[i]["car_to_priority"][nick]})
        opponent_times = list(opponent_times or ())
        has_opp = any(parse_opponent_time(v) is not None for v in opponent_times)
        if has_opp:
            raw = generate_matchup_schemes(
                candidates,
                available,
                opponent_times or (),
                zone=zkey,
                tier="高手",
                limit=limit,
                slot_outcomes=slot_outcomes,
                round_used_cars=self.normalize_owned_nicknames(round_used_cars or ()),
                slot_used_cars=[self.resolve_to_nickname(c) for c in (slot_used_cars or ())],
                tracks=track_meta,
                check_cancelled=check_cancelled,
            )
            plans = []
            for sch in raw["schemes"]:
                slots = [
                    self._decorate_slot(
                        idx + 1,
                        tracks[idx],
                        sch["assignment"][idx],
                        priority=sch["vector"][idx] if sch["assignment"][idx] else None,
                        time=sch["car_times"][idx],
                        margin=sch["margins"][idx],
                        opponent_time=sch["opponent_times"][idx],
                        outcome=sch["outcomes"][idx],
                        discarded=sch["discarded"][idx],
                        discard_reason=sch["discard_reasons"][idx],
                        tier_source=slot_sources[idx].get(sch["assignment"][idx])
                        if sch["assignment"][idx]
                        else None,
                    )
                    for idx in range(len(tracks))
                ]
                # BO5 cannot score an untimed auto entry, but the game
                # still requires a physical car. Keep its margin unknown.
                if ranked and all(ranked[0]["assignment"]):
                    for i, nick in zip(pending, ranked[0]["assignment"]):
                        if not slots[i]["vehicle_id"] and sch["discarded"][i]:
                            slots[i] = self._decorate_slot(
                                i + 1, tracks[i], nick, priority=candidates[i]["car_to_priority"][nick],
                                time=candidates[i]["times"].get(nick), opponent_time=sch["opponent_times"][i],
                                discarded=True, discard_reason=sch["discard_reasons"][i],
                                tier_source=slot_sources[i].get(nick))
                playable = [
                    s for s in slots if s["outcome"] == "pending" and not s["discarded"] and s["vehicle_id"]
                ]
                playable.sort(key=lambda s: (-(s["margin"] if s["margin"] is not None else -1e9), s["slot"]))
                plans.append(
                    {
                        **sch,
                        "slots": slots,
                        "recommended_next_slot": playable[0]["slot"] if playable else None,
                    }
                )
            return {
                **raw,
                "zone": zkey,
                "strategy_mode": "td_auto_first_bo5",
                "plans": plans,
                "requires_live_vehicle_and_fuel_verification": True,
            }

        raw_schemes = generate_pareto_schemes(candidates, available, max_schemes_limit=limit,
                                              check_cancelled=check_cancelled)
        plans = []
        for sch in raw_schemes:
            slots = [
                self._decorate_slot(
                    idx + 1,
                    tracks[idx],
                    nick,
                    priority=sch["vector"][idx] if nick else None,
                    time=(candidates[idx].get("times") or {}).get(nick) if nick else None,
                    tier_source=slot_sources[idx].get(nick) if nick else None,
                )
                for idx, nick in enumerate(sch["assignment"])
            ]
            plans.append(
                {
                    "slots": slots,
                    "filled_slots": sum(1 for s in slots if s["vehicle_id"] is not None),
                    "priority_sum": sum(sch["vector"]),
                }
            )
        return {
            "zone": zkey,
            "strategy_mode": "td_auto_first_lineup",
            "plans": plans,
            "complete": bool(plans and plans[0]["filled_slots"] == len(tracks)),
            "requires_live_vehicle_and_fuel_verification": True,
        }
