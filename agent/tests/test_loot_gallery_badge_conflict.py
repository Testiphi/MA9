"""A crop of one zero cannot overrule another amount on the gallery badge."""
import unittest

import numpy as np

from ma9_agent.engine.loot_pages import _resolve_loot_tile
from ma9_agent.viewport import capture_canvas
from test_ultrawide_cutout_loot import IMG_ROOT, _obs, _row, _stamp_template


def _card(wide):
    width, scale = (1600, 1.25) if wide else (1280, 1.)
    frame, _ = capture_canvas(np.full((720, width, 3), 24, np.uint8),
                              safe_inset_left=78 if wide else 0)
    x, y = width // 2, 560 if wide else 570
    if wide:
        frame[442:472, x - 101:x + 52] = (50, 40, 225)
    else:
        frame[482:509, x - 81:x + 41] = (50, 40, 225)
    _stamp_template(frame, "daily_events/promo_loot_card.png", x, y, scale=scale)
    badge = _stamp_template(frame, "daily_events/promo_free_ticket.png",
                            x + round(62 * scale), y - round(70 * scale), scale=scale)
    return frame, badge, (x, y)


def _zero_line(_frame, roi, *, model):
    return [_row(*roi, "0")]


class GalleryBadgeConflictTests(unittest.TestCase):
    def test_navigation_is_art_only_and_never_treats_a_badge_as_an_entry_or_a_start(self):
        from ma9_agent.engine.loot_pages import daily_gallery, _art_preview
        from test_ultrawide_cutout_loot import ROOT, _make_20_9_cutout_frame
        from unittest.mock import patch
        frame = _make_20_9_cutout_frame()
        _stamp_template(frame, "daily_events/tickets.png", 1420, 110)
        rows = [_row(1380, 195, 110, 30, "精选奖励"), _row(200, 650, 70, 34, "进入")]
        self.assertIsNone(_art_preview(_obs(frame, rows), IMG_ROOT))
        _stamp_template(frame, "daily_events/promo_loot_card.png", 620, 560, scale=1.18)
        with patch("ma9_agent.engine.loot_pages._resolve_loot_tile", side_effect=AssertionError("live ticket OCR")):
            for label in ("", "江今0", "40正", "今1", "2"):
                read = daily_gallery(_obs(frame, rows+[_row(670, 460, 45, 26, label)]), root=ROOT)
                self.assertEqual(read.controls["战利品卡片"].point, (620, 560))
                self.assertFalse({"战利品入口", "发车", "选车"} & read.controls.keys())
            for text in ("确认购买", "¥10", "充值30元"):
                read = daily_gallery(_obs(frame, rows+[_row(601, 370, 115, 36, text)]), root=ROOT)
                self.assertFalse(read and "战利品卡片" in read.controls)
        _stamp_template(frame, "daily_events/promo_loot_card.png", 1050, 560, scale=1.18)
        self.assertIsNone(_art_preview(_obs(frame, rows), IMG_ROOT))

    def test_missing_hub_zero_never_selects_a_car(self):
        from ma9_agent.engine.loot_pages import loot_hub
        from ma9_agent.engine.loot_flow import at_loot_hub
        from ma9_agent.engine.chart import Fail
        from types import SimpleNamespace as NS
        from test_ultrawide_cutout_loot import ROOT, _make_20_9_cutout_frame
        rows = [_row(96, 110, 220, 30, "每日车辆战利品"), _row(1140, 195, 130, 30, "俱乐部奖励"),
                _row(945, 195, 130, 30, "单人奖励"), _row(1410, 645, 96, 36, "比赛"), _row(300, 177, 44, 24, "今1")]
        read = loot_hub(_obs(_make_20_9_cutout_frame(), rows), root=ROOT)
        self.assertTrue(read.facts["cost_unconfirmed"])
        self.assertFalse(read.controls)
        self.assertIsInstance(at_loot_hub(NS(streak=3), read), Fail)

    def test_local_zero_must_not_replace_a_nonzero_or_extra_number(self):
        for wide in (False, True):
            frame, badge, _ = _card(wide)
            for label in ("今1", "２", "10", "40", "00", "两"):
                with self.subTest(wide=wide, label=label):
                    obs = _obs(frame, [_row(*badge, label)])
                    point, diag = _resolve_loot_tile(obs, IMG_ROOT, [], _zero_line)
                    self.assertTrue(diag["card_hit"] and diag["zero_badge"])
                    self.assertIsNone(point)
                    self.assertFalse(diag.get("zero_review"))

    def test_zero_and_border_bleed_still_resolve_to_the_same_card(self):
        for wide in (False, True):
            frame, badge, center = _card(wide)
            for label in ("今0", "今0PORT"):
                with self.subTest(wide=wide, label=label):
                    obs = _obs(frame, [_row(*badge, label)])
                    point, diag = _resolve_loot_tile(obs, IMG_ROOT, [], _zero_line)
                    self.assertEqual(point, center)
                    self.assertEqual(bool(diag.get("zero_review")), label.endswith("PORT"))
