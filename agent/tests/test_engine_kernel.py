"""Page verdicts, the input gateway, the purse and the start ledger."""
from __future__ import annotations

from dataclasses import replace
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from engine_kit import EPOCH, Rig, Screen, rows, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import (Observation, PageCatalog, PageRead, PageSpec, Risk, Vote, assess_risk)
from ma9_agent.engine.gateway import Effect, POLICIES, Stopped, Verdict
from ma9_agent.engine.purse import Purse, balance_of
from ma9_agent.engine.recovery import Fault, FaultError


def risk(*words, explained=()):
    found = rows(*words)
    return assess_risk(found, explained=[found[i] for i in explained], visual=lambda f: False)


class RiskTests(unittest.TestCase):
    def test_grades(self):
        for words, level in ((("经典系列赛", "继续"), Risk.CLEAR), (("€",), Risk.GLYPH), (("确定",), Risk.ASK),
                             (("价格",), Risk.ASK), (("观看广告",), Risk.NOUN), (("€30",), Risk.OFFER),
                             (("购买",), Risk.OFFER), (("购买", "确定"), Risk.DIALOG)):
            self.assertEqual(risk(*words).level, level, words)
        self.assertEqual(list(Risk), sorted(Risk))

    def test_an_explanation_covers_one_row_and_not_its_word(self):
        self.assertEqual(risk("观看广告", explained=[0]).level, Risk.CLEAR)
        self.assertEqual(risk("观看广告", "观看广告", explained=[0]).level, Risk.NOUN)
        self.assertEqual(risk("观看广告", "购买", explained=[0]).level, Risk.OFFER)
        copy = [dict(r) for r in rows("观看广告")]   # Equal text in another row object explains nothing.
        self.assertEqual(assess_risk(rows("观看广告"), explained=copy, visual=lambda f: False).level, Risk.NOUN)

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
    SPECS = [spec("page"), spec("receipt", explains=("蓝币",)), spec("shop", modal=True, hazard=True)]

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
        before = rig.gateway.observer.seq
        self.assertEqual(rig.gateway.press("进入", Effect.OPEN).verdict, Verdict.SENT)
        self.assertEqual(rig.gateway.observer.seq, before + 1)   # One more complete reading belongs to every input.
        self.assertEqual(rig.taps, ["进入"])

    def test_frames_agree_on_the_control_and_on_every_risk_word(self):
        """The page alone was enough before. What changes here is a button, a place or a word."""
        still = dict(buttons=("进入",))
        for change in (dict(buttons=("登入#进入",)), dict(buttons=("别处", "别处", "进入")), dict(still, words=("€",))):
            rig = self.rig("page", "进入")
            rig.settle(3)
            self.shown = Screen("page", **change)
            rig.settle(1)
            self.assertEqual(rig.gateway.press("进入", Effect.OPEN).reason, "unstable", change)
            self.shown = Screen("page", **still)
            rig.settle(1)
            self.assertEqual(rig.gateway.press("进入", Effect.OPEN).reason, "unstable", change)
            self.assertEqual(rig.taps, [])

    def test_a_change_during_the_last_look_is_noticed(self):
        for change in (Screen(None), Screen("shop", buttons=("X",)), Screen("page", buttons=("进入",), words=("€",)),
                       Screen("page", buttons=("进入",), words=("购买", "确定")), Screen("page")):
            rig = self.rig("page", "进入")
            rig.settle(4)
            self.shown = change
            self.assertEqual(rig.gateway.press("进入", Effect.OPEN).verdict, Verdict.HOLD, change)
            self.assertEqual(rig.taps, [])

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

    def test_a_permit_belongs_to_a_start_and_to_nothing_else(self):
        for effect in set(Effect) - {Effect.START_RACE}:
            rig = self.rig("page", "返回")
            rig.settle()
            self.assertEqual(rig.gateway.press("返回", effect, rig.ledger.reserve("t")).reason, "start_permit")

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

    def test_an_explained_word_allows_a_receipt_but_never_a_start(self):
        rig = self.rig("receipt", "继续", "开始", words=("蓝币",))
        rig.settle(4)
        self.assertEqual(rig.gateway.review("开始", Effect.START_RACE, rig.ledger.reserve("t")).verdict, Verdict.HOLD)
        self.assertTrue(rig.gateway.press("继续", Effect.CONTINUE).dispatched)

    def test_a_race_does_not_start_next_to_any_risk(self):
        for word in ("€", "确定", "蓝币", "购买"):
            rig = self.rig("page", "开始", words=(word,))
            rig.settle(8)
            self.assertEqual(rig.gateway.press("开始", Effect.START_RACE, rig.ledger.reserve("t")).verdict, Verdict.HOLD)

    def test_after_a_slow_reading_the_pixels_are_compared_once_more(self):
        moved, covered = Screen("page", buttons=("进入",), moved=1), Screen("shop", buttons=("X",))
        for change in (moved, covered):
            rig = self.rig("page", "进入")
            rig.settle(3)
            rig.reading = 1.0
            real, count = rig.screen, []
            rig.screen = lambda: count.append(1) or (change if len(count) == 2 else real())
            rig.catalog.visual = lambda frame: frame.page == "shop"
            self.assertEqual(rig.gateway.press("进入", Effect.OPEN).reason, "changed_while_reading")
            self.assertEqual((len(count), rig.taps), (2, []))
            rig.settle(2)
            self.assertTrue(rig.gateway.press("进入", Effect.OPEN).dispatched)

    def start_at(self, rig, page="page", point=(640, 312), send=None, pages=frozenset({"page"})):
        permit, sent = rig.ledger.reserve("t"), []
        return rig.gateway.start_at(point, pages, permit, send or (lambda: sent.append(1) or True)), permit, sent

    def test_a_delegated_start_is_proven_like_any_other(self):
        rig = self.rig("page", words=("开始",))
        result, permit, sent = self.start_at(rig)
        self.assertEqual((result.verdict, sent, permit.entry.phase), (Verdict.SENT, [1], L.PRESSED))
        for shown, options in ((Screen("page"), {}), (Screen("receipt", words=("开始",)), {}),
                               (Screen("page", words=("开始", "€")), {}), (Screen("page", words=("开始", "确定")), {}),
                               (Screen("page", words=("开始",)), dict(point=(200, 312))),
                               (Screen("page", words=("重新开始",)), {}), (Screen("page", words=("购买开始",)), {})):
            rig = self.rig("page")
            self.shown = shown
            result, permit, sent = self.start_at(rig, **options)
            self.assertEqual((result.verdict, sent, permit.entry.phase), (Verdict.HOLD, [], L.RESERVED), shown)
        rig = self.rig("page", words=("开始", "购买", "确定"))
        result, _, sent = self.start_at(rig)
        self.assertEqual((result.verdict, result.reason, sent), (Verdict.VETO, "spending_dialog", []))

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

    def test_everything_is_asked_again_after_the_start_was_written(self):
        """The entry stays open in each case. The process knows that nothing was sent, a person has to release it."""
        def slow(rig, permit):
            rig.clock.sleep(30)

        def stop(rig, permit):
            rig.stop = True

        def late(rig, permit):
            rig.ledger.veto = lambda: "deadline"

        def expired(rig, permit):
            permit.expired = lambda: "run_deadline"

        def covered(rig, permit):
            rig.clock.sleep(1)
            self.shown = Screen("shop", buttons=("X",))

        def other_word(rig, permit):
            rig.clock.sleep(1)
            self.shown = Screen("page", buttons=("开始",), words=("购买",))
        for change, raised, reason in ((slow, None, None), (stop, Stopped, "stopped"), (late, L.StartWithheld, "deadline"),
                                       (expired, L.StartWithheld, "run_deadline"), (covered, L.StartBlocked, "page_changed"),
                                       (other_word, L.StartBlocked, "page_changed")):
            with self.subTest(change.__name__):
                rig = self.rig("page", "开始")
                rig.settle()
                permit, real = rig.ledger.reserve("t"), rig.ledger._write

                def write(entry):
                    real(entry)
                    if entry.phase == L.ARMED:
                        change(rig, permit)
                rig.ledger._write = write
                press = lambda: rig.gateway.press("开始", Effect.START_RACE, permit)
                if raised is None:
                    self.assertTrue(press().dispatched)
                    self.assertEqual((len(rig.taps), permit.entry.phase), (1, L.PRESSED))
                    continue
                self.assertRaises(raised, press)
                reopened = rig.open().ledger
                entry = reopened.entries[permit.entry.id]
                self.assertFalse(reopened.in_flight)
                self.assertEqual((rig.taps, entry.phase, entry.facts["reason"], entry.facts.get("delivered")),
                                 ([], L.CANCELLED, f"not_sent:{reason}", False))

    def test_a_failed_capture_is_no_answer_and_no_input(self):
        """An independent review: one such failure in the last question counted as a start that may have been sent."""
        for effect in (Effect.START_RACE, Effect.OPEN):
            for failures in (1, 99):
                with self.subTest(effect=effect, failures=failures):
                    button = "进入" if effect is Effect.OPEN else "开始"
                    rig = self.rig("page", button)
                    rig.settle()
                    permit, screen, left = None, rig.screen, []

                    def capture():
                        if left:
                            left.pop()
                            raise RuntimeError("capture_failed")
                        return screen()
                    rig.screen = capture
                    if effect is Effect.START_RACE:
                        permit, real = rig.ledger.reserve("t"), rig.ledger._write

                        def write(entry):
                            real(entry)
                            if entry.phase == L.ARMED:
                                rig.clock.sleep(1)
                                left.extend([1] * failures)
                        rig.ledger._write = write
                    else:
                        rig.gateway._journal = lambda event, **facts: rig.clock.sleep(1) or left.extend([1] * failures)
                    press = lambda: rig.gateway.press(button, effect, permit)
                    if permit and failures > 1:
                        self.assertRaisesRegex(L.StartBlocked, "not_sent:no_picture", press)
                        self.assertFalse(rig.ledger.in_flight)
                        self.assertEqual((rig.taps, permit.entry.phase, permit.entry.facts.get("delivered")),
                                         ([], L.CANCELLED, False))
                    elif permit:
                        self.assertEqual((press().verdict, len(rig.taps), permit.entry.phase), (Verdict.SENT, 1, L.PRESSED))
                    else:
                        self.assertEqual((press().verdict, rig.taps), (Verdict.HOLD, []))

    def test_a_mistake_in_the_last_question_is_reported_and_nothing_is_sent(self):
        rig = self.rig("page", "开始")
        rig.settle()
        permit = rig.ledger.reserve("t")
        with mock.patch.object(rig.gateway, "_confirm", side_effect=[mock.Mock(), KeyError("x")]):
            self.assertRaises(KeyError, rig.gateway.press, "开始", Effect.START_RACE, permit)
        self.assertEqual((rig.taps, rig.open().ledger.in_flight), ([], True))

    def test_a_run_that_ends_while_the_button_is_proven_records_no_start(self):
        rig = self.rig("page", "开始")
        rig.settle()
        permit, real = rig.ledger.reserve("t"), rig.gateway._prove
        rig.gateway._prove = lambda request: (real(request), setattr(permit, "expired", lambda: "run_ended"))[0]
        self.assertRaisesRegex(L.StartWithheld, "run_ended", rig.gateway.press, "开始", Effect.START_RACE, permit)
        self.assertEqual((rig.taps, permit.entry.phase), ([], L.RESERVED))

    def test_a_doubt_of_the_permit_counts_on_every_frame(self):
        for doubtful in (1, 2, 3, 4):        # Which of the four frames before the tap leaves a doubt.
            rig = self.rig("page", "开始")
            rig.settle(3)
            permit = rig.ledger.reserve("t")
            permit.doubt = lambda seen: "not_sure" if seen.obs.seq == doubtful else None
            result = rig.gateway.press("开始", Effect.START_RACE, permit)
            self.assertEqual((result.verdict, rig.taps, permit.entry.phase), (Verdict.HOLD, [], L.RESERVED), doubtful)

    def test_a_slow_look_never_keeps_a_purchase_page_open(self):
        """The dialog that is being closed looks like one on the last picture too."""
        rig = self.rig("shop", "X", words=("购买", "确定"))
        rig.catalog.visual, rig.reading = lambda frame: frame.page == "shop", 1.0
        rig.settle(3)
        self.assertTrue(rig.gateway.press("X", Effect.DISMISS).dispatched)

    def test_the_page_may_be_proven_again_while_nothing_was_sent(self):
        """A change right after the record is not final. The same permit is still unused."""
        for back in (True, False):
            rig = self.rig("page", "开始")
            rig.settle()
            clean, permit, real = self.shown, rig.ledger.reserve("t"), rig.ledger._write

            def write(entry):
                real(entry)
                if entry.phase == L.ARMED:
                    rig.clock.sleep(1)
                    self.shown = Screen("page", buttons=("开始",), words=("购买",))
                    armed.append(rig.clock.now)
            armed, rig.ledger._write = [], write
            rig.clock.on_sleep = lambda: setattr(self, "shown", clean) if back and armed and rig.clock.now > armed[0] + .5 else None
            press = lambda: rig.gateway.press("开始", Effect.START_RACE, permit)
            if back:
                self.assertTrue(press().dispatched)
                self.assertGreater(rig.clock.now, armed[0] + 1)      # The whole proof, not one lucky frame.
            else:
                self.assertRaises(L.StartBlocked, press)
            self.assertEqual((len(rig.taps), len(armed), permit.entry.phase),
                             (back, 1, L.PRESSED if back else L.CANCELLED))

    def test_a_start_is_not_proven_across_a_gap(self):
        for pause, enough in ((1, True), (600, False)):
            rig = self.rig("page", "开始")
            rig.settle(3)
            rig.clock.sleep(pause)
            self.assertEqual(rig.gateway.press("开始", Effect.START_RACE, rig.ledger.reserve("t")).dispatched, enough)

    def test_a_slow_capture_is_as_old_as_its_beginning(self):
        rig = self.rig("page")
        for seconds, age in ((.2, 0), (1.5, 1.5)):
            rig.gateway.observer._capture = lambda: rig.clock.sleep(seconds) or self.shown
            seen = rig.gateway.observer.glance()
            self.assertAlmostEqual(rig.clock.now - seen.at, age)

    TOP = (((0, 0, 1280, 20), "left", "top"),)

    def restless(self, glimpse, effect, *, lively=(), cells=60):
        """A page of which some cells look different on every single picture."""
        rig = self.rig("page", "进入", "开始")
        rig.glimpse, rig.reading = glimpse, .5
        rig.open()
        rig.catalog.pages["page"] = replace(rig.catalog.pages["page"], lively=lively)
        rig.gateway._changed = lambda a, b: frozenset((x, 0) for x in range(cells))
        rig.settle(4)
        start = effect is Effect.START_RACE
        result = rig.gateway.press("开始" if start else "进入", effect, rig.ledger.reserve("t") if start else None)
        return result.reason, len(rig.taps)

    def test_a_page_that_never_rests_is_read_again_before_it_is_left(self):
        """No animation is excused. What changed is read, and has to be as harmless as everything else."""
        for glimpse, result in ((.05, ("", 1)), (None, ("changed_while_reading", 0)), (.5, ("keeps_changing", 0))):
            self.assertEqual(self.restless(glimpse, Effect.OPEN), result)
            self.assertEqual(self.restless(glimpse, Effect.START_RACE, lively=self.TOP), result)
        # Next to a Start only the places that are known to shimmer are read. Everything else starts over.
        self.assertEqual(self.restless(.05, Effect.START_RACE), ("changed_while_reading", 0))
        left = (((0, 0, 1180, 20), "left", "top"),)
        self.assertEqual(self.restless(.05, Effect.START_RACE, lively=left), ("changed_while_reading", 0))
        self.assertEqual(self.restless(.05, Effect.START_RACE, lively=left, cells=59), ("", 1))

    def test_what_is_new_in_a_changed_place_decides(self):
        """The third review: a word that was added where the page glows went out with the tap."""
        for effect, button in ((Effect.OPEN, "进入"), (Effect.START_RACE, "开始")):
            # One sign alone may be a misread mark. Where nothing starts, one more whole frame than usual settles that.
            for word, sent in (("金币", True), ("购买", False), ("€", effect is Effect.OPEN), ("确定", False)):
                rig = self.rig("page", button)
                rig.reading, rig.glimpse = .5, .05
                rig.open()
                rig.catalog.pages["page"] = replace(rig.catalog.pages["page"], lively=(((580, 280, 700, 340), "left", "top"),))
                rig.gateway._changed = lambda a, b: frozenset(product(range(30, 34), (15,))) if a != b else frozenset()
                rig.settle(4)
                clean, count = self.shown, []
                later = replace(clean, words=(word,))
                rig.screen = lambda: count.append(1) or (later if len(count) > 1 else clean)
                permit = rig.ledger.reserve("t") if effect is Effect.START_RACE else None
                self.assertEqual((rig.gateway.review(button, effect, permit).dispatched, len(rig.taps)), (True, 0))
                # Even a harmless word was never seen on a whole frame, so the evidence starts over. Then it goes on.
                results = []
                while not (results and results[-1]) and len(results) < 6:
                    results.append(rig.gateway.press(button, effect, permit).dispatched)
                    rig.settle(1)
                self.assertEqual((results[0], results[-1], len(rig.taps)), (False, sent, sent), word)

    def test_one_single_frame_has_to_vouch_for_a_newer_picture(self):
        """The fourth review: half a word on each of two frames that were read, and the whole word on the last picture."""
        left, right = frozenset({(1, 9), (2, 9)}), frozenset({(3, 9), (4, 9)})
        drawn = dict(left=left, right=right, both=left | right)
        for last, result in (("left", ("", 1)), ("right", ("", 1)), ("both", ("changed_while_reading", 0))):
            rig = self.rig("page", "进入", facts=dict())
            rig.reading = .5
            rig.gateway._changed = lambda a, b: drawn[a.words[0]] ^ drawn[b.words[0]]
            rig.catalog.pages["page"] = replace(rig.catalog.pages["page"], read=lambda obs, read=rig.catalog.pages["page"].read:
                                                read(replace(obs, frame=replace(obs.frame, words=()))))
            pages, count = [replace(self.shown, words=(w,)) for w in ("left", "right")], []
            rig.screen = lambda: count.append(1) or pages[len(count) % 2]
            rig.settle(4)
            rig.screen = lambda: count.append(1) or (replace(self.shown, words=(last,)) if len(count) > 5 else pages[len(count) % 2])
            self.assertEqual((rig.gateway.press("进入", Effect.OPEN).reason, len(rig.taps)), result, last)

    def test_nothing_that_was_seen_before_a_pause_counts_after_it(self):
        """The fourth review: one unchanged picture renewed evidence of any age."""
        for pause, reason in ((4.0, ""), (6.0, "changed_while_reading")):
            rig = self.rig("page", "进入")
            rig.settle(4)
            press = rig.gateway._send
            rig.gateway._send = lambda send, ask: rig.clock.sleep(pause) or press(send, ask)
            self.assertEqual((rig.gateway.press("进入", Effect.OPEN).reason, len(rig.taps)), (reason, int(not reason)), pause)
            rig.gateway._send = press
            tries = 1
            while reason and not rig.gateway.press("进入", Effect.OPEN).dispatched:      # Proven anew, it goes out.
                rig.settle(1)
                tries += 1
            self.assertEqual((len(rig.taps), tries > 1), (1, bool(reason)))

    def test_a_capture_that_was_held_up_is_as_old_as_it_was_asked_for(self):
        slow = Observation(2, 1.0, done=6.2)
        self.assertEqual([slow.apart(Observation(1, at, done=at)) for at in (1.0, 1.3)], [True, False])
        self.assertFalse(replace(slow, done=None).apart(Observation(1, 1.0)))
        for held, looks in ((1.5, 1), (3.0, 2)):       # Right in front of the device the second one is not believed.
            rig, count = self.rig("page", "进入"), []
            rig.settle(4)

            def last_moment(send, ask, real=rig.gateway._send):
                rig.clock.sleep(1)
                rig.screen = lambda: count.append(1) or (rig.clock.sleep(held) if len(count) == 1 else None) or self.shown
                return real(send, ask)
            rig.gateway._send = last_moment
            self.assertTrue(rig.gateway.press("进入", Effect.OPEN).dispatched)
            self.assertEqual((len(count), len(rig.taps)), (looks, 1), held)

    def test_a_balance_after_a_capture_that_was_held_up_is_the_first_one_again(self):
        facts = dict(blue_tokens=600, coins=5000)
        for returned, steady in ((1.9, (600, 5000)), (6.4, None)):
            purse = Purse()
            for at, done in ((1.0, 1.0), (1.3, 1.3), (1.8, returned)):
                purse.watch(mock.Mock(facts=facts, obs=Observation(1, at, done=done)))
            self.assertEqual(purse.read(facts), steady)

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


class PurseTests(unittest.TestCase):
    def balance(self, blue=600, coins=5000):
        return dict(blue_tokens=blue, coins=coins)

    def steady(self, purse, **facts):
        return [purse.read(self.balance(**facts)) for _ in range(3)][-1]

    def test_both_numbers_or_nothing(self):
        self.assertEqual(balance_of(self.balance()), (600, 5000))
        for facts in ({}, dict(coins=5000), dict(blue_tokens=600), dict(blue_tokens=600, coins=None),
                      dict(blue_tokens=600, coins=-1), dict(blue_tokens=True, coins=1), dict(blue_tokens="600", coins=1)):
            self.assertIsNone(balance_of(facts))

    def test_a_number_is_believed_after_three_equal_readings_of_the_pair(self):
        purse = Purse()
        self.assertEqual([purse.read(f) for f in (self.balance(), self.balance(), self.balance(coins=5001))], [None] * 3)
        self.assertEqual([purse.read(f) for f in (self.balance(), self.balance(), {}, self.balance())], [None] * 4)
        self.assertEqual(self.steady(Purse()), (600, 5000))

    def test_any_steady_fall_is_a_fault_and_a_misread_is_not(self):
        for facts, reason in ((dict(blue=599), "blue_tokens_dropped"), (dict(coins=4999), "coins_dropped"),
                              (dict(blue=700, coins=0), "coins_dropped"), (dict(blue=0, coins=9999), "blue_tokens_dropped")):
            purse = Purse()
            self.steady(purse)
            purse.read(self.balance(**facts))
            self.steady(purse)
            for _ in range(2):                      # A fall repeats itself, however often it is reported.
                with self.assertRaises(FaultError) as caught:
                    self.steady(purse, **facts)
                self.assertEqual((caught.exception.fault, caught.exception.reason), (Fault.WALLET, reason))

    def test_a_new_sign_in_begins_with_its_own_baseline(self):
        purse = Purse()
        self.steady(purse)
        first = purse.session
        purse.reconnect()
        self.assertNotEqual(purse.session, first)
        self.assertEqual(self.steady(purse, blue=1), (1, 5000))


BEFORE = (600, 5000)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path, self.now = Path(temp.name) / "starts.jsonl", EPOCH

    def open(self, **options):
        return L.StartLedger(self.path, lambda: self.now, **options)

    def start(self, ledger, *phases, job="a", **facts):
        """A start that went through these phases after it was armed."""
        permit = ledger.reserve(job, **{**dict(session="s", before=BEFORE), **facts})
        ledger.arm(permit)
        for phase in phases:
            ledger.advance(phase)
        return permit.entry

    def receipt(self, entry, **changes):
        return L.Receipt(**{**dict(job="a", session="s", start=entry.id, coins=2500, after=(600, 7500)), **changes})

    def phases(self):
        return [json.loads(line)["phase"] for line in self.path.read_text("utf-8").splitlines()]

    OPEN = ((), (L.PRESSED,), (L.PRESSED, L.ACCEPTED), (L.PRESSED, L.ENTERED), (L.PRESSED, L.FINISHED), (L.UNRESOLVED,))

    def test_two_processes_with_one_file_never_both_arm_a_start(self):
        for first in ("reserve", "arm", "between"):
            self.path.unlink(missing_ok=True)
            one, other = self.open(), self.open()
            permit = one.reserve("a")
            if first == "reserve":
                self.assertRaises(L.LedgerError, other.reserve, "b")
            elif first == "arm":
                other = self.open()                    # It cancels what it finds unarmed.
                self.assertRaises(L.LedgerError, one.arm, permit)
                other.arm(other.reserve("b"))
            else:                                      # Both have looked, and then both write.
                other, real, calls = self.open(), L.os.fsync, []

                def write_too(handle):
                    real(handle)
                    if not calls:
                        calls.append(1)
                        with self.path.open("ab") as stream:
                            stream.write(b'{"id":2,"job":"b","phase":"reserved","opened":1.0,"updated":1.0,"facts":{}}\n')
                one = self.open()
                with mock.patch("ma9_agent.engine.ledger.os.fsync", write_too):
                    self.assertRaises(L.LedgerError, one.reserve, "a")
            with self.assertRaises((L.LedgerError, L.StartBlocked)):    # And it stays that way in this process.
                one.arm(one.reserve("a"))
    def test_an_open_start_blocks_every_other_one_in_every_process_on_every_day(self):
        for phases in self.OPEN:
            self.path.unlink(missing_ok=True)
            ledger = self.open()
            self.start(ledger, *phases)
            for wait in (0, 0, 86400, 30 * 86400):
                self.now += wait
                for job in ("a", "b"):
                    with self.assertRaises(L.StartBlocked):
                        ledger.reserve(job)
                self.assertTrue(ledger.in_flight)
                ledger = self.open()

    def test_an_unresolved_start_is_released_by_a_person_only(self):
        ledger = self.open()
        entry = self.start(ledger, L.UNRESOLVED)
        for phase in {*L.NEXT, *L.CLOSED} - {L.UNRESOLVED}:
            with self.assertRaises(L.StartBlocked):
                ledger.advance(phase)
        with self.assertRaises(L.StartBlocked):
            ledger.settle(self.receipt(entry))
        for number in (entry.id + 1, 0):
            with self.assertRaises(L.StartBlocked):
                ledger.release(number)
        self.assertEqual(self.open().current.phase, L.UNRESOLVED)
        ledger.release(entry.id, "looked")
        again = self.open()
        self.assertEqual((again.in_flight, again.used("a"), again.entries[1].phase), (False, 1, L.RELEASED))
        self.assertEqual(again.entries[1].facts["was"], L.UNRESOLVED)
        with self.assertRaises(L.StartBlocked):
            again.release(entry.id)
        again.reserve("b")

    def test_a_crash_before_arming_never_reached_the_game(self):
        self.open().reserve("a")
        again = self.open()
        self.assertEqual((again.in_flight, again.used("a")), (False, 0))
        again.reserve("a")

    def test_only_a_read_refusal_is_not_counted(self):
        ledger = self.open()
        for phases, close, used in (((), lambda e: ledger.advance(L.REJECTED), 0),
                                    ((L.UNRESOLVED,), lambda e: ledger.release(e.id), 1),
                                    ((L.PRESSED, L.FINISHED), lambda e: ledger.settle(self.receipt(e, coins=None)), 2),
                                    ((L.PRESSED, L.FINISHED), lambda e: ledger.settle(self.receipt(e)), 3)):
            close(self.start(ledger, *phases))
            self.assertEqual((ledger.used("a"), ledger.used("b")), (used, 0))

    def test_closed_entries_never_reopen_and_nothing_goes_back(self):
        self.assertFalse(L.CLOSED & set(L.NEXT))
        self.assertTrue(all({*L.NEXT, *L.CLOSED} >= after for after in L.NEXT.values()))
        ledger = self.open()
        self.start(ledger, L.PRESSED, L.ENTERED)
        for phase in (L.REJECTED, L.CANCELLED, L.ARMED, L.ACCEPTED, L.UNRESOLVED):
            with self.assertRaises(L.StartBlocked):
                ledger.advance(phase)
        for phase in (L.VERIFIED, L.BOOKED):   # The caller cannot claim these, whatever it saw.
            ledger.advance(L.FINISHED)
            with self.assertRaises(L.StartBlocked):
                ledger.advance(phase)

    def test_a_race_is_booked_after_its_receipt_was_verified(self):
        ledger = self.open()
        entry = ledger.settle(self.receipt(self.start(ledger, L.PRESSED, L.ENTERED, L.FINISHED), marks=("0120000", 2)))
        self.assertEqual(self.phases()[-3:], [L.FINISHED, L.VERIFIED, L.BOOKED])
        self.assertEqual((entry.phase, entry.facts["coins"], entry.facts["net"]), (L.BOOKED, 2500, 2500))
        self.assertEqual((ledger.income(), ledger.income(since=self.now + 1)), ({"a": (1, 2500)}, {}))
        self.assertEqual(self.open().income(), {"a": (1, 2500)})

    def test_every_part_of_a_receipt_has_to_agree(self):
        good = (L.PRESSED, L.ENTERED, L.FINISHED)
        for reason, phases, facts, changes in (
                ("another_session", good, {}, dict(session="t")),
                ("another_session", good, dict(session=None), dict(session=None)),
                ("delivery_unconfirmed", (L.FINISHED,), {}, {}),
                ("no_result", good, {}, dict(coins=None)), ("no_income", good, {}, dict(coins=0)),
                ("no_income", good, {}, dict(coins=0, after=BEFORE)), ("balance_unreadable", good, {}, dict(after=None)),
                ("balance_unreadable", good, dict(before=None), {}), ("balance_disagrees", good, {}, dict(after=(599, 7500))),
                ("balance_disagrees", good, {}, dict(after=(600, 7499))), ("balance_disagrees", good, {}, dict(after=BEFORE))):
            with self.subTest(reason=reason, changes=changes):
                self.path.unlink(missing_ok=True)
                ledger = self.open()
                entry = ledger.settle(self.receipt(self.start(ledger, *phases, **facts), **changes))
                self.assertEqual((entry.phase, entry.facts["reason"]), (L.UNCREDITED, reason))
                self.assertEqual((ledger.income(), ledger.used("a"), ledger.in_flight), ({}, 1, False))

    def test_no_receipt_ends_a_race(self):
        """That a race is over and that it earned something are two questions. Only the first one closes it."""
        for phases in ((L.PRESSED, L.ACCEPTED), (L.PRESSED, L.ENTERED)):
            for changes in ({}, dict(session="t"), dict(coins=None), dict(after=None), dict(after=(599, 7500))):
                with self.subTest(phases=phases, changes=changes):
                    self.path.unlink(missing_ok=True)
                    ledger = self.open()
                    receipt = self.receipt(self.start(ledger, *phases), **changes)
                    self.assertRaises(L.StartBlocked, ledger.settle, receipt)
                    self.assertRaises(L.StartBlocked, ledger.advance, L.UNCREDITED)
                    ledger = self.open()
                    self.assertEqual((ledger.current.phase, ledger.income()), (phases[-1], {}))
                    self.assertRaises(L.StartBlocked, ledger.reserve, "a")
                    ledger.advance(L.FINISHED)
                    self.assertIn(ledger.settle(receipt).phase, (L.BOOKED, L.UNCREDITED))
                    self.assertFalse(ledger.in_flight)

    def test_a_receipt_of_another_race_cannot_close_this_one(self):
        for phases in ((L.PRESSED, L.ENTERED), (L.PRESSED, L.ENTERED, L.FINISHED)):
            for changes in (dict(job="b"), dict(start=99), dict(start=None)):
                with self.subTest(phases=phases, changes=changes):
                    self.path.unlink(missing_ok=True)
                    ledger = self.open()
                    receipt = self.receipt(self.start(ledger, *phases), **changes)
                    self.assertRaises(L.StartBlocked, ledger.settle, receipt)
                    ledger = self.open()
                    self.assertEqual((ledger.current.phase, ledger.income()), (phases[-1], {}))
                    self.assertRaises(L.StartBlocked, ledger.reserve, "b")

    def test_a_remark_is_kept_with_a_race_that_is_over(self):
        ledger = self.open()
        entry = self.start(ledger, L.PRESSED, L.ENTERED, L.FINISHED)
        self.assertIsNone(ledger.last("a"))
        self.assertRaises(L.StartBlocked, ledger.remark, entry, guard="lost")      # It is still open.
        ledger.settle(self.receipt(entry))
        self.now += 60
        ledger.remark(entry, guard="lost")
        for changes in (dict(guard=""), dict(coins=9), dict(before=None)):         # Nothing recorded changes.
            self.assertRaises(L.StartBlocked, ledger.remark, entry, **changes)
        ledger.cancel_unarmed(ledger.reserve("a").entry.job)
        for again in (ledger, self.open()):
            last = again.last("a")
            self.assertEqual((last.id, last.phase, last.facts["guard"], last.updated), (1, L.BOOKED, "lost", self.now))
            self.assertEqual((again.income(), again.used(), again.last("b")), ({"a": (1, 2500)}, 1, None))

    def test_the_same_result_is_booked_once(self):
        ledger, good = self.open(), (L.PRESSED, L.ENTERED, L.FINISHED)
        seen = [ledger.settle(self.receipt(self.start(ledger, *good, job=job), job=job, marks=marks)).phase
                for job, marks in (("a", ("0120000", 2)), ("a", ("0120000", 2)), ("a", ("0120001", 2)),
                                   ("b", ("0120000", 2)), ("a", ()), ("a", ()), ("a", ("0120001", 2)))]
        # Only the race before can leave its pages behind. A time that comes back later is another race.
        self.assertEqual(seen, [L.BOOKED, L.UNCREDITED, L.BOOKED, L.BOOKED, L.BOOKED, L.BOOKED, L.BOOKED])

    def test_a_crash_between_verifying_and_booking_books_it_once(self):
        ledger = self.open()
        entry, real = self.start(ledger, L.PRESSED, L.ENTERED, L.FINISHED), ledger._write

        def crash(line):
            if line.phase == L.BOOKED:
                raise L.LedgerError("killed")
            real(line)
        ledger._write = crash
        with self.assertRaises(L.LedgerError):
            ledger.settle(self.receipt(entry))
        self.assertEqual(self.phases()[-1], L.VERIFIED)
        for _ in range(3):
            again = self.open()
            self.assertEqual((again.income(), again.in_flight), ({"a": (1, 2500)}, False))
        self.assertEqual(self.phases().count(L.BOOKED), 1)

    def test_a_withheld_start_never_reaches_the_tap(self):
        ledger = self.open()
        permit = ledger.reserve("a")
        ledger.veto = lambda: "deadline"
        with self.assertRaises(L.StartWithheld):
            ledger.arm(permit)
        self.assertEqual((permit.used, ledger.in_flight), (False, False))
        ledger.cancel_unarmed("deadline")
        with self.assertRaises(L.StartWithheld):
            ledger.reserve("a")
        self.assertEqual(ledger.used("a"), 0)

    def test_a_torn_last_line_is_dropped_and_a_damaged_one_blocks(self):
        ledger = self.open()
        self.start(ledger)
        whole = self.path.read_bytes()
        self.path.write_bytes(whole + b'{"id":1,"pha')
        self.assertEqual(self.open().current.phase, L.ARMED)
        self.assertEqual(self.path.read_bytes(), whole)
        for damaged in (b"x\n" + whole, whole.replace(b'"armed"', b'"settled"'), whole + whole.replace(b'"id":1', b'"id":2')):
            self.path.write_bytes(damaged)
            with self.assertRaises(L.LedgerError):
                self.open()

    def test_nothing_is_written_behind_half_a_line(self):
        """A full disk or an interrupt. The process may go on for a while, and its next line would damage both."""
        for error in (OSError, KeyboardInterrupt):
            self.path.unlink(missing_ok=True)
            ledger = self.open()
            self.start(ledger, L.PRESSED)
            with mock.patch.object(ledger, "_line", lambda entry: b'{"id":1,"pha'), \
                    mock.patch("ma9_agent.engine.ledger.os.fsync", side_effect=error):
                with self.assertRaises(L.LedgerError if error is OSError else error):
                    ledger.advance(L.ENTERED)
            with self.assertRaises(L.LedgerError):
                ledger.advance(L.ENTERED)
            self.assertEqual(ledger.current.phase, L.PRESSED)
            self.assertEqual(self.open().advance(L.ENTERED).phase, L.ENTERED)

    def test_compaction_keeps_recent_history_and_the_open_start(self):
        ledger = self.open()
        for _ in range(20):
            ledger.release(self.start(ledger, L.UNRESOLVED).id)
        self.start(ledger, L.UNRESOLVED)
        small = self.open(keep=5, limit=100)
        self.assertEqual((len(small.entries), small.current.id), (5, 21))
        again = self.open(keep=1, limit=100)
        self.assertEqual((list(again.entries), again.in_flight), ([21], True))
        again.release(21)
        self.assertEqual(self.open().reserve("a").entry.id, 22)

    def test_compaction_does_not_forget_what_was_counted(self):
        ledger = self.open()
        for number, job in enumerate("aababbaaab"):
            ledger.settle(self.receipt(self.start(ledger, L.PRESSED, L.FINISHED, job=job), job=job, marks=(number,)))
        before, day = ledger.income(), self.now
        self.assertEqual(before, dict(a=(6, 15000), b=(4, 10000)))
        for keep in (5, 2, 1):
            small = self.open(keep=keep, limit=100)
            self.assertEqual((len(small.entries), small.income()), (keep, before))
        self.assertEqual(self.open().income(since=day), dict(b=(1, 2500)))   # Only entries that are still there have a date.


if __name__ == "__main__":
    unittest.main()
