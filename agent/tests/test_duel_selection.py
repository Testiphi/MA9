from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.duel_selection import duel_limits, duel_strength, plan_live_weak_defense


class DuelLiveDefenseSelectionTest(unittest.TestCase):
    def test_per_star_limits_cross_check_without_inventing_observations(self):
        limits = duel_limits(Path(__file__).resolve().parents[2])
        name = "Lamborghini SC18"
        self.assertEqual(limits[name][3], (3136, 3307, 3464, 3672, 3881, 4079))
        card = {"vehicle": {"title": name}, "class": "A",
                "stars_lit": 5, "star_slots": 6, "performance": [3400]}
        result = duel_strength(card, limits)
        self.assertEqual(result["catalog_tier_limit"], 3881)
        self.assertEqual(result["gap_to_catalog_tier"], 481)
        self.assertIsNone(result["tier_limit"])
        self.assertIsNone(result["gap_to_tier"])
        for raw in ([3400, 3672], [3882]):
            conflict = duel_strength(dict(card, performance=raw), limits)
            self.assertEqual(conflict["status"], "tier_conflict")
            self.assertIsNone(conflict["gap_to_catalog_tier"])
        unknown = duel_strength(dict(card, stars_lit=None, performance=[3400, 3881]), limits)
        self.assertEqual(unknown["status"], "stars_unverified")
        self.assertIsNone(unknown["catalog_tier_limit"])
        legacy = duel_strength(card, {name: limits[name][:3]})
        self.assertIsNone(legacy["catalog_tier_limit"])

    def test_strength_uses_observed_rank_and_separate_limits(self):
        limits = duel_limits(Path(__file__).resolve().parents[2])
        car = {"vehicle": {"title": "Lamborghini SC18"}, "class": "A",
               "stars_lit": 4, "star_slots": 6, "performance": [3672, 3672]}
        partial = duel_strength(car, limits)
        self.assertEqual((partial["gap_to_full"], partial["gap_to_tier"]), (407, 0))
        self.assertEqual(partial["status"], "partial_stars")
        full = duel_strength(dict(car, stars_lit=6, performance=[3400,4079]), limits)
        self.assertEqual(full["status"], "full_stars_below_max")
        self.assertEqual(full["gap_to_tier"], 679)
        self.assertEqual(duel_strength(dict(car, star_slots=5), limits)["status"], "stars_conflict")
        self.assertEqual(duel_strength(dict(car, stars_lit=None), limits)["status"], "stars_unverified")
        self.assertEqual(duel_strength(dict(car, performance=[3672,3000]), limits)["status"], "tier_conflict")

    def test_repairs_clipped_rating_among_weakest_cars(self) -> None:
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

    def test_requested_class_shortage_falls_back_without_duplicates(self) -> None:
        tracks = {"complete": True, "tracks": [
            {"big": "Map", "small": str(index)} for index in range(1, 6)]}
        cards = []
        for vehicle_class, ratings in (("R", [5300, 5100]),
                                       ("S", [4900, 4700, 4500, 4300])):
            cards.extend({
                "vehicle": {"id": f"{vehicle_class}{rating}",
                            "title": f"{vehicle_class}{rating}"},
                "class": vehicle_class,
                "performance": [rating, None],
                "stars_lit": None,
            } for rating in ratings)
        scan = {"status": "class_ladder_complete", "scan_complete": True,
                "vehicles": cards}

        plan = plan_live_weak_defense(tracks, scan, vehicle_class="R")

        self.assertTrue(plan["complete"])
        self.assertEqual(plan["classes_used"], ["R", "S"])
        self.assertEqual([slot["class"] for slot in plan["slots"]],
                         ["R", "R", "S", "S", "S"])
        self.assertEqual([slot["performance"] for slot in plan["slots"]],
                         [5100, 5300, 4300, 4500, 4700])
        self.assertEqual(len({slot["vehicle_id"] for slot in plan["slots"]}), 5)


if __name__ == "__main__":
    unittest.main()
