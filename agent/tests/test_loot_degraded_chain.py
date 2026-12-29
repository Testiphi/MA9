"""Offline Android recognition gate. Set MA9_LOOT_CHAIN_SAMPLES to the local R06 capture folder.

No account screenshots or OCR output are kept in the repository. The release check requires
the original frames and the staged Android OCR models. Never use saved recognition results.
"""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent.daily_event_screen import image_folder
from ma9_agent.engine.car_picker import CarPicker, CardReader, LootCarPolicy, PickerStatus, canonical_car_key
from ma9_agent.engine.car_picker.types import PolicyAction, ScanSummary
from ma9_agent.engine.chart import Press
from ma9_agent.engine.evidence import Car, Observation, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.loot_flow import LootRound, at_loot_detail
from ma9_agent.engine.loot_pages import loot_garage, loot_hub
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.purse import balance_of
from ma9_agent.screen_evidence import back_arrow_point, home_icon_point, navigation_template
from ma9_agent.td_hud_reader import TDProgressReader, is_race_hud_alive, resolve_progress_template_path
from ma9_agent.viewport import capture_canvas, layout_of_frame


ROOT = Path(__file__).resolve().parents[2]
SAMPLES = os.environ.get("MA9_LOOT_CHAIN_SAMPLES")


def stress(frame):
    """Apply all impairments together to the whole capture, before recognition or any ROI."""
    h, w = frame.shape[:2]
    small = cv2.resize(frame, (round(w*.65), round(h*.65)), interpolation=cv2.INTER_AREA)
    blurred = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    cast = blurred.astype(np.float32) * np.array((.78, .96, 1.08), np.float32) * .72
    out = cv2.copyMakeBorder(cast.clip(0, 255).astype(np.uint8), 0, 0, 88, 0, cv2.BORDER_CONSTANT)
    out[h//2-22:h//2+23, 2:6] = 150
    return capture_canvas(out)[0]


def word(text, x, y, w=90, h=26):
    return dict(text=text, box=[x, y, w, h], confidence=.99)


class SemanticMenuTests(unittest.TestCase):
    def test_ordinary_navigation_without_art_and_with_button_risks(self):
        for h in (720, 800):
            frame = np.full((h, 1280, 3), 42, np.uint8)
            rows = (word("车辆选择", 97, 80, 140), word("选择参与此赛事的车辆。", 96, 120, 236))
            with patch("ma9_agent.engine.loot_pages.match_art", return_value=None):
                self.assertIsNotNone(loot_garage(Observation(1, 0., frame, rows), root=ROOT))
                for tab in ("单人奖励", "俱乐部奖励"):
                    base = (word("每日车辆战利品", 92, 121, 230), word(tab, 932, 195),
                            word("比赛", 1056, h-75))
                    result = loot_hub(Observation(1, 0., frame, base), root=ROOT)
                    self.assertIn("选车", result.controls)
                    self.assertNotIn("发车", result.controls)
                    for risk in ("1", "2", "¥10", "充值", "蓝币", "广告", "购买", "确认"):
                        extra = word(risk, 1135, h-75, 55)
                        blocked = loot_hub(Observation(2, .2, frame, (*base, extra)), root=ROOT)
                        self.assertFalse(blocked and "选车" in blocked.controls)

    def test_shifted_menu_icons_survive_dim_cast_but_flat_panels_do_not(self):
        frame = np.full((720, 1280, 3), 34, np.uint8)
        frame[:55, :78] = 255
        cv2.polylines(frame, [np.int32([(44, 16), (32, 30), (44, 43)])], False, (5, 5, 5), 3)
        home = navigation_template(ROOT)
        frame[11:57, 1221:1268] = home
        dim = stress(frame)
        self.assertEqual(back_arrow_point(dim), (128, 30))
        self.assertEqual(home_icon_point(dim, home), (1332, 34))
        frame[:60] = 196
        self.assertIsNone(back_arrow_point(frame))
        self.assertIsNone(home_icon_point(frame, home))


@unittest.skipUnless(SAMPLES, "private Android captures not configured")
class RecordedLootChain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tools.replay_android_ocr import AndroidReplayOcr

        cls.ocr = AndroidReplayOcr(ROOT/"android/app/src/main/assets/ma9_bundle/ocr")
        cls.line = staticmethod(lambda f, roi, *, model="": cls.ocr(f, roi, only_rec=True, model=model))
        cls.catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT, read_line=cls.line, read_part=cls.ocr)

    def frame(self, number):
        path = Path(SAMPLES) / f"s{number:04d}.png"
        raw = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(raw.shape[:2], (900, 1600))
        frame = stress(cv2.resize(raw, (1280, 720), interpolation=cv2.INTER_LINEAR))
        layout = layout_of_frame(frame)
        self.assertEqual((layout.active_left, layout.active_right), (88, 1368))
        return frame

    def read(self, number, page, control=None, effect=Effect.OPEN):
        frame = self.frame(number)
        seen = self.catalog.read(Observation(number, number*.5, frame, tuple(self.ocr(frame))))
        self.assertEqual(seen.page, page, (number, seen.note))
        self.assertLessEqual(seen.risk.level, Risk.GLYPH, number)
        if control:
            gate = Gateway(None, self.fail, None)
            gate.tracker.push(seen)
            self.assertEqual(gate.review(control, effect).verdict, Verdict.SENT, (number, control))
            x, y = seen.read.controls[control].point
            self.assertTrue(88 < x < 1368 and 0 < y < 720)
        return seen

    def test_seven_steps_with_fresh_ocr_and_no_device_input(self):
        # The gallery is common to both rounds. The second round has a stationary free badge.
        self.read(19, "daily_gallery", "战利品卡片")
        self.read(20, "daily_gallery", "战利品入口")
        self.read(24, "loot_hub", "选车")
        hub = self.read(53, "loot_hub", "选车")
        self.assertIsNotNone(balance_of(hub.facts))
        garage = self.read(56, "loot_garage")
        frame = garage.obs.frame
        def unexpected_retry(roi):
            self.fail("A priority car with explicit fuel must use the fresh garage OCR")
        cards = CardReader(ROOT, grade_filter="D", use_loot_templates=True).read_visible(
            frame, garage.obs.rows, read_line=unexpected_retry, reread_roi=unexpected_retry)
        policy = LootCarPolicy()
        action, chosen, _ = policy.decide(cards, ScanSummary(0, True, False, False, 0))
        self.assertIs(action, PolicyAction.PICK)
        self.assertEqual((canonical_car_key(chosen.title), chosen.fuel, chosen.capacity), ("ktm", 6, 6))
        self.assertTrue(policy.preferred(chosen))
        self.assertTrue(490 < chosen.point[0] < 960 and 425 < chosen.point[1] < 680)
        first = self.read(60, "detail")
        last = self.read(61, "detail")
        car = Car.of(first.facts)
        self.assertEqual((car.score, car.tank, car.fuel), (chosen.score, chosen.capacity, chosen.fuel))
        self.assertEqual(Car.of(last.facts), car)
        self.assertIsNotNone(policy.detail_facts(chosen, car))
        for seen in (first, last):
            self.assertEqual(seen.raw.level, Risk.CLEAR)
            self.assertTrue(all(seen.facts[k] is True for k in ("playable", "zero_ticket_verified", "touchdrive")))
            self.assertFalse(seen.facts["price"])
            self.assertEqual(balance_of(seen.facts), balance_of(hub.facts))
            self.assertIn("发车", seen.read.controls)
        with tempfile.TemporaryDirectory() as d:
            ledger = StartLedger(Path(d)/"starts.jsonl", lambda: 0.)
            gate = Gateway(None, self.fail, ledger)
            def landing(**kwargs):
                self.assertEqual(kwargs, {})  # The initial read follows the observer's page hint.
                self.assertTrue(first.complete and not first.obs.ocr_reused)
                gate.tracker.push(first)
                return first
            picker = CarPicker(gate, SimpleNamespace(sleep=lambda _: None), None, None, policy, tap_fn=self.fail)
            with patch.object(gate, "look", side_effect=landing) as read:
                picked = picker._confirm_detail_landing(chosen, ScanSummary(0, True, False, False, 0))
            self.assertIs(picked.status, PickerStatus.READY)
            self.assertEqual(read.call_count, 1)
            self.assertFalse(ledger.entries)
            gate.tracker.reset()
            for seen in (garage, first, last):
                gate.tracker.push(seen)
                gate.purse.watch(seen)
            memo = LootRound(None, selection=SimpleNamespace(car=car, facts={}))
            decision = at_loot_detail(SimpleNamespace(memo=memo, purse=gate.purse), last)
            self.assertIsInstance(decision, Press)
            self.assertEqual((decision.control, decision.effect), ("发车", Effect.START_RACE))
            self.assertIs(gate.review("发车", decision.effect).verdict, Verdict.VETO)
            permit = ledger.reserve("daily.loot", **decision.facts)
            self.assertIs(gate.review("发车", decision.effect, permit).verdict, Verdict.SENT)
            ledger.cancel_unarmed("offline_check")
            self.assertFalse(ledger.in_flight)
        reader = TDProgressReader(resolve_progress_template_path(ROOT))
        for number, progress in ((41, 45), (69, 43)):
            hud = self.frame(number)
            self.assertTrue(is_race_hud_alive(hud).alive)
            self.assertEqual(reader.read_raw(hud).raw_progress, progress)
        self.read(74, "solo_result", "继续", Effect.CONTINUE)
        self.read(75, "rewards", "继续", Effect.CONTINUE)

    def test_adversarial_prices_and_blue_icon_block_even_with_a_readable_start(self):
        frame = self.frame(60)
        rows = tuple(self.ocr(frame))
        for token in ("1", "2", "￥5", "确认", "广告", "蓝币"):
            seen = self.catalog.read(Observation(1, 0., frame, (*rows, word(token, 1210, 634, 32))))
            self.assertFalse(seen.facts.get("zero_ticket_verified"), token)
        for amount in (1, 2):
            path = image_folder(ROOT)/"daily_events"/f"start_{'one' if amount == 1 else 'two'}.png"
            art = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
            source = cv2.imdecode(np.fromfile(Path(SAMPLES)/"s0060.png", np.uint8), cv2.IMREAD_COLOR)
            source = cv2.resize(source, (1280, 720), interpolation=cv2.INTER_LINEAR)
            h, w = art.shape[:2]
            source[649-h//2:649-h//2+h, 1047:1047+w] = art
            paid = self.catalog.read(Observation(1, 0., stress(source), rows))
            self.assertFalse(paid.facts.get("zero_ticket_verified"), amount)
        blue = frame.copy()
        blue[633:661, 1100:1127] = (135, 74, 9)
        self.assertFalse(self.catalog.read(Observation(1, 0., blue, rows)).facts.get("zero_ticket_verified"))
        # A glint across a digit or OCR of a nonzero fare is not a positive sample.
        pulse = self.frame(31)
        self.assertFalse(self.catalog.read(Observation(1, 0., pulse, tuple(self.ocr(pulse)))).facts.get("zero_ticket_verified"))
