"""A loading title can select a route. Unrelated event cards cannot."""
from pathlib import Path
from unittest import TestCase

import numpy as np

from ma9_agent.engine.race_loading import read_loading_track
from ma9_agent.loot_replay import load_loot_rules
from ma9_agent.runtime_config import load_resolved_strategies
from ma9_agent.track_recognizer import TrackRecognizer
from ma9_agent.viewport import bind_capture, capture_overlay, layout_of_frame
from test_engine_race_loading import RAIL, _Replay, row


class LoadingTitleScopeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2]
        cls.recognizer = TrackRecognizer(load_resolved_strategies(root))
        cls.week = load_loot_rules(root)["week"]

    def test_each_weekly_title_needs_two_consecutive_captures(self):
        for index, (city, track, _) in enumerate(self.week):
            with self.subTest(track=track):
                old = [row(self.week[index - 1][1])]
                exact = [row("每日车辆战利品", y=285), row(track)]
                replay = _Replay([old, exact, exact])
                self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry), (city, track))
                self.assertEqual((replay.captures, replay.full_calls, replay.entered), (3, 0, 1))

    def test_an_exact_name_elsewhere_cannot_select_a_route(self):
        exact = [row("铁道迷")]
        weak = [row("限时赛事")]
        for box in ([90, 308, 110, 26], [1300, 640, 110, 26], [590, 32, 110, 26]):
            with self.subTest(box=box):
                other = [dict(row("喧闹铁路"), box=box)]
                replay = _Replay([weak, weak, exact, exact], {1: other, 2: other})
                self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry), RAIL)
                self.assertEqual((replay.captures, replay.entered), (4, 1))

    def test_an_out_of_bounds_read_breaks_the_streak(self):
        exact = [row("铁道迷")]
        outside = [dict(row("铁道迷"), box=[90, 308, 110, 26])]
        replay = _Replay([exact, outside, exact, exact])
        self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry), RAIL)
        self.assertEqual((replay.captures, replay.entered), (4, 1))

    def test_retry_contains_only_the_title_and_preserves_overlay_exclusion(self):
        overlay = (715, 230, 750, 290)
        replay = _Replay([[row("限时赛事")], [row("铁道迷")]])
        capture = replay.capture

        def with_overlay():
            frame = capture()
            return bind_capture(frame, layout=layout_of_frame(frame), overlay=overlay)

        def second_read(image):
            x, y, w, h = replay.last_roi
            self.assertEqual(capture_overlay(image), overlay)
            self.assertLess(image.shape[0] * image.shape[1], 720 * 1600)
            self.assertEqual(np.count_nonzero(image), w * h * 3)
            self.assertTrue(np.all(image[y:y+h, x:x+w] == 16))
            return [row("铁道迷")]

        replay.capture = with_overlay
        replay.read = second_read
        self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry), RAIL)
        self.assertEqual((replay.captures, replay.entered), (2, 1))
