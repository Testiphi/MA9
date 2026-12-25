"""Connects the engine to a real context on either host. The only module here that knows them.

Existing selection, driving and daily sessions are reused as activities. They
receive the engine's capture and stop checks. The daily sessions press Start
themselves, so their tap is handed to the engine, which decides about it.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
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
from ..selection_runtime import frame_of, ocr_roi, read_ocr_region
from ..viewport import full_frame_roi
from .campaign import Campaign, Plan, SystemClock, game_day
from .closeup import read_places
from .daily_flow import DailyJob, Hooks, Played
from .evidence import Car, PageCatalog, Sighting, Vote
from .gateway import Gateway, Observer, Stopped
from .ledger import FINISHED, Balance, LedgerError, StartBlocked, StartLedger
from .mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
from .mp_pages import multiplayer_pages
from .purse import Purse
from .recovery import HOUR, Fault, FaultError, ladders, storage_failed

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
        if self.log and event in ("job", "job_end", "recover", "idle", "campaign_end", "relocated", "veto",
                                  "uncredited", "guarded"):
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
        self.catalog = PageCatalog(multiplayer_pages(self.root, self.read_line, self.read_part))
        self.shown = None        # The latest frame, whoever asked for it.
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
        """One line of known place, without looking for text first."""
        return read_ocr_region(self.context, frame, roi, only_rec=True)

    def tap(self, x: int, y: int) -> bool:
        return click(self.context, x, y)

    def identify(self, frame) -> Sighting:
        """Read one frame that an activity already captured."""
        return self.observer.identify(frame)

    def chosen(self, claim: Car, reason: str, facts: Mapping[str, Any]) -> Selection:
        """The answer of a selection that is ready. The engine reads the car on the last frame of it as well."""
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
            # Also when it takes too long to come back: once it was closed, what the account did since is not a loss.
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
            performance, detail = found.get("performance") or {}, found.get("detail") or {}
            score = performance.get("rating")
            claim = Car(None, score if type(score) is int else None, detail.get("fuel_max"), detail.get("fuel_cur"))
            return host.chosen(claim, status, dict(league=found.get("league"), max_score=performance.get("max_rank")))
        # The existing classifier separates "the list was read and nothing can race" from "not sure".
        verdict = classify_selection_outcome("classic", "selection_failed:" + status, dict(selection=found))
        empty = verdict is not None and verdict.kind != AVAIL_RECOGNITION_UNCERTAIN
        return Selection(Choice.EMPTY, status) if empty else _unsure(status)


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
            return Selection(Choice.EMPTY, reason) if empty else _unsure(reason)
        if not ready:
            return Selection(Choice.UNSURE, "score_limit_reached")
        car = session.car
        return self.host.chosen(Car(None, car.score, session.listing.capacity, car.fuel), "selected_ready", dict(
            league=session.lobby.label, max_score=car.maximum, cars=row.get("event_candidates")))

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
    # A balance that does not fit. Not when the sentence names another possible cause as well.
    (Fault.WALLET, "^(?!.*(?:页面|画面|票|油量|入口、))(?=.*(?:余额|蓝币或金币|balance|payout))"
                   ".*(?:变化|下降|异常|不一致|不符|changed|drift|unverified)"),
    (Fault.SESSION, "登录|顶号|其他设备|账号|account_conflict|concurrent_login"),
    (Fault.NETWORK, "网络|连接|断开|服务器|server_"),
    (Fault.SPENDING, "购买|消费|价格|充值|广告|popup:|unverified_spend|扣款"),
    (Fault.STUCK, "超时|未响应|timeout"),
    (Fault.HOST, "low_disk_space"),              # Of a recording. What the ledger needs would be next.
)


_ON_BALANCE = re.compile("余额|蓝币|金币|balance|payout|wallet")


def classify(reason: str) -> Fault:
    """Sessions report failures as sentences. This is the one place that reads them."""
    return next((fault for fault, words in _FAULTS if re.search(words, reason)), Fault.TRANSIENT)


def _unsure(reason: str) -> Selection:
    """Whatever stopped a selection is still on the screen and is read again. A conflict must not be missed there."""
    fault = classify(reason)
    return Selection(Choice.UNSURE, reason, fault=fault if fault is Fault.SESSION else Fault.TRANSIENT)


def _balance_before(session) -> Balance | None:
    """What a session compared with the car page just before its start."""
    return getattr(session, "slot_balance", None) or getattr(getattr(session, "base", None), "balance", None)


def _verified_car(session) -> dict:
    """The car, the fuel and the tickets a session verified just before its start, and the frame that showed them.
    Prefers the native ``verified_car()`` contract on Loot/DailyEvents and falls back to legacy fields for mocks."""
    if callable(getattr(session, "verified_car", None)):
        info = session.verified_car()
        if info and (info.get("rating") is not None or info.get("fuel") is not None or info.get("figures") is not None):
            car = Car(info.get("figures"), info.get("rating"), info.get("capacity"), info.get("fuel"))
            return dict(car=car, tickets=info.get("tickets"), price=info.get("price"), shown=info.get("shown"))
    if ready := getattr(session, "ready", None):         # An event race.
        car, tickets, price = Car(getattr(ready, "figures", None), ready.rating, ready.capacity, ready.fuel), ready.tickets, session.base.price
    else:                                                # The car loot costs no tickets.
        fuel = session.fuel_detail
        car, tickets, price = Car(getattr(session, "car_figures", None), session.car_detail["rating"], fuel["fuel_max"], fuel["fuel_cur"]), None, 0
    return dict(car=car, tickets=tickets, price=price, shown=getattr(session, "car_frame", None) if getattr(session, "car_frame", None) is not None else getattr(session, "frame", None))


def _earned(session, payout: int | None) -> dict:
    """The coins on the result page, read twice. Without them only the balance says what the race brought."""
    coins = getattr(session, "receipt_coins", None)
    known = type(coins) is int
    return dict(coins_earned=coins if known else payout, source="result" if known else "balance")


def _hooked(base, hooks: Hooks, clock=time):
    """A session class whose Start button belongs to the engine, and whose balances count like those of the engine."""

    class Session(base):
        LOOKS = 5                # Times an event page is looked at again until its balances are steady.
        _vote = _steady = None   # The balances of this look at an event page.
        _shot = None             # When its latest frame was asked for and taken, until its balances were looked at.
        _inputs = None       # Inputs sent by the start_race call that is running.
        start_sent = False
        payout = None        # What the race added to the coins, as the session verified it.
        receipt = None       # The verified receipt of an event race, or its amount in the car loot.

        def start_race(self):
            self._inputs = 0
            try:
                super().start_race()
            finally:
                self._inputs = None

        def read(self, *args, **options):
            self._count(None)        # Nobody looked for balances on the frame before, so it shows none.
            asked = clock.monotonic() + (args[0] if args else options.get("delay", 0))
            prev_done = getattr(self, "captured_at", None)
            try:
                return super().read(*args, **options)
            finally:
                self._frame_valid = True
                now = clock.monotonic()
                taken = getattr(self, "captured_at", None)
                start = getattr(self, "captured_start_at", None)
                if taken is not None and taken != prev_done and asked <= taken <= now:
                    began = start if start is not None and asked <= start <= taken else min(asked, taken)
                    self._shot = began, taken
                else:
                    taken = taken if taken is not None and asked <= taken <= now else now
                    self._shot = min(asked, taken), taken

        def _count(self, pair, start_at=None, done_at=None):
            """One capture feeds at most one vote (prevents double-counting on nested callbacks)."""
            if self._vote is None or self._shot is None:
                self._shot = None
                return
            began, taken = self._shot
            self._shot = None
            self._steady = self._vote.push(pair, began, taken)

        def stable_hub_balance(self, before=None, *, steady=Purse.STEADY, on_balance=None):
            def observe(pair, start_at, done_at):
                self._count(pair, start_at, done_at)
                if on_balance is not None:
                    on_balance(pair, start_at, done_at)

            return self._thrice(lambda: super(Session, self).stable_hub_balance(
                before, steady=max(Purse.STEADY, steady), on_balance=observe))

        def stable_hub(self, *, steady=Purse.STEADY, on_hub=None):
            def observe(hub, start_at, done_at):
                self._count(hub and hub.balance, start_at, done_at)
                if on_hub is not None:
                    on_hub(hub, start_at, done_at)

            return self._thrice(lambda: super(Session, self).stable_hub(
                steady=max(Purse.STEADY, steady), on_hub=observe), self.observe_hub)

        def _thrice(self, look, again=None):
            """Use native ``steady=Purse.STEADY`` + callback observations while guaranteeing 3-frame vote proof."""
            self._vote, self._steady = Vote(Purse.STEADY), None
            for _ in range(self.LOOKS):
                found = look()
                for _ in range(self.LOOKS):
                    if self._steady is not None:
                        return found
                    self.read(.38)
                    fresh = again() if again is not None else self.amounts()
                    self._count(fresh.balance if hasattr(fresh, "balance") else fresh)
                    if again is not None and fresh != found:
                        break
            raise RuntimeError("unstable hub or balance")

        def _start_over(self):
            """An input was sent, so no picture from before it says anything now."""
            self._frame_valid = False
            self._vote, self._shot = self._vote and Vote(Purse.STEADY), None

        def swipe(self, *args, **options):       # Only the event sessions have one.
            self._start_over()
            return super().swipe(*args, **options)

        def tap(self, x, y, why):
            self._start_over()
            if self._inputs is None:
                return super().tap(x, y, why)
            self._inputs += 1
            if self._inputs > 1:
                raise ValueError("start_race sent a second input")  # Its only input is Start.
            send = super().tap
            self.payout = self.receipt = self.receipt_coins = None      # Those of a race that was still open before.

            def deliver():
                self.start_sent = True
                return send(x, y, why) is not False

            hooks.launch(deliver, at=(x, y), before=_balance_before(self), **_verified_car(self))

        def record(self, event, **info):
            # The session goes on without a map, also when its Start never arrived. Only what was read counts:
            # a map while the button is gone, or the display of the running race.
            mapped = (event == "strategy_bound" and getattr(self, "map_source", "unreadable") != "unreadable"
                      and "开始" not in getattr(self, "text", ""))
            if mapped or event == "drive" and (getattr(self, "summary", None) or {}).get("race_started"):
                hooks.entered()
            elif event == "race_receipt":
                self.payout, self.receipt = info.get("coins"), info
            elif event == "payout":
                self.payout, self.receipt = info.get("amount"), info
            return super().record(event, **info)     # Last. A full disk does not undo what was verified.

        def drive(self, strategy):
            done = super().drive(strategy)
            if done:
                hooks.finished()
            return done

    return Session


@dataclass
class DailyHost:
    """One round of car loot, a cup or the hunt, played by its existing session."""

    MISSING = "daily_loot_unavailable"            # The session looked at the whole gallery.

    host: Host
    event: str = "loot"                           # loot, cups, hunt or a single cup grade.
    options: Mapping[str, Any] = field(default_factory=dict)
    preview: bool = False
    _day: str | None = field(default=None, init=False)   # The game day of the event page that may still be open.
    _stale: bool = field(default=False, init=False)      # It did not show an event that should be there.
    _session: Any = field(default=None, init=False)
    _round: Any = field(default=None, init=False)        # Asks the session for a round that it verified.

    def play(self, hooks: Hooks) -> Played:
        folder = self.host.folder / "daily" / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 10 ** 9:09d}"
        folder.mkdir(parents=True, exist_ok=True)
        # The ledger replaces the older one-shot flag, which would block every later round.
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
            fault = Fault.HOST       # Whatever the sentence says.
        elif (kind := getattr(exc, "fault_kind", None)) in {f.value for f in Fault}:
            fault = Fault(kind)
        else:
            fault = classify(reason) if isinstance(exc, (RuntimeError, OSError, Halt)) else Fault.BUG
        if _ON_BALANCE.search(reason):
            fault = self._weigh(hooks, reason, fault)
        if fault is not Fault.WALLET and (done := self._round()):
            # Its receipt was verified before something else went wrong, so the race counts. The flow then reports
            # a fault that no success may cover. Any other will show again.
            self.host.journal("after_the_round", reason=reason[:120], fault=fault.value)
            return replace(done, fault=fault, reason=reason[:120])
        if fault is Fault.BUG:
            raise exc
        session = self._session       # The coins were read twice on a result page, since its own start that of this race.
        coins = getattr(session, "receipt_coins", None) if getattr(session, "start_sent", False) else None
        return Played("failed", reason[:120], fault, dict(coins_earned=coins) if type(coins) is int else {})

    def _weigh(self, hooks: Hooks, reason: str, fault: Fault) -> Fault:
        """A sentence about the balance. The numbers decide what it means, and a fall is raised right here."""
        session = self._session
        for pair in (_balance_before(session), getattr(getattr(session, "after", None), "balance", None)):
            if pair:
                hooks.balance(pair)
        now = self._steady_balance()
        if now:
            hooks.balance(now)
        if fault is Fault.WALLET and "下降" not in reason and (now or not getattr(session, "start_sent", False)):
            # Nothing is missing. Or nothing was started, and the next look at a balance compares it again.
            return Fault.TRANSIENT
        return fault

    def _steady_balance(self) -> Balance | None:
        """Both balances on the page where the session stopped, if they are there."""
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
            pass    # The device does not answer. What the session said is all there is.
        return None

    def _leave_old_page(self) -> None:
        """An event page that stayed open over midnight, or that missed its event, must not be trusted again."""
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
            returned = None      # Both balances after the race, as the session verified them.

            def settle(self, before, *args, **options):
                self.returned = super().settle(before, *args, **options)
                if self.returned:       # The session tells its payout later, and only if its recording was stored.
                    self.payout = self.race_wallet(self.returned)[1] - before[1]
                return self.returned

        session = self._session = Session(self.host.context, self.host.data_root, folder)

        def verified():
            """The session has read both balances. It counts the round later, so a full disk can come in between."""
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
        complete = []       # One answer per visited event: is there nothing left to win?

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
        # A cup that was passed over may still have something to win. Fuel and tickets come back during the day.
        everything = len(complete) == (len(events.screen.GRADES) if self.event == "cups" else 1) and all(complete)
        return Played("goal" if everything else "empty", after=session.base.balance if session.base else None)


def build_campaign(host: Host, *, classic: Mapping[str, Any] | None = None, daily: tuple[str, ...] = (),
                   series: Mapping[str, Mapping[str, Any]] = MappingProxyType({}), strategies=None,
                   preview=False, protect_rating=True, **recovery) -> Campaign:
    """The rotating series first, until their score is full or their fuel is empty. Then the daily events.

    Classic only runs when it is asked for, and fills the rest.
    """
    shared = dict(preview=preview, journal=host.journal)
    plans = []
    for i, (name, options) in enumerate(series.items()):
        # A full score is looked at again every day, because a new cycle starts from zero.
        port = SeriesHost(host, strategies, event=SERIES[name], **options)
        plans.append(Plan(MultiplayerJob(host.gateway, host.clock, port, Goal(milestone=LIMITS[port.event]),
                                         name=f"series.{name}", series=port.event.value, protect=protect_rating,
                                         **shared), priority=10 + i, closed_delay=2 * HOUR))
    plans += [Plan(DailyJob(f"daily.{event}", host.gateway, host.clock, DailyHost(host, event, preview=preview),
                            **shared), priority=20 + i, renewed_daily=True)
              for i, event in enumerate(daily)]
    if classic is not None:
        options = dict(classic)
        goal = Goal(options.pop("milestone", None), options.pop("rating", None), frozenset(options.pop("leagues", ())))
        port = ClassicHost(host, strategies, **options)
        plans.append(Plan(MultiplayerJob(host.gateway, host.clock, port, goal, protect=protect_rating, **shared),
                          priority=50, goal_is_daily=False))
    # A rehearsal keeps its own board, so what it parks or finishes never holds back a real run.
    store = host.folder / ("preview.json" if preview else "board.json")
    return Campaign(plans, host.ledger, host.clock, store, restart=host.restart, stopping=host.stopping,
                    preview=preview, ladders=ladders(**recovery), journal=host.journal)


_OPTIONS = {"classic", "daily", "series", "hours", "preview", "conflict", "retry_refused", "protect_rating",
            "resolve_start"}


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
    ladders(**recovery)  # Refuses a wrong choice before anything is touched.
    daily = tuple(options.get("daily") or ())
    series = {name: dict(chosen or {}) for name, chosen in dict(options.get("series") or {}).items()}
    if (set(daily) - {"loot", "cups", "hunt"} or set(series) - set(SERIES)
            or (options.get("classic") is None and not daily and not series)):
        raise ValueError("invalid engine options: jobs")
    host = Host(context, root, folder=folder, log=log)
    if resolve is not None:
        released = host.ledger.release(resolve)  # Raises when this is not the open start.
        host.journal("start_released", id=released.id, job=released.job, was=released.facts["was"])
    strategies = _series_catalog(context, host.root)
    campaign = build_campaign(host, classic=options.get("classic"), daily=daily, series=series, strategies=strategies,
                              preview=options.get("preview", True) is not False, protect_rating=protect, **recovery)
    return campaign.run(seconds=hours * HOUR)
