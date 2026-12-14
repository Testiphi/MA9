import unittest

import numpy as np

from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
from ma9_agent.td_hud_reader import TDHudReader
from test_race_strategy_v2 import sample_track_v2
from test_td_hud_reader import _paint_td_icons


def controller(event=1, aid="ordinary", direction="left", wait=True):
    doc = sample_track_v2(actions=[dict(id=aid, progress_gte=20, not_after=24,
                                        action="swipe_" + direction)])
    doc["event_id"] = event
    return StrategyV2Controller(doc, wait_for_icons=wait)


def hud(index, n=3, kind="straight_arrow"):
    return TDHudSnapshot(icon_count=n, selected_icon_idx=index, icon_kinds=(kind,) * n)


class RouteReview(unittest.TestCase):
    def test_relative(self):
        for direction, origin in (("left", 2), ("right", 0)):
            c = controller(direction=direction)
            self.assertEqual(c.step(1, 20, hud(origin)).route_cmd, "swipe_" + direction)
            self.assertEqual(c.step(1.32, 21, hud(1)).route_cmd, "none")
            self.assertEqual(c.step(1.5, 22, hud(origin)).route_cmd, "none")

    def test_retry_limits(self):
        for dt in (.28, .75):
            c = controller()
            c.step(1, 20, hud(2))
            self.assertEqual(c.step(1.27, 20, hud(2)).route_cmd, "none")
            self.assertEqual(c.step(1 + dt, 21, hud(2)).route_cmd, "swipe_left")
            self.assertEqual(c.step(1.4 + dt, 22, hud(2)).route_cmd, "swipe_left")
            self.assertEqual(c.step(1.8 + dt, 23, hud(2)).route_cmd, "none")

    def test_cancel(self):
        for t, second in ((1.32, hud(-1)), (1.35, hud(1, 2)), (1.751, hud(2)),
                          (1.4, hud(-1, 0)), (1.4, hud(2, kind="unknown"))):
            c = controller()
            c.step(1, 20, hud(2))
            self.assertEqual(c.step(t, 21, second).route_cmd, "none")
            self.assertEqual(c.step(max(t, 1.55), 22, hud(2)).route_cmd, "none")
        c = controller()
        self.assertEqual(c.step(1, 24, hud(-1, 0)).route_cmd, "none")
        c.step(2, 25, hud(2))
        self.assertEqual(c.summary_stats()["missed_actions"], 1)
        c = controller(wait=False)
        self.assertEqual(c.step(1, 20, hud(-1, 0)).route_cmd, "swipe_left")
        self.assertEqual(c.step(1.4, 21, hud(2)).route_cmd, "none")

    def test_interior(self):
        for wait in (True, False):
            for event, aid, n in ((33, "center_left", 3), (608, "barrel2_lane_left_tight", 4)):
                for idx, reason in ((n - 2, "route_already_reached"), (0, "route_past_goal")):
                    c = controller(event, aid, wait=wait)
                    self.assertEqual(c.step(1, 20, hud(idx, n)).route_cmd, "none")
                    self.assertEqual(c.summary_stats()[reason], 1)
                    self.assertEqual(c.summary_stats()["fired_actions"], 0)
                c = controller(event, aid, wait=wait)
                self.assertEqual(c.step(1, 20, hud(1, n - 1)).route_cmd, "none")
                self.assertEqual(c.step(1.15, 21, hud(n - 1, n)).route_cmd, "swipe_left")
                self.assertEqual(c.step(1.5, 22, hud(n - 2, n)).route_cmd, "none")

    def test_edge_after_gap(self):
        for wait in (True, False):
            for idx, kind, expected in ((1, "straight_arrow", "swipe_right"),
                                        (0, "straight_arrow", "none"), (1, "unknown", "none"),
                                        (1, "barrel_roll", "none")):
                c = controller(1856, "x2b_right", "right", wait)
                self.assertEqual(c.step(1, 20, hud(0)).route_cmd, "swipe_right")
                self.assertEqual(c.step(1.31, 21, hud(-1, 0)).route_cmd, "none")
                self.assertEqual(c.step(1.46, 21, hud(idx, kind=kind)).route_cmd, expected)
                self.assertEqual(c.step(1.79, 22, hud(2)).route_cmd, "none")

    def test_four_slot_reader(self):
        reader = TDHudReader(detect_icons=False)
        reader.enable_route_icons(four_slots=True)
        for i in range(4):
            frame = _paint_td_icons(np.zeros((720, 1280, 3), np.uint8), (524, 601, 678, 755), i)
            icons, selected = reader.icon_detector.detect(frame)
            self.assertEqual((len(icons), selected), (4, i))
