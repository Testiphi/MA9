"""Regression tests for local loading-banner OCR and per-frame track proof."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

import numpy as np

from engine_kit import VirtualClock
from ma9_agent.engine.race_loading import loading_text_roi, read_loading_track
from ma9_agent.race_strategy_schema import load_race_strategies
from ma9_agent.track_recognizer import TrackRecognizer
from ma9_agent.viewport import capture_canvas


ROOT = Path(__file__).resolve().parents[2]
RAIL = ("西部牧场", "铁道迷")


def row(text, *, confidence=.99, y=335):
    return dict(text=text, confidence=confidence, box=[590, y, 110, 26])


class _Replay:
    def __init__(self, crop_frames, full_frames=None):
        self.frames = crop_frames
        self.full_frames = full_frames or {}
        self.clock = VirtualClock()
        self.captures = 0
        self.local_calls = 0
        self.full_calls = 0
        self.entered = 0

    def capture(self):
        self.captures += 1
        image = np.full((720, 1600, 3), 16, np.uint8)
        return capture_canvas(image, safe_inset_left=78)[0]

    def read_part(self, image, roi):
        self.local_calls += 1
        self.last_roi = roi
        return self.frames[min(self.captures - 1, len(self.frames) - 1)]

    def read(self, image):
        self.full_calls += 1
        if self.captures not in self.full_frames:
            raise AssertionError("unexpected fallback to full-frame OCR")
        return self.full_frames[self.captures]

    def on_entry(self):
        self.entered += 1


class RaceLoadingTests(TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = load_race_strategies(ROOT / "data/generated/all_261_strategies_v2.json")
        cls.recognizer = TrackRecognizer(catalog)

    def read_track(self, host, **options):
        with mock.patch("ma9_agent.engine.race_loading.is_race_hud_alive",
                        return_value=SimpleNamespace(alive=False, entry_signal=False)):
            return read_loading_track(host, self.recognizer, host.on_entry, **options)

    def test_cutout_loading_copy_selects_the_map_in_one_local_capture(self):
        rows = [row("每日车辆战利品", y=285), row("铁道迷", y=337)]
        replay = _Replay([rows, rows])
        self.assertEqual(self.read_track(replay), RAIL)
        self.assertEqual((replay.captures, replay.full_calls, replay.entered), (1, 0, 1))
        x, y, w, h = replay.last_roi
        self.assertLess(x, 590)
        self.assertGreater(x + w, 895)
        self.assertLess(y, 285)
        self.assertGreater(y + h, 367)
        self.assertLess(w * h, 1600 * 720 // 4)

    def test_conflicting_exact_tracks_require_a_new_frame_without_full_frame_override(self):
        exact = [row("铁道迷")]
        conflict = [row("铁道迷"), row("曲直高速", y=374)]
        replay = _Replay([conflict, exact])
        self.assertEqual(self.read_track(replay), RAIL)
        self.assertEqual((replay.captures, replay.full_calls, replay.entered), (2, 0, 1))

    def test_one_exact_weak_phone_line_is_enough_unless_a_second_map_disagrees(self):
        for score in (.86, .89, .93):
            with self.subTest(score=score):
                replay = _Replay([[row("铁道迷", confidence=score)]])
                self.assertEqual(self.read_track(replay, loot=True), RAIL)
                self.assertEqual((replay.captures, replay.full_calls, replay.entered), (1, 0, 1))
        replay = _Replay([[row("铁道迷", confidence=.90), row("曲直高速", confidence=.81, y=359)],
                          [row("铁道迷", confidence=.86)]])
        self.assertEqual(self.read_track(replay, loot=True), RAIL)
        self.assertEqual((replay.captures, replay.full_calls, replay.entered), (2, 0, 1))

    def test_weak_text_and_conflicting_city_are_not_allowed_to_select_a_route(self):
        exact = [row("铁道迷")]
        low = [row("铁道迷", confidence=.85)]
        replay = _Replay([low, [row("铁道迷"), row("樱花港", y=299)], exact])
        self.assertEqual(self.read_track(replay), RAIL)
        self.assertEqual((replay.captures, replay.full_calls, replay.entered), (3, 0, 1))

    def test_cup_alias_needs_the_shared_landmark_decoder(self):
        rows = [row("限时赛事", y=125), row("D级杯", y=247), row("城市穿梭")]
        replay = _Replay([rows, rows])
        with mock.patch("ma9_agent.engine.race_loading.screen.cup_loading_city", return_value="樱花港") as decoder:
            track = self.read_track(replay, grade="D", ev_dir=ROOT / "assets/resource/image/daily_events")
        self.assertIsNotNone(track)
        self.assertEqual(track[0], "樱花港")
        self.assertEqual((decoder.call_count, replay.full_calls, replay.entered), (2, 0, 1))

    def test_race_hud_does_not_look_for_banner_text(self):
        replay = _Replay([])
        with mock.patch("ma9_agent.engine.race_loading.is_race_hud_alive",
                        return_value=SimpleNamespace(alive=True, entry_signal=True)):
            self.assertIsNone(read_loading_track(replay, self.recognizer, replay.on_entry))
        self.assertEqual((replay.local_calls, replay.full_calls, replay.entered), (0, 0, 1))

    def test_ocr_region_remains_local_on_taller_design_canvas(self):
        frame, _ = capture_canvas(np.full((802, 1280, 3), 16, np.uint8))
        x, y, w, h = loading_text_roi(frame)
        self.assertEqual((x, y, w, h), (395, 75, 555, 405))
        self.assertGreater(y+h, 435)

    def test_three_line_event_copy_keeps_the_track_and_stays_in_one_roi(self):
        replay = _Replay([[row("LEGO TECHNIC BUGATTI", y=240), row("试驾赛事", y=338), row("坠落", y=400)]])
        self.assertEqual(self.read_track(replay), ("神山垭口", "坠落"))
        self.assertEqual((replay.captures, replay.local_calls, replay.full_calls), (1, 1, 0))
        self.assertLess(replay.last_roi[2]*replay.last_roi[3], 1600*720//4)
