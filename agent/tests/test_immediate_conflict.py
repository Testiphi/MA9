"""Immediate account handoff is a single confirmed close, never a navigation retry."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from ma9_agent.account_conflict import account_conflict_from_ocr, handle_account_conflict_reconnect
from ma9_agent.engine.recovery import Fault, Recovery, Step, ladders


class ImmediateConflictTests(unittest.TestCase):
    def test_network_text_cannot_claim_the_account_budget(self):
        for text in ("服务器错误", "无法在服务器上执行操作 (7)", "未找到对手", "连接超时，请稍后再试",
                     "检测到并行存取行为", "另一台设备登录", "无法确认每日赛事入口", "加载中"):
            with self.subTest(text=text):
                self.assertFalse(account_conflict_from_ocr([dict(text=text, confidence=.99)])["detected"])
        self.assertTrue(account_conflict_from_ocr([
            dict(text="检测到并行存取行为", confidence=.96),
            dict(text="该账号从另一台设备上登录。", confidence=.98)])["detected"])

    def test_android_ladder_halts_without_restarting_and_desktop_has_only_one_attempt(self):
        android = Recovery(ladders(conflict="immediate"))
        self.assertEqual(android.plan("daily.condition", Fault.SESSION, 4, navigation_only=True,
                                      retry_safe=True).step, Step.HALT)
        desktop = Recovery(ladders(conflict="immediate"))
        self.assertEqual(desktop.plan("daily.condition", Fault.SESSION, 6).step, Step.RESTART)
        self.assertEqual(desktop.plan("daily.loot", Fault.SESSION, 7).step, Step.HALT)

    def test_caller_cannot_raise_the_immediate_limit(self):
        port = Mock()
        self.assertEqual(handle_account_conflict_reconnect(port, NS(), "immediate", attempt=2,
                                                          max_reconnects=5), (False, "account_conflict_retry_limit"))
        self.assertFalse(port.mock_calls)

    @unittest.skipUnless(os.environ.get("MA9_CONFLICT_REPLAY"), "private tablet recording")
    def test_real_two_frame_prompt_and_repeat_stop_with_no_second_input(self):
        import cv2
        import numpy as np
        from tools.replay_android_ocr import AndroidReplayOcr
        from ma9_agent.account_conflict import verified_conflict_close_target

        root = Path(__file__).resolve().parents[2]
        ocr = AndroidReplayOcr(root / "android/app/src/main/assets/ma9_bundle/ocr")
        shots, words = [], {}
        for i in range(4):
            file = Path(os.environ["MA9_CONFLICT_REPLAY"]) / f"s{i:04d}.png"
            frame = cv2.resize(cv2.imdecode(np.fromfile(file, np.uint8), 1), (1280, 802))
            rows = ocr(frame)
            self.assertEqual(account_conflict_from_ocr(rows)["detected"], i >= 2)
            point = verified_conflict_close_target(frame, rows)
            if i < 2:
                self.assertIsNone(point)
                continue
            self.assertLessEqual(abs(point[0]-1082) + abs(point[1]-287), 5)
            shots.append(frame)
            words[id(frame)] = rows
        taps = []
        frames = iter([*shots, shots[1]])
        port = NS(capture=lambda: next(frames), sleep=lambda _: None, stopping=lambda: False,
                  ocr=lambda frame, area: words[id(frame)], tap=lambda x,y: taps.append((x,y)) or True)
        ok, code = handle_account_conflict_reconnect(port, NS(bundle_root=root), "immediate")
        self.assertFalse(ok)
        self.assertEqual(code, "re_kicked_during_reconnect")
        self.assertEqual(len(taps), 1)
