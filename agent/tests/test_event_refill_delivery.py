"""Tests of the shared delivery boundary. No device and no account data."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock
import time

import numpy as np

from ma9_agent.event_refill import _Screen, TicketRefillError, _same_offer
from ma9_agent.settlement_watch import before_delivery, dispatching
from ma9_agent.viewport import action_layout


class DeliveryTests(TestCase):
    def setUp(self):
        self.frame = np.zeros((800, 1280, 3), np.uint8)
        self.guard = Mock()
        self.calls = []
        self.screen = _Screen(None, None, None, None, self.guard, None, None,
                              layout=action_layout(self.frame), stamp=time.monotonic())

    def tap(self, x, y):
        self.assertTrue(before_delivery("tap"))
        self.calls.append((x, y))
        return True

    def test_single_delivered_tap_rechecks_grant(self):
        def wrapped(x, y):
            with dispatching("tap"):
                return self.tap(x, y)
        self.screen.tap = wrapped
        self.screen.press(self.frame, (290, 533))
        self.assertEqual(self.calls, [(290, 533)])
        self.assertGreaterEqual(self.guard.call_count, 3)

    def test_delay_or_interruption_after_recognition_cannot_reuse_the_frame(self):
        for why in ("pause", "changed"):
            with self.subTest(why=why):
                self.screen.stamp = time.monotonic()
                self.guard.side_effect = None
                def later(x, y):
                    if why == "pause":
                        self.screen.stamp -= 10
                    else:
                        self.guard.side_effect = TicketRefillError("changed")
                    return self.tap(x, y)
                self.screen.tap = later
                with self.assertRaises(TicketRefillError):
                    self.screen.press(self.frame, (290, 533))
                self.assertFalse(self.calls)

    def test_second_delivery_needs_a_fresh_grant(self):
        def duplicate(x, y):
            self.tap(x, y)
            return self.tap(x, y)
        self.screen.tap = duplicate
        with self.assertRaises(RuntimeError):
            self.screen.press(self.frame, (290, 533))
        self.assertEqual(len(self.calls), 1)

    def test_ticket_policy_sees_changes_to_left_controls_only(self):
        offer = dict(left="paid", price=45, tickets=1, free_full_remaining=None, right_point=None,
                     left_point=(280, 553), close_point=(1160, 220))
        original = NS(**offer, right="ad")
        for right in ("ad_disabled", "free", "unknown"):
            self.assertTrue(_same_offer(original, NS(**offer, right=right)))
        for override in (dict(price=50), dict(left="free_full"), dict(right_point=(1000, 553)),
                         dict(left_point=(800, 553)), dict(close_point=(1110, 220))):
            self.assertFalse(_same_offer(original, NS(**(offer | override))))
