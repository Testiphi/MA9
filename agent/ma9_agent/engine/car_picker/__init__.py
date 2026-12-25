"""Reusable 4-layer car-selection package (`types`, `policy`, `card_reader`, `scroll_driver`, `picker`)."""
from __future__ import annotations

from .card_reader import CardReader, load_picker_catalog
from .picker import CarPicker
from .policy import (
    DEFAULT_LOOT_FULL_STAR,
    DEFAULT_LOOT_PRIORITY,
    DEFAULT_LOOT_TITLES,
    CarSelectionPolicy,
    LootCarPolicy,
    candidate_keys,
    canonical_car_key,
)
from .scroll_driver import GarageScrollDriver, ViewportMemory, carousel_distance, is_loot_left_origin
from .types import CarCandidate, PickerResult, PickerStatus, PolicyAction, ScanSummary

__all__ = [
    "CarCandidate",
    "CarPicker",
    "CarSelectionPolicy",
    "CardReader",
    "DEFAULT_LOOT_FULL_STAR",
    "DEFAULT_LOOT_PRIORITY",
    "DEFAULT_LOOT_TITLES",
    "GarageScrollDriver",
    "LootCarPolicy",
    "PickerResult",
    "PickerStatus",
    "PolicyAction",
    "ScanSummary",
    "ViewportMemory",
    "candidate_keys",
    "canonical_car_key",
    "carousel_distance",
    "is_loot_left_origin",
    "load_picker_catalog",
]
