"""Track 4 offline carousel, scripted loot chart and optional Android OCR replays."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from engine_kit import Rig, Screen, spec
from ma9_agent import daily_event_screen as screen
from ma9_agent.engine.evidence import Observation, Sighting
from ma9_agent.engine.gallery_navigation import GallerySweep, can_scroll_gallery, gallery_blocked
from ma9_agent.engine.gallery_semantics import loot_clock, safe_card_body
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.loot_flow import LootJob
from ma9_agent.engine.loot_pages import _art_preview, daily_gallery
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.recovery import Fault
from ma9_agent.viewport import capture_canvas
from test_loot_accounting_path import ScriptedLoot
from test_loot_degraded_gallery import _fixture
from test_ultrawide_cutout_loot import _row, _stamp_template

ROOT = Path(__file__).resolve().parents[2]
IMAGES = screen.image_folder(ROOT)
CATALOG = DEFAULT_REGISTRY.catalog_for(("daily.loot", "daily.cups"), root=ROOT)
GOLD = (5, 205, 250)
ART = "daily_events/promo_loot_card.png"


def observation(frame, rows):
    return Observation(1, 0., frame, tuple(rows))


class GalleryTests(unittest.TestCase):
    def test_stacked_art_prefers_first_safe_column_even_when_next_scores_higher(self):
        frame, rows, _ = _fixture((1280, 720, 0), "browse")
        for x in (260, 450, 640):
            _stamp_template(frame, ART, x, 570)
            frame[650:684, x-83:x+83] = GOLD
            rows.append(_row(x-24, 656, 48, 24, "领取"))
        frame[570:574, 260:264] = 30
        self.assertEqual(_art_preview(observation(frame, rows), IMAGES), (640, 570))
        expired = observation(frame, rows[:1] + rows[2:])  # Keep only the neighbouring timer.
        self.assertIsNone(_art_preview(expired, IMAGES))
        self.assertFalse(daily_gallery(expired, root=ROOT).facts["has_loot_tile"])
        frame[650:684] = 40
        rows = [row for row in rows if row["text"] != "领取"]
        self.assertIsNone(_art_preview(observation(frame, rows[:1]), IMAGES))
        rows.extend(_row(x-70, 482, 110, 24, "12小时23分") for x in (260, 450))
        for extra, expected in (([], 260), ([_row(236, 640, 48, 24, "购买")], 450)):
            obs = observation(frame, rows+extra)
            page = daily_gallery(obs, root=ROOT)
            self.assertTrue(page.facts["has_loot_tile"])
            self.assertEqual(page.controls["战利品卡片"].point, (expected, 570))
            self.assertNotIn("战利品入口", page.controls)

    def test_body_clearance_and_price_veto(self):
        frame = np.full((720, 1280, 3), 45, np.uint8)
        for text in ("领取", "进入", "购买", "充值", "支付", "解锁", "价格", "兑换", "补充", "广告", "$9", "¥3", "确认"):
            with self.subTest(text=text):
                obs = observation(frame, [_row(325, 650, 50, 26, text)])
                self.assertEqual(safe_card_body(obs, (350, 570)), text in ("领取", "进入"))
                self.assertFalse(safe_card_body(obs, (350, 615)))
        self.assertFalse(safe_card_body(observation(frame, [_row(325, 475, 50, 26, "£2")]), (350, 570)))

    def test_expired_neighbour_does_not_hide_timed_green_entry(self):
        frame, rows, (x, y) = _fixture((1280, 720, 0), "selected")
        frame[y-17:y+17, x+110:x+270] = GOLD
        rows.append(_row(x+170, y-12, 40, 24, "领取"))
        entry = daily_gallery(observation(frame, rows), root=ROOT).controls["战利品入口"]
        self.assertEqual((entry.label, entry.point), ("进入", (x, y)))

    def test_live_claim_needs_clock_zero_badge_underline_and_same_art(self):
        frame, rows, (x, y) = _fixture((1280, 720, 0), "selected")
        frame[y-22:y+22, x-85:x+85] = GOLD
        rows[-1] = dict(rows[-1], text="领取")
        frame[694:702, x-90:x+90] = (0, 245, 199)
        _stamp_template(frame, ART, x, y-115)
        def entry(extra=()):
            read = daily_gallery(observation(frame, [*rows, *extra]), root=ROOT)
            return read and read.controls.get("战利品入口")
        self.assertIsNone(entry())
        _stamp_template(frame, "daily_loot/free.png", 260, 158)
        self.assertEqual(entry().point, (x, y))
        untimed = daily_gallery(observation(frame, rows[1:]), root=ROOT)
        self.assertEqual(untimed.facts["entry_state"], "expired")
        self.assertNotIn("战利品入口", untimed.controls)
        for cue in ("今1", "2票", "价格", "¥30", "确认购买", "单人奖励", "俱乐部奖励"):
            self.assertIsNone(entry([_row(253, 145, 68, 25, cue)]), cue)
        frame[694:702, 520:700] = (0, 245, 199)
        self.assertIsNone(entry())
        frame[694:702, 520:700] = 30
        frame[480:615, x-75:x+75] = 30
        _stamp_template(frame, ART, x+60, y-115)
        self.assertIsNone(entry())

    def test_poster_sentence_and_split_verb_allow_drag_but_button_does_not(self):
        frame = np.full((802, 1280, 3), 40, np.uint8)
        frame[:55] = 180
        full = [_row(90, 298, 556, 32, "充值赛事 赛事期间进行购买，领取稀有奖励。")]
        buy = _row(451, 298, 58, 32, "购买")
        split = [_row(90, 298, 357, 32, "充值赛事 赛事期间进行"), buy, _row(510, 298, 180, 32, "，领取稀有奖励。")]
        for rows in (full, split, [buy]):
            seen = Sighting(observation(frame, rows), "daily_gallery")
            self.assertFalse(gallery_blocked(seen))
            self.assertTrue(can_scroll_gallery(seen))
        frame[282:345, 380:580] = GOLD
        seen = Sighting(observation(frame, [buy]), "daily_gallery")
        self.assertTrue(gallery_blocked(seen))
        self.assertFalse(can_scroll_gallery(seen))

    def test_split_model_requires_catalog_grade_and_separate_boxes(self):
        frame = np.zeros((802, 1280, 3), np.uint8)
        rows = [_row(776, 583, 180, 22, "使用该车辆赢得比赛：E"), _row(947, 586, 74, 18, "BMW i8"),
                _row(849, 602, 99, 25, "ROADSTER")]
        def model(words, grade="D"):
            return screen._cup_model_from_line(frame, words, (767, 564, 1043, 640), screen.catalog(ROOT),
                                               grade, "EBMWi8ROADSTER", None)
        self.assertEqual(model(rows), "BMW i8 Roadster")
        self.assertEqual(model([rows[0], _row(947, 586, 180, 18, "BMW i8 ROADSTER")]), "BMW i8 Roadster")
        self.assertIsNone(model(rows, "S"))
        self.assertIsNone(model([_row(776, 583, 250, 22, "使用该车辆赢得比赛：EBMW i8 ROADSTER")]))
        self.assertIsNone(model([dict(rows[0], text="使用该车辆赢得比赛：EE"), *rows[1:]]))


class StackedLoot(ScriptedLoot):
    def __init__(self, count):
        super().__init__([(905, 16400)])
        preview = Screen("daily_gallery", {"has_loot_tile": True}, ("每日车辆战利品#战利品卡片",))
        self._sweep = GallerySweep()
        self.directions = []
        self.expired = Screen("daily_gallery", {"loot_selected": False, "entry_state": "expired"})
        enter = Screen("daily_gallery", {"loot_selected": True}, ("进入#战利品入口",))
        self.steps = [self.expired]*count + [preview, enter]

    def seek_gallery(self):
        if self.steps[0] is not self.expired:
            raise AssertionError("skipped live card")
        self.directions.append(self._sweep.direction)
        self.steps.pop(0)
        return True

    def screen(self):
        return self.steps[0] if self.steps else super().screen()

    def tap(self, *args):
        if not self.steps:
            return super().tap(*args)
        self.steps.pop(0)
        return True


class LootFlowTests(unittest.TestCase):
    def test_skip_expired_packs_then_one_verified_zero_ticket_race(self):
        race = ["每日车辆战利品#战利品卡片", "进入#战利品入口", "比赛#选车", "开始#发车", "继续"]
        for count in (7, 10):
            with self.subTest(count=count):
                port = StackedLoot(count)
                self.addCleanup(port.rig.close)
                result = port.execute()
                self.assertEqual((result[2], port.launches), ("completed", 1), result)
                self.assertEqual(port.directions, [1]*count)
                self.assertEqual(port.rig.taps, race)
                events = [name for name, _ in port.rig.events]
                self.assertNotIn("exhausted", events)
                self.assertEqual(events.count("job"), 1)

    def test_exhausted_gallery_and_stuck_reveal_fail_transiently(self):
        for page, reason, taps in ((Screen("daily_gallery"), "loot_card_not_found", 0),
                                   (Screen("reveal", buttons=("点击任意位置跳过#跳过",)), "loot_reveal_no_progress", 2)):
            with self.subTest(page=page.page):
                pages = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in CATALOG.pages.values()]
                rig = Rig(pages, lambda: page)
                self.addCleanup(rig.close)
                port = SimpleNamespace(seek_gallery=lambda: False)
                result = LootJob(rig.gateway, rig.clock, port, journal=rig.journal).run()
                self.assertEqual((result.kind, result.fault, result.result), ("failed", Fault.TRANSIENT, reason))
                self.assertEqual(len(rig.taps), taps)


class RecordedDailyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import onnxruntime
        except ImportError as exc:
            raise unittest.SkipTest("optional ONNX Runtime unavailable") from exc
        from tools.replay_android_ocr import AndroidReplayOcr
        models = Path(os.environ.get("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr"))
        if not (models / "det.onnx").exists():
            raise unittest.SkipTest("private OCR models unavailable")
        cls.ocr = AndroidReplayOcr(models)
        cls.debug = ROOT.parents[1]
        cls.y700 = cls.debug / "qa-v025-112-20261229/y700"

    def read(self, path, shape):
        if not path.is_file():
            self.skipTest(f"private capture unavailable: {path.name}")
        frame = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))[0]
        self.assertEqual(frame.shape[:2], shape)
        return CATALOG.read(observation(frame, self.ocr(frame)))

    def check_open(self, seen, key, label):
        self.assertEqual(seen.page, "daily_gallery")
        control = seen.read.controls[key]
        self.assertEqual(control.label, label)
        gate = Gateway(None, self.fail, None)
        gate.tracker.push(seen)
        self.assertEqual(gate.review(key, Effect.OPEN).verdict, Verdict.SENT)
        return control.point

    def test_iqoo_stacked_claim(self):
        path = Path.home() / ".gemini/antigravity/brain/c924a8f5-c2b6-48c7-8db4-2e665e105a10/.user_uploaded"
        seen = self.read(path / "media_1798514821397_4db73204.jpg", (720, 1584))
        self.assertIsNone(screen.selected_loot(seen.obs.frame, seen.obs.text, IMAGES))
        self.assertEqual(seen.page, "daily_gallery")
        self.assertFalse(loot_clock(seen.obs))
        self.assertEqual(seen.facts["entry_state"], "expired")
        self.assertFalse(seen.facts["loot_selected"])
        self.assertNotIn("战利品入口", seen.read.controls)
        self.assertNotIn("战利品卡片", seen.read.controls)
        self.assertIsNone(_art_preview(seen.obs, IMAGES))
        self.assertTrue(can_scroll_gallery(seen))

    def test_y700_recharge_poster(self):
        seen = self.read(self.y700 / "31_vivo_gallery_manual.png", (802, 1280))
        self.assertFalse(gallery_blocked(seen))
        self.assertTrue(can_scroll_gallery(seen))
        x, y = self.check_open(seen, "战利品卡片", "每日车辆战利品")
        self.assertTrue(300 < x < 490 and 570 < y < 710)

    def test_y700_live_claim(self):
        seen = self.read(self.y700 / "32_vivo_loot_claim_selected.png", (802, 1280))
        self.assertTrue(loot_clock(seen.obs))
        self.assertTrue(seen.facts["loot_selected"])
        self.assertEqual(seen.facts["entry_state"], "claim_ready")
        self.check_open(seen, "战利品入口", "领取")
        # Retain the ticket refill and all neighbouring clocks, remove only the selected timer.
        rows = [r for r in seen.obs.rows if r["text"] != "13小时51分"]
        untimed = CATALOG.read(observation(seen.obs.frame, rows))
        self.assertEqual(untimed.facts["entry_state"], "expired")
        self.assertNotIn("战利品入口", untimed.read.controls)

    def test_active_entry(self):
        seen = self.read(self.debug / "worktrees/v02-integration/debug/v024/M20LP4.png", (720, 1600))
        self.assertEqual(seen.facts["entry_state"], "enter_ready")
        self.check_open(seen, "战利品入口", "进入")

    def test_y700_completed_cup(self):
        seen = self.read(self.y700 / "V2_vivo_queue3_loot_cups_season_09_176s.png", (802, 1280))
        self.assertEqual((seen.page, seen.facts["grade"]), ("daily_cups_hub", "D"))
        self.assertEqual([(g.car, g.done, g.total, g.tokens) for g in seen.facts["goals"]], [
            ("Glickenhaus 004C", 1, 1, 155), ("Lotus Emira", 2, 2, 75), ("BMW i8 Roadster", 2, 2, 60)])
        self.assertEqual(seen.facts["pending_count"], 0)
