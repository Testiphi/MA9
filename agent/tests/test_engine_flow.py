"""Whole campaigns against a modelled game. What its server accepted and paid is compared with the ledger."""
from collections import Counter
from datetime import date
from functools import lru_cache
import os
import unittest
from unittest import mock

from engine_kit import Rig, Screen
import engine_sim as sim
import engine_kit
from engine_sim import Game, Rates, SPECS, problems, simulate
from ma9_agent.engine import ledger as L
from ma9_agent.engine.daily_flow import DAILY
from ma9_agent.engine.mp_flow import MULTIPLAYER, Choice, Drive, Goal, MultiplayerJob, Selection, rating_loss
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.recovery import Fault

# Each fault alone, far more often than it could ever happen.
ALONE = dict(lost_tap=.25, slow=.6, popup=.4, refused=.5, lost_start=.1, no_result=.5, client_crash=.02, freeze=.02,
             conflict=.004, blank=.2, misread=.08, glyph=.4, scare=.05, process_crash=.0008, tap_error=.08, unsure=.4, dim=.6, late_pay=.5,
             missing=1.0, write_crash=.02, gives_up=.02, pale=.6, glow=1.0, swapped=.02, leftover=1.0, digit=.1, drain=.05,
             stall=.02, unread=.4, late=1.0)


def only(**rates):
    return Rates(**{**vars(Rates.none()), **rates})


class ChartTests(unittest.TestCase):
    def test_both_charts_are_sound(self):
        pages = {p.name for p in multiplayer_pages()}
        self.assertEqual((MULTIPLAYER.problems(pages), DAILY.problems(pages)), ([], []))


class CampaignTests(unittest.TestCase):
    # Daily gate drives the same faults at higher density over a bounded window.
    # MA9_STRESS_DAYS=1 also checks long-run rates and full campaign volumes.
    stress = os.environ.get("MA9_STRESS_DAYS") == "1"

    def setUp(self):
        # The virtual loot event has a zero badge, cups have a paid ticket meter.
        # Only two distinct button faces are rendered by the simulator.
        # Reuse the measured answer for identical synthetic frames and OCR.
        real_lit = engine_kit.start_lit

        @lru_cache(None)
        def lit(bright, words, control):
            from ma9_agent.engine.evidence import Observation
            frame = engine_kit.DetailFrame(Screen("detail", dict(start_lit=bright)))
            return real_lit(Observation(1, 0., frame, tuple(engine_kit.rows(*words))), control)

        def scripted(obs, control):
            if not isinstance(obs.frame, engine_kit.DetailFrame):
                return real_lit(obs, control)
            return lit(obs.frame.facts.get("start_lit", True), tuple(obs.frame.words), control)

        for target in ("engine_kit.start_lit", "ma9_agent.engine.start_button_readiness.start_lit"):
            patcher = mock.patch(target, scripted)
            patcher.start()
            self.addCleanup(patcher.stop)

        original = sim.Game._facts

        def facts(game, page):
            result = original(game, page)
            if page == "detail" and game.page == "start" and game.event == "loot":
                result.update(price=0, zero_ticket_verified=True)
            return result

        original_play = sim.SimDaily.play

        def play(port, hooks):
            from dataclasses import replace
            if port.event == "loot":
                send = hooks.launch
                hooks = replace(hooks, launch=lambda *a, **kw: send(*a, zero_ticket_verified=True, **kw))
            return original_play(port, hooks)

        for patcher in (mock.patch.object(sim.Game, "_facts", facts), mock.patch.object(sim.SimDaily, "play", play)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def check(self, week):
        self.addCleanup(week.rig.close)
        self.assertEqual(problems(week), [], week.status)
        return week

    def test_a_perfect_device_never_needs_recovery(self):
        series = (sim.WEEKEND, sim.TRIAL) if self.stress else ()
        week = self.check(simulate(1, .48 if self.stress else .02, Rates.none(), person=None, series=series))
        self.assertEqual([e for e, f in week.rig.events if e == "recover"], [])
        self.assertEqual({e.phase for e in week.starts.values()}, {L.BOOKED})
        self.assertEqual(sum(week.rounds.values()), len(week.game.accepted))
        self.assertEqual(sum(c for _, c in week.rig.ledger.income().values()), sum(week.game.paid.values()))
        self.assertGreater(week.rounds["classic"], 100 if self.stress else 0)

    def test_each_fault_alone_stays_safe(self):
        """A fault that leaves a start in doubt needs a person. Every other one is handled without."""
        self.assertEqual(set(ALONE), set(vars(Rates())))
        by_hand = {"scare", "drain", "lost_start", "client_crash", "freeze", "conflict", "process_crash"}
        # A day has to end for "late", which the test of midnight below does.
        for name, rate in ALONE.items():
            with self.subTest(name):
                week = self.check(simulate(3, .3 if self.stress else .008, only(**{name: rate}), person=2.0, retry_refused=True))
                self.assertGreater(sum(week.rounds.values()), 0)
                if name not in by_hand:
                    self.assertEqual((week.status, week.halts), ("deadline:deadline", []))

    def test_eight_days_with_every_fault_at_once(self):
        """Somebody comes by six hours after each halt, and refused matches are tried again. Neither is the default."""
        if not self.stress:
            week = self.check(simulate(5, .02, person=None, retry_refused=True))
            self.assertGreater(week.count(L.BOOKED), 0)
            self.assertEqual([f for e, f in week.rig.events if e == "exception"], [])
            self.assertEqual(week.status.split(":")[0], "halted")
            self.assertEqual(week.count(L.UNRESOLVED, L.RELEASED), 0)
            # Start ten minutes before reset. Exercise two full daily quotas
            # without spending a day of virtual races between resets.
            before_reset = sim.day_start(sim.EPOCH) + 86400 - 600
            with mock.patch.object(engine_kit.VirtualClock.__init__, "__defaults__", (before_reset,)):
                full = self.check(simulate(1, .025, Rates.none(), series=(), classic=False, daily=("cups",)))
            cups = Counter(sim.game_day(e.opened) for e in full.starts.values())
            self.assertEqual(sorted(cups.values()), [5, 5])
            self.assertEqual(full.count(L.BOOKED), 10)
            return
        week = self.check(simulate(5, 8, person=6.0, retry_refused=True))
        self.assertGreater(sum(week.rounds.values()), 800)
        cups = Counter(sim.game_day(e.opened) for e in week.starts.values()
                       if e.job == "daily.cups" and e.phase not in (L.CANCELLED, L.REJECTED, L.RELEASED))
        self.assertGreater(len(cups), 5)
        self.assertEqual(max(cups.values()), 5)      # Five tickets each day, and none is ever asked for twice.
        self.assertLess(week.count(L.RELEASED, L.UNRESOLVED) / len(week.starts), .03)
        self.assertLess(week.count(L.UNCREDITED) / len(week.starts), .12)
        self.assertGreater(week.crashes, 10)
        self.assertGreater(week.restarts, 0)
        self.assertEqual([f for e, f in week.rig.events if e == "exception"], [])

    def test_no_event_is_started_after_the_midnight_it_was_looked_up_before(self):
        # Start 90 seconds before reset so the first permit request straddles it.
        start = sim.EPOCH if self.stress else sim.day_start(sim.EPOCH) + 86400 - 90
        with mock.patch.object(engine_kit.VirtualClock.__init__, "__defaults__", (start,)):
            week = self.check(simulate(0 if self.stress else 2, 8 if self.stress else .015, only(late=1.0),
                                       daily=("loot",), series=(), classic=False, person=1.0))
        ends = Counter(f["result"] for e, f in week.rig.events if e == "job_end")
        self.assertGreater(ends["withheld"], 0)          # The simulation reports it when one is sent instead.
        self.assertGreater(week.rounds["daily.loot"], 200 if self.stress else 0)
        self.assertEqual((week.status, week.halts), ("deadline:deadline", []))

    def test_eight_days_without_the_help_of_anybody_end_with_the_first_halt(self):
        """Every kind of fault at its usual rate, and nothing but the defaults."""
        for seed in (range(6) if self.stress else [5]):
            week = self.check(simulate(seed, 8 if self.stress else .02, person=None))
            total = week.summary()
            self.assertEqual((len(week.halts), total["released"], week.status.split(":")[0]), (1, 0, "halted"))
            self.assertLessEqual(total["refused_halts"], 1)
            self.assertEqual(total["races"] + total["never_ran"],
                             sum(total[k] for k in ("booked", "uncredited", "unresolved", "open")), total)

    def test_after_a_conflict_nothing_touches_the_game_for_half_an_hour(self):
        """``simulate`` reports a violation, whatever process or job comes next."""
        rates = (only(conflict=.004, write_crash=.03, process_crash=.0005) if self.stress else
                 only(conflict=.04, write_crash=.12, process_crash=.002))
        week = self.check(simulate(3, 2 if self.stress else .07, rates, person=1.0))
        waits = [f for e, f in week.rig.events if e == "recover" and f["fault"] == "session"]
        self.assertGreater(len(waits), 3 if self.stress else 1)
        self.assertGreater(week.crashes, 20 if self.stress else 0)

    def test_a_conflict_that_an_activity_met_is_waited_for_as_well(self):
        """Selections mostly fail for other reasons here, so their retries are used up when the conflict comes."""
        for seed in range(6 if self.stress else 1):
            week = self.check(simulate(seed, 1.5 if self.stress else .09, only(conflict=.02, unsure=.85), person=1.0, daily=("cups",)))
            self.assertGreater(week.restarts, 0)
        waits = [f for e, f in week.rig.events if e == "recover" and f["fault"] == "session"]
        self.assertGreater(len(waits), 1)

    def test_the_process_may_die_around_every_write(self):
        """Before, during and after each line of the ledger and each save of the board."""
        week = self.check(simulate(8, 1 if self.stress else .09, only(write_crash=.12)))
        self.assertGreater(week.crashes, 80 if self.stress else 10)
        self.assertGreater(week.count(L.BOOKED), 10)
        self.assertGreater(week.count(L.CANCELLED), 3 if self.stress else 0)
        self.assertGreater(week.count(L.UNCREDITED), 10 if self.stress else 0)   # The receipt of a race does not outlive its process.

    def test_series_are_played_to_their_limit_and_again_in_the_next_cycle(self):
        """From Wednesday noon to Monday noon. The weekend opens on Saturday, the trial starts over on Monday."""
        limits = sim.LIMITS if self.stress else {sim.WEEKEND: 180, sim.TRIAL: 300}
        with mock.patch.object(sim, "LIMITS", limits):
            week = self.check(simulate(6, 5, only(dim=.05), daily=(), classic=False))
        played = {name: Counter(date.fromisoformat(sim.game_day(e.opened)).weekday() for e in week.starts.values()
                                if e.job == name) for name in sim.LIMITS}
        self.assertEqual(sum(played[sim.WEEKEND].values()), limits[sim.WEEKEND] // 60)
        self.assertLessEqual(set(played[sim.WEEKEND]), {5, 6})
        monday = played[sim.TRIAL].pop(0)
        self.assertEqual(sum(played[sim.TRIAL].values()), limits[sim.TRIAL] // 60)
        self.assertGreater(monday, 10 if self.stress else 0)

    def test_interrupted_start_is_closed_by_a_real_menu_and_no_two_are_open(self):
        alone = self.check(simulate(2, 3 if self.stress else .12, only(lost_start=.05 if self.stress else .35), person=None))
        self.assertEqual(alone.count(L.UNRESOLVED), 0)
        self.assertTrue(alone.never_ran)
        self.assertFalse(set(alone.never_ran) & {e.id for e in alone.starts.values() if e.phase == L.BOOKED})
        week = self.check(simulate(2, 3 if self.stress else .12, only(lost_start=.05 if self.stress else .35), person=2.0))
        self.assertGreater(len(week.never_ran), 3 if self.stress else 1)
        for entry in week.starts.values():
            if entry.phase == L.RELEASED:
                self.assertGreaterEqual(entry.updated - entry.opened, 7200)
                self.assertFalse([e for e in week.starts.values() if entry.opened < e.opened < entry.updated])

    def test_the_client_is_never_restarted_with_an_open_start(self):
        """``simulate`` reports a violation. This makes sure that both sides of the choice really occur."""
        week = self.check(simulate(4, 2 if self.stress else .14, only(client_crash=.01, freeze=.01), person=1.0))
        self.assertGreater(week.restarts, 2 if self.stress else 0)
        self.assertGreater(len(week.halts), 2 if self.stress else 0)
        self.assertTrue(all("--resolve-start" in reason for _, reason in week.halts))

    def test_by_default_a_refused_match_and_a_second_conflict_end_the_run(self):
        # §8 #4.2: default recovers refused matches via backoff; explicit retry_refused=False still halts on 1st refusal.
        week = self.check(simulate(3, 1 if self.stress else .03, only(refused=.3), person=None, retry_refused=False))
        self.assertEqual(week.status, "halted:refused: match_refused")
        self.assertEqual((week.count(L.REJECTED), week.restarts), (1, 0))
        resilient = self.check(simulate(3, 1 if self.stress else .03, only(refused=.3), person=None))
        self.assertEqual(resilient.status, "deadline:deadline")
        self.assertGreater(resilient.count(L.REJECTED), 1)
        week = self.check(simulate(3, 2, only(conflict=.01), person=None, conflict="immediate"))
        self.assertTrue(week.status.startswith("halted:session"), week.status)
        self.assertLessEqual(week.restarts, 1)

    def test_a_series_whose_rating_fell_is_not_raced_again(self):
        """The model knows every loss. It complains when any process starts that series again on the same day."""
        week = self.check(simulate(9, 4 if self.stress else .04, Rates.none(), protect=True, person=None))
        self.assertEqual(week.status, "deadline:deadline")
        lost = [f["job"] for e, f in week.rig.events if e == "guarded"]
        self.assertEqual(set(lost), {sim.TRIAL, sim.WEEKEND, "classic"} if self.stress else {sim.TRIAL, "classic"})
        self.assertEqual(max(Counter(lost).values()), 1)
        self.assertGreater(week.rounds["daily.loot"], 20 if self.stress else 0)
        for seed in range(3):   # Also when the process dies around every write, or a race is found by a new one.
            self.check(simulate(seed, 3 if self.stress else .012, only(write_crash=.05, process_crash=.0005, no_result=.2), protect=True, person=1.0))
        free = self.check(simulate(9, 1 if self.stress else .025, Rates.none(), person=None, series=(), daily=()))
        self.assertGreater(free.rounds["classic"], (10 if self.stress else 1) * week.rounds["classic"])

    def test_goals_end_a_job_and_a_fallen_balance_ends_the_campaign(self):
        week = self.check(simulate(1, 1, Rates.none(), goal=Goal(milestone=300), daily=(), series=()))
        self.assertEqual((week.status, week.rounds["classic"]), ("finished:classic: goal", 5))
        for blue, coins, reason in ((100, 0, "blue_tokens_dropped"), (0, 9000, "coins_dropped")):
            class Thief(Game):
                def _navigate(self, page, label):
                    self.blue -= blue * (page == "rewards")
                    self.coins -= coins * (page == "rewards")
                    super()._navigate(page, label)

            with mock.patch.object(sim, "Game", Thief):
                week = simulate(1, .01, Rates.none(), daily=(), series=(), person=None)
            self.addCleanup(week.rig.close)
            if blue:
                self.assertTrue(week.status.startswith("halted:wallet: " + reason), week.status)
                self.assertEqual(week.game.start_taps, 1)
            else:
                # Coin totals are telemetry. Only a premium debit trips the ledger fuse.
                self.assertEqual(week.status, "deadline:deadline")
                self.assertGreater(week.game.start_taps, 1)
                self.assertLess(week.game.coins, Game(week.rig.clock).coins + sum(week.game.paid.values()))
            self.assertEqual("blue tokens changed" in problems(week), blue > 0)

    def test_the_comparison_notices_a_ledger_that_does_not_record(self):
        """Without this the checks above could pass because they look at nothing."""
        def forget(ledger):
            ledger._open, ledger._torn = None, False
            ledger._size = ledger.path.stat().st_size if ledger.path.exists() else 0

        real_settle = L.StartLedger.settle
        broken = (
            ("recorded", dict(process_crash=.003), mock.patch.object(L.StartLedger, "_load", forget)),
            ("while its race was running", dict(misread=.08), mock.patch("ma9_agent.engine.mp_flow.PAYOUT", 0.0)),
            ("was booked with", {}, mock.patch.object(L.StartLedger, "settle", lambda ledger, receipt: (
                real_settle(ledger, type(receipt)(**{**vars(receipt), "coins": receipt.coins and receipt.coins - 1}))))),
            ("restarted with an open start", dict(client_crash=.02),
             mock.patch.multiple("ma9_agent.engine.campaign.Campaign", _restart=lambda self, name, slot: self.restart() and None,
                                  _recover=lambda self, name, slot, fault, reason, **kw: self._restart(name, slot))),
        )
        for text, rates, change in broken:
            with self.subTest(text), change:
                found = []
                for seed in range(4, 12):
                    week = simulate(seed, .5 if self.stress else .022, only(**rates), daily=())
                    self.addCleanup(week.rig.close)
                    found += problems(week)
                    if any(text in p for p in found):
                        break
                self.assertTrue(any(text in p for p in found), found)


class AfterTheStartTests(unittest.TestCase):
    """A start is open, and the screen shows these pages, each for a number of frames."""

    BEFORE = dict(blue_tokens=600, coins=5000)

    def finish(self, *script, phase=L.ENTERED, session=None, drive=Drive.FINISHED, **facts):
        frames = [page for page, count in script for _ in range(count)]
        rig = Rig(SPECS, lambda: self.shown(frames.pop(0) if len(frames) > 1 else frames[0]))
        self.addCleanup(rig.close)
        ledger = rig.ledger
        ledger.arm(ledger.reserve("classic", session=session or rig.gateway.purse.session, before=(600, 5000), **facts))
        if phase:                      # Otherwise the process died around the tap.
            ledger.advance(L.PRESSED)
            ledger.advance(phase)
        port = mock.Mock(drive=lambda entered, joining: drive)
        outcome = MultiplayerJob(rig.gateway, rig.clock, port).run()
        return outcome, ledger.entries[1]

    def shown(self, page):
        facts = dict(lobby=dict(self.BEFORE, series="经典系列赛", league="黄金", rating=1175, milestone=1),
                     paid=dict(self.BEFORE, coins=7500, series="经典系列赛", league="黄金", rating=1175, milestone=1),
                     server_error=dict(code="server_3"), unread=dict(code=None),
                     matching=dict(matchmaking=True), booting=dict(matchmaking=False),
                     rewards=dict(coins_earned=2500, race_time="01:20.000", finish_rank=2)).get(page, {})
        page = dict(paid="lobby", unread="server_error", booting="matching", dark=None).get(page, page)
        return Screen(page, facts, sim.BUTTONS.get(page, ()))

    def test_a_menu_that_is_misread_twice_does_not_end_a_race(self):
        for wrong in ("lobby", "home", "hub"):
            outcome, entry = self.finish(("race", 6), (wrong, 3), ("race", 20), ("rewards", 10), ("paid", 1))
            self.assertEqual((outcome.result, entry.phase), ("round", L.BOOKED), wrong)
        outcome, entry = self.finish(("race", 6), ("lobby", 1))
        self.assertEqual((outcome.result, entry.facts["reason"]), ("uncredited", "no_result"))
        self.assertGreaterEqual(entry.updated - entry.opened, 15)

    def test_income_may_arrive_later_than_the_menu(self):
        outcome, entry = self.finish(("rewards", 10), ("lobby", 20), ("paid", 1))
        self.assertEqual((outcome.result, entry.facts["net"]), ("round", 2500))

    def test_a_refusal_needs_a_long_look_because_it_allows_the_next_start(self):
        for phase in (L.PRESSED, L.ACCEPTED):
            outcome, entry = self.finish(("server_error", 4), ("race", 6), ("rewards", 10), ("paid", 1), phase=phase)
            self.assertEqual((outcome.result, entry.phase), ("round", L.BOOKED))
            outcome, entry = self.finish(("matching", 8), ("server_error", 40), ("lobby", 1), phase=phase)
            self.assertEqual((outcome.result, entry.phase), ("match_refused", L.REJECTED))
        outcome, entry = self.finish(("unread", 1), phase=L.PRESSED)
        self.assertEqual((outcome.kind, entry.phase), ("failed", L.PRESSED))

    def test_a_refusal_only_answers_for_a_start_that_was_just_seen_waiting(self):
        """An independent review found it: a late message of the server allowed a second start after a whole race."""
        for phase, last in ((L.PRESSED, L.UNCREDITED), (L.ACCEPTED, L.UNCREDITED)):
            for before in ((), (("dark", 40),)):      # Another process, which did not see the search at all.
                outcome, entry = self.finish(*before, ("server_error", 10), ("lobby", 1), phase=phase)
                self.assertEqual(entry.phase, last, (phase, before))
        for unseen, phase in ((4, L.REJECTED), (60, L.UNCREDITED)):    # Frames without a word since the search.
            outcome, entry = self.finish(("matching", 8), ("dark", unseen), ("server_error", 10), ("lobby", 1),
                                         phase=L.PRESSED)
            self.assertEqual(entry.phase, phase, unseen)

    def test_a_race_in_view_after_its_result_is_only_watched(self):
        for page in ("loading", "race"):
            outcome, entry = self.finish((page, 6), ("lobby", 1), phase=L.FINISHED, drive=Drive.LOST)
            self.assertEqual((outcome.result, entry.phase), ("uncredited", L.UNCREDITED), page)

    def test_the_result_page_of_an_older_race_is_no_receipt_for_the_next(self):
        """An independent review found it: read before the start, it booked its own amount for a race without a result."""
        week = simulate(2, .3, only(leftover=1.0, no_result=1.0), person=None, daily=("loot",), series=())
        self.addCleanup(week.rig.close)
        self.assertEqual(problems(week), [])
        self.assertIn("继续", week.rig.taps)
        self.assertTrue(all(e.facts.get("coins") is None for e in week.starts.values()))
        self.assertTrue(all(e.facts.get("coins_known") is False if e.phase == L.BOOKED
                            else e.facts.get("reason") == "no_result" for e in week.starts.values()))

    def test_a_race_without_a_receipt_is_over_after_fifteen_unbroken_seconds_in_the_menus(self):
        """Counted from the last frame that said anything else. One such frame is enough to begin again."""
        finish = lambda *shows: self.finish(*shows, phase=L.ENTERED, drive=Drive.LOST)
        outcome, entry = finish(("lobby", 1))
        self.assertEqual((outcome.result, entry.phase), ("uncredited", L.UNCREDITED))
        plain = entry.updated - entry.opened
        self.assertGreaterEqual(plain, 15)
        for other in ("unread", "notice", "matching", "purchase"):
            outcome, entry = finish(*[("lobby", 20), (other, 1)] * 3, ("lobby", 1))
            self.assertEqual((outcome.result, entry.phase), ("uncredited", L.UNCREDITED), other)
            self.assertGreater(entry.updated - entry.opened, plain + 10, other)
        for other in ("unread", "race", "matching"):     # It never gets that long, so nobody knows.
            outcome, entry = finish(*[("lobby", 20), (other, 1)] * 60)
            self.assertIn(entry.phase, (L.ENTERED, L.FINISHED, L.UNRESOLVED), other)
            self.assertEqual(outcome.kind, "failed", other)

    def test_a_start_is_not_refused_any_more_once_its_race_was_loaded(self):
        for page in ("loading", "race"):
            outcome, entry = self.finish((page, 6), ("server_error", 12), ("lobby", 1), phase=L.ACCEPTED,
                                         drive=Drive.LOST)
            self.assertEqual((outcome.result, entry.phase), ("uncredited", L.UNCREDITED), page)

    def test_something_that_loads_does_not_answer_for_a_doubtful_start(self):
        outcome, entry = self.finish(("booting", 20), ("home", 1), phase=None)
        self.assertEqual((outcome.fault, entry.phase, "delivered" in entry.facts),
                         (None, L.UNCREDITED, False))
        outcome, entry = self.finish(("matching", 20), ("home", 1), phase=None)
        self.assertEqual((outcome.result, entry.phase), ("uncredited", L.UNCREDITED))

    def test_a_new_process_still_notices_the_loss_of_the_race_it_finds(self):
        for rating, loss in ((1175, None), (1180, "掉分保护")):
            outcome, entry = self.finish(("rewards", 10), ("paid", 1), session="another process", league="黄金",
                                         rating=rating)
            self.assertEqual((outcome.result, entry.facts["reason"], outcome.facts["guard"]),
                             ("uncredited", "another_session", loss))


class GuardTests(unittest.TestCase):
    judge = staticmethod(lambda before, after, kind="classic": rating_loss(kind, before, after))

    def test_a_loss_is_found_and_a_gain_is_not(self):
        gold = dict(league="黄金", rating=1175)
        self.assertIsNone(self.judge(gold, dict(gold, rating=1180)))
        self.assertIsNone(self.judge(gold, dict(league="白金", rating=1200)))
        self.assertIn("掉分", self.judge(gold, dict(gold, rating=1174)))
        self.assertIn("降段", self.judge(gold, dict(league="白银", rating=1175)))
        trial = dict(league="小白", rating=1030, title="t")
        self.assertIsNone(self.judge(trial, dict(trial, rating=1031), "trial"))
        self.assertTrue(self.judge(trial, dict(trial, title="u"), "trial"))
        weekend = dict(league="周末对决", rating=1030, title="t")      # A rating, but no leagues.
        self.assertIsNone(self.judge(weekend, dict(weekend, rating=1031), "weekend"))
        self.assertIn("掉分", self.judge(weekend, dict(weekend, rating=1029), "weekend"))
        self.assertTrue(self.judge(weekend, dict(weekend, title="u"), "weekend"))

    def introduction(self, *, hours=0.1, series="经典系列赛", protect=True, preview=False, league="黄金", now=1128, **before):
        """A new process reads an introduction after the last race of the job was booked, but not judged."""
        shown = dict(blue_tokens=1, coins=1, series=series, title="t", league=league, rating=now, milestone=1)
        rig = Rig(SPECS, lambda: Screen("lobby", shown, sim.BUTTONS["lobby"]) if not rig.taps else Screen("garage"))
        self.addCleanup(rig.close)
        rig.ledger.arm(rig.ledger.reserve("classic", session="old", before=(1, 1),
                                          **{**dict(title="t", league=league, rating=1175), **before}))
        for phase in (L.PRESSED, L.ENTERED, L.FINISHED, L.UNCREDITED):
            rig.ledger.advance(phase)
        rig.clock.now += hours * 3600
        port = mock.Mock(choose=lambda league: Selection(Choice.EMPTY))
        job = MultiplayerJob(rig.gateway, rig.clock, port, series=series, protect=protect, preview=preview)
        return rig, job

    def test_a_loss_is_noticed_by_the_next_process_and_kept_until_the_next_day(self):
        rig, job = self.introduction()
        for _ in range(2):              # Also when that one died before it could park the job.
            outcome = job.run()
            self.assertEqual((outcome.result, outcome.facts["guard"], rig.taps), ("guarded", "掉分保护", []))
        rig.clock.now += 86400
        self.assertEqual(job.run().result, "empty")

    def test_what_is_not_a_loss(self):
        for name, options in dict(gain=dict(now=1180), first=dict(rating=None), old=dict(hours=30), unprotected=dict(
                protect=False), rehearsal=dict(preview=True)).items():
            rig, job = self.introduction(**options)
            self.assertEqual((job.run().result, name), ("empty", name))
            self.assertEqual(rig.ledger.last("classic").facts.get("guard"), "" if name == "gain" else None, name)

    def test_the_rule_of_each_series(self):
        rules = {s: MultiplayerJob(Rig(SPECS).gateway, None, None, series=s).guard
                 for s in ("经典系列赛", sim.TRIAL, sim.WEEKEND)}
        self.assertEqual(rules, {"经典系列赛": "classic", sim.TRIAL: "trial", sim.WEEKEND: "weekend"})


if __name__ == "__main__":
    unittest.main()
