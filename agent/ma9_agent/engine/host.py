"""Connects the engine to a real context on either host. The only module here that knows them.

Existing selection, driving and daily sessions are reused as activities. They
receive the engine's capture and stop checks. The daily sessions press Start
themselves, so their tap is handed to the engine, which decides about it.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import time
from types import MappingProxyType, SimpleNamespace
from typing import Any, Mapping

from ..device_port import ReceiptOverlay, session_roots
from ..mp_control import click, stopping
from ..mp_event_pool import Event
from ..mp_event_screen import LIMITS
from ..mp_stats import parse_top_bar_currencies
from ..selection_runtime import frame_of, ocr_roi, read_ocr_region
from ..viewport import full_frame_roi
from .campaign import Campaign, Plan, SystemClock, game_day
from .closeup import read_places
from .daily_flow import DailyJob, Hooks, Played
from .evidence import Car, Sighting, Vote
from .gateway import Gateway, Observer, Stopped
from .ledger import FINISHED, Balance, LedgerError, StartBlocked, StartLedger
from .mode_plugin import DEFAULT_REGISTRY, ModeRegistry
from .mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
from .purse import Purse
from .recovery import HOUR, Fault, FaultError, ladders, storage_failed
from .session_hooks import _ON_BALANCE, _balance_before, _earned, _hooked, _unsure, _verified_car, classify

_DRIVE_BREAKS = {"pause", "connection_error", "server_error", "conflict"}
_JOURNAL_LIMIT = 8 * 1024 * 1024
SERIES = {event.name.lower(): event for event in Event}


class Journal:
    """One line per event. Facts only, no pixels, names or account data."""

    def __init__(self, path: Path, log=None):
        self.path, self.log = Path(path), log

    def __call__(self, event: str, **fields):
        line = json.dumps(dict(at=round(time.time(), 2), event=event, **fields), ensure_ascii=False, default=str)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > _JOURNAL_LIMIT:
                self.path.replace(self.path.with_suffix(".old.jsonl"))
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
        except OSError:
            pass
        if self.log and event in ("job", "job_end", "recover", "idle", "campaign_end", "relocated", "veto",
                                  "uncredited", "guarded"):
            self.log(line)


class Host:
    """Capture, OCR and taps of one context, with one ledger per installation."""

    def __init__(self, context, root: Path, *, folder: Path | None = None, log=None,
                 registry: ModeRegistry = DEFAULT_REGISTRY, modes: tuple[str, ...] | None = None):
        self.context = context
        self.root, self.data_root = session_roots(context, Path(root))
        self.folder = Path(folder or self.data_root / "debug/engine")
        self.registry = registry
        self.clock = SystemClock(self.stopping)
        self.journal = Journal(self.folder / "journal.jsonl", log)
        self.ledger = StartLedger(self.folder / "starts.jsonl", self.clock.wall)
        self.catalog = registry.catalog_for(modes, root=self.root, read_line=self.read_line, read_part=self.read_part)
        self.shown = None
        self.observer = Observer(self.capture, self.read, self.catalog, self.clock, self.stopping,
                                 parts=lambda *places: read_places(self.read, *places),
                                 roi=self.read_part)
        self.gateway = Gateway(self.observer, self.tap, self.ledger, journal=self.journal)

    def stopping(self) -> bool:
        return stopping(self.context)

    def capture(self, _=None):
        if self.stopping():
            raise Stopped
        self.shown = frame_of(self.context)
        return self.shown

    def read(self, frame) -> list[dict]:
        return ocr_roi(self.context, frame, full_frame_roi(frame))

    def read_area(self, _, frame, roi) -> list[dict]:
        if self.stopping():
            raise Stopped
        return ocr_roi(self.context, frame, roi)

    def read_part(self, frame, roi) -> list[dict]:
        return self.read_area(None, frame, roi)

    def read_line(self, frame, roi) -> list[dict]:
        return read_ocr_region(self.context, frame, roi, only_rec=True)

    def tap(self, x: int, y: int) -> bool:
        return click(self.context, x, y)

    def identify(self, frame) -> Sighting:
        return self.observer.identify(frame)

    def chosen(self, claim: Car, reason: str, facts: Mapping[str, Any]) -> Selection:
        seen = self.identify(self.shown)
        car = Car.of(seen.facts)
        if seen.page != "detail" or car.figures is None or car.doubt(claim) == "another_car":
            return Selection(Choice.UNSURE, "chosen_car_not_confirmed")
        return Selection(Choice.READY, reason, claim.score, facts, car=car.or_else(claim))

    def restart(self) -> bool:
        """Close and reopen the same client. Sends nothing to whatever dialog is open."""
        from .. import game_client

        done, closing = False, []
        may_restart = lambda: not self.ledger.in_flight or self.ledger.current.phase == FINISHED
        if not may_restart():
            return False
        try:
            done = game_client.restart_current(self.context, checkpoint=lambda: None,
                                               confirm=lambda: may_restart() and not closing.append(True))
            if not done and getattr(self.context, "daily_game_port", None) is None:
                done = game_client.wake(self.context).get("status") == "launched"
        finally:
            if done or closing:
                self.gateway.purse.reconnect()
        self.journal("client_restart", done=bool(done))
        if done:
            self.clock.sleep(20)
        return bool(done)


@dataclass
class RaceHost:
    """Driving a multiplayer race. All series share their tracks, their HUD and their result pages."""

    host: Host
    catalog: Any
    statuses: tuple[str, ...] = ("scouted", "verified_live")
    max_race_s: float = 220.0

    def __post_init__(self):
        from ..track_recognizer import TrackRecognizer, load_multiplayer_extra_tracks

        extra = load_multiplayer_extra_tracks(self.host.root / "data/sources/multiplayer_tracks.json")
        self._recognizer = TrackRecognizer(self.catalog, extra_tracks=extra)
        self._overlay = ReceiptOverlay(self.host.context, self.host.clock.sleep)

    def drive(self, entered, *, joining: bool) -> Drive:
        from ..mp_runtime import strategy_decision
        from ..td_hud_reader import TDHudReader, resolve_progress_template_path
        from ..td_race_adapter import run_td_strategy_race
        from ..track_recognizer import recognize_mp_track_before_race

        host, doc = self.host, None
        if not joining:
            track = recognize_mp_track_before_race(host.context, self._recognizer, timeout_s=20.0,
                                                   capture_fn=host.capture, ocr_fn=host.read_area,
                                                   sleep=host.clock.sleep)
            if track.method == "stopped":
                raise Stopped
            doc, decision = strategy_decision(self.catalog, track, True, self.statuses)
            host.journal("track", key=track.canonical_key, decision=decision)
        reader = TDHudReader(resolve_progress_template_path(host.root), detect_icons=True, detect_minimap=True)
        try:
            done = run_td_strategy_race(
                host.context, doc, hud_reader=reader, enable_aerial_guard=True, smart_drive_fallback=True,
                join_in_progress=joining, max_duration_s=self.max_race_s, start_timeout_s=75.0, on_enter=entered,
                verify_settlement=True, capture_fn=host.capture, sleep=host.clock.sleep,
                on_hud_gap=lambda frame: self._overlay.gap(frame, host.capture, self._gap))
        finally:
            self._overlay.restore()
        host.journal("race", status=done.status, reason=done.stop_reason, progress=done.accepted_progress)
        if done.status == "stopped":
            raise Stopped
        return Drive.FINISHED if done.status == "finished_race" else Drive.LOST

    def _gap(self, frame):
        seen = self.host.identify(frame)
        if seen.page == "standings" and seen.facts.get("race_time"):
            return "receipt:time:" + str(seen.facts["race_time"])
        if seen.page in ("rewards", "offer"):
            return "receipt:rewards"
        return seen.page if seen.page in _DRIVE_BREAKS else None


@dataclass
class ClassicHost(RaceHost):
    """The classic series, raced with the player's own cars."""

    strategy: Mapping[str, Any] | None = None

    def __post_init__(self):
        from ..mp_car_policy import build_effective_car_strategy, configure_fuel_policy, load_mp_car_selection_strategy
        from ..mp_car_selection import max_rank_catalog, stock_ranks

        super().__post_init__()
        root = self.host.root
        base = dict(self.strategy) if self.strategy is not None else load_mp_car_selection_strategy(root)
        self._strategy = build_effective_car_strategy(base, car_selection_mode="smart_priority")
        configure_fuel_policy(self._strategy)
        self._strategy.update(_car_slots={}, _slot_layouts={}, _stock_ranks=stock_ranks(root), _observations={})
        self._ranks = max_rank_catalog(root)

    def choose(self, league: str) -> Selection:
        from ..cycle_policy import AVAIL_RECOGNITION_UNCERTAIN, classify_selection_outcome
        from ..models import League
        from ..mp_car_selection import select_mp_car_smart

        host = self.host
        found = select_mp_car_smart(host.context, League.from_label(league), rank_catalog=self._ranks,
                                    selection_strategy=self._strategy, require_verified_fuel=True,
                                    capture_fn=host.capture, ocr_fn=host.read_area, sleep=host.clock.sleep)
        status = str(found.get("status"))
        if status == "stopped":
            raise Stopped
        if status == "selected_ready":
            performance, detail = found.get("performance") or {}, found.get("detail") or {}
            score = performance.get("rating")
            claim = Car(None, score if type(score) is int else None, detail.get("fuel_max"), detail.get("fuel_cur"))
            return host.chosen(claim, status, dict(league=found.get("league"), max_score=performance.get("max_rank")))
        verdict = classify_selection_outcome("classic", "selection_failed:" + status, dict(selection=found))
        empty = verdict is not None and verdict.kind != AVAIL_RECOGNITION_UNCERTAIN
        return Selection(Choice.EMPTY, status) if empty else _unsure(status)


@dataclass
class SeriesHost(RaceHost):
    """Trial and weekend. The existing session reads the introduction, surveys the cars and opens one."""

    event: Event = Event.TRIAL
    allow_weak: bool = True

    def __post_init__(self):
        if type(self.allow_weak) is not bool:
            raise ValueError("allow_weak must be true or false")
        super().__post_init__()

    def choose(self, league: str) -> Selection:
        from ..cycle_policy import AVAIL_RECOGNITION_UNCERTAIN, EMPTY_EVENT_STATUSES, classify_selection_outcome
        from ..gauntlet_guard import Halt
        from ..mp_event_runtime import EventSession

        session, row = EventSession(self.event, self.host.root, allow_weak=self.allow_weak), {}
        session.slot_root = self.host.data_root
        try:
            ready = self._prepare(session, row)
        except Halt as exc:
            reason = str(exc)
            if exc.status == "stopped" or self.host.stopping():
                raise Stopped from exc
            verdict = (classify_selection_outcome(self.event.name.lower(), reason, row)
                       if reason in EMPTY_EVENT_STATUSES else None)
            empty = verdict is not None and verdict.kind != AVAIL_RECOGNITION_UNCERTAIN
            return Selection(Choice.EMPTY, reason) if empty else _unsure(reason)
        if not ready:
            return Selection(Choice.UNSURE, "score_limit_reached")
        car = session.car
        return self.host.chosen(Car(None, car.score, session.listing.capacity, car.fuel), "selected_ready", dict(
            league=session.lobby.label, max_score=car.maximum, cars=row.get("event_candidates")))

    def _prepare(self, session, row) -> bool:
        from ..gauntlet_guard import Halt

        host, balances = self.host, []
        stats = SimpleNamespace(balance_snapshots=balances, observe_lobby=lambda **_: None)
        note = lambda stage, frame, words: balances.append(parse_top_bar_currencies(words, frame=frame))
        try:
            if session.prepare(host.context, row, stats, note, lambda line: None, capture_fn=host.capture,
                               ocr_fn=host.read_area, sleep=host.clock.sleep) is None:
                return False
        except Halt as exc:
            if str(exc) != "event_detail_unverified" or not self._switch_touchdrive_on():
                raise
            session.verify()
        session.before_start()
        return True

    def _switch_touchdrive_on(self) -> bool:
        from ..mp_car_selection import ensure_touchdrive_on_detail
        from ..mp_classic_screen import read_mp_detail_status

        host = self.host
        seen = host.identify(host.capture())
        if seen.page != "detail" or seen.facts["touchdrive"] is not False or seen.risk.level:
            return False
        page = read_mp_detail_status(seen.obs.frame, seen.obs.rows, require_verified_fuel=True)
        return ensure_touchdrive_on_detail(host.context, page, capture_fn=host.capture, ocr_fn=host.read_area,
                                           sleep=host.clock.sleep).touchdrive_on is True


@dataclass
class DailyHost:
    """One round of car loot, a cup or the hunt, played by its existing session."""

    MISSING = "daily_loot_unavailable"

    host: Host
    event: str = "loot"
    options: Mapping[str, Any] = field(default_factory=dict)
    preview: bool = False
    _day: str | None = field(default=None, init=False)
    _stale: bool = field(default=False, init=False)
    _session: Any = field(default=None, init=False)
    _round: Any = field(default=None, init=False)

    def play(self, hooks: Hooks) -> Played:
        folder = self.host.folder / "daily" / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10 ** 9:09d}"
        folder.mkdir(parents=True, exist_ok=True)
        self.host.context.event_start_attempted = False
        play = self._loot if self.event == "loot" else self._event
        self._session, self._round = None, lambda: None
        try:
            self._leave_old_page()
            return play(hooks, folder)
        except (Stopped, FaultError, StartBlocked, LedgerError):
            raise
        except Exception as exc:
            return self._broke_off(hooks, exc)

    def _broke_off(self, hooks: Hooks, exc: Exception) -> Played:
        from ..daily_loot import LootLimitReached
        from ..gauntlet_guard import Halt

        reason = str(exc) or type(exc).__name__
        if (self.host.stopping() or getattr(exc, "status", None) == "stopped"
                or reason.strip().lower() in ("stop", "stopped")):
            raise Stopped from exc
        if isinstance(exc, LootLimitReached):
            return Played("empty", reason)
        if reason == self.MISSING:
            self._stale = True
            return Played("missing", reason)
        if storage_failed(exc):
            fault = Fault.HOST
        elif (kind := getattr(exc, "fault_kind", None)) in {f.value for f in Fault}:
            fault = Fault(kind)
        else:
            fault = classify(reason) if isinstance(exc, (RuntimeError, OSError, Halt)) else Fault.BUG
        if _ON_BALANCE.search(reason):
            fault = self._weigh(hooks, reason, fault)
        if fault is not Fault.WALLET and (done := self._round()):
            self.host.journal("after_the_round", reason=reason[:120], fault=fault.value)
            return replace(done, fault=fault, reason=reason[:120])
        if fault is Fault.BUG:
            raise exc
        session = self._session
        coins = getattr(session, "receipt_coins", None) if getattr(session, "start_sent", False) else None
        return Played("failed", reason[:120], fault, dict(coins_earned=coins) if type(coins) is int else {})

    def _weigh(self, hooks: Hooks, reason: str, fault: Fault) -> Fault:
        session = self._session
        for pair in (_balance_before(session), getattr(getattr(session, "after", None), "balance", None)):
            if pair:
                hooks.balance(pair)
        now = self._steady_balance()
        if now:
            hooks.balance(now)
        if fault is Fault.WALLET and "下降" not in reason and (now or not getattr(session, "start_sent", False)):
            return Fault.TRANSIENT
        return fault

    def _steady_balance(self) -> Balance | None:
        from ..daily_loot import read_balances

        vote = Vote(Purse.STEADY)
        try:
            for _ in range(8):
                seen = self.host.observer.look().obs
                if pair := vote.push(read_balances(seen.frame, seen.rows), seen.at, seen.done, seen.ocr_done):
                    return pair
                self.host.clock.sleep(.35)
        except Stopped:
            raise
        except (RuntimeError, OSError):
            pass
        return None

    def _leave_old_page(self) -> None:
        today = game_day(self.host.clock.wall())
        if self._stale or self._day not in (None, today):
            from ..navigation import recover_navigation

            if not recover_navigation(self.host.context, self.host.root, "main", startup="stop", menu_only=True,
                                      checkpoint=self.host.observer.check):
                raise RuntimeError("main_menu_not_reached")
        self._day, self._stale = today, False

    def _loot(self, hooks, folder) -> Played:
        from .. import daily_loot as loot

        progress = loot.LootRunProgress(1)
        args = SimpleNamespace(**{**dict(mode="select" if self.preview else "race", rounds=1, track="自动识别",
                                         cars=None, car_slot=None, car_order=None, auto_navigate=True, evidence=False,
                                         require_milestones=False, restart_missing=False, run_progress=progress,
                                         start_deadline=None, skip_cooldown=True), **self.options})

        class Session(_hooked(loot.Loot, hooks, self.host.clock)):
            returned = None

            def settle(self, before, *args, **options):
                self.returned = super().settle(before, *args, **options)
                if self.returned:
                    self.payout = self.race_wallet(self.returned)[1] - before[1]
                return self.returned

        session = self._session = Session(self.host.context, self.host.data_root, folder)

        def verified():
            if not progress.settled and not session.returned:
                return None
            return Played("round", facts=dict(_earned(session, session.payout),
                                              race_time=getattr(session, "race_time", None)),
                          after=progress.wallet if progress.settled else session.returned)

        self._round = verified
        session.read()
        loot._prepare_loot(self.host.context, session, args)
        session.stage = "entry"
        session.loop(args)
        if day := getattr(session, "verified_day", None):
            self._day = day
        if self.preview:
            return Played("preview", facts=dict(getattr(args, "loot_selection", None) or {}))
        return self._round() or Played("empty", "no_car_with_fuel", after=progress.wallet)

    def _event(self, hooks, folder) -> Played:
        from .. import daily_events as events

        args = SimpleNamespace(**{**dict(event=self.event, mode="find" if self.preview else "race",
                                         rounds=0 if self.preview else 1, refill=False, evidence=False,
                                         available_only=self.event in ("cups", "hunt") and not self.preview),
                                  **self.options})
        if args.refill:
            raise ValueError("the engine never buys tickets")
        complete = []

        class Session(_hooked(events.DailyEvents, hooks, self.host.clock)):
            def play_event(self):
                going_on = super().play_event()
                complete.append(bool(self.base.goals) and not any(g.pending for g in self.base.goals))
                return going_on

        session = self._session = Session(self.host.context, self.host.data_root, folder, args)
        self._round = lambda: Played("round", facts=dict(
            _earned(session, session.payout), race_time=session.receipt.get("time"),
            tickets_left=session.receipt.get("tickets_left")),
            after=(getattr(session, "after", None) or session.base).balance) if session.receipt else None
        session.play()
        if day := getattr(session, "verified_day", None):
            self._day = day
        if self.preview:
            return Played("preview")
        if done := self._round():
            return done
        everything = len(complete) == (len(events.screen.GRADES) if self.event == "cups" else 1) and all(complete)
        return Played("goal" if everything else "empty", after=session.base.balance if session.base else None)


def build_campaign(host: Host, *, classic: Mapping[str, Any] | None = None, daily: tuple[str, ...] = (),
                   series: Mapping[str, Mapping[str, Any]] = MappingProxyType({}), strategies=None,
                   preview=False, protect_rating=True, **recovery) -> Campaign:
    """Assemble ``Campaign`` plans using registered ``ModePlugin`` schedule policies."""
    shared = dict(preview=preview, journal=host.journal)
    reg = host.registry
    plans = []
    for i, (name, options) in enumerate(series.items()):
        key = f"series.{name}"
        sched = reg.get(key).schedule if key in reg.keys() else None
        port = SeriesHost(host, strategies, event=SERIES[name], **options)
        plans.append(Plan(MultiplayerJob(host.gateway, host.clock, port, Goal(milestone=LIMITS[port.event]),
                                         name=key, series=port.event.value, protect=protect_rating,
                                         **shared),
                          priority=((sched.priority if sched else 10) + i),
                          closed_delay=(sched.closed_delay if sched else 2 * HOUR)))
    for i, event in enumerate(daily):
        key = f"daily.{event}"
        sched = reg.get(key).schedule if key in reg.keys() else None
        plans.append(Plan(DailyJob(key, host.gateway, host.clock, DailyHost(host, event, preview=preview), **shared),
                          priority=((sched.priority if sched else 20) + i),
                          renewed_daily=(sched.renewed_daily if sched else True)))
    if classic is not None:
        options = dict(classic)
        sched = reg.get("classic").schedule if "classic" in reg.keys() else None
        goal = Goal(options.pop("milestone", None), options.pop("rating", None), frozenset(options.pop("leagues", ())))
        port = ClassicHost(host, strategies, **options)
        plans.append(Plan(MultiplayerJob(host.gateway, host.clock, port, goal, protect=protect_rating, **shared),
                          priority=(sched.priority if sched else 50),
                          goal_is_daily=(sched.goal_is_daily if sched else False)))
    store = host.folder / ("preview.json" if preview else "board.json")
    return Campaign(plans, host.ledger, host.clock, store, restart=host.restart, stopping=host.stopping,
                    preview=preview, ladders=ladders(**recovery), journal=host.journal)


_OPTIONS = {"classic", "daily", "series", "hours", "preview", "conflict", "retry_refused", "protect_rating",
            "resolve_start"}


def _selected_mode_keys(options: Mapping[str, Any], daily: tuple[str, ...], series: Mapping[str, Any]) -> tuple[str, ...]:
    keys = [*(f"series.{name}" for name in series), *(f"daily.{event}" for event in daily)]
    if options.get("classic") is not None:
        keys.append("classic")
    return tuple(keys)


def run_campaign(context, root: Path, options: Mapping[str, Any], *, log=None, folder: Path | None = None):
    """The entry point for a host action. Anything unknown is refused, and starting needs a clear ``preview=False``."""
    from ..mp_workflows import _series_catalog

    unknown = set(options) - _OPTIONS
    hours, resolve = options.get("hours", 1.0), options.get("resolve_start")
    protect = options.get("protect_rating", True)
    if unknown or isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 < hours <= 24 * 14:
        raise ValueError(f"invalid engine options: {sorted(unknown) or 'hours'}")
    if type(protect) is not bool or resolve is not None and type(resolve) is not int:
        raise ValueError("invalid engine options: protect_rating or resolve_start")
    recovery = {k: options[k] for k in ("conflict", "retry_refused") if options.get(k) is not None}
    ladders(**recovery)
    daily = tuple(options.get("daily") or ())
    series = {name: dict(chosen or {}) for name, chosen in dict(options.get("series") or {}).items()}
    if (set(daily) - {"loot", "cups", "hunt"} or set(series) - set(SERIES)
            or (options.get("classic") is None and not daily and not series)):
        raise ValueError("invalid engine options: jobs")
    host = Host(context, root, folder=folder, log=log, modes=_selected_mode_keys(options, daily, series))
    if resolve is not None:
        released = host.ledger.release(resolve)
        host.journal("start_released", id=released.id, job=released.job, was=released.facts["was"])
    strategies = _series_catalog(context, host.root)
    campaign = build_campaign(host, classic=options.get("classic"), daily=daily, series=series, strategies=strategies,
                              preview=options.get("preview", True) is not False, protect_rating=protect, **recovery)
    return campaign.run(seconds=hours * HOUR)


__all__ = [
    "ClassicHost",
    "DailyHost",
    "Host",
    "Journal",
    "RaceHost",
    "SERIES",
    "SeriesHost",
    "_earned",
    "_hooked",
    "_unsure",
    "_verified_car",
    "build_campaign",
    "classify",
    "run_campaign",
]
