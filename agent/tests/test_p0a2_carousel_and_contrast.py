"""Offline gestures, disputed numeric fields and real Android OCR. No device input."""
import os
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import SkipTest, TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from engine_kit import Rig, VirtualClock
from ma9_agent.engine.carousel_controller import CarouselController, _sample, column_pitch, settle, stroke
from ma9_agent.engine.canvas_gestures import horizontal_shift
from ma9_agent.engine.evidence import (Control, Observation, PageCatalog, PageRead, PageSpec,
                                       Risk, Sighting, assess_risk)
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.ledger import StartBlocked
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.engine.roi_contrast import race_view, stretch_dark_roi
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas
from test_wallet_icon_overlap import proper, read, row, wallet_frame
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1] if ROOT.parent.name == "worktrees" else ROOT/"debug"


def sight(seq, facts, frame=None, page="daily_gallery", rows=()):
    obs = Observation(seq, seq*.2, frame, tuple(rows))
    return Sighting(obs, page, PageRead(facts=facts), PageSpec(page, None))


class StrokeTests(TestCase):
    def test_recorded_native_bands_in_both_directions(self):
        default = DEBUG/"mumu-v02-20261227/sprint1600/rc2-accept"
        base = Path(os.getenv("MA9_SCROLL_SAMPLES", default))
        for folder, index, expected in (("P0-1-M4", 13, -703), ("P0-1-M5", 6, -754),
                                         ("P0-1-M5", 8, 643), ("P0-1-Y5", 9, 407)):
            def sample(i):
                path = base/folder/f"s{i:04d}.png"
                image, layout = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))
                return _sample(image, action_layout(image), folder.endswith("M4"))
            delta = horizontal_shift(sample(index-1), sample(index), expected)
            self.assertAlmostEqual(delta, expected, delta=2)

    def test_layout_and_float_positions(self):
        for (w, h), (l, r) in (((1280, 802), (0, 0)), ((1280, 720), (0, 0)), ((1600, 720), (78, 40))):
            f = capture_canvas(np.full((h, w, 3), 48, np.uint8), safe_inset_left=l, safe_inset_right=r)[0]
            layout = action_layout(f)
            pitch = w//7
            self.assertEqual(column_pitch(layout, [pitch*k for k in (1, 2, 3, 5, 6)]), pitch)
            self.assertIsNone(column_pitch(layout, [pitch, 2*pitch]))
            for y in (.06, .52, .79, .93):
                cy = round(y*h)
                bind_capture(f, layout=layout, overlay=(w//2-24, cy-30, w//2+24, cy+30))
                for dx in (-pitch, pitch):
                    plan = stroke(f, dx, gallery=True, end_hold_ms=1)
                    x, end = sorted((plan.start[0], plan.end[0]))
                    self.assertTrue(l < x < end < w-r)
                    self.assertEqual(plan.start[0]-plan.end[0], dx)
                    self.assertGreaterEqual(plan.end_hold_ms, 90)
                    if y == .79:
                        self.assertFalse(x < w//2 < end)

    def test_short_window_coast_and_timeout(self):
        for values, limit in (([5, 5], .19), ([0, 35, 58, 58], .33), ([0, 64]*20, 2.2)):
            clock = VirtualClock()
            frames = iter(values)
            observer = Mock()
            observer.glance.side_effect = lambda: SimpleNamespace(frame=np.full((18, 36), next(frames), np.uint8))
            done = settle(observer, clock, lambda f: f)
            self.assertEqual(done is None, limit > 2)
            self.assertLessEqual(clock.now, limit+.001)
            self.assertGreater(clock.now, limit-.071)
            observer.look.assert_not_called()

    def test_one_trim_only_after_semantic_and_motion_proof(self):
        for mode in ("ok", "same", "paid", "jump", "blank", "over"):
            with self.subTest(mode=mode):
                f = np.random.default_rng(2).integers(20, 210, (720, 1600, 3), np.uint8)
                if mode == "blank":
                    f[:] = 45
                frames, moves = [f], []
                gate = Mock()
                gate.observer.glance.side_effect = lambda: SimpleNamespace(frame=frames[-1])
                def look(**kw):
                    seen = sight(len(frames), {"card": 0 if mode == "same" else len(frames)}, frames[-1])
                    if moves and mode == "paid":
                        return replace(seen, raw=assess_risk([dict(text="确认购买", confidence=.99)]))
                    if moves and mode == "jump":
                        return replace(seen, page="home")
                    return seen
                gate.look.side_effect = look

                def swipe(a, b, duration, *, end_hold_ms):
                    self.assertGreaterEqual(end_hold_ms, 90)
                    moves.append(a[0]-b[0])
                    coast = 70 if mode == "over" else -70
                    frames.append(np.roll(frames[-1], -moves[-1]-(coast if len(moves) == 1 else 0), axis=1))
                    return True

                run = CarouselController(gate, VirtualClock(), swipe)
                result = run.move(3, page="daily_gallery", centers=lambda _: range(180, 1400, 210),
                                  semantic=lambda seen: seen.facts["card"])
                gate.press.assert_not_called()
                if mode in ("ok", "over"):
                    self.assertTrue(result.confirmed)
                    self.assertEqual((result.dx, result.residual), (630, 0))
                    self.assertEqual(moves, [630, -70 if mode == "over" else 70])
                else:
                    self.assertIsNone(result)
                    self.assertEqual(len(moves), 0 if mode == "blank" else 1)


class WalletTests(TestCase):
    def test_passive_gateway_audits_two_tokens_and_confirms_three_pairs(self):
        purse = Purse()
        for seq in range(1, 4):
            seen = sight(seq, dict(blue_tokens=800, coins=1200))
            purse.watch(seen)
            self.assertEqual(purse.read(seen.facts), (800, 1200) if seq == 3 else None)
        for seq in (4, 5):
            purse.watch(sight(seq, dict(blue_tokens=799, coins=None)))
            self.assertEqual(purse.blue_dropped, seq == 5)
        purse.reconnect()
        self.assertFalse(purse.blue_dropped)
        purse.check((700, 1000))
        self.assertFalse(purse.blue_dropped)
        purse.check((699, 1000))
        self.assertTrue(purse.blue_dropped)
        self.assertEqual(purse.known, (699, 1000))

    def test_fast_rewards_do_not_enter_accounting_vote(self):
        for facts, rotating, vote in (({}, False, True), ({"coins_earned": 80}, True, True),
                                      ({"coins_earned": 70}, False, False)):
            spec = PageSpec("rewards", lambda _: PageRead(facts=facts), rotating=rotating, vote_earnings=vote)
            seen = PageCatalog([spec]).read(Observation(1, 0., ocr_done=.1))
            self.assertFalse(seen.read.incomplete_fields())
            self.assertEqual(seen.facts, facts)

    def test_reused_frames_cannot_vote_or_unlock_an_open_start(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        ledger = rig.ledger
        permit = ledger.reserve("daily.loot")
        ledger.arm(permit)
        purse = rig.gateway.purse
        first = sight(1, dict(blue_tokens=204, coins=3050))
        purse.watch(first)
        purse.watch(first)
        self.assertFalse(purse.has_steady)
        purse.watch(replace(first, obs=replace(first.obs, seq=2, ocr_reused=True)))
        self.assertEqual(purse.samples, 0)
        with self.assertRaises(StartBlocked):
            ledger.reserve("daily.loot")

    def test_conflicting_reads_stale_frame_and_blue_fuse(self):
        purse = Purse(verified_need=2, blue_fuse=True)
        def push(i, blue, amount, confidence=.98):
            seen = sight(i, dict(blue_tokens=blue, coins=amount, wallet_confidence=confidence))
            purse.watch(seen)
            return purse.read(seen.facts)
        self.assertIsNone(push(1, 900, 12500))
        self.assertIsNone(push(2, 900, 12501))
        self.assertEqual(push(3, 900, 12501), (900, 12501))
        self.assertIsNone(push(4, 899, 12501, .4))
        self.assertIsNone(push(5, 899, None))
        self.assertIsNone(push(6, 900, 12502))
        self.assertIsNone(push(7, 899, 12502))
        with self.assertRaises(FaultError) as raised:
            push(8, 899, None)
        self.assertEqual(raised.exception.fault, Fault.WALLET)
        self.assertEqual(purse.known, (900, 12501))
        with self.assertRaises(FaultError):
            purse.check((899, 12502))

    def test_statistical_timeout_never_invents_an_amount(self):
        for series, expected in (((100, 200, 200), 200), ((123, 234, 345), None), ((None, None, None), None)):
            spec = PageSpec("rewards", lambda o: PageRead((series[o.seq-1],), dict(coins_earned=series[o.seq-1])))
            catalog = PageCatalog([replace(spec, vote_earnings=True)])
            for i in range(1, 4):
                obs = Observation(i, i*.4, ocr_done=i*.4+.1)
                seen = catalog.read(obs)
                self.assertEqual(seen.read.provisional, i < 3)
                self.assertEqual(seen.facts["coins_earned"], expected if i == 3 else None)
                self.assertEqual(seen.read.identity, (seen.facts["coins_earned"],))
                self.assertEqual(catalog.read(obs).read, seen.read)
        cat = PageCatalog([PageSpec("rewards", lambda _: PageRead(facts=dict(coins_earned=900)), vote_earnings=True)])
        self.assertTrue(cat.read(Observation(1, 0., ocr_done=.1)).read.provisional)
        self.assertEqual(cat.read(Observation(2, .3, ocr_done=.5)).facts["coins_earned"], 900)
        timed = PageCatalog([PageSpec("rewards", lambda o: PageRead(facts=dict(coins_earned=o.seq)), vote_earnings=True)])
        timed.read(Observation(1, 0., ocr_done=2.))
        released = timed.read(Observation(2, 2.1, ocr_done=4.1))
        self.assertFalse(released.read.provisional)
        self.assertIsNone(released.facts["coins_earned"])

    def test_dark_wallet_retries_only_blank_lines(self):
        obs = wallet_frame(text="23,456,789+")
        for alpha in (.25, .5):
            dim = replace(obs, frame=cv2.convertScaleAbs(obs.frame, alpha=alpha))
            before = dim.frame.copy()
            def retry(f, area):
                return proper(f, area) if f.max() > 200 else []
            self.assertEqual(read(dim, retry)["coins"], 23456789)
            np.testing.assert_array_equal(dim.frame, before)
            conflict = lambda f, area: [row("23,456,788", area)] if f.max() < 200 else proper(f, area)
            self.assertIsNone(read(dim, conflict)["coins"])

    def test_overlay_toasts_and_wrapped_copy_do_not_change_neighbouring_amounts(self):
        for text in ("23,456,789+", "123,456,789+"):
            for split in (2, 5, 8):
                obs = wallet_frame(text=text, digits=len(text.replace(",", ""))-1, start=860)
                copy = "每日赛事完成获得奖励"
                h, w = obs.frame.shape[:2]
                y = h*split//10
                extras = (row(copy[:split], (45, h//3, w//9, 28)), row(copy[split:], (45, h//3+40, w//9, 28)),
                          row("保存成功", (w//3, h-44, w//8, 30)), row("M9", (65, y, 36, 27)))
                bind_capture(obs.frame, layout=action_layout(obs.frame), overlay=(65, y, 101, y+27))
                seen = replace(obs, rows=obs.rows+extras)
                self.assertEqual(read(seen, self.fail)["coins"], int(text.rstrip("+").replace(",", "")))

    def test_price_and_token_veto_at_contact(self):
        for label in ("￥68", "USD9", "50蓝币", "确认购买", "购买门票", "充值", "补票", "1", "进入"):
            obs = wallet_frame()
            h, w = obs.frame.shape[:2]
            pt = (w//2, h//2)
            if label == "进入":
                x, y = pt
                obs.frame[y-10:y+10, x-12:x+12] = (246, 120, 8)
            target = Control("进入", pt, (120, 50), navigates=True)
            rows = [row(label, target.box)]
            seen = sight(1, {}, obs.frame, rows=rows)
            gate = Gateway(None, self.fail, None)
            risk = assess_risk(rows, obs.frame)
            gate.tracker.push(replace(seen, read=PageRead(controls={"进入": target}), raw=risk, risk=risk))
            self.assertNotEqual(gate.review("进入", Effect.OPEN).verdict, Verdict.SENT, label)


class ContrastTests(TestCase):
    def test_flat_noise_and_dim_banner(self):
        flat = np.full((50, 240, 3), 18, np.uint8)
        flat[::20, ::10] = 255
        self.assertIsNone(stretch_dark_roi(flat))
        f = np.full((720, 1280, 3), 12, np.uint8)
        f[61:78, 175:240] = 61
        f[99:120, 320:540] = 76
        view = race_view(f)
        self.assertGreater(view[100, 380, 0], 200)
        self.assertGreater(view[68, 189, 0], 200)
        self.assertEqual(f.max(), 76)

    def test_android_onnx_on_two_real_dim_wallet_bands(self):
        models = ROOT.parents[2] if ROOT.parent.name == "worktrees" else ROOT
        try:
            ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or models/"assets/resource/model/ocr")
        except ModuleNotFoundError as exc:
            if exc.name != "onnxruntime" or Path(sys.prefix).name.lower() == "myenv":
                raise
            raise SkipTest("Android OCR requires onnxruntime") from exc
        for name, blue, coins in (("v2_y700_4947106e/repro_samples/07_trial", "18,922+", "19,747,183+"),
                                  ("w3_mumu/26_upper_hub", "42,296+", "29,582,718+")):
            path = DEBUG/"v026_dual_qa_20261229"/(name+".png")
            frame = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))[0]
            band = frame[:frame.shape[0]//12]
            for image in (band, stretch_dark_roi(cv2.convertScaleAbs(band, alpha=.32))):
                words = {r["text"] for r in ocr(image) if r["confidence"] >= .95}
                self.assertTrue({blue, coins} <= words, words)
