"""The two season hero cards have different semantics despite sharing the CTA."""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent import n74_entry as entry
from ma9_agent import navigation


def label(text, x, y):
    return dict(text=text, box=[x - 25, y - 10, 50, 20], confidence=0.99)


class SeasonEntryTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((720, 1280, 3), np.uint8)
        self.frame[510:551, 1017:1181] = (5, 245, 190)
        self.rows = [
            label("赛季赛事", 342, 664),
            label("HYUNDAI N VISI0N 74", 204, 105),
            label("称霸模式", 120, 171),
            label("ASPARK OWL SP600", 182, 310),
            label("HYUNDAI N VISION 74", 589, 124),
            label("称霸模式", 515, 210),
            label("章节1", 1134, 174),
            label("我的排名", 1113, 217),
            label("开始", 1103, 533),
        ]

    def season(self, clock="00:11:08:35"):
        self.frame.fill(0)
        self.frame[293:308, 1081:1095] = (73, 12, 230)
        self.frame[485:520, 961:1017] = (0, 225, 255)
        self.frame[495:526, 720:800] = (34, 27, 219)
        self.frame[495:526, 647:698] = 245
        return [
            label("赛季赛事", 342, 664), label("每日赛事", 580, 664), label("多人游戏", 790, 664),
            label("下一奖励：1888", 645, 180), label("速度纪元", 630, 112),
            label("HYUNDAI N VISION 74", 130, 315), label("称霸模式", 120, 375),
            label("更多赛事", 210, 549), label("进入", 1075, 504),
            label("赛事结束倒计时：", 833, 477), label(clock, 783, 518),
        ]

    def test_season_countdown_cannot_clear_any_other_risk(self):
        rows = self.season()
        from ma9_agent.common_popups import classify_common_popup
        self.assertEqual(entry.guard_reason(self.frame, rows), "forbidden_purchase_no_safe_dismiss")
        self.assertIsNone(classify_common_popup(rows, frame=self.frame).target)
        self.assertEqual(entry._season_clock(self.frame, rows), 40115)
        from popup_fixtures import paint_close
        stacked = self.frame.copy()
        paint_close(stacked, 1000, 190)
        self.assertIsNone(entry._season_clock(stacked, rows))
        for i in range(len(rows)):
            self.assertIsNone(entry._season_clock(self.frame, rows[:i] + rows[i+1:]))
        for word in ("取消", "￥", "充值", "购买", "是否", "并行存取", "价格", "其他设备", "授权", "不再显示"):
            extra = dict(label(word, 117, 139), confidence=.08)
            self.assertIsNone(entry._season_clock(self.frame, rows + [extra]), word)
        for x,y in ((655, 181), (209, 383), (399, 535), (720, 520), (1075, 481)):
            self.assertIsNone(entry._season_clock(self.frame, rows + [label("45", x, y)]))
        for clock in ("00:24:00:00", "00:08:63:15", "00:11:08:79", "00:11:08", "45"):
            self.assertIsNone(entry._season_clock(self.frame, self.season(clock)))
        for x, y in ((1088,300), (990,501), (663,519), (770,520)):
            self.season()
            self.frame[y-29:y+29, x-54:x+54] = 0
            self.assertIsNone(entry._season_clock(self.frame, rows))

    def test_clock_needs_three_consecutive_frames_and_only_allows_the_thumbnail(self):
        s = Mock(root=Path("."), images=Path("."), frame=self.frame)
        with patch.object(entry, "navigation_template"), patch.object(entry, "route") as route, \
                patch.object(entry.screen, "match", return_value=True), \
                patch.object(entry, "read_balances", return_value=(38, 217)) as wallet:
            for times in (("35","35","35"), ("32","33","34"), ("35","19","19"),
                          ("35","34","99"), ("35","99","33")):
                s.rows = self.season()
                values = iter(times[1:])
                s.read.side_effect = lambda t: setattr(s, "rows", self.season("00:11:08:"+next(values,times[-1])))
                s.rows[-1]["text"] = "00:11:08:"+times[0]
                with self.assertRaisesRegex(RuntimeError, "主页未连续确认"):
                    entry.open_from_home(s)
                s.tap.assert_not_called()
            s.rows = self.season()
            values = iter(["34","33"])
            s.read.side_effect = lambda t: setattr(s, "rows", self.season("00:11:08:"+next(values,"33")))
            wallet.side_effect = [(38,217),(38,217),(37,217)]
            with self.assertRaisesRegex(RuntimeError, "余额"):
                entry.open_from_home(s)
            s.tap.assert_not_called()
            wallet.side_effect = None
            values = iter(["34","33"])
            s.rows = self.season()
            with self.assertRaisesRegex(RuntimeError, "主页未连续确认"):
                entry.open_from_home(s)
            s.tap.assert_called_once_with(212, 383, "N74赛事卡")
            route.assert_not_called()

    def test_owl_never_grants_start_even_with_the_same_green_button(self):
        self.assertEqual(entry.panel(self.rows, self.frame), ("N74章节入口", (1100, 532)))
        self.rows[4]["text"] = "ASPARK OWL SP600"
        self.assertEqual(entry.panel(self.rows, self.frame), ("N74赛事卡", (212, 178)))
        self.rows[1]["text"] = "OTHER"
        self.assertIsNone(entry.panel(self.rows, self.frame))

    def test_clipped_season_tab_only_starts_passive_rechecks(self):
        for partial in ("", "赛赛事", "赛季事"):
            rows = [label(partial, 342, 664), label("每日赛事", 580, 664), label("多人游戏", 790, 664)]
            if not partial:
                rows.pop(0)
            s = Mock(root=Path("."), images=Path("."), rows=rows, frame=self.frame)
            with patch.object(entry, "navigation_template"), patch.object(entry, "route") as route, \
                    patch.object(entry, "guard_reason", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "主页未连续确认"):
                    entry.open_from_home(s)
                self.assertTrue(s.read.called)
                route.assert_not_called()
                s.tap.assert_not_called()
                s.rows = rows[:-1]
                self.assertFalse(entry.open_from_home(s))

    def test_ambiguous_title_wrong_mode_missing_rank_and_disabled_button(self):
        self.assertIsNone(entry.panel(self.rows + [self.rows[1]], self.frame))
        for index in (1, 2, 4, 5, 6, 7, 8):
            changed = [dict(r) for r in self.rows]
            changed[index]["confidence"] = 0.64
            self.assertIsNone(entry.panel(changed, self.frame))
        self.frame.fill(0)
        self.assertIsNone(entry.panel(self.rows, self.frame))

    def test_claim_tile_can_only_allow_home_navigation_from_verified_overview(self):
        rows = [label("HYUNDAI", 245, 82), label("N VISI0N 74", 300, 126),
                label("阶段10", 1000, 239), label("领取", 1000, 603)]
        rows += [label(f"章节{i}", 161, 161 + i * 105) for i in range(1, 5)]

        def check(data):
            return navigation._n74_stage_claim(self.frame, data, None, (1000, 603))

        with patch.object(navigation, "_home_icon", return_value=True), patch.object(
                navigation, "_back_arrow", return_value=True) as back:
            self.assertTrue(check(rows))
            for i in range(len(rows)):
                self.assertFalse(check(rows[:i] + rows[i+1:]))
            for text in ("确认", "比赛结果", "支付", "广告", "恭喜"):
                self.assertFalse(check(rows + [label(text, 610, 560)]))
            back.return_value = False
            self.assertFalse(check(rows))

    def test_stable_inputs_only_and_no_second_start_when_chapter_is_missing(self):
        s = Mock(root=Path("."), images=Path("."), rows=self.rows, frame=self.frame, text="")
        s.title74.return_value = False
        with patch.object(entry, "navigation_template"), patch.object(
            entry, "route", return_value=("ready", "main_tabs")
        ) as route, patch.object(entry.screen, "match", return_value=True), patch.object(
            entry, "guard_reason", return_value=None
        ), patch.object(
            entry, "read_balances"
        ) as wallet:
            wallet.side_effect = [(56, 123), (55, 123)]
            with self.assertRaisesRegex(RuntimeError, "余额"):
                entry.open_from_home(s)
            s.tap.assert_not_called()
            wallet.side_effect = None
            wallet.return_value = (56, 123)
            route.return_value = ("ready", "hub")
            with self.assertRaisesRegex(RuntimeError, "未确认进入"):
                entry.open_from_home(s)
            s.tap.assert_called_once_with(1100, 532, "N74章节入口")
