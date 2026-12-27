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
    observed_finish: bool = False

    @classmethod
    def at_return(cls, run, now, safe: bool) -> SoloFinish:
        result = run.memo.result
        hub, identity = _HUBS[run.job]
        route = getattr(run.memo.port, "route_info", None) or {}
        # Driving telemetry never replaces the delivered start and the actual result.
        route_error = route.get("error") or route.get("input_failures")
        if run.job != "daily.loot":
            route_error = route_error or route.get("takeover")
        acknowledged = (not run.input_unconfirmed and not route_error and run.permit is not None
                        and run.permit.entry is run.race and run.permit.used)
        timer = None if result.get("finish_conflict") else result.get("race_time")
        return cls(result.get("finish_page"), timer, now.page, acknowledged, safe and now.page == hub,
                   now.facts.get(identity) if identity else None, now.facts.get("tickets"),
                   result.get("ticket_reconciled") is True,
                   run.memo.driven and route.get("observed_finish") is True)

    def distinct_loot_payout(self, entry: Entry, previous: Entry, receipt: Receipt) -> bool:
        """Deterministic TouchDrive laps can finish in the same millisecond.

        Only disambiguate after a separately witnessed live lap and an exact
        new payout. An unchanged wallet, a pack or a repeated screen is insufficient.
        """
        if (entry.job != "daily.loot" or not self.observed_finish or not receipt.coins
                or receipt.coins > 20_000 or any(receipt.passive_awards or ())):
            return False
        before, after = entry.facts["before"], receipt.after
        prior = previous.facts.get("before")
        if not isinstance(prior, (list, tuple)) or len(prior) != 2 or type(prior[1]) is not int:
            return False
        return (before[1] > prior[1] and before[0] == after[0]
                and after[1] - before[1] == receipt.coins)

    def objection(self, entry: Entry, receipt: Receipt) -> str | None:
        if entry.job not in _HUBS or receipt.source != "result":
            return "wrong_finish_mode"
        if entry.facts.get("solo_start_sent") is not True or self.acknowledged is not True:
            return "delivery_unconfirmed"
        timer = clock_mark(self.timer)
        if (not timer or self.page not in _RESULTS or entry.facts.get("witness") == "menus"
                or len(receipt.marks) != 2 or receipt.marks[0] != timer):
            return "finish_unconfirmed"
        before, after = entry.facts.get("before"), receipt.after
        if any(not isinstance(b, (tuple, list)) or len(b) != 2
               or any(type(v) is not int or v < 0 for v in b) for b in (before, after)):
            return "balance_unreadable"
        if after[0] < before[0] or after[1] < before[1]:
            return "balance_disagrees"
        if receipt.coins is not None and (type(receipt.coins) is not int or receipt.coins < 0):
            return "no_income"
        if self.safe is not True or self.hub != _HUBS[entry.job][0]:
            return "return_unconfirmed"
        cost = entry.facts.get("price")
        if entry.job == "daily.loot":
            if type(cost) is not int or cost != 0 or entry.facts.get("zero_ticket_verified") is not True:
                return "zero_ticket_unconfirmed"
        else:
            left = entry.facts.get("tickets")
            if not self.identity or self.identity != entry.facts.get("event_identity"):
                return "another_event"
            if (self.ticket_reconciled is not True or type(cost) is not int
                    or cost not in ((1,) if entry.job == "daily.cups" else (1, 2))
                    or type(left) is not int or not cost <= left <= 10
                    or type(self.tickets) is not int or not left - cost <= self.tickets <= left - cost + 1):
                return "ticket_reconcile_mismatch"
        return None
