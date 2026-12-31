"""Unit tests for UX-2 Android multiplayer custom rounds, target-league stop, and trial weak fallback."""
from __future__ import annotations

import unittest

from ma9_agent.engine.cycle_bridge import mp_goal_for_android
from ma9_agent.race_limits import android_round_limit


class Ux2MpOptionsTests(unittest.TestCase):
    def test_custom_rounds_accepted_in_race_mode_while_raw_invalid_rounds_rejected(self):
        self.assertEqual(android_round_limit({"mode": "race", "rounds": -1, "custom_rounds": 15}), 15)
        for n in (999, 1000, 1500, 9999):
            self.assertEqual(android_round_limit({"mode": "race", "rounds": -1, "custom_rounds": n}), n)
        self.assertIsNone(android_round_limit({"mode": "race", "rounds": -1}))
        for bad in (
            {"mode": "race", "rounds": 2},
            {"mode": "race", "rounds": -1, "custom_rounds": 0},
            {"mode": "race", "rounds": -1, "custom_rounds": 10000},
            {"mode": "race", "rounds": -1, "custom_rounds": True},
            {"mode": "preview", "rounds": 1, "custom_rounds": 5},
        ):
            with self.assertRaises(ValueError):
                android_round_limit(bad)

    def test_classic_goal_supports_target_league_series_full_and_none(self):
        goal_lg, use_def = mp_goal_for_android(
            "classic", live=True, cycle=None, pilot=None,
            stop_rule="target_league", stop_target_league="宗师",
        )
        self.assertFalse(use_def)
        self.assertIn("宗师", goal_lg.leagues)
        self.assertIn("传奇", goal_lg.leagues)
        self.assertNotIn("精英", goal_lg.leagues)
        self.assertTrue(goal_lg.reached({"league": "宗师"}))
        self.assertFalse(goal_lg.reached({"league": "精英"}))

        goal_none, _ = mp_goal_for_android(
            "classic", live=True, cycle=None, pilot=None,
            continue_after_milestone=True, stop_rule="none",
        )
        self.assertIsNone(goal_none.milestone)
        self.assertFalse(goal_none.leagues)

        goal_full, _ = mp_goal_for_android(
            "classic", live=True, cycle=None, pilot=None,
            stop_rule="series_full",
        )
        self.assertEqual(goal_full.milestone, 34000)


if __name__ == "__main__":
    unittest.main()
