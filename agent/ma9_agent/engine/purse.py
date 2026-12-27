"""The two balances of the account, as one uninterrupted sign-in saw them.

Balances are display telemetry. Payment and refill decisions need their own
local evidence. A sequence of OCR values is never a spending verdict.
"""
from __future__ import annotations

from typing import Mapping
import uuid

from .evidence import Sighting, Vote
from .ledger import Balance
from .recovery import Fault, FaultError


def balance_of(facts: Mapping) -> Balance | None:
    """Both numbers or nothing. Half a reading proves nothing about the other half."""
    pair = facts.get("blue_tokens"), facts.get("coins")
    return pair if all(type(n) is int and n >= 0 for n in pair) else None


def observed_wallet(facts: Mapping) -> Balance:
    """Read each counter independently. Never carry an old value into a missing field."""
    return tuple(n if type(n) is int and n >= 0 else None for n in (facts.get("blue_tokens"), facts.get("coins")))


def verified_cost(facts: Mapping) -> bool:
    """Only a positively verified free or ticketed race can use optional wallet readings."""
    price, tickets = facts.get("price"), facts.get("tickets")
    if type(price) is not int:
        return False
    if price == 0:
        return facts.get("zero_ticket_verified") is True or facts.get("free_play_verified") is True
    return price in (1, 2) and (facts.get("ticket_button_verified") is True
                                or type(tickets) is int and price <= tickets <= 10)


class Purse:
    STEADY = 3       # Equal readings in a row before a number is believed.

    def __init__(self):
        self._capture: int | float | None = None
        self.reconnect()

    def reconnect(self) -> None:
        """A new process, a restarted client or a lost session. Somebody else may have used the
        account since, so the first steady reading becomes the baseline and earlier receipts expire."""
        self.session = uuid.uuid4().hex[:12]
        self.known: Balance | None = None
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

    def watch(self, sighting: Sighting) -> None:
        """Every frame that was read, also one of an unknown page, of a popup or after a gap. Those start over."""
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
        self._capture = capture
        if not fresh or (self._vote.at is not None and obs.at < self._vote.at):
            self.interrupt()
            return
        self._push(sighting.facts, obs.at, obs.done, obs.ocr_done)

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
        if self._steady is not None:
            self.check(self._steady)
        return self._steady

    def monitor(self, facts: Mapping) -> Balance:
        """Race telemetry only. It cannot verify a purchase, refill or a receipt amount."""
        if self._capture is not None and facts is not self._latest:
            return None, None
        pair = observed_wallet(facts)
        if self._steady is not None and pair == self._steady:
            self.known = pair
        return pair

    def check(self, balance: Balance) -> None:
        """Record a complete observation without deriving permissions from a counter delta."""
        if balance and len(balance) == 2 and all(type(n) is int and n >= 0 for n in balance):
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
