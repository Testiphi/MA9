"""Scripted hunt windows. No device, OCR model or account state is required."""
from __future__ import annotations

from dataclasses import dataclass, replace
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from engine_kit import VirtualClock
from ma9_agent.engine import hunt_sweep as sweep
from ma9_agent.engine.evidence import Control, Observation, PageRead, PageSpec, Risk, RiskReport, Sighting
from ma9_agent.engine.observer import Stopped
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import FaultError
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas


TITLE = "Hunt test"


@dataclass(frozen=True)
class Objective:
    cx: int
    box: tuple
    target_ms: int
    reward: str = "pack"
    kind: str = "timed"
    car: str | None = None
    amount: int | None = None
    total: int | None = None
    done: int | None = None
    met: bool = False
    locked: bool = False
    label: str = ""
    tone: str = "blue"


@dataclass(frozen=True)
class Board:
    cards: tuple
    left_edge: bool
    right_edge: bool
    title: str = TITLE
    pass_locked: bool = False


def row(text, box=(977, 200, 118, 22)):
    return dict(text=text, confidence=.99, box=box)


class HuntRig:
    """A viewport moved by the host's sole permitted swipe function."""

    STALE = 2.
    mode_key = "daily.hunt"

    def __init__(self, values=range(9), *, width=1280, height=800, inset=0, initial=0):
        self.frame, self.layout = capture_canvas(np.full((height, width, 3), 32, np.uint8), safe_inset_left=inset)
        self.values = tuple(values)
        self.host = self.gateway = self.observer = self
        self.input_guard = NS(is_ready=lambda: True)
        self.ledger = NS(current=None, veto=lambda: None)
        self.clock, self.purse = VirtualClock(), Purse()
        self.purse.check((100, 9000))
        self.swipes, self.events = [], []
        self.seq = self.invalidations = 0
        self.stop = False
        self.width, self.height, self.inset = width, height, inset
        self.pitch, self.card_width = 330, 312
        self.margin = round(.25*self.card_width)
        self.travel = max(0, 2*self.margin+self.inset+(len(self.values)-1)*self.pitch+self.card_width-width)
        self.offset = min(self.travel, initial*self.pitch)
        self.speed = self.pitch
        self.sent = True
        self.transform = lambda s: s
        self.mutate = lambda v: v

    def visible(self):
        cards = []
        for i, value in enumerate(self.values):
            x = self.margin+self.inset+i*self.pitch-self.offset
            if x >= self.inset and x+self.card_width <= self.width:
                box = (x, self.height//2-113, self.card_width, 365)
                cards.append(Objective(x+self.card_width//2, box, value*1000, car=f"Car {value}"))
        return self.mutate(Board(tuple(cards), self.offset == 0, self.offset == self.travel))

    def check(self):
        if self.stop:
            raise Stopped()

    def look(self, *, force_ocr=False):
        assert force_ocr
        self.check()
        self.seq += 1
        self.clock.sleep(.1)
        now = self.clock.monotonic()
        obs = Observation(self.seq, now, self.frame, (row("单人奖励"), row("比赛", (1050, self.height-72, 76, 35))),
                          done=now, ocr_done=now)
        controls = {"选车": Control("比赛", (1090, self.height-56), navigates=True),
                    "返回": Control("返回", (40, 30))}
        facts = dict(car_title=TITLE, pass_locked=False, ready=True, blue_tokens=100, coins=9000)
        spec = PageSpec("daily_hunt_hub", lambda _: None)
        result = self.transform(Sighting(obs, spec.name, PageRead((TITLE,), facts, controls), spec))
        self.purse.watch(result)
        return result

    def _swipe_canvas(self, start, end, ms):
        self.swipes.append((start, end, ms, self.visible()))
        step = self.speed if start[0] > end[0] else -self.speed
        self.offset = max(0, min(self.travel, self.offset+step))
        return self.sent

    def foreign_input(self):
        self.invalidations += 1
        self.purse.interrupt()

    def journal(self, event, **data):
        self.events.append((event, data))

    def run(self):
        with patch.object(sweep, "_read_view", side_effect=lambda port, title, obs: self.visible()):
            return sweep.read_hunt_board(self, TITLE)


class HuntSweepTests(TestCase):
    def test_locked_prize_label_can_scroll_but_the_car_and_red_lock_must_match(self):
        first = Board((Objective(374, (218, 286, 312, 365), 37000),
                       Objective(704, (548, 286, 312, 365), 35000),
                       Objective(1090, (934, 286, 312, 365), 31000, reward="unknown", kind="car_timed",
                                 car="Gated Car", locked=True, met=None)), False, False)
        def shift(c):
            return replace(c, cx=c.cx-47, box=(c.box[0]-47, *c.box[1:]))
        cards = tuple(map(shift, first.cards))
        key = replace(cards[-1], reward="key", done=0, total=1, met=False)
        layout = HuntRig().layout
        def overlap(c):
            return sweep._overlap(first, Board((*cards[:-1], c), False, True), 1, layout)
        self.assertEqual(overlap(key), 3)
        self.assertEqual(overlap(replace(key, target_ms=30000)), 3)  # timers are not identity
        for change in (dict(locked=False), dict(car="Other"), dict(reward="blueprint")):
            with self.assertRaisesRegex(sweep._Incomplete, "uncertain_overlap"):
                overlap(replace(key, **change))

    def test_starts_anywhere_and_returns_left_without_borrowing_input_proof(self):
        for width, height, inset, initial in ((1280, 800, 0, 0), (1280, 720, 0, 2), (1600, 720, 78, 30)):
            with self.subTest(size=(width, height), initial=initial):
                rig = HuntRig(width=width, height=height, inset=inset, initial=initial)
                cards, complete = rig.run()
                self.assertTrue(complete, rig.events)
                self.assertEqual([card.target_ms for card in cards], [i*1000 for i in rig.values])
                self.assertEqual(rig.offset, 0)
                self.assertTrue(rig.swipes)
                self.assertFalse(rig.purse.has_steady)
                self.assertGreaterEqual(rig.invalidations, len(rig.swipes))
                for (a, y), (b, bottom), ms, view in rig.swipes:
                    self.assertEqual(y, bottom)
                    self.assertGreater(min(a, b), inset)
                    self.assertLess(max(a, b), width)
                    self.assertGreaterEqual(ms, 380)
                    for endpoint in (a, b):
                        self.assertTrue(any(x < endpoint < x+w and t+.75*h < y < t+h
                                            for x, t, w, h in (c.box for c in view.cards)))
                    self.assertLessEqual(abs(a-b), 1.6*max(c.box[2] for c in view.cards))

    def test_one_window_requires_no_drag(self):
        rig = HuntRig(values=range(3))
        cards, complete = rig.run()
        self.assertTrue(complete)
        self.assertEqual((len(cards), rig.swipes), (3, []))

    def test_repeated_targets_are_preserved_not_deduplicated(self):
        rig = HuntRig(values=(0, 1, 2, 2, 3, 4, 4, 5, 6, 7))
        cards, complete = rig.run()
        self.assertTrue(complete, rig.events)
        self.assertEqual(tuple(c.target_ms//1000 for c in cards), rig.values)

    def test_two_possible_displacements_at_a_repeated_edge_block_completion(self):
        rig = HuntRig(values=(0, 1, 1, 2, 3, 4, 4, 5))
        self.assertEqual(rig.run(), ((), False))
        self.assertEqual(rig.events[-1][1]["reason"], "uncertain_overlap")

    def test_jump_no_progress_wrong_direction_and_unacknowledged_drag_fail_without_retry(self):
        for speed, sent in ((990, True), (0, True), (-330, True), (330, False)):
            with self.subTest(speed=speed, sent=sent):
                rig = HuntRig()
                rig.speed, rig.sent = speed, sent
                self.assertEqual(rig.run(), ((), False))
                self.assertEqual(len(rig.swipes), 1)
                self.assertFalse(rig.purse.has_steady)

    def test_bad_hub_and_hidden_controls_never_get_a_gesture(self):
        def change(**updates):
            return lambda seen: replace(seen, read=replace(seen.read, facts={**seen.facts, **updates}))

        for mutate in (change(pass_locked=True), change(ready=False), change(car_title="Another"),
                       change(ranking_tab=True),
                       lambda s: replace(s, page="menu"), lambda s: replace(s, spec=replace(s.spec, modal=True)),
                       lambda s: replace(s, spec=replace(s.spec, hazard=True)),
                       lambda s: replace(s, read=replace(s.read, provisional=True)),
                       lambda s: replace(s, read=replace(s.read, controls={})),
                       lambda s: replace(s, risk=RiskReport(Risk.OFFER)),
                       lambda s: replace(s, raw=RiskReport(Risk.ASK)),
                       lambda s: replace(s, obs=replace(s.obs, complete=False)),
                       lambda s: replace(s, obs=replace(s.obs, ocr_reused=True)),
                       lambda s: replace(s, obs=replace(s.obs, seq=1))):
            rig = HuntRig()
            rig.transform = mutate
            self.assertEqual(rig.run(), ((), False))
            self.assertFalse(rig.swipes)

    def test_new_dialog_unlabelled_button_or_overlay_on_drag_path_is_a_veto(self):
        for text in ("购买赛季通行证", "补票", "确认", "排行榜", "是否支付", "¥20"):
            rig = HuntRig()
            rig.transform = lambda s: replace(s, obs=replace(s.obs, rows=(*s.obs.rows, row(text))))
            self.assertEqual(rig.run(), ((), False), text)
            self.assertFalse(rig.swipes)
        for overlay in (False, True):
            rig = HuntRig()
            if overlay:
                bind_capture(rig.frame, layout=action_layout(rig.frame), overlay=(10, 540, 1250, 680))
            else:
                rig.frame[530:680] = (0, 240, 180)
            self.assertEqual(rig.run(), ((), False))
            self.assertFalse(rig.swipes)

    def test_stale_disconnected_or_stopped_calls_never_drag(self):
        for veto in ("in_flight", "disconnected", "stale", "withheld"):
            rig = HuntRig()
            if veto == "in_flight":
                rig.ledger.current = object()
            elif veto == "disconnected":
                rig.input_guard.is_ready = lambda: False
            elif veto == "withheld":
                rig.ledger.veto = lambda: "paused"
            else:
                rig.transform = lambda s: replace(s, obs=replace(s.obs, at=s.obs.at-18, done=s.obs.at-18))
            self.assertEqual(rig.run(), ((), False), veto)
            self.assertFalse(rig.swipes)
        rig = HuntRig()
        rig.stop = True
        with self.assertRaises(Stopped):
            rig.run()
        self.assertFalse(rig.swipes)

    def test_movement_inconsistent_title_or_bad_spacing_cannot_establish_a_window(self):
        for mutate in (lambda v: replace(v, title="Different"),
                       lambda v: replace(v, pass_locked=True),
                       lambda v: replace(v, cards=()),
                       lambda v: replace(v, cards=(v.cards[0], v.cards[-1])),
                       lambda v: replace(v, cards=v.cards[::-1])):
            rig = HuntRig()
            rig.mutate = mutate
            self.assertEqual(rig.run(), ((), False))
            self.assertFalse(rig.swipes)
        rig = HuntRig()
        rig.mutate = lambda v: replace(v, left_edge=bool(rig.seq % 2))
        self.assertEqual(rig.run(), ((), False))
        self.assertFalse(rig.swipes)

    def test_return_pass_must_find_the_same_progress(self):
        rig = HuntRig()

        def change(view):
            if view.left_edge and rig.swipes:
                return replace(view, cards=(replace(view.cards[0], met=True, tone="green"), *view.cards[1:]))
            return view

        rig.mutate = change
        self.assertEqual(rig.run(), ((), False))
        self.assertEqual(rig.events[-1][1]["reason"], "return_disagrees")

    def test_swipes_ignore_counter_changes_but_propagate_input_errors(self):
        rig = HuntRig()
        rig.purse.check((100, 9001))
        rig.purse.watch(rig.look(force_ocr=True))
        rig.purse.watch(rig.look(force_ocr=True))
        self.assertTrue(rig.run()[1])
        rig = HuntRig()
        rig._swipe_canvas = lambda *args: (_ for _ in ()).throw(OSError("input"))
        with self.assertRaises(OSError):
            rig.run()
        self.assertFalse(rig.purse.has_steady)

    def test_scan_is_bounded_and_a_late_hazard_aborts_at_once(self):
        final = HuntRig(values=range(15))
        cards, complete = final.run()
        self.assertTrue(complete)
        self.assertEqual((len(cards), len(final.swipes), final.offset), (15, 2*sweep._MAX_STEPS, 0))
        rig = HuntRig(values=range(80))
        self.assertEqual(rig.run(), ((), False))
        self.assertLessEqual(len(rig.swipes), sweep._MAX_STEPS)
        rig = HuntRig()
        rig.transform = lambda s: replace(s, page="purchase") if rig.swipes else s
        self.assertEqual(rig.run(), ((), False))
        self.assertEqual(len(rig.swipes), 1)
