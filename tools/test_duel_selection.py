"""Focused checks for the Duel reference importer and five-car allocator."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "tools"))

from import_duel_selection_data import build  # noqa: E402
from ma9_agent.duel_selection import plan_attack, plan_live_weak_defense, plan_weak_defense  # noqa: E402


CATALOG = {"vehicles": [
    {"id": name, "title": name, "class": "D" if name in "abcde" else "S"}
    for name in "abcdef"
]}


def reference(groups: list[list[str]]) -> dict:
    return {"tracks": [
        {"big": "Map", "small": str(index), "zones": {"五区": choices, "四区": choices}}
        for index, choices in enumerate(groups, 1)
    ]}


class DuelSelectionTests(unittest.TestCase):
    def test_allocator_uses_distinct_cars_and_best_available_tradeoff(self) -> None:
        data = reference([["a", "b"], ["a", "c"], ["b", "d"], ["c", "e"], ["a", "f"]])
        plan = plan_attack([("Map", str(index)) for index in range(1, 6)],
                           "五区", set("abcdef"), data, CATALOG)
        self.assertTrue(plan["complete"])
        for scheme in plan["plans"]:
            chosen = [slot["vehicle_id"] for slot in scheme["slots"]]
            self.assertEqual(len(chosen), len(set(chosen)))
            self.assertEqual(len(chosen), 5)

    def test_unknown_and_empty_tracks_are_reported_without_a_startable_plan(self) -> None:
        data = reference([["a"], ["a"], [], ["c"], ["d"]])
        plan = plan_attack([("Map", "1"), ("Map", "2"), ("Map", "3"),
                            ("Map", "4"), ("Unknown", "5")],
                           "五区", set("abcd"), data, CATALOG)
        self.assertFalse(plan["complete"])
        self.assertEqual(plan["filled_slots"], 2)
        self.assertEqual({gap["reason"] for gap in plan["gaps"]},
                         {"no_auto_candidates", "unknown_track", "mutual_exclusion_shortage"})

    def test_same_car_on_every_track_reports_mutual_exclusion_shortage(self) -> None:
        data = reference([["a"]] * 5)
        plan = plan_attack([("Map", str(index)) for index in range(1, 6)],
                           "五区", {"a"}, data, CATALOG)
        self.assertFalse(plan["complete"])
        self.assertEqual(plan["filled_slots"], 1)
        self.assertEqual([gap["reason"] for gap in plan["gaps"]],
                         ["mutual_exclusion_shortage"] * 4)

    def test_weak_defense_uses_five_lowest_owned_d_cars(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            csv_path = Path(temporary) / "scores.csv"
            csv_path.write_text("title,score\na,10\nb,20\nc,30\nd,40\ne,50\nf,1\n",
                                encoding="utf-8")
            result = plan_weak_defense(CATALOG, set("abcdef"), csv_path)
        self.assertTrue(result["complete"])
        self.assertEqual([slot["vehicle_id"] for slot in result["slots"]], list("abcde"))

    def test_live_defense_respects_game_order_when_an_earlier_rating_is_clipped(self) -> None:
        tracks = {"complete": True, "tracks": [
            {"big": "Map", "small": str(index)} for index in range(1, 6)]}
        scan = {"status": "edge_reached", "vehicles": [
            {"vehicle": {"id": name, "title": name}, "class": "D",
             "performance": [score, None]}
            for name, score in zip("gabcdef", [3000, 213, 1800, 1600, 1500, 1400, 1300])
        ]}
        plan = plan_live_weak_defense(tracks, scan)
        self.assertEqual([slot["vehicle_id"] for slot in plan["slots"]], list("fedcb"))
        self.assertEqual(len({slot["vehicle_id"] for slot in plan["slots"]}), 5)

    def test_live_defense_repairs_clipped_rating_among_weakest_cars(self) -> None:
        tracks = {"complete": True, "tracks": [
            {"big": "Map", "small": str(index)} for index in range(1, 6)]}
        scan = {"status": "edge_reached", "vehicles": [
            {"vehicle": {"id": name, "title": name}, "class": "D",
             "performance": [score, None]}
            for name, score in zip("abcdefg", [2200, 1827, 1814, 1738, 1683, 662, 1546])
        ]}
        plan = plan_live_weak_defense(tracks, scan)
        self.assertEqual([slot["vehicle_id"] for slot in plan["slots"]], list("gfedc"))
        self.assertEqual([slot["performance"] for slot in plan["slots"]],
                         [1546, 1662, 1683, 1738, 1814])
        self.assertTrue(plan["slots"][1]["rating_repaired"])

    def test_live_defense_rejects_unverified_final_ratings(self) -> None:
        tracks = {"complete": True, "tracks": [
            {"big": "Map", "small": str(index)} for index in range(1, 6)]}
        scan = {"status": "edge_reached", "vehicles": [
            {"vehicle": {"id": name, "title": name}, "class": "D",
             "performance": [score, None] if score else None}
            for name, score in zip("abcdef", [3000, 2000, 1600, 1500, None, 1300])
        ]}
        with self.assertRaises(ValueError):
            plan_live_weak_defense(tracks, scan)

    def test_live_defense_supports_other_vehicle_classes_and_boundaries(self) -> None:
        tracks = {"complete": True, "tracks": [
            {"big": "Map", "small": str(index)} for index in range(1, 6)]}
        scan = {"status": "class_boundary", "vehicles": [
            {"vehicle": {"id": name, "title": name}, "class": "C",
             "performance": [score, score + 100]}
            for name, score in zip("abcdef", [2400, 2200, 2000, 1800, 1600, 1400])
        ]}
        plan = plan_live_weak_defense(tracks, scan, vehicle_class="C")
        self.assertEqual(plan["vehicle_class"], "C")
        self.assertEqual(plan["strategy"], "live_lowest_current_performance_C_with_lower_fallback")
        self.assertEqual([slot["vehicle_id"] for slot in plan["slots"]],
                         ["f", "e", "d", "c", "b"])
        self.assertTrue(all(slot["class"] == "C" for slot in plan["slots"]))

    def test_real_source_maps_all_automatic_nicknames_to_ma9_ids(self) -> None:
        catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_text(encoding="utf-8"))
        source = ROOT.parent / "MutualExclusionAllocator" / "repo"
        if not source.is_dir():
            self.skipTest("source checkout is not installed")
        imported, report = build(source, catalog)
        self.assertEqual(report["unresolved_aliases"], [])
        self.assertEqual(report["tracks"], 83)
        self.assertEqual(report["automatic_candidates"], 622)
        self.assertEqual(len(imported["tracks"]), 83)
        generated = json.loads((ROOT / "data/generated/duel_auto_candidates.json").read_text(
            encoding="utf-8"))
        # Upstream scores may advance without changing any automatic order.
        strategy = json.loads((ROOT / "data/generated/duel_mea_strategy.json").read_bytes())
        self.assertEqual(generated["source_sha256"],strategy["source_sha256"]["gauntlet_data.json"])
        self.assertEqual(generated["tracks"],imported["tracks"])
        self.assertEqual(generated["schema_version"],imported["schema_version"])
        self.assertEqual(generated["candidate_tier"],imported["candidate_tier"])


if __name__ == "__main__":
    unittest.main()
