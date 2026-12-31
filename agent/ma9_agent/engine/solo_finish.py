"""Evidence of a completed native single-player race, independent of its optional coin amount."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Any, Mapping, TYPE_CHECKING

if TYPE_CHECKING:
    from .ledger import Entry, Receipt


def leaderboard_status(obs):
    from ..screen_evidence import compact
    # A thin MA9 status line can sit above the actual leaderboard.
    return tuple(r for r in obs.rows if re.fullmatch(
        r"(?:第\d+/\d+局[·•]?)?冲线完赛,正在确认结算奖励(?:。·测算中)?", compact(r.get("text")))
        and len(r.get("box") or ()) == 4 for x, y, w, h in [r["box"]]
        if 0 <= y < 20 and 100 < x < 320 and 0 < h <= 24 and 0 < w < 300)


_HUBS = {
    "daily.loot": ("loot_hub", None),
    "daily.cups": ("daily_cups_hub", "grade"),
    "daily.hunt": ("daily_hunt_hub", "car_title"),
    "daily.hunt_native": ("daily_hunt_hub", "car_title"),
    "daily.condition": ("condition_event_hub", "title"),
}
_RESULTS = ("solo_result", "standings", "rewards")
RETURN_MENUS = frozenset({"home", "daily_gallery", "hub", "mp_hub", "lobby", "series",
                          "daily_event_garage", "garage", "loot_garage", "menu", "detail", "loot_hub",
                          "daily_cups_hub", "daily_hunt_hub", "condition_event_hub"})


def record_ticket_return(run, now) -> bool:
    """Reuse the receipt's hub identity. Optional counters never delay a safe return."""
    entry = run.race
    if entry is None or not entry.certain:
        return True
    hub, key = _HUBS[entry.job]
    before, cost = entry.facts.get("tickets"), entry.facts.get("price")
    result = run.memo.result
    result.update(tickets_before=before, ticket_cost=cost)
    if now.page != hub:
        return now.page in RETURN_MENUS
    identity = entry.facts.get("event_identity") or run.memo.event_identity
    if not identity or now.facts.get(key) not in (None, identity):
        return False
    after = now.facts.get("tickets")
    if type(after) is int:
        result["tickets_after"] = after
        if type(before) is int and type(cost) is int:
            result.update(tickets_spent_net=before-after, ticket_reconciled=cost-1 <= before-after <= cost)
    return True


def native_solo(run) -> bool:
    # Older delegated daily sessions may reuse a job name. They have no native drive state.
    return getattr(run, "job", None) in _HUBS and hasattr(run.memo, "driven")


def clock_mark(raw: Any) -> str | None:
    """One canonical mark for MM:SS.mmm and MM:SS:mmm. A blank timer is not a finish."""
    match = re.fullmatch(r"([0-9]{1,2}):([0-5][0-9])[:.]([0-9]{3})", raw.strip()) if isinstance(raw, str) else None
    if match:
        digits = match[1].zfill(2) + match[2] + match[3]
        return digits if int(digits) > 0 else None
    return None


class CheckedResult(dict):
    """Connect two delivered settlement actions for the same open start, without changing ledger state."""

    result: dict | None = None

    def __init__(self, facts, entry):
        super().__init__(facts)
        self.entry = entry

    @staticmethod
    def delivered(previous, entry, seen, target):
        if entry is None or entry.job not in _HUBS:
            return None, seen.facts
        if seen.page in _RESULTS:
            checked = CheckedResult(seen.facts, entry)
            return checked, checked
        if (previous is not None and previous.entry is entry and previous.result is not None
                and seen.page in ("offer", "triple_offer") and target is not None):
            # The localized button label can be 领取. Match the actual verified control by key.
            triple = target == seen.read.controls.get("免费三倍")
            if triple or (target.label == "错失机会" and target == seen.read.controls.get("错失机会")):
                record_result(previous.result, seen.page, triple=triple)(seen.facts, True)
        return previous if previous is not None and previous.entry is entry else None, seen.facts


def track_triple(run, now, decision):
    """Keep Engine's decision and callback. Only a delivered free control earns the multiplier."""
    from .chart import Press

    if not run.race or not isinstance(decision, Press) or decision.control != "免费三倍":
        return decision

    def dispatched(facts, sent):
        if decision.on_dispatch:
            decision.on_dispatch(facts, sent)
        record_result(run.memo.result, now.page, triple=True)(facts, sent)

    return replace(decision, on_dispatch=dispatched)


def record_result(result: dict, page: str, *, triple=False):
    """Only the frame rechecked at a delivered result action contributes a time or race amount."""
    def record(facts: Mapping[str, Any], sent: bool) -> None:
        if not sent:
            return
        if page in ("offer", "triple_offer") and not facts.get("fading"):
            if result.get("free_triple"):
                return
            base = facts.get("base_coins")
            if base is None and facts.get("triple_coins"):
                base = facts.get("coins_earned")
            if triple and base is None:
                base = result.get("base_coins") or result.get("coins_earned")
            if (type(base) is not int or base <= 0 or facts.get("coins_earned") not in (None, base)
                    or base < (result.get("coins_earned") or 0)):
                return
            amount = facts.get("triple_coins")
            if triple:
                if base <= 20_000 and amount == 3 * base and facts.get("ad_free") is not False:
                    # Loot reconciliation uses offer_base as the confirmed payable amount.
                    result.update(coins_earned=3 * base, offer_base=3 * base, base_coins=base, free_triple=True)
            elif amount in (None, 3 * base):
                result.update(coins_earned=base, base_coins=base)
            return
        if page not in _RESULTS:
            return
        if isinstance(facts, CheckedResult):
            facts.result = result
        result["finish_page"] = page
        timer = facts.get("race_time")
        if mark := clock_mark(timer):
            previous = clock_mark(result.get("race_time"))
            if previous and previous != mark:
                result["finish_conflict"] = True
            else:
                result.update(race_time=timer, finish_page=page)
        if type(facts.get("finish_rank")) is int:
            result["finish_rank"] = facts["finish_rank"]
        if page == "rewards" and not result.get("free_triple") and (amount := facts.get("coins_earned")) is not None:
            if "coins_earned" in result and result["coins_earned"] != amount:
                result["coins_earned"] = None
            else:
                result["coins_earned"] = amount
    return record


@dataclass(frozen=True)
class SoloFinish:
    page: str | None
    timer: str | None
    hub: str
    acknowledged: bool
    safe: bool
    identity: str | None
    tickets: int | None
    ticket_reconciled: bool

    @classmethod
    def at_return(cls, run, now, safe: bool) -> SoloFinish:
        result = run.memo.result
        hub, identity = _HUBS[run.job]
        acknowledged = (run.permit is not None and run.permit.entry is run.race and run.permit.used
                        and run.memo.driven)
        timer = None if result.get("finish_conflict") else result.get("race_time")
        same_event = now.page == hub
        return cls(result.get("finish_page"), timer, now.page, acknowledged, safe,
                   now.facts.get(identity) if same_event and identity else None,
                   now.facts.get("tickets") if same_event else None, result.get("ticket_reconciled") is True)

    def objection(self, entry: Entry, receipt: Receipt) -> str | None:
        if entry.job not in _HUBS or receipt.source != "result":
            return "wrong_finish_mode"
        if entry.facts.get("solo_start_sent") is not True or self.acknowledged is not True:
            return "delivery_unconfirmed"
        if self.safe is not True or self.hub not in (*RETURN_MENUS, _HUBS[entry.job][0]):
            return "return_unconfirmed"
        if self.page not in (*_RESULTS, None) or (self.page is None and not entry.facts.get("witness")):
            return "finish_unconfirmed"
        cost = entry.facts.get("price")
        if entry.job == "daily.loot":
            if type(cost) is not int or cost != 0 or entry.facts.get("zero_ticket_verified") is not True:
                return "zero_ticket_unconfirmed"
        else:
            if self.identity and self.identity != entry.facts.get("event_identity"):
                return "another_event"
            if type(cost) is not int or cost not in ((1,) if entry.job == "daily.cups" else (1, 2)):
                return "ticket_reconcile_mismatch"
        return None
