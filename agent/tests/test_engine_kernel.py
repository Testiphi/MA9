"""Page verdicts, the input gateway and the start ledger."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from engine_kit import EPOCH, Rig, Screen, rows, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import (Observation, PageCatalog, PageRead, PageSpec, Risk, Vote, assess_risk)
from ma9_agent.engine.gateway import Effect, POLICIES, Stopped, Verdict


def risk(*words, vocabulary=()):
    return assess_risk(rows(*words), vocabulary=frozenset(vocabulary), visual=lambda f: False)


class RiskTests(unittest.TestCase):
    def test_grades_what_is_left_after_the_page_vocabulary(self):
        self.assertEqual(risk("经典系列赛", "继续").level, Risk.CLEAR)
        self.assertEqual(risk("€").level, Risk.GLYPH)
        self.assertEqual(risk("€30").level, Risk.OFFER)
        self.assertEqual(risk("观看广告").level, Risk.NOUN)
        self.assertEqual(risk("观看广告", vocabulary={"广告"}).level, Risk.CLEAR)
        self.assertEqual(risk("购买").level, Risk.OFFER)
        self.assertEqual(risk("购买", "确定").level, Risk.DIALOG)

    def test_vocabulary_never_hides_another_word(self):
        self.assertGreaterEqual(risk("观看广告", "购买", vocabulary={"广告"}).level, Risk.OFFER)

    def test_purchase_pixels_need_no_text(self):
        self.assertEqual(assess_risk([], object(), visual=lambda f: True).level, Risk.DIALOG)


class CatalogTests(unittest.TestCase):
    def read(self, *specs, page="a"):
        return PageCatalog(specs, visual=lambda f: False).read(Observation(1, 0.0, Screen(page)))

    @staticmethod
    def always(name, **options):
        return PageSpec(name, lambda obs: PageRead(), **options)

    def test_two_matches_are_unknown_unless_one_is_stricter(self):
        self.assertIsNone(self.read(self.always("a"), self.always("b")).page)
        self.assertEqual(self.read(self.always("a"), self.always("b", covers=frozenset({"a"}))).page, "b")

    def test_overlay_hides_the_page_behind_it(self):
        self.assertEqual(self.read(self.always("hub"), self.always("popup", modal=True)).page, "popup")

    def test_a_failing_reader_makes_the_frame_unknown(self):
        def broken(obs):
            raise KeyError("x")
        found = self.read(self.always("a"), PageSpec("b", broken))
        self.assertIsNone(found.page)
        self.assertIn("reader_error:b", found.note)

    def test_a_vote_needs_equal_consecutive_values(self):
        vote = Vote(2)
        self.assertEqual([vote.push(v) for v in (5, 6, 6, None, 6, 6)], [None, None, 6, None, None, 6])


class GatewayTests(unittest.TestCase):
    SPECS = [spec("page"), spec("receipt", vocabulary={"蓝币"}), spec("shop", modal=True, hazard=True)]

    def rig(self, page="page", *buttons, **screen):
        self.shown = Screen(page, buttons=buttons, **screen)
        rig = Rig(self.SPECS, lambda: self.shown)
        self.addCleanup(rig.close)
        return rig

    def test_there_is_no_effect_for_spending(self):
        self.assertEqual({e.value for e in Effect}, {"open", "back", "dismiss", "continue", "start_race"})
        self.assertEqual(set(POLICIES), set(Effect))

    def test_needs_repeated_frames_and_a_named_control(self):
        rig = self.rig("page", "进入")
        self.assertEqual(rig.gateway.press("进入", Effect.OPEN).reason, "no_page")
        rig.settle(1)
        self.assertEqual(rig.gateway.press("进入", Effect.OPEN).reason, "unstable")
        self.assertEqual(rig.gateway.press("缺失", Effect.OPEN).verdict, Verdict.HOLD)
        rig.settle(1)
        self.assertEqual(rig.gateway.press("进入", Effect.OPEN).verdict, Verdict.SENT)
        self.assertEqual(rig.taps, ["进入"])

    def test_one_sighting_authorizes_at_most_one_input(self):
        rig = self.rig("page", "进入")
        rig.settle()
        self.assertTrue(rig.gateway.press("进入", Effect.OPEN).dispatched)
        self.assertEqual(rig.gateway.press("进入", Effect.OPEN).verdict, Verdict.HOLD)
        self.assertEqual(len(rig.taps), 1)

    def test_spending_labels_are_refused_for_every_effect(self):
        for label in ("购买", "补充燃料", "50", "¥6", "解锁", "使用代币", "BUY"):
            for effect in Effect:
                rig = self.rig("page", label)
                rig.settle()
                permit = rig.ledger.reserve("t") if effect is Effect.START_RACE else None
                self.assertEqual(rig.gateway.press(label, effect, permit).verdict, Verdict.VETO, (label, effect))
                self.assertEqual(rig.taps, [])

    def test_purchase_dialog_accepts_only_its_close_control(self):
        rig = self.rig("shop", "X", "确定", "继续", words=("购买", "确定", "¥30"))
        rig.settle()
        for control, effect in (("确定", Effect.DISMISS), ("继续", Effect.CONTINUE), ("X", Effect.OPEN)):
            self.assertEqual(rig.gateway.press(control, effect).verdict, Verdict.VETO)
        self.assertTrue(rig.gateway.press("X", Effect.DISMISS).dispatched)

    def test_a_spending_look_needs_three_frames_to_end_a_run_and_one_to_stop_a_tap(self):
        rig = self.rig("page", "继续")
        rig.settle(3)
        self.shown = Screen("page", buttons=("继续",), words=("购买", "确定"))
        verdicts = []
        for _ in range(3):
            rig.settle(1)
            verdicts.append(rig.gateway.press("继续", Effect.CONTINUE).verdict)
        self.assertEqual(verdicts, [Verdict.HOLD, Verdict.HOLD, Verdict.VETO])
        self.assertEqual(rig.taps, [])

    def test_a_lone_symbol_costs_a_frame_instead_of_the_run(self):
        rig = self.rig("page", "继续", words=("€",))
        rig.settle(2)
        self.assertEqual(rig.gateway.press("继续", Effect.CONTINUE).reason, "unstable")
        rig.settle(1)
        self.assertTrue(rig.gateway.press("继续", Effect.CONTINUE).dispatched)

    def test_a_race_does_not_start_next_to_any_risk(self):
        rig = self.rig("page", "开始", words=("€",))
        rig.settle(8)
        self.assertEqual(rig.gateway.press("开始", Effect.START_RACE, rig.ledger.reserve("t")).verdict, Verdict.HOLD)

    def test_a_moving_control_is_not_pressed(self):
        rig = self.rig("page", "进入")
        rig.settle()
        self.shown = Screen("page", buttons=("进入",), moved=1)
        self.assertEqual(rig.gateway.press("进入", Effect.OPEN).reason, "control_moved")
        self.assertEqual(rig.taps, [])

    def test_start_is_on_disk_before_the_tap_and_only_with_a_permit(self):
        rig = self.rig("page", "开始")
        rig.settle()
        self.assertEqual(rig.gateway.press("开始", Effect.START_RACE).verdict, Verdict.VETO)
        permit = rig.ledger.reserve("t")
        found = []
        rig.tap = lambda x, y: found.append(json.loads(rig.ledger.path.read_text("utf-8").splitlines()[-1])) or True
        self.assertTrue(rig.gateway.press("开始", Effect.START_RACE, permit).dispatched)
        self.assertEqual(found[0]["phase"], L.ARMED)
        rig.settle()
        with self.assertRaises(L.StartBlocked):
            rig.gateway.press("开始", Effect.START_RACE, permit)
        self.assertEqual(len(rig.taps), 1)

    def test_no_tap_when_the_start_cannot_be_recorded(self):
        rig = self.rig("page", "开始")
        rig.settle()
        permit = rig.ledger.reserve("t")
        with mock.patch("ma9_agent.engine.ledger.os.fsync", side_effect=OSError):
            with self.assertRaises(L.LedgerError):
                rig.gateway.press("开始", Effect.START_RACE, permit)
        self.assertEqual(rig.taps, [])

    def test_a_device_error_after_the_tap_leaves_the_start_open(self):
        rig = self.rig("page", "开始")
        rig.settle()

        def broken(x, y):
            raise OSError("adb")
        rig.tap = broken
        self.assertEqual(rig.gateway.press("开始", Effect.START_RACE, rig.ledger.reserve("t")).verdict, Verdict.UNSURE)
        self.assertTrue(rig.ledger.in_flight)

    def test_stop_is_checked_before_every_capture(self):
        rig = self.rig("page", "进入")
        rig.settle()
        rig.stop = True
        with self.assertRaises(Stopped):
            rig.gateway.press("进入", Effect.OPEN)
        self.assertEqual(rig.taps, [])


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path, self.now = Path(temp.name) / "starts.jsonl", EPOCH

    def open(self, **options):
        return L.StartLedger(self.path, lambda: self.now, **options)

    def test_an_open_start_blocks_every_other_one_also_after_a_restart(self):
        for phase in (L.ARMED, L.PRESSED, L.ENTERED, L.FINISHED):
            self.path.unlink(missing_ok=True)
            ledger = self.open()
            ledger.arm(ledger.reserve("a"))
            if phase != L.ARMED:
                ledger.advance(phase) if phase != L.ENTERED else ledger.advance(L.PRESSED)
            for book in (ledger, self.open()):
                with self.assertRaises(L.StartBlocked):
                    book.reserve("b")
                self.assertTrue(book.in_flight)

    def test_a_crash_before_arming_never_reached_the_game(self):
        self.open().reserve("a")
        again = self.open()
        self.assertFalse(again.in_flight)
        self.assertEqual(again.used("a"), 0)
        again.reserve("a")

    def test_only_a_read_refusal_is_not_counted(self):
        ledger = self.open()
        for phase, used in ((L.REJECTED, 0), (L.UNRESOLVED, 1), (L.FINISHED, 2)):
            ledger.arm(ledger.reserve("a"))
            ledger.advance(phase)
            if phase == L.FINISHED:
                ledger.advance(L.SETTLED)
            self.assertEqual(ledger.used("a"), used)

    def test_closed_entries_never_reopen(self):
        for closed in L.CLOSED:
            self.assertNotIn(closed, L.NEXT)
        ledger = self.open()
        permit = ledger.reserve("a")
        ledger.arm(permit)
        ledger.advance(L.ENTERED)
        for phase in (L.REJECTED, L.CANCELLED, L.ARMED):
            with self.assertRaises(L.StartBlocked):
                ledger.advance(phase)

    def test_a_torn_last_line_is_dropped_and_a_damaged_one_blocks(self):
        ledger = self.open()
        ledger.arm(ledger.reserve("a"))
        whole = self.path.read_bytes()
        self.path.write_bytes(whole + b'{"id":1,"pha')
        self.assertEqual(self.open().current.phase, L.ARMED)
        self.assertEqual(self.path.read_bytes(), whole)
        self.path.write_bytes(b"x\n" + whole)
        with self.assertRaises(L.LedgerError):
            self.open()

    def test_compaction_keeps_recent_history(self):
        ledger = self.open()
        for _ in range(20):
            ledger.arm(ledger.reserve("a"))
            ledger.advance(L.UNRESOLVED)
        small = self.open(keep=5, limit=100)
        self.assertEqual(len(small.entries), 5)
        self.assertEqual(self.open().reserve("a").entry.id, 21)


if __name__ == "__main__":
    unittest.main()
