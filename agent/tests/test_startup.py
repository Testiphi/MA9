"""Offline startup replay. Never connects a controller."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import test_mp_entry as ui
import test_td_race_adapter as td
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.navigation import recover_navigation
from ma9_agent.startup import JoinRace, ScreenState, wake_and_prepare
from ma9_agent.td_race_adapter import run_td_strategy_race


class StartupTests(TestCase):
    def setUp(self):
        self.ctrl = ui._FakeController()
        self.ctx = ui._FakeContext(self.ctrl)
        self.trace = {}
        self.gui=self.enterContext(patch("ma9_agent.mp_runtime._emit_mp_gui_log"))

    def menu(self, shade=10, home=True):
        from ma9_agent.navigation import navigation_template
        f=ui.blank()
        f[100:550]=shade
        f[:48,:58]=255
        for x,y in ((32,28),(42,16),(42,40)):
            f[y:y+4,x:x+4]=0
        if home:
            f[7:53,1227:1274]=navigation_template(ui.ROOT)
        f[620:690,950:1210]=(16,225,186)
        return f,[ui.word("练习",70,100),ui.word("你的最佳用时",450,515),ui.word("继续",1103,670)]

    def navigate_menus(self,pages,**options):
        def capture(_):
            self.page=pages[min(len(self.ctrl.actions),len(pages)-1)]
            return self.page[0]
        return recover_navigation(self.ctx,ui.ROOT,"main",startup="smart",report=self.trace,
                                  capture=capture,ocr=lambda *_:self.page[1],sleep=lambda _:None,**options)

    def test_practice_continue_is_not_settlement(self):
        self.assertTrue(self.navigate_menus([self.menu(),ui.hub()]),self.trace)
        self.assertEqual(self.ctrl.actions,[("click",1250,30)])
        self.assertIn("练习选图页（左上返回、右上主页、右下继续）",self.gui.call_args.args[1])

    def test_cup_home_only_after_three_stable_reward_and_balance_checks(self):
        from test_daily_events import cup, paste, row
        from ma9_agent.navigation import route, navigation_template
        f, w = cup()
        f[:60] = self.menu()[0][:60]
        paste(f, "tickets", 1076, 90)
        paste(f, "cost_one", 230, 176)
        w += [row("单人奖励", 805, 200), row("3/10", 1160, 104), row("比赛", 1095, 659)]
        with self.assertRaises(Halt):
            route(f, w, "daily", navigation_template(ui.ROOT))
        with patch("ma9_agent.daily_events.read_balances", return_value=(500, 600)) as wallet:
            for extra in ("充值", "确认", "蓝币", "6元", "是否"):
                self.assertFalse(self.navigate_menus([(f, w+[row(extra, 436, 394)])]))
                self.assertFalse(self.ctrl.actions)
            wallet.side_effect = [(500, 600), (500, 600), (450, 600)]
            self.assertFalse(self.navigate_menus([(f,w)]))
            self.assertFalse(self.ctrl.actions)
            wallet.side_effect = None
            self.assertTrue(self.navigate_menus([(f,w), ui.hub()]), self.trace)
            self.assertEqual(self.trace["steps"][1]["action"], "cup_home")
            self.assertEqual(self.ctrl.actions, [("click",1250,30)])

    def test_unknown_log_is_bounded_and_redacted(self):
        from itertools import count
        self.assertFalse(self.navigate_menus([(ui.blank(),[ui.word("PrivateNick",200,100)])],
                                             monotonic=count(0,2).__next__))
        self.assertFalse(self.ctrl.actions)
        logs=[c.args[1] for c in self.gui.call_args_list]
        self.assertIn("连续 2 次",logs[0])
        self.assertIn("未知页面",logs[-1])
        self.assertIn("回到游戏主页",self.trace["message"])
        self.assertNotIn("PrivateNick",str(logs))
        self.assertLessEqual(len(logs),3)

    def test_home_weak_symbol_only_waits_for_clean_frames(self):
        from ma9_agent.navigation import route
        f,w=ui.hub()
        w=w+[ui.word("练习",190,520),ui.word("生涯",1090,520),ui.word("俱乐部",1010,670)]
        wallet=dict(text="€",confidence=.14,box=[485,15,25,24])
        stars=[dict(text="￥",confidence=.51,box=[173,90,24,23]),
               dict(text="★",confidence=.7,box=[198,96,20,13]),
               dict(text="★",confidence=.7,box=[225,96,16,11])]
        for marks,key in (([wallet],"recheck_wallet"),(stars,"recheck_star")):
            self.assertEqual(route(f,w+marks,"main",None,waking=True),(key,None))
        for marks in ([dict(wallet,confidence=.98)],stars+[ui.word("购买",600,340)]):
            with self.assertRaises(Halt):
                route(f,w+marks,"main",None,waking=True)
        self.assertFalse(self.navigate_menus([(f,w+stars)]))
        self.assertIn("重新识别 6 次",self.trace["message"])
        self.assertIn("车辆星级",self.gui.call_args_list[0].args[1])
        self.assertFalse(self.ctrl.actions)

    def test_home_carousel_weak_symbol_never_authorizes_navigation(self):
        from ma9_agent.navigation import route
        frame = ui.blank()
        tabs = [ui.word(label, x, 666) for label, x in
                zip(("通行证", "赛季", "每日", "俱乐部", "单人"), (136, 371, 589, 992, 1213))]
        mark = dict(text="￥", confidence=.32, box=[410, 344, 26, 23])
        with patch("ma9_agent.mp_stats.parse_top_bar_currencies",
                   return_value=dict(blue_tokens=1234, coins=234567)) as wallet:
            self.assertEqual(route(frame, tabs+[mark], "main", None, waking=True),
                             ("recheck_price", None))
            for bad in (tabs[:-1]+[mark], tabs+[dict(mark, confidence=.92)],
                        tabs+[mark, ui.word("购买", 800, 340)],
                        tabs+[mark, ui.word("确认", 800, 340)],
                        tabs+[mark, ui.word("40", 448, 353)],
                        tabs+[mark, dict(mark, box=[441, 321, 21, 20])]):
                with self.assertRaises(Halt):
                    route(frame, bad, "main", None, waking=True)
            self.assertFalse(self.navigate_menus([(frame, tabs+[mark])]))
            self.assertFalse(self.ctrl.actions)
            self.assertIn("重新识别 6 次", self.trace["message"])
            wallet.return_value = dict(blue_tokens=None, coins=234567)
            with self.assertRaises(Halt):
                route(frame, tabs+[mark], "main", None, waking=True)

    def test_price_labels_without_a_currency_sign_veto_menu_navigation(self):
        from ma9_agent.navigation import route
        f, words = ui.hub()
        for text in ("价格", "交易价格", "售价", "兑换", "兑换40", "price"):
            with self.subTest(text=text), self.assertRaises(Halt):
                route(f, words+[dict(text=text, confidence=.04, box=[581, 320, 95, 22])],
                      "main", None, waking=True)

    def test_duel_garage_recovers_to_lineup_before_home(self):
        from ma9_agent.navigation import route, navigation_template
        frame, _ = self.menu()
        words = [ui.word("车辆选择",108,87), ui.word("为雄鹰之城“前往码头”赛道选择车辆",212,114),
                 ui.word("自动选择",1048,671)]
        home = navigation_template(ui.ROOT)
        # A verified narrow chevron takes precedence over the legacy duel fallback.
        self.assertEqual(route(frame, words, "gauntlet", home), ("back_duel_selection", (40, 30)))
        with patch("ma9_agent.navigation.back_arrow_point", return_value=None):
            self.assertEqual(route(frame, words, "gauntlet", home), ("back_duel_selection", (38, 30)))
        self.assertNotEqual(route(frame,words[:2],"gauntlet",home)[0],"back_duel_selection")
        with self.assertRaises(Halt):
            route(frame,words+[ui.word("是否放弃挑战",512,353)],"gauntlet",home)

    def test_price_only_on_final_check_blocks_input_and_counts_retries(self):
        home = ("home", (1250, 30))
        with patch("ma9_agent.navigation.route", side_effect=[home, home, ("recheck_price", None)] * 7):
            self.assertFalse(self.navigate_menus([self.menu()]))
        self.assertFalse(self.ctrl.actions)
        self.assertEqual(self.trace["reason"], "popup:unverified_price_persisted")
        checks = [s for s in self.trace["steps"] if "verify_stage" in s]
        self.assertEqual([s["retry"] for s in checks], list(range(1, 8)))
        self.assertTrue(all(s["verify_page"] == "recheck_price" and
                            s["page_risk"] == "unverified_spend" for s in checks))

    def test_back_through_distinct_menus(self):
        pages=[self.menu(10,False),self.menu(100,False),self.menu(160),ui.hub()]
        self.assertTrue(self.navigate_menus(pages),self.trace)
        self.assertEqual(self.ctrl.actions,[("click",40,30)]*2+[("click",1250,30)])

    def test_unchanged_home_falls_back_to_verified_back_once(self):
        self.assertTrue(self.navigate_menus([self.menu(),self.menu(),ui.hub()]),self.trace)
        self.assertEqual(self.ctrl.actions,[("click",1250,30),("click",40,30)])

    def test_back_loop_stops(self):
        self.assertFalse(self.navigate_menus([self.menu(10,False),self.menu(100,False),self.menu(10,False)]))
        self.assertEqual(len(self.ctrl.actions),2)

    def test_practice_prompt_blocks_navigation(self):
        for label in ("是否退出","购买","重新登录","资格赛"):
            f,w=self.menu()
            self.assertFalse(self.navigate_menus([(f,w+[ui.word(label,560,330)])]),label)
            self.assertFalse(self.ctrl.actions)

    def test_launch_failure_never_navigates(self):
        with patch("ma9_agent.game_client.wake", return_value=dict(status="different_client", message="渠道不符")), \
                patch("ma9_agent.mp_entry.reach_multiplayer") as nav:
            self.assertFalse(wake_and_prepare(self.ctx, ui.ROOT, "自动"))
            nav.assert_not_called()

    def test_wait_no_drive_and_no_blind_continue(self):
        pages = [(ui.blank(), [ui.word("正在匹配", 450, 292)]), ui.reward(), ui.hub()]
        def replay(mode, *, no_result=False):
            seq = iter([pages[0]] * 2)
            def capture(_):
                self.page = next(seq, pages[2 if no_result or self.ctrl.actions else 1])
                return self.page[0]
            return recover_navigation(self.ctx, ui.ROOT, "all", startup=mode, report=self.trace,
                                      capture=capture, ocr=lambda *_: self.page[1], sleep=lambda _: None)
        with patch("ma9_agent.startup.run_td_strategy_race") as runner:
            self.assertFalse(replay("stop"))
            self.assertFalse(replay("wait", no_result=True))
            self.assertFalse(self.ctrl.actions)
            self.assertTrue(replay("wait"), self.trace)
            self.assertEqual(len(self.ctrl.actions), 1)
            runner.assert_not_called()

    def test_two_hud_checks_and_no_repeat(self):
        join = JoinRace(self.ctx, ui.ROOT, "smart", Mock(), {})
        join.drive = Mock()
        hud = SimpleNamespace(alive=True, pause_hit=True, entry_signal=True)
        with patch("ma9_agent.startup.is_race_hud_alive", return_value=hud), \
                patch("ma9_agent.startup.default_race_screen_classifier",
                      side_effect=[ScreenState.RACE, ScreenState.UNKNOWN, ScreenState.RACE, ScreenState.RACE]):
            for _ in range(3):
                self.assertTrue(join.observe(ui.blank(), []))
            join.drive.assert_not_called()
            for _ in range(2):
                self.assertTrue(join.observe(ui.blank(), []))
            join.drive.assert_called_once()
            with self.assertRaises(Halt):
                join.observe(ui.blank(), [ui.word("购买", 740, 505)])

    def test_mid_race_real_visual_driver(self):
        frames = [td._render_progress_frame(p) for p in (65, 66, 68, 69, 72)] + [td._render_progress_frame(None)] * 10
        controller = td.FakeController(frames)
        context = td.FakeContext(controller)
        clock = td.FakeClock(step_s=.45)
        def run(ctx, strategy, **opts):
            self.assertIsNone(strategy)
            self.assertTrue(opts["smart_drive_fallback"] and opts["verify_settlement"])
            self.assertTrue(opts["hud_reader"].detect_minimap)
            return run_td_strategy_race(ctx, strategy, monotonic=clock.monotonic, sleep=clock.sleep, **opts)
        words = [ui.word("比赛奖励", 200, 55), ui.word("总金币", 530, 310), ui.word("继续", 1052, 651)]
        join = JoinRace(context, ui.ROOT, "smart", lambda *_: words, self.trace)
        with patch("ma9_agent.startup.run_td_strategy_race", side_effect=run):
            join.drive()
        self.assertGreaterEqual(self.trace["smart_drive"]["progress"], 65)
        self.assertEqual(self.trace["smart_drive"]["status"], "finished_race", self.trace)

    def test_interruption_does_not_retry(self):
        join = JoinRace(self.ctx, ui.ROOT, "smart", Mock(), self.trace)
        result = SimpleNamespace(status="interrupt", stop_reason="account_conflict", accepted_progress=55)
        with patch("ma9_agent.startup.run_td_strategy_race", return_value=result), self.assertRaises(Halt):
            join.drive()
        self.assertFalse(self.ctrl.actions)

    def test_solo_settlement_requires_time_and_no_cost(self):
        join = JoinRace(self.ctx, ui.ROOT, "smart", Mock(), self.trace)
        f = ui.reward()[0]
        words = [ui.word("比赛结果", 200, 55), ui.word("你的用时", 400, 220), ui.word("时间", 280, 310),
                 ui.word("继续", 1052, 651)]
        self.assertEqual(join.solo_receipt(f, words, set()), ("animation", None))
        words.append(ui.word("00:23.015", 485, 228))
        self.assertEqual(join.solo_receipt(f, words, set()), ("solo_result", (1052, 651)))
        words.append(ui.word("购买", 740, 505))
        with self.assertRaises(Halt):
            join.solo_receipt(f, words, set())

    def test_loot_receipt_from_cold_start(self):
        words = [ui.word("你的用时00:23:103", 360, 122), ui.word("比赛结果", 355, 73),
                 ui.word("时间", 1065, 173), ui.word("00:23.103", 1111, 211), ui.word("继续", 1044, 647)]
        pages = [(ui.reward()[0], words), ui.reward(), ui.hub()]
        def capture(_):
            self.page = pages[len(self.ctrl.actions)]
            return self.page[0]
        self.assertTrue(recover_navigation(self.ctx, ui.ROOT, "main", startup="smart", report=self.trace,
                        capture=capture, ocr=lambda *_: self.page[1], sleep=lambda _: None), self.trace)
        self.assertEqual(self.ctrl.actions, [("click", 1044, 647), ("click", 1052, 651)])

    def test_loot_decline_cold_start_requires_both_controls(self):
        import cv2
        join = JoinRace(self.ctx, ui.ROOT, "smart", Mock(), self.trace)
        f = ui.blank()
        f[610:695, 910:1190] = 255
        for name, x, y in (("reward", 286, 55), ("decline", 994, 634)):
            tpl = cv2.imread(str(ui.ROOT / "assets/resource/image/daily_loot" / (name+".png")))
            h, w = tpl.shape[:2]
            f[y:y+h, x:x+w] = tpl
        words = [ui.word("比赛奖励", 355, 73), ui.word("总金币", 150, 470),
                 ui.word("你的用时", 220, 115), ui.word("观看广告", 1076, 519)]
        self.assertEqual(join.solo_receipt(f, words, set()), ("animation", None))
        words.append(ui.word("错失机会", 1053, 652))
        self.assertEqual(join.solo_receipt(f, words, set()), ("solo_decline", (1053, 652)))
        with self.assertRaises(Halt):
            join.solo_receipt(f, words + [ui.word("¥6", 445, 378, .4)], set())

        tall = cv2.copyMakeBorder(f, 0, 82, 0, 0, cv2.BORDER_CONSTANT)
        tall[562:] = f[480:]
        tall[480:562] = 0
        words[-2:] = [ui.word("观看广告", 1076, 601), ui.word("错失机会", 1053, 734)]
        self.assertEqual(join.solo_receipt(tall, words, set()), ("solo_decline", (1053, 734)))
        with self.assertRaises(Halt):
            join.solo_receipt(tall, words + [ui.word("购买", 810, 765)], set())

    def test_stop_while_waiting(self):
        def wait(_):
            self.ctx.tasker.stopping = True
        self.assertFalse(recover_navigation(self.ctx, ui.ROOT, "all", startup="smart",
                                           capture=lambda _: ui.blank(), sleep=wait,
                                           ocr=lambda *_: [ui.word("正在匹配", 450, 292)]))
        self.assertFalse(self.ctrl.actions)

    def test_huawei_delayed_ad_restarts_main_confirmation(self):
        from test_huawei_overlay import mock_frame, TASK, WORDS
        self.ctrl.post_shell = lambda *a, **kw: SimpleNamespace(done=True, succeeded=True, get=lambda: TASK)
        ad = mock_frame(True, 170)
        main, rows = ui.hub()
        elapsed = 0.0
        def wait(seconds):
            nonlocal elapsed
            elapsed += seconds
        def capture(_):
            return ad if elapsed >= 1 and not self.ctrl.actions else main
        with patch("ma9_agent.game_client.wake", return_value=dict(status="inspected", foreground="华为")):
            self.assertTrue(recover_navigation(self.ctx, ui.ROOT, "main", startup="smart", huawei=True,
                            report=self.trace, capture=capture, ocr=lambda _, f, *args: WORDS if f is ad else rows,
                            sleep=wait, monotonic=lambda: elapsed), self.trace)
        self.assertEqual(self.ctrl.actions, [("click", 910, 223)])
        self.assertTrue(self.trace["huawei_main_confirmed"])
        self.assertGreaterEqual(elapsed, 5)

    def test_huawei_wrong_foreground_prevents_handoff(self):
        frame, words = ui.hub()
        with patch("ma9_agent.game_client.wake", return_value=dict(status="inspected", foreground="九游")):
            self.assertFalse(recover_navigation(self.ctx, ui.ROOT, "all", startup="smart", huawei=True,
                             report=self.trace, capture=lambda _: frame, ocr=lambda *_: words,
                             sleep=lambda _: None, monotonic=td.FakeClock(step_s=.5).monotonic))
        self.assertIn("前台", self.trace["reason"])
        self.assertFalse(self.ctrl.actions)

    def test_huawei_wake_main_and_continuous_goals(self):
        with patch("ma9_agent.game_client.wake", return_value=dict(status="already_open", message="华为端",
                                                                  foreground="华为")), \
                patch("ma9_agent.mp_entry.reach_multiplayer", return_value=True) as nav:
            for channel, multiplayer in (("华为", False), ("自动", True)):
                self.assertTrue(wake_and_prepare(self.ctx, ui.ROOT, channel, multiplayer=multiplayer))
                self.assertEqual(nav.call_args.args[-1], "all" if multiplayer else "main")
                self.assertTrue(nav.call_args.kwargs["huawei"])
                self.assertEqual(nav.call_args.kwargs["startup"], "smart")
