"""Exercise the daily qualifier with synthetic ownership and offline game screens."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gauntlet_replay import DailyReplay, Scene, lobby, word
import test_duel_defense_setup as setup
from test_gauntlet_bo5 import ACTIVE, BUTTON, finish, paint_continue, ready, result, runner
from ma9_agent.duel_position import CarRank, DuelPositionIndex
from ma9_agent.duel_qualifier import ExpertDefense
from ma9_agent.duel_selection import plan_live_weak_defense
from ma9_agent.mea_strategy import MEAStrategyPlanner


class QualifierReplayTest(unittest.TestCase):
    def test_first_time_defense_and_submit_only_once(self):
        policy = replace(ACTIVE, allow_submit_qualification=True, defense_only=True)
        submit = Scene([word("资格赛结果"), word("完成资格赛", BUTTON)], paint=paint_continue)
        cost = Scene(submit.rows + [word("¥")], paint=paint_continue)
        races = [ready("资格赛")] * 2
        for i in range(1, 5):
            races.extend([result(i, "已完成")] * 2)
        for pages, reason, clicks in (
            ([lobby()], "ranked_lobby_observed", 0),
            ([submit, submit, lobby()], "ranked_lobby_observed", 1),
            (races + [submit, submit, lobby()], "ranked_lobby_observed", 6),
            ([submit] * 4, "qualification_already_attempted", 1),
            ([cost] * 2, "spend_or_refill_prompt", 0),
        ):
            with self.subTest(reason=reason, clicks=clicks):
                ui = DailyReplay(pages)
                report = ui.run(policy=policy, race_runner_hook=runner(lambda *a, **kw: finish()))
                self.assertEqual(report.stop_reason, reason)
                self.assertEqual(len(ui.clicks), clicks)
                self.assertFalse(ui.leaks)

    def test_auto_submit_is_scoped_to_daily_live(self):
        from runtime_action import GauntletDailyRunAction
        live = dict(mode="sandbag_daily", allow_start_race=True)
        self.assertTrue(GauntletDailyRunAction._live_daily(live))
        self.assertTrue(GauntletDailyRunAction._live_daily(dict(live, defense_only=True)))
        for change in (dict(mode="observe_only"), dict(allow_start_race=False),
                       dict(inspect_only=True), dict(one_race=True), dict(lineup_only=True)):
            self.assertFalse(GauntletDailyRunAction._live_daily(dict(live, **change)))


class MixedDefenseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = Path(__file__).resolve().parents[2] / "data/generated"
        cls.planner = MEAStrategyPlanner(json.loads((data / "duel_mea_strategy.json").read_bytes()))
        cls.catalog = json.loads((data / "vehicle_catalog.json").read_bytes())["vehicles"]
        cls.garage = DuelPositionIndex({v["id"]: CarRank(v["class"], None, None) for v in cls.catalog})
        order = list(cls.planner.tracks_by_pair)[:5]
        cls.tracks = dict(complete=True, tracks=[dict(big=a, small=b) for a, b in order])

    def expert(self, zone="四区", *, empty=False):
        return ExpertDefense(self.planner, DuelPositionIndex({}) if empty else self.garage, zone)

    def test_exact_two_map_optimum_without_automatic_driving_filter(self):
        maps = [(t["big"], t["small"]) for t in self.tracks["tracks"][3:]]
        for zone in ("zone4", "zone5"):
            with self.subTest(zone=zone):
                pair = self.expert(zone).plan(self.tracks, self.catalog)
                options = {k for k, v in self.garage.cars.items() if v.grade != "D"}
                best = self.planner.plan_lineup(maps, zone, options, tier="高手", limit=1)["plans"][0]["slots"]
                self.assertEqual([s["vehicle_id"] for s in pair], [s["vehicle_id"] for s in best])
                self.assertEqual([s["slot"] for s in pair], [4, 5])
                self.assertEqual([s["track"] for s in pair], self.tracks["tracks"][3:])
                self.assertEqual(len({s["vehicle_id"] for s in pair}), 2)
                for s in pair:
                    self.assertEqual(s["tier"], "高手")
                    self.assertTrue(s["requires_detail_verification"])
                    self.assertIsNone(s["performance"])
                    self.assertGreater(s["reference_seconds"], 0)

    def test_zone5_star_estimate_changes_fourth_car_without_certifying_it(self):
        planner = replace(self.planner, respect_garage_stars=True)
        tracks = dict(complete=True, tracks=self.tracks["tracks"][:3] + [
            dict(big="古老斗技场", small="跌宕之路"), dict(big="樱花港", small="樱花城堡")])
        ids = {v["title"]: v["id"] for v in self.catalog
               if v["title"] in ("Czinger 21C", "Rimac Nevera", "Bugatti Bolide")}
        for reading, first, seconds in (
            ({}, "Czinger 21C", 17.55),
            (dict(tier_hint=2), "Rimac Nevera", 17.59),
            (dict(tier_hint=2, band_stars=6), "Czinger 21C", 17.55),
            (dict(tier_hint=6, band_stars=2), "Rimac Nevera", 17.59),
        ):
            with self.subTest(reading=reading):
                cars = {vid: replace(self.garage.cars[vid], band_stars=6) for vid in ids.values()}
                vid = ids["Czinger 21C"]
                cars[vid] = replace(self.garage.cars[vid], **reading)
                pair = ExpertDefense(planner, DuelPositionIndex(cars), "五区").plan(tracks, self.catalog)
                self.assertEqual([(s["vehicle"], s["reference_seconds"]) for s in pair],
                                 [(first, seconds), ("Bugatti Bolide", 33.59)])
                self.assertTrue(all(s["requires_detail_verification"] and s["stars_lit"] is None for s in pair))

    def test_missing_export_uses_only_confirmed_cards(self):
        pair = self.expert().plan(self.tracks, self.catalog)
        cards = [{"class": s["class"], "performance": [4111, 4200],
                  "vehicle": {"id": s["vehicle_id"], "title": s["vehicle"]}} for s in pair]
        def read(grade):
            return [c for c in cards if c["class"] == grade]
        found = self.expert(empty=True).plan(self.tracks, self.catalog, read_class=read)
        self.assertEqual([s["performance"] for s in found], [4111, 4111])
        cards[0]["prefix_of_longer_title"] = True
        with self.assertRaisesRegex(ValueError, "两辆"):
            self.expert(empty=True).plan(self.tracks, self.catalog, read_class=read)

    def test_do_not_guess_zone_map_or_replace_missing_cars(self):
        for zone, tracks in (("", self.tracks), ("四区", dict(self.tracks, complete=False)),
                             ("五区", dict(self.tracks, tracks=self.tracks["tracks"][:1] * 5))):
            with self.assertRaises(ValueError):
                self.expert(zone).plan(tracks, self.catalog)
        scan = setup.DuelDefenseSetupFlowTest._scan(None, "D", None)
        pair = self.expert().plan(self.tracks, self.catalog)
        for invalid in (pair[::-1], [pair[0], dict(pair[1], vehicle_id=pair[0]["vehicle_id"])],
                        [pair[0], dict(pair[1], tier="自动")]):
            with self.assertRaises(ValueError):
                plan_live_weak_defense(self.tracks, scan, expert_slots=invalid)
        scan["vehicles"] = scan["vehicles"][:2]
        with self.assertRaisesRegex(ValueError, "三辆"):
            plan_live_weak_defense(self.tracks, scan, expert_slots=pair)

    def test_apply_and_resume_only_with_verified_plan(self):
        with TemporaryDirectory() as tmp:
            root = setup.DuelDefenseSetupFlowTest()._root(tmp)
            path = root / "data/generated/vehicle_catalog.json"
            cars = json.loads(path.read_bytes())["vehicles"] + self.catalog
            path.write_text(json.dumps(dict(vehicles=cars)), encoding="utf-8")
            applied = []

            def tail(ctx, catalog, **kw):
                if "target_id" in kw:
                    applied.append(("D", kw["target_id"]))
                    return dict(status="assigned", performance=kw["expected_performance"])
                self.assertEqual(kw["required"], 3)
                scan = setup.DuelDefenseSetupFlowTest._scan(ctx, "D", catalog)
                scan["vehicles"] = scan["vehicles"][-3:]
                return scan

            def select(ctx, grade, catalog, **kw):
                self.assertNotEqual(grade, "D")
                self.assertTrue(kw["choose"])
                applied.append((grade, kw["target_id"]))
                return dict(status="assigned", performance=4391)

            def run(slot, zone="四区"):
                ctx = setup._Context(unselected_slot=slot)
                return setup.run_defense_setup(ctx, root, {"mode": "apply", "weak_tail": True},
                                               expert=self.expert(zone))

            with (patch("ma9_agent.duel_defense_setup._frame", return_value=object()),
                  patch("ma9_agent.duel_defense_setup._read_tracks", return_value=self.tracks),
                  patch("ma9_agent.duel_defense_setup.assign_visible", return_value=dict(status="target_not_visible")),
                  patch("ma9_agent.duel_defense_setup.scan_duel_vehicles", side_effect=select),
                  patch("ma9_agent.duel_weak_tail.tail", side_effect=tail)):
                report = run(1)
                self.assertEqual(report["status"], "five_assigned")
                self.assertFalse(report["starts_race"])
                self.assertEqual([g for g, _ in applied[:3]], ["D"] * 3)
                self.assertEqual(len(set(applied)), 5)
                self.assertEqual(applied, [(a["class"], a["vehicle_id"]) for a in report["assigned"]])
                last_two = applied[-2:]
                applied.clear()
                self.assertEqual(run(4)["resumed_from_slot"], 4)
                self.assertEqual(applied, last_two)
                applied.clear()
                with self.assertRaisesRegex(RuntimeError, "赛区或赛道"):
                    run(4, "五区")
                self.assertFalse(applied)
