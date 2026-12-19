"""No device inputs. Initial navigation only owns the route to the requested MP page."""
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from test_mp_event_runtime import intro, screen, word
from test_mp_runtime import ROOT, _FakeContext, _FakeController
from ma9_agent.gauntlet_guard import DailyGuard, Halt
from ma9_agent.mp_entry import reach_multiplayer
from ma9_agent.mp_event_runtime import Event, EventSession


def blank():
    return np.zeros((720, 1280, 3), np.uint8)


def hub():
    return screen(blank(), ("多人", 780, 658), ("经典系列赛", 210, 420), ("对决", 1065, 413),
                  ("试驾挑战", 497, 416), ("大师系列赛", 497, 450), ("01天05小时", 497, 90),
                  ("无敌滑流", 780, 416), ("周末对决", 786, 226), ("周末系列赛", 782, 450),
                  ("01天05小时", 783, 90))


def reward():
    f = blank()
    f[620:680, 942:1172] = (16, 225, 186)
    return f, [word("比赛奖励", 200, 55), word("继续", 1052, 651)]


def special_unlock():
    f = blank()
    f[610:682, 604:910] = 245
    f[610:682, 950:1220] = (30, 239, 187)
    return f, [word("恭喜！", 129, 80), word("你已解锁", 119, 132), word("特殊赛事", 188, 196),
               word("稍后查看", 757, 644), word("带我去", 1084, 644)]


class EntryTests(TestCase):
    def replay(self, pages, goal, stop=False):
        ctrl = _FakeController()
        ctx = _FakeContext(ctrl)
        def page():
            return pages[min(len(ctrl.actions), len(pages)-1)]
        def wait(seconds):
            if stop:
                ctx.tasker.stopping = True
        with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            ok = reach_multiplayer(ctx, ROOT, goal, capture=lambda _: page()[0],
                                   ocr=lambda *_: page()[1], sleep=wait)
        return ok, ctrl.actions

    def test_club_milestone_needs_both_controls_and_the_left_label(self):
        from ma9_agent.mp_entry import route
        f = blank()
        f[556:644,293:614] = 250
        f[556:644,668:988] = (60,244,200)
        w = [word(t,x,y) for t,x,y in (("你的俱乐部达成了",638,93),("该里程碑!",632,126),
                                        ("稍后领取",452,598),("前往领奖",826,598))]
        self.assertEqual(route(f,w,"gauntlet",None), ("club_later",(452,598)))
        for rows in (w[:2],w[:-1],w+[word("确认",201,331,.01)],w+[word("稍后领取",403,589)]):
            self.assertEqual(route(f,rows,"gauntlet",None), ("animation",None))
        self.assertEqual(route(blank(),w,"gauntlet",None), ("animation",None))
        self.assertEqual(self.replay([(f,w),hub()], "all"), (True,[("click",452,598)]))
        self.assertEqual(self.replay([(f,w),hub()], "all", True), (False,[]))

    def test_unlock_only_defers_with_both_buttons_and_a_verified_caption(self):
        panel = special_unlock()
        self.assertEqual(self.replay([panel, hub()], "all"), (True, [("click", 757, 644)]))
        self.assertEqual(self.replay([panel, hub()], "all", True), (False, []))
        from ma9_agent.mp_entry import route
        frame, words = panel
        for goal in ("main", "all", "gauntlet"):
            self.assertEqual(route(frame, words, goal, None, waking=True), ("event_unlock_later", (757, 644)))
        for index in range(len(words)):
            self.assertIsNone(route(frame, words[:index] + words[index+1:], "all", None))
        for item in (word("稍后查看", 310, 650, .01), word("隐私协议", 122, 342, .01),
                     word("确定", 570, 333, .01), word("不再提示", 300, 422)):
            self.assertIsNone(route(frame, words + [item], "all", None))
        for start, end in ((600, 910), (950, 1220)):
            other = frame.copy()
            other[610:683, start:end] = 0
            self.assertIsNone(route(other, words, "all", None))

    def test_unlock_fresh_frame_must_still_be_free_and_show_the_same_button(self):
        frame, words = special_unlock()
        for fresh in (words + [word("购买", 55, 23, .01)], words + [word("￥", 1098, 52, .01)],
                      words + [word("连线失败", 80, 310, .01)],
                      words[:3] + [word("稍后查看", 1084, 644), word("带我去", 757, 644)]):
            ctrl = _FakeController()
            ctx = _FakeContext(ctrl)
            samples = iter((words, words, fresh))
            def next_words(*_):
                result = next(samples, None)
                if result is None:
                    ctx.tasker.stopping = True
                return result or []
            with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                ok = reach_multiplayer(ctx, ROOT, "all", capture=lambda _: frame,
                                       ocr=next_words, sleep=lambda _: None)
            self.assertFalse(ok)
            self.assertFalse(ctrl.actions)

    def test_prior_reward_wrong_event_home_tab_and_hub(self):
        f, words = intro(Event.TRIAL)
        f[:48, :58] = 255
        for x, y in ((32, 28), (42, 16), (42, 40)):
            f[y:y+4, x:x+4] = 0
        home = blank(), [word("多人", 780, 650), word("每日", 560, 650), word("俱乐部", 950, 650)]
        for goal in ("classic", "all", Event.WEEKEND):
            with self.subTest(goal=goal):
                ok, actions = self.replay([reward(), (f, words), home, hub()], goal)
                self.assertTrue(ok)
                self.assertEqual(actions, [("click", 1052, 651), ("click", 40, 30), ("click", 780, 650)])
        self.assertEqual(self.replay([(f, words)], Event.TRIAL), (True, []))

    def test_block_spend_unknown_match_and_stop(self):
        f, words = reward()
        for label in ("购买", "重新登录", "正在匹配"):
            self.assertEqual(self.replay([(f, words+[word(label, 400, 200)])], "all"), (False, []))
        self.assertEqual(self.replay([(blank(), [])], "all"), (False, []))
        self.assertEqual(self.replay([reward()], "all", True), (False, []))
        self.assertEqual(self.replay([reward()], "all"), (False, [("click", 1052, 651)]))

    def test_missing_wallet_may_settle_but_changed_wallet_stops(self):
        session = EventSession(Event.TRIAL, ROOT)
        f, rows = intro(Event.TRIAL)
        reads = iter([rows[2:], rows, rows])
        ctx = _FakeContext(_FakeController())
        session.guard = DailyGuard(ctx, lambda _: f, lambda *_: next(reads), lambda _: None, None)
        self.assertEqual(session._intro()[1].blue, 1234)
        session.guard.ocr_fn = lambda *_: [word("1,233+", 730, 25)]
        with self.assertRaises(Halt):
            session._entry_read("test")
        self.assertFalse(ctx.tasker.controller.actions)

    def test_home_recheck_survives_multimode_route_but_not_overlay(self):
        import cv2
        icon = cv2.imread(str(ROOT/"assets/resource/image/navigation/home.png"))
        f = blank()
        f[7:53,1227:1274] = icon
        rows = [word("升级",200,650),word("开始",1100,655),word("TOUCHDRIVE",870,627)]
        for goal in ("classic","gauntlet",Event.TRIAL):
            self.assertEqual(self.replay([(f,rows),hub()],goal),(True,[("click",1250,30)]))
        ctrl = _FakeController()
        ctx = _FakeContext(ctrl)
        seq = iter([rows,rows,rows+[word("购买", 615,410)]])
        with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            self.assertFalse(reach_multiplayer(ctx,ROOT,"classic",capture=lambda _:f,
                                               ocr=lambda *_:next(seq),sleep=lambda _:None))
        self.assertEqual(ctrl.actions,[])
