"""Exercise consecutive garage visits with real policy, recheck and detail decisions."""
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent.engine.car_picker import (CarPicker, DailyEventCarPolicy, EventColumnMemory,
                                          PickerStatus, TrialCarPolicy)
from ma9_agent.engine.chart import Press, Wait
from ma9_agent.engine.evidence import Control, PageRead
from ma9_agent.engine.hunt_efficiency import HuntPlan
from ma9_agent.engine.hunt_objectives import HuntObjective
from ma9_agent.engine.hunt_picker import hunt_policy
from ma9_agent.engine.hunt_session import HuntSession
from ma9_agent.engine.ledger import BOOKED
from ma9_agent.engine.loot_flow import LootRound, at_loot_reveal
from ma9_agent.engine.loot_host import _LootCards, _LootPolicy
from ma9_agent.engine.loot_routes import route_for_car
from ma9_agent.engine.trial_selection import _trial_memory
from ma9_agent.loot_replay import default_loot_rules
from test_car_picker_column_memory import _cand, _garage_sighting, _FakeGateway, _FakeReader, _FakeScroller


class FallbackAndMemory(unittest.TestCase):
    def test_old_ktm_flags_cannot_split_the_shared_fleet(self):
        rules = default_loot_rules()
        for spec in rules["routes"].values():
            spec["ktm_only"] = True
            for variant in spec.get("variants", {}).values():
                variant.update(vehicle_title="KTM X BOW GTX", rating=1738)
            doc = dict(spec, status="verified_live")
            routes = [route_for_car(doc, dict(vehicle_title=title, score=1600), "loading_ocr_weekly", rules)
                      for title in rules["eligible_vehicles"]]
            for route in routes:
                self.assertEqual(route.replay.plan, routes[0].replay.plan)

    def test_four_cars_share_full_ktm_replays_with_late_progress(self):
        from ma9_agent.daily_loot import TITLES
        from ma9_agent.loot_replay import ACTIONS, LEAP_1738_ACTIONS, paris_gestures

        rules = json.loads((ROOT / "data/sources/daily_loot_rules.json").read_text(encoding="utf8"))
        self.assertEqual(rules, default_loot_rules())
        self.assertCountEqual(rules["eligible_vehicles"], TITLES.values())
        for event, expected in (("2", ACTIONS), ("45", LEAP_1738_ACTIONS), ("50", paris_gestures())):
            spec = rules["routes"][event]
            self.assertIs(spec["ktm_only"], False)
            doc = dict(spec, status="verified_live")
            # Accumulate delay inside anchor intervals, including before unanchored forks.
            checkpoints = {0: 0}
            for g in expected:
                checkpoints.setdefault(g["progress"], g.get("anchor_ms", g["ms"]))
            for name, score in (("ktm", 1738), ("leaf", 2101), ("ds", 1900), ("zl1", 2000)):
                for lag in ((0,) if name == "ktm" else (1000, 2000, 3000, 4000)):
                    with self.subTest(event=event, car=name, lag=lag):
                        car = dict(vehicle_title=TITLES[name], score=score)
                        route = route_for_car(doc, car, "loading_ocr", rules)
                        self.assertIs(route.doc, doc)
                        replay = route.replay
                        self.assertEqual(replay.gestures, expected)
                        act = NS(drift_held=False, coords={})
                        distances = list(checkpoints)
                        times = [t + lag * p / distances[-1] for p, t in checkpoints.items()]
                        fired = []
                        for ms in range(0, int(times[-1]) + 1000, 50):
                            p = int(np.interp(ms, times, distances))
                            cmd = replay.step(ms, p, True, act)
                            act.drift_held = cmd.drift_cmd == "hold"
                            if cmd.reasons:
                                g = expected[len(fired)]
                                self.assertGreaterEqual(p, g["progress"])
                                fired.append(cmd.route_cmd if cmd.route_cmd.startswith("swipe") else
                                             "nitro" if cmd.nitro_cmd == "tap_1" else cmd.drift_cmd)
                        self.assertEqual(fired, [g["op"] for g in expected])
                        self.assertEqual(replay.fired, len(expected))
                        self.assertTrue(all(row[-1] == "fired" for row in replay.log))

    def picker(self, policy, pages, memory=None):
        sc = _FakeScroller([(np.full((720, 1280, 3), 40+i, np.uint8), cards) for i, cards in enumerate(pages)])
        gw = _FakeGateway(sc)
        gw.observer = NS(glance=lambda: sc.last_settled.obs)
        def tap(x, y):
            car = next(c for c in pages[sc.idx] if c.point == (x, y))
            gw.in_detail, gw.detail_score, gw.detail_fuel = True, car.score, car.fuel
            return True
        return CarPicker(gw, Mock(), _FakeReader(sc), sc, policy, tap_fn=Mock(side_effect=tap),
                         column_memory=memory, event_key="event")

    def test_catalogue_boundary_and_opt_in_fallback(self):
        self.assertTrue(any(v["class"] == "C" for v in _LootCards(ROOT, use_loot_templates=True).catalog.values()))
        empty = replace(_cand("ds", "DS", 400, fuel=0, score=1700), tier="D")
        higher = replace(_cand("other", "Other", 600), tier="C")
        for allow in (False, True):
            picker = self.picker(_LootPolicy(allow_cross_grade=allow), [[empty], [higher]])
            result = picker.pick()
            self.assertEqual(result.status, PickerStatus.READY if allow else PickerStatus.EMPTY)
            self.assertEqual(result.summary.uncertain_count, 0)
            self.assertEqual(picker.tap_fn.call_count, int(allow))
        unknown = replace(empty, uncertain=True, reason="fuel_unverified")
        self.assertEqual(self.picker(_LootPolicy(), [[unknown], [higher]]).pick().status, PickerStatus.UNSURE)

    def test_second_visit_and_last_fuel_rotation(self):
        first = replace(_cand("a", "Alpha", 440, fuel=1), tier="小白")
        second = replace(_cand("b", "Beta", 790, score=3100), tier="小白")
        pages = [[second], [first]]
        for policy in (DailyEventCarPolicy(prefer_highest_score=True),
                       hunt_policy(HuntPlan(allow_any_fallback=True), ()), TrialCarPolicy("小白")):
            with self.subTest(policy=type(policy).__name__):
                memory = EventColumnMemory()
                if isinstance(policy, TrialCarPolicy):
                    pages = [[replace(second, fuel=0, playable=False)], [first]]
                p = self.picker(policy, pages, memory)
                self.assertEqual(p.pick().candidate, first)
                self.assertTrue(memory.get("event").survey_complete)
                self.assertIsNone(memory.get("another"))
                again = self.picker(policy, pages, memory)
                again.scroller.idx = 1
                ready = again.pick()
                self.assertEqual(ready.candidate, first)
                self.assertEqual(again.scroller.steps, [])
                self.assertEqual(again.scroller.origin_calls, 0)
                if isinstance(policy, TrialCarPolicy):
                    memory = EventColumnMemory()
                    host = NS(gateway=NS(purse=NS(session="s")), ledger=NS(entries={}),
                              _trial_memory_session="s", _trial_memory=memory)
                    # Both positions have since been verified on a fresh survey.
                    memory.remember("event", second, 0, survey_complete=True)
                    memory.remember("event", first, 1, survey_complete=True)
                    pending = (1, "event", ready.car, {"alpha"})
                    host._trial_last_fuel = pending
                    self.assertIn("alpha", _trial_memory(host, "event").get("event").car_keys)
                    host._trial_last_fuel = pending
                    host.ledger.entries[1] = NS(phase=BOOKED, job="series.trial", facts=dict(session="s", car=ready.car))
                    self.assertIn("beta", _trial_memory(host, "event").get("event").car_keys)
                else:
                    policy = replace(policy, drained_ids=frozenset({"alpha"}))
                rotated = self.picker(policy, [[second], [replace(first, fuel=0, playable=False)]], memory)
                rotated.scroller.idx = 1
                self.assertEqual(rotated.pick().candidate, second)
                self.assertEqual(rotated.scroller.steps, ["prev"])
                self.assertEqual(rotated.scroller.origin_calls, 0)

    def test_bookmark_does_not_authorize_a_tap(self):
        car = _cand("a", "Alpha", 440)
        for bad in (replace(car, fuel=0), replace(car, uncertain=True), replace(car, playable=False),
                    replace(car, title="Beta", vehicle_id="b")):
            memory = EventColumnMemory()
            memory.remember("event", car, 0, survey_complete=True)
            p = self.picker(DailyEventCarPolicy(prefer_highest_score=True), [[car]], memory)
            p.reader.read_visible = Mock(side_effect=[[car], [bad]])
            self.assertIsNone(p._try_column_memory(None))
            p.tap_fn.assert_not_called()

    def test_reveal_needs_stationary_footer_and_interval(self):
        run = NS(memo=LootRound(Mock()), watched=1.1, last_input_at=0, clock=Mock())
        read = PageRead(controls={"跳过": Control("点击任意位置跳过", (600, 640))})
        for seq, at, expected in ((1, 2., Wait), (2, 2.1, Press), (3, 3., Wait), (4, 3.6, Wait), (5, 3.8, Press)):
            now = replace(_garage_sighting(seq, "reveal"), read=read)
            decision = at_loot_reveal(run, replace(now, obs=replace(now.obs, at=at)))
            self.assertIsInstance(decision, expected)
            if isinstance(decision, Press):
                run.clock.monotonic.return_value = at
                decision.on_dispatch({}, True)

    def test_repeat_packs_use_current_time_without_rescanning(self):
        limited = HuntObjective("finish", reward="blueprint", done=2, total=2)
        pack = HuntObjective("timed", reward="pack", target_ms=36000)
        session = HuntSession(False, "event", (limited, pack))
        session.plan = session.efficiency.plan(session.cards, complete=True)
        facts = dict(selection=dict(vehicle_title="Alpha"), detail=dict(score=3000))
        with patch("ma9_agent.engine.hunt_session.read_hunt_board") as read:
            session.settled(Mock(), facts, NS(ok=True), 36000)
            read.assert_not_called()
            self.assertEqual(session.report["hunt_rounds"][0]["met"], 0)
            session.cards = (replace(limited, done=1), pack)
            read.return_value = (session.cards, True)
            session.settled(Mock(), facts, NS(ok=True), 35000)
            read.assert_called_once()
