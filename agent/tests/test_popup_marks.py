"""Offline ONNX checks against the unmodified default page registry."""
from pathlib import Path
import subprocess
import sys
from unittest import SkipTest, TestCase

from test_v026_track2_risk_overlay import (
    CATALOG, DEBUG, MODELS, ROOT, Effect, Gateway, Observer, Verdict, VirtualClock,
    cv2, np, read, review, word,
)
from ma9_agent.engine.evidence import Risk, assess_risk
from ma9_agent.engine.screen_risk import wrapped_trial_row
from ma9_agent.engine.gallery_navigation import can_scroll_gallery, gallery_blocked
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.popup_marks import activity_notice
from ma9_agent.viewport import to_height_720p
from tools.replay_android_ocr import AndroidReplayOcr


def _fixture(relative):
    local = DEBUG / relative
    if local.exists():
        return local
    # A plain copy may lack .git but still use the main checkout's models or venv.
    for cwd in (ROOT, MODELS, Path(sys.prefix)):
        try:
            common = subprocess.check_output(
                ["git", "rev-parse", "--git-common-dir"], cwd=cwd, text=True, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.CalledProcessError):
            continue
        path = (cwd / common.strip()).resolve().parent / "debug" / relative
        if path.exists():
            return path
    return local  # Only the test that reads a missing fixture should fail.


SAMPLE = _fixture("v026_dual_qa_20261229/v2_proactive_matrix_mumu/repro_samples/condition/boundary.png")
VETOES = ("¥", "￥6", "€", "£", "$", "50", "立即充值", "充值", "确认充值", "蓝币",
          "支付", "购买", "消费", "确认", "取消", "代币", "6元", "票券", "立即购买", "点券")


class DefaultReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.ocr = AndroidReplayOcr(MODELS)
        except ModuleNotFoundError as exc:
            if exc.name != "onnxruntime" or Path(sys.prefix).name.lower() == "myenv":
                raise
            raise SkipTest("optional ONNX Runtime unavailable") from exc

    def replay(self, path):
        frame, _ = to_height_720p(cv2.imdecode(np.fromfile(path, np.uint8), 1))
        return read(frame, self.ocr(frame))

    def test_single_token_reward_continue(self):
        from dataclasses import replace
        from ma9_agent.engine.mp_flow import MULTIPLAYER
        from ma9_agent.viewport import bind_capture

        path = _fixture("beta_group_feedback_20261229/Ori_89dd94aba6b7da7e70259ce8f4ca2e33.jpg")
        raw = cv2.imdecode(np.fromfile(path, np.uint8), 1)
        for source in (raw, cv2.resize(raw, (1584, 720))):
            canvas, layout = to_height_720p(source)
            frame = bind_capture(canvas, layout=replace(layout, safe_inset_left=71))
            clock, taps = VirtualClock(), []
            observer = Observer(lambda: frame, self.ocr, CATALOG, clock, lambda: False)
            gate = Gateway(observer, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
            seen = gate.look(force_ocr=True)
            self.assertEqual((seen.page, seen.raw.level, seen.risk.level), ("receipt", Risk.NOUN, Risk.CLEAR))
            self.assertEqual([r["text"] for r in seen.read.explained], ["蓝币"])
            self.assertEqual(list(seen.read.controls), ["继续"])
            action = MULTIPLAYER.states["settle"].on[seen.page](None, seen)
            self.assertEqual((action.control, action.effect), ("继续", Effect.CONTINUE))
            self.assertEqual(gate.press(action.control, action.effect).verdict, Verdict.SENT)
            (label,) = (w for w in seen.obs.evidence.words if w.text == "继续")
            self.assertEqual(taps, [label.point])
            x, y = label.point
            self.assertTrue(x > .8*frame.shape[1] and y > .8*frame.shape[0])

        def blocked(image, rows, case):
            bad = read(image, rows)
            self.assertNotEqual(review(bad, "继续", Effect.CONTINUE), Verdict.SENT, case)

        rows = seen.obs.rows
        for cue in (*VETOES, "¥6", "商店", "解锁", "特惠"):
            blocked(frame, (*rows, dict(word(cue, x//2, y//2), confidence=.05)), cue)
        for missing in (("恭喜！", "你获得了这些奖励"), ("38",)):
            blocked(frame, tuple(r for r in rows if r["text"] not in missing), missing)
        blocked(frame, (*rows, word("50", x-90, y)), "button price")
        for dx, color in ((-80, (245, 120, 20)), (-145, (245, 120, 20)), (70, (20, 190, 240))):
            priced = frame.copy()
            cv2.circle(priced, (x+dx, y), 10, color, -1)
            blocked(priced, (*rows, word("50", x+dx+22, y)), (dx, color))
            if dx != -145:
                blocked(priced, rows, (dx, color))

    def test_reward_amounts_cards_and_passive_overlays(self):
        path = _fixture("beta_group_feedback_20261229/Ori_89dd94aba6b7da7e70259ce8f4ca2e33.jpg")
        obs = self.replay(path).obs
        h, width = obs.frame.shape[:2]
        x, y = next(w.point for w in obs.evidence.words if w.text == "继续")
        base = [r for r in obs.rows if r["text"] not in {"蓝币", "38", "M9"}]

        def check(cards, overlay):
            rows = base + [overlay]
            for i, (title, value) in enumerate(cards):
                cx = round(width/2 + (i-(len(cards)-1)/2)*.42*h)
                rows += [word(title, cx+round(.13*h), round(.31*h)), word(value, cx, round(.69*h))]
            clock, taps = VirtualClock(), []
            observer = Observer(lambda: obs.frame, lambda _: rows, CATALOG, clock, lambda: False)
            gate = Gateway(observer, lambda a, b: taps.append((a, b)) or True, StartLedger(None, clock.wall))
            seen = gate.look(force_ocr=True)
            self.assertEqual((seen.page, seen.risk.level), ("receipt", Risk.CLEAR), (cards, overlay))
            self.assertEqual(len(seen.read.explained), sum(t == "蓝币" for t, _ in cards))
            self.assertEqual(gate.press("继续", Effect.CONTINUE).verdict, Verdict.SENT)
            self.assertEqual(taps, [(x, y)])

        amounts = ("38", "1000", "1,250")
        overlays = [word("M9", round(.04*width), round(pos*h)) for pos in (.08, .50, .88)]
        overlays.append(word("Hennessey VENOM GT已恢复1个燃料槽", width//2, round(.88*h), width//3))
        for overlay in overlays:
            for amount in amounts:
                check([("蓝币", amount)], overlay)
            check([("金币", "88,000"), ("蓝币", "1,250"), ("卡包", "×1")], overlay)
            check([("蓝币", amount) for amount in amounts], overlay)

    def test_server_three_with_fuel_toast(self):
        from types import SimpleNamespace
        from ma9_agent.engine.mp_flow import MULTIPLAYER

        path = _fixture("beta_group_feedback_20261229/Ori_b26d1e1301d8e07f8c1b9ffd67778976.jpg")
        frame, _ = to_height_720p(cv2.imdecode(np.fromfile(path, np.uint8), 1))
        clock, taps = VirtualClock(), []
        observer = Observer(lambda: frame, self.ocr, CATALOG, clock, lambda: False)
        gate = Gateway(observer, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
        interrupt = MULTIPLAYER.interrupts["server_error"]
        for _ in range(interrupt.frames):
            seen = gate.look(force_ocr=True)
            self.assertEqual((seen.page, seen.facts["code"], seen.risk.level), ("server_error", "server_3", Risk.CLEAR))
            self.assertTrue(seen.facts["dismissible"])
            self.assertEqual(list(seen.read.controls), ["X"])
        self.assertIn("已恢复1个燃料槽", seen.obs.text)
        action = interrupt.handle(SimpleNamespace(race=None), seen)
        self.assertEqual((action.control, action.effect), ("X", Effect.DISMISS))
        self.assertEqual(gate.press(action.control, action.effect).verdict, Verdict.SENT)
        (point,) = taps
        (glyph,) = (w for w in seen.obs.evidence.words if w.text == "X")
        self.assertLess(abs(point[0] - glyph.x), glyph.width / 2)
        self.assertLess(abs(point[1] - glyph.y), glyph.height / 2)

        for cue in ("该账号从另一台设备登录。", "确认购买", "¥6", "50蓝币"):
            bad = read(frame, (*seen.obs.rows, word(cue, frame.shape[1] // 2, 480, 240, 30)))
            self.assertNotEqual(bad.page, "server_error", cue)
            self.assertNotEqual(review(bad, "X"), Verdict.SENT, cue)
            if "登录" in cue:
                self.assertEqual(bad.page, "conflict")
                self.assertEqual(MULTIPLAYER.interrupts[bad.page].handle(None, bad).reason, "account_in_use")

    def test_notice(self):
        seen = self.replay(_fixture("upcoming_1231_events/notice_popup_1229.jpg"))
        self.assertEqual(seen.note, "conflict:notice,purchase")
        self.assertNotEqual(review(seen, "关闭"), Verdict.SENT)
        self.replay_rows = seen.obs.rows
        # The same dated announcement without the recharge section.
        seen = read(seen.obs.frame, tuple(r for r in seen.obs.rows if "充值" not in r["text"]))
        self.assertEqual((seen.page, seen.risk.level), ("notice", Risk.CLEAR))
        self.assertEqual(list(seen.read.controls), ["关闭"])
        obs, clock, taps = seen.obs, VirtualClock(), []
        observer = Observer(lambda: obs.frame, lambda _: list(obs.rows), CATALOG, clock, lambda: False)
        gate = Gateway(observer, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
        gate.look(force_ocr=True)
        self.assertEqual(gate.press("关闭", Effect.DISMISS).verdict, Verdict.SENT)
        self.assertEqual(taps, [(1152, 144)])
        self.assertIsNone(activity_notice(read(obs.frame, (*obs.rows, {"text": " "})).obs))
        self.assertIsNone(activity_notice(read(obs.frame, (*obs.rows, {"text": "详情"})).obs))
        for cue in VETOES:
            bad = read(obs.frame, (*self.replay_rows, dict(word(cue, 810, 660), confidence=.05)))
            self.assertIsNone(activity_notice(bad.obs), cue)
            self.assertNotEqual(review(bad, "关闭"), Verdict.SENT, cue)

    def test_purchase_controls_never_available(self):
        base = _fixture("review/y700-a/dual-0526")
        shop = "v02-integration/debug/v024/M16Shop.png"
        sibling = ROOT.parent / shop
        paths = [sibling if sibling.is_file() else _fixture("worktrees/" + shop),
                 ROOT / "captures/BXR氮气特效广告.png", ROOT / "captures/每日超能礼包广告.png",
                 _fixture("mumu-v02-20261227/sprint1600/gallery/nissan-packs.png"),
                 *(base / name for name in ("pc-ad-daily.png", "pc-canvas-ad.png", "pc-ad-after-check.png",
                                            "pc-league-offer-b-0550.png", "pad-ad-stop-0530.png"))]
        for path in paths:
            with self.subTest(path=path.name):
                seen = self.replay(path)
                self.assertIn("购买", seen.obs.text)
                self.assertIsNone(activity_notice(seen.obs))
                self.assertIn(seen.page, ("purchase", "conflict", "daily_hunt_hub"))
                self.assertGreaterEqual(seen.risk.level, Risk.OFFER)
                self.assertLessEqual(set(seen.read.controls), {"X", "返回", "主页"})
                self.assertIsNone(wrapped_trial_row(seen.obs.rows, seen.obs.frame))

    def test_wrapped_trial(self):
        seen = self.replay(SAMPLE)
        self.assertEqual((seen.page, seen.raw.level), ("daily_gallery", Risk.OFFER))
        row = wrapped_trial_row(seen.obs.rows, seen.obs.frame)
        self.assertEqual(assess_risk(seen.obs.rows, seen.obs.frame, explained=(row,)).level, Risk.CLEAR)
        self.assertFalse(gallery_blocked(seen))
        self.assertTrue(can_scroll_gallery(seen))
        self.assertEqual(seen.risk.level, Risk.CLEAR)
