"""Offline unit tests for Strategy Format v2 schema, multi-format loader, and controller."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.mea_strategy import MEAStrategyPlanner
from ma9_agent.race_controller import (
    ActionKind,
    ScreenState,
    StrategyV2Controller,
    TDHudSnapshot,
    TD_TOUCH_COORDS_720P,
)
from ma9_agent.race_strategy_schema import (
    NitroPolicyV2,
    RaceStrategyCatalog,
    STRATEGY_V2_SCHEMA_VERSION,
    TDActionKind,
    build_strategy_bundle_v2,
    export_v1_compat_table,
    load_race_strategies,
    progress_in_ranges,
    validate_strategy_bundle_v2,
    validate_track_strategy_v2,
)


def sample_track_v2(
    *,
    city: str = "沙漠高速",
    track: str = "桥间争霸",
    status: str = "verified_live",
    aliases: list[str] | None = None,
    actions: list[dict] | None = None,
    benchmarks: list[dict] | None = None,
) -> dict:
    return {
        "schema_version": STRATEGY_V2_SCHEMA_VERSION,
        "city": city,
        "track": track,
        "aliases": list(aliases or []),
        "en_route_name": "BRIDGE_TEST",
        "city_asset": "CAIRO_TRACK",
        "event_id": 101,
        "duration_bucket": "30s",
        "race_length_m": 1680.5,
        "status": status,
        "has_special_route": False,
        "special_route_note": None,
        "nitro_policy": {
            "auto_sw": True,
            "auto_perfect_blue": True,
            "sw_suppress_ranges": [[62, 74]],
            "blue_suppress_ranges": [[40, 46]],
            "fallback_nitro_interval_ms": 5000,
            "min_nitro_for_fallback": 0.40,
        },
        "actions": list(actions) if actions is not None else [
            {"id": "launch", "progress_gte": 1, "not_after": 6, "action": "nitro_yellow"},
            {"id": "left_route", "progress_gte": 15, "not_after": 21, "action": "swipe_left"},
            {"id": "ramp_360", "progress_gte": 28, "not_after": 34, "action": "double_tap_360",
             "post_nitro": "orange", "post_delay_ms": 300},
            {"id": "mild_turn_blue", "progress_gte": 48, "not_after": 54, "action": "nitro_blue",
             "blue_fallback_ms": 420},
            {"id": "hairpin", "progress_gte": 64, "not_after": 70, "action": "hold_drift",
             "until_progress_gte": 73, "max_duration_ms": 1500, "exit_nitro": "sw"},
            {"id": "mid_slot", "progress_gte": 78, "not_after": 84, "action": "tap", "target": [640, 127]},
            {"id": "final_sw", "progress_gte": 88, "not_after": 96, "action": "nitro_sw", "require_sw": True},
        ],
        "notes": "Synthetic Strategy v2 unit test fixture",
        "benchmarks": list(benchmarks or []),
    }


class StrategyV2SchemaAndLoaderTest(unittest.TestCase):
    def test_generated_indexes_follow_track_documents(self):
        for name in ("gauntlet", "multiplayer", "all_261"):
            path = ROOT / "data/generated" / f"{name}_strategies_v2.json"
            bundle = json.loads(path.read_bytes())
            catalog = RaceStrategyCatalog(bundle)
            if "status_counts" in bundle:
                self.assertEqual(bundle["status_counts"], catalog.status_counts())
            for city, group in bundle["tracks"].items():
                for key, doc in group.items():
                    for alias in doc["aliases"]:
                        self.assertEqual(bundle["aliases"][f"{city}/{alias}"], [city, key])
            for city, key in bundle["aliases"].values():
                self.assertIn(key, bundle["tracks"][city])
            if name != "multiplayer":
                doc = catalog.get("海港博物馆", "飞越城市", allowed_statuses=None, allow_leaf_fallback=False)
                self.assertEqual((doc["track"], doc["event_id"]), ("飞越城市", 1951))
                self.assertIsNone(catalog.get("樱花港", "飞越城市", allowed_statuses=None, allow_leaf_fallback=False))

    def test_validates_all_v2_action_kinds_without_mutation(self) -> None:
        all_actions = [
            {"id": "a0", "progress_gte": 1, "action": "nitro_yellow"},
            {"id": "a1", "progress_gte": 5, "action": "swipe_left"},
            {"id": "a2", "progress_gte": 10, "action": "swipe_right"},
            {"id": "a3", "progress_gte": 15, "action": "tap", "target": [640, 127]},
            {"id": "a4", "progress_gte": 20, "action": "hold_drift", "until_progress_gte": 28,
             "max_duration_ms": 1400, "exit_nitro": "sw"},
            {"id": "a5", "progress_gte": 35, "action": "double_tap_360", "post_nitro": "orange", "post_delay_ms": 320},
            {"id": "a6", "progress_gte": 45, "action": "nitro_blue", "blue_fallback_ms": 480},
            {"id": "a7", "progress_gte": 55, "action": "nitro_orange"},
            {"id": "a8", "progress_gte": 65, "action": "nitro_sw", "require_sw": False},
            {"id": "a9", "progress_gte": 75, "action": "nitro_cut"},
            {"id": "a10", "progress_gte": 85, "action": "nitro_pair", "pair_delay_ms": 750, "once": True},
        ]
        self.assertEqual({a["action"] for a in all_actions}, {k.value for k in TDActionKind})
        doc = sample_track_v2(actions=all_actions)
        before = deepcopy(doc)
        validate_track_strategy_v2(doc)
        self.assertEqual(doc, before)

    def test_rejects_malformed_v2_tracks_and_bundles(self) -> None:
        valid = sample_track_v2()
        bad_docs = [
            {**valid, "schema_version": 1},
            {**valid, "unknown_top": 123},
            {**valid, "status": "experimental"},
            {**valid, "nitro_policy": {"auto_sw": "yes"}},
            {**valid, "nitro_policy": {"sw_suppress_ranges": [[70, 60]]}},
            {**valid, "nitro_policy": {"fallback_nitro_interval_ms": 100}},
            {**valid, "actions": [{"progress_gte": 20, "action": "tap"}]},  # missing target
            {**valid, "actions": [{"progress_gte": 20, "action": "hold_drift", "until_progress_gte": 15}]},
            {**valid, "actions": [{"progress_gte": 20, "action": "hold_drift", "max_duration_ms": 50}]},
            {**valid, "actions": [{"progress_gte": 20, "action": "nitro_blue", "blue_fallback_ms": 50}]},
            {**valid, "actions": [{"progress_gte": 30, "action": "nitro_yellow"},
                                  {"progress_gte": 20, "action": "nitro_orange"}]},  # unsorted
            {**valid, "actions": [{"progress_gte": 20, "not_after": 10, "action": "nitro_yellow"}]},
        ]
        for bad in bad_docs:
            with self.subTest(bad_keys=list(bad.keys())), self.assertRaises(ValueError):
                validate_track_strategy_v2(bad)

        # Duplicate track leaf across different cities must be rejected in bundle
        dup_bundle = {
            "schema_version": 2,
            "tracks": {
                "城市A": {"同名图": sample_track_v2(city="城市A", track="同名图")},
                "城市B": {"同名图": sample_track_v2(city="城市B", track="同名图")},
            },
        }
        with self.assertRaises(ValueError):
            validate_strategy_bundle_v2(dup_bundle)

    def test_loads_directory_bundle_single_track_and_legacy_v1_formats(self) -> None:
        doc_live = sample_track_v2(
            city="海港博物馆",
            track="飞越城市",
            aliases=["L.A. OVERRIDE"],
            status="verified_live",
            benchmarks=[
                {"mode": "strategy_v2", "nickname": "9x8", "official_time_s": 24.749},
                {"mode": "strategy_v2", "nickname": "9x8", "official_time_s": 25.100},
                {"mode": "handsoff", "nickname": "9x8", "official_time_s": 29.500},
            ],
        )
        doc_scouted = sample_track_v2(city="冰火岛", track="地心之外", status="scouted")
        doc_draft = sample_track_v2(city="狮城", track="狮城竞速", status="draft_3d_prior")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Directory tree of per-track v2 files
            for doc in (doc_live, doc_scouted, doc_draft):
                p = root / "strategies_td" / doc["city"] / f"{doc['track']}.json"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

            cat_dir = load_race_strategies(root / "strategies_td")
            self.assertEqual(cat_dir.source_format, "v2_dir")
            self.assertEqual(cat_dir.total_tracks, 3)
            self.assertEqual(cat_dir.status_counts(), {"verified_live": 1, "scouted": 1, "draft_3d_prior": 1})

            # Default status gating: verified_live, scouted, and draft_3d_prior all enabled;
            # explicit allowed_statuses still filters strictly.
            self.assertIsNotNone(cat_dir.get("海港博物馆", "飞越城市"))
            self.assertIsNotNone(cat_dir.get("海港博物馆", "L.A. OVERRIDE"))  # alias lookup
            self.assertIsNotNone(cat_dir.get(None, "L.A. OVERRIDE"))          # unique leaf alias fallback
            self.assertIsNotNone(cat_dir.get("冰火岛", "地心之外"))            # scouted enabled by default
            self.assertIsNotNone(cat_dir.get("狮城", "狮城竞速"))              # draft_3d_prior enabled by default
            self.assertIsNone(cat_dir.get("冰火岛", "地心之外", allowed_statuses=("verified_live",)))
            self.assertIsNotNone(cat_dir.get("冰火岛", "地心之外", allowed_statuses=("verified_live", "scouted")))
            self.assertIsNotNone(cat_dir.get("狮城", "狮城竞速", allowed_statuses=None))

            # Benchmark extraction -> best strategy_v2 time + alias key
            td_scores = cat_dir.extract_td_live_scores()
            self.assertEqual(td_scores[("海港博物馆", "飞越城市")]["9x8"], 24.749)
            self.assertEqual(td_scores[("海港博物馆", "L.A. OVERRIDE")]["9x8"], 24.749)

            # 2. Single aggregated bundle JSON
            bundle = build_strategy_bundle_v2(root / "strategies_td")
            bundle_path = root / "gauntlet_strategies_v2.json"
            bundle_path.write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
            cat_bundle = load_race_strategies(bundle_path)
            self.assertEqual(cat_bundle.source_format, "v2_bundle")
            self.assertEqual(cat_bundle.total_tracks, 3)
            self.assertEqual(cat_bundle.get("海港博物馆", "L.A. OVERRIDE")["track"], "飞越城市")

            # 3. Single track v2 JSON
            single_path = root / "strategies_td" / "冰火岛" / "地心之外.json"
            cat_single = load_race_strategies(single_path)
            self.assertEqual(cat_single.source_format, "v2_track")
            self.assertEqual(cat_single.total_tracks, 1)
            self.assertIsNotNone(cat_single.get("冰火岛", "地心之外", allowed_statuses=("scouted",)))

            # 4. Legacy v1 compat export & re-load
            v1_table = export_v1_compat_table(bundle)
            v1_path = root / "legacy_v1.json"
            v1_path.write_text(json.dumps(v1_table, ensure_ascii=False), encoding="utf-8")
            cat_v1 = load_race_strategies(v1_path)
            self.assertEqual(cat_v1.source_format, "v1_compat")
            self.assertEqual(cat_v1.total_tracks, 3)
            self.assertIsNotNone(cat_v1.get("海港博物馆", "飞越城市"))

    def test_extracted_td_live_scores_feed_mea_planner(self) -> None:
        strategy_path = ROOT / "data/generated/duel_mea_strategy.json"
        planner = MEAStrategyPlanner.from_file(strategy_path)
        doc = sample_track_v2(
            city="沙漠高速",
            track="隧道冲刺",
            status="verified_live",
            benchmarks=[{"mode": "strategy_v2", "nickname": "9x8", "official_time_s": 24.749}],
        )
        cat = RaceStrategyCatalog.from_payload(doc)
        td_scores = cat.extract_td_live_scores()
        plan = planner.plan_td_auto_first(
            [("沙漠高速", "隧道冲刺")],
            "五区",
            {"9x8", "玻璃"},
            opponent_times=[26.0],
            td_live_scores=td_scores,
        )
        slot0 = plan["plans"][0]["slots"][0]
        self.assertEqual(slot0["nickname"], "9x8")
        self.assertEqual(slot0["time"], 24.749)
        self.assertEqual(slot0["tier_source"], "td_live")


class StrategyV2ControllerTest(unittest.TestCase):
    def test_interrupts_and_monotonic_jump_guard(self) -> None:
        ctrl = StrategyV2Controller(sample_track_v2())
        self.assertEqual(TD_TOUCH_COORDS_720P["brake_drift"], (198, 545))
        self.assertEqual(TD_TOUCH_COORDS_720P["nitro"], (1082, 545))

        # Missing progress blocks strategy dispatch
        no_prog = ctrl.step(0.5, None, TDHudSnapshot())
        self.assertEqual(no_prog.source, "guard:no_progress")
        self.assertEqual(no_prog.nitro_cmd, "none")

        # Valid progress=1 fires launch nitro_yellow
        c1 = ctrl.step(1.0, 1, TDHudSnapshot(nitro_fill=0.4, nitro_stage="partial"))
        self.assertEqual(c1.nitro_cmd, "tap_1")
        self.assertIn("launch:nitro_yellow", c1.reasons)

        # Implausible jump 1 -> 90 rejected, baseline stays 1
        bad = ctrl.step(1.2, 90, TDHudSnapshot())
        self.assertEqual(bad.source, "guard:jump_rejected")
        self.assertEqual(ctrl.accepted_progress, 1)

        # Interrupt takes absolute priority and releases drift
        intr = ctrl.step(1.5, 10, TDHudSnapshot(), screen=ScreenState.ADVERTISEMENT)
        self.assertEqual(intr.interrupt, ActionKind.CLOSE_AD)
        self.assertEqual(intr.source, "interrupt")
        self.assertEqual(intr.drift_cmd, "release")

    def test_hold_drift_release_conditions_and_exit_nitro(self) -> None:
        # 1. Release by progress threshold
        doc = sample_track_v2(actions=[
            {"id": "d1", "progress_gte": 20, "not_after": 26, "action": "hold_drift",
             "until_progress_gte": 28, "max_duration_ms": 2000, "exit_nitro": "sw"},
        ])
        ctrl = StrategyV2Controller(doc)
        c_start = ctrl.step(5.0, 20, TDHudSnapshot())
        self.assertEqual(c_start.drift_cmd, "hold")
        self.assertTrue(ctrl.drift_active)

        c_mid = ctrl.step(5.5, 25, TDHudSnapshot())
        self.assertEqual(c_mid.drift_cmd, "hold")

        c_rel = ctrl.step(6.0, 28, TDHudSnapshot(sw_ready=True, nitro_fill=1.0))
        self.assertEqual(c_rel.drift_cmd, "release")
        self.assertEqual(c_rel.nitro_cmd, "double_tap")
        self.assertIn("drift_release_progress", c_rel.reasons)
        self.assertIn("exit_sw", c_rel.reasons)

        # 2. A full bar must not truncate the drift.
        ctrl.reset()
        ctrl.step(5.0, 20, TDHudSnapshot())
        c_sw = ctrl.step(5.30, 22, TDHudSnapshot(sw_ready=True, nitro_fill=1.0))
        self.assertEqual(c_sw.drift_cmd, "hold")
        self.assertEqual(c_sw.nitro_cmd, "none")
        self.assertTrue(ctrl.drift_active)

        # 3. Release by max_duration_ms timeout
        ctrl.reset()
        ctrl.step(5.0, 20, TDHudSnapshot())
        c_to = ctrl.step(7.05, 23, TDHudSnapshot(sw_ready=False))
        self.assertEqual(c_to.drift_cmd, "release")
        self.assertIn("drift_release_timeout", c_to.reasons)

    def test_double_tap_360_post_nitro_and_nitro_blue_locking(self) -> None:
        doc = sample_track_v2(actions=[
            {"id": "r360", "progress_gte": 10, "not_after": 16, "action": "double_tap_360",
             "post_nitro": "orange", "post_delay_ms": 300},
            {"id": "blue1", "progress_gte": 30, "not_after": 36, "action": "nitro_blue",
             "blue_fallback_ms": 400},
            {"id": "blue2", "progress_gte": 50, "not_after": 56, "action": "nitro_blue",
             "blue_fallback_ms": 400},
        ])
        ctrl = StrategyV2Controller(doc)

        # 360° fires and schedules orange 0.30s later
        c0 = ctrl.step(2.0, 10, TDHudSnapshot())
        self.assertEqual(c0.drift_cmd, "double_tap_360")
        self.assertEqual(c0.nitro_cmd, "none")
        c1 = ctrl.step(2.35, 12, TDHudSnapshot(nitro_fill=0.5))
        self.assertEqual(c1.nitro_cmd, "double_tap")
        self.assertIn("r360:post_orange", c1.reasons)

        # nitro_blue #1: visual lock when in_perfect_blue_zone appears after >=0.16s
        b1_arm = ctrl.step(5.0, 30, TDHudSnapshot(nitro_fill=0.6, nitro_stage="partial"))
        self.assertEqual(b1_arm.nitro_cmd, "tap_1")
        self.assertIn("blue1:nitro_blue_arm", b1_arm.reasons)
        b1_lock = ctrl.step(5.20, 31, TDHudSnapshot(nitro_fill=0.55, nitro_stage="yellow", in_perfect_blue_zone=True))
        self.assertEqual(b1_lock.nitro_cmd, "tap_1")
        self.assertIn("nitro_blue_lock_visual", b1_lock.reasons)

        # nitro_blue #2: fallback lock when blue_fallback_ms elapses
        ctrl.step(8.0, 50, TDHudSnapshot(nitro_fill=0.5, nitro_stage="partial"))
        b2_fb = ctrl.step(8.45, 52, TDHudSnapshot(nitro_fill=0.45, nitro_stage="yellow", in_perfect_blue_zone=False))
        self.assertEqual(b2_fb.nitro_cmd, "tap_1")
        self.assertIn("nitro_blue_lock_fallback", b2_fb.reasons)

    def test_nitro_policy_suppression_and_wait_for_icons_retry(self) -> None:
        doc = sample_track_v2(actions=[
            {"id": "sw_req", "progress_gte": 5, "not_after": 10, "action": "nitro_sw", "require_sw": True},
            {"id": "route_l", "progress_gte": 20, "not_after": 26, "action": "swipe_left"},
        ])
        ctrl = StrategyV2Controller(doc, wait_for_icons=True)
        self.assertTrue(progress_in_ranges(65, doc["nitro_policy"]["sw_suppress_ranges"]))
        self.assertFalse(progress_in_ranges(50, doc["nitro_policy"]["sw_suppress_ranges"]))

        # require_sw=True does not fire when sw_ready=False
        c_no_sw = ctrl.step(2.0, 5, TDHudSnapshot(sw_ready=False, nitro_fill=0.5))
        self.assertEqual(c_no_sw.nitro_cmd, "none")

        # wait_for_icons holds swipe_left until >=2 icons appear, then stops after one relative step
        c_hold = ctrl.step(4.0, 20, TDHudSnapshot(icon_count=0, selected_icon_idx=-1))
        self.assertEqual(c_hold.route_cmd, "none")
        c_fire = ctrl.step(4.2, 21, TDHudSnapshot(icon_count=3, selected_icon_idx=2))
        self.assertEqual(c_fire.route_cmd, "swipe_left")
        c_retry = ctrl.step(4.55, 22, TDHudSnapshot(icon_count=3, selected_icon_idx=1))
        self.assertEqual(c_retry.route_cmd, "none")
        self.assertNotIn("route_l:swipe_left_verify_retry", c_retry.reasons)
        c_done = ctrl.step(4.90, 23, TDHudSnapshot(icon_count=3, selected_icon_idx=0))
        self.assertEqual(c_done.route_cmd, "none")

        # sw_suppress_ranges [62, 74] suppresses auto_sw, but progress=75 allows auto_sw
        ctrl.step(6.0, 42, TDHudSnapshot())
        c_sup = ctrl.step(7.0, 65, TDHudSnapshot(sw_ready=True, nitro_fill=1.0, nitro_stage="sw_ready"))
        self.assertEqual(c_sup.nitro_cmd, "none")
        c_auto = ctrl.step(8.0, 75, TDHudSnapshot(sw_ready=True, nitro_fill=1.0, nitro_stage="sw_ready"))
        self.assertEqual(c_auto.nitro_cmd, "double_tap")
        self.assertIn("auto_sw", c_auto.reasons)

    def test_missed_action_retired_and_empty_strategy_fallback(self) -> None:
        doc = sample_track_v2(actions=[
            {"id": "early", "progress_gte": 5, "not_after": 10, "action": "swipe_right"},
        ])
        ctrl = StrategyV2Controller(doc)
        ctrl.step(1.0, 4, TDHudSnapshot())
        c_miss = ctrl.step(3.0, 15, TDHudSnapshot())
        self.assertEqual(c_miss.route_cmd, "none")
        self.assertEqual(ctrl.summary_stats()["missed_actions"], 1)
        self.assertEqual(ctrl.summary_stats()["fired_actions"], 0)

        # Fallback-only controller works without a track strategy
        fb_ctrl = StrategyV2Controller(None)
        c_fb = fb_ctrl.step(6.0, None, TDHudSnapshot(nitro_fill=0.5, nitro_stage="partial"))
        self.assertEqual(c_fb.source, "fallback")
        self.assertEqual(c_fb.nitro_cmd, "tap_1")
        self.assertIn("fallback_nitro", c_fb.reasons)
        self.assertIsInstance(fb_ctrl.policy, NitroPolicyV2)


if __name__ == "__main__":
    unittest.main()
