"""Hunt decisions require reconciled counters or award evidence, never predicted times."""
from dataclasses import replace
from unittest import TestCase

from ma9_agent.engine.hunt_efficiency import HuntEfficiency
from ma9_agent.engine.hunt_objectives import HuntObjective

ROMA = "Ferrari Roma"
VIPER = "Dodge Viper ACR"
SARTHE = "Vencer Sarthe"
PACK = HuntObjective(reward="pack")
KEY = HuntObjective(reward="key", locked=True, car="Miura", done=0, total=1)
FINITE = tuple(HuntObjective(kind="car", car=name, reward="blueprint", done=0, total=8)
               for name in (ROMA, SARTHE, VIPER))
BOARD = (*FINITE, PACK, PACK, KEY)


def change(index, **values):
    return (*BOARD[:index], replace(BOARD[index], **values), *BOARD[index+1:])


class HuntEfficiencyTests(TestCase):
    def setUp(self):
        self.state = HuntEfficiency()

    def plan(self, cards=BOARD):
        return self.state.plan(cards, complete=True)

    def record(self, car=VIPER, after=BOARD, **kwargs):
        return self.state.record(BOARD, after, car=car, complete=True, **kwargs)

    def test_priority_is_board_order_without_clock_inference(self):
        self.assertEqual(self.plan().priority_cars, (ROMA, SARTHE, VIPER))
        self.assertEqual(self.plan(change(0, done=8)).priority_cars, (SARTHE, VIPER))
        self.assertEqual(self.plan(change(0, target_ms=1)).priority_cars, self.plan().priority_cars)

    def test_miss_excludes_only_that_car(self):
        plan = self.record()
        self.assertFalse(plan.accepts("DODGE VIPER ACR", 4000))
        self.assertTrue(plan.accepts(ROMA, 1500))
        self.assertEqual(plan.priority_cars, (ROMA, SARTHE))

    def test_two_dry_runs_stop_even_different_cars(self):
        self.record()
        result = self.record(SARTHE)
        self.assertTrue(result.stop)
        self.assertEqual(result.reason, "no_more_obtainable_rewards")
        self.assertFalse(result.accepts("Higher", 5000))

    def test_progress_resets_streak(self):
        self.record()
        plan = self.record(ROMA, change(0, done=1))
        self.assertTrue(plan.accepts(ROMA, 2200))
        self.assertEqual(self.state.zero_reward_streak, 0)

    def test_other_car_gain_is_not_evidence_for_this_car(self):
        plan = self.record(VIPER, change(0, done=1))
        self.assertFalse(plan.accepts(VIPER, 4000))
        self.assertTrue(plan.accepts(ROMA, 2000))

    def test_drop_is_independent_of_badge_or_time(self):
        self.record()
        self.assertFalse(self.record(ROMA, reward_drop_seen=True).stop)
        self.assertEqual(self.state.zero_reward_streak, 0)
        self.record(ROMA, change(3, met=True))
        self.assertTrue(self.record(SARTHE, change(4, met=True)).stop)

    def test_exhausted_finite_only_never_spends_on_repeats(self):
        finished = tuple(replace(c, done=8) for c in FINITE) + (PACK, KEY)
        self.assertEqual(self.plan(finished).reason, "hunt_highest")
        self.assertTrue(HuntEfficiency(finite_only=True).plan(finished, complete=True).stop)

    def test_unknown_cost_of_progress_blocks(self):
        for value in (None, True, -1, 9, "1"):
            with self.subTest(done=value):
                self.assertEqual(self.plan(change(0, done=value)).reason, "hunt_unknown")
        for value in (0, None, True, "8"):
            self.assertTrue(self.plan(change(0, total=value)).stop)

    def test_incomplete_board_or_unknown_reward_blocks(self):
        self.assertTrue(self.plan(()).stop)
        self.assertTrue(self.state.plan(BOARD).stop)
        self.assertTrue(self.plan(change(0, reward="unknown")).stop)
        self.assertTrue(self.state.record(BOARD, BOARD, car=ROMA).stop)

    def test_regression_or_reordered_slots_blocks(self):
        self.assertTrue(self.state.record(change(0, done=2), BOARD, car=ROMA, complete=True).stop)
        self.assertTrue(self.record(after=BOARD[::-1]).stop)
        self.assertTrue(self.record(after=BOARD[:-1]).stop)
        self.assertTrue(self.record(after=change(0, total=9)).stop)

    def test_unknown_car_or_score_is_ineligible(self):
        for score in (0, -1, None, True):
            self.assertFalse(self.plan().accepts(ROMA, score))
        self.assertFalse(self.plan().accepts(None, 3800))

    def test_locked_key_is_not_an_active_condition(self):
        self.assertNotIn(KEY.car, self.plan().priority_cars)
        self.assertTrue(self.plan((KEY,)).stop)

    def test_completed_key_always_stops(self):
        for proof in (dict(met=True), dict(tone="complete"), dict(done=1)):
            self.assertEqual(self.plan(change(5, locked=False, **proof)).reason, "hunt_car_maxed")

    def test_no_fallback_when_only_named_objectives_remain(self):
        self.assertFalse(self.plan(FINITE).accepts("Other", 5000))
        self.assertTrue(self.plan().accepts("Other", 5000))

    def test_no_state_leak_across_events(self):
        self.record()
        self.assertTrue(HuntEfficiency().plan(BOARD, complete=True).accepts(VIPER, 2500))

    def test_repeated_packs_are_independent_slots(self):
        self.assertTrue(self.record(after=BOARD[:3]+BOARD[4:]).stop)
        self.assertFalse(self.record(after=change(3, met=False)).stop)

    def test_no_pending_named_car_after_misses(self):
        state = HuntEfficiency(finite_only=True)
        for car in (ROMA, SARTHE, VIPER):
            plan = state.record(FINITE, FINITE, car=car, complete=True)
        self.assertTrue(plan.stop)
        self.assertFalse(plan.accepts("Higher", 5000))

    def test_names_are_deduplicated(self):
        self.assertEqual(self.plan((*FINITE, FINITE[0])).priority_cars, (ROMA, SARTHE, VIPER))
