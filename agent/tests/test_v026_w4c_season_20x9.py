"""Offline season rail and stage-art regressions, including optional MuMu captures."""
import json
import os
from pathlib import Path
from unittest import SkipTest, TestCase
from unittest.mock import Mock, call

import cv2
import numpy as np

from ma9_agent import daily_event_screen, season_entry as entry, season_special as special
from ma9_agent.daily_loot import guard_reason as daily_guard
from ma9_agent.viewport import capture_canvas

ROOT = Path(__file__).resolve().parents[2]
QA = Path(os.environ.get("MA9_W4C_QA", ROOT.parents[1] / "v026_dual_qa_20261229/w3_mumu"))
VEHICLES = daily_event_screen.catalog(ROOT)
R34 = "Nissan Skyline GT-R R34"


def word(text, box, confidence=.99):
    return dict(text=text, box=box, confidence=confidence)


def session(frame, rows):
    s = object.__new__(special.SpecialEventSession)
    s.root = s.images = ROOT
    s.vehicles = VEHICLES
    s.target_car = s.featured_car = R34
    s.expected_total = None
    s.frame, s.rows = frame, rows
    s.text = "".join(r["text"].replace(" ", "") for r in rows)
    s.save, s.tap, s.swipe = Mock(), Mock(), Mock()
    return s


class Sidebar(TestCase):
    def test_edge_icon_cannot_break_confirmation_or_erase_model_digits(self):
        sizes = [(1280, 720), (1280, 800), (1280, 802)] + [(w, 720) for w in range(1560, 1607)]
        for width, height in sizes:
            with self.subTest(width=width, height=height):
                frame, layout = capture_canvas(np.full((height, width, 3), 90, np.uint8))
                rows = [word("NISSAN", [92, 289, 88, 29]), word("SKYLINE GT-R R34", [91, 312, 225, 31]),
                        word("特殊赛事", [91, 358, 121, 36])]
                upper, lower = entry._sidebar_drag(layout)
                self.assertTrue(180 <= lower[1]-upper[1] <= 285)
                self.assertEqual(upper[0], lower[0])
                for score in (.69, .91, 1.):
                    icon = word("0", [27, 301, 32, 29], score)
                    hit = entry.find_sidebar_card([icon, *rows], VEHICLES, kind="special_event", frame=frame)
                    self.assertEqual(hit, (R34, (upper[0], 392)))
                for invalid in (rows[:-1], rows[1:], [*rows, word("0", [105, 334, 29, 21])]):
                    self.assertIsNone(entry.find_sidebar_card(invalid, VEHICLES, kind="special_event", frame=frame))
                self.assertIsNone(entry.find_sidebar_card(rows, VEHICLES, kind="special_event",
                                                          frame=frame, target_car="Hyundai N Vision 74"))


class StageGuard(TestCase):
    def setUp(self):
        self.frame = np.full((720, 1600, 3), 120, np.uint8)
        self.tags = [word("阶段1", [401, 222, 68, 35]), word("阶段2", [760, 223, 70, 34])]
        self.box = [502, 445, 26, 22]
        self.mark = word("￥", self.box, .366)

    def check(self, *rows):
        return special.guard_reason(self.frame, [*self.tags, *rows])

    def test_only_one_weak_glyph_on_art(self):
        for sym in ("¥", "￥", "$", "€"):
            self.assertIsNone(self.check(word(sym, self.box, .579)))
            for score in (.58, .99, None, float("nan")):
                self.assertTrue(self.check(word(sym, self.box, score)))
        self.assertTrue(self.check(self.mark, self.mark))
        self.assertTrue(self.check(word("£", self.box, .01)))
        self.assertTrue(self.check(dict(text="￥", box=self.box)))
        self.assertTrue(self.check(word("￥", None, .1)))
        self.assertTrue(special.guard_reason(self.frame, [self.mark]))
        self.assertEqual(daily_guard(self.frame, [*self.tags, self.mark]), "¥")

    def test_attached_and_split_prices_keep_their_veto(self):
        for text in ("¥6", "￥30", "$0.99", "€1", "6￥", "￥ ８", "￥8", "充值", "购买", "支付", "元",
                     "付款", "蓝币", "点券", "付费", "消耗", "订阅", "花费", "确认", "取消"):
            with self.subTest(text=text):
                row = word(text, [1100, 321, 70, 30], .001)
                self.assertTrue(self.check(self.mark, row))
                if text not in ("确认", "取消"):
                    self.assertTrue(self.check(row))
        for box in ([531, 437, 28, 26], [471, 445, 26, 20], None):
            for text in ("8", "6", "30", "0.99", "1折"):
                self.assertTrue(self.check(self.mark, word(text, box, .001)))
        self.assertTrue(self.check(self.mark, word("购", [1100, 321, 30, 30], .1),
                                   word("买", [1132, 321, 30, 30], .1)))
        self.assertIsNone(self.check(self.mark, word("10/10", [1092, 126, 106, 33])))

    def test_modal_buttons_and_blue_tokens(self):
        for x, y in ((800, 360), (1001, 552), (1374, 516), (1420, 650), (475, 599)):
            self.assertTrue(self.check(word("$", [x, y, 20, 20], .01)))
        self.frame[420:482, 425:635] = (18, 240, 190)
        self.assertTrue(self.check(self.mark))
        for x, y in ((1001, 552), (1374, 516), (1448, 652)):
            self.frame[:] = 120
            self.frame[y-36:y+36, x-120:x+120] = (18, 240, 190)
            self.frame[y-13:y+13, x-60:x-35] = (248, 133, 7)
            self.assertTrue(self.check())
            self.assertTrue(self.check(self.mark))
        self.frame[:] = 120
        self.frame[510:596, 452:747] = 245
        self.frame[510:596, 854:1149] = (18, 240, 190)
        self.assertTrue(self.check(self.mark))


class Recorded(TestCase):
    def test_stop_rows_on_actual_hood(self):
        if not (QA / "retry_stop_ocr.json").is_file():
            self.skipTest("private MuMu stop capture unavailable")
        frame, _ = capture_canvas(cv2.imread(str(QA / "67_season_retry.png")))
        rows = json.loads((QA / "retry_stop_ocr.json").read_bytes())
        original = json.dumps(rows)
        self.assertEqual(daily_guard(frame, rows), "¥")
        self.assertIsNone(special.guard_reason(frame, rows))
        s = session(frame, rows)
        self.assertTrue(s.is_overview())
        self.assertEqual(s.overview(), [12, 366])
        self.assertIs(s.rows, rows)
        self.assertEqual(json.dumps(rows), original)
        # The saved neighboring '8' is only disproved by those exact flowers.
        for extra in (word("8", [530, 446, 25, 22], .01), word("购买", [880, 390, 35, 20], .01)):
            self.assertTrue(special.guard_reason(frame, [*rows, extra]))
        frame[450, 540, 0] ^= 1
        self.assertTrue(special.guard_reason(frame, rows))
        with self.assertRaises(RuntimeError):
            s.overview()
        s.tap.assert_not_called()

    def test_scroll_confirm_and_enter_with_onnx(self):
        if not (QA / "56_season_sidebar.png").is_file() or not os.environ.get("MA9_OCR_MODELS"):
            raise SkipTest("private MuMu captures and MA9_OCR_MODELS required")
        try:
            import onnxruntime
        except ImportError as exc:
            raise SkipTest("onnxruntime unavailable") from exc
        from tools.replay_android_ocr import AndroidReplayOcr
        ocr = AndroidReplayOcr(Path(os.environ["MA9_OCR_MODELS"]))
        screens = {}
        for n in (54, 55, 56, 57, 58, 62, 66, 67):
            frame, _ = capture_canvas(cv2.imread(str(next(QA.glob(f"{n}_season_*.png")))))
            rows = ocr(frame)
            screens[n] = frame, rows
            if n != 67:
                self.assertIs(entry.season_tab_selected(frame, rows=rows), n != 54)
                hit = entry.find_sidebar_card(rows, VEHICLES, kind="special_event", frame=frame)
                self.assertEqual(hit, None if n < 56 else (R34, (277, 392 if n < 62 else 274)))
        self.assertIsNone(special.guard_reason(*screens[67]))
        self.assertEqual(session(*screens[67]).overview(), [12, 366])
        events = [json.loads(line) for line in (QA / "season.jsonl").read_bytes().splitlines()]
        self.assertEqual(sum(e["event"] == "swipe" for e in events), 4)
        s = session(*screens[55])
        # The post-card animation wait consumes one read before hero confirmation.
        sequence = iter((55, 56, 57, 66, 66, 66, 67))

        def advance(_):
            s.frame, s.rows = screens[next(sequence)]
            s.text = "".join(r["text"].replace(" ", "") for r in s.rows)

        s.read = advance
        self.assertEqual(entry.open_season_event(s, kind="special_event", inside_predicate=s.is_overview), R34)
        s.swipe.assert_called_once()
        self.assertEqual(s.tap.call_args_list, [call(277, 392, f"{R34}赛事卡"),
                                               call(1374, 516, f"{R34} 特殊赛事入口")])
        self.assertEqual(s.overview(), [12, 366])
