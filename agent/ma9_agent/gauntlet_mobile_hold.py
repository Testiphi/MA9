"""Foreground qualification retention and one explicitly confirmed Sunday submission session."""
from __future__ import annotations

from datetime import timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import time

from .game_client import CHANNEL_BY_PACKAGE
from .gauntlet_budget import Budget
from .gauntlet_controls import nearby, verified_race_target
from .gauntlet_daily_fsm import GauntletScreenState as Screen, observe_gauntlet_screen
from .gauntlet_guard import Halt, compact, merged
from .gauntlet_hold import MAX_LATENESS, REVIEW_LEAD, SundayWindow, _receipt
from .gauntlet_submission import EXPIRED, QualificationGuard, recovered_finish
from .gauntlet_mobile_defense import confirmed_hold_due, defense_options
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION
from .selection_runtime import frame_of, ocr_roi
from .settlement_watch import SettlementWindow, captured
from .viewport import action_layout, capture_overlay

_PREPARE, _HOLD = "defense_prepare", "defense_hold"
_NEW_SERIES_SECONDS = 15 * 60
_BAD_RESULT = "防守成绩、赛期或账号状态未确认，已保留当前画面"
_PENDING = "本期已有进组操作记录，请在游戏内核对，未重复提交"
_CHANNEL = "游戏已不在前台或渠道未确认，已停止防守任务"
_UNCONFIRMED = "未能确认进组结果，请在游戏内核对，勿重复提交"


def _scores(values):
    if (not isinstance(values, (list, tuple)) or len(values) != 5
            or any(type(v) is not int or not 5000 <= v <= 180000 for v in values)):
        raise Halt(_BAD_RESULT)
    return tuple(values)


def _verify_handoff(record, event, clock, times, may_prepare):
    """Require a complete ledger handoff before scheduling a potentially irreversible action."""
    prepared, reused = record.get("prepared_defense"), record.get("reused_defense")
    races = record.get("races")
    if (record.get("event") != event or record.get("mode") != "race"
            or record.get("pending_challenge") is not False or record.get("attempted") is not False
            or record.get("submitted") is not False or record.get("ticket_debits") != []
            or any(type(record.get(k)) is not int or record[k] != 0 for k in ("refreshes", "completed_challenges"))
            or type(prepared) is not bool or type(reused) is not bool or prepared == reused
            or not isinstance(races, list) or len(races) != (5 if prepared else 0)
            or prepared and not may_prepare or _scores(record.get("qualification_times_ms")) != times
            or record.get("hold_clock") != (clock if event == _HOLD else None)):
        raise Halt(_BAD_RESULT)
    for i, race in enumerate(races, 1):
        if (not isinstance(race, dict) or race.get("verified") is not True
                or type(race.get("race_slot")) is not int or race["race_slot"] != i):
            raise Halt(_BAD_RESULT)


def _board_scores(sample):
    from .gauntlet_mobile_defense_pages import defense_scoreboard

    return defense_scoreboard(sample)


def _lobby_identity(sample, page):
    from .gauntlet_mobile_defense_pages import lobby_identity

    return lobby_identity(sample, page)


def _binding(week, package, times):
    """The five times tie the signed-in player's screen to a week and client, not a stored balance."""
    signature = hashlib.sha256(json.dumps(times).encode()).hexdigest()
    binding = hashlib.sha256(json.dumps([week, package, signature]).encode()).hexdigest()
    return dict(week=week, times_ms=list(times), result=signature, binding=binding)


def _exists(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise Halt(_BAD_RESULT) from exc
    return True


def _load_bound_scores(folder, package):
    path = folder / "held.json"
    try:
        if not _exists(path):
            return None
        record = json.loads(path.read_bytes())
        times = _scores(record["times_ms"])
        expected = _binding(folder.name, package, times)
        if not all(record.get(k) == value for k, value in expected.items()):
            raise Halt(_BAD_RESULT)
        return times
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise Halt(_BAD_RESULT) from exc


def _read_held(folder, package):
    if _exists(folder / "submit.expired"):
        raise Halt("本期赛季已结束，未取得资格")
    if _exists(folder / "submit.json") or _exists(folder / "submit.verified"):
        raise Halt(_PENDING)
    return _load_bound_scores(folder, package)


def _verify_file(path, data, reason):
    try:
        record = json.loads(path.read_bytes())
        if not isinstance(record, dict) or not all(record.get(k) == value for k, value in data.items()):
            raise Halt(reason)
    except (OSError, TypeError, ValueError) as exc:
        raise Halt(reason) from exc


def _store(path, data, reason):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        Budget.write(path, data)  # Exclusive create, flush and fsync. Never overwrite an earlier intent.
        _verify_file(path, data, reason)
    except OSError as exc:
        raise Halt(reason) from exc


def _protected(frame, layout):
    overlay = capture_overlay(frame)
    if not overlay:
        return False
    l, t, r, b = overlay
    for region, anchor, vertical in (((67, 193, 1180, 103), "stretch", "center"),
                                     ((910, 590, 355, 126), "right", "bottom")):
        x, y, w, h = layout.roi_xywh_to_canvas(region, anchor, v_anchor=vertical)
        if l < x + w and t < y + h and r > x and b > y:
            return True
    return False


class MobileDefenseHold:
    """Pin one manual task before navigation. A saved result forbids starting another series."""

    def __init__(self, host, opts, strategy, guards_dir, *, clock=None, monotonic=None,
                 capture=frame_of, ocr=ocr_roi, sleep=time.sleep):
        self.host, self.opts, self.strategy = host, opts, strategy
        try:
            self.event, _, _ = defense_options(opts)
        except ValueError as exc:
            raise Halt("请从悬浮窗单独启动防守，并在本次进组前确认时间和日期") from exc
        self._approved_options = dict(opts)
        self.clock = opts["hold_clock"] if self.event == _HOLD else "23:44:59"
        self.window = SundayWindow(self.clock, clock=clock, monotonic=monotonic)
        self._due, self._cutoff = self.window.due, self.window.cutoff
        if self.event == _HOLD and self._due != confirmed_hold_due(opts):
            raise Halt("已确认的进组日期与本周不符，请重新确认")
        self._folder = Path(host.storage.data_root) / "config" / "gauntlet-hold" / self.window.key
        self._client = self._saved = self._suspended = None
        self._finished = self._checked = self._launch_checked = False
        self.io = QualificationGuard(host.context, capture, ocr, sleep, guards_dir, checkpoint=self._input)
        self.io.mobile_td = True

    def _input(self):
        ctx = self.host.context
        if self.host._stop_fn():
            raise Halt("tasker_stopping", "stopped")
        if getattr(getattr(self.host, "port", None), "supports_multitouch", None) is not True:
            raise Halt("请先确认 Shizuku 多指输入已就绪")
        if (getattr(ctx, "basic_cycle", None) is not None or getattr(self.host, "desktop", False)
                or self.opts != self._approved_options or type(self.opts.get("rounds")) is not int
                or self.event == _HOLD and self.opts.get("hold_confirmed") is not True
                or (self.window.key, self.window.value, self.window.due, self.window.cutoff)
                != (self._folder.name, self.clock, self._due, self._cutoff)):
            raise Halt(_BAD_RESULT)
        try:
            ready = ctx.input_ready_fn()
            suspended = ctx.suspended_seconds_fn()
        except Exception as exc:
            raise Halt(_CHANNEL) from exc
        if (ready is not True or type(suspended) not in (float, int) or not math.isfinite(suspended)
                or suspended < 0 or self._suspended not in (None, suspended)):
            raise Halt("输入中断或任务暂停，请重新核对后启动")
        self._suspended = suspended

    def _foreground(self):
        self.io.check()
        try:
            package = self.host.context.daily_game_port.inspect()
        except Exception as exc:
            raise Halt(_CHANNEL) from exc
        self.io.check()
        if not isinstance(package, str) or package not in CHANNEL_BY_PACKAGE or self._client not in (None, package):
            raise Halt(_CHANNEL)
        self._client = package

    def check(self):
        """SundayWindow checks this same foreground task before each bounded sleep."""
        self.io.check()
        now = self.window.now()
        if now.date() not in (self._due.date(), self._due.date() - timedelta(days=1)):
            raise Halt("仅限北京时间周六、周日准备本期防守")
        self.window.remaining()

    def wait(self, seconds):
        start = self.window.monotonic()
        self.io.wait(seconds)
        if seconds >= 1 and self.window.monotonic() - start < seconds / 2:
            raise Halt("hold_clock_changed")
        if seconds >= 5 and self.window.remaining() > MAX_LATENESS:
            self._foreground()

    def preflight(self):
        """After read-only lobby inspection, before any qualification navigation or race."""
        self.check()
        self._foreground()
        self.check()
        times = _read_held(self._folder, self._client)
        if times and not self._checked:
            self.window.restore_timing(json.loads((self._folder / "held.json").read_bytes()).get("clock_anchor"))
            self.check()
        if self._finished or self._checked and self._saved != times:
            raise Halt(_BAD_RESULT)
        self._saved, self._checked = times, True
        return times

    def check_start(self):
        """Reserve setup and all five races, never start again from a retained scoreboard."""
        if not self._checked or self.preflight() is not None:
            raise Halt("本期防守成绩已保留或尚未核实，请回到资格赛结果页")
        left = self.window.remaining() if self.event == _HOLD else (
            self._due.replace(minute=43, second=0) - self.window.now()).total_seconds()
        if left < _NEW_SERIES_SECONDS:
            raise Halt("距进组时间不足 15 分钟，未新开五场防守")
        self._launch_checked = True

    def _classify(self, sample):
        text = merged(sample.words)
        if CRITICAL.search(text) or re.search(r"并行存取|(?:切换|更换)[账帐][号户]|登出|退出登录|切换区服", text):
            raise Halt(_BAD_RESULT)
        return observe_gauntlet_screen(sample.words, frame=sample.frame, strategy_data=self.strategy)

    def _pair(self, times, record, *, review=None):
        self.check()
        last_frame = self.io.frame
        sample = self.io.read("mobile_hold_review" if review else "mobile_hold_initial")
        page = self._classify(sample)
        geometry = action_layout(sample.frame)
        if not geometry or page.screen is not Screen.QUALIFICATION_RESULTS:
            raise Halt(_BAD_RESULT)

        def verify(current):
            nonlocal last_frame
            if (current.frame is last_frame or action_layout(current.frame) != geometry
                    or _protected(current.frame, geometry)
                    or PRICE_OR_CONFIRMATION.search(merged(current.words))
                    or sum(bool(re.fullmatch(r"[0-9]{2}:[0-5][0-9]\.[0-9]{3}", compact(r.get("text"))))
                           for r in current.words) != 5
                    or _scores(_board_scores(current)) != times):
                raise Halt(_BAD_RESULT)
            last_frame = current.frame
            if review is not None:
                review.poll()
                captured()

        point = verified_race_target(self.io, sample, page, self._classify,
                                     labels=("完成资格赛",), verify_sample=verify)
        self.check()
        return geometry, page.selected_zone, point

    def finish(self, times_ms, record):
        """Persist a verified result, then either return immediately or await the confirmed time."""
        if not self._checked or self._finished:
            raise Halt(_BAD_RESULT)
        self._finished = True
        times = _scores(times_ms)
        _verify_handoff(record, self.event, self.clock, times, self._launch_checked and self._saved is None)
        if self._saved is not None and times != self._saved:
            raise Halt(_BAD_RESULT)
        try:
            started = self.window.monotonic()
            proof = self._pair(times, record)
            self._foreground()
            self.check()
            if _read_held(self._folder, self._client) != self._saved:
                raise Halt(_BAD_RESULT)
            held = _binding(self._folder.name, self._client, times)
            if self._saved is None:
                if anchor := self.window.timing_record():
                    held["clock_anchor"] = anchor
                _store(self._folder / "held.json", held, _BAD_RESULT)
            if _read_held(self._folder, self._client) != times:
                raise Halt(_BAD_RESULT)
            record.update(phase="stop_hold_qualified", screen="qualification_results", reason="qualification_held",
                          qualification_times_ms=list(times), submitted=False, attempted=False, hold_screen=True)
            if self.event == _PREPARE:
                return
            lead = min(MAX_LATENESS * .8, max(REVIEW_LEAD, self.window.monotonic() - started))
            record.update(hold_due=self._due.isoformat(timespec="seconds"), hold_clock=self.clock)
            moment = (f"赛事剩余 {self.window.advance} 秒" if self.window.event_end is not None
                      else f"周日 {self.clock}（北京时间）")
            self.host._emit_log(f"[擂台] 已保留五场成绩，等待{moment}进组，请保持游戏在前台")
            self.window.wait(self, lead=lead)
            self._submit(times, proof, held["result"], record)
        except Halt:
            raise
        except Exception as exc:
            raise Halt(_UNCONFIRMED if record.get("attempted") else _BAD_RESULT) from exc

    def _review_clock(self):
        # Rechecked by the port after its cooperative input wait, right before delivery.
        self.check()
        return self.window.monotonic()

    def _submit(self, times, proof, signature, record):
        if self.event != _HOLD or self.opts.get("hold_confirmed") is not True:
            raise Halt(_BAD_RESULT)
        _verify_handoff(record, self.event, self.clock, times, self._launch_checked and self._saved is None)
        with SettlementWindow(MAX_LATENESS, clock=self._review_clock) as review:
            current = self._pair(times, record, review=review)
            if current[:-1] != proof[:-1] or not nearby(current[-1], proof[-1]):
                raise Halt(_BAD_RESULT)
            self._foreground()
            self.window.wait(self)
            self.check()
            if _read_held(self._folder, self._client) != times:
                raise Halt(_BAD_RESULT)
            review.check()
            pending = self._folder / "submit.json"
            intent = dict(scheduled=self._due.isoformat(timespec="seconds"), result=signature)
            if record.get("hold_due") != intent["scheduled"]:
                raise Halt(_BAD_RESULT)
            _store(pending, intent, _PENDING)
            self._foreground()
            if _load_bound_scores(self._folder, self._client) != times or _exists(self._folder / "submit.verified"):
                raise Halt(_BAD_RESULT)
            _verify_file(pending, intent, _PENDING)
            _verify_handoff(record, self.event, self.clock, times, self._launch_checked and self._saved is None)
            review.check()
            left = self.window.remaining()
            if left > 0:
                raise Halt("hold_clock_changed")
            tick = self.window.now()
            record.update(attempted=True, attempted_at=tick.isoformat(timespec="microseconds"),
                          delay_seconds=max(0., -left), reason="hold_submit_unverified", hold_screen=False,
                          submit_attempts=1, time_source=self.window.source, advance_seconds=self.window.advance,
                          remaining_seconds=self.window.advance + left)
            self.io.tap(current[-1], _UNCONFIRMED)
        page = self._confirm_lobby(times, proof, record, pending, intent)
        self._foreground()
        self.window.now()
        if page is None:
            _store(self._folder / "submit.expired", dict(result=signature, reason=EXPIRED), _UNCONFIRMED)
            record.update(phase="stop_season_ended")
            return
        _store(self._folder / "submit.verified", dict(result=signature, screen=page.screen.value), _UNCONFIRMED)
        record.update(phase="stop_daily_done", reason="ranked_lobby_observed", screen=page.screen.value,
                      receipt=page.screen.value, submitted=True)

    def _confirm_lobby(self, times, proof, record, pending, intent):
        previous = last_frame = None

        def classify(sample):
            nonlocal previous, last_frame
            page = self._classify(sample)
            if (page.screen is not Screen.RANKED_LOBBY or PRICE_OR_CONFIRMATION.search(merged(sample.words))
                    or None in (page.tickets_cur, page.tickets_max)):
                previous = last_frame = None
            else:
                identity = _lobby_identity(sample, page)
                if (sample.frame is last_frame or action_layout(sample.frame) != proof[0]
                        or previous is not None and previous != identity):
                    raise Halt(_UNCONFIRMED)
                previous, last_frame = identity, sample.frame
            return page

        def authorize():
            self._foreground()
            _verify_file(pending, intent, _PENDING)
            if _load_bound_scores(self._folder, self._client) != times or _exists(self._folder / "submit.verified"):
                raise Halt(_BAD_RESULT)

        def again(sample):
            if action_layout(sample.frame) != proof[0] or _protected(sample.frame, proof[0]):
                raise Halt(_BAD_RESULT)
            point = recovered_finish(sample, proof[-1], intent["result"])
            authorize()
            if not nearby(point, proof[-1]) or self.window.until_end() <= 0:
                raise Halt(_UNCONFIRMED)
            self.io.tap(point, _UNCONFIRMED)

        return _receipt(self.io, classify, window=self.window, retry=again, before_input=authorize, record=record)
