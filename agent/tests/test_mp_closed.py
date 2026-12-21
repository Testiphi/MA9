"""Offline layouts derived from the four-card ended event and three-card return."""
from unittest import TestCase
from unittest.mock import Mock, patch
from pathlib import Path
from tempfile import TemporaryDirectory

from test_mp_entry import blank, word
from ma9_agent.mp_closed import closed_cards, claim_weekend
from ma9_agent.gauntlet_guard import Halt, Sample
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_workflows import milestone_events, MilestoneNavigation, run_all_milestones
from ma9_agent.navigation import route


def hub(ended=True):
    left, middle, arena = (211,497,1067) if ended else (355,640,925)
    rows = [word("多人",790,655), word("经典系列赛",left,420), word("对决",arena,415),
            word("试驾挑战",middle,420), word("大师系列赛",middle,456), word("02天21小时",middle,92)]
    frame = blank()
    if ended:
        rows += [word("周末对决",785,230), word("赛事结束",782,91),
                 word("奖励已就绪",782,485), word("领取",782,527)]
        frame[506:548,665:900] = (3,207,244)
    return Sample(frame, rows, 100, 200)


class ClosedTests(TestCase):
    def setUp(self):
        self.nav = MilestoneNavigation(None, Path("."))
        self.g = self.nav.guard = Mock()
        self.before = hub()
        self.after = hub(False)
        self.g.read.return_value = self.before
        self.events = self.nav.hub()

    def test_ended_is_not_open_or_an_unreadable_weekend(self):
        self.assertEqual(self.events, (Event.TRIAL,))
        self.assertEqual(self.nav.closed, {Event.WEEKEND})
        for goal, key in (("all","hub"), (Event.TRIAL,"hub"), (Event.WEEKEND,"event_ended")):
            self.assertEqual(route(self.before.frame, self.before.words, goal, None), ("ready",key))
        for missing in ("赛事结束", "周末对决", "试驾挑战", "对决"):
            self.assertIsNone(milestone_events([w for w in self.before.words if w["text"] != missing]))
        self.g.tap.assert_not_called()

    def test_default_rotation_skips_without_recording_full(self):
        with TemporaryDirectory() as tmp, patch("ma9_agent.mp_workflows.MilestoneNavigation", return_value=self.nav), \
                patch("ma9_agent.mp_workflows.run_series", return_value=None) as run:
            result = run_all_milestones(None, Path(tmp))
            self.assertEqual(run.call_args.args[2].event, Event.TRIAL)
            self.assertEqual(result["ended"], ["多人右"])
            self.assertEqual(result["events"], [])
            self.g.tap.assert_not_called()

    def test_ended_weekend_and_return_use_the_same_canvas(self):
        import numpy as np
        for width, height in ((1280,802), (1280,852), (1600,720)):
            dx, dy = (width-1280)//2, (height-720)//2

            def shifted(ended):
                sample = hub(ended)
                frame = np.zeros((height,width,3),np.uint8)
                frame[dy:dy+720, dx:dx+1280] = sample.frame
                for w in sample.words:
                    w["box"][0] += dx
                    w["box"][1] += 2*dy if w["text"] == "多人" else dy
                return Sample(frame, sample.words, sample.blue, sample.coins)

            before, after = shifted(True), shifted(False)
            cards = closed_cards(before.words, frame=before.frame)
            self.assertEqual(cards[Event.WEEKEND].claim, (782+dx,527+dy))
            self.assertEqual(milestone_events(before.words, frame=before.frame), (Event.TRIAL,))
            nav = MilestoneNavigation(None, Path("."))
            ctrl = nav.guard = Mock()
            ctrl.read.side_effect = [before]*4 + [after]*2
            claim_weekend(nav, nav.hub())
            ctrl.tap.assert_called_once_with((782+dx,527+dy), "claim_weekend_reward")
            self.assertFalse(nav.closed)
            changed = shifted(True)
            changed.frame[511+dy:543+dy,685+dx:715+dx] = 0
            ctrl.reset_mock()
            ctrl.read.side_effect = [before]*3+[changed]
            with self.assertRaises(Halt):
                claim_weekend(nav, nav.hub())
            ctrl.tap.assert_not_called()

    def test_claim_once_and_verify_return(self):
        self.g.read.side_effect = [self.before]*3 + [self.after]*2
        claim_weekend(self.nav, self.events)
        self.g.tap.assert_called_once_with((782,527), "claim_weekend_reward")
        self.assertFalse(self.nav.closed)

    def test_no_second_click_if_card_persists(self):
        with self.assertRaises(Halt):
            claim_weekend(self.nav, self.events)
        self.g.tap.assert_called_once()

    def test_no_click_on_wrong_or_paid_card(self):
        for change in ("missing", "moved", "cost", "wallet", "timer", "color"):
            bad = hub()
            if change == "missing":
                bad.words.pop()
            if change == "moved":
                bad.words[-1] = word("领取",1065,527)
            if change == "cost":
                bad.words.append(word("确认购买",640,360))
            if change == "wallet":
                bad = Sample(bad.frame, bad.words, 99, 200)
            if change == "timer":
                bad.words.append(word("01天05小时",783,90))
            if change == "color":
                bad.frame[:] = 0
            self.g.read.side_effect = [self.before, bad]
            with self.subTest(change=change), self.assertRaises(Halt):
                claim_weekend(self.nav, self.events)
            self.g.tap.assert_not_called()

    def test_upper_middle_reserved_skip_only(self):
        for slot, x in ((None,355),(Event.TRIAL,640)):
            page = hub(False)
            page.words[:] = [w for w in page.words if "小时" not in w["text"] or slot is None]
            page.words.append(word("赛事结束",x,91))
            self.assertIn(slot, closed_cards(page.words))
            self.assertEqual(route(page.frame, page.words, slot or "classic", None), ("ready","event_ended"))
            self.assertEqual(milestone_events(page.words), (Event.TRIAL,) if slot is None else ())
