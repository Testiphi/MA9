"""The one permission to start: what it is bound to, what it is asked again, and where the last question is."""
from __future__ import annotations

from dataclasses import replace
import errno
from types import SimpleNamespace
import unittest
from unittest import mock

import cv2
import numpy as np

from engine_kit import EPOCH, FIGURES, Rig, Screen, VirtualClock, car, spec
from test_daily_events import paste, row as word
from test_engine_pages import CATALOG, Film, J50, ROOT, read, shot
from ma9_agent import mp_control
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.engine import ledger as L
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.evidence import Car, Observation, PageCatalog
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Stopped, Verdict
from ma9_agent.engine.host import Host
from ma9_agent.engine.mp_flow import Choice, Selection
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.purse import Purse
from ma9_agent.engine.recovery import Fault, FaultError, day_start

MISSION_R = "车辆详情_Porsche Mission R_可开始_TouchDrive开"   # Score 3229 and five units of fuel, like the J50.
BEFORE = (500, 10000)
GOOD = car(BEFORE, "开始", figures=FIGURES)
CAR = Car.of(GOOD.facts)
START = (640, 312)
FULL = OSError(errno.ENOSPC, "No space left on device")
# One thing that is wrong with the page, and nothing else.
WRONG = dict(
    unreadable_fuel=dict(fuel=None), empty=dict(fuel=0), unreadable_tank=dict(tank=None), more_than_full=dict(fuel=4),
    less_than_chosen=dict(fuel=2), touchdrive_off=dict(touchdrive=False), touchdrive_unknown=dict(touchdrive=None),
    more_tokens=dict(blue_tokens=501), more_coins=dict(coins=10001), half_a_balance=dict(coins=None),
    unlit=dict(playable=False), unknown_button=dict(playable=None), other_score=dict(score=3403),
    other_figures=dict(figures=("312.1", "87.92", "63.47", "62.72")), other_tank=dict(tank=4),
    unnamed=dict(figures=None, score=None))


OPTIONAL = {"unreadable_tank", "more_tokens", "more_coins", "half_a_balance", "unnamed"}


def wrong(name):
    return replace(GOOD, facts={**GOOD.facts, **WRONG[name]})


class CarTests(unittest.TestCase):
    def test_two_real_cars_share_their_score_and_their_tank(self):
        one, other = (read(name).facts for name in (J50, MISSION_R))
        self.assertEqual([(f["score"], f["tank"], f["fuel"]) for f in (one, other)], [(3229, 5, 5)] * 2)
        self.assertEqual(Car.of(other).doubt(Car.of(one)), "another_car")
        self.assertEqual(Car.of(other).doubt(Car(None, 3229, 5, 5)), None)   # All that a selection reports.

    def test_what_tells_two_pages_apart(self):
        seen = Car(("1",), 3229, 5, 4)
        for chosen, doubt in ((seen, None), (Car(None, 3229, None, None), None), (Car(("1",), None, None, None), None),
                              (Car(None, 3229, 5, 4), None),
                              (Car(("1",), None, 5, 3), None), (Car(("1",), None, 5, 5), "another_car"),
                              (Car(("2",), 3229, 5, 4), "another_car"), (Car(None, 3230, 5, 4), "another_car"),
                              (Car(None, 3229, 6, 4), "another_car"), (Car(None, None, 5, 4), None)):
            self.assertEqual(seen.doubt(chosen), doubt, chosen)
        self.assertEqual(Car(None, 3229, 5, 4).or_else(Car(("1",), 1, 1, 1)), Car(("1",), 3229, 5, 4))

    def test_a_button_is_pale_for_a_moment_or_it_is_not_usable(self):
        self.assertEqual([(f["playable"], f["pulse"]) for f in (read(J50).facts, read(MISSION_R).facts)],
                         [(True, False), (False, True)])
        frame, rows = shot(J50)
        frame = frame.copy()
        frame[611:696, 993:1223] = 75
        grey = CATALOG.read(Observation(1, 0.0, frame, tuple(rows)))
        self.assertEqual((grey.page, grey.facts["playable"], grey.facts["pulse"], "发车" in grey.read.controls),
                         ("detail", False, False, False))

    def test_readable_fuel_and_button_survive_partial_figures(self):
        frame, rows = shot(J50)
        for hidden in ("350.5", "氮气"):
            left = tuple(r for r in rows if hidden not in r["text"])
            self.assertEqual(len(left), len(rows) - 1)
            seen = CATALOG.read(Observation(1, 0.0, frame, left))
            self.assertEqual((seen.page, seen.facts["figures"], seen.facts["playable"]), ("detail", None, True))

    def film(self, after_choice=J50, after_arm=None):
        """The whole route to a start. The car page may change once it was chosen, or while the start is recorded."""
        film, sent = Film(self), []

        def choose(league):
            film.show(after_choice)
            return Selection(Choice.READY, "selected_ready", 3229, car=Car.of(read(J50).facts))

        def write(entry, real=film.ledger._write):
            real(entry)
            if entry.phase == L.ARMED and after_arm:
                film.clock.sleep(.4)
                film.name = after_arm

        def tap(x, y, real=film.gateway._tap):
            if film.ledger.in_flight:
                sent.append(film.name)
                raise Stopped
            return real(x, y)
        film.choose = choose
        with mock.patch.object(film.ledger, "_write", write), mock.patch.object(film.gateway, "_tap", tap):
            return film.job.run(), sent, film.ledger

    def test_only_a_missing_choice_blocks_a_partial_fingerprint(self):
        for car in (None, Car(None, 3229, 5, 5)):
            film = Film(self)
            film.choose = lambda league, car=car: film.show(J50) or Selection(Choice.READY, "selected_ready", 3229, car=car)
            outcome = film.job.run()
            expected = ("round", 1, False) if car else ("chosen_car_not_identified", 0, False)
            self.assertEqual((outcome.result, film.ledger.used(), film.ledger.in_flight), expected)

    def test_midnight_ends_the_permit_of_a_multiplayer_start_as_well(self):
        for phase in (L.RESERVED, L.ARMED):
            film, sent = Film(self), []

            def write(entry, real=film.ledger._write):
                real(entry)
                if entry.phase == phase:
                    film.clock.offset = day_start(film.clock.wall()) + 86400 - film.clock.now

            def tap(x, y, real=film.gateway._tap):
                sent.extend([film.name] * film.ledger.in_flight)
                return real(x, y)
            with mock.patch.object(film.ledger, "_write", write), mock.patch.object(film.gateway, "_tap", tap):
                outcome = film.job.run()
            self.assertEqual((outcome.result, sent, film.ledger.in_flight), ("withheld", [], False))
            if phase == L.ARMED:
                entry = list(film.ledger.entries.values())[-1]
                self.assertEqual((entry.phase, entry.facts["reason"], entry.facts.get("delivered")),
                                 (L.CANCELLED, "not_sent:another_day", False))

    def test_multiplayer_starts_the_car_that_was_chosen_and_no_twin(self):
        self.assertEqual(self.film()[1], [J50])
        outcome, sent, ledger = self.film(after_choice=MISSION_R)
        self.assertEqual((sent, ledger.used()), ([], 0))
        _, sent, ledger = self.film(after_arm=MISSION_R)
        entry = list(ledger.entries.values())[-1]
        self.assertFalse(ledger.in_flight)
        self.assertEqual((sent, entry.phase, entry.facts.get("delivered")), ([], L.CANCELLED, False))


class EventPageTests(unittest.TestCase):
    """The car page of an event that takes tickets: a real capture with the real art of its button and its meter."""

    def page(self, price=1, printed=None, left="8/10+"):
        from test_detail_ticket_meter import _meter, _reader
        count = 0 if left == "0/10" else 8
        meter, full, bare = _meter(count)
        reader = _reader(count, full)
        self.ticket_catalog = PageCatalog(multiplayer_pages(
            ROOT, lambda image, roi: reader(image, roi) if 1050 <= roi[0] < 1185 and 145 <= roi[1] < 214 else []))
        frame, rows = shot(J50)
        frame = frame.copy()
        frame[146:214, 985:1212] = meter.frame[146:214, 985:1212]
        paste(frame, "start_" + ("one", "two")[price - 1], 1047, 622)
        rows = [dict(r, text=printed or f"开始今{price}") if r["text"] == "开始" else r for r in rows
                if not (985 < r["box"][0] < 1212 and 140 < r["box"][1] < 214)]
        return frame, [*rows, dict(meter.rows[1], text=left)]

    def see(self, frame, rows, catalog=CATALOG):
        return catalog.read(Observation(1, 0.0, frame, tuple(rows)))

    def test_the_price_is_measured_and_read(self):
        for options, facts in ((dict(), (1, 8, True)), (dict(price=2), (2, 8, True)), (dict(printed="开始今"), (1, 8, True)),
                               (dict(printed="开始1"), (1, 8, True)), (dict(printed="开始今2"), (1, 8, False)),
                               (dict(price=2, printed="开始今1"), (2, 8, False)), (dict(printed="开始今!"), (1, 8, False)),
                               (dict(left="0/10"), (1, 0, True)), (dict(left="8/1"), (1, None, True))):
            seen = self.see(*self.page(**options), catalog=self.ticket_catalog)
            self.assertEqual((seen.page, tuple(seen.facts[k] for k in ("price", "tickets", "playable"))), ("detail", facts), options)
            self.assertNotIn("发车", seen.read.controls)      # No workflow can press what costs tickets by its name.
        self.assertEqual([read(J50).facts[k] for k in ("price", "tickets", "playable")], [None, None, True])

    def test_a_start_that_takes_tickets_needs_the_same_price_and_meter(self):
        for asked, options, sent in (((8, 1), {}, 1), ((7, 1), {}, 1), ((8, 2), dict(price=2), 1), ((8, 2), {}, 0), ((8, 1), dict(price=2), 0),
                                     ((9, 1), {}, 0), ((6, 1), {}, 0), ((0, 1), dict(left="0/10"), 0), ((None, 0), {}, 0)):
            frame, rows = self.page(**options)
            clock, rig, taps = VirtualClock(), Rig([]), []
            self.addCleanup(rig.close)
            observer = Observer(lambda: clock.sleep(.2) or frame, lambda image: rows, self.ticket_catalog, clock, lambda: False)
            gateway = Gateway(observer, None, rig.ledger)
            facts = read(J50).facts

            def play(hooks):
                hooks.launch(lambda: taps.append(1) or True, at=(1060, 650), before=(facts["blue_tokens"], facts["coins"]),
                             car=Car(None, 3229, 5, 5), shown=frame, tickets=asked[0], price=asked[1])
                return Played("failed", "done", Fault.HOST)
            DailyJob("daily.cups", gateway, clock, SimpleNamespace(play=play)).run()
            self.assertEqual(len(taps), sent, (asked, options))

    def test_fuel_that_the_whole_frame_missed_is_read_again_and_never_guessed(self):
        frame, rows = shot(J50)
        without = [r for r in rows if r["text"] != "5/5"]
        fuel, = (r for r in rows if r["text"] == "5/5")
        for found, expected in (([fuel], (5, 5, True)), ([dict(fuel, confidence=.5)], (None, None, False)), ([], (None, None, False)),
                                ([dict(fuel, text="购买"), fuel], (None, None, False)), ([dict(fuel, text="575")], (None, None, False))):
            catalog = PageCatalog(multiplayer_pages(ROOT, None, lambda image, roi: found))
            facts = self.see(frame, without, catalog).facts
            self.assertEqual(tuple(facts[k] for k in ("fuel", "tank", "playable")), expected, found)
        # Its slash is sometimes read as a 7. The selection of the kernel reads that place again as well.
        catalog = PageCatalog(multiplayer_pages(ROOT, None, lambda image, roi: [fuel]))
        seven = self.see(frame, [*without, dict(fuel, text="575")], catalog).facts
        self.assertEqual((seven["fuel"], seven["playable"]), (5, True))
        # Two numbers on the frame are a contradiction, not a gap.
        catalog = PageCatalog(multiplayer_pages(ROOT, None, lambda image, roi: self.fail("nothing to read again")))
        facts = self.see(frame, [*rows, dict(fuel, text="0/5")], catalog).facts
        self.assertEqual((facts["fuel"], facts["blocked"], facts["playable"]), (None, "conflicting_fuel", False))
        full = frame.copy()
        art = cv2.imdecode(np.fromfile(ROOT / "assets/resource/image/daily_loot/full6.png", np.uint8), 1)
        full[645:645 + art.shape[0], 520:520 + art.shape[1]] = art
        self.assertEqual([self.see(full, without).facts[k] for k in ("fuel", "tank")], [6, 6])


class PermitTests(unittest.TestCase):
    """The start of a session that sends the tap itself, up to the function that would send it."""

    def start(self, screens, *, after_arm=None, **chosen):
        """``screens`` are shown one after another from the request on, the last one for good."""
        rig, sent, left = Rig([spec(p.name) for p in multiplayer_pages()]), [], [GOOD]
        self.addCleanup(rig.close)
        rig.screen = lambda: left.pop(0) if len(left) > 1 else left[0]
        self.rig = rig

        def write(entry, real=rig.ledger._write):
            real(entry)
            if entry.phase == L.ARMED and after_arm:
                rig.clock.sleep(.4)
                left[:] = after_arm

        def play(hooks):
            left[:] = screens
            hooks.launch(lambda: sent.append(rig.shown) or True, at=START, before=BEFORE, **chosen)
            return Played("failed", "done", Fault.HOST)
        with mock.patch.object(rig.ledger, "_write", write):
            self.outcome = DailyJob("daily.cups", rig.gateway, rig.clock, SimpleNamespace(play=play)).run()
        return len(sent)

    def test_optional_fields_neither_cancel_nor_repeat_a_start(self):
        for name in OPTIONAL:
            with self.subTest(name):
                self.assertEqual(self.start([wrong(name)], car=CAR), 1)
                self.assertEqual(self.start([GOOD], after_arm=[wrong(name)], car=CAR), 1)

    def test_a_page_with_one_thing_wrong_does_not_start(self):
        self.assertEqual(self.start([GOOD], car=CAR), 1)
        for name in WRONG.keys() - OPTIONAL:
            with self.subTest(name):
                self.assertEqual((self.start([wrong(name)], car=CAR), self.rig.ledger.used()), (0, 0))

    def test_nothing_may_go_wrong_while_the_start_is_recorded(self):
        for name in WRONG.keys() - OPTIONAL:
            with self.subTest(name):
                self.assertEqual(self.start([GOOD], after_arm=[wrong(name)], car=CAR), 0)
                entry = list(self.rig.ledger.entries.values())[-1]
                self.assertFalse(self.rig.ledger.in_flight)
                self.assertEqual((entry.phase, entry.facts["reason"], entry.facts.get("delivered")),
                                 (L.CANCELLED, "not_sent:page_changed", False))

    def test_the_first_proven_page_names_the_car_when_nobody_else_did(self):
        twin = wrong("other_figures")
        self.assertEqual(self.start([GOOD]), 1)
        self.assertEqual(self.start([GOOD], after_arm=[twin]), 0)

    def test_the_engine_reads_the_page_of_the_session_as_well(self):
        claim = Car(None, 3229, 3, 3)
        self.assertEqual(self.start([GOOD], car=claim, shown=GOOD), 1)
        for shown in (Screen("menu"), Screen(None), wrong("other_score"), wrong("other_tank"), wrong("less_than_chosen")):
            self.assertEqual((self.start([GOOD], car=claim, shown=shown), self.outcome.result),
                             (0, "start_not_proven:chosen_car_not_confirmed"), shown)
        # Its figures come from that page, so a twin that is there later is another car.
        self.assertEqual(self.start([wrong("other_figures")], car=claim, shown=GOOD), 0)

    def test_a_car_that_is_named_has_to_be_told_from_its_twins(self):
        """The fourth review: 350.5 was not read when the car was chosen, and its twin took over the permit."""
        claim, unread = Car(None, 3229, 3, 3), wrong("unnamed")
        for chosen in (dict(car=claim), dict(shown=unread), dict(car=claim, shown=unread),
                       dict(car=claim, shown=replace(GOOD, facts={**GOOD.facts, "figures": None}))):
            for pages in ([GOOD], [wrong("other_figures")]):       # Not even its own page may complete it later.
                self.assertEqual((self.start(pages, **chosen), self.outcome.result, self.outcome.fault, self.rig.ledger.used()),
                                 (0, "start_not_proven:chosen_car_not_identified", Fault.TRANSIENT, 0), chosen)
        self.assertEqual(self.start([GOOD], car=CAR, shown=unread), 1)     # The activity itself knew them.

    def test_another_day_or_sign_in_ends_the_permit(self):
        """Before the start is on record nothing happened, and the event is looked up again. After it only a person knows."""
        midnight = day_start(EPOCH) + 86400

        for change, reason in (("day", "another_day"), ("session", "another_session")):
            for when in ("proving", "arming"):
                rig, sent = Rig([spec(p.name) for p in multiplayer_pages()], lambda: GOOD), []
                self.addCleanup(rig.close)
                rig.clock.offset = midnight - 60

                def turn():
                    if change == "day":
                        rig.clock.offset += 60
                    else:
                        rig.gateway.purse.reconnect()

                def write(entry, real=rig.ledger._write):
                    real(entry)
                    if entry.phase == (L.RESERVED if when == "proving" else L.ARMED):
                        turn()

                def play(hooks):
                    hooks.launch(lambda: sent.append(1) or True, at=START, before=BEFORE, car=CAR)
                    return Played("failed", "done", Fault.HOST)
                with mock.patch.object(rig.ledger, "_write", write):
                    outcome = DailyJob("daily.loot", rig.gateway, rig.clock, SimpleNamespace(play=play)).run()
                self.assertEqual((sent, rig.ledger.in_flight), ([], False), (change, when, outcome))
                if when == "arming":
                    reopened = rig.open().ledger
                    entry = list(reopened.entries.values())[-1]
                    self.assertFalse(reopened.in_flight)
                    self.assertEqual((entry.phase, entry.facts["reason"], entry.facts.get("delivered")),
                                     (L.CANCELLED, "not_sent:" + reason, False))
                elif change == "day":
                    self.assertEqual((outcome.result, outcome.fault), ("withheld", None))

    def test_a_pale_button_neither_counts_nor_interrupts(self):
        pale = replace(GOOD, facts={**GOOD.facts, "playable": False, "pulse": True})
        self.assertEqual(self.start([pale], car=CAR), 0)
        self.assertEqual(self.start([pale, pale, GOOD], car=CAR), 1)
        self.assertEqual(self.start([GOOD], after_arm=[pale, pale, GOOD], car=CAR), 1)
        self.assertEqual(self.start([GOOD], after_arm=[pale], car=CAR), 0)
        # A pale frame that says something else is not excused.
        self.assertEqual(self.start([replace(pale, facts={**pale.facts, "fuel": None})], car=CAR), 0)

    def test_3d_background_pixel_motion_never_blocks_single_frame_direct_start(self):
        """MAA semantic mode: 3D showroom pixel drift between frames never triggers page_changed or tracker reset."""
        frame, rows = shot(J50)
        facts = read(J50).facts
        frames = [frame.copy() for _ in range(4)]
        for idx, im in enumerate(frames):
            im[120:420, 260:940] = np.clip(im[120:420, 260:940].astype(np.int16) + 25 * (idx + 1), 0, 255).astype(np.uint8)
        clock, rig, taps, i = VirtualClock(), Rig([]), [], [0]
        self.addCleanup(rig.close)

        def cap():
            clock.sleep(0.05)
            im = frames[min(i[0], len(frames) - 1)]
            i[0] += 1
            return im

        def rec(_im):
            clock.sleep(0.85)  # Slow Android OCR (> old AGED=0.25s)
            return list(rows)

        observer = Observer(cap, rec, CATALOG, clock, lambda: False)
        gateway = Gateway(observer, lambda x, y: taps.append((x, y)) or True, rig.ledger)

        launch_ocrs: list[int] = []

        def play(hooks):
            before_ocr = observer.ocr_calls
            hooks.launch(lambda: taps.append((1060, 650)) or True, at=(1060, 650),
                         before=(facts["blue_tokens"], facts["coins"]), car=Car.of(facts), shown=frames[0])
            launch_ocrs.append(observer.ocr_calls - before_ocr)
            return Played("failed", "done", Fault.HOST)

        DailyJob("daily.cups", gateway, clock, SimpleNamespace(play=play)).run()
        self.assertEqual(len(taps), 1)
        self.assertEqual(launch_ocrs, [2])  # 1 identify(shown) + 1 start_at OCR, zero pixel-diff retries!

    def test_a_race_that_costs_tickets_needs_them(self):
        """``shown`` is what the engine measures itself: the price on the button, and the tickets that are left."""
        for asked, shown, word, sent in (((3, 1), (3, 1), "开始1", 1), ((1, 1), (1, 1), "开始", 1), ((3, 1), (4, 1), "开始1", 1),
                                         ((3, 2), (3, 2), "开始2", 1), ((None, 0), (None, None), "开始", 1),
                                         ((0, 1), (0, 1), "开始1", 0), ((None, 1), (3, 1), "开始1", 0), ((1, 2), (1, 2), "开始2", 0),
                                         ((3, 1), (2, 1), "开始1", 0), ((3, 1), (5, 1), "开始1", 0), ((3, 1), (None, 1), "开始1", 0),
                                         ((3, 1), (3, 2), "开始1", 0), ((3, 1), (3, None), "开始1", 0), ((3, 1), (3, 1), "开始2", 0),
                                         ((None, 0), (3, 1), "开始", 0), ((None, 0), (None, None), "开始1", 0),
                                         ((None, None), (3, 1), "开始", 0), ((3, 1), (3, 1), "开始票", 0)):
            page = replace(GOOD, words=(word,), facts=dict(GOOD.facts, tickets=shown[0], price=shown[1]))
            self.assertEqual(self.start([page], car=CAR, tickets=asked[0], price=asked[1]), sent, (asked, shown, word))


class Device:
    """The real way of an input on both hosts, from the engine to the function that would touch the device."""

    def __init__(self, case, android):
        self.posted, self.page, self.pause = [], GOOD, lambda: None
        temp = Rig([])
        case.addCleanup(temp.close)
        blank = np.zeros((720, 1280, 3), np.uint8)
        if android:
            port = CallableDevicePort(capture_fn=lambda: blank, ocr_fn=lambda *a, **k: [], stop_fn=lambda: self.rig.stop,
                                      tap_fn=lambda *at: self.posted.append(at[:2]) or True,
                                      pause_wait_fn=lambda: self.pause() and False)
            context = AndroidContextBridge(port, storage=StoragePaths.android(bundle_root=ROOT, data_root=temp.folder))
        else:
            click = lambda x, y: self.posted.append((x, y)) or SimpleNamespace(succeeded=True)
            context = SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=SimpleNamespace(post_click=click)))
        self.context = context
        self.rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: self.page)
        case.addCleanup(self.rig.close)
        self.clock = self.rig.clock
        self.host = Host(context, ROOT, folder=temp.folder)
        self.gateway = Gateway(self.rig.gateway.observer, self.host.tap, self.rig.ledger,
                               changed=self.rig.gateway._changed)

    def permit(self):
        permit = self.rig.ledger.reserve("t")
        permit.expired = lambda: "run_deadline" if self.clock.monotonic() >= 100 else None
        return permit

    def start(self, send):
        return self.gateway.start_at(START, frozenset({"detail"}), self.permit(), send)

    def click(self):
        return mp_control.click(self.context, *START)


class DeliveryTests(unittest.TestCase):
    """Whatever happens between the permission and the device is noticed right in front of the device."""

    CHANGES = dict(deadline=lambda d: d.clock.sleep(200), stop=lambda d: setattr(d.rig, "stop", True),
                   offer=lambda d: setattr(d, "page", replace(GOOD, words=("开始", "购买"))),
                   covered=lambda d: setattr(d, "page", Screen("notice")), gone=lambda d: setattr(d, "page", Screen(None)))

    def both(self):
        for android in (False, True):
            with self.subTest(android=android):
                yield Device(self, android)

    def not_sent(self, device, name):
        """Deterministically blocked before reaching the device: 0 taps, cancelled on disk."""
        self.assertEqual(device.posted, [], name)
        for ledger in (device.rig.ledger, device.rig.open().ledger):
            entry = list(ledger.entries.values())[-1]
            if name != "stop":
                self.assertFalse(ledger.in_flight, name)
                self.assertEqual((entry.phase, entry.facts.get("delivered")), (L.CANCELLED, False), name)
                self.assertTrue(str(entry.facts.get("reason", "")).startswith("not_sent:"), name)
            else:
                # Desktop cancels inside _confirm; Android port may stop before check_input and leave ARMED (still 0 taps).
                self.assertIn(entry.phase, (L.CANCELLED, L.ARMED), name)

    def test_an_input_in_time_arrives_once(self):
        for device in self.both():
            self.assertEqual(device.start(device.click).verdict, Verdict.SENT)
            self.assertEqual((len(device.posted), device.rig.ledger.current.phase), (1, L.PRESSED))

    def test_a_log_that_blocks_in_front_of_the_controller(self):
        for name, change in self.CHANGES.items():
            for device in self.both():
                def send():
                    change(device)
                    device.clock.sleep(1)
                    return device.click()
                self.assertRaises(Stopped if name == "stop" else L.StartBlocked, device.start, send)
                self.not_sent(device, name)

    def test_a_pause_of_the_player_on_android(self):
        for name, change in self.CHANGES.items():
            device = Device(self, True)

            def send():
                device.pause = lambda: change(device) or device.clock.sleep(1)
                return device.click()
            self.assertRaises(Stopped if name == "stop" else L.StartBlocked, device.start, send)
            self.not_sent(device, name)

    def test_a_page_that_comes_back_may_still_be_started(self):
        """A short flash during the log costs the whole proof again. It is not an unresolved start."""
        for device in self.both():
            def send():
                device.page, before = Screen("notice"), device.clock.monotonic()
                device.clock.on_sleep = lambda: setattr(device, "page", GOOD) if device.clock.now > before + 1 else None
                device.clock.sleep(.5)
                return device.click()
            self.assertEqual((device.start(send).verdict, len(device.posted)), (Verdict.SENT, 1))

    def test_one_permission_sends_one_input(self):
        for device in self.both():
            result = device.start(lambda: device.click() and device.click())
            self.assertEqual((len(device.posted), result.verdict), (1, Verdict.UNSURE))
            self.assertTrue(device.rig.ledger.in_flight)

    def test_an_activity_cannot_swallow_the_refusal(self):
        for device in self.both():
            def send():
                device.clock.sleep(200)
                for _ in range(3):
                    try:
                        device.click()
                    except Exception:
                        pass
                return True
            self.assertRaises(L.StartWithheld, device.start, send)
            entry = list(device.rig.ledger.entries.values())[-1]
            self.assertFalse(device.rig.ledger.in_flight)
            self.assertEqual((device.posted, entry.phase, entry.facts.get("delivered")), ([], L.CANCELLED, False))

    def test_inputs_that_start_nothing_are_asked_as_well(self):
        for name, change in self.CHANGES.items():
            device = Device(self, True)
            device.page = clean = Screen("garage", buttons=("返回",))
            for _ in range(3):
                device.gateway.look()
            if name in ("deadline", "offer"):
                continue        # Only a start has a permit that ends, and a word of the car page.
            device.pause = lambda: change(device) or device.clock.sleep(1)
            press = lambda: device.gateway.press("返回", Effect.BACK)
            if name == "stop":
                self.assertRaises(Stopped, press)
            else:
                self.assertEqual(press().verdict, Verdict.HOLD, name)
            self.assertEqual((device.posted, device.rig.ledger.entries), ([], {}))
            device.page, device.pause, device.rig.stop = clean, lambda: None, False
            for _ in range(3):
                device.gateway.look()
            self.assertEqual((press().verdict, len(device.posted)), (Verdict.SENT, 1))

    def test_a_full_disk_ends_the_run_at_once_and_keeps_the_start(self):
        def log():
            raise FULL

        def failing(phase):
            def write(entry, real=device.rig.ledger._write):
                if entry.phase == phase:
                    raise FULL
                real(entry)
            return mock.patch.object(device.rig.ledger, "_write", write)
        for device in self.both():
            with self.assertRaises(FaultError) as caught:
                device.start(log)
            self.assertEqual((caught.exception.fault, device.posted, device.rig.ledger.current.phase), (Fault.HOST, [], L.ARMED))
        for phase, taps in ((L.ARMED, 0), (L.PRESSED, 1)):
            for device in self.both():
                with failing(phase), self.assertRaises((L.LedgerError, OSError)):
                    device.start(device.click)
                self.assertEqual(len(device.posted), taps, phase)
                self.assertEqual(device.rig.open().ledger.in_flight, bool(taps))


class SteadyTests(unittest.TestCase):
    """Three readings of a balance are three neighbouring frames of one sign-in."""

    PAGE = Screen("home", dict(zip(("blue_tokens", "coins"), BEFORE)))

    def rig(self, *screens):
        rig, left = Rig([spec("home"), spec("notice", modal=True), spec("twin"), spec("home2")]), list(screens)
        self.addCleanup(rig.close)
        rig.screen = lambda: left.pop(0)
        return rig

    def steady(self, rig, frames):
        return [rig.gateway.purse.read(rig.gateway.look().facts) is not None for _ in range(frames)]

    def test_any_other_frame_in_between_starts_over(self):
        ok = self.PAGE
        for other in (Screen(None), Screen("notice"), replace(ok, facts=dict(coins=1)), Screen("twin")):
            self.assertEqual(self.steady(self.rig(ok, ok, other, ok, ok, ok), 6), [False] * 5 + [True], other)

    def test_a_gap_a_foreign_input_and_a_new_session_start_over(self):
        for between in (lambda r: r.clock.sleep(6), lambda r: r.gateway.foreign_input(), lambda r: r.gateway.purse.reconnect()):
            rig = self.rig(*[self.PAGE] * 5)
            before = self.steady(rig, 2)
            between(rig)
            self.assertEqual(before + self.steady(rig, 3), [False] * 4 + [True])

    def test_offline_and_in_session_counters_are_telemetry(self):
        purse = Purse()
        purse.check((600, 20000))
        less = dict(zip(("blue_tokens", "coins"), BEFORE))
        purse.reconnect()
        self.assertEqual([purse.read(dict(less)) for _ in range(3)], [None, None, BEFORE])
        fallen = dict(less, blue_tokens=499)
        self.assertEqual([purse.read(dict(fallen)) for _ in range(2)], [None, None])
        self.assertEqual(purse.read(dict(fallen)), (499, BEFORE[1]))


if __name__ == "__main__":
    unittest.main()
