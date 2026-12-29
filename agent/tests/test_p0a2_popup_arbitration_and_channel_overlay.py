"""Offline semantic mutations. No live account or input transport is used."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import SkipTest, TestCase
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent.account_conflict import account_conflict_from_ocr, verified_conflict_close_target, handle_account_conflict_reconnect
from ma9_agent.engine.channel_login_overlay import ChannelReconnect, channel_login
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.mp_flow import MULTIPLAYER
from ma9_agent.viewport import to_height_720p
from popup_fixtures import paint_close
from test_popup_marks import MODELS, ROOT, VETOES, _fixture
from test_v026_track2_risk_overlay import read, review, word, Verdict
from tools.replay_android_ocr import AndroidReplayOcr


def split(text, cut, x, y):
    return [word(part, x+len(part)*8, y+i*28, len(part)*16, 24)
            for i, part in enumerate((text[:cut], text[cut:])) if part]


def panel(checked=False, cut=6, action="登录"):
    f = np.full((720, 1280, 3), 30, np.uint8)
    cv2.rectangle(f, (340, 488), (364, 512), (245, 245, 245), 2)
    if checked:
        cv2.polylines(f, [np.int32([[344, 500], [350, 506], [361, 493]])], False, (255, 255, 255), 2)
    f[350:410, 480:800] = 220
    text = "我已阅读并同意用户协议及隐私政策"
    return f, [word("灵犀互娱", 640, 260), word(action, 640, 380), *split(text, cut, 380, 500)]


def modal():
    f = np.full((720, 1280, 3), 24, np.uint8)
    paint_close(f, 1082, 246, size=64)
    return f


class Arbitration(TestCase):
    def test_notice_title_requires_a_verified_body_before_any_action(self):
        frame = modal()
        for title in ("提示", "系统提示"):
            header = word(title, 268, 245)
            idle = [header, word("您已长时间挂机，是否继续游玩？", 640, 350, 420)]
            for label in ("继续游戏", "继续游玩"):
                button = word(label, 640, 510, 150, 44)
                seen = read(frame, [*idle, button])
                self.assertEqual((seen.page, seen.facts.get("kind")), ("notice", "continue_playing"))
                self.assertEqual(list(seen.read.controls), ["关闭"])
                self.assertEqual(seen.read.controls["关闭"].label, label)
                self.assertEqual(review(seen, "关闭"), Verdict.SENT)
                wrapped = read(frame, [header, *split("是否继续游玩", 2, 540, 340), button])
                self.assertEqual(review(wrapped, "关闭"), Verdict.SENT)
                self.assertFalse(read(frame, [header, button]).read.controls)
                for cue in ("价格", "¥6", "50蓝币", "充值", "礼包"):
                    bad = read(frame, [*idle, dict(word(cue, 620, 405), confidence=.05), button])
                    self.assertNotEqual(review(bad, "关闭"), Verdict.SENT, cue)

            for body, label, kind in (("确定退出游戏？", "再玩一会", "exit_confirm_stay"),
                                      ("目前没有更多可获得奖励", "仍然挑战", "no_more_rewards")):
                prompt = read(frame, [header, word(body, 640, 350, 350), word(label, 640, 510, 160)])
                self.assertEqual((prompt.page, prompt.facts.get("kind")), ("notice", kind))

            conflict = read(frame, [header, *split("该账号从另一台设备登录", 6, 480, 350)])
            self.assertEqual(conflict.page, "conflict")
            self.assertFalse(conflict.read.controls)
            network = read(frame, [header, *split("网络波动", 2, 480, 350)])
            self.assertEqual(network.facts.get("kind"), "network")
            self.assertEqual([c.label for c in network.read.controls.values()], ["X"])
            self.assertEqual(review(network, "关闭"), Verdict.SENT)
            self.assertFalse(read(frame, [header, word("请稍候", 640, 360)]).read.controls)

    def test_identical_dialogs_arbitrated_by_body(self):
        f = modal()
        for body, expected in (("该账号从另一台设备登录", "conflict"), ("网络波动", "notice"),
                               ("连接超时", "notice"), ("无法在服务器上执行操作(3)", "server_error")):
            for i in range(1, len(body)):
                rows = [word("系统提示", 268, 245), *split(body, i, 480, 350)]
                rows.insert(2, word("M9", 40, round(f.shape[0]*(.08, .5, .88)[i % 3])))
                rows.append(word("Hennessey VENOM GT已恢复1个燃料槽", 630, 640, 390))
                seen = read(f, rows)
                self.assertEqual(seen.page, expected, (body, i, seen.note))
                if expected == "conflict":
                    self.assertTrue(account_conflict_from_ocr(rows)["detected"])
                    self.assertIsNone(verified_conflict_close_target(f, rows))
                    self.assertFalse(seen.read.controls)
                    self.assertEqual(MULTIPLAYER.interrupts[expected].handle(None, seen).reason, "account_in_use")
                else:
                    (key, ) = seen.read.controls
                    self.assertEqual(review(seen, key), Verdict.SENT)
                    self.assertEqual(seen.read.controls[key].label, "X")

    def test_ambiguous_or_priced_body_is_not_closed(self):
        for body in ("", "请稍候", "网络异常充值", "登录已过期", "网络错误支付", "网络波动¥6"):
            s = read(modal(), [word("系统提示", 260, 244), word(body, 640, 380)])
            self.assertFalse(s.read.controls, (body, s.page))
        for extra in ("账号冲突", "其他设备登录", "异地登录", "被顶号"):
            s = read(modal(), [word("服务器错误", 260, 244), word("网络波动", 610, 350), word(extra, 610, 380)])
            self.assertEqual(s.page, "conflict")
            self.assertFalse(s.read.controls)

    def test_agreement_wrap_checkbox_and_stable_identity(self):
        for i in range(1, len("我已阅读并同意用户协议及隐私政策")):
            for checked in (False, True):
                action = "登录" if i % 2 else "进入游戏"
                f, rows = panel(checked, i, action)
                rows += [word("M9", 42, round(f.shape[0]*(.08, .5, .88)[i % 3])),
                         word("Hennessey VENOM GT已恢复1个燃料槽", 625, 640, 390)]
                seen = read(f, rows)
                self.assertEqual(seen.page, "notice", seen.note)
                expected = action if checked else "同意协议"
                self.assertEqual(list(seen.read.controls), [expected], (checked, i))
                self.assertEqual(seen.read.controls[expected].point, (640, 380) if checked else (352, 500))
                run = SimpleNamespace(last_press=None)
                request = MULTIPLAYER.interrupts["notice"].handle(run, seen)
                self.assertEqual(request.reason, "channel_reconnect_required")
                flow, taps = ChannelReconnect(), []
                port = SimpleNamespace(tap=lambda x, y: taps.append((x, y)) or True, stopping=lambda: False)
                flow.observe(port, f, rows)
                self.assertFalse(taps)
                flow.observe(port, f, rows)
                self.assertEqual(taps, [seen.read.controls[expected].point])
                self.assertTrue(seen.read.prefer_full_ocr)
                self.assertFalse(channel_login(replace(seen.obs, complete=False)).controls)
                self.assertFalse(channel_login(replace(seen.obs, ocr_reused=True)).controls)

    def test_purchase_cues_and_multicard_fake_logins(self):
        for checked in (False, True):
            f, rows = panel(checked)
            for cue in (*VETOES, "38", "1000", "1,250", "特惠礼包", "充值", "支付密码"):
                bad = read(f, rows + [dict(word(cue, 910, 425), confidence=.03)])
                self.assertFalse(bad.read.controls, (cue, bad.page))
            for cue in ("充值", "礼包", "付款", "支付", "蓝币", "代币"):
                self.assertFalse(read(f, rows + split(cue, 1, 880, 210)).read.controls, cue)
            cards = [word(t, 180+i*350, 180) for i, t in enumerate(("金币", "蓝币", "卡包"))]
            self.assertFalse(read(f, rows + cards).read.controls)
            f[480:520, 320:370] = 30
            self.assertFalse(read(f, rows).read.controls)

    def test_reconnect_needs_two_fresh_frames_for_each_step_and_never_repeats(self):
        taps = []
        port = SimpleNamespace(tap=lambda x, y: taps.append((x, y)) or True, stopping=lambda: False)
        flow = ChannelReconnect()
        for state, expected in ((False, []), (False, [(352, 500)]), (False, [(352, 500)]),
                                (True, [(352, 500)]), (True, [(352, 500), (640, 380)]),
                                (True, [(352, 500), (640, 380)])):
            self.assertEqual(flow.observe(port, *panel(state)), "wait")
            self.assertEqual(taps, expected)
        for cue in ("确认支付", "充值", "另一台设备登录", "礼包", "1,250"):
            flow, taps = ChannelReconnect(), []
            f, rows = panel(True)
            flow.observe(port, f, rows)
            self.assertEqual(flow.observe(port, f, rows+[word(cue, 880, 335)]), "channel_unverified")
            self.assertFalse(taps)
        f[355:370, 510:530] = (235, 102, 15)
        self.assertFalse(channel_login(Observation(0, 0., f, tuple(rows))).controls)

    def test_blueprint_and_ad_never_expose_poster_actions(self):
        for title in ("图纸获取途径", "获取图纸", "灵犀互娱开屏广告"):
            rows = [word(title, 265, 245), word("卡包", 410, 380), word("商城", 820, 380)]
            seen = read(modal(), rows)
            self.assertEqual(seen.page, "purchase", seen.note)
            self.assertEqual(list(seen.read.controls), ["X"])
            self.assertEqual(review(seen, "X"), Verdict.SENT)
            for name in ("卡包", "商城", "立即购买"):
                self.assertNotEqual(review(seen, name), Verdict.SENT)
            self.assertFalse(read(np.full_like(modal(), 24), rows).read.controls)
            self.assertFalse(read(modal(), rows + [word("确认支付", 700, 420)]).read.controls)
        for label in ("关闭", "跳过"):
            f = np.full_like(modal(), 24)
            f[60:110, 1030:1190] = 220
            rows = [word("九游推广", 250, 170), word(label, 1110, 85)]
            self.assertEqual(review(read(f, rows), "X"), Verdict.SENT)
            self.assertFalse(read(f, [rows[0], word(label, 650, 420)]).read.controls)

    def test_account_reentry_channel_then_second_conflict_stops(self):
        first = modal(), [word("检测到并行存取行为", 290, 245), word("该账号从另一台设备登录", 640, 390)]
        sequence = iter([first, first, panel(), panel(), panel(True), panel(True), first])
        taps = []
        def capture():
            frame, port.rows = next(sequence)
            return frame
        port = SimpleNamespace(capture=capture, sleep=lambda _: None, stopping=lambda: False,
                               ocr=lambda *_: port.rows, tap=lambda x,y: taps.append((x,y)) or True)
        self.assertEqual(handle_account_conflict_reconnect(port, None, "stop")[1], "account_conflict_stopped")
        self.assertFalse(taps)
        self.assertEqual(handle_account_conflict_reconnect(port, None, "immediate")[1], "re_kicked_during_reconnect")
        self.assertEqual(len(taps), 3)
        self.assertEqual(taps[1:], [(352, 500), (640, 380)])


class RecordedOverlay(TestCase):
    def test_real_sdk_and_server(self):
        try:
            ocr = AndroidReplayOcr(MODELS)
        except ModuleNotFoundError as exc:
            if exc.name != "onnxruntime":
                raise
            raise SkipTest("optional ONNX Runtime unavailable") from exc
        sdk = _fixture("qa-v025-112-20261229/y700/33_huawei_launched.png")
        for path, page in ((sdk, "purchase"), (ROOT/"captures/多人游戏_服务器错误.png", "server_error")):
            frame, _ = to_height_720p(cv2.imdecode(np.fromfile(path, np.uint8), 1))
            seen = read(frame, ocr(frame))
            self.assertEqual(seen.page, page, (path.name, seen.note))
            self.assertEqual(list(seen.read.controls), ["X"])
            self.assertEqual(review(seen, "X"), Verdict.SENT)
        from test_popup_marks import DefaultReplay

        purchases = DefaultReplay("test_purchase_controls_never_available")
        purchases.ocr = ocr
        replay = purchases.replay
        def check(path):
            seen = replay(path)
            self.assertIsNone(channel_login(seen.obs), path.name)
            for name in ("同意协议", "登录", "进入游戏", "立即购买"):
                self.assertNotEqual(review(seen, name), Verdict.SENT)
            return seen
        with patch.object(purchases, "replay", side_effect=check) as images:
            purchases.test_purchase_controls_never_available()
            self.assertEqual(images.call_count, 9)
