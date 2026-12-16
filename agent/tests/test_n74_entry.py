"""The two season hero cards have different semantics despite sharing the CTA."""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent import n74_entry as entry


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

    def test_owl_never_grants_start_even_with_the_same_green_button(self):
        self.assertEqual(entry.panel(self.rows, self.frame), ("N74章节入口", (1100, 532)))
        self.rows[4]["text"] = "ASPARK OWL SP600"
        self.assertEqual(entry.panel(self.rows, self.frame), ("N74赛事卡", (212, 178)))
        self.rows[1]["text"] = "OTHER"
        self.assertIsNone(entry.panel(self.rows, self.frame))

    def test_ambiguous_title_wrong_mode_missing_rank_and_disabled_button(self):
        self.assertIsNone(entry.panel(self.rows + [self.rows[1]], self.frame))
        for index in (1, 2, 4, 5, 6, 7, 8):
            changed = [dict(r) for r in self.rows]
            changed[index]["confidence"] = 0.64
            self.assertIsNone(entry.panel(changed, self.frame))
        self.frame.fill(0)
        self.assertIsNone(entry.panel(self.rows, self.frame))

    def test_stable_inputs_only_and_no_second_start_when_chapter_is_missing(self):
        s = Mock(root=Path("."), images=Path("."), rows=self.rows, frame=self.frame, text="")
        s.title74.return_value = False
        with patch.object(entry, "navigation_template"), patch.object(
            entry, "route", return_value=("ready", "main_tabs")
        ), patch.object(entry.screen, "match", return_value=True), patch.object(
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
            with self.assertRaisesRegex(RuntimeError, "未确认进入"):
                entry.open_from_home(s)
            s.tap.assert_called_once_with(1100, 532, "N74章节入口")
