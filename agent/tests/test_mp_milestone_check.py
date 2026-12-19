"""Full hub/intro/back transitions on generated observations. No race-capable controller."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent import mp_milestone_check as gate
from ma9_agent.daily_loot import Loot
from ma9_agent.gauntlet_guard import Halt, Sample
from ma9_agent.mp_event_pool import Event
from ma9_agent.mp_workflows import MilestoneNavigation
from test_mp_event_runtime import intro, screen, word

ROOT = Path(__file__).resolve().parents[2]


def hub(four=True, closed=()):
    left, trial, arena = (210, 497, 1065) if four else (355, 640, 925)
    items = [("多人", 700, 658), ("经典系列赛", left, 420), ("对决", arena, 413),
             ("试驾挑战", trial, 416), ("大师系列赛", trial, 450)]
    if None in closed:
        items.append(("赛事结束", left, 90))
    items.append(("赛事结束" if Event.TRIAL in closed else "01天05小时", trial, 90))
    if four:
        items.append(("周末对决", 786, 226))
        if Event.WEEKEND in closed:
            items.extend([("赛事结束", 783, 90), ("奖励已就绪", 783, 486), ("领取", 783, 526)])
        else:
            items.extend([("无敌滑流", 780, 416), ("周末系列赛", 782, 450), ("01天05小时", 783, 90)])
    return screen(np.zeros((720, 1280, 3), np.uint8), *items)


def classic(points):
    items = [("经典系列赛", 185, 146), ("排行榜", 154, 650), ("里程碑", 372, 650),
             ("青铜", 130, 261), ("1010", 160, 306), ("开始", 1100, 652)]
    if points is not None:
        items.append((str(points), 380, 570))
    return screen(np.zeros((720, 1280, 3), np.uint8), *items)


class Probe:
    def __init__(self, four=True, closed=(), scores=(3000, 6000, 34000)):
        self.data = dict(hub=hub(four, closed), weekend=intro(Event.WEEKEND, scores[0], ranked=True),
                         trial=intro(Event.TRIAL, scores[1], ranked=True), upper=classic(scores[2]))
        for page, (frame, _) in self.data.items():
            if page != "hub":
                frame[:48, :58] = 255
                for x, y in ((32, 28), (42, 16), (42, 40)):
                    frame[y:y+4, x:x+4] = 0
        self.state = "hub"
        self.actions = []
        self.reads = 0
        self.wallet = (1234, 22345)
        self.stopped = False

    def check(self):
        if self.stopped:
            raise Halt("tasker_stopping")

    def wait(self, _):
        self.check()

    def tap(self, point, reason):
        self.check()
        x, y = point
        if y > 440:
            raise AssertionError("claim, selection or race control")
        self.actions.append(point)
        self.state = {780: "weekend", 497: "trial", 640: "trial", 210: "upper", 355: "upper", 40: "hub"}[x]

    def capture(self, _):
        self.check()
        return self.data[self.state][0]

    def read(self, step):
        self.check()
        self.reads += 1
        return Sample(*self.data[self.state], *self.wallet)


class MilestoneCheckTests(TestCase):
    def examine(self, probe):
        nav = MilestoneNavigation(None, ROOT)
        nav.guard = probe
        self.record = Mock()
        with patch.object(gate, "MilestoneNavigation", return_value=nav), \
                patch.object(gate, "recover_navigation", return_value=True):
            return gate.verify_open_milestones(None, ROOT, self.record, probe.check)

    def test_all_open_scores_are_fresh_no_selection_or_previous_receipts(self):
        for four, closed, targets in (
            (True, (), [780, 497, 210]), (False, (), [640, 355]),
            (True, (Event.WEEKEND,), [497, 210]), (False, (None,), [640]),
            (False, (Event.TRIAL,), [355]),
        ):
            with self.subTest(four=four, closed=closed):
                p = Probe(four, closed)
                self.assertEqual(self.examine(p), p.wallet)
                self.assertEqual([x for x, _ in p.actions], [x for t in targets for x in (t, 40)])
                self.assertEqual(self.record.call_count, len(targets))

    def test_absent_incomplete_and_unreadable_are_distinct_and_never_start(self):
        for scores, reason, visits in (
            ((2999, 6000, 34000), "mp_goals_pending", 1),
            ((3000, 5999, 34000), "mp_goals_pending", 3),
            ((3000, 6000, 33999), "mp_goals_pending", 5),
            ((3000, 6000, None), "mp_goals_unverified", 5),
            ((3000, None, 34000), "mp_goals_unverified", 3),
        ):
            with self.subTest(scores=scores):
                p = Probe(scores=scores)
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.examine(p)
                self.assertEqual(len(p.actions), visits)
        p = Probe(False, (None, Event.TRIAL))
        with self.assertRaisesRegex(RuntimeError, "mp_no_open_events"):
            self.examine(p)
        self.assertFalse(p.actions)

    def test_layout_wallet_risk_and_stop_veto_next_input(self):
        for scenario in ("layout", "wallet", "guard", "stop"):
            with self.subTest(scenario=scenario):
                p = Probe()
                tap = p.tap
                def interrupt(point, reason):
                    tap(point, reason)
                    if scenario == "layout":
                        p.data["hub"] = hub(False)
                    if scenario == "wallet":
                        p.wallet = (1233, 22345)
                    if scenario == "guard":
                        p.data[p.state][1].append(word("确认购买", 600, 420))
                    if scenario == "stop":
                        p.stopped = True
                p.tap = interrupt
                with self.assertRaises(RuntimeError):
                    self.examine(p)
                self.assertEqual(len(p.actions), 2 if scenario == "layout" else 1)

    def test_loot_gate_fails_closed_before_opening_garage(self):
        s = Loot(None, ROOT, ROOT)
        s.slot_hint = None
        s.progress, s.record, s.read = Mock(), Mock(), Mock()
        s.navigate, s.stable_hub_balance, s.garage = Mock(), Mock(return_value=(1, 23)), Mock()
        args = SimpleNamespace(mode="race", rounds=-1, require_milestones=True)
        with patch("ma9_agent.car_slots.choose_hint", return_value=None), \
                patch.object(gate, "verify_open_milestones", return_value=(1, 22)), \
                patch("ma9_agent.navigation.recover_navigation", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "mp_goals_unverified"):
                s.loop(args)
        s.garage.assert_not_called()
