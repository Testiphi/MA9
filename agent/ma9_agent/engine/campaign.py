"""Long unattended runs: which job is next, when it may run, and what survives a restart.

Jobs report outcomes, and only this module decides on delays, client restarts,
parking and day changes. The board is saved after every decision, so a killed
process continues with the same limits instead of a fresh set.

The board holds conveniences. Whether another race may start is not one of
them: that is read from the ledger before every decision, and losing the board
changes nothing about it. The ledger is also the only one that counts races.

What concerns the device or the account is kept apart from the jobs, in one
record with its own file: how often the client was restarted or a sign-in was
waited for, and until when everything has to rest. It holds for every job, for
rehearsals and for real runs alike.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import time
from typing import Any, Callable, Iterable, Mapping, Protocol

from .chart import Outcome
from .gateway import Stopped
from .ledger import CANCELLED, FINISHED, REJECTED, UNRESOLVED, StartLedger
from .recovery import (ACCOUNT, DAY, HOUR, REFRESH, SHARED, Fault, FaultError, Recovery, Step, day_start, game_day,
                       midnight_wait_seconds, next_game_day, typed)


class SystemClock:
    """Real time. Sleeping stays responsive to stop/pause/input-suspend without burning budgets."""

    def __init__(
        self,
        stopping: Callable[[], bool],
        *,
        pause_wait: Callable[[], bool] | None = None,
        suspended_seconds: Callable[[], float] | None = None,
        raw_monotonic: Callable[[], float] = time.monotonic,
        raw_wall: Callable[[], float] = time.time,
        raw_sleep: Callable[[float], None] = time.sleep,
    ):
        self.stopping = stopping
        self._pause_wait = pause_wait
        self._suspended_seconds = suspended_seconds
        self._raw_monotonic = raw_monotonic
        self._raw_wall = raw_wall
        self._raw_sleep = raw_sleep
        self._local_suspended = 0.0
        self._last_monotonic = float("-inf")

    def external_suspended(self) -> float:
        if self._suspended_seconds is None:
            return 0.0
        return max(0.0, float(self._suspended_seconds()))

    def record_suspended(self, seconds: float) -> None:
        if seconds > 0.0:
            self._local_suspended += float(seconds)

    def monotonic(self) -> float:
        val = self._raw_monotonic() - self.external_suspended() - self._local_suspended
        if val < self._last_monotonic:
            return self._last_monotonic
        self._last_monotonic = val
        return val

    def wall(self) -> float:
        return self._raw_wall()

    def sleep(self, seconds: float) -> None:
        end = self.monotonic() + max(0.0, float(seconds))
        while True:
            if self.stopping():
                raise Stopped
            if self._pause_wait is not None and self._pause_wait():
                raise Stopped
            left = end - self.monotonic()
            if left <= 0:
                return
            self._raw_sleep(min(left, .1))


class Job(Protocol):
    """One kind of round.

    ``round``       a race whose receipt was verified and booked
    ``uncredited``  a race that is over without such a receipt
    ``empty``       no car with fuel, no ticket
    ``goal``        nothing left to reach
    ``closed``      the event says that it is closed
    ``missing``     an event that should be there is not
    ``guarded``     the rating fell, so this job must not go on
    ``withheld``    the permission ended first: the run is ending, or the day or the sign-in is another. Nothing was sent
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
    rounds: int = 0          # Booked races according to the ledger. Only shown here, never counted here.
    faults: int = 0
    unconfirmed: int = 0
    rechecked: str = ""      # The game day on which a missing event was looked for a second time.


@dataclass(frozen=True)
class Report:
    status: str                  # stopped, halted, finished or deadline.
    reason: str
    rounds: Mapping[str, int]    # Booked during this run.
    board: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class Rest:
    """Nobody touches the game before this is over, whatever job is next."""

    until: float = 0.0
    longest: float = 0.0     # What was left when it began. More than that means the host clock was moved back.
    reason: str = ""         # Removed as soon as the wait no longer says anything about the next conflict.

    def left(self, now: float) -> float:
        self.until = min(self.until, now + self.longest)
        return self.until - now

    def served(self, fault: Fault, now: float) -> bool:
        """Is this the same conflict that was waited for? Somebody signed in since, or long ago, means no."""
        return self.reason == fault.value and 0 <= now - self.until < HOUR


def navigation_retry(port, ticket_refiller) -> bool | Callable[[], bool]:
    """A detached or already-used refill grant must never fund a replay."""
    if ticket_refiller is None:
        return True
    locked = False

    def before_refill():
        nonlocal locked
        if locked or getattr(port, "ticket_refiller", None) is not ticket_refiller:
            locked = True
            return False
        report = ticket_refiller.report() or {}
        locked = any(report.get(k) for k in ("pending", "paid_used", "free_used"))
        return not locked

    return before_refill


class Campaign:
    LONGEST_PARK = 2 * DAY
    UNREADABLE = 1800.0      # Rest when the account record is damaged or gone. It may have said so.

    def __init__(self, plans: Iterable[Plan], ledger: StartLedger, clock, store: Path, *,
                 restart: Callable[[], bool] | None, stopping: Callable[[], bool] = lambda: False, preview=False,
                 recovery: Recovery | None = None, ladders=None, journal=lambda event, **fields: None,
                 retry_navigation: bool | Callable[[], bool] = True, midnight_silence: bool = False):
        self.plans = sorted(plans, key=lambda p: p.priority)
        names = [p.job.name for p in self.plans]
        if not names or len(set(names)) != len(names):
            raise ValueError("a campaign needs uniquely named jobs")
        self.ledger = StartLedger(None, clock.wall) if preview else ledger
        self.clock, self.store, self.preview = clock, Path(store), preview
        self.restart, self.stopping, self.journal = restart, stopping, journal
        self.retry_navigation = retry_navigation
        self.midnight_silence = midnight_silence
        self.account = self.store.with_name("account.json")   # One for the installation, next to any board.
        self._recorded: dict | None = None
        saved = self._load()
        shared = self._load_account(saved.get("jobs", {}))
        self.rest = Rest(**shared.get("rest", {}))
        self._awake = self.clock.monotonic() + self.rest.left(self.clock.wall())   # Correcting the host clock ends no wait.
        self.recovery = recovery or Recovery(**(dict(ladders=ladders) if ladders else {}),
                                             state={**saved.get("recovery", {}), **shared.get("recovery", {})})
        jobs = saved.get("jobs", {})
        self.board = {n: Slot(**jobs.get(n, {})) for n in names}
        self._others = {n: s for n, s in jobs.items() if n not in names}   # What they may do later is still theirs.
        for name, slot in self.board.items():
            slot.rounds = self._booked(name)
        self.refreshed: str = saved.get("refreshed", "")   # The game day whose one restart for a missing event is used.
        self.ended: dict[str, str] = {}    # Jobs that do not run again before a person starts a new campaign.

    # ---- Persistence -------------------------------------------------------------------------

    def _load(self) -> dict:
        try:
            data = json.loads(self.store.read_bytes())
            {n: typed(Slot, s) for n, s in data["jobs"].items()}
            Recovery(state=data.get("recovery"))
            return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            # Limits are lost, starts are not. Those live in the ledger.
            self.journal("board_unreadable", error=type(exc).__name__)
            return {}

    def _load_account(self, jobs: Mapping[str, Mapping]) -> dict:
        try:
            data = json.loads(self.account.read_bytes())
            typed(Rest, data["rest"])
            Recovery(state=data["recovery"])
            return data
        except FileNotFoundError as exc:
            if all(slot.get("reason") != Fault.SESSION.value for slot in jobs.values()):
                return {}
            lost = exc       # The board still remembers a conflict, so somebody removed the record of it.
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            lost = exc
        self.journal("account_unreadable", error=type(lost).__name__)
        return dict(rest=dict(until=self.clock.wall() + self.UNREADABLE, longest=self.UNREADABLE,
                              reason="account_unreadable"))

    def _save(self):
        from ..mp_stats import atomic_json

        saved, limits, income = self.clock.wall(), self.recovery.state(), self.ledger.income()
        others = {n: {**s, "rounds": income.get(n, (0, 0))[0]} for n, s in self._others.items()}
        shared = {k: v for k, v in limits.items() if k.startswith(ACCOUNT)}
        try:
            # First, and in one piece. A wait and the attempt it used up are never on the disk without each other.
            record = dict(version=1, rest=asdict(self.rest), recovery=shared)
            if record != self._recorded:
                atomic_json(self.account, record)
                self._recorded = record
            atomic_json(self.store, dict(version=3, saved=saved, refreshed=self.refreshed,
                                         recovery={k: v for k, v in limits.items() if k not in shared},
                                         jobs={**others, **{n: asdict(s) for n, s in self.board.items()}}))
        except OSError as exc:
            raise FaultError(Fault.HOST, f"board not saved: {type(exc).__name__}") from exc

    def _booked(self, name: str) -> int:
        return self.ledger.income().get(name, (0, 0))[0]

    # ---- Scheduling --------------------------------------------------------------------------

    def _locked(self) -> str | None:
        """Why no job of this campaign may use the game, because of a start that is not accounted for."""
        entry = self.ledger.current if self.ledger.in_flight else None
        if entry is None or not self.preview and entry.job in self.board and entry.phase != UNRESOLVED:
            return None
        return self._by_hand()

    def _by_hand(self) -> str:
        entry = self.ledger.current
        withheld = " It was recorded and then not sent." if str(entry.facts.get("reason")).startswith("not_sent:") else ""
        return (f"start {entry.id} of {entry.job} is {entry.phase}.{withheld} Look at the game. When no race is "
                f"running, run again with --resolve-start {entry.id}")

    def _due(self, now: float) -> tuple[Plan | None, float]:
        """The best job that may run now, or how long until one may."""
        if self._locked():
            return None, HOUR
        if (rest := max(self.rest.left(now), self._awake - self.clock.monotonic())) > 0:
            return None, min(rest, HOUR)     # Also for a start that is not accounted for. Watching can sign in too.
        owner = self.ledger.current.job if self.ledger.in_flight else None
        if owner:
            # Nothing else may use the game before this start is accounted for.
            wait = min(self.board[owner].parked_until - now, HOUR)
            return (None, wait) if wait > 0 else (next(p for p in self.plans if p.job.name == owner), 0.0)
        if self.midnight_silence and (mw := midnight_wait_seconds(now)) > 0:
            return None, mw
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
                    if seconds is not None and not late():   # Later only an open start is left to wait for.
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
        retry = self.retry_navigation
        retry_from = max(self.ledger.entries, default=0) if (
            self.restart is None and not self.ledger.in_flight and (retry() if callable(retry) else retry)
        ) else None
        try:
            outcome = plan.job.run()
        finally:
            booked = self._booked(name)      # Whatever the job reports, and however it ended.
            session[name] += booked - slot.rounds
            slot.rounds = booked
        now = self.clock.wall()
        if outcome.kind == "finished":
            self.rest.reason = ""
        self.journal("job_end", name=name, kind=outcome.kind, result=outcome.result,
                     fault=outcome.fault.value if outcome.fault else None)
        if outcome.kind == "stopped":
            raise Stopped
        # A server-confirmed refusal is the only delivered start that may retry.
        # Require this job's own rejection record, never infer it from a timeout.
        retry_safe = False
        if (retry_from is not None and (outcome.kind != "finished" or outcome.result == "missing")
                and (not callable(retry) or retry())):
            attempts = [e for eid, e in self.ledger.entries.items() if eid > retry_from and e.phase != CANCELLED]
            if outcome.fault is Fault.REFUSED:
                retry_safe = (len(attempts) == 1 and attempts[0].job == name and attempts[0].phase == REJECTED
                              and bool(attempts[0].facts.get("code")))
            else:
                retry_safe = not attempts
        if outcome.kind != "finished":
            return self._recover(name, slot, outcome.fault or Fault.BUG, outcome.result, retry_safe=retry_safe)
        result, delays = outcome.result, plan.empty_delays
        slot.empties = slot.empties + 1 if result == "empty" else 0
        if result == "round":
            slot.unconfirmed = 0
            self.recovery.succeeded(name)
        elif result == "uncredited":
            # One lost result page is noise. Several in a row mean we no longer see results.
            slot.unconfirmed += 1
            self.journal("uncredited", job=name, reason=outcome.facts.get("reason"),
                         claimed=outcome.facts.get("coins_earned"),
                         before=outcome.facts.get("before"), after=outcome.facts.get("after"))
            if slot.unconfirmed >= 3:
                slot.unconfirmed = 0
                return self._recover(name, slot, Fault.CLIENT, "results_unconfirmed")
        elif result == "empty":
            self._park(slot, now + delays[min(slot.empties, len(delays)) - 1], "empty")
        elif result == "closed":
            self._park(slot, self._look_later(plan, now), "closed")
        elif result == "missing":
            return self._missing(plan, slot, now, retry_safe=retry_safe)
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

    def _missing(self, plan: Plan, slot: Slot, now: float, *, retry_safe: bool) -> str | None:
        """One recheck after the daily refresh, then the host's client policy applies."""
        if self.restart is None and not retry_safe:
            return "lost: event_missing"
        day = game_day(now)
        if opens := self._refreshed_at(now):
            self._park(slot, opens, "refresh_pending")
        elif slot.rechecked != day:
            slot.rechecked = day
        elif self.restart is None:
            return "lost: event_missing"
        elif self.refreshed != day and not self.ledger.in_flight:
            self.refreshed = day
            self._save()  # Used up before it is tried.
            return self._restart(plan.job.name, slot)
        else:
            self._park(slot, self._look_later(plan, now), "missing")
        return None

    def _restart(self, name: str, slot: Slot) -> str | None:
        if self.ledger.in_flight and self.ledger.current.phase != FINISHED:
            raise FaultError(Fault.HOST, "restart with an open start")  # No ladder leads here.
        self.rest.reason = ""
        self._save()
        if self.restart is not None and self.restart():
            return None
        self.journal("recover", job=name, fault=Fault.CLIENT.value, reason="restart_unavailable",
                     step=Step.HALT.value, attempt=1, delay=0)
        return "client: restart_unavailable" + (f"; {self._by_hand()}" if self.ledger.in_flight else "")

    def _recover(self, name: str, slot: Slot, fault: Fault, reason: str, *, retry_safe=False) -> str | None:
        now = self.clock.wall()
        finished = bool(self.ledger.in_flight and self.ledger.current.phase == FINISHED)
        plan = self.recovery.plan(name, fault, now, open_start=self.ledger.in_flight,
                                  waited=self.rest.served(fault, now), finished_start=finished,
                                  navigation_only=self.restart is None, retry_safe=retry_safe)
        slot.faults += 1
        self.journal("recover", job=name, fault=fault.value, reason=reason, step=plan.step.value,
                     attempt=plan.attempt, delay=plan.delay)
        if plan.step is Step.HALT:
            return f"{fault.value}: {reason}" + (f"; {self._by_hand()}" if self.ledger.in_flight else "")
        parked = plan.step in (Step.PARK, Step.PARK_DAY)
        until = next_game_day(now) if plan.step is Step.PARK_DAY else now + plan.delay
        if parked and fault in SHARED and until > self.rest.until:
            self.rest = Rest(until, until - now, fault.value)
            self._awake = self.clock.monotonic() + until - now
        self._save()  # The budget is spent before the step, also if the step kills the process.
        if parked:
            for each in self.board.values() if fault in SHARED else (slot,):
                self._park(each, max(until, each.parked_until), fault.value)
            return None
        self.clock.sleep(plan.delay)
        return self._restart(name, slot) if plan.step is Step.RESTART else None

    def _report(self, status: str, reason: str, session: dict[str, int]) -> Report:
        if status == "halted" and self.rest.reason:
            self.rest.reason = ""       # A person takes over, and will sign in.
            try:
                self._save()
            except FaultError:
                pass                    # Already the reason, or the next run will find out.
        self.journal("campaign_end", status=status, reason=reason, rounds=dict(session))
        return Report(status, reason, dict(session), {n: asdict(s) for n, s in self.board.items()})
