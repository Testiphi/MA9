"""Huawei SDK interruption tests. Controllers and activity output are simulated."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import huawei_overlay as hms
from ma9_agent.navigation import recover_navigation
from ma9_agent.td_race_adapter import run_td_strategy_race
import test_mp_entry as ui
import test_td_race_adapter as td

TASK = """  * Task{a #394 type=standard A=10049:com.aligames.kuang.kybc.huawei U=0 visible=true visibleRequested=true}
    topResumedActivity=ActivityRecord{b u0 com.huawei.hwid/com.huawei.hms.runtimekit.stub.HMSKitStandardC2NETransparentActivity1 t394}"""
WORDS = [dict(text="□本应用今日不再展示", confidence=.992, box=[834,498,202,23])]


def mock_frame(checked, artwork):
    f = ui.blank()
    f[220:490,530:750] = artwork
    f[207:239,894:926] = np.repeat((hms._CLOSE*150)[:,:,None],3,axis=2)
    box = f[501:521,838:858]
    if checked:
        box[:] = (244,119,6)
        box[hms._TICK>0] = 235
    else:
        box[hms._EMPTY>0] = 180
    return f


class HuaweiTests(TestCase):
    def replay(self, pages, *, shell=TASK, stop=False, rows=WORDS):
        ctrl = ui._FakeController()
        ctrl.post_shell = lambda *args,**kwargs: SimpleNamespace(done=True,succeeded=True,get=lambda:shell)
        ctx = ui._FakeContext(ctrl)
        def page():
            return pages[min(len(ctrl.actions),len(pages)-1)]
        def wait(seconds):
            if stop and ctrl.actions:
                ctx.tasker.stopping = True
        report = {}
        with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            ok = recover_navigation(ctx,ui.ROOT,"classic",capture=lambda _:page(),
                ocr=lambda *_:ui.hub()[1] if not page().any() else rows,
                sleep=wait,report=report,interrupted=True)
        return ok,ctrl.actions,report

    def test_repeated_android_task_is_one_channel(self):
        task, focus = TASK.splitlines()
        duplicate = TASK + "\r\r\n    " + task
        self.assertTrue(hms.huawei_task(duplicate))
        self.assertTrue(hms.huawei_task(duplicate + "\n" + focus))
        self.assertFalse(hms.huawei_task(duplicate + "\n" + task.replace("#394", "#395")))
        self.assertFalse(hms.huawei_task(duplicate + "\n" + focus.replace("t394", "t395")))
        self.assertFalse(hms.huawei_task(task + "\n" + task))

    def test_two_ads_and_new_day(self):
        a,b,c,d = [mock_frame(v,n) for n in (45,170) for v in (False,True)]
        for _ in range(2):
            ok, clicks, report = self.replay([a,b,c,d,ui.blank()])
            self.assertTrue(ok,report)
            self.assertEqual(clicks,[("click",848,511),("click",910,223)]*2)
            self.assertEqual(report["huawei_closed"],2)
        self.assertEqual(self.replay([b,ui.blank()])[:2],(True,[("click",910,223)]))

    def test_no_toggle_retry_and_no_clickthrough(self):
        a,b = [mock_frame(v,100) for v in (False,True)]
        for pages,stop,expected in (([a],False,1),([a,b],True,1),([b],False,1),
                                    ([a,mock_frame(True,200)],False,1)):
            ok, clicks, _ = self.replay(pages,stop=stop)
            self.assertFalse(ok)
            self.assertEqual(len(clicks),expected)
        for task in ("",TASK.replace("huawei U","mi U"),TASK.replace("t394","t395"),TASK.replace("hwid","other")):
            self.assertEqual(self.replay([a],shell=task)[:2],(False,[]))

    def test_wrong_label_payment_account_and_unknown_checkbox(self):
        a = mock_frame(False,100)
        for rows in ([],[ui.word("今日不再提示",940,511)],WORDS+[ui.word("购买",500,320)],
                     WORDS+[ui.word("其他设备登录",500,300)]):
            self.assertEqual(self.replay([a],rows=rows)[:2],(False,[]))
        a[501:521,838:858] = (250,120,0)
        self.assertEqual(self.replay([a])[:2],(False,[]))

    def test_huawei_preference_needs_a_complete_aligned_line_and_no_consent(self):
        a, b = mock_frame(False, 45), mock_frame(True, 45)
        rows = [dict(text=text, box=[x,501,w,20], confidence=.98)
                for text,x,w in (("本应用",861,57),("今日",920,37),("不再",960,37),("展示",999,37))]
        self.assertEqual(self.replay([a,b,ui.blank()], rows=rows[::-1])[:2],
                         (True,[("click",848,511),("click",910,223)]))
        for fragment in ("隐私","协议","并行存取","续费","密码","订阅","权限","立即更新",
                         "CONSENT","AGREE","UPGRADE","SIGN IN","PAYMENT","ACCOUNT"):
            with self.assertRaisesRegex(hms.Halt, "hms_risk"):
                hms.observe(a, rows+[dict(text=fragment,confidence=.1)])
        for broken in (rows[1:], rows+[rows[-1]], rows+WORDS,
                       [dict(rows[0],confidence=.6)]+rows[1:],
                       [dict(rows[0],box=[843,501,51,20])]+rows[1:],
                       [dict(rows[0],box=[861,509,57,20])]+rows[1:]):
            with self.assertRaisesRegex(hms.Halt, "hms_label_unverified"):
                hms.observe(a, broken)
        with patch.object(hms, "is_forbidden_purchase_visual",return_value=True):
            self.assertEqual(self.replay([a,b,ui.blank()],rows=rows)[:2],(False,[]))

    def test_interrupted_drive_releases_touch_before_return(self):
        ctrl = td.FakeController([td._render_progress_frame(18)]*2+[mock_frame(False,100)])
        clock = td.FakeClock()
        result = run_td_strategy_race(td.FakeContext(ctrl),td.TDRaceAdapterLoopTest()._sample_strategy(),
            monotonic=clock.monotonic,sleep=clock.sleep,tick_interval_s=0)
        self.assertEqual((result.status,result.stop_reason),("interrupt","huawei_overlay"))
        self.assertEqual(ctrl.events[-1],("touch_up",1))
        self.assertFalse(result.lifecycle["result_confirmed"])

    def daily(self, pages, *, rows=WORDS, shell=TASK, pending=False, stop=False, run=None):
        from ma9_agent.daily_loot import Loot
        from ma9_agent.gauntlet_guard import Halt
        ctrl = ui._FakeController()
        ctrl.post_shell = lambda *a, **kw: SimpleNamespace(done=True, succeeded=True, get=lambda: shell)
        s = Loot(ui._FakeContext(ctrl), ui.ROOT, ui.ROOT)
        s.record, s.save, s.tap = Mock(), Mock(), Mock()
        s.refill = SimpleNamespace(pending=lambda: ["unverified"] if pending else [])
        # Simulate a controller which always recycles the same array.
        s.frame = ui.blank()

        def read(delay=0):
            if stop and ctrl.actions:
                raise RuntimeError("stop")
            s.frame[:] = pages[min(len(ctrl.actions), len(pages)-1)]
            s.rows = rows if s.frame.any() else []
            s.text = "".join(r["text"] for r in s.rows)

        s.read = read
        s.read()
        with patch("ma9_agent.gauntlet_guard.cancellable_sleep", return_value=lambda _: None):
            try:
                status = (run or Loot.dismiss_huawei)(s)
            except (Halt, RuntimeError) as exc:
                status = str(exc)
        s.tap.assert_not_called()
        return status, ctrl.actions

    def test_daily_preferences_on_loading_and_drive_interrupt_do_not_reissue_start(self):
        from ma9_agent.daily_loot import Loot
        a,b,c,d = [mock_frame(v,n) for n in (45,170) for v in (False,True)]
        pair = [("click",848,511),("click",910,223)]
        self.assertEqual(self.daily([a,b,c,d,ui.blank()]), (True,2*pair))
        self.assertEqual(self.daily([b,ui.blank()]), (True,pair[1:]))
        self.assertEqual(self.daily([a,b,ui.blank()],run=Loot.loading_map), ("loading interrupted",pair))

        def drive(s):
            s.start_race = Mock()
            s.bind_map = Mock(return_value=None)
            s.bound_map, s.schedule_match = {}, None
            s.baseline, s.trial = True, False
            result = Mock(status="interrupt", stop_reason="huawei_overlay")
            result.to_dict.return_value = {"status":"interrupt","race_started":False}
            with patch("ma9_agent.td_race_adapter.run_td_strategy_race", return_value=result), \
                    patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                finished = s.drive(None)
            s.start_race.assert_called_once_with()
            self.assertEqual(s.summary, result.to_dict.return_value)
            return finished

        self.assertEqual(self.daily([a,b,ui.blank()],run=drive), (False,pair))

    def test_daily_overlay_never_clicks_a_changed_ad_or_retry(self):
        a,b,c = mock_frame(False,45),mock_frame(True,45),mock_frame(True,170)
        tick = [("click",848,511)]
        self.assertEqual(self.daily([a,b], stop=True), ("stop",tick))
        self.assertEqual(self.daily([a]), ("hms_check_unconfirmed",tick))
        self.assertEqual(self.daily([a,c]), ("hms_changed",tick))
        self.assertEqual(self.daily([b]), ("hms_close_unconfirmed",[("click",910,223)]))
        self.assertEqual(self.daily([a], pending=True), ("hms_risk",[]))
        self.assertEqual(self.daily([a], shell=""), ("hms_channel_unverified",[]))
        for text in ("充值","并行存取","￥","登录","取消","确定支付","售价","授权"):
            self.assertEqual(self.daily([a],rows=WORDS+[dict(text=text,confidence=.01)]),
                             ("hms_risk",[]))

    @skipUnless((ui.ROOT/"build/hms-1214/checked.png").is_file(),"local captures only")
    def test_real_checked_and_unchecked(self):
        frames = [cv2.resize(cv2.imdecode(np.frombuffer((ui.ROOT/"build/hms-1214"/name).read_bytes(),
                     np.uint8),1),(1280,720)) for name in ("current.png","checked.png")]
        self.assertEqual(self.replay(frames+[ui.blank()])[:2],
                         (True,[("click",848,511),("click",910,223)]))
