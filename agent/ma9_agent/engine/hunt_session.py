"""Order limited hunt objectives and repeatable packs within one selected event."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from .car_picker import PickerStatus, canonical_car_key
from .chart import Fail, Finish, Go, Outcome, Press, Wait
from .daily_event_refill import prepare_if_allowed
from .gateway import Effect
from .hunt_efficiency import MAXED, NO_MORE, HuntEfficiency
from .hunt_refresh import _check_receipt, refresh_hunt_board, remember_hunt_board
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
    stopped: str = ""
    report: dict = field(default_factory=dict)
    efficiency: HuntEfficiency = field(default_factory=HuntEfficiency)

    @property
    def event(self):
        return "hunt_rank" if self.ranked else "hunt"

    def stop(self, reason, message=""):
        self.stopped = reason
        self.report["hunt_stop_reason"] = reason
        if message:
            self.report["hunt_advice"] = message
        return Finish(self.terminal, {"reason": reason})

    @property
    def terminal(self):
        return "goal" if self.stopped in ("", "goal", MAXED, NO_MORE) else "empty"

    def end_if_done(self):
        if self.stopped or self.ranked and self.entered:
            return Outcome("finished", self.terminal, "done", facts={"reason": self.stopped or "ranking_attempted"})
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
            return self.stop(self.plan.reason, self.plan.message)
        return Go("hub")

    def after_pick(self, picked):
        if picked.status is PickerStatus.READY:
            self.leader = picked.facts.get("hunt_fallback") is True
        if picked.status is PickerStatus.EMPTY and picked.reason == "no_eligible_car":
            self.stop(NO_MORE)

    def settled(self, port, facts, rec, actual_ms=None):
        if self.ranked:
            self.entered = True
            self.report["ranking_recorded"] = facts.get("ranking_recorded") is True
        if facts.get("hunt_blueprint_maxed"):
            port.ticket_refiller = None
            self.report["hunt_blueprint_maxed"] = True
            self.stop(MAXED)
            return
        if self.ranked:
            return
        if not rec.ok or not self.title or not self.cards or not self.plan:
            self.stop("hunt_unknown", "本局缺少可靠结算记录，已停止用票")
            return
        if all(c.locked or c.repeat or c.done == c.total for c in self.cards):
            # No finite progress can change. A green repeat badge can persist across races.
            if self.refreshable:
                board = getattr(port, "_hunt_refresh_board", None)
                try:
                    _check_receipt(port, self.title, self.cards, board)
                except _Incomplete:
                    self.stop("hunt_unknown", "未能确认本轮结算，已停止用票")
                    port.ticket_refiller = None
                    return
                port._hunt_refresh_board = replace(board, last_id=board.last_id+1, receipts=board.receipts+1)
            cards, complete = self.cards, True
        elif self.refreshable:
            cards, complete = refresh_hunt_board(port, self.title, self.cards)
        else:
            cards, complete = read_hunt_board(port, self.title)
        car = (facts.get("selection") or {}).get("vehicle_title") or ""
        dropped = facts.get("reward_drop_seen") is True
        self.plan = self.efficiency.record(self.cards, cards, car=car, complete=complete, reward_drop_seen=dropped)
        row = dict(reward_drop_seen=dropped, zero_reward_streak=self.efficiency.zero_reward_streak,
                   reason=self.plan.reason)
        # Legacy callers supplied a stopwatch result, without a reward-drop observation.
        if type(actual_ms) is int and actual_ms > 0 and complete and not self.plan.stop:
            packs = [c for c in cards if c.repeat and not c.locked]
            met = sum((not c.car or canonical_car_key(c.car) == canonical_car_key(car))
                      and (actual_ms < c.target_ms if c.target_ms else c.met is True) for c in packs)
            progress = any(b.done > a.done for a, b in zip(self.cards, cards)
                           if not a.locked and a.reward == "blueprint" and a.done is not None and b.done is not None)
            row.update(met=met, total=len(packs), blueprint_progress=progress, leader=self.leader)
            if met or progress:
                self.efficiency.zero_reward_streak = row["zero_reward_streak"] = 0
            previous = self.report.get("hunt_rounds")
            if met < len(packs) and not progress and self.leader and previous:
                last = previous[-1]
                if last.get("leader") and last["met"] < last["total"] and not last["blueprint_progress"]:
                    self.stop("hunt_stop_loss", f"预计满足 {met}/{len(packs)} 项车包条件，请升级车辆或换车后再试。")
        self.cards = cards
        port.host.journal("hunt_progress", **row, car=car)
        self.report.setdefault("hunt_rounds", []).append(row)
        if self.plan.stop:
            port.ticket_refiller = None
            self.stop(self.plan.reason, self.plan.message)


def reward_page(run, now):
    """Observe a fresh award for the active start, without changing any input permissions."""
    from . import receipt_trade
    from .evidence import Risk

    if (not run.race or not run.race.certain or not now.complete or now.read.provisional or now.obs.ocr_reused
            or now.obs.reused_from is not None or now.risk.level > Risk.GLYPH):
        return
    memo, obs = run.memo, now.obs
    memo.result["reward_drop_seen"] = True
    if not getattr(memo.port, "hunt_session", None):
        return
    if now.page == "reveal":
        converted = bool(receipt_trade.reveal_trade_pairs(obs))
    else:
        pairs = receipt_trade.passive_trade_pairs(obs, is_passive=True, button=now.read.controls.get("继续"))
        converted = any(_blueprint_column(obs, row) for row in pairs)
    if converted:
        memo.result["hunt_blueprint_maxed"] = True
        memo.port.ticket_refiller = None


def _blueprint_column(obs, row):
    if "交易" not in row["text"]:
        return False
    x, y, width, height = row["box"]
    h = obs.frame.shape[0]
    return any(w.text == "图纸" and w.score >= .7 and abs(w.x-x-width/2) < .14*h
               and 0 < y+height/2-w.y < .55*h for w in obs.evidence.words)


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
            return Finish(state.terminal, dict(reason=state.stopped))
        if facts.get("hunt_key_complete"):
            return state.stop(MAXED)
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
        if state and (rounds := state.report.get("hunt_rounds")):
            last = rounds[-1]
            if "met" in last and last["met"] < last["total"]:
                return state.stop("hunt_stop_loss", f"上局预计满足 {last['met']}/{last['total']} 项车包条件，已停止补票。")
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
    from .daily_event_flow_helpers import open_bound_garage
    return open_bound_garage(memo)
