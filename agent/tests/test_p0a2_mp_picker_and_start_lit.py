"""P0A2: launch and garage evidence must survive layout, animation and OCR variation."""
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import SkipTest, TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent.engine.car_picker.scroll_driver import main_card_point, owned_view, view_pending
from ma9_agent.engine.car_picker.slot_ranges import parse_car_slot_spec_detailed as parse
from ma9_agent.engine.chart import Wait
from ma9_agent.engine.evidence import Car, Control, Observation, PageRead, Risk, Sighting
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Choice, Goal, Round, Selection, STATES, at_lobby
from ma9_agent.engine.start_button_readiness import start_lit
from ma9_agent.mp_classic_screen import MP_DETAIL_PLAY_BTN_ROI_720P
from ma9_agent.mp_event_pool import Event
from ma9_agent.vehicle_screen import detect_cards
from ma9_agent.viewport import bind_capture, capture_canvas
from test_mp_event_runtime import word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1]
QA = DEBUG / "v026_dual_qa_20261229"


def play(frame, layout, color):
    x, y, w, h = layout.roi_xywh_to_canvas(MP_DETAIL_PLAY_BTN_ROI_720P, "right", v_anchor="bottom")
    frame[y:y+h, x:x+w] = color
    return Control("开始", (x+w//2, y+h//2))


class GarageAndLaunch(TestCase):
    def test_mixed(self):
        self.assertEqual(parse("1-20,25").slots, (*range(1, 21), 25))
        for spec in ("1-5, 8, 10-12", "１－５、8； １０ ‑ １２，1", "1 − 5; 8\n10–12"):
            self.assertEqual(parse(spec).slots, (1, 2, 3, 4, 5, 8, 10, 11, 12))
        self.assertEqual(parse("8-1,5," + "9"*5000).slots, (5,))
        self.assertEqual(parse("1-" + "9"*5000, max_total=3).slots, (1, 2, 3))

    def test_real_garages(self):
        for path in (QA/"w3_mumu/47_mid_garage.png", QA/"y700_hw_trial_garage.png",
                     DEBUG/"qa-v025-112-20261229/y700/H3_huawei_queue4_03_43s.png"):
            frame, layout = capture_canvas(cv2.imread(str(path)))
            self.assertIs(owned_view(frame), True, path)
            self.assertFalse(view_pending(frame))
            boxes = detect_cards(frame)
            self.assertGreaterEqual(len(boxes), 2)
            for x, y, w, h in boxes:
                blueprint = x + round(.85*w), y + h//2
                card = SimpleNamespace(box=(x, y, w, h), point=blueprint)
                px, py = main_card_point(frame, card)
                self.assertLess(px, x+.39*w)
                self.assertGreater(px, max(layout.active_left, x+.29*w))
                self.assertLess(abs(py-y-.60*h), .09*h)

    def test_view_polarity(self):
        for width in (1280, 1570, 1600):
            frame, layout = capture_canvas(np.zeros((720, width, 3), np.uint8))
            size = round(.075*layout.canvas_height)
            x, y = layout.active_right - 4*size, 2*size
            for offset in (-1, 1):
                left = x+round(offset*1.1*size)
                frame[y:y+size, left:left+size] = 255
            tile = frame[y:y+size, x:x+size]
            for active in (False, True, True):
                tile[:] = 255
                if active:
                    tile[2:-3, 2:-3] = 30
                tile[size//3:2*size//3, size//4:3*size//4] = 255 if active else 30
                self.assertIs(owned_view(frame), active)
                with patch("ma9_agent.mp_card_screen.is_owned_filter_enabled_visual", return_value=False):
                    self.assertIs(view_pending(frame), active)
                    if active:
                        garage = SimpleNamespace(page="garage", facts=dict(view_pending=view_pending(frame)))
                        run = SimpleNamespace(memo=Round(Mock(), Goal(), lobby={"league": "青铜"}), inputs=1)
                        self.assertIsInstance(at_lobby(run, garage), Wait)
            bind_capture(frame, layout=layout, overlay=(x, y, x+size, y+size))
            self.assertIsNone(owned_view(frame))

    def test_variants_and_prices(self):
        title = "试驾挑战特殊多人赛"
        for width, height in ((1280, 720), (1280, 802), (1584, 720), (1600, 720)):
            for pos, cut, score in ((.12, 2, "998"), (.5, 4, "4,393"), (.81, 6, "12,345")):
                frame, layout = capture_canvas(np.zeros((height, width, 3), np.uint8))
                x, y, r = round(.08*width), round(height*pos), round(.035*height)
                cv2.circle(frame, (x, y), r, (120, 60, 220), -1)
                bind_capture(frame, layout=layout, overlay=(x-r, y-r, x+r, y+r))
                control = play(frame, layout, (18, 250, 195))
                px, py = control.point
                rows = (word("开始", px, py), word("M9", x, y), word(score, width//2, height//4),
                        word(title[:cut], width//3, height//3), word(title[cut:], width//3, height//2),
                        word("筛选条件已保存", width//2, round(.94*height)))
                obs = Observation(1, 0., frame, rows)
                self.assertTrue(start_lit(obs, control))
                for label in ("蓝币", "1", "1,200", "￥6", "购买", "补充", "？", "$"):
                    self.assertFalse(start_lit(replace(obs, rows=(*rows, word(label, px+30, py))), control), label)
                cv2.circle(frame, (px+30, py), r//2, (240, 128, 20), -1)
                self.assertFalse(start_lit(obs, control))
                play(frame, layout, (12, 165, 128))
                self.assertFalse(start_lit(obs, control))

    def test_preview_requires_pixels_and_continuous_light(self):
        facts = dict(playable=True, price=0, fuel=2, score=1000, tank=2)
        memo = Round(Mock(), Goal(), preview=True, selection=Selection(Choice.READY, car=Car.of(facts)))
        run = SimpleNamespace(memo=memo, purse=Mock(), arrived=0., entered=0., permit=None, launched=False)
        check = STATES["launch"].on["detail"]
        def probe(seq, at, start_lit=True):
            frame, layout = capture_canvas(np.zeros((720, 1280, 3), np.uint8))
            button = play(frame, layout, (18, 250, 195) if start_lit else (10, 140, 105))
            page = PageRead(facts=dict(facts, start_lit=start_lit), controls={"发车": button})
            return check(run, Sighting(Observation(seq, at, frame, (word("开始", *button.point),)), "detail", page))
        self.assertIsInstance(probe(1, 0.), Wait)
        self.assertIsInstance(probe(2, .2, False), Wait)
        for seq, time, lit in ((3, .3, True), (4, .42, False), (5, .5, True), (6, .649, True)):
            self.assertIsInstance(probe(seq, time, start_lit=lit), Wait)
        self.assertEqual(probe(7, .651, start_lit=True).result, "preview")

    def test_onnx_stable_launch(self):
        try:
            ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS") or ROOT.parents[2]/"assets/resource/model/ocr"))
        except ModuleNotFoundError as exc:
            if exc.name != "onnxruntime" or Path(sys.prefix).name.lower() == "myenv":
                raise
            raise SkipTest("Android OCR requires onnxruntime") from exc
        catalog = DEFAULT_REGISTRY.catalog_for(["series.trial"], root=ROOT, read_part=ocr,
                                              read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        frame, layout = capture_canvas(cv2.imread(str(QA/"w3_mumu/49_mid_detail.png")))
        seen = catalog.read(Observation(1, 0., frame, tuple(ocr(frame))))
        self.assertEqual((seen.page, seen.risk.level, seen.facts["start_lit"]), ("detail", Risk.CLEAR, True))
        car = Car.of(seen.facts)
        self.assertEqual((car.score, car.fuel), (4963, 4))
        memo = Round(Mock(), Goal(), series=Event.TRIAL.value, selection=Selection(Choice.READY, car=car))
        run = SimpleNamespace(memo=memo, purse=Mock(), arrived=0., entered=0., streak=3, permit=None, launched=False)
        check = STATES["launch"].on["detail"]
        dark = bind_capture(frame.copy(), layout=layout)
        play(dark, layout, (10, 140, 105))
        dim = catalog.read(replace(seen.obs, frame=dark))
        self.assertEqual(dim.page, "detail")
        self.assertFalse(dim.facts["start_lit"])
        for seq, (at, sample) in enumerate(((0., seen), (.12, dim), (.2, seen), (.34, seen)), 1):
            self.assertIsInstance(check(run, replace(sample, obs=replace(sample.obs, seq=seq, at=at))), Wait)
            self.assertIsNone(run.permit)
        action = check(run, replace(seen, obs=replace(seen.obs, seq=5, at=.36)))
        self.assertEqual((action.control, action.effect), ("发车", Effect.START_RACE))
        run.permit = object()
        self.assertIsInstance(check(run, replace(seen, obs=replace(seen.obs, seq=6, at=.6))), Wait)
        run.permit, run.launched = None, True
        self.assertIsInstance(check(run, replace(seen, obs=replace(seen.obs, seq=7, at=.9))), Wait)
        run.launched = False
        for price in (1, 2, "unknown"):
            paid = replace(seen, read=replace(seen.read, facts=dict(seen.facts, price=price)))
            for seq in (6, 7):
                self.assertIsInstance(check(run, replace(paid, obs=replace(seen.obs, seq=seq, at=seq))), Wait)
