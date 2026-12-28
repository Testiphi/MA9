"""Pure data contracts for the reusable 4-layer ``engine/car_picker/`` subsystem.

Zero OpenCV, OCR, device, or legacy workflow imports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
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
