"""Regression checks for the offline compiler and shipped Strategy v2 tables."""
from copy import deepcopy
import json
import hashlib
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.engine.route_share_schema import build_strategy_share_payload
from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
from ma9_agent.race_strategy_schema import progress_in_ranges, validate_strategy_bundle_v2
from tools import realign_strategies_v2 as compiler


@pytest.fixture(scope="module")
def bundles():
    return {k: json.loads((compiler.GENERATED / f"{k}_strategies_v2.json").read_bytes())
            for k in compiler.SIZES}


def test_strict_union_and_load(bundles):
    all_tracks, mp, gauntlet = (compiler.index(bundles[k])
                                for k in ("all_261", "multiplayer", "gauntlet"))
    assert (len(all_tracks), len(mp), len(gauntlet)) == (261, 178, 83)
    assert mp.keys().isdisjoint(gauntlet)
    # All tracks and the Gauntlet-specific variant ship separate action sequences.
    special = ("高地穿梭", "高原峡谷")
    merged = mp | gauntlet
    differences = {k for k, track in all_tracks.items() if track != merged[k]}
    assert differences <= {special}
    if differences:
        assert all_tracks[special] == dict(merged[special], actions=all_tracks[special]["actions"])
        for table, digest in ((all_tracks, "bcdadc4dab680c52a2d4688444a99dd970984592a237f74f508f6d67faec8bd9"),
                              (gauntlet, "81147df66a539477b2d6f1b8a4ee2d55308c08f8e8d0e1d0b75aee51fe26a560")):
            assert hashlib.sha256(json.dumps(table[special]["actions"], sort_keys=True).encode()).hexdigest() == digest
        with pytest.raises(ValueError, match="disagree"):
            compiler.compile_bundles(deepcopy(bundles))
    for bundle in bundles.values():
        validate_strategy_bundle_v2(bundle)
    for track in all_tracks.values():
        assert StrategyV2Controller(track).actions == track["actions"]
        build_strategy_share_payload(track)


def test_fixed_point_and_no_second_write(bundles, tmp_path):
    bundles = deepcopy(bundles)
    city, route = "高地穿梭", "高原峡谷"
    bundles["gauntlet"]["tracks"][city][route] = deepcopy(bundles["all_261"]["tracks"][city][route])
    original = deepcopy(bundles)
    edited = compiler.index(original["multiplayer"])
    key = next(k for k, t in edited.items() if any(
        a.get("blue_fallback_ms") == 650 and "tap_nitro" in a["id"] for a in t["actions"]))
    edited[key]["actions"][0]["note"] = "manual change"
    with pytest.raises(ValueError, match="disagree"):
        compiler.compile_bundles(original)

    # Reintroduce a pre-conversion gate in both views so pass one must write.
    for k in ("all_261", "multiplayer"):
        restored = deepcopy(compiler.index(bundles[k])[key])
        point = next(a for a in restored["actions"] if a.get("blue_fallback_ms") == 650
                     and "tap_nitro" in a["id"])
        point["action"] = "nitro_yellow"
        del point["blue_fallback_ms"]
        original[k]["tracks"][key[0]][key[1]] = restored
    paths = [tmp_path / f"{k}_strategies_v2.json" for k in original]
    for path, doc in zip(paths, original.values()):
        path.write_text(json.dumps(doc), encoding="utf-8")
    assert compiler.main(tmp_path) == 2
    snapshot = [(p.stat().st_mtime_ns, p.read_bytes()) for p in paths]
    assert compiler.main(tmp_path) == 0
    assert snapshot == [(p.stat().st_mtime_ns, p.read_bytes()) for p in paths]
    assert [json.loads(p.read_bytes()) for p in paths] == list(bundles.values())


def test_coverage_and_windows(bundles):
    totals = compiler.counts(bundles["all_261"])
    assert totals["double_tap_360"] >= 45  # 15 before realignment
    assert compiler.counts(bundles["multiplayer"])["double_tap_360"] >= 25
    assert totals["nitro_cut"] >= 12  # formerly only Paris
    assert totals["nitro_blue"] >= 1000  # 933 before folding exit sprays
    blue650 = 0
    for track in compiler.index(bundles["all_261"]).values():
        policy, actions = track["nitro_policy"], track["actions"]
        assert actions == sorted(actions, key=compiler.progress)
        assert len({a["id"] for a in actions}) == len(actions)
        drifts = [a for a in actions if a["action"] == "hold_drift"]
        for i, a in enumerate(actions):
            p = a["progress_gte"]
            if a["action"] == "hold_drift" and a["until_progress_gte"] - p <= 6:
                assert a["max_duration_ms"] <= 2400
            if a["action"] in compiler.SPRAYS:
                for d in drifts:
                    delta = p - d["until_progress_gte"]
                    if abs(delta) <= 1:
                        assert a["action"] != "nitro_" + d["exit_nitro"]
                    if delta in (0, 1):
                        assert d["exit_nitro"] != "none"
                assert not any(x["action"] == a["action"] and x["progress_gte"] <= p+1
                               for x in actions[i+1:])
            if a["id"].startswith("flat_ramp_360_p"):
                assert (a["action"], a["post_nitro"], a["post_delay_ms"]) == (
                    "double_tap_360", "orange", 120)
                assert "barrel" not in a["note"].lower()
                for x in actions:
                    if x is not a:
                        margin = 2 if x["action"] in compiler.SPRAYS else 3
                        assert (x["progress_gte"] >= p+margin or
                                x.get("until_progress_gte", x["progress_gte"]) <= p-margin)
                assert all(progress_in_ranges(q, policy["sw_suppress_ranges"])
                           for q in range(p-4, p))
            if a["id"].startswith("air_cut_p"):
                takeoff, land = actions[i-1], actions[i+1]
                assert takeoff["not_after"] < p <= a["not_after"] < land["progress_gte"]
                assert land["action"] == "nitro_blue"
                tuned = track["track"] == "发夹弯冲刺" and land["id"] == "finish_sprint_blue"
                assert land["blue_fallback_ms"] == (420 if tuned else 650)
                assert (actions[i+2]["progress_gte"] if i+2 < len(actions) else 100) >= (
                    takeoff["progress_gte"] + 8)
                for key in ("sw_suppress_ranges", "blue_suppress_ranges"):
                    assert all(progress_in_ranges(q, policy[key]) for q in range(p, land["progress_gte"]))
            if a.get("blue_fallback_ms") == 650:
                assert a["action"] == "nitro_blue"
                blue650 += 1
            if a.get("blue_fallback_ms") == 650 or a["action"] in ("nitro_cut", "double_tap_360"):
                assert not any(d["progress_gte"] <= p < d["until_progress_gte"] for d in drifts)
    assert blue650 >= 250


def test_preserve_paris_and_rolls(bundles):
    tracks = compiler.index(bundles["gauntlet"])
    paris = tracks["明珠港口", "东方巴黎"]
    assert [(a["progress_gte"], a["action"], a["not_after"], a.get("blue_fallback_ms"))
            for a in paris["actions"] if 55 <= a["progress_gte"] <= 68] == [
        (57, "nitro_orange", 65, None), (60, "nitro_cut", 62, None), (63, "nitro_blue", 68, 450)]
    for key in ("sw_suppress_ranges", "blue_suppress_ranges"):
        assert [60, 62] in paris["nitro_policy"][key]
    for t in tracks.values():
        if t.get("event_id") in (431, 448):
            p = 15 if t["event_id"] == 431 else 30
            assert next(a for a in t["actions"] if a["progress_gte"] == p)["action"] == "nitro_orange"


def sample(actions):
    return dict(schema_version=2, city="city", track="track", notes="2 spin360 stripped",
                nitro_policy=dict(sw_suppress_ranges=[[10, 13]], blue_suppress_ranges=[[10, 13]]),
                actions=actions)


@pytest.mark.parametrize("color", ["orange", "yellow", "sw", "blue"])
@pytest.mark.parametrize("offset", [0, 1])
def test_atomic_exit(color, offset):
    doc = sample([
        dict(id="bend", progress_gte=10, action="hold_drift", until_progress_gte=14,
             exit_nitro="none", post_delay_ms=100, max_duration_ms=3300),
        dict(id="exit", progress_gte=14+offset, action="nitro_" + color),
    ])
    compiler.realign_track(doc)
    drift, = doc["actions"]
    assert drift["exit_nitro"] == color and "post_delay_ms" not in drift
    assert drift["max_duration_ms"] == 2200
    assert [10, 13] not in doc["nitro_policy"]["sw_suppress_ranges"]
    ctrl = StrategyV2Controller(doc)
    assert ctrl.step(0, 10).drift_cmd == "hold"
    cmd = ctrl.step(.7, 14, TDHudSnapshot(sw_ready=True, nitro_fill=1))
    assert cmd.drift_cmd == "release"
    assert cmd.nitro_cmd == ("tap_1" if color in ("blue", "yellow") else "double_tap")


def test_air_cut_suppresses_auto_and_locks_blue():
    doc = sample([
        dict(id="flat_ramp_air", progress_gte=15, action="nitro_orange"),
        dict(id="landing_blue", progress_gte=23, action="nitro_blue"),
    ])
    compiler.realign_track(doc)
    ctrl = StrategyV2Controller(doc)
    assert ctrl.step(0, 15).drift_cmd == "double_tap_360"
    assert ctrl.step(.13, 16).nitro_cmd == "double_tap"
    assert ctrl.step(1, 20).drift_cmd == "tap_cut"
    hud = TDHudSnapshot(nitro_fill=1, sw_ready=True, in_perfect_blue_zone=True)
    assert ctrl.step(2, 22, hud).nitro_cmd == "none"
    assert ctrl.step(2.2, 23).nitro_cmd == "tap_1"
    assert ctrl.step(2.86, 24, TDHudSnapshot(nitro_fill=.6)).nitro_cmd == "tap_1"


def test_count_alone_is_not_a_ramp_and_short_yellow_is_preserved():
    doc = sample([
        dict(id="ordinary", action="nitro_orange", progress_gte=12),
        dict(id="ramp_air", action="nitro_orange", note="barrel roll", progress_gte=25),
        dict(id="turn", action="swipe_right", progress_gte=40),
        dict(id="bridge_drop", action="nitro_orange", progress_gte=42),
        dict(id="brief", action="nitro_yellow", progress_gte=50),
        dict(id="next", action="nitro_orange", progress_gte=52),
    ])
    before = deepcopy(doc["actions"])
    compiler.realign_track(doc)
    assert doc["actions"] == before
