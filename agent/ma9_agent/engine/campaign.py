"""Long unattended runs: which job is next, when it may run, and what survives a restart.

Jobs report outcomes, and only this module decides on delays, client restarts,
parking and day changes. The board is saved after every decision, so a killed
process continues with the same limits instead of a fresh set.

The board holds conveniences. Whether another race may start is not one of
them: that is read from the ledger before every decision, and losing the board
changes nothing about it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import time
from typing import Any, Callable, Iterable, Mapping, Protocol

from .chart import Outcome
from .gateway import Stopped
from .ledger import UNRESOLVED, StartLedger
from .recovery import (DAY, HOUR, REFRESH, SHARED, Fault, FaultError, Recovery, Step, day_start, game_day,
                       next_game_day)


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
    """One kind of round.

    ``round``       a race whose receipt was verified and booked
    ``uncredited``  a race that is over without such a receipt
    ``empty``       no car with fuel, no ticket
    ``goal``        nothing left to reach
    ``closed``      the event says that it is closed
    ``missing``     an event that should be there is not
    ``guarded``     the rating fell, so this job must not go on
    ``withheld``    the run is ending, nothing was started
    ``preview``     a rehearsal got as far as it may
    """

    name: str

    def run(self) -> Outcome: ...


@dataclass(frozen=True)
class Plan:
    """How a job shares the week with the others."""

    job: Job
    priority: int = 100                       # Lower runs first whenever it is available.
    empty_delays: tuple[float, ...] = (300, 900, 1800, 3600)  # Natural fuel or ticket recovery.
    closed_delay: float = 6 * 3600.0
    goal_is_daily: bool = True                # Otherwise a reached goal ends the job for this run.
    renewed_daily: bool = False               # Not entered before the new day's event is there.


@dataclass
class Slot:
    """The persistent part of a job."""

    parked_until: float = 0.0
    reason: str = ""
    empties: int = 0
    rounds: int = 0          # For display. The ledger counts.
    faults: int = 0
    unconfirmed: int = 0
    rechecked: str = ""      # The game day on which a missing event was looked for a second time.


@dataclass(frozen=True)
class Report:
    status: str                  # stopped, halted, finished or deadline.
    reason: str
    rounds: Mapping[str, int]    # Booked during this run.
    board: Mapping[str, Any] = field(default_factory=dict)


class Campaign:
    LONGEST_PARK = 2 * DAY

    def __init__(self, plans: Iterable[Plan], ledger: StartLedger, clock, store: Path, *,
                 restart: Callable[[], bool], stopping: Callable[[], bool] = lambda: False, preview=False,
                 recovery: Recovery | None = None, ladders=None, journal=lambda event, **fields: None):
        self.plans = sorted(plans, key=lambda p: p.priority)
        names = [p.job.name for p in self.plans]
        if not names or len(set(names)) != len(names):
            raise ValueError("a campaign needs uniquely named jobs")
        self.ledger, self.clock, self.store, self.preview = ledger, clock, Path(store), preview
        self.restart, self.stopping, self.journal = restart, stopping, journal
        saved = self._load()
        self.recovery = recovery or Recovery(**(dict(ladders=ladders) if ladders else {}), state=saved.get("recovery"))
        self.board = {n: Slot(**saved.get("jobs", {}).get(n, {})) for n in names}
        self.refreshed: str = saved.get("refreshed", "")   # The game day whose one restart for a missing event is used.
        self.ended: dict[str, str] = {}    # Jobs that do not run again before a person starts a new campaign.

    # ---- Persistence -------------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            data = json.loads(self.store.read_bytes())
            {n: Slot(**s) for n, s in data["jobs"].items()}
            Recovery(state=data.get("recovery"))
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
            atomic_json(self.store, dict(version=2, saved=self.clock.wall(), recovery=self.recovery.state(),
                                         refreshed=self.refreshed, jobs={n: asdict(s) for n, s in self.board.items()}))
        except OSError as exc:
            raise FaultError(Fault.HOST, f"board not saved: {type(exc).__name__}") from exc

    # ---- Scheduling --------------------------------------------------------------------------

    def _locked(self) -> str | None:
        """Why no job of this campaign may use the game, because of a start that is not accounted for."""
        entry = self.ledger.current if self.ledger.in_flight else None
        if entry is None or not self.preview and entry.job in self.board and entry.phase != UNRESOLVED:
            return None
        return self._by_hand()

    def _by_hand(self) -> str:
        entry = self.ledger.current
        return (f"start {entry.id} of {entry.job} is {entry.phase}. Look at the game. When no race is running, "
                f"run again with --resolve-start {entry.id}")

    def _due(self, now: float) -> tuple[Plan | None, float]:
        """The best job that may run now, or how long until one may."""
        if self._locked():
            return None, HOUR
        owner = self.ledger.current.job if self.ledger.in_flight else None
        if owner:
            # Nothing else may use the game before this start is accounted for.
            wait = min(self.board[owner].parked_until - now, HOUR)
            return (None, wait) if wait > 0 else (next(p for p in self.plans if p.job.name == owner), 0.0)
        waits = []
        for plan in self.plans:
            slot = self.board[plan.job.name]
            if plan.job.name in self.ended:
                continue
            if slot.parked_until - now > self.LONGEST_PARK:
                slot.parked_until = now + self.LONGEST_PARK  # The host clock was moved back.
            until = max(slot.parked_until, plan.renewed_daily and self._refreshed_at(now) or 0.0)
            if until <= now:
                return plan, 0.0
            waits.append(until - now)
        return None, min(waits, default=-1.0)

    def _park(self, slot: Slot, until: float, reason: str):
        slot.parked_until, slot.reason = until, reason

    def run(self, *, seconds: float | None = None) -> Report:
        started = self.clock.monotonic()
        session = {n: 0 for n in self.board}
        late = lambda: seconds is not None and self.clock.monotonic() - started >= seconds
        # Asked again when a start is reserved and once more right before its tap.
        self.ledger.veto = lambda: "stopped" if self.stopping() else "deadline" if late() else None
        try:
            self._save()
            while True:
                if self.stopping():
                    raise Stopped
                if reason := self._locked():
                    return self._report("halted", reason, session)
                if late() and not self.ledger.in_flight:
                    return self._report("deadline", "deadline", session)
                plan, wait = self._due(self.clock.wall())
                if plan is None:
                    if wait < 0:
                        reasons = "; ".join(f"{n}: {r}" for n, r in self.ended.items())
                        return self._report("finished", reasons or "all jobs done", session)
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
        finally:
            self.ledger.veto = lambda: None

    def _once(self, plan: Plan, session: dict[str, int]) -> str | None:
        name, slot = plan.job.name, self.board[plan.job.name]
        self.journal("job", name=name)
        outcome = plan.job.run()
        now = self.clock.wall()
        self.journal("job_end", name=name, kind=outcome.kind, result=outcome.result,
                     fault=outcome.fault.value if outcome.fault else None)
        if outcome.kind == "stopped":
            raise Stopped
        if outcome.kind != "finished":
            return self._recover(name, slot, outcome.fault or Fault.BUG, outcome.result)
        result, delays = outcome.result, plan.empty_delays
        slot.empties = slot.empties + 1 if result == "empty" else 0
        if result == "round":
            slot.rounds += 1
            session[name] += 1
            slot.unconfirmed = 0
            self.recovery.succeeded(name)
        elif result == "uncredited":
            # One lost result page is noise. Several in a row mean we no longer see results.
            slot.unconfirmed += 1
            self.journal("uncredited", job=name, reason=outcome.facts.get("reason"))
            if slot.unconfirmed >= 3:
                slot.unconfirmed = 0
                return self._recover(name, slot, Fault.CLIENT, "results_unconfirmed")
        elif result == "empty":
            self._park(slot, now + delays[min(slot.empties, len(delays)) - 1], "empty")
        elif result == "closed":
            self._park(slot, self._look_later(plan, now), "closed")
        elif result == "missing":
            return self._missing(plan, slot, now)
        elif result == "goal" and plan.goal_is_daily:
            self._park(slot, self._refreshed_at(now) or next_game_day(now), "goal")
        elif result in ("goal", "preview"):
            self.ended[name] = result   # Not saved. The next run may have another goal, or be a real one.
        elif result not in ("guarded", "withheld"):
            return self._recover(name, slot, Fault.BUG, f"unknown result {result}")
        if loss := outcome.facts.get("guard"):
            # For the rest of this run, and after a crash at least for the rest of the day.
            self.ended[name] = loss
            self._park(slot, next_game_day(now), loss)
            self.journal("guarded", job=name, reason=loss)
        return None

    @staticmethod
    def _refreshed_at(now: float) -> float | None:
        """When today's events appear, if that is still to come. Until then the game shows those of yesterday."""
        opens = day_start(now) + REFRESH
        return opens if now < opens else None

    def _look_later(self, plan: Plan, now: float) -> float:
        """An event can only change with the daily refresh, but a page can also have been misread."""
        return self._refreshed_at(now) or min(now + plan.closed_delay, next_game_day(now))

    def _missing(self, plan: Plan, slot: Slot, now: float) -> str | None:
        """Enter once more, after the daily refresh. Then restart the same client once a day, and only then wait."""
        day = game_day(now)
        if opens := self._refreshed_at(now):
            self._park(slot, opens, "refresh_pending")
        elif slot.rechecked != day:
            slot.rechecked = day
        elif self.refreshed != day and not self.ledger.in_flight:
            self.refreshed = day
            self._save()  # Used up before it is tried.
            return self._restart(plan.job.name, slot)
        else:
            self._park(slot, self._look_later(plan, now), "missing")
        return None

    def _restart(self, name: str, slot: Slot) -> str | None:
        if self.ledger.in_flight:
            raise FaultError(Fault.HOST, "restart with an open start")  # No ladder leads here.
        return None if self.restart() else self._recover(name, slot, Fault.CLIENT, "restart_failed")

    def _recover(self, name: str, slot: Slot, fault: Fault, reason: str) -> str | None:
        now = self.clock.wall()
        plan = self.recovery.plan(name, fault, now, open_start=self.ledger.in_flight)
        slot.faults += 1
        self.journal("recover", job=name, fault=fault.value, reason=reason, step=plan.step.value,
                     attempt=plan.attempt, delay=plan.delay)
        if plan.step is Step.HALT:
            return f"{fault.value}: {reason}" + (f"; {self._by_hand()}" if self.ledger.in_flight else "")
        self._save()  # The budget is spent before the step, also if the step kills the process.
        if plan.step in (Step.PARK, Step.PARK_DAY):
            until = next_game_day(now) if plan.step is Step.PARK_DAY else now + plan.delay
            for each in self.board.values() if fault in SHARED else (slot,):
                self._park(each, max(until, each.parked_until), fault.value)
            return None
        self.clock.sleep(plan.delay)
        return self._restart(name, slot) if plan.step is Step.RESTART else None

    def _report(self, status: str, reason: str, session: dict[str, int]) -> Report:
        self.journal("campaign_end", status=status, reason=reason, rounds=dict(session))
        return Report(status, reason, dict(session), {n: asdict(s) for n, s in self.board.items()})
