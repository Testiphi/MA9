"""Session hook adapter and failure classifier for delegated daily/selection sessions.

Extracted from ``host.py`` (`docs/ma9-state-machine.md` §8 #6) so ``host.py`` only
owns device bindings and campaign assembly while this module bridges legacy session
lifecycle callbacks (`read`, `stable_hub`, `tap`, `record`, `drive`) into engine
``Hooks`` and 3-frame ``Purse`` vote accounting without importing ``maa``.
"""
from __future__ import annotations

import re
import time

from .daily_flow import Hooks
from .evidence import Car, Vote
from .ledger import Balance
from .mp_flow import Choice, Selection
from .purse import Purse
from .recovery import Fault

_WALLET_DRIFT = re.compile(
    r"^(?!.*(?:页面|画面|票|油量|入口、))(?=.*(?:余额|蓝币或金币|balance|payout))"
    r".*(?:变化|下降|异常|不一致|不符|changed|drift|unverified)"
)
_FAULT_RULES: tuple[tuple[Fault, re.Pattern[str]], ...] = (
    (Fault.WALLET, _WALLET_DRIFT),
    (Fault.SESSION, re.compile("登录|顶号|其他设备|账号|account_conflict|concurrent_login")),
    (Fault.NETWORK, re.compile("网络|连接|断开|服务器|server_")),
    (Fault.SPENDING, re.compile("购买|消费|价格|充值|广告|popup:|unverified_spend|扣款")),
    (Fault.STUCK, re.compile("超时|未响应|timeout")),
    (Fault.HOST, re.compile("low_disk_space")),
)
_ON_BALANCE = re.compile("余额|蓝币|金币|balance|payout|wallet")


def classify(reason: str) -> Fault:
    """Map a legacy session failure sentence to a structured engine ``Fault``."""
    return next((fault for fault, rule in _FAULT_RULES if rule.search(reason)), Fault.TRANSIENT)


def _unsure(reason: str) -> Selection:
    """Preserve ``Fault.SESSION`` when a selection was interrupted by concurrent login."""
    fault = classify(reason)
    return Selection(Choice.UNSURE, reason, fault=fault if fault is Fault.SESSION else Fault.TRANSIENT)


def _balance_before(session) -> Balance | None:
    """Wallet pair verified by a delegated session right before Start."""
    return getattr(session, "slot_balance", None) or getattr(getattr(session, "base", None), "balance", None)


def _verified_car(session) -> dict:
    """Car identity, fuel, ticket count/cost, and frame verified by a session before Start."""
    if callable(getattr(session, "verified_car", None)):
        info = session.verified_car()
        if info and any(info.get(k) is not None for k in ("rating", "fuel", "figures")):
            car = Car(info.get("figures"), info.get("rating"), info.get("capacity"), info.get("fuel"))
            return dict(car=car, tickets=info.get("tickets"), price=info.get("price"), shown=info.get("shown"))
    if ready := getattr(session, "ready", None):
        car = Car(getattr(ready, "figures", None), ready.rating, ready.capacity, ready.fuel)
        tickets, price = ready.tickets, session.base.price
    else:
        fuel = session.fuel_detail
        car = Car(getattr(session, "car_figures", None), session.car_detail["rating"], fuel["fuel_max"], fuel["fuel_cur"])
        tickets, price = None, 0
    shown = getattr(session, "car_frame", None)
    return dict(car=car, tickets=tickets, price=price,
                shown=shown if shown is not None else getattr(session, "frame", None))


def _earned(session, payout: int | None) -> dict:
    """Coins read twice on the result page, falling back to wallet delta when absent."""
    coins = getattr(session, "receipt_coins", None)
    known = type(coins) is int
    return dict(coins_earned=coins if known else payout, source="result" if known else "balance")


def _shot_window(session, asked: float, prev_done: float | None, now: float) -> tuple[float, float]:
    taken = getattr(session, "captured_at", None)
    start = getattr(session, "captured_start_at", None)
    if taken is not None and taken != prev_done and asked <= taken <= now:
        began = start if start is not None and asked <= start <= taken else min(asked, taken)
        return began, taken
    effective = taken if taken is not None and asked <= taken <= now else now
    return min(asked, effective), effective


class _HookedSessionMixin:
    """Mixin redirecting Start taps to ``_hooks.launch`` and enforcing 3-frame Purse balance votes."""

    LOOKS = 5
    _hooks: Hooks
    _clock: Any
    _vote = _steady = _shot = _inputs = None
    start_sent = False
    payout = receipt = None

    def start_race(self):
        self._inputs = 0
        try:
            super().start_race()
        finally:
            self._inputs = None

    def read(self, *args, **options):
        self._count(None)
        asked = self._clock.monotonic() + (args[0] if args else options.get("delay", 0))
        prev_done = getattr(self, "captured_at", None)
        try:
            return super().read(*args, **options)
        finally:
            self._frame_valid = True
            self._shot = _shot_window(self, asked, prev_done, self._clock.monotonic())

    def _count(self, pair, start_at=None, done_at=None):
        if self._vote is None or self._shot is None:
            self._shot = None
            return
        began, taken = self._shot
        self._shot = None
        self._steady = self._vote.push(pair, began, taken)

    def stable_hub_balance(self, before=None, *, steady=Purse.STEADY, on_balance=None):
        base_call = super().stable_hub_balance

        def observe(pair, start_at, done_at):
            self._count(pair, start_at, done_at)
            if on_balance is not None:
                on_balance(pair, start_at, done_at)

        return self._thrice(lambda: base_call(before, steady=max(Purse.STEADY, steady), on_balance=observe))

    def stable_hub(self, *, steady=Purse.STEADY, on_hub=None):
        base_call = super().stable_hub

        def observe(hub, start_at, done_at):
            self._count(hub and hub.balance, start_at, done_at)
            if on_hub is not None:
                on_hub(hub, start_at, done_at)

        return self._thrice(lambda: base_call(steady=max(Purse.STEADY, steady), on_hub=observe), self.observe_hub)

    def _thrice(self, look, again=None):
        self._vote, self._steady = Vote(Purse.STEADY), None
        for _ in range(self.LOOKS):
            found = look()
            for _ in range(self.LOOKS):
                if self._steady is not None:
                    return found
                self.read(.38)
                fresh = again() if again is not None else self.amounts()
                self._count(fresh.balance if hasattr(fresh, "balance") else fresh)
                if again is not None and fresh != found:
                    break
        raise RuntimeError("unstable hub or balance")

    def _start_over(self):
        self._frame_valid = False
        self._vote, self._shot = self._vote and Vote(Purse.STEADY), None

    def swipe(self, *args, **options):
        self._start_over()
        return super().swipe(*args, **options)

    def tap(self, x, y, why):
        self._start_over()
        if self._inputs is None:
            return super().tap(x, y, why)
        self._inputs += 1
        if self._inputs > 1:
            raise ValueError("start_race sent a second input")
        send = super().tap
        self.payout = self.receipt = self.receipt_coins = None

        def deliver():
            self.start_sent = True
            return send(x, y, why) is not False

        self._hooks.launch(deliver, at=(x, y), before=_balance_before(self), **_verified_car(self))

    def record(self, event, **info):
        mapped = (event == "strategy_bound" and getattr(self, "map_source", "unreadable") != "unreadable"
                  and "开始" not in getattr(self, "text", ""))
        if mapped or (event == "drive" and (getattr(self, "summary", None) or {}).get("race_started")):
            self._hooks.entered()
        elif event == "race_receipt":
            self.payout, self.receipt = info.get("coins"), info
        elif event == "payout":
            self.payout, self.receipt = info.get("amount"), info
        return super().record(event, **info)

    def drive(self, strategy):
        done = super().drive(strategy)
        if done:
            self._hooks.finished()
        return done


def _hooked(base, hooks: Hooks, clock=time):
    """Create a hooked session subclass bound to ``hooks`` and ``clock``."""

    class Session(_HookedSessionMixin, base):
        _hooks = hooks
        _clock = clock

    return Session
