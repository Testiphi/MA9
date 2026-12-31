"""Pure data contracts for the reusable 4-layer ``engine/car_picker/`` subsystem.

Zero OpenCV, OCR, device, or legacy workflow imports.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Mapping

from ..evidence import Car
from ..recovery import Fault


@dataclass(frozen=True)
class SwipeOpenedDetail:
    seen: Any
    direction: str = ""


class PickerStatus(str, Enum):
    """Terminal outcome of a ``CarPicker.pick`` invocation."""

    READY = "ready"      # Chosen car opened on ``detail`` with verified fuel & TouchDrive ON.
    EMPTY = "empty"      # Full list swept to end with 0 uncertain cards and 0 fuelled eligible cars.
    UNSURE = "unsure"    # Incomplete scan, unreadable card fields, or unconfirmed detail landing.


class PolicyAction(str, Enum):
    """Pure policy action decided from the current visible cards and ``ScanSummary``."""

    PICK = "pick"
    SCROLL_NEXT = "scroll_next"
    SCROLL_PREV = "scroll_prev"
    EMPTY = "empty"
    UNSURE = "unsure"


@dataclass(frozen=True)
class CarCandidate:
    """Normalized observation of one vehicle card in a garage carousel."""

    vehicle_id: str | None
    title: str | None
    score: int | None
    max_score: int | None
    fuel: int | None
    capacity: int | None
    stars: int | None
    max_stars: int | None
    point: tuple[int, int]
    box: tuple[int, int, int, int]
    playable: bool
    uncertain: bool
    reason: str = ""
    slot: int | None = None
    tier: str | None = None
    regulated: bool = False


@dataclass(frozen=True)
class ScanSummary:
    """Cumulative scan progress across viewports of one garage session."""

    swipes: int
    at_left_edge: bool
    at_right_edge: bool
    swept_to_end: bool
    uncertain_count: int
    seen_ids: tuple[str, ...] = ()
    fuelled_seen_ids: tuple[str, ...] = ()
    max_swipes: int = 8
    candidates_seen: tuple[CarCandidate, ...] = ()
    locked_tier_reached: bool = False
    active_tier: str | None = None
    rewinds: int = 0
    priority_bound: bool = False

    @classmethod
    def snapshot(cls, memory, visible, eligible, swipes=0, at_left=False):
        uncertain = memory.observe(swipes, visible, is_eligible=eligible)
        return cls(swipes, at_left, False, False, uncertain, tuple(memory.resolved), tuple(memory.fuelled),
                   candidates_seen=memory.resolved_candidates())


def detail_diagnostics(seen, streak, car=None):
    info = dict(page=seen.page, streak=streak, risk=seen.risk.level.name)
    if car is not None:
        info.update(td=seen.facts.get("touchdrive"), fuel=car.fuel, tank=car.tank, score=car.score,
                    has_figures=car.figures is not None)
    return info


@dataclass(frozen=True)
class PickerResult:
    """Result returned by ``CarPicker`` to the owning ``Chart`` state (never presses Start)."""

    status: PickerStatus
    reason: str = ""
    candidate: CarCandidate | None = None
    car: Car | None = None
    summary: ScanSummary | None = None
    fault: Fault = Fault.TRANSIENT
    facts: Mapping[str, Any] = field(default_factory=dict)
    detail_sighting: Any = None

    @classmethod
    def unconfirmed(cls, candidate, summary, info):
        tag = (f"page={info.get('page')},streak={info.get('streak')},td={info.get('td')},"
               f"fuel={info.get('fuel')}/{info.get('tank')},fig={info.get('has_figures')}")
        return cls(PickerStatus.UNSURE, f"detail_not_confirmed:{tag}", candidate=candidate, summary=summary, facts=info)

    @classmethod
    def verified(cls, candidate, car, summary, extra, sighting):
        facts = dict(extra, vehicle_id=candidate.vehicle_id, vehicle_title=candidate.title,
                     score=car.score or candidate.score, fuel=car.fuel, tank=car.tank, swipes=summary.swipes)
        return cls(PickerStatus.READY, "selected_ready", candidate=candidate, car=car,
                   summary=summary, facts=facts, detail_sighting=sighting)

    def with_survey(self, counts, *, rejected=False):
        """Keep the raw reason and whole-scan evidence separate from last-page counters."""
        facts = dict(self.facts, picker_counts=dict(counts))
        if self.status is not PickerStatus.READY:
            facts["detail_rejected"] = rejected
            summary = self.summary
            if summary and summary.swept_to_end:
                facts["bottom_exhausted"] = True
                seen = getattr(summary, "candidates_seen", ())
                pool = [c for c in (seen if isinstance(seen, Iterable) else ()) if c.reason not in ("higher_league", "higher_grade")]
                if (self.status is PickerStatus.EMPTY and pool and not summary.uncertain_count
                        and all(c.reason == "no_fuel" and c.fuel == 0 and not c.uncertain for c in pool)):
                    facts["all_empty_fuel"] = True
        return replace(self, facts=facts)
