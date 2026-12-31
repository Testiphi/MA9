"""Declarative ModePlugin registry and transaction extension contracts.

New game modes register a ``ModePlugin`` (``PagePack`` builders + ``Chart`` +
``SchedulePolicy`` + ``ActionIntent`` + ``StatusProjection``) without modifying
``chart.py``, ``campaign.py``, or ``gateway.py``.

``ActionIntent`` keeps ``starts.jsonl`` 100% backward compatible while defining
clean contracts for three upcoming mode categories:
1. ``ZERO_SPEND_SWEEP``: free rewards / garage scan (shared popups + non-decreasing wallet);
2. ``DEBIT_TRANSACTION``: ticket / coin irreversible actions (gauntlet, treasure hunt, season special);
3. ``COMPOSITE_STAGE``: multi-stage composite schedules (3-item rotation, 5-car duel lineup).
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping

from .chart import Chart
from .common_pages import build_common_page_pack
from .daily_event_flow import CONDITION_EVENT_CHART, CREDITS_EVENT_CHART, CUPS_EVENT_CHART, HUNT_EVENT_CHART
from .daily_event_pages import build_daily_events_page_pack
from .daily_flow import DAILY
from .evidence import PageCatalog
from .loot_flow import LOOT_CHART
from .loot_pages import build_daily_loot_page_pack
from .mp_flow import MULTIPLAYER
from .mp_pages import build_car_detail_page_pack, build_multiplayer_page_pack
from .page_pack import PagePack, compose_page_packs
from .purse import verified_cost
from .recovery import HOUR
from .weekend_pages import build_weekend_rewards_page_pack

MINUTE = 60.0


class ModeCategory(str, Enum):
    """Execution and transaction semantics of a registered gameplay mode."""

    RACE_LOOP = "race_loop"
    ZERO_SPEND_SWEEP = "zero_spend_sweep"
    DEBIT_TRANSACTION = "debit_transaction"
    COMPOSITE_STAGE = "composite_stage"


@dataclass(frozen=True)
class ActionIntent:
    """Irreversible-action transaction contract compatible with ``starts.jsonl``.

    - ``action_kind`` distinguishes free race starts (``"race_start"``) from future
      ticket/coin debits (``"ticket_debit"``) or zero-spend claims (``"free_claim"``)
      within ``entry.facts`` without changing ledger phases or at-most-once locking.
    - ``non_decreasing_wallet`` requires blue tokens and gold coins never to fall.
    """

    action_kind: str = "race_start"
    cost_currency: str | None = None      # None for free; "event_ticket" / "duel_ticket" / "hunt_coin" for debits.
    cost_amount: int = 0
    non_decreasing_wallet: bool = True
    requires_start_lock: bool = True

    def __post_init__(self):
        if not self.action_kind:
            raise ValueError("ActionIntent requires a non-empty action_kind")
        if self.cost_amount < 0:
            raise ValueError("ActionIntent cost_amount cannot be negative")
        if self.cost_amount > 0 and not self.cost_currency:
            raise ValueError("ActionIntent with positive cost_amount must name cost_currency")
        if self.cost_currency in ("blue_tokens", "coins", "real_money"):
            raise ValueError(f"ActionIntent forbids spending protected wallet currency {self.cost_currency!r}")

    def validate_facts(self, facts: Mapping[str, Any]) -> str | None:
        """Return a veto/hold reason if ``facts`` violate this transaction contract, else ``None``."""
        if self.requires_start_lock and not facts.get("before") and not verified_cost(facts):
            return "balance_before_start_unknown"
        price = facts.get("price") or 0
        if self.cost_currency is None and price:
            return "unexpected_ticket_cost"
        if price and self.cost_currency == "event_ticket" and (type(price) is not int or price not in (1, 2)):
            return "unexpected_debit_amount"
        if self.cost_currency != "event_ticket" and self.cost_amount and price not in (0, self.cost_amount):
            return "unexpected_debit_amount"
        return None


@dataclass(frozen=True)
class SchedulePolicy:
    """Default ``Campaign`` scheduling parameters for a mode."""

    priority: int = 30
    renewed_daily: bool = False
    goal_is_daily: bool = True
    closed_delay: float = 12 * HOUR
    empty_delay: float = 40 * MINUTE


@dataclass(frozen=True)
class StatusProjection:
    """Unified player-facing status summary for desktop GUI and Android status_server."""

    mode: str
    category: ModeCategory
    headline: str
    result: str = ""
    metrics: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))


PagePackBuilder = Callable[[Path | None, Any, Any], tuple[PagePack, ...]]
StatusProjector = Callable[[str, str, Mapping[str, Any]], StatusProjection]


def _default_projector(mode: str, category: ModeCategory) -> StatusProjector:
    def project(result: str, state: str, facts: Mapping[str, Any]) -> StatusProjection:
        keep = {k: facts[k] for k in ("league", "rating", "milestone", "coins", "coins_earned", "race_time", "guard")
                if facts.get(k) is not None}
        headline = f"{mode}:{result or state}"
        return StatusProjection(mode=mode, category=category, headline=headline, result=result,
                                metrics=MappingProxyType(keep))

    return project


@dataclass(frozen=True)
class ModePlugin:
    """Self-contained registration unit for one playable or auxiliary mode."""

    key: str
    title: str
    category: ModeCategory
    chart: Chart
    page_packs: PagePackBuilder
    entry_node: str = "mp.classic_lobby"
    schedule: SchedulePolicy = SchedulePolicy()
    intent: ActionIntent = ActionIntent()
    project_status: StatusProjector | None = None
    submodes: tuple[str, ...] = ()

    def __post_init__(self):
        if not self.key or not isinstance(self.key, str):
            raise ValueError("ModePlugin requires a non-empty key")

    def status_of(self, result: str, state: str = "", facts: Mapping[str, Any] | None = None) -> StatusProjection:
        projector = self.project_status or _default_projector(self.key, self.category)
        return projector(result, state, facts or {})

    def validate(self, root: Path | None = None) -> list[str]:
        """Static graph and PagePack cover check for this plugin."""
        packs = self.page_packs(root, None, None)
        catalog = compose_page_packs(*packs)
        return self.chart.problems(catalog.pages)


_ACTIVE_DATA_ROOT: ContextVar[Path | None] = ContextVar("engine_active_data_root", default=None)


class ModeRegistry:
    """Registry of declarative ``ModePlugin`` definitions."""

    def __init__(self):
        self._plugins: dict[str, ModePlugin] = {}

    def register(self, plugin: ModePlugin, *, replace: bool = False) -> ModePlugin:
        if plugin.key in self._plugins and not replace:
            raise ValueError(f"ModePlugin {plugin.key!r} is already registered")
        problems = plugin.validate()
        if problems:
            raise ValueError(f"ModePlugin {plugin.key!r} failed static check: {'; '.join(problems)}")
        self._plugins[plugin.key] = plugin
        return plugin

    def get(self, key: str) -> ModePlugin:
        if key not in self._plugins:
            raise KeyError(f"unknown ModePlugin {key!r}")
        return self._plugins[key]

    def keys(self) -> tuple[str, ...]:
        return tuple(self._plugins)

    def plugins(self) -> tuple[ModePlugin, ...]:
        return tuple(self._plugins.values())

    def page_packs_for(self, keys: Iterable[str] | None = None, *, root: Path | None = None,
                       data_root: Path | None = None, read_line=None, read_part=None) -> tuple[PagePack, ...]:
        chosen = tuple(keys) if keys is not None else self.keys()
        if not chosen:
            chosen = self.keys()
        seen: dict[str, PagePack] = {}
        token = _ACTIVE_DATA_ROOT.set(data_root)
        try:
            for key in chosen:
                for pack in self.get(key).page_packs(root, read_line, read_part):
                    seen.setdefault(pack.name, pack)
        finally:
            _ACTIVE_DATA_ROOT.reset(token)
        # Daily navigation still needs its garage. An MP-only catalog must never
        # infer a loot garage solely from shared car-selection captions.
        if all(key == "classic" or key.startswith("series.") for key in chosen) and "daily_loot" in seen:
            from dataclasses import replace
            pack = seen["daily_loot"]
            seen["daily_loot"] = replace(pack, pages=tuple(p for p in pack.pages if p.name != "loot_garage"))
        return tuple(seen.values())

    def catalog_for(self, keys: Iterable[str] | None = None, *, root: Path | None = None,
                    data_root: Path | None = None, read_line=None, read_part=None) -> PageCatalog:
        return compose_page_packs(*self.page_packs_for(
            keys, root=root, data_root=data_root, read_line=read_line, read_part=read_part
        ))


def _mp_packs(root: Path | None, read_line, read_part) -> tuple[PagePack, ...]:
    return (
        build_common_page_pack(root=root, read_line=read_line),
        build_car_detail_page_pack(root=root, read_line=read_line, read_part=read_part),
        build_multiplayer_page_pack(root=root),
        build_weekend_rewards_page_pack(root=root, read_line=read_line),
        build_daily_loot_page_pack(root=root, read_line=read_line, data_root=_ACTIVE_DATA_ROOT.get()),
    )


def _daily_packs(root: Path | None, read_line, read_part) -> tuple[PagePack, ...]:
    # DAILY states observe multiplayer and daily-loot menus as safe return/idle pages before/after a session.
    return _mp_packs(root, read_line, read_part)


def _loot_packs(root: Path | None, read_line, read_part) -> tuple[PagePack, ...]:
    return _mp_packs(root, read_line, read_part)


def _daily_event_packs(root: Path | None, read_line, read_part) -> tuple[PagePack, ...]:
    return (
        *_mp_packs(root, read_line, read_part),
        build_daily_events_page_pack(
            root=root, read_line=read_line, read_part=read_part, data_root=_ACTIVE_DATA_ROOT.get()
        ),
    )


def build_default_registry() -> ModeRegistry:
    """Create the default registry with all production state-machine modes."""
    reg = ModeRegistry()
    reg.register(ModePlugin(
        key="series.trial",
        title="多人试驾挑战",
        category=ModeCategory.RACE_LOOP,
        chart=MULTIPLAYER,
        page_packs=_mp_packs,
        entry_node="mp.trial_lobby",
        schedule=SchedulePolicy(priority=10, closed_delay=2 * HOUR),
        intent=ActionIntent("race_start"),
    ))
    reg.register(ModePlugin(
        key="series.weekend",
        title="多人周末对决",
        category=ModeCategory.RACE_LOOP,
        chart=MULTIPLAYER,
        page_packs=_mp_packs,
        entry_node="mp.weekend_lobby",
        schedule=SchedulePolicy(priority=10, closed_delay=2 * HOUR),
        intent=ActionIntent("race_start"),
    ))
    reg.register(ModePlugin(
        key="daily.loot",
        title="每日车辆战利品",
        category=ModeCategory.RACE_LOOP,
        chart=LOOT_CHART,
        page_packs=_loot_packs,
        entry_node="daily.loot_hub",
        schedule=SchedulePolicy(priority=20, renewed_daily=True),
        intent=ActionIntent("race_start"),
    ))
    for key, title, chart in (("daily.credits", "金币争夺战", CREDITS_EVENT_CHART),
                              ("daily.cups", "每日杯赛", CUPS_EVENT_CHART)):
        reg.register(ModePlugin(
            key=key, title=title, category=ModeCategory.DEBIT_TRANSACTION,
            chart=chart, page_packs=_daily_event_packs, entry_node="daily.gallery",
            schedule=SchedulePolicy(priority=20, renewed_daily=True),
            intent=ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=1),
        ))
    reg.register(ModePlugin(
        key="daily.hunt",
        title="每日寻车赛事",
        category=ModeCategory.DEBIT_TRANSACTION,
        chart=HUNT_EVENT_CHART,
        page_packs=_daily_event_packs,
        entry_node="daily.gallery",
        schedule=SchedulePolicy(priority=20, renewed_daily=True),
        intent=ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=1),
    ))
    reg.register(ModePlugin(
        key="daily.condition",
        title="每日条件赛事（声明式）",
        category=ModeCategory.DEBIT_TRANSACTION,
        chart=CONDITION_EVENT_CHART,
        page_packs=_daily_event_packs,
        entry_node="daily.gallery",
        schedule=SchedulePolicy(priority=22, renewed_daily=True),
        intent=ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=1),
    ))
    reg.register(ModePlugin(
        key="daily.hunt_native",
        title="每日寻车赛事（声明式）",
        category=ModeCategory.DEBIT_TRANSACTION,
        chart=HUNT_EVENT_CHART,
        page_packs=_daily_event_packs,
        entry_node="daily.gallery",
        schedule=SchedulePolicy(priority=23, renewed_daily=True),
        intent=ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=1),
    ))
    reg.register(ModePlugin(
        key="classic",
        title="多人经典系列赛",
        category=ModeCategory.RACE_LOOP,
        chart=MULTIPLAYER,
        page_packs=_mp_packs,
        entry_node="mp.classic_lobby",
        schedule=SchedulePolicy(priority=50, goal_is_daily=False),
        intent=ActionIntent("race_start"),
    ))
    return reg


DEFAULT_REGISTRY = build_default_registry()
