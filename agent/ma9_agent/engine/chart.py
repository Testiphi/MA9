"""The state machine: declared states, one loop, and a checker for the graph.

A state maps page names to small decision functions. It lists every state it
can leave to and every effect it can cause, and the engine refuses anything
undeclared. Waiting, retrying, popups, unexpected pages and deadlines belong to
the loop, so a state only contains what is specific to it.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping

from .evidence import Sighting, frozen
from .gateway import Effect, Gateway, Stopped, Verdict
from .ledger import UNRESOLVED, LedgerError, Permit, StartBlocked, StartLedger
from .recovery import Fault, FaultError


# ---- Decisions. A handler returns exactly one. -----------------------------------------------

@dataclass(frozen=True)
class Wait:
    reason: str = ""


@dataclass(frozen=True)
class Go:
    state: str


@dataclass(frozen=True)
class Press:
    control: str
    effect: Effect
    then: str | None = None   # State entered once the input was dispatched.


@dataclass(frozen=True)
class Fail:
    fault: Fault
    reason: str


@dataclass(frozen=True)
class Finish:
    result: str
    facts: Mapping[str, Any] = field(default_factory=dict)


Decision = Any
Handler = Callable[["Run", Sighting], Decision]


@dataclass(frozen=True)
class Budget:
    seconds: float
    polls: int = 600
    inputs: int = 4


@dataclass(frozen=True)
class State:
    name: str
    on: Mapping[str, Handler] = field(default_factory=dict)
    run: Callable[["Run"], Decision] | None = None   # A delegated activity instead of page handlers.
    waits: frozenset[str] = frozenset()              # Pages that are normal here and need nothing.
    exits: frozenset[str] = frozenset()
    effects: frozenset[Effect] = frozenset()
    budget: Budget = Budget(30)
    exhausted: Decision = Fail(Fault.STUCK, "budget")
    poll: float = .35
    frames: int = 2      # Identical sightings before a handler is asked. One frame never has consequences.


@dataclass(frozen=True)
class Interrupt:
    """A popup that may appear anywhere. The interrupted state resumes, its last input does not repeat."""

    handle: Handler
    effects: frozenset[Effect] = frozenset({Effect.DISMISS})
    exits: frozenset[str] = frozenset()   # Only for popups that settle the matter, such as a refused match.
    frames: int = 2
    limit: int = 4       # Per run. A dialog that keeps coming back is a fault, not a nuisance.


class ChartError(ValueError):
    pass


@dataclass(frozen=True)
class Chart:
    name: str
    start: str
    states: Mapping[str, State]
    interrupts: Mapping[str, Interrupt] = field(default_factory=dict)
    reconcile: str | None = None    # The only state that may follow a start with an unknown outcome.
    relocations: int = 3            # Times a run may find itself on a known page it did not expect.
    visits: int = 4                 # Entries into one state per run. More means the graph is going in circles.
    seconds: float = 1500.0

    def problems(self, pages=None) -> list[str]:
        """Everything about the graph that can be wrong without running it."""
        out, states = [], self.states
        if self.start not in states:
            return [f"missing start state {self.start}"]
        for key, state in states.items():
            where = f"{self.name}.{key}"
            if key != state.name:
                out.append(f"{where}: registered under another name")
            if state.frames < 2:
                out.append(f"{where}: one frame is never enough")
            if bool(state.on) == bool(state.run):
                out.append(f"{where}: needs either page handlers or one activity")
            out += [f"{where}: unknown exit {e}" for e in sorted(state.exits - set(states))]
            if not (0 < state.budget.seconds < float("inf")) or state.budget.polls <= 0:
                out.append(f"{where}: no finite budget")
            if isinstance(state.exhausted, (Wait, Press)):
                out.append(f"{where}: running out of budget must leave the state")
            if isinstance(state.exhausted, Go) and state.exhausted.state not in state.exits:
                out.append(f"{where}: undeclared exit on exhaustion")
            if pages is not None:
                seen = {*state.on, *state.waits}
                out += [f"{where}: unknown page {p}" for p in sorted(seen - set(pages))]
        if pages is not None:
            out += [f"{self.name}: unknown interrupt page {p}" for p in sorted(set(self.interrupts) - set(pages))]
        shared = {e for i in self.interrupts.values() for e in i.exits}
        out += [f"{self.name}: unknown interrupt exit {e}" for e in sorted(shared - set(states))]
        if any(i.frames < 2 for i in self.interrupts.values()):
            out.append(f"{self.name}: one frame is never enough for an interrupt")
        if any(Effect.START_RACE in i.effects for i in self.interrupts.values()):
            out.append(f"{self.name}: an interrupt can start a race")
        reached, todo = set(), [self.start, *([self.reconcile] if self.reconcile else [])]
        while todo:
            key = todo.pop()
            if key in states and key not in reached:
                reached.add(key)
                todo += [*states[key].exits, *shared]
        out += [f"{self.name}: unreachable state {s}" for s in sorted(set(states) - reached)]
        out += self._start_problems()
        return out

    def _start_problems(self) -> list[str]:
        """A start may be followed by another one only through a new run, never within this one."""
        launchers = [s for s in self.states.values() if Effect.START_RACE in s.effects]
        if not launchers:
            return []
        out = []
        if len(launchers) > 1:
            out.append(f"{self.name}: several states can start a race")
        if self.reconcile not in self.states:
            out.append(f"{self.name}: no state reconciles an unknown start")
        elif self.states[self.reconcile].effects - {Effect.DISMISS}:
            out.append(f"{self.name}: reconciliation must not send inputs of its own")
        shared = [e for i in self.interrupts.values() for e in i.exits]
        for launch in launchers:
            seen, todo = set(), [*launch.exits, *shared]
            while todo:
                key = todo.pop()
                if key == launch.name:
                    out.append(f"{self.name}: {launch.name} can be entered again after a start")
                    break
                if key in self.states and key not in seen:
                    seen.add(key)
                    todo += self.states[key].exits
        return out

    def checked(self, pages=None) -> "Chart":
        problems = self.problems(pages)
        if problems:
            raise ChartError("; ".join(problems))
        return self


@dataclass(frozen=True)
class Outcome:
    """How a run ended. Exactly one of finished, failed or stopped."""

    kind: str
    result: str
    state: str
    fault: Fault | None = None
    facts: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class Run:
    """What handlers may use. They receive evidence and services, never the device."""

    job: str
    gateway: Gateway
    ledger: StartLedger
    clock: Any
    memo: Any = None
    permit: Permit | None = None
    entered: float = 0.0
    launched: bool = False      # A start was sent during this run. There is never a second one.
    log: Callable[..., None] = lambda event, **fields: None

    def reserve(self, **facts) -> None:
        """Take the single start permit. The engine gives it back if the button is never pressed."""
        if self.launched:
            raise StartBlocked("one run starts at most one race")
        self.permit = self.ledger.reserve(self.job, **facts)

    def launch(self, send: Callable[[], Any], **facts):
        """For an activity that owns its Start button. Same permit, same ledger, still only once."""
        self.reserve(**facts)
        self.launched = True
        return self.gateway.launch(self.permit, send)

    @property
    def elapsed(self) -> float:
        """Seconds spent in the current state."""
        return self.clock.monotonic() - self.entered


class Engine:
    STRAY_FRAMES = 3
    COOLDOWN = 1.2       # A pressed page needs time to react before it is judged again.
    BLIND = 20.0         # Seconds without any stable known page, after which the screen counts as unreadable.

    def __init__(self, chart: Chart, gateway: Gateway, clock, *, journal=lambda event, **fields: None):
        self.chart = chart.checked(gateway.observer.catalog.pages)
        self.gateway, self.clock, self.journal = gateway, clock, journal

    def run(self, job: str, memo=None) -> Outcome:
        ledger = self.gateway.ledger
        run = Run(job, self.gateway, ledger, self.clock, memo, log=self.journal)
        name = self.chart.reconcile if ledger.in_flight else self.chart.start
        self._interrupted: dict[str, int] = {}
        self._relocated = 0
        self._relocating = False
        self._name = name or self.chart.start
        if name is None:
            return self._end(Outcome("failed", "open_start", self._name, Fault.START_UNKNOWN))
        run.launched = ledger.in_flight
        try:
            return self._loop(run, name)
        except Stopped:
            return self._end(Outcome("stopped", "stopped", self._name))
        except FaultError as exc:
            return self._end(Outcome("failed", exc.reason, self._name, exc.fault))
        except LedgerError as exc:
            return self._end(Outcome("failed", str(exc), self._name, Fault.HOST))
        except StartBlocked as exc:
            return self._end(Outcome("failed", str(exc), self._name, Fault.START_UNKNOWN))
        except Exception as exc:
            if self.gateway.observer.stopping():  # Services answer a stop request with exceptions of their own.
                return self._end(Outcome("stopped", "stopped", self._name))
            import traceback
            frames = traceback.extract_tb(exc.__traceback__)[-4:]
            where = [f"{f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.lineno}" for f in frames]
            self.journal("exception", error=type(exc).__name__, frames=where)
            return self._end(Outcome("failed", f"{type(exc).__name__}@{where[-1] if where else '?'}",
                                     self._name, Fault.BUG))
        finally:
            try:
                ledger.cancel_unarmed("run_ended")
            except LedgerError:
                pass  # Reopening the ledger cancels an unarmed entry anyway.

    def _end(self, outcome: Outcome) -> Outcome:
        self.journal("end", kind=outcome.kind, result=outcome.result, state=outcome.state,
                     fault=outcome.fault.value if outcome.fault else None)
        return outcome

    def _loop(self, run: Run, name: str) -> Outcome:
        clock, deadline = self.clock, self.clock.monotonic() + self.chart.seconds
        previous, visits = None, {}
        while True:
            self._name = name
            state = self.chart.states[name]
            visits[name] = visits.get(name, 0) + 1
            if visits[name] > self.chart.visits:
                return self._end(Outcome("failed", f"circling:{name}", name, Fault.STUCK))
            run.entered = clock.monotonic()
            self.gateway.tracker.reset()
            self.journal("state", name=name, previous=previous)
            decision = self._stay(run, state, deadline)
            if isinstance(decision, Go):
                if decision.state not in state.exits and not self._relocating:
                    raise ChartError(f"{name} left through undeclared exit {decision.state}")
                previous, name = name, decision.state
            elif isinstance(decision, Fail):
                if decision.fault is Fault.START_UNKNOWN and run.ledger.in_flight and run.ledger.current.certain:
                    # The game took the start, so only its end is missing. A frozen client looks like this.
                    decision = Fail(Fault.STUCK, "race_never_ended")
                elif decision.fault is Fault.START_UNKNOWN and run.ledger.in_flight:
                    # The menus were in plain view and showed no race. It stays counted as started.
                    # Any other failure keeps the entry open, so the next run looks again.
                    run.ledger.advance(UNRESOLVED, reason=decision.reason)
                return self._end(Outcome("failed", decision.reason, name, decision.fault))
            elif isinstance(decision, Finish):
                if run.ledger.in_flight:
                    raise ChartError(f"{name} finished with an open start")
                return self._end(Outcome("finished", decision.result, name, facts=frozen(decision.facts)))
            else:
                raise ChartError(f"{name} returned {decision!r}")

    def _stay(self, run: Run, state: State, deadline: float):
        """Remain in one state until something decides to leave it."""
        polls = inputs = held = 0
        self._relocating = False
        last_seen, known = None, run.entered
        if state.run is not None:
            try:
                decision = state.run(run)
            finally:
                self.gateway.foreign_input()
            if isinstance(decision, (Wait, Press)):
                raise ChartError(f"activity {state.name} must leave its state")
            return decision
        while True:
            if self.clock.monotonic() >= deadline:
                return Fail(Fault.STUCK, "run_deadline")  # An open start is reconciled by the next run.
            if polls >= state.budget.polls or run.elapsed >= state.budget.seconds:
                self.journal("exhausted", state=state.name, polls=polls, inputs=inputs, held=held)
                blind = self.clock.monotonic() - known > min(self.BLIND, state.budget.seconds / 2)
                if blind and isinstance(state.exhausted, Fail):
                    return Fail(Fault.CLIENT, "screen_unreadable")  # Proves nothing about the game.
                return state.exhausted
            if polls:
                self.clock.sleep(state.poll)
            polls += 1
            now = self.gateway.look()
            streak = self.gateway.tracker.streak
            if (now.page, now.note) != last_seen:
                last_seen = now.page, now.note
                self.journal("page", page=now.page, note=now.note, risk=now.risk.level.name,
                             words=list(now.risk.words))
            if now.page is not None and streak >= 2:
                known = self.clock.monotonic()
            if now.page is None or now.page in state.waits:
                continue
            interrupt = None if now.page in state.on else self.chart.interrupts.get(now.page)
            if now.page in state.on:
                handler, allowed, frames = state.on[now.page], state.effects, state.frames
            elif interrupt is not None:
                handler, allowed, frames = interrupt.handle, interrupt.effects, interrupt.frames
            elif streak < self.STRAY_FRAMES:
                continue
            else:
                return self._relocate(run, now)
            if streak < frames:
                continue
            decision = handler(run, now)
            if isinstance(decision, Wait):
                continue
            if isinstance(decision, (Go, Fail, Finish)):
                if interrupt is not None and isinstance(decision, Go):
                    self._check_exit(now.page, interrupt, decision)
                return decision
            if not isinstance(decision, Press) or decision.effect not in allowed:
                raise ChartError(f"{state.name} on {now.page} returned {decision!r}")
            if interrupt is None and inputs >= state.budget.inputs:
                continue  # Keep observing. The page may still react to the last input.
            if interrupt is not None and self._interrupted.get(now.page, 0) >= interrupt.limit:
                return Fail(Fault.STUCK, f"recurring:{now.page}")
            permit = run.permit if decision.effect is Effect.START_RACE else None
            result = self.gateway.press(decision.control, decision.effect, permit)
            run.launched = run.launched or permit is not None and result.dispatched
            if result.verdict is Verdict.VETO:
                self.journal("veto", state=state.name, page=now.page, control=decision.control,
                             reason=result.reason)
                fault = Fault.SPENDING if result.reason in self.gateway.SPENDING else Fault.BUG
                return Fail(fault, f"{now.page}:{result.reason}")
            if result.verdict is Verdict.HOLD:
                held += 1
                if result.reason not in ("unstable", "control_moved"):
                    self.journal("hold", state=state.name, page=now.page, reason=result.reason)
                continue
            if interrupt is not None:
                self._interrupted[now.page] = self._interrupted.get(now.page, 0) + 1
            else:
                inputs += 1
            if decision.then:
                if interrupt is not None:
                    self._check_exit(now.page, interrupt, Go(decision.then))
                return Go(decision.then)
            self.clock.sleep(self.COOLDOWN)

    def _check_exit(self, page: str, interrupt: Interrupt, decision: Go):
        if decision.state not in interrupt.exits:
            raise ChartError(f"{page} left through undeclared exit {decision.state}")
        self._relocating = True

    def _relocate(self, run: Run, now: Sighting):
        """A known page this state did not expect. Start over from where the game actually is."""
        self.journal("relocated", state=self._name, page=now.page)
        if run.ledger.in_flight:
            if self._name == self.chart.reconcile:
                return self.chart.states[self._name].exhausted
            self._relocating = True
            return Go(self.chart.reconcile)
        self._relocated += 1
        if run.launched:
            return Fail(Fault.LOST, f"after_race:{now.page}")
        if self._relocated > self.chart.relocations or self._name == self.chart.start:
            return Fail(Fault.LOST, f"unexpected:{now.page}")
        run.ledger.cancel_unarmed("relocated")
        run.permit = None
        self._relocating = True
        return Go(self.chart.start)


def merged_states(*groups: Mapping[str, State], **changes) -> dict[str, State]:
    """Combine reusable state groups. A duplicate name is an error, not an override."""
    out: dict[str, State] = {}
    for group in groups:
        for name, state in group.items():
            if name in out:
                raise ChartError(f"duplicate state {name}")
            out[name] = replace(state, **changes) if changes else state
    return out
