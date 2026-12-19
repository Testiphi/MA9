"""Reproduce a stalled carousel drag without a live device."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ma9_agent.duel_vehicle_runtime import GuardedDuelScan, _swipe_page
from ma9_agent.mp_control import touch_swipe


class DuelDragTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.moves = []
        self.releases = 0
        self.context = SimpleNamespace(tasker=SimpleNamespace(controller=self, stopping=False))
        self.guard = GuardedDuelScan(self.context, None, None)
        self.succeeded = True
        self.stop_on_stall = False
        self.enter_clock()

    def enter_clock(self):
        clock = patch("ma9_agent.mp_control.time.monotonic", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        wait = patch("ma9_agent.mp_control.cancellable_sleep", return_value=self.sleep)
        wait.start()
        self.addCleanup(wait.stop)

    def sleep(self, seconds):
        self.now += seconds

    def wait(self):
        return self

    def post_touch_down(self, *args, **kwargs):
        return self

    def post_touch_move(self, x, y, **kwargs):
        self.moves.append((self.now, x, y))
        if len(self.moves) == 14:
            self.now += .6
            self.context.tasker.stopping = self.stop_on_stall
        return self

    def post_touch_up(self, **kwargs):
        self.releases += 1
        return self

    def test_late_move_does_not_fling_to_d_class(self):
        self.assertTrue(_swipe_page(self.guard, (1090, 480, 525, 480, 540)))
        self.assertEqual(len(self.moves), 33)
        self.assertEqual(self.moves[-1][1:], (525, 480))
        self.assertAlmostEqual(self.moves[-1][0], 1.14)
        self.assertTrue(all(b[0] - a[0] > .016 for a, b in zip(self.moves, self.moves[1:])))
        self.assertEqual(self.releases, 1)

    def test_stop_during_delayed_move_releases_without_more_moves(self):
        self.stop_on_stall = True
        self.assertFalse(_swipe_page(self.guard, (1090, 480, 525, 480, 540)))
        self.assertEqual((len(self.moves), self.releases), (14, 1))

    def test_other_gestures_keep_original_schedule(self):
        self.assertTrue(touch_swipe(self.context, (1090, 480), (525, 480), 540))
        self.assertAlmostEqual(self.moves[-1][0], 14 * .54 / 33 + .6)
        self.assertEqual(self.releases, 1)
