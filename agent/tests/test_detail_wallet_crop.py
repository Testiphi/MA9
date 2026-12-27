"""A narrow car-detail crop may show only the last digits of a stretched balance."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import numpy as np

from ma9_agent.currency_guard import top_bar_currency_rois
from ma9_agent.engine import mp_pages
from ma9_agent.engine.evidence import Control, Observation
from ma9_agent.engine.loot_wallet import hub_wallet, verified_wallet
from ma9_agent.engine.purse import balance_of
from ma9_agent.mp_stats import parse_top_bar_currencies
from ma9_agent.viewport import capture_canvas


def row(text, box, score=.995):
    return dict(text=text, box=box, confidence=score)


def detail_capture():
    frame, _ = capture_canvas(np.full((720, 1600, 3), 35, np.uint8), safe_inset_left=78)
    frame[20:46, 849:877] = (240, 120, 10)
    return Observation(1, 1., frame, (
        row("24,387-", (905, 23, 93, 28)), row("-", (991, 32, 10, 8), .70),
        row("12,345,678+", (1081, 23, 145, 27)), row("TOUCHDRIVE", (1110, 599, 120, 22)),
    ))


def local_read(obs, read_line):
    """Keep the real wallet path, replacing unrelated car, ticket and fuel readers."""
    status = SimpleNamespace(touchdrive_on=True, fuel_cur=6, fuel_max=6, blocked_reason=None, playable=True)
    partial = Mock(return_value=[row("87+", (956, 22, 64, 28))])
    with patch.object(mp_pages, "_start", return_value=(Control("开始", (1320, 660)), None, obs.rows, True)), \
            patch.object(mp_pages, "read_mp_detail_status", return_value=status), \
            patch.object(mp_pages, "_figures", return_value=("a", "b", "c", "d")), \
            patch.object(mp_pages, "_score", return_value=1234):
        data = mp_pages.detail(obs, read_part=partial, read_line=read_line)
    partial.assert_not_called()
    return data.facts


class DetailCurrencyCropTests(unittest.TestCase):
    def test_old_crop_would_authorize_a_suffix_but_only_complete_digits_can_replace_it(self):
        obs = detail_capture()
        bad = parse_top_bar_currencies((*obs.rows, row("87+", (956, 22, 64, 28))), frame=obs.frame)
        self.assertEqual(bad["blue_tokens"], 87)  # Reproduce the old right-edge-only call.
        calls = []

        def full_line(frame, roi):
            self.assertIs(frame, obs.frame)
            calls.append(roi)
            x, _, w, _ = roi
            self.assertLessEqual(x, 905)
            self.assertGreaterEqual(x+w, 1019)
            self.assertLess(x+w, top_bar_currency_rois(frame, anchor="stretch")["coin_text"][0])
            return [row("24,387+", roi)]

        self.assertEqual(balance_of(local_read(obs, full_line)), (24387, 12345678))
        self.assertEqual(len(set(calls)), 2)
        original = parse_top_bar_currencies(obs.rows, frame=obs.frame)
        self.assertEqual(balance_of(hub_wallet(obs, original, full_line, visible=True)), (24387, 12345678))
        self.assertEqual(calls[:2], calls[2:])

    def test_no_digit_substitution_suffix_or_old_wallet_on_uncertain_read(self):
        for token in ("87+", "87十", "24,388+", "24,387-", "24,387", ""):
            with self.subTest(token=token):
                self.assertIsNone(balance_of(local_read(detail_capture(), lambda _, roi: [row(token, roi)])))
        self.assertIsNone(balance_of(local_read(detail_capture(), None)))

    def test_extra_suffix_or_disputed_coin_amount_blocks_the_pair(self):
        obs = detail_capture()
        for other in (row("87+", (956, 22, 64, 28)), row("87十", (956, 22, 64, 28)),
                      row("12,345,679+", (1081, 23, 144, 30))):
            self.assertIsNone(balance_of(local_read(replace(obs, rows=(*obs.rows, other)), self.fail)))

    def test_an_isolated_tail_cannot_be_used_as_a_small_balance(self):
        obs = detail_capture()
        suffix = replace(obs, rows=(row("87+", (956, 22, 64, 28)), *obs.rows[2:]))
        self.assertIsNone(balance_of(local_read(suffix, None)))
        self.assertIsNone(balance_of(local_read(suffix, lambda _, roi: [row("24,387+", roi)])))
        self.assertEqual(balance_of(local_read(suffix, lambda _, roi: [row("87+", roi)])), (87, 12345678))

    def test_padded_atlas_with_complete_amount_does_not_schedule_extra_reads(self):
        obs = detail_capture()
        padded = replace(obs, rows=(row("24,387+", (902, 20, 116, 33)), *obs.rows[2:]))
        self.assertEqual(balance_of(local_read(padded, self.fail)), (24387, 12345678))

    def test_larger_projected_token_slot_still_never_bleeds_into_credits(self):
        for width, edge in ((1560, 1009), (1600, 1034), (1680, 1084)):
            with self.subTest(width=width):
                frame, _ = capture_canvas(np.full((720, width, 3), 35, np.uint8), safe_inset_left=78)
                fields = top_bar_currency_rois(frame, anchor="stretch")
                x, y, w, h = fields["blue_token_icon"]
                frame[y+6:y+h-6, x+8:x+36] = (230, 121, 20)
                coin = fields["coin_text"][0]
                rows = (row("24,387-", (edge-104, 17, 104, 36)), row("12,345,678+", (coin, 19, 150, 34)))
                obs = Observation(1, 1., frame, rows)
                original = parse_top_bar_currencies(rows, frame=frame)

                def recheck(_, roi):
                    self.assertLess(roi[0]+roi[2], coin)
                    return [row("24,387+", roi)]

                self.assertEqual(balance_of(verified_wallet(obs, original, recheck)), (24387, 12345678))
