"""Declarative global navigation topology and static graph verifier for MA9.

Replaces fragmented procedural navigation with one auditable graph of canonical UI nodes
and three explicit zero-spend edge semantics:
1. ``EdgeKind.DIRECT``: bottom-bar tab switches, top-bar icons, and hub mode cards (``Effect.OPEN``).
2. ``EdgeKind.HOME_ICON``: template-verified top-right house icon on true sub-pages (``Effect.BACK``).
3. ``EdgeKind.BACK_STACK``: strict parent-child ``返回`` hierarchy (``Effect.BACK``).

Modal dismissals never appear as fake topology edges to ``home.unknown_tab``; global
popups are handled in-place via ``OVERLAY_PAGES`` interrupts, returning to the occluded node.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import heapq
from typing import Any, Iterable, Mapping

from ..evidence import Sighting
from ..gateway import Effect

NAV_SAFE_EFFECTS: frozenset[Effect] = frozenset({Effect.OPEN, Effect.BACK})


class EdgeKind(str, Enum):
    """Explicit navigation edge semantics."""

    DIRECT = "direct"
    HOME_ICON = "home_icon"
    BACK_STACK = "back_stack"


@dataclass(frozen=True)
class NavNode:
    """One canonical non-modal screen or active Home bottom-bar tab."""

    id: str
    page: str
    title: str
    has_home_icon: bool = False
    is_home_tab: bool = False


@dataclass(frozen=True)
class NavEdge:
    """Directed zero-spend navigation transition gated by ``Gateway``."""

    src: str
    dst: str
    kind: EdgeKind
    control: str
    effect: Effect
    cost: float = 1.0


HOME_TABS: tuple[tuple[str, str, str], ...] = (
    ("home.pass", "通行证", "主页·传奇通行证"),
    ("home.season", "赛季", "主页·赛季赛事"),
    ("home.daily", "每日", "主页·每日赛事"),
    ("home.multiplayer", "多人", "主页·多人游戏"),
    ("home.club", "俱乐部", "主页·我的俱乐部"),
    ("home.single", "单人", "主页·单人模式"),
)
HOME_NODE_IDS: frozenset[str] = frozenset(node_id for node_id, _, _ in HOME_TABS)


class NavGraph:
    """Declarative global navigation graph with Dijkstra routing and static checks."""

    def __init__(
        self,
        nodes: Iterable[NavNode],
        edges: Iterable[NavEdge],
        *,
        unsolicited_roots: frozenset[str] = frozenset({"menu.subpage"}),
    ):
        node_map: dict[str, NavNode] = {}
        for node in nodes:
            if node.id in node_map:
                raise ValueError(f"duplicate NavNode {node.id!r}")
            node_map[node.id] = node
        self.nodes: Mapping[str, NavNode] = node_map
        self.edges: tuple[NavEdge, ...] = tuple(edges)
        self.unsolicited_roots = unsolicited_roots
        by_src: dict[str, list[NavEdge]] = {nid: [] for nid in node_map}
        for edge in self.edges:
            if edge.src in by_src:
                by_src[edge.src].append(edge)
        self._adj: Mapping[str, tuple[NavEdge, ...]] = {k: tuple(v) for k, v in by_src.items()}

    def resolve_node(self, seen: Sighting, *, target: str | Iterable[str] | None = None) -> str | None:
        """Map a live ``Sighting`` to its canonical ``NavNode`` identifier."""
        page, facts = seen.page, seen.facts
        if page is None:
            return None
        explicit = facts.get("nav_node")
        if isinstance(explicit, str) and explicit in self.nodes:
            return explicit
        if page == "home":
            tab = facts.get("active_tab")
            if isinstance(tab, str) and tab in self.nodes:
                return tab
            goals = self.expand_targets(target) if target is not None else frozenset()
            return "home.multiplayer" if "home.pass" in goals and "home.multiplayer" not in goals else "home.pass"
        if page == "hub":
            return "mp.hub"
        if page == "lobby":
            return "mp.classic_lobby"
        if page == "series":
            series_name = facts.get("series")
            if series_name == "周末对决":
                return "mp.weekend_lobby"
            return "mp.trial_lobby"
        if page == "garage":
            return "car.list"
        if page == "detail":
            return "car.detail"
        if page == "menu":
            sub = facts.get("subpage")
            return sub if (isinstance(sub, str) and sub in self.nodes) else "menu.subpage"
        for node in self.nodes.values():
            if node.page == page:
                return node.id
        return None

    def expand_targets(self, target: str | Iterable[str]) -> frozenset[str]:
        raw = (target,) if isinstance(target, str) else tuple(target)
        out: set[str] = set()
        for item in raw:
            if item == "home.*":
                out.update(nid for nid, n in self.nodes.items() if n.is_home_tab)
            elif item == "lobby":
                out.add("mp.classic_lobby")
            elif item == "series":
                out.update(("mp.trial_lobby", "mp.weekend_lobby"))
            elif item in self.nodes:
                out.add(item)
            else:
                out.update(nid for nid, n in self.nodes.items() if n.page == item)
        return frozenset(out)

    def matches_target(self, node_id: str | None, seen: Sighting, target: str | Iterable[str]) -> bool:
        raw = (target,) if isinstance(target, str) else tuple(target)
        if "home.*" in raw and seen.page == "home":
            return True
        goals = self.expand_targets(raw)
        if seen.page == "home" and goals <= HOME_NODE_IDS and seen.facts.get("active_tab") is None:
            return False
        return bool(node_id and node_id in goals)

    def plan_route(
        self,
        src: str,
        target: str | Iterable[str],
        *,
        available_controls: Iterable[str] | None = None,
    ) -> tuple[NavEdge, ...] | None:
        """Compute lowest-cost zero-spend path from ``src`` to ``target``."""
        goals = self.expand_targets(target)
        if src not in self.nodes or not goals:
            return None
        if src in goals:
            return ()
        live_controls = frozenset(available_controls) if available_controls is not None else None
        heap: list[tuple[float, int, str, tuple[NavEdge, ...]]] = [(0.0, 0, src, ())]
        best: dict[str, float] = {src: 0.0}
        tie = 0
        while heap:
            cost, _, cur, path = heapq.heappop(heap)
            if cur in goals:
                return path
            if cost > best.get(cur, float("inf")):
                continue
            for edge in self._adj.get(cur, ()):
                if not path and live_controls is not None and edge.control not in live_controls:
                    continue
                nxt_cost = cost + edge.cost
                if nxt_cost < best.get(edge.dst, float("inf")):
                    best[edge.dst] = nxt_cost
                    tie += 1
                    heapq.heappush(heap, (nxt_cost, tie, edge.dst, (*path, edge)))
        return None

    def problems(self, registry: Any = None, pages: Iterable[str] | None = None) -> list[str]:
        """Static graph verification enforced by ``test_architecture_guard.py``."""
        issues: list[str] = []
        known_pages = set(pages) if pages is not None else None
        if known_pages is None and registry is not None:
            known_pages = set(registry.catalog_for().pages)

        in_degree: dict[str, int] = {nid: 0 for nid in self.nodes}
        for nid, node in self.nodes.items():
            if "unknown_tab" in nid:
                issues.append(f"forbidden unknown_tab node {nid!r}")
            if known_pages is not None and node.page not in known_pages:
                issues.append(f"node {nid!r} references unregistered page {node.page!r}")

        for edge in self.edges:
            if edge.src not in self.nodes:
                issues.append(f"edge from unknown node {edge.src!r} -> {edge.dst!r}")
                continue
            if edge.dst not in self.nodes:
                issues.append(f"edge to unknown node {edge.src!r} -> {edge.dst!r}")
                continue
            if edge.src != edge.dst:
                in_degree[edge.dst] += 1
            if edge.effect not in NAV_SAFE_EFFECTS:
                issues.append(f"edge {edge.src}->{edge.dst} carries forbidden effect {edge.effect!r}")
            if edge.kind is EdgeKind.DIRECT and edge.effect is not Effect.OPEN:
                issues.append(f"direct edge {edge.src}->{edge.dst} must use Effect.OPEN")
            if edge.kind in (EdgeKind.HOME_ICON, EdgeKind.BACK_STACK) and edge.effect is not Effect.BACK:
                issues.append(f"{edge.kind.value} edge {edge.src}->{edge.dst} must use Effect.BACK")
            if edge.kind is EdgeKind.HOME_ICON and not self.nodes[edge.src].has_home_icon:
                issues.append(f"HOME_ICON edge declared on non-home-icon node {edge.src!r}")
            if edge.cost <= 0:
                issues.append(f"edge {edge.src}->{edge.dst} must have positive cost")

        for nid, deg in in_degree.items():
            if deg == 0 and nid not in self.unsolicited_roots:
                issues.append(f"0-in-degree dead node {nid!r}")
        for nid in self.nodes:
            if self.plan_route(nid, "home.*") is None:
                issues.append(f"node {nid!r} cannot return to home.*")

        if registry is not None:
            home_nodes = [nid for nid, n in self.nodes.items() if n.is_home_tab]
            for plugin in registry.plugins():
                entry = getattr(plugin, "entry_node", None)
                if not entry or entry not in self.nodes:
                    issues.append(f"plugin {plugin.key!r} declares invalid entry_node {entry!r}")
                    continue
                for h_id in home_nodes:
                    if self.plan_route(h_id, entry) is None:
                        issues.append(f"plugin {plugin.key!r} entry_node {entry!r} unreachable from {h_id!r}")
        return issues


def build_default_nav_graph() -> NavGraph:
    """Construct the canonical MA9 global navigation graph."""
    nodes: list[NavNode] = [
        *(NavNode(nid, "home", title, has_home_icon=False, is_home_tab=True) for nid, _, title in HOME_TABS),
        NavNode("mp.hub", "hub", "多人游戏·模式大厅", has_home_icon=False, is_home_tab=True),
        NavNode("mp.classic_lobby", "lobby", "多人上·世界系列赛大厅", has_home_icon=False),
        NavNode("mp.trial_lobby", "series", "多人中·试驾挑战大厅", has_home_icon=True),
        NavNode("mp.weekend_lobby", "series", "多人右·周末对决大厅", has_home_icon=True),
        NavNode("duel.lobby", "menu", "擂台·对决大厅", has_home_icon=True),
        NavNode("car.list", "garage", "选车·车辆列表页", has_home_icon=True),
        NavNode("car.detail", "detail", "选车·车辆详情页", has_home_icon=False),
        NavNode("daily.gallery", "menu", "每日赛事·赛事画廊", has_home_icon=True),
        NavNode("daily.event_hub", "menu", "每日赛事·单项详情", has_home_icon=True),
        NavNode("season.overview", "menu", "赛季赛事·阶段总览", has_home_icon=True),
        NavNode("season.stage", "menu", "赛季赛事·阶段条件页", has_home_icon=True),
        NavNode("pass.rewards", "menu", "传奇通行证·奖励页", has_home_icon=True),
        NavNode("club.hub", "menu", "我的俱乐部·详情页", has_home_icon=True),
        NavNode("career.hub", "menu", "单人模式·生涯章节页", has_home_icon=True),
        NavNode("garage.hub", "menu", "顶栏·全局车库列表", has_home_icon=True),
        NavNode("shop.packs", "menu", "顶栏·商城免费包与卡包", has_home_icon=True),
        NavNode("profile.hub", "menu", "顶栏·玩家档案", has_home_icon=True),
        NavNode("menu.subpage", "menu", "通用带返回子页面", has_home_icon=True),
    ]

    edges: list[NavEdge] = []
    # 1. DIRECT edges: Home bottom-bar tab ring + MP hub tab switches + top-bar & mode entries
    for src_id, _, _ in HOME_TABS:
        for dst_id, ctrl, _ in HOME_TABS:
            if src_id != dst_id:
                edges.append(NavEdge(src_id, dst_id, EdgeKind.DIRECT, ctrl, Effect.OPEN, cost=1.0))
        edges.append(NavEdge(src_id, "mp.hub", EdgeKind.DIRECT, "多人", Effect.OPEN, cost=1.0))
        edges.append(NavEdge(src_id, "garage.hub", EdgeKind.DIRECT, "车库", Effect.OPEN, cost=1.2))
        edges.append(NavEdge(src_id, "shop.packs", EdgeKind.DIRECT, "商城", Effect.OPEN, cost=1.2))
        edges.append(NavEdge(src_id, "profile.hub", EdgeKind.DIRECT, "档案", Effect.OPEN, cost=1.2))

    for dst_id, ctrl, _ in HOME_TABS:
        if dst_id != "home.multiplayer":
            edges.append(NavEdge("mp.hub", dst_id, EdgeKind.DIRECT, ctrl, Effect.OPEN, cost=1.0))

    direct_entries = (
        ("mp.hub", "mp.classic_lobby", "经典系列赛"),
        ("mp.hub", "mp.trial_lobby", "试驾挑战"),
        ("mp.hub", "mp.weekend_lobby", "周末对决"),
        ("mp.hub", "duel.lobby", "对决"),
        ("mp.classic_lobby", "car.list", "选车"),
        ("mp.trial_lobby", "car.list", "选车"),
        ("mp.weekend_lobby", "car.list", "选车"),
        ("car.list", "car.detail", "详情"),
        ("home.daily", "daily.gallery", "每日详情"),
        ("daily.gallery", "daily.event_hub", "赛事详情"),
        ("home.season", "season.overview", "赛季详情"),
        ("season.overview", "season.stage", "阶段详情"),
        ("home.pass", "pass.rewards", "通行证奖励"),
        ("home.club", "club.hub", "俱乐部详情"),
        ("home.single", "career.hub", "生涯详情"),
    )
    for src, dst, ctrl in direct_entries:
        edges.append(NavEdge(src, dst, EdgeKind.DIRECT, ctrl, Effect.OPEN, cost=1.0))

    # 2. HOME_ICON edges: 1-tap return to Home (lands on active Home tab / mp.hub)
    for node in nodes:
        if node.has_home_icon:
            edges.append(NavEdge(node.id, "mp.hub", EdgeKind.HOME_ICON, "主页", Effect.BACK, cost=0.8))

    # 3. BACK_STACK edges: true parent-child UI back hierarchy (never blind links to unknown_tab)
    back_parents = (
        ("car.detail", "car.list"),
        ("car.list", "mp.classic_lobby"),
        ("mp.classic_lobby", "mp.hub"),
        ("mp.trial_lobby", "mp.hub"),
        ("mp.weekend_lobby", "mp.hub"),
        ("duel.lobby", "mp.hub"),
        ("daily.event_hub", "daily.gallery"),
        ("daily.gallery", "home.daily"),
        ("season.stage", "season.overview"),
        ("season.overview", "home.season"),
        ("pass.rewards", "home.pass"),
        ("club.hub", "home.club"),
        ("career.hub", "home.single"),
        ("garage.hub", "home.multiplayer"),
        ("shop.packs", "home.multiplayer"),
        ("profile.hub", "home.multiplayer"),
        ("menu.subpage", "home.multiplayer"),
    )
    for src, parent in back_parents:
        edges.append(NavEdge(src, parent, EdgeKind.BACK_STACK, "返回", Effect.BACK, cost=1.0))

    return NavGraph(nodes, edges)


DEFAULT_NAV_GRAPH = build_default_nav_graph()
