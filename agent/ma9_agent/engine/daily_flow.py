"""One round of a daily event, as a chart around an existing event session.

The session keeps its own reading of galleries, tickets and cars. The chart
takes over what a session cannot guarantee: the start is recorded before it is
sent, one run sends at most one, and a round that broke off is accounted for
by watching the screen instead of by stopping everything.

    ready -> play -> reconcile <-> collect
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from . import ledger as L
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, State, Wait
from .gateway import Effect, Gateway
from .mp_flow import INTERRUPTS, MENUS, RESULTS, SETTLE_EFFECTS, accepted, go, press, returned
from .recovery import Fault

F = frozenset


@dataclass(frozen=True)
class Played:
    """What a session says about its round. The ledger, not this, decides whether a race is open."""

    result: str                      # round, empty, goal, closed, preview or failed.
    reason: str = ""
    fault: Fault = Fault.TRANSIENT
    facts: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Hooks:
    """The moments a session has to report. ``launch`` receives the tap instead of sending it."""

    launch: Callable[[Callable[[], Any]], Any]
    entered: Callable[[], Any]
    finished: Callable[[], Any]


class DailyPort(Protocol):
    def play(self, hooks: Hooks) -> Played: ...


@dataclass
class DailyRound:
    port: DailyPort
    result: dict = field(default_factory=dict)


def play(run):
    ledger = run.ledger
    hooks = Hooks(launch=run.launch, entered=lambda: ledger.advance(L.ENTERED),
                  finished=lambda: ledger.advance(L.FINISHED))
    played = run.memo.port.play(hooks)
    run.log("played", result=played.result, reason=played.reason)
    if ledger.in_flight:
        if played.result != "round":
            return Go("reconcile")
        ledger.advance(L.FINISHED)
        ledger.advance(L.SETTLED, confirmed=True)
        return Finish("round", dict(played.facts, confirmed=True))
    if played.result == "round":
        return Fail(Fault.BUG, "round_without_a_start")
    if played.result == "failed":
        return Fail(played.fault, played.reason)
    return Finish(played.result, dict(played.facts, reason=played.reason))


def watching(run, now):
    """TouchDrive finishes a race without help. Interfering could only lose it."""
    if run.ledger.current.phase != L.FINISHED:
        run.ledger.advance(L.ENTERED)
    return Wait("race_running")


_RESULTS = dict(RESULTS, solo_result=RESULTS["standings"])
_BACK = {p: returned for p in (*MENUS, "menu")}

DAILY = Chart("daily", "ready", {s.name: s for s in (
    # Popups and leftover results are cleared by the shared table before a session sees the screen.
    # Event pages are not in the catalogue, so running out of time here hands over as well.
    State("ready", on=dict(_RESULTS, **{p: go("play") for p in (*MENUS, "menu")}),
          waits=F({"reveal", "race", "matching", "loading"}), exits=F({"play"}), effects=SETTLE_EFFECTS,
          budget=Budget(20, inputs=8), exhausted=Go("play")),
    State("play", run=play, exits=F({"reconcile"}), effects=F({Effect.START_RACE})),
    State("reconcile", on=dict(matching=accepted(), loading=accepted(), race=watching, reveal=go("collect"),
                               **{p: go("collect") for p in _RESULTS}, **_BACK),
          exits=F({"collect"}), budget=Budget(240), exhausted=Fail(Fault.START_UNKNOWN, "no_evidence_of_a_race"),
          poll=1.0, frames=4),
    State("collect", on=dict(_RESULTS, **_BACK), waits=F({"reveal", "race", "matching", "loading"}),
          exits=F({"reconcile"}), effects=SETTLE_EFFECTS, budget=Budget(180, inputs=14), exhausted=Go("reconcile")),
)}, dict(INTERRUPTS, server_error=Interrupt(press("X", Effect.DISMISS))), reconcile="reconcile")


class DailyJob:
    def __init__(self, name: str, gateway: Gateway, clock, port: DailyPort, *,
                 journal=lambda event, **fields: None):
        self.name, self.port = name, port
        self.engine = Engine(DAILY, gateway, clock, journal=journal)

    def run(self) -> Outcome:
        return self.engine.run(self.name, DailyRound(self.port))
