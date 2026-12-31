"""Interpret one selected solo event. No frame, input, purse or ledger authority."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import ceil

from .event_profile import EventProfile


@dataclass(frozen=True, slots=True)
class StandardSoloEventPlugin:
    profile: EventProfile

    @classmethod
    @lru_cache(maxsize=32)
    def for_event(cls, event_id: str) -> StandardSoloEventPlugin:
        return cls(EventProfile.load(event_id))

    def matches_gallery(self, title: str, *, featured: bool, description: str = "") -> bool:
        """Match only the selected card. Other cards and passive posters are separate evidence."""
        if not isinstance(title, str) or not isinstance(description, str) or type(featured) is not bool:
            return False
        profile = self.profile
        heading = "".join(title.split())
        text = heading + "".join(description.split())
        return ((featured or profile.allow_without_featured)
                and not any(term in text for term in profile.negative_anchors)
                and any(term in heading for term in profile.positive_anchors))

    def accepts_ticket_cost(self, cost: object) -> bool:
        return type(cost) is int and cost in self.profile.allowed_ticket_costs

    def ticket_contract(self) -> dict:
        """Additive proof metadata. Never synthesize observed price or authorize a debit."""
        p = self.profile
        return dict(event_id=p.event_id, mode_key=p.mode_key, allowed_ticket_costs=p.allowed_ticket_costs)

    def picker_parameters(self, recommended_rating: int, *, grade: str | None = None) -> dict:
        """Constrain the native picker. It still owns availability, fuel and vehicle checks."""
        if type(recommended_rating) is not int or recommended_rating < 0:
            raise ValueError("Invalid recommended rating")
        p = self.profile
        if grade is not None and (grade not in tuple("DCBAS") or p.allowed_classes and grade not in p.allowed_classes):
            raise ValueError("Grade outside profile")
        return dict(picker_strategy=p.picker_strategy, min_rating_ratio=p.min_rating_ratio,
                    min_rating=ceil(recommended_rating * p.min_rating_ratio),
                    allowed_classes=(grade,) if grade else p.allowed_classes,
                    allowed_stars=p.allowed_stars, priority_override_key=p.priority_override_key)
