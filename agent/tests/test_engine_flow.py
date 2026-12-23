"""Whole campaigns against a modelled game. Its server-side record is compared with the ledger."""
from collections import Counter
from datetime import date
import unittest
from unittest import mock

from engine_kit import Rig
import engine_sim as sim
from engine_sim import Game, Rates, SPECS, problems, simulate
from ma9_agent.engine import ledger as L
from ma9_agent.engine.daily_flow import DAILY
from ma9_agent.engine.mp_flow import MULTIPLAYER, Goal, Wallet
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.recovery import Fault

# Each fault alone, far more often than it could ever happen.
ALONE = dict(lost_tap=.25, slow=.6, popup=.4, refused=.5, lost_start=.1, no_result=.5, client_crash=.02, freeze=.02,
             conflict=.004, blank=.2, misread=.08, glyph=.4, scare=.05, process_crash=.0008, tap_error=.08, unsure=.4, dim=.6)


def only(**rates):
    return Rates(**{**vars(Rates.none()), **rates})


class ChartTests(unittest.TestCase):
    def test_both_charts_are_sound(self):
        pages = {p.name for p in multiplayer_pages()}
        self.assertEqual((MULTIPLAYER.problems(pages), DAILY.problems(pages)), ([], []))


class CampaignTests(unittest.TestCase):
    def check(self, week):
        self.addCleanup(week.rig.close)
        self.assertEqual(problems(week), [], week.status)
        return week

    def test_a_perfect_device_never_needs_recovery(self):
        week = self.check(simulate(1, 1, Rates.none()))
        self.assertEqual([e for e, f in week.rig.events if e == "recover"], [])
        phases = [e.phase for e in week.rig.ledger.entries.values()]
        self.assertEqual(set(phases), {L.SETTLED})
        self.assertEqual(sum(week.rounds.values()), len(week.game.accepted))
        self.assertTrue(all(e.facts["confirmed"] for e in week.rig.ledger.entries.values()))
        self.assertGreater(week.rounds["classic"], 100)

    def test_each_fault_alone_stays_safe_and_does_not_stop_the_day(self):
        self.assertEqual(set(ALONE), set(vars(Rates())))
        for name, rate in ALONE.items():
            with self.subTest(name):
                week = self.check(simulate(3, .3, only(**{name: rate})))
                self.assertTrue(week.status.startswith("deadline"), week.status)
                self.assertGreater(sum(week.rounds.values()), 0)

    def test_eight_days_with_every_fault_at_once(self):
        week = self.check(simulate(5, 8))
        self.assertEqual(week.status, "deadline:deadline")
        self.assertGreater(sum(week.rounds.values()), 500)
        cups = [(sim.game_day(e.opened), e.phase) for e in week.starts.values() if e.job == "daily.cups"]
        doubtful = {day for day, phase in cups if phase == L.UNRESOLVED}  # Such a day ends for this event.
        full = Counter(day for day, _ in cups if day not in doubtful)
        self.assertGreater(len(full), 5)
        self.assertEqual(set(full.values()), {5})  # Five each day, also after every midnight.
        unknown = sum(e.phase == L.UNRESOLVED for e in week.starts.values())
        self.assertLess(unknown / len(week.starts), .03)
        self.assertGreater(week.crashes, 0)
        self.assertEqual([f for e, f in week.rig.events if e == "exception"], [])

    def test_series_are_played_to_their_limit_and_again_in_the_next_cycle(self):
        """From Wednesday noon to Monday noon. The weekend opens on Saturday, the trial starts over on Monday."""
        week = self.check(simulate(6, 5, only(dim=.05), daily=()))
        played = {name: Counter(date.fromisoformat(sim.game_day(e.opened)).weekday() for e in week.starts.values()
                                if e.job == name) for name in sim.LIMITS}
        self.assertEqual(sum(played[sim.WEEKEND].values()), 50)
        self.assertLessEqual(set(played[sim.WEEKEND]), {5, 6})
        monday = played[sim.TRIAL].pop(0)
        self.assertEqual(sum(played[sim.TRIAL].values()), 100)
        self.assertGreater(monday, 10)
        self.assertGreater(week.rounds["classic"], 100)

    def test_a_doubtful_start_is_never_followed_by_another_on_the_same_day(self):
        week = self.check(simulate(2, 3, only(lost_start=.05)))
        entries = [e for e in week.rig.ledger.entries.values() if e.phase != L.CANCELLED]
        doubtful = [e for e in entries if e.phase == L.UNRESOLVED]
        self.assertTrue(doubtful)
        for entry in doubtful:
            later = [e for e in entries if e.job == entry.job and e.opened > entry.opened
                     and sim.game_day(e.opened) == sim.game_day(entry.opened)]
            self.assertEqual(later, [])

    def test_goals_end_a_job_and_a_drop_in_blue_tokens_ends_the_campaign(self):
        week = self.check(simulate(1, 1, Rates.none(), goal=Goal(milestone=300), daily=(), series=()))
        self.assertEqual((week.status, week.rounds["classic"]), ("finished:all jobs done", 5))

        class Thief(Game):
            def _navigate(self, page, label):
                self.blue -= 100 * (page == "rewards")
                super()._navigate(page, label)

        with mock.patch.object(sim, "Game", Thief):
            week = simulate(1, 1, Rates.none(), daily=(), series=())
        self.addCleanup(week.rig.close)
        self.assertEqual(week.status, "halted:wallet: blue_tokens_dropped")
        self.assertEqual(week.game.start_taps, 1)
        self.assertIn("blue tokens changed", problems(week))

    def test_the_comparison_notices_a_ledger_that_does_not_record(self):
        """Without this the checks above could pass because they look at nothing."""
        with mock.patch.object(sim.Rig, "open", autospec=True, side_effect=Rig.open) as opened, \
                mock.patch.object(L.StartLedger, "_load", lambda self: None):
            week = simulate(4, .3, only(process_crash=.003), daily=())
        self.addCleanup(week.rig.close)
        self.assertGreater(opened.call_count, 1)
        self.assertNotEqual(problems(week), [])


class WalletTests(unittest.TestCase):
    def test_only_a_repeated_lower_reading_counts(self):
        wallet = Wallet()
        read = lambda *values: [wallet.dropped(dict(blue_tokens=v)) for v in values]
        self.assertEqual(read(500, 500, 500), [False] * 3)
        self.assertEqual(read(5, 500, None, 500, 500, 700, 700, 700), [False] * 8)
        self.assertEqual(read(500, 500, 500), [False, False, True])


if __name__ == "__main__":
    unittest.main()
