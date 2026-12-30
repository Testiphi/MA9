"""Offline, deterministic Strategy v2 realignment. Run with Python 3.10+.

Compile the two disjoint tables once, retaining the aggregate's key order and
metadata. Refuse divergent inputs instead of choosing a winner over live edits.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from importlib import import_module
import json
from pathlib import Path
import re
import sys
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
GENERATED = ROOT / "data/generated"
SIZES = {"all_261": 261, "multiplayer": 178, "gauntlet": 83}
SPRAYS = {"nitro_" + color for color in ("orange", "yellow", "blue", "sw")}
SPIN = "double_tap_360"
DRIFT = "hold_drift"
SW = "sw_suppress_ranges"
BLUE = "blue_suppress_ranges"

# Frozen, reviewed MP takeoffs. A count of stripped spins is NOT a location.
# spectator-viewer/maps/<code>/submaps.json (hashes: mp_track_alias_evidence)
# props.ramp_flat -> gameplay.json items.ramp_flat. Nearest 3D projection
# onto main_points, rounded % of cumulative length. Within 10 m, aligned
# ramp (-local X dot tangent >= .93), adjacent tangent dot >= .90, no
# projected roll within 3 points. Exclude portal routes with discontinuities.
# (event_id, English route) -> (flat prop index, projected progress).
FLAT_RAMPS = {
    (30, "TIBER STREAM"): ((7, 66),),
    (37, "WILDLANDS"): ((1, 10),),
    (41, "NANJING STROLL"): ((3, 23),),
    (70, "SHOPPING SPREE"): ((52, 43),),
    (75, "ALTERNATE ROUTE"): ((0, 66),),
    (85, "ASPHALT CAVE!"): ((14, 67),),
    (227, "DOWNHILL RUN"): ((22, 92),),
    (236, "ALL-INCLUSIVE"): ((75, 83),),
    (294, "WELCOME TO OSAKA"): ((38, 34), (15, 52)),
    (378, "DESERT RUN"): ((32, 38),),
    (381, "DESERT DRIFT"): ((36, 20),),
    (384, "SPRINT FINISH"): ((5, 6), (1, 18)),
    (521, "ICY LOOP"): ((27, 58),),
    (522, "COASTAL ICE"): ((29, 49),),
    (600, "BRIDGES OF PARIS"): ((27, 70),),
    (736, "SOARING HEIGHTS"): ((14, 85),),
    (737, "PATHWAY TO PROGRESS"): ((7, 21),),
    (738, "BEYOND BOUNDARIES"): ((19, 78),),
    (740, "SKYBORNE ODYSSEY"): ((14, 15),),
    (741, "BOLT OF SPEED"): ((1, 82),),
    (1775, "NIGHTTIME THRILLS"): ((5, 25),),
    (1777, "OCTO HORIZON ROUTE"): ((4, 57), (9, 84), (5, 92)),
    (1779, "HILLTOP HAVOC"): ((5, 63),),
    (1780, "AQUARIUM SPRINT"): ((4, 43),),
    (1848, "VERTIGO"): ((100, 45),),
    (1849, "EDGE RUNNER"): ((68, 90),),
    (2205, "SEASIDE EXPRESS"): ((4, 85),),
}

# Landing estimates on clear run-outs without a scripted landing spray.
# Keys include the original gate to avoid reusing a stale timing after edits.
LANDINGS = {
    (227, 92): 97,    # downhill finish
    (741, 82): 87,    # straight after the drop
    (2205, 85): 90,   # level straight
    (388, 25): 31,    # bridge drop into tunnel
    (385, 18): 25,    # long bridge jump before x2 bottle
    (529, 36): 48,    # ship ramp, airtime recorded through p47
    (607, 29): 40,    # third board ends p39
    (661, 90): 96,    # last red ramp to finish
    (1952, 12): 18,   # deck before the right fork
}
UNSAFE = re.compile(r"barrel|roll_ramp|rail.slide|pink ramp|滚筒|桶滚|hairpin|skip.{0,12}360|automatic|obstacle", re.I)
RAMP = re.compile(r"flat[ _-]ramp|bridge[ _-]drop|ramp\d*[_ -]air|red ramp", re.I)


def progress(a):
    return a["progress_gte"]


def end(a):
    return a.get("until_progress_gte", progress(a))


def label(a):
    return a.get("id", "") + " " + a.get("note", "")


def fold_exits(actions):
    result = []
    previous_spray = None
    drifts = []
    for a in actions:
        kind = a["action"]
        if kind == DRIFT:
            drifts.append(a)
            previous_spray = None
            span = end(a) - progress(a)
            if a.get("max_duration_ms", 0) > 2400 and span <= 6:
                a["max_duration_ms"] = 1800 if span <= 3 else 2200
        elif kind in SPRAYS:
            for drift in reversed(drifts):
                delta = progress(a) - end(drift)
                if delta not in (0, 1):
                    continue
                color = kind.removeprefix("nitro_")
                exit_kind = drift.get("exit_nitro", "none")
                if exit_kind == "none":
                    drift["exit_nitro"] = color
                    # Any positive delay opts into _SerialDrift, even 100 ms.
                    drift.pop("post_delay_ms", None)
                    drift["note"] = re.sub(r"exit=none(?: post_delay_ms=\d+)?",
                                           f"exit={color}", drift.get("note", ""))
                break
            if (previous_spray and kind == previous_spray["action"]
                    and progress(a) - progress(previous_spray) <= 1):
                continue
            previous_spray = a
        elif kind in (SPIN, "nitro_cut"):
            previous_spray = None
        result.append(a)

    # A spray one point *before* release can become a duplicate when
    # the spray one point after release has just been folded.
    return [a for a in result if a["action"] not in SPRAYS or not any(
        abs(progress(a) - end(d)) <= 1 and a["action"] == "nitro_" + d.get("exit_nitro", "none")
        for d in drifts
    )]


def safe_lip(actions, p, replaced):
    for a in actions:
        if a is replaced:
            continue
        margin = 2 if a["action"] in SPRAYS else 3
        if progress(a) - margin < p < end(a) + margin:
            return False
    return True


def restore_spins(track, actions):
    stripped = re.search(r"(\d+) spin360 stripped", track.get("notes", ""))
    places = []
    if stripped and int(stripped[1]):
        key = (track.get("event_id"), track.get("en_route_name"))
        for idx, p in FLAT_RAMPS.get(key, ())[:int(stripped[1])]:
            near = next((a for a in actions if abs(progress(a) - p) <= 1
                         and a["action"] == "nitro_orange"), None)
            places.append((p, near, f"ramp_flat[{idx}]"))
    for i, a in enumerate(actions):
        # Ignore later icon groups in a note. The first clause describes
        # the current jump. Mixed flat/roll and roll-only gates are unsafe.
        if (track.get("event_id"), progress(a)) in {(431, 15), (448, 30)}:
            continue
        if a["action"] != "nitro_orange" or not RAMP.search(label(a).split(";")[0]):
            continue
        context = label(actions[i-1]) if i and actions[i-1]["action"].startswith("swipe") else ""
        if UNSAFE.search(context) or "pink ramp" in track.get("notes", "").lower():
            continue
        places.append((progress(a), a, a["id"]))
    for p, old, source in places:
        if not safe_lip(actions, p, old) or (old and UNSAFE.search(label(old))):
            continue
        point = dict(id=f"flat_ramp_360_p{p}", progress_gte=p, not_after=p+1,
                     action=SPIN, post_nitro="orange", post_delay_ms=120,
                     note=f"{source} at p{p}" + (": " + old.get("note", "") if old else ""))
        if old:
            actions.remove(old)
        actions.append(point)
    actions.sort(key=progress)


def add_landings(track, actions):
    extra = []
    for i, a in enumerate(actions):
        p = progress(a)
        if a["action"] != SPIN and not (
                a["action"] == "nitro_orange" and re.search(r"air|ramp|jump", a["id"])):
            continue
        if UNSAFE.search(label(a)) or a.get("post_nitro", "orange") != "orange":
            continue
        nxt = actions[i+1] if i+1 < len(actions) else None
        stop = progress(nxt) if nxt else 100
        if stop - p < 8 or any(progress(x) <= p < end(x) for x in actions):
            continue
        land = LANDINGS.get((track.get("event_id"), p))
        if land is not None:
            if not p + 5 <= land <= stop - 2:
                continue
            extra.append(dict(id=f"land_blue_p{land}", progress_gte=land,
                              not_after=land+1, action="nitro_blue", blue_fallback_ms=650))
        elif (nxt and nxt["action"] == "nitro_blue" and
              re.search(r"land|straight|sprint|descent", nxt["id"])):
            # Reuse the authored landing instead of stacking a second spray.
            land = stop
            nxt.setdefault("blue_fallback_ms", 650)
        else:
            continue
        cut = max(p + 3, land - 3)
        a["not_after"] = min(a.get("not_after", cut-1), cut-1)
        extra.append(dict(id=f"air_cut_p{cut}", progress_gte=cut,
                          not_after=land-1, action="nitro_cut"))
    actions.extend(extra)
    actions.sort(key=progress)


def upgrade_yellows(actions):
    for a in actions:
        p = progress(a)
        if a["action"] != "nitro_yellow" or not 4 <= p <= 97 or "single" in a["id"]:
            continue
        # Lane commands use a different channel. Require three points of
        # runway and never arm blue during a drift or a pending post-spin.
        if any(x is not a and not x["action"].startswith("swipe")
               and progress(x) < p+3 and end(x) >= p-1 for x in actions):
            continue
        a.update(action="nitro_blue", blue_fallback_ms=650)


def merge(ranges):
    result = []
    for lo, hi in sorted(ranges):
        if result and lo <= result[-1][1]:
            result[-1][1] = max(result[-1][1], hi)
        else:
            result.append([lo, hi])
    return result


def reserve(track, actions):
    policy = track["nitro_policy"]
    sw, blue = policy[SW], policy[BLUE]
    drifting = {p for a in actions if a["action"] == DRIFT
                for p in range(progress(a), end(a))}
    if sw == blue:
        # Includes merged consecutive drifts and stale shorter subranges.
        sw = [r for r in sw if not drifting.issuperset(range(r[0], r[1]+1))]
        blue = deepcopy(sw)
    for i, a in enumerate(actions):
        p = progress(a)
        if a["action"] == "nitro_cut":
            interval = [p, progress(actions[i+1])-1]
            sw.append(interval)
            blue.append(interval)
        elif (a["action"] in (SPIN, "nitro_sw") or a.get("exit_nitro") == "sw"
              or (a["action"] == "nitro_orange" and "ramp" in a["id"])):
            # If the approach is a drift, save on the straight before it.
            while p-1 in drifting:
                p -= 1
            if p >= 4:
                sw.append([max(0, p-5), p-1])
    policy[SW], policy[BLUE] = merge(sw), merge(blue)


def realign_track(track):
    # daily_loot.rail_left31 verifies the entire document before its A/B trial.
    if track["track"] == "喧闹铁路":
        return
    # Hand-tuned cut timings and their enclosing policy form one unit.
    if any(a["action"] == "nitro_cut" and not a.get("id", "").startswith("air_cut_p")
           for a in track["actions"]):
        return
    actions = fold_exits(track["actions"])
    restore_spins(track, actions)
    add_landings(track, actions)
    upgrade_yellows(actions)
    reserve(track, actions)
    track["actions"] = actions


def index(bundle):
    return {(city, name): doc for city, group in bundle["tracks"].items()
            for name, doc in group.items()}


def validate(bundles):
    # Load the stdlib-only validator without running the optional vision
    # imports in ma9_agent/__init__.py.
    package = ModuleType("_strategy_validation")
    package.__path__ = [str(ROOT / "agent/ma9_agent")]
    sys.modules.setdefault(package.__name__, package)
    schema = import_module(package.__name__ + ".race_strategy_schema")
    for key, size in SIZES.items():
        bundle = bundles[key]
        schema.validate_strategy_bundle_v2(bundle)
        if len(index(bundle)) != size or bundle["total_tracks"] != size:
            raise ValueError(f"{key}: expected {size} tracks")
    all_tracks, mp, gauntlet = (index(bundles[k]) for k in SIZES)
    if mp.keys() & gauntlet.keys() or all_tracks != mp | gauntlet:
        raise ValueError("strategy tables disagree")


def compile_bundles(bundles):
    validate(bundles)
    result = deepcopy(bundles)
    for key in ("multiplayer", "gauntlet"):
        for (city, name), track in index(result[key]).items():
            realign_track(track)
            result["all_261"]["tracks"][city][name] = deepcopy(track)
    validate(result)
    return result


def counts(bundle):
    return Counter(a["action"] for t in index(bundle).values() for a in t["actions"])


def main(directory=GENERATED):
    files = {k: directory / f"{k}_strategies_v2.json" for k in SIZES}
    before = {k: json.loads(path.read_bytes()) for k, path in files.items()}
    after = compile_bundles(before)
    if compile_bundles(after) != after:
        raise ValueError("non-idempotent result")
    changed = 0
    for key, path in files.items():
        if after[key] == before[key]:
            continue
        raw = json.dumps(after[key], ensure_ascii=False, indent=2) + "\n"
        path.write_bytes(raw.encode("utf-8"))
        changed += 1
    delta = counts(after["all_261"])
    delta.subtract(counts(before["all_261"]))
    print(f"{changed} files changed", {k: v for k, v in sorted(delta.items()) if v})
    return changed


if __name__ == "__main__":
    main()
