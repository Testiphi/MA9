"""One foreground qualifier task, one Beijing Sunday and a recoverable submission."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import time

from .gauntlet_budget import Budget
from .gauntlet_controls import center, credible, inside, nearby, verified_race_target
from .gauntlet_guard import Halt, compact, merged, require_clear
from .gauntlet_submission import EXPIRED, event_seconds, recovered_finish
from .screen_risk import PRICE_OR_CONFIRMATION

BEIJING = timezone(timedelta(hours=8))
DEFAULT_CLOCK = "23:44:00"
MAX_LATENESS = 5
REVIEW_LEAD = .65
IDLE_INTERVAL_MS = 100
SUBMIT_RESEND_INTERVAL_S = 1.8
UNKNOWN_WAIT_BUDGET_S = 18.0
BEIJING_CLOCK_RETRY_GRACE_S = 60.0
LATEST_CLOCK = "23:44:55"  # Leave at least five seconds before the Sunday cutoff.
_CLOCK = re.compile(r"23:(?:3[5-9]|4[0-4]):[0-5][0-9]")
_LAP = re.compile(r"([0-2][0-9]):([0-5][0-9])\.(\d{3})")


def validate_clock(value):
    if not isinstance(value, str) or not _CLOCK.fullmatch(value) or value > LATEST_CLOCK:
        raise ValueError("hold_time_invalid")
    return value


class SundayWindow:
    """Pin the civil date before navigation. Never roll a late call into next week."""

    def __init__(self, value, *, clock=None, monotonic=None):
        self.value = validate_clock(value)
        self.clock = clock or (lambda: datetime.now(BEIJING))
        self.monotonic = monotonic or time.monotonic
        self.previous = self.event_end = None
        start = self.now()
        sunday = start.date() + timedelta(days=6-start.weekday())
        self.due = datetime.combine(sunday, datetime.strptime(value, "%H:%M:%S").time(), BEIJING)
        self.cutoff = self.due.replace(minute=45, second=0)
        self.advance = int((self.cutoff - self.due).total_seconds())
        self.key = sunday.strftime("%Y%m%d")
        self.missed_on_entry = start >= self.cutoff or start > self.due + timedelta(seconds=MAX_LATENESS)

    def now(self):
        current = self.clock()
        if current.tzinfo is None or current.utcoffset() is None:
            raise Halt("hold_clock_changed")
        current = current.astimezone(BEIJING)
        tick = self.monotonic()
        if self.previous is not None:
            wall, elapsed = self.previous
            delta = (current - wall).total_seconds()
            if tick < elapsed or self.event_end is None and (delta < 0 or abs(delta - (tick-elapsed)) > 1):
                raise Halt("hold_clock_changed")
        self.previous = current, tick
        return current

    def observe_event(self, sample, screen, captured_at=None):
        """A trustworthy event timer pins a monotonic deadline before the five races."""
        seconds = event_seconds(sample, screen)
        if seconds is None:
            return False
        tick = self.monotonic() if captured_at is None else captured_at
        estimated = tick + seconds
        if self.event_end is not None:
            if abs(estimated - self.event_end) > 3:
                raise Halt("hold_clock_changed")
            return True
        local = (self.cutoff - self.now()).total_seconds() + self.monotonic() - tick
        if abs(seconds - local) > 300:
            return False
        self.event_end = estimated
        return True

    @property
    def source(self):
        return "event_countdown" if self.event_end is not None else "beijing_clock"

    def timing_record(self):
        if self.event_end is None:
            return None
        tick = self.monotonic()
        return dict(event_end=self.event_end, tick=tick, wall=self.now().timestamp())

    def restore_timing(self, data):
        """Resume an observed deadline only in the same monotonic timebase and Sunday window."""
        import math
        if self.event_end is not None or not isinstance(data, dict):
            return
        end, tick, wall = (data.get(k) for k in ("event_end", "tick", "wall"))
        if not all(type(x) in (int, float) and math.isfinite(x) for x in (end, tick, wall)):
            return
        elapsed = self.monotonic() - tick
        if (0 <= elapsed <= 48*3600 and 0 <= end-tick <= 48*3600
                and abs(self.now().timestamp() - wall - elapsed) <= 2
                and abs(self.cutoff.timestamp() - wall - (end-tick)) <= 300):
            self.event_end = end

    def until_end(self):
        now = self.now()
        if self.event_end is not None:
            return self.event_end - self.monotonic()
        return (self.cutoff - now).total_seconds()

    def retry_window_open(self) -> bool:
        """Allow idempotent submission retries until event end, plus up to 60s grace on beijing_clock."""
        rem = self.until_end()
        if self.event_end is not None:
            return rem > 0
        return rem > -BEIJING_CLOCK_RETRY_GRACE_S

    def receipt_expired(self) -> bool:
        rem = self.until_end()
        return rem < (-20.0 if self.event_end is not None else -(BEIJING_CLOCK_RETRY_GRACE_S + 15.0))

    def remaining(self):
        seconds = self.until_end()
        left = round(seconds - self.advance, 6)
        if seconds <= 0 or left < -MAX_LATENESS and self.event_end is None:
            raise Halt("hold_window_missed", "stop_hold_qualified")
        return left

    def wait(self, io, *, lead=0.):
        idle = getattr(getattr(io, "context", None), "run_action", None)
        while True:
            io.check()
            delay = round(self.remaining() - lead, 6)
            if delay <= 0:
                return
            # On the native agent a Python stop poll crosses IPC and writes
            # framework logs. DoNothing checks Stop locally between repeats,
            # unlike a long pre_delay. No recognition or controller calls.
            if delay >= 5 and callable(idle):
                periods = int(min(30., delay-2.) * 1000 / IDLE_INTERVAL_MS)
                before = self.monotonic()
                node = "MA9HoldWait"
                result = idle(node, box=(0, 0, 0, 0), pipeline_override={node: {
                    "action": "DoNothing", "pre_delay": 0, "post_delay": 0,
                    "repeat": periods+1, "repeat_delay": IDLE_INTERVAL_MS, "next": [],
                    "pre_wait_freezes": 0, "post_wait_freezes": 0,
                }})
                io.check()
                if (not getattr(result, "success", False)
                        or self.monotonic() - before < periods * IDLE_INTERVAL_MS / 2000):
                    idle = None  # Legacy runtime without repeat support.
                continue
            # Leave the last seconds to the precise, interruptible wait.
            io.wait(min(30., delay))

    def check_resume(self, root, screen):
        """A retained run can return to its results but may never restart the five races."""
        from .gauntlet_daily_fsm import GauntletScreenState as Screen
        if screen in (Screen.HOME_DUEL_CARD, Screen.RANKED_LOBBY):
            return
        folder = Path(root) / "gauntlet-hold" / self.key
        if (folder / "submit.expired").exists():
            raise Halt(EXPIRED, "stop_season_ended")
        if (folder / "submit.json").exists() or (folder / "submit.verified").exists():
            raise Halt("hold_submit_unverified")
        if (folder / "held.json").exists() and screen is not Screen.QUALIFICATION_RESULTS:
            raise Halt("hold_result_unverified")


def enter_qualification(io, sample, obs, classify, window):
    """Do not confuse the orange entry with the finish or a paid restart underneath."""
    def verify(current):
        words = current.words
        header = [r for r in words if compact(r.get("text")) == "未取得排名"]
        text = merged(words)
        if (len(header) != 1 or not credible(header[0]) or not inside(center(header[0]), (75, 305, 530, 190))
                or text.count("资格赛") != 1 or PRICE_OR_CONFIRMATION.search(text)
                or re.search("完成资格赛|资格赛结果|重新开始|失利|重开|自动选车", text)):
            raise Halt("hold_result_unverified")

    try:
        point = verified_race_target(io, sample, obs, classify, labels=("资格赛",), verify_sample=verify)
    except Halt as exc:
        if exc.reason.startswith("race_button_"):
            raise Halt("hold_result_unverified") from exc
        raise
    if window.remaining() <= 0:
        raise Halt("hold_result_unverified")
    io.tap(point, "hold_result_unverified")
    io.wait(.8)


def _signature(sample):
    """Require five separate, non-zero clocks on the results row, including on resume."""
    require_clear(sample)
    words = sample.words
    headers = [r for r in words if compact(r.get("text")) == "资格赛结果"]
    controls = [r for r in words if compact(r.get("text")) == "完成资格赛"]
    text = merged(words)
    if (len(headers) != 1 or not credible(headers[0])
            or not inside(center(headers[0]), (60, 54, 215, 90))
            or len(controls) != 1 or not credible(controls[0])
            or not inside(center(controls[0]), (935, 600, 310, 108))
            or PRICE_OR_CONFIRMATION.search(text)
            or re.search(r"资格赛失利|未完成|未完赛|未能完成|中途退出|放弃|重开确认|DNF|00:00\.000", text)):
        raise Halt("hold_result_unverified")
    times = [None] * 5
    for row in words:
        point = center(row)
        label = compact(row.get("text"))
        match = _LAP.fullmatch(label)
        if not match:
            if inside(point, (67, 193, 1180, 103)) and re.search(r"[:;]|--|\d[.·]\d{3}", label):
                raise Halt("hold_result_unverified")
            continue
        if not credible(row) or not inside(point, (67, 193, 1180, 103)):
            raise Halt("hold_result_unverified")
        minute, second, millis = map(int, match.groups())
        elapsed = (minute*60 + second)*1000 + millis
        x, y = point
        slot = round((x-214)/234)
        if (not 5000 <= elapsed <= 180000 or slot not in range(5) or times[slot] is not None
                or abs(214+slot*234-x) > 54 or abs(y-248) > 27):
            raise Halt("hold_result_unverified")
        times[slot] = elapsed
    if None in times:
        raise Halt("hold_result_unverified")
    return hashlib.sha256(json.dumps(times).encode()).hexdigest()


def _verify_pair(io, sample, classify, expected):
    from .gauntlet_daily_fsm import GauntletScreenState as Screen

    def same(current):
        if (_signature(current) != expected
                or classify(current).screen is not Screen.QUALIFICATION_RESULTS):
            raise Halt("hold_result_unverified")

    try:
        return verified_race_target(io, sample, classify(sample), classify,
                                    labels=("完成资格赛",), verify_sample=same)
    except Halt as exc:
        if exc.reason.startswith("race_button_"):
            raise Halt("hold_result_unverified") from exc
        raise


def _receipt(io, classify, *, window, retry, before_input, record):
    """Observe sync, close safe non-spend modals, and idempotently retry unchanged scoreboard in window."""
    from .gauntlet_daily_fsm import GauntletScreenState as Screen
    previous = None
    retry_ready = False
    close_pending = False
    last_tap_t = window.monotonic()
    unknown_since = None
    while True:
        io.wait(.08 if retry_ready or previous is None else .16)
        current, kind, point = io.read_return()
        if kind == "ended":
            record.update(submitted=False, reason=EXPIRED, screen="season_ended", hold_screen=False)
            return None
        if kind:
            previous = None
            unknown_since = None
            if window.receipt_expired():
                raise Halt("hold_submit_unverified")
            if kind == "error":
                if not close_pending:
                    before_input()
                    io.tap(point, "hold_error_close_failed")
                    record["server_errors"] = record.get("server_errors", 0) + 1
                    retry_ready = close_pending = True
                    last_tap_t = window.monotonic()
                else:
                    close_pending = False
            continue

        close_pending = False
        require_clear(current)
        page = classify(current)
        text = merged(current.words)
        if (page.screen is Screen.RANKED_LOBBY and "满级车辆的额外图纸" in text
                and "多余的卡牌将被兑换为红" in text
                and PRICE_OR_CONFIRMATION.findall(text) == ["兑换"]):
            if window.receipt_expired():
                raise Halt("hold_submit_unverified")
            previous = None
            unknown_since = None
            continue
        if PRICE_OR_CONFIRMATION.search(text):
            raise Halt("hold_submit_unverified")
        if page.screen is Screen.QUALIFICATION_RESULTS:
            previous = None
            unknown_since = None
            now_t = window.monotonic()
            in_window = window.retry_window_open()
            if in_window and (retry_ready or (now_t - last_tap_t) >= SUBMIT_RESEND_INTERVAL_S):
                retry(current)
                record["submit_attempts"] = record.get("submit_attempts", 1) + 1
                retry_ready = False
                last_tap_t = window.monotonic()
                continue
            if (not in_window and (now_t - last_tap_t) >= SUBMIT_RESEND_INTERVAL_S) or window.receipt_expired():
                raise Halt("hold_submit_unverified")
            continue
        if page.screen is Screen.UNKNOWN:
            previous = None
            now_t = window.monotonic()
            if unknown_since is None:
                unknown_since = now_t
            if (now_t - unknown_since) >= UNKNOWN_WAIT_BUDGET_S or window.receipt_expired():
                raise Halt("hold_submit_unverified")
            continue
        unknown_since = None
        if page.screen is not Screen.RANKED_LOBBY:
            raise Halt("hold_submit_unverified")
        if (page.tickets_max != 5 or type(page.tickets_cur) is not int or not 0 <= page.tickets_cur <= 5):
            raise Halt("hold_submit_unverified")
        identity = (page.tickets_cur, page.selected_zone)
        if previous is not None:
            if identity != previous:
                raise Halt("hold_submit_unverified")
            io.evidence("qualified", "ranked_lobby")
            return page
        previous = identity


def _saved_result(path, signature, *, create=True):
    """A prior stop may resume only from the same five times."""
    try:
        if create and not path.exists():
            Budget.write(path, {"result": signature})
        if json.loads(path.read_bytes())["result"] != signature:
            raise Halt("hold_result_unverified")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise Halt("hold_result_unverified") from exc


def hold_and_submit(io, sample, classify, window, root, step):
    """Only the new explicit hold mode calls this method, while the task lock is held."""
    from .mp_runtime import _emit_mp_gui_log
    from .player_workflow import stage

    io.check()
    window.remaining()
    folder = Path(root) / "gauntlet-hold" / window.key
    pending = folder / "submit.json"
    verified = folder / "submit.verified"
    if pending.exists() or verified.exists():
        raise Halt("hold_submit_unverified")
    expected = _signature(sample)
    point = _verify_pair(io, sample, classify, expected)
    io.check()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Halt("hold_result_unverified") from exc
    _saved_result(folder / "held.json", expected)
    step.update(hold_due=window.due.isoformat(), submitted=False)
    if window.remaining() > REVIEW_LEAD:
        stage("擂台日常", evidence="debug/gauntlet_daily_run.json")
        moment = (f"赛事剩余 {window.advance} 秒" if window.event_end is not None
                  else f"周日 {window.value}（北京时间）")
        _emit_mp_gui_log(io.context, f"[擂台] 已保留五场资格赛成绩，等待{moment}进组")
        window.wait(io, lead=REVIEW_LEAD)
    io.check()
    _emit_mp_gui_log(io.context, "[擂台] 正在核对资格赛成绩和进组时间")
    # The original pair proves what was held. It cannot authorize the click.
    reviewed = window.monotonic()
    current = io.read("hold_result_review")
    target = _verify_pair(io, current, classify, expected)
    if not nearby(point, target):
        raise Halt("hold_result_unverified")
    io.evidence("qualification_result", "before_submit")
    window.wait(io)
    io.check()
    if window.monotonic() - reviewed > MAX_LATENESS:
        raise Halt("hold_result_unverified")
    _saved_result(folder / "held.json", expected, create=False)
    # One durable intent covers a foreground burst. An explicit refusal releases a retry only.
    try:
        Budget.write(pending, {"scheduled": window.due.isoformat(), "result": expected})
    except OSError as exc:
        raise Halt("hold_submit_unverified") from exc
    io.check()
    remaining = window.remaining()
    if remaining > 0:
        raise Halt("hold_clock_changed")
    step.update(action="submit_qualification", reason="hold_submit_unverified", target=target,
                attempted=True, delay_seconds=-remaining)
    def authorize():
        io.check()
        _saved_result(pending, expected, create=False)
        _saved_result(folder / "held.json", expected, create=False)
        if verified.exists():
            raise Halt("hold_submit_unverified")

    def again(fresh):
        confirmed = recovered_finish(fresh, target, expected)
        authorize()
        if not nearby(confirmed, target) or not window.retry_window_open():
            raise Halt("hold_submit_unverified")
        io.tap(confirmed, "hold_submit_unverified")

    try:
        step.update(submit_attempts=1, time_source=window.source, advance_seconds=window.advance)
        io.tap(target, "hold_submit_unverified")
        page = _receipt(io, classify, window=window, retry=again, before_input=authorize, record=step)
        io.check()
        if page is None:
            Budget.write(folder / "submit.expired", {"result": expected, "reason": EXPIRED})
            return None
        Budget.write(verified, {"result": expected, "screen": page.screen.value})
    except Halt as exc:
        if exc.reason == "invalid_frame":
            raise Halt("hold_submit_unverified") from exc
        raise
    except Exception as exc:
        raise Halt("hold_submit_unverified") from exc
    step.update(receipt=page.screen.value, submitted=True, reason="ranked_lobby_observed")
    return page
