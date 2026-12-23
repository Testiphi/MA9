"""An earned bundle needs all three cards, a stationary footer and exact wallet deltas."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent.common_popups import classify_common_popup
from ma9_agent.device_port import StoragePaths
from ma9_agent.mp_event_rewards import MilestoneCurrencies, classic_pack_target, _classic_receipt_page
from mp_promotion_fixtures import label, receipt


class CurrencyCards(TestCase):
    def setUp(self):
        self.store = StoragePaths.desktop(Path(__file__).resolve().parents[2])
        self.ctx = SimpleNamespace(storage=self.store, tasker=SimpleNamespace(stopping=False))
        self.row = dict(start_sent=True, entered=True, race_finished=True, result_confirmed=True,
                        result_evidence=["result_screen","settlement_ocr"], multiplier_declined=True)

    def image(self, height):
        base, rows, _ = receipt()
        frame = np.zeros((height,1280,3), np.uint8)
        frame[:140], frame[-140:] = base[:140], base[-140:]
        rows = rows[:2]+[label("继续",1153,height-62)]
        dy = (height-720)//2
        for i, val in enumerate(("88,888","88","28")):
            x = 74 + i*283
            key = "daily_events/award_token.png" if i else "navigation/loop/award_credits.png"
            art = cv2.imdecode(np.frombuffer((self.store.image_root/key).read_bytes(),np.uint8),1)
            y, left = 334 + dy - art.shape[0]//2, x+4-art.shape[1]//2
            frame[y:y+art.shape[0],left:left+art.shape[1]] = art
            rows.extend((label("蓝币" if i else "金币",x+80,224+dy),label(val,x,455+dy)))
        return frame,rows

    def verify(self, frame, labels, *, row=None, last=None):
        det = classify_common_popup(labels,frame=frame,allow_settlement=True)
        seen, evidence = [], {}
        def capture(_):
            seen.append(True)
            return frame.copy()
        def read(*_):
            return last if last is not None and len(seen)==2 else labels
        pt = classic_pack_target(self.ctx, row or self.row, frame, labels, det,
                                 capture_fn=capture, ocr_fn=read, sleep=lambda _:None, evidence=evidence)
        return pt,evidence.get("currencies"),len(seen)

    def test_three_original_observations_only_after_a_race(self):
        for h in (720,802):
            f,w = self.image(h)
            self.assertEqual(self.verify(f,w),((1153,h-62),MilestoneCurrencies(88888,(88,28)),2))
            det = classify_common_popup(w,frame=f,allow_settlement=True)
            self.assertIsNone(_classic_receipt_page(f,w,det,storage=self.store,carousel=True))
            for change in (dict(result_confirmed=False),dict(multiplier_declined=False),dict(purchase_guard=True),
                           dict(dynamic_reward_claimed=True),dict(milestone_pack_closed=True),dict(promotion_observed=True)):
                self.assertIsNone(self.verify(f,w,row=dict(self.row,**change))[0])
            for text in ("购买","确认","¥6","点券","领取","充值","继续","价格","蓝币"):
                self.assertIsNone(self.verify(f,w,last=w+[label(text,840,458,.01)])[0])
            for change in (dict(text="29"), dict(text="0"), dict(text="28元"),
                           dict(confidence=.94),dict(box=[555,462,36,20])):
                self.assertIsNone(self.verify(f,w,last=w[:-1]+[dict(w[-1],**change)])[0])
            for x in (4,287,570):
                damaged = f.copy()
                damaged[285+(h-720)//2:383+(h-720)//2,x:x+144] = 0
                self.assertIsNone(self.verify(damaged,w)[0])

    def test_wallet_includes_race_and_both_reward_denominations_exactly_once(self):
        award = MilestoneCurrencies(88888,(88,28))
        self.assertTrue(award.matches(39471,24358842,6720,39587,24454450))
        for a,b in ((39471,24454450),(39587,24365562),(39586,24454450),(39587,24454451),(None,None)):
            self.assertFalse(award.matches(39471,24358842,6720,a,b))
