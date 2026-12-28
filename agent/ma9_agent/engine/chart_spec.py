"""Declarative state-machine schema and static graph checker.

Defines pure decisions (``Wait``, ``Go``, ``Press``, ``Fail``, ``Finish``),
``Budget``, ``State``, ``Interrupt``, ``Outcome``, and ``Chart`` static verification.
Runtime execution lives in ``chart.py``, which re-exports these symbols.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Mapping

from .gateway import Effect
from .recovery import Fault

if TYPE_CHECKING:
    from .chart import Run
    from .evidence import Sighting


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
    facts: Mapping[str, Any] = field(default_factory=dict)   # Of a start. Recorded before it is sent.
    on_dispatch: Callable[[Mapping[str, Any], bool], None] | None = None


@dataclass(frozen=True)
class Fail:
    fault: Fault
    reason: str


@dataclass(frozen=True)
class Finish:
    result: str
    facts: Mapping[str, Any] = field(default_factory=dict)


Decision = Any
Handler = Callable[["Run", "Sighting"], Decision]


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
    frames: int = 2      # Only recognized non-launch transitions can opt into a single sighting.
    probe_pages: tuple[str, ...] = ()
    next_probes: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    single_frame_transition: bool = False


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
    taken: str | None = None        # The page that says that another device uses the account.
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
            if state.frames < 2 and not (state.frames == 1 and state.single_frame_transition and state.run is None
                                         and Effect.START_RACE not in state.effects):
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
            out += [f"{self.name}: unknown page {self.taken}"] if self.taken and self.taken not in pages else []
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
