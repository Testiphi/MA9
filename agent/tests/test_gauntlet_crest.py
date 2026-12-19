"""No live data or game assets. Substitute an artificial exact icon in positive cases."""
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from gauntlet_replay import Scene, word
from ma9_agent.gauntlet_guard import DailyGuard, Halt, require_clear
from ma9_agent.screen_risk import risk_words


ICON = np.arange(24*24*3, dtype=np.uint8).reshape(24, 24, 3)
DIGEST = hashlib.sha256(ICON.tobytes()).hexdigest()


def board(index, *, club="测试俱乐部", name="中", ticket=3, gloves=10, price=200000,
          icon=True, symbol="￥", conf=.30, extra=(), **kw):
    labels = [word("选择对手", (68, 146, 77, 24)), word(f"{ticket}/5", (502, 135, 68, 31)),
              word(f"{gloves}/22", (153, 647, 79, 28)), word("立即刷新"+str(price)+"金币", (956, 128, 210, 25)),
              word(symbol, (550, 366, 26, 24), conf), word(club, (570, 366, 79, 25)), *extra]
    for col, text in zip((192, 597, 1001), ("左", name, "右")):
        labels += [word(text, (col-42, 329, 84, 33)), word("挑战1", (col-2, 516, 119, 39))]
    frame, rows = Scene(labels, **kw).render(index)
    if icon:
        frame[366:390, 550:574] = ICON
    for x in (252, 655, 1058):
        frame[521:551, x-54:x+54] = (40, 240, 195)
    return frame, rows


def guard(pages, *, zoom=None):
    ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
    get_image = Mock(side_effect=[f for f, _ in pages])

    def ocr(_, frame, roi):
        if frame.shape[0] == 720:
            return next(rows for image, rows in pages if image is frame)
        k = frame.shape[0]//33
        return [word(zoom(k) if zoom else "测试俱乐部", (30*k, 9*k, 70*k, 17*k))]

    io = DailyGuard(ctx, get_image, ocr, lambda _: None, None)
    io.tap = Mock(side_effect=AssertionError)
    return io


class CrestTest(unittest.TestCase):
    def test_unknown_crest_never_clears_currency(self):
        io = guard([board(0)])
        with self.assertRaises(Halt):
            require_clear(io.read("observe"))
        self.assertEqual(io.capture_fn.call_count, 1)

    @patch("ma9_agent.gauntlet_crest._CREST", DIGEST)
    def test_fresh_pair_only_and_no_raw_mutation(self):
        pages = [board(i) for i in range(3)]
        io = guard(pages)
        sample = io.read("refresh_confirmation_1")
        require_clear(sample)
        self.assertIs(sample.frame, pages[2][0])
        self.assertTrue(all(risk_words(rows) == ("¥",) for _, rows in pages))
        self.assertEqual([r["original_text"] for r in sample.words if "original_text" in r], ["￥"])
        io.tap.assert_not_called()

    @patch("ma9_agent.gauntlet_crest._CREST", DIGEST)
    def test_real_prices_and_unknown_marks_veto_review(self):
        for change in (dict(conf=.95), dict(symbol="$"), dict(club="特价19"), dict(icon=False),
                       *(dict(extra=[word(t, (517, 370, 25, 16), .04)]) for t in
                         ("40", "确认", "取消", "加油", "蓝币", "购买", "¥", "支付", "升级", "网络中断"))):
            with self.subTest(change=change):
                io = guard([board(0, **change)])
                with self.assertRaises(Halt):
                    require_clear(io.read("observe"))
                self.assertEqual(io.capture_fn.call_count, 1)
        for bad_scale in (3, 4):
            io = guard([board(0)], zoom=lambda k: "￥50" if k == bad_scale else "测试俱乐部")
            with self.assertRaises(Halt):
                require_clear(io.read("observe"))

    @patch("ma9_agent.gauntlet_crest._CREST", DIGEST)
    def test_drift_after_first_stationary_read_is_not_accepted(self):
        for change in (dict(coins=8999999), dict(blue=32918), dict(blue=None),
                       dict(blue=32920), dict(price=150000), dict(gloves=11), dict(ticket=2),
                       dict(name="新"), dict(club="其他俱乐部"), dict(extra=[word("￥40", confidence=.09)])):
            with self.subTest(change=change):
                io = guard([board(0), board(1), board(2, **change)])
                with self.assertRaises(Halt):
                    io.read("refresh_return")
                io.tap.assert_not_called()
        io = guard([board(0)]*3)
        with self.assertRaises(Halt):
            io.read("observe")

    @patch("ma9_agent.gauntlet_crest._CREST", DIGEST)
    def test_stop_interrupts_before_next_frame(self):
        io = guard([board(0)])
        io._sleep = lambda _: setattr(io.context.tasker, "stopping", True)
        with self.assertRaisesRegex(Halt, "tasker_stopping"):
            io.read("observe")
        self.assertEqual(io.capture_fn.call_count, 1)
        io.tap.assert_not_called()
