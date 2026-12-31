"""Post-race hunt board refresh on scripted captures and an isolated real start ledger."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from ma9_agent.engine import hunt_sweep, ledger as L
from ma9_agent.engine.daily_event_host import reconcile_ticket_round
from ma9_agent.engine.hunt_refresh import refresh_hunt_board, remember_hunt_board
from ma9_agent.engine.observer import Stopped
from ma9_agent.viewport import action_layout, bind_capture
from test_hunt_sweep import Board, HuntRig, TITLE
from ma9_agent.engine.hunt_objectives import HuntObjective


def _cards():
    def make(i, ms, **kwargs):
        # A flattened board retains per-window coordinates. They are never absolute strip offsets.
        x = 82+(i % 3)*330
        return HuntObjective(cx=x+156, box=(x, 286, 312, 365), target_ms=ms, tone="blue",
                             **{"kind": "timed", "reward": "pack", "met": False, **kwargs})

    return (
        *(make(i, 30000+i*1000, kind="car_timed", car=f"Car {i}", reward="blueprint", done=0, total=8)
          for i in range(3)),
        *(make(i, None, car=f"Pack {i}") for i in range(3)),
        make(0, None, kind="spin", amount=4),
        make(1, None, kind="finish", reward="blueprint", total=1, done=1, met=True, label="完成比赛"),
        make(2, 31000, kind="car_timed", car=TITLE, reward="key", total=1, done=0, locked=True),
    )


class RefreshRig(HuntRig):
    preview = False

    def __init__(self, folder, *, width=1280, height=800, inset=0, slots=9):
        super().__init__(width=width, height=height, inset=inset)
        self.ledger = L.StartLedger(Path(folder)/"test-starts.jsonl", self.clock.wall)
        self.shown = self.frame
        self.reconciliations = []
        self.hunt_session = NS(ranked=False, title=TITLE, cards=())
        self.goals = list(_cards()[:slots])
        self.origins = [82+inset+i*330+(55 if i == 8 else 0) for i in range(slots)]
        self.travel = max(0, self.origins[-1]+312+82-width)
        self.blue, self.coins = 100, 9000
        self.transform = lambda s: replace(s, read=replace(s.read, facts=dict(
            s.facts, event_kind="hunt", rank_status=None, blue_tokens=self.blue, coins=self.coins)))
        self.motion = lambda span: span-14

    def visible(self):
        active = []
        for origin, goal in zip(self.origins, self.goals):
            left = origin-self.offset
            # The card strip can span the active artwork even with an inset on the controls.
            if 7 < left and left+312 < self.width-7:
                active.append(replace(goal, cx=left+156, box=(left, self.height//2-114, 312, 365)))
        return self.mutate(Board(tuple(active), self.offset == 0, self.offset == self.travel))

    def _swipe_canvas(self, start, end, ms):
        self.speed = self.motion(abs(start[0]-end[0]))
        return super()._swipe_canvas(start, end, ms)

    def establish(self):
        # Use the unmodified two-pass entry point, including a return to the left before the first race.
        self.hunt_session.cards, complete = self.run()
        if not complete:
            raise AssertionError(self.events[-1])
        self.first_drags = len(self.swipes)
        self.swipes.clear()
        return remember_hunt_board(self, TITLE, self.hunt_session.cards)

    def book(self, *, title=TITLE, job="daily.hunt"):
        before = (self.blue, self.coins)
        permit = self.ledger.reserve(job, session=self.purse.session, before=before,
                                     price=2, tickets=7, event_identity=title)
        self.ledger.arm(permit)
        self.ledger.advance(L.ENTERED)
        self.ledger.advance(L.FINISHED)
        self.coins += 2200
        after = (self.blue, self.coins)
        self.purse.check(after)
        self.ledger.settle(L.Receipt(job, self.purse.session, permit.entry.id, 2200, after,
                                     ("31200", permit.entry.id)))
        self.reconciliations.append(reconcile_ticket_round(job, dict(
            before=before, after=after, ticket_cost=2, tickets_before=7, tickets_after=5)))

    def refresh(self):
        with patch.object(hunt_sweep, "_read_view", side_effect=lambda port, title, obs: self.visible()):
            return refresh_hunt_board(self, TITLE, self.hunt_session.cards)


class HuntRefreshTests(TestCase):
    def rig(self, *, establish=True, book=True, **options):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rig = RefreshRig(tmp.name, **options)
        if establish:
            self.assertTrue(rig.establish())
        if book:
            rig.book()
        return rig

    def test_left_then_right_reuses_only_the_order_and_reads_all_dynamic_values(self):
        rig = self.rig()
        self.assertEqual(rig.first_drags, 8)
        rig.goals[0] = replace(rig.goals[0], done=1)
        rig.goals[6] = replace(rig.goals[6], met=True)
        cards, complete = rig.refresh()
        self.assertTrue(complete, rig.events)
        self.assertEqual((cards[0].done, cards[6].met, rig.offset), (1, True, rig.travel))
        self.assertLessEqual(len(rig.swipes), 6)
        self.assertFalse(rig.purse.has_steady)
        rig.hunt_session.cards = cards
        rig.swipes.clear()
        rig.book()
        rig.goals[6] = replace(rig.goals[6], met=False)
        # A locked key's rolling caption is not a new or active condition.
        rig.goals[8] = replace(rig.goals[8], reward="unknown", done=None, total=None, met=None)
        updated, complete = rig.refresh()
        self.assertTrue(complete, rig.events)
        self.assertEqual((updated[0].done, updated[6].met, rig.offset), (1, False, 0))
        self.assertLessEqual(len(rig.swipes), 6)

    def test_arbitrary_return_position_and_cutout(self):
        for width, height, inset in ((1280, 720, 0), (1280, 800, 0), (1600, 720, 78)):
            rig = self.rig(width=width, height=height, inset=inset)
            rig.offset = 650
            cards, complete = rig.refresh()
            self.assertTrue(complete, rig.events)
            self.assertEqual(len(cards), 9)
            self.assertIn(rig.offset, (0, rig.travel))
            for start, end, _, _ in rig.swipes:
                self.assertGreater(min(start[0], end[0]), inset)
                self.assertLess(max(start[0], end[0]), width)

    def test_single_window_has_no_input_and_no_assumed_counter_increment(self):
        rig = self.rig(slots=3)
        cards, complete = rig.refresh()
        self.assertTrue(complete)
        self.assertEqual([card.done for card in cards], [0, 0, 0])
        self.assertEqual(rig.swipes, [])

    def test_refresh_keeps_race_identity_when_the_wallet_or_ticket_total_is_missing(self):
        rig = self.rig()
        rig.reconciliations[-1] = replace(rig.reconciliations[-1], blue_after=None, coins_before=None,
                                          coins_after=14, tickets_after=None, reason="wallet_unobserved")
        rig.purse.check((10, 50))
        cards, complete = rig.refresh()
        self.assertTrue(complete, rig.events)
        self.assertEqual(len(cards), len(rig.goals))

    def test_dynamic_unknown_or_mixed_event_invalidates_the_entire_read(self):
        for index, changes in ((0, dict(done=None)), (0, dict(total=7)), (0, dict(car="Different")),
                               (0, dict(reward="unknown")), (3, dict(car="Another")), (6, dict(reward="key")),
                               (6, dict(reward="unknown")), (7, dict(done=2)), (7, dict(total=2)),
                               (8, dict(car="Other")), (8, dict(locked=False))):
            with self.subTest(index=index, changes=changes):
                rig = self.rig()
                rig.goals[index] = replace(rig.goals[index], **changes)
                self.assertEqual(rig.refresh(), ((), False))
                self.assertIsNone(rig._hunt_refresh_board)

    def test_superseded_time_badges_cannot_supply_non_timed_progress(self):
        rig = self.rig()
        rig.goals[3] = replace(rig.goals[3], met=None, target_ms=35000)
        cards, complete = rig.refresh()
        self.assertTrue(complete)
        self.assertEqual(cards[3].target_ms, 35000)
        self.assertIsNone(cards[3].met)
        self.assertFalse(cards[6].met)

    def test_wall_of_bright_pixels_prevents_long_drags(self):
        rig = self.rig()
        rig.frame[550:660, 390:400] = (0, 230, 190)
        rig.frame[550:660, 725:735] = (0, 230, 190)
        rig.refresh()
        start, end, _, _ = rig.swipes[0]
        self.assertLess(abs(start[0]-end[0]), rig.card_width)

    def test_disputed_or_duplicate_receipts_never_move(self):
        for cause in ("no_order", "no_start", "wrong_title", "wrong_task", "two_rounds", "wrong_receipt",
                      "reconnect", "resized", "next_day", "copied_board", "rank", "preview"):
            with self.subTest(cause=cause):
                rig = self.rig(establish=cause != "no_order", book=False)
                if cause != "no_start":
                    rig.book(title="Other" if cause == "wrong_title" else TITLE,
                             job="daily.cups" if cause == "wrong_task" else "daily.hunt")
                if cause == "two_rounds":
                    rig.book()
                elif cause == "wrong_receipt":
                    rig.reconciliations[-1] = replace(rig.reconciliations[-1], ok=False)
                elif cause == "reconnect":
                    rig.purse.reconnect()
                elif cause == "resized":
                    rig.shown = rig.frame[:720].copy()
                elif cause == "next_day":
                    rig.clock.sleep(86400)
                elif cause == "copied_board":
                    rig.hunt_session.cards = tuple(list(rig.hunt_session.cards))
                elif cause == "rank":
                    rig.hunt_session.ranked = True
                elif cause == "preview":
                    rig.preview = True
                self.assertEqual(rig.refresh(), ((), False))
                self.assertFalse(rig.swipes)
        rig = self.rig()
        rig.hunt_session.cards, complete = rig.refresh()
        self.assertTrue(complete)
        rig.swipes.clear()
        self.assertEqual(rig.refresh(), ((), False))
        self.assertFalse(rig.swipes)

    def test_physical_skip_and_ambiguous_motion_stop_after_one_drag(self):
        for distance in (0, 650, 1000):
            rig = self.rig()
            rig.motion = lambda span: distance
            self.assertEqual(rig.refresh(), ((), False))
            self.assertEqual(len(rig.swipes), 1)

    def test_hazard_or_unacknowledged_input_never_triggers_a_second_drag(self):
        for cause in ("failed", "purchase", "rank", "changed", "overlay"):
            rig = self.rig()
            initial = rig.transform
            if cause == "failed":
                rig.sent = False
            elif cause == "purchase":
                rig.transform = lambda s: replace(initial(s), page="purchase") if rig.swipes else initial(s)
            elif cause == "rank":
                rig.transform = lambda s: replace(initial(s), read=replace(initial(s).read, facts={
                    **initial(s).facts, "event_kind": "hunt_rank"})) if rig.swipes else initial(s)
            elif cause == "changed":
                rig.mutate = lambda view: replace(view, title="Different") if rig.swipes else view
            else:
                bind_capture(rig.frame, layout=action_layout(rig.frame), overlay=(3, 515, 1275, 690))
            self.assertEqual(rig.refresh(), ((), False))
            self.assertEqual(len(rig.swipes), 0 if cause == "overlay" else 1)
        rig = self.rig()
        rig.stop = True
        with self.assertRaises(Stopped):
            rig.refresh()
        self.assertFalse(rig.swipes)
