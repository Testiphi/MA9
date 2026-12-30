"""Connect the engine to desktop and Android contexts."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import time
from types import MappingProxyType, SimpleNamespace
from typing import Any, Mapping

from ..device_port import ReceiptOverlay, capture_page, session_roots
from ..game_client import local_android
from ..mp_control import click, stopping
from ..mp_event_pool import Event
from ..mp_event_screen import LIMITS
from ..mp_stats import parse_top_bar_currencies
from ..selection_runtime import frame_of, ocr_roi, read_ocr_region
from ..viewport import full_frame_roi
from .campaign import Campaign, Plan, SystemClock, game_day
from .classic_selection import (advance_classic_fuel, build_classic_strategy_and_ranks, choose_classic_car,
                                switch_detail_touchdrive_on)
from .daily_flow import DailyJob, Hooks, Played
from .evidence import Car, Observation, Risk, Sighting, Vote
from .gateway import Gateway, Observer, Stopped
from .input_guard import InputChannelGuard, make_host_clock
from .ledger import ARMED, FINISHED, Balance, LedgerError, StartBlocked, StartLedger
from .loot_flow import LootJob
from .loot_host import LootHost
from .mode_plugin import DEFAULT_REGISTRY, ModeRegistry
from .mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
from .page_rois import provider_for_modes, read_roi_batch
from .purse import Purse
from .telemetry_channel import Trace
from .recovery import HOUR, Fault, FaultError, ladders, storage_failed
from .session_hooks import _ON_BALANCE, _balance_before, _earned, _hooked, _unsure, _verified_car, classify

_DRIVE_BREAKS = {"pause", "connection_error", "server_error", "conflict"}
_JOURNAL_LIMIT = 8 * 1024 * 1024
SERIES = {event.name.lower(): event for event in Event}


class Journal:
    """One line per event. Facts only, no pixels, names or account data."""

    def __init__(self, path: Path, log=None):
        self.path, self.log = Path(path), log
        self.trace = Trace()

    def __call__(self, event: str, **fields):
        self.trace.note(event, fields)
        line = json.dumps(dict(at=round(time.time(), 2), event=event, **fields), ensure_ascii=False, default=str)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > _JOURNAL_LIMIT:
                self.path.replace(self.path.with_suffix(".old.jsonl"))
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")
        except OSError:
            pass
        if self.log and event in ("job", "job_end", "recover", "idle", "campaign_end", "relocated", "veto", "choice",
                                  "uncredited", "guarded", "input_suspended", "input_resumed", "input_suspend_timeout"):
            self.log(line)


class Host:
    """Capture, OCR and taps of one context, with one ledger per installation."""

    def __init__(self, context, root: Path, *, folder: Path | None = None, log=None,
                 registry: ModeRegistry = DEFAULT_REGISTRY, modes: tuple[str, ...] | None = None,
                 preview: bool = False):
        self.context = context
        self.local_android = local_android(context)
        self.root, self.data_root = session_roots(context, Path(root))
        self.folder = Path(folder or self.data_root / "debug/engine")
        self.registry = registry
        self.clock = make_host_clock(context, self.stopping, clock_cls=SystemClock)
        self.journal = Journal(self.folder / "journal.jsonl", log)
        self.ledger = StartLedger(None if preview else self.folder / "starts.jsonl", self.clock.wall)
        self.catalog = registry.catalog_for(
            modes, root=self.root, data_root=self.data_root,
            read_line=self.read_line, read_part=self.read_part,
        )
        self.shown = None
        self.start_tap_wrapper = None
        self._last_client = None
        self.observer = Observer(
            lambda: capture_page(self.capture, None), self.read, self.catalog, self.clock, self.stopping,
            roi=self.read_part, batch_roi=self.read_roi_batch, roi_provider=provider_for_modes(modes),
        )
        self.input_guard = InputChannelGuard(
            context, self.clock, journal=self.journal, on_resume=self.observer.invalidate_cache,
        )
        self.gateway = Gateway(self.observer, self.tap, self.ledger, journal=self.journal,
                               diagnostics=self.local_android)

    def stopping(self) -> bool:
        return stopping(self.context)

    def capture(self, _=None):
        if self.stopping():
            raise Stopped
        self.input_guard.ensure_ready()
        self.shown = None
        self.shown = frame_of(self.context)
        return self.shown

    def read(self, frame) -> list[dict]:
        return self.input_guard.check_screen(ocr_roi(self.context, frame, full_frame_roi(frame)))

    def read_area(self, _, frame, roi) -> list[dict]:
        if self.stopping():
            raise Stopped
        return self.input_guard.check_screen(ocr_roi(self.context, frame, roi))

    def read_part(self, frame, roi) -> list[dict]:
        return self.read_area(None, frame, roi)

    def read_roi_batch(self, frame, rects) -> list[dict]:
        if self.stopping():
            raise Stopped
        return self.input_guard.check_screen(read_roi_batch(self.read, frame, rects))

    def read_line(self, frame, roi, *, model: str = "") -> list[dict]:
        return self.input_guard.check_screen(read_ocr_region(self.context, frame, roi, model=model, only_rec=True))

    def tap(self, x: int, y: int) -> bool:
        self.input_guard.ensure_ready()
        if self.start_tap_wrapper is not None and self.ledger.in_flight and self.ledger.current.phase == ARMED:
            return bool(self.start_tap_wrapper(lambda: click(self.context, x, y)))
        return click(self.context, x, y)

    def identify(self, frame) -> Sighting:
        return self.observer.identify(frame)

    def chosen(self, claim: Car, reason: str, facts: Mapping[str, Any],
               *, verified: tuple[Any, Any] | None = None) -> Selection:
        seen = None
        if verified is not None and verified[0] is not None and verified[1]:
            now = self.clock.monotonic()
            obs = Observation(0, now, verified[0], tuple(self.input_guard.check_screen(verified[1])), done=now, ocr_done=now)
            candidate = self.catalog.read(obs)
            if candidate.page == "detail" and candidate.facts.get("fuel"):
                seen = candidate
                if seen.raw.level < Risk.NOUN:
                    self.observer.hint_page("detail")
        if seen is None:
            seen = self.identify(self.shown)
        car = Car.of(seen.facts)
        if seen.page != "detail" or not car.fuel or car.doubt(claim) == "another_car":
            return Selection(Choice.UNSURE, "chosen_car_not_confirmed")
        return Selection(Choice.READY, reason, claim.score, facts, car=car.or_else(claim))

    def restart(self) -> bool:
        """Close and reopen the same client. Sends nothing to whatever dialog is open."""
        from .. import game_client

        if self.local_android:
            self.journal("client_restart", done=False, reason="restart_unavailable")
            return False
        done, closing = False, []
        may_restart = lambda: not self.ledger.in_flight or self.ledger.current.phase == FINISHED
        if not may_restart():
            return False
        if not self.input_guard.is_ready():
            self.journal("client_restart", done=False, reason="input_disconnected")
            return False
        ctrl = getattr(getattr(self.context, "tasker", None), "controller", None)
        if ctrl is not None and not callable(getattr(ctrl, "post_shell", None)):
            self.journal("client_restart", done=False, reason="restart_unavailable")
            return False
        try:
            done = game_client.restart_current(self.context, checkpoint=lambda: None,
                                               confirm=lambda: may_restart() and not closing.append(True))
            if isinstance(done, str):
                self._last_client = done
            if not done:
                req = self._last_client or "自动"
                done = (game_client.wake(self.context, req) if self._last_client else game_client.wake(self.context)).get("status") == "launched"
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
        from .resource_pack import ResourceResolver

        resolver = ResourceResolver(self.host.root, self.host.data_root)
        mp_tracks = resolver.resolve_resource("data/sources/multiplayer_tracks.json")
        try:
            extra = load_multiplayer_extra_tracks(mp_tracks)
        except (OSError, ValueError):
            extra = load_multiplayer_extra_tracks(resolver.builtin_path("data/sources/multiplayer_tracks.json"))
        self._recognizer = TrackRecognizer(self.catalog, extra_tracks=extra)
        self._overlay = ReceiptOverlay(self.host.context, self.host.clock.sleep)

    def drive(self, entered, *, joining: bool) -> Drive:
        from ..mp_runtime import strategy_decision
        from ..td_hud_reader import TDHudReader, resolve_progress_template_path
        from ..td_race_adapter import run_td_strategy_race
        from ..track_recognizer import (
            detect_mp_track_from_ocr, locate_mp_banner, mp_banner_ocr_roi, recognize_mp_track_before_race,
        )

        host, doc = self.host, None
        if not joining:
            first, track = None, None
            if host.shown is not None and (lap := locate_mp_banner(host.shown)):
                words = host.read_area(host.context, host.shown, mp_banner_ocr_roi(host.shown, lap))
                first = detect_mp_track_from_ocr(words, self._recognizer, frame=host.shown, bgr=True)
                if first.matched:
                    track = first
            if track is None:
                track = recognize_mp_track_before_race(host.context, self._recognizer, timeout_s=20.0,
                                                       capture_fn=host.capture, ocr_fn=host.read_area,
                                                       sleep=host.clock.sleep)
                if (not getattr(track, "matched", False) and not getattr(track, "observed_lines", ())
                        and first is not None and first.observed_lines):
                    track = first
            if track.method == "stopped":
                raise Stopped
            doc, decision = strategy_decision(self.catalog, track, True, self.statuses)
            host.journal("track", key=track.canonical_key, decision=decision, method=track.method,
                         event_id=doc.get("event_id") if isinstance(doc, Mapping) else None,
                         raw=getattr(track, "raw_text", None), lines=list(getattr(track, "observed_lines", ()))[:4])
        reader = TDHudReader(resolve_progress_template_path(host.root), detect_icons=True, detect_minimap=True)
        flight = getattr(host.context, "race_in_flight", None)
        try:
            if callable(flight):
                flight(True)
            done = run_td_strategy_race(
                host.context, doc, hud_reader=reader, enable_aerial_guard=True, smart_drive_fallback=True,
                join_in_progress=joining, max_duration_s=self.max_race_s, start_timeout_s=75.0, on_enter=entered,
                verify_settlement=True, capture_fn=host.capture, sleep=host.clock.sleep,
                monotonic=getattr(host.clock, "monotonic", time.monotonic),
                on_hud_gap=lambda frame: self._overlay.gap(frame, host.capture, self._gap))
        finally:
            if callable(flight):
                flight(False)
            self._overlay.restore()
        host.journal("race", status=done.status, reason=done.stop_reason, progress=done.accepted_progress,
                     strategy=getattr(done, "strategy_track", None), fired=getattr(done, "fired_actions", 0),
                     takeover=getattr(done, "fallback_takeover_triggered", False))
        if done.status == "stopped":
            raise Stopped
        return Drive.FINISHED if done.status == "finished_race" else Drive.LOST

    def _gap(self, frame):
        seen = self.host.observer.identify_after_hud_gap(frame, fallback=self.host.identify) if hasattr(getattr(self.host, "observer", None), "identify_after_hud_gap") else self.host.identify(frame)
        if seen.page in ("standings", "solo_result") and seen.facts.get("race_time"):
            return "receipt:time:" + str(seen.facts["race_time"])
        if seen.page == "solo_result":
            return "receipt:solo"
        if seen.page in ("rewards", "offer", "triple_offer", "receipt"):
            return "receipt:rewards"
        return seen.page if seen.page in _DRIVE_BREAKS else None


@dataclass
class ClassicHost(RaceHost):
    """The classic series, raced with the player's own cars."""

    strategy: Mapping[str, Any] | None = None
    selection_options: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    last_error_facts: dict[str, Any] = field(default_factory=dict, init=False)

    def __post_init__(self):
        super().__post_init__()
        self._strategy, self._ranks = build_classic_strategy_and_ranks(
            self.host, self.strategy, self.selection_options
        )

    def advance_fuel(self, settled_facts: Mapping[str, Any]) -> None:
        advance_classic_fuel(self._strategy, settled_facts)

    def choose(self, league: str) -> Selection:
        selection, err = choose_classic_car(
            self.host, league, strategy=self._strategy, ranks=self._ranks, options=self.selection_options
        )
        self.last_error_facts = err
        return selection


@dataclass
class SeriesHost(RaceHost):
    """Trial and weekend. The existing session reads the introduction, surveys the cars and opens one."""

    event: Event = Event.TRIAL
    allow_weak: bool = True
    stop_at_limit: bool = True
    last_error_facts: dict[str, Any] = field(default_factory=dict, init=False)

    def __post_init__(self):
        if type(self.allow_weak) is not bool or type(self.stop_at_limit) is not bool:
            raise ValueError("allow_weak and stop_at_limit must be true or false")
        super().__post_init__()

    def choose(self, league: str) -> Selection:
        if self.event is Event.TRIAL:
            from .trial_selection import choose_trial_car

            selection, err = choose_trial_car(self.host, league, allow_weak=self.allow_weak)
            self.last_error_facts = err
            return selection
        from ..cycle_policy import AVAIL_RECOGNITION_UNCERTAIN, EMPTY_EVENT_STATUSES, classify_selection_outcome
        from ..gauntlet_guard import Halt
        from ..mp_event_runtime import EventSession

        self.last_error_facts = {}
        session = EventSession(self.event, self.host.root, stop_at_limit=self.stop_at_limit, allow_weak=self.allow_weak)
        row: dict[str, Any] = {}
        session.slot_root = self.host.data_root
        try:
            ready, verified = self._prepare(session, row)
        except Halt as exc:
            reason = str(exc)
            if exc.status == "stopped" or self.host.stopping():
                raise Stopped from exc
            verdict = (classify_selection_outcome(self.event.name.lower(), reason, row)
                       if reason in EMPTY_EVENT_STATUSES else None)
            info = dict(phase=reason, availability=verdict.to_dict() if verdict else None,
                        event_pages=row.get("event_pages"), event_candidates=row.get("event_candidates"),
                        lobby=row.get("lobby"))
            self.last_error_facts = info
            empty = verdict is not None and verdict.kind != AVAIL_RECOGNITION_UNCERTAIN
            return Selection(Choice.EMPTY, reason, facts=info) if empty else replace(_unsure(reason), facts=info)
        if not ready:
            return Selection(Choice.UNSURE, "score_limit_reached")
        car, listing = session.car, session.listing
        access = "free_try" if getattr(listing, "fixed", False) else "own"
        lobby_to_dict = getattr(session.lobby, "to_dict", None)
        return self.host.chosen(Car(None, car.score, listing.capacity, car.fuel), "selected_ready", dict(
            league=session.lobby.label, max_score=car.maximum, cars=row.get("event_candidates"),
            vehicle_id=getattr(listing, "vehicle_id", None), vehicle_title=getattr(listing, "title", None),
            access=access, rating=car.score,
            lobby_dict=lobby_to_dict() if callable(lobby_to_dict) else None,
            weak_fallback=bool(row.get("weak_fallback")),
        ), verified=verified)

    def _prepare(self, session, row):
        from ..gauntlet_guard import Halt

        host, balances = self.host, []
        stats = SimpleNamespace(balance_snapshots=balances, observe_lobby=lambda **_: None)
        note = lambda stage, frame, words: balances.append(parse_top_bar_currencies(words, frame=frame))
        try:
            if session.prepare(host.context, row, stats, note, lambda line: None, capture_fn=host.capture,
                               ocr_fn=host.read_area, sleep=host.clock.sleep) is None:
                return False, None
        except Halt as exc:
            if str(exc) != "event_detail_unverified" or not self._switch_touchdrive_on():
                raise
            session.verify()
        return True, session.before_start()

    def _switch_touchdrive_on(self) -> bool:
        return switch_detail_touchdrive_on(self.host)


@dataclass
class DailyHost:
    """One round of a ticketed daily cup or car hunt, played by its existing session."""

    MISSING = "daily_loot_unavailable"

    host: Host
    event: str = "cups"
    options: Mapping[str, Any] = field(default_factory=dict)
    preview: bool = False
    _day: str | None = field(default=None, init=False)
    _stale: bool = field(default=False, init=False)
    _session: Any = field(default=None, init=False)
    _round: Any = field(default=None, init=False)

    def play(self, hooks: Hooks) -> Played:
        if self.event == "loot":
            raise ValueError("daily.loot runs natively via LootHost and LootJob")
        folder = self.host.folder / "daily" / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10 ** 9:09d}"
        folder.mkdir(parents=True, exist_ok=True)
        self.host.context.event_start_attempted = False
        self._session, self._round = None, lambda: None
        try:
            self._leave_old_page()
            return self._event(hooks, folder)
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
        vote = Vote(Purse.STEADY)
        try:
            for _ in range(8):
                seen = self.host.observer.look().obs
                vals = parse_top_bar_currencies(seen.rows, frame=seen.frame)
                pair = (vals["blue_tokens"], vals["coins"]) if None not in vals.values() else None
                if steady := vote.push(pair, seen.at, seen.done, seen.ocr_done):
                    return steady
                self.host.clock.sleep(.35)
        except Stopped:
            raise
        except (RuntimeError, OSError):
            pass
        return None

    def _leave_old_page(self) -> None:
        today = game_day(self.host.clock.wall())
        if self._stale or self._day not in (None, today):
            from .nav import run_navigate_to

            outcome = run_navigate_to(self.host, "home.*", job=f"daily.{self.event}.nav")
            if outcome.kind == "stopped":
                raise Stopped
            if outcome.kind != "finished":
                raise RuntimeError("main_menu_not_reached")
        self._day, self._stale = today, False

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
        if event == "loot":
            job: Any = LootJob(host.gateway, host.clock, LootHost(host, strategies), name=key, **shared)
        else:
            job = DailyJob(key, host.gateway, host.clock, DailyHost(host, event, preview=preview), **shared)
        plans.append(Plan(job,
                          priority=((sched.priority if sched else 20) + i),
                          renewed_daily=(sched.renewed_daily if sched else True)))
    if classic is not None:
        options = dict(classic)
        sched = reg.get("classic").schedule if "classic" in reg.keys() else None
        goal = Goal(
            milestone=options.pop("milestone", None),
            rating=options.pop("rating", None),
            rank=options.pop("rank", None),
            leagues=frozenset(options.pop("leagues", ())),
        )
        port = ClassicHost(host, strategies, **options)
        plans.append(Plan(MultiplayerJob(host.gateway, host.clock, port, goal, protect=protect_rating, **shared),
                          priority=(sched.priority if sched else 50),
                          goal_is_daily=(sched.goal_is_daily if sched else False)))
    store = host.folder / ("preview.json" if preview else "board.json")
    for p in plans:
        if hasattr(p.job, "engine"): p.job.engine.midnight_silence = not preview
    return Campaign(plans, host.ledger, host.clock, store, restart=None if host.local_android else host.restart,
                    stopping=host.stopping, preview=preview, midnight_silence=not preview,
                    ladders=ladders(**recovery), journal=host.journal)


_OPTIONS = {"classic", "daily", "series", "hours", "preview", "conflict", "retry_refused", "protect_rating", "resolve_start"}


def _selected_mode_keys(options: Mapping[str, Any], daily: tuple[str, ...], series: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple([*(f"series.{n}" for n in series), *(f"daily.{e}" for e in daily),
                  *(("classic",) if options.get("classic") is not None else ())])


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
    preview = options.get("preview", True) is not False
    if preview and resolve is not None:
        raise ValueError("preview cannot change a race ledger")
    host = Host(context, root, folder=folder, log=log, modes=_selected_mode_keys(options, daily, series),
                preview=preview)
    if resolve is not None:
        released = host.ledger.release(resolve)
        host.journal("start_released", id=released.id, job=released.job, was=released.facts["was"])
    if not preview and host.ledger.in_flight and host.local_android:
        from .reentry import resume_at_menu
        resume_at_menu(host)
    strategies = _series_catalog(context, host.root)
    campaign = build_campaign(host, classic=options.get("classic"), daily=daily, series=series, strategies=strategies,
                              preview=preview, protect_rating=protect, **recovery)
    return campaign.run(seconds=hours * HOUR)


__all__ = [
    "ClassicHost", "DailyHost", "Host", "Journal", "LootHost", "RaceHost", "SERIES", "SeriesHost",
    "_earned", "_hooked", "_unsure", "_verified_car", "build_campaign", "classify", "run_campaign",
]
