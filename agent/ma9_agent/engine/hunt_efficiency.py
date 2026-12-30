"""Per-task car-hunt decisions. No inventory, wallet, reward count or input authority."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable

from .car_picker.policy import canonical_car_key

if TYPE_CHECKING:
    from .hunt_objectives import HuntObjective


MAXED = "hunt_car_maxed"
NO_MORE = "no_more_obtainable_rewards"


def _positive(value) -> bool:
    return type(value) is int and value > 0


def _key(car) -> str:
    return canonical_car_key(car) if isinstance(car, str) else ""


@dataclass(frozen=True)
class HuntPlan:
    """Garage ranking constraints. Only previously successful cars bypass the score floor."""
    priority_cars: tuple[str, ...] = ()
    excluded_keys: frozenset[str] = frozenset()
    min_score: int | None = None
    allow_any_fallback: bool = False
    stop: bool = False
    reason: str = ""
    message: str = ""
    full_keys: frozenset[str] = frozenset()

    def accepts(self, car: str | None, score: int | None) -> bool:
        key = _key(car)
        if self.stop or not key or key in self.excluded_keys or not _positive(score):
            return False
        if self.min_score is not None and score <= self.min_score and key not in self.full_keys:
            return False
        return self.allow_any_fallback or any(_key(title) == key for title in self.priority_cars)


def _unknown():
    return HuntPlan(stop=True, reason="hunt_unknown", message="未能核实奖励栏或结算记录，已停止用票。")


def _pending(c):
    return not c.locked and not c.repeat and c.done < c.total


def _valid(c):
    return (c.locked or c.repeat or c.reward in ("key", "blueprint") and _positive(c.total)
            and type(c.done) is int and 0 <= c.done <= c.total)


def _slot(c):
    return ("locked", c.car) if c.locked else (c.reward, c.car, c.total)


class HuntEfficiency:
    """Only a reconciled counter delta or observed award proves a productive run."""

    def __init__(self, finite_only=False):
        self.finite_only = finite_only
        self.missed = set()
        self.zero_reward_streak = 0

    def plan(self, cards: Iterable[HuntObjective], *, complete=False) -> HuntPlan:
        cards = tuple(cards)
        if any(c.reward == "key" and not c.locked and (c.tone == "complete" or c.met is True
               or _positive(c.total) and c.done == c.total) for c in cards):
            return HuntPlan(stop=True, reason=MAXED)
        if not complete or not cards or not all(map(_valid, cards)):
            return _unknown()
        finite = [c for c in cards if _pending(c)]
        packs = [c for c in cards if c.repeat and not c.locked]
        if not finite and (self.finite_only or not packs):
            return HuntPlan(stop=True, reason=MAXED)
        if self.zero_reward_streak >= 2 and (packs or any(not c.car for c in finite)):
            return HuntPlan(stop=True, reason=NO_MORE)
        active = finite if self.finite_only else finite + packs
        priority = tuple(dict.fromkeys(c.car for c in active if c.car and _key(c.car) not in self.missed))
        general = any(not c.car for c in active)
        if not priority and not general:
            return HuntPlan(stop=True, reason=NO_MORE)
        return HuntPlan(priority, frozenset(self.missed), allow_any_fallback=general,
                        reason="hunt_priority" if priority else "hunt_highest")

    def record(self, before_cards, after_cards, *, car, complete=False, reward_drop_seen=False):
        plan = self.plan(after_cards, complete=complete)
        if plan.stop:
            return plan
        if tuple(map(_slot, before_cards)) != tuple(map(_slot, after_cards)):
            return _unknown()
        pairs = [(a, b) for a, b in zip(before_cards, after_cards) if not a.locked and not a.repeat]
        if any(b.done < a.done for a, b in pairs):
            return _unknown()
        gained = {_key(a.car) for a, b in pairs if b.done > a.done}
        self.zero_reward_streak = 0 if reward_drop_seen or gained else self.zero_reward_streak + 1
        key = _key(car)
        if key and not reward_drop_seen and key not in gained and any(
                _pending(a) and _key(a.car) == key for a, _ in pairs):
            self.missed.add(key)
        return self.plan(after_cards, complete=True)
