"""The scoreboard may wait for its server and then disappear. No device calls."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent.daily_loot import Loot
from ma9_agent.settlement_watch import (
    ResultConnection, ResultInterrupted, SettlementTimeout, SettlementWindow,
    before_input, captured, stop_label,
)
from ma9_agent.td_race_adapter import run_td_strategy_race
from test_td_race_adapter import FakeClock, FakeContext, FakeController, _render_progress_frame
import test_td_race_adapter as fixture

RESULT = "比赛结果你的用时00:33:933"
PENDING = RESULT + "正在连接服务器"
SPLASH = "适龄提示竞速传奇"


def words(*parts):
    return [dict(text=s, confidence=.98, box=[100, 90+32*i, 200, 29]) for i, s in enumerate(parts)]


class ResultConnectionTests(TestCase):
    def setUp(self):
        self.frame = np.zeros((720, 1280, 3), np.uint8)

    def test_wait_needs_a_result_and_carries_no_authority(self):
        link = ResultConnection()
        for text in ("正在连接服务器", "正在匹配", SPLASH, RESULT, "继续", "奖励"):
            self.assertIsNone(link.observe(words(text), self.frame))
        self.assertEqual(link.waits, 0)
        self.assertEqual(link.observe(words(RESULT, "正在连接", "服务器", "继续"), self.frame), link.WAIT)
        self.assertTrue(link.evidence()["timer_seen"])
        self.assertNotIn("933", str(link.evidence()))

    def test_changed_result_or_risk_cannot_clear_wait(self):
        for danger in ("确定", "￥6", "确认购买", "外挂充值", "12元", "加油", "断线"):
            w = ResultConnection()
            self.assertEqual(w.observe(words(PENDING, danger), self.frame), w.RISK)
        w = ResultConnection()
        self.assertEqual(w.observe(words(PENDING), self.frame), w.WAIT)
        self.assertEqual(w.observe(words("比赛结果你的用时00:33.932继续"), self.frame), w.CHANGED)

    def test_loading_needs_two_successive_observations_no_new_budget(self):
        link = ResultConnection()
        for text, expected in ((PENDING, link.WAIT), (SPLASH, link.WAIT), ("", None),
                               (SPLASH, link.WAIT), (SPLASH, link.RESET)):
            self.assertEqual(link.observe(words(text), self.frame), expected)
        with SettlementWindow(30) as window:
            for text in [PENDING, PENDING+"继续", SPLASH]:
                captured()
                window.poll()
                self.assertTrue(window.inspect_page(self.frame, words(text)))
                with self.assertRaises(SettlementTimeout):
                    before_input("tap")
            with self.assertRaisesRegex(ResultInterrupted, link.RESET):
                captured()
                window.poll()
                window.inspect_page(self.frame, words(SPLASH))
            self.assertEqual(window.inputs, 0)
            self.assertEqual(window.snapshot()["server"]["loading_frames"], 2)

    def test_result_after_server_wait_must_rebuild_pair_on_new_captures(self):
        clear = RESULT+"继续"
        with SettlementWindow(35) as window:
            for t in (PENDING, clear, "", clear, PENDING, clear):
                window.poll()
                captured()
                self.assertTrue(window.inspect_page(self.frame, words(t)))
                with self.assertRaises(SettlementTimeout):
                    before_input("tap")
            window.poll()
            self.assertTrue(window.inspect_page(self.frame, words(clear)))
            window.poll()
            captured()
            self.assertFalse(window.inspect_page(self.frame, words(clear)))
            self.assertFalse(window.awaiting_result)
            self.assertEqual(window.inputs, 0)
        for risk in ("确定", "12元", "支付", "蓝币", "是否购买"):
            link = ResultConnection()
            self.assertEqual(link.observe(words(PENDING), self.frame), link.WAIT)
            self.assertEqual(link.observe(words(clear,risk), self.frame), link.RISK)
            self.assertEqual(link.observe(words(clear), self.frame), link.RISK)

    def test_server_evidence_never_relabels_later_reward_stop(self):
        from ma9_agent.settlement_watch import multiplayer_stop
        row = dict(entered=True, result_connection=dict(timer_seen=True, waits=3, raw="private"))
        detail = multiplayer_stop(row, ResultConnection.UNKNOWN)
        self.assertEqual(detail["stage"], "result")
        self.assertTrue(detail["race_time_seen"])
        self.assertFalse(detail["result_confirmed"])
        self.assertNotIn("private", str(detail))
        row.update(result_confirmed=True, settlement_trace=dict(stage="reward", polls=4))
        self.assertEqual(multiplayer_stop(row, "unverified")["stage"], "reward")

    def test_daily_drive_never_closes_hms_after_connection_wait(self):
        s = Loot(SimpleNamespace(), ROOT, ROOT)
        s.reader = SimpleNamespace(read=Mock(side_effect=[words(PENDING)] * 4 + [words(SPLASH)] * 2))
        s.read, s.check, s.record, s.dismiss_huawei = Mock(), Mock(), Mock(), Mock()
        s.start_race, s.bind_map = Mock(), Mock(return_value=None)
        s.bound_map, s.schedule_match = {}, None
        s.baseline, s.trial = True, False

        def race(*args, on_hud_gap, **kwargs):
            replies = [on_hud_gap(self.frame) for _ in range(6)]
            self.assertEqual(replies, [ResultConnection.WAIT] * 5 + [ResultConnection.RESET])
            return Mock(status="interrupt", stop_reason=replies[-1])

        with patch("ma9_agent.td_race_adapter.run_td_strategy_race", race), patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            self.assertFalse(s.drive(None))
        s.start_race.assert_called_once()
        s.dismiss_huawei.assert_not_called()
        self.assertEqual((s.stage, s.drive_failure), ("result", ResultConnection.RESET))
        self.assertEqual(s.result_connection.waits, 4)
        note = stop_label(dict(stage=s.stage, cause=s.drive_failure, race_time_seen=True, result_confirmed=False))
        self.assertIn("未重发", note)
        self.assertNotIn("成绩已确认", note)

    def test_adapter_keeps_touches_released_and_demands_a_new_receipt_pair(self):
        strategy = fixture.TDRaceAdapterLoopTest()._sample_strategy()
        for finish in ("recover", "timeout", "reset"):
            frames = [_render_progress_frame(p) for p in (18, 18, None, None, None, None, 22, 22, 22)]
            ctrl = FakeController(frames)
            clock = FakeClock(.5)
            calls = []
            data = ["receipt:daily", ResultConnection.WAIT, "receipt:daily", "receipt:daily"]
            if finish == "reset":
                data = [ResultConnection.WAIT, ResultConnection.WAIT, ResultConnection.RESET]
            if finish == "timeout":
                data = [ResultConnection.WAIT] * 100

            def observe(_):
                calls.append(list(ctrl.events))
                return data[len(calls)-1]

            summary = run_td_strategy_race(FakeContext(ctrl), strategy, tick_interval_s=0,
                verify_settlement=True, on_hud_gap=observe, monotonic=clock.monotonic, sleep=clock.sleep)
            self.assertEqual(summary.stop_reason, {"recover": "screen:result", "timeout": ResultConnection.UNKNOWN,
                                                    "reset": ResultConnection.RESET}[finish])
            self.assertEqual(calls[0][-1], ("touch_up", 1))
            self.assertTrue(all(v == calls[0] for v in calls))
            if finish != "timeout":
                self.assertEqual(len(calls), len(data))
