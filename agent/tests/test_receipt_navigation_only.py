"""An overflow reward can be closed even when no amount is safe to credit."""
from dataclasses import replace
from pathlib import Path
import os
import unittest

import numpy as np

from ma9_agent.engine.common_pages import receipt
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import bind_capture, capture_canvas


ROOT = Path(__file__).resolve().parents[2]
CATALOG = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
BALL = (1502, 342, 1595, 428)


def row(label, x, y, width=60, height=26):
    return dict(text=label, confidence=.98, box=[x, y, width, height])


def overflow(caption="交易价格：", *, overlay=BALL, mark="MS", title="你获得了这些奖励"):
    frame = np.full((720, 1600, 3), (42, 25, 12), np.uint8)
    frame[525:555, :107] = (69, 0, 250)
    frame[597:690, 1328:1556] = 250
    rows = (row(title, 693, 85, 214, 34), row("图纸", 133, 177), row("金币", 464, 176),
            row("蓝币", 825, 177), row("88,000", 348, 462, 113), row("28", 734, 463),
            row(caption, 0, 524, 103, 33), row("40", 19, 553), row(mark, 1521, 364),
            row("继续", 1402, 621, 79, 45))
    return Observation(1, .1, bind_capture(frame, overlay=overlay), rows)


def verdict(obs):
    seen = CATALOG.read(obs)
    gate = Gateway(None, None, None)
    gate.tracker.push(seen)
    return seen, gate.review("继续", Effect.CONTINUE).verdict


def replay_overflow(path):
    """Run the Android models locally. Change only the left-clipped caption between observations."""
    import cv2
    from tools.replay_android_ocr import AndroidReplayOcr

    ocr = AndroidReplayOcr(ROOT / "android/app/src/main/assets/ma9_bundle/ocr")
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))
    bind_capture(frame, overlay=BALL)
    rows = tuple(ocr(frame, exclude=BALL))
    yield "original", Observation(1, .1, frame, rows)
    for label in ("交易价格", "易价格:", "价格:", "价格"):
        clipped = tuple(dict(r, text=label) if "交易价格" in r["text"] else r for r in rows)
        yield label, Observation(1, .1, frame, clipped)


class ReceiptNavigationTests(unittest.TestCase):
    @unittest.skipUnless(os.getenv("MA9_MUMU_RECEIPT"), "local MuMu frame not set")
    def test_android_ocr_does_not_need_to_establish_a_payout(self):
        for caption, obs in replay_overflow(os.environ["MA9_MUMU_RECEIPT"]):
            with self.subTest(caption=caption):
                seen, status = verdict(obs)
                self.assertEqual((seen.page, status), ("receipt", Verdict.SENT))
                self.assertEqual(set(seen.read.controls), {"继续"})
                self.assertFalse(seen.facts)

    def test_nonoverlapping_switch_or_empty_card_label_keeps_only_continue(self):
        for mark in ("MS", "M8", "9", "M", "", "M9"):
            obs = overflow(mark=mark)
            seen, status = verdict(obs)
            self.assertEqual((seen.page, status), ("receipt", Verdict.SENT), mark)
            self.assertEqual(seen.read.controls["继续"].point, (1442, 644))
            self.assertEqual(seen.read.explained, ())
            self.assertEqual(seen.raw.level, Risk.NOUN)
            self.assertFalse(seen.facts)

    def test_clipped_pink_caption_only_allows_navigation_not_credit(self):
        for caption in ("交易价格", "易价格:", "价格:", "价格", ""):
            obs = overflow(caption)
            seen, status = verdict(obs)
            self.assertEqual((seen.page, status), ("receipt", Verdict.SENT), caption)
            self.assertEqual(set(seen.read.controls), {"继续"}, caption)
            self.assertEqual((seen.facts, seen.read.explained), ({}, ()))
            if caption:
                obs = replace(obs, frame=bind_capture(obs.frame.copy(), overlay=BALL))
                obs.frame[525:555, :107] = 20
                self.assertFalse(receipt(obs, ROOT, self.fail).controls)
                self.assertIsNot(verdict(obs)[1], Verdict.SENT)

    def test_menu_dispute_incomplete_frame_or_hidden_button_never_gets_a_control(self):
        base = overflow()
        for bad in (overflow(overlay=(1325, 599, 1420, 680)), overflow(title="恭喜"),
                    replace(base, complete=False), replace(base, ocr_reused=True), replace(base, reused_from=1)):
            self.assertFalse(receipt(bad, ROOT).controls)
        for cue, x, y in (("确认购买", 670, 330), ("50蓝币", 666, 418), ("支付", 135, 299),
                          ("使用蓝币", 470, 327), ("蓝币", 1490, 640), ("6", 1358, 633), ("¥6", 512, 326),
                          ("价格", 472, 443), ("取消", 476, 444), ("继续", 230, 636)):
            bad = replace(base, rows=(*base.rows, row(cue, x, y)))
            self.assertIsNot(verdict(bad)[1], Verdict.SENT, cue)

    def test_missing_card_fields_never_turn_a_token_action_into_a_reward(self):
        obs = overflow()
        rows = tuple(r for r in obs.rows if r["text"] not in ("图纸", "金币", "88,000", "交易价格："))
        for action in ("50蓝币", "蓝币:50", "补充蓝币", "使用蓝币", "蓝币购买", "支付金额"):
            bad = replace(obs, rows=(*rows, row(action, 666, 418)))
            self.assertIsNot(verdict(bad)[1], Verdict.SENT, action)

    def test_unread_blue_token_or_second_button_never_authorizes_continue(self):
        for color in (255, (48, 209, 100), (237, 126, 0)):
            obs = overflow()
            obs.frame[610:680, 170:455] = color
            self.assertFalse(receipt(obs, ROOT).controls)
        obs = overflow()
        obs.frame[616:658, 1490:1520] = (237, 125, 3)
        self.assertFalse(receipt(obs, ROOT).controls)
        obs = overflow()
        obs.frame[450:520, 370:644] = 250
        obs.frame[450:520, 950:1224] = (22, 230, 174)
        self.assertFalse(receipt(obs, ROOT).controls)
