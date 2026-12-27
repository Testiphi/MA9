"""A gold icon may be mistaken for a leading digit even on several adjacent captures."""
from __future__ import annotations

from dataclasses import replace
import unittest

import numpy as np

from ma9_agent.engine.common_pages import _wallet
from ma9_agent.engine.evidence import Observation, PageRead, Sighting
from ma9_agent.engine.loot_wallet import page_wallet
from ma9_agent.engine.purse import Purse, balance_of
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame


def row(text, box, score=.99):
    return dict(text=text, box=box, confidence=score)


def wallet_frame(*, seq=1, text="123,456,789+", digits=8, height=800, start=844,
                 icon=True, cross=True, blue="7,100+"):
    frame, _ = capture_canvas(np.full((height, 1280, 3), (65, 39, 22), np.uint8))
    frame[18:42, 648:672] = (240, 116, 16)
    if icon:
        frame[19:40, 827:848] = (12, 203, 255)
    if cross:
        frame[21:37, 984:986] = frame[28:30, 977:992] = (15, 239, 182)
    for col in np.linspace(865, 964, digits).astype(int):
        frame[21:37, col:col+8] = 244
    rows = (row(blue, (700, 14, 114, 28)), row("C", (824, 17, 29, 23)),
            row(text, (start, 13, 997-start, 29), .965))
    return Observation(seq, float(seq), frame, rows)


def read(obs, reader, **flags):
    return page_wallet(obs, obs.once(_wallet), reader, **flags)


def proper(_, roi):
    return [row("23,456,789", roi)]


class CurrencyIconTests(unittest.TestCase):
    def test_icon_or_single_false_leading_digit_requires_two_reads_outside_both_symbols(self):
        for prefix in ("1", "©", "Q"):
            with self.subTest(prefix=prefix):
                obs = wallet_frame(text=prefix+"23,456,789+")
                calls = []

                def local(frame, roi):
                    self.assertIs(frame, obs.frame)
                    self.assertGreaterEqual(roi[0], 848)
                    self.assertLessEqual(roi[0]+roi[2], 977)
                    self.assertLessEqual(roi[0], 865)
                    self.assertGreaterEqual(roi[0]+roi[2], 972)
                    calls.append(roi)
                    return proper(frame, roi)

                self.assertIn(obs.once(_wallet)["coins"], (123456789, None))
                verified = read(obs, local)
                self.assertEqual(balance_of(verified), (7100, 23456789))
                self.assertTrue(verified["wallet_rechecked"])
                self.assertEqual(read(obs, local), verified)  # A second matching page shares the observation.
                self.assertEqual(len(set(calls)), 2)
                self.assertEqual(len(calls), 2)
                self.assertIsNone(balance_of(read(obs, local, visible=False)))
                self.assertEqual(obs.rows[2]["text"], prefix+"23,456,789+")

    def test_real_nine_digit_balance_is_preserved_and_clear_standard_bars_skip_ocr(self):
        for height in (720, 800):
            clear = wallet_frame(height=height, start=860, digits=9)
            self.assertEqual(balance_of(read(clear, self.fail)), (7100, 123456789))
            overlap = wallet_frame(height=height, digits=9)
            self.assertEqual(balance_of(read(overlap, lambda f, box: [row("123,456,789", box)])),
                             (7100, 123456789))
            self.assertIsNone(balance_of(read(overlap, proper)))

    def test_missing_or_occluded_evidence_never_supplies_a_baseline(self):
        for obs in (wallet_frame(icon=False), wallet_frame(cross=False),
                    replace(wallet_frame(), complete=False), replace(wallet_frame(), ocr_reused=True),
                    wallet_frame(text="3,456,789+"), wallet_frame(text="23,456,780+"),
                    wallet_frame(text="¥23,456,789+"), wallet_frame(text="123,456,789+", start=861)):
            self.assertIsNone(balance_of(read(obs, proper)))
        self.assertIsNone(balance_of(read(wallet_frame(), None)))
        overlap = wallet_frame()
        bind_capture(overlap.frame, layout=layout_of_frame(overlap.frame), overlay=(825, 10, 872, 46))
        self.assertIsNone(balance_of(read(overlap, proper)))

    def test_later_real_drops_remain_fatal_for_both_currencies(self):
        for target, reason in (("coins", "coins_dropped"), ("tokens", "blue_tokens_dropped")):
            purse = Purse()
            purse.check((7100, 23456789))
            coins = "23,456,788" if target == "coins" else "23,456,789"
            for seq in (1, 2, 3):
                obs = wallet_frame(seq=seq, text="1"+coins+"+", blue="7,099+" if target == "tokens" else "7,100+")
                verified = read(obs, lambda f, roi: [row(coins, roi)])
                purse.watch(Sighting(obs, "daily_gallery", PageRead(facts=verified)))
            with self.assertRaises(FaultError) as caught:
                purse.read(verified)
            self.assertEqual((caught.exception.fault, caught.exception.reason), (Fault.WALLET, reason))

    def test_an_initial_icon_error_does_not_create_a_false_drop_on_the_next_page(self):
        purse = Purse()
        for i in range(1, 7):
            if i == 4:
                purse.interrupt()
            obs = wallet_frame(seq=i) if i < 4 else wallet_frame(seq=i, start=859, text="23,456,789+")
            verified = read(obs, proper)
            purse.watch(Sighting(obs, "daily_gallery", PageRead(facts=verified)))
            self.assertEqual(purse.read(verified), (7100, 23456789) if i in (3, 6) else None)

    def test_conflict_low_confidence_or_price_evidence_yields_no_pair(self):
        for other in (row("9,999+", (860, 19, 99, 24), .2), row("确认", (420, 391, 30, 20)),
                      row("购买", (511, 550, 50, 20)), row("¥100", (750, 180, 60, 18))):
            obs = wallet_frame()
            self.assertIsNone(balance_of(read(replace(obs, rows=(*obs.rows, other)), proper)))
        for changed in ("23,456,788", "23,45,6789", "23,456,789+", "23,456,789"):
            calls = []

            def disagree(frame, roi):
                calls.append(roi)
                return proper(frame, roi) if len(calls) == 1 else [row(changed, roi, .96 if changed == "23,456,789" else .99)]

            self.assertIsNone(balance_of(read(wallet_frame(), disagree)))

    def test_token_punctuation_is_proven_by_the_full_visible_digit_line(self):
        obs = wallet_frame(start=860, text="23,456,789+", blue="7,100.")
        f = obs.frame
        for x in (723, 738, 751, 764):
            f[21:37, x:x+9] = 245
        f[21:37, 790:792] = f[28:30, 782:799] = (15, 239, 182)
        self.assertEqual(balance_of(read(obs, lambda f, roi: [row("7,100", roi)])), (7100, 23456789))
        self.assertIsNone(balance_of(read(obs, lambda f, roi: [row("7,101", roi)])))

    def test_a_weak_digit_on_the_plus_needs_clear_pixels_and_two_complete_reads(self):
        obs = wallet_frame(start=860, text="23,456,789+")
        fragment = row("3", (977, 24, 10, 10), .16)
        split = replace(obs, rows=(*obs.rows, fragment))
        self.assertEqual(balance_of(read(split, proper)), (7100, 23456789))
        self.assertIsNone(balance_of(read(split, None)))
        for suspect in (dict(fragment, confidence=.31), dict(fragment, text="31"),
                        dict(fragment, box=(956, 24, 10, 10))):
            self.assertIsNone(balance_of(read(replace(obs, rows=(*obs.rows, suspect)), proper)))
        painted = obs.frame.copy()
        painted[25:30, 978:981] = 250
        self.assertIsNone(balance_of(read(replace(split, frame=painted), proper)))
