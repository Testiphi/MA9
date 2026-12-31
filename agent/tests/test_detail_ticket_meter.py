"""Activity-meter glyph checks on repository ticket art and synthetic numerators."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import cv2

from ma9_agent import daily_event_screen as screen
from ma9_agent.engine import mp_pages
from ma9_agent.engine.detail_ticket_meter import confirm_detail_count
from ma9_agent.engine.evidence import Control, Observation
from ma9_agent.ocr_regions import ink_components
from ma9_agent.viewport import bind_capture, layout_of_frame
from test_event_ticket_entry import IMAGES, DAILY, fixture, word


ROOT = Path(__file__).resolve().parents[2]


def _meter(number, **layout):
    frame, rows, _ = fixture(number if number in (0, 1, 10) else 0, detail=True, **layout)
    area = layout_of_frame(frame).bounds_ltrb_to_canvas((988, 146, 1110, 218), "right", v_anchor="top")
    icon = screen.match(frame, DAILY, "detail_tickets", area, .90)
    full, bare = screen.meter_fields(frame, icon)
    if 2 <= number <= 9:
        l, t, w, h = bare
        b, g, r = cv2.split(frame[t:t+h, l:l+w])
        (x, y, width, height, _), = ink_components((g > 150) & (b < 90) & (r > 110), l, t)
        piece = frame[y:y+height, x:x+width]
        piece[:] = 0
        mid = height//2
        # Seven strokes are sufficient to exercise the open and closed counters independently of OCR.
        spans = (piece[:3], piece[:mid, -3:], piece[mid:, -3:], piece[-3:],
                 piece[mid:, :3], piece[:mid, :3], piece[mid-1:mid+2])
        for index, group in enumerate(("2356789", "234789", "3456789", "235689", "268", "45689", "2345689")):
            if str(number) in group:
                spans[index][:] = (0, 240, 185)
        rows[1]["text"] = f"{number}/10+"
    return Observation(1, 0., frame, tuple(rows)), full, bare


def _reader(number, full):
    def read(_frame, roi):
        sign = "+" if roi == full else ""
        return [word(f"{number}/10{sign}", roi)]
    return read


def _misread(obs, wrong):
    rows = [*obs.rows]
    rows[1] = dict(rows[1], text=f"{wrong}/10+")
    return replace(obs, rows=tuple(rows))


class DetailTicketMeterTests(TestCase):
    def test_all_counts_have_a_separate_fraction_proof(self):
        for number in range(11):
            with self.subTest(number=number):
                obs, full, _ = _meter(number)
                raw = screen.tickets(obs.frame, obs.rows, DAILY, True)
                self.assertEqual(raw, number)
                self.assertEqual(mp_pages._tickets(obs, IMAGES, _reader(number, full), None), number)

    def test_eight_is_never_three_even_when_all_readers_say_three(self):
        for width, height, left, right in ((1280, 720, 0, 0), (1280, 800, 0, 0),
                                          (1560, 720, 42, 0), (1600, 720, 78, 0), (1680, 720, 0, 64)):
            with self.subTest(size=(width, height)):
                obs, full, _ = _meter(8, width=width, height=height, left=left, right=right)
                self.assertEqual(mp_pages._tickets(obs, IMAGES, _reader(8, full), None), 8)
                damaged = _misread(obs, 3)
                self.assertEqual(screen.tickets(obs.frame, damaged.rows, DAILY, True), 3)
                self.assertIsNone(mp_pages._tickets(damaged, IMAGES, _reader(3, full), None))
                self.assertIsNone(mp_pages._tickets(damaged, IMAGES, _reader(8, full), None))
                self.assertIsNone(mp_pages._tickets(obs, IMAGES, _reader(3, full), None))

    def test_low_count_never_overrides_a_hidden_or_different_numerator(self):
        for number in (0, 1, 3, 6, 8, 9, 10):
            obs, full, bare = _meter(number)
            for wrong in (0, 1):
                if number != wrong:
                    fake = _misread(obs, wrong)
                    self.assertIsNone(confirm_detail_count(fake, IMAGES, wrong, _reader(wrong, full)))
            if number == 10:
                x, y, _, h = bare
                for left, right, wrong in ((5, 17, 0), (20, 40, 1)):
                    frame = obs.frame.copy()
                    frame[y:y+h, x+left:x+right] = 0
                    fake = _misread(replace(obs, frame=frame), wrong)
                    self.assertIsNone(confirm_detail_count(fake, IMAGES, wrong, _reader(wrong, full)))

    def test_bad_white_slash_denominator_or_extra_ink_blocks_the_meter(self):
        obs, full, bare = _meter(8)
        x, y, w, h = bare
        b, g, r = cv2.split(obs.frame[y:y+h, x:x+w])
        parts = ink_components((g > 140) & (b > 123) & (r > 169), x, y)
        self.assertEqual(len(parts), 3)
        for i, (u, v, width, height, _) in enumerate(parts):
            frame = obs.frame.copy()
            frame[v:v+height, u:u+width] = 0
            if i == 0:
                frame[v:v+height, u:u+3] = 255
            self.assertIsNone(confirm_detail_count(replace(obs, frame=frame), IMAGES, 8, _reader(8, full)))
        frame = obs.frame.copy()
        frame[y+2:y+h-2, x+1:x+3] = (0, 255, 182)
        self.assertIsNone(confirm_detail_count(replace(obs, frame=frame), IMAGES, 8, _reader(8, full)))

    def test_untrusted_lines_incomplete_screen_and_overlay_are_vetoes(self):
        obs, full, bare = _meter(8)
        for fault in ([], [word("8/10", bare, .94)], [word("8/10+", bare)], [word("8/10", full)],
                      [word("8/10", bare), word("¥9", bare)], [word("8/1", bare)]):
            reader = lambda image, roi: [word("8/10+", full)] if roi == full else fault
            self.assertIsNone(mp_pages._tickets(obs, IMAGES, reader, None))
        for bad in (replace(obs, complete=False), replace(obs, ocr_reused=True), replace(obs, reused_from=1),
                    replace(obs, rows=(*obs.rows, word("确认", (520, 380, 81, 23), .01))),
                    replace(obs, rows=(*obs.rows, word("1/10", bare, .01)))):
            self.assertIsNone(mp_pages._tickets(bad, IMAGES, _reader(8, full), None))
        x, y, w, h = bare
        bind_capture(obs.frame, layout=layout_of_frame(obs.frame), overlay=(x, y, x+w, y+h))
        self.assertIsNone(mp_pages._tickets(obs, IMAGES, _reader(8, full), None))

    def test_without_local_ocr_the_catalog_is_provisional_and_has_no_ticket_count(self):
        obs, full, _ = _meter(8)
        status = SimpleNamespace(touchdrive_on=True, fuel_cur=6, fuel_max=6, blocked_reason=None, playable=True,
                                 play_button_lit=True, play_button_text="开始")
        button = Control("开始", (1120, 655))
        with patch.object(mp_pages, "read_mp_detail_status", return_value=status), \
             patch.object(mp_pages, "_figures", return_value=("a", "b", "c", "d")), \
             patch.object(mp_pages, "_score", return_value=1234):
            with patch.object(mp_pages, "_start", return_value=(button, 2, obs.rows, False)):
                view = mp_pages.detail(obs, root=ROOT)
                self.assertTrue(view.provisional)
                self.assertIn("票券发车", view.controls)
                self.assertIsNone(view.facts["tickets"])
                active = mp_pages.detail(obs, root=ROOT, read_line=_reader(8, full))
                self.assertFalse(active.provisional)
                self.assertEqual(active.facts["tickets"], 8)
            with patch.object(mp_pages, "_start", return_value=(button, None, obs.rows, True)):
                free = mp_pages.detail(obs, root=ROOT)
                self.assertFalse(free.provisional)
                self.assertTrue(free.facts["zero_ticket_verified"])
                self.assertIn("发车", free.controls)
                self.assertNotIn("票券发车", free.controls)
