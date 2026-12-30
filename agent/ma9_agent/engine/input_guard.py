"""Graceful input-channel disconnect suspension guard for engine hosts (zero ``maa`` imports).

When the host reports that input is unavailable mid-run:
  1. Suspends execution in place with a clear plain-Chinese prompt instead of letting failed
     taps escalate into false ``screen_frozen`` / ``Fault.CLIENT`` game restarts;
  2. Freezes engine monotonic budgets while suspended so state budgets never falsely expire;
  3. Invalidates cached page hints when the host allows execution to continue;
  4. Raises ``FaultError(Fault.INPUT, "input_channel_timeout")`` (which maps to ``Step.HALT``,
     never ``Step.RESTART``) if still disconnected after the wait timeout.
"""
from __future__ import annotations

import time
from typing import Any, Callable

from ..screen_risk import CHANNEL_CONSENT_PAUSE_PROMPT, SYSTEM_SHADE_PAUSE_PROMPT, detect_system_shade_overlay
from .channel_login_overlay import needs_consent
from .campaign import SystemClock
from .gateway import Stopped
from .recovery import Fault, FaultError

INPUT_DISCONNECTED_PROMPT = "触控已断开，请恢复输入通道"
DEFAULT_INPUT_WAIT_TIMEOUT_S = 300.0
DEFAULT_INPUT_WAIT_POLL_S = 0.25


def input_ready_of(context: Any) -> Callable[[], bool] | None:
    """Resolve an optional input-channel readiness probe from ``context``, ``port``, or controller."""
    direct = getattr(context, "input_ready_fn", None)
    if callable(direct):
        return direct
    port = getattr(context, "port", None)
    port_fn = getattr(port, "input_ready", None)
    if callable(port_fn):
        return port_fn
    ctrl = getattr(getattr(context, "tasker", None), "controller", None)
    ctrl_fn = getattr(ctrl, "is_input_ready", None)
    if callable(ctrl_fn):
        return ctrl_fn
    return None


def is_input_channel_ready(context: Any) -> bool:
    """Return True unless the context explicitly reports an offline input channel."""
    probe = input_ready_of(context)
    return True if probe is None else bool(probe())


def make_host_clock(context: Any, stopping: Callable[[], bool], *, clock_cls: Any = SystemClock) -> Any:
    """Construct a ``SystemClock`` honoring optional host pause-wait, suspended-time, and test mocks."""
    if clock_cls is not SystemClock:
        return clock_cls(stopping)
    pause_wait = getattr(context, "pause_wait_fn", None)
    if not callable(pause_wait):
        pause_wait = getattr(getattr(context, "port", None), "_pause_wait_fn", None)
    suspended_fn = getattr(context, "suspended_seconds_fn", None)
    return clock_cls(
        stopping,
        pause_wait=pause_wait if callable(pause_wait) else None,
        suspended_seconds=suspended_fn if callable(suspended_fn) else None,
    )


def takeover_prompt(rows):
    if detect_system_shade_overlay(rows):
        return SYSTEM_SHADE_PAUSE_PROMPT
    if needs_consent(rows):
        return CHANNEL_CONSENT_PAUSE_PROMPT


def interrupt_contacts(port):
    release = getattr(port, "interrupt_contacts", None)
    if callable(release):
        try:
            release()
        except Exception:
            pass  # A transport failure must not turn the hard stop into a retry.


class InputChannelGuard:
    """Cooperative suspend-on-disconnect barrier attached to ``Host``."""

    def __init__(
        self,
        context: Any,
        clock: Any,
        *,
        journal: Callable[..., Any] = lambda event, **fields: None,
        on_resume: Callable[[], None] | None = None,
        timeout_s: float | None = None,
        poll_s: float | None = None,
        wait_sleep: Callable[[float], None] = time.sleep,
        wall_monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._context = context
        self._takeover = None
        self._clock = clock
        self._journal = journal
        self._on_resume = on_resume
        self._ready_fn = input_ready_of(context)
        pause_wait = getattr(context, "pause_wait_fn", None)
        if not callable(pause_wait):
            pause_wait = getattr(getattr(context, "port", None), "_pause_wait_fn", None)
        self._pause_wait = pause_wait if callable(pause_wait) else None
        ctx_timeout = getattr(context, "input_wait_timeout_s", None)
        ctx_poll = getattr(context, "input_wait_poll_s", None)
        self._timeout_s = max(0.0, float(
            timeout_s if timeout_s is not None
            else (ctx_timeout if ctx_timeout is not None else DEFAULT_INPUT_WAIT_TIMEOUT_S)
        ))
        self._poll_s = max(0.01, float(
            poll_s if poll_s is not None
            else (ctx_poll if ctx_poll is not None else DEFAULT_INPUT_WAIT_POLL_S)
        ))
        self._wait_sleep = wait_sleep
        self._wall_monotonic = wall_monotonic
        self._last_external_suspended = self._external_suspended()

    def is_ready(self) -> bool:
        return self._takeover is None and (self._ready_fn is None or bool(self._ready_fn()))

    def check_screen(self, rows):
        """Latch until a new run. Never deliver an action prepared before takeover."""
        if not self._takeover and (prompt := takeover_prompt(rows)):
            self._takeover = prompt
            interrupt_contacts(getattr(self._context, "port", self._context))
            self._emit_gui_log(prompt)
            self._journal("input_suspended", reason="manual_takeover", message=prompt)
        if self._takeover:
            raise FaultError(Fault.INPUT, self._takeover)
        return rows

    def _external_suspended(self) -> float:
        ext_fn = getattr(self._clock, "external_suspended", None)
        return max(0.0, float(ext_fn())) if callable(ext_fn) else 0.0

    def _invalidate_after_suspend(self, *, observed_wait: bool = False) -> None:
        now = self._external_suspended()
        waited = observed_wait or now > self._last_external_suspended
        self._last_external_suspended = now
        if waited and self._on_resume is not None:
            self._on_resume()

    def _record_suspended(self, began: float, ext_before: float) -> float:
        waited = max(0.0, self._wall_monotonic() - began)
        ext_delta = max(0.0, self._external_suspended() - ext_before)
        local_delta = max(0.0, waited - ext_delta)
        recorder = getattr(self._clock, "record_suspended", None)
        if callable(recorder) and local_delta > 0.0:
            recorder(local_delta)
        return waited

    def _emit_gui_log(self, line: str) -> None:
        emitter = getattr(self._context, "emit_gui_log", None)
        if callable(emitter):
            try:
                emitter(line)
            except Exception:
                pass

    def ensure_ready(self) -> bool:
        """Wait for the host to authorize input and invalidate pre-suspend page hints."""
        if self._takeover:
            raise FaultError(Fault.INPUT, self._takeover)
        if self._ready_fn is None or self._ready_fn():
            self._invalidate_after_suspend()
            return True
        if self._clock.stopping():
            raise Stopped
        self._journal("input_suspended", reason="input_channel_disconnected", message=INPUT_DISCONNECTED_PROMPT)
        self._emit_gui_log(f"[输入挂起] {INPUT_DISCONNECTED_PROMPT}")
        began = self._wall_monotonic()
        ext_before = self._external_suspended()
        while True:
            if self._clock.stopping():
                self._record_suspended(began, ext_before)
                raise Stopped
            if self._ready_fn():
                waited = self._record_suspended(began, ext_before)
                self._journal("input_resumed", waited_s=round(waited, 2))
                self._emit_gui_log(f"[输入恢复] 输入通道已恢复（等待 {int(round(waited))}s）")
                self._invalidate_after_suspend(observed_wait=True)
                return True
            if self._pause_wait is not None and self._pause_wait():
                self._record_suspended(began, ext_before)
                raise Stopped
            if self._ready_fn():
                continue
            waited = max(0.0, self._wall_monotonic() - began)
            if waited >= self._timeout_s:
                self._record_suspended(began, ext_before)
                self._journal("input_suspend_timeout", waited_s=round(waited, 2))
                self._emit_gui_log("[安全停机] 触控断开超时，已安全停机（未重启游戏）")
                raise FaultError(Fault.INPUT, "input_channel_timeout")
            step = min(self._poll_s, max(0.01, self._timeout_s - waited))
            self._wait_sleep(step)


__all__ = [
    "DEFAULT_INPUT_WAIT_POLL_S",
    "DEFAULT_INPUT_WAIT_TIMEOUT_S",
    "INPUT_DISCONNECTED_PROMPT",
    "InputChannelGuard",
    "input_ready_of",
    "is_input_channel_ready",
    "make_host_clock",
]
