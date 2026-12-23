"""Connects the engine to a real context on either host. The only module here that knows them.

Existing selection, driving and daily sessions are reused as activities. They
receive the engine's capture and stop checks, and none of them can send Start
except through the ledger.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time
from types import MappingProxyType, SimpleNamespace
from typing import Any, Mapping

from ..device_port import ReceiptOverlay, session_roots
from ..mp_control import click, stopping
from ..mp_event_pool import Event
from ..mp_event_screen import LIMITS
from ..mp_stats import parse_top_bar_currencies
from ..selection_runtime import frame_of, ocr_roi
from ..viewport import full_frame_roi
from .campaign import Campaign, Plan, SystemClock
from .daily_flow import DailyJob, Hooks, Played
from .evidence import Observation, PageCatalog
from .gateway import Gateway, Observer, Stopped
from .ledger import StartLedger
from .mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
from .mp_pages import multiplayer_pages
from .recovery import Fault

# Pages that end an unattended drive. Each has an owner in the chart, which then rejoins the race.
_DRIVE_BREAKS = {"pause", "connection_error", "server_error", "conflict"}
_JOURNAL_LIMIT = 8 * 1024 * 1024
SERIES = {event.name.lower(): event for event in Event}   # trial, weekend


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
            pass  # Diagnostics never decide whether a race is safe. The ledger does.
        if self.log and event in ("job", "job_end", "recover", "idle", "campaign_end", "relocated", "veto"):
            self.log(line)


class Host:
    """Capture, OCR and taps of one context, with one ledger per installation."""

    def __init__(self, context, root: Path, *, folder: Path | None = None, log=None):
        self.context = context
        self.root, self.data_root = session_roots(context, Path(root))
        self.folder = Path(folder or self.data_root / "debug/engine")
        self.clock = SystemClock(self.stopping)
        self.journal = Journal(self.folder / "journal.jsonl", log)
        self.ledger = StartLedger(self.folder / "starts.jsonl", self.clock.wall)
        self.catalog = PageCatalog(multiplayer_pages(self.root))
        observer = Observer(self.capture, self.read, self.catalog, self.clock, self.stopping)
        self.gateway = Gateway(observer, self.tap, self.ledger, journal=self.journal)

    def stopping(self) -> bool:
        return stopping(self.context)

    def capture(self, _=None):
        if self.stopping():
            raise Stopped
        return frame_of(self.context)

    def read(self, frame) -> list[dict]:
        return ocr_roi(self.context, frame, full_frame_roi(frame))

    def read_area(self, _, frame, roi) -> list[dict]:
        if self.stopping():
            raise Stopped
        return ocr_roi(self.context, frame, roi)

    def tap(self, x: int, y: int) -> bool:
        return click(self.context, x, y)

    def identify(self, frame):
        """Read one frame that an activity already captured."""
        return self.catalog.read(Observation(0, self.clock.monotonic(), frame, tuple(self.read(frame))))

    def restart(self) -> bool:
        """Close and reopen the same client. Sends nothing to whatever dialog is open."""
        from .. import game_client

        done = game_client.restart_current(self.context, confirm=lambda: True, checkpoint=lambda: None)
        if not done and getattr(self.context, "daily_game_port", None) is None:
            done = game_client.wake(self.context).get("status") == "launched"
        self.journal("client_restart", done=bool(done))
        if done:
            self.clock.sleep(20)
        return bool(done)


@dataclass
class RaceHost:
    """Driving a multiplayer race. All series share their tracks, their HUD and their result pages."""

    host: Host
    catalog: Any                                   # RaceStrategyCatalog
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
        """The HUD is gone. Say whether that is the finish, an interruption or just an animation."""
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
            performance = found.get("performance") or {}
            score = performance.get("rating")
            return Selection(Choice.READY, status, score if type(score) is int else None,
                             dict(league=found.get("league"), max_score=performance.get("max_rank")))
        # The existing classifier separates "the list was read and nothing can race" from "not sure".
        verdict = classify_selection_outcome("classic", "selection_failed:" + status, dict(selection=found))
        empty = verdict is not None and verdict.kind != AVAIL_RECOGNITION_UNCERTAIN
        return Selection(Choice.EMPTY if empty else Choice.UNSURE, status)


@dataclass
class SeriesHost(RaceHost):
    """Trial and weekend. The existing session reads the introduction, surveys the cars and opens one."""

    event: Event = Event.TRIAL
    allow_weak: bool = True                        # Below 90% of the maximum, when nothing better has fuel.

    def __post_init__(self):
        if type(self.allow_weak) is not bool:
            raise ValueError("allow_weak must be true or false")
        super().__post_init__()

    def choose(self, league: str) -> Selection:
        from ..cycle_policy import AVAIL_RECOGNITION_UNCERTAIN, EMPTY_EVENT_STATUSES, classify_selection_outcome
        from ..gauntlet_guard import Halt
        from ..mp_event_runtime import EventSession

        # A new session for every round, because title, score and cars change with the cycle.
        session, row = EventSession(self.event, self.host.root, allow_weak=self.allow_weak), {}
        session.slot_root = self.host.data_root
        try:
            ready = self._prepare(session, row)
        except Halt as exc:
            reason = str(exc)
            if exc.status == "stopped" or self.host.stopping():
                raise Stopped from exc
            # Whatever interrupted the session is still on the screen, and the chart has an owner for it.
            # Only an explained and complete survey may say that there is no car.
            verdict = (classify_selection_outcome(self.event.name.lower(), reason, row)
                       if reason in EMPTY_EVENT_STATUSES else None)
            empty = verdict is not None and verdict.kind != AVAIL_RECOGNITION_UNCERTAIN
            return Selection(Choice.EMPTY if empty else Choice.UNSURE, reason)
        if not ready:
            return Selection(Choice.UNSURE, "score_limit_reached")
        car = session.car
        return Selection(Choice.READY, "selected_ready", car.score,
                         dict(league=session.lobby.label, max_score=car.maximum, cars=row.get("event_candidates")))

    def _prepare(self, session, row) -> bool:
        """Leaves the page of a verified car open. Nothing here can press Start."""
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
        """The session only accepts a car page with TouchDrive on. The classic selection does the same tap."""
        from ..mp_car_selection import ensure_touchdrive_on_detail
        from ..mp_classic_screen import read_mp_detail_status

        host = self.host
        seen = host.identify(host.capture())
        if seen.page != "detail" or seen.facts["touchdrive"] is not False or seen.risk.level:
            return False
        page = read_mp_detail_status(seen.obs.frame, seen.obs.rows, require_verified_fuel=True)
        return ensure_touchdrive_on_detail(host.context, page, capture_fn=host.capture, ocr_fn=host.read_area,
                                           sleep=host.clock.sleep).touchdrive_on is True


# ---- Daily events. ---------------------------------------------------------------------------

_FAULTS = (
    (Fault.SESSION, "登录|顶号|其他设备|账号|account_conflict"),
    (Fault.NETWORK, "网络|连接|断开|服务器|server_"),
    (Fault.SPENDING, "购买|消费|价格|充值|广告|popup:|unverified_spend|扣款"),
    (Fault.STUCK, "超时|未响应|timeout"),
)


def classify(reason: str) -> Fault:
    """Sessions report failures as sentences. This is the one place that reads them."""
    return next((fault for fault, words in _FAULTS if re.search(words, reason)), Fault.TRANSIENT)


def _hooked(base, hooks: Hooks):
    """A session class whose Start button belongs to the ledger."""

    class Session(base):
        _inputs = None  # Inputs sent by the start_race call that is running.

        def start_race(self):
            self._inputs = 0
            try:
                super().start_race()
            finally:
                self._inputs = None

        def tap(self, x, y, why):
            if self._inputs is None:
                return super().tap(x, y, why)
            self._inputs += 1
            if self._inputs > 1:
                raise ValueError("start_race sent a second input")  # Its only input is Start.
            send = super().tap
            hooks.launch(lambda: send(x, y, why) is not False)

        def record(self, event, **info):
            if event == "strategy_bound":
                hooks.entered()  # The loading screen of this race was read.
            return super().record(event, **info)

        def drive(self, strategy):
            done = super().drive(strategy)
            if done:
                hooks.finished()
            return done

    return Session


@dataclass
class DailyHost:
    """One round of car loot, a cup or the hunt, played by its existing session."""

    host: Host
    event: str = "loot"                           # loot, cups, hunt or a single cup grade.
    options: Mapping[str, Any] = field(default_factory=dict)
    preview: bool = False
    _blue: int | None = field(default=None, init=False)

    def play(self, hooks: Hooks) -> Played:
        folder = self.host.folder / "daily" / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10 ** 9:09d}"
        folder.mkdir(parents=True, exist_ok=True)
        # The ledger replaces the older one-shot flag, which would block every later round.
        self.host.context.event_start_attempted = False
        play = self._loot if self.event == "loot" else self._event
        try:
            return play(hooks, folder)
        except Stopped:
            raise
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            if self.host.stopping() or reason.strip().lower() in ("stop", "stopped"):
                raise Stopped from exc
            from ..daily_loot import LootLimitReached
            if isinstance(exc, LootLimitReached):
                return Played("empty", reason)
            if not isinstance(exc, (RuntimeError, OSError)):
                raise
            return Played("failed", reason[:120], classify(reason))

    def _wallet(self, balance) -> Played | None:
        """Sessions already compare every balance. This catches a drop between two sessions."""
        blue = balance[0] if balance else None
        if blue is None:
            return None
        if self._blue is not None and blue < self._blue:
            return Played("failed", "blue_tokens_dropped", Fault.WALLET)
        self._blue = blue
        return None

    def _loot(self, hooks, folder) -> Played:
        from .. import daily_loot as loot

        progress = loot.LootRunProgress(1)
        args = SimpleNamespace(**{**dict(mode="select" if self.preview else "race", rounds=1, track="自动识别",
                                         cars=None, car_slot=None, car_order=None, auto_navigate=True, evidence=False,
                                         require_milestones=False, restart_missing=False, run_progress=progress,
                                         start_deadline=None, skip_cooldown=True), **self.options})
        session = _hooked(loot.Loot, hooks)(self.host.context, self.host.data_root, folder)
        session.read()
        loot._prepare_loot(self.host.context, session, args)
        session.stage = "entry"
        session.loop(args)
        if self.preview:
            return Played("preview", facts=dict(getattr(args, "loot_selection", None) or {}))
        return (self._wallet(progress.wallet)
                or (Played("round", facts=dict(coins_earned=progress.earned)) if progress.settled
                    else Played("empty", "no_car_with_fuel")))

    def _event(self, hooks, folder) -> Played:
        from .. import daily_events as events

        args = SimpleNamespace(**{**dict(event=self.event, mode="find" if self.preview else "race",
                                         rounds=0 if self.preview else 1, refill=False, evidence=False,
                                         available_only=self.event in ("cups", "hunt") and not self.preview),
                                  **self.options})
        if args.refill:
            raise ValueError("the engine never buys tickets")
        session = _hooked(events.DailyEvents, hooks)(self.host.context, self.host.data_root, folder, args)
        session.play()
        if self.preview:
            return Played("preview")
        base = session.base
        if failed := self._wallet(base.balance if base else None):
            return failed
        if session.receipts:
            return Played("round", facts=dict(tickets_left=base.tickets if base else None))
        goals = getattr(base, "goals", None)
        return Played("goal" if goals and not any(g.pending for g in goals) else "empty")


def build_campaign(host: Host, *, classic: Mapping[str, Any] | None = None, daily: tuple[str, ...] = (),
                   series: Mapping[str, Mapping[str, Any]] = MappingProxyType({}), strategies=None,
                   preview=False) -> Campaign:
    """Daily events first, because their day ends, then the series that end within days. Classic fills the rest."""
    plans = [Plan(DailyJob(f"daily.{event}", host.gateway, host.clock, DailyHost(host, event, preview=preview),
                           journal=host.journal), priority=10 + i)
             for i, event in enumerate(daily)]
    for i, (name, options) in enumerate(series.items()):
        # A full score is looked at again every day, because a new cycle starts from zero.
        port = SeriesHost(host, strategies, event=SERIES[name], **options)
        plans.append(Plan(MultiplayerJob(host.gateway, host.clock, port, Goal(milestone=LIMITS[port.event]),
                                         name=f"series.{name}", series=port.event.value, preview=preview,
                                         journal=host.journal), priority=20 + i, closed_delay=2 * 3600.0))
    if classic is not None:
        options = dict(classic)
        goal = Goal(options.pop("milestone", None), options.pop("rating", None), frozenset(options.pop("leagues", ())))
        port = ClassicHost(host, strategies, **options)
        plans.append(Plan(MultiplayerJob(host.gateway, host.clock, port, goal, preview=preview, journal=host.journal),
                          priority=50, goal_is_daily=False))
    return Campaign(plans, host.ledger, host.clock, host.folder / "board.json", restart=host.restart,
                    stopping=host.stopping, journal=host.journal)


def run_campaign(context, root: Path, options: Mapping[str, Any], *, log=None):
    """The entry point for a host action. Anything unknown is refused, and starting needs a clear ``preview=False``."""
    from ..runtime_config import RuntimeConfig

    unknown = set(options) - {"classic", "daily", "series", "hours", "preview"}
    hours = options.get("hours", 1.0)
    if unknown or isinstance(hours, bool) or not isinstance(hours, (int, float)) or not 0 < hours <= 24 * 14:
        raise ValueError(f"invalid engine options: {sorted(unknown) or 'hours'}")
    daily = tuple(options.get("daily") or ())
    series = {name: dict(chosen or {}) for name, chosen in dict(options.get("series") or {}).items()}
    if (set(daily) - {"loot", "cups", "hunt"} or set(series) - set(SERIES)
            or (options.get("classic") is None and not daily and not series)):
        raise ValueError("invalid engine options: jobs")
    host = Host(context, root, log=log)
    strategies = RuntimeConfig.load(host.root).load_race_strategies("all_261")
    campaign = build_campaign(host, classic=options.get("classic"), daily=daily, series=series,
                              strategies=strategies, preview=options.get("preview", True) is not False)
    return campaign.run(seconds=hours * 3600)
