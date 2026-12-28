"""Wallet voting remains strict for spending. A completed race can close on one fresh return."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
import unittest

import numpy as np

from engine_kit import Rig, Screen, spec
from ma9_agent.currency_guard import top_bar_currency_rois
from ma9_agent.engine import ledger as L
from ma9_agent.engine.chart import Run, Wait
from ma9_agent.engine.evidence import Observation, PageRead, Sighting
from ma9_agent.engine.loot_pages import loot_hub
from ma9_agent.engine.loot_wallet import hub_wallet
from ma9_agent.engine.mp_flow import returned
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.engine.purse import Purse, balance_of
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.mp_stats import parse_top_bar_currencies
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame


def row(text, box, confidence=.995):
    return dict(text=text, box=box, confidence=confidence)


def hub_frame(width=1600, *, icon=True):
    frame, layout = capture_canvas(np.full((720, width, 3), 35, np.uint8), safe_inset_left=52)
    fields = top_bar_currency_rois(frame, anchor="stretch")
    if icon:
        x, y, w, h = fields["blue_token_icon"]
        frame[y+6:y+h-4, x+8:x+36] = (240, 115, 15)
    right = DEFAULT_ROI_PROVIDER.rois_for("loot_hub", frame)[0][2]
    cx = fields["coin_text"][0]
    rows = (row("17,385-", (right-104, 17, 104, 36)), row("9,765,432+", (cx, 19, 152, 34)),
            row("每日车辆战利品", (183, 142, 201, 42)), row("俱乐部奖励", (1015, 207, 104, 30)),
            row("比赛", (layout.canvas_width-290, 618, 69, 45)))
    return Observation(1, 1., frame, rows, done=1., ocr_done=1.9)


def read(obs, reader, *, visible=True):
    original = parse_top_bar_currencies(obs.rows, frame=obs.frame)
    return hub_wallet(obs, original, reader, visible=visible)


def clear_line(_frame, box):
    return [row("17,385+", box)]


class ClippedTokenTests(unittest.TestCase):
    def test_only_distinct_matching_crops_restore_the_clipped_suffix(self):
        for width in (1560, 1600, 1680):
            with self.subTest(width=width):
                obs, calls = hub_frame(width), []
                original = parse_top_bar_currencies(obs.rows, frame=obs.frame)
                self.assertEqual(original, dict(blue_tokens=None, coins=9765432))
                result = loot_hub(obs, read_line=lambda frame, roi: calls.append(roi) or clear_line(frame, roi))
                self.assertEqual(balance_of(result.facts), (17385, 9765432))
                self.assertTrue(result.facts["wallet_rechecked"])
                self.assertEqual(len(set(calls)), 2)
                self.assertTrue(all(roi[0]+roi[2] > sum(obs.rows[0]["box"][::2]) for roi in calls))
                self.assertEqual(obs.rows[0]["text"], "17,385-")
                self.assertEqual(result.explained, ())

    def test_covered_hub_cannot_contribute_even_when_full_balance_is_legible(self):
        obs = hub_frame()
        full = replace(obs, rows=(dict(obs.rows[0], text="17,385+"), *obs.rows[1:]))
        self.assertIsNone(balance_of(read(full, clear_line, visible=False)))
        self.assertFalse(read(full, self.fail).get("wallet_rechecked"))
        self.assertIsNone(loot_hub(replace(full, rows=(*full.rows, row("红币", (310, 540, 60, 36))))))

    def test_overlay_touching_the_wallet_invalidates_the_atlas_read(self):
        obs = hub_frame()
        x, y, w, h = obs.rows[0]["box"]
        bind_capture(obs.frame, layout=layout_of_frame(obs.frame), overlay=(x+w-4, y, x+w+40, y+h))
        self.assertIsNone(balance_of(read(obs, self.fail)))
        full = replace(obs, rows=(dict(obs.rows[0], text="17,385+"), *obs.rows[1:]))
        self.assertIsNone(balance_of(read(full, self.fail)))

    def test_no_recovery_without_icon_credits_clipped_digits_and_fresh_capture(self):
        obs = hub_frame()
        t, c, *rest = obs.rows
        cases = (hub_frame(icon=False), replace(obs, ocr_reused=True), replace(obs, complete=False),
                 replace(obs, rows=(c, *rest)), replace(obs, rows=(t, *rest)),
                 replace(obs, rows=(dict(t, box=(878, 17, 104, 36)), c, *rest)),
                 replace(obs, rows=(dict(t, confidence=.70), c, *rest)),
                 replace(obs, rows=(dict(t, text="17,38-"), c, *rest)),
                 replace(obs, rows=(t, c, dict(c, text="9,760,000+"), *rest)),
                 replace(obs, rows=(t, c, dict(t, text="16,388+"), *rest)))
        for index, case in enumerate(cases):
            with self.subTest(case=index):
                self.assertIsNone(balance_of(read(case, clear_line)))
        self.assertIsNone(balance_of(read(obs, None)))

    def test_bad_second_crop_or_another_price_is_not_explained(self):
        obs = hub_frame()
        for bad in (lambda roi: [], lambda roi: [row("17,386+", roi)],
                    lambda roi: [row("17,385-", roi)], lambda roi: [row("17,385+", roi, .96)],
                    lambda roi: [row("17,385+", (0, 0, 12, 12))],
                    lambda roi: [row("17,385+", roi), row("¥99", roi)]):
            calls = []

            def disputed(frame, roi):
                calls.append(roi)
                return clear_line(frame, roi) if len(calls) == 1 else bad(roi)

            self.assertIsNone(balance_of(read(obs, disputed)))
            self.assertEqual(len(calls), 2)


def seen(seq, blue=630, coins=13000, **options):
    return Sighting(Observation(seq, float(seq), **options), "loot_hub",
                    PageRead(facts=dict(blue_tokens=blue, coins=coins)))


class PurseCaptureTests(unittest.TestCase):
    def test_repeated_sighting_copies_and_stale_reads_cannot_supply_votes(self):
        purse, first = Purse(), seen(1)
        for _ in range(4):
            purse.watch(first)
            self.assertIsNone(purse.read(first.facts))
            self.assertIsNone(purse.read(dict(first.facts)))
        self.assertEqual(purse.samples, 1)
        for i in (2, 3):
            current = seen(i)
            purse.watch(current)
        self.assertIsNone(purse.read(first.facts))
        self.assertEqual(purse.read(current.facts), (630, 13000))
        purse.watch(first)
        self.assertFalse(purse.has_steady)

    def test_same_sequence_retimestamped_or_mutated_facts_cannot_pass(self):
        purse, first = Purse(), seen(1)
        for at in (1., 2., 3.):
            purse.watch(replace(first, obs=replace(first.obs, at=at)))
        self.assertEqual(purse.samples, 1)
        for seq in (2, 3):
            last = seen(seq)
            purse.watch(last)
        last.facts["blue_tokens"] = 500
        self.assertIsNone(purse.read(last.facts))
        self.assertFalse(purse.has_steady)

    def test_reuse_metadata_blocks_even_if_sequence_or_flag_is_wrong(self):
        for seq, options in ((3, dict(ocr_reused=True)), (4, dict(reused_from=3))):
            purse = Purse()
            for i in range(1, 4):
                current = seen(i)
                purse.watch(current)
            self.assertTrue(purse.has_steady)
            purse.watch(replace(current, obs=Observation(seq, 4., **options)))
            self.assertIsNone(purse.read(current.facts))

    def test_reused_partial_and_reconnected_captures_break_the_vote(self):
        for event in ("reused", "partial", "reconnect", "interrupted"):
            with self.subTest(event=event):
                purse = Purse()
                for seq in (1, 2, 3):
                    last = seen(seq)
                    purse.watch(last)
                self.assertEqual(purse.read(last.facts), (630, 13000))
                if event == "reconnect":
                    purse.reconnect()
                elif event == "interrupted":
                    purse.interrupt()
                else:
                    purse.watch(seen(4, complete=event != "partial", ocr_reused=event == "reused"))
                self.assertIsNone(purse.read(last.facts))
                for seq in (5, 6):
                    fresh = seen(seq)
                    purse.watch(fresh)
                    self.assertIsNone(purse.read(fresh.facts))
                fresh = seen(7)
                purse.watch(fresh)
                self.assertEqual(purse.read(fresh.facts), (630, 13000))

    def test_slow_continuous_ocr_votes_but_external_gaps_do_not(self):
        for gap, expected in ((0., True), (5., False), (12., False)):
            purse = Purse()
            for i in range(3):
                at = i*4.95 + (gap if i == 2 else 0)
                now = replace(seen(i+1), obs=Observation(i+1, at, done=at+.1, ocr_done=at+4.6))
                purse.watch(now)
            self.assertEqual(purse.has_steady, expected)

    def test_steady_changes_update_the_display_without_terminating(self):
        purse = Purse()
        purse.check((630, 10000))
        for i in range(3):
            now = seen(i+1, blue=629)
            purse.watch(now)
        self.assertEqual(purse.read(now.facts)[0], 629)


class ReturnLedgerTests(unittest.TestCase):
    def setup_round(self):
        rig = Rig([spec("menu"), spec("loot_hub")])
        self.addCleanup(rig.close)
        rig.gateway.purse.check((630, 10000))
        permit = rig.ledger.reserve("daily.loot", before=(630, 10000), session=rig.gateway.purse.session)
        rig.ledger.arm(permit)
        rig.ledger.advance(L.ENTERED)
        rig.ledger.advance(L.FINISHED)
        callbacks = []
        memo = SimpleNamespace(result=dict(coins_earned=2800, race_time="00:32.567", finish_rank=1),
                               on_settled=callbacks.append)
        return rig, Run(rig, "daily.loot", memo), callbacks

    def test_first_fresh_hub_after_banner_books_only_race_coins_once(self):
        rig, run, callbacks = self.setup_round()
        facts = dict(blue_tokens=630, coins=13800)
        rig.screen = lambda: Screen("menu", facts)
        rig.settle(3)
        rig.screen = lambda: Screen("loot_hub", facts)
        self.assertEqual(returned(run, rig.gateway.look()).result, "round")
        self.assertEqual(returned(run, rig.gateway.look()).result, "uncredited")
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(rig.ledger.income(), {"daily.loot": (1, 2800)})
        self.assertEqual(rig.ledger.last("daily.loot").facts["net"], 3800)
        entries = [data for event, data in rig.events if event == "loot_return_wallet"]
        self.assertEqual([data["samples"] for data in entries], [1])
        self.assertFalse(any("13800" in str(data) or "630" in str(data) for data in entries))

    def test_truncated_rewards_align_wallet_ledger_and_callback_once(self):
        rig, run, callbacks = self.setup_round()
        run.memo.result["coins_earned"] = 3847
        run.memo.passive_awards, run.memo.awards_uncertain = (0, 0), False
        rig.screen = lambda: Screen("loot_hub", dict(blue_tokens=630, coins=14200))
        decision = returned(run, rig.gateway.look())
        self.assertEqual(decision.result, "round")
        self.assertEqual(rig.ledger.income(), {"daily.loot": (1, 4200)})
        self.assertEqual([(row["coins"], row["coins_earned"]) for row in callbacks], [(4200, 4200)])

    def test_partial_or_reused_return_never_closes_a_race(self):
        rig, run, callbacks = self.setup_round()
        rig.screen = lambda: Screen("loot_hub", dict(blue_tokens=630, coins=13800))
        for flags in (dict(complete=False), dict(ocr_reused=True), dict(reused_from=3)):
            initial = rig.gateway.look()
            self.assertIsInstance(returned(run, replace(initial, obs=replace(initial.obs, **flags))), Wait)
        self.assertTrue(rig.ledger.in_flight)
        self.assertEqual(callbacks, [])

    def test_unreadable_legacy_payout_closes_without_credit_or_callback(self):
        rig, run, callbacks = self.setup_round()
        rig.screen = lambda: Screen("loot_hub", dict(blue_tokens=None, coins=13800))
        decision = returned(run, rig.gateway.look())
        self.assertEqual(decision.result, "uncredited")
        self.assertIsNone(decision.facts["after"])
        self.assertEqual(rig.ledger.last("daily.loot").facts["reason"], "balance_unreadable")
        self.assertEqual(callbacks, [])
        self.assertEqual(rig.ledger.income(), {})
        self.assertEqual(rig.events[-1][1]["missing"], ["blue_tokens"])
