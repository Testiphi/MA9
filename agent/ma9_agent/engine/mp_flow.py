"""One round of a multiplayer series, as a chart. Classic, trial and weekend share it.

    approach -> lobby -> choose -> launch -> matching -> drive -> settle
                                      |          |         |        |
                                      |       refused      +--------+-> reconcile
                                      +-> reconcile

``reconcile`` is where a round ends up when nobody knows whether a race is
running, including the first moment of a new process. It only watches.

The series differ in their hub card, their introduction and in how a car is
chosen. The first two are pages, the last one is the port of the job.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol

from . import ledger as L
from .chart import Budget, Chart, Engine, Fail, Finish, Go, Interrupt, Outcome, Press, State, Wait
from .evidence import Vote
from .gateway import Effect, Gateway
from .mp_pages import CLASSIC
from .recovery import Fault

F = frozenset


class Choice(str, Enum):
    READY = "ready"      # The detail page of a suitable car is open.
    EMPTY = "empty"      # No suitable car has fuel. Waiting is the only free remedy.
    UNSURE = "unsure"    # The list could not be read to the end.


class Drive(str, Enum):
    FINISHED = "finished"
    LOST = "lost"        # The driver gave up. The race may still be running.


@dataclass(frozen=True)
class Selection:
    choice: Choice
    reason: str = ""
    score: int | None = None
    facts: Mapping[str, Any] = field(default_factory=dict)


class MultiplayerPort(Protocol):
    """The two activities that stay outside the chart. Neither may press Start."""

    def choose(self, league: str) -> Selection: ...

    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive: ...


@dataclass(frozen=True)
class Goal:
    """Any reached target ends the job. Without a target it runs until stopped."""

    milestone: int | None = None
    rating: int | None = None
    leagues: frozenset[str] = F()

    def reached(self, facts: Mapping) -> bool:
        return bool((self.milestone is not None and (facts.get("milestone") or 0) >= self.milestone)
                    or (self.rating is not None and (facts.get("rating") or 0) >= self.rating)
                    or facts.get("league") in self.leagues)

    def readable(self, facts: Mapping) -> bool:
        return ((self.milestone is None or facts.get("milestone") is not None)
                and (self.rating is None or facts.get("rating") is not None))


class Wallet:
    """Blue tokens may only rise. A drop counts once three readings in a row agree on it."""

    def __init__(self):
        self.best: int | None = None
        self._vote = Vote(3)

    def dropped(self, facts: Mapping) -> bool:
        value = self._vote.push(facts.get("blue_tokens"))
        if value is None:
            return False
        if self.best is not None and value < self.best:
            return True
        self.best = value
        return False


@dataclass
class Round:
    """The explicit working memory of one round. Everything durable is in the ledger."""

    port: MultiplayerPort
    goal: Goal
    wallet: Wallet
    series: str = CLASSIC       # The name of its hub card, which its introduction repeats.
    preview: bool = False
    shut: Vote = field(default_factory=lambda: Vote(3))
    lobby: dict = field(default_factory=dict)
    selection: Selection | None = None
    result: dict = field(default_factory=dict)


# ---- Handlers. -------------------------------------------------------------------------------

def press(control: str, effect: Effect):
    return lambda run, now: Press(control, effect)


def go(state: str):
    return lambda run, now: Go(state)


def wait(run, now):
    return Wait()


def at_hub(run, now):
    memo = run.memo
    if memo.shut.push(memo.series in now.facts["closed"] or None):
        return Finish("closed")
    return Press(memo.series, Effect.OPEN)  # Held as long as the card is not legible.


def at_introduction(run, now):
    return Go("lobby") if now.facts["series"] == run.memo.series else Press("返回", Effect.BACK)


def at_lobby(run, now):
    memo, facts = run.memo, now.facts
    if facts["series"] != memo.series:
        return Fail(Fault.LOST, "another_series")
    if memo.wallet.dropped(facts):
        return Fail(Fault.WALLET, "blue_tokens_dropped")
    if not facts["league"] or not memo.goal.readable(facts):
        return Wait("league_or_goal_unreadable")
    memo.lobby = dict(facts)
    if memo.goal.reached(facts):
        return Finish("goal", facts)
    # The session of a rotating series compares its introduction with the car list, so it opens the list itself.
    return Press("选车", Effect.OPEN) if now.page == "lobby" else Go("choose")


def choose(run):
    picked = run.memo.selection = run.memo.port.choose(run.memo.lobby["league"])
    run.log("choice", choice=picked.choice.value, reason=picked.reason, score=picked.score)
    if picked.choice is Choice.READY:
        return Go("launch")
    if picked.choice is Choice.EMPTY:
        return Finish("empty", dict(reason=picked.reason))
    return Fail(Fault.TRANSIENT, "choice:" + picked.reason)


def at_detail(run, now):
    """The car page proves the start by itself. Nothing was pressed since the car was chosen."""
    memo, facts = run.memo, now.facts
    if memo.wallet.dropped(facts):
        return Fail(Fault.WALLET, "blue_tokens_dropped")
    if facts["touchdrive"] is not True or facts["fuel"] == 0:
        return Fail(Fault.TRANSIENT, "car_not_ready")
    if None not in (facts["score"], memo.selection.score) and facts["score"] != memo.selection.score:
        return Fail(Fault.TRANSIENT, "another_car")
    if not facts["playable"]:
        return Wait("start_not_lit")
    if memo.preview:
        return Finish("preview", facts)
    if run.permit is None:
        run.reserve(league=memo.lobby.get("league"), rating=memo.lobby.get("rating"), score=memo.selection.score)
    return Press("发车", Effect.START_RACE, then="matching")


def accepted(then: str | None = None):
    """The game answers a start with these pages. A crash later on no longer makes it doubtful."""
    def handle(run, now):
        entry = run.ledger.current
        if entry and entry.phase in (L.ARMED, L.PRESSED):
            run.ledger.advance(L.ACCEPTED)
        return Go(then) if then else Wait("race_accepted")
    return handle


def refused(run, now):
    """The server said there is no match. This is the only way a start is not counted."""
    entry = run.ledger.current
    if not now.facts["code"]:
        return Wait("unreadable_refusal")
    if entry and entry.phase in (L.ARMED, L.PRESSED, L.ACCEPTED):
        run.ledger.advance(L.REJECTED, code=now.facts["code"])
        return Go("refused")
    return Press("X", Effect.DISMISS)


def drive(run):
    # Without its own fresh start this run meets a race that is already under way.
    joining = run.permit is None or run.ledger.current.phase == L.ENTERED
    outcome = run.memo.port.drive(lambda: run.ledger.advance(L.ENTERED), joining=joining)
    run.log("drive", outcome=outcome.value, joining=joining)
    return Go("settle" if outcome is Drive.FINISHED else "reconcile")


def seen_result(run) -> dict:
    return {k: v for k, v in run.memo.result.items() if k in ("finish_rank", "coins_earned", "race_time")}


def result(control: str, effect: Effect):
    """A result page can only belong to the open start, because no second one can exist."""
    def handle(run, now):
        run.memo.result.update(now.facts)
        if run.ledger.in_flight:
            run.ledger.advance(L.FINISHED)
        return Press(control, effect)
    return handle


def returned(run, now):
    """Back in the menus. Settles a start the game certainly took, and nothing else."""
    entry = run.ledger.current
    if entry is None:
        return Finish("round", dict(run.memo.result, confirmed=bool(run.memo.result)))
    if not entry.certain:
        return Wait("no_evidence_of_a_race")
    confirmed = entry.phase == L.FINISHED
    run.ledger.advance(L.SETTLED, confirmed=confirmed, **seen_result(run))
    return Finish("round", dict(entry.facts, confirmed=confirmed))


RESULTS = dict(standings=result("继续", Effect.CONTINUE), rewards=result("继续", Effect.CONTINUE),
               offer=result("错失机会", Effect.DISMISS), receipt=press("继续", Effect.CONTINUE),
               promotion=press("领取", Effect.CONTINUE))
MENUS = ("home", "hub", "lobby", "series", "garage", "detail")
SETTLE_EFFECTS = F({Effect.CONTINUE, Effect.DISMISS})

STATES = {s.name: s for s in (
    State("approach", on=dict(RESULTS, home=press("多人", Effect.OPEN), hub=at_hub, lobby=at_introduction,
                              series=at_introduction, garage=press("返回", Effect.BACK), detail=press("返回", Effect.BACK),
                              menu=press("返回", Effect.BACK)),
          waits=F({"reveal", "matching", "loading", "race"}), exits=F({"lobby"}),
          effects=F({Effect.OPEN, Effect.BACK}) | SETTLE_EFFECTS, budget=Budget(150, inputs=20)),
    State("lobby", on=dict(lobby=at_lobby, series=at_lobby, garage=go("choose")), exits=F({"choose"}),
          effects=F({Effect.OPEN}), budget=Budget(40, inputs=3),
          exhausted=Fail(Fault.TRANSIENT, "lobby_unreadable")),
    State("choose", run=choose, exits=F({"launch"})),
    State("launch", on=dict(detail=at_detail), exits=F({"matching"}), effects=F({Effect.START_RACE}),
          budget=Budget(25, inputs=1), exhausted=Fail(Fault.TRANSIENT, "start_not_ready")),
    State("matching", on=dict(matching=accepted(), loading=accepted("drive"), race=accepted("drive"),
                              server_error=refused),
          waits=F({"menu", *MENUS}), exits=F({"drive", "refused", "reconcile"}),
          budget=Budget(150), exhausted=Go("reconcile"), poll=.25),
    State("refused", on=dict(server_error=press("X", Effect.DISMISS),
                             **{p: lambda run, now: Fail(Fault.NETWORK, "match_refused") for p in (*MENUS, "menu")}),
          effects=F({Effect.DISMISS}), budget=Budget(30), exhausted=Fail(Fault.NETWORK, "match_refused")),
    State("drive", run=drive, exits=F({"settle", "reconcile"})),
    State("settle", on=dict(RESULTS, **{p: returned for p in MENUS}),
          waits=F({"reveal", "race", "matching", "loading"}), exits=F({"reconcile"}), effects=SETTLE_EFFECTS,
          budget=Budget(240, inputs=16), exhausted=Go("reconcile")),
    State("reconcile", on=dict(matching=accepted("matching"), loading=accepted("drive"), race=accepted("drive"),
                               reveal=go("settle"),
                               **{p: go("settle") for p in RESULTS}, **{p: returned for p in MENUS}),
          waits=F({"menu"}), exits=F({"matching", "drive", "settle"}), budget=Budget(45),
          exhausted=Fail(Fault.START_UNKNOWN, "no_evidence_of_a_race"), frames=4),
)}

INTERRUPTS = dict(
    notice=Interrupt(press("关闭", Effect.DISMISS), limit=6),
    purchase=Interrupt(press("X", Effect.DISMISS)),
    league_change=Interrupt(press("确定", Effect.DISMISS)),
    connection_error=Interrupt(press("重试", Effect.DISMISS), limit=6),
    server_error=Interrupt(refused, exits=F({"refused"}), frames=3),
    pause=Interrupt(press("继续比赛", Effect.DISMISS)),
    conflict=Interrupt(lambda run, now: Fail(Fault.SESSION, "account_in_use"), effects=F()),
)

MULTIPLAYER = Chart("multiplayer", "approach", STATES, INTERRUPTS, reconcile="reconcile")


class MultiplayerJob:
    """Builds a fresh round for the campaign. Only the wallet baseline outlives a round."""

    def __init__(self, gateway: Gateway, clock, port: MultiplayerPort, goal: Goal = Goal(), *, name="classic",
                 series=CLASSIC, preview=False, journal=lambda event, **fields: None):
        self.name, self.port, self.goal, self.series, self.preview = name, port, goal, series, preview
        self.wallet = Wallet()
        self.engine = Engine(MULTIPLAYER, gateway, clock, journal=journal)

    def run(self) -> Outcome:
        return self.engine.run(self.name, Round(self.port, self.goal, self.wallet, self.series, self.preview))
