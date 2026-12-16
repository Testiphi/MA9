"""Controller-only replays for a settings detour inside one paid BO5."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np

from gauntlet_replay import DailyReplay, Scene, word, opponents
from ma9_agent.gauntlet_daily_fsm import GauntletObservation, GauntletScreenState as Screen
from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen
from ma9_agent.gauntlet_drive_settings import pending_review, review_record
from ma9_agent.gauntlet_guard import GuardedHook
from ma9_agent.gauntlet_runtime_hooks import TDRaceHookState, _bind_race_strategy
from ma9_agent.race_strategy_schema import RaceStrategyCatalog
from test_gauntlet_bo5 import ACTIVE, PAIR, paint_start, result, ready, squad
from test_gauntlet_drive_settings import ControlScenes
import test_td_race_adapter as td


class AttackRecovery(ControlScenes):
    def setUp(self):
        super().setUp()
        self.catalog = RaceStrategyCatalog.from_payload(td.TDRaceAdapterLoopTest()._sample_strategy())
        self.enterContext(patch("ma9_agent.gauntlet_daily_fsm.observe_gauntlet_screen", self.observe))
        self.enterContext(patch("ma9_agent.gauntlet_drive_resume.season_buffer", return_value=False))
        self.boards = {}
        self.policy = replace(ACTIVE, max_steps=6, daily_blue_tickets=True, allow_coin_refresh=True)

    def observe(self, rows, **kwargs):
        key = rows[0]["text"]
        if key in self.boards:
            return self.boards[key]
        if key == "多人":
            return GauntletObservation(Screen.HOME_DUEL_CARD, "hub", home_duel_target=(924,414))
        return observe_gauntlet_screen(rows, **kwargs)

    def board(self, played=0, *, tickets=0, shift=0, cleared=False, outcomes=None, **opts):
        key = f"squad{len(self.boards)}"
        page = squad(outcomes or ["loss"]*played + ["pending"]*(5-played))
        page.attack_snapshot.update(complete=True, opponent_times=[30.,31.,32.,33.,34.+shift])
        self.boards[key] = replace(page, tickets_max=5, tickets_cur=tickets, ready_to_start=not cleared)
        icon = cv2.imdecode(np.frombuffer((self.nav/"home.png").read_bytes(),np.uint8),1)
        def draw(frame):
            paint_start(frame)
            frame[7:53,1227:1274] = icon
        return ready(key,paint=draw,extra=[word("完成",(1075,88,90,34))],**opts)

    def receipt(self, index=1, *, other=None, extra=()):
        return result(index, "失利", extra=[
            word("返回大厅",(130,630,140,38)), word(PAIR[0],(60,107,120,22)),
            word(PAIR[1],(252,107,119,22)),
            word(other or f"00:{29+index}.000",(374,213,140,33)),
            word("00:44.982",(730,213,140,33)), *extra],blue=None,coins=None)

    def qualifier(self, played=False, *, time="00:44.982", expanded=2):
        key = f"qual{len(self.boards)}"
        layout = dict(layout="qualifier", status="complete", diagnostics=dict(expanded_slot=expanded),
                      slots=[dict(slot=i, big=PAIR[0], small=PAIR[1], cell=[100*i-50,100*i+50])
                             for i in range(1,6)])
        self.boards[key] = GauntletObservation(
            Screen.QUALIFICATION_SETUP,"qualifier",ready_to_start=True,layout_result=layout)
        template = self.board()
        return ready(key,paint=template.paint,extra=[word(time,(56,430,87,26))] if played else [])

    def qualifying_result(self, n=1):
        return result(n,"已完成",extra=[word("返回大厅",(130,630,140,38)),
                    word(PAIR[0],(60,107,120,22)), word(PAIR[1],(252,107,119,22)),
                    word("00:44.982",(444,213,135,33))],blue=None,coins=None)

    def menus(self, keyboard=True):
        pages = (["hub","connection","options","keyboard","touch","options","touch","options","hub"]
                 if keyboard else ["hub","options","touch","options","hub"])
        return [self.scene(k) for k in pages for _ in range(2)] + [self.scene("hub")]

    def lobby(self, label="挑战", tickets=0):
        def draw(frame):
            self.scene("lobby").paint(frame)
            frame[644:716,975:1252] = (0,130,251)
        return Scene([word("对决"),word("防御"),word(label,(1082,665,67,39)),
                      word(f"{tickets}/5",(910,70,72,28))],paint=draw)

    def play(self, screens, *, block=(1,), policy=None, stop=None):
        self.ui = DailyReplay(screens)
        self.ui.stop_at = stop
        self.started = []
        hooks = TDRaceHookState()
        def driver(ctx, decision, *, guard, verify_return):
            slot = decision.metadata["race_slot"]
            _, binding = _bind_race_strategy(decision, hooks, self.catalog, ACTIVE.allow_strategy_statuses)
            self.started.append((slot,binding))
            verify_return()
            hooks.current_race_slot = slot-1
            if slot in block:
                guard.drive_blocked = "missing_buttons"
            return True
        return self.ui.run(policy=policy or self.policy, strategy_catalog=self.catalog,
                           race_runner_hook=GuardedHook(driver),budget_root=self.root/"config")

    def test_resume_the_remaining_four_without_a_ticket_or_finish_click(self):
        for entry in ([],[self.lobby()]*2):
            screens = ([self.board()]*2 + [self.receipt()]*2 + [self.board(1)]*2 + self.menus()
                       + entry + [self.board(1)]*2 + [self.receipt(i) for i in (2,2,3,3,4,4,5)])
            report = self.play(screens)
            self.assertEqual(self.started,[(i,"matched") for i in range(1,6)],report.stop_reason)
            self.assertEqual(report.status,"max_steps",report.stop_reason)
            self.assertTrue(report.history[2]["resumed_after_settings"])
            self.assertEqual(self.ui.clicks.count((200,649)),1)
            self.assertEqual(self.ui.clicks.count((518,189)),1)
            self.assertNotIn((1120,105),self.ui.clicks)
            self.assertIsNone(pending_review(self.root))
            self.assertFalse((self.root/"config").exists())

    def test_stop_at_first_receipt_restart_and_no_second_settings_loop(self):
        start = [self.board(tickets=4)]*2 + [self.receipt()]
        stopped = self.play(start,policy=replace(self.policy,one_race=True))
        self.assertEqual(stopped.stop_reason,"race_breakpoint")
        self.assertEqual(len(self.ui.clicks),1)
        self.assertEqual(review_record(self.root)["resume"]["board"]["tickets"],4)
        squad2 = self.board(1,tickets=4)
        report = self.play([self.receipt()]*2+[squad2]*2+self.menus(False)+[squad2]*2+
                           [self.receipt(2)],block=(2,))
        self.assertEqual(self.started,[(2,"matched")],report.stop_reason)
        self.assertEqual(report.status,"stop_safety_blocked")
        self.assertEqual(review_record(self.root)["resume"]["index"],2)
        self.assertNotIn((518,189),self.ui.clicks)
        self.assertEqual(self.ui.clicks.count((200,649)),1)

    def test_r3_restart_requires_complete_corresponding_first_race_history(self):
        first = self.receipt()
        report = self.play([self.board()]*2+[first],policy=replace(self.policy,one_race=True))
        folder = self.root/"debug"
        marker = dict(schema_version=1,pending=True,reason="missing_buttons")
        (folder/"gauntlet-drive-review.json").write_text(json.dumps(marker),encoding="utf8")
        last = dict(action="stop_safety_blocked",
                    observation=dict(bo5_race_kind="attack",bo5_race_index=1,bo5_race_won=False))
        log = dict(event="ma9_gauntlet_daily_run",status="stop_safety_blocked",
                   history=[report.history[0],last])
        (folder/"gauntlet_daily_run.json").write_text(json.dumps(log),encoding="utf8")
        bad = self.play([self.receipt(other="00:30.421")])
        self.assertEqual(bad.status,"stop_safety_blocked")
        self.assertFalse(self.ui.clicks)
        ok = self.play([first]*2+[self.board(1)]*2+self.menus()+[self.board(1)]*2+[self.receipt(2)],
                       policy=replace(self.policy,max_steps=2))
        self.assertEqual(self.started,[(2,"matched")],ok.stop_reason)
        self.assertIsNone(pending_review(self.root))

    def test_mismatched_receipt_never_leaves_result(self):
        for bad in (self.receipt(2),self.receipt(other="00:30.456"),
                    self.receipt(extra=[word("确认购买")])):
            self.fresh_account()
            report = self.play([self.board()]*2 + [self.receipt(),bad])
            self.assertEqual(report.status,"stop_safety_blocked",report.stop_reason)
            self.assertEqual(len(self.ui.clicks),1)
            self.assertEqual(pending_review(self.root),"missing_buttons")

    def fresh_account(self):
        # Each scenario starts with an independent simulated account.
        self.root = Path(self.enterContext(TemporaryDirectory()))
        shutil.copytree(self.nav,self.root/"resource/image/navigation")

    def test_mismatch_before_or_after_settings_blocks_start_and_all_payments(self):
        for bad in (self.board(1,shift=.001),self.board(1,tickets=1),self.board(),
                    self.board(1,cleared=True),self.board(1,coins=8999999),self.board(1,blue=32918),
                    self.board(outcomes=["win"]+["pending"]*4),self.lobby("挑战1"),
                    self.lobby(tickets=1),opponents(tickets=0)):
            self.fresh_account()
            report = self.play([self.board()]*2 + [self.receipt()]*2 + [self.board(1)]*2 +
                               self.menus() + [bad]*2)
            self.assertEqual(report.status,"stop_safety_blocked",report.stop_reason)
            self.assertEqual(self.started,[(1,"matched")])
            self.assertEqual(self.ui.clicks[-1],(924,414))
            self.assertIsNotNone(review_record(self.root)["resume"])
            self.assertFalse((self.root/"config").exists())

    def test_last_frame_before_start_must_still_have_identical_balance(self):
        report = self.play([self.board()]*2 + [self.receipt()]*2 + [self.board(1)]*2 +
                           self.menus() + [self.board(1),self.board(1,coins=8999999)])
        self.assertEqual(report.status,"stop_safety_blocked",report.stop_reason)
        self.assertEqual(self.ui.clicks[-1],(924,414))
        self.assertEqual(pending_review(self.root),"missing_buttons")

    def test_balance_changed_before_leaving_squad_for_settings(self):
        report = self.play([self.board()]*2+[self.receipt()]*2+[self.board(1,coins=8999900)])
        self.assertEqual(report.status,"stop_safety_blocked",report.stop_reason)
        self.assertIn("余额",report.stop_reason)
        self.assertEqual(self.ui.clicks[-1],(200,649))
        self.assertEqual(len(self.ui.clicks),2)

    def test_saved_attack_is_not_a_new_ticket_on_restart_or_across_days(self):
        for kind in ("attack","hub","lobby"):
            self.fresh_account()
            self.play([self.board()]*2+[self.receipt()],policy=replace(self.policy,one_race=True))
            with patch("ma9_agent.gauntlet_drive_resume.game_day",return_value="20000101"):
                blocked = self.play([self.board(1)])
                self.assertEqual(blocked.status,"stop_safety_blocked")
                self.assertFalse(self.ui.clicks)
            if kind == "lobby":
                screens = [self.lobby()]*2+self.menus()
            else:
                screens = ([self.board(1)]*2 if kind=="attack" else [])+self.menus()
            report = self.play(screens+[self.board(1)]*2+[self.receipt(2)],policy=replace(self.policy,max_steps=2))
            self.assertEqual(self.started,[(2,"matched")],report.stop_reason)
            self.assertNotIn((1115,684),self.ui.clicks)
            self.assertFalse((self.root/"config").exists())

    def test_no_attack_recovery_in_defense_preview_or_inspection(self):
        self.play([self.board()]*2+[self.receipt()],policy=replace(self.policy,one_race=True))
        for option in ("defense_only","inspect_only","lineup_only","one_race"):
            self.play([self.receipt()],policy=replace(self.policy,**{option:True}))
            self.assertFalse(self.started)
            self.assertFalse(self.ui.clicks)
            self.assertEqual(review_record(self.root)["resume"]["index"],1)

    def test_qualification_needs_progress_clocks_and_never_submits(self):
        active = replace(ACTIVE,defense_only=True,max_steps=3)
        initial = [self.qualifier()]*2 + [self.qualifying_result()]*2
        played = self.qualifier(True)
        report = self.play(initial+[played]*2+self.menus()+[played]*2+
                           [self.qualifying_result(2)],policy=active)
        self.assertEqual(report.status,"max_steps",report.stop_reason)
        self.assertEqual(self.started,[(1,"no_attack_slot"),(2,"no_attack_slot")])
        self.assertFalse(any(h.get("submitted") for h in report.history))
        self.assertIsNone(pending_review(self.root))
        for bad in (self.qualifier(), self.qualifier(True,time="00:44.981"),
                    self.qualifier(True,expanded=1),self.qualifier(True,time="00:00.000"),
                    Scene([word("重新开始资格赛1"),word("进度"),word("取消")])):
            self.fresh_account()
            report = self.play(initial+[bad]*2,policy=active)
            self.assertEqual(report.status,"stop_safety_blocked",report.stop_reason)
            self.assertEqual(len(self.ui.clicks),2)
            self.assertEqual(self.ui.clicks[-1],(200,649))

    def test_passive_loading_can_outlast_the_ordinary_return_timeout(self):
        splash = Scene([word("狂野车"),word("竞速传奇")],blue=None,coins=None)
        report = self.play([self.board()]*2 + [self.receipt()]*2 + [splash]*54 + [self.board(1)]*2 +
                           self.menus() + [self.board(1)]*2 + [self.receipt(2)],
                           policy=replace(self.policy,max_steps=3))
        self.assertEqual(self.started,[(1,"matched"),(2,"matched")],report.stop_reason)
        self.assertEqual(self.ui.clicks.count((200,649)),1)

    def test_stop_prevents_all_subsequent_observations_and_clicks(self):
        screens = [self.board()]*2 + [self.receipt()]*2 + [self.board(1)]*2 + self.menus() + [self.board(1)]*2
        for stop in (10,19,32,55,73):
            self.fresh_account()
            report = self.play(screens,stop=stop)
            self.assertEqual(report.status,"stopped",report.stop_reason)
            self.assertFalse(self.ui.leaks)
            self.assertLessEqual(len(self.started),1)
