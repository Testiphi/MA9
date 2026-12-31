"""Adapters connecting ``MultiplayerJob`` to ``BasicCycle``, ``_FullScorePreview``, and batch reports.

Keeps ``engine/`` unidirectional: uses duck-typed ``cycle`` / ``pilot`` callbacks and pure
evidence projection without importing ``maa``, ``android_host``, ``runtime_action``, or
legacy workflow loops.
"""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import time
from typing import Any, Callable, Mapping
from uuid import uuid4

from ..cycle_policy import AVAIL_CONFIRMED_NO_FUEL
from ..models import League
from ..screen_risk import CHANNEL_CONSENT_PAUSE_PROMPT, SYSTEM_SHADE_PAUSE_PROMPT
from ..mp_car_policy import FULL_AND_LEAGUE, _coerce_league
from ..mp_control import stopping
from ..mp_event_pool import Event
from ..mp_event_screen import CLASSIC_LIMIT, LIMITS
from ..mp_stats import atomic_json
from .campaign import Report
from .dashboard_diag import human_stop_advice
from .ledger import ARMED, StartWithheld
from .mp_flow import Goal, Selection


def bridge_rounds(raw: int | str | None) -> int | None:
    if raw is not None and type(raw) not in (int, str):
        raise ValueError("invalid race count")
    count = -1 if raw is None else int(raw)
    if count < 1 and count != -1:
        raise ValueError("invalid race count")
    return None if count == -1 else min(count, 9999)


def bridge_hours(rounds: int | None) -> float:
    return 8760.0 if rounds in (None, -1) else min(8760.0, max(24.0, rounds * 0.5))


def _takeover_message(reason):
    return next((prompt for prompt in (SYSTEM_SHADE_PAUSE_PROMPT, CHANNEL_CONSENT_PAUSE_PROMPT)
                 if prompt in reason), None)


def map_bridge_stop_code(report: Report, terminal: str, booked_rounds: int, *, preview: bool,
                         max_rounds: int | None) -> tuple[bool, str]:
    """Translate ``Campaign`` ``Report`` and job terminal tag into player stop codes."""
    if report.status == "stopped":
        return False, "stopped"
    if terminal == "league_out_of_scope":
        return False, "league_out_of_scope"
    if report.status == "halted":
        if _takeover_message(report.reason):
            return False, "stop_safety_blocked"
        low = report.reason.lower()
        if low.startswith("input:") or "input_channel" in low:
            return False, "input_channel_disconnected"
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


def clear_single_run_park(store: Path, job_name: str) -> None:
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


def classic_goal_from_params(params: Mapping[str, Any]) -> Goal:
    """Translate ``stop_rule`` and optional ``allowed_leagues`` into an engine ``Goal``."""
    allowed = frozenset(str(x) for x in (params.get("allowed_leagues") or ()))
    if not params.get("allow_start_race", False):
        return Goal(allowed_leagues=allowed)
    rule = str(params.get("stop_rule") or "none")
    milestone = rating = rank = None
    combine = "any"
    leagues: set[str] = set()
    if rule in ("series_full", "series_full_or_legend", FULL_AND_LEAGUE):
        milestone = CLASSIC_LIMIT
        if rule == "series_full_or_legend":
            leagues.add("传奇")
        elif rule == FULL_AND_LEAGUE:
            combine = "milestone_and_league"
    elif rule == "target_milestone":
        milestone = params.get("stop_target_milestone")
    elif rule == "target_rating":
        rating = params.get("stop_target_rating")
    elif rule == "target_rank":
        rank = params.get("stop_target_rank")
    if rule in ("target_league", "league_or_rank", "league_and_rank", FULL_AND_LEAGUE):
        if tgt := _coerce_league(params.get("stop_target_league")):
            leagues.update(lg.label for lg in League if int(lg) >= int(tgt))
        elif raw_lg := params.get("stop_target_league"):
            leagues.add(str(raw_lg))
    if rule in ("league_or_rank", "league_and_rank"):
        rank = params.get("stop_target_rank")
        if rule == "league_and_rank":
            combine = "league_and_rank"
    return Goal(
        milestone=milestone if type(milestone) is int else None,
        rating=rating if type(rating) is int else None,
        rank=rank if type(rank) is int else None,
        leagues=frozenset(leagues),
        allowed_leagues=allowed,
        combine=combine,
    )


def _evidence_row_and_stats(event: str, lobby: Mapping[str, Any], sel_facts: Mapping[str, Any],
                            detail_facts: Mapping[str, Any], balance: tuple[int, int] | None) -> tuple[dict, dict]:
    """Project verified engine ``lobby`` + ``selection`` + ``detail`` into ``selection_evidence`` schema."""
    blue, coins = balance if balance is not None else (lobby.get("blue_tokens"), lobby.get("coins"))
    if event == "classic":
        raw = sel_facts.get("raw") or {}
        perf = dict(raw.get("performance") or {})
        card = dict(raw.get("card") or {})
        if not card.get("vehicle_title") and perf.get("model"):
            card["vehicle_title"] = perf["model"]
        score = detail_facts.get("score") if detail_facts.get("score") is not None else perf.get("rating")
        detail = dict(
            playable=bool(detail_facts.get("playable")),
            title_match=True,
            touchdrive_on=detail_facts.get("touchdrive") is True,
            fuel_cur=detail_facts.get("fuel"),
            fuel_max=detail_facts.get("tank"),
            rating=score,
            performance=perf,
            model_and_rating_match=bool(perf.get("model") and score == perf.get("rating")),
            blocked_reason=detail_facts.get("blocked"),
        )
        lobby_dict = dict(
            league=lobby.get("league"), rating=lobby.get("rating"),
            milestone_score=lobby.get("milestone"), on_intro_screen=True, unranked=False,
        )
        player_lg = lobby.get("league")
        selection = dict(
            status="selected_ready", league=sel_facts.get("league") or player_lg,
            card=card, performance=perf, detail=detail,
        )
        weak = bool(raw.get("lower_league_fallback"))
    else:
        lobby_dict = dict(sel_facts.get("lobby_dict") or {
            "title": lobby.get("title"),
            "league": lobby.get("raw_league") or lobby.get("league"),
            "rating": lobby.get("rating"),
            "milestone_score": lobby.get("milestone"),
            "unranked": bool(lobby.get("unranked")),
            "on_intro_screen": True,
        })
        title = sel_facts.get("vehicle_title") or ""
        score = sel_facts.get("rating")
        vid = sel_facts.get("vehicle_id")
        access = sel_facts.get("access")
        perf = dict(model=title, rating=score)
        card = dict(vehicle_title=title, vehicle_id=vid, access=access, rating=score)
        detail = dict(
            playable=bool(detail_facts.get("playable")),
            title_match=bool(title),
            touchdrive_on=detail_facts.get("touchdrive") is True,
            fuel_cur=detail_facts.get("fuel"),
            fuel_max=detail_facts.get("tank"),
            rating=detail_facts.get("score") or score,
            vehicle_id=vid,
            access=access,
            blocked_reason=detail_facts.get("blocked"),
        )
        player_lg = "未排名" if lobby_dict.get("unranked") else lobby_dict.get("league")
        selection = dict(status="selected_ready", league=sel_facts.get("league") or player_lg,
                         card=card, performance=perf)
        weak = bool(sel_facts.get("weak_fallback"))
    row = dict(
        lobby=lobby_dict, player_league=player_lg, selection=selection,
        detail_check=detail, final_detail=dict(detail), preview_final_verified=True,
        weak_fallback=weak, lower_league_fallback=weak if event == "classic" else False,
        start_attempted=False, start_sent=False,
    )
    stats = dict(blue_tokens_start=blue, coins_start=coins, start_operations=0, matches_completed=0)
    return row, stats


def _cancel_expired_cycle_reservation(cycle: Any, host: Any, reason: str = "cycle_deadline") -> None:
    """Release an undelivered ``BasicCycle`` reservation and close any ``ARMED`` ledger entry."""
    if getattr(cycle, "active_start", None) and not getattr(cycle, "delivered", False):
        if cycle.expired():
            cycle.cancel_expired_start()
    if host.ledger.current is not None and host.ledger.current.phase == ARMED:
        host.ledger.cancel_unsent(f"not_sent:{reason}")


def make_cycle_hooks(cycle: Any, host: Any, event: str) -> tuple[Callable[..., str | None], Callable[..., bool]]:
    """Build ``before_launch`` and ``start_tap_wrapper`` binding ``BasicCycle`` to ``StartLedger``."""
    prev_veto = host.ledger.veto

    def ledger_veto() -> str | None:
        if reason := prev_veto():
            return reason
        if cycle.expired():
            if getattr(cycle, "active_start", None) and not getattr(cycle, "delivered", False):
                cycle.cancel_expired_start()
            return "cycle_deadline"
        return None

    def before_launch(lobby: Mapping[str, Any], picked: Selection, detail_facts: Mapping[str, Any],
                      balance: tuple[int, int]) -> str | None:
        if getattr(cycle, "active_start", None) is not None or getattr(cycle, "suspected_start", False):
            return "cycle_unsettled_start"
        row, stats = _evidence_row_and_stats(event, lobby, picked.facts, detail_facts, balance)
        return cycle.authorize_mp(event, row, stats)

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
    return before_launch, wrap_start_tap


def mp_goal_for_android(event: str, *, live: bool, cycle: Any, pilot: Any,
                        continue_after_milestone: bool = False,
                        stop_rule: str | None = None,
                        stop_target_league: str | None = None) -> tuple[Goal, bool]:
    """Resolve ``(goal, use_default_series_goal)`` for Android & ``BasicCycle`` single-round runs."""
    if pilot is not None or (cycle is not None and getattr(cycle, "protected", False)):
        return Goal(), False
    over_cap = bool(continue_after_milestone) and cycle is None
    if event == "classic":
        if live and cycle is None and stop_rule == "target_league" and stop_target_league:
            g = classic_goal_from_params({
                "allow_start_race": True,
                "stop_rule": "target_league",
                "stop_target_league": stop_target_league,
            })
            return Goal(leagues=g.leagues, optional_milestone=True), False
        has_cap = (live and not over_cap) or (cycle is not None and getattr(cycle, "preview", False))
        return (Goal(milestone=CLASSIC_LIMIT, optional_milestone=True) if has_cap else Goal()), False
    ev = Event.TRIAL if event == "trial" else Event.WEEKEND
    has_cap = (live and not over_cap) or (cycle is not None and getattr(cycle, "preview", False))
    return (Goal(milestone=LIMITS[ev], optional_milestone=True) if has_cap else Goal()), has_cap


def _standing_dict(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    src = raw or {}
    ms = src.get("milestone") if "milestone" in src else src.get("milestone_score")
    lg = src.get("raw_league") or src.get("league")
    return {"league": lg, "rating": src.get("rating"), "milestone_score": ms, "title": src.get("title")}


def _build_settled_stats(sid: str, facts: Mapping[str, Any], *, started: bool, booked: int) -> dict[str, Any]:
    lobby = facts.get("lobby") or {}
    post = facts.get("post_lobby") or {}
    before = facts.get("before") or (lobby.get("blue_tokens"), lobby.get("coins"))
    after = facts.get("after") or (post.get("blue_tokens"), post.get("coins"))
    r0, r1 = lobby.get("rating"), post.get("rating")
    delta = (r1 - r0) if (type(r0) is int and type(r1) is int) else None
    ms0 = lobby.get("milestone")
    ms1 = post.get("milestone") if post.get("milestone") is not None else ms0
    coins = facts.get("coins") if type(facts.get("coins")) is int else 0
    sampled = bool(before and after and None not in before and None not in after)
    spent = max(0, before[0] - after[0]) if sampled else 0
    return dict(
        session_id=sid, start_operations=int(started), matches_completed=int(booked),
        balance_confidence="sampled" if sampled else "unknown", blue_tokens_spent=spent,
        blue_tokens_start=before[0] if before else None, coins_start=before[1] if before else None,
        blue_tokens_latest=after[0] if after else None, coins_latest=after[1] if after else None,
        coins_earned=coins, coins_earned_settlement=facts.get("coins_earned"),
        rating_start=r0, rating_latest=r1, rating_delta=delta,
        milestone_score_start=ms0, milestone_score_latest=ms1,
    )


def _format_mp_skip(event: str, label: str, sid: str, term: str, facts: Mapping[str, Any],
                    err_avail: Any, elapsed: float, base: dict[str, Any], result_cls: Any) -> Any:
    """Format zero-start skipped or cycle-withheld outcomes."""
    if term == "cycle_withheld" or (term == "withheld" and "cycle_" in str(facts.get("reason"))):
        raw_reason = str(facts.get("phase") or facts.get("reason") or "cycle_deadline")
        phase = raw_reason.removeprefix("not_sent:")
        if phase == "cycle_emergency_stop":
            return result_cls(False, "multiplayer", "safety_stopped", f"{label} · 轮转触发急停，未发车",
                              phase, elapsed, base)
        base.update(phase=phase, stats=dict(session_id=sid, start_operations=0, matches_completed=0))
        message = "已按请求收尾，未开始下一局" if phase == "cycle_finish_requested" else "跳过本轮发车"
        return result_cls(True, "multiplayer", "skipped", f"{label} · {message}", None, elapsed, base)
    phase = ("event_ended" if term == "closed"
             else "stopped_target_reached" if term == "goal"
             else str(facts.get("phase") or ("selection_failed:no_playable_car_found"
                                             if event == "classic" else "event_no_available_car")))
    ms = facts.get("milestone")
    if ms is None and term == "empty":
        ms = (facts.get("lobby") or {}).get("milestone")
    base.update(
        phase=phase, milestone=ms, availability=err_avail,
        stats=dict(session_id=sid, start_operations=0, matches_completed=0,
                   milestone_score_start=ms, milestone_score_latest=ms),
    )
    hint = "赛事已结束" if term == "closed" else "已达里程碑" if term == "goal" else "没有可用车辆或燃油"
    return result_cls(True, "multiplayer", "skipped", f"{label} · {hint}，跳过", None, elapsed, base)


def _format_mp_preview(event: str, label: str, sid: str, facts: Mapping[str, Any], elapsed: float,
                       base: dict[str, Any], cycle: Any, pilot: Any, evidence_fn: Callable[..., dict],
                       result_cls: Any) -> Any:
    """Format verified zero-start preview outcomes (including ``BasicCycle`` and ``_FullScorePreview``)."""
    lobby, sel = facts.get("lobby") or {}, facts.get("selection") or {}
    detail = sel.get("preview_skip_summary")
    suffix = f" · {detail}" if detail else ""
    row, st = _evidence_row_and_stats(event, lobby, sel, facts, facts.get("balance"))
    st["session_id"] = sid
    base.update(
        phase="dry_run_ready", stats=st, fuel=facts.get("fuel"), capacity=facts.get("tank"),
        league=row["player_league"], milestone=row["lobby"].get("milestone_score"),
        car=(row["selection"].get("card") or {}).get("vehicle_title"),
    )
    if pilot is not None:
        verified = pilot.verify(row, st)
        if cycle is not None and getattr(cycle, "score_preview", False):
            if verified != evidence_fn(event, row, st, expected_milestone=pilot.limit, final=True):
                raise RuntimeError("三项预演前后车辆详情不一致")
            base["preview_final_verified"] = True
        base.update(selection_verified=verified, full_milestone_trial=True)
    elif cycle is not None and getattr(cycle, "preview", False):
        unranked = event == "trial" and bool(row["lobby"].get("unranked"))
        base["selection_verified"] = evidence_fn(event, row, st, unranked_preview=unranked)
        if unranked:
            base["phase"] = "unranked_preview"
            return result_cls(True, "multiplayer", "skipped",
                              f"{label} · 预演完成，未排名跳过实车{suffix}", None, elapsed, base)
    return result_cls(True, "multiplayer", "completed", f"{label} · 状态机预演完成，未发车{suffix}", None, elapsed, base)


def _format_mp_settled(label: str, sid: str, summary: Any, facts: Mapping[str, Any],
                       elapsed: float, base: dict[str, Any], result_cls: Any) -> Any:
    """Format settled multiplayer rounds with the initial and final verified standings."""
    rows = summary.settled_facts or (facts,)
    first, last = rows[0], rows[-1]
    done = max(summary.booked_rounds, getattr(summary, "played_rounds", 0))
    totals = dict(last, lobby=first.get("lobby"), before=first.get("before"), coins=summary.booked_coins)
    st = _build_settled_stats(sid, totals, started=True, booked=done)
    st["start_operations"] = summary.starts_sent
    base["rounds"] = [
        _build_settled_stats(sid, row, started=True, booked=1) for row in rows
    ]
    post = _standing_dict(last.get("post_lobby"))
    verified = post.get("league") is not None and type(post.get("rating")) is int
    base.update(
        phase="completed", stats=st, lobby=_standing_dict(first.get("lobby")),
        post_lobby=post, post_rating_verified=verified,
        milestone=st["milestone_score_latest"], rating_delta=st["rating_delta"],
    )
    text = f"{label} · 已核对 {done} 局，金币 +{summary.booked_coins}"
    if type(st["rating_delta"]) is int:
        text += f" · 评级 {st['rating_delta']:+d}"
    if st["milestone_score_latest"] is not None:
        text += f" · 里程碑 {st['milestone_score_latest']}"
    return result_cls(True, "multiplayer", "completed", text, None, elapsed, base)


def _fuel_deadline(base, port_error, availability, max_rounds):
    """Only the terminal survey may defer a clean, unfinished live task."""
    facts = base["facts"]
    if (base["terminal"] != "empty" or base["mode"] != "race" or facts.get("guard") or facts.get("rating_guard")
            or base["starts_sent"] > base["completed_runs"]
            or (max_rounds is not None and base["completed_runs"] >= max_rounds)):
        return None
    phase = facts.get("phase") or facts.get("reason") or port_error.get("phase")
    if phase not in (None, "selection_failed:no_playable_car_found", "no_playable_car_found", "event_no_available_car"):
        return None
    deadline = facts.get("next_fuel_ready_at") or port_error.get("next_fuel_ready_at")
    if availability:
        if (availability.get("kind") != AVAIL_CONFIRMED_NO_FUEL or availability.get("stop_for_review")
                or (availability.get("counts") or {}).get("confirmed_zero_fuel") == 0):
            return None
    elif not (base["event"] == "trial" and phase == "event_no_available_car"
              and (facts.get("retry_dry") or (facts.get("picker_counts") or {}).get("no_fuel_count"))):
        return None
    now = int(time.time())
    return deadline if type(deadline) is int and deadline > now else now + 300


def format_android_mp_result(session: Any, event: str, label: str, *, live: bool, started: float,
                             summary: Any, port_error: Mapping[str, Any], cycle: Any, pilot: Any,
                             evidence_fn: Callable[..., dict], result_cls: Any,
                             max_rounds: int | None = 1) -> Any:
    """Convert ``BridgeSummary`` into ``AndroidTaskResult`` compatible with ``BasicCycle`` & Android UI."""
    elapsed = time.monotonic() - started
    sid = f"eng-{int(time.time() * 1000)}-{uuid4().hex[:6]}"
    facts = dict(summary.facts or {})
    term = summary.terminal
    done = int(max(summary.booked_rounds, getattr(summary, "played_rounds", 0)))
    base = {
        "engine": "state_machine", "event": event, "mode": "race" if live else "preview",
        "session": sid, "status_code": summary.status_code, "terminal": term,
        "rounds_settled": done, "completed_runs": done, "fuel_exhausted": False, "coins_earned": summary.booked_coins,
        "starts_sent": summary.starts_sent, "facts": facts, "race_in_flight": summary.race_in_flight,
        "start_attempted": summary.starts_sent > 0, "start_sent": summary.starts_sent > 0,
    }
    if summary.report.status == "stopped":
        return result_cls(True, "multiplayer", "stopped", f"{label} · 已按指令安全停止", "stopped", elapsed, base)

    err_avail = facts.get("availability") or port_error.get("availability")
    if summary.starts_sent == 0 and isinstance(err_avail, dict) and err_avail.get("stop_for_review"):
        base.update(phase=facts.get("phase") or port_error.get("phase"), availability=err_avail,
                    stats=dict(session_id=sid, start_operations=0, matches_completed=0))
        return result_cls(False, "multiplayer", "safety_stopped",
                          f"{label} · 车辆或油量未确认，没有发车，已暂停核对",
                          "selection_recognition_uncertain", elapsed, base)

    is_unsettled = term == "cycle_withheld" and str(facts.get("phase") or "") == "cycle_unsettled_start"
    is_cycle_hold = (not is_unsettled) and (
        term == "cycle_withheld" or (term == "withheld" and "cycle_" in str(facts.get("reason")))
    )
    clean = summary.report.status == "finished" and not summary.race_in_flight
    if clean and (deadline := _fuel_deadline(base, port_error, err_avail, max_rounds)):
        base.update(fuel_exhausted=True, next_fuel_ready_at=deadline)
    if clean and summary.starts_sent == 0 and (is_cycle_hold or term in ("empty", "closed", "goal")):
        return _format_mp_skip(event, label, sid, term, facts, err_avail, elapsed, base, result_cls)
    if clean and not live and term == "preview" and summary.starts_sent == 0:
        return _format_mp_preview(event, label, sid, facts, elapsed, base, cycle, pilot, evidence_fn, result_cls)
    if clean and live and base["rounds_settled"] > 0:
        return _format_mp_settled(label, sid, summary, facts, elapsed, base, result_cls)

    if cycle is not None and live and summary.starts_sent == 0 and not summary.race_in_flight and not is_unsettled:
        low = (summary.report.reason or "").lower()
        if any(k in low for k in ("lobby_unreadable", "rating_unreadable", "league_or_goal_unreadable")):
            phase = cycle.stop_event(event, "赛前段位或分数未确认")
            base.update(phase=phase, stats=dict(session_id=sid, start_operations=0, matches_completed=0))
            return result_cls(True, "multiplayer", "skipped", f"{label} · 赛前段位或分数未确认，跳过",
                              None, elapsed, base)

    reason = "cycle_unsettled_start" if is_unsettled else (summary.report.reason or summary.status_code)
    if is_unsettled or summary.starts_sent > 0 or summary.race_in_flight:
        base["suspected_start"] = True
    elif not err_avail:
        guard = dict(stage="navigation", cause=reason, result_confirmed=False, race_time_seen=False)
        base["guard_detail"] = guard
        session._task_guard = guard
    message = _takeover_message(reason) or human_stop_advice(summary.status_code, reason)[1]
    session._emit_log(f"[{label}] {message}")
    return result_cls(False, "multiplayer", "safety_stopped", f"{label} · {message}", reason, elapsed, base)


def bridged_batch_report(summary: Any, *, max_rounds: int | None, series_event: Event | None = None,
                         workflow_offset: int | None = None, blue_fallback: int | None = None) -> dict[str, Any]:
    """Project ``BridgeSummary`` into the bounded batch dict consumed by ``mp_workflows``."""
    facts = dict(summary.facts or {})
    done = max(int(summary.booked_rounds), getattr(summary, "played_rounds", 0))
    starts = int(summary.starts_sent)
    status = summary.status_code
    if series_event is not None and summary.terminal == "empty":
        status = str(facts.get("phase") or "event_no_available_car")
    post = facts.get("post_lobby") or {}
    lobby = facts.get("lobby") or {}
    after = facts.get("after")
    blue = after[0] if (isinstance(after, (tuple, list)) and len(after) == 2) else (
        facts.get("blue_tokens") or post.get("blue_tokens") or lobby.get("blue_tokens") or blue_fallback
    )
    coins_now = after[1] if (isinstance(after, (tuple, list)) and len(after) == 2) else (
        facts.get("coins_total") or post.get("coins") or lobby.get("coins")
    )
    ms = post.get("milestone") if post.get("milestone") is not None else (
        facts.get("milestone") if facts.get("milestone") is not None else lobby.get("milestone")
    )
    title = post.get("title") or facts.get("title") or lobby.get("title")
    league = post.get("league") or facts.get("league") or lobby.get("league")
    rounds: list[dict[str, Any]] = []
    for idx in range(1, done + 1):
        rounds.append(dict(
            round=idx, status="completed", start_attempted=True, start_sent=True,
            entered=True, race_finished=True, result_confirmed=True, settled=True, returned=True,
            result_evidence=["settlement_ocr"], lobby=dict(title=title, league=league),
        ))
    if done == 0:
        row0: dict[str, Any] = dict(
            round=1, status=status, start_attempted=starts > 0, start_sent=starts > 0,
            lobby=dict(title=title, league=league),
        )
        if series_event is not None:
            row0["mode"] = "mp_" + series_event.name.lower()
            for k in ("event_pages", "event_candidates"):
                if facts.get(k) is not None:
                    row0[k] = facts[k]
        rounds.append(row0)
    out = dict(
        engine="state_machine", status=status, max_rounds=max_rounds, completed_rounds=done,
        starts_race=starts > 0, rounds=rounds,
        stats=dict(
            matches_completed=done, start_operations=starts, coins_earned=int(summary.booked_coins),
            blue_tokens_latest=blue, coins_latest=coins_now, milestone_score_latest=ms,
        ),
    )
    if workflow_offset is not None:
        out["workflow_completed"] = workflow_offset + done
    return out


def _bump_batch_snapshot(data_root: Path | None, context: Any, series_obj: Any, done_now: int) -> None:
    if data_root is None or done_now <= 0:
        return
    try:
        from ..webhook_notifier import RoutineSessionSnapshot, notify_periodic_if_due

        ev = getattr(series_obj, "event", None)
        field = "mp_trial" if ev == Event.TRIAL else ("mp_weekend" if ev == Event.WEEKEND else "mp_classic")
        task_name = ev.value if ev is not None else "多人上"
        snap = RoutineSessionSnapshot.load(data_root)
        snap.bump(task=task_name, **{field: done_now})
        snap.save(data_root)
        notify_periodic_if_due(data_root, current_task=task_name, context=context)
    except Exception:
        pass


def execute_bridged_batch(execute_fn: Callable[..., Any], context: Any, root: Any, *,
                          data_root: Path | None = None,
                          emit_log: Callable[[str], None] | None = None,
                          workflow_offset: int | None = None, **kwargs) -> dict[str, Any]:
    """Execute one bounded multiplayer batch via ``execute_bridged_job``."""
    live = kwargs.get("allow_start_race") is True
    max_rounds = bridge_rounds(kwargs.get("max_rounds", 1)) if live else 1
    wait_idle = bool(live and kwargs.get("idle_recovery") and not kwargs.get("rotate_on_empty"))
    series, after_race = kwargs.get("series"), kwargs.get("after_race")
    if series is not None:
        ev = series.event
        mode_key, label = f"series.{ev.name.lower()}", ev.value
        goal = Goal(milestone=series.limit) if (live and series.limit) else Goal()
        use_def, allow_weak = bool(live and series.limit), bool(getattr(series, "allow_weak", True))
    else:
        ev, mode_key, label = None, "classic", "多人上"
        goal, use_def, allow_weak = classic_goal_from_params(kwargs), False, True

    split = live and callable(after_race)
    rounds_run = total_coins = total_starts = 0
    last = None
    while (max_rounds is None or rounds_run < max_rounds) and not stopping(context):
        last = execute_fn(
            context, root, mode_key=mode_key, module_label=label, preview=not live,
            max_rounds=1 if split else max_rounds, wait_when_parked=wait_idle, hours=bridge_hours(max_rounds),
            goal=goal, use_default_series_goal=use_def,
            strategy_override=kwargs.get("selection_strategy"), selection_options=kwargs,
            allow_weak=allow_weak, require_post_lobby=live, emit_log=emit_log,
        )
        rounds_run += last.booked_rounds
        total_coins += last.booked_coins
        total_starts += last.starts_sent
        if not split or not last.ok or last.status_code != "completed" or last.booked_rounds < 1:
            break
        blue_after = (last.facts.get("after") or (None, None))[0]
        if type(blue_after) is int and not stopping(context):
            after_race(blue_after)
    assert last is not None
    if split and max_rounds != 1:
        last = replace(last, booked_rounds=rounds_run, booked_coins=total_coins, starts_sent=total_starts)
    out = bridged_batch_report(last, max_rounds=max_rounds, series_event=ev,
                               workflow_offset=workflow_offset, blue_fallback=kwargs.get("workflow_blue"))
    _bump_batch_snapshot(data_root, context, series, int(out.get("completed_rounds") or 0))
    return out
