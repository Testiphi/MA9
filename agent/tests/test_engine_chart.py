"""The state loop, its graph checker, the fault ladders and the long-run scheduler."""
from __future__ import annotations

import json
import unittest

from engine_kit import EPOCH, Rig, Screen, VirtualClock, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan, game_day, next_game_day
from ma9_agent.engine.chart import (Budget, Chart, ChartError, Engine, Fail, Finish, Go, Interrupt, Outcome, Press,
                                    State, Wait)
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.recovery import DAY, HOUR, LADDERS, Fault, FaultError, Recovery, Rung, Step

SPECS = [spec(n) for n in ("home", "hub", "detail", "race", "result")] + [
    spec("notice", modal=True), spec("refused", modal=True), spec("shop", modal=True, hazard=True)]


def states(**changes):
    def launch(run, now):
        if run.permit is None:
            run.reserve()
        return Press("开始", Effect.START_RACE, then="race")

    def raced(run, now):
        run.ledger.advance(L.ENTERED)
        return Wait()

    def result(run, now):
        run.ledger.advance(L.FINISHED)
        run.ledger.advance(L.SETTLED)
        return Finish("round")

    table = dict(
        home=State("home", on=dict(home=lambda r, n: Press("进入", Effect.OPEN), hub=lambda r, n: Go("launch")),
                   exits=frozenset({"launch"}), effects=frozenset({Effect.OPEN})),
        launch=State("launch", on=dict(detail=launch), waits=frozenset({"hub"}), exits=frozenset({"race"}),
                     effects=frozenset({Effect.START_RACE}), exhausted=Fail(Fault.TRANSIENT, "no_detail")),
        race=State("race", on=dict(race=raced, result=result), waits=frozenset({"detail"}),
                   exits=frozenset({"reconcile"}), exhausted=Go("reconcile")),
        reconcile=State("reconcile", on=dict(race=lambda r, n: Go("race"), result=lambda r, n: Go("race")),
                        waits=frozenset({"detail", "home", "hub"}), exits=frozenset({"race"}), budget=Budget(20),
                        exhausted=Fail(Fault.START_UNKNOWN, "no_race")),
        refused=State("refused", on=dict(refused=lambda r, n: Press("X", Effect.DISMISS),
                                         home=lambda r, n: Fail(Fault.NETWORK, "refused")),
                      effects=frozenset({Effect.DISMISS})),
    )
    table.update(changes)
    return table


def refuse(run, now):
    run.ledger.advance(L.REJECTED)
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
        return Screen(page, buttons=self.BUTTONS.get(page, ()))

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

    def run(self):
        return Engine(self.chart, self.rig.gateway, self.rig.clock, journal=self.rig.journal).run("demo")


class EngineTests(unittest.TestCase):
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
        self.assertEqual([e.phase for e in world.rig.ledger.entries.values()], [L.UNRESOLVED])
        self.assertEqual(world.rig.ledger.used("demo"), 1)

    def test_a_new_process_resumes_an_open_race_without_pressing_start(self):
        world = World(self)
        world.rig.ledger.arm(world.rig.ledger.reserve("demo"))
        world.rig.open()
        world.page, world.pending = "race", [(10, "result")]
        self.assertEqual(world.run().result, "round")
        self.assertEqual(world.starts, 0)

    def test_a_refused_match_closes_the_start_through_the_declared_exit(self):
        world = World(self)
        world.route["detail", "开始"] = [(1, "refused")]
        world.route["refused", "X"] = [(1, "home")]
        outcome = world.run()
        self.assertEqual((outcome.fault, outcome.result), (Fault.NETWORK, "refused"))
        self.assertEqual(world.rig.ledger.used(), 0)
        self.assertEqual(world.starts, 1)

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

    def test_money_and_storage_always_need_a_person(self):
        for fault in (Fault.WALLET, Fault.HOST):
            self.assertEqual(Recovery().plan("j", fault, EPOCH).step, Step.HALT)
        self.assertNotIn(Step.RETRY, [r.step for r in LADDERS[Fault.SPENDING]])
        self.assertNotIn(Step.RETRY, [r.step for r in LADDERS[Fault.START_UNKNOWN]])

    def test_limits_survive_a_restart_and_are_shared_for_device_faults(self):
        first = Recovery()
        for i in range(4):
            first.plan("a", Fault.CLIENT, EPOCH + i)
        second = Recovery(state=json.loads(json.dumps(first.state())))
        self.assertEqual([second.plan("b", Fault.CLIENT, EPOCH + 9 + i).step for i in range(3)],
                         [Step.RESTART, Step.RESTART, Step.PARK])


class FakeJob:
    def __init__(self, name, script, clock, seconds=300):
        self.name, self.script, self.clock, self.seconds, self.runs = name, script, clock, seconds, []

    def run(self):
        self.runs.append(self.clock.wall())
        self.clock.sleep(self.seconds)
        return self.script(len(self.runs))


def done(result="round", **facts):
    return Outcome("finished", result, "x", facts=facts)


def failed(fault, reason="r"):
    return Outcome("failed", reason, "x", fault)


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(SPECS)
        self.addCleanup(self.rig.close)
        self.clock, self.restarts = self.rig.clock, []

    def campaign(self, *jobs, restart=True, **options):
        plans = [Plan(j, priority=i, **options) for i, j in enumerate(jobs)]
        return Campaign(plans, self.rig.ledger, self.clock, self.rig.folder / "board.json",
                        restart=lambda: self.restarts.append(self.clock.wall()) or restart, journal=self.rig.journal)

    def test_game_day_is_china_time(self):
        self.assertEqual(game_day(1_798_041_599), "2026-12-23")
        self.assertEqual(game_day(1_798_041_600), "2026-12-24")
        self.assertEqual(game_day(next_game_day(EPOCH)), "2026-12-24")

    def test_empty_backs_off_while_another_job_runs(self):
        empty = FakeJob("a", lambda n: done("empty"), self.clock)
        busy = FakeJob("b", lambda n: done(), self.clock)
        report = self.campaign(empty, busy).run(seconds=6 * HOUR)
        self.assertEqual(report.status, "deadline")
        self.assertGreater(report.rounds["b"], 60)
        self.assertLess(len(empty.runs), 12)

    def test_a_daily_goal_returns_after_the_reset(self):
        job = FakeJob("a", lambda n: done("goal"), self.clock)
        self.campaign(job).run(seconds=3 * DAY)
        self.assertEqual(len({game_day(t) for t in job.runs}), len(job.runs))
        self.assertGreaterEqual(len(job.runs), 3)

    def test_an_unknown_start_parks_its_own_event_only(self):
        lost = FakeJob("a", lambda n: failed(Fault.START_UNKNOWN), self.clock)
        other = FakeJob("b", lambda n: done(), self.clock)
        self.campaign(lost, other).run(seconds=10 * HOUR)
        self.assertEqual(len(lost.runs), 1)
        self.assertGreater(len(other.runs), 100)

    def test_a_real_loss_halts_everything(self):
        report = self.campaign(FakeJob("a", lambda n: failed(Fault.WALLET), self.clock)).run(seconds=DAY)
        self.assertEqual((report.status, self.restarts), ("halted", []))

    def test_a_dead_client_halts_after_bounded_restarts(self):
        report = self.campaign(FakeJob("a", lambda n: failed(Fault.CLIENT), self.clock), restart=False).run(
            seconds=7 * DAY)
        self.assertEqual(report.status, "halted")
        self.assertLess(len(self.restarts), 60)

    def test_three_unread_results_in_a_row_restart_the_client(self):
        job = FakeJob("a", lambda n: done(confirmed=n > 3), self.clock)
        self.campaign(job).run(seconds=6000)
        self.assertEqual(len(self.restarts), 1)

    def test_a_new_process_keeps_limits_and_parking(self):
        job = FakeJob("a", lambda n: failed(Fault.START_UNKNOWN), self.clock)
        self.campaign(job).run(seconds=HOUR)
        self.campaign(job).run(seconds=HOUR)
        self.assertEqual(len(job.runs), 1)

    def test_an_open_start_is_reconciled_by_its_owner_first(self):
        def close(n):
            if self.rig.ledger.in_flight:
                self.rig.ledger.advance(L.UNRESOLVED)
            return done("goal")
        self.rig.ledger.arm(self.rig.ledger.reserve("b"))
        order = []
        a = FakeJob("a", lambda n: order.append("a") or done("goal"), self.clock)
        b = FakeJob("b", lambda n: order.append("b") or close(n), self.clock)
        self.campaign(a, b).run(seconds=600)
        self.assertEqual(order[0], "b")

    def test_a_corrected_host_clock_cannot_park_forever(self):
        job = FakeJob("a", lambda n: done(), self.clock)
        campaign = self.campaign(job)
        campaign.board["a"].parked_until = self.clock.wall() + 400 * DAY
        campaign.run(seconds=3 * DAY)
        self.assertTrue(job.runs)


if __name__ == "__main__":
    unittest.main()
