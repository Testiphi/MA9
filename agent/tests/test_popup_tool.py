"""Offline checks for the actual MFA popup entry and the Home boundary."""
import json
from types import SimpleNamespace
import unittest

import numpy as np
import cv2

from ma9_agent.popup_tool import run_popup_tool
from test_mp_runtime import ROOT, _FakeContext, _FakeController


class PopupToolTest(unittest.TestCase):
    def test_pipeline_ends_in_guarded_agent(self):
        path = ROOT / "assets/resource/pipeline/language_switch.json"
        entry = json.loads(path.read_bytes())["通用弹窗_入口"]
        self.assertEqual(entry["custom_action"], "ma9_popup_dismiss_safe")
        self.assertTrue(entry["custom_action_param"]["return_home"])
        self.assertEqual(entry["next"], [])

    def simulate(self, mode, page=None):
        if page is None:
            page = np.zeros((720,1280,3), np.uint8)
        ctrl = _FakeController()
        ctx = _FakeContext(ctrl)
        self.actions = ctrl.actions
        reads = 0

        def recognize(key, image):
            name = "已到主页" if ctrl.actions else "逐级返回" if mode == "back" else "车库外观领取"
            return SimpleNamespace(hit=key == "通用弹窗_" + name)

        def ocr(*args):
            nonlocal reads
            reads += 1
            if ctrl.actions:
                return []
            if mode == "stop":
                ctx.tasker.stopping = True
            if mode == "network":
                return [dict(text="连接错误"), dict(text="重试",box=[610,480,60,40])]
            if mode == "login":
                return [dict(text="异地登录")]
            if mode == "race":
                return [dict(text="正在等待其他玩家")]
            if mode == "search":
                return [dict(text="正在搜"), dict(text="索其他玩家和地点")]
            if mode == "back" or mode == "missing":
                return []
            if mode == "changed" and reads > 1:
                return [dict(text="支付")]
            return [dict(text="立即领取",confidence=.99,box=[880,547,170,48])]

        ctx.run_recognition = recognize
        return run_popup_tool(ctx, capture_fn=lambda _:page, ocr_fn=ocr, sleep=lambda _:None)

    def test_only_verified_home_is_success(self):
        for mode, point in (("claim",(965,571)),("back",(40,30)),("network",(640,500))):
            with self.subTest(mode=mode):
                self.assertEqual(self.simulate(mode)["reason"], "home")
                self.assertEqual(self.actions,[("click",*point)])

    def test_never_claim_or_go_back_through_interrupt(self):
        for mode in ("changed","missing","stop","race","search","login"):
            with self.subTest(mode=mode):
                self.assertFalse(self.simulate(mode)["success"])
                self.assertFalse(self.actions)

    def test_match_without_ocr_never_backs_out(self):
        for name in ("多人游戏_匹配中", "多人游戏_赛道加载_神山垭口_坠落"):
            with self.subTest(name=name):
                data = (ROOT / "captures" / (name + ".png")).read_bytes()
                page = cv2.imdecode(np.frombuffer(data, np.uint8), 1)
                self.assertEqual(self.simulate("back", page)["reason"], "race_in_progress")
                self.assertFalse(self.actions)
