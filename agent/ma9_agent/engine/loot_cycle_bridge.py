"""Adapters connecting ``LootJob`` (`LOOT_CHART`) to ``BasicCycle`` and Android host results.

Keeps ``engine/`` unidirectional: uses duck-typed ``cycle`` / ``on_progress`` callbacks
without importing ``maa``, ``android_host``, ``basic_cycle``, or ``daily_loot``.
"""
from __future__ import annotations

from dataclasses import replace
import time
from typing import Any, Callable, Mapping
from uuid import uuid4

from ..race_limits import android_round_limit
from .bridge_priority_options import sync_bridge_options
from .cycle_bridge import _cancel_expired_cycle_reservation, bridge_hours, bridge_rounds
from .ledger import StartWithheld
from .recovery import Fault, FaultError


_FUEL_REASONS = ("no_car_with_fuel", "no_fuel", "fuel_exhausted", "no_playable_car_found")


class RoundBoundary:
    """One task clock across successive chart runs, never a mid-race deadline."""

    def __init__(self, clock, options, *, loot=False):
        self.clock = clock
        self.started = clock.monotonic()
        self.slice_seconds = float(options.get("task_slice_minutes") or 0) * 60
        self.preempt = float(options.get("preempt_at_epoch") or 0) if loot else 0
        self.rounds_settled = 0

    def reason(self):
        if self.preempt > 0 and time.time() >= self.preempt:
            return "preempt_for_main_fuel"
        if self.rounds_settled and self.slice_seconds > 0 and self.clock.monotonic() - self.started >= self.slice_seconds:
            return "task_slice_reached"
        return None

    def record(self, outcome):
        if outcome.kind == "finished" and outcome.result in ("round", "uncredited"):
            self.rounds_settled += 1


def condition_pool_result(outcome, identity, cooling):
    """Keep per-event evidence when the rotation replaces individual reasons with counts."""
    if outcome.kind != "finished":
        return outcome
    facts = outcome.facts
    if identity and outcome.result in ("goal", "closed", "round"):
        cooling.pop(identity, None)
    if outcome.result != "empty":
        return outcome
    if facts.get("reason") in _FUEL_REASONS:
        cooling[identity] = facts.get("next_fuel_ready_at") or int(time.time()) + 300
    if facts.get("exhausted_events") and not facts.get("reason"):
        if not cooling:
            return replace(outcome, facts=dict(facts, reason="no_eligible_car"))
        facts = dict(facts, reason="no_car_with_fuel", next_fuel_ready_at=min(cooling.values()))
        return replace(outcome, facts=facts)
    return outcome


def solo_fuel_report(summary, payload, limit, context, live):
    """Only a clean, unfinished race request with an empty eligible pool can resume."""
    from .car_picker.column_memory import _MINUTES

    played = int(payload["rounds_settled"])
    result = dict(completed_runs=played, fuel_exhausted=False)
    facts = payload["facts"] or {}
    reason = facts.get("reason")
    cups_cooling = reason == "all_open_cups_finished" and bool(facts.get("exhausted_cup_grades"))
    implicit = reason in (None, "", "empty") and (
        summary.status_code == "selection_failed:no_playable_car_found"
        or played > 0 and summary.status_code in ("completed", "finished"))
    if (not live or summary.report.status != "finished" or payload["race_in_flight"]
            or summary.terminal != "empty" or summary.starts_sent > played
            or limit not in (None, -1) and played >= limit
            or reason not in _FUEL_REASONS and not implicit and not cups_cooling):
        return result

    now = int(time.time())
    grade = facts.get("grade") or facts.get("tier") or payload.get("event")
    pool_ready = facts.get("next_fuel_ready_at") if facts.get("fuel_dry_hunt_keys") else None
    for ready in (pool_ready, getattr(summary, "next_fuel_ready_at", None), facts.get("next_fuel_ready_at"),
                  payload.get("next_fuel_ready_at"), getattr(context, "next_fuel_ready_at", None)):
        if type(ready) in (int, float) and now + 1 <= ready < float("inf"):
            break
    else:
        ready = now + 60 * _MINUTES.get(grade, 5)
    return dict(result, fuel_exhausted=True, next_fuel_ready_at=int(ready))


def _pair_list(raw: Any) -> list[int] | None:
    if isinstance(raw, (tuple, list)) and len(raw) == 2 and all(type(v) is int for v in raw):
        return [raw[0], raw[1]]
    return None


def _car_label(facts: Mapping[str, Any]) -> str:
    sel = facts.get("selection") if isinstance(facts.get("selection"), Mapping) else {}
    for candidate in (sel.get("vehicle_title"), sel.get("vehicle_id"), facts.get("vehicle_title")):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    score = facts.get("car_score") or facts.get("score")
    return f"D({score})" if type(score) is int else "D"


def _wallet_from_facts(facts: Mapping[str, Any]) -> list[int] | None:
    for key in ("after", "balance", "before"):
        if pair := _pair_list(facts.get(key)):
            return pair
    blue, coins = facts.get("blue_tokens"), facts.get("coins")
    return [blue, coins] if type(blue) is int and type(coins) is int else None


def _report_progress(state: dict[str, Any], on_progress: Callable[..., Any] | None) -> None:
    # Android verifies the final report against the last callback, including the rate.
    # Freeze the rate at settlement, never recompute it after navigation or a pause.
    elapsed = time.monotonic() - state["started"]
    rate = round(3600 * state["earned"] / elapsed) if elapsed >= 1 else 0
    state["coins_per_hour"] = rate
    if callable(on_progress):
        on_progress(state["session_id"], state["settled"], state["earned"], rate)


def make_loot_cycle_hooks(
    cycle: Any,
    host: Any,
    *,
    session_id: str,
    on_progress: Callable[..., Any] | None = None,
) -> tuple[Callable[..., str | None], Callable[[Mapping[str, Any]], None], dict[str, Any]]:
    """Bind ``BasicCycle`` authorize/send/settle callbacks to ``LootJob`` + ``StartLedger``."""
    on_settled, state = make_loot_progress_hook(session_id=session_id, on_progress=on_progress, cycle=cycle)
    prev_veto = host.ledger.veto

    def ledger_veto() -> str | None:
        if reason := prev_veto():
            return reason
        if cycle.expired():
            if getattr(cycle, "active_start", None) and not getattr(cycle, "delivered", False):
                cycle.cancel_expired_start()
            return "cycle_deadline"
        return None

    def before_launch(_lobby: Mapping[str, Any], _picked: Any, _detail_facts: Mapping[str, Any],
                      balance: tuple[int | None, int | None] | None) -> str | None:
        if getattr(cycle, "emergency_reason", None) is not None:
            return "cycle_emergency_stop"
        if callable(getattr(cycle, "poll_finish", None)) and cycle.poll_finish():
            return "cycle_finish_requested"
        if callable(getattr(cycle, "target_reached", None)) and cycle.target_reached():
            return "cycle_target_reached"
        if cycle.expired():
            return "cycle_deadline"
        if getattr(cycle, "active_start", None) is not None or getattr(cycle, "suspected_start", False):
            return "cycle_unsettled_start"
        balance_pair = tuple(balance) if balance is not None else (None, None)
        if not cycle.authorize_loot(balance_pair, state["settled"]):
            return "cycle_deadline"
        if state["first_wallet"] is None:
            state["first_wallet"] = _pair_list(balance_pair)
        return None

    def wrap_start_tap(send_fn: Callable[[], bool]) -> bool:
        if cycle.expired():
            _cancel_expired_cycle_reservation(cycle, host, "cycle_deadline")
            raise StartWithheld("not_sent:cycle_deadline")
        sent = bool(cycle.send_start(send_fn))
        if not sent and not getattr(cycle, "delivered", False):
            why = "cycle_deadline" if cycle.expired() else "cycle_tap_withheld"
            _cancel_expired_cycle_reservation(cycle, host, why)
            raise StartWithheld(f"not_sent:{why}")
        return sent

    host.ledger.veto = ledger_veto
    host.start_tap_wrapper = wrap_start_tap
    return before_launch, on_settled, state


def make_loot_progress_hook(
    *,
    session_id: str,
    on_progress: Callable[..., Any] | None = None,
    cycle: Any = None,
) -> tuple[Callable[[Mapping[str, Any]], None], dict[str, Any]]:
    """Forward only the booked race coins, even when the wallet also received a reward pack."""
    state: dict[str, Any] = {
        "session_id": session_id,
        "started": time.monotonic(),
        "coins_per_hour": 0,
        "unknown_coin_rounds": 0,
        "settled": 0,
        "earned": 0,
        "first_wallet": None,
        "last_wallet": None,
    }

    def on_settled(out_facts: Mapping[str, Any]) -> None:
        after = _pair_list(out_facts.get("after"))
        before = _pair_list(out_facts.get("before"))
        gain = out_facts.get("coins")
        unknown = type(gain) is not int or gain < 0 or out_facts.get("coins_known") is False
        if state["first_wallet"] is None:
            state["first_wallet"] = before
        state["last_wallet"] = after
        state["settled"] += 1
        if unknown:
            state["unknown_coin_rounds"] += 1
        else:
            state["earned"] += gain
        if cycle is not None:
            race_coins = None if unknown else out_facts.get("coins_earned")
            cycle.settled_loot(tuple(after or (None, None)), state["settled"], state["earned"], session=session_id,
                               race_coins=race_coins if type(race_coins) is int else None)
        _report_progress(state, on_progress)

    return on_settled, state


def build_bridged_loot_job(
    host: Any,
    strategies: Any,
    *,
    daily_options: Mapping[str, Any] | None,
    preview: bool,
    cycle: Any,
    on_progress: Callable[..., Any] | None,
) -> tuple[Any, Any, dict[str, Any]]:
    """Construct ``LootHost`` + ``LootJob`` wired to ``BasicCycle`` or standalone progress."""
    from .loot_flow import LootJob
    from .loot_host import LootHost

    loot_sid = f"eng-loot-{int(time.time() * 1000)}-{uuid4().hex[:6]}"

    def confirmed(sid, rounds, coins, rate):
        if callable(on_progress):
            on_progress(sid, rounds, coins, rate)
            host.journal("loot_progress", session=sid, rounds_settled=rounds, coins_earned=coins,
                         coins_per_hour=rate, unknown_coin_rounds=meta["unknown_coin_rounds"])

    before_launch = None
    if cycle is not None and not preview:
        before_launch, on_settled, meta = make_loot_cycle_hooks(
            cycle, host, session_id=loot_sid, on_progress=confirmed,
        )
    else:
        on_settled, meta = make_loot_progress_hook(session_id=loot_sid, on_progress=confirmed)
    port = LootHost(host, strategies, options=dict(daily_options or {}))
    meta["last_route"] = port.route_info
    job = LootJob(
        host.gateway, host.clock, port, name="daily.loot", preview=preview,
        before_launch=before_launch, on_settled=on_settled, journal=host.journal,
    )
    # The bounded job retains the previous successful result when a newer round fails.
    meta["uncredited"] = job.uncredited
    return port, job, meta


def _loot_selection_receipt(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    bal = _wallet_from_facts(facts)
    fuel = facts.get("fuel")
    if type(fuel) is not int or fuel <= 0:
        return None
    return {
        "car": _car_label(facts),
        "fuel": fuel,
        "tickets": 0,
        "blue": bal[0] if bal else None,
        "coins": bal[1] if bal else None,
    }


def journal_loot_result(host, status: str, job, starts: int, meta: Mapping[str, Any]) -> None:
    terminal = job.terminal_result or status
    host.journal("loot_report", status=status, result=terminal, starts_sent=starts,
                 rounds_settled=job.played_rounds, coins_earned=job.booked_coins,
                 unknown_coin_rounds=meta.get("unknown_coin_rounds", 0),
                 coins_per_hour=meta.get("coins_per_hour", 0), race_in_flight=host.ledger.in_flight)


def format_android_loot_result(
    session: Any,
    label: str,
    *,
    live: bool,
    rounds: int,
    started: float,
    summary: Any,
    result_cls: Any,
) -> Any:
    """Convert ``BridgeSummary`` for ``daily.loot`` into ``BasicCycle`` & Android compatible result."""
    elapsed = time.monotonic() - started
    meta = dict(getattr(summary, "loot_meta", None) or {})
    sid = str(meta.get("session_id") or f"eng-loot-{int(time.time() * 1000)}-{uuid4().hex[:6]}")
    facts = dict(summary.facts or {})
    term = str(summary.terminal or "")
    # The ledger projects the latest phase per id. An old unresolved line may already be closed.
    has_unresolved = bool(getattr(summary, "race_in_flight", False))
    played = max(summary.booked_rounds, getattr(summary, "played_rounds", 0))
    bal_before = meta.get("first_wallet") or _pair_list(facts.get("before"))
    if live and summary.starts_sent:
        bal_after = meta.get("last_wallet") or _pair_list(facts.get("after"))
    else:
        bal_after = meta.get("last_wallet") or _wallet_from_facts(facts)
    limit_reason: str | None = None
    if term == "cycle_withheld":
        limit_reason = str(facts.get("phase") or "cycle_deadline")
    elif term == "withheld" and "cycle_" in str(facts.get("reason")):
        limit_reason = str(facts.get("reason")).removeprefix("not_sent:")
    elif term in ("empty", "closed", "missing"):
        limit_reason = str(facts.get("reason") or term)

    payload: dict[str, Any] = {
        "engine": "state_machine",
        "mode": "race" if live else "select",
        "session": sid,
        "sessions": [sid],
        "log_dir": sid,
        "status_code": summary.status_code,
        "terminal": term,
        "rounds_requested": rounds,
        "rounds_settled": played,
        "coins_earned": summary.booked_coins,
        "unknown_coin_rounds": meta.get("unknown_coin_rounds", 0) + played - summary.booked_rounds,
        "coins_known": meta.get("unknown_coin_rounds", 0) == 0 and played == summary.booked_rounds,
        "coins_per_hour": meta.get("coins_per_hour", 0),
        "starts_sent": summary.starts_sent,
        "facts": facts,
        "race_in_flight": has_unresolved,
        "balance_before": bal_before,
        "balance_after": bal_after,
        "wallet_breaks": [],
        "limit_reason": limit_reason,
        "last_route": dict(meta.get("last_route") or {}),
    }
    payload.update(solo_fuel_report(summary, payload, rounds, getattr(session, "context", None), live))
    if not live:
        payload["loot_selection"] = _loot_selection_receipt(facts)

    return _finalize_loot_result(summary, payload, meta, label, live, elapsed, result_cls)


def _confirmed_rounds(payload):
    rounds, unknown, coins = payload["rounds_settled"], payload["unknown_coin_rounds"], payload["coins_earned"]
    if not rounds:
        return "尚无已确认的完赛记录"
    if rounds == unknown:
        return f"已完成 {rounds} 局，金币数未确认"
    if unknown:
        return f"已完成 {rounds} 局，已确认金币 +{coins}，另有 {unknown} 局金币数未确认"
    return f"已完成 {rounds} 局（金币 +{coins}）"


def _page_exit(summary, has_unresolved):
    reason = (getattr(summary, "port_error", None) or {}).get("phase")
    if not has_unresolved and summary.report.status in ("failed", "halted"):
        for code in ("loot_ticket_not_free", "loot_selection_unconfirmed", "loot_car_mismatch", "car_not_ready",
                     "chosen_car_not_identified", "loot_detail_unconfirmed", "start_not_ready"):
            if code in str(summary.report.reason):
                reason = code
    page_error = {
        "loot_car_mismatch": "两次读取的车辆数据不一致，已停在详情页，未重复选车",
        "car_not_ready": "请检查剩余油量和智能驾驶开关，已停止发车",
        "chosen_car_not_identified": "未能识别所选车辆，已保留详情页",
        "loot_detail_unconfirmed": "车辆详情未核实，已停止重复选车",
        "start_not_ready": "发车条件未核实，已停止重复选车",
        "loot_ticket_not_free": "未能核实本场为 0 票，已停在赛事详情页",
        "loot_selection_unconfirmed": "已定位战利品卡片，但标题或入口未核实，已停止滑动",
        "gallery_risk": "赛事列表出现疑似价格或确认提示，已停止滑动",
        "gallery_uncertain": "未能确认赛事列表，已停止滑动",
        "gallery_input_unconfirmed": "赛事列表滑动未送达，请检查触控权限",
        "garage_cards_unreadable": "已进入选车页，但未能读到车辆卡片，请检查画面遮挡",
    }.get(reason)
    return reason, page_error


def _finalize_loot_result(summary, payload, meta, label, live, elapsed, result_cls):
    """Preserve settlement totals on every exit, including a missing route or unreadable progress."""
    term, facts = payload["terminal"], payload["facts"]
    has_unresolved, limit_reason = payload["race_in_flight"], payload["limit_reason"]
    if summary.report.status == "stopped":
        return result_cls(True, "daily_loot", "stopped", f"{label} · 已按指令安全停止", "stopped", elapsed, payload)
    reason, page_error = _page_exit(summary, has_unresolved)
    if page_error and not has_unresolved:
        return result_cls(False, "daily_loot", "safety_stopped", f"{label} · {page_error}", reason, elapsed, payload)
    if limit_reason == "cycle_emergency_stop":
        return result_cls(False, "daily_loot", "safety_stopped", f"{label} · 轮转触发急停，未发车",
                          "cycle_emergency_stop", elapsed, payload)
    if limit_reason == "cycle_unsettled_start":
        payload["suspected_start"] = True
        return result_cls(False, "daily_loot", "safety_stopped", f"{label} · 前局发车未核账闭环，安全停机",
                          "cycle_unsettled_start", elapsed, payload)
    if not live and term == "preview" and summary.starts_sent == 0 and payload.get("loot_selection"):
        return result_cls(True, "daily_loot", "completed", f"{label} · 预演完成，未发车", None, elapsed, payload)
    if not live and not has_unresolved and summary.starts_sent == 0 and term in ("missing", "empty", "closed"):
        preview_msg = {
            "missing": "预演未在当前列表找到 0 票战利品入口（0 发车）",
            "empty": "预演未找到有油可用车辆（0 发车）",
            "closed": "预演时当前战利品赛事未开放（0 发车）",
        }[term]
        return result_cls(True, "daily_loot", "skipped", f"{label} · {preview_msg}", None, elapsed, payload)
    if live and (has_unresolved or summary.report.status in ("failed", "halted")):
        reason = summary.report.reason or summary.status_code
        payload["suspected_start"] = has_unresolved
        message = "本局仍在进行，请先确认游戏画面" if has_unresolved else "本轮已停止，请检查当前画面"
        return result_cls(False, "daily_loot", "safety_stopped", f"{label} · {message}",
                          reason, elapsed, payload)
    if live and term == "goal" and facts.get("reason") in ("preempt_for_main_fuel", "task_slice_reached"):
        reason = payload["reason"] = payload["limit_reason"] = facts["reason"]
        note = "主力已回油" if reason == "preempt_for_main_fuel" else "已到轮转时间"
        return result_cls(True, "daily_loot", "completed", f"{label} · {_confirmed_rounds(payload)}，{note}",
                          reason, elapsed, payload)
    if live and payload["rounds_settled"] > 0:
        text = f"{label} · {_confirmed_rounds(payload)}"
        return result_cls(True, "daily_loot", "completed", text, None, elapsed, payload)
    is_clean_skip = term in ("empty", "closed", "missing", "goal", "cycle_withheld") or (
        term == "withheld" and "cycle_" in str(facts.get("reason"))
    )
    if live and not has_unresolved and summary.booked_rounds == 0 and is_clean_skip:
        message = {
            "missing": "未找到每日车辆战利品卡片",
            "empty": "车库中未找到有油且可参赛的车辆",
            "closed": "当前战利品赛事未开放",
            "goal": "本轮目标已达成",
        }.get(term, "已到本轮停止条件")
        return result_cls(True, "daily_loot", "skipped", f"{label} · {message}，本次未发车",
                          limit_reason if term == "missing" else None, elapsed, payload)
    reason = summary.report.reason or summary.status_code
    if has_unresolved:
        payload["suspected_start"] = True
    return result_cls(False, "daily_loot", "safety_stopped", f"{label} · 暂时无法确认进度，已停止", reason, elapsed, payload)


_PASS_GRANT = object()
_TASK_SOURCE = object()


def android_bridge_limits(opts):
    """Validate the Android preset independently of the engine's custom count."""
    try:
        return opts, bridge_rounds(android_round_limit(opts))
    except ValueError:
        # Older hosts reject large custom counts. Keep every other preset check.
        custom = opts.get("custom_rounds")
        if opts.get("mode") != "race" or type(custom) is not int or custom < 1:
            raise
    preset = dict(opts)
    del preset["custom_rounds"]
    android_round_limit(preset)
    # The daily adapter understands the available-resources preset. The bridge
    # supplies the actual finite limit to the job, keeping hunt_rank single-run.
    preset.update(rounds=-1, run_limit="available")
    preset[_TASK_SOURCE] = opts
    return preset, bridge_rounds(custom)


def daily_task_options(opts, task_id, event, data_root):
    """Keep one ticket service per task, including reconnects and grade changes."""
    from ..event_refill import ticket_refill_for
    from .cups_rotation import ALL_CUP_GRADES, selected_grades

    opts = opts.get(_TASK_SOURCE, opts)  # Bind refill counters to the original task, never to a preset copy.
    keys = ("car", "hunt_car", "target_car", "car_name", "event_keyword", "condition_keyword", "keyword",
            "car_order", "car_slot_spec", "cup_grades", "cups_continue_for_packs")
    options = {key: opts[key] for key in keys if opts.get(key)}
    if opts.get("mode") != "race":
        return options
    for key in ("hunt_all_open", "task_slice_minutes"):
        if key in opts:
            options[key] = opts[key]
    for flag in ("allow_free_fuel_fast_forward", "allow_pass_free_refill", "hunt_stop_on_finite_done"):
        if opts.get(flag) is True:
            options[flag] = True
    if "ticket_refill" in opts:
        service = ticket_refill_for(opts, task_id, event, data_root)
    elif options.get("allow_pass_free_refill"):
        # Free mode permits zero paid refills. The pass policy separately caps free tickets at one.
        route = event.strip()
        if route.upper() in ALL_CUP_GRADES:
            route = "cups_all" if selected_grades(options) else route.upper()
        else:
            route = "cups_all" if route.lower() == "cups" else route.lower()
        grant = dict(mode="race", event=route, ticket_refill=dict(event=route, mode="free", limit=0))
        if isinstance(opts, dict):
            grant = opts.setdefault(_PASS_GRANT, grant)
        service = ticket_refill_for(grant, "daily_events" if task_id == "daily_condition" else task_id, route, data_root)
    else:
        return options
    options["ticket_refiller"] = service
    return options


def run_android_loot_task(
    session: Any,
    opts: Mapping[str, Any],
    started: float,
    conflict: str,
    execute_fn: Callable[..., Any],
    result_cls: Any,
) -> Any:
    """Run Android ``daily_loot`` via ``LOOT_CHART`` with ``BasicCycle`` round/progress pass-through."""
    sync_bridge_options(opts, getattr(session.storage, "data_root", None))
    mode = str(opts.get("mode", "select")).strip().lower()
    live = mode == "race"
    sink = live and opts.get("credit_sink_mode") is True
    raw = opts.get("custom_rounds")
    if raw is None:
        raw = -1 if sink else opts.get("rounds", 1)
    max_rounds = bridge_rounds(raw) if live else 1
    rounds = -1 if max_rounds is None else max_rounds
    label = "车辆战利品"
    cycle = getattr(session.context, "basic_cycle", None)
    hours = bridge_hours(max_rounds)
    if cycle is not None and live and getattr(cycle, "duration", 0):
        hours = min(hours, max(0.05, float(cycle.remaining()) / 3600.0))
    loot_opts: dict[str, Any] = {"track": str(opts.get("track", "自动识别") or "自动识别")}
    if sink:
        loot_opts["credit_sink_mode"] = True
    if live:
        for key in ("preempt_at_epoch", "task_slice_minutes"):
            if key in opts:
                loot_opts[key] = opts[key]
    if opts.get("car_order"):
        loot_opts["car_order"] = opts["car_order"]
    if opts.get("car_slot_spec"):
        loot_opts["car_slot_spec"] = str(opts["car_slot_spec"])
    loot_opts["allow_pass_free_refill"] = live and opts.get("allow_pass_free_refill") is True
    if live and opts.get("allow_free_fuel_fast_forward") is True:
        loot_opts["allow_free_fuel_fast_forward"] = True
    summary = execute_fn(
        session.context, session.storage.bundle_root, mode_key="daily.loot", module_label=label,
        preview=not live, max_rounds=max_rounds, wait_when_parked=False, hours=hours, strict_rounds=live,
        conflict=conflict, daily_options=loot_opts,
        daily_event_arg="loot", cycle=cycle,
        on_loot_progress=getattr(session, "_loot_progress_fn", None),
        emit_log=session._emit_log,
    )
    return format_android_loot_result(
        session, label, live=live, rounds=rounds, started=started, summary=summary,
        result_cls=result_cls,
    )
