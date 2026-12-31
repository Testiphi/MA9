"""The two balances of the account, as one uninterrupted sign-in saw them.

Only independent, verified captures can advance the wallet baseline.
An authorized refill consumes its own receipt before changing that baseline.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Mapping
import uuid

from ..fuel_ocr import fuel_pair
from .evidence import Car, Risk, Sighting, Vote
from .ledger import Balance
from .recovery import Fault, FaultError


def balance_of(facts: Mapping) -> Balance | None:
    """Both numbers or nothing. Half a reading proves nothing about the other half."""
    pair = facts.get("blue_tokens"), facts.get("coins")
    return pair if all(type(n) is int and n >= 0 for n in pair) else None


def observed_wallet(facts: Mapping) -> Balance:
    """Read each counter independently. Never carry an old value into a missing field."""
    return tuple(n if type(n) is int and n >= 0 else None for n in (facts.get("blue_tokens"), facts.get("coins")))


TICKET_RECHECK = frozenset({"another_price", "ticket_cost_unconfirmed", "tickets_not_confirmed",
                            "zero_ticket_unconfirmed"})


def ticket_admission(facts: Mapping, expected: Mapping | None = None) -> str | None:
    """Return a blocking reason, or None. A button proves a price, never the remaining stock."""
    if expected is not None and (reason := ticket_admission(expected)):
        return reason
    cost, left = facts.get("price", facts.get("ticket_cost")), facts.get("tickets")
    zero = facts.get("zero_ticket_verified") is True
    # An unpriced multiplayer Play button is never evidence of a free credits race.
    free = facts.get("free_play_verified") is True and facts.get("event_kind") != "credits"
    if facts.get("cost_unconfirmed"):
        return "ticket_cost_unconfirmed"
    if expected is not None:
        previous = expected.get("price", expected.get("ticket_cost"))
        # MP has a lit, unpriced Play button. Loot must prove the zero badge again.
        if previous == 0 and expected.get("free_play_verified") is True:
            free = free or facts.get("start_lit") is True
        if cost is None and previous == 0 and (zero or free):
            cost = 0
        if type(cost) is not int or cost != previous:
            return "another_price"
        if expected.get("zero_ticket_verified") is True and not zero:
            return "zero_ticket_unconfirmed"
    if type(cost) is int and type(left) is int and 0 <= left < cost:
        return "tickets_exhausted"
    if type(cost) is not int or cost not in (0, 1, 2):
        return "ticket_cost_unconfirmed"
    if facts.get("ticket_cost") is not None and (
            type(facts["ticket_cost"]) is not int or facts["ticket_cost"] != cost):
        return "another_price"
    if cost == 0:
        return None if zero or free else "zero_ticket_unconfirmed"
    if zero or free:
        return "another_price"
    if type(left) is not int or not 0 <= left <= 10:
        return "tickets_not_confirmed"
    if expected is not None and left not in (expected["tickets"], expected["tickets"] + 1):
        return "tickets_not_confirmed"
    return None


def verified_cost(facts: Mapping) -> bool:
    return ticket_admission(facts) is None


def review_tickets(seen: Sighting, expected: Mapping | None = None) -> str | None:
    if not seen.complete or seen.obs.ocr_reused or seen.obs.reused_from is not None or seen.read.provisional:
        return "tickets_not_confirmed"
    return ticket_admission(seen.facts, expected)


def request_issue(facts, opened_cost, permit):
    price = facts.get("price")
    if any(p is not None and p != price for p in (opened_cost, permit and permit.price)):
        return "another_price"
    return ticket_admission(facts) or ("ticket_cost_unconfirmed" if price is None else None)


def match_fuel_evidence(car: Car, chosen: Car | None, facts: Mapping, expected: Mapping) -> str | None:
    """Compare vehicle identity separately from usable fuel. A full banner may only prove one unit."""
    if (type(car.fuel) is not int or car.fuel < 1 or facts.get("blocked") or facts.get("dry_label_visible")
            or facts.get("fuel_countdown") or facts.get("spend_prompt") or fuel_pair(facts.get("fuel_text"))[0] == 0):
        return "fuel_not_confirmed"
    if chosen and any(a is not None and b is not None and a != b for a, b in zip(car[:2], chosen[:2])):
        return "another_car"
    for key in ("score", "vehicle_id", "vehicle_title", "league"):
        if facts.get(key) is not None and expected.get(key) is not None and facts[key] != expected[key]:
            return "another_car"
    return None


def delegated_evidence(seen: Sighting, pages, facts: dict) -> str | None:
    """Bind a delegated request to its own detail frame before Gateway checks a new one."""
    read, chosen = Car.of(seen.facts), facts.get("car")
    if seen.page not in pages or match_fuel_evidence(read, chosen, seen.facts, facts):
        return "chosen_car_not_confirmed"
    facts["car"] = read.or_else(chosen) if chosen else read
    if seen.facts.get("zero_ticket_verified") is True:
        facts["zero_ticket_verified"] = True
    return review_tickets(seen, facts)


def _loot_navigation(facts):
    # The hub's verified free selection opens the garage. Start requires a new zero badge.
    return (facts.get("nav_node") == "daily.loot_hub" and facts.get("ready") is True
            and type(facts.get("ticket_cost")) is int and facts["ticket_cost"] == 0
            and facts.get("price") is None and not facts.get("cost_unconfirmed"))


def _opening_issue(seen, original, refill):
    if seen.page != original.page:
        return "tickets_not_confirmed"
    if seen is not original and any(seen.facts.get(k) != original.facts.get(k) for k in ("price", "ticket_cost")):
        return "another_price"
    issue = review_tickets(seen, original.facts if seen is not original and not refill else None)
    if issue == "zero_ticket_unconfirmed" and _loot_navigation(original.facts) and _loot_navigation(seen.facts):
        return None
    if issue == "tickets_exhausted" and refill:
        # This only opens the selection for an already authorized refill. Never grants Start.
        if ((seen.facts.get("ticket_cost"), seen.facts.get("tickets")) == (refill.cost, refill.tickets)
                and balance_of(seen.facts) == refill.balance):
            return None
    return issue


def _confident(seen, key, amount):
    score = seen.facts.get(key, 1.)
    if type(score) not in (int, float) or not .9 <= score <= 1:
        return False
    # The reader may have verified a clipped field independently. A matching
    # low-score source row must not shorten the confirmation window.
    if type(amount) is not int:
        return True
    height = getattr(seen.obs.frame, "shape", (0,))[0]
    for word in seen.obs.evidence.words:
        top_bar = word.y < height*.12
        if height and top_bar != (seen.page != "rewards"):
            continue
        if word.score < .9 and word.text.rstrip("+十").replace(",", "").replace(".", "") == str(amount):
            return False
    return True


class SettlementVote:
    """Keep optional earnings out of the receipt until two independent captures agree."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.seq, self.count, self.since = None, 0, None
        self.vote = Vote(2)

    def observe(self, seen):
        obs = seen.obs
        if (seen.page != "rewards" or not seen.spec or seen.spec.modal or seen.spec.hazard
                or seen.raw.level >= Risk.OFFER):
            if self.seq is not None:
                self.reset()
            return seen
        if self.seq is None or obs.seq < self.seq or obs.seq > self.seq+1 or obs.at < self.since:
            self.reset()
            self.since = obs.at
        fresh = obs.complete and not obs.ocr_reused and obs.reused_from is None and not seen.read.provisional
        amount = seen.facts.get("coins_earned")
        if not fresh or type(amount) is not int or amount < 0 or not _confident(seen, "coins_confidence", amount):
            amount = None
        if obs.seq != self.seq:
            self.seq = obs.seq
            self.count += 1
            self.vote.push(amount, obs.at, obs.done, obs.ocr_done)
        elif amount != self.vote.value:
            self.vote.push(None)
        if amount is not None and self.vote.count >= 2:
            return seen
        # Bound only the statistical wait. Never manufacture an amount or clear another veto.
        wait = self.count < 3 and (obs.ocr_done or obs.at)-self.since < 4.
        facts = dict(seen.facts, coins_earned=None)
        # A rolling counter is not a page transition. Keep any other identity anchors.
        identity = seen.read.identity
        if identity == (seen.facts.get("coins_earned"),):
            identity = (None,)
        return replace(seen, read=replace(seen.read, identity=identity, facts=facts, provisional=not fresh or wait))


class Purse:
    """Passive by default. A spending guard can opt into a hard stop on confirmed loss."""
    STEADY = 3

    def __init__(self, verified_need: int = STEADY, blue_fuse: bool = False):
        if type(verified_need) is not int or verified_need < 2 or type(blue_fuse) is not bool:
            raise ValueError("invalid wallet policy")
        self.verified_need, self.blue_fuse = verified_need, blue_fuse
        self._capture: int | float | None = None
        self._opening = None
        self.reconnect()

    def open_selection(self, run, seen, send):
        """A prescribed car can go directly to the HUD. Guard Gateway's late recaptures too."""
        from .gateway import Dispatch, Verdict

        facts, memo = seen.facts, run.memo
        if not any(k in facts for k in ("ticket_cost", "price", "tickets", "cost_unconfirmed")):
            return send()
        refill = getattr(memo, "refill_request", None)
        if refill and (memo.preview or memo.refill_attempted or refill.session != self.session
                       or not callable(getattr(refill.service, "refill", None))
                       or refill.service is not getattr(memo.port, "ticket_refiller", None)
                       or refill.identity != memo.event_identity or refill.balance != self.known):
            refill = None
        if reason := _opening_issue(seen, seen, refill):
            return Dispatch(Verdict.HOLD, reason)
        self._opening = seen, refill
        try:
            result = send()
        except FaultError as exc:
            if exc.reason not in TICKET_RECHECK and exc.reason != "tickets_exhausted":
                raise
            return Dispatch(Verdict.HOLD, exc.reason)
        finally:
            self._opening = None
        if result.dispatched:
            run.opened_cost = facts.get("ticket_cost", facts.get("price"))
        return result

    def reconnect(self) -> None:
        """A new process, a restarted client or a lost session. Somebody else may have used the
        account since, so the first steady reading becomes the baseline and earlier receipts expire."""
        self.session = uuid.uuid4().hex[:12]
        self.known: Balance | None = None
        self._blue = None
        self.blue_dropped = False
        self.interrupt()

    @property
    def has_steady(self) -> bool:
        return self._steady is not None

    @property
    def samples(self) -> int:
        """Number of consecutive matching captures, without exposing the wallet."""
        return self._vote.count

    def interrupt(self) -> None:
        """Whatever was read before does not count towards a steady balance any more."""
        self._vote, self._latest, self._steady = Vote(self.STEADY), None, None
        self._verified = False
        self._tokens = Vote(2)

    def watch(self, sighting: Sighting) -> None:
        """Every frame that was read, also one of an unknown page, of a popup or after a gap. Those start over."""
        if self._opening and (issue := _opening_issue(sighting, *self._opening)):
            self.interrupt()
            raise FaultError(Fault.TRANSIENT, issue)
        obs = sighting.obs
        # Observer owns the sequence for the gateway's lifetime, including across reconnects.
        # Timestamp-only adapters without a Sighting do not have an observer sequence.
        capture = obs.seq if isinstance(sighting, Sighting) else obs.at
        fresh = obs.complete and not obs.ocr_reused and obs.reused_from is None
        if self._capture is None:
            self.interrupt()  # Standalone read() calls cannot seed a gateway proof.
        elif capture <= self._capture:
            if not fresh or capture != self._capture or sighting.facts is not self._latest:
                self.interrupt()
            return
        if isinstance(sighting, Sighting) and self._capture is not None and capture != self._capture+1:
            self.interrupt()
        self._capture = capture
        if not fresh or (self._vote.at is not None and obs.at < self._vote.at):
            self.interrupt()
            return
        facts = sighting.facts
        verified = isinstance(sighting, Sighting) and sighting.spec is not None
        if verified != self._verified:
            self.interrupt()
            self._verified = verified
        if verified:
            blue, coins = observed_wallet(facts)
            if (sighting.read.provisional or sighting.spec.modal or sighting.spec.hazard
                    or not _confident(sighting, "wallet_confidence", blue)):
                self.interrupt()
                return
            self._vote.need = self.verified_need
            blue = self._tokens.push(blue, obs.at, obs.done, obs.ocr_done)
            if blue is not None:
                self._check_blue(blue)
            if not _confident(sighting, "coins_confidence", coins):
                self._vote, self._steady, self._latest = Vote(self.verified_need), None, None
                return
        self._push(facts, obs.at, obs.done, obs.ocr_done)

    def _push(self, facts: Mapping, at: float | None = None, done: float | None = None,
              ocr_done: float | None = None) -> None:
        self._latest, self._steady = facts, self._vote.push(balance_of(facts), at, done, ocr_done)

    def read(self, facts: Mapping) -> Balance | None:
        """The balance on the page that was seen last, once it is steady."""
        if facts is not self._latest:
            if self._capture is not None:
                return None  # Only watch() can add a sample on a gateway. Never count copies or stale facts.
            self._push(facts)
        elif self._capture is not None and balance_of(facts) != self._vote.value:
            self.interrupt()  # A mutated mapping is no longer the pair read from this capture.
            return None
        if self._steady is not None and self._verified:
            self.check(self._steady)
        return self._steady

    def monitor(self, facts: Mapping) -> Balance:
        """Race telemetry only. It cannot verify a purchase, refill or a receipt amount."""
        if self._capture is not None and facts is not self._latest:
            return None, None
        pair = observed_wallet(facts)
        if self._steady is not None and pair == self._steady and self._verified:
            self.check(pair)
        return pair

    def _check_blue(self, blue):
        if self._blue is not None and blue < self._blue:
            self.blue_dropped = True
            if self.blue_fuse:
                raise FaultError(Fault.WALLET, "blue_tokens_dropped")
        self._blue = blue

    def check(self, balance: Balance) -> None:
        """Record an independently verified pair, never authorize a spend by a delta."""
        if balance and len(balance) == 2 and all(type(n) is int and n >= 0 for n in balance):
            self._check_blue(balance[0])
            self.known = tuple(balance)

    def accept_refill(self, before, after, service) -> None:
        """Consume a single verified event receipt before the next independent wallet vote."""
        from ..event_refill import EventRefiller

        if (not isinstance(service, EventRefiller) or tuple(before.balance) != self.known
                or before.identity != after.identity or after.cost != before.cost
                or before.tickets >= before.cost or after.tickets < after.cost
                or after.balance[1] < before.balance[1] or not 0 < before.balance[0] - after.balance[0] <= 50
                or not service.consume_transition(before, after)):
            raise FaultError(Fault.WALLET, "refill_unconfirmed")
        self.interrupt()
        self.known = tuple(after.balance)
        self._blue = self.known[0]
