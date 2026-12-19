"""Offline replay & unit tests for reusable Condition-Reward Daily Events (每日条件赛事)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

import cv2

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent import daily_event_screen as screen
from ma9_agent.daily_condition_event import (
    DailyConditionEventSession,
    daily_stunt_plan,
    identify_condition_car,
    is_excluded_daily_title,
    parse_daily_condition_cards,
)
from ma9_agent.daily_events import guard_reason
from ma9_agent.player_workflow import gui_display, gui_stop
from ma9_agent.race_strategy_schema import validate_track_strategy_v2

PROBE_DIR = ROOT / "debug/live-20261219/treasure_holiday_probe"
IMG_DIR = ROOT / "assets/resource/image/daily_events"


def _load_probe(stem: str):
    png = PROBE_DIR / f"{stem}.png"
    js = PROBE_DIR / f"{stem}.json"
    if not (png.is_file() and js.is_file()):
        return None, None
    return cv2.imread(str(png)), json.loads(js.read_text(encoding="utf-8"))


class DailyConditionEventTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vehicles = screen.catalog(ROOT)

    def test_title_exclusions_isolate_dedicated_modes_and_promos(self) -> None:
        self.assertTrue(is_excluded_daily_title("限时充值奖励", "充值赛事 赛事期间进行购买"))
        self.assertTrue(is_excluded_daily_title("每日车辆战利品"))
        self.assertTrue(is_excluded_daily_title("A级杯"))
        self.assertTrue(is_excluded_daily_title("寻车赛事:NISSAN GTR-50"))
        self.assertFalse(is_excluded_daily_title("冬至庆典", "参与活动，赢取海量奖励！"))
        self.assertFalse(is_excluded_daily_title("春节庆典", "完成条件赢取礼包"))

    def test_vehicle_identifier_handles_model_only_and_long_ocr_names(self) -> None:
        cases = {
            "VENOMGT": "Hennessey Venom GT",
            "NISSANGTR-50ITALDESIGN": "Nissan GTR-50 Italdesign",
            "MCLARENSABRE": "McLaren Sabre",
            "ASTONMARTINVALKYRIE": "Aston Martin Valkyrie",
            "AUTOMOBILIPININFARINABATISTAEOIZIONENINDFARINA": "Automobili Pininfarina Battista Edizione Nino Farina",
            "LUTOMOBILIPININFARINABATTISTAEDIZIONENINOFARINA": "Automobili Pininfarina Battista Edizione Nino Farina",
            "AUIUMUBILIPININFARINABATTISTAEDIZIONENINOFARINA": "Automobili Pininfarina Battista Edizione Nino Farina",
        }
        for raw, expected in cases.items():
            self.assertEqual(identify_condition_car(raw, self.vehicles), expected, raw)

    def test_dongzhi_live_captures_parse_all_13_cards_and_separate_star_locks(self) -> None:
        stems = [
            "20_holiday_tangyuan1_1_hub_top",
            "70_dongzhi_cond_scroll_1",
            "70_dongzhi_cond_scroll_2",
            "70_dongzhi_cond_scroll_3",
        ]
        all_goals = {}
        all_meta = {}
        for stem in stems:
            img, rows = _load_probe(stem)
            if img is None:
                continue
            g, m = parse_daily_condition_cards(rows, img, self.vehicles, IMG_DIR)
            all_goals.update(g)
            all_meta.update(m)

        if not all_goals:
            self.skipTest("No live 冬至庆典 probe captures present")

        self.assertEqual(len(all_goals), 13)
        unlocked = {k for k, m in all_meta.items() if not m["locked"]}
        locked = {k for k, m in all_meta.items() if m["locked"]}
        self.assertEqual(
            unlocked,
            {
                "完成比赛",
                "氮气爆发:5",
                "累计旋转360度:4",
                "使用Automobili Pininfarina Battista Edizione Nino Farina打破01:39.250纪录",
                "使用Hennessey Venom GT打破01:35.750纪录",
            },
        )
        self.assertEqual(len(locked), 8)

        # Verify 28-blue-token reward card passes reward filter while pure leaderboard hub is excluded
        img_top, rows_top = _load_probe("20_holiday_tangyuan1_1_hub_top")
        dummy = object.__new__(DailyConditionEventSession)
        dummy.frame = img_top
        dummy.rows = rows_top
        dummy.directory = IMG_DIR
        filtered = dummy._filter_verified_blue_reward_rows(rows_top)
        self.assertIsNone(guard_reason(img_top, filtered))

        # Pure leaderboard event 冬至挑战 has no condition cards and no 单人奖励 tab
        img_rank, rows_rank = _load_probe("30_holiday_tangyuan2_1_hub_top")
        if img_rank is not None:
            g_rank, _ = parse_daily_condition_cards(rows_rank, img_rank, self.vehicles, IMG_DIR)
            self.assertEqual(g_rank, {})

    def test_daily_stunt_plan_injects_race1_spins_and_shockwave_validly(self) -> None:
        lib = json.loads((ROOT / "data/generated/all_261_strategies_v2.json").read_text(encoding="utf-8"))
        flat_tracks = [t for city in lib["tracks"].values() for t in city.values()]
        base_plan = next(
            t for t in flat_tracks
            if isinstance(t, dict) and any(a["action"].startswith("swipe_") for a in t.get("actions", []))
        )
        orig_swipes = [a for a in base_plan["actions"] if a["action"].startswith("swipe_")]

        # 1. preserve_speed=True (chasing timed car goal + stunts simultaneously)
        fast_stunt = daily_stunt_plan(base_plan, {"spin", "shockwave"}, [], preserve_speed=True)
        validate_track_strategy_v2(fast_stunt)
        self.assertTrue(fast_stunt["nitro_policy"]["auto_sw"])
        self.assertFalse(fast_stunt["nitro_policy"]["auto_perfect_blue"])
        spins = [a for a in fast_stunt["actions"] if a["action"] == "double_tap_360"]
        self.assertGreaterEqual(len(spins), 3)
        # Original route swipes preserved
        swipes = [a for a in fast_stunt["actions"] if a["action"].startswith("swipe_")]
        self.assertEqual(len(swipes), len(orig_swipes))

        # 2. preserve_speed=False (full shockwave drift-charge + spin farming)
        full_stunt = daily_stunt_plan(base_plan, {"spin", "shockwave"}, [], preserve_speed=False)
        validate_track_strategy_v2(full_stunt)
        self.assertTrue(any(a["action"] == "hold_drift" for a in full_stunt["actions"]))
        self.assertGreaterEqual(
            sum(1 for a in full_stunt["actions"] if a["action"] == "double_tap_360"), 4
        )

        # 3. Validate across all 261 tracks so no track strategy ever fails schema validation
        for plan in flat_tracks:
            if not isinstance(plan, dict):
                continue
            v_fast = daily_stunt_plan(plan, {"spin", "shockwave"}, [], preserve_speed=True)
            v_full = daily_stunt_plan(plan, {"spin", "shockwave"}, [], preserve_speed=False)
            validate_track_strategy_v2(v_fast)
            validate_track_strategy_v2(v_full)

    def test_vehicle_pool_prioritizes_unlocked_car_goals_and_supports_speed_fallback(self) -> None:
        stems = [
            "20_holiday_tangyuan1_1_hub_top",
            "70_dongzhi_cond_scroll_1",
            "70_dongzhi_cond_scroll_2",
            "70_dongzhi_cond_scroll_3",
        ]
        all_goals = {}
        all_meta = {}
        for stem in stems:
            img, rows = _load_probe(stem)
            if img is None:
                continue
            g, m = parse_daily_condition_cards(rows, img, self.vehicles, IMG_DIR)
            all_goals.update(g)
            all_meta.update(m)
        if not all_goals:
            self.skipTest("No live 冬至庆典 probe captures present")

        sess = object.__new__(DailyConditionEventSession)
        sess.goal_meta = all_meta
        sess.exhausted_cars = set()
        sess.speed_only_cars = set()
        sess.current_goals = all_goals

        prio_cars, has_general = sess.wanted_vehicle_Pool(all_goals)
        self.assertEqual(
            set(prio_cars),
            {"Automobili Pininfarina Battista Edizione Nino Farina", "Hennessey Venom GT"},
        )
        self.assertTrue(has_general)

        # Live car-selection screenshot matches fueled cards to canonical vehicle names
        car_img, car_rows = _load_probe("71_dongzhi_cars_leftmost")
        if car_img is not None:
            fueled = screen.fueled_cards(car_img, car_rows)
            identified = [identify_condition_car(c.title, self.vehicles) for c in fueled]
            self.assertIn("Automobili Pininfarina Battista Edizione Nino Farina", identified)
            self.assertIn("Hennessey Venom GT", identified)

        # Active targets for Venom GT include spin + shockwave + 95,750 ms timed target
        targets, preserve_speed, target_ms = sess._compute_active_targets("Hennessey Venom GT")
        self.assertEqual(targets, {"spin", "shockwave"})
        self.assertTrue(preserve_speed)
        self.assertEqual(target_ms, 95_750)

        # If a car missed its timed goal with stunts, speed_only_cars drops stunts to secure the clock
        sess.speed_only_cars.add("Hennessey Venom GT")
        targets2, preserve_speed2, target_ms2 = sess._compute_active_targets("Hennessey Venom GT")
        self.assertEqual(targets2, set())
        self.assertTrue(preserve_speed2)
        self.assertEqual(target_ms2, 95_750)

    def test_gui_copy_and_stop_codes_match_concise_ma9_format(self) -> None:
        self.assertEqual(
            gui_display("[完成] [条件赛事] 已解锁条件已完成 · 冬至庆典 · 完成 12 场"),
            "[完成] [条件赛事] 已解锁条件已完成 · 冬至庆典 · 完成 12 场",
        )
        self.assertEqual(
            gui_stop("狂飙寻宝", "insufficient_random_coins", "已投 2/3"),
            "[正常停止] [狂飙寻宝] 寻宝随机币不足，已停止投币 · 已投 2/3",
        )
        self.assertEqual(
            gui_stop("免费福利", "unexpected_purchase_prompt_during_settle"),
            "[出现异常] [免费福利] 开包出现消费提示，已停止操作",
        )


if __name__ == "__main__":
    unittest.main()
