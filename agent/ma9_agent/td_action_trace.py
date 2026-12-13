"""Sparse strategy exceptions. This observer has no device or scheduling authority."""
from __future__ import annotations


class ActionTrace:
    """Track the last writer per actuator channel within one driving tick.

    Entries are [capture tick, zero-based index in the strategy, reason].
    An omitted entry is not proof of submission. Submissions belong to the
    actuator's input log. A strategy action can have deferred components.
    """

    LIMIT = 256

    def __init__(self):
        self.tick = 0
        self.exceptions = []
        self.dropped = 0
        self._owners = {}

    def begin(self, tick):
        self.tick = tick if tick is not None else self.tick + 1
        self._owners.clear()

    def skip(self, index, reason):
        if index is None:
            return
        if len(self.exceptions) < self.LIMIT:
            self.exceptions.append([self.tick, index, reason])
        else:
            self.dropped += 1

    def write(self, index, channel, value):
        previous = self._owners.get(channel)
        if previous is not None:
            owner, prior = previous
            reason = "merged" if prior == value else "overridden"
            self.skip(owner, f"{channel}_{reason}")
        self._owners[channel] = (index, value)

    def finish(self, command):
        # A later visual policy may replace a strategy brake command.
        brake = self._owners.get("brake")
        if brake is not None and brake[1] != command.drift_cmd:
            self.skip(brake[0], "brake_overridden")
