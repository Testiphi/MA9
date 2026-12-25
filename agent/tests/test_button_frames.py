"""A moving highlight may postpone a decision, never authorize a launch."""
import unittest

import numpy as np

from ma9_agent.button_frames import label_state
from ma9_agent.mp_classic_screen import _DETAIL_PLAY_TOKENS, detail_label_state
from ma9_agent.mp_detail_match import resolve_detail


class SweptButtonTests(unittest.TestCase):
    def sample(self, label="干始", *, score=.74, cover=0, height=720):
        f = np.zeros((height,1280,3), np.uint8)
        f[height-105:height-30,980:1240] = (6,246,175)
        left = 1110 - 10*len(label)
        x = left + cover*20
        f[height-100:height-42, x-2:x+20] = 250
        w = dict(text=label, box=[left,height-85,len(label)*20,30], confidence=score)
        return f,[w]

    def test_occlusion_only_requests_another_clean_pair(self):
        for h in (720,802):
            for value,cover in (("干始",0), ("开妨",1), ("PLXY",2), ("RACE",2)):
                frame, words = self.sample(value, height=h, cover=cover)
                if value == "RACE":
                    self.assertEqual(detail_label_state(frame, words, value), "complete")
                    continue
                self.assertEqual(label_state(value, _DETAIL_PLAY_TOKENS), "conflict")
                self.assertEqual(detail_label_state(frame, words, value), "fragment")
                detail = dict(play_button_text=value, title_match=True, touchdrive_on=True,
                              fuel_max=4, fuel_cur=1, rating=4461, blocked_reason=None)
                selection = dict(card=dict(rating=4461),detail=dict(fuel_cur=1,fuel_max=4))
                def decide(index):
                    return resolve_detail("unsafe_detail",detail,words,selection,[],None,index,frame=frame)
                self.assertEqual(decide(3).wait,"button_fragment")
                self.assertIsNone(decide(7).wait)
                self.assertEqual(decide(7).failure,"unsafe_detail")
                detail["blocked_reason"] = "currency_guard:price_on_play_button"
                self.assertIsNone(decide(3).wait)

    def test_sweep_never_masks_real_conflict_or_wrong_letter_position(self):
        for label in ("40","开始40","购买","¥始","确认","立即","X1","RAXX"):
            f,w = self.sample(label)
            self.assertEqual(detail_label_state(f,w,label),"conflict")
        for kw in (dict(cover=3),dict(cover=1),dict(score=.95),dict(score=.25)):
            f,w = self.sample(**kw)
            self.assertEqual(detail_label_state(f,w,"干始"),"conflict")
        f,w = self.sample()
        for prompt in ("充值","购买","确定","是否","¥6","网络异常","价格"):
            extra = dict(text=prompt, box=[402,392,64,29], confidence=.01)
            self.assertEqual(detail_label_state(f,w+[extra],"干始"),"conflict")
        self.assertEqual(detail_label_state(f,w+w,"干始"),"conflict")
        self.assertEqual(detail_label_state(f,[*w,dict(text="6",box=[1170,630,15,22],confidence=.03)],
                                            "干始"),"conflict")
