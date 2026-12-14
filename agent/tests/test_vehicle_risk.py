import json
from pathlib import Path
import unittest

import cv2
import numpy as np

from ma9_agent.common_popups import classify_common_popup
from ma9_agent.gauntlet_guard import Sample, require_clear, Halt
from ma9_agent.screen_risk import vehicle_risk_rows, risk_words


def word(text, x, y, confidence=.99):
    return dict(text=text, box=[x-13, y-12, 26, 24], confidence=confidence)


class VehicleRiskTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((720,1280,3), np.uint8)
        self.frame[:60] = 230
        for x in range(931,1172,48):
            cv2.circle(self.frame, (x,182), 11, (160,160,160), -1)
            cv2.circle(self.frame, (x,182), 3, (25,25,25), -1)
        self.rows = [word("性能分",997,119), word("最大速度",180,262), word("加速",155,328),
                     word("氮气",155,460), word("￥",1171,181,.48)]

    def test_repeat_geometry_required(self):
        for x in range(931,1172,48):
            for symbol in "￥£$€":
                rows = self.rows[:-1]+[word(symbol,x,183,.4)]
                self.assertEqual(vehicle_risk_rows(rows,self.frame),rows[:-1])
        self.frame[168:199,:1150] = 0
        self.assertIs(vehicle_risk_rows(self.rows,self.frame),self.rows)

    def test_never_erase_price_or_unverified_symbol(self):
        for row in [word("6.00",1135,180,.1), word("12元",1203,180,.1),
                    word("购买",630,420,.2),word("确认",600,500,.3),
                    word("£",400,500,.15),dict(text="30")]:
            rows = self.rows+[row]
            self.assertIs(vehicle_risk_rows(rows,self.frame),rows)
            with self.assertRaises(Halt):
                require_clear(Sample(self.frame,rows,None,None))
        for rows in (self.rows[1:],self.rows[:-1]+[word("￥",1171,182,.95)],
                     self.rows[:-1]+[word("￥",1171,240,.4)]):
            self.assertIs(vehicle_risk_rows(rows,self.frame),rows)
        self.frame[:60] = 0
        self.assertIs(vehicle_risk_rows(self.rows,self.frame),self.rows)


ARCHIVE = Path(__file__).resolve().parents[2]/"build/mp-1214-1048"


@unittest.skipUnless((ARCHIVE/"maafw.log").exists(), "private vehicle archive absent")
class VehicleReplay(unittest.TestCase):
    def test_real_ocr_and_controls(self):
        line = next(s for s in (ARCHIVE/"maafw.log").read_text("utf8").splitlines()
                    if "10:48:44.96" in s and "msg=Node.Recognition.Succeeded]" in s and "MPReadFull" in s)
        detail = json.JSONDecoder().raw_decode(line.split("[details=")[1])[0]
        rows = [dict(w,confidence=w["score"]) for w in detail["reco_details"]["detail"]["all"]]
        frame = cv2.imdecode(np.frombuffer(next(ARCHIVE.glob("*.png")).read_bytes(),np.uint8),1)
        self.assertEqual(risk_words(rows),("¥",))
        self.assertIsNone(classify_common_popup(rows,frame=frame,allow_settlement=True))
        require_clear(Sample(frame,rows,None,None))
        for label in ("12.00","确认支付","充值","补油","￥30","购买"):
            overlay = rows+[word(label,1135,180,.27)]
            self.assertIsNotNone(classify_common_popup(overlay,frame=frame,allow_settlement=True))
            with self.assertRaises(Halt):
                require_clear(Sample(frame,overlay,None,None))
        self.assertEqual(risk_words(rows),("¥",))
