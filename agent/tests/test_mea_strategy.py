"""Offline unit tests for MA9's built-in Gauntlet selection & BO5 matchup strategy."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent import mea_strategy as ms


STRATEGY_PATH = ROOT / "data/generated/duel_mea_strategy.json"
REF_REPO_ENV = os.environ.get("MA9_STRATEGY_REF_REPO", "").strip()
REF_REPO = Path(REF_REPO_ENV) if REF_REPO_ENV else None


class MEAStrategyUnitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = ms.load_mea_strategy(STRATEGY_PATH)
        cls.planner = ms.MEAStrategyPlanner(cls.doc)
        cls.five_tracks = [
            ("沙漠高速", "桥间争霸"),
            ("沙漠高速", "隧道冲刺"),
            ("古老斗技场", "偏僻小道"),
            ("冰火岛", "地心探险"),
            ("明珠港口", "双环岛"),
        ]
        cls.owned_nicks = {
            "r兔", "f5r", "肥龙", "杰哥", "21c", "c2", "9x8", "杰皇", "恶魔", "玻璃",
            "f5", "杰弟", "杰孙", "黑龙", "猫头鹰", "塞纳", "英灵殿", "sf90", "狼崽",
            "速尾", "秋王", "白龙", "奇美拉", "r鹰", "万达",
        }

    def test_snapshot_integrity_354_cars_and_83_tracks(self) -> None:
        self.assertEqual(len(self.doc["cars"]), 354)
        self.assertEqual(len(self.doc["tracks"]), 83)
        # Verify newly synced CN cars resolve cleanly in both directions
        r_owl_id = self.planner.resolve_to_vehicle_id("r鹰")
        self.assertIsNotNone(r_owl_id)
        self.assertEqual(self.planner.cars_by_id[r_owl_id]["title"], "Aspark Owl SP600")
        self.assertEqual(self.planner.resolve_to_nickname(r_owl_id), "r鹰")

    def test_star_penalty_and_interpolation(self) -> None:
        pts = [{"stars": 3, "time": 25.0}, {"stars": 6, "time": 22.0}]
        self.assertEqual(ms.get_star_adjusted_score(pts, 6), 22.0)
        self.assertEqual(ms.get_star_adjusted_score(pts, 4), 24.0)
        self.assertGreater(ms.get_star_adjusted_score([{"stars": 6, "time": 22.0}], 4), 22.0)
        self.assertLess(ms.get_star_adjusted_score([{"stars": 4, "time": 24.0}], 6), 24.0)

    def test_mea_star_times_round_the_binary_result_and_keep_route_families_separate(self):
        points = [{"stars": 6, "time": 24.80}, {"stars": 2, "time": 25.79}]
        self.assertEqual(ms.get_star_adjusted_score(points, 5), 25.047)
        self.assertEqual(ms.get_star_adjusted_score([{"stars": 3, "time": 20.1234}], 3), 20.1234)
        # Exact half: ECMAScript toFixed rounds up, built-in round would round to even.
        self.assertEqual(ms.get_star_adjusted_score([{"stars": 2, "time": 20.125},
                                                    {"stars": 4, "time": 20.0}], 3), 20.063)
        normal = [dict(name="att", **p) for p in points]
        others = [dict(name="att", stars=5, time=23., sc=True, sc_type="special"),
                  dict(name="att", stars=5, time=21., oc=True)]
        self.assertEqual(ms.effective_time(normal + others, "att", "高手", 5, route_state="off"), 25.047)
        self.assertEqual(ms.effective_time(normal + others, "att", "高手", 5), 23.)
        self.assertEqual(ms.effective_time(normal + others, "att", "高手", 5, oc_map={"att": True}), 21.)
        self.assertEqual(ms.effective_time(normal, "att", "理论", 5), 24.8)

    def test_untimed_same_tier_shortfall_uses_own_baseline_without_making_up_a_time(self):
        planner = ms.MEAStrategyPlanner(self.doc, respect_garage_stars=True)
        tracks = [("狂野赛车场", "弯道终点")]
        def first(active, owned=("sf90", "9x8"), **kwargs):
            report = active.plan_td_auto_first(tracks, "五区", owned, **kwargs)
            return report["plans"][0]["slots"][0]
        hints = {"sf90": 2, "9x8": 5}
        self.assertEqual(first(self.planner, star_hints=hints)["nickname"], "sf90")
        pick = first(planner, star_hints=hints)
        self.assertEqual(pick["nickname"], "9x8")
        self.assertIsNone(pick["time"])
        self.assertEqual(first(planner, ("sf90",), star_hints=hints)["nickname"], "sf90")
        self.assertEqual(first(planner, star_hints=hints, stars_map={"sf90": 4})["nickname"], "sf90")
        live = first(planner, star_hints=hints, td_live_scores={tracks[0]: {"sf90": 21.125}})
        self.assertEqual((live["nickname"], live["time"]), ("sf90", 21.125))

    def test_runner_respects_actual_low_stars_while_reference_keeps_defaults(self):
        p = ms.MEAStrategyPlanner(self.doc, respect_garage_stars=True)
        self.assertEqual(self.planner._stars_for("zone5", {"sgt": 2})("sgt"), 6)
        self.assertEqual(p._stars_for("zone5", {"sgt": 2})("sgt"), 2)
        for value in (0, 7, True, None, "5"):
            self.assertEqual(p.normalize_stars_map({"sgt": value}), {})
        track = [("古老斗技场", "偏僻小道")]
        def pick(owned, **kwargs):
            plan = p.plan_td_auto_first(track, "五区", owned, **kwargs)
            return plan["plans"][0]["slots"][0]["nickname"]
        vid = p.resolve_to_vehicle_id("9x8")
        cars = {"9x8", "sf90"}
        self.assertEqual(pick(cars), "9x8")
        self.assertEqual(pick(cars, star_hints={vid: 1}), "sf90")
        self.assertEqual(pick(cars, stars_map={vid: 6}, star_hints={"9x8": 1}), "9x8")
        gated = {"21c", "c2", "肥龙"}
        self.assertIsNone(pick(gated, star_hints=dict.fromkeys(gated, 6)))
        self.assertIsNone(pick(gated, stars_map=dict.fromkeys(gated, 4)))
        self.assertEqual(pick(gated, stars_map=dict.fromkeys(gated, 5)), "c2")

    def test_parse_opponent_time_formats(self) -> None:
        self.assertEqual(ms.parse_opponent_time("00:24.016"), 24.016)
        self.assertEqual(ms.parse_opponent_time("01:02.345"), 62.345)
        self.assertEqual(ms.parse_opponent_time("24.50秒"), 24.5)
        self.assertEqual(ms.parse_opponent_time("0：22.100s"), 22.1)
        self.assertIsNone(ms.parse_opponent_time("00:65.000"))
        self.assertIsNone(ms.parse_opponent_time(-1))
        self.assertIsNone(ms.parse_opponent_time(""))

    def test_plan_lineup_accepts_ma9_vehicle_ids_and_enforces_mutual_exclusion(self) -> None:
        owned_vids = {
            vid for nick in self.owned_nicks
            if (vid := self.planner.resolve_to_vehicle_id(nick)) is not None
        }
        res = self.planner.plan_lineup(self.five_tracks, "五区", owned_vids, tier="高手", limit=3)
        self.assertTrue(res["complete"])
        self.assertTrue(res["plans"])
        first = res["plans"][0]
        assigned_vids = [s["vehicle_id"] for s in first["slots"]]
        self.assertEqual(len(set(assigned_vids)), 5)
        self.assertTrue(all(v in owned_vids for v in assigned_vids))
        self.assertIsNotNone(first["total_time"])

    def test_bo5_matchup_early_win_and_residual_s4(self) -> None:
        # 3 wins already secured -> early_win_ready=True, pending slots discarded
        early = self.planner.plan_bo5_matchup(
            self.five_tracks, "五区", self.owned_nicks,
            [22.1, 22.8, 19.2, 22.5, 27.5],
            slot_outcomes=["win", "win", "win", "pending", "pending"],
            round_used_cars=["c2", "9x8", "r兔"],
            slot_used_cars=["c2", "9x8", "r兔", None, None],
            tier="高手",
        )
        self.assertTrue(early["early_win_ready"])
        self.assertEqual(early["need_wins"], 0)
        self.assertEqual(early["plans"][0]["discarded"], [False, False, False, True, True])
        self.assertIsNone(early["plans"][0]["recommended_next_slot"])

        # 2 wins + 1 loss -> need_wins=1, round_used_cars never reused in remaining slots
        mid = self.planner.plan_bo5_matchup(
            self.five_tracks, "五区", self.owned_nicks,
            [22.1, 22.8, 19.2, 22.5, 27.5],
            slot_outcomes=["win", "loss", "win", "pending", "pending"],
            round_used_cars=["c2", "9x8", "r兔"],
            slot_used_cars=["c2", "9x8", "r兔", None, None],
            tier="高手",
        )
        self.assertFalse(mid["early_win_ready"])
        self.assertEqual(mid["need_wins"], 1)
        plan0 = mid["plans"][0]
        self.assertTrue(plan0["reaches_win_target"])
        for slot in plan0["slots"][3:]:
            if slot["nickname"]:
                self.assertNotIn(slot["nickname"], {"c2", "9x8", "r兔"})
        self.assertIn(plan0["recommended_next_slot"], (4, 5))

    def test_bo5_jump_anomaly_auto_discarded(self) -> None:
        # Slot 1 opponent time 17.00s is way below normal theory limit -> suspected_jump / beyond_normal_limit
        res = self.planner.plan_bo5_matchup(
            self.five_tracks, "五区", self.owned_nicks,
            [17.00, 22.50, 19.30, 17.50, 27.50],
            tier="理论",
        )
        self.assertIn(res["diagnostics"][0]["anomaly"], ("suspected_jump", "beyond_normal_limit"))
        self.assertTrue(res["plans"][0]["discarded"][0])
        self.assertTrue(res["plans"][0]["reaches_win_target"])

    def test_td_speed_exceptions_require_local_expert_times_in_both_zones(self):
        for pair, zone4_car in (
            (("神山垭口", "冰封地堡"), "杰哥"),
            (("明珠港口", "未来之路"), "恶魔"),
            (("高地穿梭", "灯塔"), "恶魔"),
            (("高地穿梭", "魔法岛屿"), "杰哥"),
        ):
            for zone, nick in (("四区", zone4_car), ("五区", "杰皇")):
                with self.subTest(track=pair, zone=zone):
                    vid = self.planner.resolve_to_vehicle_id(nick)
                    plan = self.planner.plan_td_auto_first([pair], zone, {vid})
                    slot = plan["plans"][0]["slots"][0]
                    self.assertEqual((slot["vehicle_id"], slot.get("tier_source")), (vid, "高手"))
                    self.assertGreater(slot["time"], 0)
            # The same car's zone 5 record cannot unlock its zone 4 slot.
            plan = self.planner.plan_td_auto_first([pair], "四区", {"杰皇"})
            self.assertFalse(plan["complete"])

    def test_td_speed_uses_expert_stars_even_if_also_in_auto(self):
        planner = ms.MEAStrategyPlanner(self.doc, respect_garage_stars=True)
        pair = ("神山垭口", "冰封地堡")

        def pick(owned, **kwargs):
            report = planner.plan_td_auto_first([pair], "五区", owned, **kwargs)
            return report["plans"][0]["slots"][0]

        full = pick({"玻璃", "9x8"}, stars_map={"玻璃": 6})
        self.assertEqual((full["nickname"], full["tier_source"]), ("玻璃", "高手"))
        self.assertGreater(pick({"玻璃"}, stars_map={"玻璃": 2})["time"], full["time"])
        live = pick({"玻璃"}, td_live_scores={pair: {"玻璃": 32.501}})
        self.assertEqual((live["time"], live["tier_source"]), (32.501, "td_live"))
        self.assertIsNone(pick({"玻璃"}, round_used_cars=["玻璃"])["nickname"])

    def test_td_speed_uses_valid_scores_and_preserves_preferred_auto_priority(self):
        pair = ("高地穿梭", "魔法岛屿")
        speed = dict(name="杰皇", stars=6, time=39.7)
        expert = [dict(speed, time=0), dict(speed, time=30., oc=True), dict(speed, time=31., sc=True), speed]
        zone = {"自动": [dict(name="速尾")], "高手": expert, "理论": [dict(speed, time=38.)]}
        data = dict(big=pair[0], small=pair[1], zones={"五区": zone})
        p = ms.MEAStrategyPlanner(dict(self.doc, tracks=[data]))
        first = p.plan_td_auto_first([pair], "五区", {"速尾", "杰皇"})
        self.assertEqual(first["plans"][0]["slots"][0]["nickname"], "速尾")
        second = p.plan_td_auto_first([pair], "五区", {"杰皇"})
        self.assertEqual(second["plans"][0]["slots"][0]["time"], 39.7)

    def test_td_speed_never_unlocks_from_shortcut_oc_other_tier_or_partial_track_name(self):
        pair = ("高地穿梭", "灯塔")
        other = ("明珠港口", "灯塔")
        speed = dict(name="杰皇", stars=6, time=33.)
        for track, expert in (
            (pair, []), (pair, [dict(speed, sc=True)]), (pair, [dict(speed, oc=True)]),
            (pair, [dict(speed, time=None)]), (pair, [dict(speed, time=0)]), (other, [speed]),
        ):
            with self.subTest(track=track, expert=expert):
                zone = {"自动": [dict(name="杰皇")] if expert else [], "理论": [speed], "高手": expert}
                data = dict(big=track[0], small=track[1], zones={"五区": zone})
                p = ms.MEAStrategyPlanner(dict(self.doc, tracks=[data]))
                result = p.plan_td_auto_first(
                    [track], "五区", {"杰皇"}, td_live_scores={track: {"杰皇": 32.}},
                    min_theory_handling=0, min_theory_nitro=0,
                )
                self.assertFalse(result["complete"])

    def test_td_balanced_reserve_does_not_borrow_shortcut_times(self):
        tracks = [("神山垭口","自由落体"),("季风秘境","碎石山路"),("海港博物馆","集装箱风暴"),
                  ("沙漠高速","发夹弯冲刺"),("沙漠迷雾","高塔赛道")]
        result = self.planner.plan_td_auto_first(
            tracks, "五区", {"9x8","sgt","速尾","狼崽","恶魔","c2","21c","cc850"},
            opponent_times=[19.529,29.182,26.175,32.477,32.699])
        slots = result["plans"][0]["slots"]
        self.assertEqual(len({s["nickname"] for s in slots}), 5)
        self.assertEqual(slots[0]["nickname"], "恶魔")
        self.assertFalse({"21c","c2","cc850"} & {s["nickname"] for s in slots})
        reserves = [s for s in slots if s["tier_source"] == "自动挡三维备选"]
        self.assertEqual({s["nickname"] for s in reserves}, {"9x8","sgt"})
        for slot in reserves:
            self.assertEqual(slot["tier_source"], "自动挡三维备选")
            self.assertIn(slot["nickname"], ("9x8","sgt"))
            self.assertIsNone(slot["time"])
            self.assertIsNone(slot["margin"])
        self.assertIn("速尾", {s["nickname"] for s in slots})

    def test_live_attack_replan_keeps_played_and_untimed_auto(self):
        tracks = [("樱花港","城市绿洲"), ("大桥海湾","喧闹铁路"), ("旷野飙车","河岸狂飙"),
                  ("热带天堂","胜地冲刺"), ("花都疾驰","艺术之旅")]
        result = self.planner.plan_td_auto_first(
            tracks, "五区", {"sgt","六子","9x8","玻璃","杰皇","f5","杰哥","c2"},
            opponent_times=[25.649,23.432,30.666,22.783,24.916],
            slot_outcomes=["win","loss","pending","pending","pending"],
            round_used_cars=["c2","杰皇"])
        slots = result["plans"][0]["slots"]
        self.assertEqual([s["outcome"] for s in slots[:2]], ["win","loss"])
        self.assertEqual([s["nickname"] for s in slots[2:]], ["sgt","六子","9x8"])
        self.assertIsNone(slots[3]["margin"])

    def test_td_auto_first_rejects_low_nitro_theory_only_bolide_on_tunnel_sprint(self) -> None:
        # Low-nitro theory-only cars (e.g. Bugatti Bolide, nitro=40.76 < 48) underperform
        # in TouchDrive on 沙漠高速/隧道冲刺; 9x8 (自动+高手) must be preferred and
        # Bolide must NOT be admitted through the 理论兜底 gate when only Bolide is owned.
        bolide_meta = self.planner.cars_by_nick["玻璃"]
        self.assertLess(float(bolide_meta["nitro"]), 48.0)

        only_bolide = self.planner.plan_td_auto_first(
            [("沙漠高速", "隧道冲刺")], "五区", {"玻璃"},
        )
        self.assertIsNone(only_bolide["plans"][0]["slots"][0]["vehicle_id"])

        with_9x8 = self.planner.plan_td_auto_first(
            [("沙漠高速", "隧道冲刺")], "五区", {"玻璃", "9x8"},
            opponent_times=[26.0],
            td_live_scores={("沙漠高速", "隧道冲刺"): {"9x8": 24.749}},
        )
        slot0 = with_9x8["plans"][0]["slots"][0]
        self.assertEqual(slot0["nickname"], "9x8")
        self.assertEqual(slot0["time"], 24.749)
        self.assertEqual(slot0["tier_source"], "td_live")
        self.assertGreater(slot0["margin"], 1.2)

    def test_reference_star_curves_and_caps_when_configured(self):
        """Use the same public snapshot on both sides, independent of new upstream times."""
        if REF_REPO is None or not REF_REPO.is_dir() or shutil.which("node") is None:
            self.skipTest("optional reference repo or node not configured")
        groups = []
        for track in self.doc["tracks"]:
            for zone in track["zones"].values():
                for tier in ("高手", "理论"):
                    cars = {}
                    for row in zone.get(tier, []):
                        name = row["name"]
                        rows = cars.setdefault(name, [])
                        car = dict(name=name, stars=row.get("stars"), oc=bool(row.get("oc")))
                        rows.append(dict(cars=[car], time=row["time"], sc=bool(row.get("sc")),
                                         sc_type=row.get("sc_type")))
                    for name, rows in cars.items():
                        routes = [("all", None), ("off", None)]
                        if any(r["sc"] for r in rows):
                            routes.extend([("all", True), ("all", False)])
                            routes.extend((k, None) for k in sorted({r["sc_type"] for r in rows if r["sc_type"]}))
                        for oc in sorted({r["cars"][0]["oc"] for r in rows}):
                            groups.extend((rows, name, tier, oc, route, sc) for route, sc in routes)
        caps = [(car.get("star_rule"), zone, level) for car in self.doc["cars"]
                for zone in ("zone4", "zone5") for level in (None, *range(8))]
        ties = [[dict(stars=1, time=i / 1000), dict(stars=3, time=(i - 1) / 1000)]
                for i in range(15000, 20001, 3)]
        script = """
            const fs = require('fs'), path = require('path')
            const scores = require(path.resolve(process.argv[1], 'race_scores.js'))
            const core = require(path.resolve(process.argv[1], 'selection_core.js'))
            const p = JSON.parse(fs.readFileSync(0, 'utf8'))
            const times = p.groups.map(([rows, name, tier, oc, route, sc]) =>
                [1,2,3,4,5,6].map(n => scores.effectiveTime(rows, name, tier, n, route, sc, {ocMap:{[name]:oc}})))
            const caps = p.caps.map(([rule, zone, n]) => core.carStars(rule, zone, n, 'cn'))
            const ties = p.ties.map(points => scores.getStarAdjustedScore(points, 2))
            console.log(JSON.stringify({times, caps, ties}))
        """
        result = subprocess.run(
            ["node", "-e", script, str(REF_REPO)], input=json.dumps(dict(groups=groups, caps=caps, ties=ties)),
            text=True, capture_output=True, encoding="utf-8", check=True, timeout=60,
        )
        reference = json.loads(result.stdout)
        for group, expected in zip(groups, reference["times"], strict=True):
            rows, name, tier, oc, route, sc = group
            actual = [ms.effective_time(rows, name, tier, n, route, sc, {name: oc}) for n in range(1, 7)]
            self.assertEqual(actual, expected, group)
        self.assertEqual([ms.car_stars(*args) for args in caps], reference["caps"])
        self.assertEqual([ms.get_star_adjusted_score(p, 2) for p in ties], reference["ties"])

    def test_node_parity_when_ref_repo_configured(self) -> None:
        if REF_REPO is None or not REF_REPO.is_dir() or shutil.which("node") is None:
            self.skipTest("optional reference repo or node not configured")
        node_code = (
            "const path=require('path'),fs=require('fs');"
            "const repo=process.argv[1];"
            "const cars=JSON.parse(fs.readFileSync(path.join(repo,'cars.json'),'utf8'));"
            "const data=JSON.parse(fs.readFileSync(path.join(repo,'gauntlet_data.json'),'utf8'));"
            "const core=require(path.join(repo,'selection_core.js'));"
            "const alloc=require(path.join(repo,'allocator.js'));"
            "const ctx=core.createSelectionCore({cars,data,server:'cn'});"
            "const p=JSON.parse(fs.readFileSync(0,'utf8'));"
            "const maps=p.tracks.map(([big,small])=>({big,small}));"
            "const owned=new Set(p.owned);"
            "const cands=ctx.prepareMapCandidates({maps,zone:'zone5',tier:'高手',starsMap:p.stars,ocMap:{},scStates:{}},true);"
            "const trackObjs=maps.map(m=>data.tracks.find(t=>t['大地图']===m.big&&t['小地图']===m.small));"
            "const bo5=alloc.generateMatchupSchemes(cands,owned,p.opp,{zone:'zone5',tier:'高手',limit:3,"
            "tracks:trackObjs.map((t,i)=>({big:maps[i].big,small:maps[i].small,trackData:t}))});"
            "console.log(JSON.stringify(bo5.schemes.map(s=>({a:s.assignment,d:s.discarded,m:s.margins,w:s.winCount}))));"
        )
        payload = {
            "tracks": self.five_tracks,
            "owned": sorted(self.owned_nicks),
            "stars": {"c2": 4, "21c": 5},
            "opp": [22.10, 22.80, 19.20, 22.50, 27.50],
        }
        proc = subprocess.run(
            ["node", "-e", node_code, str(REF_REPO)],
            input=json.dumps(payload), text=True, capture_output=True, encoding="utf-8", check=True,
        )
        js_schemes = json.loads(proc.stdout)
        py_res = self.planner.plan_bo5_matchup(
            self.five_tracks, "五区", self.owned_nicks, payload["opp"],
            tier="高手", stars_map=payload["stars"], limit=3,
        )
        py_schemes = [
            {"a": s["assignment"], "d": s["discarded"], "m": s["margins"], "w": s["win_count"]}
            for s in py_res["schemes"]
        ]
        self.assertEqual(py_schemes, js_schemes)


if __name__ == "__main__":
    unittest.main()
