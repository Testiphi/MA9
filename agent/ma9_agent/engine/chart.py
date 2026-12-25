"""The state machine: declared states, one loop, and a checker for the graph.

A state maps page names to small decision functions. It lists every state it
can leave to and every effect it can cause, and the engine refuses anything
undeclared. Waiting, retrying, popups, unexpected pages and deadlines belong to
the loop, so a state only contains what is specific to it.

A state can only ask for a start. ``Engine._start`` is the one place that sends
one, for a page handler and for a delegated activity alike. It checks what the
caller itself may do, not where the engine happens to be, and then the permit,
the stop request, the time, the balance and the latest frames.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .evidence import Car, Sighting, Tracker, frozen
from .gateway import PULSE, Dispatch, Effect, Gateway, Stopped, Verdict
from .ledger import UNRESOLVED, Balance, Entry, LedgerError, Permit, Receipt, StartBlocked, StartWithheld
from .purse import Purse, balance_of
from .recovery import SYMPTOMS, Fault, FaultError, game_day, storage_failed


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


class Run:
    """What handlers and activities may use: evidence and requests, never the device or the ledger itself."""

    def __init__(self, engine: "Engine", job: str, memo: Any):
        self._engine, self._ledger = engine, engine.gateway.ledger
        self.job, self.memo, self.clock, self.log = job, memo, engine.clock, engine.journal
        self.permit: Permit | None = None
        self.car: Car | None = None               # The one that the start was asked for.
        self.launched = self._ledger.in_flight    # A run sends at most one start, and none after an open one.
        self.start = self.race.id if self.race else None
        self.day = game_day(engine.clock.wall())  # Whatever is looked up for the start is of this day, or it is too old.
        self.entered = 0.0
        self.watched = 0.0   # Seconds in which every single frame led to the handler that is asked now, without a gap.
        self.idle_until = float("-inf")   # Until when this run knows that its start had not become a race yet.

    @property
    def race(self) -> Entry | None:
        """The start that is not accounted for yet. Read only."""
        return self._ledger.current

    @property
    def purse(self) -> Purse:
        return self._engine.gateway.purse

    @property
    def elapsed(self) -> float:
        """Seconds spent in the current state."""
        return self.clock.monotonic() - self.entered

    @property
    def streak(self) -> int:
        """Consecutive frames that show this very page."""
        return self._engine.gateway.tracker.streak

    @property
    def arrived(self) -> float:
        """When the first of these frames was taken."""
        return self._engine.gateway.tracker.since

    def saw(self, phase: str, **facts) -> None:
        """Record what the game showed about the open start."""
        self._ledger.advance(phase, **facts)

    @property
    def last_race(self) -> Entry | None:
        """The latest race of this job that is accounted for, also one of an earlier process."""
        return self._ledger.last(self.job)

    def remark(self, entry: Entry, **facts) -> None:
        self._ledger.remark(entry, **facts)

    def launch(self, send: Callable[[], Any], *, at: tuple[int, int] | None = None, pages: frozenset[str] = frozenset(),
               car: Car | None = None, shown: Any = None, **facts) -> Dispatch:
        """The start of an activity that owns its Start button. It hands over the tap instead of sending it.

        ``car`` is what the activity verified, ``shown`` the frame on which it did. The engine reads that frame
        itself. An activity that names a car has to name one that can be told from its twins. Nothing that is seen later
        may complete it, so the activity has to choose again. Only when it claims nothing at all, the first frame that
        proves a start names the car.
        """
        if car is not None or shown is not None:
            seen = self._engine.gateway.observer.identify(shown) if shown is not None else None
            read = Car.of(seen.facts) if seen else car
            if seen and seen.page not in pages or car and read.doubt(car) == "another_car":
                raise FaultError(Fault.TRANSIENT, "start_not_proven:chosen_car_not_confirmed")
            car = read.or_else(car) if car else read
            if car.figures is None:
                raise FaultError(Fault.TRANSIENT, "start_not_proven:chosen_car_not_identified")
        result = self._engine._start(self, dict(facts, car=car), self._engine._delegated,
                                     lambda permit: self._engine.gateway.start_at(at, pages, permit, send))
        if not result.dispatched:
            spending = result.verdict is Verdict.VETO and result.reason in self._engine.gateway.SPENDING
            raise FaultError(Fault.SPENDING if spending else Fault.TRANSIENT, f"start_not_proven:{result.reason}")
        return result

    def settle(self, *, coins: int | None, after: Balance | None, marks: tuple = (), source="result") -> Entry:
        """The race is over. Whether it counts is decided by its receipt, not by having come back."""
        return self._ledger.settle(Receipt(self.job, self.purse.session, self.start, coins, after, marks, source))


class Engine:
    STRAY_FRAMES = 3
    COOLDOWN = 1.2       # A pressed page needs time to react before it is judged again.
    BLIND = 20.0         # Seconds without any stable known page, after which the screen counts as unreadable.
    GAP = Tracker.GAP    # Seconds between two frames after which nobody knows what happened in between.

    def __init__(self, chart: Chart, gateway: Gateway, clock, *, preview=False, journal=lambda event, **fields: None):
        self.chart = chart.checked(gateway.observer.catalog.pages)
        self.gateway, self.clock, self.preview, self.journal = gateway, clock, preview, journal
        self._name = chart.start
        self._run: Run | None = None
        self._delegated: frozenset[Effect] = frozenset()   # What the activity that is running now may send by itself.

    def run(self, job: str, memo=None) -> Outcome:
        """One round. Whatever went wrong, the last question is whether somebody else took the account over.

        An activity can meet that dialog as well and call it something else. The client may be restarted for most
        faults, and for an event that is missing, and that would sign in again without any wait.
        """
        outcome = self._round(job, memo)
        if self.chart.taken and (outcome.fault in SYMPTOMS or outcome.result == "missing"):
            try:
                if self.gateway.observer.shows(self.chart.taken):
                    self.journal("account_in_use", instead_of=outcome.result)
                    outcome = Outcome("failed", "account_in_use", outcome.state, Fault.SESSION)
            except Stopped:
                outcome = Outcome("stopped", "stopped", outcome.state)
            except (RuntimeError, OSError) as exc:
                self.journal("no_picture", error=type(exc).__name__)   # Then only a restart can help.
        if outcome.fault is Fault.SESSION:
            self.gateway.purse.reconnect()  # Whoever took the account over may also spend from it.
        return outcome

    def _round(self, job: str, memo) -> Outcome:
        ledger = self.gateway.ledger
        self._interrupted: dict[str, int] = {}
        self._relocated = 0
        self._relocating = False
        self._deadline = self.clock.monotonic() + self.chart.seconds
        self._name = self.chart.start
        run = self._run = Run(self, job, memo)
        if ledger.in_flight:
            open_start = ledger.current
            self._name = self.chart.reconcile or self.chart.start
            if (self.preview or open_start.job != job or open_start.phase == UNRESOLVED or not self.chart.reconcile):
                # Another job, a rehearsal or a guess must not answer for it.
                return self._end(Outcome("failed", f"start_{open_start.id}_of_{open_start.job}_is_{open_start.phase}",
                                         self._name, Fault.START_UNKNOWN))
        try:
            return self._loop(run, self._name)
        except Stopped:
            return self._end(Outcome("stopped", "stopped", self._name))
        except FaultError as exc:
            return self._end(Outcome("failed", exc.reason, self._name, exc.fault))
        except LedgerError as exc:
            return self._end(Outcome("failed", str(exc), self._name, Fault.HOST))
        except StartWithheld as exc:
            return self._withheld(str(exc))
        except StartBlocked as exc:
            fault = (Fault.TRANSIENT if (not ledger.in_flight and str(exc).startswith("not_sent:"))
                     else Fault.START_UNKNOWN)
            return self._end(Outcome("failed", str(exc), self._name, fault))
        except Exception as exc:
            if self.gateway.observer.stopping():  # Services answer a stop request with exceptions of their own.
                return self._end(Outcome("stopped", "stopped", self._name))
            import traceback
            frames = traceback.extract_tb(exc.__traceback__)[-4:]
            where = [f"{f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.lineno}" for f in frames]
            self.journal("exception", error=type(exc).__name__, frames=where)
            return self._end(Outcome("failed", f"{type(exc).__name__}@{where[-1] if where else '?'}",
                                     self._name, Fault.HOST if storage_failed(exc) else Fault.BUG))
        finally:
            self._run = None    # A request that arrives later has no run to belong to.
            try:
                ledger.cancel_unarmed("run_ended")
            except LedgerError:
                pass  # Reopening the ledger cancels an unarmed entry anyway.

    def _end(self, outcome: Outcome) -> Outcome:
        self.journal("end", kind=outcome.kind, result=outcome.result, state=outcome.state,
                     fault=outcome.fault.value if outcome.fault else None)
        return outcome

    def _withheld(self, reason: str) -> Outcome:
        """The run is ending, or whatever is started next has to be looked up again first."""
        return self._end(Outcome("finished", "withheld", self._name, facts=frozen(dict(reason=reason))))

    def _start(self, run: Run, facts: Mapping[str, Any], effects: frozenset[Effect],
               deliver: Callable[[Permit], Dispatch]) -> Dispatch:
        """Send the one start of a run. Whoever asks, everything is checked here and now.

        ``effects`` are those of the caller: of the running activity, or of the state or popup whose handler asked.
        The permit carries the rest to the tap: what every frame has to show, and until when it may be used.
        """
        if self.preview or run is not self._run or Effect.START_RACE not in effects:
            raise ChartError(f"nothing in {self._name} may start a race now")
        if run.launched:
            raise StartBlocked("one run starts at most one race")
        self.gateway.observer.check()
        if self.clock.monotonic() >= self._deadline:
            raise FaultError(Fault.STUCK, "run_deadline")   # Of this run. The campaign goes on, so it must count.
        if not facts.get("before"):
            raise FaultError(Fault.TRANSIENT, "balance_before_start_unknown")
        run.purse.check(facts["before"])
        tickets, price = facts.get("tickets"), facts.get("price")
        if price and (tickets is None or tickets < price):
            raise FaultError(Fault.TRANSIENT, "tickets_missing")
        run.car = facts.get("car")
        if run.permit is None:
            run.permit = self.gateway.ledger.reserve(run.job, session=run.purse.session, **facts)
            run.start = run.permit.entry.id
        run.permit.facts, run.permit.price = dict(facts), price
        run.permit.doubt = lambda seen: self._doubt(run, facts["before"], seen)
        run.permit.expired = lambda: self._expired(run)
        result = deliver(run.permit)
        run.launched = result.dispatched
        if run.launched:
            run.idle_until = self.clock.monotonic()
        return result

    def _expired(self, run: Run) -> str | None:
        """Why this permit is worth nothing any more, whatever the page shows. An event, its track and its reward belong
        to the day on which this run began to look them up."""
        if self.clock.monotonic() >= self._deadline:
            return "run_deadline"
        if run.permit.entry.facts.get("session") != run.purse.session:
            return "another_session"
        return "another_day" if run.day != game_day(self.clock.wall()) else None

    @staticmethod
    def _doubt(run: Run, before: Balance, seen: Sighting) -> str | None:
        """What this frame of a car page leaves unproven. A button and the word on it are not enough."""
        facts, car = seen.facts, Car.of(seen.facts)
        if run.permit.entry.facts.get("session") != run.purse.session:
            return "another_session"
        if facts.get("touchdrive") is not True:
            return "touchdrive_not_on"
        if not all(type(n) is int for n in (car.fuel, car.tank)) or not 0 < car.fuel <= car.tank:
            return "fuel_not_confirmed"
        if balance_of(facts) != tuple(before):
            return "balance_not_confirmed"
        if doubt := car.doubt(run.car or car):
            return doubt
        price, tickets = (run.permit.facts.get(name) or 0 for name in ("price", "tickets"))
        if (facts.get("price") or 0) != price:
            return "another_price"
        if price and (facts.get("tickets") not in (tickets, tickets + 1) or tickets < price):
            return "tickets_not_confirmed"          # One may have come back by itself.
        if facts.get("playable") is not True:
            return PULSE if facts.get("pulse") is True else "start_not_usable"
        run.car = run.car or car
        return None

    def _loop(self, run: Run, name: str) -> Outcome:
        clock, ledger = self.clock, self.gateway.ledger
        previous, visits = None, {}
        while True:
            self._name = name
            state = self.chart.states[name]
            visits[name] = visits.get(name, 0) + 1
            if visits[name] > self.chart.visits:
                return self._end(Outcome("failed", f"circling:{name}", name, Fault.STUCK))
            if not run.launched and (reason := ledger.veto()):
                return self._withheld(reason)
            run.entered = clock.monotonic()
            self.gateway.tracker.reset()
            self.journal("state", name=name, previous=previous)
            decision = self._stay(run, state)
            if isinstance(decision, Go):
                if decision.state not in state.exits and not self._relocating:
                    raise ChartError(f"{name} left through undeclared exit {decision.state}")
                previous, name = name, decision.state
            elif isinstance(decision, Fail):
                if decision.fault is Fault.START_UNKNOWN and ledger.in_flight and run.race.certain:
                    # The game took the start, so only its end is missing. A frozen client looks like this.
                    decision = Fail(Fault.STUCK, "race_never_ended")
                elif decision.fault is Fault.START_UNKNOWN and ledger.in_flight:
                    # The menus were in plain view and showed no race. From here only a person can tell.
                    # Any other failure keeps the entry as it is, so the next run looks again.
                    ledger.advance(UNRESOLVED, reason=decision.reason)
                return self._end(Outcome("failed", decision.reason, name, decision.fault))
            elif isinstance(decision, Finish):
                if ledger.in_flight:
                    raise ChartError(f"{name} finished with an open start")
                return self._end(Outcome("finished", decision.result, name, facts=frozen(decision.facts)))
            else:
                raise ChartError(f"{name} returned {decision!r}")

    def _stay(self, run: Run, state: State):
        """Remain in one state until something decides to leave it."""
        polls = inputs = held = 0
        self._relocating = False
        last_seen, known = None, run.entered
        owner, since, latest = None, 0.0, None
        unknown_frame, frozen_since = None, None
        dismissed_hazard: tuple[tuple, int, int] | None = None
        if state.run is not None:
            self._delegated = state.effects
            try:
                decision = state.run(run)
            finally:
                self._delegated = frozenset()
                self.gateway.foreign_input()
            if isinstance(decision, (Wait, Press)):
                raise ChartError(f"activity {state.name} must leave its state")
            return decision
        while True:
            if self.clock.monotonic() >= self._deadline:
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
            # Distinguish silent client freeze from active loading/transition animations when unknown.
            if now.page is None:
                frame = now.obs.frame
                if not self.gateway.ledger.in_flight and frame is not None and hasattr(frame, "shape"):
                    if unknown_frame is not None and not self.gateway._changed(unknown_frame, frame):
                        if frozen_since is not None and now.obs.at - frozen_since >= self.BLIND:
                            self.journal("frozen", state=state.name, seconds=round(now.obs.at - frozen_since, 1))
                            return Fail(Fault.CLIENT, "screen_frozen")
                    else:
                        unknown_frame, frozen_since = frame, now.obs.at
            else:
                unknown_frame, frozen_since = None, None
            # Post-dismiss disappearance check per hazard popup instance (§8 #1).
            if dismissed_hazard is not None:
                h_key, h_attempts, h_seen = dismissed_hazard
                if now.page is None or now.key != h_key:
                    dismissed_hazard = None
                else:
                    h_seen += 1
                    dismissed_hazard = (h_key, h_attempts, h_seen)
                    if h_seen >= 2 and h_attempts >= 2:
                        return Fail(Fault.SPENDING, f"dismiss_unconfirmed:{now.page}")
            asked = state.on.get(now.page)
            if asked is None or asked is not owner or now.obs.apart(latest):
                since = now.obs.at      # An unknown frame, a popup, another page or a gap. Start counting again.
            owner, latest, run.watched = asked, now.obs, now.obs.at - since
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
            if decision.effect is Effect.START_RACE:
                result = self._start(run, decision.facts, allowed, lambda permit: self.gateway.press(
                    decision.control, Effect.START_RACE, permit))
            else:
                result = self.gateway.press(decision.control, decision.effect)
            if result.verdict is Verdict.VETO:
                self.journal("veto", state=state.name, page=now.page, control=decision.control,
                             reason=result.reason)
                fault = Fault.SPENDING if result.reason in self.gateway.SPENDING else Fault.BUG
                return Fail(fault, f"{now.page}:{result.reason}")
            if result.verdict is Verdict.HOLD:
                held += 1
                if result.reason not in ("unstable", PULSE, "changed_while_reading", "keeps_changing", "gap"):
                    self.journal("hold", state=state.name, page=now.page, reason=result.reason)
                continue
            if interrupt is not None:
                self._interrupted[now.page] = self._interrupted.get(now.page, 0) + 1
                if decision.effect is Effect.DISMISS and now.spec is not None and now.spec.hazard:
                    prev = dismissed_hazard[1] if dismissed_hazard and dismissed_hazard[0] == now.key else 0
                    dismissed_hazard = (now.key, prev + 1, 0)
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
        if self.gateway.ledger.in_flight:
            if self._name == self.chart.reconcile:
                return self.chart.states[self._name].exhausted
            self._relocating = True
            return Go(self.chart.reconcile)
        self._relocated += 1
        if run.launched:
            return Fail(Fault.LOST, f"after_race:{now.page}")
        if self._relocated > self.chart.relocations or self._name == self.chart.start:
            return Fail(Fault.LOST, f"unexpected:{now.page}")
        self.gateway.ledger.cancel_unarmed("relocated")
        run.permit = run.car = None
        self._relocating = True
        return Go(self.chart.start)
