"""At-most-once race starts, across crashes and restarts, and what became of each one.

A start is a transaction. Its intent reaches the disk before the tap, so a
process that dies in between still knows a race may be running. While one entry
is open no second permit exists, for any job, in any process, on any day.

    reserved -> armed -> pressed -> accepted -> entered -> finished -> verified -> booked
        |         |         |           |                      |
     cancelled    +---------+-----------+-> rejected           +-> uncredited
                  |         |
                  +---------+-> unresolved -> released

Four questions are answered one by one, each with its own line on the disk:

- May another race start? Not while any entry is open.
- Did the game take this start? ``accepted`` or later. ``rejected`` is a refusal that was read.
- Did its race begin? ``entered`` when it was loaded. From here no message can take it back.
- Is the race over? ``finished`` when its result was seen, or the menus for long enough. Only this ends a race.
  No receipt can stand in for it, least of all one that does not fit.
- Did its income arrive? ``verified`` after every part of the receipt agreed, then ``booked``.
  A race that ended without such a receipt is ``uncredited``. It was used, but it does not count.

An interrupted transaction stays open across process changes. A newly requested
session may archive it without income after the game visibly returns to a menu.
A preview has no file and no authority to start or settle.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping

from .recovery import Fault, FaultError
from .solo_finish import SoloFinish

RESERVED, ARMED, PRESSED = "reserved", "armed", "pressed"
ACCEPTED, ENTERED, FINISHED, VERIFIED, BOOKED = "accepted", "entered", "finished", "verified", "booked"
CANCELLED, REJECTED, UNCREDITED = "cancelled", "rejected", "uncredited"
UNRESOLVED, RELEASED = "unresolved", "released"

NEXT = {
    RESERVED: {ARMED, CANCELLED},
    ARMED: {PRESSED, ACCEPTED, ENTERED, FINISHED, REJECTED, CANCELLED, UNRESOLVED},
    PRESSED: {ACCEPTED, ENTERED, FINISHED, REJECTED, UNRESOLVED},
    ACCEPTED: {ENTERED, FINISHED, REJECTED},
    ENTERED: {FINISHED},
    FINISHED: {VERIFIED, UNCREDITED},
    VERIFIED: {BOOKED},
    UNRESOLVED: set(),          # Only the dedicated re-entry path or a person can close it.
}
CLOSED = frozenset({BOOKED, UNCREDITED, CANCELLED, REJECTED, RELEASED})
# An unknown outcome is spent. Only a refusal that was actually read is not.
CONSUMED = frozenset({*NEXT, *CLOSED} - {RESERVED, CANCELLED, REJECTED})
CERTAIN = frozenset({ACCEPTED, ENTERED, FINISHED, VERIFIED, BOOKED, UNCREDITED})
Balance = tuple  # (blue tokens, coins)


class LedgerError(RuntimeError):
    """The ledger could not be written or read. Nothing may start without it."""


class StartBlocked(RuntimeError):
    """Another start is still open, or this permit was already used."""


class StartWithheld(StartBlocked):
    """This start may not be sent any more: the run is ending, or its day or its sign-in is over. Nothing was sent."""


@dataclass
class Entry:
    id: int
    job: str
    phase: str
    opened: float
    updated: float
    facts: dict[str, Any] = field(default_factory=dict)
    # Transient evidence belongs to this start only. Never restore it on restart.
    loot_return: Balance | None = field(default=None, compare=False, repr=False)
    loot_base: int | None = field(default=None, compare=False, repr=False)
    blue_retry: int | None = field(default=None, compare=False, repr=False)
    blue_dropped: bool = field(default=False, compare=False, repr=False)

    @property
    def open(self):
        return self.phase not in CLOSED

    @property
    def certain(self):
        """The game took this start, whatever became of the race."""
        return self.phase in CERTAIN


class Permit:
    """Issued once per entry. The gateway consumes it immediately before the tap."""

    __slots__ = ("entry", "used", "facts", "doubt", "expired", "price")

    def __init__(self, entry: Entry):
        self.entry, self.used = entry, False
        self.facts: Mapping[str, Any] = {}   # As they are at the tap. A start that was held may be sent much later.
        # Set by the engine: what a frame leaves unproven about this start, and why it may not be sent any more.
        self.doubt: Callable[[Any], str | None] = lambda seen: None
        self.expired: Callable[[], str | None] = lambda: None
        self.price: int | None = None        # Tickets that the button may name, if its activity knows them.


@dataclass(frozen=True)
class Receipt:
    """What has to agree before a finished race counts."""

    job: str
    session: str                 # One uninterrupted sign-in, seen by one process.
    start: int | None            # The entry the caller believes it is accounting for.
    coins: int | None            # Earned according to the result pages.
    after: Balance | None        # Both balances, read steadily after the return.
    marks: tuple = ()            # Optional result fields. The actual receipt key is job/session/start.
    source: str = "result"       # Or ``balance``, when only the difference of the balances is known.
    passive_awards: Balance | None = None  # Informational card amounts, never substituted for race earnings.
    awards_uncertain: bool = False
    solo: SoloFinish | None = None         # Native charts only. Legacy receipts still require exact evidence.


def _income(entries, total: Mapping[str, tuple[int, int]]) -> dict[str, tuple[int, int]]:
    total = dict(total)
    for entry in entries:
        if entry.phase == BOOKED:
            rounds, coins = total.get(entry.job, (0, 0))
            gain = entry.facts["coins"]
            if gain is None and entry.facts.get("coins_known") is False:
                total[entry.job] = rounds + 1, coins
            else:
                total[entry.job] = rounds + 1, coins + gain
    return total


class StartLedger:
    def __init__(self, path: Path | None, wall: Callable[[], float], *, keep=2000, limit=2 * 1024 * 1024):
        self.path, self.wall, self.keep = Path(path) if path is not None else None, wall, keep
        self.entries: dict[int, Entry] = {}
        self.carried: dict[str, tuple[int, int]] = {}        # Races and coins of entries that were dropped since.
        self.carried_unknown: dict[str, int] = {}
        self.veto: Callable[[], str | None] = lambda: None   # Why no new race may begin now, if so.
        if self.path is None:
            self._open = None
            return
        self._load()
        if self.path.exists() and self.path.stat().st_size > limit:
            self._compact()
        entry = self.current
        if entry and entry.phase == RESERVED:
            # Arming is written before the tap, so an unarmed entry never reached the game.
            self._move(entry, CANCELLED, reason="process_restarted")
        elif entry and entry.phase == VERIFIED:
            self._move(entry, BOOKED)  # Every check had passed. Only its last line is missing.

    @property
    def current(self) -> Entry | None:
        """The one start that is not accounted for yet."""
        return self._open

    @property
    def in_flight(self) -> bool:
        """A race may exist on the server right now, or nobody knows."""
        return bool(self._open and self._open.phase != RESERVED)

    def used(self, job: str | None = None, *, since=0.0) -> int:
        return sum(e.phase in CONSUMED and e.opened >= since and job in (None, e.job)
                   for e in self.entries.values())

    def last(self, job: str) -> Entry | None:
        """The latest race of a job that was used and is accounted for."""
        return next((e for e in reversed(self.entries.values()) if e.job == job and e.phase in CONSUMED and not e.open),
                    None)

    def income(self, *, since=0.0) -> dict[str, tuple[int, int]]:
        """Completed races and the sum of known race amounts only."""
        return _income((e for e in self.entries.values() if e.opened >= since), {} if since else self.carried)

    def unknown_coin_rounds(self, job: str | None = None, *, since=0.0) -> int:
        carried = 0 if since else sum(n for key, n in self.carried_unknown.items() if job in (None, key))
        return carried + sum(e.phase == BOOKED and e.facts.get("coins_known") is False
                             and e.opened >= since and job in (None, e.job) for e in self.entries.values())

    # ---- Before the race. --------------------------------------------------------------------

    def _allow(self):
        if self.path is None:
            raise StartWithheld("preview_has_no_start_authority")
        if reason := self.veto():
            raise StartWithheld(reason)

    def reserve(self, job: str, **facts) -> Permit:
        if self._open:
            raise StartBlocked(f"start {self._open.id} is {self._open.phase}")
        self._allow()
        now = self.wall()
        entry = Entry(max(self.entries, default=0) + 1, job, RESERVED, now, now, facts)
        self._write(entry)
        self.entries[entry.id] = self._open = entry
        return Permit(entry)

    def arm(self, permit: Permit) -> None:
        """Durably record that the button is about to be pressed. Works exactly once."""
        if permit.used or permit.entry is not self._open or permit.entry.phase != RESERVED:
            raise StartBlocked("start permit already used")
        self._allow()
        permit.used = True
        self._move(permit.entry, ARMED, **permit.facts)

    def cancel_unarmed(self, reason: str) -> None:
        if self._open and self._open.phase == RESERVED:
            self._move(self._open, CANCELLED, reason=reason)

    def cancel_unsent(self, reason: str) -> Entry:
        """Close an armed start deterministically intercepted before reaching the device."""
        entry = self._open
        if entry is None or entry.phase != ARMED or entry.facts.get("delivered"):
            raise StartBlocked("cannot cancel a start that may have reached the device")
        self._move(entry, CANCELLED, reason=reason, delivered=False)
        return entry

    # ---- From the start to its books. ----------------------------------------------------------

    def advance(self, phase: str, **facts) -> Entry:
        """Evidence about the open start. Repeating what is already known changes nothing."""
        entry = self._open
        if entry is None:
            raise StartBlocked(f"no open start for {phase}")
        if phase in (VERIFIED, BOOKED):
            raise StartBlocked(f"{phase} needs a receipt")
        if phase == entry.phase:
            return entry
        self._move(entry, phase, **facts)
        return entry

    def settle(self, receipt: Receipt) -> Entry:
        """Close a race that is recorded as over. It counts only when its whole receipt agrees.

        That it is over and that it earned something are two questions. A receipt answers only the second one, so
        without an end on record it closes nothing, whatever it says. The same goes for one of another job or start.
        """
        entry = self._open
        if entry is None or not entry.certain:
            raise StartBlocked("no race to settle")
        if receipt.job != entry.job or receipt.start != entry.id:
            raise StartBlocked(f"start {entry.id} of {entry.job} is open, not {receipt.start} of {receipt.job}")
        if entry.phase != FINISHED:
            raise StartBlocked(f"nothing proves that the race of start {entry.id} is over")
        if objection := self._objection(entry, receipt):
            self._move(entry, UNCREDITED, reason=objection, marks=list(receipt.marks))
            return entry
        before, after = entry.facts.get("before"), receipt.after
        loot = entry.job == "daily.loot" and receipt.solo is not None
        if loot and entry.loot_return and (not after or all(
                prior is None or prior == fresh for prior, fresh in zip(after, entry.loot_return))):
            after = entry.loot_return
        net = (after[1] - before[1] if before and after and type(after[1]) is int and type(before[1]) is int else None)
        extra = {} if receipt.passive_awards is None else {"passive_awards": list(receipt.passive_awards)}
        coins, marks = receipt.coins, receipt.marks
        if receipt.solo is not None:
            extra.update(solo_finish=True, finish_page=receipt.solo.page)
            if not marks:
                marks, coins = (entry.id,), None
        if receipt.solo is not None or entry.facts.get("mp_start_sent") or entry.facts.get("season_start_sent"):
            # A visible bonus can increase net. Never promote it to race income.
            proven = loot and entry.loot_base == coins and type(coins) is int and 0 < coins <= 20_000
            if (type(coins) is not int or coins < 0 or receipt.awards_uncertain
                    or (net is None and not proven) or (net is not None and coins > net)
                    or (entry.job == "daily.loot" and coins > 20_000)):
                coins = None
            extra["coins_known"] = coins is not None
        self._move(entry, VERIFIED, coins=coins, net=net, after=list(after) if after else None, marks=list(marks),
                   source=receipt.source, **extra)
        self._move(entry, BOOKED)
        return entry

    def _objection(self, entry: Entry, receipt: Receipt) -> str | None:
        before, after = entry.facts.get("before"), receipt.after
        if entry.blue_dropped:
            raise FaultError(Fault.WALLET, "blue_tokens_dropped")
        if entry.blue_retry is not None and (not after or type(after[0]) is not int or after[0] < 0):
            raise StartBlocked("blue_tokens_recheck_required")
        if not receipt.session or receipt.session != entry.facts.get("session"):
            return "another_session"
        if not entry.facts.get("delivered"):
            return "delivery_unconfirmed"
        # A verified ticket refill rebases the purse before arming. No race may debit tokens.
        if before and type(before[0]) is int:
            for pair, verified in ((entry.loot_return, True), (after, False)):
                if not pair or type(pair[0]) is not int or not 0 <= pair[0] < before[0]:
                    continue
                if not verified and len(str(pair[0])) < len(str(before[0])) and entry.blue_retry != pair[0]:
                    entry.blue_retry = pair[0]
                    raise StartBlocked("blue_tokens_recheck_required")
                entry.blue_dropped = True
                raise FaultError(Fault.WALLET, "blue_tokens_dropped")
        if receipt.solo is not None:
            if not isinstance(receipt.solo, SoloFinish):
                return "finish_unconfirmed"
            return receipt.solo.objection(entry, receipt)
        # Native results can prove a finish without a coin amount, after the token check above.
        native = entry.facts.get("mp_start_sent") or entry.facts.get("season_start_sent")
        if native and receipt.source == "result":
            return None
        if receipt.coins is None:
            return "no_result"
        if receipt.coins < 0:
            return "no_income"
        if not before or not after or not all(type(n) is int and n >= 0 for n in (*before, *after)):
            return "balance_unreadable"
        if receipt.coins == 0 and not (
            receipt.source == "result" and (receipt.marks or after[0] > before[0])
        ):
            return "no_income"      # Zero balance delta without verified result marks/token gain proves nothing.
        if after[1] - before[1] < receipt.coins:
            return "balance_disagrees"
        if receipt.awards_uncertain:
            return "reward_input_unconfirmed"
        previous = self.last(entry.job)
        if receipt.marks and previous and previous.facts.get("marks") == list(receipt.marks):
            return "duplicate"      # The pages of the race before. An older race may well have the same time.
        return None

    def remark(self, entry: Entry, **facts) -> None:
        """Remember something about a race that is over, for example that its rating was compared."""
        if entry.open or self.entries.get(entry.id) is not entry or set(facts) & set(entry.facts):
            raise StartBlocked(f"start {entry.id} takes no remark")
        now = max(self.wall(), entry.updated)
        self._write(Entry(entry.id, entry.job, entry.phase, entry.opened, now, {**entry.facts, **facts}))
        entry.updated = now
        entry.facts.update(facts)

    def release(self, number: int, reason: str = "person") -> Entry:
        """A person looked at the game and vouches that no race of this start is running. It stays counted."""
        entry = self._open
        if entry is None or entry.id != number or entry.phase == RESERVED:
            raise StartBlocked(f"start {number} is not open")
        self._move(entry, RELEASED, by_hand=True, reason=reason, was=entry.phase)
        return entry

    def check_inherited(self, entry: Entry) -> None:
        """Check ownership before both the first recovery action and the final journal write."""
        if (entry is not self._open or entry.id != max(self.entries, default=0)
                or entry.phase not in (ARMED, PRESSED, ACCEPTED, ENTERED, FINISHED, UNRESOLVED)
                or entry.id != getattr(self, "_inherited_id", None)):
            raise StartBlocked("not a previous session's interrupted start")

    def archive_interruption(self, entry: Entry, *, page: str) -> Entry:
        """Append an uncredited exit for the exact previously loaded start. Preserve its cost."""
        self.check_inherited(entry)
        self._allow()
        self._move(entry, UNCREDITED, by_hand=True, was=entry.phase, reason="user_session_reentered",
                   return_page=page, credited=False)
        return entry

    def _move(self, entry: Entry, phase: str, *, by_hand=False, **facts):
        if phase not in NEXT[entry.phase] and not by_hand:
            raise StartBlocked(f"illegal start transition {entry.phase} -> {phase}")
        if phase in (PRESSED, ACCEPTED, ENTERED):
            facts["delivered"] = True  # The device confirmed the tap, or the game answered it.
        now = max(self.wall(), entry.updated)
        # The disk goes first. Memory must never claim more than a restart would find.
        self._write(Entry(entry.id, entry.job, phase, entry.opened, now, {**entry.facts, **facts}))
        entry.phase, entry.updated = phase, now
        entry.facts.update(facts)
        if not entry.open:
            self._open = None

    # ---- The file. -----------------------------------------------------------------------------

    @staticmethod
    def _line(entry: Entry) -> bytes:
        return (json.dumps(dict(id=entry.id, job=entry.job, phase=entry.phase, opened=entry.opened,
                                updated=entry.updated, facts=entry.facts),
                           ensure_ascii=False, separators=(",", ":")) + "\n").encode()

    def _write(self, entry: Entry):
        if self._torn:
            raise LedgerError("an earlier line of the start ledger is incomplete")
        self._torn = True   # Also after an interrupt. Another line behind half a one would damage both.
        try:
            line = self._line(entry)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("ab") as stream:
                before = os.fstat(stream.fileno()).st_size
                if before == self._size:
                    stream.write(line)
                    stream.flush()
                    os.fsync(stream.fileno())
                after = os.fstat(stream.fileno()).st_size
        except (OSError, TypeError, ValueError) as exc:
            raise LedgerError(f"start ledger not written: {type(exc).__name__}") from exc
        # Compared after writing as well. Of two processes that write at once, at least one stops before its tap.
        if (before, after) != (self._size, self._size + len(line)):
            raise LedgerError("another process writes the start ledger")
        self._size, self._torn = after, False

    def _load(self):
        self._open, self._torn, self._size = None, False, 0
        if not self.path.exists():
            return
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            raise LedgerError("start ledger not readable") from exc
        lines = raw.split(b"\n")
        torn = lines.pop()  # Empty after a complete final line.
        self._size = len(raw) - len(torn)
        for number, line in enumerate(lines):
            try:
                item: Mapping = json.loads(line)
                if number == 0 and set(item) in ({"carried"}, {"carried", "carried_unknown"}):
                    self.carried = {job: (int(n), int(coins)) for job, (n, coins) in item["carried"].items()}
                    self.carried_unknown = dict(item.get("carried_unknown", {}))
                    if any(type(n) is not int or n < 0 or n > self.carried.get(job, (0, 0))[0]
                           for job, n in self.carried_unknown.items()):
                        raise ValueError
                    continue
                entry = Entry(**item)
                if type(entry.id) is not int or entry.phase not in {*NEXT, *CLOSED}:
                    raise ValueError
            except (ValueError, TypeError, AttributeError) as exc:
                raise LedgerError(f"start ledger damaged at line {number + 1}") from exc
            self.entries[entry.id] = entry
        if torn:
            # The write never completed, so the tap that waits for it never happened.
            with self.path.open("r+b") as stream:
                stream.truncate(len(raw) - len(torn))
        still_open = [e for e in self.entries.values() if e.open]
        if len(still_open) > 1:
            raise LedgerError("start ledger has several open starts")
        self._open = still_open[0] if still_open else None
        self._inherited_id = self._open.id if self._open is not None else None

    def _compact(self):
        recent = dict(list(self.entries.items())[-self.keep:])
        if self._open:
            recent[self._open.id] = self._open
        dropped = [e for i, e in self.entries.items() if i not in recent]
        carried = _income(dropped, self.carried)
        unknown = dict(self.carried_unknown)
        for entry in dropped:
            if entry.phase == BOOKED and entry.facts.get("coins_known") is False:
                unknown[entry.job] = unknown.get(entry.job, 0) + 1
        header = dict(carried=carried)
        if unknown:
            header["carried_unknown"] = unknown
        temp = self.path.with_suffix(".tmp")
        try:
            with temp.open("wb") as stream:
                stream.write((json.dumps(header, ensure_ascii=False) + "\n").encode())
                stream.writelines(map(self._line, recent.values()))
                stream.flush()
                os.fsync(stream.fileno())
                size = stream.tell()
            temp.replace(self.path)
        except OSError as exc:
            raise LedgerError("start ledger not compacted") from exc
        self.entries, self.carried, self._size = recent, carried, size
        self.carried_unknown = unknown
