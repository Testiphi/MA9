"""Read-only replays of Daily Goals and guarded input through a fake Android port."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from ma9_agent.daily_goal_rewards import (
    _CLIPBOARD_BODY, confirmed_claim, daily_goals_entry, read_daily_goals, run_daily_goals,
)
from ma9_agent.free_rewards import FreeRewardsReport
from ma9_agent.nav_index import ScreenObservation
from ma9_agent.viewport import ViewportLayout, bind_capture
from popup_fixtures import paint_close
from test_nav_geometry import word


def goals_view(width, height, *, label="领取", progress="50/50", count=5, color=(34, 216, 243)):
    frame = np.full((height, width, 3), 30, np.uint8)
    scale = (width-1280)/320
    dy = (height-720)//2
    close_x = round(1208+292*scale)
    claim_x = round(1148+284*scale)
    task_x = round(432+162*scale)
    task_right = task_x + 75
    button_y = 483+dy
    paint_close(frame, close_x, 110+dy, size=38)
    if label == "领取":
        frame[button_y-23:button_y+23, claim_x-100:claim_x+80] = color
    words = [
        word("成就", 144+round(120*scale), 112+dy),
        word("每日目标", 311+round(145*scale), 112+dy, width=80),
        word("每日目标", 145+round(85*scale), 211+dy, width=100),
        word("连环目标", task_x+50, 210+dy, width=100),
        word(f"还需完成{count}个目标", task_x+80, 267+dy, width=160),
        word("为俱乐部赢得经验", task_right, button_y-21, width=150),
        word(progress, task_x+33, button_y+21, width=66),
        word("前往", claim_x-160, button_y+98),
        word("观看广告", claim_x, button_y+98),
        word("领取", claim_x-330, button_y+125),
    ]
    if label:
        words.append(word(label, claim_x, button_y, width=64))
    layout = ViewportLayout.from_frame(frame, safe_inset_left=78 if width == 1600 else 0)
    bind_capture(frame, layout=layout)
    obs = ScreenObservation("missions.daily_goals", layout=layout, balances=(100, 200))
    return frame, words, obs


class DailyGoalRewardsTests(unittest.TestCase):
    def test_same_row_complete_gold_claim_and_pixel_close_across_three_aspects(self):
        for width, height in ((1280, 720), (1280, 800), (1600, 720)):
            with self.subTest(aspect=(width, height)):
                frame, rows, obs = goals_view(width, height)
                panel = read_daily_goals(frame, rows, obs)
                self.assertIsNotNone(panel)
                self.assertEqual([goal.title for goal in panel.goals], ["为俱乐部赢得经验"])
                self.assertEqual(panel.goals[0].progress, (50, 50))
                self.assertFalse(panel.bad_claim)
                self.assertTrue(read_daily_goals(frame, rows, obs).stable_with(panel))
                self.assertIsNone(read_daily_goals(np.full_like(frame, 30), rows, obs))
                for color in ((240, 240, 240), (0, 252, 166), (222, 130, 20)):
                    self.assertTrue(read_daily_goals(*goals_view(width, height, color=color)).bad_claim)

    def test_partial_progress_price_and_stale_switch_never_grant_a_claim(self):
        self.assertTrue(read_daily_goals(*goals_view(1600, 720, progress="49/50")).bad_claim)
        frame, rows, obs = goals_view(1600, 720)
        panel = read_daily_goals(frame, rows, obs)
        x, y = panel.goals[0].control.point
        for unknown in ("支付", "补票", "50", "跳过50", "确认"):
            after = read_daily_goals(frame, rows+[word(unknown, x-38, y, .10, width=32)], obs)
            self.assertTrue(after is None or not after.goals)
        self.assertIsNone(read_daily_goals(frame, rows, ScreenObservation("missions.season")))

    def test_clipboard_shape_separates_nearby_gold_header_buttons(self):
        frame = np.full((720, 1600, 3), 30, np.uint8)
        frame[0:72, 555:650] = (12, 194, 231)
        frame[0:72, 390:485] = (12, 194, 231)
        cv2.rectangle(frame, (413, 17), (455, 58), (0, 0, 0), -1)
        glyph = cv2.resize(_CLIPBOARD_BODY, (35, 36), interpolation=cv2.INTER_NEAREST)
        frame[22:58, 587:622][glyph > 0] = 0
        layout = ViewportLayout.from_frame(frame, safe_inset_left=78)
        bind_capture(frame, layout=layout)
        home = ScreenObservation("home.daily", has_top_bar=True, layout=layout)
        control = daily_goals_entry(frame, [], home)
        self.assertIsNotNone(control)
        self.assertEqual(control.point, (604, 40))
        self.assertIsNone(daily_goals_entry(frame, [word("购买", 605, 42, .2)], home))

    def test_claim_requires_panel_self_proof_without_depending_on_top_bar_balance(self):
        old = read_daily_goals(*goals_view(1600, 720))
        goal = old.goals[0]
        disappeared = read_daily_goals(*goals_view(1600, 720, label=""))
        advanced = read_daily_goals(*goals_view(1600, 720, label="", count=4))
        marked = read_daily_goals(*goals_view(1600, 720, label="已领取"))
        # Vanishing without '已领取' and without counter decrement is still rejected.
        self.assertFalse(confirmed_claim(old, disappeared, goal, reward_seen=True))
        # Counter decrement proves claim even when top-bar balances are unreadable (balance_rose=False).
        self.assertTrue(confirmed_claim(old, advanced, goal, reward_seen=False, balance_rose=False))
        self.assertTrue(confirmed_claim(old, marked, goal))
        self.assertFalse(confirmed_claim(old, old, goal, reward_seen=True, balance_rose=True))

    def test_task_title_can_contain_claim_or_shop_purchase_without_becoming_a_control(self):
        for title in ("从商店中领取卡牌包", "在传奇商店购买物品", "在商店购买1件物品"):
            with self.subTest(title=title):
                frame, rows, obs = goals_view(1280, 720)
                for row in rows:
                    if row["text"] == "为俱乐部赢得经验":
                        row["text"] = title
                panel = read_daily_goals(frame, rows, obs)
                self.assertFalse(panel.bad_claim)
                self.assertEqual([goal.title for goal in panel.goals], [title])
                # Right-button spend cue still strictly vetoes claiming.
                x, y = panel.goals[0].control.point
                vetoed = read_daily_goals(frame, rows + [word("购买", x - 38, y, .10, width=32)], obs)
                self.assertTrue(vetoed is None or not vetoed.goals)

    def test_runtime_handles_balance_free_decrement_and_safely_closes_on_uncertain_claim(self):
        for case in ("marked", "advanced_no_balance", "uncertain_closes", "uncertain_close_stuck"):
            with self.subTest(case=case), TemporaryDirectory() as folder:
                before = goals_view(1600, 720)
                panel = read_daily_goals(*before)
                if case == "marked":
                    after = goals_view(1600, 720, label="已领取")
                elif case == "advanced_no_balance":
                    after = goals_view(1600, 720, label="", count=4)
                else:
                    after = goals_view(1600, 720, label="")
                home = np.full((720, 1600, 3), 30, np.uint8), [], ScreenObservation("home.daily")
                stage = {"view": before}
                taps = []

                def click(x, y):
                    taps.append((x, y))
                    if (x, y) == panel.goals[0].control.point:
                        stage["view"] = after
                    elif case != "uncertain_close_stuck":
                        stage["view"] = home

                explorer = SimpleNamespace(root=Path(folder), observe=lambda **_: stage["view"],
                                           sleep=lambda _: None, stop_check=lambda: False,
                                           floor_balances=None, emit_log=lambda _: None, tap_canvas=click)
                report = FreeRewardsReport(mode="claim")
                run_daily_goals(SimpleNamespace(explorer=explorer, report=report, claiming=True))
                first = panel.goals[0].control.point
                self.assertEqual(taps, [first, panel.close.point])
                if case in ("marked", "advanced_no_balance"):
                    self.assertEqual(report.daily_goals_claimed, ["为俱乐部赢得经验"])
                    self.assertEqual(report.skipped_targets, [])
                    self.assertEqual(report.status, "completed")
                elif case == "uncertain_closes":
                    self.assertEqual(report.daily_goals_claimed, [])
                    self.assertEqual(report.skipped_targets, ["daily_goals"])
                    self.assertEqual(report.status, "completed")
                else:
                    self.assertEqual(report.daily_goals_claimed, [])
                    self.assertEqual(report.status, "nav_stalled")
