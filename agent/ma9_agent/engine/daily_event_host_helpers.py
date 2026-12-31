"""Ticket reconciliation, hunt rotation and Android report formatting."""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Mapping
from . import event_runtime as events
from .chart import Finish
from .dashboard_diag import human_stop_advice
from .cups_rotation import ALL_CUP_GRADES
from .hunt_efficiency import MAXED, NO_MORE
from .hunt_session import HuntSession
from .loot_cycle_bridge import _FUEL_REASONS


@dataclass(frozen=True)
class TicketReconciliation:
    mode: str
    ok: bool
    reason: str
    tickets_before: int | None
    tickets_after: int | None
    ticket_cost: int | None
    tickets_spent_net: int | None
    blue_before: int | None
    blue_after: int | None
    blue_delta: int | None
    coins_before: int | None
    coins_after: int | None
    coins_delta: int | None
    cup_win: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("mode", "ok", "reason", "tickets_before", "tickets_after",
                                              "ticket_cost", "tickets_spent_net", "blue_delta", "coins_delta", "cup_win")}

def _wallet_pair(raw: Any) -> tuple[int, int] | None:
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        return tuple(v if type(v) is int and v >= 0 else None for v in raw)
    return None

def adapt_hunt_strategy(doc: Mapping[str, Any] | None, car_title: str | None, rating: int | None) -> Any:
    """Compatibility adapter for callers requesting only the matching action timings."""
    if (variant := events.hunt_strategy(doc, car_title, rating)) is doc:
        return doc
    actions = {a["id"]: a for a in variant["actions"]}
    return dict(doc, actions=[actions.get(a.get("id"), a) for a in doc["actions"]])

def resolve_daily_event_route(event: str, *, family: str = "daily_events") -> tuple[str, str, str]:
    low = str(event or "").strip().lower()
    if family == "daily_condition" or low == "condition":
        return "daily.condition", "条件赛事", "condition"
    if low in ("credits", "daily.credits"):
        return "daily.credits", "金币争夺战", "credits"
    if low in ("hunt", "hunt_rank"):
        return "daily.hunt", ("寻车排名" if low == "hunt_rank" else "寻车赛事"), low
    if low in ("cups", "cups_all"):
        return "daily.cups", ("全部杯赛连刷（D~S杯）" if low == "cups_all" else "杯赛蓝币"), "cups"
    up = low.upper()
    if up in ALL_CUP_GRADES:
        return "daily.cups", f"{up}级杯", up
    raise ValueError(f"unsupported daily event route: family={family!r}, event={event!r}")

@dataclass
class HuntRotation:
    """Retire individual cards, keeping the scheduler's one-race-per-run accounting."""
    completed_hunt_keys: set[str] = field(default_factory=set)
    fuel_dry_hunt_keys: set[str] = field(default_factory=set)
    blocked_hunt_keys: set[str] = field(default_factory=set)
    cooling: dict[str, int] = field(default_factory=dict)
    active_key: str = ""
    returning: bool = False
    preview_anchor: int | None = None

    def accepts(self, key):
        return bool(key and key not in self.completed_hunt_keys and key not in self.fuel_dry_hunt_keys
                    and key not in self.blocked_hunt_keys and (not self.active_key or self.active_key == key))

    def snapshot(self):
        return dict(completed_hunt_keys=sorted(self.completed_hunt_keys),
                    fuel_dry_hunt_keys=sorted(self.fuel_dry_hunt_keys),
                    blocked_hunt_keys=sorted(self.blocked_hunt_keys))

    def advance(self, memo, outcome, journal):
        if outcome.kind != "finished" or outcome.result not in ("round", "goal", "empty", "closed"):
            return False
        if outcome.facts.get("reason") == "tickets_exhausted":
            return False
        port, key = memo.port, self.active_key
        state = port.hunt_session
        reason = state.stopped or outcome.facts.get("reason")
        if not key:
            return False
        if reason in (MAXED, NO_MORE, "hunt_blueprint_maxed", "no_more_rewards"):
            self.completed_hunt_keys.add(key)
        elif reason == "pass_required":
            self.blocked_hunt_keys.add(key)
        elif reason in _FUEL_REASONS and outcome.result == "empty":
            self.fuel_dry_hunt_keys.add(key)
            ready = outcome.facts.get("next_fuel_ready_at")
            if type(ready) in (int, float) and 0 < ready < float("inf"):
                self.cooling[key] = int(ready)
        else:
            return False
        journal("hunt_chain", key=key, reason=reason)
        # Keep the report object already bound to the bridge, never the old board or car plan.
        report = state.report
        for name in ("hunt_stop_reason", "hunt_advice", "hunt_blueprint_maxed"):
            report.pop(name, None)
        report.update(self.snapshot())
        port.hunt_session = HuntSession(False, report=report)
        port.hunt_session.efficiency.finite_only = state.efficiency.finite_only
        port._hunt_refresh_board = None
        port._fuel_skipped.clear()
        port._inspected_tiles.clear()
        port._sweep.reset()
        self.active_key, self.returning = "", True
        return outcome.result != "round"

    def exhausted_search(self):
        facts = self.snapshot()
        if self.fuel_dry_hunt_keys:
            now = int(time.time())
            ready = max(now + 1, min(self.cooling.values(), default=now + 300))
            return Finish("empty", dict(facts, reason="no_fuel", next_fuel_ready_at=ready))
        if self.completed_hunt_keys:
            return Finish("goal", dict(facts, reason="all_open_hunts_finished"))
        return Finish("closed", dict(facts, reason="pass_required" if self.blocked_hunt_keys else "daily_event_unavailable"))


def _event_payload(summary, ev, ev_arg, live, refiller):
    recs = [r.to_dict() for r in (summary.loot_meta.get("reconciliations") or ()) if hasattr(r, "to_dict")]
    for rec, facts in zip(recs, summary.settled_facts):
        rec.update(coins=facts.get("coins"), coins_known=facts.get("coins_known") is True,
                   solo_finish=facts.get("solo_finish") is True)
    played = max(summary.booked_rounds, getattr(summary, "played_rounds", 0))
    unknown = sum(r.get("coins_known") is False for r in recs) + max(0, played-len(recs))
    payload = dict(engine="state_machine", status_code=summary.status_code, terminal=summary.terminal,
                   event=ev, mode="race" if live else "preview", session=summary.session, facts=summary.facts,
                   race_in_flight=summary.race_in_flight, rounds_settled=played, coins_earned=summary.booked_coins,
                   unknown_coin_rounds=unknown, coins_known=unknown == 0, starts_sent=summary.starts_sent)
    if recs:
        payload["ticket_reconciliations"] = recs
    meta_key = {"hunt": "hunt", "hunt_rank": "hunt", "condition": "condition_rotation", "cups": "cups_rotation"}.get(ev_arg)
    if meta_key:
        payload.update(summary.loot_meta.get(meta_key) or {})
    if refiller is not None:
        payload["ticket_refill"] = refiller.report()
    return payload



def _event_advice(summary, payload, reason):
    advice = human_stop_advice(summary.status_code, reason)[1]
    if payload.get("ticket_refill", {}).get("pending"):
        advice = "上次补票结果待核对，请先检查活动票和蓝币"
    elif not payload.get("suspected_start") and "gallery_risk" in reason:
        advice = "赛事列表出现疑似价格或确认提示，已停止滑动"
    elif not payload.get("suspected_start") and "gallery_input_unconfirmed" in reason:
        advice = "赛事列表滑动未送达，请检查触控权限"
    elif "refill_detail_unconfirmed" in reason:
        advice = "选车后未能确认车辆、票价或票数，未补票"
    elif "refill_" in reason:
        advice = "补票状态未确认，已停止发车，请检查活动票和蓝币"
    return advice


def _event_result(summary, payload, task_id, label, live, ev_arg, elapsed, result_cls):
    played, unknown = payload["rounds_settled"], payload["unknown_coin_rounds"]
    if summary.report.status == "stopped":
        return result_cls(True, task_id, "stopped", f"{label} · 已按指令安全停止", "stopped", elapsed, payload)
    term = summary.terminal
    clean = summary.report.status == "finished" and not summary.race_in_flight
    if (term == "empty" and not payload.get("ticket_refill") and
            (summary.facts or {}).get("reason") in ("tickets_exhausted", "insufficient_tickets")):
        clean = (clean and not payload.get("suspected_start") and not payload.get("ticket_refill")
                 and type(summary.starts_sent) is int and 0 <= summary.starts_sent == played)
        if clean:
            payload.update(reason="tickets_exhausted", status_code="tickets_exhausted",
                           stop_reason="tickets_exhausted", fuel_exhausted=False, completed_runs=played)
            payload["facts"] = dict(summary.facts, reason="tickets_exhausted")
            return result_cls(True, task_id, "completed" if played else "skipped",
                              f"{label} · 活动票不足，未开启补票，继续下一项", "tickets_exhausted", elapsed, payload)
    if clean and live and type(summary.starts_sent) is int and summary.starts_sent <= played:
        reason = summary.facts.get("reason")
        if term == "goal" and reason in ("task_slice_reached", "all_open_hunts_finished"):
            payload["reason"] = reason
            note = "已到轮转时间" if reason == "task_slice_reached" else "开放寻车均已完成"
            return result_cls(True, task_id, "completed", f"{label} · 已完成 {played} 局，{note}", reason, elapsed, payload)
        if payload["fuel_exhausted"] and reason == "no_fuel" and ev_arg == "hunt":
            payload["reason"] = reason
            return result_cls(True, task_id, "completed" if played else "skipped",
                              f"{label} · 已完成 {played} 局，剩余寻车等待回油", reason, elapsed, payload)
    if clean and summary.starts_sent == played == 0 and term in ("empty", "closed", "goal"):
        reason = ({"pass_required": "需要赛季通行证", "different_hunt_type": "当前为另一类寻车赛事",
                   "already_ranked": "已有排名成绩", "hunt_unknown": "寻车条件未能核实，未消耗门票",
                   "hunt_stop_loss": "寻车已止损", "no_open_cups": "当前暂无开放的级别杯赛",
                   "all_open_cups_finished": "当前开放杯赛均已完成或可用车油尽"}.get(summary.facts.get("reason"))
                  or ("已达目标" if term == "goal" else "赛事未开放" if term == "closed"
                  else "活动票不足" if summary.facts.get("reason") == "insufficient_tickets"
                  else "没有可用车辆或燃油"))
        reason = str(payload.get("hunt_advice") or reason).rstrip("。，")
        return result_cls(True, task_id, "skipped", f"{label} · {reason}，跳过", None, elapsed, payload)
    if clean and not live and term == "preview" and summary.starts_sent == 0:
        return result_cls(True, task_id, "completed", f"{label} · 预演完成，未发车", None, elapsed, payload)
    if clean and live and played:
        note = f"已完成 {played} 局"
        if unknown:
            note += f"，{unknown} 局金币数未确认"
        if ev_arg == "hunt_rank":
            note = "已跑 1 局，" + ("已登记成绩" if payload.get("ranking_recorded") else "排名待核实，不再重跑")
        elif payload.get("hunt_advice"):
            note += f"。{payload['hunt_advice']}"
        return result_cls(True, task_id, "completed", f"{label} · {note}", None, elapsed, payload)
    reason = summary.report.reason or summary.status_code
    if summary.race_in_flight or summary.starts_sent > summary.booked_rounds:
        payload["suspected_start"] = True
    advice = _event_advice(summary, payload, reason)
    return result_cls(False, task_id, "safety_stopped", f"{label} · {advice}", reason, elapsed, payload)
