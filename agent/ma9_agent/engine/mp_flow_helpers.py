"""Multiplayer selection contract, completion goals and rating protection."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, Protocol

from .evidence import Car
from .recovery import Fault


class Choice(str, Enum):
    READY = "ready"      # The detail page of a suitable car is open.
    EMPTY = "empty"      # No suitable car has fuel. Waiting is the only free remedy.
    UNSURE = "unsure"    # The list could not be read to the end.


class Drive(str, Enum):
    FINISHED = "finished"
    LOST = "lost"        # The driver gave up. The race may still be running.


@dataclass(frozen=True)
class Selection:
    choice: Choice
    reason: str = ""
    score: int | None = None
    facts: Mapping[str, Any] = field(default_factory=dict)
    fault: Fault = Fault.TRANSIENT     # What an unsure answer is a symptom of, if the selection could tell.
    car: Car | None = None             # Of a ready one: the car on the page that the selection saw last.


class MultiplayerPort(Protocol):
    """The two activities that stay outside the chart. Neither may press Start."""

    def choose(self, league: str) -> Selection: ...

    def drive(self, entered: Callable[[], None], *, joining: bool) -> Drive: ...


@dataclass(frozen=True)
class Goal:
    """Any reached target ends the job. Without a target it runs until stopped."""

    milestone: int | None = None
    rating: int | None = None
    rank: int | None = None
    leagues: frozenset[str] = frozenset()
    allowed_leagues: frozenset[str] = frozenset()
    combine: str = "any"
    optional_milestone: bool = False

    def reached(self, facts: Mapping) -> bool:
        ms_hit = self.milestone is not None and (facts.get("milestone") or 0) >= self.milestone
        rt_hit = self.rating is not None and (facts.get("rating") or 0) >= self.rating
        rk = facts.get("rank")
        rk_hit = self.rank is not None and type(rk) is int and 0 < rk <= self.rank
        lg_hit = facts.get("league") in self.leagues
        if self.combine == "milestone_and_league":
            return bool(ms_hit and lg_hit)
        if self.combine == "league_and_rank":
            return bool(lg_hit and rk_hit)
        return bool(ms_hit or rt_hit or rk_hit or lg_hit)

    def readable(self, facts: Mapping) -> bool:
        return ((self.milestone is None or self.optional_milestone or facts.get("milestone") is not None)
                and (self.rating is None or facts.get("rating") is not None)
                and (self.rank is None or facts.get("rank") is not None))


def _standing(kind: str, raw: Mapping) -> dict[str, Any] | None:
    from ..models import League
    from ..mp_event_screen import TRIAL_TIERS

    tiers = [t.label for t in League] if kind == "classic" else TRIAL_TIERS
    league, rating = raw.get("league"), raw.get("rating")
    if league not in tiers or type(rating) is not int or rating <= 0:
        return None
    return {"league": league, "rating": rating, "title": raw.get("title")}


def rating_loss(kind: str, before: Mapping, after: Mapping) -> str | None:
    """Why the series must not go on after this race. A gain never buys a later loss."""
    if kind == "weekend":
        if before.get("title") != after.get("title"):   # The weekend series has a rating, but no leagues.
            return "系列赛已变化"
        return "掉分保护" if after["rating"] < before["rating"] else None
    from ..models import League
    from ..mp_event_screen import TRIAL_TIERS

    old, new = _standing(kind, before or {}), _standing(kind, after or {})
    if old is None or new is None:
        return "评级未确认"
    if kind == "trial" and (not old["title"] or new["title"] != old["title"]):
        return "系列赛已变化"
    tiers = [t.label for t in League] if kind == "classic" else TRIAL_TIERS
    if tiers.index(new["league"]) < tiers.index(old["league"]):
        return "降段保护"
    if new["rating"] < old["rating"]:
        return "掉分保护"
    return None
