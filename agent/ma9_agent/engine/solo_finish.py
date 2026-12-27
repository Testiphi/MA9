"""Evidence of a completed native single-player race, independent of its optional coin amount."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping, TYPE_CHECKING

if TYPE_CHECKING:
    from .ledger import Entry, Receipt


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


def record_result(result: dict, page: str):
    """Only the frame rechecked at a delivered result action contributes a time or race amount."""
    def record(facts: Mapping[str, Any], sent: bool) -> None:
        if not sent or page not in _RESULTS:
            return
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
        # Triple offers and passive cards do not prove the base race amount.
        if page == "rewards" and (amount := facts.get("coins_earned")) is not None:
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
