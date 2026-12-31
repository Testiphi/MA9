"""Desktop and Android adapters for bounded engine runs and ledger summaries."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import math
import os
from pathlib import Path
import time
from typing import Any, Callable, Mapping

from ..device_port import session_roots
from ..game_client import local_android
from ..mp_event_screen import CLASSIC_LIMIT, LIMITS
from ..mp_stats import atomic_json
from ..player_workflow import gui_line, stop_message
from ..runtime_config import RuntimeConfig
from .campaign import Campaign, Plan, Report, navigation_retry
from .input_guard import INPUT_DISCONNECTED_PROMPT
from .chart import Outcome
from .car_picker.column_memory import fuel_ready_at
from .cycle_bridge import (
    bridge_hours, bridge_rounds, classic_goal_from_params, clear_single_run_park, execute_bridged_batch,
    format_android_mp_result, make_cycle_hooks, map_bridge_stop_code, mp_goal_for_android,
)
from .daily_event_host import build_bridged_daily_event_job, resolve_daily_event_route, run_android_daily_event_task
from .daily_flow import DailyJob
from .host import ClassicHost, DailyHost, Host, SERIES, SeriesHost
from .loot_cycle_bridge import (RoundBoundary, android_bridge_limits, build_bridged_loot_job,
                                journal_loot_result, run_android_loot_task)
from .live_events import skip_closed
from .mp_flow import Goal, MultiplayerJob
from .mp_pages import CLASSIC
from .recovery import HOUR, Fault, FaultError, ladders
from .telemetry_channel import stopped as report_stop

ENGINE_GRAY_REL = "config/engine_gray.json"
ENGINE_GRAY_ENV = "MA9_USE_STATE_ENGINE"
ANDROID_UI_OPTIONS = ("car_browse_mode", "inter_race_rest_sec", "min_car_score", "preferred_car_keywords",
                      "hunt_stop_on_finite_done", "condition_keyword", "allow_pass_free_refill",
                      "cup_grades", "cups_continue_for_packs", "sandbag_mode", "finish_at_three")
DEFAULT_ENGINE_GRAY_CONFIG = {"enabled": True, "modes": {"multiplayer": True, "daily_loot": True, "daily_events": True}}

_STATE_PHASE = {
    "approach": "begin", "gallery_seek": "begin", "hub": "begin", "lobby": "begin", "choose": "begin",
    "launch": "start_attempt", "matching": "start_sent", "drive": "race_entered", "settle": "finished_race",
    "reconcile": "return_candidate", "ready": "begin", "play": "race_entered", "collect": "finished_race",
}


def _task_options(mode, source):
    """Allow only typed, mode-specific host overrides. A named hunt always wins."""
    get = source.get if isinstance(source, Mapping) else lambda key, default=None: getattr(source, key, default)
    def positive(value):
        return value if type(value) in (int, float) and 0 < value < math.inf else 0

    minutes = get("task_slice_minutes") if mode in (
        "daily.loot", "daily_loot", "loot", "daily.cups", "daily.hunt", "daily.hunt_native", "daily.condition",
        "classic", "series.classic", "series.trial", "gauntlet") else 0
    options = {"task_slice_minutes": positive(minutes)}
    if mode in ("daily.loot", "daily_loot", "loot"):
        options.update(credit_sink_mode=get("credit_sink_mode") is True, preempt_at_epoch=positive(get("preempt_at_epoch")))
    elif mode in ("daily.hunt", "daily.hunt_native"):
        car = next((value.strip() for value in (get("target_car"), get("hunt_car"), get("car"), get("car_name"))
                    if isinstance(value, str) and value.strip()), None)
        if car:
            options["car"] = car
        options["hunt_all_open"] = not car and get("hunt_all_open", True) is True
    return options


def _coerce_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return {"1": True, "true": True, "yes": True, "on": True,
                "0": False, "false": False, "no": False, "off": False}.get(value.strip().lower())
    return None


def gray_engine_enabled(data_root: str | Path, *, params: Mapping[str, Any] | None = None,
                        mode: str = "") -> bool:
    """Return True when the state-machine engine is enabled for ``mode`` (multiplayer defaults ON)."""
    if isinstance(params, Mapping) and "use_state_engine" in params:
        if (explicit := _coerce_bool(params.get("use_state_engine"))) is not None:
            return explicit
    if (env_flag := _coerce_bool(os.environ.get(ENGINE_GRAY_ENV))) is not None:
        return env_flag
    cfg_path = Path(data_root) / ENGINE_GRAY_REL
    try:
        doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return bool(DEFAULT_ENGINE_GRAY_CONFIG["modes"].get(mode, False))
    if not isinstance(doc, dict) or doc.get("enabled") is not True:
        return False
    modes = doc.get("modes")
    return modes[mode] is True if mode and isinstance(modes, Mapping) and mode in modes else True


def _status_path_for(debug_dir: Path, job_name: str) -> tuple[Path | None, str, int | None]:
    if job_name == "classic":
        return debug_dir / "mp_status.json", "多人上", CLASSIC_LIMIT
    if job_name in ("series.trial", "series.weekend"):
        event = SERIES[job_name.split(".")[1]]
        return debug_dir / f"mp_{event.name.lower()}" / "mp_status.json", event.value, LIMITS[event]
    return None, job_name, None


class _StatusMirror:
    """Mirror live engine events to ``mp_status.json`` (for ``status_server``) and GUI logs."""

    def __init__(self, debug_dir: Path, module_label: str, *, emit_log: Callable[[str], None] | None = None,
                 goal_text: str = ""):
        self.debug_dir, self.module_label = debug_dir, module_label
        self.emit_log, self.goal_text = emit_log, goal_text
        self.started = time.monotonic()
        self.track = self.league = self.rating = self.milestone = None
        self.completed = 0
        self.finish_ranks: list[int] = []
        self.popup: str | None = None
        self.phase, self.job_name = "begin", "classic"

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
            self.log(f"第 {self.completed} 局已结算{coin_note}")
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
        elif ev == "choice" and self.job_name == "daily.loot" and row.get("choice") == "ready":
            fuel, cap = row.get("fuel"), row.get("capacity")
            if type(fuel) is int and type(cap) is int and 0 < fuel <= cap <= 12:
                name = {"ktm": "KTM", "leaf": "LEAF RC", "ds": "DS", "zl1": "ZL1"}.get(row.get("model"), "车辆")
                self.log(f"已选 {name}，油量 {fuel}/{cap}，正在核对发车条件")
        elif ev == "recover":
            _, message = stop_message(row.get("reason"))
            action = {"retry": "再次确认画面", "restart": "重新打开游戏", "park": "等待后重查",
                      "park_day": "本次跳过", "halt": "已停止"}.get(row.get("step"))
            if action:
                self.log(f"{message} · {action}")
        elif ev == "veto":
            self.popup = str(row.get("reason") or "veto")
            self.phase = "stopped_popup_guard"
            _, message = stop_message(self.popup, default="操作条件未确认，已暂停点击")
            self.log(message, level="出现异常")
        elif ev == "input_suspended":
            self.phase = "waiting_input"
            self.log(str(row.get("message") or INPUT_DISCONNECTED_PROMPT), level="已暂停")
        elif ev == "input_resumed":
            self.phase = "begin"
            self.log("输入通道已恢复")
        elif ev == "input_suspend_timeout":
            self.phase = "stopped_input_timeout"
            self.log("触控断开超时，已安全停机", level="出现异常")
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
                 mirror: _StatusMirror, strict_rounds: bool = False, stats_root: Path | None = None,
                 task_slice_minutes: float = 0, preempt_at_epoch: float = 0):
        self.slice_start, self.slice_seconds = time.monotonic(), 60 * task_slice_minutes
        self.preempt_at_epoch = preempt_at_epoch
        self.stats_root = stats_root
        self.inner, self.name = inner, inner.name
        self._ledger = ledger
        self._base_id = max(ledger.entries, default=0)
        self._base_booked, self._base_coins = ledger.income().get(self.name, (0, 0))
        self.max_rounds, self.wait_when_parked = max_rounds, wait_when_parked
        self.mirror, self.strict_rounds = mirror, strict_rounds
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
        # Native jobs own their clock and return a goal with the precise reason before the next start.
        timed = (self.slice_seconds > 0 or self.preempt_at_epoch > 0) and not (
            isinstance(getattr(self.inner, "boundary", None), RoundBoundary) or isinstance(self.inner, MultiplayerJob))
        settled = self.played_rounds if timed else 0
        start, last = time.monotonic(), max(self._ledger.entries, default=0)
        try:
            outcome = self.inner.run()
        finally:
            if self.stats_root is not None:
                try:
                    from ..stats_history import record_stats
                    rounds = [(e.updated, e.facts["net"] if type(e.facts.get("net")) is int else e.facts.get("coins"))
                              for k, e in self._ledger.entries.items() if k > last and e.job == self.name
                              and (e.phase == "booked" or e.phase == "uncredited" and e.facts.get("reason") == "no_result")]
                    record_stats(self.stats_root, self.name, rounds, time.monotonic() - start)
                except Exception:
                    logging.getLogger(__name__).warning("未能写入展示战绩", exc_info=True)
        self.history.append(outcome)
        if outcome.kind != "finished":
            self.mirror.on_outcome(outcome)
            return outcome
        self.terminal_result = outcome.result
        self.terminal_facts = dict(outcome.facts or {})
        if self.strict_rounds and outcome.result == "round" and getattr(self.inner, "guard", None):
            post = outcome.facts.get("post_lobby") or {}
            if not post.get("league") or type(post.get("rating")) is not int:
                raise FaultError(Fault.TRANSIENT, "赛后评级未确认，已停机")
        self.mirror.on_outcome(outcome)
        if self.max_rounds is not None and self.played_rounds >= self.max_rounds:
            self.terminal_result = "round_limit"
            return Outcome("finished", "goal", outcome.state, facts=outcome.facts)
        if (timed and outcome.result in ("round", "uncredited") and not self._ledger.in_flight
                and self.played_rounds > settled and not outcome.facts.get("guard")):
            due = self.preempt_at_epoch > 0 and time.time() >= self.preempt_at_epoch
            if due or (self.slice_seconds > 0 and time.monotonic() - self.slice_start >= self.slice_seconds):
                self.terminal_result = "preempt" if due else "task_slice"
                return Outcome("finished", "goal", outcome.state, facts=outcome.facts)
        if not self.wait_when_parked and outcome.result in (
            "empty", "closed", "goal", "guarded", "league_out_of_scope", "cycle_withheld", "missing"
        ):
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
    port_error: dict[str, Any] = field(default_factory=dict)
    loot_meta: dict[str, Any] = field(default_factory=dict)
    settled_facts: tuple[Mapping[str, Any], ...] = ()
    played_rounds: int = 0
    race_in_flight: bool = False
    session: str = ""
    fuel_exhausted: bool = False
    next_fuel_ready_at: int | None = None
    completed_runs: int = 0


def _build_mode_job(
    context: Any, host: Host, strategies: Any, *, mode_key: str, preview: bool,
    goal: Goal, use_default_series_goal: bool, protect_rating: bool,
    strategy_override: Mapping[str, Any] | None, selection_options: Mapping[str, Any] | None,
    daily_options: Mapping[str, Any] | None, daily_event_arg: str | None,
    allow_weak: bool, cycle: Any, require_post_lobby: bool, on_loot_progress: Callable[..., Any] | None,
) -> tuple[Any, Any, dict[str, Any]]:
    before_launch = None
    if cycle is not None and not preview and (mode_key == "classic" or mode_key.startswith("series.")):
        before_launch, _ = make_cycle_hooks(cycle, host, mode_key.removeprefix("series."))
        require_post_lobby = True
    if mode_key == "classic":
        port: Any = ClassicHost(host, strategies, strategy=strategy_override,
                                selection_options=dict(selection_options or {}))
        raw_job: Any = MultiplayerJob(host.gateway, host.clock, port, goal, name="classic", series=CLASSIC,
                                      preview=preview, protect=protect_rating, before_launch=before_launch,
                                      on_settled=port.advance_fuel, require_post_lobby=require_post_lobby,
                                      journal=host.journal)
    elif mode_key.startswith("series."):
        ev = SERIES[mode_key.split(".", 1)[1]]
        has_goal = bool(goal.milestone or goal.rating or goal.leagues)
        eff_goal = goal if (has_goal or not use_default_series_goal) else Goal(milestone=LIMITS[ev])
        stop_cap = bool(eff_goal.milestone or getattr(context, "mp_single_trial", None))
        port = SeriesHost(host, strategies, event=ev, allow_weak=allow_weak, stop_at_limit=stop_cap)
        raw_job = MultiplayerJob(host.gateway, host.clock, port, eff_goal, name=mode_key, series=ev.value,
                                 preview=preview, protect=protect_rating, before_launch=before_launch,
                                 require_post_lobby=require_post_lobby, journal=host.journal)
    elif mode_key == "daily.loot":
        return build_bridged_loot_job(host, strategies, daily_options=daily_options, preview=preview,
                                      cycle=cycle, on_progress=on_loot_progress)
    elif mode_key in ("daily.cups", "daily.hunt", "daily.hunt_native", "daily.condition"):
        return build_bridged_daily_event_job(host, strategies, mode_key=mode_key, daily_options=daily_options,
                                             daily_event_arg=daily_event_arg, preview=preview)
    elif mode_key.startswith("daily."):
        ev_name = daily_event_arg or mode_key.split(".", 1)[1]
        port = DailyHost(host, ev_name, options=dict(daily_options or {}), preview=preview)
        return port, DailyJob(mode_key, host.gateway, host.clock, port, preview=preview, journal=host.journal), {}
    else:
        raise ValueError(f"unsupported bridged mode: {mode_key}")
    opts = selection_options or {}
    port.options = dict(allow_pass_free_refill=not preview and opts.get("allow_pass_free_refill") is True,
                        task_slice_minutes=opts.get("task_slice_minutes"))
    return port, raw_job, {}


def execute_bridged_job(context, root: Path, *, mode_key: str, module_label: str, preview: bool,
                        max_rounds: int | None = 1, wait_when_parked: bool = False, hours: float | None = None,
                        goal: Goal = Goal(), use_default_series_goal: bool = True, protect_rating: bool = False,
                        conflict: str = "30m", retry_refused: bool = True,
                        strategy_override: Mapping[str, Any] | None = None, selection_options: Mapping[str, Any] | None = None,
                        daily_options: Mapping[str, Any] | None = None, daily_event_arg: str | None = None,
                        allow_weak: bool = True, cycle: Any = None, require_post_lobby: bool = False,
                        on_loot_progress: Callable[..., Any] | None = None,
                        emit_log: Callable[[str], None] | None = None, strict_rounds: bool = False) -> BridgeSummary:
    """Run one registered mode through ``Host`` + ``Campaign`` with unified telemetry."""
    max_rounds = 1 if preview else bridge_rounds(max_rounds)
    mode_key = {"series.classic": "classic", "daily_loot": "daily.loot", "loot": "daily.loot"}.get(mode_key, mode_key)
    timing = _task_options(mode_key, daily_options if mode_key.startswith("daily.") else selection_options)
    daily_options = {**(daily_options or {}), **timing} if mode_key.startswith("daily.") else daily_options
    bundle_root, data_root = session_roots(context, Path(root))
    mirror = _StatusMirror(data_root / "debug", module_label, emit_log=emit_log,
                           goal_text="预演（不发车）" if preview else f"目标 {max_rounds or '持续'} 局")
    host = Host(context, bundle_root, log=mirror.on_journal_line, modes=(mode_key,), preview=preview)
    starts_before = max(host.ledger.entries, default=0)
    if not preview and host.ledger.in_flight and getattr(host, "local_android", False):
        from .reentry import resume_at_menu
        resume_at_menu(host, emit_log=emit_log)
    if not preview and strict_rounds and host.ledger.in_flight:
        raise RuntimeError("上局尚未核对结算，请回到游戏菜单后重试")
    if bundle_root == data_root and (bundle_root / "data/multiplayer_profile.json").is_file():
        strategies = RuntimeConfig.load(bundle_root).load_race_strategies("all_261", data_root=data_root)
    else:
        from ..runtime_config import load_resolved_strategies
        strategies = load_resolved_strategies(bundle_root, data_root)
    port, raw_job, loot_meta = _build_mode_job(
        context, host, strategies, mode_key=mode_key, preview=preview, goal=goal,
        use_default_series_goal=use_default_series_goal, protect_rating=protect_rating,
        strategy_override=strategy_override, selection_options=selection_options,
        daily_options=daily_options, daily_event_arg=daily_event_arg, allow_weak=allow_weak,
        cycle=cycle, require_post_lobby=require_post_lobby, on_loot_progress=on_loot_progress,
    )
    midnight_silence = wait_when_parked and not preview
    if hasattr(raw_job, "engine"):
        raw_job.engine.midnight_silence = midnight_silence
    if strict_rounds and not preview and host.start_tap_wrapper is None:
        def send_once(send: Callable[[], bool]) -> bool:
            context.event_start_attempted = True
            return send()
        host.start_tap_wrapper = send_once
    bounded = _BoundedJob(raw_job, host.ledger, max_rounds=max_rounds,
                          wait_when_parked=wait_when_parked, mirror=mirror, strict_rounds=strict_rounds,
                          stats_root=None if preview else data_root,
                          task_slice_minutes=0 if preview else timing["task_slice_minutes"],
                          preempt_at_epoch=0 if preview else timing.get("preempt_at_epoch", 0))
    store = host.folder / ("preview.json" if preview else ("board.json" if wait_when_parked else "bridge_board.json"))
    if not preview and not wait_when_parked and not host.ledger.in_flight:
        clear_single_run_park(store, mode_key)
    daily_goal = wait_when_parked and mode_key != "classic"
    plan = Plan(bounded, priority=10, goal_is_daily=daily_goal and not (bounded.slice_seconds or bounded.preempt_at_epoch))
    campaign = Campaign(
        [plan], host.ledger, host.clock, store,
        restart=None if local_android(context) or getattr(host, "local_android", False) else host.restart,
        stopping=host.stopping, preview=preview, midnight_silence=midnight_silence,
        retry_navigation=navigation_retry(port, (daily_options or {}).get("ticket_refiller")),
        ladders=ladders(conflict=conflict, retry_refused=retry_refused), journal=host.journal,
    )
    mirror.log("正在预演，不发车" if preview else "开始比赛任务，已识别的奖励会计入统计")
    report = campaign.run(seconds=(bridge_hours(max_rounds) if hours is None else max(0.1, float(hours))) * HOUR)
    new_starts = [e for eid, e in host.ledger.entries.items()
                  if eid > starts_before and e.job == mode_key and e.phase not in ("cancelled", "rejected")]
    if preview and new_starts:
        raise RuntimeError("状态机预演出现异常发车账本记录")
    ok, code = map_bridge_stop_code(report, bounded.terminal_result, bounded.played_rounds,
                                    preview=preview, max_rounds=max_rounds)
    if not ok and report.status == "halted":
        report_stop(host, mode_key, report)
    if mode_key == "daily.loot":
        journal_loot_result(host, report.status, bounded, len(new_starts), loot_meta)
    else:
        host.journal("round_report", mode=mode_key, status=report.status, result=bounded.terminal_result,
                     starts_sent=len(new_starts), rounds_settled=bounded.played_rounds, race_in_flight=host.ledger.in_flight)
    empty = (bounded.terminal_result or report.status) == "empty"
    pool = (getattr(port, "_column_memory", None) or getattr(host, "_trial_memory", None)) if empty else None
    return BridgeSummary(
        completed_runs=bounded.played_rounds, fuel_exhausted=empty,
        next_fuel_ready_at=fuel_ready_at(pool, mode_key, data_root) if empty else None,
        ok=ok, status_code=code, terminal=bounded.terminal_result or report.status,
        booked_rounds=bounded.booked_rounds, played_rounds=bounded.played_rounds,
        booked_coins=bounded.booked_coins, starts_sent=len(new_starts),
        report=report, facts=dict(bounded.terminal_facts),
        engine_dir=str(host.folder.relative_to(data_root).as_posix()) if host.folder.is_relative_to(data_root) else str(host.folder),
        port_error=dict(getattr(port, "last_error_facts", None) or {}), loot_meta=loot_meta,
        settled_facts=tuple(row.facts for row in bounded.history if row.result in ("round", "uncredited")),
        race_in_flight=host.ledger.in_flight, session=f"engine-{time.time_ns()}",
    )


def _desktop_result(context, root, summary, label, evidence, *, note=None, daily_ok=False, **payload):
    from ..mp_runtime import _emit_mp_gui_log
    from ..player_workflow import current, gui_stop, reported_stop, stage

    if payload:
        payload.update(engine="state_machine", status=summary.status_code, terminal=summary.terminal,
                       completed_rounds=summary.booked_rounds, starts_race=summary.starts_sent > 0,
                       coins_earned=summary.booked_coins, facts=summary.facts)
        try:
            atomic_json(Path(root) / evidence, payload)
        except OSError:
            pass
    stage(label, reason=summary.status_code, evidence=evidence, completed=summary.booked_rounds)
    if summary.ok or daily_ok:
        if payload:
            _emit_mp_gui_log(context, gui_stop("多人上" if note else label, summary.status_code, note or ""))
        reported_stop.set(summary.status_code)
        return not bool(context.tasker.stopping)
    if (state := current.get()) is not None:
        state["reason"] = summary.status_code
        if note:
            state["evidence"] = f"{summary.engine_dir}/journal.jsonl"
    return False


def run_desktop_mp_classic(context, root: Path, params: Mapping[str, Any], *,
                           strategy: Mapping[str, Any] | None = None) -> bool:
    """Desktop ``MPLoopRunAction`` gray handler."""
    from ..mp_runtime import _emit_mp_gui_log

    live = params.get("allow_start_race") is True
    continuous = live and params.get("repeat_batches") is True and params.get("idle_recovery") is True
    max_rounds = None if continuous else bridge_rounds(params.get("max_rounds", 1))
    summary = execute_bridged_job(
        context, root, mode_key="classic", module_label="多人上",
        preview=not live, max_rounds=max_rounds, wait_when_parked=continuous,
        hours=bridge_hours(max_rounds), goal=classic_goal_from_params(params),
        protect_rating=False, conflict="30m", strategy_override=strategy,
        selection_options=params,
        emit_log=lambda line: _emit_mp_gui_log(context, line),
    )
    return _desktop_result(context, root, summary, "多人上选车与比赛", "debug/mp_loop_run_live.json",
                           note=f"已核账 {summary.booked_rounds} 局" if live else "零发车预演通过",
                           event="ma9_mp_loop_run", max_rounds=max_rounds,
                           engine_report={"status": summary.report.status, "reason": summary.report.reason})


def run_desktop_mp_series(context, root: Path, settings) -> bool:
    """Desktop ``MPEventRunAction`` gray handler for ``trial`` / ``weekend``."""
    from ..mp_runtime import _emit_mp_gui_log
    from ..mp_workflows import RUN_LENGTHS

    name = settings.event.name.lower()
    mode_key = f"series.{name}"
    live = bool(settings.live)
    max_rounds = None if settings.repeat else bridge_rounds(getattr(settings, "max_rounds", RUN_LENGTHS.get(settings.mode, 1)))
    wait_idle = settings.mode in ("idle", "idle_limit")
    cap_milestone = live and settings.mode in ("milestone", "idle_limit")
    summary = execute_bridged_job(
        context, root, mode_key=mode_key, module_label=settings.event.value,
        preview=not live, max_rounds=max_rounds, wait_when_parked=wait_idle,
        hours=bridge_hours(max_rounds),
        use_default_series_goal=cap_milestone, selection_options=_task_options(mode_key, settings),
        protect_rating=bool(getattr(settings, "protect_rating", False)),
        allow_weak=bool(getattr(settings, "allow_weak", True)),
        emit_log=lambda line: _emit_mp_gui_log(context, line),
    )
    return _desktop_result(context, root, summary, settings.event.value, f"debug/mp_{name}/latest.json",
                           event=settings.event.value, mode=settings.mode)


def run_desktop_daily(context, root: Path, family: str, options) -> bool:
    """Desktop ``DailyLootAction`` and ``TicketEventAction`` gray handler."""
    from ..mp_runtime import _emit_mp_gui_log

    is_loot = family in ("daily_loot", "daily.loot", "loot")
    live = getattr(options, "mode", "preview") == "race"
    max_rounds = bridge_rounds(getattr(options, "rounds", 1)) if live else 1
    if is_loot:
        mode_key, label, ev_arg = "daily.loot", "车辆战利品", "loot"
        d_opts = {"track": getattr(options, "track", "自动识别") or "自动识别"}
    else:
        if getattr(options, "refill", False):
            raise ValueError("state engine daily events never buy or refill tickets")
        ev = str(getattr(options, "event", "condition" if family == "daily_condition" else "cups"))
        mode_key, label, ev_arg = resolve_daily_event_route(ev, family=family)
        d_opts = dict(claim_old=bool(getattr(options, "claim_old", False)),
                      retry_close=bool(getattr(options, "retry_close", False)),
                      car=getattr(options, "hunt_car", None), event_keyword=getattr(options, "event_keyword", None))
    summary = execute_bridged_job(
        context, root, mode_key=mode_key, module_label=label,
        preview=not live, max_rounds=max_rounds, wait_when_parked=False,
        hours=bridge_hours(max_rounds),
        daily_options={**d_opts, **_task_options(mode_key, options)}, daily_event_arg=ev_arg, strict_rounds=True,
        emit_log=lambda line: _emit_mp_gui_log(context, line),
    )
    return _desktop_result(context, root, summary, label, f"{summary.engine_dir}/journal.jsonl",
                           daily_ok=live and summary.terminal in ("empty", "goal", "closed", "missing"))


def run_android_bridged_task(session, task_id: str, opts: Mapping[str, Any], started: float, result_cls) -> Any:
    """Route engine tasks and forward gauntlet options to its separate host runner."""
    conflict = str(opts.get("account_conflict_policy") or opts.get("conflict") or "30m")
    if task_id == "gauntlet":
        return session._run_gauntlet({**opts, **_task_options(task_id, opts)}, started)
    if task_id == "multiplayer":
        from ..basic_cycle import selection_evidence
        ev, live = str(opts.get("event", "classic")), opts.get("mode", "preview") == "race"
        mode_key = "classic" if ev == "classic" else f"series.{ev}"
        label = {"classic": "多人上", "trial": "多人中", "weekend": "多人右"}[ev]
        _, max_rounds = android_bridge_limits(opts)
        if ev == "weekend" and (skipped := skip_closed(session, task_id, opts, started, result_cls)):
            return skipped
        cycle, pilot = getattr(session.context, "basic_cycle", None), getattr(session.context, "mp_single_trial", None)
        over_cap = opts.get("continue_after_milestone") is True or opts.get("stop_rule") == "none"
        goal, use_def_goal = mp_goal_for_android(ev, live=live, cycle=cycle, pilot=pilot, continue_after_milestone=over_cap,
            stop_rule=opts.get("stop_rule"), stop_target_league=opts.get("stop_target_league"))
        sel_opts = {**_task_options(mode_key, opts),
                    "allow_lower_league_fallback": ev == "classic" and opts.get("allow_lower_league_fallback", True) is not False,
                    "allow_rank_fallback": bool(opts.get("allow_rank_fallback")) if "allow_rank_fallback" in opts else False,
                    "rank_fallback_policy": opts.get("rank_fallback_policy"),
                    "rank_fallback_explicit": "allow_rank_fallback" in opts, "auto_enable_td": live,
                    "allow_pass_free_refill": bool(live and opts.get("allow_pass_free_refill") is True),
                    **{k: opts[k] for k in ("car_order", "car_slot_spec", "league_slot_orders", "reward_choices") if opts.get(k)}}
        summary = execute_bridged_job(
            session.context, session.storage.bundle_root, mode_key=mode_key, module_label=label, preview=not live,
            max_rounds=max_rounds, wait_when_parked=False, hours=bridge_hours(max_rounds),
            goal=goal, strict_rounds=cycle is None, retry_refused=opts.get("retry_refused", True) is True,
            use_default_series_goal=use_def_goal, conflict=conflict,
            allow_weak=ev == "trial" and opts.get("allow_weak_fallback", opts.get("allow_weak")) is True,
            selection_options=sel_opts, cycle=cycle, require_post_lobby=live, emit_log=session._emit_log)
        result = format_android_mp_result(session, ev, label, live=live, started=started, summary=summary,
            max_rounds=max_rounds, port_error=getattr(summary, "port_error", None) or {}, cycle=cycle, pilot=pilot,
            evidence_fn=selection_evidence, result_cls=result_cls)
        if (live and summary.facts.get("reason") == "task_slice_reached" and result.ok
                and result.status == "completed" and not result.stop_reason):
            result.stop_reason = result.report["reason"] = "task_slice_reached"
        return result
    def execute(*args, daily_options, **kwargs):
        extra = {k: opts[k] for k in ANDROID_UI_OPTIONS if k in opts}
        if opts.get("mode") != "race":
            extra.pop("allow_pass_free_refill", None)
        if opts.get("event") == "condition" and extra.get("condition_keyword") and not daily_options.get("event_keyword"):
            extra["event_keyword"] = extra["condition_keyword"]
        extra.update(daily_options)
        extra.pop("hunt_all_open", None)  # The shared ticket adapter also copies it for cups and condition.
        extra.update(_task_options(kwargs["mode_key"], daily_options))
        if kwargs["mode_key"] != "daily.loot":
            kwargs["max_rounds"] = 1 if kwargs.get("daily_event_arg") == "hunt_rank" else limit
            kwargs["hours"] = bridge_hours(kwargs["max_rounds"])
        return execute_bridged_job(*args, **kwargs, daily_options=extra)
    if task_id in ("daily_loot", "daily.loot", "loot"):
        return run_android_loot_task(session, opts, started, conflict, execute, result_cls)
    preset, limit = android_bridge_limits(opts)
    return run_android_daily_event_task(session, task_id, preset, started, conflict, execute, result_cls)
