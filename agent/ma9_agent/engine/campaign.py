"""Long unattended runs: which job is next, when it may run, and what survives a restart.

Jobs report outcomes, and only this module decides on delays, client restarts,
parking and day changes. The board is saved after every decision, so a killed
process continues with the same limits instead of a fresh set.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import time
from typing import Any, Callable, Iterable, Mapping, Protocol

from .chart import Outcome
from .gateway import Stopped
from .ledger import StartLedger
from .recovery import DAY, SHARED, Fault, FaultError, Recovery, Step

CHINA = timezone(timedelta(hours=8))


def game_day(wall: float) -> str:
    """The CN game calendar, independent of the zone of the host."""
    return datetime.fromtimestamp(wall, CHINA).date().isoformat()


def next_game_day(wall: float, margin=300.0) -> float:
    """A little after the reset, because the game itself refreshes with a delay."""
    now = datetime.fromtimestamp(wall, CHINA)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return midnight.timestamp() + margin


class SystemClock:
    """Real time. Sleeping stays responsive to a stop request."""

    def __init__(self, stopping: Callable[[], bool]):
        self.stopping = stopping

    monotonic = staticmethod(time.monotonic)
    wall = staticmethod(time.time)

    def sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while True:
            if self.stopping():
                raise Stopped
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, .1))


class Job(Protocol):
    """One kind of round. Results: ``round``, ``goal``, ``empty``, ``closed`` or ``preview``."""

    name: str

    def run(self) -> Outcome: ...


@dataclass(frozen=True)
class Plan:
    """How a job shares the week with the others."""

    job: Job
    priority: int = 100                       # Lower runs first whenever it is available.
    empty_delays: tuple[float, ...] = (300, 900, 1800, 3600)  # Natural fuel or ticket recovery.
    closed_delay: float = 6 * 3600.0
    goal_is_daily: bool = True                # Otherwise a reached goal ends the job for good.


@dataclass
class Slot:
    """The persistent part of a job."""

    parked_until: float = 0.0
    reason: str = ""
    done: bool = False
    empties: int = 0
    rounds: int = 0
    faults: int = 0
    unconfirmed: int = 0


@dataclass(frozen=True)
class Report:
    status: str                  # stopped, halted, finished or deadline.
    reason: str
    rounds: Mapping[str, int]
    board: Mapping[str, Any] = field(default_factory=dict)


class Campaign:
    LONGEST_PARK = 2 * DAY
    RECONCILE_WAIT = 3600.0

    def __init__(self, plans: Iterable[Plan], ledger: StartLedger, clock, store: Path, *,
                 restart: Callable[[], bool], stopping: Callable[[], bool] = lambda: False,
                 recovery: Recovery | None = None, journal=lambda event, **fields: None):
        self.plans = sorted(plans, key=lambda p: p.priority)
        names = [p.job.name for p in self.plans]
        if not names or len(set(names)) != len(names):
            raise ValueError("a campaign needs uniquely named jobs")
        self.ledger, self.clock, self.store = ledger, clock, Path(store)
        self.restart, self.stopping, self.journal = restart, stopping, journal
        saved = self._load()
        self.recovery = recovery or Recovery(state=saved.get("recovery"))
        self.board = {n: Slot(**saved.get("jobs", {}).get(n, {})) for n in names}

    # ---- Persistence -------------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            data = json.loads(self.store.read_bytes())
            {n: Slot(**s) for n, s in data["jobs"].items()}
            return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            # Limits are lost, starts are not. Those live in the ledger.
            self.journal("board_unreadable", error=type(exc).__name__)
            return {}

    def _save(self):
        from ..mp_stats import atomic_json

        try:
            atomic_json(self.store, dict(version=1, saved=self.clock.wall(), recovery=self.recovery.state(),
                                         jobs={n: asdict(s) for n, s in self.board.items()}))
        except OSError as exc:
            raise FaultError(Fault.HOST, f"board not saved: {type(exc).__name__}") from exc

    # ---- Scheduling --------------------------------------------------------------------------

    def _due(self, now: float) -> tuple[Plan | None, float]:
        """The best job that may run now, or how long until one may."""
        owner = self.ledger.current.job if self.ledger.in_flight else None
        if owner in self.board:
            # Nothing else may use the game before this start is accounted for.
            wait = min(self.board[owner].parked_until - now, self.RECONCILE_WAIT)
            return (None, wait) if wait > 0 else (next(p for p in self.plans if p.job.name == owner), 0.0)
        waits = []
        for plan in self.plans:
            slot = self.board[plan.job.name]
            if slot.done:
                continue
            if slot.parked_until - now > self.LONGEST_PARK:
                slot.parked_until = now + self.LONGEST_PARK  # The host clock was moved back.
            if slot.parked_until <= now:
                return plan, 0.0
            waits.append(slot.parked_until - now)
        return None, min(waits, default=-1.0)

    def _park(self, slot: Slot, until: float, reason: str):
        slot.parked_until, slot.reason = until, reason

    def run(self, *, seconds: float | None = None) -> Report:
        started = self.clock.monotonic()
        session = {n: 0 for n in self.board}
        try:
            self._save()
            while True:
                if self.stopping():
                    raise Stopped
                expired = seconds is not None and self.clock.monotonic() - started >= seconds
                if expired and not self.ledger.in_flight:
                    return self._report("deadline", "deadline", session)
                plan, wait = self._due(self.clock.wall())
                if plan is None:
                    if wait < 0:
                        return self._report("finished", "all jobs done", session)
                    if seconds is not None:
                        wait = min(wait, max(1.0, started + seconds - self.clock.monotonic()))
                    self.journal("idle", seconds=round(wait))
                    self.clock.sleep(min(wait, 600.0))
                    continue
                halted = self._once(plan, session)
                self._save()
                if halted:
                    return self._report("halted", halted, session)
        except Stopped:
            return self._report("stopped", "stopped", session)
        except FaultError as exc:
            return self._report("halted", exc.reason, session)

    def _once(self, plan: Plan, session: dict[str, int]) -> str | None:
        name, slot = plan.job.name, self.board[plan.job.name]
        self.journal("job", name=name)
        outcome = plan.job.run()
        now = self.clock.wall()
        self.journal("job_end", name=name, kind=outcome.kind, result=outcome.result,
                     fault=outcome.fault.value if outcome.fault else None)
        if outcome.kind == "stopped":
            raise Stopped
        if outcome.kind == "finished":
            slot.empties = slot.empties + 1 if outcome.result == "empty" else 0
            if outcome.result == "round":
                slot.rounds += 1
                session[name] += 1
                self.recovery.succeeded(name)
                # One lost result page is noise. Several in a row mean we no longer see results.
                slot.unconfirmed = 0 if outcome.facts.get("confirmed", True) else slot.unconfirmed + 1
                if slot.unconfirmed >= 3:
                    slot.unconfirmed = 0
                    return self._recover(name, slot, Fault.CLIENT, "results_unconfirmed")
            elif outcome.result == "empty":
                delays = plan.empty_delays
                self._park(slot, now + delays[min(slot.empties, len(delays)) - 1], "empty")
            elif outcome.result == "closed":
                self._park(slot, now + plan.closed_delay, "closed")
            elif outcome.result == "goal" and plan.goal_is_daily:
                self._park(slot, next_game_day(now), "goal")
            elif outcome.result in ("goal", "preview"):
                slot.done, slot.reason = True, outcome.result
            else:
                return self._recover(name, slot, Fault.BUG, f"unknown result {outcome.result}")
            return None
        return self._recover(name, slot, outcome.fault or Fault.BUG, outcome.result)

    def _recover(self, name: str, slot: Slot, fault: Fault, reason: str) -> str | None:
        now = self.clock.wall()
        plan = self.recovery.plan(name, fault, now)
        slot.faults += 1
        self.journal("recover", job=name, fault=fault.value, reason=reason, step=plan.step.value,
                     attempt=plan.attempt, delay=plan.delay)
        if plan.step is Step.HALT:
            return f"{fault.value}: {reason}"
        self._save()  # The budget is spent before the step, also if the step kills the process.
        if plan.step in (Step.PARK, Step.PARK_DAY):
            until = next_game_day(now) if plan.step is Step.PARK_DAY else now + plan.delay
            for each in self.board.values() if fault in SHARED else (slot,):
                self._park(each, max(until, each.parked_until), fault.value)
        else:
            self.clock.sleep(plan.delay)
            if plan.step is Step.RESTART and not self.restart():
                return self._recover(name, slot, Fault.CLIENT, "restart_failed")
        return None

    def _report(self, status: str, reason: str, session: dict[str, int]) -> Report:
        self.journal("campaign_end", status=status, reason=reason, rounds=dict(session))
        return Report(status, reason, dict(session), {n: asdict(s) for n, s in self.board.items()})
