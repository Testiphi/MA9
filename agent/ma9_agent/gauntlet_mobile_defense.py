"""Weekend qualifier preparation, bounded to a single foreground Android request."""
from __future__ import annotations

from datetime import datetime, timedelta
import time

from .gauntlet_controls import nearby, verified_race_target
from .gauntlet_cruise import cruise_options
from .gauntlet_daily_fsm import GauntletScreenState as Screen, observe_gauntlet_screen
from .gauntlet_guard import Halt
from .gauntlet_hold import BEIJING, validate_clock
from .gauntlet_submission import EXPIRED, QualificationGuard
from .gauntlet_mobile_defense_pages import (
    confirm_intro, defense_scoreboard, defense_setup, lobby_identity, menu_safe, multiplayer_tab,
)
from .gauntlet_mobile_qualifier import hold_results, run_qualification
from .gauntlet_mobile_ranked import _ranked_home_pair
from .selection_runtime import frame_of, ocr_roi
from .viewport import action_layout, capture_overlay


DEFENSE_EVENTS = ("defense_prepare", "defense_hold")


def confirmed_hold_due(opts):
    clock = validate_clock(opts.get("hold_clock"))
    reported = opts.get("hold_due")
    if not isinstance(reported, str) or len(reported) != 25:
        raise ValueError("本次定时进组需要确认北京时间和日期")
    due = datetime.fromisoformat(reported)
    if (due.weekday() != 6 or due.tzinfo != BEIJING
            or due.strftime("%H:%M:%S") != clock or due.isoformat(timespec="seconds") != reported):
        raise ValueError("本次定时进组的北京时间或日期不符")
    return due


def defense_options(opts):
    """No inherited queue, ticket, retry, submission or implicit time permissions."""
    event = opts.get("event")
    keys = {"event", "mode", "rounds"}
    cruise_options(opts)
    keys.update(set(opts) & {"sandbag_mode", "qualifier_cruise", "sandbag_qualifier_target_sec"})
    if event == "defense_hold":
        keys.update(("hold_clock", "hold_confirmed", "hold_due"))
        if opts.get("hold_confirmed") is not True:
            raise ValueError("本次定时进组需要单独确认")
        confirmed_hold_due(opts)
    if (event not in DEFENSE_EVENTS or set(opts) != keys or opts.get("mode") != "race"
            or type(opts.get("rounds")) is not int or opts["rounds"] != 1):
        raise ValueError("擂台防守只能手动单独运行一次")
    return event, "race", 1


class MobileDefenseRun:
    """Only a verified free qualifier can launch. A retained run may only revisit its scores."""

    def __init__(self, host, strategy, ledger, runner, hold, record, evidence_dir, *,
                 capture=frame_of, ocr=ocr_roi, sleep=time.sleep):
        self.host, self.strategy = host, strategy
        self.ledger, self.runner, self.hold = ledger, runner, hold
        self.record, self.evidence_dir = record, evidence_dir
        self.backend = dict(capture=capture, ocr=ocr, sleep=sleep)
        self.io = QualificationGuard(host.context, capture, ocr, sleep, evidence_dir)
        self.entered_unranked = False

    def classify(self, sample):
        return observe_gauntlet_screen(sample.words, frame=sample.frame, strategy_data=self.strategy)

    def read(self, stage):
        previous = self.io.frame
        tick = self.hold.window.monotonic()
        sample = self.io.read(stage)
        geometry = action_layout(sample.frame)
        if (not geometry or sample.frame is previous
                or previous is not None and geometry != action_layout(previous)):
            raise Halt("擂台画面重复或显示区域改变，请重新核对")
        page = self.classify(sample)
        self.hold.window.observe_event(sample, page.screen, tick)
        self.record["screen"] = page.screen.value
        self.ledger.check_wallet(sample, same=True)
        return sample, page

    def _check_time(self):
        self.io.check()
        self.hold.preflight()
        if self.hold.window.remaining() <= 0:
            raise Halt("进组时间已到，未再开启新操作")

    def _open(self, point, stage):
        overlay = capture_overlay(self.io.frame)
        if overlay:
            l, t, r, b = overlay
            if l-55 < point[0] < r+55 and t-25 < point[1] < b+25:
                raise Halt("擂台入口被遮挡，请先移开悬浮窗")
        self._check_time()
        self.io.tap(point, "未确认擂台入口操作，已停止")
        self.io.wait(1.)
        return self.read(stage)

    def _home(self, sample, page):
        menu_safe(sample)
        self.io.wait(.3)
        other, current = self.read("defense_rank_check")
        menu_safe(other)
        rank = _ranked_home_pair(sample, page, other, current, qualification=True)
        return current.home_duel_target if rank == "unranked" else None

    def _lobby(self, sample, page):
        identity = lobby_identity(sample, page)
        self.io.wait(.3)
        other, current = self.read("defense_lobby_check")
        if lobby_identity(other, current) != identity:
            raise Halt("擂台排名或赛区发生变化")

    def _intro(self, sample, page):
        def check(current):
            confirm_intro(current)
            self.ledger.check_wallet(current, same=True)

        point = verified_race_target(self.io, sample, page, self.classify, labels=("资格赛",), verify_sample=check)
        after = self._open(point, "defense_open_qualifier")
        self.entered_unranked = True
        return after

    def _tab(self, sample):
        point = multiplayer_tab(sample)
        self.io.wait(.3)
        fresh, current = self.read("defense_home_check")
        if current.screen is not Screen.UNKNOWN or not nearby(point, multiplayer_tab(fresh)):
            raise Halt("游戏首页发生变化")
        return self._open(point, "defense_multiplayer_tab")

    def _skip(self):
        self.record.update(phase="stop_already_ranked", reason="already_ranked")
        return True, "skipped", "已进组，保留现有防守成绩。"

    def execute(self):
        sample, page = self.read("defense_initial")
        if page.screen is Screen.RANKED_LOBBY:
            self._lobby(sample, page)
            return self._skip()
        target = None
        if page.screen is Screen.HOME_DUEL_CARD:
            target = self._home(sample, page)
            if not target:
                return self._skip()
        expected = self.hold.preflight()
        if page.screen is Screen.UNKNOWN:
            sample, page = self._tab(sample)
            if page.screen is not Screen.HOME_DUEL_CARD:
                raise Halt("未能确认擂台卡片，已停止")
            target = self._home(sample, page)
            if not target:
                return self._skip()
        if target:
            sample, page = self._open(target, "defense_enter_duel")
            if page.screen is Screen.RANKED_LOBBY:
                self._lobby(sample, page)
                return self._skip()
        if page.screen is Screen.QUALIFICATION_INTRO:
            sample, page = self._intro(sample, page)
        if page.screen is Screen.QUALIFICATION_RESULTS:
            verified, times = hold_results(self.io, sample, self.classify, expected=expected,
                                           scoreboard=defense_scoreboard)
            self.ledger.check_wallet(verified, same=True)
            self.record["reused_defense"] = True
        elif page.screen is Screen.QUALIFICATION_SETUP:
            if expected is not None or self._previous_start():
                raise Halt("本周已有资格赛记录，未能确认相同的五场成绩，未重打")
            if not self.entered_unranked:
                raise Halt("请从未取得排名的擂台入口开始，已保留当前阵容")
            times = self._prepare(sample, page)
        else:
            raise Halt("无法确认擂台进度，未重开或提交")
        return self._finish(times, expected)

    def _previous_start(self):
        # Covers a process death between booking race five and saving the retained result.
        last = self.ledger.starts.last("qualification")
        if last is None:
            return False
        monday = self.hold.window.due.date() - timedelta(days=6)
        return datetime.fromtimestamp(last.updated, BEIJING).date() >= monday

    def _prepare(self, sample, page):
        self.hold.check_start()
        tracks, auto = defense_setup(sample, page)
        if auto is not None:
            self.io.wait(.35)
            fresh, current = self.read("defense_empty_check")
            other_tracks, point = defense_setup(fresh, current)
            if tracks != other_tracks or not nearby(auto, point):
                raise Halt("资格赛阵容发生变化，未自动选车")
            self.hold.check_start()
            self.host._emit_log("[擂台] 五个车位均为空，使用游戏内自动选车。")
            sample, page = self._open(point, "defense_auto_receipt")
            if defense_setup(sample, page) != (tracks, None):
                raise Halt("自动选车后未确认原五图和完整阵容")

        def verify_setup(current):
            self.ledger.check_wallet(current, same=True)
            if defense_setup(current, self.classify(current)) != (tracks, None):
                raise Halt("资格赛发车前阵容或赛道发生变化")

        def verify_results(current):
            layout = self.classify(current).layout_result or {}
            if layout.get("layout") == "result_cards":
                for slot in layout.get("slots", ()):
                    if slot.get("big") and slot.get("small") and (
                            slot["big"], slot["small"]) != tracks[slot["slot"]-1]:
                        raise Halt("资格赛成绩页与开赛前赛道不符")
            return defense_scoreboard(current)

        def before_start(slot):
            self._check_time()
            if slot == 1:
                self.hold.check_start()

        self.host._emit_log("[擂台] 已确认五场均未跑，正在准备防守成绩。")
        times = run_qualification(
            self.host.context, self.strategy, self.runner, self.ledger, self.evidence_dir,
            scoreboard=verify_results, verify_setup=verify_setup, before_start=before_start, **self.backend,
        )
        races = self.record["races"]
        if len(self.ledger.settled) == 1:
            results = self.ledger.settled[0]["results"]
            if (len(races) != 5 or not all(r.get("race_slot") == i and r.get("verified") is True
                                          for i, r in enumerate(races, 1))
                    or tuple(r["own"] for r in results) != tuple(times)):
                raise Halt("资格赛逐场记录与结果不一致，未进组")
            self.record["prepared_defense"] = True
        elif not races and not self.ledger.settled:
            # The next fresh observation was already a result, so no race was started.
            self.record["reused_defense"] = True
        else:
            raise Halt("未确认资格赛逐场结算")
        return times

    def _finish(self, times, expected):
        if (len(times) != 5 or any(type(t) is not int or not 5_000 <= t <= 180_000 for t in times)
                or expected is not None and tuple(times) != tuple(expected)
                or self.ledger.permit is not None or self.ledger.starts.current is not None
                or self.ledger.debits):
            raise Halt("资格赛成绩或发车记录未能核对，未进组")
        blue, coins = self.ledger.last_wallet or (None, None)
        self.record.update(blue_before=blue, blue_after=blue, coins_before=coins, coins_after=coins,
                           qualification_times_ms=list(times), screen="qualification_results", hold_screen=True)
        self.io.check()
        self.hold.finish(tuple(times), self.record)
        if self.record["event"] == "defense_prepare":
            if self.record["submitted"] or self.record["attempted"] or not self.record["hold_screen"]:
                raise Halt("防守保留状态异常，请在游戏内核对")
            return True, "completed", "已保留五场防守成绩，未进组。"
        if self.record.get("reason") == EXPIRED:
            return True, "skipped", "本期赛季已结束，未能进组，已停止重试。"
        if not self.record["submitted"] or not self.record["attempted"] or self.record["hold_screen"]:
            raise Halt("未能确认定时进组，请在游戏内核对")
        return True, "completed", "已按指定时间进组，并确认擂台排名。"
