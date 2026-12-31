"""Keep failed garage visits across navigation and campaign retries of the same job."""
from dataclasses import dataclass, field, replace

from ..cycle_policy import AVAIL_CONFIRMED_NO_FUEL
from .chart import Fail, Finish, Go, Outcome
from .mp_flow_helpers import Choice
from .recovery import Fault

_MESSAGES = {
    "picker_timeout": "多人选车超时",
    "league_filter_miss": "未能确认当前段位的车辆筛选",
    "bottom_exhausted": "已查看车库，未找到符合车单或分数要求的车辆",
    "detail_rejected": "车辆详情显示不可出赛，或车辆信息未能核实",
    "all_empty_fuel": "当前段位可用目标车辆均已空油，将等待回油或顺延下一任务",
}
_TIMEOUT = {"ordered_search_limit", "max_swipes_exceeded", "fuel_skip_budget", "garage_not_stationary",
            "trial_garage_not_opened", "garage_unconfirmed", "garage_unexpected_page", "mp_sweep_incomplete",
            "selection_timeout", "timeout", "step_budget_exhausted", "time_budget_exhausted"}
_FILTER = {"not_on_car_list", "league_unverified", "ordered_anchor_unconfirmed", "classic_league_recheck",
           "league_filter_not_found", "league_not_found", "trial_lobby_unverified", "favorite_group_unconfirmed"}
_DETAIL = {"detail_not_confirmed", "detail_identity_mismatch", "car_not_ready", "locked_or_upgrade",
           "another_car", "no_fuel", "trial_detail_unverified"}
_BOTTOM = {"event_no_recommended_car", "event_no_available_car", "no_playable_car_found",
           "no_complete_cards", "no_car_with_fuel", "score_below_threshold"}


def terminal_reason(picked, retry_dry=False, hint=None):
    """An EMPTY verdict can also mean below threshold, locked, or an empty scan."""
    facts = picked.facts
    key = picked.reason.removeprefix("selection_failed:").partition(":")[0]
    if key in _MESSAGES:
        return key
    if hint == "league_filter_miss" and key in ("position_obstructed", "garage_cards_unreadable", "no_complete_cards"):
        return hint
    if key in _TIMEOUT:
        return "picker_timeout"
    if key in _FILTER:
        return "league_filter_miss"
    if picked.choice is Choice.EMPTY and key == "no_fuel":
        return "all_empty_fuel"
    if key in _DETAIL:
        return "detail_rejected"
    raw = facts.get("raw") or {}
    verdict = facts.get("availability") or {}
    counts = verdict.get("counts") or {}
    if picked.choice is Choice.EMPTY:
        confirmed = (verdict.get("kind") == AVAIL_CONFIRMED_NO_FUEL and not counts.get("uncertain")
                     and (counts.get("confirmed_zero_fuel") or facts.get("next_fuel_ready_at") or not raw and not counts))
        if (retry_dry or confirmed or facts.get("all_empty_fuel") or key == "wait_selected"
                or not raw and not verdict and key in ("", "no_car_with_fuel", "no_playable_car_found")):
            return "all_empty_fuel"
    attempts = raw.get("attempts") or ()
    details = [a.get("detail") or {} for a in attempts]
    if facts.get("detail_rejected") or any(d.get("blocked_by_star_up_or_unlock") or d.get("fuel_cur") == 0
                                            or d.get("playable") is False for d in details):
        return "detail_rejected"
    if key in _BOTTOM or facts.get("bottom_exhausted") or picked.choice is Choice.EMPTY:
        return "bottom_exhausted"
    return None


@dataclass
class GarageBreaker:
    """One outstanding garage visit. A return inside the same trial list is not a new entry."""
    failures: int = 0
    pending: bool = False
    hint: str | None = None
    last: dict = field(default_factory=dict)
    cooldown: float | None = None

    def reset(self):
        self.failures, self.pending, self.last, self.cooldown, self.hint = 0, False, {}, None, None

    def dispatched(self, facts, sent):
        self.pending = True  # Even an unconfirmed tap can have reached the game.

    def blocked(self):
        if self.cooldown is not None:
            return Finish("empty", self.last)
        if self.failures >= 2:
            return Fail(Fault.HOST, self.last["message"])
        return None

    def before_run(self, clock):
        if self.cooldown is not None and clock.monotonic() >= self.cooldown:
            self.reset()
        if decision := self.blocked():
            if isinstance(decision, Finish):
                return Outcome("finished", "empty", "choose", facts=self.last)
            return Outcome("failed", decision.reason, "choose", decision.fault, facts=self.last)

    def record(self, memo, clock, log, reason, source, facts=None):
        if stop := self.blocked():
            return stop
        facts = facts or {}
        self.pending, self.hint = False, None
        self.failures += 1
        dry = reason == "all_empty_fuel"
        message = _MESSAGES[reason]
        if dry:
            deadline = facts.get("next_fuel_ready_at")
            delay = deadline - clock.wall() if type(deadline) in (int, float) else 0
            self.cooldown = clock.monotonic() + (delay if delay > 0 else 300)
        elif self.failures >= 2:
            message += "。连续两次选车失败，已暂停以避免反复进出车库。请核对段位车单或先扫描本号车库建档"
        else:
            message += "，本轮最多再复核一次"
        self.last = dict(facts, lobby=dict(memo.lobby), picker_reason=reason, picker_source=source,
                         garage_attempts=self.failures, fuel_exhausted=dry, message=message)
        if hasattr(memo.port, "last_error_facts"):
            memo.port.last_error_facts = dict(self.last)
        log("safety_stop" if not dry and self.failures >= 2 else "safety_review",
            reason=reason, source=source, garage_attempts=self.failures, message=message)
        return self.blocked()

    def returned(self, run):
        """Called only after transition grace, before another lobby entry can be sent."""
        if not self.pending:
            return self.blocked()
        memo = run.memo
        reason = "detail_rejected" if memo.selection or getattr(memo, "reselected", False) else "picker_timeout"
        memo.selection = None
        return self.record(memo, run.clock, run.log, reason, "lobby_return")

    def failed_pick(self, run, picked, reason):
        memo = run.memo
        dry = bool(memo.rejected_trial) and all(memo.rejected_trial.values())
        facts = dict(picked.facts, reason=picked.reason, retry_dry=dry)
        stop = self.record(memo, getattr(run, "clock", None), run.log, reason, picked.reason, facts)
        if stop:
            return stop
        memo.selection = None
        if memo.rejected_trial:
            return Fail(picked.fault, "choice:" + picked.reason)
        return Go("approach")

    def after_run(self, memo, engine, outcome):
        """Chart exhaustion and relocation can bypass the delegated picker entirely."""
        if engine.ledger.in_flight or outcome.kind != "failed":
            return outcome
        if self.pending and outcome.fault in (Fault.TRANSIENT, Fault.LOST, Fault.STUCK):
            reason = "detail_rejected" if outcome.state == "launch" else self.hint or "picker_timeout"
            if stop := self.record(memo, engine.clock, engine.journal, reason, outcome.result):
                outcome = replace(outcome, fault=stop.fault, result=stop.reason)
        if self.last and outcome.fault in (Fault.HOST, Fault.TRANSIENT, Fault.STUCK, Fault.LOST):
            return replace(outcome, facts={**outcome.facts, **self.last})
        return outcome
