"""Typed failures and the one table that says what happens next.

Every failure has a kind, and every kind has exactly one ladder. Limits apply
to a sliding window rather than to the whole session. A week-long run therefore
survives any number of isolated faults, while a burst still escalates quickly.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping

HOUR = 3600.0
DAY = 24 * HOUR


class Fault(str, Enum):
    TRANSIENT = "transient"          # Evidence never became good enough. Nothing is known to be wrong.
    LOST = "lost"                    # A known page that this workflow cannot use.
    STUCK = "stuck"                  # No progress within the budget.
    NETWORK = "network"              # Connection or matchmaking refused, nothing started.
    SESSION = "session"              # Another device took over the account.
    CLIENT = "client"                # The game is not running or not in the foreground.
    SPENDING = "spending"            # The next input might have cost something.
    WALLET = "wallet"                # The balance really dropped.
    START_UNKNOWN = "start_unknown"  # A race may or may not have been started.
    HOST = "host"                    # Our own storage failed, so starts cannot be recorded.
    BUG = "bug"                      # An exception in our code.


class FaultError(RuntimeError):
    """Raised by adapters that already know what kind of failure they met."""

    def __init__(self, fault: Fault, reason: str):
        super().__init__(reason)
        self.fault, self.reason = fault, reason


class Step(str, Enum):
    RETRY = "retry"            # Run the same job again from its first state.
    RESTART = "restart"        # Restart the game client. Sends no input to any dialog.
    PARK = "park"              # Leave this job alone for a while and do others.
    PARK_DAY = "park_day"      # Leave this job alone until the next game day.
    HALT = "halt"              # Only a person can continue safely.


@dataclass(frozen=True)
class Rung:
    step: Step
    limit: int = 1
    window: float = HOUR
    delays: tuple[float, ...] = (0.0,)


HALT = (Rung(Step.HALT),)
LADDERS: Mapping[Fault, tuple[Rung, ...]] = {
    Fault.TRANSIENT: (Rung(Step.RETRY, 3, HOUR, (3, 15, 60)), Rung(Step.RESTART, 2, 6 * HOUR),
                      Rung(Step.PARK, 6, DAY, (1800,)), Rung(Step.PARK_DAY)),
    Fault.LOST: (Rung(Step.RETRY, 2, HOUR, (3, 20)), Rung(Step.RESTART, 2, 6 * HOUR),
                 Rung(Step.PARK, 4, DAY, (1800, 3600)), Rung(Step.PARK_DAY)),
    Fault.STUCK: (Rung(Step.RETRY, 1, HOUR, (5,)), Rung(Step.RESTART, 3, 6 * HOUR),
                  Rung(Step.PARK, 4, DAY, (1800, 3600)), Rung(Step.PARK_DAY)),
    Fault.NETWORK: (Rung(Step.RETRY, 6, HOUR, (5, 15, 40, 90, 180, 300)), Rung(Step.RESTART, 2, 6 * HOUR),
                    Rung(Step.PARK, 12, DAY, (900, 1800, 3600))),
    # The parks together outlast the restart window, so a client that keeps crashing gets new attempts.
    Fault.CLIENT: (Rung(Step.RESTART, 6, 6 * HOUR, (0, 5, 30, 120)), Rung(Step.PARK, 16, DAY, (1800,)),
                   Rung(Step.HALT)),
    # Logging in again takes the account back from whoever is using it, so give them time first.
    Fault.SESSION: (Rung(Step.PARK, 1, 6 * HOUR, (3600,)), Rung(Step.RESTART, 1, 6 * HOUR),
                    Rung(Step.PARK, 4, DAY, (3 * HOUR,)), Rung(Step.PARK_DAY, 2, 7 * DAY), Rung(Step.HALT)),
    # Restarting the client abandons a dialog without touching it.
    Fault.SPENDING: (Rung(Step.RESTART, 3, DAY, (2,)), Rung(Step.PARK_DAY, 3, 7 * DAY), Rung(Step.HALT)),
    # The lost race stays counted. The same event waits for a new day, others may go on.
    # This allows at most one doubtful start per event and day.
    Fault.START_UNKNOWN: (Rung(Step.PARK_DAY, 1, HOUR), Rung(Step.HALT)),
    Fault.BUG: (Rung(Step.RETRY, 1, HOUR, (5,)), Rung(Step.RESTART, 1, 6 * HOUR), Rung(Step.PARK_DAY, 3, 7 * DAY),
                Rung(Step.HALT)),
    Fault.WALLET: HALT,
    Fault.HOST: HALT,
}
# These describe the device or the account. Changing the job does not make them go away.
SHARED = frozenset({Fault.CLIENT, Fault.SESSION})


@dataclass(frozen=True)
class Plan:
    step: Step
    delay: float
    attempt: int


class Recovery:
    """Chooses the lowest rung that still has budget in its window."""

    def __init__(self, ladders=LADDERS, state: Mapping[str, Any] | None = None):
        missing = [f.value for f in Fault if not ladders.get(f)]
        if missing:
            raise ValueError(f"no recovery for {missing}")
        self.ladders = ladders
        self._used: dict[str, deque] = {k: deque(v) for k, v in (state or {}).items()}

    def plan(self, job: str, fault: Fault, now: float) -> Plan:
        scope = "*" if fault in SHARED else job
        for index, rung in enumerate(self.ladders[fault]):
            used = self._used.setdefault(f"{scope}|{fault.value}|{index}|{rung.step.value}", deque())
            while used and not 0 <= now - used[0] < rung.window:
                used.popleft()  # Also drops marks from the future after a clock correction.
            if rung.step is Step.HALT or len(used) < rung.limit:
                used.append(now)
                return Plan(rung.step, rung.delays[min(len(used), len(rung.delays)) - 1], len(used))
        return Plan(Step.HALT, 0.0, 1)

    def succeeded(self, job: str) -> None:
        """A finished round proves the simple retries worked. Rarer steps keep their own window."""
        for key in [k for k in self._used if k.startswith(job + "|") and k.endswith("|" + Step.RETRY.value)]:
            del self._used[key]

    def state(self) -> dict[str, list[float]]:
        return {k: list(v) for k, v in self._used.items() if v}
