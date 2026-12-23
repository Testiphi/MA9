"""One read-only settlement window and local stop evidence for both hosts.

Page recognizers own all target, wallet, price and confirmation checks. This
module can prevent an action. It cannot supply a target or grant permission.
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import re
from time import monotonic


class SettlementTimeout(RuntimeError):
    """An observation or input reached the end of its original window."""


_active: ContextVar[SettlementWindow | None] = ContextVar("ma9_settlement", default=None)


def before_input(kind=None):
    """Every settlement path shares the same observation and deadline."""
    window = _active.get()
    if window is not None:
        window.check_input(kind)


@contextmanager
def dispatching(kind):
    """Charge before posting. A failed acknowledgement cannot return the frame."""
    window = _active.get()
    if window is None:
        yield
        return
    window.check_input(kind)
    window.forward = (kind, window.captures, window.polls)
    try:
        yield
    finally:
        window.forward = None


def before_delivery(kind, *, wait=None):
    """Final check at either port. A forwarded action has already been charged."""
    window = _active.get()
    if window is None:
        return wait is None or not wait()
    origin = (kind, window.captures, window.polls)
    if wait is not None and wait():
        return False
    if origin != (kind, window.captures, window.polls):
        window.reject_input("frame_changed")
    if window.forward is None:
        window.check_input(kind)
    else:
        if window.forward != origin:
            window.reject_input("frame_changed")
        window.forward = None
        window.check_input()
    return True


def captured(*, valid=True):
    """Invalidate on capture failure without masking the original exception."""
    window = _active.get()
    if window is not None:
        if not valid:
            window.hold("capture_failed")
            return
        window.captures += 1
        window.check()


class ResultInterrupted(RuntimeError):
    """A result page lost its server session. It must not authorize any input."""


class ResultConnection:
    """A read-only veto for the gap between finishing and a usable result.

    A timer under a connection message proves neither settlement nor a reward.
    Normal verification must start again from fresh observations. This object
    never supplies a click, a receipt, a reconnect or a new time budget.
    """

    WAIT = "result_server_wait"
    RESET = "result_session_reset"
    UNKNOWN = "server_result_unknown"
    RISK = "result_wait_risk"
    CHANGED = "result_identity_changed"
    STOPS = frozenset((RESET, UNKNOWN, RISK, CHANGED))

    def __init__(self):
        self.waits = self.loading = self.observations = 0
        self.timer = None
        self.reason = None

    def observe(self, words, frame):
        from .screen_evidence import merged

        if self.reason in self.STOPS:
            return self.reason
        text = merged(words)
        server = ("正在连接服务器" in text or "连接服务器中" in text or "CONNECTINGTOSERVER" in text)
        result = "比赛结果" in text or "你的用时" in text or "比赛奖励" in text or "RACERESULTS" in text
        if not self.waits and not (server and result):
            return None

        from .currency_guard import is_forbidden_purchase_visual
        from .screen_risk import receipt_control_veto

        self.observations += 1
        timer = re.search(r"你的用时(\d\d)[:：]([0-5]\d)[.:：](\d{3})(?!\d)", text)
        if timer and result:
            if self.timer and timer.groups() != self.timer:
                self.reason = self.CHANGED
                return self.reason
            self.timer = timer.groups()

        opening = ("适龄提示" in text and any(k in text for k in ("竞速传奇", "出版单位", "著作权人", "ISBN")))
        self.loading = self.loading + 1 if opening else 0
        if server:
            self.waits += 1
        if not server and not opening and not result:
            return None
        if (receipt_control_veto(words, frame)
                or (frame is not None and is_forbidden_purchase_visual(frame))):
            self.reason = self.RISK
        elif self.loading >= 2:
            self.reason = self.RESET
        elif not server and not opening and (not self.timer or timer):
            self.reason = None
        else:
            self.reason = self.WAIT
        return self.reason

    def evidence(self):
        return dict(waits=self.waits, observations=self.observations,
                    loading_frames=self.loading, timer_seen=self.timer is not None)


class SettlementWindow:
    """Track one race. Evidence from interrupted lobby observations cannot join."""

    def __init__(self, seconds, *, clock=monotonic):
        self.clock = clock
        self.started = clock()
        self.deadline = self.started + seconds
        self.stage = "result"
        self.polls = self.captures = self.inputs = 0
        self.last_input = self.last_wait = self.waiting = None
        self._exit = None
        self.held_capture = self.spent_capture = -1
        self.forward = self.input_veto = None
        self.waits = Counter()
        self.connection = ResultConnection()
        self.awaiting_result = False
        self._after_wait = None
        self.invalidate()

    def __enter__(self):
        if _active.get() is not None:
            raise RuntimeError("nested settlement")
        self._token = _active.set(self)
        return self

    def __exit__(self, *exc):
        _active.reset(self._token)

    def check(self):
        if self.clock() >= self.deadline:
            raise SettlementTimeout("settlement_timeout")

    def reject_input(self, reason):
        self.input_veto = reason
        raise SettlementTimeout("settlement_input_veto")

    def check_input(self, kind=None):
        self.check()
        if not self.polls or not self.captures:
            self.reject_input("no_observation")
        if self.waiting or self.awaiting_result or self.captures == self.held_capture:
            self.reject_input("observation_only")
        if kind is None:
            return
        if self.captures == self.spent_capture:
            self.reject_input("frame_spent")
        self.spent_capture = self.captures
        self.inputs += 1
        self.last_input = (self.stage, kind, self.polls, self.clock())
        self.invalidate()

    def poll(self):
        """Start the next observation, never extend the deadline or retry caps."""
        self.check()
        self.polls += 1
        self.waiting = None

    def invalidate(self):
        self._last_poll = -1
        self._last_capture = -1
        self._identity = None
        self.matches = 0

    @property
    def returning(self):
        return self._last_poll == self.polls

    def _wait(self, reason):
        self.waiting = self.last_wait = reason
        self.held_capture = self.captures
        self.waits[reason] += 1

    def hold(self, reason):
        """Discard this observation. No later path may act on it."""
        self.invalidate()
        self._wait(reason)

    def watch_exit(self, matches):
        """Bind a read-only verifier to one already completed button press."""
        self._exit = (self.inputs, self.captures, self.polls, self.clock(), matches)

    def waiting_for_exit(self):
        """Discard at most three immediately following, independently verified frames."""
        if not self._exit:
            return False
        inputs, capture, poll, when, matches = self._exit
        if (inputs != self.inputs or self.captures <= capture or not 1 <= self.polls - poll <= 3
                or self.clock() - when > 4 or not matches()):
            self._exit = None
            return False
        self.check()
        self._exit = (inputs, self.captures, poll, when, matches)
        self.hold("receipt_exit")
        return True

    def inspect_page(self, frame, words):
        """Hand a verified interruption back to the host, never a click target."""
        from .account_conflict import AccountConflictInterruption, verified_conflict_close_target

        self.check()
        if verified_conflict_close_target(frame, words) is not None:
            self.hold("account_conflict")
            # Only the host may wait or reconnect, using fresh stationary pairs.
            raise AccountConflictInterruption("account_conflict")
        blocked = self.connection.observe(words, frame)
        if blocked:
            self.stage = "result"
            self._after_wait = None
            self.awaiting_result = True
            self.hold(blocked)
            if blocked != ResultConnection.WAIT:
                raise ResultInterrupted(blocked)
            return True
        if self.awaiting_result:
            # No pre-gap candidate can pair with the recovered result.
            # Normal page checks still own every target and amount.
            from .screen_evidence import merged
            text = merged(words)
            page = next((k for k in ("比赛结果", "比赛奖励", "RACERESULTS") if k in text), None)
            key = (page, self.connection.timer) if page and ("继续" in text or "CONTINUE" in text) else None
            previous = self._after_wait
            self._after_wait = (key, self.captures, self.polls)
            if (not key or not previous or previous[0] != key
                    or previous[1] >= self.captures or previous[2]+1 != self.polls):
                self.stage = "result"
                self.hold("result_recheck")
                return True
            self.awaiting_result = False
        return False

    def wait_artwork(self, frame, words, popup, *, allow_badge):
        """Only a proven animation may defer the current symbol veto.

        No crop or filtered OCR escapes the recognizers. Both limits are per
        receipt, including interleaved animation, badge and lobby frames.
        """
        if not popup or popup.reason != "unverified_spend":
            return False
        from .mp_event_rewards import reward_badge_wait
        from .passive_screen import reveal_symbol_wait
        if allow_badge and self.waits["reward_badge"] < 4 and reward_badge_wait(words, popup, frame=frame):
            self.hold("reward_badge")
        elif self.waits["reveal_symbol"] < 10 and reveal_symbol_wait(frame, words, popup):
            self.hold("reveal_symbol")
        else:
            return False
        return True

    def returned(self, identity, *, required):
        """Only consecutive, distinct polls on the same identified page count."""
        self.check()
        if (self.waiting or self.awaiting_result or not self.polls or not self.captures
                or identity is None or self.returning
                or self.captures in (self.held_capture, self.spent_capture, self._last_capture)):
            return False
        self.stage = "return"
        if (self._last_poll != self.polls - 1 or self._identity != identity
                or self._last_capture != self.captures - 1):
            self.matches = 0
        self._last_poll, self._identity = self.polls, identity
        self._last_capture = self.captures
        self.matches += 1
        if self.matches < required:
            self._wait("return_candidate")
            return False
        return True

    def snapshot(self):
        evidence = dict(stage=self.stage, polls=self.polls, captures=self.captures,
                        elapsed_ms=round(1000 * (self.clock() - self.started)),
                        budget_ms=round(1000 * (self.deadline - self.started)),
                        waits=dict(self.waits), last_wait=self.last_wait, input_attempts=self.inputs)
        if self.input_veto:
            evidence["input_veto"] = self.input_veto
        if self.connection.observations:
            evidence["server"] = self.connection.evidence()
        if self.last_input:
            stage, kind, poll, when = self.last_input
            evidence["last_input"] = dict(stage=stage, kind=kind, poll=poll,
                                          elapsed_ms=round(1000 * (when - self.started)))
        return evidence


# Diagnostics are local data, never an action or recovery token. Only pass
# controlled codes through this boundary. Raw OCR, account IDs and coordinates
# stay out of the cycle summary.
def _code(value):
    if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,55}(?::[a-z_]{1,40})?", value):
        return value
    return None


def stop_detail(stage, reason, *, receipt=None, popup=None, result=False, timed=False):
    info = dict(version=1, stage=stage, cause=_code(reason) or "unverified",
                result_confirmed=bool(result), race_time_seen=bool(timed))
    if receipt:
        info["receipt"] = receipt
        info["stage"] = receipt["stage"]
        if isinstance(receipt.get("server"), dict) and receipt["server"].get("timer_seen"):
            info["race_time_seen"] = True
    if isinstance(popup, dict):
        info.update({name: code for name, value in (("popup", popup.get("kind") or popup.get("handoff_kind")),
                                                     ("guard", popup.get("reason") or popup.get("stop_reason")))
                     if (code := _code(value))})
    return info


def multiplayer_stop(row, status):
    popup = row.get("popup_outcome")
    selection = row.get("selection")
    if not isinstance(popup, dict):
        popup = {}
    if not isinstance(selection, dict):
        selection = {}
    receipt = row.get("settlement_trace")
    cause = (row.get("popup_failure") or row.get("match_error") or selection.get("popup_reason")
             or row.get("event_guard") or row.get("status") or status)
    stage = ("matching" if row.get("match_error") or row.get("start_sent") and not row.get("entered")
             else "race" if row.get("entered") else "start" if row.get("start_attempted")
             else "vehicle" if selection or row.get("detail_check") else "entry")
    if cause == "stopped_popup_guard":
        cause = popup.get("reason") or popup.get("stop_reason") or cause
    detail = stop_detail(stage, cause, receipt=receipt, popup=popup, result=row.get("result_confirmed"))
    server = row.get("result_connection")
    if isinstance(server, dict) and not receipt and not row.get("result_confirmed"):
        detail["stage"] = "result"
        detail["race_time_seen"] = bool(server.get("timer_seen"))
        detail["server"] = {k: server[k] for k in ("waits", "observations", "loading_frames", "timer_seen")
                            if isinstance(server.get(k), (int, bool))}
    check = _code(row.get("guard_check"))
    if check:
        detail["check"] = check
    return detail


def stop_label(detail):
    names = {"entry": "赛事入口", "vehicle": "车辆复核", "start": "发车复核", "race": "比赛中",
             "matching": "匹配", "result": "成绩页面", "reward": "奖励展示", "return": "返回复核",
             "wallet": "余额复核", "choice": "动态选卡", "pass": "通行证", "promotion": "晋级奖励",
             "conversion": "红币转换", "popup": "弹窗核验", "navigation": "页面导航", "ad": "广告关闭"}
    parts = [names.get(detail["stage"], "任务核验")]
    if detail["result_confirmed"]:
        parts.append("成绩已确认")
    elif detail["race_time_seen"]:
        parts.append("已有赛道计时")
    receipt = detail.get("receipt")
    if receipt:
        parts.append(f"观察 {receipt['polls']} 次")
    code = detail.get("check") or detail["cause"]
    if code == "account_conflict":
        code = "另一设备登录"
    elif code in ResultConnection.STOPS:
        code = {ResultConnection.RESET: "成绩连接中断后退回启动页，未重发",
                ResultConnection.UNKNOWN: "服务器未确认本局，未重发",
                ResultConnection.RISK: "成绩等待期间出现风险，未操作",
                ResultConnection.CHANGED: "连接前后成绩不一致，未重发"}[code]
    elif code == "huawei_overlay":
        code = "华为浮层中断本局，未重发"
    elif code == "hud_lost_without_result":
        code = "比赛画面消失，未确认成绩"
    elif code in ("settlement_timeout", "settlement_input_veto"):
        code = {"no_observation": "尚未核验结算画面",
                "frame_spent": "已拦截同帧重复操作",
                "frame_changed": "操作前画面已变化",
                "observation_only": "只读等待期间已拦截操作"}.get(
                    (receipt or {}).get("input_veto"), "结算等待超时" if code == "settlement_timeout" else "结算操作未核准")
    if code not in ("unverified", "stopped_popup_guard"):
        parts.append(code)
    return " · ".join(parts)
