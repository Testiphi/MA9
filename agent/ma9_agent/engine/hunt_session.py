"""Order limited hunt objectives and repeatable packs within one selected event."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from .car_picker import PickerStatus, canonical_car_key
from .chart import Fail, Finish, Go, Outcome, Press, Wait
from .daily_event_refill import prepare_if_allowed
from .gateway import Effect
from .hunt_efficiency import HuntEfficiency
from .hunt_refresh import _check_receipt, _Refresh, refresh_hunt_board, remember_hunt_board
from .hunt_sweep import _Incomplete, read_hunt_board
from .recovery import Fault


@dataclass
class HuntSession:
    """Keep the two distinct event types and the first confirmed title pinned for this run."""

    ranked: bool
    title: str = ""
    cards: tuple = ()
    plan: Any = None
    leader: bool = False
    entered: bool = False
    refreshable: bool = False
    last_shortfall: str = ""
    stopped: str = ""
    report: dict = field(default_factory=dict)
    efficiency: HuntEfficiency = field(default_factory=HuntEfficiency)

    @property
    def event(self):
        return "hunt_rank" if self.ranked else "hunt"

    def stop(self, reason, message):
        self.stopped = reason
        if message and reason not in ("goal", "empty"):
            self.report["hunt_advice"] = message
        return Finish("goal" if reason == "goal" else "empty", {"reason": reason})

    def end_if_done(self):
        if self.stopped or self.ranked and self.entered:
            return Outcome("finished", "empty" if self.stopped and self.stopped != "goal" else "goal", "done",
                           facts={"reason": self.stopped or "ranking_attempted"})
        return None

    def prepare(self, port):
        cards, complete = read_hunt_board(port, self.title)
        self.cards = cards
        self.plan = self.efficiency.plan(cards, complete=complete)
        self.refreshable = bool(complete and not self.plan.stop and getattr(port, "preview", True) is False
                                and remember_hunt_board(port, self.title, self.cards))
        port.host.journal("hunt_board", complete=complete, priority=len(self.plan.priority_cars),
                          targets=len(cards), reason=self.plan.reason)
        if not complete or self.plan.stop:
            return self.stop(self.plan.reason, self.plan.message or "未能确认全部寻车条件，已停止用票")
        return Go("hub")

    def after_pick(self, picked):
        if picked.status is PickerStatus.READY:
            self.leader = picked.facts.get("hunt_fallback") is True
        if picked.status is PickerStatus.EMPTY and self.plan:
            end = self.efficiency.exhausted()
            if end.message:
                self.stop(end.reason, self.last_shortfall + end.message)

    def _after_board(self, port):
        active = [c for c in self.cards if not c.locked]
        packs = [c for c in active if c.reward == "pack"]
        if packs and all(c.reward == "pack" or (c.total and c.done == c.total) for c in active):
            # Timed packs use this race's clock. Never carry a win or stunt badge across races.
            board = getattr(port, "_hunt_refresh_board", None)
            try:
                if self.refreshable:
                    _check_receipt(port, self.title, self.cards, board)
                badges = {i: c for i, c in enumerate(self.cards) if c in packs and c.kind not in ("timed", "car_timed")}
                fresh = {i: replace(c, met=True) for i, c in badges.items()
                         if c.kind in ("finish", "car_finish") and "完成" in c.label and "赢得" not in c.label}
                if badges.keys() - fresh.keys():
                    if not self.refreshable:
                        return read_hunt_board(port, self.title)
                    task = _Refresh(port, board)
                    _, view = task.settled()
                    task._record(view, None)
                    fresh.update(task.fresh)
                if badges.keys() <= fresh.keys():
                    cards = tuple(fresh.get(i, c) for i, c in enumerate(self.cards))
                    if self.refreshable:
                        port._hunt_refresh_board = replace(board, cards=cards, last_id=board.last_id+1,
                                                           receipts=board.receipts+1)
                    return cards, True
            except _Incomplete:
                return (), False
        return (refresh_hunt_board(port, self.title, self.cards)
                if self.refreshable else read_hunt_board(port, self.title))

    def settled(self, port, facts, rec, actual_ms):
        if self.ranked:
            self.entered = True
            self.report["ranking_recorded"] = facts.get("ranking_recorded") is True
            return
        if not rec.ok or not self.title or not self.cards or not self.plan:
            self.stop("hunt_unknown", "本局条件缺少可靠记录，已停止用票")
            return
        cards, complete = self._after_board(port)
        car = (facts.get("selection") or {}).get("vehicle_title") or ""
        score = (facts.get("detail") or {}).get("score")
        result = self.efficiency.record(self.cards, cards, car=car, score=score, actual_ms=actual_ms,
                                        top=self.leader, complete=complete)
        self.cards = cards
        row = dict(met=result.met, total=result.total, gap_ms=result.shortfall_ms,
                   blueprint_progress=result.blueprint_progress, reason=result.reason)
        port.host.journal("hunt_progress", **row, car=car, score=score, time_ms=actual_ms, top=self.leader)
        self.report.setdefault("hunt_rounds", []).append(row)
        self.last_shortfall = (f"上局预计满足 {result.met}/{result.total} 项车包条件。"
                               if result.met is not None and result.total and result.met < result.total else "")
        if result.stop or not complete:
            self.stop(result.reason, result.message)
            return
        self.plan = self.efficiency.plan(cards, complete=True)
        if self.plan.stop:
            self.stop(self.plan.reason, self.plan.message)


def scan_hunt(run):
    port = run.memo.port
    result = port.hunt_session.prepare(port)
    run.purse.interrupt()
    return result


def hunt_hub(run, now):
    """Called only from the hunt chart. No card is itself permission to enter a race."""
    memo, facts = run.memo, now.facts
    memo.refill_request = None
    state = getattr(memo.port, "hunt_session", None)
    event = state.event if state else "hunt"
    car = facts.get("car_title")
    if facts.get("event_kind", "hunt") != event:
        return Finish("closed", dict(reason="different_hunt_type"))
    if facts.get("pass_locked"):
        return Finish("closed", dict(reason="pass_required", car_title=car))
    if not car:
        return Wait("hunt_title_uncertain")
    if memo.target_car and canonical_car_key(memo.target_car) != canonical_car_key(car):
        return Press("返回", Effect.BACK)
    if state and state.title and state.title != car:
        return Fail(Fault.HOST, "hunt_changed")
    run.purse.monitor(facts)
    cost, left = facts.get("ticket_cost"), facts.get("tickets")
    if state:
        if state.stopped:
            return Finish("empty", dict(reason=state.stopped))
        if state.ranked:
            if facts.get("rank_status") == "done" or state.entered:
                return Finish("goal", dict(reason="already_ranked"))
            if facts.get("rank_status") != "new" or run.streak < 2:
                return Wait("rank_unconfirmed")
        if (type(cost) is not int or cost not in ((2,) if state.ranked else (1, 2))
                or type(left) is not int or not 0 <= left <= 10):
            return Wait("hunt_ticket_unconfirmed")
        state.title = car
        if not state.ranked and state.plan is None:
            return Go("hunt_scan")
    elif facts.get("pending_count") == 0:
        return Finish("goal", dict(reason="hunt_packs_completed", car_title=car))
    if type(left) is int and (left == 0 or type(cost) is int and left < cost):
        if state and state.last_shortfall:
            return state.stop("hunt_stop_loss", state.last_shortfall + "已停止补票，请升级车辆或换车后再试。")
        pending = facts.get("pending_count")
        eligible = (state.ranked or bool(state.plan)) if state else type(pending) is int and pending > 0
        if not eligible or not prepare_if_allowed(run, now, event, car):
            return Finish("empty", dict(reason="insufficient_tickets", tickets=left, ticket_cost=cost))
    memo.ticket_cost = cost or memo.ticket_cost
    memo.tickets_before = left if type(left) is int else memo.tickets_before
    memo.event_identity = memo.car_title = car
    if "选车" not in (now.read.controls if now.read else {}):
        return Wait("hunt_hub_unready")
    if state and memo.hub_seen and run.inputs:
        # The next screen may put Start directly under the former Race button.
        return Wait("waiting_hunt_garage")
    if run.inputs > 0 and run.watched < 2.2:
        return Wait("waiting_hunt_garage")
    memo.hub_seen = True
    return Press("选车", Effect.OPEN)
