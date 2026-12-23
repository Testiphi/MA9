"""At-most-once race starts, across crashes and restarts.

A start is a transaction. Its intent reaches the disk before the tap, so a
process that dies in between still knows a race may be running. While one entry
is open no second permit exists, and there is no call that reopens or refunds
an entry. "Do not resend" is therefore a property of the data, not a check that
every workflow has to remember.

    reserved -> armed -> pressed -> accepted -> entered -> finished -> settled
        |         |         |           |          |           |
     cancelled    +---------+-----------+-> rejected (the server's refusal was read)
                  +---------+-----------+----------+-----------+-> unresolved (counted as used)

``accepted`` means the game answered this start with its matching or loading
page. From then on the start is certain, even if its result is never seen.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping

RESERVED, ARMED, PRESSED = "reserved", "armed", "pressed"
ACCEPTED, ENTERED, FINISHED, SETTLED = "accepted", "entered", "finished", "settled"
CANCELLED, REJECTED, UNRESOLVED = "cancelled", "rejected", "unresolved"

NEXT = {
    RESERVED: {ARMED, CANCELLED},
    ARMED: {PRESSED, ACCEPTED, ENTERED, FINISHED, REJECTED, UNRESOLVED},
    PRESSED: {ACCEPTED, ENTERED, FINISHED, REJECTED, UNRESOLVED},
    ACCEPTED: {ENTERED, FINISHED, SETTLED, REJECTED, UNRESOLVED},
    ENTERED: {FINISHED, SETTLED, UNRESOLVED},
    FINISHED: {SETTLED, UNRESOLVED},
}
CLOSED = frozenset({SETTLED, CANCELLED, REJECTED, UNRESOLVED})
# An unknown outcome is spent. Only a refusal that was actually read is not.
CONSUMED = frozenset({ARMED, PRESSED, ACCEPTED, ENTERED, FINISHED, SETTLED, UNRESOLVED})


class LedgerError(RuntimeError):
    """The ledger could not be written or read. Nothing may start without it."""


class StartBlocked(RuntimeError):
    """Another start is still open, or this permit was already used."""


@dataclass
class Entry:
    id: int
    job: str
    phase: str
    opened: float
    updated: float
    facts: dict[str, Any] = field(default_factory=dict)

    @property
    def open(self):
        return self.phase not in CLOSED

    @property
    def certain(self):
        """The game took this start, whatever became of the race."""
        return self.phase in (ACCEPTED, ENTERED, FINISHED, SETTLED)


class Permit:
    """Issued once per entry. The gateway consumes it immediately before the tap."""

    __slots__ = ("entry", "used")

    def __init__(self, entry: Entry):
        self.entry, self.used = entry, False


class StartLedger:
    def __init__(self, path: Path, wall: Callable[[], float], *, keep=2000, limit=2 * 1024 * 1024):
        self.path, self.wall, self.keep = Path(path), wall, keep
        self.entries: dict[int, Entry] = {}
        self._load()
        if self.path.exists() and self.path.stat().st_size > limit:
            self._compact()
        entry = self.current
        if entry and entry.phase == RESERVED:
            # Arming is written before the tap, so an unarmed entry never reached the game.
            self._move(entry, CANCELLED, reason="process_restarted")

    @property
    def current(self) -> Entry | None:
        """The one start whose outcome is not known yet."""
        return next((e for e in reversed(self.entries.values()) if e.open), None)

    @property
    def in_flight(self) -> bool:
        """A race may exist on the server right now."""
        return bool(self.current and self.current.phase != RESERVED)

    def used(self, job: str | None = None, *, since=0.0) -> int:
        return sum(e.phase in CONSUMED and e.opened >= since and job in (None, e.job)
                   for e in self.entries.values())

    def reserve(self, job: str, **facts) -> Permit:
        if self.current:
            raise StartBlocked(f"start {self.current.id} is {self.current.phase}")
        now = self.wall()
        entry = Entry(max(self.entries, default=0) + 1, job, RESERVED, now, now, facts)
        self._write(entry)
        self.entries[entry.id] = entry
        return Permit(entry)

    def arm(self, permit: Permit) -> None:
        """Durably record that the button is about to be pressed. Works exactly once."""
        if permit.used or permit.entry is not self.current or permit.entry.phase != RESERVED:
            raise StartBlocked("start permit already used")
        permit.used = True
        self._move(permit.entry, ARMED)

    def advance(self, phase: str, **facts) -> Entry:
        entry = self.current
        if entry is None:
            raise StartBlocked(f"no open start for {phase}")
        if phase == entry.phase:
            return entry
        self._move(entry, phase, **facts)
        return entry

    def cancel_unarmed(self, reason: str) -> None:
        if self.current and self.current.phase == RESERVED:
            self._move(self.current, CANCELLED, reason=reason)

    def _move(self, entry: Entry, phase: str, **facts):
        if phase not in NEXT.get(entry.phase, ()):
            raise StartBlocked(f"illegal start transition {entry.phase} -> {phase}")
        now = max(self.wall(), entry.updated)
        # The disk goes first. Memory must never claim more than a restart would find.
        self._write(Entry(entry.id, entry.job, phase, entry.opened, now, {**entry.facts, **facts}))
        entry.phase, entry.updated = phase, now
        entry.facts.update(facts)

    @staticmethod
    def _line(entry: Entry) -> bytes:
        return (json.dumps(dict(id=entry.id, job=entry.job, phase=entry.phase, opened=entry.opened,
                                updated=entry.updated, facts=entry.facts),
                           ensure_ascii=False, separators=(",", ":")) + "\n").encode()

    def _write(self, entry: Entry):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("ab") as stream:
                stream.write(self._line(entry))
                stream.flush()
                os.fsync(stream.fileno())
        except (OSError, TypeError, ValueError) as exc:
            raise LedgerError(f"start ledger not written: {type(exc).__name__}") from exc

    def _load(self):
        if not self.path.exists():
            return
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            raise LedgerError("start ledger not readable") from exc
        lines = raw.split(b"\n")
        torn = lines.pop()  # Empty after a complete final line.
        for number, line in enumerate(lines):
            try:
                item: Mapping = json.loads(line)
                entry = Entry(**item)
                if type(entry.id) is not int or entry.phase not in {*NEXT, *CLOSED}:
                    raise ValueError
            except (ValueError, TypeError) as exc:
                raise LedgerError(f"start ledger damaged at line {number + 1}") from exc
            self.entries[entry.id] = entry
        if torn:
            # The write never completed, so the tap that waits for it never happened.
            with self.path.open("r+b") as stream:
                stream.truncate(len(raw) - len(torn))

    def _compact(self):
        recent = dict(list(self.entries.items())[-self.keep:])
        temp = self.path.with_suffix(".tmp")
        try:
            with temp.open("wb") as stream:
                stream.writelines(map(self._line, recent.values()))
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(self.path)
        except OSError as exc:
            raise LedgerError("start ledger not compacted") from exc
        self.entries = recent
