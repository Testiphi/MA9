"""Per-invocation authorization and write-ahead receipts for the left all-tickets option.

The caller proves the event, usable car and left-hand button. This module never reads
screens or sends input. Keep one budget for a whole task, including its reconnects.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
from threading import Lock
import time
from typing import Any, Mapping
from uuid import uuid4


class TicketRefillError(RuntimeError):
    """A ticket refill was not authorized or its outcome still requires review."""


@dataclass(frozen=True)
class TicketHome:
    identity: Any
    cost: int
    tickets: int
    balance: tuple[int, int]


@dataclass(frozen=True)
class _Intent:
    handle: object
    before: TicketHome
    kind: str
    price: int
    record: bytes


_EVENTS = {
    "daily_events": (*"DCBAS", "cups_all", "hunt", "hunt_rank", "condition"),
    "season_events": ("special", "rampage"),
}


def _marker(root: Path) -> Path:
    return root / "config/event-ticket-refills/pending.json"


def _legacy_pending(root: Path) -> bool:
    # No legacy directory means there cannot be a legacy purchase to reconcile.
    # Defer loading its image dependencies until an old account actually has records.
    folder = root / "config/daily-event-tickets"
    try:
        folder.lstat()
    except FileNotFoundError:
        return False
    if folder.is_symlink() or not folder.is_dir():
        return True
    from .daily_event_tickets import Refill

    return any(Refill(root, False).pending())


def pending_event_refill(data_root: str | Path) -> bool:
    """Any intent blocks both free and paid refills across events, even after a crash."""
    try:
        root = Path(data_root)
        try:
            _marker(root).lstat()  # Even a torn file or broken link still blocks another tap.
        except FileNotFoundError:
            return _legacy_pending(root)
        return True
    except (OSError, TypeError, ValueError, ImportError):
        return True


def _write_once(path: Path, record: bytes) -> None:
    with path.open("xb") as stream:
        if stream.write(record) != len(record):
            raise OSError("incomplete ticket record")
        stream.flush()
        os.fsync(stream.fileno())
    if os.name == "posix":
        # Persist the new directory entry before returning a permission to the driver.
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _check_marker(root: Path, record: bytes) -> None:
    marker = _marker(root)
    if marker.is_symlink() or marker.read_bytes() != record or _legacy_pending(root):
        raise TicketRefillError("补票记录已变化，请先核对")


def _remember(identity: Any) -> Any:
    """Snapshot mutable identity fields without serializing opaque objects or copying sentinels."""
    if type(identity) in (tuple, list):
        return type(identity)(_remember(value) for value in identity)
    if isinstance(identity, Mapping):
        return {key: _remember(value) for key, value in identity.items()}
    if type(identity).__eq__ is object.__eq__:
        return identity
    try:
        snapshot = deepcopy(identity)
    except (TypeError, ValueError):
        return identity
    return snapshot if snapshot == identity else identity


def _check_home(home: TicketHome) -> None:
    if (not isinstance(home, TicketHome) or home.identity is None
            or (isinstance(home.identity, (str, bytes, tuple, list, dict)) and not home.identity)
            or type(home.cost) is not int or home.cost not in (1, 2)
            or type(home.tickets) is not int or not 0 <= home.tickets <= 10
            or type(home.balance) is not tuple or len(home.balance) != 2
            or any(type(value) is not int or value < 0 for value in home.balance)):
        raise TicketRefillError("赛事、票数或余额未确认，已停止补票")


def _verified_debit(intent: _Intent, after: TicketHome) -> int:
    before = intent.before
    _check_home(after)
    if before.identity != after.identity or before.cost != after.cost:
        raise TicketRefillError("补票前后赛事或单场票价发生变化，请核对")
    if after.tickets < after.cost or (after.tickets != 10 and after.tickets - before.tickets < 2):
        raise TicketRefillError("未确认活动票已补足，请核对票数和余额")
    debit = max(0, before.balance[0] - after.balance[0])
    if after.balance[1] < before.balance[1] or debit > intent.price:
        raise TicketRefillError("补票后余额变化与授权不符，请核对")
    return debit


class TicketBudget:
    """One task owns its count. A durable exclusive intent protects all tasks sharing the root."""

    def __init__(self, data_root: str | Path, task_id: str, event: str, mode: str, limit: int,
                 stage: int | None = None):
        if type(task_id) is not str or type(event) is not str or event not in _EVENTS.get(task_id, ()):
            raise TicketRefillError("当前赛事不支持补票")
        if stage is not None and (event != "special" or type(stage) is not int or not 1 <= stage <= 25):
            raise TicketRefillError("特殊赛事阶段不符，未授权补票")
        if (type(mode) is not str or type(limit) is not int
                or not (mode == "free" and limit == 0
                        or mode == "blue" and (limit == -1 or 1 <= limit <= 9999))):
            raise TicketRefillError("活动票补充方式或次数无效")
        self._root = Path(data_root)
        self._task_id, self._event, self._stage = task_id, event, stage
        self._mode, self._limit = mode, limit
        self._free_used = self._paid_used = self._blue_spent = 0
        self._intent: _Intent | None = None
        self._lock = Lock()

    @property
    def event(self) -> str:
        return self._event

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def limit(self) -> int:
        return self._limit

    def _pending(self) -> bool:
        return self._intent is not None or pending_event_refill(self._root)

    def _allowed(self, kind: str, price: int | None) -> bool:
        if type(kind) is not str:
            return False
        if kind == "free_full":
            return price is None or (type(price) is int and price == 0)
        return (kind == "paid" and self.mode == "blue" and type(price) is int
                and 5 <= price <= 50 and price % 5 == 0
                and (self.limit == -1 or self._paid_used < self.limit))

    def can_use(self, kind: str, price: int | None) -> bool:
        """An advisory check only. The caller must still reserve immediately before dispatch."""
        with self._lock:
            return self._allowed(kind, price) and not self._pending()

    def reserve(self, before: TicketHome, kind: str, price: int | None) -> object:
        """Persist a single intent before either kind of tap. Never issue a second handle for it."""
        with self._lock:
            _check_home(before)
            if before.tickets >= before.cost:
                raise TicketRefillError("现有活动票已够本局使用，未补票")
            if not self._allowed(kind, price) or before.balance[0] < (price or 0):
                raise TicketRefillError("活动票报价、余额或剩余次数不符合授权")
            if self._pending():
                raise TicketRefillError("上次补票仍待核对，未重复补票")
            before = replace(before, identity=_remember(before.identity))
            marker = _marker(self._root)
            # Only the local ledger retains the two balances. Identity never leaves memory.
            record = json.dumps(dict(
                id=uuid4().hex, at=time.time_ns(), task_id=self._task_id, event=self._event, stage=self._stage,
                mode=self.mode, limit=self.limit, kind=kind, price=price or 0, cost=before.cost,
                tickets=before.tickets, balance=before.balance,
            ), separators=(",", ":")).encode()
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                _write_once(marker, record)
                _check_marker(self._root, record)
            except (OSError, ImportError) as exc:
                raise TicketRefillError("无法独占保存补票记录，未补票") from exc
            handle = object()
            self._intent = _Intent(handle, before, kind, price or 0, record)
            return handle

    def confirm(self, handle: object, after: TicketHome) -> None:
        """Only a matching, verified return can unlock further ticket use."""
        with self._lock:
            intent = self._intent
            if intent is None or handle is not intent.handle:
                raise TicketRefillError("没有匹配的待核对补票记录")
            debit = _verified_debit(intent, after)
            marker = _marker(self._root)
            receipt = json.loads(intent.record)
            receipt.update(confirmed_at=time.time_ns(), tickets_after=after.tickets,
                           balance_after=after.balance, blue_spent=debit)
            try:
                _check_marker(self._root, intent.record)
                _write_once(marker.with_name(receipt["id"] + ".verified"), json.dumps(receipt).encode())
                _check_marker(self._root, intent.record)
                marker.unlink()
            except (OSError, ImportError) as exc:
                raise TicketRefillError("补票结果尚未保存，请核对票数和余额") from exc
            if intent.kind == "paid":
                self._paid_used += 1
            else:
                self._free_used += 1
            self._blue_spent += debit
            self._intent = None

    def report(self) -> dict[str, Any]:
        with self._lock:
            return dict(event=self._event, mode=self.mode, limit=self.limit, free_used=self._free_used,
                        paid_used=self._paid_used, blue_spent=self._blue_spent, pending=self._pending())


def refill_budget_for(opts: Mapping[str, Any], task_id: str, event: str,
                      data_root: str | Path) -> TicketBudget | None:
    """Parse one explicit task grant. Legacy broad refill flags never grant a budget."""
    if not isinstance(opts, Mapping) or opts.get("refill", False) is not False:
        raise TicketRefillError("旧版补票选项不可用，请按赛事重新选择")
    if "ticket_refill" not in opts:
        return None
    grant = opts["ticket_refill"]
    if (opts.get("mode") != "race" or opts.get("task_id", task_id) != task_id or opts.get("event", event) != event
            or not isinstance(grant, Mapping) or set(grant) != {"event", "mode", "limit"}
            or grant["event"] != event):
        raise TicketRefillError("补票授权与当前赛事或运行方式不符")
    return TicketBudget(data_root, task_id, event, grant["mode"], grant["limit"], opts.get("stage"))
