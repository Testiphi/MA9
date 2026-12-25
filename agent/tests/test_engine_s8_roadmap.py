"""Regression tests for docs/ma9-state-machine.md §8 main-branch roadmap upgrades.

Covers:
- §8 #4.1: Deterministic pre-device `not_sent` cancellation (ARMED -> CANCELLED) vs true in-flight locks
- §8 #4.2: Default `Fault.REFUSED` backoff ladder & `FINISHED`-phase recovery restart (never during live race)
- §8 #4.3: Legitimate 0-coin settled rounds with verified result marks or blue-token gain
- §8 #5.1: Cross-latency gap evaluation separating pure in-process OCR compute from external pauses/capture stalls
- §8 #5.2: Pixel-frozen unknown screen detection vs animating loading screens, plus rotating `home` carousel re-proof
- §8 #1:   Post-dismiss disappearance confirmation for hazard (purchase) popups
- §8 #3:   Tablet (16:10 / 3:2) scaling of `_token_titles` without weakening shifted/adjacent risk rejection
"""
from __future__ import annotations

from dataclasses import replace
import unittest
from unittest import mock

import cv2
import numpy as np

from engine_kit import EPOCH, Rig, Screen, VirtualClock, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, Press, State, Wait
from ma9_agent.engine.evidence import Control, Observation, PageCatalog, PageRead, PageSpec, Risk, Tracker, Vote
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import Receipt
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import Fault, Recovery, Step, ladders
import mp_promotion_fixtures as drawn
import test_engine_pages as pages_mod


class NotSentCancellationTests(unittest.TestCase):
    """§8 #4.1: Pre-device deterministic cancellation frees unattended runs without weakening crash/post-send locks."""

    def test_cancel_unsent_only_allows_undelivered_armed_entry(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        permit = rig.ledger.reserve("classic", before=(600, 5000))
        # Cannot cancel RESERVED via cancel_unsent (must use cancel_unarmed).
        with self.assertRaises(L.StartBlocked):
            rig.ledger.cancel_unsent("not_sent:test")
        rig.ledger.arm(permit)
        entry = rig.ledger.cancel_unsent("not_sent:page_changed")
        self.assertFalse(rig.ledger.in_flight)
        self.assertEqual((entry.phase, entry.facts["reason"], entry.facts["delivered"]),
                         (L.CANCELLED, "not_sent:page_changed", False))
        # Reopening from disk preserves CANCELLED and allows a fresh start immediately.
        reopened = rig.open().ledger
        self.assertFalse(reopened.in_flight)
        self.assertEqual(reopened.entries[entry.id].phase, L.CANCELLED)

        # Delivered / post-arm phases can NEVER be cancelled by cancel_unsent.
        for phase in (L.PRESSED, L.ACCEPTED, L.ENTERED, L.FINISHED, L.UNRESOLVED):
            p2 = reopened.reserve("classic", before=(600, 5000))
            reopened.arm(p2)
            reopened.advance(phase)
            with self.assertRaises(L.StartBlocked):
                reopened.cancel_unsent("not_sent:forged")
            reopened.release(p2.entry.id)

        # Even ARMED with delivered=True is refused.
        p3 = reopened.reserve("classic", before=(600, 5000), delivered=True)
        reopened.arm(p3)
        with self.assertRaises(L.StartBlocked):
            reopened.cancel_unsent("not_sent:forged")

    def test_process_crash_while_armed_still_reloads_open(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        permit = rig.ledger.reserve("classic", before=(600, 5000))
        rig.ledger.arm(permit)
        # Simulated crash before _confirm finishes: disk still has ARMED -> remains in_flight!
        reopened = rig.open().ledger
        self.assertTrue(reopened.in_flight)
        self.assertEqual(reopened.current.phase, L.ARMED)
        with self.assertRaises(L.StartBlocked):
            reopened.reserve("classic")

    def test_post_confirm_send_failure_still_stays_in_flight(self):
        shown = Screen("detail", buttons=("开始",), facts=dict(blue_tokens=600, coins=5000))
        rig = Rig([spec("detail")], lambda: shown)
        self.addCleanup(rig.close)
        rig.settle()
        permit = rig.ledger.reserve("classic")
        # Tap throws after _confirm succeeded -> device may have acted -> must stay in_flight!
        rig.tap = mock.Mock(side_effect=RuntimeError("adb_dropped_mid_tap"))
        result = rig.gateway.press("开始", Effect.START_RACE, permit)
        self.assertEqual(result.verdict, Verdict.UNSURE)
        self.assertTrue(rig.open().ledger.in_flight)

    def test_cancelled_not_sent_maps_to_transient_and_allows_next_run(self):
        shown = [Screen("detail", buttons=("开始",), facts=dict(
            blue_tokens=600, coins=5000, touchdrive=True, playable=True, fuel=5, tank=5,
            score=3229, figures=("300.0", "80.0", "60.0", "70.0")))]
        rig = Rig([spec("detail")], lambda: shown[0])
        self.addCleanup(rig.close)

        def on_detail(run, now):
            if run.launched:
                run.saw(L.FINISHED)
                run.settle(coins=100, after=(600, 5100))
                return Finish("started")
            return Press("开始", Effect.START_RACE, facts=dict(before=(600, 5000)))

        chart = Chart("t", "detail", {
            "detail": State("detail", on=dict(detail=on_detail), effects=frozenset({Effect.START_RACE}),
                            budget=Budget(40.0, 200, 10), exhausted=Fail(Fault.STUCK, "timeout")),
            "reconcile": State("reconcile", on=dict(detail=lambda r, n: Wait()), budget=Budget(5.0, 20, 0),
                               exhausted=Fail(Fault.START_UNKNOWN, "reconcile")),
        }, reconcile="reconcile").checked()
        # First run: offer pops right after ARMED write -> cancelled not_sent -> Fault.TRANSIENT, 0 taps.
        orig_write = rig.ledger._write
        triggered = []

        def write(entry):
            orig_write(entry)
            if entry.phase == L.ARMED and not triggered:
                triggered.append(entry.id)
                rig.clock.sleep(1.0)
                shown[0] = Screen("detail", buttons=("开始",), words=("购买",), facts=shown[0].facts)

        with mock.patch.object(rig.ledger, "_write", write):
            out1 = Engine(chart, rig.gateway, rig.clock, journal=rig.journal).run("classic")
        self.assertEqual((out1.kind, out1.fault, rig.taps), ("failed", Fault.TRANSIENT, []))
        self.assertTrue(out1.result.startswith("not_sent:"), out1.result)
        self.assertFalse(rig.ledger.in_flight)

        # Second run with clean page succeeds cleanly without manual unlock!
        shown[0] = Screen("detail", buttons=("开始",), facts=shown[0].facts)
        rig.gateway.tracker.reset()
        out2 = Engine(chart, rig.gateway, rig.clock, journal=rig.journal).run("classic")
        self.assertEqual((out2.kind, out2.result, len(rig.taps)), ("finished", "started", 1))


class RecoverySustainabilityTests(unittest.TestCase):
    """§8 #4.2: Default REFUSED backoff ladder & FINISHED-phase recovery restart."""

    def test_refused_defaults_to_backoff_ladder_and_can_still_halt(self):
        rec = Recovery()
        steps = [rec.plan("j", Fault.REFUSED, EPOCH + i * 60).step for i in range(10)]
        self.assertEqual(steps[:3], [Step.RETRY, Step.RETRY, Step.RETRY])
        self.assertEqual(steps[3:5], [Step.RESTART, Step.RESTART])
        self.assertEqual(steps[5:9], [Step.PARK] * 4)
        self.assertEqual(steps[9], Step.HALT)

        strict = Recovery(ladders(retry_refused=False))
        self.assertEqual(strict.plan("j", Fault.REFUSED, EPOCH).step, Step.HALT)

    def test_finished_start_allows_bounded_restart_only_for_client_or_stuck(self):
        for fault in (Fault.CLIENT, Fault.STUCK):
            rec = Recovery()
            steps = [rec.plan("j", fault, EPOCH + i * 60, open_start=True, finished_start=True).step for i in range(4)]
            self.assertEqual(steps, [Step.RETRY, Step.RETRY, Step.RESTART, Step.HALT], fault)

        # Never restarts for spending/wallet/start_unknown even when finished_start=True.
        for fault in (Fault.WALLET, Fault.SPENDING, Fault.START_UNKNOWN, Fault.HOST):
            rec = Recovery()
            step = rec.plan("j", fault, EPOCH, open_start=True, finished_start=True).step
            self.assertEqual(step, Step.HALT, fault)

        # Never restarts when open_start=True and finished_start=False (live race!).
        for fault in Fault:
            rec = Recovery()
            steps = [rec.plan("j", fault, EPOCH + i * 60, open_start=True, finished_start=False).step for i in range(8)]
            self.assertNotIn(Step.RESTART, steps, fault)

    def test_campaign_restarts_once_for_finished_open_start_and_never_for_pressed(self):
        for phase, expect_restarts in ((L.FINISHED, 1), (L.PRESSED, 0)):
            with self.subTest(phase=phase):
                rig = Rig([])
                self.addCleanup(rig.close)
                restarts = []
                permit = rig.ledger.reserve("a", before=(600, 5000), session="s1")
                rig.ledger.arm(permit)
                rig.ledger.advance(phase)

                class ReconcilingJob:
                    name = "a"

                    def run(self_job):
                        if restarts:
                            if rig.ledger.in_flight:
                                # After client restart, reconcile closes FINISHED as UNCREDITED.
                                rig.ledger.advance(L.UNCREDITED, reason="restarted_after_finish")
                                return Outcome("finished", "uncredited", "reconcile", facts=dict(reason="restarted"))
                            return Outcome("finished", "goal", "home")
                        return Outcome("failed", "screen_frozen", "reconcile", Fault.CLIENT)

                with mock.patch("os.fsync"):
                    campaign = Campaign(
                        [Plan(ReconcilingJob(), priority=0)],
                        rig.ledger, rig.clock, rig.folder / "board.json",
                        restart=lambda: restarts.append(rig.clock.wall()) or True,
                        journal=rig.journal,
                    )
                    report = campaign.run(seconds=7200)
                self.assertEqual(len(restarts), expect_restarts)
                if phase == L.FINISHED:
                    self.assertFalse(rig.ledger.in_flight)
                    self.assertEqual(rig.ledger.entries[permit.entry.id].phase, L.UNCREDITED)
                else:
                    self.assertEqual(report.status, "halted")
                    self.assertTrue(rig.ledger.in_flight)


class ZeroCoinSettlementTests(unittest.TestCase):
    """§8 #4.3: Legitimate 0-coin rounds with verified marks or blue-token gain."""

    def _finished(self, rig: Rig, before=(600, 5000)):
        permit = rig.ledger.reserve("daily.loot", before=before, session="s")
        rig.ledger.arm(permit)
        for phase in (L.PRESSED, L.ENTERED, L.FINISHED):
            rig.ledger.advance(phase)
        return permit.entry.id

    def test_zero_coin_result_with_marks_or_token_gain_books(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        # Case 1: 0 coins, verified result marks, unchanged wallet.
        sid1 = self._finished(rig, before=(600, 5000))
        booked1 = rig.ledger.settle(Receipt("daily.loot", "s", sid1, 0, (600, 5000),
                                            source="result", marks=("result:t=1:bp",)))
        self.assertEqual((booked1.phase, booked1.facts["coins"]), (L.BOOKED, 0))
        self.assertEqual(rig.ledger.income()["daily.loot"], (1, 0))

        # Case 2: 0 coins, empty marks, but blue tokens increased (token reward round).
        sid2 = self._finished(rig, before=(600, 5000))
        booked2 = rig.ledger.settle(Receipt("daily.loot", "s", sid2, 0, (625, 5000),
                                            source="result", marks=()))
        self.assertEqual((booked2.phase, booked2.facts["coins"]), (L.BOOKED, 0))
        self.assertEqual(rig.ledger.income()["daily.loot"], (2, 0))

    def test_invalid_zero_or_negative_coin_receipts_still_rejected(self):
        cases = [
            ("balance_source_zero", dict(coins=0, after=(600, 5000), source="balance", marks=("m1",)), "no_income"),
            ("result_no_marks_no_tokens", dict(coins=0, after=(600, 5000), source="result", marks=()), "no_income"),
            ("negative_coins", dict(coins=-10, after=(600, 5000), source="result", marks=("m2",)), "no_income"),
            ("wallet_coins_dropped", dict(coins=0, after=(600, 4999), source="result", marks=("m3",)), "balance_disagrees"),
            ("wallet_tokens_dropped", dict(coins=0, after=(599, 5000), source="result", marks=("m4",)), "balance_disagrees"),
        ]
        for name, kwargs, expected_reason in cases:
            with self.subTest(name):
                rig = Rig([])
                self.addCleanup(rig.close)
                sid = self._finished(rig, before=(600, 5000))
                entry = rig.ledger.settle(Receipt("daily.loot", "s", sid, **kwargs))
                self.assertEqual(entry.phase, L.UNCREDITED)
                self.assertEqual(entry.facts["reason"], expected_reason)

    def test_duplicate_zero_coin_marks_rejected(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        sid1 = self._finished(rig)
        e1 = rig.ledger.settle(Receipt("daily.loot", "s", sid1, 0, (600, 5000),
                                       source="result", marks=("same_mark",)))
        self.assertEqual(e1.phase, L.BOOKED)
        sid2 = self._finished(rig)
        e2 = rig.ledger.settle(Receipt("daily.loot", "s", sid2, 0, (600, 5000),
                                       source="result", marks=("same_mark",)))
        self.assertEqual((e2.phase, e2.facts["reason"]), (L.UNCREDITED, "duplicate"))


class CrossLatencyGapTests(unittest.TestCase):
    """§8 #5.1: Pure in-process OCR compute is separated from external pauses and capture stalls."""

    def test_slow_continuous_ocr_does_not_false_gap_tracker_or_purse(self):
        # Simulate slow tablet: 0.1s capture + 4.5s OCR + 0.35s poll = 4.95s between frames (span 5.05s > 5.0s).
        o1 = Observation(1, at=0.0, done=0.1, ocr_done=4.6)
        o2 = Observation(2, at=4.95, done=5.05, ocr_done=9.55)
        o3 = Observation(3, at=9.90, done=10.00, ocr_done=14.50)
        self.assertFalse(o2.apart(o1))
        self.assertFalse(o3.apart(o2))

        vote = Vote(3)
        self.assertIsNone(vote.push((600, 5000), o1.at, o1.done, o1.ocr_done))
        self.assertIsNone(vote.push((600, 5000), o2.at, o2.done, o2.ocr_done))
        self.assertEqual(vote.push((600, 5000), o3.at, o3.done, o3.ocr_done), (600, 5000))

    def test_external_pause_capture_stall_and_max_span_still_gap(self):
        # 1) External pause 4.8s + capture 0.4s after fast OCR -> GAP!
        o1 = Observation(1, at=0.0, done=0.1, ocr_done=0.2)
        o2 = Observation(2, at=5.0, done=5.4, ocr_done=5.5)
        self.assertTrue(o2.apart(o1))

        # 2) Slow OCR (4.5s) PLUS external pause (4.8s) + capture (0.4s) -> GAP!
        s1 = Observation(1, at=0.0, done=0.1, ocr_done=4.6)
        s2 = Observation(2, at=9.4, done=9.8, ocr_done=14.3)
        self.assertTrue(s2.apart(s1))

        # 3) Capture stall of 6.0s -> GAP even if ocr_time is 0!
        c1 = Observation(1, at=0.0, done=6.0, ocr_done=6.1)
        c2 = Observation(2, at=6.2, done=6.3, ocr_done=6.4)
        self.assertTrue(c2.apart(c1))

        # 4) Absurd OCR exceeding Tracker.MAX_SPAN (12.0s) -> GAP!
        m1 = Observation(1, at=0.0, done=0.1, ocr_done=12.1)
        m2 = Observation(2, at=12.2, done=12.3, ocr_done=12.4)
        self.assertTrue(m2.apart(m1))

    def test_gateway_allows_slow_ocr_press_without_false_gap(self):
        rig = Rig([spec("page")], lambda: Screen("page", buttons=("进入",)))
        self.addCleanup(rig.close)
        rig.glimpse = 0.1
        rig.reading = 4.4  # Capture 0.1s + OCR 4.4s = 4.5s; 2 frames span > 5s if not separated.
        rig.settle(3)
        self.assertGreaterEqual(rig.gateway.tracker.streak, 3)
        result = rig.gateway.press("进入", Effect.OPEN)
        self.assertTrue(result.dispatched, result)
        self.assertEqual(len(rig.taps), 1)


class FreezeAndRotatingHomeTests(unittest.TestCase):
    """§8 #5.2: Pixel-frozen unknown screen detection + rotating home carousel re-proof."""

    def test_frozen_unknown_screen_fails_client_while_animating_loading_keeps_waiting(self):
        static_frame = np.full((720, 1280, 3), 40, np.uint8)
        frame_idx = [0]

        def make_chart():
            return Chart("t", "wait", {
                "wait": State("wait", on=dict(home=lambda r, n: Finish("arrived")),
                              budget=Budget(120.0, 200, 0), poll=1.0,
                              exhausted=Fail(Fault.STUCK, "budget_done")),
            }).checked()

        home_spec = PageSpec("home", lambda o: PageRead() if "主页" in o.text else None)

        # Case 1: pixel-identical unknown screen -> trips screen_frozen at Engine.BLIND (~15s), well before 120s!
        clock1 = VirtualClock()
        rig1 = Rig([])
        self.addCleanup(rig1.close)
        obs1 = Observer(lambda: clock1.sleep(0.1) or static_frame, lambda f: (),
                        PageCatalog([home_spec]), clock1, lambda: False)
        gw1 = Gateway(obs1, lambda x, y: True, rig1.ledger)
        out1 = Engine(make_chart(), gw1, clock1).run("classic")
        self.assertEqual((out1.kind, out1.fault, out1.result), ("failed", Fault.CLIENT, "screen_frozen"))
        self.assertLess(clock1.now, 30.0)

        # Case 2: animating unknown screen (spinner changes pixels each frame) -> reaches home at t=25s!
        clock2 = VirtualClock()
        rig2 = Rig([])
        self.addCleanup(rig2.close)

        def anim_capture():
            clock2.sleep(0.1)
            frame_idx[0] += 1
            f = static_frame.copy()
            x = (frame_idx[0] * 40) % 1000
            f[300:360, x:x + 60] = (200, 200, 200)
            return f

        def anim_ocr(f):
            if clock2.now >= 25.0:
                return (dict(text="主页", confidence=0.99, box=[100, 100, 80, 30]),)
            return ()

        obs2 = Observer(anim_capture, anim_ocr, PageCatalog([home_spec]), clock2, lambda: False)
        gw2 = Gateway(obs2, lambda x, y: True, rig2.ledger)
        out2 = Engine(make_chart(), gw2, clock2).run("classic")
        self.assertEqual((out2.kind, out2.result), ("finished", "arrived"))

    def test_rotating_home_carousel_proceeds_when_clean_and_blocks_on_spending_word(self):
        # Build a realistic rotating home page with a fixed tab button and a changing center banner.
        banner_a = np.zeros((720, 1280, 3), np.uint8)
        banner_a[200:500, 300:900] = (50, 90, 160)
        banner_b = np.zeros((720, 1280, 3), np.uint8)
        banner_b[200:500, 300:900] = (180, 120, 40)

        def rows_for(frame, extra=()):
            base = [dict(text="每日赛事", confidence=0.99, box=[260, 620, 140, 40]),
                    dict(text="赛季赛事", confidence=0.99, box=[860, 620, 140, 40])]
            if frame is banner_a:
                base.append(dict(text="周一D级杯", confidence=0.99, box=[500, 320, 160, 40]))
            else:
                base.append(dict(text="周二C级杯", confidence=0.99, box=[500, 320, 160, 40]))
            return tuple(base + list(extra))

        home_spec = PageSpec(
            "home",
            lambda o: PageRead((), {}, {"赛季赛事": Control("赛季赛事", (930, 640))})
            if "每日赛事" in o.text and "赛季赛事" in o.text else None,
            rotating=True,
        )

        for hazard_extra, expect_sent in (((), True),
                                          ((dict(text="购买", confidence=0.99, box=[520, 400, 80, 30]),), False)):
            with self.subTest(expect_sent=expect_sent):
                clock = VirtualClock()
                rig = Rig([])
                self.addCleanup(rig.close)
                taps = []
                state = {"frame": banner_a, "extra": ()}

                def cap():
                    clock.sleep(0.05)
                    return state["frame"]

                def ocr(f):
                    clock.sleep(0.35)  # Slow enough to force _current glance + partial reread.
                    return rows_for(f, state["extra"] if f is banner_b else ())

                def parts(f, areas):
                    clock.sleep(0.1)
                    # Return banner_b text (different from banner_a) so partial reread sees unexplained words.
                    return [r for r in rows_for(f, state["extra"] if f is banner_b else ())
                            if any(a[0] < r["box"][0] + r["box"][2] and r["box"][0] < a[2]
                                   and a[1] < r["box"][1] + r["box"][3] and r["box"][1] < a[3] for a in areas)]

                obs = Observer(cap, ocr, PageCatalog([home_spec], visual=lambda f: False),
                               clock, lambda: False, parts=parts)
                gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, rig.ledger)
                for _ in range(3):
                    gw.look()
                    clock.sleep(0.2)
                # Carousel rotates right before press!
                state["frame"] = banner_b
                state["extra"] = hazard_extra
                res = gw.press("赛季赛事", Effect.OPEN)
                self.assertEqual((res.dispatched, len(taps)), (expect_sent, int(expect_sent)), res)

    def test_hub_lobby_series_are_rotating_while_detail_never_is_and_pulsing_button_verifies_target(self):
        pages = {p.name: p for p in multiplayer_pages(pages_mod.ROOT)}
        for name in ("home", "hub", "lobby", "series", "garage", "menu", "notice", "receipt"):
            self.assertTrue(pages[name].rotating, name)
        self.assertFalse(pages["detail"].rotating)

        # Simulate pulsing Start button on lobby (moved=True) with unchanged position + Risk.CLEAR -> proceeds,
        # while shifted target or injected spending word -> still blocked!
        f_a = np.zeros((720, 1280, 3), np.uint8)
        f_a[610:690, 980:1190] = (30, 210, 160)
        f_b = f_a.copy()
        f_b[610:690, 980:1190] = (240, 255, 240)  # Bright white pulse on button box (moved=True)
        f_b[0:56, 995:1225] = (40, 220, 255)      # Pulsing 免费包! banner in top right

        for shift, extra, expect in ((0, (), True), (80, (), False),
                                     (0, (dict(text="购买", confidence=0.99, box=[500, 350, 80, 30]),), False)):
            with self.subTest(shift=shift, extra=bool(extra)):
                clock = VirtualClock()
                rig = Rig([])
                self.addCleanup(rig.close)
                taps = []
                cur = {"frame": f_a, "shift": 0, "extra": ()}

                def rows_for(f):
                    sh = cur["shift"] if f is f_b else 0
                    ex = cur["extra"] if f is f_b else ()
                    return (dict(text="世界系列赛", confidence=0.99, box=[100, 140, 140, 35]),
                            dict(text="开始", confidence=0.99, box=[1040 - sh, 635, 80, 34]),
                            *ex)

                lobby_spec = PageSpec(
                    "lobby",
                    lambda o: PageRead((), {}, {"选车": Control("开始", o.evidence.words[1].point, (100, 50), navigates=True)})
                    if "世界系列赛" in o.text and len(o.evidence.words) >= 2 and o.evidence.words[1].text == "开始" else None,
                    rotating=True,
                )
                obs = Observer(lambda: clock.sleep(0.05) or cur["frame"],
                               lambda f: clock.sleep(0.35) or rows_for(f),
                               PageCatalog([lobby_spec], visual=lambda f: False),
                               clock, lambda: False, parts=lambda f, areas, scale: [])
                gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, rig.ledger)
                for _ in range(3):
                    gw.look()
                    clock.sleep(0.2)
                cur["frame"], cur["shift"], cur["extra"] = f_b, shift, extra
                res = gw.press("选车", Effect.OPEN)
                self.assertEqual((res.dispatched, len(taps)), (expect, int(expect)), res)


class HazardDismissVerificationTests(unittest.TestCase):
    """§8 #1: Hazard (purchase) popups must disappear after dismiss; stubborn popups fail with Fault.SPENDING."""

    def test_stubborn_purchase_popup_fails_spending_instead_of_looping(self):
        rig = Rig([spec("home"), spec("purchase", modal=True, hazard=True)])
        self.addCleanup(rig.close)
        shown = [Screen("purchase", buttons=("X",), words=("购买", "¥30"))]
        rig.screen = lambda: shown[0]

        chart = Chart(
            "t", "home",
            {"home": State("home", on=dict(home=lambda r, n: Finish("ok")),
                           budget=Budget(60.0, 200, 5), exhausted=Fail(Fault.STUCK, "done"))},
            interrupts={"purchase": Interrupt(lambda r, n: Press("X", Effect.DISMISS),
                                              effects=frozenset({Effect.DISMISS}), limit=5)},
        ).checked()

        # Case 1: Popup ignores X clicks and stays on screen -> fails fast with Fault.SPENDING after 2 dismisses.
        out = Engine(chart, rig.gateway, rig.clock).run("classic")
        self.assertEqual((out.kind, out.fault, out.result), ("failed", Fault.SPENDING, "dismiss_unconfirmed:purchase"))
        self.assertEqual(len(rig.taps), 2)

        # Case 2: Popup vanishes upon X click -> continues cleanly to home!
        rig2 = Rig([spec("home"), spec("purchase", modal=True, hazard=True)])
        self.addCleanup(rig2.close)
        shown2 = [Screen("purchase", buttons=("X",), words=("购买", "¥30"))]
        rig2.screen = lambda: shown2[0]
        rig2.tap = lambda x, y: shown2.__setitem__(0, Screen("home")) or True
        out2 = Engine(chart, rig2.gateway, rig2.clock).run("classic")
        self.assertEqual((out2.kind, out2.result, rig2.taps), ("finished", "ok", ["X"]))

    def test_real_ad_captures_white_x_pink_x_and_no_x_safety(self):
        root = pages_mod.ROOT
        catalog = PageCatalog(multiplayer_pages(root))
        word = lambda text, x, y, w=120: dict(text=text, box=[x - w // 2, y - 14, w, 28], confidence=0.98)

        # 1) BXR氮气特效广告.png: dimmed foreground ad with crisp white X (no pink box) and green 立即购买.
        bxr = cv2.imdecode(np.fromfile(root / "captures/BXR氮气特效广告.png", np.uint8), cv2.IMREAD_COLOR)
        bxr_rows = (word("为赛道而生", 260, 510, 220), word("专属特效限时特惠", 260, 595, 220),
                    word("立即购买", 985, 580, 180))
        seen_bxr = catalog.read(Observation(1, 0.0, bxr, bxr_rows))
        self.assertEqual(seen_bxr.page, "purchase")
        self.assertEqual(list(seen_bxr.read.controls), ["X"])
        x_pt = seen_bxr.read.controls["X"].point
        self.assertTrue(1065 <= x_pt[0] <= 1105 and 95 <= x_pt[1] <= 130, x_pt)

        # Negative A: duplicate white X in top-right corner -> ambiguous -> MUST NOT return X!
        bxr_dup = bxr.copy()
        bxr_dup[95:130, 960:995] = bxr[95:130, 1068:1103]
        seen_dup = catalog.read(Observation(1, 0.0, bxr_dup, bxr_rows))
        self.assertNotIn("X", seen_dup.read.controls)

        # Negative B: price word overlapping the white X -> MUST NOT return X!
        seen_clash = catalog.read(Observation(1, 0.0, bxr, (*bxr_rows, word("¥30", 1085, 111, 60))))
        self.assertNotIn("X", seen_clash.read.controls)

        # 2) 车库外观广告.png: dimmed ad with NO X anywhere -> MUST NEVER return X or click 立即领取!
        garage_ad = cv2.imdecode(np.fromfile(root / "captures/车库外观广告.png", np.uint8), cv2.IMREAD_COLOR)
        g_rows = (word("车库外观百变来袭!", 640, 140, 320), word("立即领取", 965, 575, 180))
        seen_g = catalog.read(Observation(1, 0.0, garage_ad, g_rows))
        self.assertNotIn("X", seen_g.read.controls)

        # 3) 每日超能礼包广告.png: red X on yellow promo bundle -> recognized as purchase with X only!
        daily_ad = cv2.imdecode(np.fromfile(root / "captures/每日超能礼包广告.png", np.uint8), cv2.IMREAD_COLOR)
        d_rows = (word("每日超能礼包", 640, 180, 260), word("超值特惠每日仅此一次!", 640, 230, 280),
                  word("立即购买", 640, 585, 180))
        seen_d = catalog.read(Observation(1, 0.0, daily_ad, d_rows))
        self.assertEqual(seen_d.page, "purchase")
        self.assertEqual(list(seen_d.read.controls), ["X"])

    def test_back_to_back_distinct_purchase_popups_and_pass_toast_dismiss_cleanly(self):
        from ma9_agent.engine.mp_flow import dismiss_purchase
        from ma9_agent.engine.mp_pages import _pass_unlock_identity

        # 1) Back-to-back distinct pass-unlock popups (supreme tier 2 -> season tier 18) must NOT trip dismiss_unconfirmed,
        #    and a bottom mission toast covering tier 2 must wait (0 taps) until clear.
        frame = np.zeros((720, 1280, 3), np.uint8)
        w = lambda text, x, y, bw=120, bh=32, c=0.98: dict(text=text, box=[x, y, bw, bh], confidence=c)
        # Verify real OCR jitter normalization from live MuMu maafw.log:
        for jitter in ("02", "102", "J02"):
            obs_s = Observation(1, 0.0, frame, (
                w("至尊通行证", 162, 176, 71, 18), w("级别", 481, 129, 85, 51),
                w(jitter, 550, 118, 96, 65, 0.78), w("现已解锁", 634, 129, 163, 52),
                w("领取", 349, 540, 63, 37), w("购买至尊通行证", 810, 542, 175, 32),
            ))
            self.assertEqual(_pass_unlock_identity(obs_s), ("supreme", 2, False))

        obs_toast = Observation(2, 0.0, frame, (
            w("至尊通行证", 162, 176, 71, 18), w("级别", 482, 128, 90, 50),
            w("02", 552, 121, 93, 59), w("现已解锁", 634, 131, 160, 47),
            w("已完成√", 178, 641, 126, 37, 0.86), w("还差107点传奇点数就能达到下级别", 826, 641, 402, 27),
        ))
        self.assertEqual(_pass_unlock_identity(obs_toast), ("supreme", 2, True))

        obs_18 = Observation(3, 0.0, frame, (
            w("狂野车", 168, 176, 60, 13), w("级别18", 476, 117, 176, 66),
            w("3现已解锁", 626, 128, 171, 53, 0.94),
            w("领取", 349, 540, 63, 37), w("购买赛季通行证", 810, 543, 175, 31),
        ))
        self.assertEqual(_pass_unlock_identity(obs_18), ("season", 18, False))

        # 2) Full engine loop: toast waits -> supreme 2 X closes -> season 18 X closes -> reaches home cleanly!
        stage = [0]
        polls = [0]
        screens = [
            Screen("purchase", buttons=("X",), words=("至尊通行证",), facts={"modal": ("s", 2), "toast": True}),
            Screen("purchase", buttons=("X",), words=("购买至尊通行证",), facts={"modal": ("s", 2), "toast": False}),
            Screen("purchase", buttons=("X",), words=("购买赛季通行证",), facts={"modal": ("n", 18), "toast": False}),
            Screen("home"),
        ]

        def cur():
            polls[0] += 1
            if stage[0] == 0 and polls[0] >= 4:
                stage[0] = 1
            return screens[stage[0]]

        def on_tap(x, y):
            if stage[0] in (1, 2):
                stage[0] += 1
            return True

        rig = Rig([spec("home"), spec("purchase", modal=True, hazard=True)], cur)
        self.addCleanup(rig.close)
        rig.tap = on_tap
        chart = Chart(
            "t", "home",
            {"home": State("home", on=dict(home=lambda r, n: Finish("ok")),
                           budget=Budget(60.0, 200, 5), exhausted=Fail(Fault.STUCK, "done"))},
            interrupts={"purchase": Interrupt(dismiss_purchase, effects=frozenset({Effect.DISMISS}), limit=6)},
        ).checked()
        out = Engine(chart, rig.gateway, rig.clock).run("classic")
        self.assertEqual((out.kind, out.result, rig.taps), ("finished", "ok", ["X", "X"]))


class DuelSeparationAndSessionFaultTests(unittest.TestCase):
    """§8 #6 / #7: Duel defense is not misread as car detail; SessionFault carries accurate typed fault kinds."""

    def test_duel_defense_capture_is_not_classified_as_car_detail(self):
        root = pages_mod.ROOT
        catalog = PageCatalog(multiplayer_pages(root))
        duel = cv2.imdecode(
            np.fromfile(root / "captures/多人游戏_对决_资格赛_防守_第1赛道展开_已选车_可开始.png", np.uint8),
            cv2.IMREAD_COLOR,
        )
        word = lambda text, x, y, w=120: dict(text=text, box=[x - w // 2, y - 14, w, 28], confidence=0.98)
        rows = (
            word("资格赛", 110, 108, 90),
            word("自动选车", 190, 668, 120),
            word("会选择你性能分最高的五辆车", 560, 668, 300),
            word("更换车辆", 596, 504, 120),
            word("TOUCHDRIVE", 910, 648, 130),
            word("开", 875, 675, 40),
            word("开始", 1110, 665, 120),
        )
        seen = catalog.read(Observation(1, 0.0, duel, rows))
        self.assertNotEqual(seen.page, "detail")
        self.assertEqual(seen.page, "menu")
        self.assertIn("返回", seen.read.controls)

    def test_loot_guard_and_daily_events_safe_emit_accurate_typed_session_faults(self):
        from ma9_agent import daily_events, daily_loot
        from ma9_agent.popup_model import CommonPopupKind, PopupActionKind, PopupCategory, PopupDetection

        for popup_kind, expected_fault in (
            (CommonPopupKind.CONCURRENT_LOGIN, "session"),
            (CommonPopupKind.CONNECTION_ERROR, "network"),
            (CommonPopupKind.FORBIDDEN_PURCHASE, "spending"),
            (CommonPopupKind.WELCOME_CLUB, "transient"),
        ):
            with self.subTest(popup_kind=popup_kind):
                loot = object.__new__(daily_loot.Loot)
                loot.frame = np.zeros((720, 1280, 3), np.uint8)
                loot.rows = []
                loot.n = 1
                loot.record = lambda *a, **k: None
                det = PopupDetection(popup_kind, PopupCategory.SYSTEM_CRITICAL, PopupActionKind.ABORT_SAFE, "test")
                with mock.patch("ma9_agent.common_popups.classify_common_popup", return_value=det):
                    with self.assertRaises(daily_loot.SessionFault) as ctx:
                        loot.guard()
                self.assertEqual(ctx.exception.fault_kind, expected_fault)

        for reason, expected_fault in (
            ("concurrent_login_detected", "session"),
            ("connection_error_popup", "network"),
            ("¥30", "spending"),
        ):
            with self.subTest(reason=reason):
                ev = object.__new__(daily_events.DailyEvents)
                ev.frame = np.zeros((720, 1280, 3), np.uint8)
                ev.rows = []
                ev.text = ""
                ev.n = 1
                with mock.patch.object(daily_events, "event_menu_warning", return_value=False), \
                        mock.patch.object(daily_events, "guard_reason", return_value=reason):
                    with self.assertRaises(daily_loot.SessionFault) as ctx:
                        ev.safe()
                self.assertEqual(ctx.exception.fault_kind, expected_fault)


class TabletTokenTitleScalingTests(unittest.TestCase):
    """§8 #3: `_token_titles` supports 16:10 (1280x802) and 3:2 (1280x882) tablets without weakening safety."""

    def test_token_card_accepted_across_720p_16_10_and_3_2_and_rejects_shifted_or_adjacent(self):
        word = lambda text, x, y, w=52: dict(text=text, box=[x - w // 2, y - 11, w, 22], confidence=0.99)
        catalog = PageCatalog(multiplayer_pages())

        for height, dy_card in ((720, 231), (802, 231), (802, 257), (882, 231), (882, 283)):
            with self.subTest(height=height, dy_card=dy_card):
                frame = np.zeros((height, 1280, 3), np.uint8)
                tx, ty = 640, 240
                rows = (
                    word("你获得了这些奖励", 640, 80, 220),
                    word("继续", 1154, height - 60, 80),
                    word("蓝币", tx, ty),
                    word("28", tx - 80, ty + dy_card),
                )
                seen = catalog.read(Observation(1, 0.0, frame, rows))
                self.assertEqual((seen.page, seen.risk.level), ("receipt", Risk.CLEAR), seen.risk)

                # Shifted +40px off card -> dx = -120 -> MUST stay Risk.NOUN!
                shifted = tuple(word("蓝币", tx + 40, ty) if r["text"] == "蓝币" else r for r in rows)
                self.assertGreaterEqual(catalog.read(Observation(1, 0.0, frame, shifted)).risk.level, Risk.NOUN)

                # Adjacent spending word next to 蓝币 -> MUST NOT be explained away!
                adj = (*rows, word("购买", tx + 55, ty))
                self.assertGreaterEqual(catalog.read(Observation(1, 0.0, frame, adj)).risk.level, Risk.OFFER)


class NonPassDailyAccountTests(unittest.TestCase):
    """Live MuMu Huawei alignment fixes for accounts without Supreme Pass."""

    def test_auto_claim_footnote_excluded_only_on_verified_non_modal_daily_hub(self):
        from ma9_agent.screen_risk import auto_claim_footnote_rows

        frame = np.full((720, 1280, 3), 20, np.uint8)
        # Bright undimmed top bar + white back arrow at (38, 29).
        frame[:55, :] = (210, 210, 210)
        cv2.line(frame, (44, 18), (32, 30), (255, 255, 255), 3)
        cv2.line(frame, (32, 30), (44, 42), (255, 255, 255), 3)
        word = lambda text, x, y, w=140, h=22: dict(text=text, box=[x, y, w, h], confidence=0.99)
        footnote = word("在活动期间购买至尊通行证，即可自动领取", 220, 648, 300, 24)
        base_rows = [
            word("40,499", 680, 18, 80, 24),
            word("26,550,642", 860, 18, 120, 24),
            word("单人奖励", 750, 185, 100, 24),
            word("最佳用时纪录", 62, 636, 90, 20),
            footnote,
            word("与你车辆匹配的所有条件。", 220, 665, 185, 22),
            word("比赛", 1062, 644, 62, 36),
        ]
        with mock.patch("ma9_agent.mp_event_screen._back_arrow", return_value=True), \
                mock.patch("ma9_agent.mp_stats.parse_top_bar_currencies",
                           return_value=dict(blue_tokens=40499, coins=26550642)):
            filtered = auto_claim_footnote_rows(base_rows, frame)
            self.assertNotIn(footnote, filtered)
            self.assertEqual(len(filtered), len(base_rows) - 1)

            # Negative 1: price injected -> MUST retain full rows (veto preserved).
            self.assertEqual(auto_claim_footnote_rows([*base_rows, word("¥30", 600, 400, 50)], frame),
                             [*base_rows, word("¥30", 600, 400, 50)])
            # Negative 2: dimmed top bar (modal) -> MUST retain full rows.
            dimmed = frame.copy()
            dimmed[:55, :] = 30
            self.assertEqual(auto_claim_footnote_rows(base_rows, dimmed), base_rows)
            # Negative 3: missing second footnote line -> MUST retain full rows.
            no_sub = [r for r in base_rows if "匹配" not in r["text"]]
            self.assertEqual(auto_claim_footnote_rows(no_sub, frame), no_sub)
            # Negative 4: footnote carries price/action verb -> MUST retain full rows.
            bad_note = word("在活动期间购买至尊通行证¥30", 220, 648, 300, 24)
            bad_rows = [bad_note if r is footnote else r for r in base_rows]
            self.assertEqual(auto_claim_footnote_rows(bad_rows, frame), bad_rows)

    def test_loot_entry_ignores_top_right_auto_claim_inactive_label(self):
        from ma9_agent import daily_loot

        loot = object.__new__(daily_loot.Loot)
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[649:671, 310:386] = (20, 235, 200)  # Green 进入 button stripe
        loot.frame = frame
        loot.images = pages_mod.ROOT / "assets/resource/image/daily_loot"
        loot.directory = pages_mod.ROOT / "assets/resource/image/daily_events"
        loot.rows = [
            dict(text="每日车辆战利品", confidence=0.99, box=[90, 200, 180, 30]),
            dict(text="自动领取未激活", confidence=0.99, box=[1066, 158, 174, 28]),
            dict(text="进入", confidence=0.99, box=[320, 645, 56, 30]),
        ]
        loot.text = "".join(r["text"] for r in loot.rows)
        loot.check_gallery = lambda: None
        loot.gallery = lambda: True
        with mock.patch.object(daily_loot, "read_balances", return_value=(40499, 26550642)), \
                mock.patch.object(daily_loot.screen, "selected_loot", return_value=(286, 151)):
            entry = loot.loot_entry()
        self.assertIsNotNone(entry)
        self.assertEqual(entry.point, (348, 660))
        self.assertEqual(entry.controls, ())


class DynamicRewardEngineTests(unittest.TestCase):
    """§8 #7: Milestone free pick-one ('动态奖励 / 从这组奖励中选一个') two-step pick + confirm."""

    @staticmethod
    def _draw_dynamic_frame(*, selected: int | None = None) -> tuple[np.ndarray, list[dict]]:
        frame = np.full((720, 1280, 3), 24, np.uint8)
        xs = (130, 360, 590, 820, 1050)
        for i, cx in enumerate(xs):
            bright = (40, 175, 220) if selected is None or i == selected else (20, 90, 115)
            # Card body 155x200 centered near (cx + 2, 385) matching measure_strip lattice
            cv2.rectangle(frame, (cx - 75, 285), (cx + 80, 485), bright, -1)
        # Bottom confirm button box centered at (640, 604)
        btn_color = (20, 230, 190) if selected is not None else (35, 35, 35)
        cv2.rectangle(frame, (500, 575), (780, 635), btn_color, -1)
        if selected is not None:
            sx = xs[selected]
            # Draw 198x253 lime-green ticked rim centered around (sx, 410) matching _selected()
            l, t, w, h = sx - 99, 410 - 126, 198, 253
            cv2.rectangle(frame, (l, t), (l + w - 1, t + h - 1), (20, 230, 190), 4)
            cv2.rectangle(frame, (l + w - 34, t + h - 28), (l + w - 1, t + h - 1), (20, 230, 190), -1)
        w = lambda text, x, y, bw=120, bh=28: dict(text=text, box=[x, y, bw, bh], confidence=0.99)
        rows = [
            w("动态奖励", 57, 84, 130, 34),
            w("从这组奖励中选一个", 530, 217, 220, 30),
            w("确认", 608, 586, 64, 36),
        ]
        return frame, rows

    def test_dynamic_reward_unselected_picks_card_selected_confirms_and_rejects_spend(self):
        root = pages_mod.ROOT
        catalog = PageCatalog(multiplayer_pages(root))

        # 1) Unselected frame -> picks first non-red card (card 0), Risk.CLEAR (确认 explained), never offers 确认.
        f0, rows0 = self._draw_dynamic_frame(selected=None)
        s0 = catalog.read(Observation(1, 0.0, f0, tuple(rows0)))
        self.assertEqual(s0.page, "dynamic_reward")
        self.assertEqual(s0.risk.level, Risk.CLEAR)
        self.assertIsNone(s0.facts["selected"])
        self.assertEqual(list(s0.read.controls), ["选择"])
        self.assertEqual(s0.read.controls["选择"].point, (130, 410))

        # 2) Selected frame (card 3 highlighted + green confirm) -> offers 确认 only!
        f3, rows3 = self._draw_dynamic_frame(selected=3)
        s3 = catalog.read(Observation(2, 1.0, f3, tuple(rows3)))
        self.assertEqual(s3.page, "dynamic_reward")
        self.assertEqual(s3.risk.level, Risk.CLEAR)
        self.assertEqual(s3.facts["selected"], 3)
        self.assertEqual(list(s3.read.controls), ["确认"])

        # 3) Negative checks: injecting spending/price/extra confirm word MUST reject dynamic_reward!
        for bad_word in ("购买", "$99", "¥30", "蓝币", "确定", "确认", "取消", "交易价格:"):
            for f, r in ((f0, rows0), (f3, rows3)):
                injected = (*r, dict(text=bad_word, box=[300, 180, 90, 30], confidence=0.99))
                bad = catalog.read(Observation(3, 2.0, f, injected))
                self.assertNotEqual(bad.page, "dynamic_reward", bad_word)

    def test_dynamic_reward_two_step_flow_completes_through_engine(self):
        from ma9_agent.engine.mp_flow import claim_dynamic_reward

        stage = [0]
        screens = [
            Screen("dynamic_reward", buttons=("选择",), facts={"selected": None, "card": 3}),
            Screen("dynamic_reward", buttons=("确认",), facts={"selected": 3}),
            Screen("receipt", buttons=("继续",)),
            Screen("lobby"),
        ]

        def on_tap(x, y):
            if stage[0] < len(screens) - 1:
                stage[0] += 1
            return True

        rig = Rig([spec("dynamic_reward"), spec("receipt"), spec("lobby")], lambda: screens[stage[0]])
        self.addCleanup(rig.close)
        rig.tap = on_tap
        chart = Chart(
            "t", "settle",
            {"settle": State("settle", on=dict(dynamic_reward=claim_dynamic_reward,
                                               receipt=lambda r, n: Press("继续", Effect.CONTINUE),
                                               lobby=lambda r, n: Finish("done")),
                             effects=frozenset({Effect.CONTINUE, Effect.DISMISS}),
                             budget=Budget(60.0, 200, 10), exhausted=Fail(Fault.STUCK, "done"))},
        ).checked()
        out = Engine(chart, rig.gateway, rig.clock).run("classic")
        self.assertEqual((out.kind, out.result, rig.taps), ("finished", "done", ["选择", "确认", "继续"]))

    def test_rewards_next_milestone_blue_token_preview_explained_only_when_pixel_proven(self):
        root = pages_mod.ROOT
        catalog = PageCatalog(multiplayer_pages(root))
        frame = np.full((720, 1280, 3), 24, np.uint8)
        # Iconic blue token preview card on right side of rewards screen (BGR: high B, low R)
        cv2.rectangle(frame, (1010, 255), (1182, 475), (170, 118, 42), -1)
        w = lambda text, x, y, bw=90, bh=28, c=0.99: dict(text=text, box=[x, y, bw, bh], confidence=c)
        base_rows = [
            w("第6", 17, 38, 120, 80),
            w("比赛奖励", 284, 52, 160, 52),
            w("你的用时01:14:165", 244, 115, 242, 27),
            w("已完成", 64, 194, 70, 29),
            w("总金币", 62, 468, 142, 56),
            w("2,880", 82, 256, 119, 37),
            w("2,880", 64, 532, 137, 37),
            w("系列赛", 553, 226, 72, 28),
            w("分数", 553, 250, 52, 30),
            w("总计", 496, 424, 72, 43),
            w("16123", 542, 508, 118, 38),
            w("16800", 693, 506, 115, 39),
            w("蓝币", 1133, 258, 49, 18, 0.78),
            w("250", 1077, 440, 39, 21, 0.99),
            w("继续", 1025, 636, 56, 32, 0.99),
        ]
        seen = catalog.read(Observation(1, 0.0, frame, tuple(base_rows)))
        self.assertEqual((seen.page, seen.risk.level), ("rewards", Risk.CLEAR))
        self.assertEqual(list(seen.read.controls), ["继续"])

        # Negative 1: non-blue card background (e.g. yellow/dark shop box) -> MUST keep Risk.NOUN!
        dark_card = frame.copy()
        cv2.rectangle(dark_card, (1010, 255), (1182, 475), (40, 40, 40), -1)
        self.assertEqual(catalog.read(Observation(2, 1.0, dark_card, tuple(base_rows))).risk.level, Risk.NOUN)

        # Negative 2: adjacent word next to 蓝币 ("消耗 蓝币") -> MUST NOT explain!
        adj_rows = (*base_rows, w("消耗", 1075, 258, 45, 18))
        self.assertGreaterEqual(catalog.read(Observation(3, 2.0, frame, adj_rows)).risk.level, Risk.NOUN)

        # Negative 3: extra spending/price/confirmation word anywhere -> MUST NOT explain!
        for bad_word in ("购买", "¥30", "确认", "蓝币"):
            bad = catalog.read(Observation(4, 3.0, frame, (*base_rows, w(bad_word, 400, 350, 80, 28))))
            self.assertGreaterEqual(bad.risk.level, Risk.NOUN, bad_word)

    def test_merged_existing_clear_tokens_accounted_without_allowing_new_chars_or_risk(self):
        from ma9_agent.engine.evidence import Sighting
        from ma9_agent.engine.gateway import unexplained

        frame = np.full((720, 1280, 3), 24, np.uint8)
        w = lambda text, x, y, bw, bh, c=0.99: dict(text=text, box=[x, y, bw, bh], confidence=c)
        before_rows = (w("146", 561, 18, 41, 21), w("+", 597, 25, 17, 9))
        before = Sighting(Observation(1, 0.0, frame, before_rows), "detail")
        cells = frozenset({(28, 0), (29, 0), (30, 0), (28, 1), (29, 1), (30, 1)})
        # Exact left-to-right merge of existing Risk.CLEAR boxes ('146' + '+' -> '146+') is accounted for.
        after_ok = Sighting(Observation(2, 1.0, frame, (w("146+", 557, 12, 64, 32),)), "detail")
        self.assertIsNone(unexplained(before, after_ok, cells))
        # Adding ANY extra digit or currency symbol MUST still return "words"!
        for extra in ("146+9", "$146+", "¥146"):
            after_bad = Sighting(Observation(3, 2.0, frame, (w(extra, 557, 12, 64, 32),)), "detail")
            self.assertEqual(unexplained(before, after_bad, cells), "words", extra)

    def test_detail_top_bar_balance_store_toggle_marquee_and_decade_clock_with_strict_negatives(self):
        from ma9_agent.engine.closeup import with_difference
        from ma9_agent.engine.evidence import Sighting
        from ma9_agent.engine.gateway import unexplained

        frame = np.full((720, 1280, 3), 24, np.uint8)
        w = lambda text, x, y, bw, bh, c=0.99: dict(text=text, box=[x, y, bw, bh], confidence=c)

        # 1) Top-bar balance split/merge ('146+' <-> '146' <-> '146十'): exact digits in top bar only.
        bal_cells = frozenset({(28, 0), (29, 0), (30, 0), (28, 1), (29, 1), (30, 1)})
        b_bal = Sighting(Observation(1, 0.0, frame, (w("146+", 554, 14, 70, 28),)), "detail")
        for good in ("146", "146十", "146+", "146-"):
            self.assertIsNone(unexplained(b_bal, Sighting(Observation(2, 1.0, frame, (w(good, 556, 15, 50, 26),)), "detail"), bal_cells), good)
        for bad in ("147", "99", "146+9", "$146", "¥146"):
            self.assertEqual(unexplained(b_bal, Sighting(Observation(2, 1.0, frame, (w(bad, 556, 15, 50, 26),)), "detail"), bal_cells), "words", bad)
        # Same digits outside top bar (y=400) MUST NOT match!
        mid_cells = frozenset({(28, 20), (29, 20), (30, 20)})
        b_mid = Sighting(Observation(1, 0.0, frame, (w("146+", 554, 400, 70, 28),)), "detail")
        self.assertEqual(unexplained(b_mid, Sighting(Observation(2, 1.0, frame, (w("146", 556, 400, 50, 26),)), "detail"), mid_cells), "words")

        # 2) Top-right store/free-pack toggle ('商店' <-> '免费包！'), never spending offers or center screen.
        st_cells = frozenset({(55, 0), (56, 0), (55, 1), (56, 1)})
        b_st = Sighting(Observation(1, 0.0, frame, (w("商店", 1090, 14, 70, 30),)), "detail")
        self.assertIsNone(unexplained(b_st, Sighting(Observation(2, 1.0, frame, (w("免费包！", 1090, 14, 90, 30),)), "detail"), st_cells))
        for bad in ("购买", "¥30", "特惠礼包", "399"):
            self.assertEqual(unexplained(b_st, Sighting(Observation(2, 1.0, frame, (w(bad, 1090, 14, 90, 30),)), "detail"), st_cells), "words", bad)

        # 3) Scrolling car-name marquee & mini-card micro-font shimmer on detail page.
        mq_cells = frozenset((x, y) for x in range(8, 21) for y in range(6, 9))
        make_row = w("ASTON MARTIN", 172, 100, 155, 24)
        p1 = Sighting(Observation(1, 0.0, frame, (make_row, w("VALHALLA CONCEP", 172, 132, 230, 28))), "detail")
        p2 = Sighting(Observation(2, 0.4, frame, (make_row, w("A CONCEPT CAR", 172, 132, 190, 28))), "detail")
        p3 = Sighting(Observation(3, 0.8, frame, (make_row, w("EPT CAR", 172, 132, 102, 28))), "detail")
        proof_frames = (p3, p2, p1)
        for good_mq in ("ALHALLA CONCEPT 0", "VALHALLA CO", "VA", "VALH", "BAR"):
            a_mq = Sighting(Observation(4, 1.1, frame, (make_row, w(good_mq, 172, 132, 180, 28))), "detail")
            self.assertIsNone(unexplained(p3, a_mq, mq_cells, proof_frames=proof_frames), good_mq)
        for bad_mq in ("$99", "399", "12", "BUY", "BUV", "购买", "特惠", "VALHALLA 99"):
            a_bad = Sighting(Observation(4, 1.1, frame, (make_row, w(bad_mq, 172, 132, 140, 28))), "detail")
            self.assertEqual(unexplained(p3, a_bad, mq_cells, proof_frames=proof_frames), "words", bad_mq)
        # Mini-card micro-font (<=17px) must match big make/model right beside it; arbitrary/priced text rejected.
        mc_cells = frozenset((x, y) for x in range(3, 8) for y in range(7, 10))
        for good_mc, bh in (("MEATIN", 9), ("MEGT1N", 7), ("AETOW MARTIN", 9)):
            a_mc = Sighting(Observation(4, 1.1, frame, (make_row, w(good_mc, 82, 168, 45, bh))), "detail")
            self.assertIsNone(unexplained(p1, a_mc, mc_cells, proof_frames=proof_frames), good_mc)
        for bad_mc, bh in (("PROMO", 9), ("399", 9), ("BUY", 9), ("BUV", 9), ("12", 7), ("购买", 9), ("MEATIN", 24)):
            a_bad = Sighting(Observation(4, 1.1, frame, (make_row, w(bad_mc, 82, 168, 45, bh))), "detail")
            self.assertEqual(unexplained(p1, a_bad, mc_cells, proof_frames=proof_frames), "words", (bad_mc, bh))

        # 4) Decade clock tick residual ('42分20秒' -> '42分19秒' allows '29', still blocks '99'/'36' and unticked '29').
        ck_cells = frozenset((x, 30) for x in range(23, 31))
        b_ck = Sighting(Observation(1, 0.0, frame, (w("42分20秒后补充", 476, 608, 132, 23),)), "detail")
        a_tick = Sighting(Observation(2, 1.0, frame, (w("42分19秒后补充", 476, 608, 132, 23), w("29", 517, 611, 24, 19, 0.78))), "detail")
        self.assertIsNone(unexplained(b_ck, a_tick, ck_cells))
        for bad_d in ("99", "36", "12"):
            a_bad = Sighting(Observation(2, 1.0, frame, (w("42分19秒后补充", 476, 608, 132, 23), w(bad_d, 517, 611, 24, 19, 0.78))), "detail")
            self.assertEqual(unexplained(b_ck, a_bad, ck_cells), "words", bad_d)
        a_unticked = Sighting(Observation(2, 1.0, frame, (w("42分20秒后补充", 476, 608, 132, 23), w("29", 517, 611, 24, 19, 0.78))), "detail")
        self.assertEqual(unexplained(b_ck, a_unticked, ck_cells), "words")

        # 5) with_difference mute_diff clears ONLY the muted strip in bottom diff panel; top picture & crown untouched.
        before_im = np.full((720, 1280, 3), 50, np.uint8)
        after_im = before_im.copy()
        after_im[120:160, 170:400] = 200  # Marquee strip
        after_im[10:50, 230:310] = 200    # Crown area (must NEVER be muted)
        stacked, _ = with_difference(before_im, after_im, [(165, 115, 445, 165), (225, 5, 315, 55)],
                                     mute_diff=[(165, 118, 445, 166)])
        self.assertTrue(np.all(stacked[120:160, 170:400] == 200))           # Top (shown) intact!
        self.assertTrue(np.all(stacked[720 + 120:720 + 160, 170:400] == 128))  # Bottom marquee muted!
        self.assertTrue(np.all(stacked[720 + 10:720 + 50, 230:310] == 255))    # Bottom crown diff 100% active!

    def test_huawei_sdk_splash_ad_dismisses_only_via_verified_x_and_rejects_risk(self):
        from ma9_agent import huawei_overlay

        # Synthesize a dark 720p canvas containing the exact Huawei SDK circular X and unchecked box silhouettes.
        frame = np.full((720, 1280, 3), 18, np.uint8)
        cx, cy = 910, 223
        frame[cy - 16:cy + 16, cx - 16:cx + 16][huawei_overlay._CLOSE > 0] = (160, 160, 160)
        bx, by = 848, 511
        frame[by - 10:by + 10, bx - 10:bx + 10][huawei_overlay._EMPTY > 0] = (160, 160, 160)
        rows = (
            dict(text="你的10花币", confidence=0.99, box=[538, 382, 163, 37]),
            dict(text="□本应用今日不再展示", confidence=0.99, box=[836, 498, 201, 24]),
        )
        catalog = PageCatalog(multiplayer_pages(pages_mod.ROOT))
        seen = catalog.read(Observation(1, 0.0, frame, rows))
        self.assertEqual((seen.page, seen.facts.get("reason")), ("purchase", "huawei_sdk_ad"))
        self.assertTrue(seen.spec.modal and seen.spec.hazard)
        self.assertEqual(list(seen.read.controls), ["X"])
        self.assertEqual(seen.read.controls["X"].point, (910, 223))

        # Negative 1: spending / price / confirmation words MUST reject huawei_sdk_ad!
        for bad in ("购买", "¥30", "$99", "确认", "蓝币"):
            bad_seen = catalog.read(Observation(2, 1.0, frame, (*rows, dict(text=bad, confidence=0.99, box=[560, 420, 80, 28]))))
            self.assertNotEqual(bad_seen.facts.get("reason"), "huawei_sdk_ad", bad)
        # Negative 2: missing label or erased circular X MUST reject huawei_sdk_ad!
        self.assertIsNone(catalog.read(Observation(3, 2.0, frame, rows[:1])).page)
        no_x = frame.copy()
        no_x[cy - 20:cy + 20, cx - 20:cx + 20] = 18
        self.assertIsNone(catalog.read(Observation(4, 3.0, no_x, rows)).page)

    def test_rotating_garage_allows_unchanged_tolerated_glyph_but_blocks_new_risk(self):
        from pathlib import Path
        import tempfile
        from ma9_agent.engine.evidence import Control, PageRead, PageSpec
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger

        base_frame = np.full((720, 1280, 3), 24, np.uint8)
        anim_frame = base_frame.copy()
        cv2.rectangle(anim_frame, (160, 560), (260, 660), (220, 220, 220), -1)  # Car card shimmer
        back_ctrl = Control("返回", (38, 29), (44, 36))
        spec_g = PageSpec("garage", lambda o: PageRead(("garage",), {}, {"返回": back_ctrl}), rotating=True)
        cat = PageCatalog([spec_g])

        glyph_row = dict(text="¥", confidence=0.9, box=[300, 300, 20, 20])
        card_a = dict(text="CAR_A", confidence=0.99, box=[170, 580, 70, 24])
        card_b = dict(text="CAR_B", confidence=0.99, box=[170, 580, 70, 24])
        offer_row = dict(text="购买", confidence=0.99, box=[600, 300, 60, 28])

        class FakeClock:
            t = 0.0
            def monotonic(self): return self.t
            def wall(self): return self.t
            def sleep(self, s): self.t += s

        def run_case(extra_on_anim):
            clock = FakeClock()
            frames = [base_frame, base_frame, base_frame, base_frame, anim_frame, anim_frame]
            idx = [0]
            tapped = []
            def cap():
                f = frames[min(idx[0], len(frames) - 1)]
                idx[0] += 1
                return f
            def rec(f):
                clock.sleep(0.31)
                if f is anim_frame:
                    return [glyph_row, card_b, *extra_on_anim]
                return [glyph_row, card_a]
            obs = Observer(cap, rec, cat, clock, lambda: False, parts=lambda f, p, s: [card_b])
            with tempfile.TemporaryDirectory() as td:
                gw = Gateway(obs, lambda x, y: tapped.append((x, y)) or True, StartLedger(Path(td) / "s.jsonl", clock.wall))
                for _ in range(3):
                    gw.look()
                res = gw.press("返回", Effect.BACK)
            return res, tapped

        # Pre-existing tolerated lone '¥' glyph with animated car card -> BACK succeeds cleanly!
        res_ok, taps_ok = run_case([])
        self.assertTrue(res_ok.dispatched, res_ok)
        self.assertEqual(len(taps_ok), 1)
        # Newly appearing spending word ('购买') on animated frame -> MUST STILL BLOCK!
        res_bad, taps_bad = run_case([offer_row])
        self.assertFalse(res_bad.dispatched, res_bad)
        self.assertEqual(taps_bad, [])

    def test_club_milestone_blue_token_card_notice_dismisses_across_sheen_and_blocks_real_spend(self):
        from pathlib import Path
        import tempfile
        from ma9_agent.engine.evidence import PageCatalog, Risk
        from ma9_agent.engine.gateway import Effect, Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.mp_pages import multiplayer_pages

        class FakeClock:
            t = 100.0
            def monotonic(self): return self.t
            def wall(self): return self.t
            def sleep(self, dt): self.t += dt

        def make_club_frame(*, blue_card=True, right_sheen=False):
            f = np.full((720, 1280, 3), 24, np.uint8)
            f[554:640, 294:612] = (248, 248, 248)  # White '稍后领取' button
            f[554:640, 668:986] = (225, 250, 245) if right_sheen else (15, 235, 210)
            if blue_card:
                f[250:430, 572:708] = (175, 115, 30)  # BGR blue token card artwork (B-R > 35, B > 80)
            else:
                f[250:430, 572:708] = (40, 120, 180)  # Warm orange/brown non-blue card
            return f

        w = lambda text, x, y, bw, bh, c=0.99: dict(text=text, box=[x, y, bw, bh], confidence=c)
        base_rows = [
            w("稍后领取", 398, 581, 106, 33),
            w("你的俱乐部达成了", 510, 74, 252, 39),
            w("XPF", 557, 207, 36, 24),
            w("该里程碑！", 560, 109, 145, 33),
            w("1,041,888", 590, 205, 139, 27),
            w("▲ 368", 592, 467, 96, 33),
            w("368", 620, 399, 38, 25),
            w("蓝币", 672, 255, 37, 15),
            w("前往领奖", 758, 577, 136, 42),
        ]
        cat = PageCatalog(multiplayer_pages(pages_mod.ROOT))

        # 1) Verified blue-token club milestone card: page='notice', risk=CLEAR, target='稍后领取'
        f_normal = make_club_frame(blue_card=True, right_sheen=False)
        f_sheen = make_club_frame(blue_card=True, right_sheen=True)
        seen = cat.read(Observation(1, 0.0, f_normal, tuple(base_rows)))
        self.assertEqual(seen.page, "notice")
        self.assertEqual(seen.risk.level, Risk.CLEAR)
        self.assertEqual(seen.raw.level, Risk.NOUN)
        self.assertEqual(seen.read.controls["关闭"].label, "稍后领取")

        # 2) Across slow OCR + right-button sheen + '蓝市'/'蓝币' ribbon OCR jitter, Gateway taps '稍后领取'
        rows_typo = [w("蓝市", 672, 255, 37, 15) if r["text"] == "蓝币" else r for r in base_rows]
        clock = FakeClock()
        tapped = []
        seq = [f_typo := f_sheen, f_normal, f_sheen, f_normal, f_sheen, f_normal]
        idx = [0]
        def cap():
            f = seq[min(idx[0], len(seq) - 1)]
            idx[0] += 1
            clock.sleep(0.02)
            return f
        def rec(f):
            clock.sleep(0.31)
            return list(rows_typo if f is f_typo else base_rows)
        obs = Observer(cap, rec, cat, clock, lambda: False, parts=lambda f, p, s: [w("前往领奖", 758, 577, 136, 42)])
        with tempfile.TemporaryDirectory() as td:
            gw = Gateway(obs, lambda x, y: tapped.append((x, y)) or True, StartLedger(Path(td) / "s.jsonl", clock.wall))
            for _ in range(3):
                gw.look()
            res = gw.press("关闭", Effect.DISMISS)
        self.assertTrue(res.dispatched, res)
        self.assertEqual(len(tapped), 1)
        self.assertTrue(395 <= tapped[0][0] <= 510 and 575 <= tapped[0][1] <= 620, tapped)

        # 3) Negative checks: non-blue card pixels, spending verb, second '蓝币' on button, or price MUST NOT explain!
        seen_non_blue = cat.read(Observation(2, 1.0, make_club_frame(blue_card=False), tuple(base_rows)))
        self.assertIsNone(seen_non_blue.page)
        for bad_row in (
            w("消耗", 520, 255, 48, 22),
            w("购买", 758, 577, 60, 30),
            w("蓝币", 760, 580, 48, 24),
            w("¥6", 820, 580, 44, 26),
        ):
            bad_seen = cat.read(Observation(3, 2.0, f_normal, tuple([*base_rows, bad_row])))
            self.assertIsNone(bad_seen.page, bad_row)

    def test_centered_emote_trade_receipt_explains_caption_across_foil_glow_and_blocks_real_price(self):
        from pathlib import Path
        import tempfile
        from unittest import mock
        from ma9_agent.engine.evidence import PageCatalog, Risk
        from ma9_agent.engine.gateway import Effect, Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.mp_pages import multiplayer_pages

        rng = np.random.default_rng(771)

        def make_emote_frame(*, x_card=637, glow=0, yellow_buy_btn=False):
            f = np.full((720, 1280, 3), 24, np.uint8)
            f[619:693, 1040:1250] = 255  # White '继续' button
            f[224:474, x_card - 354:x_card - 198] = np.clip(
                rng.integers(20, 220, (250, 156, 3), np.uint8).astype(np.int16) + glow, 0, 255
            ).astype(np.uint8)
            f[246:421, x_card - 100:x_card + 100] = rng.integers(30, 235, (175, 200, 3), np.uint8)
            f[212:232, x_card + 33:x_card + 107] = 246  # White '表情符号' ribbon
            f[495:514, x_card - 41:x_card + 41] = (90, 28, 246)  # Pink '交易价格:' pill
            if yellow_buy_btn:
                f[610:685, 520:760] = (15, 230, 215)
            return f

        w = lambda text, cx, cy, bw, bh, c=0.99: dict(text=text, box=[round(cx - bw / 2), round(cy - bh / 2), bw, bh], confidence=c)
        base_rows = [
            w("恭喜!", 628, 49, 109, 52, 0.97),
            w("你获得了这些奖励", 639, 90, 210, 28, 1.0),
            w("表情符号", 709, 223, 74, 24, 0.99),
            w("交易价格：", 637, 503, 86, 28, 0.99),
            w("250", 639, 527, 69, 28, 0.99),
            w("继续", 1153, 658, 62, 37, 1.0),
        ]
        rows_with_bezel = [*base_rows, w("5", 575, 6, 12, 8, 0.34)]
        cat = PageCatalog(multiplayer_pages(pages_mod.ROOT))
        f1 = make_emote_frame(x_card=637, glow=0)
        f2 = make_emote_frame(x_card=637, glow=28)

        with mock.patch("ma9_agent.currency_guard.red_trade_icon", return_value=618):
            seen1 = cat.read(Observation(1, 0.0, f1, tuple(base_rows)))
            seen2 = cat.read(Observation(2, 0.5, f2, tuple(rows_with_bezel)))
            self.assertEqual(seen1.page, "receipt")
            self.assertEqual(seen1.risk.level, Risk.CLEAR)
            self.assertEqual(seen1.raw.level, Risk.ASK)
            self.assertEqual(seen2.page, "receipt")
            self.assertEqual(seen2.risk.level, Risk.CLEAR)

            # Gateway dispatches '继续' across pulsing foil glow on slow in_parts OCR
            class FakeClock:
                t = 50.0
                def monotonic(self): return self.t
                def wall(self): return self.t
                def sleep(self, dt): self.t += dt

            clock = FakeClock()
            tapped = []
            seq = [f1, f2, f1, f2, f1, f2]
            idx = [0]
            def cap():
                fr = seq[min(idx[0], len(seq) - 1)]
                idx[0] += 1
                clock.sleep(0.02)
                return fr
            def rec(fr):
                clock.sleep(0.31)
                return list(rows_with_bezel if fr is f2 else base_rows)
            obs = Observer(cap, rec, cat, clock, lambda: False, parts=lambda fr, p, s: [w("111", 392, 495, 28, 14, 0.31)])
            with tempfile.TemporaryDirectory() as td:
                gw = Gateway(obs, lambda x, y: tapped.append((x, y)) or True, StartLedger(Path(td) / "s.jsonl", clock.wall))
                for _ in range(3):
                    gw.look()
                res = gw.press("继续", Effect.CONTINUE)
            self.assertTrue(res.dispatched, res)
            self.assertEqual(len(tapped), 1)

            # Negative checks: coloured shop button, extra price, confirmation word, or missing red T MUST keep Risk >= ASK!
            seen_shop = cat.read(Observation(3, 1.0, make_emote_frame(yellow_buy_btn=True), tuple(base_rows)))
            self.assertGreaterEqual(seen_shop.risk.level, Risk.ASK)
            for bad in (
                w("购买", 560, 640, 60, 30),
                w("¥12", 560, 640, 52, 28),
                w("取消", 400, 658, 60, 34),
                w("30", 514, 497, 36, 22, 0.45),
            ):
                bad_seen = cat.read(Observation(4, 2.0, f1, tuple([*base_rows, bad])))
                self.assertGreaterEqual(bad_seen.risk.level, Risk.ASK, bad)
        with mock.patch("ma9_agent.currency_guard.red_trade_icon", return_value=None):
            no_t = cat.read(Observation(5, 3.0, f1, tuple(base_rows)))
            self.assertGreaterEqual(no_t.risk.level, Risk.ASK)

    def test_detail_left_mailbox_badge_garage_shutter_icon_and_marquee_tail_pass_without_weakening_buy_veto(self):
        from ma9_agent.engine.evidence import Sighting
        from ma9_agent.engine.gateway import Proof, changed_cells, unexplained

        f1 = np.full((720, 1280, 3), 28, np.uint8)
        # Static garage shutter bars at (1162..1194, 124..154)
        f1[124:154, 1162:1194] = 220
        f1[130:133, 1168:1188] = 30
        f1[140:143, 1168:1188] = 30
        f2 = f1.copy()
        # Bouncing green [!] corner dot at (1198..1216, 104..122) & left mailbox [!] at (22..46, 308..332)
        f1[108:122, 1198:1214] = (20, 240, 120)
        f2[103:117, 1198:1214] = (20, 240, 120)
        f1[312:332, 22:44] = (20, 220, 245)
        f2[306:326, 22:44] = (20, 220, 245)
        f3 = f1.copy()
        f3[309:329, 22:44] = (20, 220, 245)

        w = lambda text, x, y, bw, bh, c=0.95: dict(text=text, box=[x, y, bw, bh], confidence=c)
        s1 = Sighting(Observation(1, 0.0, f1, (w("VALHALLA CONCEPT", 170, 133, 235, 27), w("福", 1168, 115, 42, 41, 0.05))), "detail")
        s2 = Sighting(Observation(2, 0.3, f2, (w("LHALLA CONCEPT CA", 170, 133, 235, 27),)), "detail")
        s3 = Sighting(Observation(3, 0.6, f3, (w("A CONCEPT CAR", 170, 133, 198, 27),)), "detail")
        from ma9_agent.engine.evidence import Control
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            gw = Gateway(Observer(lambda: f1, lambda _: [], mock.Mock(), mock.Mock(), lambda: False),
                         lambda *_: True, StartLedger(Path(td) / "s.jsonl", lambda: 0.0))
            proof = Proof(s1, Control("开始", (1107, 648)), (s3, s2, s1), 0.6)
            dm = gw._detail_motion(proof)

        cells = changed_cells(f1, f2)
        after_ok = Sighting(Observation(4, 0.8, f2, (
            w("CAR", 172, 133, 52, 27),
            w("自", 1165, 115, 48, 38, 0.93),
            w("0", 21, 311, 25, 25, 0.85),
        )), "detail")
        self.assertIsNone(unexplained(s1, after_ok, cells, moving=dm, proof_frames=(s1, s2, s3)))

        # Negative checks: 'BUY'/'BUV' in marquee or altered shutter pixels MUST still return 'words'!
        mq_cells = cells | frozenset((x, y) for x in range(8, 13) for y in range(6, 9))
        for bad_word in ("BUY", "BUV"):
            after_buy = Sighting(Observation(5, 0.9, f2, (w(bad_word, 172, 133, 52, 27),)), "detail")
            self.assertEqual(unexplained(s1, after_buy, mq_cells, moving=dm, proof_frames=(s1, s2, s3)), "words", bad_word)
        f2_tampered = f2.copy()
        f2_tampered[126:150, 1166:1190] = 0
        after_tampered = Sighting(Observation(6, 1.0, f2_tampered, (w("自", 1165, 115, 48, 38, 0.93),)), "detail")
        self.assertEqual(unexplained(s1, after_tampered, changed_cells(f1, f2_tampered), moving=dm, proof_frames=(s1, s2, s3)), "words")

        # Partial reread taking 0.32s (> AGED=0.25s) records ocr_done so own compute does not self-expire into keeps_changing.
        class SlowPartsClock:
            t = 200.0
            def monotonic(self): return self.t
            def wall(self): return self.t
            def sleep(self, dt): self.t += dt

        p_clock = SlowPartsClock()
        p_taps = []
        fa = np.full((720, 1280, 3), 28, np.uint8)
        fb = fa.copy()
        fb[135:150, 200:260] = 90  # Inside scrolling marquee lively box
        d_rows = [w("VALHALLA CONCEPT", 170, 133, 235, 27), w("开始", 1074, 628, 67, 41)]
        d_spec = PageSpec("detail", lambda o: PageRead(("d",), {}, {"发车": Control("开始", (1107, 648))}),
                          lively=(((170, 120, 435, 162), "left", "top"),))
        d_cat = PageCatalog((d_spec,))
        toggle = [0]
        def p_cap():
            toggle[0] += 1
            p_clock.sleep(0.015)
            return fb if toggle[0] > 4 else fa
        def p_rec(_f):
            p_clock.sleep(0.22)
            return list(d_rows)
        def p_parts(_f, _places, _sc):
            p_clock.sleep(0.17)  # Two scales = 0.34s > AGED(0.25s)
            return [w("VALHALLA CONCEPT", 170, 133, 235, 27)]
        p_obs = Observer(p_cap, p_rec, d_cat, p_clock, lambda: False, parts=p_parts)
        with tempfile.TemporaryDirectory() as td:
            p_led = StartLedger(Path(td) / "sp.jsonl", p_clock.wall)
            p_gw = Gateway(p_obs, lambda x, y: p_taps.append((x, y)) or True, p_led)
            for _ in range(3):
                p_gw.look()
            permit = p_led.reserve("classic", before=(100, 200))
            res_p = p_gw.press("发车", Effect.START_RACE, permit)
        self.assertTrue(res_p.dispatched, res_p)
        self.assertEqual(len(p_taps), 1)

        # Non-maxed car wildcard [★ 9 | i] glow (475..565, 145..225) lies OUTSIDE static _CAR_GLOW (preserving 312 cells)
        # and is dynamically discovered by 3-frame _detail_self_motion, while any new price/word there still fails.
        from ma9_agent.engine.gateway import lively_cells
        detail_spec = next(sp for sp in multiplayer_pages() if sp.name == "detail")
        f_star1 = np.full((720, 1280, 3), 28, np.uint8)
        f_star2 = f_star1.copy()
        f_star3 = f_star1.copy()
        f_star1[160:210, 490:545] = (30, 185, 240)
        f_star2[160:210, 490:545] = (55, 220, 255)
        f_star3[160:210, 490:545] = (42, 200, 248)
        f_star1[624:645, 360:390] = (20, 240, 120)
        f_star2[620:641, 360:390] = (20, 240, 120)
        f_star3[622:643, 360:390] = (20, 240, 120)
        star_cells = changed_cells(f_star1, f_star2)
        s_star1 = Sighting(Observation(10, 0.0, f_star1, (w("9", 512, 168, 18, 26),)), "detail", spec=detail_spec)
        s_star2 = Sighting(Observation(11, 0.2, f_star2, (w("9", 512, 168, 18, 26),)), "detail", spec=detail_spec)
        s_star3 = Sighting(Observation(12, 0.4, f_star3, (w("9", 512, 168, 18, 26),)), "detail", spec=detail_spec)
        with tempfile.TemporaryDirectory() as td:
            gw_star = Gateway(Observer(lambda: f_star1, lambda _: [], mock.Mock(), mock.Mock(), lambda: False),
                              lambda *_: True, StartLedger(Path(td) / "ss.jsonl", lambda: 0.0))
            dm_star = gw_star._detail_motion(Proof(s_star1, Control("开始", (1107, 648)), (s_star3, s_star2, s_star1), 0.4))
        self.assertTrue(bool(star_cells - lively_cells(s_star1)))  # Not hardcoded in static _CAR_GLOW!
        self.assertTrue(star_cells.issubset(dm_star), star_cells - dm_star)
        self.assertIsNone(unexplained(s_star1, s_star2, star_cells, moving=dm_star, proof_frames=(s_star1, s_star2, s_star3)))
        for bad_star in ("$9", "BUY", "BUV", "购买", "确定", "特惠", "399", "#99"):
            s_star2_bad = Sighting(Observation(13, 0.5, f_star2, (w(bad_star, 495, 168, 48, 26),)), "detail", spec=detail_spec)
            self.assertEqual(unexplained(s_star1, s_star2_bad, star_cells, moving=dm_star,
                                         proof_frames=(s_star1, s_star2, s_star3)), "words", bad_star)


class DetailThreeLayerStartGateTests(unittest.TestCase):
    """Architectural tests for the 3-layer detail START_RACE gate:
    1) Full-screen static-zone pixel sentinel (0 blind spots outside critical ROIs);
    2) Critical decision ROIs (Start, Fuel, TouchDrive, Wallet) via direct MAA local crop + verification;
    3) Constrained 3-frame peripheral self-motion discovery + zero-new-risk/price/number/button + per-component
       new_strokes + ocr_done proof timing anchor.
    """

    def test_multi_block_small_animations_self_motion_and_maa_roi_pass_in_one_reread(self):
        from pathlib import Path
        import tempfile
        from ma9_agent.engine.closeup import read_difference
        from ma9_agent.engine.gateway import PULSE, changed_cells, new_strokes
        from ma9_agent.engine.ledger import StartLedger

        base, base_rows = pages_mod.shot(pages_mod.J50)
        w = lambda text, x, y, bw, bh, c=0.95: dict(text=text, box=[x, y, bw, bh], confidence=c)

        # 1) Per-component new_strokes: 5 separate peripheral corners each gain ~10 edge pixels (sum ~50 >= 24,
        #    but each independent component < 24) -> new_strokes == 0; one compact "$99" (>= 24 in 1 component) -> > 0.
        multi = base.copy()
        for sx, sy in ((30, 315), (90, 95), (370, 8), (610, 8), (370, 635)):
            cv2.line(multi, (sx, sy), (sx + 4, sy), (250, 250, 250), 1)
        self.assertEqual(new_strokes(base, multi, changed_cells(base, multi)), 0)
        one_price = base.copy()
        cv2.putText(one_price, "$99", (500, 360), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        self.assertGreater(new_strokes(base, one_price, changed_cells(base, one_price)), 0)

        # 2) read_difference drops 3x-diff decorative ghosts ('自', '八', 'ayI') in self_moving_places,
        #    while strictly keeping digits, currency symbols, risk words, and spend typos ('BUV', '99', '¥6', '购买').
        sm_place = ((60, 78, 170, 204),)
        for ghost in ("自", "三", "八", "ayI"):
            self.assertEqual(read_difference([w(ghost, 90, 120 + 720, 24, 18, 0.82)], 720, self_moving_places=sm_place), [])
        for threat in ("¥6", "$9", "99", "12", "BUY", "BUV", "购买", "特惠", "确定"):
            kept = read_difference([w(threat, 90, 120 + 720, 36, 18, 0.82)], 720, self_moving_places=sm_place)
            self.assertEqual(len(kept), 1, threat)

        # 3) Full end-to-end START_RACE with:
        #    - Non-maxed [★ 9 | i] badge at (490..545, 160..210) (outside static _CAR_GLOW)
        #    - 28px top-bar [!] bounce at (368..386, 4..26) & (604..622, 4..26)
        #    - Rolling garage shutter (1162..1194, 124..154), mini-card shimmer (80..150, 100..160), mailbox [!]
        #    - Pulsing Start button triggering direct MAA local crop `roi(frame, ...)`
        #    - `proof.at = ocr_done` anchor preventing redundant rereads across _prove -> arm -> _confirm -> _send!
        frames = []
        for i in range(5):
            im = base.copy()
            # Clean white+navy shutter button + bouncing [!]
            im[124:154, 1162:1194] = 225
            im[130 + (i % 2):133 + (i % 2), 1168:1188] = 28
            im[104 + (i % 3) * 2:116 + (i % 3) * 2, 1198:1212] = (20, 240, 120)
            # Non-maxed [★ 9 | i] outside static _CAR_GLOW
            if i >= 0:
                im[160:208, 295:365] = (30 + 8 * i, 70 + 8 * i, 150)
            im[160:208, 492:542] = (25 + 12 * i, 180 + 10 * i, 245)
            # 28px top-bar [!] dots + left mailbox [!] + mini-card shimmer + subtle Start button pulse
            im[4 + (i % 3) * 3:18 + (i % 3) * 3, 370:384] = (20, 230, 250)
            im[4 + (i % 3) * 3:18 + (i % 3) * 3, 606:620] = (40, 60, 245)
            im[308 + (i % 3) * 2:326 + (i % 3) * 2, 24:42] = (20, 225, 245)
            im[105 + i * 3:115 + i * 3, 85:145] = cv2.addWeighted(
                im[105 + i * 3:115 + i * 3, 85:145], 0.75, np.full((10, 60, 3), 245, np.uint8), 0.25, 0
            )
            # Subtle rim shimmer inside Start decision ROI (968..1248, 602..698) keeps button lime face intact
            im[608:616, 1020:1190] = np.clip(im[608:616, 1020:1190].astype(int) + (i % 2) * 28, 0, 255).astype(np.uint8)
            frames.append(im)

        clock = VirtualClock()
        idx, part_calls, roi_calls, taps = [0], [0], [], []

        def cap():
            clock.sleep(0.015)
            im = frames[min(idx[0], len(frames) - 1)]
            idx[0] += 1
            return im

        def rec(_f):
            clock.sleep(0.27)  # > AGED (0.25s), so _prove performs mandatory post-OCR glance + reread
            return [*base_rows, w("9", 508, 168, 18, 24), w("05", 300, 161, 57, 30, 0.90)]

        def parts(_f, places, _scale):
            part_calls[0] += 1
            clock.sleep(0.06)
            # Real closeup OCR reads existing printed words in `places` plus any decorative contour pseudo-words
            # (including real PP-OCRv5 Valkyrie wildcard '05' -> '5' + weak 0.45 '0J6' echo):
            pseudo = [
                w("9", 508, 168, 18, 24),
                w("5", 329, 170, 17, 17, 0.99),
                w("0J6", 295, 165, 69, 30, 0.45),
                w("自", 1166, 120, 28, 30, 0.88),
                w("ayI", 95, 112, 26, 14, 0.62),
                w("FERRAR", 88, 92, 42, 10, 0.74),
                w("图纸", 136, 86, 26, 11, 0.84),
                w("0", 25, 310, 18, 18, 0.93),
                w("!", 372, 6, 12, 16, 0.75),
            ]
            return [
                r for r in (*base_rows, *pseudo)
                if any(l < r["box"][0] + r["box"][2] and r["box"][0] < r_
                       and t < r["box"][1] + r["box"][3] and r["box"][1] < b
                       for l, t, r_, b in places)
            ]

        def roi_read(_f, roi_xywh):
            roi_calls.append(roi_xywh)
            clock.sleep(0.01)
            return [r for r in base_rows if r["text"] == "开始"]

        cat = PageCatalog(multiplayer_pages(pages_mod.ROOT, None, roi_read))
        with tempfile.TemporaryDirectory() as td:
            led = StartLedger(Path(td) / "s3.jsonl", clock.wall)
            obs = Observer(cap, rec, cat, clock, lambda: False, parts=parts, roi=roi_read)
            gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, led)
            for _ in range(3):
                gw.look()
            permit = led.reserve("classic", before=(22606, 17743118))
            permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
            res = gw.press("发车", Effect.START_RACE, permit)

        self.assertTrue(res.dispatched, res)
        self.assertEqual(len(taps), 1)
        self.assertTrue(roi_calls, "Start critical ROI must be verified via direct MAA local crop reader")
        # Because proof.at is anchored to ocr_end after _prove's reread, _confirm and _send do NOT loop rereads!
        self.assertLessEqual(part_calls[0], 2, part_calls[0])

        # 4) Split 4-digit performance score ('4.', '.7', '709') never mistakes fragment 709 for the car's score,
        #    and recovers 4709 cleanly via Layer 2 MAA local crop `read_part`!
        split_rows = [
            *(r for r in base_rows if r["text"] != "3,229"),
            w("4.", 952, 128, 24, 22, 0.988),
            w(".7", 968, 128, 29, 25, 0.882),
            w("709", 989, 127, 44, 29, 0.970),
        ]
        cat_no_roi = PageCatalog(multiplayer_pages(pages_mod.ROOT))
        self.assertIsNone(cat_no_roi.read(Observation(1, 0.0, base, tuple(split_rows))).facts["score"])
        cat_with_roi = PageCatalog(multiplayer_pages(
            pages_mod.ROOT, None, lambda _im, _roi: [w("4,709", 947, 124, 89, 33, 0.996)]
        ))
        self.assertEqual(cat_with_roi.read(Observation(1, 0.0, base, tuple(split_rows))).facts["score"], 4709)

    def test_negative_static_sentinel_and_self_motion_risk_zero_tolerance(self):
        """Negative redline suite: any static-zone surprise (popup, dim veil, BUY, $99, pale_price) OR any price/risk
        appearing inside a 3-frame self-moving zone MUST 100% block START_RACE (0 taps)."""
        from pathlib import Path
        import tempfile
        from ma9_agent.engine.gateway import PULSE
        from ma9_agent.engine.ledger import StartLedger

        base, base_rows = pages_mod.shot(pages_mod.J50)
        w = lambda text, x, y, bw, bh, c=0.95: dict(text=text, box=[x, y, bw, bh], confidence=c)

        # Build 4 frames where [★ 9 | i] at (492..542, 160..208) IS moving across frames 0..3.
        clean_stream = []
        for i in range(4):
            im = base.copy()
            if i >= 0:
                im[160:208, 295:365] = (30 + 8 * i, 70 + 8 * i, 150)
            im[160:208, 492:542] = (25 + 12 * i, 180 + 10 * i, 245)
            clean_stream.append(im)

        # Scenario A: Sudden change in a previously STATIC area outside fixed critical ROIs (e.g. center modal core,
        # static upper-mid background, or dimmed modal veil) -> blocked immediately by Layer 1 sentinel!
        modal_box = clean_stream[-1].copy()
        cv2.rectangle(modal_box, (420, 290), (840, 470), (38, 20, 95), -1)
        static_peripheral_surprise = clean_stream[-1].copy()
        cv2.putText(static_peripheral_surprise, "BUY", (760, 145), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
        dim_veil = (clean_stream[-1] * 0.78).astype(np.uint8)
        faint_crown = pages_mod.pale_price(clean_stream[-1])

        # Scenario B: Price, spend word, confirmation, or multi-digit number appearing INSIDE the 3-frame self-moving
        # [★ 9 | i] zone (492..542, 160..208)!
        in_moving_frame = clean_stream[-1].copy()
        cv2.putText(in_moving_frame, "$99", (495, 195), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (255, 255, 255), 2)

        cases = [
            ("modal_core_popup", modal_box, []),
            ("static_outside_critical_roi_buy", static_peripheral_surprise, [w("BUY", 760, 125, 55, 24)]),
            ("dim_popup_veil", dim_veil, []),
            ("pale_price_on_crown", faint_crown, [w("¥6", 246, 28, 24, 18, 0.55)]),
            ("price_inside_self_moving", in_moving_frame, [w("$99", 495, 175, 44, 22)]),
            ("number_inside_self_moving", in_moving_frame, [w("99", 495, 175, 34, 22)]),
            ("buy_typo_inside_self_moving", in_moving_frame, [w("BUV", 495, 175, 44, 22)]),
            ("cn_spend_inside_self_moving", in_moving_frame, [w("购买", 495, 175, 44, 22)]),
            ("cn_promo_inside_self_moving", in_moving_frame, [w("特惠", 495, 175, 44, 22)]),
        ]

        cat = PageCatalog(multiplayer_pages(pages_mod.ROOT))
        for name, attack_frame, extra_rows in cases:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as td:
                clock = VirtualClock()
                idx, taps = [0], []
                seq_frames = [*clean_stream, attack_frame, attack_frame]

                def cap(seq_frames=seq_frames, idx=idx, clock=clock):
                    clock.sleep(0.015)
                    im = seq_frames[min(idx[0], len(seq_frames) - 1)]
                    idx[0] += 1
                    return im

                def rec(im, attack_frame=attack_frame, extra_rows=extra_rows, clock=clock):
                    clock.sleep(0.28)
                    rows = [*base_rows, w("9", 508, 168, 18, 24)]
                    return [*rows, *extra_rows] if im is attack_frame else rows

                def parts(im, _places, _sc, extra_rows=extra_rows, clock=clock):
                    clock.sleep(0.05)
                    return [w("9", 508, 168, 18, 24), *extra_rows]

                led = StartLedger(Path(td) / "sn.jsonl", clock.wall)
                obs = Observer(cap, rec, cat, clock, lambda: False, parts=parts)
                gw = Gateway(obs, lambda x, y, taps=taps: taps.append((x, y)) or True, led)
                for _ in range(3):
                    gw.look()
                permit = led.reserve("classic", before=(22606, 17743118))
                permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
                res = gw.press("发车", Effect.START_RACE, permit)
                self.assertFalse(res.dispatched, (name, res))
                self.assertEqual(taps, [], name)

    def test_daily_event_ticketed_start_button_and_static_icons_pass_but_changed_cost_blocks(self):
        from ma9_agent.engine.evidence import Sighting
        from ma9_agent.engine.gateway import _box_cells, changed_cells, unexplained

        f1 = np.full((720, 1280, 3), 26, np.uint8)
        f2 = f1.copy()
        f2[162:192, 174:260] = (90, 180, 220)  # Maxed '最高' gold foil shimmer
        w = lambda text, x, y, width=60, height=28, conf=0.99: dict(
            text=text, confidence=conf, box=[x, y, width, height]
        )
        base = (
            w("41,643+", 700, 16, 104, 24),
            w("28,202,058+", 860, 16, 133, 22),
            w("KTM", 174, 102, 48, 22),
            w("X-BOW GTX", 174, 132, 138, 26),
            w("最高", 210, 166, 48, 24),
            w("6/6", 517, 648, 53, 30),
            w("TOUCHDRIVE", 820, 615, 132, 22),
            w("开", 832, 650, 36, 28),
            w("开始A0", 1045, 620, 123, 54),
        )
        before = Sighting(Observation(1, 0.0, f1, base), "detail")
        cells = changed_cells(f1, f2) | _box_cells((1030, 615, 1190, 680), f2.shape) | _box_cells((1025, 150, 1095, 220), f2.shape) | _box_cells((72, 160, 104, 180), f2.shape)
        sm = _box_cells((168, 156, 290, 206), f2.shape)

        split_rows = (
            w("开始", 1049, 629, 65, 38),
            w("开始4", 1049, 629, 70, 40, 0.83),
            w("A0", 1105, 628, 61, 35, 0.71),
            w("2", 1030, 155, 58, 60, 0.09),   # Static [A] ticket icon left of 10/10+
            w("Q", 641, 14, 37, 29, 0.14),     # Static top-bar blue-token icon
            w("×", 486, 652, 22, 26, 0.51),    # Static fuel jerrycan [x] icon
            w("[TM", 78, 166, 17, 10, 0.66),   # Mini-card 'KTM' micro-text
            w("d", 176, 163, 33, 27, 0.34),    # Foil shimmer over [card] icon left of '最高'
        )
        after_ok = Sighting(Observation(2, 0.2, f2, split_rows, complete=False), "detail")
        self.assertIsNone(unexplained(before, after_ok, cells, moving=sm, proof_frames=(before, before, before), self_moving=sm))

        # Any changed ticket cost ('A1', '1', '开始A2') or currency/price on the Start button MUST reject!
        for bad in (w("A1", 1105, 628, 61, 35, 0.88), w("1", 1120, 628, 28, 35, 0.92), w("$1", 1105, 628, 61, 35, 0.85)):
            after_bad = Sighting(Observation(3, 0.3, f2, (w("开始", 1049, 629, 65, 38), bad), complete=False), "detail")
            self.assertEqual(unexplained(before, after_bad, cells, moving=sm, proof_frames=(before, before, before), self_moving=sm), "words")



if __name__ == "__main__":
    unittest.main()
