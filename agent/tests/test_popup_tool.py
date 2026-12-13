"""Offline checks for the actual MFA popup entry and the Home boundary."""
import json
from types import SimpleNamespace
import unittest

import numpy as np
import cv2

from ma9_agent.popup_tool import run_popup_tool
from ma9_agent import common_popups as popups
from test_mp_runtime import ROOT, _FakeContext, _FakeController


def refill_fixture(label="补充油量", x=1020):
    data = (ROOT / "assets/resource/image/navigation/loop/server_close.png").read_bytes()
    cross = cv2.imdecode(np.frombuffer(data, np.uint8), 1)
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[163:163+cross.shape[0], x:x+cross.shape[1]] = cross
    words = [dict(text=label, confidence=.99, box=[510, 155, 240, 42]),
             dict(text="观看广告", confidence=.99, box=[670, 470, 190, 53])]
    return frame, words


class PopupToolTest(unittest.TestCase):
    def test_refill_only_observed_cross_not_a_button_or_fallback(self):
        for label in ("补充油量", "加速加油", "补充门票", "REFILL FUEL", "FAST FORWARD"):
            with self.subTest(label=label):
                page, words = refill_fixture(label, x=1120)
                ctrl = _FakeController()
                ctx = _FakeContext(ctrl)
                ctx.run_recognition = lambda k, _: SimpleNamespace(hit=k == "通用弹窗_已到主页")
                report = run_popup_tool(ctx, capture_fn=lambda _: np.zeros_like(page) if ctrl.actions else page,
                                        ocr_fn=lambda *_: [] if ctrl.actions else words, sleep=lambda _: None)
                self.assertTrue(report["success"], report)
                self.assertEqual(ctrl.actions, [("click", 1139, 183)])

    def test_refill_close_stays_fail_closed(self):
        for mode in ("missing", "solid", "double", "weak", "move", "stop", "stuck", "price",
                     "支付", "确定", "消耗蓝币", "点券", "购买", "异地登录", "取消", "header"):
            with self.subTest(mode=mode):
                page, words = refill_fixture()
                ctrl = _FakeController()
                ctx = _FakeContext(ctrl)
                if mode == "missing":
                    page[:] = 0
                elif mode == "solid":
                    page[163:204, 1020:1059] = (85, 0, 255)
                elif mode == "double":
                    page += refill_fixture(x=1120)[0]
                elif mode == "weak":
                    words[0]["confidence"] = .6
                elif mode == "header":
                    words[0]["box"][1] = 470
                elif mode not in ("move", "stop", "stuck", "price"):
                    words.append(dict(text=mode, confidence=.99))
                frames = iter([page, page, refill_fixture(x=1120)[0] if mode == "move" else page, page])
                reads = []
                def read(*_):
                    reads.append(1)
                    if len(reads) > 1:
                        if mode == "stop":
                            ctx.tasker.stopping = True
                        if mode == "price":
                            return words + [dict(text="￥6", confidence=.1)]
                    return words
                outcome = popups.dismiss_common_popups(
                    ctx, stop_on_spend=True, max_rounds=1, capture_fn=lambda _: next(frames),
                    ocr_fn=read, sleep=lambda _: None)
                self.assertEqual(outcome.handled_count, 0)
                self.assertEqual(ctrl.actions, [("click", 1039, 183)] if mode == "stuck" else [])

    def test_daily_offer_only_verified_cross_and_no_fallback(self):
        data = (ROOT / "captures/每日超能礼包广告.png").read_bytes()
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), 1)
        words = [dict(text=t, confidence=.99, box=b) for t, b in (
            ("每日超能礼包", [446, 140, 383, 63]), ("超值特惠 每日仅此一次！", [498, 215, 282, 27]),
            ("立即购买", [561, 562, 157, 45]))]
        det = popups.classify_common_popup(words, frame=frame)
        self.assertEqual(det.reason, popups.DAILY_AD_CHECK)
        self.assertIsNone(det.target)
        self.assertEqual(det.action, popups.PopupActionKind.ABORT_SAFE)
        no_x = frame.copy()
        no_x[99:138,1061:1100] = (0, 231, 255)
        for extra in ("支付", "蓝币", "购买", "点券", "￥6", "取消", "确认", "消耗"):
            modified = words + [dict(text=extra, confidence=.12, box=[10, 10, 50, 28])]
            self.assertNotEqual(popups.classify_common_popup(modified, frame=frame).reason,
                                popups.DAILY_AD_CHECK)
        self.assertNotEqual(popups.classify_common_popup(words, frame=no_x).reason, popups.DAILY_AD_CHECK)
        for mode in ("normal", "changed", "moved", "missing", "stop", "second_offer", "stuck"):
            with self.subTest(mode=mode):
                ctrl = _FakeController()
                ctx = _FakeContext(ctrl)
                box = [561, 562, 157, 45] if mode == "moved" else [1061, 99, 39, 39]
                ctx.run_recognition = lambda *_: SimpleNamespace(
                    hit=mode != "missing", best_result=SimpleNamespace(score=.98, box=box))
                images = iter([frame, frame, no_x if mode == "changed" else frame,
                               frame if mode == "stuck" else no_x])
                def read(*_):
                    if mode == "stop":
                        ctx.tasker.stopping = True
                    if mode == "second_offer":
                        return words + [dict(text="购买确认")]
                    return words
                outcome = popups.dismiss_common_popups(
                    ctx, stop_on_spend=True, max_rounds=1, capture_fn=lambda _: next(images),
                    ocr_fn=read, sleep=lambda _: None)
                self.assertEqual(ctrl.actions, [("click", 1080, 118)] if mode in ("normal", "stuck") else [])
                self.assertEqual(outcome.handled_count, int(mode == "normal"))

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
                return [dict(text="连接错误"), dict(text="重试", confidence=.99, box=[610,480,60,40])]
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
