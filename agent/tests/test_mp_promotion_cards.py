"""No input backend. A mixed receipt must be distinct from every page already closed."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

import numpy as np

from ma9_agent.common_popups import classify_common_popup
from ma9_agent.device_port import StoragePaths
from ma9_agent.mp_event_rewards import classic_receipt_target
from mp_promotion_fixtures import label, receipt


def proof():
    return dict(result_confirmed=True, race_finished=True, entered=True, start_sent=True,
                result_evidence=["result_screen","settlement_ocr"], player_league="翡翠",
                lobby=dict(league="翡翠",league_source="rating_threshold"),
                multiplier_declined=True, league_preview_closed=True, promotion_observed=True,
                promotion_claimed=True, promotion_claims=["钻石"])


def page(number, height=720):
    original, rows, _ = receipt()
    rows = rows[:3]
    frame = np.zeros((height,1280,3),np.uint8)
    frame[:140] = original[:140]
    frame[-140:] = original[-140:]
    rows[2] = label("继续",1153,height-62)
    offset = (height-720)//2
    for i, amount in enumerate((0,40,40) if number == 1 else (120,120,0)):
        x = 74+283*i
        rows.extend([label("史诗卡牌",x,192+offset),label("图纸",x+84,224+offset),
                     label("x3" if amount == 120 else "x1",x+76,249+offset)])
        if not amount:
            rows.append(label("10/36" if number == 1 else "8/35",x+16,516+offset))
            continue
        rows.extend([label("交易价格:",x,504+offset),label(str(amount),x+4,528+offset)])
        stamp = frame[521+offset:536+offset,x-20:x-5]
        stamp[:] = (55,30,240)
        stamp[2:5,3:13] = stamp[5:13,7:9] = 0
    return frame,rows


class MixedPages(TestCase):
    def verify(self, row, image, labels, *, price=False, line="40", first=None, last=None, move=False,
               clears=False):
        ctx = SimpleNamespace(storage=StoragePaths.desktop(Path(__file__).resolve().parents[2]),
                              tasker=SimpleNamespace(stopping=False))
        evidence = {}
        raw = [dict(w) for w in labels]
        if price:
            amount = next(w for w in raw if w["text"]=="40")
            amount.update(text="£40",confidence=.794)
            amount["box"] = [331,514+(image.shape[0]-720)//2,55,28]
        seen = []
        def grab(_):
            fresh = image.copy()
            if move and len(seen)==2:
                fresh[520:540,330:352] = 0
            seen.append(fresh)
            return fresh
        def read(_,f,roi):
            if last and len(seen)==(3 if price else 2):
                return last
            return raw if not clears and any(x is f for x in seen) else labels
        initial = first or raw
        det = classify_common_popup(initial,frame=image,allow_settlement=True)
        target = classic_receipt_target(
            ctx,row,image,initial,det,capture_fn=grab,ocr_fn=read,sleep=lambda _:None,evidence=evidence,
            read_line=lambda f,roi:[dict(text=line,confidence=.99,box=list(roi))])
        self.assertLessEqual(len(seen),3)
        return target,evidence.get("diamond_page"),len(seen)

    def test_two_disjoint_pages_cannot_be_reissued(self):
        row = proof()
        second = dict(row,promotion_receipt="cards",promotion_receipts=["cards"],diamond_pages=[1])
        for h in (720,802):
            a,b = page(1,h),page(2,h)
            self.assertEqual(self.verify(row,*a),((1153,h-62),1,2))
            self.assertIsNone(self.verify(row,*b)[0])
            self.assertIsNone(self.verify(dict(row,diamond_pages=[1]),*a)[0])
            self.assertEqual(self.verify(second,*b),((1153,h-62),2,2))
            self.assertIsNone(self.verify(second,*a)[0])
            for changed in (dict(diamond_pages=[]),dict(promotion_receipts=["cards","cards"]),
                            dict(purchase_guard=True),dict(promotion_claims=["黄金"]),dict(result_confirmed=False)):
                self.assertIsNone(self.verify(dict(second,**changed),*b)[0])

    def test_disputed_red_t_requires_a_fresh_triple_and_exact_original_amount(self):
        for h in (720,802):
            f,labels = page(1,h)
            self.assertEqual(self.verify(proof(),f,labels,price=True),((1153,h-62),1,3))
            self.assertEqual(self.verify(proof(),f,labels,price=True,clears=True),((1153,h-62),1,3))
            self.assertIsNone(self.verify(proof(),f,labels,price=True,clears=True,line="400")[0])
            for extra in ("6","1折","兑换","£","T40"):
                noise = labels+[label(extra,379,529+(h-720)//2,.15)]
                self.assertIsNone(self.verify(proof(),f,noise)[0])
                self.assertIsNone(self.verify(proof(),f,noise,price=True)[0])
            for bad in ("", "4", "400", "£40", "0元"):
                self.assertIsNone(self.verify(proof(),f,labels,price=True,line=bad)[0])
            for danger in ("确认","取消","¥6","价格","领取","购买","£40","继续"):
                changed = labels+[label(danger,750,560,.01)]
                self.assertIsNone(self.verify(proof(),f,labels,price=True,last=changed)[0])
                self.assertIsNone(self.verify(proof(),f,labels,first=changed)[0])
        f,labels = page(1)
        self.assertIsNone(self.verify(proof(),f,labels,price=True,move=True)[0])
        f[520:540,330:352] = 0
        self.assertIsNone(self.verify(proof(),f,labels,price=True)[0])
