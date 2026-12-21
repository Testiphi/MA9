"""Strict same-frame home zone recognition tests."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent import duel_home_zone as zone


def frame(selected=True):
    image = np.zeros((720, 1280, 3), dtype=np.uint8)
    if selected:
        image[630:685, 690:810] = 255
    return image


def rows(label="赛区 V"):
    return [dict(text="世界系列赛", confidence=.997, box=[298, 443, 112, 24]),
            dict(text="对决", confidence=.996, box=[890, 391, 73, 40]),
            dict(text=label, confidence=.997, box=[893, 432, 68, 26])]


class HomeZoneTest(unittest.TestCase):
    def test_two_card_hub_requires_complete_zone_clocks_and_own_rank(self):
        from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen, _ranked_home_pair
        from ma9_agent.gauntlet_guard import Halt, Sample
        for width, height in ((1280,720),(1280,802),(1280,852),(1600,720)):
            dx, dy = (width-1280)//2, (height-720)//2
            def label(t,x,y):
                return dict(text=t, box=[x+dx-30,y+dy-10,60,20], confidence=.98)
            f = np.zeros((height,width,3),np.uint8)
            f[630+dy*2:685+dy*2,690+dx:810+dx] = 252
            w = [label("经典系列赛",497,414), label("世界系列赛",497,448),
                 label("对决",783,414), label("赛区V",783,448),label("04天17小时",497,91),
                 label("04天17小时",783,91),label("多人游戏",780,656+dy),label("第12名",497,243)]
            t = (783+dx,414+dy)
            with self.subTest(width=width,height=height):
                self.assertIsNone(zone.duel_home_rank(f,w,t))
                u = w+[label("未取得排名",783,243)]
                first = observe_gauntlet_screen(u,frame=f)
                self.assertEqual(first.home_layout_mode, "2_card")
                self.assertEqual(first.home_duel_target,t)
                sample = Sample(f,u,3200,150000)
                self.assertEqual(_ranked_home_pair(sample,first,sample,first),"unranked")
                ranked = w+[label("第45名",783,243)]
                other = Sample(f,ranked,3200,150000)
                self.assertEqual(_ranked_home_pair(other,first,other,first),"第45名")
                for bad in (ranked,u+[label("价格",70,110)],w,w+[label("第0名",783,243)],
                            u+[label("第45名",783,243)],u+[label("赛区IV",785,442)]):
                    with self.assertRaises(Halt):
                        _ranked_home_pair(sample,first,Sample(f,bad,3200,150000),first)
                with self.assertRaises(Halt):
                    _ranked_home_pair(sample,first,Sample(f,u,3199,150000),first)
                for i in range(7):
                    self.assertFalse(zone.observe_home_zone(f,ocr=u[:i]+u[i+1:])["zone_verified"])
                f[630+dy*2:685+dy*2,875+dx:1010+dx] = 245
                self.assertFalse(zone.observe_home_zone(f,ocr=u)["zone_verified"])

    def test_valid_v_iv_unicode_and_duplicate(self):
        for label, expected in (("赛区 V", "五区"), ("赛区Ⅳ", "四区")):
            with self.subTest(label=label):
                reading = zone.observe_home_zone(frame(), ocr=rows(label)+rows(label)[-1:])
                self.assertEqual(reading["selected_zone"], expected)
                self.assertTrue(reading["zone_verified"])

    def test_bad_labels_conflicts_and_anchors(self):
        for label in ("赛区VI", "赛区V1", "赛区", "V", "赛区 V 奖励"):
            with self.subTest(label=label):
                self.assertFalse(zone.observe_home_zone(frame(), ocr=rows(label))["zone_verified"])
        self.assertFalse(zone.observe_home_zone(frame(), ocr=rows()+rows("赛区IV")[-1:])["zone_verified"])
        self.assertFalse(zone.observe_home_zone(frame(), ocr=rows()[1:])["zone_verified"])
        misplaced = rows()
        misplaced[-1]["box"] = [100, 432, 68, 26]
        self.assertFalse(zone.observe_home_zone(frame(), ocr=misplaced)["zone_verified"])
        self.assertFalse(zone.observe_home_zone(frame(False), ocr=rows())["zone_verified"])
        self.assertFalse(zone.observe_home_zone(np.zeros((100,100,3), dtype=np.uint8), ocr=rows())["zone_verified"])

    def test_two_consecutive_frames_and_error_break(self):
        with patch.object(zone, "frame_of", side_effect=[frame(), frame(), frame()]), \
             patch.object(zone, "ocr_roi", side_effect=[rows(), rows("赛区IV"), rows("赛区IV")]), \
             patch.object(zone.time, "sleep"):
            reading = zone.read_stable_home_zone(object(), attempts=3)
        self.assertTrue(reading["stable"])
        self.assertEqual(reading["selected_zone"], "四区")
        with patch.object(zone, "frame_of", side_effect=[frame(), RuntimeError("bad"), frame()]), \
             patch.object(zone, "ocr_roi", side_effect=[rows(), rows()]), \
             patch.object(zone.time, "sleep"):
            self.assertFalse(zone.read_stable_home_zone(object(), attempts=3)["stable"])

    def test_invalid_budget_touches_no_context(self):
        for args in ({"attempts": True}, {"timeout": 31}, {"interval": -1}):
            with patch.object(zone, "frame_of") as capture:
                with self.assertRaises(ValueError):
                    zone.read_stable_home_zone(object(), **args)
                capture.assert_not_called()

    def test_weekend_four_card_layout_and_alignment(self):
        # Weekend 4-card layout: classic shifts left (x≈145), weekend series at card 3,
        # Duel card shifts right to card 4 (x≈1031, zone at x≈1030).
        rows_4 = [
            dict(text="世界系列赛", confidence=.995, box=[155, 443, 112, 24]),
            dict(text="周末系列赛", confidence=.990, box=[728, 443, 112, 24]),
            dict(text="对决", confidence=.996, box=[1031, 392, 72, 42]),
            dict(text="赛区 V", confidence=.997, box=[1032, 434, 68, 26]),
        ]
        reading = zone.observe_home_zone(frame(), ocr=rows_4)
        self.assertTrue(reading["zone_verified"])
        self.assertEqual(reading["selected_zone"], "五区")
        self.assertEqual(reading["evidence"]["layout_mode"], "4_card")
        self.assertGreaterEqual(reading["evidence"]["duel_card_center"][0], 1030)

        # Zone label horizontally misaligned with Duel card must be rejected
        misaligned = [
            dict(text="世界系列赛", confidence=.995, box=[155, 443, 112, 24]),
            dict(text="对决", confidence=.996, box=[1031, 392, 72, 42]),
            dict(text="赛区 V", confidence=.997, box=[860, 434, 68, 26]),
        ]
        self.assertFalse(zone.observe_home_zone(frame(), ocr=misaligned)["zone_verified"])


if __name__ == "__main__":
    unittest.main()
