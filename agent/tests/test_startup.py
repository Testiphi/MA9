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
        self.enterContext(patch("ma9_agent.mp_runtime._emit_mp_gui_log"))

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
