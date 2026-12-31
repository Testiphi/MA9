"""Beijing Sunday timing, foreground cancellation and the one-click boundary."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gauntlet_replay import DailyReplay, Scene, lobby, opponents, word
from test_gauntlet_bo5 import ACTIVE, BUTTON, finish, paint_continue, ready, result, runner
from ma9_agent.gauntlet_daily_fsm import GauntletDailyMode as Mode
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.gauntlet_hold import BEIJING, DEFAULT_CLOCK, SundayWindow, validate_clock

DUE = datetime(2026, 12, 20, 23, 44, tzinfo=BEIJING)
HOLD = replace(ACTIVE, mode=Mode.QUALIFIER_HOLD, defense_only=True, prefer_revenge=False)


def retained(**kwargs):
    rows = [word("资格赛结果", (80, 72, 140, 30)),
            *[word(f"00:2{i}.123", (144+234*i, 235, 140, 30)) for i in range(5)],
            word("完成资格赛", BUTTON)]
    return Scene(rows, paint=paint_continue, **kwargs)


def series():
    pages = [ready("资格赛")] * 2
    for i in range(1, 5):
        pages.extend([result(i, "已完成")] * 2)
    return pages


def entry():
    from test_gauntlet_bo5 import paint_start
    return Scene([word("未取得排名", (260, 398, 147, 36)), word("对决", (300, 150, 86, 42)),
                  word("资格赛", (1050, 661, 91, 35))], paint=paint_start)


class SimulatedTime:
    def __init__(self, start):
        self.wall = start
        self.tick = 0.

    def advance(self, seconds):
        self.tick += seconds
        self.wall += timedelta(seconds=seconds)

    def at(self, value=DEFAULT_CLOCK):
        return SundayWindow(value, clock=lambda: self.wall, monotonic=lambda: self.tick)


class Replay(DailyReplay):
    def __init__(self, pages, *, start=DUE-timedelta(seconds=10), value=DEFAULT_CLOCK):
        super().__init__(pages)
        self.clock = SimulatedTime(start)
        self.window = self.clock.at(value)
        self.inputs = []
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock.advance(seconds)
        super().sleep(seconds)

    def post_click(self, x, y):
        self.inputs.append(self.clock.wall)
        return super().post_click(x, y)

    def play(self, root, *, policy=HOLD, **kwargs):
        return self.run(policy=policy, budget_root=root, hold_window=self.window,
                        race_runner_hook=runner(lambda *a, **kw: finish()), **kwargs)


class ClockTest(unittest.TestCase):
    def test_format_boundaries_and_timezone(self):
        for minute in range(35, 45):
            for sec in range(60 if minute < 44 else 56):
                value = f"23:{minute}:{sec:02d}"
                self.assertEqual(validate_clock(value), value)
        for value in ("23:44:56", "23:44:59", "23:34:59", "23:45:00", "23:44", "23:44:0", "23:44:60", "23:44:00\n",
                      " 23:44:00", "23:44:00 ", "23:44:０１", None, True, 0):
            with self.assertRaisesRegex(ValueError, "hold_time_invalid"):
                validate_clock(value)
        # It is already Monday in Tokyo. The server still says Sunday.
        for zone in (timezone.utc, timezone(timedelta(hours=9)), BEIJING):
            for hours in (0, 1, 48, 167):
                time = SimulatedTime((DUE-timedelta(hours=hours)).astimezone(zone))
                self.assertEqual(time.at().due, DUE)
        self.assertEqual(SimulatedTime(DUE+timedelta(minutes=16)).at().key, "20261227")
        with self.assertRaisesRegex(Halt, "hold_clock_changed"):
            SimulatedTime(DUE.replace(tzinfo=None)).at()

    def test_inclusive_five_seconds_and_no_catch_up(self):
        for delay in (-.005, 0, 4.99, 5):
            window = SimulatedTime(DUE + timedelta(seconds=delay)).at()
            self.assertFalse(window.missed_on_entry)
            self.assertAlmostEqual(window.remaining(), -delay)
        for delay in (5.000001, 32, 122):
            window = SimulatedTime(DUE + timedelta(seconds=delay)).at()
            self.assertTrue(window.missed_on_entry)
            with self.assertRaisesRegex(Halt, "hold_window_missed"):
                window.remaining()
        self.assertTrue(SimulatedTime(DUE+timedelta(seconds=61)).at("23:44:55").missed_on_entry)

    def test_clock_discontinuity_and_rollover(self):
        for jump, tick in ((-1, 0), (2, 0), (0, -1), (0, 3)):
            time = SimulatedTime(DUE)
            window = time.at()
            time.wall += timedelta(seconds=jump)
            time.tick += tick
            with self.assertRaisesRegex(Halt, "hold_clock_changed"):
                window.remaining()
        time = SimulatedTime(DUE)
        window = time.at()
        time.advance(7*86400)
        with self.assertRaisesRegex(Halt, "hold_window_missed"):
            window.remaining()


class HoldFlowTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "config"
        self.path = self.root / "gauntlet-hold" / "20261220"
        logger = patch("ma9_agent.mp_runtime._emit_mp_gui_log")
        self.addCleanup(logger.stop)
        self.log = logger.start()

    def test_five_races_then_two_days_without_input_then_one_verified_click(self):
        ui = Replay(series() + [retained()]*4 + [lobby(tickets=5)]*2, start=DUE-timedelta(days=2))
        summary = ui.play(self.root)
        self.assertEqual(summary.stop_reason, "ranked_lobby_observed")
        self.assertEqual(len(ui.clicks), 6)
        self.assertEqual(ui.inputs[-1], DUE)
        self.assertLess(ui.inputs[-2], DUE-timedelta(hours=47))
        self.assertEqual((max(ui.sleeps), ui.captures, ui.leaks), (30., 16, []))
        self.assertEqual(summary.history[-1]["receipt"], "ranked_lobby")
        self.assertEqual(summary.history[-1]["delay_seconds"], 0)
        self.assertEqual([c.args[1] for c in self.log.call_args_list if "资格赛成绩" in c.args[1]], [
            "[擂台] 已保留五场资格赛成绩，等待周日 23:44:00（北京时间）进组",
            "[擂台] 正在核对资格赛成绩和进组时间"])
        self.assertEqual({f.name for f in self.path.iterdir()}, {"held.json", "submit.json", "submit.verified"})
        self.assertEqual(len({json.loads(f.read_bytes())["result"] for f in self.path.iterdir()}), 1)
        self.assertEqual(list(self.root.iterdir()), [self.path.parent])

    def test_qualification_and_finish_occupy_the_same_corner(self):
        bad = entry()
        bad.paint = paint_continue
        for second in (bad, retained(), lobby(), ready("资格赛")):
            ui = Replay([entry(), second])
            self.assertEqual(ui.play(self.root).stop_reason, "hold_result_unverified")
            self.assertEqual(ui.clicks, [])
        ui = Replay([entry(), replace(entry(), coins=None)]+series()+[retained()]*4+[lobby()]*2, start=DUE-timedelta(days=1))
        self.assertEqual(ui.play(self.root).stop_reason, "ranked_lobby_observed")
        self.assertEqual(ui.clicks[0], (1095, 678))
        self.assertEqual(len(ui.inputs), 7)
        self.assertEqual(ui.inputs[-1], DUE)

    def test_receipt_waits_through_notice_without_accepting_intermediate_frames(self):
        notice = word("你获得了满级车辆的额外图纸，或重复的独特奖励。多余的卡牌将被兑换为红", (205, 612, 476, 19))
        ui = Replay([retained()]*4+[lobby(), lobby(rows=[notice]), lobby(blue=None), lobby(), lobby()])
        self.assertEqual(ui.play(self.root).stop_reason, "ranked_lobby_observed")
        self.assertEqual((ui.captures, ui.inputs), (8, [DUE]))
        for page in (lobby(rows=[notice, word("是否确认")]),
                     lobby(rows=[notice, word("购买")])):
            with TemporaryDirectory() as tmp:
                ui = Replay([retained()]*4+[page, lobby(), lobby()])
                report = ui.play(Path(tmp))
                self.assertNotIn(report.status, ("stop_daily_done", "stop_runtime_error"))
                self.assertEqual((ui.captures, ui.inputs), (5, [DUE]))
                self.assertFalse(report.history[-1]["submitted"])

    def test_early_and_late_custom_times_and_delay(self):
        for seconds in (-60, -42, 0, 55):
            for delay in (-30, 0, .4) if seconds == 55 else (-30, 0, 4.64, 4.641):
                with self.subTest(seconds=seconds, delay=delay), TemporaryDirectory() as temp:
                    target = DUE+timedelta(seconds=seconds)
                    ui = Replay([retained()]*4+[lobby(tickets=5)]*2,
                                start=target+timedelta(seconds=delay), value=target.strftime("%H:%M:%S"))
                    summary = ui.play(Path(temp))
                    if delay > 4.64:  # 2 x 180 ms between observations
                        self.assertEqual(summary.stop_reason, "hold_window_missed")
                        self.assertEqual(ui.clicks, [])
                    else:
                        self.assertEqual(summary.stop_reason, "ranked_lobby_observed")
                        self.assertEqual(ui.inputs, [target + timedelta(seconds=max(0, delay+.36))])

    def test_native_idle_rechecks_deadline_and_has_no_controller_actions(self):
        for behavior in ("normal", "stop", "legacy", "overrun"):
            with self.subTest(behavior=behavior), TemporaryDirectory() as tmp:
                ui = Replay([retained()]*4+[lobby(tickets=5)]*2, start=DUE-timedelta(seconds=95))
                repeats = []
                def idle(entry, *, box, pipeline_override):
                    spec = pipeline_override[entry]
                    self.assertEqual((spec["action"], spec["pre_delay"], spec["post_delay"], spec["next"]),
                                     ("DoNothing", 0, 0, []))
                    self.assertEqual((ui.captures, ui.clicks, box), (2, [], (0, 0, 0, 0)))
                    self.assertLessEqual(spec["repeat_delay"], 100)
                    duration = (spec["repeat"]-1)*spec["repeat_delay"]/1000
                    repeats.append(duration)
                    if behavior == "legacy":
                        return None
                    if behavior == "stop":
                        ui.tasker.stopping = True
                        return None
                    ui.clock.advance(110 if behavior == "overrun" else duration+.05)
                    return SimpleNamespace(success=True)
                ui.run_action = idle
                report = ui.play(Path(tmp))
                if behavior in ("normal", "legacy"):
                    self.assertEqual(report.stop_reason, "ranked_lobby_observed")
                    self.assertEqual(ui.inputs, [DUE])
                    self.assertEqual(len(repeats), 3 if behavior == "normal" else 1)
                else:
                    self.assertEqual(report.stop_reason,
                                     "tasker_stopping" if behavior == "stop" else "hold_window_missed")
                    self.assertFalse(ui.clicks or ui.leaks)
                self.assertLessEqual(max(repeats), 30)

    def test_missed_on_entry_no_input_or_observation(self):
        ui = Replay([], start=DUE+timedelta(seconds=5.01))
        summary = ui.play(self.root)
        self.assertEqual((summary.status, summary.stop_reason), ("stop_hold_qualified", "hold_window_missed"))
        self.assertEqual(ui.events, [])

    def test_already_grouped_or_wrong_activity(self):
        for page, reason in ((lobby(tickets=5), "ranked_lobby_observed"), (opponents(), "defense_only_boundary")):
            ui = Replay([page])
            self.assertEqual(ui.play(self.root).stop_reason, reason)
            self.assertFalse(ui.clicks)
        self.assertFalse(self.path.exists())

    def test_legacy_hold_does_not_schedule_or_submit(self):
        ui = DailyReplay([retained()])
        self.assertEqual(ui.run(policy=HOLD).stop_reason, "qualifier_hold_preserve_unsubmitted")
        self.assertEqual(ui.clicks, [])

    def test_policy_conflict_is_rejected_before_observing(self):
        for change in (dict(mode=Mode.SANDBAG_DAILY), dict(defense_only=False), dict(allow_start_race=False),
                       *({k: True} for k in ("inspect_only", "one_race", "lineup_only", "allow_coin_refresh",
                                              "allow_ticket_fill", "daily_blue_tickets", "snipe_submit_now",
                                              "allow_submit_qualification", "submit_improved_defense"))):
            with self.subTest(change=change):
                ui = Replay([])
                self.assertEqual(ui.play(self.root, policy=replace(HOLD, **change)).stop_reason,
                                 "hold_result_unverified")
                self.assertFalse(ui.events)
        ui = Replay([])
        self.assertEqual(ui.play(None).stop_reason, "hold_result_unverified")

    def test_missing_zero_weak_extra_and_displaced_lap_never_hold(self):
        for index in range(1, 6):
            page = retained()
            del page.rows[index]
            ui = Replay([page]*4)
            self.assertEqual(ui.play(self.root).stop_reason, "hold_result_unverified")
            self.assertEqual(ui.clicks, [])
        for change in (dict(text="00:00.000"), dict(text="00:60.123"), dict(text="00:12.34"),
                       dict(confidence=.4), dict(box=[610, 110, 140, 30]), dict(text="DNF")):
            page = retained()
            page.rows[1].update(change)
            ui = Replay([page]*4)
            self.assertNotEqual(ui.play(self.root).status, "stop_runtime_error")
            self.assertEqual(ui.clicks, [])
        for extra in (retained().rows[1], word("00:23.333"), word("完成资格赛", BUTTON), word("未完赛")):
            page = retained()
            page.rows.append(extra)
            ui = Replay([page]*4)
            self.assertNotEqual(ui.play(self.root).status, "stop_runtime_error")
            self.assertEqual(ui.clicks, [])
        self.assertFalse(self.path.exists())

    def test_recheck_verifies_correct_page_lit_target_and_all_five_times(self):
        moved, changed, extra, dimmed, paid, prompt = (retained() for _ in range(6))
        changed.rows[3]["text"] = "00:21.124"
        moved.rows[-1]["box"][0] -= 24
        extra.rows.append(word("40", (1012, 630, 14, 31)))
        dimmed.paint = None
        paid.rows.append(word("购买", (542, 425, 64, 37)))
        prompt.rows.append(word("是否确认", (542, 425, 64, 37)))
        for page in (moved, changed, extra, dimmed, paid, prompt, lobby(tickets=5)):
            with self.subTest(page=page):
                ui = Replay([retained()]*3+[page]*6)
                summary = ui.play(self.root)
                self.assertFalse(ui.clicks)
                self.assertNotIn(summary.status, ("stop_daily_done", "stop_runtime_error"))
                self.assertFalse((self.path/"submit.json").exists())
        for page in (retained(coins=None), retained(blue=None), retained(coins=8999999),
                     retained(blue=32918), retained(blue=32920)):
            with TemporaryDirectory() as tmp:
                ui = Replay([retained()]*3+[page]+[lobby(tickets=5)]*2)
                self.assertEqual(ui.play(Path(tmp)).stop_reason, "ranked_lobby_observed")
                self.assertEqual(len(ui.clicks), 1)

    def test_stop_before_during_and_after_wait_and_during_receipt(self):
        baseline = Replay([retained()]*4+[lobby(tickets=5)]*2)
        with TemporaryDirectory() as tmp:
            self.assertEqual(baseline.play(Path(tmp)).stop_reason, "ranked_lobby_observed")
        click = baseline.events.index("click")+1
        for at in range(1, len(baseline.events)+1):
            with self.subTest(at=at), TemporaryDirectory() as tmp:
                ui = Replay([retained()]*4+[lobby(tickets=5)]*2)
                ui.stop_at = at
                report = ui.play(Path(tmp))
                self.assertEqual(report.stop_reason, "tasker_stopping")
                self.assertEqual(len(ui.clicks), int(at >= click))
                self.assertFalse(ui.leaks)
                self.assertEqual(ui.events, baseline.events[:at])

    def test_resume_checks_the_saved_result_without_reracing(self):
        ui = Replay([retained()]*2, start=DUE-timedelta(days=1))
        def stop(event):
            if event == "wait" and ui.sleeps[-1] > 1:
                ui.tasker.stopping = True
        ui.on_event = stop
        self.assertEqual(ui.play(self.root).stop_reason, "tasker_stopping")
        self.assertFalse(ui.leaks or ui.clicks)
        self.assertEqual([p.name for p in self.path.iterdir()], ["held.json"])
        changed = retained()
        changed.rows[1]["text"] = "00:24.517"
        for page in (changed, ready("资格赛"), result(2, "已完成")):
            ui = Replay([page]*4)
            self.assertEqual(ui.play(self.root).stop_reason, "hold_result_unverified")
            self.assertFalse(ui.clicks)
        resumed = Replay([retained()]*4+[lobby(tickets=5)]*2)
        self.assertEqual(resumed.play(self.root).stop_reason, "ranked_lobby_observed")
        self.assertEqual(resumed.inputs, [DUE])
        duplicate = Replay([retained()])
        self.assertEqual(duplicate.play(self.root).stop_reason, "hold_submit_unverified")
        self.assertFalse(duplicate.clicks)

    def test_clock_adjustment_scheduler_stall_or_lost_evidence_during_wait(self):
        for action, reason in (("forward", "hold_clock_changed"), ("backward", "hold_clock_changed"),
                               ("stall", "hold_window_missed"), ("tampered", "hold_result_unverified")):
            with self.subTest(action=action), TemporaryDirectory() as tmp:
                ui = Replay([retained()]*4)
                def change(event):
                    if event == "wait" and ui.sleeps[-1] > 1:
                        if action == "stall":
                            ui.clock.advance(9)
                        elif action == "tampered":
                            (Path(tmp)/"gauntlet-hold/20261220/held.json").write_bytes(b"{}")
                        else:
                            ui.clock.wall += timedelta(seconds=10 if action == "forward" else -10)
                ui.on_event = change
                self.assertEqual(ui.play(Path(tmp)).stop_reason, reason)
                self.assertFalse(ui.clicks)

    def test_uncertain_receipt_and_click_error_reserve_the_only_attempt(self):
        for pages in ([], [Scene([], blue=None, coins=None)], [lobby(tickets=4), lobby(tickets=5)],
                      [lobby(tickets=4, coins=9000001)], [opponents()]):
            with self.subTest(pages=len(pages)), TemporaryDirectory() as tmp:
                ui = Replay([retained()]*4 + pages)
                if not pages:
                    ui.fail_at = 1
                self.assertEqual(ui.play(Path(tmp)).stop_reason, "hold_submit_unverified")
                self.assertEqual(ui.inputs, [DUE])
                path = Path(tmp)/"gauntlet-hold/20261220"
                self.assertTrue((path/"submit.json").exists())
                self.assertFalse((path/"submit.verified").exists())
                for page in (retained(), ready("资格赛")):
                    restart = Replay([page])
                    self.assertEqual(restart.play(Path(tmp)).stop_reason, "hold_submit_unverified")
                    self.assertFalse(restart.clicks)

    def test_swallowed_submit_retries_idempotently_and_waits_through_unknown_loading(self):
        # 1) Initial click swallowed on unchanged scoreboard -> retries after ~1.8s and lands in lobby.
        ui = Replay([retained()]*4 + [retained()]*24 + [lobby(tickets=5)]*2)
        summary = ui.play(self.root)
        self.assertEqual(summary.stop_reason, "ranked_lobby_observed")
        self.assertGreaterEqual(len(ui.inputs), 2)
        self.assertGreaterEqual(summary.history[-1]["submit_attempts"], 2)

        # 2) Post-click unknown/black loading frames for ~10s (<18s budget) wait without back or extra click.
        with TemporaryDirectory() as tmp:
            ui_load = Replay([retained()]*4 + [Scene([], blue=None, coins=None)]*120 + [lobby(tickets=5)]*2)
            summary_load = ui_load.play(Path(tmp))
            self.assertEqual(summary_load.stop_reason, "ranked_lobby_observed")
            self.assertEqual(ui_load.inputs, [DUE])

        # 3) Persistent unchanged scoreboard retries until beijing_clock 60s grace closes, then halts safely.
        with TemporaryDirectory() as tmp:
            ui_stuck = Replay([retained()]*4 + [retained()]*900, start=DUE + timedelta(seconds=55), value="23:44:55")
            summary_stuck = ui_stuck.play(Path(tmp))
            self.assertEqual(summary_stuck.stop_reason, "hold_submit_unverified")
            self.assertGreater(len(ui_stuck.inputs), 2)
            self.assertFalse((Path(tmp)/"gauntlet-hold/20261220/submit.verified").exists())
            restart = Replay([retained()])
            self.assertEqual(restart.play(Path(tmp)).stop_reason, "hold_submit_unverified")
            self.assertFalse(restart.clicks)

    def test_file_io_fails_closed_both_sides_of_the_click(self):
        from ma9_agent.gauntlet_budget import Budget
        original = Budget.write
        for filename, reason, count in (("held.json", "hold_result_unverified", 0),
                                        ("submit.json", "hold_submit_unverified", 0),
                                        ("submit.verified", "hold_submit_unverified", 1)):
            def fail(path, data):
                if path.name == filename:
                    raise OSError
                original(path, data)
            with TemporaryDirectory() as tmp, patch.object(Budget, "write", side_effect=fail):
                ui = Replay([retained()]*4 + [lobby(tickets=5)]*2)
                self.assertEqual(ui.play(Path(tmp)).stop_reason, reason)
                self.assertEqual(len(ui.clicks), count)

    def test_stop_or_deadline_during_intent_flush_cannot_dispatch_a_tap(self):
        from ma9_agent.gauntlet_budget import Budget
        original = Budget.write
        for action, reason in (("stop", "tasker_stopping"), ("delay", "hold_window_missed"),
                               ("adjust", "hold_clock_changed")):
            ui = Replay([retained()]*4)
            def flush(path, data):
                original(path, data)
                if path.name == "submit.json":
                    if action == "stop":
                        ui.tasker.stopping = True
                    elif action == "delay":
                        ui.clock.advance(5.001)
                    else:
                        ui.clock.wall -= timedelta(seconds=1)
            with self.subTest(action=action), TemporaryDirectory() as tmp, patch.object(Budget, "write", side_effect=flush):
                self.assertEqual(ui.play(Path(tmp)).stop_reason, reason)
                self.assertFalse(ui.clicks or ui.leaks)

    def test_capture_failure_after_submit_never_authorizes_retry(self):
        ui = Replay([retained()]*4+[SimpleNamespace(render=lambda _: (None, []))])
        self.assertEqual(ui.play(self.root).stop_reason, "hold_submit_unverified")
        self.assertEqual(ui.inputs, [DUE])
        later = Replay([retained()])
        self.assertEqual(later.play(self.root).stop_reason, "hold_submit_unverified")
        self.assertFalse(later.inputs)
