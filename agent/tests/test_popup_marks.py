"""Offline ONNX checks against the unmodified default page registry."""
from unittest import TestCase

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

SAMPLE = DEBUG / "v026_dual_qa_20261229/v2_proactive_matrix_mumu/repro_samples/condition/boundary.png"
VETOES = ("¥", "￥6", "€", "£", "$", "50", "立即充值", "充值", "确认充值", "蓝币",
          "支付", "购买", "消费", "确认", "取消", "代币", "6元", "票券", "立即购买", "点券")


class DefaultReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = AndroidReplayOcr(MODELS)

    def replay(self, path):
        frame, _ = to_height_720p(cv2.imdecode(np.fromfile(path, np.uint8), 1))
        return read(frame, self.ocr(frame))

    def test_notice(self):
        seen = self.replay(DEBUG / "upcoming_1231_events/notice_popup_1229.jpg")
        self.assertEqual((seen.page, seen.raw.level, seen.risk.level), ("notice", Risk.OFFER, Risk.CLEAR))
        self.assertEqual(list(seen.read.controls), ["关闭"])
        obs, clock, taps = seen.obs, VirtualClock(), []
        observer = Observer(lambda: obs.frame, lambda _: list(obs.rows), CATALOG, clock, lambda: False)
        gate = Gateway(observer, lambda x, y: taps.append((x, y)) or True, StartLedger(None, clock.wall))
        gate.look(force_ocr=True)
        self.assertEqual(gate.press("关闭", Effect.DISMISS).verdict, Verdict.SENT)
        self.assertEqual(taps, [(1152, 144)])
        for cue in VETOES:
            bad = read(obs.frame, (*obs.rows, dict(word(cue, 810, 660), confidence=.05)))
            self.assertIsNone(activity_notice(bad.obs), cue)
            self.assertNotEqual(review(bad, "关闭"), Verdict.SENT, cue)

    def test_purchase_controls_never_available(self):
        base = DEBUG / "review/y700-a/dual-0526"
        paths = [ROOT.parent / "v02-integration/debug/v024/M16Shop.png", ROOT / "captures/BXR氮气特效广告.png",
                 ROOT / "captures/每日超能礼包广告.png", DEBUG / "mumu-v02-20261227/sprint1600/gallery/nissan-packs.png",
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
