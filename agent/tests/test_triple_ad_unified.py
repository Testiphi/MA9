"""P0-3.3 unified triple-coin ad recognition, clean 错失机会/放弃 dismissal, and bounded Back."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

import cv2
import numpy as np

from engine_kit import Rig, Screen, VirtualClock, spec
from test_engine_pages import CATALOG, ROOT
from ma9_agent.engine.evidence import Observation, PageCatalog, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Verdict, _HAZARD_LABEL
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.nav.navigator import build_navigate_chart
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.chart import Engine
from ma9_agent.engine.weekend_pages import triple_offer, triple_offer_decision
from ma9_agent.viewport import try_to_height_720p


def _row(text, x, y, w=120, h=34, conf=0.99):
    return {"text": text, "confidence": conf, "box": [x, y, w, h]}


def _frame_with_back(height=720, width=1280):
    frame = np.full((height, width, 3), 24, dtype=np.uint8)
    frame[:48, :58] = 255
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y + 4, x:x + 4] = 0
    return frame


class UnifiedTripleAdTests(unittest.TestCase):
    def _press_gateway(self, frame, rows, control="错失机会", effect=Effect.DISMISS):
        clock = VirtualClock()
        temp = Rig([])
        self.addCleanup(temp.close)
        ledger = StartLedger(temp.folder / "starts.jsonl", clock.wall)
        taps = []
        obs = Observer(lambda: (clock.sleep(0.2), frame)[1], lambda _f: list(rows), CATALOG, clock, lambda: False)
        gw = Gateway(obs, lambda x, y: (taps.append((x, y)), True)[1], ledger)
        gw.look(force_ocr=True)
        return gw.press(control, effect), taps

    def test_both_triple_ad_variants_accept_clean_decline_and_block_hazards(self):
        frame = np.full((720, 1280, 3), 24, dtype=np.uint8)

        # Variant A: Post-race split card with '放弃' instead of '错失机会'
        rows_a = (
            _row("比赛奖励", 285, 55, 157, 48),
            _row("总金币", 62, 469, 142, 56),
            _row("4,200", 100, 542, 140, 44),
            _row("立刻获得三倍", 520, 215, 235, 45),
            _row("金币！", 520, 260, 115, 44),
            _row("观看广告", 1012, 504, 131, 34),
            _row("放弃", 1020, 636, 70, 34),
        )
        seen_a = CATALOG.read(Observation(1, 0.0, frame, rows_a))
        self.assertEqual(seen_a.page, "triple_offer", seen_a.note)
        self.assertEqual(seen_a.facts.get("decline_label"), "放弃")
        self.assertIn("错失机会", seen_a.read.controls)
        res_a, taps_a = self._press_gateway(frame, rows_a)
        self.assertEqual((res_a.verdict, len(taps_a)), (Verdict.SENT, 1))

        # Variant B: Standalone modal triple-coin ad with centered-bottom '放弃' well away from '观看广告'
        rows_b = (
            _row("三倍金币", 560, 200, 160, 42),
            _row("观看广告", 740, 510, 130, 36),
            _row("放弃", 440, 580, 76, 36),
        )
        seen_b = CATALOG.read(Observation(2, 0.2, frame, rows_b))
        self.assertEqual(seen_b.page, "triple_offer", seen_b.note)
        self.assertTrue(seen_b.facts.get("explicit_ad_overlay"))
        self.assertEqual(seen_b.read.controls["错失机会"].label, "放弃")
        res_b, taps_b = self._press_gateway(frame, rows_b)
        self.assertEqual((res_b.verdict, len(taps_b)), (Verdict.SENT, 1))

        # Negative 1: '放弃' overlapping '观看广告' must be rejected!
        rows_overlap = (
            _row("三倍金币", 560, 200, 160, 42),
            _row("观看广告", 580, 575, 130, 36),
            _row("放弃", 620, 580, 76, 36),
        )
        self.assertNotIn("错失机会", CATALOG.read(Observation(3, 0.4, frame, rows_overlap)).read.controls)

        # Negative 2: Bottom-bar navigation visible -> NEVER treated as triple_offer!
        rows_tabs = (
            *rows_b,
            _row("通行证", 80, 650, 70, 30),
            _row("每日", 500, 650, 70, 30),
            _row("多人", 740, 650, 70, 30),
            _row("俱乐部", 920, 650, 80, 30),
        )
        self.assertIsNone(triple_offer(Observation(4, 0.6, frame, rows_tabs)))

        # Negative 3: Quit/forfeit or spend cues block decline; hazard label still forbids '放弃'
        self.assertIsNone(_HAZARD_LABEL.fullmatch("放弃"))
        for bad in ("退出比赛", "放弃比赛", "购买", "50蓝币", "¥6", "确认", "取消"):
            seen_bad = CATALOG.read(Observation(5, 0.8, frame, (*rows_a, _row(bad, 600, 360, 90, 32))))
            self.assertNotIn("错失机会", seen_bad.read.controls, bad)

    def test_fading_waits_then_bounded_back_only_on_explicit_ad_overlay_with_recheck(self):
        frame = _frame_with_back()
        rows_unreadable = (
            _row("比赛奖励", 285, 55, 157, 48),
            _row("立刻获得三倍", 520, 215, 235, 45),
            _row("金币！", 520, 260, 115, 44),
            _row("观看广告", 1012, 504, 131, 34),
            _row("继续", 1024, 636, 58, 32),  # Fading greyed continue, decline not readable
        )
        seen = CATALOG.read(Observation(1, 0.0, frame, rows_unreadable, complete=True))
        self.assertEqual(seen.page, "triple_offer")
        self.assertTrue(seen.facts["fading"])
        self.assertTrue(seen.facts["explicit_ad_overlay"])
        self.assertNotIn("错失机会", seen.read.controls)
        self.assertIn("返回", seen.read.controls)

        # Wait while animation < 4.5s or streak < 3
        clock = VirtualClock()
        run = NS(clock=clock, watched=2.0, streak=2)
        self.assertEqual(triple_offer_decision(run, seen).reason, "triple_offer_fading")

        # After >= 4.5s & streak >= 3 on fresh complete frame -> bounded Back (at most 2 tries, >= 2.0s apart)
        run.watched, run.streak = 5.0, 4
        d1 = triple_offer_decision(run, seen)
        self.assertEqual((d1.control, d1.effect), ("返回", Effect.BACK))
        d1.on_dispatch({}, True)
        # Immediately after Back (0s elapsed) -> wait for fresh frame recheck
        self.assertEqual(triple_offer_decision(run, seen).reason, "triple_offer_fading")
        clock.sleep(2.5)
        seen2 = CATALOG.read(Observation(2, clock.monotonic(), frame, rows_unreadable, complete=True))
        d2 = triple_offer_decision(run, seen2)
        self.assertEqual((d2.control, d2.effect), ("返回", Effect.BACK))
        d2.on_dispatch({}, True)
        # 3rd attempt is blocked (bounded at 2)
        clock.sleep(3.0)
        seen3 = CATALOG.read(Observation(3, clock.monotonic(), frame, rows_unreadable, complete=True))
        self.assertEqual(triple_offer_decision(run, seen3).reason, "triple_offer_fading")

        # Stale / OCR-reused frame NEVER dispatches Back
        run2 = NS(clock=clock, watched=6.0, streak=5)
        reused_seen = CATALOG.read(Observation(4, clock.monotonic(), frame, rows_unreadable, complete=True, ocr_reused=True))
        self.assertEqual(triple_offer_decision(run2, reused_seen).reason, "triple_offer_fading")

    def test_navigation_chart_handles_triple_offer_fade_and_clean_decline(self):
        state = {"ticks": 0, "stage": "fade"}
        taps = []

        def current():
            if state["stage"] == "fade":
                state["ticks"] += 1
                if state["ticks"] >= 3:
                    state["stage"] = "ready"
                return Screen("triple_offer", dict(offer_kind="triple", fading=True, explicit_ad_overlay=True), buttons=())
            if state["stage"] == "ready":
                return Screen("triple_offer", dict(offer_kind="triple", fading=False, explicit_ad_overlay=True),
                              words=("广告",), buttons=("放弃#错失机会",))
            return Screen("home", dict(blue_tokens=100, coins=5000, active_tab="home.daily"), buttons=("每日",))

        specs = tuple(spec(name, modal=pg.modal, hazard=pg.hazard) for name, pg in CATALOG.pages.items())
        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(_x, _y):
            taps.append(rig.taps[-1])
            if state["stage"] == "ready":
                state["stage"] = "home"
            return True

        rig.tap = on_tap
        chart = build_navigate_chart("home.daily", pages=CATALOG.pages.keys())
        outcome = Engine(chart, rig.gateway, rig.clock, preview=True, journal=rig.journal).run("nav")
        self.assertEqual((outcome.kind, outcome.result), ("finished", "arrived"))
        self.assertEqual(taps, ["放弃#错失机会"])

    @unittest.skipUnless(
        os.environ.get("MA9_TRIPLE_M5_FADE") and os.environ.get("MA9_TRIPLE_Y5_FADE"),
        "private P0-1-M5/s0040.png and P0-1-Y5/s0028.png captures",
    )
    def test_real_triple_ad_captures_m5_and_y5(self):
        from tools.replay_android_ocr import AndroidReplayOcr

        ocr = AndroidReplayOcr(ROOT / "android/app/src/main/assets/ma9_bundle/ocr")
        cat = PageCatalog(multiplayer_pages())

        for key in ("MA9_TRIPLE_M5_FADE", "MA9_TRIPLE_Y5_FADE"):
            raw = cv2.imdecode(np.fromfile(Path(os.environ[key]), dtype=np.uint8), cv2.IMREAD_COLOR)
            canvas, _ = try_to_height_720p(raw)
            rows = ocr(canvas)
            seen = cat.read(Observation(1, 0.0, canvas, tuple(rows), complete=True))
            self.assertEqual(seen.page, "triple_offer", key)
            self.assertTrue(seen.facts["fading"], key)
            self.assertTrue(seen.facts["explicit_ad_overlay"], key)
            self.assertEqual(dict(seen.read.controls), {}, key)
            self.assertEqual(triple_offer_decision(NS(clock=VirtualClock(), watched=1.0, streak=1), seen).reason,
                             "triple_offer_fading")

        ready_path = Path(os.environ["MA9_TRIPLE_M5_FADE"]).with_name("s0041.png")
        if ready_path.exists():
            raw = cv2.imdecode(np.fromfile(ready_path, dtype=np.uint8), cv2.IMREAD_COLOR)
            canvas, _ = try_to_height_720p(raw)
            rows = ocr(canvas)
            seen = cat.read(Observation(2, 1.0, canvas, tuple(rows), complete=True))
            self.assertEqual(seen.page, "triple_offer")
            self.assertFalse(seen.facts["fading"])
            self.assertEqual(set(seen.read.controls), {"错失机会"})
            self.assertEqual(seen.read.controls["错失机会"].label, "错失机会")
            # Dispatch through Gateway and verify tap hits 错失机会 (~1054, 652), NEVER 观看广告 (~1077, 521)
            res, taps = self._press_gateway(canvas, rows)
            self.assertEqual((res.verdict, len(taps)), (Verdict.SENT, 1))
            self.assertGreater(taps[0][1], 600)


if __name__ == "__main__":
    unittest.main()
