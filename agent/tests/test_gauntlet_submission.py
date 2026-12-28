"""Sanitized 1280x720 geometry from the Sunday qualification. No account, device or image files."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gauntlet_replay import Scene, lobby, word
from popup_fixtures import paint_close
from test_gauntlet_hold import DUE, Replay, SimulatedTime, retained
from test_gauntlet_mobile_hold import Phone, PREPARE, SUNDAY
from ma9_agent.gauntlet_daily_fsm import GauntletScreenState as Screen
from ma9_agent.gauntlet_guard import Halt, Sample
from ma9_agent.gauntlet_submission import EXPIRED, event_seconds, response

CROSS = (1082, 247)
SUBMIT = (1116, 656)


def modal(reason="无法在服务器上执行操作(7]", *, caption="服务器错误", ok=False, extra=()):
    def paint(frame):
        frame[208:512, 149:1130] = (70, 44, 8)
        if ok:
            frame[443:525, 490:790] = 252
        else:
            paint_close(frame, *CROSS, size=50)
    rows = [word("资格赛结果", (74, 86, 154, 43)), word(caption, (190, 225, 159, 41)),
            word(reason, (491, 380, 298, 35), .941), word("重新开始1", (107, 648, 156, 34)),
            word("完成资格赛", (1021, 652, 119, 28)), *extra]
    if ok:
        rows.append(word("确定", (610, 467, 60, 35)))
    return Scene(rows, blue=None, coins=None, paint=paint)


def expired():
    return modal("赛季已结束！", caption="对决", ok=True,
                 extra=[word("很遗憾，你未能获得赛季资格。请保持关注，祝你下次好运！", (321, 349, 623, 33))])


def sync():
    s = retained(blue=None, coins=None)
    s.rows.append(word("游戏正在与服务器同步，请稍候。", (454, 283, 357, 32)))
    return s


def observation(scene):
    frame, rows = scene.render(1)
    return Sample(frame, rows, None, None)


def countdown(text, x=318, y=123, confidence=.998):
    return observation(Scene([word("倒计时：", (243, 122, 79, 27)), word(text, (x, y, 102, 24), confidence),
                              word("0秒", (712, 76, 56, 23)), word("5/5", (712, 105, 56, 23))]))


class ScheduledSubmissionTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        logger = patch("ma9_agent.mp_runtime._emit_mp_gui_log")
        logger.start()
        self.addCleanup(logger.stop)

    def test_modal_variants_have_verified_controls_and_terminal_does_not_close(self):
        for reason in ("无法在服务器上执行操作 (7)", "无法在服务器上执行操作（123）",
                       "无法在服务器上执行操作(7]", "服务器繁忙", "服务器错误", "连接超时", "请稍后再试"):
            with self.subTest(reason=reason):
                kind, point = response(observation(modal(reason, caption="提示")))
                self.assertEqual(kind, "error")
                self.assertLessEqual(max(abs(point[i] - CROSS[i]) for i in (0, 1)), 2)
        self.assertEqual(response(observation(modal("请稍后再试", ok=True))), ("error", (640, 484)))
        self.assertEqual(response(observation(sync())), ("wait", None))
        self.assertEqual(response(observation(expired())), ("ended", None))
        self.assertEqual(response(observation(modal("你未能获得赛季资格"))), ("ended", None))
        for term in ("购买", "充值", "蓝币", "￥6", "是否消耗", "重新开始确认", "其他设备登录"):
            with self.subTest(term=term), self.assertRaises(Halt):
                response(observation(modal(extra=[word(term, (430, 355, 200, 30), .12)])))

    def test_the_event_clock_is_not_the_ticket_or_a_competing_card_timer(self):
        self.assertEqual(event_seconds(countdown("49分47秒"), Screen.QUALIFICATION_INTRO), 2987)
        self.assertEqual(event_seconds(countdown("1小时02分17秒"), Screen.QUALIFICATION_SETUP), 3737)
        home = observation(Scene([word("对决", (1032, 395, 73, 38)), word("50分13秒", (1017, 76, 104, 31)),
                                  word("23分45秒", (730, 76, 104, 31))]))
        self.assertEqual(event_seconds(home, Screen.HOME_DUEL_CARD), 3013)
        for sample in (countdown("0秒", x=1117), countdown("49分78秒"), countdown("5/5"),
                       countdown("12分31秒", confidence=.51), countdown("1分00秒", y=570)):
            self.assertIsNone(event_seconds(sample, Screen.QUALIFICATION_INTRO))
        self.assertIsNone(event_seconds(countdown("0秒"), Screen.QUALIFICATION_RESULTS))

    def test_restart_label_is_passive_only_in_the_lower_left(self):
        scene = modal()
        for row in scene.rows:
            if row["text"] == "重新开始1":
                row["text"] = "重新开始"
        self.assertEqual(response(observation(scene))[0], "error")
        scene.rows.append(word("1", (266, 648, 26, 34)))
        self.assertEqual(response(observation(scene))[0], "error")
        for label in ("重新开始", "重新开始1"):
            with self.subTest(label=label), self.assertRaises(Halt):
                response(observation(modal(extra=[word(label, (499, 340, 186, 40))])))

    def test_wall_offset_and_late_ocr_do_not_shift_the_three_leads(self):
        for lead in (90, 75, 60):
            for error in (-60, 60):
                clock = SimulatedTime(DUE + timedelta(seconds=60 - 180 + error))
                window = clock.at((DUE + timedelta(seconds=60-lead)).strftime("%H:%M:%S"))
                tick = clock.tick
                clock.advance(1.8)
                self.assertTrue(window.observe_event(countdown("3分00秒"), Screen.QUALIFICATION_INTRO, tick))
                clock.wall += timedelta(seconds=32)
                clock.advance(180 - lead - 1.8)
                self.assertAlmostEqual(window.remaining(), 0.)
                self.assertEqual(window.source, "event_countdown")
                self.assertEqual(window.advance, lead)

    def test_desktop_retries_same_five_scores_only_after_a_verified_refusal(self):
        ui = Replay([retained()]*4+[sync()]*16+[modal(), retained(blue=None, coins=None)]+[lobby()]*2)
        result = ui.play(self.root)
        self.assertEqual(result.stop_reason, "ranked_lobby_observed", result)
        self.assertEqual([ui.clicks[0], ui.clicks[-1]], [SUBMIT, SUBMIT])
        self.assertEqual(len(ui.clicks), 3)
        self.assertLessEqual(abs(ui.clicks[1][0]-CROSS[0]), 2)
        self.assertEqual(result.history[-1]["submit_attempts"], 2)
        self.assertEqual(result.history[-1]["server_errors"], 1)

    def test_desktop_season_expired_preserves_the_scores_and_never_clicks_ok_or_restart(self):
        ui = Replay([retained()]*4+[sync(), expired()])
        result = ui.play(self.root)
        self.assertEqual(result.stop_reason, EXPIRED)
        self.assertEqual(ui.clicks, [SUBMIT])
        self.assertFalse(result.history[-1]["submitted"])
        self.assertFalse((self.root/"gauntlet-hold/20261220/submit.verified").exists())

    def test_every_explicit_refusal_releases_one_retry_inside_the_same_intent(self):
        refusals = [modal("服务器繁忙"), retained(), modal("请稍后再试", ok=True), retained()]
        ui = Replay([retained()]*4 + refusals + [lobby(), lobby()])
        result = ui.play(self.root)
        self.assertEqual(result.stop_reason, "ranked_lobby_observed")
        self.assertEqual(result.history[-1]["submit_attempts"], 3)
        self.assertEqual(ui.clicks[::2], [SUBMIT]*3)
        self.assertEqual(ui.clicks[3], (640, 484))
        self.assertFalse(any(x < 500 for x, _ in ui.clicks))

    def test_changed_scores_after_refusal_or_a_paid_modal_never_allow_a_retry(self):
        changed = retained()
        changed.rows[2]["text"] = "00:44.444"
        for index, (series, expected) in enumerate((
                ([modal(), changed], 2),
                ([modal(extra=[word("购买")])], 1),
                ([modal(), expired()], 2))):
            ui = Replay([retained()]*4+series)
            result = ui.play(self.root/str(index))
            self.assertEqual(len(ui.clicks), expected)
            self.assertEqual(ui.clicks.count(SUBMIT), 1)
            self.assertNotEqual(result.stop_reason, "ranked_lobby_observed")

    def test_same_boot_preparation_keeps_game_time_but_no_permission_to_submit(self):
        # System clock runs a minute behind the game's three-minute countdown.
        phone = Phone(self.root, opts=PREPARE, at=SUNDAY-timedelta(seconds=157))
        self.assertTrue(phone.hold.window.observe_event(countdown("3分00秒"), Screen.QUALIFICATION_INTRO))
        phone.run()
        self.assertEqual(phone.taps, [])
        later = Phone(self.root, at=phone.wall)
        later.tick = phone.tick
        later.run()
        self.assertEqual(later.report["time_source"], "event_countdown")
        self.assertEqual(later.taps[0][-1], SUNDAY-timedelta(seconds=60))
        self.assertEqual(later.report["advance_seconds"], 83)

    def test_retained_clock_from_a_previous_boot_is_not_portable(self):
        first = SimulatedTime(DUE-timedelta(seconds=185))
        first.tick = 30000
        active = first.at()
        self.assertTrue(active.observe_event(countdown("4分05秒"), Screen.QUALIFICATION_INTRO))
        restarted = SimulatedTime(first.wall).at()
        restarted.restore_timing(active.timing_record())
        self.assertIsNone(restarted.event_end)

    def test_android_calibrated_receipt_ignores_unreadable_wallet_in_both_phases(self):
        phone = Phone(self.root)
        def capture():
            frame = phone.capture()
            phone.rows = [r for r in phone.rows if r["box"][1] >= 60]
            return frame
        phone.hold.io.capture_fn = lambda _: capture()
        phone.run()
        self.assertEqual(phone.report["receipt"], "ranked_lobby")
        self.assertEqual(len(phone.taps), 1)

    def test_android_error_sequence_and_terminal_close_the_session_once(self):
        for ended in (False, True):
            phone = Phone(self.root/str(ended))
            phone.verify_capture = phone.capture
            transient = iter([sync(), modal(), retained(), sync()] + ([expired()] if ended else []))
            def capture():
                next_page = next(transient, None) if phone.taps else None
                if not next_page:
                    return phone.verify_capture()
                frame, phone.rows = next_page.render(1)
                return frame
            phone.hold.io.capture_fn = lambda _: capture()
            phone.run()
            self.assertEqual(len(phone.taps), 3)
            self.assertEqual([t[:2] for t in phone.taps[::2]], [SUBMIT, SUBMIT])
            self.assertLessEqual(abs(phone.taps[1][0]-CROSS[0]), 2)
            self.assertEqual(phone.report["submitted"], not ended)
            self.assertEqual(phone.report["reason"], EXPIRED if ended else "ranked_lobby_observed")
            self.assertEqual((phone.week/"submit.verified").exists(), not ended)
            self.assertEqual((phone.week/"submit.expired").exists(), ended)

    def test_dimmed_non_spend_modal_dismisses_via_pink_x_and_resubmits_while_blocking_spend_and_two_buttons(self):
        generic_notice = modal("网络波动，活动数据刷新完成", caption="活动公告")
        kind, pt = response(observation(generic_notice))
        self.assertEqual(kind, "error")
        self.assertLessEqual(max(abs(pt[i] - CROSS[i]) for i in (0, 1)), 2)

        # Two-button dialog MUST NOT be dismissed even with a pink close X.
        def paint_two_btns(frame):
            frame[208:512, 149:1130] = (70, 44, 8)
            paint_close(frame, *CROSS, size=50)
            frame[440:515, 290:540] = (230, 230, 230)
            frame[440:515, 740:990] = (20, 240, 180)

        two_btn_modal = Scene(
            [word("活动提示", (190, 225, 159, 41)), word("普通消息", (491, 380, 180, 35))],
            blue=None, coins=None, paint=paint_two_btns,
        )
        self.assertEqual(response(observation(two_btn_modal)), (None, None))

        # Spend or account modal with pink X MUST halt immediately.
        for bad in ("购买特惠礼包", "另一台设备登录"):
            with self.subTest(bad=bad), self.assertRaises(Halt):
                response(observation(modal(bad, caption="提示")))

        # End-to-end replay: generic dimmed non-spend modal -> close X -> retry finish -> ranked lobby!
        ui = Replay([retained()]*4 + [generic_notice, retained(), lobby(), lobby()])
        res = ui.play(self.root / "generic_notice")
        self.assertEqual(res.stop_reason, "ranked_lobby_observed")
        self.assertEqual([ui.clicks[0], ui.clicks[-1]], [SUBMIT, SUBMIT])
        self.assertEqual(len(ui.clicks), 3)
        self.assertEqual(res.history[-1]["submit_attempts"], 2)
