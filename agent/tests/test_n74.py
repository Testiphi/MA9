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
