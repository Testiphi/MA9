"""Expand geometry, anchored HUD probes and measured vehicle targets."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent.engine.car_picker.trial_vision import read_trial_top_tabs
from ma9_agent.models import League
from ma9_agent.mp_card_screen import scan_mp_viewport
from ma9_agent.mp_classic_screen import mp_car_list_league, read_mp_detail_status
from ma9_agent.td_hud_ultrawide import crop_ultrawide_hud_720p, is_race_hud_alive_ultrawide
from ma9_agent.viewport import ViewportLayout, action_layout, capture_canvas, template_scales, try_to_height_720p


def phone(width, left, right):
    frame = np.full((720, width, 3), 25, np.uint8)
    return capture_canvas(frame, safe_inset_left=left, safe_inset_right=right)[0]


class ExpandTests(TestCase):
    def test_landscape_canvas_and_inverse(self):
        for w, h in ((2480, 2200), (2176, 1812), (2048, 1536), (1280, 802),
                     (1920, 1080), (1600, 720), (1680, 720), (1020, 1000)):
            with self.subTest(raw=(w, h)):
                frame, layout = try_to_height_720p(np.full((h, w, 3), 25, np.uint8))
                ch, cw = frame.shape[:2]
                self.assertIsNotNone(action_layout(frame))
                self.assertEqual(cw, max(1280, round(w * 720 / h)))
                self.assertAlmostEqual(ch, max(720, h * 1280 / w), delta=1)
                self.assertEqual(layout.canvas_roi_to_raw((0, 0, cw, ch)), (0, 0, w, h))
                self.assertEqual(layout.point_to_canvas((1200, 650), "right", "bottom"), (cw - 80, ch - 70))
                scales = template_scales(ch)
                self.assertEqual(scales[0], 1.)
                self.assertAlmostEqual(scales[-1], ch / 720)
                self.assertAlmostEqual(scales[len(scales)//2] ** 2, scales[-1])
                self.assertEqual(template_scales(ch, rounded=True)[-1], round(ch / 720, 4))

    def test_portrait_square_and_outside_limits(self):
        for width, height in ((720, 1280), (1812, 2176), (1000, 1000), (1019, 1000), (2700, 1000)):
            frame = np.zeros((height, width, 3), np.uint8)
            with self.assertRaises(ValueError):
                ViewportLayout.from_frame(frame)
            self.assertIsNone(try_to_height_720p(frame)[0])
            self.assertIsNone(action_layout(frame))

    def test_measured_card_target(self):
        for w, h in ((418, 218), (438, 219), (454, 227), (527, 264), (690, 345)):
            frame = np.full((1066, 1280, 3), 30, np.uint8)
            x, y = 123, 240
            with patch("ma9_agent.mp_card_screen._detect_visible_card_boxes", return_value=[(x, y, w, h, True)]):
                card, = scan_mp_viewport(frame)["cards"]
            tx, ty = card.safe_target
            self.assertEqual((tx-x, ty-y), (round(.34*w), round(.61*h)))
            self.assertTrue(.30 <= (tx-x)/w <= .38 and .54 <= (ty-y)/h <= .68)


class UltrawideTests(TestCase):
    def test_shields_share_the_same_strip_and_exclude_each_other(self):
        for width, left, right, pitch in ((1600, 0, 0, 66), (1600, 78, 0, 63),
                                          (1680, 119, 0, 65), (1680, 0, 107, 66), (1720, 85, 43, 64)):
            with self.subTest(width=width, left=left, right=right):
                frame = phone(width, left, right)
                center = round((width + left - right)/2)
                tabs = [center + 168 + pitch*i for i in range(-4, 5)]
                if width == 1600 and left:
                    tabs = [744, 807, 871, 934, 998, 1061, 1125, 1188, 1252]
                for x in tabs[4:]:
                    frame[137:168, x-9:x+9] = (90, 110, 210)
                active = tabs[6]
                frame[181:187, active-19:active+19] = (90, 20, 240)
                bar = read_trial_top_tabs(frame)
                self.assertEqual(bar.active_index, 2)
                self.assertEqual([x for x, _ in bar.tab_centers], tabs[4:])
                self.assertIsNone(mp_car_list_league(frame))
                for x in tabs[:4]:
                    frame[137:168, x-9:x+9] = (90, 110, 210)
                self.assertFalse(read_trial_top_tabs(frame).present)
                self.assertEqual(mp_car_list_league(frame), League.ELITE)
                frame[192:206, active-19:active+19] = (90, 20, 240)
                self.assertIsNone(mp_car_list_league(frame))

    def test_right_td_does_not_read_start_as_off(self):
        for width, left, right in ((1600, 0, 0), (1680, 133, 0), (1680, 0, 121), (1720, 37, 84)):
            edge = width - right
            for state, offset in ((None, None), (True, 579), (False, 494)):
                frame = phone(width, left, right)
                frame[608:688, edge-385:edge-75] = (35, 245, 195)
                if offset:
                    x = edge - offset
                    frame[636:684, x:x+79] = (35, 245, 195)
                self.assertIs(read_mp_detail_status(frame, ()).touchdrive_on, state)

    def test_ocr_overrides_nominal_td_position(self):
        frame = phone(1680, 105, 0)
        frame[638:682, 990:1058] = (30, 245, 215)
        rows = [dict(text=t, confidence=.99, box=[x, 645, 36, 32]) for t, x in (("开", 1005), ("关", 1090))]
        self.assertIs(read_mp_detail_status(frame, rows).touchdrive_on, True)

    def test_hud_ignores_art_outside_safe_edges(self):
        width, left, right = 1680, 159, 201
        frame = phone(width, left, right)
        frame[40:74, 48:59] = frame[40:74, 68:79] = 250
        frame[105:145, -195:-10] = (85, 25, 238)
        self.assertEqual(is_race_hud_alive_ultrawide(frame), (False, False, 0, 0))
        frame[40:74, left+48:left+59] = frame[40:74, left+68:left+79] = 250
        edge = width - right
        frame[105:145, edge-290:edge-80] = (85, 25, 238)
        frame[270:291, left+182:left+224] = (20, 35, 230)
        frame[273:296, left+187:left+219] = (10, 195, 245)
        alive, pause, pink, rim = is_race_hud_alive_ultrawide(frame)
        self.assertTrue(alive and pause and pink >= 3 and rim >= 4)

    def test_hud_crop_positions_and_pillarbox_residual(self):
        raw = np.full((720, 1680, 3), 25, np.uint8)
        raw[:, :52] = raw[:, -20:] = 0
        frame, layout = capture_canvas(raw, safe_inset_left=117, safe_inset_right=95)
        self.assertEqual((layout.safe_inset_left, layout.safe_inset_right), (65, 75))
        for anchor, ref, expected in (("left", 80, 117+96), ("right", 1180, 1680-95-120),
                                      ("center", 640, (52+1660)//2)):
            frame[120:144, expected:expected+24] = 220
            patch_ = crop_ultrawide_hud_720p(frame[:, :, :3], 100, 120, ref, ref+20, anchor=anchor)
            self.assertTrue(np.all(patch_ == 220), anchor)

    def test_real_classic_capture(self):
        evidence = Path(__file__).resolve().parents[3] / "v02-integration/debug/v024"
        garage = cv2.imread(str(evidence / "M20mp_04.png"))
        detail = cv2.imread(str(evidence / "M20mp_07.png"))
        self.assertEqual(mp_car_list_league(garage), League.ELITE)
        self.assertIsNone(mp_car_list_league(detail))
        self.assertIs(read_mp_detail_status(detail, ()).touchdrive_on, True)
        cards = [c for c in scan_mp_viewport(garage)["cards"] if c.fully_visible]
        self.assertTrue(cards)
        for card in cards:
            x, y, w, h = card.box
            tx, ty = card.safe_target
            self.assertTrue(.30 <= (tx-x)/w <= .38 and .54 <= (ty-y)/h <= .68)
