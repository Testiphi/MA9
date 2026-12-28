"""MuMu ultrawide result geometry with the right-hand floating panel."""
from dataclasses import replace
from unittest import TestCase

import numpy as np

from test_loot_fast_path import SETTLE, reader, word
from ma9_agent.engine.gateway import Effect, Gateway
from ma9_agent.viewport import bind_capture, layout_of_frame


def frame(right=1600, *, dim=False):
    image = np.full((720, 1600, 3), 135, np.uint8)
    if dim:
        image[:55] = 40
    layout = replace(layout_of_frame(image), active_right=right)
    return bind_capture(image, layout=layout, overlay=(1502, 342, 1595, 428))


def score(timer="00:23:886"):
    return (word("比赛结果", 345, 69, 199), word("你的用时", 295, 138, 131),
            word(timer, 431, 143, 170), word("隐藏", 263, 613, 66), word("继续", 1273, 619, 68))


def ad(amount="12,600"):
    return (word("比赛奖励", 370, 69, 190), word("你的用时", 320, 139, 125),
            word("00:23:153", 448, 140, 166), word("总金币", 102, 458, 95),
            word("4,200", 150, 512, 167), word("立刻获得三倍", 647, 255, 230),
            word("X3", 637, 443, 120), word(amount, 865, 460, 156), word("观看广告", 1278, 464, 132))


class MuMuResultProbeTests(TestCase):
    def test_personal_timer_above_hide_control_is_valid_even_during_fade(self):
        for right, dim in ((1537, True), (1551, False), (1600, False)):
            with self.subTest(right=right):
                image = frame(right, dim=dim)
                image[580:680, 1090:1525] = (2, 252, 184)
                obs, full = reader(image, (*score(), word("你的用时00:", 295, 137, 187)))
                gate = Gateway(obs, self.fail, None)
                seen = gate.look()
                self.assertEqual((seen.page, obs.roi_ocr_calls, obs.full_ocr_calls), ("solo_result", 1, 0))
                self.assertTrue(gate.review("继续", Effect.CONTINUE).dispatched)
                self.assertEqual(seen.facts.get("race_time"), "00:23:886")
                full.assert_not_called()

    def test_untrusted_personal_time_unlit_exit_and_modal_recheck_full_frame(self):
        for mode in ("no-time", "zero-time", "other-player", "unlit", "purchase", "two-buttons"):
            with self.subTest(mode=mode):
                image = frame(1537, dim=True)
                if mode != "unlit":
                    image[580:680, 1090:1525] = (2, 252, 184)
                rows = score({"no-time": "未知", "zero-time": "00:00:000"}.get(mode, "00:23:886"))
                if mode == "other-player":
                    rows += (word("获胜者", 80, 60),)
                if mode == "purchase":
                    rows += (word("确认购买¥30", 685, 323),)
                if mode == "two-buttons":
                    rows += (word("是否花费", 688, 322),)
                    image[440:512, 400:665] = 255
                    image[440:512, 900:1200] = (5, 224, 153)
                obs, full = reader(image, rows)
                gate = Gateway(obs, self.fail, None)
                seen = gate.look()
                if mode in ("no-time", "zero-time", "other-player"):
                    self.assertEqual(seen.page, "solo_result")
                    full.assert_not_called()
                    continue
                full.assert_called_once_with(image)
                if mode in ("purchase", "two-buttons"):
                    self.assertFalse(gate.review("继续", Effect.CONTINUE).dispatched)

    def test_proven_triple_animation_defers_once_without_controls_or_credit(self):
        image = frame(dim=True)
        obs, full = reader(image, ad(), SETTLE.next_probes["rewards"])
        gate = Gateway(obs, self.fail, None)
        seen = gate.look()
        self.assertEqual((seen.page, seen.facts, seen.read.controls), ("triple_offer", {"fading": True}, {}))
        self.assertTrue(seen.read.provisional)
        self.assertEqual((obs.roi_ocr_calls, obs.full_ocr_calls), (1, 0))
        for label, effect in (("继续", Effect.CONTINUE), ("错失机会", Effect.DISMISS), ("观看广告", Effect.OPEN)):
            self.assertFalse(gate.press(label, effect).dispatched)
        gate.look()
        full.assert_called_once_with(image)

    def test_inconsistent_or_unsafe_multiplier_never_defers(self):
        image = frame(dim=True)
        for rows in (ad("13,600"), (*ad(), word("确认购买", 680, 337)), ad()[:-1]):
            with self.subTest(text=rows[-1]["text"]):
                obs, full = reader(image, rows, SETTLE.next_probes["rewards"])
                obs.look()
                full.assert_called_once_with(image)

    def test_decline_appears_on_next_capture_without_a_full_rescan(self):
        image, rows = frame(dim=True), list(ad())
        obs, full = reader(image, rows, SETTLE.next_probes["rewards"])
        taps = []
        gate = Gateway(obs, lambda x, y: taps.append((x, y)) or True, None)
        self.assertTrue(gate.look().read.provisional)
        # The capture provider recycles its buffer as the card finishes animating.
        image[576:688, 1100:1518] = 255
        rows.append(word("错失机会", 1278, 620, 122))
        ready = gate.look()
        self.assertEqual(set(ready.read.controls), {"错失机会"})
        self.assertTrue(gate.press("错失机会", Effect.DISMISS).dispatched)
        self.assertEqual(taps, [ready.read.controls["错失机会"].point])
        self.assertEqual(obs.roi_ocr_calls, 2)
        full.assert_not_called()
