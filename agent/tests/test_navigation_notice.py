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
        self.hub += [ui.word("123+", x, 27) for x in (563,738,910)]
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
            pages=iter([self.hub+[token()],self.hub+[self.banner],self.hub])
            io=dict(capture_fn=lambda _:self.frame,ocr_fn=lambda *_:next(pages),sleep=lambda _:None)
            if intro:
                _,words,ok=_intro_observation(self.ctx,self.frame,next(pages),**io)
                self.assertTrue(ok)
                self.assertIs(words,self.hub)
            else:
                out=dismiss_common_popups(self.ctx,stop_on_spend=True,allow_settlement=True,max_rounds=1,**io)
                self.assertEqual((out.stop_reason,out.handled_count),("clean",0))
            self.assertEqual(self.ctrl.actions,[])
