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
from .td_hud_reader import (
    MonotonicProgressTracker,
    NitroBarReading,
    ProgressReadResult,
    TDHudFrameReading,
    TDHudReader,
    TDProgressReader,
    TDRouteIcon,
    TDRouteIconDetector,
    read_nitro_bar,
)
from .td_race_adapter import (
    CONTACT_BRAKE,
    CONTACT_NITRO,
    CONTACT_ROUTE,
    MaaTDTouchActuator,
    TDRaceRunSummary,
    default_race_screen_classifier,
    resolve_track_strategy_from_params,
    run_td_strategy_race,
)
from .vehicle_selector import PageTracker, VehicleSelector

__all__ = [
    "ActionKind",
    "CONTACT_BRAKE",
    "CONTACT_NITRO",
    "CONTACT_ROUTE",
    "League",
    "MaaTDTouchActuator",
    "MonotonicProgressTracker",
    "NitroBarReading",
    "NitroPolicyV2",
    "PageTracker",
    "ProgressReadResult",
    "RaceController",
    "RaceStrategyCatalog",
    "Rect",
    "RuntimeConfig",
    "ScheduledAction",
    "ScreenState",
    "StrategyV2Controller",
    "TDActionKind",
    "TDControlCommand",
    "TDHudFrameReading",
    "TDHudReader",
    "TDHudSnapshot",
    "TDProgressReader",
    "TDRaceRunSummary",
    "TDRouteIcon",
    "TDRouteIconDetector",
    "TD_TOUCH_COORDS_720P",
    "VehicleObservation",
    "VehicleSelector",
    "default_race_screen_classifier",
    "load_race_strategies",
    "read_nitro_bar",
    "resolve_track_strategy_from_params",
    "run_td_strategy_race",
]
