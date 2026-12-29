"""Typed failures and the one table that says what happens next.

Every failure has a kind, and every kind has exactly one ladder. Limits apply
to a sliding window rather than to the whole session. A week-long run therefore
survives any number of isolated faults, while a burst still escalates quickly.

While a start is not accounted for, the ladder of the fault does not apply. The
client is never restarted then. It is only looked at again, and a person decides
when that does not settle it.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, fields, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
import errno
import math
import re
from typing import Any, Mapping

HOUR = 3600.0
DAY = 24 * HOUR
CHINA = timezone(timedelta(hours=8))
REFRESH = 300.0   # The game itself refreshes its events a few minutes after midnight.
MIDNIGHT_BEFORE = 120.0   # 23:58:00 UTC+8 silent menu refresh start.
MIDNIGHT_AFTER = 120.0    # 00:02:00 UTC+8 silent menu refresh end.


def midnight_wait_seconds(wall: float) -> float:
    """Seconds remaining in the Beijing (UTC+8) 23:58..00:02 silent refresh window, else 0.0."""
    dt = datetime.fromtimestamp(wall, CHINA)
    sec = dt.hour * 3600.0 + dt.minute * 60.0 + dt.second + dt.microsecond / 1_000_000.0
    if sec >= DAY - MIDNIGHT_BEFORE:
        return (DAY - sec) + MIDNIGHT_AFTER
    if sec < MIDNIGHT_AFTER:
        return MIDNIGHT_AFTER - sec
    return 0.0


def game_day(wall: float) -> str:
    """The CN game calendar, independent of the zone of the host."""
    return datetime.fromtimestamp(wall, CHINA).date().isoformat()


def day_start(wall: float) -> float:
    return datetime.fromtimestamp(wall, CHINA).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def next_game_day(wall: float) -> float:
    return day_start(wall) + DAY + REFRESH


class Fault(str, Enum):
    TRANSIENT = "transient"          # Evidence never became good enough. Nothing is known to be wrong.
    LOST = "lost"                    # A known page that this workflow cannot use.
    STUCK = "stuck"                  # No progress within the budget.
    NETWORK = "network"              # The connection failed, nothing started.
    REFUSED = "refused"              # The server turned a match down and said so.
    SESSION = "session"              # Another device took over the account.
    CLIENT = "client"                # The game is not running or not in the foreground.
    SPENDING = "spending"            # The next input might have cost something.
    WALLET = "wallet"                # The balance really dropped.
    START_UNKNOWN = "start_unknown"  # A race may or may not have been started.
    INPUT = "input"                  # Input channel disconnected; suspend-wait only, never restart client.
    HOST = "host"                    # Our own storage failed, so nothing can be recorded reliably.
    BUG = "bug"                      # An exception in our code.


class FaultError(RuntimeError):
    """Raised by adapters that already know what kind of failure they met."""

    def __init__(self, fault: Fault, reason: str):
        super().__init__(reason)
        self.fault, self.reason = fault, reason


# A lost line to the device, a missing picture, a folder that is already there. None of them is a failing disk.
_HARMLESS = {getattr(errno, name) for name in ("ENETDOWN", "ENETUNREACH", "ENETRESET", "EHOSTDOWN", "EHOSTUNREACH",
                                               "ENOTCONN", "ENOBUFS", "ETIMEDOUT", "ENOENT", "EEXIST")
             if hasattr(errno, name)}


# What numpy says instead of an error number when a picture does not fit on the disk.
_SHORT = re.compile(r"\d+ requested and \d+ written")


def storage_failed(exc: BaseException | None) -> bool:
    """Did a write of our own files cause this, also behind the exception that reports it?"""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, OSError) and exc.errno is None and _SHORT.fullmatch(str(exc)):
            return True
        if (isinstance(exc, OSError) and exc.errno is not None and exc.errno not in _HARMLESS
                and not isinstance(exc, (ConnectionError, TimeoutError, InterruptedError))):
            return True
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return False


def typed(cls, values: Mapping[str, Any]):
    """A saved record. A field with another kind of value than its default is damage, like one that is unknown."""
    made = cls(**values)
    for f in fields(cls):
        value, kind = getattr(made, f.name), type(f.default)
        fits = type(value) in (int, float) and math.isfinite(value) if kind is float else type(value) is kind
        if not fits:
            raise ValueError(f"{cls.__name__}.{f.name}")
    return made


class Step(str, Enum):
    RETRY = "retry"            # Run the same job again from its first state.
    RESTART = "restart"        # Restart the game client. Sends no input to any dialog.
    PARK = "park"              # Leave this job alone for a while and do others.
    PARK_DAY = "park_day"      # Leave this job alone until the next game day.
    HALT = "halt"              # Only a person can continue safely.


@dataclass(frozen=True)
class Rung:
    step: Step
    limit: int = 1
    window: float = HOUR
    delays: tuple[float, ...] = (0.0,)


HALT = (Rung(Step.HALT),)
# What to do when another device takes the account over. Signing in again takes it back from whoever is
# using it, so it happens once, after a wait. The second time in a day needs a person.
CONFLICTS: Mapping[str, tuple[Rung, ...]] = {
    "stop": HALT,
    "immediate": (Rung(Step.RESTART, 1, DAY), *HALT),
    "30m": (Rung(Step.PARK, 1, DAY, (1800,)), Rung(Step.RESTART, 1, DAY), *HALT),
    "60m": (Rung(Step.PARK, 1, DAY, (3600,)), Rung(Step.RESTART, 1, DAY), *HALT),
}
LADDERS: Mapping[Fault, tuple[Rung, ...]] = {
    Fault.TRANSIENT: (Rung(Step.RETRY, 3, HOUR, (3, 15, 60)), Rung(Step.RESTART, 2, 6 * HOUR),
                      Rung(Step.PARK, 6, DAY, (1800,)), Rung(Step.PARK_DAY)),
    Fault.LOST: (Rung(Step.RETRY, 2, HOUR, (3, 20)), Rung(Step.RESTART, 2, 6 * HOUR),
                 Rung(Step.PARK, 4, DAY, (1800, 3600)), Rung(Step.PARK_DAY)),
    Fault.STUCK: (Rung(Step.RETRY, 1, HOUR, (5,)), Rung(Step.RESTART, 3, 6 * HOUR),
                  Rung(Step.PARK, 4, DAY, (1800, 3600)), Rung(Step.PARK_DAY)),
    Fault.NETWORK: (Rung(Step.RETRY, 6, HOUR, (5, 15, 40, 90, 180, 300)), Rung(Step.RESTART, 2, 6 * HOUR),
                    Rung(Step.PARK, 12, DAY, (900, 1800, 3600))),
    # The parks together outlast the restart window, so a client that keeps crashing gets new attempts.
    Fault.CLIENT: (Rung(Step.RESTART, 6, 6 * HOUR, (0, 5, 30, 120)), Rung(Step.PARK, 16, DAY, (1800,)),
                   Rung(Step.HALT)),
    # Refused matches default to backoff retry -> restart -> park -> halt; operators may opt into 1-strike HALT.
    Fault.REFUSED: (Rung(Step.RETRY, 3, HOUR, (15, 45, 120)),
                    Rung(Step.RESTART, 2, 6 * HOUR, (5, 30)),
                    Rung(Step.PARK, 4, DAY, (1800, 3600)),
                    Rung(Step.HALT)),
    Fault.SESSION: CONFLICTS["30m"],
    # Restarting the client abandons a dialog without touching it.
    Fault.SPENDING: (Rung(Step.RESTART, 3, DAY, (2,)), Rung(Step.PARK_DAY, 3, 7 * DAY), Rung(Step.HALT)),
    # The ledger keeps every other start locked, so there is nothing left to do without a person.
    Fault.START_UNKNOWN: HALT,
    # Input channel offline (Accessibility/Shizuku disconnected): never restart the game client.
    Fault.INPUT: HALT,
    Fault.BUG: (Rung(Step.RETRY, 1, HOUR, (5,)), Rung(Step.RESTART, 1, 6 * HOUR), Rung(Step.PARK_DAY, 3, 7 * DAY),
                Rung(Step.HALT)),
    Fault.WALLET: HALT,
    Fault.HOST: HALT,
}
# These describe the device or the account. Changing the job does not make them go away.
SHARED = frozenset({Fault.CLIENT, Fault.SESSION})
ACCOUNT = "*|"   # How the budgets of these begin. Those of a job begin with its name.
# Coming back to a menu does not undo these, and no later success may cover them.
HARD = frozenset({Fault.WALLET, Fault.SPENDING, Fault.SESSION, Fault.HOST, Fault.INPUT})
# With a start that is not accounted for. Every look only watches, and the waits outlast any race.
LOOK_AGAIN = (Rung(Step.RETRY, 5, 6 * HOUR, (10, 60, 300, 600, 1200)), *HALT)
# When a race is already proven FINISHED on disk, allow at most one clean client restart after read-only retries.
FINISHED_RECOVERY = (Rung(Step.RETRY, 2, HOUR, (10, 30)), Rung(Step.RESTART, 1, 6 * HOUR, (5,)), *HALT)
NAVIGATION_FAULTS = frozenset({Fault.TRANSIENT, Fault.LOST, Fault.STUCK})
NAVIGATION_RETRY = (Rung(Step.RETRY, 2, HOUR, (3, 15)), *HALT)
_WATCHED = frozenset({Fault.TRANSIENT, Fault.LOST, Fault.STUCK, Fault.NETWORK, Fault.CLIENT, Fault.BUG})
# What another device can also look like, and what may lead to a new sign-in.
SYMPTOMS = _WATCHED | {Fault.SPENDING}


def ladders(*, conflict="30m", retry_refused=True) -> Mapping[Fault, tuple[Rung, ...]]:
    """The table with the choices a player may make. Everything else is fixed."""
    if conflict not in CONFLICTS or type(retry_refused) is not bool:
        raise ValueError("invalid recovery options")
    return {**LADDERS, Fault.SESSION: CONFLICTS[conflict],
            Fault.REFUSED: LADDERS[Fault.REFUSED] if retry_refused else HALT}


@dataclass(frozen=True)
class Plan:
    step: Step
    delay: float
    attempt: int


_PARK = Plan(Step.PARK, 300., 1)
_STOP = Plan(Step.HALT, 0., 1)
_UNAVAILABLE = frozenset({
    "no_fuel", "no_car_with_fuel", "no_tickets", "event_tickets_empty", "insufficient_tickets",
    "daily_event_unavailable", "conditions_locked", "pass_required", "no_runnable_event",
})


def _unavailable(facts):
    tickets, cost = facts.get("tickets"), facts.get("ticket_cost", facts.get("price"))
    return (facts.get("reason") in _UNAVAILABLE or facts.get("pass_locked") is True
            or (type(facts.get("fuel")) is int and facts["fuel"] == 0)
            or (type(tickets) is int and type(cost) is int and 0 <= tickets < cost)
            or (facts.get("pending_unlocked") == 0 and (facts.get("pending_locked") or 0) > 0))


def _clear(gateway, seen):
    from .evidence import Risk

    return (not gateway.ledger.in_flight and gateway.ledger.current is None and not gateway.ledger.veto()
            and seen.risk.level is Risk.CLEAR and seen.raw.level is Risk.CLEAR
            and seen.spec is not None and seen.spec.name == seen.page and not seen.spec.hazard and seen.complete
            and not seen.obs.ocr_reused and not seen.read.provisional)


def _resample(gateway):
    """Only two distinct, fresh reads of the same registered page can authorize a control."""
    first = gateway.look(force_full=True)
    if not _clear(gateway, first):
        return None
    gateway.observer.clock.sleep(.2)
    last = gateway.look(force_full=True)
    if (_clear(gateway, last) and last.key == first.key and last.obs.seq > first.obs.seq
            and not last.obs.apart(first.obs) and _unavailable(first.facts) == _unavailable(last.facts)):
        return last
    return None


def _press(gateway, seen, name, effect):
    from .gateway import Verdict

    frames = gateway.tracker.agreeing(lambda s: s.read.controls.get(name), strict=True)
    if len(frames) < 2 or frames[0] is not seen or not _clear(gateway, seen):
        return False
    return gateway.press(name, effect).verdict is Verdict.SENT


def _recover_page(gateway, seen):
    """Clear one known guide or retrace one reversible edge. Never infer a tap from a timeout."""
    from .gateway import Effect
    from .nav.graph import DEFAULT_NAV_GRAPH as graph, EdgeKind

    if seen.spec.modal or seen.facts.get("guide"):
        if seen.page == "daily_gallery" and seen.facts.get("guide") is True:
            name = "关闭引导"
        elif seen.page == "notice" and seen.facts.get("kind") in {
                "gauntlet_welcome_guide", "gameplay_mechanic_tip", "welcome_club"}:
            name = "关闭"
        else:
            return _STOP
        target = seen.read.controls.get(name)
        if target and target.label in {"关闭", "X", "×", "✕"} and _press(gateway, seen, name, Effect.DISMISS):
            return None
        return _STOP
    src = graph.resolve_node(seen)
    back = next((e for e in graph.edges if e.src == src and e.kind is EdgeKind.BACK_STACK), None)
    if not back or graph.nodes[src].page != seen.page:
        return _STOP
    entry = next((e for e in graph.edges if e.src == back.dst and e.dst == src
                  and e.kind is EdgeKind.DIRECT and e.effect is Effect.OPEN), None)
    if not entry or not _press(gateway, seen, back.control, Effect.BACK):
        return _STOP
    gateway.observer.clock.sleep(1.2)
    parent = _resample(gateway)
    if (not parent or graph.resolve_node(parent) != back.dst or graph.nodes[back.dst].page != parent.page
            or parent.spec.modal or parent.facts.get("guide")):
        return _STOP
    if _unavailable(parent.facts):
        return _PARK
    return None if _press(gateway, parent, entry.control, Effect.OPEN) else _STOP


class Recovery:
    """Chooses the lowest rung that still has budget in its window."""

    def __init__(self, ladders=LADDERS, state: Mapping[str, Any] | None = None, *, gateway=None):
        missing = [f.value for f in Fault if not ladders.get(f)]
        if missing:
            raise ValueError(f"no recovery for {missing}")
        if any(len({r.step for r in ladder}) < len(ladder) for ladder in ladders.values()):
            raise ValueError("a ladder uses one step twice")  # Budgets are kept per step.
        self.ladders = ladders
        self.gateway = gateway
        self._used: dict[str, deque] = {k: deque(map(float, v)) for k, v in (state or {}).items()}

    def _spent(self, scope: str, kind: str, rung: Rung, now: float) -> deque:
        """The uses of a step that still count."""
        used = self._used.setdefault(f"{scope}|{kind}|{rung.step.value}", deque())
        while used and not 0 <= now - used[0] < rung.window:
            used.popleft()  # Also drops marks from the future after a clock correction.
        return used

    def plan(self, job: str, fault: Fault, now: float, *, open_start=False, waited=True,
             finished_start=False, navigation_only=False, retry_safe=False, reason="") -> Plan:
        """``waited`` says that the wait for this very conflict is over. Without it nobody is signed in again.

        Waiting costs nothing, so it is not limited while the one attempt to sign in was not used.
        """
        scope, kind, ladder = "*" if fault in SHARED else job, fault.value, self.ladders[fault]
        if self.gateway is not None and self.gateway.ledger.in_flight:
            open_start = True
        if navigation_only:
            # One budget even when the recognition failure changes category between runs.
            if not retry_safe or open_start:
                return Plan(Step.HALT, 0., 1)
            if fault is Fault.REFUSED:
                ladder = tuple(r for r in ladder if r.step is Step.RETRY) + HALT
            elif fault in NAVIGATION_FAULTS:
                scope, kind, ladder = job, "navigation", NAVIGATION_RETRY
            else:
                return Plan(Step.HALT, 0., 1)
        if not open_start and fault in NAVIGATION_FAULTS and reason in _UNAVAILABLE:
            return _PARK
        if fault is Fault.SESSION and not waited and any(r.step is Step.PARK for r in ladder):
            unused = not open_start and any(r.step is Step.RESTART and len(self._spent(scope, kind, r, now)) < r.limit
                                            for r in ladder)
            ladder = tuple(replace(r, limit=10 ** 6) if unused and r.step is Step.PARK else r
                           for r in ladder if r.step is not Step.RESTART)
        if open_start:
            if finished_start and fault in (Fault.CLIENT, Fault.STUCK):
                scope, kind, ladder = job, "finished_start", FINISHED_RECOVERY
            else:
                # One budget for all of them, so that changing symptoms do not add up to endless looking.
                waiting = tuple(r for r in ladder if r.step is Step.PARK) if fault is Fault.SESSION else ()
                scope, kind, ladder = ((job, "open_start", LOOK_AGAIN) if fault in _WATCHED
                                       else (scope, kind, (*waiting, *HALT)))
        for rung in ladder:
            used = self._spent(scope, kind, rung, now)
            if rung.step is Step.HALT or len(used) < rung.limit:
                if (self.gateway is not None and not open_start and fault in NAVIGATION_FAULTS
                        and rung.step is Step.RETRY):
                    if override := self._soft(job, now):
                        return override
                used.append(now)
                return Plan(rung.step, rung.delays[min(len(used), len(rung.delays)) - 1], len(used))
        return Plan(Step.HALT, 0.0, 1)

    def _soft(self, job, now):
        """Campaign can bind its live gateway. Share a two-attempt budget across navigation faults."""
        gateway = self.gateway
        last = gateway.tracker.last
        if last is not None and last.page is not None and not _clear(gateway, last):
            return _STOP
        seen = _resample(gateway)
        if seen is None:
            return _STOP
        if _unavailable(seen.facts):
            return _PARK
        if last is not None and last.key != seen.key:
            return None  # The page moved on its own. Resume the job without touching it.
        budget = NAVIGATION_RETRY[0]
        spent = self._spent(job, "soft", budget, now)
        if len(spent) >= budget.limit:
            return _STOP
        spent.append(now)
        return _recover_page(gateway, seen)

    def succeeded(self, job: str) -> None:
        """A counted round proves the simple retries worked. Rarer steps keep their own window."""
        for key in [k for k in self._used if k.startswith(job + "|") and k.endswith("|" + Step.RETRY.value)]:
            del self._used[key]

    def state(self) -> dict[str, list[float]]:
        return {k: list(v) for k, v in self._used.items() if v}
