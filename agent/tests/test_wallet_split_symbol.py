"""A detached wallet glyph needs both its own pixel proof and two full-line reads."""
from __future__ import annotations

from dataclasses import replace
import unittest

import numpy as np

from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.loot_wallet import verified_wallet
from ma9_agent.engine.purse import Purse, balance_of
from ma9_agent.mp_stats import parse_top_bar_currencies
from ma9_agent.viewport import capture_canvas


def row(text, box, score=.99):
    return dict(text=text, box=box, confidence=score)


def split(amount="18,763.", glyph="十", shape="cross"):
    frame, _ = capture_canvas(np.full((720, 1600, 3), 35, np.uint8), safe_inset_left=74)
    frame[20:46, 849:876] = (240, 120, 10)
    lime = (18, 240, 191)
    if shape in ("cross", "dash"):
        frame[36:39, 993:1013] = lime
    if shape == "cross":
        frame[29:47, 1002:1005] = lime
    if shape == "solid":
        frame[29:47, 993:1013] = lime
    return Observation(1, 1., frame, (
        row(amount, (906, 23, 90, 28)), row(glyph, (990, 28, 25, 20), .65),
        row("8,987,654+", (1079, 22, 150, 28))))


def verify(obs, reader):
    initial = parse_top_bar_currencies(obs.rows, frame=obs.frame)
    return verified_wallet(obs, initial, reader)


def good(_frame, roi):
    return [row("18,763+", roi)]


class SplitSymbolTests(unittest.TestCase):
    def test_two_full_line_reads_preserve_grouping_and_source_rows(self):
        for source, symbol, correct, value in (
            ("18,763.", "十", "18,763+", 18763),
            ("3,981,", "+", "3,981+", 3981),
            ("1.223.111。", "十", "1.223.111+", 1223111),
        ):
            with self.subTest(source=source):
                obs = split(source, symbol)
                calls = []

                def read(frame, roi):
                    self.assertIs(frame, obs.frame)
                    calls.append(roi)
                    return [row(correct, roi)]

                restored = verify(obs, read)
                self.assertEqual(balance_of(restored), (value, 8987654))
                self.assertTrue(restored["wallet_rechecked"])
                self.assertEqual(len(set(calls)), 2)
                self.assertEqual([r["text"] for r in obs.rows[:2]], [source, symbol])
                self.assertTrue(all(x <= 906 and x+w >= 1015 for x, _, w, _ in calls))

    def test_absent_solid_or_minus_sign_has_no_visual_proof(self):
        for shape in ("missing", "dash", "solid"):
            self.assertIsNone(balance_of(verify(split(shape=shape), self.fail)))
        obs = split()
        amount, marker, coins = obs.rows
        for rows in ((amount, coins), (amount, marker, dict(marker), coins),
                     (amount, dict(marker, box=(990, 12, 25, 20)), coins),
                     (amount, dict(marker, box=(952, 28, 25, 20)), coins)):
            self.assertIsNone(balance_of(verify(replace(obs, rows=rows), self.fail)))

    def test_currency_price_and_confirmation_rows_are_never_suppressed(self):
        for text in ("购买", "确认", "蓝币", "¥199", "₹98", "12元", "消耗"):
            obs = split()
            risk = row(text, (501, 382, 85, 30), .2)
            self.assertIsNone(balance_of(verify(replace(obs, rows=(*obs.rows, risk)), self.fail)))
        for symbol in ("元", "円", "£", "₹", "十元", "9"):
            self.assertIsNone(balance_of(verify(split(glyph=symbol), self.fail)))

    def test_malformed_groups_conflicting_numbers_and_gutter_digits_are_rejected(self):
        for raw in ("18,76.", "18,763.9", "18,763..", "1,234.567.", "18,763%", "18,763元", "18,763€"):
            self.assertIsNone(balance_of(verify(split(amount=raw), self.fail)), raw)
        for x in (915, 1011, 1038, 1120):
            obs = split()
            extra = row("19", (x, 23, 16, 24), .4)
            self.assertIsNone(balance_of(verify(replace(obs, rows=(*obs.rows, extra)), self.fail)))

    def test_two_local_reads_are_not_two_captures_or_a_vote_for_another_amount(self):
        obs = split()
        for text, score in (("18,763+", .95), ("18,765+", .99), ("18,763", .99), ("63+", .99)):
            calls = []

            def disputed(frame, roi):
                calls.append(roi)
                return good(frame, roi) if len(calls) == 1 else [row(text, roi, score)]

            self.assertIsNone(balance_of(verify(obs, disputed)))
            self.assertEqual(len(calls), 2)
        self.assertIsNone(Purse().read(verify(obs, good)))
