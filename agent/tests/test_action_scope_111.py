"""Production-frame action boundaries after enabling immediate navigation."""
from dataclasses import replace
from unittest import TestCase

from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.engine.evidence import Control, Observation, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.menu_evidence import button_risk, navigation_modal
from ma9_agent.mp_classic_screen import read_mp_detail_status
from ma9_agent.viewport import bind_capture
from test_engine_pages import J50, shot


def word(value, x=1090, y=640):
    return {"text": value, "confidence": .97, "box": [x-35, y-13, 70, 26]}


class ScopeTests(TestCase):
    def setUp(self):
        self.frame = np.full((720, 1280, 3), 44, np.uint8)
        self.frame[:60] = 247
        self.frame[607:680, 985:1200] = (16, 243, 191)
        self.point = (1090, 640)
        self.obs = Observation(1, .1, self.frame, (word("继续"),))

    def verdict(self, obs, name="继续", effect=Effect.CONTINUE, *, hazard=False):
        read = PageRead(controls={name: Control(name, self.point, (110, 46))})
        seen = PageCatalog((PageSpec("panel", lambda _: read, modal=hazard, hazard=hazard),)).read(obs)
        gateway = Gateway(None, self.fail, None)
        gateway.tracker.push(seen)
        return gateway.review(name, effect).verdict

    def test_price_or_token_inside_button_never_advances(self):
        for cue in ("¥6", "￥6", "$6", "€6", "68元", "7円", "充值", "支付", "付款", "蓝币", "35"):
            with self.subTest(cue=cue):
                obs = replace(self.obs, rows=(*self.obs.rows, word(cue)))
                self.assertTrue(button_risk(obs, self.point))
                self.assertIsNot(self.verdict(obs), Verdict.SENT)
                self.assertIsNot(self.verdict(obs, "X", Effect.DISMISS, hazard=True), Verdict.SENT)
        blue = self.frame.copy()
        blue[620:644, 1124:1148] = (242, 117, 14)
        self.assertIsNot(self.verdict(replace(self.obs, frame=blue)), Verdict.SENT)

    def test_global_purchase_cues_and_foreground_dialog_veto_ordinary_controls(self):
        self.frame[430:490, 160:435] = 245
        self.frame[430:490, 740:1013] = (14, 216, 168)
        for cue in ("通行证", "车辆升星", "购买", "补充", "解锁", "蓝币", "充值", "刷新", "30"):
            with self.subTest(cue=cue):
                obs = replace(self.obs, rows=(*self.obs.rows, word(cue, 332, 115)))
                self.assertFalse(navigation_modal(obs))
                for label in ("探索赛事", "战利品卡片", "选车", "进入", "跳过"):
                    verdict = self.verdict(obs, label, Effect.OPEN)
                    if cue in ("购买", "补充", "充值"):
                        self.assertEqual(verdict, Verdict.HOLD)
                    else:
                        self.assertEqual(verdict, Verdict.SENT)
        dim = self.frame.copy()
        dim[:60] = 32
        no_text = replace(self.obs, frame=dim)
        self.assertFalse(navigation_modal(no_text))
        self.assertEqual(self.verdict(no_text), Verdict.SENT)
        confirm = replace(no_text, rows=(*no_text.rows, word("是否消耗蓝币", 640, 280)))
        self.assertTrue(navigation_modal(confirm))
        self.assertIsNot(self.verdict(confirm), Verdict.SENT)
        for prompt in ("支付方式", "确认付款", "收银台", "购买商品包", "掉落几率", "此包内可能包含的物品"):
            obs = replace(self.obs, rows=(*self.obs.rows, word(prompt, 640, 242)))
            self.assertIsNot(self.verdict(obs), Verdict.SENT, prompt)

    def test_lit_play_label_cannot_hide_blue_currency_on_a_real_detail_frame(self):
        frame, rows = shot(J50)
        self.assertTrue(read_mp_detail_status(frame, rows, require_verified_fuel=True).playable)
        blue = frame.copy()
        blue[632:651, 1153:1172] = (241, 128, 15)
        status = read_mp_detail_status(blue, rows, require_verified_fuel=True)
        self.assertFalse(status.playable)
        self.assertEqual(status.blocked_reason, "currency_guard:blue_token_on_play_button")

    def test_covered_target_is_blocked_even_for_a_claimed_close(self):
        frame = bind_capture(self.frame.copy(), overlay=(1060, 610, 1130, 667))
        obs = replace(self.obs, frame=frame)
        self.assertIsNot(self.verdict(obs), Verdict.SENT)
        self.assertIsNot(self.verdict(obs, "X", Effect.DISMISS, hazard=True), Verdict.SENT)
