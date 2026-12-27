"""Independent projection regressions for loot starts and recorded inputs."""
from pathlib import Path
import unittest

import cv2
import numpy as np

from ma9_agent.daily_event_screen import image_folder
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.mp_pages import _start
from ma9_agent.loot_replay import LootReplay
from ma9_agent.td_race_adapter import MaaTDTouchActuator, project_td_coords
from ma9_agent.viewport import capture_canvas
from test_td_race_adapter import FakeController


ROOT = Path(__file__).resolve().parents[2]


class LootViewportProjectionTests(unittest.TestCase):
    def test_start_digit_survives_intermediate_scales_without_allowing_ticketed_buttons(self):
        images = image_folder(ROOT)
        for width, height, left, right in (
            (1280, 800, 0, 0), (1280, 720, 0, 0), (1360, 720, 0, 0),
            (1424, 720, 32, 0), (1440, 720, 0, 78), (1560, 720, 50, 0), (1600, 720, 78, 0),
        ):
            scale = (width - left - right) / 1280 if height == 720 else height / 720
            for name in ("start_zero", "start_one", "start_two"):
                with self.subTest(shape=(width, height), insets=(left, right), name=name):
                    image = np.full((height, width, 3), 48, np.uint8)
                    frame, _ = capture_canvas(image, safe_inset_left=left, safe_inset_right=right)
                    folder = "daily_loot" if name == "start_zero" else "daily_events"
                    src = cv2.imdecode(np.fromfile(images / folder / (name + ".png"), np.uint8), cv2.IMREAD_COLOR)
                    art = cv2.resize(src, (round(src.shape[1] * scale), round(src.shape[0] * scale)))
                    x = width - right - round(154 * scale)
                    y = height - round(72 * scale)
                    h, w = art.shape[:2]
                    start_x = x - w // 2 if name == "start_zero" else x - round(92 * scale)
                    frame[y-h//2:y-h//2+h, start_x:start_x+w] = art
                    row = dict(text="开始", confidence=.99, box=[x-round(84*scale), y-19, 60, 38])
                    result = _start(Observation(1, 0., frame, (row,)), images)
                    self.assertIs(result[3], name == "start_zero")

    def test_recorded_gesture_wins_over_default_coordinates_after_viewport_sync(self):
        for event_id in (2, 45, 50):
            for w, h, left in ((1280, 720, 0), (1280, 800, 0), (1440, 720, 0), (1600, 720, 78)):
                with self.subTest(event=event_id, shape=(w, h), inset=left):
                    _, layout = capture_canvas(np.full((h, w, 3), 40, np.uint8), safe_inset_left=left)
                    replay = LootReplay(event_id)
                    actuator = MaaTDTouchActuator(FakeController(), sleep=lambda _: None)
                    for i, gesture in enumerate(replay.gestures):
                        replay.index, replay.offset, replay.release = i, -gesture["ms"], None
                        replay.step(0, gesture["progress"], True, actuator)
                        actuator.sync_viewport(layout)
                        op = gesture["op"]
                        if op.startswith("swipe"):
                            ref = {op + "_from": tuple(gesture["xy"]), op + "_to": tuple(gesture["end"])}
                        else:
                            ref = {"nitro" if op == "nitro" else "brake_drift": tuple(gesture["xy"])}
                        self.assertEqual({k: actuator.coords[k] for k in ref}, project_td_coords(layout, ref))
