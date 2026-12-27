"""Car hunt decisions using condition fields transcribed from the two event screens."""
from dataclasses import dataclass, replace
from unittest import TestCase

from ma9_agent.engine.hunt_efficiency import HuntEfficiency


@dataclass(frozen=True)
class Card:
    kind: str
    car: str | None = None
    target_ms: int | None = None
    done: int | None = None
    total: int | None = None
    reward: str = "blueprint"
    met: bool | None = None
    amount: int | None = None
    locked: bool = False


def timed(ms):
    return Card("timed", target_ms=ms, reward="pack")


ROMA = "Ferrari Roma"
VIPER = "Dodge Viper ACR"
SARTHE = "Vencer Sarthe"
MIURA = (
    Card("car_timed", ROMA, 31750, 0, 8),
    Card("car_timed", SARTHE, 32750, 0, 8),
    Card("car_timed", VIPER, 34000, 0, 8),
    timed(35000), timed(36000), timed(37000),
    Card("spin", reward="pack", met=True, amount=4),
    Card("finish", done=1, total=1),
    Card("car_timed", "Lamborghini Miura Concept", 31000, 0, 1, reward="key", locked=True),
)
NISSAN = (
    Card("car_timed", "Porsche 911 Targa 4S", 37000, 0, 8),
    Card("car_timed", "Porsche 718 Cayman", 41000, 0, 8),
    timed(42000), timed(43000), timed(44000),
    Card("finish", done=0, total=1),
)


def update(cards, index, **values):
    return (*cards[:index], replace(cards[index], **values), *cards[index + 1:])


class HuntEfficiencyTests(TestCase):
    def setUp(self):
        self.state = HuntEfficiency()

    def plan(self, cards=MIURA):
        return self.state.plan(cards, complete=True)

    def record(self, car=VIPER, score=2500, actual=34000, top=False, before=MIURA, after=None):
        return self.state.record(before, before if after is None else after, car=car, score=score,
                                 actual_ms=actual, top=top, complete=True)

    def test_priority_uses_pending_blueprints_and_looser_clock(self):
        self.assertEqual(self.plan().priority_cars, (VIPER, SARTHE, ROMA))
        self.assertEqual(self.plan(NISSAN).priority_cars, ("Porsche 718 Cayman", "Porsche 911 Targa 4S"))
        self.assertEqual(self.plan(update(MIURA, 2, done=8)).priority_cars, (SARTHE, ROMA))

    def test_miss_blueprint_with_full_packs_switches_before_high_score(self):
        result = self.record()
        self.assertEqual((result.met, result.total, result.reason), (4, 4, "hunt_switch"))
        self.assertIn("0.001 秒", result.message)
        self.assertEqual(self.plan().priority_cars, (SARTHE, ROMA))
        self.assertFalse(self.plan().accepts("DODGE VIPER ACR", 2500))
        self.assertTrue(self.plan().accepts("Higher", 4000))

    def test_missed_independent_cars_do_not_loop_in_priority_order(self):
        self.record(VIPER, 2500, 34001)
        self.record(SARTHE, 2600, 33000)
        self.assertEqual(self.plan().priority_cars, (ROMA,))
        self.record(ROMA, 2700, 33000)
        self.assertEqual(self.plan().priority_cars, ())
        self.assertEqual(self.plan().reason, "hunt_highest")
        result = self.record("Higher", 3500, 34000, True)
        self.assertFalse(result.stop)
        self.assertEqual(self.plan().priority_cars[0], "Higher")

    def test_matching_progress_beats_prediction_and_aliases_normalize(self):
        after = update(MIURA, 0, done=1)
        result = self.record("FERRARI-ROMA", 2500, 31000, after=after)
        self.assertTrue(result.blueprint_progress)
        self.assertEqual(self.plan(after).priority_cars[0], ROMA)
        self.assertIn("ferrariroma", self.plan(after).full_keys)

    def test_partial_pack_gap_uses_strict_time_and_missing_stunts(self):
        result = self.record(actual=36000, after=update(MIURA, 6, met=False))
        self.assertEqual((result.met, result.total, result.shortfall_ms), (1, 4, 1001))
        for text in ("预计满足 1/4", "还差 3 项", "1.001 秒", "旋转", "换车"):
            self.assertIn(text, result.message)
        self.assertNotIn("获得", result.message)
        plan = self.plan()
        self.assertEqual((plan.min_score, plan.priority_cars), (2500, ()))
        self.assertFalse(plan.accepts("Another", 2500))
        self.assertTrue(plan.accepts("Higher", 2501))
        self.assertFalse(plan.accepts("Dodge Viper ACR", 2700))

    def test_blueprint_gain_never_overrides_missing_pack(self):
        after = update(update(MIURA, 2, done=1), 6, met=False)
        result = self.record(actual=33000, after=after)
        self.assertTrue(result.blueprint_progress)
        self.assertEqual((result.met, result.total, result.reason), (3, 4, "hunt_switch"))
        self.assertFalse(self.plan(after).accepts(VIPER, 2500))

    def test_top_two_stops_and_keeps_independent_floor(self):
        self.record(actual=38000)
        self.assertFalse(self.record("Fastest", 3700, 38000, True).stop)
        plan = self.plan()
        self.assertFalse(plan.accepts("Fastest", 3700))
        self.assertFalse(plan.accepts("Weak", 2499))
        self.assertTrue(plan.accepts("Second", 3500))
        result = self.record("Second", 3500, 39000, True)
        self.assertTrue(result.stop)
        self.assertEqual(result.reason, "hunt_stop_loss")
        self.assertIn("升级车辆", result.message)
        self.assertTrue(self.plan().stop)

    def test_zero_pack_highest_candidate_does_not_exclude_runner_up(self):
        packs = NISSAN[2:5]
        result = self.record("Top", 3500, 45000, True, packs)
        self.assertEqual((result.met, result.total, result.stop), (0, 3, False))
        self.assertTrue(self.plan(packs).accepts("Second", 3400))
        self.assertFalse(self.record("Second", 3400, 40000, True, packs).stop)
        self.assertEqual(self.plan(packs).priority_cars, ("Second",))

    def test_known_full_pack_car_may_be_lower_than_failed_car(self):
        after = update(MIURA, 2, done=1)
        self.record(VIPER, 2200, 32000, after=after)
        self.record(SARTHE, 2600, 38000, before=after)
        plan = self.plan(after)
        self.assertEqual(plan.priority_cars, (VIPER,))
        self.assertTrue(plan.accepts(VIPER, 2200))
        self.assertFalse(plan.accepts(ROMA, 2400))

    def test_complete_blueprints_continue_repeat_targets_when_present(self):
        before = (replace(MIURA[2], done=7), timed(35000))
        after = update(before, 0, done=8)
        result = self.record(actual=32000, before=before, after=after)
        self.assertFalse(result.stop)
        self.assertTrue(result.blueprint_progress)
        self.assertEqual(self.plan(after).priority_cars, (VIPER,))
        self.assertEqual(HuntEfficiency().plan(after[:1], complete=True).reason, "goal")

    def test_unverified_conditions_scores_time_or_progress_block(self):
        for bad in ((), (Card("other"),), update(MIURA, 1, done=None),
                    update(MIURA, 1, done=9), update(MIURA, 3, target_ms=None)):
            self.assertTrue(self.plan(bad).stop)
        self.assertTrue(self.state.plan(MIURA, complete=False).stop)
        for args in (dict(actual=None), dict(actual=True), dict(car=None), dict(score=True),
                     dict(after=MIURA[1:]), dict(after=update(MIURA, 6, met=None)),
                     dict(before=update(MIURA, 2, done=2), after=MIURA)):
            self.state = HuntEfficiency()
            self.assertEqual(self.record(**args).reason, "hunt_unknown")
            self.assertTrue(self.plan().stop)

    def test_no_more_eligible_candidates_and_no_state_leak(self):
        self.record(actual=37000)
        self.assertEqual(self.state.exhausted().reason, "hunt_stop_loss")
        self.assertIn("升级车辆", self.state.exhausted().message)
        self.assertTrue(HuntEfficiency().plan(MIURA, complete=True).accepts(VIPER, 2500))

    def test_weaker_runner_up_must_stop_after_independent_car_miss(self):
        self.record(actual=38000)
        self.record("Top", 3600, 38000, True)
        result = self.record("Second", 2300, 38000, True)
        self.assertTrue(result.stop)
        self.assertEqual(result.reason, "hunt_stop_loss")
        self.assertIn("升级车辆", result.message)

    def test_incomplete_or_unknown_side_task_blocks_before_refill(self):
        for unknown in (update(MIURA, 6, met=None), update(MIURA, 6, amount=False),
                        update(MIURA, 6, kind="other"), update(MIURA, 3, target_ms=True)):
            plan = self.plan(unknown)
            self.assertEqual(plan.reason, "hunt_unknown")
            self.assertFalse(plan.accepts(VIPER, 3000))
        bad = self.state.record(MIURA, MIURA, car=VIPER, score=2400,
                                actual_ms=34000, top=False, complete=False)
        self.assertTrue(bad.stop)
        self.assertTrue(self.plan().stop)

    def test_limited_blueprint_completed_is_a_goal_and_not_a_miss(self):
        before = (Card("car_finish", ROMA, done=0, total=1),)
        after = update(before, 0, done=1)
        result = self.record(ROMA, before=before, after=after)
        self.assertTrue(result.blueprint_progress)
        self.assertEqual((result.stop, result.reason), (True, "goal"))
        self.assertNotIn("升级", result.message)

    def test_only_this_races_score_time_and_badges_inform_the_estimate(self):
        board = tuple(replace(c, met=True) for c in NISSAN[2:5])
        result = self.record("High", 3100, 44500, True, before=board)
        self.assertEqual((result.met, result.total), (0, 3))
        self.assertFalse(self.plan(board).accepts("High", 3100))

    def test_progress_of_another_car_is_not_evidence_for_this_car(self):
        result = self.record(VIPER, actual=32000, after=update(MIURA, 1, done=1))
        self.assertFalse(result.blueprint_progress)
        self.assertEqual(result.reason, "hunt_unknown")
        self.assertTrue(result.stop)

    def test_identical_pack_conditions_are_distinct_and_no_timer_inference_for_drift(self):
        board = (timed(35000), timed(35000), Card("drift", reward="pack", amount=500, met=False))
        result = self.record(actual=33000, top=True, before=board)
        self.assertEqual((result.met, result.total, result.shortfall_ms), (2, 3, 0))
        self.assertIn("漂移 500 米", result.message)
