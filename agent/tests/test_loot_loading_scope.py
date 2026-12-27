"""A loading title can select a route. Unrelated event cards cannot."""
from pathlib import Path
from unittest import TestCase

from ma9_agent.engine.race_loading import read_loading_track
from ma9_agent.loot_replay import load_loot_rules
from ma9_agent.runtime_config import load_resolved_strategies
from ma9_agent.track_recognizer import TrackRecognizer
from ma9_agent.viewport import bind_capture, layout_of_frame
from test_engine_race_loading import RAIL, _Replay, row


class LoadingTitleScopeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[2]
        cls.recognizer = TrackRecognizer(load_resolved_strategies(root))
        cls.week = load_loot_rules(root)["week"]

    def test_each_weekly_title_binds_on_one_high_confidence_capture(self):
        for index, (city, track, _) in enumerate(self.week):
            with self.subTest(track=track):
                exact = [row("每日车辆战利品", y=285), row(track)]
                replay = _Replay([exact])
                self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry, loot=True), (city, track))
                self.assertEqual((replay.captures, replay.full_calls, replay.entered), (1, 0, 1))

    def test_an_exact_name_elsewhere_cannot_select_a_route(self):
        exact = [row("铁道迷")]
        weak = [row("限时赛事")]
        for box in ([90, 308, 110, 26], [1300, 640, 110, 26], [590, 32, 110, 26]):
            with self.subTest(box=box):
                other = [dict(row("喧闹铁路"), box=box)]
                replay = _Replay([weak, other, exact])
                self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry), RAIL)
                self.assertEqual((replay.captures, replay.full_calls, replay.entered), (3, 0, 1))

    def test_an_out_of_bounds_read_invalidates_that_frame(self):
        exact = [row("铁道迷")]
        outside = [dict(row("铁道迷"), box=[90, 308, 110, 26])]
        replay = _Replay([exact + outside, exact])
        self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry), RAIL)
        self.assertEqual((replay.captures, replay.entered), (2, 1))

    def test_never_retries_full_ocr_or_uses_words_hidden_by_the_overlay(self):
        overlay = (595, 320, 650, 378)
        replay = _Replay([[row("喧闹铁路")], [row("铁道迷", y=271)]])
        capture = replay.capture

        def with_overlay():
            frame = capture()
            return bind_capture(frame, layout=layout_of_frame(frame), overlay=overlay)

        replay.capture = with_overlay
        self.assertEqual(read_loading_track(replay, self.recognizer, replay.on_entry, loot=True), RAIL)
        self.assertEqual((replay.captures, replay.entered, replay.full_calls), (2, 1, 0))
        _, _, w, h = replay.last_roi
        self.assertLess(w*h, 1600*720/8)
