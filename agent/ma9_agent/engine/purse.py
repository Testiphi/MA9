"""The two balances of the account, as one uninterrupted sign-in saw them.

Nothing in this package can spend, so neither balance may ever fall. A fall is
a fault that comes before everything else, also before a race that just ended.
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


class Purse:
    STEADY = 3       # Equal readings in a row before a number is believed.

    def __init__(self):
        self.reconnect()

    def reconnect(self) -> None:
        """A new process, a restarted client or a lost session. Somebody else may have used the
        account since, so the first steady reading becomes the baseline and earlier receipts expire."""
        self.session = uuid.uuid4().hex[:12]
        self.known: Balance | None = None
        self.interrupt()

    def interrupt(self) -> None:
        """Whatever was read before does not count towards a steady balance any more."""
        self._vote, self._latest, self._steady = Vote(self.STEADY), None, None

    def watch(self, sighting: Sighting) -> None:
        """Every frame that was read, also one of an unknown page, of a popup or after a gap. Those start over."""
        self._push(sighting.facts, sighting.obs.at, sighting.obs.done, sighting.obs.ocr_done)

    def _push(self, facts: Mapping, at: float | None = None, done: float | None = None,
              ocr_done: float | None = None) -> None:
        self._latest, self._steady = facts, self._vote.push(balance_of(facts), at, done, ocr_done)

    def read(self, facts: Mapping) -> Balance | None:
        """The balance on the page that was seen last, once it is steady. Raises when it fell."""
        if facts is not self._latest:
            self._push(facts)
        if self._steady is not None:
            self.check(self._steady)
        return self._steady

    def check(self, balance: Balance) -> None:
        """Compare a balance that is already verified."""
        balance = tuple(balance)
        for name, now, before in zip(("blue_tokens", "coins"), balance, self.known or balance):
            if now < before:
                raise FaultError(Fault.WALLET, f"{name}_dropped")
        self.known = balance
