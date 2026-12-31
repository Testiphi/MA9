"""The state loop, its graph checker, the fault ladders and the long-run scheduler."""
from __future__ import annotations

from dataclasses import replace
import json
import unittest
from unittest import mock

from engine_kit import EPOCH, Rig, Screen, VirtualClock, car, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import REFRESH, Campaign, Plan, day_start, game_day, next_game_day
from ma9_agent.engine.chart import (Budget, Chart, ChartError, Engine, Fail, Finish, Go, Interrupt, Outcome, Press,
                                    State, Wait)
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.recovery import (CONFLICTS, DAY, HARD, HOUR, LADDERS, Fault, FaultError, Recovery, Rung, Step,
                                       ladders)

SPECS = [spec(n) for n in ("home", "hub", "detail", "race", "result")] + [
    spec("notice", modal=True), spec("refused", modal=True), spec("shop", modal=True, hazard=True)]


BEFORE = (600, 5000)


def states(**changes):
    def raced(run, now):
        run.saw(L.ENTERED)
        return Wait()

    def result(run, now):
        run.saw(L.FINISHED)
        return Finish("round" if run.settle(coins=2500, after=(600, 7500)).phase == L.BOOKED else "uncredited")

    table = dict(
        home=State("home", on=dict(home=lambda r, n: Press("进入", Effect.OPEN), hub=lambda r, n: Go("launch")),
                   exits=frozenset({"launch"}), effects=frozenset({Effect.OPEN})),
        launch=State("launch", on=dict(detail=press_start), waits=frozenset({"hub"}), exits=frozenset({"race"}),
                     effects=frozenset({Effect.START_RACE}), exhausted=Fail(Fault.TRANSIENT, "no_detail")),
        race=State("race", on=dict(race=raced, result=result), waits=frozenset({"detail"}),
                   exits=frozenset({"reconcile"}), exhausted=Go("reconcile")),
        reconcile=State("reconcile", on=dict(race=lambda r, n: Go("race"), result=lambda r, n: Go("race")),
                        waits=frozenset({"detail", "home", "hub"}), exits=frozenset({"race"}), budget=Budget(20),
                        exhausted=Fail(Fault.START_UNKNOWN, "no_race")),
        refused=State("refused", on=dict(refused=lambda r, n: Press("X", Effect.DISMISS),
                                         home=lambda r, n: Fail(Fault.REFUSED, "refused")),
                      effects=frozenset({Effect.DISMISS})),
    )
    table.update(changes)
    return table


def press_start(run, now):
    return Press("开始", Effect.START_RACE, then="race", facts=dict(before=BEFORE, price=0, zero_ticket_verified=True))


def refuse(run, now):
    run.saw(L.REJECTED)
    return Go("refused")


def chart(**changes):
    return Chart("demo", "home", states(**changes), reconcile="reconcile", interrupts=dict(
        notice=Interrupt(lambda r, n: Press("X", Effect.DISMISS)),
        refused=Interrupt(refuse, exits=frozenset({"refused"}))))


class World:
    """A tiny game: a tap moves it to the next page after a delay."""

    def __init__(self, test, **changes):
        self.page, self.pending, self.popups = "home", [], []
        self.rig = Rig(SPECS, self.screen, self.tap)
        test.addCleanup(self.rig.close)
        self.chart, self.starts, self.deaf = chart(**changes), 0, set()
        self.route = {("home", "进入"): [(1, "hub"), (3, "detail")],
                      ("detail", "开始"): [(1, "race"), (30, "result")]}

    BUTTONS = dict(home=("进入",), detail=("开始",), notice=("X",), refused=("X",), shop=("X", "确定"))

    def screen(self):
        while self.pending and self.pending[0][0] <= self.rig.clock.now:
            self.page = self.pending.pop(0)[1]
        page = self.popups[-1] if self.popups else self.page
        buttons = self.BUTTONS.get(page, ())
        return car(BEFORE, price=0, zero_ticket_verified=True, buttons=buttons) if page == "detail" else Screen(page, buttons=buttons)

    def tap(self, x, y):
        label = self.rig.taps[-1]
        page = self.screen().page
        self.starts += label == "开始"
        if label in self.deaf:
            return True
        if self.popups:
            self.popups.pop()
        else:
            self.pending = [(self.rig.clock.now + d, p) for d, p in self.route.get((page, label), [])]
        return True

    def run(self, job="demo", **options):
        return Engine(self.chart, self.rig.gateway, self.rig.clock, journal=self.rig.journal, **options).run(job)

    @property
    def phases(self):
        return [e.phase for e in self.rig.ledger.entries.values()]


class EngineTests(unittest.TestCase):
    def test_capture_timeout_and_account_recheck_are_distinct(self):
        world = World(self)
        world.chart = replace(world.chart, taken="notice")
        world.rig.gateway.observer._capture = mock.Mock(side_effect=[
            RuntimeError("等待录屏新帧超时，未使用旧画面"), RuntimeError("OCR 未就绪 private text")])
        outcome = world.run()
        self.assertEqual(outcome.fault, Fault.BUG)
        failures = [(event, fields["state"], fields["stage"], fields["cause"])
                    for event, fields in world.rig.events if event in ("exception", "no_picture")]
        self.assertEqual(failures, [("exception", "home", "run", "frame_timeout"),
                                    ("no_picture", "home", "account_recheck", "ocr_unavailable")])
        self.assertNotIn("private text", str(world.rig.events))
        self.assertFalse(world.rig.taps)

    def test_a_gap_starts_the_watch_over(self):
        """Fifteen seconds of nothing but menus end a race, so nobody may count time in which he saw nothing."""
        for held in (0, 4, 7):
            for where in ("capture", "handler"):
                seen, shown = [], []
                world = World(self)
                pause = lambda here: here == where and len(shown) == 10 and world.rig.clock.sleep(held)

                def watch(run, now):
                    seen.append(run.watched)
                    pause("handler")
                    return Wait()
                world.chart.states["home"] = replace(world.chart.states["home"], on=dict(home=watch), budget=Budget(20),
                                                     exhausted=Fail(Fault.STUCK, "watched"))
                world.rig.screen = lambda: (shown.append(1), pause("capture")) and Screen("home")
                self.assertEqual(world.run().result, "watched")
                self.assertEqual(any(b < a for a, b in zip(seen, seen[1:])), held > 5, (held, where, seen))

    def test_a_round_from_home_to_result(self):
        world = World(self)
        outcome = world.run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "round"))
        self.assertEqual(world.rig.taps, ["进入", "开始"])
        self.assertFalse(world.rig.ledger.in_flight)

    def test_a_popup_is_closed_and_the_interrupted_input_is_not_repeated(self):
        world = World(self)
        world.route["home", "进入"] = [(1, "hub"), (6, "detail")]
        original = world.tap

        def tap(x, y):
            done = original(x, y)
            if world.rig.taps[-1] == "进入":
                world.popups.append("notice")
            return done
        world.rig.tap = tap
        self.assertEqual(world.run().result, "round")
        self.assertEqual(world.rig.taps, ["进入", "X", "开始"])

    def test_a_popup_that_keeps_returning_is_a_fault(self):
        world = World(self)
        world.popups = ["notice"] * 50
        outcome = world.run()
        self.assertEqual((outcome.fault, outcome.result), (Fault.STUCK, "recurring:notice"))
        self.assertEqual(world.rig.taps.count("X"), 4)

    def test_a_start_without_any_reaction_is_pressed_once_and_stays_used(self):
        world = World(self)
        world.deaf = {"开始"}
        outcome = world.run()
        self.assertEqual((outcome.fault, outcome.state), (Fault.START_UNKNOWN, "reconcile"))
        self.assertEqual(world.starts, 1)
        self.assertEqual([e.phase for e in world.rig.ledger.entries.values()], [L.PRESSED])
        self.assertEqual(world.rig.ledger.used("demo"), 1)

    def test_a_new_process_accounts_for_an_open_race_without_pressing_start(self):
        world = World(self)
        world.rig.ledger.arm(world.rig.ledger.reserve("demo", before=BEFORE, session=world.rig.gateway.purse.session))
        world.rig.open()
        world.page, world.pending = "race", [(10, "result")]
        self.assertEqual(world.run().result, "uncredited")   # Its receipt belongs to a session that is gone.
        self.assertEqual((world.starts, world.phases), (0, [L.UNCREDITED]))

    def test_an_open_start_is_only_answered_for_by_its_own_job(self):
        for job, phase, preview in (("other", L.PRESSED, False), ("demo", L.UNRESOLVED, False), ("demo", L.ENTERED, True)):
            with self.subTest(job=job, phase=phase, preview=preview):
                world = World(self)
                world.rig.ledger.arm(world.rig.ledger.reserve("demo"))
                world.rig.ledger.advance(phase)
                world.page = "result"
                # A preview sees the unexpected result page, not the live job's pending ledger.
                self.assertEqual(world.run(job, preview=preview).fault, Fault.LOST if preview else Fault.START_UNKNOWN)
                self.assertEqual((world.rig.taps, world.phases), ([], [phase]))

    def test_a_refused_match_closes_the_start_through_the_declared_exit(self):
        world = World(self)
        world.route["detail", "开始"] = [(1, "refused")]
        world.route["refused", "X"] = [(1, "home")]
        outcome = world.run()
        self.assertEqual((outcome.fault, outcome.result), (Fault.REFUSED, "refused"))
        self.assertEqual(world.rig.ledger.used(), 0)
        self.assertEqual(world.starts, 1)

    def activity(self, act, *effects, **options):
        """A chart whose first state is an activity that may ask for a start by itself."""
        launch = State("launch", run=act, exits=frozenset({"race"}), effects=frozenset(effects))
        world = World(self, home=State("home", on=dict(home=lambda r, n: Go("launch")), exits=frozenset({"launch"})),
                      launch=launch, **options)
        world.screen, screen = lambda: car(BEFORE, "开始", page=world.page, price=0, zero_ticket_verified=True, buttons=("开始",)), world.screen
        world.rig.screen = world.screen
        return world

    def launch(self, run, taps, **facts):
        return run.launch(lambda: taps.append(1) or True, at=(640, 312), pages=frozenset({"home"}),
                          **{**dict(before=BEFORE, price=0, zero_ticket_verified=True), **facts})

    def test_only_a_declared_state_may_start_whoever_asks(self):
        for effects, preview, sent in (((), False, 0), ((Effect.OPEN,), False, 0), ((Effect.START_RACE,), True, 0),
                                       ((Effect.START_RACE,), False, 1)):
            taps = []

            def act(run):
                self.launch(run, taps)
                run.saw(L.FINISHED)
                run.settle(coins=1, after=(600, 5001))
                return Finish("round")
            world = self.activity(act, *effects)
            outcome = world.run(preview=preview)
            self.assertEqual((len(taps), outcome.fault), (sent, None if sent else Fault.BUG), (effects, preview))
            self.assertEqual(world.phases, [L.BOOKED] * sent)

    def test_a_page_handler_may_not_start_in_another_state(self):
        world = World(self, home=State("home", on=dict(home=press_start), exits=frozenset({"launch"}),
                                       effects=frozenset({Effect.OPEN})))
        self.assertEqual((world.run().fault, world.rig.taps, world.phases), (Fault.BUG, [], []))
        world = World(self)
        self.assertEqual((world.run(preview=True).fault, world.starts, world.phases), (Fault.BUG, 0, []))

    def test_a_run_never_asks_for_a_second_start(self):
        taps = []

        def act(run):
            self.launch(run, taps)
            run.saw(L.FINISHED)
            run.settle(coins=1, after=(600, 5001))
            self.launch(run, taps)
        world = self.activity(act, Effect.START_RACE)
        self.assertEqual((world.run().fault, len(taps), world.phases), (Fault.START_UNKNOWN, 1, [L.BOOKED]))

    def test_the_right_to_start_ends_with_the_activity_that_has_it(self):
        """Neither a popup in front of its state nor a request that comes later may use it."""
        kept, taps = [], []

        def later(run, now):
            self.launch(run, taps)
            return Fail(Fault.HOST, "sent")

        def act(run):
            kept.append(run)
            return Wait()
        world = self.activity(act, Effect.START_RACE)
        world.chart = Chart("demo", "home", world.chart.states, reconcile="reconcile",
                            interrupts={**world.chart.interrupts, "notice": Interrupt(later)})
        pages = iter(["home"] * 6)
        world.rig.screen = lambda: car(BEFORE, "开始", page=next(pages, "notice"), price=0, zero_ticket_verified=True)
        self.assertEqual((world.run().fault, taps, len(kept)), (Fault.BUG, [], 1))   # A popup.
        self.assertRaises(ChartError, self.launch, kept[-1], taps)        # Its own run, after the end.
        self.assertEqual((taps, world.rig.ledger.used()), ([], 0))

    def test_every_frame_before_a_start_has_to_prove_the_car_page(self):
        good = dict(touchdrive=True, fuel=2)
        for changes, page in ((dict(touchdrive=False), None), (dict(touchdrive=None), None), (dict(fuel=0), None),
                              (dict(coins=None), None), (dict(blue_tokens=601), None), (dict(coins=5001), None)):
            for last in (1,):          # Single-frame MAA proof: any wrong fact on the proven frame blocks launch.
                taps, shown = [], []

                def screen():
                    shown.append(1)
                    return car(BEFORE, "开始", page="home", price=0, zero_ticket_verified=True, **{**good, **(changes if len(shown) >= last else {})})

                def act(run):
                    shown.clear()
                    self.launch(run, taps)
                world = self.activity(act, Effect.START_RACE)
                world.rig.screen = screen
                world.run()
                expected = 1 if set(changes) <= {"coins", "blue_tokens"} else 0
                self.assertEqual((len(taps), world.rig.ledger.used()), (expected, expected), (changes, last))

    def test_a_counter_change_before_the_start_is_telemetry(self):
        taps = []
        world = self.activity(lambda run: self.launch(run, taps), Effect.START_RACE)
        world.rig.screen = lambda: car((599, 5000), "开始", page="home", price=0, zero_ticket_verified=True)
        world.run()
        self.assertEqual((taps, world.rig.ledger.used()), ([1], 1))

    def test_a_new_session_during_the_proof_ends_the_permit(self):
        taps = []

        def act(run):
            world.rig.screen = lambda: world.rig.gateway.purse.reconnect() or car(BEFORE, "开始", page="home", price=0, zero_ticket_verified=True)
            self.launch(run, taps)
        world = self.activity(act, Effect.START_RACE)
        outcome = world.run()
        self.assertEqual((outcome.kind, taps, world.rig.ledger.used()), ("failed", [], 0))

    def test_the_time_of_a_run_can_end_while_the_start_is_written(self):
        for slow, sent in ((0.0, [1]), (200.0, [])):
            taps = []

            def act(run):
                world.rig.clock.sleep(1400)
                return self.launch(run, taps)
            world = self.activity(act, Effect.START_RACE)
            real = world.rig.ledger._write

            def write(entry):
                real(entry)
                world.rig.clock.sleep(slow * (entry.phase == L.ARMED))
            with mock.patch.object(world.rig.ledger, "_write", write):
                world.run()
            self.assertEqual(taps, sent, slow)
            if not sent:
                entry = list(world.rig.open().ledger.entries.values())[-1]
                self.assertFalse(world.rig.ledger.in_flight)
                self.assertEqual((entry.phase, entry.facts["reason"], entry.facts.get("delivered")),
                                 (L.CANCELLED, "not_sent:run_deadline", False))

    def test_a_storage_fault_in_a_handler_is_not_a_mistake_of_the_chart(self):
        for error, fault in ((OSError(28, "full"), Fault.HOST), (KeyError("x"), Fault.BUG), (ConnectionResetError(10054, "x"), Fault.BUG)):
            def broken(run, now):
                raise error
            world = World(self, home=State("home", on=dict(home=broken), exits=frozenset({"launch"})))
            self.assertEqual(world.run().fault, fault, repr(error))

    def test_no_price_or_zero_without_proof_cannot_launch(self):
        for price in (None, 0):
            taps = []
            world = self.activity(lambda run: self.launch(run, taps, before=None, price=price,
                                                          zero_ticket_verified=False), Effect.START_RACE)
            world.run()
            self.assertEqual(taps, [])
            self.assertEqual(world.rig.ledger.used(), 0)

    def test_proven_zero_price_accepts_optional_wallet_telemetry(self):
        for before in (None, (599, 5000), (600, 4999)):
            taps = []
            world = self.activity(lambda run: self.launch(run, taps, before=before), Effect.START_RACE)
            world.rig.gateway.purse.check(BEFORE)
            world.run()
            self.assertEqual(taps, [1])
            self.assertEqual(world.rig.ledger.used(), 1)

    def test_time_and_stop_are_checked_when_the_start_is_sent(self):
        """An activity can take longer than the run has left."""
        for late, result in (("deadline", "withheld"), ("run", "run_deadline"), ("stop", "stopped"), ("proof", "withheld")):
            taps = []

            def act(run):
                world.rig.clock.sleep(1400 if late != "run" else 1600)
                if late == "stop":
                    world.rig.stop = True
                return self.launch(run, taps)
            world = self.activity(act, Effect.START_RACE)
            ledger, clock = world.rig.ledger, world.rig.clock
            limit = dict(deadline=1300, proof=clock.now + 1400.05).get(late)   # The last one ends during the proof.
            ledger.veto = lambda: "deadline" if limit and clock.now >= limit else None
            outcome = world.run()
            self.assertEqual((outcome.result, taps, ledger.used(), ledger.in_flight), (result, [], 0, False), late)
            # The campaign goes on after a run that took too long, so that one has to count as a failure.
            self.assertEqual(outcome.fault, Fault.STUCK if late == "run" else None)

    def test_a_start_that_was_held_is_recorded_as_it_was_sent(self):
        balances, self.word = [(500, 1000), (500, 3400)], ""

        def act(run):
            for balance, word in zip(balances, ("", "开始")):
                self.word = word
                try:
                    run.launch(lambda: True, at=(640, 312), pages=frozenset({"menu"}), before=balance, price=0, zero_ticket_verified=True)
                except FaultError:
                    continue
            return Fail(Fault.TRANSIENT, "enough")
        rig = Rig([spec("menu")], lambda: car((500, 3400), *filter(None, [self.word]), page="menu", price=0, zero_ticket_verified=True))
        self.addCleanup(rig.close)
        chart = Chart("held", "act", {"act": State("act", run=act, effects=frozenset({Effect.START_RACE}))})
        with mock.patch.object(Chart, "checked", lambda chart, pages=None: chart):
            Engine(chart, rig.gateway, rig.clock).run("a")
        self.assertEqual((rig.ledger.current.phase, rig.ledger.current.facts["before"]), (L.PRESSED, (500, 3400)))

    def test_a_state_is_not_entered_after_the_time_is_up_unless_a_race_is_running(self):
        world = World(self)
        world.rig.ledger.veto = lambda: "deadline" if "进入" in world.rig.taps else None
        self.assertEqual((world.run().result, world.rig.taps), ("withheld", ["进入"]))
        world = World(self)
        world.rig.ledger.veto = lambda: "deadline" if world.starts else None
        self.assertEqual((world.run().result, world.phases), ("round", [L.BOOKED]))

    def test_a_session_fault_expires_the_receipts_of_the_session(self):
        def activity(run):
            raise FaultError(Fault.SESSION, "taken")
        world = World(self, home=State("home", run=activity, exits=frozenset({"launch"})))
        before = world.rig.gateway.purse.session
        self.assertEqual(world.run().fault, Fault.SESSION)
        self.assertNotEqual(world.rig.gateway.purse.session, before)

    def test_an_unexpected_known_page_restarts_from_the_beginning(self):
        world = World(self)
        world.route["home", "进入"] = [(1, "hub"), (4, "home")]
        outcome = world.run()
        self.assertEqual(outcome.fault, Fault.LOST)
        self.assertEqual(world.rig.taps.count("进入"), world.chart.relocations + 1)

    def test_a_purchase_page_never_receives_an_undeclared_input(self):
        world = World(self)
        world.popups = ["shop"]
        outcome = world.run()
        self.assertEqual((outcome.fault, world.rig.taps), (Fault.LOST, []))

    def test_undeclared_effects_and_exits_are_bugs(self):
        for handler in (lambda r, n: Press("进入", Effect.CONTINUE), lambda r, n: Go("race"), lambda r, n: None):
            world = World(self, home=State("home", on=dict(home=handler), exits=frozenset({"launch"}),
                                           effects=frozenset({Effect.OPEN})))
            self.assertEqual(world.run().fault, Fault.BUG)
            self.assertEqual(world.rig.taps, [])

    def test_stop_is_not_a_failure(self):
        world = World(self)
        world.rig.stop = True
        self.assertEqual(world.run().kind, "stopped")

    def test_adapter_faults_keep_their_kind(self):
        def activity(run):
            raise FaultError(Fault.WALLET, "blue_dropped")
        world = World(self, home=State("home", run=activity, exits=frozenset({"launch"})))
        self.assertEqual(world.run().fault, Fault.WALLET)


    def test_a_single_misread_frame_has_no_consequences(self):
        world = World(self)
        frames = iter(["home", "refused", "home", "result", "home"])
        real = world.screen
        world.rig.screen = lambda: Screen(page, buttons=world.BUTTONS.get(page, ())) if (
            page := next(frames, None)) else real()
        self.assertEqual(world.run().result, "round")
        self.assertEqual(world.rig.taps, ["进入", "开始"])


class LintTests(unittest.TestCase):
    PAGES = {s.name for s in SPECS}

    def test_the_demo_chart_is_clean(self):
        self.assertEqual(chart().problems(self.PAGES), [])

    def broken(self, text, **changes):
        problems = chart(**changes).problems(self.PAGES)
        self.assertTrue(any(text in p for p in problems), problems)
        with self.assertRaises(ChartError):
            chart(**changes).checked(self.PAGES)

    def test_finds_graph_errors(self):
        good = states()
        plain = dict(on=dict(home=lambda r, n: Wait()))
        self.broken("unknown exit", home=State("home", **plain, exits=frozenset({"launch", "nowhere"})))
        self.broken("unreachable", spare=State("spare", **plain))
        self.broken("no finite budget", home=State("home", **plain, exits=frozenset({"launch"}),
                                                   budget=Budget(float("inf"))))
        self.broken("undeclared exit", home=State("home", **plain, exits=frozenset({"launch"}), exhausted=Go("race")))
        self.broken("unknown page", home=State("home", on=dict(missing=lambda r, n: Wait()),
                                               exits=frozenset({"launch"})))
        self.broken("must leave", home=State("home", **plain, exits=frozenset({"launch"}), exhausted=Wait()))
        self.broken("several states", home=State("home", **plain, exits=frozenset({"launch"}),
                                                 effects=frozenset({Effect.START_RACE})))
        self.broken("entered again", race=State("race", on=good["race"].on, exits=frozenset({"reconcile", "launch"})))
        self.broken("never enough", home=State("home", **plain, exits=frozenset({"launch"}), frames=1))
        self.broken("inputs of its own", reconcile=State("reconcile", on=good["reconcile"].on, exits=frozenset({"race"}),
                                                         effects=frozenset({Effect.CONTINUE})))


class RecoveryTests(unittest.TestCase):
    def test_every_fault_has_a_ladder(self):
        self.assertEqual(set(LADDERS), set(Fault))
        with self.assertRaises(ValueError):
            Recovery({Fault.LOST: (Rung(Step.RETRY),)})

    def test_a_burst_escalates_and_isolated_faults_do_not(self):
        burst = Recovery()
        steps = [burst.plan("j", Fault.STUCK, EPOCH + i).step for i in range(9)]
        self.assertEqual(steps[:4], [Step.RETRY] + [Step.RESTART] * 3)
        self.assertEqual(steps[-1], Step.PARK_DAY)
        rare = Recovery()
        self.assertEqual({rare.plan("j", Fault.STUCK, EPOCH + i * 2 * HOUR).step for i in range(84)}, {Step.RETRY})

    def test_money_storage_and_unknown_starts_always_need_a_person(self):
        for fault in (Fault.WALLET, Fault.HOST, Fault.START_UNKNOWN):
            self.assertEqual([Recovery().plan("j", fault, EPOCH, open_start=o).step for o in (False, True)], [Step.HALT] * 2)
        self.assertNotIn(Step.RETRY, [r.step for r in LADDERS[Fault.SPENDING]])

    def test_an_account_conflict_waits_then_takes_over_once_a_day(self):
        def steps(choice, times):
            recovery = Recovery(ladders(conflict=choice))
            return [(p.step, p.delay) for p in (recovery.plan("j", Fault.SESSION, EPOCH + t) for t in times)]
        halt, restart = (Step.HALT, 0.0), (Step.RESTART, 0.0)
        self.assertEqual(steps("stop", (0,)), [halt])
        self.assertEqual(steps("immediate", (0, HOUR)), [restart, halt])
        self.assertEqual(steps("30m", (0, 1800, 2 * HOUR)), [(Step.PARK, 1800), restart, halt])
        self.assertEqual(steps("60m", (0, 3600, 2 * HOUR)), [(Step.PARK, 3600), restart, halt])
        self.assertEqual(LADDERS[Fault.SESSION], CONFLICTS["30m"])

    def test_a_refused_match_ends_the_run_unless_the_player_chose_otherwise(self):
        self.assertEqual(Recovery().plan("j", Fault.REFUSED, EPOCH).step, Step.RETRY)
        self.assertEqual(Recovery(ladders(retry_refused=False)).plan("j", Fault.REFUSED, EPOCH).step, Step.HALT)
        self.assertEqual(Recovery(ladders(retry_refused=True)).plan("j", Fault.REFUSED, EPOCH).step, Step.RETRY)
        for bad in (dict(conflict="10m"), dict(conflict=None), dict(retry_refused=1)):
            with self.assertRaises(ValueError):
                ladders(**bad)

    def test_with_an_open_start_the_client_is_never_restarted(self):
        for fault in Fault:
            recovery = Recovery()
            plans = [recovery.plan("j", fault, EPOCH + i, open_start=True) for i in range(8)]
            self.assertNotIn(Step.RESTART, [p.step for p in plans], fault)
            self.assertEqual(plans[-1].step, Step.HALT, fault)
            if fault in HARD - {Fault.SESSION}:
                self.assertEqual(plans[0].step, Step.HALT, fault)

    def test_looking_again_has_one_budget_for_every_symptom_and_outlasts_a_race(self):
        recovery = Recovery()
        plans = [recovery.plan("j", f, EPOCH + i, open_start=True)
                 for i, f in enumerate((Fault.STUCK, Fault.CLIENT, Fault.NETWORK, Fault.BUG, Fault.LOST, Fault.STUCK))]
        self.assertEqual([p.step for p in plans], [Step.RETRY] * 5 + [Step.HALT])
        self.assertGreater(sum(p.delay for p in plans), 1800)

    def test_a_ladder_with_one_step_twice_is_rejected(self):
        with self.assertRaises(ValueError):
            Recovery({**LADDERS, Fault.LOST: (Rung(Step.RETRY), Rung(Step.RETRY))})

    def test_limits_survive_a_restart_and_are_shared_for_device_faults(self):
        first = Recovery()
        for i in range(4):
            first.plan("a", Fault.CLIENT, EPOCH + i)
        second = Recovery(state=json.loads(json.dumps(first.state())))
        self.assertEqual([second.plan("b", Fault.CLIENT, EPOCH + 9 + i).step for i in range(3)],
                         [Step.RESTART, Step.RESTART, Step.PARK])


def book(ledger, job, coins=2500):
    """One race of this job with everything a receipt needs, whatever time it is."""
    with mock.patch.object(ledger, "veto", lambda: None):
        permit = ledger.reserve(job, before=(600, 5000), session="s")
        ledger.arm(permit)
        for phase in (L.PRESSED, L.ENTERED, L.FINISHED):
            ledger.advance(phase)
        ledger.settle(L.Receipt(job, "s", permit.entry.id, coins, (600, 5000 + coins)))


class FakeJob:
    """Ends as its script says. A round is in the ledger, because nothing else counts."""

    def __init__(self, name, script, rig, seconds=300):
        self.name, self.script, self.rig, self.seconds, self.runs = name, script, rig, seconds, []

    def run(self):
        self.runs.append(self.rig.clock.wall())
        self.rig.clock.sleep(self.seconds)
        outcome = self.script(len(self.runs))
        if outcome.result == "round":
            book(self.rig.ledger, self.name)
        return outcome


def done(result="round", **facts):
    return Outcome("finished", result, "x", facts=facts)


def failed(fault, reason="r"):
    return Outcome("failed", reason, "x", fault)


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(SPECS)
        self.addCleanup(self.rig.close)
        self.clock, self.restarts = self.rig.clock, []
        quick = mock.patch("os.fsync")      # Thousands of saves. What reaches the disk is tested with the ledger.
        quick.start()
        self.addCleanup(quick.stop)

    def campaign(self, *jobs, restart=True, stopping=lambda: False, preview=False, ladders=None, **options):
        plans = [Plan(j, priority=i, **options) for i, j in enumerate(jobs)]
        return Campaign(plans, self.rig.ledger, self.clock, self.rig.folder / "board.json", stopping=stopping,
                        restart=lambda: self.restarts.append(self.clock.wall()) or restart, journal=self.rig.journal,
                        preview=preview, ladders=ladders)

    def job(self, script, name="a", seconds=300):
        return FakeJob(name, script if callable(script) else lambda n: script, self.rig, seconds)

    def at(self, hour, minute=0, day=1):
        """Move to a time of the China calendar, one day after the start of the test by default."""
        self.clock.now += day_start(self.clock.wall()) + day * DAY + hour * HOUR + minute * 60 - self.clock.wall()

    def test_game_day_is_china_time(self):
        self.assertEqual(game_day(1_798_041_599), "2026-12-23")
        self.assertEqual(game_day(1_798_041_600), "2026-12-24")
        self.assertEqual(game_day(next_game_day(EPOCH)), "2026-12-24")
        self.assertEqual(next_game_day(EPOCH), 1_798_041_600 + REFRESH)

    def test_empty_backs_off_while_another_job_runs(self):
        empty, busy = self.job(done("empty")), self.job(done(), "b")
        report = self.campaign(empty, busy).run(seconds=6 * HOUR)
        self.assertEqual(report.status, "deadline")
        self.assertGreater(report.rounds["b"], 60)
        self.assertLess(len(empty.runs), 12)

    def test_a_daily_goal_returns_after_the_reset(self):
        job = self.job(done("goal"))
        self.campaign(job).run(seconds=3 * DAY)
        self.assertEqual(len({game_day(t) for t in job.runs}), len(job.runs))
        self.assertGreaterEqual(len(job.runs), 3)

    def test_faults_that_need_a_person_halt_everything(self):
        for fault in (Fault.WALLET, Fault.HOST, Fault.START_UNKNOWN):
            other = self.job(done(), "b")
            report = self.campaign(self.job(failed(fault)), other).run(seconds=DAY)
            self.assertEqual((report.status, self.restarts, other.runs), ("halted", [], []), fault)
        other = self.job(done(), "b")
        report = self.campaign(self.job(failed(Fault.REFUSED)), other,
                               ladders=ladders(retry_refused=False)).run(seconds=DAY)
        self.assertEqual((report.status, self.restarts, other.runs), ("halted", [], []), Fault.REFUSED)

    def mobile_campaign(self, job, **kwargs):
        return Campaign([Plan(job)], self.rig.ledger, self.clock, self.rig.folder / "mobile.json",
                        restart=None, journal=self.rig.journal, **kwargs)

    def test_android_navigation_faults_share_a_small_retry_budget(self):
        self.at(10)
        faults = (Fault.TRANSIENT, Fault.LOST, Fault.STUCK)
        job = self.job(lambda n: failed(faults[n - 1]), seconds=1)
        report = self.mobile_campaign(job).run(seconds=600)
        self.assertEqual((report.status, report.reason, len(job.runs)), ("halted", "stuck: r", 3))
        self.assertFalse(self.rig.ledger.entries)
        # The backoff budget survives reopening the board.
        again = self.job(failed(Fault.TRANSIENT))
        self.assertEqual(self.mobile_campaign(again).run(seconds=600).status, "halted")
        self.assertEqual(len(again.runs), 1)

    def test_android_other_faults_stop_without_a_restart_or_replay(self):
        for fault in set(Fault) - {Fault.TRANSIENT, Fault.LOST, Fault.STUCK}:
            with self.subTest(fault=fault):
                job = self.job(failed(fault))
                report = self.mobile_campaign(job).run(seconds=DAY)
                self.assertEqual((report.status, report.reason, len(job.runs)),
                                 ("halted", f"{fault.value}: r", 1))
        job = self.job(failed(Fault.TRANSIENT))
        self.assertEqual(self.mobile_campaign(job, retry_navigation=False).run(seconds=DAY).status, "halted")
        self.assertEqual(len(job.runs), 1)

    def test_android_fault_after_start_does_not_replay_even_if_start_was_rejected(self):
        for close_phase in (L.REJECTED, None):
            with self.subTest(close_phase=close_phase):
                def attempt(n):
                    self.open_start("a")
                    if close_phase is not None:
                        self.rig.ledger.advance(close_phase)
                    return failed(Fault.TRANSIENT)

                job = self.job(attempt)
                report = self.mobile_campaign(job).run(seconds=DAY)
                self.assertEqual((report.status, len(job.runs)), ("halted", 1))
        self.assertEqual(self.rig.ledger.current.phase, L.PRESSED)

    def test_android_missing_event_rechecks_once_then_halts(self):
        self.at(10)
        job = self.job(done("missing"))
        report = self.mobile_campaign(job).run(seconds=DAY)
        self.assertEqual((report.status, report.reason, len(job.runs)), ("halted", "lost: event_missing", 2))

    def test_a_dead_client_halts_after_bounded_restarts(self):
        report = self.campaign(self.job(failed(Fault.CLIENT)), restart=False).run(seconds=7 * DAY)
        self.assertEqual(report.status, "halted")
        self.assertLess(len(self.restarts), 60)

    def test_three_races_without_a_receipt_restart_the_client(self):
        self.campaign(self.job(lambda n: done("round" if n > 3 else "uncredited"))).run(seconds=6000)
        self.assertEqual(len(self.restarts), 1)

    def test_an_uncredited_race_is_not_a_round(self):
        report = self.campaign(self.job(lambda n: done("uncredited" if n % 2 else "round"))).run(seconds=3000)
        self.assertEqual((report.rounds, self.restarts), (dict(a=5), []))

    def open_start(self, job, phase=L.PRESSED):
        self.rig.ledger.arm(self.rig.ledger.reserve(job))
        return self.rig.ledger.advance(phase)

    def test_an_open_start_is_reconciled_by_its_owner_first(self):
        self.open_start("b", L.FINISHED)
        order = []

        def close(n):
            order.append("b")
            if self.rig.ledger.in_flight:
                self.rig.ledger.advance(L.UNCREDITED)
            return done("goal")
        self.campaign(self.job(lambda n: order.append("a") or done("goal")), self.job(close, "b")).run(seconds=900)
        self.assertEqual(order, ["b", "a"])

    def test_mobile_refusal_retries_only_a_new_confirmed_rejection(self):
        def refuse(n):
            self.open_start("a")
            self.rig.ledger.advance(L.REJECTED, code="no_opponents")
            return failed(Fault.REFUSED)
        job = self.job(refuse, seconds=1)
        scheduler = self.campaign(job)
        scheduler.restart = None
        self.assertEqual(scheduler.run(seconds=600).status, "halted")
        self.assertEqual(len(job.runs), 4)
        self.assertEqual([b-a for a, b in zip(job.runs, job.runs[1:])], [16, 46, 121])
        self.assertEqual(self.rig.ledger.used(), 0)
        self.assertFalse(self.rig.ledger.in_flight)
        unproven = self.job(failed(Fault.REFUSED), "b")
        scheduler = self.campaign(unproven)
        scheduler.restart = None
        self.assertEqual(scheduler.run(seconds=600).status, "halted")
        self.assertEqual(len(unproven.runs), 1)

    def test_no_job_runs_and_no_client_restarts_while_a_start_is_unresolved(self):
        """Not after a restart of the process, not on another day and not without the board."""
        entry = self.open_start("a", L.UNRESOLVED)
        for change in (lambda: None, self.rig.open, lambda: self.at(9), lambda: (self.rig.folder / "board.json").unlink(),
                       lambda: (self.rig.folder / "board.json").write_text("broken")):
            change()
            jobs = [self.job(done(), n) for n in "ab"]
            report = self.campaign(*jobs).run(seconds=2 * DAY)
            self.assertEqual((report.status, [j.runs for j in jobs], self.restarts), ("halted", [[], []], []))
            self.assertIn(f"--resolve-start {entry.id}", report.reason)
        self.rig.ledger.release(entry.id)
        self.assertGreater(self.campaign(self.job(done())).run(seconds=HOUR).rounds["a"], 5)

    def test_a_start_of_a_job_that_is_not_part_of_the_campaign_locks_it(self):
        for phase in (L.PRESSED, L.ENTERED, L.FINISHED):
            entry, job = self.open_start("gone", phase), self.job(done())
            self.assertEqual((self.campaign(job).run(seconds=DAY).status, job.runs), ("halted", []))
            self.rig.ledger.release(entry.id)
        original = self.open_start("a")
        job = self.job(done("preview"))
        self.assertEqual(self.campaign(job, preview=True).run(seconds=DAY).status, "finished")
        self.assertEqual(len(job.runs), 1)
        self.assertIs(self.rig.ledger.current, original)
        self.assertTrue(self.rig.ledger.in_flight)

    def test_an_open_start_is_looked_at_a_few_times_and_never_restarted(self):
        self.open_start("a", L.ENTERED)
        symptoms = (Fault.STUCK, Fault.CLIENT, Fault.NETWORK, Fault.BUG)
        job, other = self.job(lambda n: failed(symptoms[n % 4])), self.job(done(), "b")
        report = self.campaign(job, other).run(seconds=DAY)
        self.assertEqual((report.status, len(job.runs), other.runs, self.restarts), ("halted", 6, [], []))
        self.assertIn("--resolve-start", report.reason)

    def test_a_taken_account_is_left_alone_for_half_an_hour_and_taken_back_once(self):
        a, b = self.job(lambda n: failed(Fault.SESSION) if n < 3 else done()), self.job(done(), "b")
        self.campaign(a, b).run(seconds=6000)
        self.assertEqual((len(self.restarts), b.runs), (1, []))
        self.assertGreaterEqual(a.runs[1] - a.runs[0], 1800)
        report = self.campaign(self.job(failed(Fault.SESSION))).run(seconds=DAY)
        self.assertEqual((report.status, len(self.restarts)), ("halted", 1))

    def test_a_new_conflict_never_uses_the_wait_of_an_old_one(self):
        """Found by the simulation. The client was signed in again within a second of the second conflict."""
        for between in ("round", "empty"):        # Somebody signed in after the wait, and the game was used again.
            job = self.job(lambda n: failed(Fault.SESSION) if n != 2 else done(between))
            report = self.campaign(job).run(seconds=DAY)
            self.assertEqual((report.status, len(job.runs), len(self.restarts)), ("halted", 5, 1), between)
            self.assertGreaterEqual(self.restarts.pop() - job.runs[2], 1800)
            self.clock.now += 2 * DAY
        self.campaign(self.job(failed(Fault.SESSION))).run(seconds=60)
        self.rig.ledger.arm(self.rig.ledger.reserve("a"))
        self.rig.ledger.advance(L.UNRESOLVED)
        self.clock.now += 2000
        self.assertEqual(self.campaign(self.job(done())).run(seconds=60).status, "halted")
        self.rig.ledger.release(self.rig.ledger.current.id)      # A person was here, and so signed in.
        job = self.job(failed(Fault.SESSION))
        self.assertEqual((self.campaign(job).run(seconds=DAY).status, len(job.runs), len(self.restarts)), ("halted", 3, 1))
        self.assertGreaterEqual(self.restarts[0] - job.runs[0], 1800)

    def test_a_dialog_that_nobody_answered_is_waited_for_again(self):
        """The host slept longer than the wait. Nothing was signed in meanwhile, so the one attempt is still there."""
        self.campaign(self.job(failed(Fault.SESSION))).run(seconds=600)
        self.clock.now += 3 * HOUR
        job = self.job(lambda n: failed(Fault.SESSION) if n < 3 else done())
        report = self.campaign(job).run(seconds=2 * HOUR)
        self.assertEqual((report.status, len(self.restarts)), ("deadline", 1))
        self.assertGreaterEqual(self.restarts[0] - job.runs[0], 1800)

    def test_a_correction_of_the_host_clock_does_not_end_a_wait(self):
        began = self.clock.monotonic()

        def corrected():
            if self.clock.monotonic() > began + 400:
                self.clock.offset, self.clock.on_sleep = self.clock.offset + 1860, lambda: None
        self.clock.on_sleep = corrected
        elapsed = []
        job = self.job(lambda n: elapsed.append(self.clock.monotonic()) or (failed(Fault.SESSION) if n < 3 else done()), seconds=5)
        self.campaign(job).run(seconds=HOUR)
        self.assertEqual(len(self.restarts), 1)
        self.assertGreaterEqual(elapsed[1] - elapsed[0], 1800)

    def account(self, **changes):
        path = self.rig.folder / "account.json"
        path.write_text(json.dumps({**json.loads(path.read_text("utf-8")), **changes}), "utf-8")

    def test_the_wait_after_a_conflict_belongs_to_the_account_and_not_to_a_job_or_a_board(self):
        began = self.clock.wall()
        self.campaign(self.job(failed(Fault.SESSION))).run(seconds=60)
        for name in ("b", "a", "c"):
            (self.rig.folder / "board.json").unlink(missing_ok=True)
            job = self.job(done(), name)
            self.campaign(job, preview=name == "b").run(seconds=300)
            self.assertEqual(job.runs, [], name)
        self.campaign(job := self.job(done(), "c")).run(seconds=HOUR)
        self.assertGreaterEqual(job.runs[0] - began, 1800)       # And then it goes on by itself.
        self.assertLess(job.runs[0] - began, 2700)

    def test_a_conflict_with_an_open_start_waits_and_never_signs_in(self):
        self.rig.ledger.arm(self.rig.ledger.reserve("a"))
        self.rig.ledger.advance(L.PRESSED)
        job = self.job(failed(Fault.SESSION))
        report = self.campaign(job).run(seconds=DAY)
        self.assertEqual((report.status, len(job.runs), self.restarts), ("halted", 2, []))
        self.assertGreaterEqual(job.runs[1] - job.runs[0], 1800)

    def test_a_damaged_account_record_means_waiting_and_a_corrected_clock_does_not(self):
        self.campaign(self.job(done("empty"))).run(seconds=60)
        path = self.rig.folder / "account.json"
        rest = '{"rest": {"until": %s, "longest": %s, "reason": ""}, "recovery": %s}'
        for text in ("", "{", "[]", "{}", '{"rest": {"until": 1}}', '{"rest": {"x": 1}, "recovery": {}}',
                     rest % ("null", 1, "{}"), rest % ('"1"', 1, "{}"), rest % ("NaN", 1, "{}"), rest % (1, "Infinity", "{}"),
                     rest % (1, 1, '{"*|session|park": 5}'), rest % (1, 1, '{"*|session|park": ["x"]}')):
            path.write_text(text, "utf-8")
            began, job = self.clock.wall(), self.job(done(), "new")
            self.campaign(job).run(seconds=HOUR)
            self.assertGreaterEqual(job.runs[0] - began, 1800, text)
        self.account(rest=dict(until=self.clock.wall() + 400 * DAY, longest=1800.0, reason="session"))
        began, job = self.clock.wall(), self.job(done(), "new")
        self.campaign(job).run(seconds=HOUR)
        self.assertEqual(round(job.runs[0] - began), 1800)

    def test_a_removed_account_record_is_noticed_while_the_board_remembers_the_conflict(self):
        self.campaign(self.job(failed(Fault.SESSION))).run(seconds=60)
        (self.rig.folder / "account.json").unlink()
        began, job = self.clock.wall(), self.job(failed(Fault.CLIENT), "new")
        self.campaign(job).run(seconds=HOUR)
        self.assertGreaterEqual(job.runs[0] - began, 1800)

    def test_whatever_a_fault_was_called_a_conflict_on_the_screen_comes_first(self):
        """An independent review found it: a conflict met by an activity was signed away within a second."""
        for shown, name in ((lambda: Screen("notice"), None), (lambda: Screen(None), None),
                            (lambda: Screen("shop"), Fault.SESSION),
                            (lambda: Screen("shop" if self.rig.gateway.observer.seq % 2 else None), Fault.SESSION)):
            for fault in (Fault.TRANSIENT, Fault.STUCK, Fault.CLIENT, Fault.NETWORK, Fault.BUG, Fault.SPENDING, Fault.LOST):
                self.rig.screen = shown
                kept = replace(chart(), taken="shop")
                with mock.patch.object(Engine, "_round", lambda engine, job, memo: failed(fault)):
                    outcome = Engine(kept, self.rig.gateway, self.clock).run("a")
                self.assertEqual(outcome.fault, name or fault)
            for outcome in (failed(Fault.WALLET), failed(Fault.HOST), failed(Fault.START_UNKNOWN), failed(Fault.REFUSED), done()):
                with mock.patch.object(Engine, "_round", lambda engine, job, memo: outcome):
                    self.assertIs(Engine(kept, self.rig.gateway, self.clock).run("a"), outcome)
            with mock.patch.object(Engine, "_round", lambda engine, job, memo: done("missing")):     # May restart too.
                self.assertEqual(Engine(kept, self.rig.gateway, self.clock).run("a").fault, name)
        self.rig.screen = mock.Mock(side_effect=RuntimeError("no device"))
        with mock.patch.object(Engine, "_round", lambda engine, job, memo: failed(Fault.CLIENT)):
            self.assertEqual(Engine(kept, self.rig.gateway, self.clock).run("a").fault, Fault.CLIENT)
    def test_the_wait_and_the_budget_reach_the_disk_together(self):
        """Whatever write the process dies at, the next one either knows both or neither."""
        from ma9_agent import mp_stats

        class Killed(BaseException):
            pass
        for deadly in range(1, 9):
            for name in ("account.json", "board.json"):
                (self.rig.folder / name).unlink(missing_ok=True)
            count, real = [], mp_stats.atomic_json

            def write(path, data):
                count.append(path.name)
                if len(count) == deadly:
                    raise Killed
                real(path, data)
            began, job = self.clock.wall(), self.job(failed(Fault.SESSION))
            with mock.patch.object(mp_stats, "atomic_json", write):
                try:
                    self.campaign(job).run(seconds=600)
                except Killed:
                    pass
            self.campaign(again := self.job(failed(Fault.SESSION), "b")).run(seconds=600)
            self.assertEqual(self.restarts, [], deadly)
            path = self.rig.folder / "account.json"
            data = json.loads(path.read_text("utf-8"))
            self.assertEqual(data["rest"]["until"] > began, bool(data["recovery"]), deadly)
            self.assertTrue(data["recovery"])

    def test_the_numbers_shown_come_from_the_ledger(self):
        ledger, board = self.rig.ledger, self.rig.folder / "board.json"
        for name, count in (("a", 3), ("b", 1)):
            for _ in range(count):
                book(ledger, name)
        campaign = self.campaign(self.job(done("empty")), self.job(done("empty"), "b"))
        self.assertEqual({n: s.rounds for n, s in campaign.board.items()}, dict(a=3, b=1))
        report = self.campaign(self.job(lambda n: done() if n < 3 else done("empty"))).run(seconds=700)
        self.assertEqual((report.rounds, report.board["a"]["rounds"]), (dict(a=2), 5))
        data = json.loads(board.read_text("utf-8"))
        self.assertEqual(data["jobs"]["a"]["rounds"], 5)
        data["jobs"]["a"]["rounds"] = 99
        board.write_text(json.dumps(data), "utf-8")
        self.assertEqual(self.campaign(self.job(done("empty"))).board["a"].rounds, 5)
        board.unlink()
        self.assertEqual(self.campaign(self.job(done("empty"))).board["a"].rounds, 5)
        self.campaign(self.job(done("empty")), self.job(done("empty"), "b")).run(seconds=1)
        book(ledger, "b")
        self.campaign(self.job(done("empty"))).run(seconds=1)      # Without the job of the last race.
        self.assertEqual(json.loads(board.read_text("utf-8"))["jobs"]["b"]["rounds"], 2)
        claims = FakeJob("a", lambda n: done("empty"), self.rig)       # A job that says so is not a source.
        claims.run = lambda: self.clock.sleep(300) or done()
        self.assertEqual(self.campaign(claims).run(seconds=600).rounds, dict(a=0))

    def test_what_another_campaign_parked_stays_parked(self):
        self.campaign(self.job(done("goal")), self.job(done("goal"), "b")).run(seconds=600)
        self.campaign(self.job(done("goal"))).run(seconds=60)
        again = self.job(done(), "b")
        self.campaign(again).run(seconds=600)
        self.assertEqual(again.runs, [])

    def test_a_storage_fault_ends_the_run_and_the_income_stays(self):
        def play(n):
            if n < 3:
                return done()
            book(self.rig.ledger, "a")
            return failed(Fault.HOST, "OSError")
        job, other = self.job(play), self.job(done(), "b")
        report = self.campaign(job, other).run(seconds=DAY)
        self.assertEqual((report.status, report.rounds, other.runs, self.restarts), ("halted", dict(a=3, b=0), [], []))

    def test_a_refused_match_can_be_retried_by_choice(self):
        job = self.job(lambda n: failed(Fault.REFUSED) if n == 1 else done())
        self.assertEqual(self.campaign(job, ladders=ladders(retry_refused=True)).run(seconds=HOUR).status, "deadline")
        self.assertGreater(len(job.runs), 5)

    def test_a_fallen_rating_ends_the_job_for_this_run_and_today(self):
        for result in ("round", "guarded", "uncredited"):
            a, b = self.job(done(result, guard="降段保护")), self.job(done(), "b", seconds=1500)
            report = self.campaign(a, b).run(seconds=2 * DAY)
            self.assertEqual((len(a.runs), report.status), (1, "deadline"), result)
            self.assertGreater(len(b.runs), 100)
            again = self.job(done())     # A new process on the same day would come back to the lower league.
            campaign = self.campaign(again)
            campaign.board["a"].parked_until = next_game_day(self.clock.wall())
            campaign.run(seconds=600)
            self.assertEqual(again.runs, [])
            (self.rig.folder / "board.json").unlink()

    def test_a_campaign_whose_jobs_all_ended_says_why(self):
        report = self.campaign(self.job(done("guarded", guard="降段保护"))).run(seconds=2 * DAY)
        self.assertEqual((report.status, report.reason), ("finished", "a: 降段保护"))

    def test_a_rehearsal_ends_every_job_and_leaves_no_trace(self):
        jobs = [self.job(done("preview"), n) for n in "ab"]
        self.assertEqual(self.campaign(*jobs, preview=True).run(seconds=DAY).status, "finished")
        self.assertEqual([len(j.runs) for j in jobs], [1, 1])
        real = self.job(done())
        self.campaign(real).run(seconds=600)
        self.assertTrue(real.runs)

    def test_no_job_begins_after_the_time_is_up_and_the_veto_ends_with_the_run(self):
        seen, ledger = [], self.rig.ledger

        def script(n):
            seen.append(ledger.veto())
            return done("withheld" if ledger.veto() else "round")
        report = self.campaign(self.job(script)).run(seconds=1000)
        self.assertEqual((seen, report.status, report.rounds), ([None, None, None, "deadline"], "deadline", dict(a=3)))
        self.assertIsNone(ledger.veto())
        stop = []
        job = self.job(lambda n: stop.append(1) or seen.append(ledger.veto()) or done("withheld"))
        self.assertEqual(self.campaign(job, stopping=lambda: bool(stop)).run().status, "stopped")
        self.assertEqual(seen[-1], "stopped")

    # ---- Events around midnight. ---------------------------------------------------------------

    def test_a_reached_goal_ends_the_run_and_not_the_next_one(self):
        """The next run may have another goal. Without a new one it only looks once."""
        for _ in range(2):
            job = self.job(done("goal"))
            campaign = self.campaign(job)
            campaign.plans = [Plan(job, goal_is_daily=False)]
            self.assertEqual((campaign.run().status, len(job.runs)), ("finished", 1))

    def minutes(self, times):
        """Minutes since the last midnight in China."""
        return [round((t - day_start(t)) / 60) for t in times]

    def test_a_missing_event_is_looked_for_again_then_the_client_restarts_once_a_day(self):
        self.at(10)
        job = self.job(done("missing"), seconds=60)
        self.campaign(job, closed_delay=6 * HOUR).run(seconds=5 * HOUR)
        self.assertEqual(self.minutes(job.runs), [600, 601, 602])
        self.assertEqual(self.minutes(self.restarts), [602])
        more = self.job(done("missing"), "b", seconds=60)         # The restart is shared by all events.
        self.campaign(more).run(seconds=HOUR)
        self.assertEqual((len(more.runs), len(self.restarts)), (2, 1))
        self.at(10)
        self.campaign(self.job(done("missing"), "b", seconds=60)).run(seconds=HOUR)
        self.assertEqual(len(self.restarts), 2)

    def test_nothing_is_concluded_before_the_daily_refresh(self):
        for result in ("missing", "closed", "goal"):
            with self.subTest(result):
                self.restarts.clear()
                self.at(0, 1)
                job = self.job(lambda n: done(result if n == 1 else "round"), seconds=30)
                self.campaign(job).run(seconds=600)
                self.assertEqual((self.minutes(job.runs[:2]), self.restarts), ([1, 5], []))
                (self.rig.folder / "board.json").unlink()

    def test_an_event_of_the_new_day_is_not_entered_before_the_refresh(self):
        self.at(23, 50)
        daily, other = self.job(done(), seconds=60), self.job(done(), "b", seconds=60)
        campaign = self.campaign(daily, other)
        campaign.plans = [Plan(daily, priority=0, renewed_daily=True), Plan(other, priority=1)]
        campaign.run(seconds=1800)
        times = self.minutes(daily.runs)
        self.assertFalse([t for t in times if t < 5])
        self.assertEqual(self.minutes(other.runs), [0, 1, 2, 3, 4])
        self.assertIn(5, times)

    def test_a_restart_for_a_missing_event_is_spent_before_it_is_tried(self):
        class Killed(BaseException):
            pass

        def restart():
            self.restarts.append(1)
            raise Killed
        self.at(10)
        campaign = self.campaign(self.job(done("missing"), seconds=60))
        campaign.restart = restart
        with self.assertRaises(Killed):
            campaign.run()
        self.campaign(self.job(done("missing"), seconds=60)).run(seconds=5 * HOUR)
        self.assertEqual(len(self.restarts), 1)

    def test_a_corrected_host_clock_cannot_park_forever(self):
        job = FakeJob("a", lambda n: done(), self.rig)
        campaign = self.campaign(job)
        campaign.board["a"].parked_until = self.clock.wall() + 400 * DAY
        campaign.run(seconds=3 * DAY)
        self.assertTrue(job.runs)


if __name__ == "__main__":
    unittest.main()
