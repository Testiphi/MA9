import unittest
from pathlib import Path
from copy import deepcopy
import json
from ma9_agent.n74 import (
    conditions,
    pending,
    special_targets,
    valid,
    next_level,
    stage_cards,
    ramp_ends,
    local_plan,
    Season,
)


def word(x, y, text):
    return dict(text=text, confidence=0.97, box=[x, y, 60, 24])


class N74Tests(unittest.TestCase):
    def test_special_stage_sidebar_uses_safe_span_and_keeps_mismatch(self):
        from unittest.mock import Mock
        import numpy as np
        from ma9_agent.season_special import SpecialEventSession
        from ma9_agent.viewport import bind_capture, ViewportLayout

        s = object.__new__(SpecialEventSession)
        s.ctx, s.record, s.reader, s.stable, s.level = None, Mock(), Mock(), Mock(), 1

        def read(ctx, frame, roi):
            x, y, w, h = roi
            tile = frame[y:y+h, x:x+w]
            return [word(x, y, "阶段1")] if tile.max() else []

        for width, height in ((1280, 720), (1280, 802), (1584, 720), (1600, 720), (1606, 720)):
            for inset in (0, 32) if width > 1280 else (0,):
                with self.subTest(size=(width, height), inset=inset):
                    s.frame = np.zeros((height, width, 3), np.uint8)
                    layout = ViewportLayout.from_frame(s.frame, safe_inset_left=inset, safe_inset_right=inset)
                    bind_capture(s.frame, layout=layout)
                    x = round(inset + 90 + (width - 2*inset - 1280)*.25)
                    y = height//2 - 60
                    s.frame[y-5:y+5, x-5:x+5] = 255
                    s.reader.read.side_effect = read
                    self.assertEqual(s.stage(), 1)
                    s.reader.read.side_effect = [[word(300, 300, "阶段2")], [word(300, 300, "阶段1")]]
                    with self.assertRaisesRegex(RuntimeError, "阶段与目标不符"):
                        s.snapshot()

    def test_faraday_detail_disambiguates_two_verified_plates_only_on_its_stages(self):
        from unittest.mock import patch
        from ma9_agent.daily_events import DailyEvents

        s = object.__new__(Season)
        car = "Faraday Future FFZERO1"
        title = [word(173, 108, "Faraday Future"), word(173, 133, "FFZER01")]
        badge = word(76, 176, "FFZER01")
        catalog = [{"title": car}]
        def observe(level=19, expected=car, plates=None, vehicles=catalog):
            original = title + [badge] if plates is None else plates
            s.rows, s.level, s.vehicles = original, level, vehicles
            with patch.object(DailyEvents, "observe_detail", lambda obj, _: obj.rows):
                seen = s.observe_detail(expected)
            self.assertIs(s.rows, original)
            self.assertEqual(title[1]["text"], "FFZER01")
            return [row["text"] for row in seen]
        for level in (9, 19):
            self.assertEqual(observe(level), ["Faraday Future", "FFZERO1", "FFZER01"])
        for result in (observe(18), observe(expected="Rimac Concept S"), observe(plates=title),
                       observe(plates=title + [dict(badge, confidence=.89)]),
                       observe(plates=title + [word(76, 176, "FFZER02")]),
                       observe(vehicles=catalog + [{"title": "Faraday Future FFZER01"}])):
            self.assertEqual(result[1], "FFZER01")

    def test_only_one_unproven_or_stalled_timer_can_yield_to_a_new_condition_stage(self):
        from ma9_agent.n74 import defer_last_timer, progress_percent, recovery_target
        record, hard = "打破比赛用时纪录:01:32", "打破比赛用时纪录:01:24"
        goals = {record:[6,6], hard:[0,2], "跳跃:5":[6,6]}
        pc = progress_percent(goals)
        self.assertTrue(defer_last_timer(15, goals, pc, {}))
        self.assertFalse(defer_last_timer(15, goals, pc, {"17":{"goals":goals}}))
        self.assertFalse(defer_last_timer(15, goals, pc-1, {}))
        for level in (16,20):
            self.assertFalse(defer_last_timer(level, goals, pc, {}))
        for changed in ({hard:[1,2]}, {record:[1,1]}, {"跳跃:5":[5,6]}, {hard:[2,2]}):
            g = {**goals, **changed}
            self.assertFalse(defer_last_timer(15, g, progress_percent(g), {}))
        partial = {**goals, hard:[1,2]}
        pct = progress_percent(partial)
        self.assertTrue(defer_last_timer(15, partial, pct, {}, missed=True))
        self.assertFalse(defer_last_timer(15, partial, pct, {"17":{"goals":goals}}, missed=True))
        for changed in ({hard:[2,2]}, {"跳跃:5":[5,6]}, {hard:[2,2],"跳跃:5":[5,6]}):
            g = {**partial, **changed}
            self.assertFalse(defer_last_timer(15, g, progress_percent(g), {}, missed=True))
        self.assertEqual(recovery_target(17, {"15":{"goals":goals}}, set(range(2,15))),15)

    def test_one_settled_miss_survives_a_ticket_pause_only_on_identical_scan(self):
        from ma9_agent.n74 import prior_miss
        goals = {"赢得比赛": [1, 2]}
        last = dict(library="abc", gained=[])
        prior = dict(stage=13, resume=13, status="tickets", goals=goals,
                     history={"13":dict(goals=goals, last_race=last)})
        self.assertTrue(prior_miss(prior, 13, goals, "abc"))
        for old in (dict(prior, status="receipt"), dict(prior, resume=14), dict(prior, history={})):
            self.assertFalse(prior_miss(old, 13, goals, "abc"))
        self.assertFalse(prior_miss(prior, 13, goals, "def"))
        self.assertFalse(prior_miss(prior, 13, {"赢得比赛": [2, 2]}, "abc"))
        for change in ({"awaiting_scan":True}, {"gained":["赢得比赛"]}):
            check = deepcopy(prior)
            check["history"]["13"]["last_race"].update(change)
            self.assertFalse(prior_miss(check, 13, goals, "abc"))

    def test_nanjing_only_visits_left_ramp_after_the_proven_goals(self):
        from types import SimpleNamespace
        from ma9_agent.n74 import timed_fork, progress_percent
        from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
        library = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        plan = json.loads(library.read_bytes())["tracks"]["明珠港口"]["漫步南京路"]
        original = deepcopy(plan)
        goals = {"赢得比赛":[2,2], "跳跃:5":[0,6], "打破比赛用时纪录:01:32.500":[6,6],
                 "打破比赛用时纪录:01:31.750":[1,1], "打破比赛用时纪录:01:27.250":[2,2],
                 "打破比赛用时纪录:01:25":[2,2], "打破比赛用时纪录:01:24.500":[1,1],
                 "打破比赛用时纪录:01:24":[0,2]}
        ready = SimpleNamespace(car="Hyundai IONIQ 5 N", rating=2559)
        pct = progress_percent(goals)
        variant, name = timed_fork(plan, 13, ready, goals, pct)
        self.assertEqual(name, "n74_nanjing_left_30")
        self.assertEqual(plan, original)
        action = next(a for a in variant["actions"] if a["id"] == name)
        self.assertEqual((action["progress_gte"], action["not_after"]), (30, 31))
        self.assertEqual([a for a in variant["actions"] if a is not action],
                         [a for a in original["actions"] if a["id"] != "mp_08_swipe_left_p34"])
        for g in (dict(goals, 赢得比赛=[1,2]), {**goals, "跳跃:5":[6,6]}):
            self.assertIs(timed_fork(plan, 13, ready, g, progress_percent(g))[0], plan)
        jumps_only = {**goals, "打破比赛用时纪录:01:24":[2,2]}
        self.assertEqual(timed_fork(plan, 13, ready, jumps_only, progress_percent(jumps_only))[1], name)
        for i, rank, p in ((42,2559,pct), (41,2558,pct), (41,2559,None), (41,2559,pct+1)):
            bad, car = dict(plan, event_id=i), SimpleNamespace(car=ready.car, rating=rank)
            self.assertIs(timed_fork(bad, 13, car, goals, p)[0], bad)
        ctrl = StrategyV2Controller(dict(variant, actions=[action]))
        for p in (0, 10, 20, 29):
            ctrl.step(p, p, TDHudSnapshot())
        icons = ("flat_ramp", "straight_arrow", "flat_ramp")
        for idx, kinds in ((2,icons), (1, (*icons[:2], "unknown")), (1,icons), (1,icons)):
            hud = TDHudSnapshot(icon_count=3, selected_icon_idx=idx, icon_kinds=kinds)
            cmd = ctrl.step(30, 30, hud)
            if cmd.route_cmd != "none":
                self.assertEqual((idx, kinds, cmd.route_cmd), (1, icons, "swipe_left"))
        self.assertEqual(sum(a.get("action") == "swipe_left" for a in ctrl.events_log), 1)

    def test_furai_finish_needs_five_stars_last_two_timers_and_the_visible_middle_lane(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ma9_agent.n74 import furai_finish, progress_percent
        from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
        from ma9_agent.td_route_retry import RetryGuard

        plan = json.loads((Path(__file__).resolve().parents[2] /
                           "data/generated/all_261_strategies_v2.json").read_bytes())["tracks"]["西部牧场"]["旋风弯道"]
        original = deepcopy(plan)
        timers = {"01:39.500":[6,6], "01:38.500":[1,1], "01:36.500":[2,2],
                  "01:33.250":[0,2], "01:32.750":[0,2]}
        goals = {"赢得比赛":[2,2], "氮气加速时间:00:03.888":[6,6],
                 **{"打破比赛用时纪录:"+k:v for k,v in timers.items()}}
        car = SimpleNamespace(car="Mazda Furai",rating=3408)
        prior = dict(car=car.car,rating=car.rating,map=["西部牧场","旋风弯道",38],variant=None,library="lib",gained=[])
        pct = progress_percent(goals)
        variant = furai_finish(plan,car,goals,pct,prior,"lib")
        self.assertEqual(plan,original)
        name = "n74_furai_left_80"
        move = next(a for a in variant["actions"] if a["id"]==name)
        self.assertEqual([a for a in variant["actions"] if a is not move],plan["actions"])
        self.assertEqual((move["progress_gte"],move["not_after"],move["action"]),(80,80,"swipe_left"))
        for changes in (dict(gained=["用时"]),dict(variant=name),dict(library="previous"),
                        dict(map=[]),dict(variant="other"),dict(awaiting_scan=True),dict(rating=3409)):
            self.assertIs(furai_finish(plan,car,goals,pct,dict(prior,**changes),"lib"),plan)
        self.assertEqual(furai_finish(plan,car,goals,pct,dict(prior,variant=name,gained=["用时"]),"lib"),variant)
        for changed in (dict(goals,赢得比赛=[1,2]), {**goals,"氮气加速时间:00:03.888":[5,6]},
                        {k:[v[1],v[1]] for k,v in goals.items()}):
            self.assertIs(furai_finish(plan,car,changed,progress_percent(changed),prior,"lib"),plan)
        changed = deepcopy(plan)
        next(a for a in changed["actions"] if a["progress_gte"]==79)["action"]="swipe_right"
        self.assertIs(furai_finish(changed,car,goals,pct,prior,"lib"),changed)
        s = object.__new__(Season)
        s.level,s.ready,s.current_goals,s.percent = 12,car,goals,pct
        s.targets,s.override,s.record,s.ramps = set(),None,Mock(),[]
        s.previous_run,s.track_digest = prior,"lib"
        with patch("ma9_agent.n74.Loot.bind_map",return_value=plan):
            for stars,source,conflict in ((4,"loading_ocr",False),(None,"loading_ocr",False),
                                          (5,"schedule",False),(5,"loading_ocr",True)):
                s.car_stars,s.map_source,s.map_conflict = stars,source,conflict
                self.assertIs(s.bind_map(None),plan)
            s.car_stars,s.map_source,s.map_conflict = 5,"loading_ocr",False
            self.assertEqual(s.bind_map(None),variant)
        icons = ("flat_ramp","straight_arrow","straight_arrow")
        for idx,kinds,fresh in ((2,icons,True), (0,icons,True), (1,icons,False),
                                (1,("unknown",*icons[1:]),True), (1,icons,True)):
            ctrl = StrategyV2Controller(dict(variant,actions=[move]))
            self.assertIsNone(RetryGuard.for_controller(ctrl))
            hud = TDHudSnapshot(icon_count=3,selected_icon_idx=idx,icon_kinds=kinds)
            for p in (0,15,30,45,60,75,79):
                self.assertEqual(ctrl.step(p,p,hud).route_cmd,"none")
            expected = "swipe_left" if idx==1 and kinds==icons and fresh else "none"
            self.assertEqual(ctrl.step(80,80,hud,progress_accepted_now=fresh).route_cmd,expected)
            self.assertEqual(ctrl.step(80.5,80,hud,progress_accepted_now=fresh).route_cmd,"none")
            self.assertEqual(ctrl.step(81,81,hud).route_cmd,"none")

    def test_nanjing_finish_reserves_charge_only_for_the_last_verified_timer(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ma9_agent.n74 import nanjing_finish, progress_percent

        plan = json.loads((Path(__file__).resolve().parents[2] /
                           "data/generated/all_261_strategies_v2.json").read_bytes())["tracks"]["明珠港口"]["漫步南京路"]
        original = deepcopy(plan)
        label = "打破比赛用时纪录:01:24"
        goals = {"赢得比赛":[2,2], "跳跃:5":[6,6], "打破比赛用时纪录:01:32.500":[6,6],
                 "打破比赛用时纪录:01:31.750":[1,1], "打破比赛用时纪录:01:27.250":[2,2],
                 "打破比赛用时纪录:01:25":[2,2], "打破比赛用时纪录:01:24.500":[1,1], label:[1,2]}
        car = SimpleNamespace(car="Hyundai IONIQ 5 N", rating=2559)
        prior = dict(car=car.car, rating=car.rating, library="lib", map=["明珠港口","漫步南京路",41],
                     gained=[], variant=None)
        pct = progress_percent(goals)
        # This fork requires both historical p92 suppressions. Current catalog can differ.
        plan = deepcopy(plan)
        for key in ("sw_suppress_ranges", "blue_suppress_ranges"):
            plan["nitro_policy"][key] = [[92, 93]]
        original = deepcopy(plan)
        result = nanjing_finish(plan, car, goals, pct, prior, "lib")
        expected = deepcopy(original)
        expected["actions"][-2]["exit_nitro"] = "none"
        expected["nitro_policy"]["sw_suppress_ranges"][-1] = [92,96]
        expected["nitro_policy"]["blue_suppress_ranges"][-1] = [92,95]
        self.assertEqual(plan, original)
        self.assertEqual(result, expected)
        for changes in (dict(library="old"), dict(awaiting_scan=True), dict(gained=[label]),
                        dict(rating=2560), dict(car="Other"), dict(map=[]), dict(variant="n74_nanjing_finish_97")):
            self.assertIs(nanjing_finish(plan,car,goals,pct,dict(prior,**changes),"lib"), plan)
        for g in ({**goals,label:[2,2]}, {**goals,label:[0,2]}, {**goals,"跳跃:5":[5,6]}):
            self.assertIs(nanjing_finish(plan,car,g,progress_percent(g),prior,"lib"),plan)
        for mutate in (lambda p: p["actions"][-2].update(exit_nitro="blue"),
                       lambda p: p["actions"][-1].update(progress_gte=98),
                       lambda p: p["nitro_policy"].pop("sw_suppress_ranges"),
                       lambda p: p.update(track="Other")):
            edited = deepcopy(plan)
            mutate(edited)
            self.assertIs(nanjing_finish(edited,car,goals,pct,prior,"lib"),edited)
        s = object.__new__(Season)
        s.targets,s.override,s.record,s.ramps = set(),None,Mock(),[]
        s.level,s.current_goals,s.percent,s.ready = 13,goals,pct,car
        s.previous_run,s.track_digest = prior,"lib"
        with patch("ma9_agent.n74.Loot.bind_map",return_value=plan):
            for stars,source,conflict in ((None,"loading_ocr",False),(3,"loading_ocr",False),
                                          (4,"history",False),(4,"loading_ocr",True)):
                s.car_stars,s.map_source,s.map_conflict = stars,source,conflict
                self.assertIs(s.bind_map(None),plan)
            s.car_stars,s.map_source,s.map_conflict = 4,"loading_ocr",False
            self.assertEqual(s.bind_map(None),expected)
            self.assertEqual(s.variant,"n74_nanjing_finish_97")

    def test_natural_refuel_allows_one_more_verified_timer_after_progress(self):
        from types import SimpleNamespace
        from unittest.mock import patch, Mock

        s = object.__new__(Season)
        s.level, s.rechecked = 7, {7, 8}
        s.tap = Mock()
        with patch("ma9_agent.n74.time.time", return_value=1000):
            for gain, fuel, due, budget in [([], 1, 2200, 1400), (["a"], 2, 2200, 1400),
                                             (["a"], 1, 1000, 1400), (["a"], 1, None, 1400),
                                             (["a"], 1, 99999, 1400), (["a"], 1, 2200, 0)]:
                s.ready = SimpleNamespace(fuel=fuel)
                s.last_unit_due, s.wait_remaining = due, budget
                s.rearm_fuel_check(gain)
                self.assertEqual(s.rechecked, {7, 8})
            s.wait_remaining = 1400
            s.rearm_fuel_check(["完美氮气:3"])
            self.assertEqual(s.rechecked, {8})
            self.assertEqual(s.wait_remaining, 1400)
        s.tap.assert_not_called()

    def test_new_stage_blank_sidebar_needs_two_complete_zero_strips(self):
        from unittest.mock import Mock
        from ma9_agent.n74 import zero_strip, consistent_goals

        goals = {k: [0, n] for k, n in zip("ABCDEF", (1, 5, 8, 8, 7, 1))}

        def page(x, names):
            return [(x+297*i, k, goals[k][1]) for i, k in enumerate(names)]

        first, mid, last = page(296, "ABC"), page(274, "CDE"), page(214, "CDEF")
        proof = zero_strip([first, mid, last, last], goals)
        self.assertTrue(proof)
        for bad in ([mid, last, last], [first, mid, last], [first, mid, last, page(225, "CDEF")],
                    [first, mid[1:], last, last], [first, mid, last[1:], last],
                    [first, [mid[0], mid[2]], last, last], [first, mid, page(214, "CDED"), last]):
            self.assertIsNone(zero_strip(bad, goals))
        self.assertIsNone(zero_strip([first, mid, last, last], dict(goals, D=[1, 8])))
        self.assertIsNone(zero_strip([first, mid, last, last], dict(goals, A=[0, 3])))
        self.assertFalse(consistent_goals(12, goals, None))
        s = object.__new__(Season)
        s.level, s.percent = 12, None
        s.record = s.note = Mock()

        def assign(proofs):
            def scan():
                s.zero_proof = next(proofs)
                return goals
            s.scan_pages = scan

        for pair in ([proof, None], [None, proof], [proof, proof[:-1]]):
            assign(iter(pair))
            with self.assertRaisesRegex(RuntimeError, "条件读数"):
                s.scan()
        assign(iter([proof, proof]))
        with self.assertRaisesRegex(RuntimeError, "条件读数"):
            s.scan(goals)
        assign(iter([proof, proof]))
        self.assertEqual(s.scan(), goals)
        self.assertIsNone(s.percent)

    def test_zero_card_requires_visible_blue_badge_and_literal_zero(self):
        import numpy as np

        frame = np.zeros((720, 1280, 3), np.uint8)
        rows = [word(266, 472, "0/1"), word(266, 530, "完成比赛")]
        found = []
        conditions(rows, frame, zero_cards=found)
        self.assertFalse(found)
        frame[466:504, 271:321] = (167, 100, 2)
        for value, score in [("0/1", .68), ("30/1", .99), ("1/1", .99), ("3/1", .99)]:
            conditions([dict(rows[0], text=value, confidence=score), rows[1]], frame, zero_cards=found)
        self.assertFalse(found)
        conditions(rows, frame, zero_cards=found)
        self.assertEqual(found, [(296, "完成比赛", 1)])

    def test_panther_pairs_are_bound_to_finished_time_goals_and_measured_car(self):
        from types import SimpleNamespace
        from ma9_agent.n74 import panther_pair
        from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot

        plan = dict(schema_version=2, city="花都疾驰", track="ARC DE TRIOMPHE", event_id=597,
                    status="scouted", actions=[dict(action="swipe_left", progress_gte=7)])
        goals = {"完美氮气:3": [0, 8], "赢得比赛": [5, 5], "打破比赛用时纪录:01:16": [1, 1]}
        ready = SimpleNamespace(car="Ares Panther", rating=3183)
        self.assertTrue(panther_pair(plan, 7, ready, goals, 43))
        for bad in (dict(event_id=598), dict(city="A"), dict(track="B")):
            self.assertFalse(panther_pair(dict(plan, **bad), 7, ready, goals, 43))
        for level, car, rating, pct in [(8, ready.car, 3183, 43), (7, "Other", 3183, 43),
                                         (7, ready.car, 3182, 43), (7, ready.car, 3183, None),
                                         (7, ready.car, 3183, 44)]:
            self.assertFalse(panther_pair(plan, level, SimpleNamespace(car=car, rating=rating), goals, pct))
        goals["赢得比赛"] = [4, 5]
        self.assertFalse(panther_pair(plan, 7, ready, goals, 36))
        original = deepcopy(plan)
        variant = local_plan(plan, {"perfect"}, [], paired=True)
        self.assertEqual(original, plan)
        self.assertIn(plan["actions"][0], variant["actions"])
        self.assertFalse(variant["nitro_policy"]["auto_perfect_blue"])
        self.assertGreaterEqual(sum(a["action"] == "nitro_pair" for a in variant["actions"]), 6)
        # The early cyan band cannot preempt the scheduled second input.
        ctrl = StrategyV2Controller(variant)
        hud = TDHudSnapshot(nitro_fill=.8, in_perfect_blue_zone=True)
        self.assertEqual(ctrl.step(8, 9, hud).nitro_cmd, "tap_1")
        for t in (8.30, 8.4, 8.65, 8.78):
            self.assertEqual(ctrl.step(t, 9, hud).nitro_cmd, "none")
        self.assertEqual(ctrl.step(8.82, 10, hud).nitro_cmd, "tap_1")
        self.assertEqual(ctrl.step(9.3, 11, hud).nitro_cmd, "none")

    def test_icy_fork_requires_measured_car_unfinished_timer_and_unmodified_route(self):
        from types import SimpleNamespace
        from ma9_agent.n74 import timed_fork, progress_percent

        library = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        plan = json.loads(library.read_bytes())["tracks"]["冰火岛"]["SLIPPERY WHEN ICY"]
        original = deepcopy(plan)
        goals = {"完成比赛": [1, 1], "赢得比赛": [5, 5], "完美驾驶:3": [7, 8],
                 "打破比赛用时纪录:01:23.500": [5, 8], "打破比赛用时纪录:01:22.750": [3, 7],
                 "打破比赛用时纪录:01:22": [1, 1]}
        ready = SimpleNamespace(car="Rimac Concept S", rating=3928)
        pct = progress_percent(goals)
        variant, name = timed_fork(plan, 8, ready, goals, pct)
        self.assertEqual(name, "n74_icy_left_29")
        self.assertEqual(plan, original)
        changed = [(a, b) for a, b in zip(plan["actions"], variant["actions"]) if a != b]
        self.assertEqual(len(changed), 1)
        a, b = changed[0]
        self.assertEqual(b, dict(a, id="n74_icy_left_29", not_after=31))
        for bad in (dict(plan, event_id=521), dict(plan, city="A"), dict(plan, track="B"),
                    dict(plan, actions=[]), dict(plan, actions=[a, a])):
            self.assertIs(timed_fork(bad, 8, ready, goals, pct)[0], bad)
        for car, rating, p in [("Other", 3928, pct), (ready.car, 3927, pct),
                               (ready.car, 3928, None), (ready.car, 3928, pct + 1)]:
            self.assertIs(timed_fork(plan, 8, SimpleNamespace(car=car, rating=rating), goals, p)[0], plan)
        for k in goals:
            if k.startswith("打破比赛用时纪录:"):
                goals[k][0] = goals[k][1]
        self.assertIs(timed_fork(plan, 8, ready, goals, progress_percent(goals))[0], plan)

    def test_stadium_pairs_wait_for_all_accessible_timers_and_measured_stars(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ma9_agent.n74 import panther_pair, progress_percent
        plan = json.loads((Path(__file__).resolve().parents[2] /
                           "data/generated/all_261_strategies_v2.json").read_bytes())["tracks"]["雄鹰之城"]["STADIUM LAP"]
        original = deepcopy(plan)
        car = SimpleNamespace(car="Ares Panther",rating=3183)
        prefix = "打破比赛用时纪录:"
        locked = {"01:02.250":(4,3), "01:01":(4,1), "00:59.750":(5,4), "00:59":(5,1)}
        goals = {"赢得比赛":[2,2], "完美氮气:2":[0,6], prefix+"01:04.750":[6,6], prefix+"01:03.750":[2,2],
                 **{prefix+k:[0,b] for k,(_,b) in locked.items()}}
        requirements = {prefix+k:a for k,(a,_) in locked.items()}
        def matches(*,g=goals,ready=car,route=plan,req=requirements,stars=3):
            return panther_pair(route,17,ready,g,progress_percent(g),requirements=req,stars=stars)
        self.assertTrue(matches())
        for stars in (None,2,4,5,6):
            self.assertFalse(matches(stars=stars))
        for key in requirements:
            self.assertFalse(matches(req={k:v for k,v in requirements.items() if k!=key}))
        self.assertFalse(matches(route=dict(plan,event_id=597)))
        self.assertFalse(matches(ready=SimpleNamespace(car=car.car,rating=3184)))
        for key,value in (("赢得比赛",[1,2]), ("完美氮气:2",[6,6]), (prefix+"01:04.750",[5,6]),
                          (prefix+"01:03.750",[1,2]), (prefix+"01:01",[0,2])):
            self.assertFalse(matches(g={**goals,key:value}))
        s = object.__new__(Season)
        s.targets,s.override,s.record,s.ramps = {"perfect"},None,Mock(),[]
        s.level,s.current_goals,s.percent,s.ready = 17,goals,progress_percent(goals),car
        s.required_stars,s.car_stars = requirements,3
        s.map_source,s.map_conflict = "loading_ocr",False
        with patch("ma9_agent.n74.Loot.bind_map",return_value=plan):
            variant = s.bind_map(None)
            self.assertEqual(s.variant,"n74_perfect_pair")
            self.assertEqual(plan,original)
            def turns(q):
                return [e for e in q["actions"] if e["action"].startswith("swipe_")]
            self.assertEqual(turns(variant),turns(original))
            pairs = [a for a in variant["actions"] if a["action"]=="nitro_pair"]
            self.assertEqual([a["progress_gte"] for a in pairs],[15,28,38,61,69,95])
            self.assertTrue(all(a["pair_delay_ms"]==785 for a in pairs))
            s.map_conflict=True
            self.assertFalse(any(a["action"]=="nitro_pair" for a in s.bind_map(None)["actions"]))

    def test_fenyr_uses_the_measured_icy_choice_only_after_its_two_wins(self):
        from types import SimpleNamespace
        from ma9_agent.n74 import timed_fork, progress_percent
        library = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        plan = json.loads(library.read_bytes())["tracks"]["冰火岛"]["SLIPPERY WHEN ICY"]
        original = deepcopy(plan)
        ready = SimpleNamespace(car="W Motors Fenyr Supersport",rating=4479)
        prefix = "打破比赛用时纪录:"
        goals = {"赢得比赛":[2,2],"累计桶滚:2":[0,6],prefix+"01:26.750":[2,6],
                 prefix+"01:25.250":[1,1],prefix+"01:24.250":[1,2],
                 prefix+"01:23.250":[1,2],prefix+"01:22":[1,3]}
        pct = progress_percent(goals)
        variant, name = timed_fork(plan,15,ready,goals,pct)
        self.assertEqual(name,"n74_fenyr_left_31")
        self.assertEqual(plan,original)
        expected = deepcopy(plan)
        action = next(a for a in expected["actions"] if a["id"]=="mp_05_swipe_left_p29")
        action.update(id=name, progress_gte=31, not_after=31)
        expected["actions"].sort(key=lambda a:a["progress_gte"])
        self.assertEqual(variant,expected)
        edited = deepcopy(plan)
        next(a for a in edited["actions"] if a["id"]=="mp_06_drift_p29")["max_duration_ms"] = 2000
        self.assertIs(timed_fork(edited,15,ready,goals,pct)[0],edited)
        for bad in (dict(goals,赢得比赛=[1,2]), dict(goals,赢得比赛=[2,3]),
                    {k:v for k,v in goals.items() if not k.startswith("累计")},
                    {k:([v[1],v[1]] if k.startswith(prefix) else v) for k,v in goals.items()}):
            self.assertIs(timed_fork(plan,15,ready,bad,progress_percent(bad))[0],plan)
        for other in (SimpleNamespace(car=ready.car,rating=4478),SimpleNamespace(car="Rimac Concept S",rating=3928)):
            self.assertIs(timed_fork(plan,15,other,goals,pct)[0],plan)
        self.assertIs(timed_fork(plan,15,ready,goals,pct+1)[0],plan)

    def test_leaps_right_preserves_yellow_nitro_and_requires_fresh_five_star_car_and_live_fork(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ma9_agent.n74 import timed_fork, progress_percent
        from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
        from ma9_agent.td_route_retry import RetryGuard

        library = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        plan = json.loads(library.read_bytes())["tracks"]["摩登城市"]["LEAPS & BOUNDS"]
        original = deepcopy(plan)
        car = SimpleNamespace(car="Faraday Future FFZERO1",rating=3780)
        times = {"01:26.250":6, "01:25.750":2, "01:25":1, "01:24.250":3, "01:23.500":1, "01:23":4}
        goals = {"赢得比赛":[2,2], "累计桶滚:3":[0,6],
                 **{"打破比赛用时纪录:"+t:[0,n] for t,n in times.items()}}
        pct = progress_percent(goals)
        # The archived fork is defined for a yellow tap. A blue route must stay intact.
        tap = next(a for a in plan["actions"] if a["id"] == "mp_05_tap_nitro_p26")
        if tap["action"] != "nitro_yellow":
            self.assertIs(timed_fork(plan,19,car,goals,pct)[0], plan)
        tap.update(action="nitro_yellow")
        tap.pop("blue_fallback_ms", None)
        original = deepcopy(plan)
        variant, name = timed_fork(plan,19,car,goals,pct)
        self.assertEqual(name,"n74_leaps_right_27")
        self.assertEqual(plan,original)
        expected = deepcopy(plan)
        action = next(a for a in expected["actions"] if a["id"]=="mp_06_swipe_right_p26")
        action.update(id=name, progress_gte=27, not_after=27)
        self.assertEqual(variant,expected)
        changed = deepcopy(plan)
        next(a for a in changed["actions"] if a["id"]=="mp_05_tap_nitro_p26")["action"] = "nitro_orange"
        for bad in (changed, dict(plan,event_id=336), dict(plan,track="OTHER")):
            self.assertIs(timed_fork(bad,19,car,goals,pct)[0],bad)
        for bad in (dict(goals,赢得比赛=[1,2]),dict(goals,赢得比赛=[2,3]),
                    {k:[b,b] for k,(a,b) in goals.items()}):
            self.assertIs(timed_fork(plan,19,car,bad,progress_percent(bad))[0],plan)
        s = object.__new__(Season)
        s.targets,s.override,s.record,s.ramps = set(),None,Mock(),[]
        s.level,s.current_goals,s.percent,s.ready = 19,goals,pct,car
        with patch("ma9_agent.n74.Loot.bind_map",return_value=plan):
            for stars,source,conflict in ((None,"loading_ocr",False),(4,"loading_ocr",False),
                                          (5,"history",False),(5,"loading_ocr",True)):
                s.car_stars, s.map_source, s.map_conflict = stars,source,conflict
                self.assertIs(s.bind_map(None),plan)
            s.car_stars,s.map_source,s.map_conflict = 5,"loading_ocr",False
            self.assertEqual(s.bind_map(None),variant)

        icons = ("nitro_bottle","straight_arrow","flat_ramp")
        center = TDHudSnapshot(icon_count=3,selected_icon_idx=1,icon_kinds=icons)
        self.assertNotIn(name,RetryGuard.for_controller(StrategyV2Controller(variant)).ordinary)
        for origin,choices in ((1,icons), (0,icons), (2,icons), (1,icons[::-1])):
            ctrl = StrategyV2Controller(dict(variant,actions=[action]))
            self.assertIsNone(RetryGuard.for_controller(ctrl))
            for p in (0,10,20,26):
                self.assertEqual(ctrl.step(p,p,center).route_cmd,"none")
            hud = TDHudSnapshot(icon_count=3,selected_icon_idx=origin,icon_kinds=choices)
            expected_cmd = "swipe_right" if origin == 1 and choices == icons else "none"
            self.assertEqual(ctrl.step(27,27,hud).route_cmd,expected_cmd)
            self.assertEqual(ctrl.step(27.5,27,hud).route_cmd,"none")
            self.assertEqual(ctrl.step(28,28,center).route_cmd,"none")

    def test_leaps_finish_needs_a_verified_miss_and_does_not_lose_orange_waiting_for_icons(self):
        from ma9_agent.n74 import leaps_finish
        from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
        from ma9_agent.td_route_retry import RetryGuard
        library = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        plan = json.loads(library.read_bytes())["tracks"]["摩登城市"]["LEAPS & BOUNDS"]
        old = deepcopy(plan)
        prior = dict(car="Faraday Future FFZERO1", rating=3780, map=["摩登城市","LEAPS & BOUNDS",335],
                     variant="n74_leaps_right_27", library="live", gained=[])
        for changes in (dict(library="old"),dict(rating=3781),dict(car="Other"),dict(map=[]),
                        dict(variant=None),dict(gained=["赢得比赛"]),dict(awaiting_scan=True)):
            self.assertIs(leaps_finish(plan,dict(prior,**changes),"live"),plan)
        for idx,key,value in ((-3,"post_delay_ms",90),(-3,"max_duration_ms",1600),
                              (-2,"post_delay_ms",218),(-2,"once",False),(-2,"not_after",93)):
            changed = deepcopy(plan)
            changed["actions"][idx][key] = value
            self.assertIs(leaps_finish(changed,prior,"live"),changed)
        variant = leaps_finish(plan,prior,"live")
        self.assertEqual(plan,old)
        self.assertEqual(variant,leaps_finish(plan,dict(prior,variant="n74_leaps_27_89",gained=["用时"]),"live"))
        drift,turn = variant["actions"][-3:-1]
        self.assertEqual(drift,dict(plan["actions"][-3],post_delay_ms=470))
        self.assertNotIn("post_delay_ms",turn)
        self.assertEqual((turn["id"],turn["progress_gte"],turn["not_after"]),("n74_leaps_left_89",89,89))
        ctrl = StrategyV2Controller(dict(variant,actions=[drift,turn]))
        self.assertIsNone(RetryGuard.for_controller(ctrl))
        first = TDHudSnapshot(icon_count=2,selected_icon_idx=0,icon_kinds=("straight_arrow","nitro_bottle"))
        second = TDHudSnapshot(icon_count=2,selected_icon_idx=1,icon_kinds=("flat_ramp","straight_arrow"))
        for p in (0,15,30,45,60,75,86):
            ctrl.step(p,p,TDHudSnapshot())
        self.assertEqual(ctrl.step(87,87,first).drift_cmd,"hold")
        self.assertEqual(ctrl.step(88.51,88,first).drift_cmd,"release")
        self.assertEqual(ctrl.step(88.77,89,first).route_cmd,"none")
        exit_cmd = ctrl.step(88.99,89,first)
        self.assertEqual((exit_cmd.nitro_cmd,exit_cmd.route_cmd),("double_tap","none"))
        self.assertEqual(ctrl.step(89.45,89,TDHudSnapshot()).route_cmd,"none")
        self.assertEqual(ctrl.step(89.75,89,second).route_cmd,"swipe_left")
        self.assertEqual(ctrl.step(90,89,second).route_cmd,"none")
        self.assertEqual(ctrl.step(90.5,90,second).route_cmd,"none")

    def test_long_run_turn_moves_only_an_identified_right_swipe_and_never_changes_drift(self):
        from types import SimpleNamespace
        from ma9_agent.n74 import timed_fork, progress_percent
        from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot

        library = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        plan = json.loads(library.read_bytes())["tracks"]["沙漠高速"]["LONG RUN"]
        original = deepcopy(plan)
        goals = {"完成比赛": [1, 1], "赢得比赛": [5, 5], "漂移米数:588": [0, 8],
                 "打破比赛用时纪录:01:30": [4, 8], "打破比赛用时纪录:01:27": [0, 7],
                 "打破比赛用时纪录:01:25.500": [0, 1]}
        ready = SimpleNamespace(car="Bugatti Mistral", rating=4421)
        pct = progress_percent(goals)
        variant, name = timed_fork(plan, 10, ready, goals, pct)
        self.assertEqual(name, "n74_long_right_59")
        self.assertEqual(plan, original)
        expected = deepcopy(plan)
        action = next(a for a in expected["actions"] if a["id"] == "mp_16_swipe_right_p62")
        action.update(id=name, progress_gte=59, not_after=60)
        self.assertEqual(variant, expected)
        for level, score, p in ((8, 4421, pct), (11, 4421, pct), (10, 4422, pct), (10, 4421, None)):
            car = SimpleNamespace(car=ready.car, rating=score)
            self.assertIs(timed_fork(plan, level, car, goals, p)[0], plan)

        kinds = ("nitro_bottle", "straight_arrow", "nitro_bottle")
        ctrl = StrategyV2Controller(dict(variant, actions=[action]))
        for p in (0, 15, 30, 45, 58):
            ctrl.step(p, p, TDHudSnapshot())
        t = 59
        for idx, icons, live in [(0, kinds, True), (1, kinds, False), (1, (), True),
                                 (1, ("flat_ramp", *kinds[1:]), True)]:
            hud = TDHudSnapshot(icon_count=3, selected_icon_idx=idx, icon_kinds=icons, hud_alive=live)
            self.assertEqual(ctrl.step(t, 59, hud).route_cmd, "none")
            t += .1
        center = TDHudSnapshot(icon_count=3, selected_icon_idx=1, icon_kinds=kinds)
        self.assertEqual(ctrl.step(t, 59, center).route_cmd, "swipe_right")
        for t in (59.8, 60, 60.4, 61, 62):
            self.assertEqual(ctrl.step(t, int(t), center).route_cmd, "none")

    def test_icy_fork_waits_for_three_matching_choices_and_swipes_once(self):
        from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot

        kinds = ("flat_ramp", "straight_arrow", "nitro_bottle")
        plan = dict(schema_version=2, city="冰火岛", track="SLIPPERY WHEN ICY", event_id=520,
                    nitro_policy=dict(auto_sw=False, auto_perfect_blue=False, sw_suppress_ranges=[]),
                    status="scouted", actions=[dict(action="swipe_left", progress_gte=29,
                                                     id="n74_icy_left_29", not_after=31)])

        def approach():
            ctrl = StrategyV2Controller(plan)
            for p in (0, 10, 20, 28, 29):
                self.assertEqual(ctrl.step(p, p, TDHudSnapshot()).route_cmd, "none")
            return ctrl

        middle = TDHudSnapshot(icon_count=3, selected_icon_idx=1, icon_kinds=kinds)
        ctrl = approach()
        self.assertEqual(ctrl.step(29.2, 29, middle, progress_accepted_now=False).route_cmd, "none")
        for i, icons in ((1, ()), (1, kinds[::-1]), (2, kinds)):
            hud = TDHudSnapshot(icon_count=3, selected_icon_idx=i, icon_kinds=icons)
            self.assertEqual(ctrl.step(29.4, 29, hud).route_cmd, "none")
        self.assertEqual(ctrl.step(30, 30, middle).route_cmd, "swipe_left")
        for t in (30.4, 30.7, 31, 31.4, 32):
            self.assertEqual(ctrl.step(t, int(t), middle).route_cmd, "none")
        self.assertEqual(approach().step(32, 32, middle).route_cmd, "none")
        left = TDHudSnapshot(icon_count=3, selected_icon_idx=0, icon_kinds=kinds)
        self.assertEqual(approach().step(30, 30, left).route_cmd, "none")

    def test_clipped_trade_needs_last_verified_red_icon_and_no_other_warning(self):
        import numpy as np
        from ma9_agent.n74 import clipped_trade_exit

        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[550:570, 232:252] = (68, 24, 248)
        stamp = frame[550:570, 232:252].copy()
        stamps = [(242, "40", stamp)]
        price = dict(text="£4", box=[232, 549, 28, 21], confidence=.392)
        rows = [word(212, 525, "交易价"), price]
        self.assertTrue(clipped_trade_exit(frame, rows, stamps))
        for bad in ([], [(242, "50", stamp)], [(242, "4", stamp)], [(275, "40", stamp)]):
            self.assertFalse(clipped_trade_exit(frame, rows, bad))
        for label in ("支付", "购买", "取消", "继续", "£", "其他设备", "人民币10元", "充值", "广告"):
            self.assertFalse(clipped_trade_exit(frame, rows + [word(400, 420, label)], stamps))
        for change in (dict(confidence=.9), dict(text="£40"), dict(text="¥4"), dict(box=[232, 489, 28, 21])):
            self.assertFalse(clipped_trade_exit(frame, [rows[0], dict(price, **change)], stamps))
        frame[560, 240] = 0
        self.assertFalse(clipped_trade_exit(frame, rows, stamps))

    def test_departing_prize_rechecks_without_input_and_requires_same_stage(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        s = object.__new__(Season)
        s.frame, s.rows, s.text = None, [], "交易价£4"
        s.args, s.hunt = SimpleNamespace(evidence=False), True
        s.level, s.settling = 5, True
        s.tap, s.save, s.record, s.stable = Mock(), Mock(), Mock(), Mock()
        s.title74 = Mock(return_value=True)
        s.read = Mock(side_effect=lambda _: setattr(s, "text", "俱乐部奖励单人奖励"))
        s.stage = Mock(return_value=4)
        with patch("ma9_agent.n74.clipped_trade_exit", return_value=True):
            s.exit_stamps = [object()]
            with self.assertRaisesRegex(RuntimeError, "阶段与目标不符"):
                s.recheck_receipt()
            self.assertIsNone(s.exit_stamps)
            s.stage.return_value = 5
            s.exit_stamps = [object()]
            s.recheck_receipt()
            self.assertTrue(s.settling)
            self.assertEqual(s.count, 0)
            self.assertEqual(s.stable.call_count, 2)
            s.read.side_effect = lambda _: setattr(s, "text", "购买")
            s.exit_stamps = [object()]
            with patch("ma9_agent.n74.guard_reason", return_value="购买"):
                with self.assertRaisesRegex(RuntimeError, "unsafe settlement"):
                    s.recheck_receipt()
        s.tap.assert_not_called()

    def test_clipped_club_tab_requires_exact_crop_and_preserves_original_words(self):
        from unittest.mock import Mock, patch
        from ma9_agent.daily_events import DailyEvents

        s = object.__new__(Season)
        s.rows = [word(183, 80, "HYUNDAI"), word(212, 110, "N VISION 74"), word(813, 173, "乐部奖励"),
                  word(1062, 173, "单人奖励"), word(511, 376, "支付")]
        s.text = "单人奖励乐部奖励继续支付"
        s.ctx, s.frame, s.reader = None, None, Mock()
        old = list(s.rows)
        with patch.object(DailyEvents, "read", return_value=s.text):
            s.reader.read.return_value = [word(795, 173, "乐部奖励")]
            s.read()
            self.assertFalse(s.hub())
            s.reader.read.return_value = [word(795, 173, "俱乐部奖励")]
            s.read()
        self.assertTrue(s.hub())
        self.assertEqual(s.rows[:-1], old)
        self.assertIn("支付", s.text)

    def test_missing_whole_club_tab_needs_adjacent_title_and_exact_separate_read(self):
        from unittest.mock import Mock, patch
        from ma9_agent.daily_events import DailyEvents

        s = object.__new__(Season)
        s.ctx, s.frame, s.reader, s.tap = None, None, Mock(), Mock()
        label = word(795, 173, "俱乐部奖励")
        base = [word(183, 80, "HYUNDAI"), word(212, 110, "N VISION 74")]
        with patch.object(DailyEvents, "read", return_value="单人奖励继续"):
            s.text, s.rows = "单人奖励继续", base + [word(710, 173, "单人奖励")]
            s.read()
            s.reader.read.assert_not_called()
            s.rows = base + [word(1062, 173, "单人奖励")]
            for part in ("俱乐部奖", "奖励", ""):
                s.reader.read.return_value = [dict(label, text=part)]
                s.read()
                self.assertFalse(s.hub())
            s.reader.read.return_value = [label, word(910, 173, "购买")]
            with self.assertRaisesRegex(RuntimeError, "购买"):
                s.read()
            s.reader.read.return_value = [label]
            s.read()
            self.assertTrue(s.hub())
            s.reader.read.assert_called_with(None, None, (765,158,151,56))
        s.tap.assert_not_called()

    def clipped_return(self, club="俱乐部奖", go="继续"):
        import numpy as np
        from unittest.mock import Mock, patch

        s = object.__new__(Season)
        s.frame = np.zeros((720, 1280, 3), np.uint8)
        s.frame[165:205, 775:904] = (60, 50, 19)
        s.frame[627:700, 981:1241] = (23, 220, 170)
        s.rows = [word(183, 80, "HYUNDAI"), word(212, 110, "N VISION 74"), word(805, 173, club),
                  word(1062, 173, "单人奖励"), word(1080, 650, go)]
        s.text = "".join(r["text"] for r in s.rows)
        s.ctx, s.directory, s.n, s.race_time = None, Path("."), 77, "01:23.484"
        s.reader, s.check, s.tap, s.record = Mock(), Mock(), Mock(), Mock()
        s.count, s.settling = 5, True
        s.reader.read.side_effect = lambda _, frame, box: [
            word(box[2]//2-30, box[3]//2-12, "俱乐部奖励" if go=="继续" else "继续")]
        for name, value in (("read_balances", (400, 300)), ("screen.tickets", 0), ("guard_reason", None)):
            mock = patch("ma9_agent.n74."+name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        self.addCleanup(s.tap.assert_not_called)
        return s

    def test_clipped_return_only_counts_after_both_crops_without_rewriting_input(self):
        for club, go in (("俱乐部奖", "继续"), ("俱乐部奖励", "继")):
            s = self.clipped_return(club, go)
            rows, text = deepcopy(s.rows), s.text
            self.assertFalse(s.hub())
            self.assertEqual(s.count, 6)
            self.assertEqual([c.args[2][2] for c in s.reader.read.call_args_list],
                             [258, 387] if go == "继续" else [252, 378])
            s.n += 1
            self.assertTrue(s.hub())
            self.assertEqual(s.check.call_count, 4)
            self.assertEqual((s.rows, s.text), (rows, text))
            s.settling = False
            self.assertFalse(s.hub())
            self.assertEqual(s.reader.read.call_count, 4)

    def test_clipped_return_resets_for_weak_wrong_or_unsafe_crops(self):
        s = self.clipped_return()
        first = word(95, 29, "俱乐部奖励")
        second = word(150, 52, "俱乐部奖励")
        for extra in ([], [dict(second, confidence=.91)], [dict(second, text="乐部奖励")],
                      [dict(second, box=[0, 0, 32, 23])], [second, second]):
            s.count = 6
            s.reader.read.side_effect = [[first], extra]
            self.assertFalse(s.hub())
            self.assertEqual(s.count, 0)
        s.reader.read.side_effect = [[first], [second, dict(second, text="支付", confidence=.1)]]
        with self.assertRaisesRegex(RuntimeError, "unsafe settlement"):
            s.hub()
        s.check.side_effect = RuntimeError("stop")
        with self.assertRaisesRegex(RuntimeError, "stop"):
            s.hub()

    def test_clipped_return_vetoes_missing_anchors_and_prompts_before_retry(self):
        from unittest.mock import patch

        s = self.clipped_return()
        rows, text = s.rows, s.text
        for phrase in ("红币", "额外图纸", "隐私协议", "确认", "购买", "￥", "不再提示"):
            s.text, s.rows = text + phrase, rows + [dict(word(434, 212, phrase), confidence=.1)]
            self.assertFalse(s.hub())
        s.text, s.rows = text, rows
        for name, value in (("read_balances", None), ("screen.tickets", None), ("guard_reason", "消费弹窗")):
            with patch("ma9_agent.n74."+name, return_value=value):
                self.assertFalse(s.hub())
        s.rows = rows[:-1] + [word(1080, 650, "继")]
        self.assertFalse(s.hub())
        s.rows, s.race_time = rows, None
        self.assertFalse(s.hub())
        s.race_time = "01:23.484"
        s.frame[627:700] = 255
        self.assertFalse(s.hub())
        s.reader.read.assert_not_called()

    def test_missing_leading_digit_needs_two_matching_full_crops_and_percentage(self):
        from unittest.mock import Mock
        import numpy as np

        s = object.__new__(Season)
        s.safe = lambda: None
        s.reader, s.ctx = Mock(), None
        s.frame = np.zeros((720, 1280, 3), np.uint8)
        s.text = "章节4"
        s.rows = [
            word(196, 78, "HYUNDAI"),
            word(194, 107, "N VISI0N 74"),
            word(225, 149, "71/428条件"),
            word(66, 124, "39.95%"),
        ]
        correct = [word(209, 148, "171/428条件")]
        wrong = [word(209, 148, "271/428条件")]
        for crops in ([correct, []], [correct, wrong], [wrong, wrong]):
            s.reader.read.side_effect = crops
            with self.assertRaises(RuntimeError):
                s.overview()
        s.reader.read.side_effect = [correct, correct]
        self.assertEqual(s.overview(), [171, 428])
        s.rows[2]["text"] = "72/428条件"
        s.reader.read.side_effect = [correct, correct]
        with self.assertRaises(RuntimeError):
            s.overview()

    def test_overlapping_counter_digit_requires_independent_percent(self):
        s = object.__new__(Season)
        s.safe = lambda: None
        s.text = "章节1"
        s.rows = [
            word(196, 78, "HYUNDAI"),
            word(194, 107, "N VISI0N 74"),
            word(222, 149, "1"),
            word(225, 149, "161/428条件"),
            word(66, 124, "37.62%"),
        ]
        self.assertEqual(s.overview(), [161, 428])
        s.rows[2]["box"][1] += 1
        self.assertEqual(s.overview(), [161, 428])
        s.rows[-1]["text"] = "37.86%"
        with self.assertRaises(RuntimeError):
            s.overview()
        s.rows.pop()
        with self.assertRaises(RuntimeError):
            s.overview()

    def test_levels(self):
        path = []
        p = 2
        while p:
            path.append(p)
            p = next_level(p)
        self.assertEqual(path, [i for i in range(1, 21) if i not in (1, 6, 11, 16)])
        for i in (True, None, 1, 6, 11, 16, 21, -1, "2"):
            self.assertFalse(valid(i))

    def test_completed_badge_is_independent_of_card_counts(self):
        import cv2
        import numpy as np
        from ma9_agent.n74 import completed_sidebar, consistent_goals

        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertFalse(completed_sidebar(frame))
        cv2.circle(frame, (87, 648), 11, (18, 250, 194), -1)
        self.assertTrue(completed_sidebar(frame))
        self.assertFalse(completed_sidebar(np.roll(frame, 12, axis=1)))
        goals = {str(i): [5, 5] for i in range(6)}
        self.assertTrue(consistent_goals(3, goals, 100))
        goals["3"] = [4, 5]
        self.assertFalse(consistent_goals(3, goals, 100))

    def test_cards(self):
        self.assertEqual(
            stage_cards([word(320, 225, "阶段1"), word(972, 225, "阶段2"), word(520, 314, "阶段3")]),
            {1: 320, 2: 972},
        )

    def test_progress(self):
        rows = [
            word(268, 470, "√1/1"),
            word(260, 530, "完成比赛"),
            word(564, 470, "31/5"),
            word(468, 530, "打破比赛用时纪录："),
            word(610, 529, "01:28秒"),
        ]
        self.assertEqual(conditions(rows), {"完成比赛": [1, 1], "打破比赛用时纪录:01:28": [1, 5]})
        self.assertFalse(pending({"赢得比赛": [2, 2], "累计桶滚:2": [0, 7], "获取氮气瓶": [1, 5]}))

    def test_whole_seconds_below_one_minute_require_the_unit_and_stay_distinct(self):
        prefix = "打破比赛用时纪录:"
        rows = [word(720,469,":0/4"),word(628,530,prefix),word(785,532,"00:59.750"),
                word(1072,469,":0/1"),word(1005,530,prefix+"59秒")]
        self.assertEqual(conditions(rows), {prefix+"00:59.750":[0,4],prefix+"00:59":[0,1]})
        for text in ("59","59.7","60秒","00秒","9秒","59利","00:59.7","59秒购买"):
            self.assertFalse(conditions([rows[-2],dict(rows[-1],text=prefix+text)]))
        self.assertFalse(conditions([rows[-2],dict(rows[-1],confidence=.85)]))
        self.assertEqual(conditions([rows[-2],dict(rows[-1],text=prefix+"01:01秒")]),
                         {prefix+"01:01":[0,1]})

    def test_tick_cannot_turn_an_arbitrary_bad_fraction_into_a_completion(self):
        from unittest.mock import patch

        label = "打破比赛用时纪录:01:06.250"
        with patch("ma9_agent.n74.screen.match") as tick:
            for value in ("11/1", "12/2", "17/7"):
                rows = [word(478, 472, value), word(416, 530, label)]
                tick.return_value = None
                self.assertFalse(conditions(rows, object(), Path(".")))
                tick.return_value = (477, 486)
                n = int(value[-1])
                self.assertEqual(conditions(rows, object(), Path(".")), {label:[n,n]})
            for value in ("12/3", "11/2", "16/5", "112/2", "X12/2"):
                self.assertFalse(conditions([word(478,472,value), rows[1]], object(), Path(".")))
            self.assertEqual(conditions([word(478,472,"12/15"), rows[1]], object(), Path(".")),
                             {label:[12,15]})

    def test_empty_and_clipped_page_rechecks_have_no_input_and_require_same_stage_and_wallet(self):
        from unittest.mock import Mock

        s = object.__new__(Season)
        s.level, s.n, s.frame, s.directory = 14, 146, None, Path(".")
        s.required_stars = {}
        s.save, s.record, s.swipe, s.tap = Mock(), Mock(), Mock(), Mock()
        label = "打破比赛用时纪录:01:06.250"
        goals = {label:[2,2]}
        partial = [word(478,472,"√2/2"), word(416,530,label), word(1177,472,"√3/3")]
        clear = partial + [word(840,472,"'2/2"),word(740,532,"打破比赛用时纪录:01:04秒")]
        s.stable, s.stage = Mock(return_value=(50,1000)), Mock(return_value=14)
        s.read = Mock(side_effect=lambda _: setattr(s,"rows",clear))
        for s.rows in ([], partial):
            result, zeros, end = s.read_card_page(goals, 2)
            self.assertEqual(result, {**goals,"打破比赛用时纪录:01:04":[2,2]})
            self.assertEqual(zeros, [])
            self.assertFalse(end)
        s.rows = partial
        s.read = Mock()
        self.assertFalse(s.read_card_page(goals, 2)[-1])
        self.assertEqual(s.read.call_count, 2)
        s.rows = partial[:-1]
        self.assertTrue(s.read_card_page(goals, 2)[-1])
        s.rows = [word(478,472,"1/2"), word(416,530,label)]
        with self.assertRaisesRegex(RuntimeError, "条件进度未识别"):
            s.read_card_page(goals, 2)
        self.assertEqual(goals, {label:[2,2]})
        s.rows = []
        with self.assertRaisesRegex(RuntimeError, "条件进度未识别"):
            s.read_card_page(goals, 2)
        s.stage.return_value = 13
        with self.assertRaisesRegex(RuntimeError, "stage mismatch"):
            s.read_card_page(goals, 2)
        s.stable.side_effect = [(50,1000),(49,1000)]
        with self.assertRaisesRegex(RuntimeError, "余额变化"):
            s.read_card_page(goals, 2)
        s.stable.side_effect = [(50,1000), RuntimeError("蓝币")]
        with self.assertRaisesRegex(RuntimeError, "蓝币"):
            s.read_card_page(goals, 2)
        s.tap.assert_not_called()
        s.swipe.assert_not_called()

    def test_glued_tick_and_seven_need_matching_digits_and_visual_tick(self):
        from unittest.mock import patch

        label = "打破比赛用时纪录:01:17.250"
        with patch("ma9_agent.n74.screen.match") as tick:
            for counter in ("1717", "√717", "/717", "717"):
                rows = [word(787, 472, counter), word(698, 530, label)]
                tick.return_value = None
                self.assertFalse(conditions(rows, object(), Path(".")))
                tick.return_value = (783, 486)
                self.assertEqual(conditions(rows, object(), Path(".")), {label: [7, 7]})
            for counter in ("1718", "1/717", "17", "1.717"):
                self.assertFalse(conditions([word(787, 472, counter), rows[1]], object(), Path(".")))

    def test_stunts(self):
        goals = {"打破比赛用时纪录:01:30": [1, 2], "累计漂移:500": [1, 3], "水平螺旋": [0, 1]}
        self.assertFalse(special_targets(goals, 33))
        goals["打破比赛用时纪录:01:30"] = [2, 2]
        self.assertFalse(special_targets(goals, 55))
        self.assertEqual(special_targets(goals, 50), {"spin", "drift"})
        self.assertFalse(special_targets({"赢得比赛": [0, 1], "累计漂移": [1, 1]}, 50))

    def test_copy(self):
        rows = [
            dict(accepted=p, icons=[dict(kind="flat_ramp", selected=True)]) for p in (36, 37, 37, 38, 39)
        ]
        self.assertEqual(ramp_ends(rows), [39])
        path = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
        source = json.loads(path.read_bytes())["tracks"]["樱花港"]["BUDDING START"]
        old = deepcopy(source)
        self.assertIs(local_plan(source, set(), [39]), source)
        copy = local_plan(source, {"spin", "drift"}, [39])
        self.assertIn("n74_spin_39", [a["id"] for a in copy["actions"]])
        self.assertEqual(source, old)

    def test_other_event_cannot_continue(self):
        s = object.__new__(Season)
        s.rows = [word(158, 99, "ASpARK"), word(156, 125, "OWL SP600")]
        s.text = "俱乐部奖励单人奖励继续"
        self.assertFalse(s.hub())
        s.rows = [word(158, 99, "HYUNDAI"), word(156, 125, "N VISI0N 74")]
        self.assertTrue(s.hub())
        s.settling = True
        s.count = 0
        for _ in range(6):
            self.assertFalse(s.hub())
        self.assertTrue(s.hub())

    def test_reward_cannot_mask_offer(self):
        import numpy as np
        from unittest.mock import patch

        s = object.__new__(Season)
        s.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        s.directory = Path(".")
        s.hub = lambda: True
        reward = word(920, 269, "蓝币")
        reward["box"] = [920, 269, 40, 21]
        with patch("ma9_agent.n74.screen.match", return_value=(890, 360)), patch(
            "ma9_agent.n74.guard_reason", side_effect=lambda f, rows: "risk" if rows else None
        ), patch("ma9_agent.n74.read_balances", return_value=(100, 100)):
            s.rows = [reward]
            self.assertEqual(s.check_page(), (100, 100))
            for danger in (word(400, 402, "购买"), word(400, 502, "蓝币"), word(920, 269, "蓝币购买")):
                s.rows = [reward, danger]
                with self.assertRaises(RuntimeError):
                    s.check_page()

    def test_short_ticket_no_authority(self):
        from unittest.mock import Mock
        from ma9_agent.daily_events import Hub

        s = object.__new__(Season)
        s.racing = True
        s.level = 2
        s.remaining = 1
        s.snapshot = lambda: Hub("N74-2", 2, 1, (200, 300), ())
        s.button = lambda *args: (1080, 661)
        s.tap = Mock()
        s.safe = s.read = s.save = s.record = s.back = Mock()
        s.rows = [word(172, 104, "MAZDA"), word(172, 133, "FURAI")]
        s.vehicles = [dict(title="Mazda Furai")]
        s.assigned = None
        s.ready = Mock(fuel=2)
        s.verify_car = lambda car: True
        s.refill = Mock(enabled=False, spent=False)
        s.refill_tickets = Mock()
        self.assertFalse(s.play_one())
        self.assertTrue(s.no_tickets)
        s.refill_tickets.assert_not_called()
        s.tap.assert_called_once_with(1080, 661, "N74 condition details")

    def test_retry_reward_requires_clean_pair(self):
        from unittest.mock import Mock

        s = object.__new__(Season)
        s.hub = lambda: True
        s.read = Mock()
        wallet = (345, 876)
        s.check_page = Mock(side_effect=[None, wallet, None, wallet, wallet])
        self.assertEqual(s.stable(), wallet)
        self.assertEqual(s.check_page.call_count, 5)
        s.check_page = Mock(return_value=None)
        with self.assertRaises(RuntimeError):
            s.stable()

    def test_toast_does_not_bypass_balance_change(self):
        from unittest.mock import Mock

        s = object.__new__(Season)
        s.hub = lambda: True
        s.read = Mock()
        s.check_page = Mock(side_effect=[(123, 456), (122, 456)])
        with self.assertRaises(RuntimeError):
            s.stable()

    def test_purchase_recovery_scoped(self):
        s = object.__new__(Season)
        s.level = 3
        self.assertTrue(s.wanted("N74-3"))
        for other in ("N74-13", "N74-1", "Hyundai IONIQ 5 N", "D", "SP600"):
            self.assertFalse(s.wanted(other))

    def test_no_spins_from_unselected_or_single_icon(self):
        rows = [dict(accepted=36, icons=[dict(kind="flat_ramp", selected=True)])]
        rows.extend(dict(accepted=p, icons=[dict(kind="flat_ramp", selected=False)]) for p in range(36, 44))
        self.assertEqual(ramp_ends(rows), [])

    def test_earned_not_pending(self):
        self.assertFalse(pending({"完成比赛": [1, 1], "赢得比赛": [8, 8], "累计桶滚:2": [2, 7]}))
        self.assertTrue(pending({"累计漂移:500": [0, 1]}))

    def test_shockwave_when_record_targets_complete(self):
        goals = {"赢得比赛": [8, 8], "打破比赛用时纪录:01:25": [8, 8], "氮气爆发:4": [0, 7]}
        self.assertEqual(special_targets(goals, 70), {"shockwave"})
        goals["赢得比赛"] = [7, 8]
        self.assertEqual(special_targets(goals, 65), set())
        root = Path(__file__).resolve().parents[2]
        src = json.loads((root / "data/generated/all_261_strategies_v2.json").read_bytes())["tracks"][
            "沙漠迷雾"
        ]["古老奇观"]
        old = deepcopy(src)
        variant = local_plan(src, {"shockwave"}, [])
        self.assertEqual(src, old)
        self.assertEqual(
            [a for a in variant["actions"] if a["action"].startswith("swipe")],
            [a for a in src["actions"] if a["action"].startswith("swipe")],
        )
        self.assertTrue(variant["nitro_policy"]["auto_sw"])
        self.assertFalse(variant["nitro_policy"]["auto_perfect_blue"])

    def test_hall_is_global(self):
        from unittest.mock import patch
        from ma9_agent.hall_reward import hall_cards
        from ma9_agent.daily_loot import Loot
        import numpy as np

        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        rows = [
            word(170, 40, "名人堂"),
            word(170, 84, "狂野之星组"),
            word(310, 230, "金币"),
            word(200, 458, "88,000"),
            word(705, 231, "蓝币"),
            word(639, 460, "28"),
            word(1122, 640, "继续"),
        ]
        self.assertIsNone(hall_cards(frame, rows))
        with patch("ma9_agent.hall_reward.screen.match", return_value=(1156, 658)):
            s = object.__new__(Loot)
            s.hall = hall_cards(frame, rows)
            self.assertEqual(s.without_hall((128, 99000)), (100, 11000))
            self.assertIsNone(hall_cards(frame, rows + [word(300, 300, "充值")]))
            self.assertIsNone(hall_cards(frame, rows[:-1] + [word(1122, 640, "购买")]))
            self.assertIsNone(hall_cards(frame, rows[:-1] + [word(980, 640, "继续")]))
            rows[5]["text"] = "35"
            self.assertEqual(hall_cards(frame, rows)["tokens"], 35)

    def test_gate_separate_from_tickets_and_dates(self):
        from ma9_agent.n74 import required_count

        self.assertEqual(required_count([word(1082, 379, "90"), word(980, 640, "十一月26")], 973), 90)
        self.assertEqual(required_count([word(877, 481, "你需要达成90个条件来解锁该赛事。")]), 90)
        self.assertIsNone(required_count([word(880, 481, "你需要购买90张票")]))
        self.assertIsNone(required_count([word(1082, 379, "90")], 320))
        self.assertIsNone(required_count([word(1082, 379, "9/10")], 973))

    def test_chapter_glint_and_stale_cards_only_wait_before_locked_stage(self):
        import numpy as np
        from unittest.mock import Mock
        from ma9_agent.n74 import chapter_selected

        s = object.__new__(Season)
        s.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        s.text, s.done = "章节4", 261
        s.overview = lambda: [261, 428]
        s.save = s.record = Mock()
        s.swipe, s.tap = Mock(), Mock()
        other = [word(580, 222, "阶段12"), word(933, 222, "阶段13")]
        target = [word(580, 222, "阶段17"), word(933, 222, "阶段18"), word(708, 380, "270")]
        s.rows = other
        self.assertFalse(chapter_selected(s.frame, stage_cards(other), 4))
        self.assertIsNone(chapter_selected(s.frame, {}, 4))
        self.assertIsNone(chapter_selected(s.frame, {0:300}, 4))
        self.assertIsNone(chapter_selected(s.frame, {21:300}, 4))
        steps = iter([
            (other, 255), (target, [119, 243, 240]), (target, [255, 241, 190]),
            (target + other, 255), (target, 255), (target, 255),
        ])
        def read(delay):
            s.rows, color = next(steps)
            s.frame[547, 90] = color
        s.read = read
        self.assertFalse(s.enter(17))
        self.assertEqual(s.required, 270)
        s.tap.assert_called_once_with(151, 581, "chapter")
        s.swipe.assert_not_called()

    def test_chapter_mismatch_never_creates_a_stage_input(self):
        import numpy as np
        from unittest.mock import Mock

        s = object.__new__(Season)
        s.text = "章节3"
        s.frame = np.full((720,1280,3), 255, dtype=np.uint8)
        s.overview = lambda: [200,428]
        s.save = s.record = s.read = Mock()
        s.tap = s.swipe = Mock()
        for rows in ([], [word(580,222,"阶段7")],
                     [word(580,222,"阶段12"), word(933,222,"阶段7")]):
            s.rows = rows
            with self.assertRaises(RuntimeError):
                s.enter(12)
        s.tap.assert_not_called()

    def test_never_tap_locked_or_ranked(self):
        import numpy as np
        from unittest.mock import Mock

        s = object.__new__(Season)
        s.frame = np.full((720, 1280, 3), 255, dtype=np.uint8)
        s.overview = lambda: [74, 428]
        s.done = 74
        s.read = s.save = s.record = Mock()
        s.text = "章节2"
        s.tap = s.swipe = Mock()
        s.rows = [word(973, 222, "阶段7"), word(1082, 379, "90")]
        self.assertFalse(s.enter(7))
        self.assertEqual(s.required, 90)
        for rank in (1, 6, 11, 16):
            with self.assertRaises(RuntimeError):
                s.enter(rank)
        s.tap.assert_not_called()

    def test_percent_and_garbled_repeat(self):
        from ma9_agent.n74 import progress_percent

        rows = [word(183, 469, "52/7"), word(170, 530, "氮气爆发：4")]
        self.assertEqual(conditions(rows), {"氮气爆发:4": [2, 7]})
        g = {"氮气爆发:4": [2, 7], "已完成": [23, 23]}
        self.assertEqual(progress_percent(g), 84)
        self.assertEqual(special_targets(g, 84), {"shockwave"})
        self.assertEqual(special_targets(g, 83), set())

    def test_skip_fuel_button_never_clicked(self):
        from unittest.mock import Mock, patch
        from ma9_agent.daily_events import Hub

        s = object.__new__(Season)
        s.rows = [word(481, 647, "0/4"), word(1065, 635, "跳过")]
        s.text = "01小时48分后补充"
        s.frame = None
        s.read = s.safe = s.save = Mock()
        s.tap = Mock()
        s.base = Hub("N74-5", 2, 1, (100, 200), ())
        with patch("ma9_agent.n74.read_balances", return_value=(100, 200)):
            self.assertTrue(s.unavailable())
        self.assertEqual(s.skip_reason, "缺油")
        s.tap.assert_not_called()

    def test_backfill_prefers_multi_goal_and_excludes_empty(self):
        from ma9_agent.n74 import backfill_target

        history = {
            "1": {"goals": {"排名赛": [0, 1]}},
            "2": {"goals": {"赢得比赛": [4, 8], "累计桶滚:2": [1, 7], "用时1": [4, 8], "用时2": [4, 5]}},
            "3": {"goals": {"氮气爆发:4": [2, 7]}},
            "4": {"goals": {"赢得比赛": [4, 8], "腾空时间": [4, 7], "用时1": [4, 8], "用时2": [4, 5]}},
            "5": {"goals": {"赢得比赛": [4, 8], "特技": [4, 7], "用时1": [3, 8], "用时2": [3, 5]}},
        }
        self.assertEqual(backfill_target(74, history, set()), 5)
        self.assertEqual(backfill_target(78, history, {5}), 4)
        history["4"]["goals"]["用时2"] = [5, 5]
        history["4"]["goals"]["腾空时间"] = [7, 7]
        self.assertEqual(backfill_target(88, history, {5}, 4), 2)
        self.assertEqual(backfill_target(89, history, {2, 4, 5}), 3)
        self.assertIsNone(backfill_target(89, history, {2, 3, 4, 5}))
        self.assertEqual(backfill_target(90, history, set()), 7)
        self.assertEqual(backfill_target(91, history, {2, 3, 4, 5}), 7)

    def test_recovery_prefers_proven_joint_goals_over_more_unmet_records(self):
        from ma9_agent.n74 import recovery_target

        history = {
            "8": dict(goals={"完美驾驶:3": [6, 8], "用时1": [5, 8], "用时2": [3, 7]},
                      last_race={"gained": ["完美驾驶:3", "用时1"]}),
            "9": dict(goals={"氮气瓶:3": [3, 8], "用时1": [6, 8], "用时2": [6, 7]},
                      last_race={"gained": ["用时1", "用时2"]}),
            "10": dict(goals={"漂移米数:588": [0, 8], "用时1": [4, 8], "用时2": [0, 7], "用时3": [0, 1]},
                       last_race={"gained": ["用时1"]}),
        }
        skipped = {2, 3, 4, 5, 7}
        self.assertEqual(recovery_target(12, history, skipped, 10), 8)
        self.assertEqual(recovery_target(12, history, skipped | {8}, 10), 9)
        self.assertEqual(recovery_target(12, history, skipped | {8, 9}), 10)
        self.assertIsNone(recovery_target(12, history, skipped | {8, 9, 10}))
        del history["10"]["last_race"]
        self.assertEqual(recovery_target(12, history, skipped), 10)
