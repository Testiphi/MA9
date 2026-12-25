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
from ma9_agent.engine.gateway import (Effect, PULSE, Stopped, changed_cells, lively_cells, new_strokes, unexplained)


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
                if not reads_after:
                    # First post-pause glance still sees unchanged pixels; if the gap check is missing it would click
                    # with 0 OCR! Next capture exposes an offer so only a forced re-proof catches it.
                    return d.page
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
            hooks.launch(send, at=ports.START, before=ports.BEFORE, car=ports.CAR, shown=d.page)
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
                    if logged and reads_after_log:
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
                    hooks.launch(send, at=ports.START, before=ports.BEFORE, car=ports.CAR, shown=d.page)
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
    """P0-1: partial rereads must be marked complete=False and never pollute _witness or _art."""

    def test_partial_reread_marked_incomplete_and_full_reread_complete(self):
        frame, rows = film.shot(film.J50)
        f, seen = film.Film(self, film.J50), film.read(film.J50)
        obs = f.gateway.observer
        obs._recognize = lambda im: rows
        obs._parts = lambda im, places, scale: []
        obs.reading = .31
        partial = obs.reread(seen, Observation(9, f.clock.monotonic(), frame), frozenset({(12, 1)}))
        self.assertFalse(partial.complete)
        obs.reading = .10
        full = obs.reread(seen, Observation(10, f.clock.monotonic(), frame), frozenset({(12, 1)}))
        self.assertTrue(full.complete)

    def test_two_step_incremental_lively_changes_cannot_evade_new_strokes(self):
        """Each step adds <24 edge pixels vs the immediately preceding partial frame, but >=24 vs the complete witness."""
        frame, rows = film.shot(film.J50)
        # Paint two small strokes inside the crown lively area (228..316, 0..60) on dark background near (232..244, 6..24).
        # Step 1 adds ~15 new edge pixels (<24); Step 2 adds another ~18 new edge pixels (total >=30 >= 24 vs base).
        base = frame.copy()
        base[8:26, 232:272] = 20
        step1 = base.copy()
        cv2.line(step1, (234, 14), (239, 14), (255, 255, 255), 1)
        step2 = step1.copy()
        cv2.line(step2, (245, 14), (250, 14), (255, 255, 255), 1)

        glow = lively_cells(film.read(film.J50))
        c1 = changed_cells(base, step1)
        c12 = changed_cells(step1, step2)
        c02 = changed_cells(base, step2)
        self.assertTrue(c1 and not (c1 - glow))
        self.assertTrue(c02 and not (c02 - glow))
        self.assertEqual(new_strokes(base, step1, c1), 0)
        self.assertEqual(new_strokes(step1, step2, c12), 0)
        self.assertGreater(new_strokes(base, step2, c02), 0)

        f = film.Film(self, film.J50)
        obs = f.gateway.observer
        stream = [base, base, base, base, step1, step2, step2, step2]
        idx = [0]
        full_reads = []
        sent = []

        def capture():
            f.clock.sleep(.03)
            im = stream[min(idx[0], len(stream) - 1)]
            idx[0] += 1
            return im

        def recognize(im):
            full_reads.append(idx[0])
            f.clock.sleep(.31)
            return rows

        def parts(im, places, scale):
            f.clock.sleep(.05)
            return []

        old_write = f.ledger._write

        def write(entry):
            old_write(entry)
            if entry.phase == L.ARMED:
                f.clock.sleep(.31)

        obs._capture, obs._recognize, obs._parts = capture, recognize, parts
        f.gateway._tap = lambda x, y: sent.append((x, y)) or True
        for _ in range(3):
            f.gateway.look()
        permit = f.ledger.reserve("classic")
        permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
        with patch.object(f.ledger, "_write", write):
            # Capture 4 (base) in _prove -> Capture 5 (step1, partial reread passes) -> arm (+0.31s) ->
            # Capture 6 (step2) in _confirm MUST compare against complete witness (base), see >=24 strokes, and NOT click
            # with zero full reread! Here step2 stays on screen so _confirm eventually proves step2 only via fresh full OCR,
            # OR if we switch capture 7 to an offer we confirm zero taps without fresh complete OCR!
            stream[6:] = [step2]
            obs._capture = lambda: (f.clock.sleep(.03), idx.__setitem__(0, idx[0] + 1),
                                    stream[min(idx[0] - 1, len(stream) - 1)])[2]
            # Make step2 also fail full OCR (e.g., offer word) so it can only succeed if it bypassed full OCR via step1!
            def recognize_with_offer(im):
                full_reads.append(idx[0])
                f.clock.sleep(.31)
                if im is step2:
                    return [*rows, dict(text="$99", confidence=.99, box=[236, 10, 30, 14])]
                return rows
            obs._recognize = recognize_with_offer
            with self.assertRaises(L.StartBlocked):
                f.gateway.press("发车", Effect.START_RACE, permit)
        self.assertEqual(sent, [])
        # Must have triggered at least one fresh complete read after step2 was seen (capture >= 6).
        self.assertTrue(any(n >= 6 for n in full_reads), full_reads)


class OverlaidPriceTests(unittest.TestCase):
    """P0-1: price overlaid directly on existing word boxes (Start / fuel countdown) inside lively_cells."""

    def test_read_difference_keeps_overlaid_numbers_low_conf_and_new_words(self):
        w = lambda text, y=20, sure=.9, x=240: dict(text=text, confidence=sure, box=[x, y, 40, 18])
        start = w("开始")
        clock = dict(text="15分58秒后补充", confidence=.99, box=[480, 612, 126, 18])
        # Overlapping different digits on Start or fuel countdown MUST be kept.
        for shown, below, expected in (
            (start, w("99", 740, .9, 240), True),
            (start, w("99", 740, .35, 240), True),
            (clock, dict(text="99", confidence=.7, box=[540, 612 + 720, 36, 18]), True),
            (start, w("BUV", 740, .8, 240), True),
            (start, w("特惠", 740, .8, 600), True),
            # Same word, partial non-digit glow, emoji/icon noise, or <0.3 noise are dropped.
            (start, w("开始", 740, .99, 240), False),
            (start, w("始", 740, .99, 250), False),
            (start, w("✨", 740, .8, 600), False),
            (start, w("99", 740, .25, 240), False),
        ):
            out = read_difference([shown, below], 720)
            self.assertEqual(len(out), 2 if expected else 1, (shown["text"], below))

    def test_red_price_overlaid_on_start_box_blocked_even_with_99_or_empty_diff(self):
        frame, rows = film.shot(film.J50)
        start_box = next(r["box"] for r in rows if r["text"] == "开始")
        priced = frame.copy()
        cv2.putText(priced, "$99", (start_box[0] + 4, start_box[1] + start_box[3] - 4),
                    cv2.FONT_HERSHEY_SIMPLEX, .7, (0, 0, 255), 2)
        self.assertFalse(changed_cells(frame, priced) - lively_cells(film.read(film.J50)))
        pic = film.PictureTests()
        self.addCleanup(pic.doCleanups)
        for below in ((), (dict(text="99", confidence=.85, box=list(start_box)),),
                      (dict(text="99", confidence=.35, box=list(start_box)),)):
            with self.subTest(below=below):
                res = pic.slow_start(lambda n: priced if n >= 5 else frame, rows, glimpse=.05, below=below)
                self.assertEqual(res, pic.HELD)

    def test_red_and_white_price_overlaid_on_fuel_clock_box_blocked_even_with_99_or_empty_diff(self):
        frame, base_rows = film.shot(film.J50)
        cframe = frame.copy()
        cframe[608:633, 470:712] = film.capture("TVR Sagaris_可开始_未满油_TouchDrive开")[608:633, 470:712]
        rows = [r for r in base_rows if not (470 <= r["box"][0] < 712 and 600 < r["box"][1] < 633)]
        clock_box = [480, 612, 126, 18]
        rows.append(dict(text="15分58秒后补充", confidence=.99, box=clock_box))

        pic = film.PictureTests()
        self.addCleanup(pic.doCleanups)
        for color_name, color in (("red", (0, 0, 255)), ("white", (255, 255, 255))):
            for offset_x in (6, 65):  # Both on digits half and on "后补充" half
                priced = cframe.copy()
                cv2.putText(priced, "$99", (clock_box[0] + offset_x, clock_box[1] + 16),
                            cv2.FONT_HERSHEY_SIMPLEX, .55, color, 2)
                self.assertFalse(changed_cells(cframe, priced) - lively_cells(film.read(film.J50)))
                for below in ((), (dict(text="99", confidence=.8, box=[clock_box[0] + offset_x, 612, 36, 18]),)):
                    with self.subTest(color=color_name, offset_x=offset_x, below=bool(below)):
                        res = pic.slow_start(lambda n: priced if n >= 5 else cframe, rows, glimpse=.08, below=below)
                        self.assertEqual(res, pic.HELD)

    def test_real_clock_tick_diff_digit_still_allowed(self):
        """When a clock genuinely ticks 09:12 -> 09:11, a lone '2' residual from diff OCR is accounted for."""
        frame, base_rows = film.shot(film.J50)
        cframe = frame.copy()
        cframe[608:633, 470:712] = film.capture("TVR Sagaris_可开始_未满油_TouchDrive开")[608:633, 470:712]
        rows = [r for r in base_rows if not (470 <= r["box"][0] < 712 and 600 < r["box"][1] < 633)]
        clock_box = [480, 612, 126, 18]
        before = film.CATALOG.read(Observation(1, 0.0, cframe, (*rows, dict(text="09分12秒后补充", confidence=.99, box=clock_box))))
        after_tick = film.CATALOG.read(Observation(2, 1.0, cframe, (
            *rows, dict(text="09分11秒后补充", confidence=.99, box=clock_box),
            dict(text="2", confidence=.95, box=[527, 612, 15, 18]))))
        after_price = film.CATALOG.read(Observation(2, 1.0, cframe, (
            *rows, dict(text="09分11秒后补充", confidence=.99, box=clock_box),
            dict(text="99", confidence=.95, box=[540, 612, 32, 18]))))
        after_notick = film.CATALOG.read(Observation(2, 1.0, cframe, (
            *rows, dict(text="09分12秒后补充", confidence=.99, box=clock_box),
            dict(text="2", confidence=.95, box=[527, 612, 15, 18]))))
        cells = frozenset((x, 30) for x in range(24, 31))
        self.assertIsNone(unexplained(before, after_tick, cells))
        self.assertEqual(unexplained(before, after_price, cells), "words")
        self.assertEqual(unexplained(before, after_notick, cells), "words")

    def test_moving_badge_icon_glyph_allowed_only_on_non_start_never_for_prices_or_words(self):
        """Real Y700 hub calibration: pulsing [!] badges hallucinate '！'/'0'/'U' inside proven moving cells."""
        frame, rows = film.shot(film.J50)
        before = film.CATALOG.read(Observation(1, 0.0, frame, rows))
        badge_cells = frozenset({(22, 30), (23, 30), (22, 31), (23, 31)})
        box = [450, 610, 24, 24]
        for glyph in ("！", "0", "U"):
            after = film.CATALOG.read(Observation(2, 1.0, frame, (*rows, dict(text=glyph, confidence=.8, box=box))))
            # Start path passes moving=Cells(): MUST reject even lone icon glyphs.
            self.assertEqual(unexplained(before, after, badge_cells), "words", glyph)
            # Non-start path passes moving=badge_cells (from _art): lone non-currency, non-CJK icon glyph is allowed.
            self.assertIsNone(unexplained(before, after, badge_cells, moving=badge_cells), glyph)
        # Currency symbols, CJK chars, and any multi-char word/number MUST STILL reject even inside moving cells!
        for dangerous in ("¥", "$", "购", "买", "36", "99", "399", "BUY", "OK"):
            after = film.CATALOG.read(Observation(2, 1.0, frame, (*rows, dict(text=dangerous, confidence=.8, box=box))))
            self.assertEqual(unexplained(before, after, badge_cells, moving=badge_cells, allow_icon_jitter=True), "words", dangerous)
        # Pure non-currency symbol glyphs (e.g. merged stars '★★') inside moving cells on non-start are allowed.
        stars = film.CATALOG.read(Observation(2, 1.0, frame, (*rows, dict(text="★★", confidence=.99, box=box))))
        self.assertEqual(unexplained(before, stars, badge_cells), "words")
        self.assertIsNone(unexplained(before, stars, badge_cells, moving=badge_cells, allow_icon_jitter=True))
        # Non-digit 1-char diff-image echo of an existing Chinese word ('白金' -> '自金') is filtered, while unrelated
        # words ('BUV') or digits ('99') at the same box are still kept!
        shown_rank = dict(text="白金", confidence=.99, box=[317, 259, 77, 45])
        self.assertEqual(len(read_difference([shown_rank, dict(text="自金", confidence=.8, box=[317, 259 + 720, 77, 45])], 720)), 1)
        self.assertEqual(len(read_difference([shown_rank, dict(text="99", confidence=.8, box=[317, 259 + 720, 77, 45])], 720)), 2)
        self.assertEqual(len(read_difference([shown_rank, dict(text="BUV", confidence=.8, box=[317, 259 + 720, 77, 45])], 720)), 2)

    def test_slow_usb_capture_over_slow_threshold_does_not_deadlock_on_clean_reread(self):
        """Real Y700 calibration: USB screencap (~0.52s > Observer.SLOW 0.50s) + fast reread (~0.08s) must succeed."""
        frame, rows = film.shot(film.J50)
        shimmer = frame.copy()
        shimmer[2:58, 230:314] = cv2.addWeighted(frame[2:58, 230:314], .8, np.full((56, 84, 3), 255, np.uint8), .2, 0)
        f = film.Film(self, film.J50)
        obs = f.gateway.observer
        captures = [0]
        taps = []

        def capture():
            f.clock.sleep(.55)  # > Observer.SLOW (0.50s), so fresh.at == began!
            captures[0] += 1
            return shimmer if captures[0] >= 5 else frame

        obs._capture = capture
        obs._recognize = lambda im: f.clock.sleep(.31) or rows
        obs._parts = lambda im, places, scale: f.clock.sleep(.05) or []
        f.gateway._tap = lambda x, y: taps.append((x, y)) or True
        for _ in range(3):
            f.gateway.look()
        permit = f.ledger.reserve("classic")
        permit.doubt = lambda s: None if s.facts.get("playable") else PULSE if s.facts.get("pulse") else "not_usable"
        res = f.gateway.press("发车", Effect.START_RACE, permit)
        self.assertTrue(res.dispatched, res)
        self.assertEqual(len(taps), 1)

    def test_android_overlay_rect_excluded_from_diff_and_reread_but_revealed_pixels_checked(self):
        """Updating text inside Android's host-declared overlay pill must not stall Gateway,
        while pixels outside or newly revealed when the pill shrinks must still be detected."""
        from ma9_agent.viewport import bind_capture

        base = np.full((720, 1280, 3), 24, dtype=np.uint8)
        f1 = bind_capture(base.copy(), overlay=(810, 62, 1085, 100))
        f2 = bind_capture(base.copy(), overlay=(810, 62, 1085, 100))
        cv2.putText(f1, "MA9 10:01", (820, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        cv2.putText(f2, "MA9 10:02", (820, 90), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        self.assertEqual(changed_cells(f1, f2), frozenset())
        self.assertEqual(new_strokes(f1, f2, frozenset({(42, 3), (43, 3)})), 0)

        # If a new price appears OUTSIDE the overlay pill, it is still detected!
        f3 = bind_capture(f2.copy(), overlay=(810, 62, 1085, 100))
        cv2.putText(f3, "$99", (820, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (40, 40, 255), 2)
        cells = changed_cells(f1, f3)
        self.assertTrue(len(cells) > 0)
        self.assertGreater(new_strokes(f1, f3, cells), 0)

        # If the overlay pill shrinks, previously hidden pixels now outside overlay are detected!
        f4 = bind_capture(f2.copy(), overlay=(950, 62, 1085, 100))
        self.assertTrue(len(changed_cells(f1, f4)) > 0)

    def test_non_start_pure_symbols_and_crop_edge_jitter_allowed_but_strict_on_start(self):
        """Real Y700 calibration: bare non-currency symbols (✔, □) and 1-char crop clipping (ASPAR->ASPARK)
        do not stall non-start navigation, while START_RACE and digits/currency remain strictly blocked."""
        base = np.full((720, 1280, 3), 24, dtype=np.uint8)
        old_rows = (
            dict(text="ASPAR", confidence=0.99, box=[984, 408, 33, 10]),
            dict(text="3000", confidence=0.99, box=[200, 200, 60, 24]),
        )
        new_rows = (
            dict(text="ASPARK", confidence=0.99, box=[983, 408, 41, 13]),
            dict(text="✔", confidence=0.38, box=[430, 22, 22, 20]),
            dict(text="□", confidence=0.71, box=[497, 19, 17, 17]),
            dict(text="3000", confidence=0.99, box=[200, 200, 60, 24]),
        )
        seen = Sighting(Observation(1, 0.0, base, old_rows, 0.1), page="menu")
        again = Sighting(Observation(2, 1.0, base, new_rows, 1.1), page="menu")
        cells = frozenset({(10, 10), (21, 1), (24, 0), (49, 20)})
        # Non-start (`allow_icon_jitter=True`): cleanly explained!
        self.assertIsNone(unexplained(seen, again, cells, lambda *a, **k: 0, allow_icon_jitter=True))
        # START_RACE (`allow_icon_jitter=False`): strictly blocked!
        self.assertEqual(unexplained(seen, again, cells, lambda *a, **k: 0, allow_icon_jitter=False), "words")
        # Currency or digits NEVER allowed even with allow_icon_jitter=True!
        for bad in (dict(text="¥", confidence=0.9, box=[430, 22, 22, 20]),
                    dict(text="30009", confidence=0.9, box=[200, 200, 70, 24]),
                    dict(text="BUY", confidence=0.9, box=[983, 408, 41, 13])):
            again_bad = Sighting(Observation(3, 2.0, base, (*old_rows, bad), 2.1), page="menu")
            self.assertEqual(unexplained(seen, again_bad, cells, lambda *a, **k: 0, allow_icon_jitter=True), "words", bad)


if __name__ == "__main__":
    unittest.main()
