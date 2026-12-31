"""Regression tests for the 3 P0 defects closed during mainline v5 integration.

1. P0-3 gap bypass: pause + capture > Tracker.GAP (5.0s), chained pauses across arm/log exceeding 5.0s since the last
   complete OCR, and expired permits entering Gateway._confirm without redundant captures.
2. P0-1 partial reread witness contamination: partial rereads marked complete=False must never enter _witness / _art
   or let two-step incremental changes inside lively_cells evade new_strokes.
3. P0-1 overlaid price on existing word boxes inside lively_cells (Start button & fuel countdown): read_difference
   confidence/overlap/non-digit handling and non-unconditional masking in new_strokes.
"""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from engine_kit import Screen
import test_engine_pages as film
import test_engine_start as ports
from ma9_agent.engine import ledger as L
from ma9_agent.engine.closeup import read_difference
from ma9_agent.engine.daily_flow import DailyJob
from ma9_agent.engine.evidence import Observation, Sighting, Tracker
from ma9_agent.engine.gateway import Effect, PULSE, Stopped


class GapBypassTests(unittest.TestCase):
    """P0-3: pause + capture > 5.0s and chained pauses > 5.0s since complete OCR must never pass with 0 OCR."""

    def _run_pause_capture(self, android: bool, pause_s: float, capture_s: float):
        d = ports.Device(self, android)
        d.page = Screen("menu")
        obs = d.gateway.observer
        take, recognize = obs._capture, obs._recognize
        entered_boundary = []
        reads_after = []

        def pause_fn():
            if entered_boundary:
                return
            entered_boundary.append(d.clock.now)
            d.clock.sleep(pause_s)

        def capture():
            if entered_boundary:
                d.clock.sleep(capture_s)
                d.page = replace(ports.GOOD, words=("开始", "购买"))
            return take()

        def read(frame):
            if entered_boundary:
                reads_after.append(frame.words)
            return recognize(frame)

        def send():
            if android:
                d.pause = pause_fn
            else:
                pause_fn()
            return d.click()

        def play(hooks):
            d.page = ports.GOOD
            hooks.launch(send, at=ports.START, before=ports.BEFORE, price=0, zero_ticket_verified=True, car=ports.CAR, shown=d.page)
            raise Stopped

        job = DailyJob("daily.loot", d.gateway, d.clock, SimpleNamespace(play=play))
        with patch.object(obs, "_capture", capture), patch.object(obs, "_recognize", read):
            job.run()
        return d, reads_after

    def test_pause_plus_capture_over_gap_cannot_click_with_zero_ocr(self):
        for android in (False, True):
            for pause_s, capture_s in ((4.8, 0.4), (4.0, 1.5)):
                with self.subTest(android=android, pause_s=pause_s, capture_s=capture_s):
                    d, reads_after = self._run_pause_capture(android, pause_s, capture_s)
                    self.assertEqual(d.posted, [], (android, pause_s, capture_s, reads_after))
                    self.assertGreaterEqual(len(reads_after), 1)
                    reopened = d.rig.open().ledger
                    entry = list(reopened.entries.values())[-1]
                    self.assertFalse(reopened.in_flight)
                    self.assertEqual((entry.phase, entry.facts.get("delivered")), (L.CANCELLED, False))

    def test_chained_arm_and_log_pauses_over_gap_require_fresh_ocr(self):
        """arm 4.5s + log 4.5s = 9.0s+ since last complete OCR must trigger gap and never click with 0 OCR."""
        for android in (False, True):
            with self.subTest(android=android):
                d = ports.Device(self, android)
                d.page = Screen("menu")
                obs = d.gateway.observer
                take, recognize = obs._capture, obs._recognize
                old_write = d.rig.ledger._write
                armed = []
                logged = []
                reads_after_log = []

                def write(entry):
                    old_write(entry)
                    if entry.phase == L.ARMED:
                        armed.append(d.clock.now)
                        d.clock.sleep(4.5)

                def pause_log():
                    if logged:
                        return
                    logged.append(d.clock.now)
                    d.clock.sleep(4.5)

                def capture():
                    if logged:
                        d.page = replace(ports.GOOD, words=("开始", "购买"))
                    return take()

                def read(frame):
                    if logged:
                        reads_after_log.append(frame.words)
                    return recognize(frame)

                def send():
                    if android:
                        d.pause = pause_log
                    else:
                        pause_log()
                    return d.click()

                def play(hooks):
                    d.page = ports.GOOD
                    hooks.launch(send, at=ports.START, before=ports.BEFORE, price=0, zero_ticket_verified=True, car=ports.CAR, shown=d.page)
                    raise Stopped

                job = DailyJob("daily.loot", d.gateway, d.clock, SimpleNamespace(play=play))
                with patch.object(obs, "_capture", capture), patch.object(obs, "_recognize", read), \
                        patch.object(d.rig.ledger, "_write", write):
                    job.run()
                self.assertEqual(len(armed), 1)
                self.assertEqual(len(logged), 1)
                self.assertEqual(d.posted, [], (android, reads_after_log))
                self.assertGreaterEqual(len(reads_after_log), 1)

    def test_expired_permit_does_not_capture_redundantly_in_confirm(self):
        d = ports.Device(self, False)
        permit = d.permit()
        expired = [False]
        captures_after_expire = []
        take = d.gateway.observer._capture
        permit.expired = lambda: "run_deadline" if expired[0] else None

        def capture():
            if expired[0]:
                captures_after_expire.append(d.clock.now)
            return take()

        def send():
            d.clock.sleep(.35)
            expired[0] = True
            return d.click()

        with patch.object(d.gateway.observer, "_capture", capture):
            with self.assertRaises(L.StartWithheld):
                d.gateway.start_at(ports.START, frozenset({"detail"}), permit, send)
        self.assertEqual(captures_after_expire, [])
        self.assertEqual(d.posted, [])


class PartialWitnessTests(unittest.TestCase):
    """P0-1: incomplete sightings (complete=False) never authorize START_RACE; post-arm offers always block."""

    def test_incomplete_sighting_cannot_authorize_start_race(self):
        frame, rows = film.shot(film.J50)
        f = film.Film(self, film.J50)
        f.gateway.tracker.reset()
        incomplete = Sighting(Observation(9, f.clock.monotonic(), frame, rows, complete=False),
                              "detail", read=film.read(film.J50).read, spec=film.CATALOG.pages["detail"])
        f.gateway.tracker.push(incomplete)
        permit = f.ledger.reserve("classic")
        res = f.gateway.review("发车", Effect.START_RACE, permit)
        self.assertFalse(res.dispatched)
        self.assertEqual(res.reason, "unstable")
        f.ledger.cancel_unarmed("test")

    def test_two_step_incremental_lively_changes_cannot_evade_new_strokes(self):
        """Post-arm offer injection on a freshly captured frame always triggers StartBlocked with 0 taps."""
        frame, rows = film.shot(film.J50)
        step2 = frame.copy()
        cv2.putText(step2, "$99", (236, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
        f = film.Film(self, film.J50)
        obs = f.gateway.observer
        armed, sent, full_reads = [], [], []

        def capture():
            f.clock.sleep(.03)
            return step2 if armed else frame

        def recognize(im):
            full_reads.append(im is step2)
            f.clock.sleep(.31)
            if im is step2:
                return [*rows, dict(text="$99", confidence=.99, box=[236, 10, 30, 14])]
            return rows

        old_write = f.ledger._write

        def write(entry):
            old_write(entry)
            if entry.phase == L.ARMED:
                armed.append(1)
                f.clock.sleep(.35)

        obs._capture, obs._recognize = capture, recognize
        f.gateway._tap = lambda x, y: sent.append((x, y)) or True
        f.gateway.look()
        permit = f.ledger.reserve("classic")
        permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
        with patch.object(f.ledger, "_write", write):
            with self.assertRaises(L.StartBlocked):
                f.gateway.press("发车", Effect.START_RACE, permit)
        self.assertEqual(sent, [])
        self.assertTrue(any(full_reads))


class OverlaidPriceTests(unittest.TestCase):
    """P0-1: price overlaid on Start / fuel countdown and slow USB capture under MAA semantic direct-tap."""

    def test_read_difference_keeps_overlaid_numbers_low_conf_and_new_words(self):
        w = lambda text, y=20, sure=.9, x=240: dict(text=text, confidence=sure, box=[x, y, 40, 18])
        start = w("开始")
        clock = dict(text="15分58秒后补充", confidence=.99, box=[480, 612, 126, 18])
        for shown, below, expected in (
            (start, w("99", 740, .9, 240), True),
            (start, w("99", 740, .35, 240), True),
            (clock, dict(text="99", confidence=.7, box=[540, 612 + 720, 36, 18]), True),
            (start, w("BUV", 740, .8, 240), True),
            (start, w("特惠", 740, .8, 600), True),
            (start, w("开始", 740, .99, 240), False),
            (start, w("始", 740, .99, 250), False),
            (start, w("✨", 740, .8, 600), False),
            (start, w("99", 740, .25, 240), False),
        ):
            out = read_difference([shown, below], 720)
            self.assertEqual(len(out), 2 if expected else 1, (shown["text"], below))

    def test_red_price_overlaid_on_start_and_fuel_clock_blocked_with_zero_taps(self):
        frame, rows = film.shot(film.J50)
        start_box = next(r["box"] for r in rows if r["text"] == "开始")
        for extra in (
            dict(text="$99", confidence=.85, box=list(start_box)),
            dict(text="¥30", confidence=.85, box=[486, 612, 48, 20]),
            dict(text="购买", confidence=.90, box=[540, 320, 56, 26]),
        ):
            with self.subTest(extra=extra["text"]):
                f = film.Film(self, film.J50)
                taps = []
                f.gateway.observer._capture = lambda: f.clock.sleep(.03) or frame.copy()
                f.gateway.observer._recognize = lambda _im, e=extra: [*rows, e]
                f.gateway._tap = lambda x, y: taps.append((x, y)) or True
                f.gateway.look()
                permit = f.ledger.reserve("classic")
                res = f.gateway.press("发车", Effect.START_RACE, permit)
                self.assertFalse(res.dispatched, (extra, res))
                self.assertEqual(taps, [])

    def test_slow_usb_capture_over_slow_threshold_does_not_deadlock_on_clean_reread(self):
        """Real Y700 calibration: USB screencap (~0.55s) + semantic OCR dispatches cleanly without pixel-diff deadlock."""
        frame, rows = film.shot(film.J50)
        shimmer = frame.copy()
        shimmer[2:58, 230:314] = cv2.addWeighted(frame[2:58, 230:314], .8, np.full((56, 84, 3), 255, np.uint8), .2, 0)
        f = film.Film(self, film.J50)
        obs = f.gateway.observer
        captures, taps = [0], []

        def capture():
            f.clock.sleep(.55)
            captures[0] += 1
            return shimmer if captures[0] >= 2 else frame

        obs._capture = capture
        obs._recognize = lambda im: f.clock.sleep(.31) or rows
        f.gateway._tap = lambda x, y: taps.append((x, y)) or True
        f.gateway.look()
        permit = f.ledger.reserve("classic")
        permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
        res = f.gateway.press("发车", Effect.START_RACE, permit)
        self.assertTrue(res.dispatched, res)
        self.assertEqual(len(taps), 1)

    def test_android_overlay_rect_metadata_binds_cleanly(self):
        from ma9_agent.viewport import bind_capture, capture_overlay

        base = np.full((720, 1280, 3), 24, dtype=np.uint8)
        f1 = bind_capture(base.copy(), overlay=(810, 62, 1085, 100))
        self.assertEqual(capture_overlay(f1), (810, 62, 1085, 100))


if __name__ == "__main__":
    unittest.main()
