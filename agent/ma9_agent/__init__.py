"""MA9 runtime decision layer.

The package deliberately keeps recognition, policy, and controller integration
separate so the policy can be tested without a running emulator.
"""

from .models import League, Rect, VehicleObservation
from .race_controller import (
    ActionKind,
    RaceController,
    ScheduledAction,
    ScreenState,
    StrategyV2Controller,
    TDControlCommand,
    TDHudSnapshot,
    TD_TOUCH_COORDS_720P,
)
from .race_strategy_schema import (
    NitroPolicyV2,
    RaceStrategyCatalog,
    TDActionKind,
    load_race_strategies,
)
from .runtime_config import RuntimeConfig
from .vehicle_selector import PageTracker, VehicleSelector

__all__ = [
    "ActionKind",
    "League",
    "NitroPolicyV2",
    "PageTracker",
    "RaceController",
    "RaceStrategyCatalog",
    "Rect",
    "RuntimeConfig",
    "ScheduledAction",
    "ScreenState",
    "StrategyV2Controller",
    "TDActionKind",
    "TDControlCommand",
    "TDHudSnapshot",
    "TD_TOUCH_COORDS_720P",
    "VehicleObservation",
    "VehicleSelector",
    "load_race_strategies",
]
