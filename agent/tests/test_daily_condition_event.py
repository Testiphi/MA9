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
    def test_initial_gallery_entry_and_post_event_return_are_distinct(self):
        from unittest.mock import Mock, patch
        from ma9_agent.daily_events import DailyEvents
        target = object.__new__(DailyConditionEventSession)
        target.condition_page = Mock(return_value=False)
        target.gallery = Mock(return_value=False)
        target.tap = Mock()
        with patch.object(DailyEvents, "home_to_gallery") as enter:
            for previous in (set(), {"已检查"}):
                with self.assertRaisesRegex(RuntimeError, "未进入每日赛事列表"):
                    target.discover_from_gallery(previous)
                enter.assert_called_once_with(target, allow_hub=not previous)
                enter.reset_mock()
        target.tap.assert_not_called()

    @classmethod
    def setUpClass(cls) -> None:
        cls.vehicles = screen.catalog(ROOT)

    def test_pack_edge_needs_repeated_header_and_same_progress_translation(self):
        from unittest.mock import patch, Mock
        import numpy as np
        from ma9_agent import daily_condition_event as dc
        def word(text, x, y, width):
            return dict(text=text, box=[x,y,width,24], confidence=.99)
        s = object.__new__(DailyConditionEventSession)
        s.directory = IMG_DIR
        s.button = Mock(return_value=(1090,660))
        for height in (720, 802):
            dy = (height-720)//2
            y = 272+dy
            frame = np.zeros((height,1280,3), np.uint8)
            rng = np.random.default_rng(77)
            title = rng.integers(30, 255, (24,38,3), dtype=np.uint8)
            progress = rng.integers(30, 255, (39,82,3), dtype=np.uint8)
            edge = word("礼包",0,y,38)
            rows = [edge]
            for x in (0,300,654):
                frame[y:y+24,x:x+38] = title
                frame[457+dy:496+dy,x:x+82] = progress
                if x:
                    rows.append(word("节日礼包",x-38,y,76))
                    rows.extend([word("0/1",x-37,471+dy,46), word("2",x+18,471+dy,14)])
            s.frame = frame
            with patch.object(dc, "_back_arrow", return_value=True), \
                    patch.object(screen, "solo_panel", return_value=True), \
                    patch.object(screen, "ticket_cost", return_value=1), \
                    patch.object(dc, "badge", return_value="red"), \
                    patch.object(dc, "read_balances", return_value=(25,100)):
                result = s._filter_verified_blue_reward_rows
                self.assertNotIn(edge, result(rows))
                for bad in (rows[:4], rows+[word("2",46,y,17)], rows+[edge],
                            rows[:4]+[word("另一礼包",616,y,76)]+rows[5:]):
                    self.assertIn(edge,result(bad))
                for text in ("购买礼包","确认礼包","支付礼包","特惠礼包","价格","£12"):
                    extra = word(text,940,y,79)
                    self.assertIn(extra,result(rows+[extra]))
                with patch.object(screen,"ticket_cost",return_value=None):
                    self.assertIn(edge,result(rows))
                s.frame = frame.copy()
                s.frame[457+dy:496+dy,:82] = 0
                self.assertIn(edge,result(rows))
                s.frame = frame.copy()
                s.frame[y:y+24,:38] = 0
                self.assertIn(edge,result(rows))

    def test_long_condition_strip_ends_on_same_pixels_and_goals(self):
        import numpy as np
        from unittest.mock import Mock, patch
        from ma9_agent import daily_condition_event as dc
        from types import SimpleNamespace
        s = object.__new__(DailyConditionEventSession)
        s.args = SimpleNamespace(evidence=False)
        s.directory, s.vehicles = IMG_DIR, self.vehicles
        s.rows, s.record = [], Mock()
        s.event_title_zh = "节日"
        s.stable = Mock(return_value=(20, 30))
        def paint(i):
            s.frame = np.full((802,1280,3), i*40 % 250, np.uint8)
            s.page = i
        def move(start, end, duration):
            if start < end:
                paint(max(0,s.page-1))
            else:
                paint(min(10,s.page+1))
        def parse(*args):
            # Page 3 repeats the text of page 2 but is still in motion.
            k = str(2 if s.page==3 else s.page)
            return {k:[0,1]}, {k:{"locked":False}}
        s._scroll_cards = move
        with patch.object(dc,"parse_daily_condition_cards",side_effect=parse), \
                patch.object(screen,"ticket_cost",return_value=1):
            paint(8)
            self.assertEqual(set(s.scan_pages()),set(map(str,range(11)))-{"3"})
            self.assertEqual(s.page,10)
            s._scroll_cards = lambda start,end,duration: paint(s.page+1)
            with self.assertRaisesRegex(RuntimeError,"首屏"):
                s.scan_pages()
            s._scroll_cards = lambda start,end,duration: paint(0 if start<end else s.page+1)
            paint(0)
            with self.assertRaisesRegex(RuntimeError,"末页"):
                s.scan_pages()
            s.stable.side_effect = [(20,30),(19,30)]
            with self.assertRaisesRegex(RuntimeError,"余额"):
                s.scan_pages()

    def test_repeated_star_glint_needs_two_full_compatible_views(self):
        import numpy as np
        from unittest.mock import Mock, patch
        from ma9_agent import daily_condition_event as dc
        from ma9_agent.n74_cards import daily_star_column

        frame = np.zeros((720,1280,3),np.uint8)
        x = 283
        frame[244:269,x-15:x+15] = 255
        points = np.array([(0,-7),(2,-3),(7,-2),(4,2),(5,7),(0,5),(-5,7),(-4,2),(-7,-2),(-2,-3)])
        for y in (293,314,335):
            cv2.fillPoly(frame,[points+(x,y)],(0,220,240))
        self.assertEqual(daily_star_column(frame,x,mark_y=314,strict=True),3)
        symbol = dict(text="￥", box=[269,299,28,29], confidence=.54)
        title = dict(text="节日", box=[65,121,105,32], confidence=.98)
        for case in ("pass","weak_shape","high_score","price","confirm","new_price","balance","tickets",
                     "wrong_hub","changed_card","repeated_symbol","outside","missing"):
            with self.subTest(case=case):
                s = object.__new__(DailyConditionEventSession)
                s.frame, s.ctx, s.vehicles, s.directory = frame.copy(), None, (), IMG_DIR
                s.event_title_zh, s.n = "节日", 1
                s.condition_page, s.record = Mock(return_value=True), Mock()
                s._filter_verified_blue_reward_rows = lambda rows: rows
                raw = [title,dict(symbol,confidence=.81 if case=="high_score" else .54)]
                if case=="weak_shape":
                    s.frame[302:326,x-11:x+11] = 0
                    cv2.fillPoly(s.frame,[np.array([(x,307),(x+7,314),(x,321),(x-7,314)])],(0,220,240))
                    self.assertFalse(daily_star_column(s.frame,x,mark_y=314,strict=True))
                if case in ("price","confirm"):
                    raw.append(dict(text="60" if case=="price" else "确认",box=[300,300,27,20],confidence=.97))
                s.rows = raw
                def fresh(delay):
                    s.frame = s.frame.copy()
                    s.rows = raw
                    s.n += 1
                def alternate(ctx,image,roi):
                    self.assertEqual(roi,(0,0,1344,784))
                    self.assertTrue(np.array_equal(image[32:-32,32:-32],s.frame))
                    rows = [dict(title,box=[97,153,105,32],text="其他" if case=="wrong_hub" else "节日")]
                    if case=="new_price":
                        rows.append(dict(text="￥6",box=[350,310,44,22],confidence=.98))
                    if case=="repeated_symbol":
                        rows.append(dict(symbol,box=[301,331,28,29]))
                    if case=="outside":
                        rows.append(dict(symbol,box=[2,4,18,18]))
                    return [] if case=="missing" else rows
                s.read = Mock(side_effect=fresh)
                s.reader = Mock()
                s.reader.read.side_effect = alternate
                def switched(words,kind):
                    return int(words is not raw and case==kind)
                with patch.object(dc,"read_balances",side_effect=lambda f,w:(10,100+switched(w,"balance"))), \
                        patch.object(screen,"tickets",side_effect=lambda f,w,d:10-switched(w,"tickets")), \
                        patch.object(screen,"ticket_cost",return_value=1), \
                        patch.object(dc,"parse_daily_condition_cards",
                                     side_effect=lambda w,*args:({"完成比赛":[switched(w,"changed_card"),1]},{})):
                    if case=="pass":
                        self.assertEqual(s.stable(),(10,100))
                        self.assertEqual((s.read.call_count,s.reader.read.call_count),(2,2))
                        self.assertEqual(s.rows,[title])
                    else:
                        with self.assertRaises(RuntimeError):
                            s.stable()
                        if case in ("weak_shape","high_score","price","confirm"):
                            s.reader.read.assert_not_called()

    def test_star_symbols_only_request_two_clean_reads(self):
        from unittest.mock import Mock, patch
        from ma9_agent import daily_condition_event as dc
        from ma9_agent.n74_cards import daily_star_column
        import numpy as np
        s = object.__new__(DailyConditionEventSession)
        s.event_title_zh, s.n = "节日", 13
        s.frame = np.zeros((720,1280,3),np.uint8)
        x = 990
        # The first frame's weak symbol coincides with the second gold star.
        s.frame[244:269,x-15:x+15] = 255
        for y in (293,314,335):
            cv2.fillPoly(s.frame, [np.array([(x,y-7),(x+7,y),(x,y+7),(x-7,y)])], (0,220,240))
        self.assertEqual(daily_star_column(s.frame,x,mark_y=314),3)
        self.assertFalse(daily_star_column(s.frame,x,mark_y=310-7))
        star = dict(text="￥",box=[x-12,302,24,25],confidence=.703)
        s.record = Mock()
        s._filter_verified_blue_reward_rows = lambda r:r
        s.condition_page = Mock(return_value=True)
        with patch.object(dc,"read_balances",return_value=(10,100)), \
                patch.object(dc,"event_menu_warning",return_value=False), \
                patch.object(dc,"condition_dialog",return_value=False):
            for extra in ([], [dict(text="20",box=[x+15,302,28,25],confidence=.97)],
                          [dict(text="确认",box=[200,216,36,20],confidence=.99)]):
                s.rows = [star]+extra
                s.read = Mock(side_effect=lambda delay: setattr(s,"rows",[]))
                if extra:
                    with self.assertRaises(RuntimeError):
                        s.stable()
                    s.read.assert_not_called()
                else:
                    self.assertEqual(s.stable(),(10,100))
                    self.assertEqual(s.read.call_count,2)
            s.rows = [star]
            s.read = Mock()
            with self.assertRaises(RuntimeError):
                s.stable()
            self.assertEqual(s.read.call_count,7)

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
