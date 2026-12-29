"""Sub-page classification and composable ``PagePack`` helpers for ``engine/nav/``.

Identifies sub-screens carrying ``返回`` / ``主页`` controls into canonical ``NavGraph``
node identifiers without introducing legacy workflow imports.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path

from ..evidence import Observation, PageRead, PageSpec
from ..page_pack import PagePack
from ..portal_pages import build_portal_page_pack, portal_node


def classify_menu_subpage(obs: Observation) -> str:
    """Classify a non-modal sub-screen with a Back/Home control into a ``NavNode`` ID."""
    text = obs.text
    if node := obs.once(portal_node):
        return node
    if "车辆战利品" in text or "寻车" in text or "级别杯" in text or "赛事门票" in text:
        return "daily.event_hub"
    if "每日赛事" in text:
        return "daily.gallery"
    if "阶段条件" in text or "周末爆冲" in text:
        return "season.stage"
    if "特殊赛事" in text or "称霸" in text or "狂飙寻宝" in text:
        return "season.overview"
    if "车库等级" in text or "车辆收藏" in text:
        return "garage.hub"
    if "玩家档案" in text or "狂野之星" in text or "声望" in text:
        return "profile.hub"
    if "生涯" in text or "章节" in text:
        return "career.hub"
    return "menu.subpage"


def _subpage_reader(expected_node: str, obs: Observation, *, root: Path | None = None) -> PageRead | None:
    from ..common_pages import _back, _home, _wallet

    if classify_menu_subpage(obs) != expected_node:
        return None
    controls = {**_back(obs), **_home(obs, root)}
    if not controls:
        return None
    return PageRead((expected_node,), dict(obs.once(_wallet), nav_node=expected_node, subpage=expected_node), controls)


_SUBPAGE_SPECS: tuple[tuple[str, str], ...] = (
    ("daily_event", "daily.event_hub"),
    ("season_stage", "season.stage"),
    ("season_overview", "season.overview"),
    ("garage_hub", "garage.hub"),
    ("profile_hub", "profile.hub"),
    ("career_hub", "career.hub"),
)


def build_nav_page_pack(root: Path | None = None) -> PagePack:
    """Optional fine-grained ``PagePack`` for standalone global navigation catalogs."""
    pages = tuple(
        PageSpec(
            spec_name,
            partial(_subpage_reader, node_id, root=root),
            covers=frozenset({"menu"}),
            rotating=True,
        )
        for spec_name, node_id in _SUBPAGE_SPECS
    )
    return PagePack("nav", pages + build_portal_page_pack(root).pages, "Global navigation readers")
