"""Unified gray-switch bridge (`EngineBridge`) for Desktop MFA and Android floating host.

Keeps the transactional state-machine engine behind an explicit gray switch
(default **OFF** via ``config/engine_gray.json`` / ``MA9_USE_STATE_ENGINE`` /
``params["use_state_engine"]``) while unifying:
1. GUI / floating-console Chinese progress & stop lines (`player_workflow.gui_line`);
2. `status_server.py` (`127.0.0.1:18391`) live `mp_status.json` snapshots;
3. `debug/player-stop.json` stop-code mapping and `Starts` ledger summaries;
4. Bounded-round player invocations without touching `campaign.py` or `chart.py`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import time
from typing import Any, Callable, Mapping

from ..device_port import session_roots
from ..mp_event_pool import Event
from ..mp_event_screen import CLASSIC_LIMIT, LIMITS
from ..mp_stats import atomic_json
from ..player_workflow import gui_line
from ..runtime_config import RuntimeConfig
from .campaign import Campaign, Plan, Report
from .chart import Outcome
from .daily_flow import DailyJob
from .host import ClassicHost, DailyHost, Host, SERIES, SeriesHost
from .ledger import UNRESOLVED
from .mp_flow import Goal, MultiplayerJob
from .mp_pages import CLASSIC
from .recovery import HOUR, ladders

ENGINE_GRAY_REL = "config/engine_gray.json"
ENGINE_GRAY_ENV = "MA9_USE_STATE_ENGINE"

DEFAULT_ENGINE_GRAY_CONFIG: dict[str, Any] = {
    "enabled": False,
    "modes": {"multiplayer": True, "daily_loot": True, "daily_events": True},
}

_STATE_PHASE = {
    "approach": "begin", "lobby": "begin", "choose": "begin", "launch": "start_attempt",
    "matching": "start_sent", "drive": "race_entered", "settle": "finished_race",
    "reconcile": "return_candidate", "ready": "begin", "play": "race_entered", "collect": "finished_race",
}


def _coerce_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return None


def gray_engine_enabled(data_root: str | Path, *, params: Mapping[str, Any] | None = None,
                        mode: str = "") -> bool:
    """Return True only when the gray switch is explicitly enabled (default False)."""
    if isinstance(params, Mapping) and "use_state_engine" in params:
        explicit = _coerce_bool(params.get("use_state_engine"))
        if explicit is not None:
            return explicit
    env_flag = _coerce_bool(os.environ.get(ENGINE_GRAY_ENV))
    if env_flag is not None:
        return env_flag
    cfg_path = Path(data_root) / ENGINE_GRAY_REL
    if not cfg_path.is_file():
        return False
    try:
        doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(doc, dict) or doc.get("enabled") is not True:
        return False
    modes = doc.get("modes")
    if mode and isinstance(modes, Mapping) and mode in modes:
        return modes.get(mode) is True
    return True


def classic_goal_from_params(params: Mapping[str, Any]) -> Goal:
    """Translate legacy ``stop_rule`` options into an engine ``Goal``."""
    if not params.get("allow_start_race", False):
        return Goal()
    rule = str(params.get("stop_rule") or "none")
    milestone = rating = None
    leagues: set[str] = set()
    if rule in ("series_full", "series_full_or_legend"):
        milestone = CLASSIC_LIMIT
        if rule == "series_full_or_legend":
            leagues.add("传奇")
    elif rule == "target_milestone":
        milestone = params.get("stop_target_milestone")
    elif rule == "target_rating":
        rating = params.get("stop_target_rating")
    elif rule in ("target_league", "league_or_rank", "league_and_rank"):
        if target_league := params.get("stop_target_league"):
            leagues.add(str(target_league))
    return Goal(
        milestone=milestone if type(milestone) is int else None,
        rating=rating if type(rating) is int else None,
        leagues=frozenset(leagues),
    )


def _status_path_for(debug_dir: Path, job_name: str) -> tuple[Path | None, str, int | None]:
    if job_name == "classic":
        return debug_dir / "mp_status.json", "多人上", CLASSIC_LIMIT
    if job_name == "series.trial":
        return debug_dir / "mp_trial" / "mp_status.json", Event.TRIAL.value, LIMITS[Event.TRIAL]
    if job_name == "series.weekend":
        return debug_dir / "mp_weekend" / "mp_status.json", Event.WEEKEND.value, LIMITS[Event.WEEKEND]
    return None, job_name, None


class _StatusMirror:
    """Mirror live engine events to ``mp_status.json`` (for ``status_server``) and GUI logs."""

    def __init__(self, debug_dir: Path, module_label: str, *, emit_log: Callable[[str], None] | None = None,
                 goal_text: str = ""):
        self.debug_dir = debug_dir
        self.module_label = module_label
        self.emit_log = emit_log
        self.goal_text = goal_text
        self.started = time.monotonic()
        self.track: str | None = None
        self.league: str | None = None
        self.rating: int | None = None
        self.milestone: int | None = None
        self.completed = 0
        self.finish_ranks: list[int] = []
        self.popup: str | None = None
        self.phase = "begin"
        self.job_name = "classic"

    def log(self, message: str, *, level: str | None = None) -> None:
        if self.emit_log is not None:
            self.emit_log(gui_line(self.module_label, message, level=level))

    def on_outcome(self, outcome: Outcome) -> None:
        facts = outcome.facts or {}
        if isinstance(facts.get("league"), str):
            self.league = facts["league"]
        if type(facts.get("rating")) is int:
            self.rating = facts["rating"]
        if type(facts.get("milestone")) is int:
            self.milestone = facts["milestone"]
        if outcome.kind == "finished" and outcome.result == "round":
            self.completed += 1
            if type(facts.get("finish_rank")) is int:
                self.finish_ranks.append(facts["finish_rank"])
            coins = facts.get("coins") if facts.get("coins") is not None else facts.get("coins_earned")
            coin_note = f"，金币 +{coins}" if type(coins) is int else ""
            self.log(f"第 {self.completed} 局已核账入库{coin_note}")
        self._flush()

    def on_journal_line(self, raw_line: str) -> None:
        try:
            row = json.loads(raw_line)
        except ValueError:
            return
        ev = row.get("event")
        if ev == "job":
            self.job_name = str(row.get("name") or self.job_name)
            self.phase = "begin"
        elif ev == "recover":
            self.log(f"自愈恢复 · {row.get('fault')}:{row.get('reason')} -> {row.get('step')}")
        elif ev == "veto":
            self.popup = str(row.get("reason") or "veto")
            self.phase = "stopped_popup_guard"
            self.log(f"安全门禁拦截 · {row.get('page')}:{row.get('reason')}", level="出现异常")
        elif ev == "campaign_end":
            st = row.get("status")
            self.phase = "stopped" if st == "stopped" else ("completed" if st == "finished" else "stopped_popup_guard")
        self._flush()

    def _flush(self) -> None:
        path, event_name, limit = _status_path_for(self.debug_dir, self.job_name)
        if path is None:
            return
        payload = dict(
            engine="state_machine", event_name=event_name, run_goal=self.goal_text, phase=self.phase,
            track=self.track, league_latest=self.league, rating_latest=self.rating,
            milestone_score_latest=self.milestone, series_limit=limit, matches_completed=self.completed,
            workflow_completed=self.completed, finish_ranks=list(self.finish_ranks),
            elapsed_s=int(round(time.monotonic() - self.started)), popup=self.popup,
            updated_at_iso=datetime.now().isoformat(timespec="seconds"),
        )
        try:
            atomic_json(path, payload)
        except OSError:
            pass


class _BoundedJob:
    """Wrap an engine job to stop cleanly at ``max_rounds`` or terminal single-run outcomes."""

    def __init__(self, inner: Any, ledger, *, max_rounds: int | None, wait_when_parked: bool,
                 mirror: _StatusMirror):
        self.inner = inner
        self.name = inner.name
        self._ledger = ledger
        self._base_id = max(ledger.entries, default=0)
        self._base_booked = ledger.income().get(self.name, (0, 0))[0]
        self._base_coins = ledger.income().get(self.name, (0, 0))[1]
        self.max_rounds = max_rounds
        self.wait_when_parked = wait_when_parked
        self.mirror = mirror
        self.history: list[Outcome] = []
        self.terminal_result: str = ""
        self.terminal_facts: dict[str, Any] = {}

    @property
    def booked_rounds(self) -> int:
        return max(0, self._ledger.income().get(self.name, (0, 0))[0] - self._base_booked)

    @property
    def played_rounds(self) -> int:
        done = sum(1 for k, e in self._ledger.entries.items()
                   if k > self._base_id and e.job == self.name and e.phase in ("booked", "uncredited"))
        return max(self.booked_rounds, done)

    @property
    def booked_coins(self) -> int:
        return max(0, self._ledger.income().get(self.name, (0, 0))[1] - self._base_coins)

    def run(self) -> Outcome:
        if self.max_rounds is not None and self.played_rounds >= self.max_rounds:
            self.terminal_result = self.terminal_result or "round_limit"
            return Outcome("finished", "goal", "done", facts=dict(self.terminal_facts))
        outcome = self.inner.run()
        self.history.append(outcome)
        self.mirror.on_outcome(outcome)
        if outcome.kind != "finished":
            return outcome
        self.terminal_result = outcome.result
        self.terminal_facts = dict(outcome.facts or {})
        if self.max_rounds is not None and self.played_rounds >= self.max_rounds:
            self.terminal_result = "round_limit"
            return Outcome("finished", "goal", outcome.state, facts=outcome.facts)
        if not self.wait_when_parked and outcome.result in ("empty", "closed", "goal", "guarded"):
            return Outcome("finished", "goal", outcome.state, facts=outcome.facts)
        return outcome


@dataclass
class BridgeSummary:
    """Normalized execution summary returned by ``EngineBridge`` to Desktop and Android callers."""

    ok: bool
    status_code: str
    terminal: str
    booked_rounds: int
    booked_coins: int
    starts_sent: int
    report: Report
    facts: dict[str, Any] = field(default_factory=dict)
    engine_dir: str = "debug/engine"


def _map_stop_code(report: Report, terminal: str, booked_rounds: int, *, preview: bool,
                   max_rounds: int | None) -> tuple[bool, str]:
    if report.status == "stopped":
        return False, "stopped"
    if report.status == "halted":
        low = report.reason.lower()
        if "session:" in low or "account_in_use" in low:
            return False, "account_conflict"
        if "spending:" in low or "wallet:" in low:
            return False, "stop_safety_blocked"
        if "start_unknown" in low or "is unresolved" in low or "is pressed" in low or "is entered" in low:
            return False, "suspected_start_no_resend"
        return False, report.reason
    if preview:
        if terminal == "preview":
            return True, "dry_run_ready"
        if terminal == "goal":
            return True, "stopped_target_reached"
        if terminal == "closed":
            return True, "mp_no_open_events"
        if terminal == "empty":
            return False, "selection_failed:no_playable_car_found"
        return False, report.reason or "stop_runtime_error"
    if terminal == "round_limit" or (max_rounds is not None and booked_rounds >= max_rounds):
        return True, "completed"
    if terminal in ("goal", "guarded"):
        return True, "stopped_target_reached"
    if terminal == "closed":
        return True, "mp_no_open_events"
    if terminal == "empty":
        return (booked_rounds > 0), ("completed" if booked_rounds > 0 else "selection_failed:no_playable_car_found")
    if report.status in ("finished", "deadline") and booked_rounds > 0:
        return True, "completed"
    return False, report.reason or "stop_runtime_error"


def _clear_single_run_park(store: Path, job_name: str) -> None:
    """Clear stale empty/closed job park on explicit user click; NEVER touches starts.jsonl or account.json."""
    if not store.is_file():
        return
    try:
        doc = json.loads(store.read_text(encoding="utf-8"))
        jobs = doc.get("jobs")
        if isinstance(jobs, dict) and isinstance(jobs.get(job_name), dict):
            jobs[job_name]["parked_until"] = 0.0
            jobs[job_name]["reason"] = ""
            atomic_json(store, doc)
    except (OSError, ValueError):
        pass


def execute_bridged_job(context, root: Path, *, mode_key: str, module_label: str, preview: bool,
                        max_rounds: int | None = 1, wait_when_parked: bool = False, hours: float = 2.0,
                        goal: Goal = Goal(), use_default_series_goal: bool = True, protect_rating: bool = False,
                        conflict: str = "30m", retry_refused: bool = True,
                        strategy_override: Mapping[str, Any] | None = None,
                        daily_options: Mapping[str, Any] | None = None, daily_event_arg: str | None = None,
                        allow_weak: bool = True, emit_log: Callable[[str], None] | None = None) -> BridgeSummary:
    """Run one registered mode through ``Host`` + ``Campaign`` with unified telemetry."""
    bundle_root, data_root = session_roots(context, Path(root))
    mirror = _StatusMirror(data_root / "debug", module_label, emit_log=emit_log,
                           goal_text="预演（不发车）" if preview else f"目标 {max_rounds or '持续'} 局")
    host = Host(context, bundle_root, log=mirror.on_journal_line, modes=(mode_key,))
    starts_before = len(host.ledger.entries)
    cfg = RuntimeConfig.load(bundle_root)
    strategies = cfg.load_race_strategies("all_261")

    if mode_key == "classic":
        port = ClassicHost(host, strategies, strategy=strategy_override)
        raw_job = MultiplayerJob(host.gateway, host.clock, port, goal, name="classic", series=CLASSIC,
                                 preview=preview, protect=protect_rating, journal=host.journal)
    elif mode_key.startswith("series."):
        series_name = mode_key.split(".", 1)[1]
        ev = SERIES[series_name]
        has_goal = bool(goal.milestone or goal.rating or goal.leagues)
        eff_goal = goal if (has_goal or not use_default_series_goal) else Goal(milestone=LIMITS[ev])
        port = SeriesHost(host, strategies, event=ev, allow_weak=allow_weak)
        raw_job = MultiplayerJob(host.gateway, host.clock, port, eff_goal, name=mode_key, series=ev.value,
                                 preview=preview, protect=protect_rating, journal=host.journal)
    elif mode_key.startswith("daily."):
        ev_name = daily_event_arg or mode_key.split(".", 1)[1]
        dport = DailyHost(host, ev_name, options=dict(daily_options or {}), preview=preview)
        raw_job = DailyJob(mode_key, host.gateway, host.clock, dport, preview=preview, journal=host.journal)
    else:
        raise ValueError(f"unsupported bridged mode: {mode_key}")

    bounded = _BoundedJob(raw_job, host.ledger, max_rounds=(1 if preview else max_rounds),
                          wait_when_parked=wait_when_parked, mirror=mirror)
    store_name = "preview.json" if preview else ("board.json" if wait_when_parked else "bridge_board.json")
    store = host.folder / store_name
    if not preview and not wait_when_parked and not host.ledger.in_flight:
        _clear_single_run_park(store, mode_key)
    plan = Plan(bounded, priority=10, goal_is_daily=bool(wait_when_parked and mode_key != "classic"))
    campaign = Campaign(
        [plan], host.ledger, host.clock, store,
        restart=host.restart, stopping=host.stopping, preview=preview,
        ladders=ladders(conflict=conflict, retry_refused=retry_refused),
        journal=host.journal,
    )
    mirror.log("状态机引擎灰度接管 · " + ("零发车预演" if preview else "实战事务模式"))
    report = campaign.run(seconds=max(0.1, float(hours)) * HOUR)
    new_starts = [
        e for eid, e in host.ledger.entries.items()
        if eid > starts_before and e.job == mode_key and e.phase not in ("cancelled", "rejected")
    ]
    if preview and new_starts:
        raise RuntimeError("状态机预演出现异常发车账本记录")
    ok, code = _map_stop_code(report, bounded.terminal_result, bounded.booked_rounds,
                              preview=preview, max_rounds=(1 if preview else max_rounds))
    return BridgeSummary(
        ok=ok,
        status_code=code,
        terminal=bounded.terminal_result or report.status,
        booked_rounds=bounded.booked_rounds,
        booked_coins=bounded.booked_coins,
        starts_sent=len(new_starts),
        report=report,
        facts=dict(bounded.terminal_facts),
        engine_dir=str(host.folder.relative_to(data_root).as_posix()) if host.folder.is_relative_to(data_root) else str(host.folder),
    )


# ---- Formal Desktop MFA Entrypoint Adapters --------------------------------------------------

def run_desktop_mp_classic(context, root: Path, params: Mapping[str, Any], *,
                           strategy: Mapping[str, Any] | None = None) -> bool:
    """Desktop ``MPLoopRunAction`` gray handler."""
    from ..mp_runtime import _emit_mp_gui_log
    from ..player_workflow import current, gui_stop, reported_stop, stage

    live = params.get("allow_start_race") is True
    continuous = live and params.get("repeat_batches") is True and params.get("idle_recovery") is True
    max_rounds = None if continuous else max(1, int(params.get("max_rounds") or 1))
    hours = 12.0 if continuous else max(1.0, (max_rounds or 1) * 0.35)
    summary = execute_bridged_job(
        context, root, mode_key="classic", module_label="多人上",
        preview=not live, max_rounds=max_rounds, wait_when_parked=continuous,
        hours=hours, goal=classic_goal_from_params(params),
        protect_rating=False, conflict="30m", strategy_override=strategy,
        emit_log=lambda line: _emit_mp_gui_log(context, line),
    )
    payload = dict(
        event="ma9_mp_loop_run", engine="state_machine", status=summary.status_code,
        terminal=summary.terminal, completed_rounds=summary.booked_rounds, max_rounds=max_rounds,
        starts_race=summary.starts_sent > 0, coins_earned=summary.booked_coins, facts=summary.facts,
        engine_report={"status": summary.report.status, "reason": summary.report.reason},
    )
    try:
        atomic_json(Path(root) / "debug/mp_loop_run_live.json", payload)
    except OSError:
        pass
    stage("多人上选车与比赛", reason=summary.status_code, evidence="debug/mp_loop_run_live.json",
          completed=summary.booked_rounds)
    if summary.ok:
        _emit_mp_gui_log(context, gui_stop("多人上", summary.status_code,
                                           f"已核账 {summary.booked_rounds} 局" if live else "零发车预演通过"))
        reported_stop.set(summary.status_code)
        return not bool(context.tasker.stopping)
    state = current.get()
    if state is not None:
        state["reason"] = summary.status_code
        state["evidence"] = f"{summary.engine_dir}/journal.jsonl"
    return False


def run_desktop_mp_series(context, root: Path, settings) -> bool:
    """Desktop ``MPEventRunAction`` gray handler for ``trial`` / ``weekend``."""
    from ..mp_runtime import _emit_mp_gui_log
    from ..mp_workflows import RUN_LENGTHS
    from ..player_workflow import current, gui_stop, reported_stop, stage

    name = settings.event.name.lower()
    mode_key = f"series.{name}"
    live = bool(settings.live)
    max_rounds = None if settings.repeat else RUN_LENGTHS.get(settings.mode, 1)
    wait_idle = settings.mode in ("idle", "idle_limit")
    cap_milestone = live and settings.mode in ("milestone", "idle_limit")
    summary = execute_bridged_job(
        context, root, mode_key=mode_key, module_label=settings.event.value,
        preview=not live, max_rounds=max_rounds, wait_when_parked=wait_idle,
        hours=6.0 if (live and max_rounds is None) else 1.5,
        use_default_series_goal=cap_milestone,
        protect_rating=bool(getattr(settings, "protect_rating", False)),
        allow_weak=bool(getattr(settings, "allow_weak", True)),
        emit_log=lambda line: _emit_mp_gui_log(context, line),
    )
    folder = Path(root) / "debug" / f"mp_{name}"
    rel_latest = f"debug/mp_{name}/latest.json"
    try:
        atomic_json(folder / "latest.json", {
            "engine": "state_machine",
            "event": settings.event.value,
            "mode": settings.mode,
            "status": summary.status_code,
            "terminal": summary.terminal,
            "completed_rounds": summary.booked_rounds,
            "starts_race": summary.starts_sent > 0,
            "coins_earned": summary.booked_coins,
            "facts": summary.facts,
        })
    except OSError:
        pass
    stage(settings.event.value, reason=summary.status_code, evidence=rel_latest, completed=summary.booked_rounds)
    if summary.ok:
        _emit_mp_gui_log(context, gui_stop(settings.event.value, summary.status_code))
        reported_stop.set(summary.status_code)
        return not bool(context.tasker.stopping)
    state = current.get()
    if state is not None:
        state["reason"] = summary.status_code
    return False


def run_desktop_daily(context, root: Path, family: str, options) -> bool:
    """Desktop ``DailyLootAction`` and ``TicketEventAction`` gray handler."""
    from ..mp_runtime import _emit_mp_gui_log
    from ..player_workflow import current, reported_stop, stage

    is_loot = family == "daily_loot"
    live = getattr(options, "mode", "preview") == "race"
    raw_rounds = getattr(options, "rounds", 1)
    max_rounds = (None if (is_loot and raw_rounds == -1) else max(1, int(raw_rounds or 1))) if live else 1
    if is_loot:
        mode_key, label, ev_arg = "daily.loot", "车辆战利品", "loot"
        d_opts = {"track": getattr(options, "track", "自动识别") or "自动识别"}
    else:
        ev = str(getattr(options, "event", "cups"))
        mode_key = "daily.hunt" if ev == "hunt" else "daily.cups"
        label = "寻车赛事" if ev == "hunt" else "杯赛蓝币"
        ev_arg = ev
        d_opts = {
            "claim_old": bool(getattr(options, "claim_old", False)),
            "retry_close": bool(getattr(options, "retry_close", False)),
            "car": getattr(options, "hunt_car", None),
        }
    summary = execute_bridged_job(
        context, root, mode_key=mode_key, module_label=label,
        preview=not live, max_rounds=max_rounds, wait_when_parked=False,
        hours=6.0 if max_rounds is None else max(1.0, max_rounds * 0.35),
        daily_options=d_opts, daily_event_arg=ev_arg,
        emit_log=lambda line: _emit_mp_gui_log(context, line),
    )
    stage(label, reason=summary.status_code, evidence=f"{summary.engine_dir}/journal.jsonl",
          completed=summary.booked_rounds)
    if summary.ok or (live and summary.terminal in ("empty", "goal")):
        reported_stop.set(summary.status_code)
        return not bool(context.tasker.stopping)
    state = current.get()
    if state is not None:
        state["reason"] = summary.status_code
    return False


# ---- Formal Android Floating-Console Entrypoint Adapters -------------------------------------

def run_android_bridged_task(session, task_id: str, opts: Mapping[str, Any], started: float,
                             result_cls) -> Any:
    """Unified Android task runner for ``multiplayer``, ``daily_loot``, and ``daily_events``."""
    conflict = str(opts.get("account_conflict_policy") or opts.get("conflict") or "30m")
    if task_id == "multiplayer":
        ev = str(opts.get("event", "classic"))
        live = opts.get("mode", "preview") == "race"
        mode_key = "classic" if ev == "classic" else f"series.{ev}"
        label = {"classic": "多人上", "trial": "多人中", "weekend": "多人右"}[ev]
        goal = Goal(milestone=CLASSIC_LIMIT) if (ev == "classic" and live) else Goal()
        summary = execute_bridged_job(
            session.context, session.storage.bundle_root, mode_key=mode_key, module_label=label,
            preview=not live, max_rounds=1, wait_when_parked=False, hours=0.5, goal=goal,
            conflict=conflict, allow_weak=False, emit_log=session._emit_log,
        )
    elif task_id == "daily_loot":
        mode = str(opts.get("mode", "select")).strip().lower()
        live = mode == "race"
        rounds = int(opts.get("rounds", 1))
        max_rounds = (None if rounds == -1 else rounds) if live else 1
        label = "车辆战利品"
        summary = execute_bridged_job(
            session.context, session.storage.bundle_root, mode_key="daily.loot", module_label=label,
            preview=not live, max_rounds=max_rounds, wait_when_parked=False,
            hours=2.0 if max_rounds is None else max(0.5, max_rounds * 0.25),
            conflict=conflict, daily_options={"track": str(opts.get("track", "自动识别") or "自动识别")},
            daily_event_arg="loot", emit_log=session._emit_log,
        )
    else:
        ev = str(opts.get("event", "D"))
        live = opts.get("mode", "preview") == "race"
        mode_key = "daily.hunt" if ev == "hunt" else "daily.cups"
        label = "寻车" if ev == "hunt" else f"{ev}级杯"
        summary = execute_bridged_job(
            session.context, session.storage.bundle_root, mode_key=mode_key, module_label=label,
            preview=not live, max_rounds=1, wait_when_parked=False, hours=0.5,
            conflict=conflict, daily_event_arg=ev, emit_log=session._emit_log,
        )

    elapsed = time.monotonic() - started
    payload = {
        "engine": "state_machine",
        "status_code": summary.status_code,
        "terminal": summary.terminal,
        "rounds_settled": summary.booked_rounds,
        "coins_earned": summary.booked_coins,
        "starts_sent": summary.starts_sent,
        "facts": summary.facts,
    }
    if summary.report.status == "stopped":
        return result_cls(True, task_id, "stopped", f"{label} · 已按指令安全停止", "stopped", elapsed, payload)
    if summary.terminal in ("empty", "closed") or (summary.terminal == "goal" and summary.booked_rounds == 0 and live):
        text = f"{label} · 无可用车辆/票油或已满目标，跳过（0 发车）"
        return result_cls(True, task_id, "skipped", text, None, elapsed, payload)
    if summary.ok:
        text = (f"{label} · 已核账结算 {summary.booked_rounds} 局（金币 +{summary.booked_coins}）"
                if live else f"{label} · 状态机预演完成，未发车")
        return result_cls(True, task_id, "completed", text, None, elapsed, payload)
    reason = summary.report.reason or summary.status_code
    has_unresolved = bool(
        (session.storage.data_root / summary.engine_dir / "starts.jsonl").is_file()
        and UNRESOLVED in (session.storage.data_root / summary.engine_dir / "starts.jsonl").read_text("utf-8", "ignore")
    )
    if has_unresolved:
        payload["suspected_start"] = True
    return result_cls(False, task_id, "safety_stopped", f"{label} · 安全停机：{reason}", reason, elapsed, payload)
