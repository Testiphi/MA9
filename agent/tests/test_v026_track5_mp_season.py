"""Track 5 offline regressions. Recorded cases use the private QA directory when present."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, SkipTest
from unittest.mock import Mock

import cv2
import numpy as np

from gauntlet_replay import Scene, word
from popup_fixtures import paint_close
from ma9_agent import daily_event_screen, mp_car_selection, season_entry as entry
from ma9_agent.android_gauntlet import _ranked_outcome
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort
from ma9_agent.engine.common_pages import menu
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.gauntlet_daily_fsm import GauntletDailyPolicy, run_gauntlet_daily_loop
from ma9_agent.mp_slot_screen import validated_view
from ma9_agent.n74 import stage_cards
from ma9_agent.season_special import SpecialEventSession
from ma9_agent.viewport import capture_canvas, layout_of_frame

ROOT = Path(__file__).resolve().parents[2]
QA = Path(os.environ.get("MA9_TRACK5_QA", ROOT.parents[1] / "qa-v025-112-20261229"))
R34 = "Nissan Skyline GT-R R34"
VEHICLES = daily_event_screen.catalog(ROOT)


def session(frame, rows):
    s = object.__new__(SpecialEventSession)
    s.root = s.images = ROOT
    s.target_car = s.featured_car = R34
    s.expected_total = None
    s.vehicles = VEHICLES
    s.frame, s.rows = frame, rows
    s.text = "".join(r["text"].replace(" ", "") for r in rows)
    s.save, s.tap = Mock(), Mock()
    return s


def preview(frame, rows, follow=None):
    ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=Mock()))
    policy = GauntletDailyPolicy(mode="sandbag_daily", confirmed_only=True, inspect_only=True,
                                 ranked_attack_only=True, claim_daily_chests=False)
    with TemporaryDirectory() as directory:
        report = run_gauntlet_daily_loop(
            ctx, policy, budget_root=Path(directory), evidence_dir=None, sleep=lambda _: None,
            capture_fn=lambda _: frame.copy(), ocr_fn=Mock(side_effect=[rows, rows if follow is None else follow]))
    ctx.tasker.controller.post_click.assert_not_called()
    return report


class Checks:
    def check_cards(self, frame):
        view = mp_car_selection.scan_mp_viewport(frame)
        for page in (view, validated_view(frame, view, [], None, 0)):
            cards = [c for c in page["cards"] if c.fully_visible]
            self.assertTrue(cards)
            for card in cards:
                x, y, w, h = card.box
                tx, ty = card.safe_target
                self.assertTrue(.30 <= (tx-x)/w <= .38 and .55 <= (ty-y)/h <= .68, card)

    def check_exit(self, frame, rows):
        obs = Observation(1, 0., frame, tuple(rows))
        self.assertEqual(set(menu(obs).controls), {"关闭"})
        seen = DEFAULT_REGISTRY.catalog_for(("classic",), root=ROOT).read(obs)
        self.assertEqual(seen.page, "menu")
        gate = Gateway(None, None, None)
        gate.tracker.push(seen)
        self.assertEqual(gate.review("关闭", Effect.DISMISS).verdict, Verdict.SENT)
        self.assertNotEqual(gate.review("商店礼包", Effect.OPEN).verdict, Verdict.SENT)
        x, y = seen.read.controls["关闭"].point
        self.assertTrue(x > 1050 and y < 160)
        self.assertIsNone(menu(Observation(2, 1., frame, (*rows, word("确认购买", (550, 295, 130, 40))))))

    def check_overview(self, s):
        self.assertFalse(entry.event_menu_warning(s.frame, s.rows))
        self.assertIsNone(entry.guard_reason(s.frame, s.rows))
        self.assertTrue(s.is_overview())
        self.assertFalse(s.condition_page())
        self.assertEqual(s.overview(), [47, 366])
        self.assertEqual(stage_cards(s.rows, frame=s.frame), {1: 343, 2: 736, 3: 1131})

    def check_skip(self, report):
        self.assertEqual(report.last_screen, "qualification_intro")
        self.assertEqual((report.status, report.stop_reason), ("stop_unranked", "qualification_unranked"))
        record = dict(mode="preview", completed_challenges=0, pending_challenge=None)
        self.assertEqual(_ranked_outcome(record, report), (True, "skipped", "尚未取得擂台排名，未扣券。"))


class Geometry(Checks, TestCase):
    def test_classic_photo_targets(self):
        for w, h, top, height in ((1280, 720, 195, 227), (1280, 802, 227, 236), (1600, 720, 210, 227)):
            frame = np.full((h, w, 3), 20, np.uint8)
            frame[top:top+height, 410:410+height*2] = (120, 171, 233)
            self.check_cards(frame)

    def test_source_requires_close_glyph_and_no_decision(self):
        frame = np.full((802, 1280, 3), 25, np.uint8)
        rows = [word("从哪里能获得", (66, 390, 303, 56)), word("图纸?", (64, 449, 135, 57)),
                word("商店礼包", (619, 442, 93, 27))]
        paint_close(frame, 1164, 106, glyph=False)
        self.assertIsNone(menu(Observation(1, 0., frame, tuple(rows))))
        paint_close(frame, 1164, 106)
        self.check_exit(frame, rows)
        frame[520:580, 300:570] = 245
        frame[520:580, 690:960] = (18, 241, 188)
        self.assertIsNone(menu(Observation(1, 0., frame, tuple(rows))))

    def test_tall_overview_not_shifted_by_safe_inset(self):
        rows = [word("进程", (107, 109, 53, 28)), word("NISSAN", (212, 88, 122, 30)),
                word("SKYLINE GT-R R34", (210, 120, 330, 41)), word("12.84%", (68, 139, 130, 36)),
                word("47/366条件", (228, 165, 150, 31)), word("前往商店！", (74, 639, 160, 31)),
                *[word(f"阶段{i}", (x, 245, 76, 37)) for i, x in enumerate((343, 736, 1131), 1)]]
        for inset in (0, 81):
            frame, _ = capture_canvas(np.full((802, 1280, 3), 115, np.uint8), safe_inset_left=inset)
            self.check_overview(session(frame, rows))
        plain = frame.copy()
        self.check_overview(session(plain, rows[1:]))
        self.assertFalse(session(plain, rows[1:6]).is_overview())
        self.assertTrue(entry.event_menu_warning(frame, rows + [word("确认购买")]))
        self.assertTrue(entry.event_menu_warning(frame, rows + [word(t) for t in ("卡牌包", "传奇商店", "货币")]))

    def test_sidebar_and_accessibility_delivery(self):
        for w, h in ((1280, 720), (1280, 802), (1600, 720)):
            for inset in (0, 81):
                frame, layout = capture_canvas(np.full((h, w, 3), 65, np.uint8), safe_inset_left=inset)
                rows = [word("NISSAN", (94+inset, 160, 83, 26)),
                        word("SKYLINE GT-R R34", (91+inset, 178, 226, 35)),
                        word("特殊赛事", (92+inset, 228, 118, 34))]
                car, point = entry.find_sidebar_card(rows, VEHICLES, kind="special_event", frame=frame)
                self.assertEqual(car, R34)
                upper, lower = entry._sidebar_drag(layout)
                x = (277 if w == 1600 else 212) + inset
                self.assertEqual((point[0], upper[0], lower[0]), (x, x, x))
                self.assertTrue(100 < upper[1] < lower[1] < h-135)
                before = entry._sidebar_strip(frame).copy()
                frame[:, 540+inset:] = 150
                self.assertTrue(np.array_equal(before, entry._sidebar_strip(frame)))
                frame[200:300, 95+inset:160+inset] = 220
                self.assertFalse(np.array_equal(before, entry._sidebar_strip(frame)))
        swipe = Mock(return_value=True)
        port = CallableDevicePort(capture_fn=lambda: frame, ocr_fn=lambda *_: [],
                                  swipe_fn=swipe, supports_multitouch=False)
        port.capture()
        s = SimpleNamespace(ctx=AndroidContextBridge(port), check=Mock(), record=Mock(), read=Mock())
        entry._scroll_sidebar(s, lower, upper)
        swipe.assert_called_once_with(*lower, *upper, 480, 0)
        s.read.assert_called_once()
        swipe.return_value = False
        with self.assertRaisesRegex(RuntimeError, "滑动失败"):
            entry._scroll_sidebar(s, lower, upper)

    def test_unranked_needs_two_clear_readings(self):
        frame, rows = Scene([word(t) for t in ("对决", "赛区V", "5/5", "未取得排名", "资格赛")]).render(1)
        self.check_skip(preview(frame, rows))
        for second in ([], rows + [word("确认购买")], rows + [word("防御"), word("挑战")]):
            self.assertEqual(preview(frame, rows, second).status, "stop_safety_blocked")


class Recorded(Checks, TestCase):
    @classmethod
    def setUpClass(cls):
        if not QA.is_dir() or not os.environ.get("MA9_OCR_MODELS"):
            raise SkipTest("private QA captures and MA9_OCR_MODELS required")
        try:
            import onnxruntime
        except ImportError as exc:
            raise SkipTest("onnxruntime unavailable") from exc
        from tools.replay_android_ocr import AndroidReplayOcr
        cls.ocr = AndroidReplayOcr(Path(os.environ["MA9_OCR_MODELS"]))

    def read(self, name):
        raw = cv2.imdecode(np.fromfile(QA / (name + ".png"), np.uint8), cv2.IMREAD_COLOR)
        frame, _ = capture_canvas(raw)
        self.assertEqual(frame.shape[:2], (802, 1280) if name.startswith("y700") else (720, 1600))
        return frame, self.ocr(frame)

    def test_classic_car_and_panel(self):
        frame, rows = self.read("y700/H3_huawei_queue4_03_43s")
        self.assertTrue(any(r["text"] == "图纸" for r in rows))
        self.check_cards(frame)
        frame, rows = self.read("y700/H3_huawei_queue4_05_87s")
        self.check_exit(frame, rows)
        controller = Mock()
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=controller))
        mp_car_selection._recover_from_blueprint_modal(
            ctx, frame, capture_fn=lambda _: frame, ocr_fn=lambda *_: rows, sleep=lambda _: None)
        panel = menu(Observation(1, 0., frame, tuple(rows)))
        controller.post_click.assert_called_once_with(*panel.controls["关闭"].point)

    def test_enter_from_real_hero(self):
        s = session(*self.read("y700/V3b_vivo_home_season_02_13s"))
        overview = session(*self.read("y700/V3b_vivo_home_season_04_31s"))

        def advance(_):
            if s.tap.called:
                s.frame, s.rows, s.text = overview.frame, overview.rows, overview.text

        s.read = advance
        self.assertEqual(entry.open_season_event(s, kind="special_event", target_car=R34,
                                                inside_predicate=lambda: s.is_overview() or s.condition_page()), R34)
        s.tap.assert_called_once_with(1100, 614, f"{R34} 特殊赛事入口")
        self.check_overview(s)

    def test_scroll_from_ended_hero_to_r34(self):
        s = session(*self.read("mumu/g2_season_gallery"))
        after, rows = self.read("mumu/g2_manual_scroll")
        hero = self.read("mumu/g2_r34_start")
        self.assertGreater(cv2.absdiff(entry._sidebar_strip(s.frame), entry._sidebar_strip(after)).mean(), 2.5)
        upper, lower = entry._sidebar_drag(layout_of_frame(s.frame))

        def drag(*_):
            s.frame, s.rows = after, rows

        def select_card(*_):
            s.frame, s.rows = hero

        s.swipe, s.read = Mock(side_effect=drag), Mock()
        s.tap.side_effect = select_card
        entry.open_season_event(s, kind="special_event", target_car=R34, inside_predicate=lambda: s.tap.call_count == 2)
        s.swipe.assert_called_once_with(lower, upper, 480)
        self.assertEqual(s.tap.call_args_list[0].args, (277, 261, f"{R34}赛事卡"))
        self.assertEqual(s.tap.call_args_list[1].args, (1374, 516, f"{R34} 特殊赛事入口"))
        overview = session(*self.read("mumu/g2_r34_2"))
        self.assertTrue(overview.is_overview())
        # This capture includes a weak currency glyph. Recognition cannot clear it.
        self.assertEqual(entry.guard_reason(overview.frame, overview.rows), "¥")

    def test_unranked_preview(self):
        self.check_skip(preview(*self.read("mumu/g2_duel")))
