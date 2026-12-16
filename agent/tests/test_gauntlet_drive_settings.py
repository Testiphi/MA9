"""The settings detour is allowed only after a recorded control failure."""
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from gauntlet_replay import DailyReplay, Scene, word
from ma9_agent.gauntlet_drive_settings import pending_review, request_review, review_controls
from ma9_agent.gauntlet_guard import DailyGuard, Halt
from test_gauntlet_bo5 import ACTIVE, ready, result


class ControlScenes(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.nav = self.root / "resource/image/navigation"
        self.nav.mkdir(parents=True)
        source = Path(__file__).resolve().parents[2] / "assets/resource/image/navigation"
        for name in ("home.png","settings.png"):
            shutil.copyfile(source/name,self.nav/name)
        self.enterContext(patch("ma9_agent.mp_runtime._emit_mp_gui_log"))

    def scene(self, page, *, extra=(), blue=32919):
        def tag(text,x,y):
            return word(text,(x-25,y-11,50,22))
        tabs = [tag("游戏选项",137,96),tag("连接",313,179),tag("游戏设置",639,179),tag("游戏信息",964,179)]
        mode = [tag("操作",83,106),tag("触摸屏",518,189),tag("键盘",760,189)]
        rows = {
            "hub":[tag("多人",798,655),tag("对决",924,414)],
            "lobby":[tag("防御",790,660)],
            "board":[tag("选择对手",106,110)],
            "options":tabs+[tag("操作",412,431),tag("家长信息",867,431),tag("声音和显示",411,345)],
            "connection":tabs+[tag("客户服务",357,338),tag("退出",785,338)],
            "keyboard":mode+[tag("键盘",479,279),tag("智能操作",479,319),tag("QWERTY",793,658),tag("AZERTY",1079,659)],
            "manual":mode+[tag("手动",799,328)],
            "touch":mode+[tag("智能操作",208,300),tag("点击",529,295),tag("倾斜",1171,294)],
        }[page]
        icon = cv2.imdecode(np.frombuffer((self.nav/("settings.png" if page=="hub" else "home.png")).read_bytes(),np.uint8),1)
        def paint(frame):
            frame[7:53,1227:1274] = icon
            if page!="hub":
                frame[:48,:58] = 255
                for x,y in ((32,28),(42,16),(42,40)):
                    frame[y:y+4,x:x+4] = 0
            lime = (0,231,181)
            if page in ("keyboard","manual"):
                frame[164:215,645:877] = lime
                frame[588:603,326:630] = lime
                frame[256:339,403:535] = lime
            if page=="touch":
                frame[164:215,400:635] = lime
                frame[588:603,53:360] = lime
                frame[270:321,122:266] = lime
        return Scene(rows+list(extra),blue=blue,paint=paint)


class DriveSettings(ControlScenes):
    def replay(self, pages, *, mark=True, stop=None):
        def classify(s):
            first = s.words[0]["text"]
            page = {"多人":"home_duel_card","防御":"ranked_lobby","选择对手":"challenge_opponents"}.get(first,"unknown")
            return SimpleNamespace(screen=SimpleNamespace(value=page),popup=None,tickets_cur=3,tickets_max=5,gloves_cur=5)
        if mark:
            request_review(self.root,"missing_buttons")
        self.ui = DailyReplay([self.scene(page) if isinstance(page,str) else page for page in pages for _ in range(2)])
        self.ui.stop_at = stop
        io = DailyGuard(self.ui,self.ui.capture,self.ui.ocr,self.ui.sleep,None)
        first = io.read("observe")
        return review_controls(io,first,classify(first),classify,self.root)[1]

    def test_single_tab_switch_and_read_back_before_reentry(self):
        for start in ([],["lobby"],["board","lobby"]):
            pages = start+["hub","connection","options","keyboard","touch","options","touch","options","hub"]
            self.assertTrue(self.replay(pages))
            self.assertEqual(self.ui.clicks,[(38,30)]*len(start)+[(1250,30),(639,179),(412,431),
                                                                  (518,189),(38,30),(412,431),(38,30),(38,30)])
            self.assertIsNone(pending_review(self.root))
            self.assertFalse((self.root/"config").exists())

    def test_no_request_no_settings_and_existing_touch_is_preserved(self):
        with self.assertRaises(Halt):
            self.replay(["hub"],mark=False)
        self.assertEqual(self.ui.clicks,[])
        self.assertFalse(self.replay(["hub","options","touch","options","hub"]))
        self.assertEqual(self.ui.clicks,[(1250,30),(412,431),(38,30),(38,30)])
        self.assertIsNone(pending_review(self.root))
        ui = DailyReplay([ready(),ready(),result(1),result(1),result(2)])
        report = ui.run(policy=ACTIVE,budget_root=self.root/"config",race_runner_hook=lambda *_: True)
        self.assertNotIn((1250,30),ui.clicks)
        self.assertNotIn("review_touch_controls",[h["action"] for h in report.history])

    def test_no_switch_on_price_prompt_changed_balance_or_manual_mode(self):
        for bad in (self.scene("keyboard",extra=[word("确认购买")]),self.scene("keyboard",blue=32819),
                    self.scene("keyboard",extra=[word("取消")]),"manual"):
            with self.assertRaises(Halt):
                self.replay(["hub","options",bad,bad,bad])
            self.assertEqual(self.ui.clicks,[(1250,30),(412,431)])
            self.assertEqual(pending_review(self.root),"missing_buttons")

    def test_changed_controls_must_survive_reopening_and_stop_is_immediate(self):
        with self.assertRaises(Halt):
            self.replay(["hub","options","keyboard","touch","options","keyboard","keyboard","keyboard"])
        self.assertEqual(self.ui.clicks.count((518,189)),1)
        self.assertEqual(pending_review(self.root),"missing_buttons")
        with self.assertRaisesRegex(Halt,"tasker_stopping"):
            self.replay(["hub","options","keyboard"],stop=5)
        self.assertEqual(self.ui.clicks,[])
        self.assertEqual(self.ui.leaks,[])
