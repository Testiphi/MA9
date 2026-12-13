from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent.mp_event_pool import (
    Access, Blocked, Car, Event, Observation, Policy, Scope, hub_title, preview, verify_detail,
)


class EventReplay(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        self.scope = Scope(Event.TRIAL, "local", "week1", "silver", "order1", frozenset("AB"))
        self.policy = Policy(self.scope)
        self.car = Car("a", "A", "", "A", 3800, 4000, Access.OWNED, 2, True, True)
        self.frame = Observation(self.scope, "1", "pool", (self.car,), True, True, True, True)

    def plan(self, *cars, **options):
        return preview(self.ctx, replace(self.policy, **options),
                       lambda: replace(self.frame, cars=cars))

    def test_hub(self):
        def rows(*names):
            return [dict(text=n, box=[i*260, 410, 130, 35], confidence=.99)
                    for i, n in enumerate(names)]
        for name in ("对决", "无敌滑流"):
            self.assertIsNone(hub_title(rows("经典系列赛", "试驾挑战", name, "对决"), Event.WEEKEND))
        three = rows("经典系列赛", "试驾挑战", "对决")
        self.assertIsNone(hub_title(three, Event.WEEKEND))
        self.assertEqual(hub_title(three, Event.TRIAL), (260, 410, 130, 35))
        four = rows("经典系列赛", "周末对决", "试驾挑战", "对决")
        self.assertEqual(hub_title(four, Event.WEEKEND), (260, 410, 130, 35))
        four[1]["box"][1] = 200
        self.assertIsNone(hub_title(four, Event.WEEKEND))

    def test_both_modes(self):
        gold = replace(self.car, vehicle_id="b", access=Access.GOLD, score=3700)
        free = replace(gold, vehicle_id="c", access=Access.FREE, score=3900)
        for event in Event:
            scope = replace(self.scope, event=event)
            self.policy = Policy(scope)
            self.frame = replace(self.frame, scope=scope)
            self.assertEqual(self.plan(self.car, gold).ranked, (self.car, gold))
            self.assertEqual(self.plan(self.car, free).ranked, (free, self.car))
            self.assertEqual(self.plan(self.car, free, allow_trials=False).ranked, (self.car,))
            self.assertEqual(self.plan(replace(free, fuel=0), self.car).ranked, (self.car,))

    def test_fallback(self):
        weak = replace(self.car, score=3600)
        self.assertFalse(self.plan(weak).ranked)
        self.assertTrue(self.plan(weak, allow_weak=True).fallback)
        good = replace(self.car, vehicle_id="b", score=3601)
        self.assertEqual(self.plan(weak, good, allow_weak=True).ranked, (good,))

    def test_no_bypass(self):
        for kw in [dict(access=a) for a in (Access.UNKNOWN, Access.LOCKED, Access.UNOWNED,
                                            Access.PURCHASE)] + [
                dict(identity_confirmed=False), dict(selectable=None), dict(fuel=None),
                dict(fuel=0), dict(score=4001), dict(grade="D"), dict(vehicle_id="")]:
            self.assertFalse(self.plan(replace(self.car, **kw), allow_weak=True).ranked)

    def test_overlap_and_limit(self):
        start = replace(self.frame, last=False)
        best = replace(self.car, vehicle_id="b", score=4000)
        end = replace(self.frame, first=False, frame_id="2", cars=(self.car, best))
        self.assertEqual(preview(self.ctx, self.policy, iter([start, end]).__next__).ranked,
                         (best, self.car))
        read = Mock(return_value=start)
        with self.assertRaisesRegex(Blocked, "scan_limit"):
            preview(self.ctx, self.policy, read, limit=1)
        read.assert_called_once()
        changed = replace(end, cars=(replace(self.car, access=Access.LOCKED),))
        with self.assertRaisesRegex(Blocked, "conflicting"):
            preview(self.ctx, self.policy, iter([start, changed]).__next__)

    def test_scope(self):
        for kw in [dict(event=Event.WEEKEND), dict(account="new"), dict(cycle="next"),
                   dict(league="gold"), dict(revision="changed"), dict(classes=frozenset("B"))]:
            with self.assertRaisesRegex(Blocked, "event_changed"):
                preview(self.ctx, self.policy, lambda: replace(self.frame, scope=replace(self.scope, **kw)))

    def test_detail(self):
        plan = self.plan(self.car)
        a = replace(self.frame, page="detail", frame_id="2")
        b = replace(a, frame_id="3")
        self.assertEqual(verify_detail(self.ctx, plan, iter([a, b]).__next__), (a, b))
        for bad in (a, self.frame, replace(b, event_open=False), replace(b, cost_clear=None),
                    replace(b, cars=(replace(self.car, variant="LEGO"),)),
                    replace(b, cars=(replace(self.car, fuel=0),))):
            read = Mock(side_effect=[a, bad])
            with self.assertRaises(Blocked) as exc:
                verify_detail(self.ctx, plan, read)
            self.assertIs(exc.exception.frame, bad)
            self.assertEqual(read.call_count, 2)

    def test_stop(self):
        def cancel():
            self.ctx.tasker.stopping = True
            return self.frame
        read = Mock(side_effect=cancel)
        for _ in range(2):
            with self.assertRaisesRegex(Blocked, "stopped"):
                preview(self.ctx, self.policy, read)
        read.assert_called_once()
