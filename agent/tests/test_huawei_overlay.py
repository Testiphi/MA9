"""Huawei SDK interruption tests. Controllers and activity output are simulated."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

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

    def test_interrupted_drive_releases_touch_before_return(self):
        ctrl = td.FakeController([td._render_progress_frame(18)]*2+[mock_frame(False,100)])
        clock = td.FakeClock()
        result = run_td_strategy_race(td.FakeContext(ctrl),td.TDRaceAdapterLoopTest()._sample_strategy(),
            monotonic=clock.monotonic,sleep=clock.sleep,tick_interval_s=0)
        self.assertEqual((result.status,result.stop_reason),("interrupt","huawei_overlay"))
        self.assertEqual(ctrl.events[-1],("touch_up",1))
        self.assertFalse(result.lifecycle["result_confirmed"])

    @skipUnless((ui.ROOT/"build/hms-1214/checked.png").is_file(),"local captures only")
    def test_real_checked_and_unchecked(self):
        frames = [cv2.resize(cv2.imdecode(np.frombuffer((ui.ROOT/"build/hms-1214"/name).read_bytes(),
                     np.uint8),1),(1280,720)) for name in ("current.png","checked.png")]
        self.assertEqual(self.replay(frames+[ui.blank()])[:2],
                         (True,[("click",848,511),("click",910,223)]))
