"""Reusable 4-layer car-selection package (`types`, `policy`, `card_reader`, `scroll_driver`, `picker`)."""
from __future__ import annotations

from .card_reader import CardReader, is_regulated_ribbon, load_picker_catalog
from .column_memory import ColumnBookmark, EventColumnMemory, match_in_columns
from .picker import CarPicker
from .policy import (
    DEFAULT_LOOT_FULL_STAR,
    DEFAULT_LOOT_PRIORITY,
    DEFAULT_LOOT_TITLES,
    TRIAL_TIER_ORDER,
    CarSelectionPolicy,
    DailyEventCarPolicy,
    LootCarPolicy,
    TrialCarPolicy,
    candidate_keys,
    canonical_car_key,
)
from .scroll_driver import GarageScrollDriver, ViewportMemory, carousel_distance, is_loot_left_origin
from .slot_ranges import (
    SlotIndexTracker,
    SlotSpecParseResult,
    decide_by_slot_order,
    format_compact_slot_spec,
    format_slot_summary_zh,
    parse_car_slot_spec,
    parse_car_slot_spec_detailed,
)
from .trial_vision import (
    TrialCardReader,
    TrialDivider,
    TrialTabBar,
    detect_trial_cards,
    detect_trial_dividers,
    is_trial_garage_frame,
    is_trial_left_origin,
    is_trial_right_tail,
    read_trial_top_tabs,
    trial_swipe_points,
)
from .types import SwipeOpenedDetail, CarCandidate, PickerResult, PickerStatus, PolicyAction, ScanSummary

__all__ = [
    "SwipeOpenedDetail",
    "CarCandidate",
    "CarPicker",
    "CarSelectionPolicy",
    "CardReader",
    "ColumnBookmark",
    "DEFAULT_LOOT_FULL_STAR",
    "DEFAULT_LOOT_PRIORITY",
    "DEFAULT_LOOT_TITLES",
    "DailyEventCarPolicy",
    "EventColumnMemory",
    "GarageScrollDriver",
    "LootCarPolicy",
    "PickerResult",
    "PickerStatus",
    "PolicyAction",
    "ScanSummary",
    "SlotIndexTracker",
    "SlotSpecParseResult",
    "TRIAL_TIER_ORDER",
    "TrialCarPolicy",
    "TrialCardReader",
    "TrialDivider",
    "TrialTabBar",
    "ViewportMemory",
    "candidate_keys",
    "canonical_car_key",
    "carousel_distance",
    "decide_by_slot_order",
    "detect_trial_cards",
    "detect_trial_dividers",
    "format_compact_slot_spec",
    "format_slot_summary_zh",
    "is_loot_left_origin",
    "is_regulated_ribbon",
    "is_trial_garage_frame",
    "is_trial_left_origin",
    "is_trial_right_tail",
    "load_picker_catalog",
    "match_in_columns",
    "parse_car_slot_spec",
    "parse_car_slot_spec_detailed",
    "read_trial_top_tabs",
    "trial_swipe_points",
]
