"""No hardware. A transient suspicion may delay navigation, never authorize input."""
from unittest import TestCase
from unittest.mock import patch
import test_mp_entry as ui
from ma9_agent.common_popups import classify_common_popup, dismiss_common_popups
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.navigation import recover_navigation, route
from ma9_agent.mp_runtime import _intro_observation
from ma9_agent.screen_risk import hub_price_recheck


def token(text="2元", score=.13234, box=(192,199,37,6)):
    return dict(text=text, confidence=score, box=list(box))


class NoticeTests(TestCase):
    def setUp(self):
        self.frame, self.hub = ui.hub()
        self.hub += [ui.word("1234", x, 380) for x in (210,495,780,1065)]
        self.hub += [token("精英", .99, (172,213,76,45)), token("小白",.99,(1029,197,73,39))]
        self.hub.append(ui.word("123+", 563, 27))
        self.banner = ui.word("你离开时所有车的汽油已加满！",670,640)
        self.ctrl = ui._FakeController()
        self.ctx = ui._FakeContext(self.ctrl)

    def replay(self, pages, stop=False):
        trace = {}
        seq = iter(pages)
        def sleep(_):
            if stop:
                self.ctx.tasker.stopping = True
        with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            ok = recover_navigation(self.ctx,ui.ROOT,"classic",capture=lambda _:self.frame,
                ocr=lambda *_:next(seq,pages[-1]),sleep=sleep,report=trace)
        self.assertEqual(self.ctrl.actions,[])
        return ok,trace

    def test_two_new_confirmations_after_obstruction(self):
        hub = self.hub
        ok,trace = self.replay([hub,hub+[self.banner],hub+[self.banner,token()],hub,hub])
        self.assertTrue(ok,trace)
        self.assertEqual([s["page"] for s in trace["steps"]],
                         ["ready","bottom_notice","recheck_price","ready","ready"])
        for goal in ("all","garage","gauntlet",ui.Event.TRIAL,ui.Event.WEEKEND):
            self.assertEqual(route(self.frame,hub+[self.banner],goal,None),("bottom_notice",None))

    def test_wait_only_never_whitelist(self):
        for weak in (token(),token("€",.149,(485,15,24,24)),token("￥",.48,(1058,177,18,17))):
            rows = self.hub+[weak]
            self.assertEqual(classify_common_popup(rows,frame=self.frame).reason,"unverified_spend")
            self.assertTrue(hub_price_recheck(rows,self.frame))
            ok,trace = self.replay([rows])
            self.assertFalse(ok)
            self.assertEqual(trace["reason"],"popup:unverified_price_persisted")
        self.assertFalse(self.replay([self.hub+[self.banner],self.hub],True)[0])

    def test_real_risk_not_deferred(self):
        for extra in ([token(score=.88)], [token(box=(192,199,37,18))],
                      [token(box=(600,500,37,6))], [token(),ui.word("30",235,200)],
                      [token(),ui.word("确认支付",500,320)], [token(),ui.word("充值",380,270)],
                      [token(),ui.word("其他设备登录",520,290)], [token(),ui.word("点券",460,365)]):
            rows = self.hub+[self.banner]+extra
            self.assertFalse(hub_price_recheck(rows,self.frame))
            with self.assertRaises(Halt):
                route(self.frame,rows,"classic",None)
        self.assertFalse(hub_price_recheck([token()],self.frame))

    def test_recovery_recaptures_without_consuming_popup_budget(self):
        for intro in (False,True):
            pages=iter([self.hub+[token()],self.hub+[self.banner],self.hub,self.hub])
            io=dict(capture_fn=lambda _:self.frame,ocr_fn=lambda *_:next(pages),sleep=lambda _:None)
            if intro:
                _,words,ok=_intro_observation(self.ctx,self.frame,next(pages),**io)
                self.assertTrue(ok)
                self.assertIs(words,self.hub)
            else:
                out=dismiss_common_popups(self.ctx,stop_on_spend=True,allow_settlement=True,max_rounds=1,**io)
                self.assertEqual((out.stop_reason,out.handled_count),("clean",0))
            self.assertEqual(self.ctrl.actions,[])
            self.assertIsNone(next(pages, None))

    def test_interrupted_clean_pair_or_changed_hub_still_denies_input(self):
        initial = self.hub+[token()]
        for last in ([*self.hub, token("￥40", .98)], [*self.hub, ui.word("购买", 655, 511)],
                     [r for r in self.hub if r["text"] != "对决"]):
            pages = iter([self.hub, last])
            _, _, ok = _intro_observation(self.ctx, self.frame, initial,
                capture_fn=lambda _: self.frame, ocr_fn=lambda *_: next(pages), sleep=lambda _: None)
            self.assertFalse(ok)
            self.assertEqual(self.ctrl.actions, [])

    def test_navigation_and_intro_bind_the_hub_and_both_balances(self):
        initial = self.hub+[token()]
        for last in ([dict(r, text="1,233+") if r["text"] == "1,234+" else r for r in self.hub],
                     [dict(r, text="22,346+") if r["text"] == "22,345+" else r for r in self.hub],
                     [r for r in self.hub if r["text"] not in ("1,234+", "22,345+")],
                     [r for r in self.hub if r["text"] != "对决"],
                     [*self.hub, ui.word("确认", 501, 376)]):
            ok, trace = self.replay([initial, self.hub, last])
            self.assertFalse(ok)
            self.assertEqual(len(trace["steps"]), 3)
            pages = iter([self.hub, last])
            _, _, ok = _intro_observation(self.ctx, self.frame, initial,
                capture_fn=lambda _: self.frame, ocr_fn=lambda *_: next(pages), sleep=lambda _: None)
            self.assertFalse(ok)
            self.assertEqual(self.ctrl.actions, [])

    def test_rookie_star_beside_closed_reward_needs_two_new_clean_frames(self):
        import numpy as np
        from types import SimpleNamespace
        from ma9_agent.common_popups import hub_reference
        from ma9_agent.daily_loot import Loot

        for h in (720,802):
            dy=(h-720)//2
            f, wallet = ui.screen(np.zeros((h,1280,3),np.uint8))
            f[h-90:h-35,690:810] = 255
            f[512+dy:544+dy,825:1025] = (15,202,251)
            for j, width in enumerate([2,2,3,6,12,12,10,8,8,8,8,4]):
                f[173+dy+j,639-width//2:639-width//2+width] = (121,192,225)
            base = [ui.word(t,x,y+dy) for t,x,y in (
                ("幽灵系列赛",355,419),("世界系列赛",355,456),("10天01小时",355,90),
                ("试驾挑战",640,418),("大师系列赛",640,455),("03天01小时",640,90),
                ("赛事结束",925,92),("奖励已就绪",925,480),("领取",925,528))]
            base.extend([*wallet,ui.word("多人",780,h-62),token("小白",.998,(600,193+dy,77,45))])
            glyph = token("￥",.17,(629,169+dy,17,17))
            rows = [*base,glyph]
            self.assertTrue(hub_price_recheck(rows,f))
            self.assertEqual(hub_reference(f,rows),hub_reference(f,base))
            self.assertIsNotNone(hub_reference(f,rows))
            self.assertEqual(classify_common_popup(rows,frame=f).kind.value,"forbidden_purchase")
            for bad in ([*base,dict(glyph,confidence=.80)],[*rows,ui.word("确认购买",300,301,.01)],
                        [*rows,ui.word("35",662,180+dy)], [w for w in rows if w["text"]!="领取"],
                        [dict(w,text="职业") if w["text"]=="小白" else w for w in rows]):
                self.assertFalse(hub_price_recheck(bad,f))
            def review(pages):
                state = SimpleNamespace(frame=f,rows=rows,ctx=self.ctx,n=0,record=lambda *_a,**_k:None)
                def read():
                    state.n += 1
                    state.rows = next(pages)
                state.read = read
                with patch("ma9_agent.daily_loot.wait_or_stop"):
                    return Loot._recheck_multiplayer_tab(state), state.n

            self.assertEqual(review(iter([base,rows,base,base])),(True,4))
            for pages in ([rows]*6,[base,[*base,ui.word("确认",505,530,.02)]],
                          [base,[dict(w,text="1,220+") if w["text"]=="1,234+" else w for w in base]]):
                with self.assertRaises(RuntimeError):
                    review(iter(pages))
            self.assertEqual(self.ctrl.actions,[])
            f[166+dy:193+dy,608:662] = 0
            self.assertFalse(hub_price_recheck(rows,f))

    def test_three_card_ranks_need_both_gold_stars_and_an_isolated_symbol(self):
        f, wallet = ui.screen(ui.blank())
        for x in (625, 654):
            for j, width in enumerate([2, 3, 3, 6, 13, 12, 10, 9, 8, 8, 8, 4]):
                f[172+j, x-width//2:x-width//2+width] = (121, 192, 225)
        base = [ui.word(t, x, y) for t,x,y in (
            ("多人",780,658), ("经典系列赛",355,419), ("世界系列赛",355,456),
            ("试驾挑战",640,418), ("大师系列赛",640,455), ("对决",925,415))]
        base.extend([*wallet, token("菜鸟", .998, (598,194,79,49))])
        glyph = token("￥", .691, (637,162,29,29))
        rows = [*base, glyph]
        self.assertEqual(classify_common_popup(rows,frame=f).kind.value, "forbidden_purchase")
        self.assertEqual(route(f,rows,"classic",None), ("recheck_price",None))
        seq = iter([base, rows, base, base])
        _, words, ok = _intro_observation(self.ctx, f, rows,
            capture_fn=lambda _:f, ocr_fn=lambda *_:next(seq), sleep=lambda _:None)
        self.assertTrue(ok)
        self.assertIs(words, base)
        self.assertIsNone(next(seq, None))
        self.assertEqual(self.ctrl.actions, [])
        for extra in (ui.word("45",679,176), ui.word("确认",598,550), ui.word("支付",640,420)):
            self.assertFalse(hub_price_recheck(rows+[extra],f))
        f[168:187,615:637] = 0
        self.assertFalse(hub_price_recheck(rows,f))
