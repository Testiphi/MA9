"""Declarative global navigation package for the MA9 transactional state-machine engine."""
from __future__ import annotations

from .graph import (
    DEFAULT_NAV_GRAPH,
    HOME_NODE_IDS,
    HOME_TABS,
    NAV_SAFE_EFFECTS,
    PAGE_NAV_CONTROLS,
    EdgeKind,
    NavEdge,
    NavGraph,
    NavNode,
    build_default_nav_graph,
)
from .navigator import (
    NAV_INTERRUPTS,
    NAV_RESULT_CLEARS,
    build_navigate_chart,
    make_navigate_state,
    menu_exit_wait,
    run_navigate_to,
)
from .pages import build_nav_page_pack, classify_menu_subpage

__all__ = [
    "DEFAULT_NAV_GRAPH",
    "EdgeKind",
    "HOME_NODE_IDS",
    "HOME_TABS",
    "NAV_INTERRUPTS",
    "NAV_RESULT_CLEARS",
    "NAV_SAFE_EFFECTS",
    "NavEdge",
    "NavGraph",
    "NavNode",
    "PAGE_NAV_CONTROLS",
    "build_default_nav_graph",
    "build_nav_page_pack",
    "build_navigate_chart",
    "classify_menu_subpage",
    "make_navigate_state",
    "menu_exit_wait",
    "run_navigate_to",
]
