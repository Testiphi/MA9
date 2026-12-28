"""P0-3.2 yellow 自动领取 -> reward card flip -> continue -> same-event green 比赛 chain tests."""
from __future__ import annotations

import os
from pathlib import Path
import unittest
from unittest import mock

import cv2
import numpy as np

from engine_kit import Rig, Screen, spec
from test_engine_pages import CATALOG, ROOT
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.common_pages import reveal
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.loot_flow import LootJob
from ma9_agent.engine.loot_pages import loot_hub
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.recovery import Fault
from ma9_agent.viewport import bind_capture, layout_of_frame, try_to_height_720p


def _hub_frame(*, yellow=True, green=False):
    frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
    frame[:48, :58] = 255
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y + 4, x:x + 4] = 0
    if yellow:
        frame[626:696, 975:1225] = (30, 210, 245)
    elif green:
        frame[626:696, 975:1225] = (40, 225, 125)
    return frame


class LootAutoClaimChainTests(unittest.TestCase):
    def _loot_specs(self):
        cat = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        return tuple(spec(name, modal=pg.modal, hazard=pg.hazard) for name, pg in cat.pages.items())

    def test_full_auto_claim_flip_multi_receipt_toast_and_green_play_chain(self):
        stages = [
            Screen("loot_hub", dict(blue_tokens=42066, coins=28640594, auto_claim=True, ready=False),
                   buttons=("自动领取",)),
            Screen("reveal", {}, buttons=("点击任意位置跳过#跳过",)),
            Screen("receipt", {}, buttons=("继续",)),
            Screen("receipt", {}, buttons=("继续",)),
            # Transient red-coin trade toast on return to the same event reads as menu; must wait, NOT press 返回!
            Screen("menu", dict(blue_tokens=42066, coins=28640594), buttons=("返回",)),
            Screen("loot_hub", dict(blue_tokens=42066, coins=28640594, auto_claim=False, ready=True),
                   buttons=("比赛#选车",)),
            Screen("loot_garage", dict(blue_tokens=42066, coins=28640594), buttons=("返回",)),
        ]
        state = {"idx": 0, "menu_polls": 0}
        taps = []

        def current():
            if state["idx"] == 4:
                state["menu_polls"] += 1
                if state["menu_polls"] >= 4:
                    state["idx"] = 5
            return stages[state["idx"]]

        rig = Rig(self._loot_specs(), current)
        self.addCleanup(rig.close)

        def on_tap(_x, _y):
            taps.append(rig.taps[-1])
            state["idx"] += 1
            return True

        rig.tap = on_tap

        class _Port:
            def seek_gallery(self): return False
            def choose(self, _run): return PickerResult(PickerStatus.EMPTY, reason="entered_same_event_garage")
            def drive(self, _entered, *, joining): raise AssertionError("must not drive")

        outcome = LootJob(rig.gateway, rig.clock, _Port(), preview=True, journal=rig.journal).run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "empty"))
        self.assertEqual(outcome.facts.get("reason"), "entered_same_event_garage")
        self.assertEqual(taps, ["自动领取", "点击任意位置跳过#跳过", "继续", "继续", "比赛#选车"])
        self.assertEqual(taps.count("自动领取"), 1)
        self.assertNotIn("返回", taps)

    def test_auto_claim_never_double_clicks_when_stuck_or_not_cleared(self):
        # Case A: Reward seen, returned to loot_hub, but yellow 自动领取 never cleared -> 1 tap only, fail safely
        stage_a = {"idx": 0}
        taps_a = []
        screens_a = [
            Screen("loot_hub", dict(blue_tokens=100, coins=5000, auto_claim=True, ready=False), buttons=("自动领取",)),
            Screen("receipt", {}, buttons=("继续",)),
            Screen("loot_hub", dict(blue_tokens=100, coins=5000, auto_claim=True, ready=False), buttons=("自动领取",)),
        ]
        rig_a = Rig(self._loot_specs(), lambda: screens_a[stage_a["idx"]])
        self.addCleanup(rig_a.close)

        def tap_a(_x, _y):
            taps_a.append(rig_a.taps[-1])
            stage_a["idx"] = min(stage_a["idx"] + 1, len(screens_a) - 1)
            return True

        rig_a.tap = tap_a

        class _Port:
            def seek_gallery(self): return False
            def choose(self, _run): raise AssertionError("must not choose")
            def drive(self, _entered, *, joining): raise AssertionError("must not drive")

        out_a = LootJob(rig_a.gateway, rig_a.clock, _Port(), preview=True, journal=rig_a.journal).run()
        self.assertEqual((out_a.kind, out_a.result), ("failed", "loot_auto_claim_not_cleared"))
        self.assertEqual(taps_a, ["自动领取", "继续"])

        # Case B: Yellow 自动领取 tapped, hub never transitions -> one retry, then transient failure
        taps_b = []
        rig_b = Rig(self._loot_specs(), lambda: screens_a[0])
        self.addCleanup(rig_b.close)
        rig_b.tap = lambda _x, _y: (taps_b.append(rig_b.taps[-1]), True)[1]
        out_b = LootJob(rig_b.gateway, rig_b.clock, _Port(), preview=True, journal=rig_b.journal).run()
        self.assertEqual((out_b.kind, out_b.result), ("failed", "loot_auto_claim_no_progress"))
        self.assertEqual(out_b.fault, Fault.TRANSIENT)
        self.assertEqual(taps_b, ["自动领取", "自动领取"])

    def test_swallowed_claim_retries_once_and_reaches_garage(self):
        wallet = dict(blue_tokens=100, coins=5000)
        stages = [
            Screen("loot_hub", dict(wallet, auto_claim=True, ready=False), buttons=("自动领取",)),
            Screen("reveal", {}, buttons=("点击任意位置跳过#跳过",)),
            Screen("receipt", {}, buttons=("继续",)),
            Screen("loot_hub", dict(wallet, auto_claim=False, ready=True), buttons=("比赛#选车",)),
            Screen("loot_garage", wallet, buttons=("返回",)),
        ]
        times = []
        rig = Rig(self._loot_specs(), lambda: stages[max(0, len(times)-1)])
        self.addCleanup(rig.close)

        def tap(_x, _y):
            times.append(rig.clock.monotonic())
            return True

        rig.tap = tap
        port = mock.Mock()
        port.choose.return_value = PickerResult(PickerStatus.EMPTY, reason="entered_same_event_garage")
        outcome = LootJob(rig.gateway, rig.clock, port, preview=True, journal=rig.journal).run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "empty"))
        self.assertEqual(outcome.facts["reason"], "entered_same_event_garage")
        self.assertEqual(rig.taps, ["自动领取", "自动领取", "点击任意位置跳过#跳过", "继续", "比赛#选车"])
        self.assertGreaterEqual(times[1] - times[0], 5.)
        port.choose.assert_called_once()

    def test_loot_hub_and_reveal_reject_paid_overlay_and_gold_play_misread(self):
        rows = (
            {"text": "每日车辆战利品", "confidence": 0.99, "box": [68, 112, 220, 36]},
            {"text": "俱乐部奖励", "confidence": 0.99, "box": [830, 188, 120, 30]},
            {"text": "42,066+", "confidence": 0.99, "box": [685, 16, 110, 26]},
            {"text": "28,640,594+", "confidence": 0.99, "box": [845, 16, 140, 26]},
            {"text": "自动领取", "confidence": 0.99, "box": [1045, 646, 110, 32]},
        )
        # 1) Covered by floating overlay -> 自动领取 refused
        covered = _hub_frame(yellow=True)
        bind_capture(covered, layout=layout_of_frame(covered), overlay=(1020, 620, 1180, 700))
        self.assertNotIn("自动领取", loot_hub(Observation(1, 0.0, covered, rows), root=None).controls)

        # 2) Forbidden purchase visual -> 自动领取 refused
        with mock.patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True):
            self.assertNotIn("自动领取", loot_hub(Observation(2, 0.2, _hub_frame(yellow=True), rows), root=None).controls)

        # 3) Gold button misread as '比赛' -> rejected (cannot mistake yellow 自动领取 for green 比赛)
        gold_play_rows = (*rows[:-1], {"text": "比赛", "confidence": 0.99, "box": [1065, 646, 70, 32]})
        pr_gold = loot_hub(Observation(3, 0.4, _hub_frame(yellow=True), gold_play_rows), root=None)
        self.assertNotIn("选车", pr_gold.controls)
        # Green button with '比赛' -> accepted
        pr_green = loot_hub(Observation(4, 0.6, _hub_frame(yellow=False, green=True), gold_play_rows), root=None)
        self.assertIn("选车", pr_green.controls)

        # 4) Reveal skip accepts clean prompt, rejects spend/confirm/selection cues
        dark = np.full((720, 1280, 3), 24, dtype=np.uint8)
        skip_row = {"text": "点击任意位置跳过", "confidence": 0.99, "box": [528, 649, 224, 35]}
        ok_rev = reveal(Observation(5, 0.8, dark, (skip_row,)))
        self.assertIsNotNone(ok_rev)
        self.assertIn("跳过", ok_rev.controls)
        for bad in ("购买", "50蓝币", "¥6", "选择", "确认", "开包"):
            bad_rev = reveal(Observation(6, 1.0, dark, (skip_row, {"text": bad, "confidence": 0.95, "box": [560, 300, 100, 30]})))
            self.assertIsNotNone(bad_rev)
            self.assertNotIn("跳过", bad_rev.controls, bad)

    @unittest.skipUnless(os.environ.get("MA9_REVEAL_SAMPLE"), "private P0-1-M5/s0043.png reveal capture")
    def test_real_reveal_capture_exposes_safe_skip_control(self):
        from tools.replay_android_ocr import AndroidReplayOcr

        raw = cv2.imdecode(np.fromfile(Path(os.environ["MA9_REVEAL_SAMPLE"]), dtype=np.uint8), cv2.IMREAD_COLOR)
        canvas, _ = try_to_height_720p(raw)
        rows = AndroidReplayOcr(ROOT / "android/app/src/main/assets/ma9_bundle/ocr")(canvas)
        seen = CATALOG.read(Observation(1, 0.0, canvas, tuple(rows), complete=True))
        self.assertEqual(seen.page, "reveal")
        self.assertIn("跳过", seen.read.controls)


if __name__ == "__main__":
    unittest.main()
