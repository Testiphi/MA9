"""The state machine execution engine.

Declarative state/graph types live in ``chart_spec.py`` and are re-exported here.
``Engine._start`` is the sole place that dispatches a race start, checking caller
effects, transaction ``ActionIntent``, permit, stop signal, deadline, balance, and latest frames.
"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .chart_spec import (Budget, Chart, ChartError, Decision, Fail, Finish, Go, Handler,
                         Interrupt, Outcome, Press, State as _State, Wait)
from .evidence import Car, Sighting, Tracker, frozen
from .gateway import PULSE, Dispatch, Effect, Gateway, Stopped, Verdict
from .ledger import UNRESOLVED, Balance, Entry, LedgerError, Permit, Receipt, StartBlocked, StartLedger, StartWithheld
from .observer import DimScreenPause, _failure_category
from .purse import Purse, verified_cost
from .recovery import SYMPTOMS, Fault, FaultError, game_day, midnight_wait_seconds, storage_failed
from .solo_finish import SoloFinish


@dataclass(frozen=True)
class State(_State):
    """Local hints change probe order only. All interrupt and risk rules remain global."""
    priority_pages: tuple[str, ...] = ()
    local_interrupts: tuple[str, ...] = ()


class Run:
    """What handlers and activities may use: evidence and requests, never the device or the ledger itself."""

    def __init__(self, engine: "Engine", job: str, memo: Any):
        self._engine, self._ledger = engine, engine.ledger
        self.job, self.memo, self.clock, self.log = job, memo, engine.clock, engine.journal
        self.permit: Permit | None = None
        self.car: Car | None = None               # The one that the start was asked for.
        self.launched = self._ledger.in_flight    # A run sends at most one start, and none after an open one.
        self.input_unconfirmed = False
        self.start = self.race.id if self.race else None
        self.day = game_day(engine.clock.wall())  # Whatever is looked up for the start is of this day, or it is too old.
        self.entered = 0.0
        self.inputs = 0       # Dispatched non-interrupt inputs within the current state visit.
        self.last_input_at: float = float("-inf")
        self.last_press: tuple | None = None
        self.state_visits = 0
        self.watched = 0.0    # Seconds in which every single frame led to the handler that is asked now, without a gap.
        self.idle_until = float("-inf")   # Until when this run knows that its start had not become a race yet.
        self._handoff_sighting: Sighting | None = None

    def carry_sighting(self, seen: Sighting | None) -> None:
        self._handoff_sighting = seen if isinstance(seen, Sighting) else None

    @property
    def race(self) -> Entry | None:
        return self._ledger.current

    @property
    def purse(self) -> Purse:
        return self._engine.gateway.purse

    @property
    def elapsed(self) -> float:
        return self.clock.monotonic() - self.entered

    @property
    def streak(self) -> int:
        return self._engine.gateway.tracker.streak

    @property
    def arrived(self) -> float:
        return self._engine.gateway.tracker.since

    def saw(self, phase: str, **facts) -> None:
        self._ledger.advance(phase, **facts)

    @property
    def last_race(self) -> Entry | None:
        return self._ledger.last(self.job)

    def remark(self, entry: Entry, **facts) -> None:
        self._ledger.remark(entry, **facts)

    def launch(self, send: Callable[[], Any], *, at: tuple[int, int] | None = None, pages: frozenset[str] = frozenset(),
               car: Car | None = None, shown: Any = None, **facts) -> Dispatch:
        """Authorize a delegated activity's Start tap through Gateway and StartLedger."""
        if car is not None or shown is not None:
            seen = self._engine.gateway.observer.identify(shown) if shown is not None else None
            read = Car.of(seen.facts) if seen else car
            if seen and seen.page not in pages or car and read.doubt(car) == "another_car":
                raise FaultError(Fault.TRANSIENT, "start_not_proven:chosen_car_not_confirmed")
            car = read.or_else(car) if car else read
            if car.figures is None and not verified_cost(facts):
                raise FaultError(Fault.TRANSIENT, "start_not_proven:chosen_car_not_identified")
        result = self._engine._start(self, dict(facts, car=car), self._engine._delegated,
                                     lambda permit: self._engine.gateway.start_at(at, pages, permit, send))
        if not result.dispatched:
            spending = result.verdict is Verdict.VETO and result.reason in self._engine.gateway.SPENDING
            raise FaultError(Fault.SPENDING if spending else Fault.TRANSIENT, f"start_not_proven:{result.reason}")
        return result

    def settle(self, *, coins: int | None, after: Balance | None, marks: tuple = (), source="result",
               solo: SoloFinish | None = None) -> Entry:
        """The race is over. Whether it counts is decided by its receipt, not by having come back."""
        return self._ledger.settle(Receipt(self.job, self.purse.session, self.start, coins, after, marks, source,
                                           getattr(self.memo, "passive_awards", None),
                                           getattr(self.memo, "awards_uncertain", False), solo))


def _state_handler(state: State, now: Sighting):
    if now.page in state.on:
        return state.on[now.page]
    # A non-modal plugin page (e.g. daily_gallery covering generic menu) may appear in a shared
    # multi-mode catalog; delegate to its unique covered handler when unambiguous.
    if now.spec is not None and not now.spec.modal and not now.spec.hazard:
        covered = [state.on[p] for p in now.spec.covers if p in state.on]
        if len(covered) == 1:
            from .nav import DEFAULT_NAV_GRAPH  # The navigator itself imports Engine.
            if any(node.is_home_tab and node.page == now.page for node in DEFAULT_NAV_GRAPH.nodes.values()):
                return None  # Unexpected navigation roots need stray-page recovery.
            return covered[0]
    return None


class Engine:
    STRAY_FRAMES = 3
    HAZARD_NO_CONTROL_FRAMES = 3
    COOLDOWN = .24       # Short transition pause. A repeated action still needs new evidence.
    REPEAT_GAP = 1.25
    BLIND = 20.0         # Seconds without any stable known page, after which the screen counts as unreadable.
    GAP = Tracker.GAP    # Seconds between two frames after which nobody knows what happened in between.

    def __init__(self, chart: Chart, gateway: Gateway, clock, *, preview=False, intent: Any = None,
                 midnight_silence: bool = False, journal=lambda event, **fields: None):
        self.chart = chart.checked(gateway.observer.catalog.pages)
        self.gateway, self.clock, self.preview, self.journal = gateway, clock, preview, journal
        self.ledger = StartLedger(None, clock.wall) if preview else gateway.ledger
        self.intent = intent
        self.midnight_silence = midnight_silence
        self.scoped_hits = 0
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
            except DimScreenPause as exc:
                return self._dim_pause(exc)
            except Stopped:
                outcome = Outcome("stopped", "stopped", outcome.state)
            except (RuntimeError, OSError) as exc:
                self.journal("no_picture", error=type(exc).__name__, stage="account_recheck",
                             state=outcome.state, cause=_failure_category(exc))
        if outcome.fault is Fault.SESSION:
            self.gateway.purse.reconnect()  # Whoever took the account over may also spend from it.
        return outcome

    def _round(self, job: str, memo) -> Outcome:
        ledger = self.ledger
        self._interrupted: dict[str, int] = {}
        self.scoped_hits = self._relocated = 0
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
        except DimScreenPause as exc:
            return self._dim_pause(exc)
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
            category = _failure_category(exc)
            if category != "unclassified":
                stage = "viewport" if category == "geometry_changed" else "capture"
                self.journal("stage_result", stage=stage, state=self._name, cause=category, confirmed=False)
            import traceback
            frames = traceback.extract_tb(exc.__traceback__)[-4:]
            where = [f"{f.filename.replace(chr(92), '/').rsplit('/', 1)[-1]}:{f.lineno}" for f in frames]
            self.journal("exception", error=type(exc).__name__, frames=where, state=self._name,
                         stage="run", cause=_failure_category(exc))
            return self._end(Outcome("failed", f"{type(exc).__name__}@{where[-1] if where else '?'}",
                                     self._name, Fault.HOST if storage_failed(exc) else Fault.BUG))
        finally:
            self._run = None    # A request that arrives later has no run to belong to.
            try:
                ledger.cancel_unarmed("run_ended")
            except LedgerError:
                pass  # Reopening the ledger cancels an unarmed entry anyway.

    def _dim_pause(self, exc: DimScreenPause) -> Outcome:
        self.journal("input_suspended", reason="dim_screen", message=exc.reason)
        return self._end(Outcome("failed", exc.reason, self._name, exc.fault))

    def _end(self, outcome: Outcome) -> Outcome:
        obs = self.gateway.observer
        self.journal("end", kind=outcome.kind, result=outcome.result, state=outcome.state, scoped_hits=self.scoped_hits,
                     fault=outcome.fault.value if outcome.fault else None,
                     ocr_calls=getattr(obs, "ocr_calls", 0), ocr_skips=getattr(obs, "ocr_skips", 0))
        return outcome

    def _withheld(self, reason: str) -> Outcome:
        """The run is ending, or whatever is started next has to be looked up again first."""
        return self._end(Outcome("finished", "withheld", self._name, facts=frozen(dict(reason=reason))))

    def _start(self, run: Run, facts: Mapping[str, Any], effects: frozenset[Effect],
               deliver: Callable[[Permit], Dispatch]) -> Dispatch:
        """Send the single start of a run after verifying caller effects, balance, and permit."""
        if self.preview or run is not self._run or Effect.START_RACE not in effects:
            raise ChartError(f"nothing in {self._name} may start a race now")
        if run.launched:
            raise StartBlocked("one run starts at most one race")
        self.gateway.observer.check()
        if self.clock.monotonic() >= self._deadline:
            raise FaultError(Fault.STUCK, "run_deadline")   # Of this run. The campaign goes on, so it must count.
        if self.intent is not None and (violation := self.intent.validate_facts(facts)):
            fault = Fault.SPENDING if violation in ("unexpected_ticket_cost", "unexpected_debit_amount") else Fault.TRANSIENT
            raise FaultError(fault, violation)
        before = facts.get("before")
        if not verified_cost(facts) and (not before or None in before):
            raise FaultError(Fault.TRANSIENT, "balance_before_start_unknown")
        run.purse.check(before)
        price = facts.get("price")
        if price and not verified_cost(facts):
            raise FaultError(Fault.TRANSIENT, "tickets_missing")
        run.car = facts.get("car")
        if run.permit is None:
            run.permit = self.gateway.ledger.reserve(run.job, session=run.purse.session, **facts)
            run.start = run.permit.entry.id
        run.permit.facts, run.permit.price = dict(facts), price
        run.permit.doubt = lambda seen: self._doubt(run, before, seen)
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
    def _doubt(run: Run, before: Balance | None, seen: Sighting) -> str | None:
        """What this frame of a car page leaves unproven. A button and the word on it are not enough."""
        facts, car = seen.facts, Car.of(seen.facts)
        if run.permit.entry.facts.get("session") != run.purse.session:
            return "another_session"
        if facts.get("touchdrive") is not True:
            return "touchdrive_not_on"
        free = run.permit.facts.get("zero_ticket_verified") is True
        if (type(car.fuel) is not int or car.fuel <= 0 or
                (not free and car.tank is not None and (type(car.tank) is not int or car.fuel > car.tank))):
            return "fuel_not_confirmed"
        if not free and (doubt := car.doubt(run.car or car)):
            return doubt
        price, tickets = (run.permit.facts.get(name) or 0 for name in ("price", "tickets"))
        if (type(price) is not int or price not in (0, 1, 2) or (facts.get("price") or 0) != price
                or (facts.get("price") is not None and type(facts["price"]) is not int)):
            return "another_price"
        if free and (price or facts.get("zero_ticket_verified") is not True):
            return "zero_ticket_unconfirmed"
        if price and run.permit.facts.get("ticket_button_verified") is True:
            if type(facts.get("price")) is not int:
                return "ticket_button_unconfirmed"
        elif price and (facts.get("tickets") not in (tickets, tickets + 1) or tickets < price):
            return "tickets_not_confirmed"
        if facts.get("playable") is not True:
            return PULSE if facts.get("pulse") is True else "start_not_usable"
        run.car = run.car or car
        return None

    def _loop(self, run: Run, name: str) -> Outcome:
        clock, ledger = self.clock, self.ledger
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
            run.inputs = 0
            self._hazard_no_control = 0
            run.last_input_at = float("-inf")
            run.state_visits += 1
            carried = self._can_preserve_handoff(run)
            run._handoff_sighting = None
            self.gateway.tracker.reset()
            if carried is not None:
                self.gateway.tracker.push(carried)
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
                return self._end(Outcome("failed", decision.reason, name, decision.fault))
            elif isinstance(decision, Finish):
                if ledger.in_flight:
                    raise ChartError(f"{name} finished with an open start")
                return self._end(Outcome("finished", decision.result, name, facts=frozen(decision.facts)))
            else:
                raise ChartError(f"{name} returned {decision!r}")

    def _can_preserve_handoff(self, run: Run) -> Sighting | None:
        """Only the last independent observation after all delegated input can seed a visit."""
        carried = run._handoff_sighting
        if (isinstance(carried, Sighting) and carried.complete and not carried.obs.ocr_reused
                and carried.obs.reused_from is None and not carried.read.provisional
                and carried.obs.seq > 0 and carried.obs.seq == self.gateway.observer.seq
                and self.gateway.tracker.last is carried):
            return carried
        return None

    def _run_delegated(self, run: Run, state: State):
        self._delegated = state.effects
        try:
            decision = state.run(run)
        finally:
            self._delegated = frozenset()
            if self._can_preserve_handoff(run) is None:
                run._handoff_sighting = None
                self.gateway.foreign_input()
        if isinstance(decision, (Wait, Press)):
            raise ChartError(f"activity {state.name} must leave its state")
        return decision

    def _track_unknown_freeze(self, state: State, now: Sighting, unknown_frame, frozen_since):
        """Distinguish silent client freeze from active loading/transition animations when unknown."""
        if now.page is not None:
            return None, None, None
        frame = now.obs.frame
        if not self.ledger.in_flight and frame is not None and hasattr(frame, "shape"):
            if unknown_frame is not None and not self.gateway._changed(unknown_frame, frame):
                if frozen_since is not None and now.obs.at - frozen_since >= self.BLIND:
                    self.journal("frozen", state=state.name, seconds=round(now.obs.at - frozen_since, 1))
                    return unknown_frame, frozen_since, Fail(Fault.CLIENT, "screen_frozen")
            else:
                unknown_frame, frozen_since = frame, now.obs.at
        return unknown_frame, frozen_since, None

    @staticmethod
    def _track_dismissed_hazard(now: Sighting, dismissed_hazard):
        """Post-dismiss disappearance check per hazard popup instance (§8 #1)."""
        if dismissed_hazard is None:
            return None, None
        h_key, h_attempts, h_seen = dismissed_hazard
        if now.page is None or now.key != h_key:
            return None, None
        h_seen += 1
        updated = (h_key, h_attempts, h_seen)
        if h_seen >= 2 and h_attempts >= 2:
            return updated, Fail(Fault.SPENDING, f"dismiss_unconfirmed:{now.page}")
        return updated, None

    def _dispatch_press(self, run: Run, state: State, now: Sighting, decision: Press, allowed: frozenset[Effect],
                        interrupt: Interrupt | None, inputs: int, held: int, dismissed_hazard):
        """Deliver one verified ``Press`` through ``Gateway`` (or ``_start``) and update counters."""
        key = now.key, decision.control, decision.effect
        if (run.last_press and run.last_press[0] == key
                and now.obs.at - run.last_press[1] < self.REPEAT_GAP):
            return None, inputs, held, dismissed_hazard
        if decision.effect is Effect.START_RACE:
            result = self._start(run, decision.facts, allowed, lambda permit: self.gateway.press(
                decision.control, Effect.START_RACE, permit))
        else:
            result = self.gateway.press(decision.control, decision.effect)
        if result.verdict is Verdict.VETO:
            self.journal("veto", state=state.name, page=now.page, control=decision.control, reason=result.reason)
            fault = Fault.SPENDING if result.reason in self.gateway.SPENDING else Fault.BUG
            return Fail(fault, f"{now.page}:{result.reason}"), inputs, held, dismissed_hazard
        if result.verdict is Verdict.HOLD:
            held += 1
            if result.reason not in ("unstable", PULSE, "changed_while_reading", "keeps_changing", "gap"):
                self.journal("hold", state=state.name, page=now.page, reason=result.reason)
            if now.spec is not None and now.spec.hazard and result.reason.startswith("no_control"):
                self._hazard_no_control += 1
                if self._hazard_no_control >= self.HAZARD_NO_CONTROL_FRAMES:
                    return Fail(Fault.SPENDING, f"{now.page}:{result.reason}"), inputs, held, dismissed_hazard
            else:
                self._hazard_no_control = 0
            return None, inputs, held, dismissed_hazard
        self._hazard_no_control = 0
        run.last_press = key, self.clock.monotonic()
        if result.verdict is Verdict.UNSURE and run.race is not None:
            run.input_unconfirmed = True
        if decision.on_dispatch is not None and result.checked_facts is not None:
            decision.on_dispatch(result.checked_facts, result.verdict is Verdict.SENT)
        if getattr(run, "_goal_reached", None) and not self.ledger.in_flight:
            return Finish("goal", {"reason": run._goal_reached}), inputs, held, dismissed_hazard
        if interrupt is not None:
            self._interrupted[now.page] = self._interrupted.get(now.page, 0) + 1
            if decision.effect is Effect.DISMISS and now.spec is not None and now.spec.hazard:
                prev = dismissed_hazard[1] if dismissed_hazard and dismissed_hazard[0] == now.key else 0
                dismissed_hazard = (now.key, prev + 1, 0)
        else:
            inputs += 1
            run.inputs = inputs
            run.last_input_at = self.clock.monotonic()
        if decision.then:
            if interrupt is not None:
                self._check_exit(now.page, interrupt, Go(decision.then))
            return Go(decision.then), inputs, held, dismissed_hazard
        if interrupt is None:
            self._set_probes((*self._scope, *state.next_probes.get(now.page, state.probe_pages)))
        delay = .50 if decision.effect is Effect.BACK else 1.2
        self.clock.sleep(self.COOLDOWN if decision.effect in (Effect.OPEN, Effect.CONTINUE, Effect.DISMISS) else delay)
        return None, inputs, held, dismissed_hazard

    def _wait_midnight_refresh(self, run: Run, state: State) -> Decision | None:
        """Only a live unattended loop opts into the Beijing 23:58..00:02 pause."""
        if not self.midnight_silence or self.preview or self.ledger.in_flight or run.launched:
            return None
        wait = midnight_wait_seconds(self.clock.wall())
        if wait <= 0.0:
            return None
        self.journal("midnight_wait", state=state.name, seconds=round(wait, 1))
        began = self.clock.monotonic()
        while (left := midnight_wait_seconds(self.clock.wall())) > 0.0:
            self.gateway.observer.check()
            self.clock.sleep(min(left, 1.0))
        waited = max(0.0, self.clock.monotonic() - began)
        self._deadline += waited
        run.entered += waited
        run.day = game_day(self.clock.wall())
        self.gateway.foreign_input()
        self.ledger.cancel_unarmed("midnight_refresh")
        run.permit = run.car = None
        if state.name != self.chart.start:
            self._relocating = True
            return Go(self.chart.start)
        return Wait("midnight_resumed")

    def _set_probes(self, pages: tuple[str, ...]) -> None:
        if hasattr(self.gateway.observer, "set_probe_pages"):
            self.gateway.observer.set_probe_pages(tuple(dict.fromkeys(pages)))

    def _stay(self, run: Run, state: State):
        """Remain in one state until something decides to leave it."""
        self._relocating = False
        self._scope = getattr(state, "local_interrupts", ()) + getattr(state, "priority_pages", ())
        prioritize = getattr(self.gateway.observer, "prioritize", None)
        self._set_probes((*self._scope, *state.probe_pages))
        try:
            with prioritize(self._scope) if self._scope and prioritize else nullcontext():
                if state.run is not None:
                    return self._run_delegated(run, state)
                return self._poll(run, state)
        finally:
            self._scope = ()
            self._set_probes(())

    def _poll(self, run: Run, state: State):
        polls = inputs = held = 0
        last_seen, known = None, run.entered
        owner, since, latest = None, 0.0, None
        unknown_frame = frozen_since = dismissed_hazard = None
        while True:
            if self.midnight_silence and (mid := self._wait_midnight_refresh(run, state)) is not None:
                if isinstance(mid, Go):
                    return mid
                known = self.clock.monotonic()
                unknown_frame = frozen_since = None
                continue
            if self.clock.monotonic() >= self._deadline:
                return Fail(Fault.STUCK, "run_deadline")  # An open start is reconciled by the next run.
            if polls >= state.budget.polls or run.elapsed >= state.budget.seconds:
                self.journal("exhausted", state=state.name, polls=polls, inputs=inputs, held=held)
                blind = self.clock.monotonic() - known > min(self.BLIND, state.budget.seconds / 2)
                return Fail(Fault.CLIENT, "screen_unreadable") if (blind and isinstance(state.exhausted, Fail)) else state.exhausted
            if polls:
                self.clock.sleep(state.poll)
            polls += 1
            now = self.gateway.look(force_ocr=Effect.START_RACE in state.effects)
            if now.page in self._scope:
                self.scoped_hits += 1
            streak = self.gateway.tracker.streak
            if streak <= 1:  # Tracker restarts on a new page, an unknown frame or a capture gap.
                self._hazard_no_control = 0
            if (now.page, now.note) != last_seen:
                if last_seen and now.page != last_seen[0]:
                    owner = None  # A shared handler cannot carry its watched time across pages.
                last_seen = now.page, now.note
                self.journal("page", page=now.page, note=now.note, risk=now.risk.level.name, words=list(now.risk.words))
            if now.page is not None and streak >= 2:
                known = self.clock.monotonic()
            unknown_frame, frozen_since, freeze_fail = self._track_unknown_freeze(state, now, unknown_frame, frozen_since)
            if freeze_fail is not None:
                return freeze_fail
            dismissed_hazard, hazard_fail = self._track_dismissed_hazard(now, dismissed_hazard)
            if hazard_fail is not None:
                return hazard_fail
            asked = _state_handler(state, now)
            if asked is None or asked is not owner or now.obs.apart(latest):
                since = now.obs.at      # An unknown frame, a popup, another page or a gap. Start counting again.
            owner, latest, run.watched = asked, now.obs, now.obs.at - since
            if now.page is None or now.page in state.waits:
                continue
            interrupt = None if asked is not None else self.chart.interrupts.get(now.page)
            if asked is not None:
                handler, allowed, frames = asked, state.effects, state.frames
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
                self._hazard_no_control = 0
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
            outcome, inputs, held, dismissed_hazard = self._dispatch_press(
                run, state, now, decision, allowed, interrupt, inputs, held, dismissed_hazard)
            if outcome is not None:
                return outcome

    def _check_exit(self, page: str, interrupt: Interrupt, decision: Go):
        if decision.state not in interrupt.exits:
            raise ChartError(f"{page} left through undeclared exit {decision.state}")
        self._relocating = True

    def _relocate(self, run: Run, now: Sighting):
        """A known page this state did not expect. Start over from where the game actually is."""
        self.journal("relocated", state=self._name, page=now.page)
        if self.ledger.in_flight:
            if self._name == self.chart.reconcile:
                return self.chart.states[self._name].exhausted
            self._relocating = True
            return Go(self.chart.reconcile)
        self._relocated += 1
        if run.launched:
            return Fail(Fault.LOST, f"after_race:{now.page}")
        if self._relocated > self.chart.relocations or self._name == self.chart.start:
            return Fail(Fault.LOST, f"unexpected:{now.page}")
        self.ledger.cancel_unarmed("relocated")
        run.permit = run.car = None
        self._relocating = True
        return Go(self.chart.start)


__all__ = [
    "Budget", "Chart", "ChartError", "Decision", "Effect", "Engine", "Fail", "Finish",
    "Go", "Handler", "Interrupt", "Outcome", "Press", "Run", "State", "Wait",
]
