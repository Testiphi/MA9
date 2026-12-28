"""One round of a daily event, as a chart around an existing event session.

The session keeps its own reading of galleries, tickets and cars. The chart
takes over what a session cannot guarantee: the start is recorded before it is
sent, one run sends at most one, and a round that broke off is accounted for
by watching the screen. The session hands over its Start instead of pressing
it, so the engine checks that button and the whole frame like any other start.

    ready -> play -> reconcile <-> collect
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from . import ledger as L
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, State, Wait
from .gateway import Effect, Gateway
from .ledger import Balance
from .mp_flow import (BUSY, INTERRUPTS, MENUS, RESULTS, SETTLE_EFFECTS, accepted, busy, dismiss_server_error, go,
                      loaded, press, returned, settled)
from .recovery import HARD, Fault

F = frozenset
CAR_PAGES = F({"detail"})   # The only page that proves TouchDrive, the fuel and both balances next to a Start.


@dataclass(frozen=True)
class Played:
    """What a session says about its round. The ledger, not this, decides whether a race is open."""

    result: str                      # round, empty, goal, closed, missing, preview or failed.
    reason: str = ""
    fault: Fault | None = None       # Of a failure, or of what broke after a round whose receipt is complete.
    facts: Mapping[str, Any] = field(default_factory=dict)   # A round names its ``coins_earned`` and their ``source``.
    # Both balances as the session verified them last. Those of a round are income, so they need as much as the engine
    # asks of itself: three equal readings on neighbouring frames.
    after: Balance | None = None


@dataclass(frozen=True)
class Hooks:
    """The moments a session has to report.

    ``launch(send, at=(x, y), before=(blue, coins))`` asks for the start. A session also names the ``car`` that it
    verified, the frame on which that was ``shown``, its ``tickets`` and the ``price``. The tap in ``send`` is only
    called when the engine agrees, and an exception ends the round when it does not. ``entered`` and ``finished``
    are for what was seen, not for what should have happened by now. ``balance`` takes every verified pair, above all
    after a failure, and raises when one of them fell.
    """

    launch: Callable[..., Any]
    entered: Callable[[], Any]
    finished: Callable[[], Any]
    balance: Callable[[Balance], None] = lambda pair: None


class DailyPort(Protocol):
    def play(self, hooks: Hooks) -> Played: ...


@dataclass
class DailyRound:
    port: DailyPort
    result: dict = field(default_factory=dict)    # What the result pages said.


def play(run):
    def launch(send, *, at=None, before=None, **chosen):
        return run.launch(send, at=at, pages=CAR_PAGES, before=before, **chosen)

    played = run.memo.port.play(Hooks(launch, lambda: run.saw(L.ENTERED), lambda: run.saw(L.FINISHED),
                                      run.purse.check))
    run.log("played", result=played.result, reason=played.reason)
    broken = played.fault or Fault.TRANSIENT
    if played.result == "failed" and broken in HARD:
        return Fail(broken, played.reason)         # Coming back to a menu later does not undo any of these.
    if played.after is not None:
        run.purse.check(played.after)              # Raises when it fell, before anything is settled.
    if run.race and run.race.phase != L.RESERVED:
        if played.result != "round":
            # What the result page said is kept. Whether the race is over and what the balance is, the chart finds out.
            run.memo.result.update(played.facts)
            return Go("reconcile")
        run.saw(L.FINISHED)
        run.memo.result.update(played.facts)
        done = settled(run, played.facts.get("coins_earned"), played.after, source=played.facts.get("source", "result"))
        return Fail(played.fault, played.reason) if played.fault in HARD else done   # The round stays in the books.
    if played.result == "round":
        return Fail(Fault.BUG, "round_without_a_start")
    if played.result == "failed":
        return Fail(broken, played.reason)
    return Finish(played.result, dict(played.facts, reason=played.reason))


def watching(run, now):
    """TouchDrive finishes a race without help. Interfering could only lose it."""
    if run.race.phase != L.FINISHED:
        run.saw(L.ENTERED)
    return busy(run, now)


_RESULTS = dict(RESULTS, solo_result=RESULTS["standings"])
_BACK = {p: returned for p in (*MENUS, "menu")}

DAILY = Chart("daily", "ready", {s.name: s for s in (
    # Popups and leftover results are cleared by the shared table before a session sees the screen.
    # Event pages are not in the catalogue, so running out of time here hands over as well.
    State("ready", on=dict(_RESULTS, **{p: go("play") for p in (*MENUS, "menu")}),
          waits=F({"reveal", "race", "matching", "loading"}), exits=F({"play"}), effects=SETTLE_EFFECTS,
          budget=Budget(20, inputs=8), exhausted=Go("play")),
    State("play", run=play, exits=F({"reconcile"}), effects=F({Effect.START_RACE})),
    State("reconcile", on=dict(matching=accepted(), loading=loaded(), race=watching, reveal=go("collect"),
                               **{p: go("collect") for p in _RESULTS}, **_BACK),
          exits=F({"collect"}), budget=Budget(240), exhausted=Fail(Fault.START_UNKNOWN, "no_evidence_of_a_race"),
          poll=1.0, frames=4),
    State("collect", on=dict(_RESULTS, **BUSY, **_BACK), waits=F({"reveal"}),
          frames=1, poll=.20, single_frame_transition=True,
          exits=F({"reconcile"}), effects=SETTLE_EFFECTS, budget=Budget(180, inputs=14), exhausted=Go("reconcile")),
)}, dict(INTERRUPTS, server_error=Interrupt(dismiss_server_error, frames=3)), reconcile="reconcile", taken="conflict")


class DailyJob:
    def __init__(self, name: str, gateway: Gateway, clock, port: DailyPort, *, preview=False,
                 intent=None, journal=lambda event, **fields: None):
        from .mode_plugin import ActionIntent, DEFAULT_REGISTRY

        self.name, self.port = name, port
        if intent is None:
            intent = DEFAULT_REGISTRY.get(name).intent if name in DEFAULT_REGISTRY.keys() else ActionIntent("race_start")
        self.engine = Engine(DAILY, gateway, clock, preview=preview, intent=intent, journal=journal)

    def run(self) -> Outcome:
        return self.engine.run(self.name, DailyRound(self.port))
