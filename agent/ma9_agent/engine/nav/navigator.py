"""Reusable ``NavigateTo`` state and chart builders executing over ``Gateway`` + ``Purse``.

All navigation hops dispatch strictly through ``Engine`` -> ``Gateway`` with
``OVERLAY_PAGES`` interrupts, 3-frame ``Purse`` balance verification, and per-visit
same-node stall + round-trip oscillation circuit breakers.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable, Iterable, Mapping

from ...viewport import action_layout
from ..chart import Budget, Chart, Decision, Engine, Fail, Finish, Handler, Interrupt, Outcome, Press, State, Wait
from ..evidence import Risk, Sighting
from ..menu_evidence import navigation_risk, positive_spend_modal
from ..portal_pages import DEEP_MENUS, PORTALS, portal_node
from ..gateway import Effect
from ..overlay_pages import handle_notice
from ..recovery import Fault
from .graph import DEFAULT_NAV_GRAPH, HOME_TABS, NAV_SAFE_EFFECTS, NavGraph

F = frozenset
_SHORTCUTS = F({"主页", *(control for _, control, _ in HOME_TABS)})


class _NavTracker:
    """Count completed returns separately from consecutive attempts on a stalled page."""

    def __init__(self, key: tuple[str, int]):
        self.key = key
        self.sent_hops: list[tuple[str, str]] = []
        self.pending: tuple[str, str, int] | None = None

    def sync_sent(self, current_inputs: int) -> None:
        if self.pending is not None and current_inputs > self.pending[2]:
            self.sent_hops.append((self.pending[0], self.pending[1]))
            self.pending = None

    def check_next(self, node_id: str, control: str, *, max_stalls: int) -> str | None:
        stalls = 0
        for h_node, h_ctrl in reversed(self.sent_hops):
            if (h_node, h_ctrl) == (node_id, control):
                stalls += 1
            else:
                break
        if stalls >= max_stalls:
            return f"nav_no_progress:{node_id}->{control}"
        route = []
        for node, _ in self.sent_hops:
            if not route or node != route[-1]:
                route.append(node)
        if route and route[-1] == node_id:
            route.pop()
        for period in range(2, len(route) // 2 + 1):
            if route[-period] == node_id and route[-2*period:-period] == route[-period:]:
                return f"nav_oscillation:{node_id}->{control}"
        return None


def _tracker_for(run, state_name: str) -> _NavTracker:
    key = (state_name, int(getattr(run, "state_visits", 0)))
    existing = getattr(run, "_nav_tracker", None)
    if existing is None or existing.key != key:
        existing = _NavTracker(key)
        run._nav_tracker = existing
    return existing


def menu_exit_wait(run, now: Sighting, *, multiplayer=False, daily=False, node=None) -> Wait | None:
    """A weak menu label never warrants leaving a page still sliding into view."""
    if node != "menu.subpage" and now.page != "menu":
        return None
    sub = node or DEFAULT_NAV_GRAPH.resolve_node(now)
    obs = now.obs
    text = obs.text
    # The free-pack header and the rightmost arena card can survive an incomplete hub read.
    header_only = (sub == "shop.packs" and "免费包" in text and "卡包" not in text
                   and "传奇商店" not in text and not any("免费包" in w.text and w.y >= 80 for w in obs.evidence.words))
    toward_mp = multiplayer and (any(s in text for s in (
        "世界系列赛", "经典系列赛", "大师系列赛", "试驾挑战", "周末系列赛", "周末对决",
        "系列赛分数", "我的评级分", "从这个联赛", "多人游戏",
    )) or ("排行榜" in text and "里程碑" in text))
    toward_daily = daily and any(s in text for s in ("车辆战利品", "精选奖励", "活动规则", "选择参与此赛事"))
    forward = toward_mp or toward_daily
    if sub != "menu.subpage" and not header_only and not forward:
        return None
    # State entry resets last_input_at; last_press also includes cross-state and interrupt taps.
    previous = getattr(run, "last_press", None)
    last_input = max(run.last_input_at, previous[1]) if previous else run.last_input_at
    # The just-opened card's own title can arrive before the lobby controls.
    if forward and previous and run.watched < 1.1:
        key = previous[0]
        if isinstance(key, tuple) and len(key) == 3 and key[2] is Effect.OPEN and key[1] in text:
            return Wait("confirm_generic_menu")
    if (run.streak < 2 or run.watched < .8 or run.clock.monotonic() - last_input < .8
            or not obs.complete or obs.ocr_reused or obs.reused_from is not None):
        return Wait("confirm_generic_menu")
    return None


def _dismiss_purchase(run, now: Sighting) -> Decision:
    return Wait("pass_toast") if now.facts.get("toast") else Press("X", Effect.DISMISS)


def _claim_dynamic(run, now: Sighting) -> Decision:
    return Press("确认" if now.facts.get("selected") is not None else "选择", Effect.CONTINUE)


def _decline_triple(run, now: Sighting) -> Decision:
    from ..weekend_pages import triple_offer_decision

    return triple_offer_decision(run, now)


NAV_INTERRUPTS: Mapping[str, Interrupt] = dict(
    notice=Interrupt(handle_notice, limit=6),
    purchase=Interrupt(_dismiss_purchase, limit=6),
    league_change=Interrupt(lambda r, n: Press("确定", Effect.DISMISS)),
    connection_error=Interrupt(lambda r, n: Press("重试", Effect.DISMISS), limit=6),
    server_error=Interrupt(lambda r, n: Press("X", Effect.DISMISS), limit=4),
    pause=Interrupt(lambda r, n: Press("继续比赛", Effect.DISMISS)),
    conflict=Interrupt(lambda r, n: Fail(Fault.SESSION, "account_in_use"), effects=F()),
)

NAV_RESULT_CLEARS: Mapping[str, Handler] = dict(
    standings=lambda r, n: Press("继续", Effect.CONTINUE),
    solo_result=lambda r, n: Press("继续", Effect.CONTINUE),
    rewards=lambda r, n: Press("继续", Effect.CONTINUE),
    offer=_decline_triple,
    triple_offer=_decline_triple,
    receipt=lambda r, n: Press("继续", Effect.CONTINUE),
    promotion=lambda r, n: Press("领取", Effect.CONTINUE),
    dynamic_reward=_claim_dynamic,
)


def make_navigate_state(
    name: str,
    target: str | Iterable[str],
    *,
    on_target: Decision | Handler,
    graph: NavGraph = DEFAULT_NAV_GRAPH,
    extra_on: Mapping[str, Handler] = {},
    pages: Iterable[str] | None = None,
    waits: frozenset[str] = F(),
    exits: frozenset[str] = F(),
    extra_effects: frozenset[Effect] = F(),
    budget: Budget = Budget(150, inputs=20),
    exhausted: Decision = Fail(Fault.STUCK, "nav_budget"),
    max_same_hop_stalls: int = 3,
) -> State:
    """Build a declarative ``State`` routing any recognized ``NavGraph`` page toward ``target``."""
    target_fn: Handler = on_target if callable(on_target) else (lambda _run, _now: on_target)
    allowed_effects = NAV_SAFE_EFFECTS | F(extra_effects)
    target = target if isinstance(target, str) else tuple(target)
    goals = graph.expand_targets(target)
    multiplayer = any(goal.startswith("mp.") for goal in goals)
    daily = any(goal.startswith("daily.") for goal in goals)

    def step(run, now: Sighting) -> Decision:
        if getattr(run, "launched", False) or getattr(run, "permit", None):
            return Wait("nav_start_pending")
        if "blue_tokens" in now.facts or "coins" in now.facts:
            run.purse.read(now.facts)
        tracker = _tracker_for(run, name)
        cur_inputs = int(getattr(run, "inputs", 0))
        tracker.sync_sent(cur_inputs)
        controls = now.read.controls if now.read is not None else {}
        if "关闭引导" in controls and Effect.DISMISS in allowed_effects:
            return Press("关闭引导", Effect.DISMISS)
        node_id = graph.resolve_node(now, target=target)
        if graph.matches_target(node_id, now, target):
            return target_fn(run, now)
        if node_id is None:
            return Wait("unknown_nav_node")
        if now.page in DEEP_MENUS and action_layout(now.obs.frame):
            clear = now.raw.level < Risk.OFFER and now.risk.level < Risk.OFFER
            controls = {key: control for key, control in controls.items()
                        if key not in _SHORTCUTS or clear and navigation_risk(now, control).level == Risk.CLEAR}
        route = graph.plan_route(node_id, target, available_controls=controls)
        if not route:
            return Wait("nav_control_unavailable")
        first = route[0]
        if (node_id in PORTALS.values() or first.control == "对决"
                or first.effect is Effect.BACK and node_id.startswith(("daily.", "loot."))):
            if (node_id == "shop.packs" and (first.effect is not Effect.BACK or first.control not in {"主页", "返回"}
                    or now.obs.reused_from is not None)):
                return Wait("portal_unverified")
            if (not now.complete or now.obs.ocr_reused or now.read.provisional or now.risk.level != Risk.CLEAR
                    or navigation_risk(now, controls[first.control]).level != Risk.CLEAR):
                return Wait("portal_unverified")
        if first.effect is Effect.BACK:
            if hold := menu_exit_wait(run, now, multiplayer=multiplayer, daily=daily, node=node_id):
                return hold
        if breaker := tracker.check_next(node_id, first.control, max_stalls=max_same_hop_stalls):
            return Fail(Fault.STUCK, breaker)
        tracker.pending = (node_id, first.control, cur_inputs)
        return Press(first.control, first.effect)

    graph_pages = {node.page for node in graph.nodes.values()}
    if pages is not None:
        allowed = set(pages)
        if name == "approach" and "menu" in allowed:
            allowed.update(PORTALS)
        graph_pages &= allowed
    handlers: dict[str, Handler] = {page: step for page in sorted(graph_pages)}
    handlers.update(extra_on)
    return State(
        name=name,
        on=handlers,
        waits=waits,
        exits=exits,
        effects=NAV_SAFE_EFFECTS | F(extra_effects),
        budget=budget,
        exhausted=exhausted,
    )


def reset_portal(host, *, duel=False):
    """Preflight only. Native runners keep rewards, rank checks and any existing duel progress."""
    gateway = host.gateway
    if gateway.ledger.in_flight:
        return False
    seen = gateway.look(force_ocr=True, force_full=True)
    # A verified shelf can lack a usable exit during a transition. Never act on that frame.
    if (seen.page == "purchase" and seen.facts.get("reason") == "store_product_grid"
            and not seen.read.controls and seen.obs.once(portal_node) == "shop.packs"):
        seen = gateway.look(force_ocr=True, force_full=True)
        if gateway.ledger.in_flight or seen.page != "shop_packs" or seen.read.provisional:
            return False
    if positive_spend_modal(seen) or seen.page == "purchase" or seen.spec and seen.spec.hazard:
        return False
    node = DEFAULT_NAV_GRAPH.resolve_node(seen)
    if node is None or (duel and node == "duel.lobby"):
        return True
    if seen.risk.level != Risk.CLEAR:
        return False
    target = "mp.hub" if duel else "home.*"
    if DEFAULT_NAV_GRAPH.matches_target(node, seen, target):
        return True
    if node == "menu.subpage":
        return True
    # No purchase dismissals, result clears, claim buttons or start effects in this chart.
    state = make_navigate_state("reset", target, on_target=Finish("ready"),
                                pages=gateway.observer.catalog.pages, budget=Budget(30, inputs=6))

    def safe(run, now):
        if (gateway.ledger.in_flight or now.risk.level != Risk.CLEAR or positive_spend_modal(now)
                or now.read.provisional or now.page == "menu" and now.facts.get("subpage") == "menu.subpage"):
            return Fail(Fault.SPENDING, "portal_unverified")
        return state.on[now.page](run, now)

    guarded = replace(state, on=dict.fromkeys(state.on, safe))
    chart = Chart("portal", "reset", {"reset": guarded}, relocations=0)
    return Engine(chart, gateway, host.clock, preview=True).run("portal").result == "ready"


def build_navigate_chart(
    target: str | Iterable[str],
    *,
    graph: NavGraph = DEFAULT_NAV_GRAPH,
    pages: Iterable[str] | None = None,
    budget: Budget = Budget(90, inputs=16),
    max_same_hop_stalls: int = 3,
) -> Chart:
    """Build a standalone zero-spend navigation ``Chart`` for ``target``."""
    known = set(pages) if pages is not None else None
    clears = {k: v for k, v in NAV_RESULT_CLEARS.items() if known is None or k in known}
    waits = F({"reveal", "matching", "loading", "race"} & known) if known is not None else F(
        {"reveal", "matching", "loading", "race"}
    )
    interrupts = {k: v for k, v in NAV_INTERRUPTS.items() if known is None or k in known}
    taken = "conflict" if (known is None or "conflict" in known) else None

    def arrive(run, now: Sighting) -> Decision:
        has_wallet = "blue_tokens" in now.facts or "coins" in now.facts
        balance = run.purse.monitor(now.facts) if has_wallet else None
        return Finish(
            "arrived",
            dict(page=now.page, nav_node=graph.resolve_node(now, target=target), balance=balance),
        )

    state = make_navigate_state(
        "navigate",
        target,
        on_target=arrive,
        graph=graph,
        extra_on=clears,
        pages=known,
        waits=waits,
        extra_effects=F({Effect.CONTINUE, Effect.DISMISS}) if clears else F(),
        budget=budget,
        max_same_hop_stalls=max_same_hop_stalls,
    )
    return Chart("navigate", "navigate", {"navigate": state}, interrupts, taken=taken)


def run_navigate_to(
    host: Any,
    target: str | Iterable[str],
    *,
    graph: NavGraph = DEFAULT_NAV_GRAPH,
    job: str = "nav",
    budget: Budget = Budget(90, inputs=16),
    max_same_hop_stalls: int = 3,
) -> Outcome:
    """Navigate ``host`` to ``target`` strictly via ``Gateway`` + ``OVERLAY_PAGES`` + ``Purse``."""
    gateway = host.gateway
    if gateway.ledger.in_flight:
        return Outcome("failed", "nav_start_pending", "navigate", Fault.START_UNKNOWN)
    known_pages = set(gateway.observer.catalog.pages)
    chart = build_navigate_chart(
        target,
        graph=graph,
        pages=known_pages,
        budget=budget,
        max_same_hop_stalls=max_same_hop_stalls,
    )
    journal: Callable[..., Any] = getattr(host, "journal", lambda event, **fields: None)
    engine = Engine(chart, gateway, host.clock, preview=True, journal=journal)
    return engine.run(job)
