"""Declarative ``PagePack("daily_events")`` for PS Dragon Condition Events & Daily Car Hunt.

Pure engine page readers with zero legacy runner imports:
1. ``condition_event_hub``: Long-title (``x<=980``) Daily Condition Event hub (e.g.
   PS Dragon ``试驾赛事`` / ``惊艳亮相``) with dual-condition card parsing, repeat-arrow
   normalization, physical blue/red lock badges, ticket balance/cost, and safe ``比赛`` CTA.
2. ``daily_hunt_hub``: Daily Car Hunt hub (e.g. ``寻车赛事：Nissan Z GT4``) parsing
   ``hunt_badges``, ticket cost, and strictly blocking Pass-gated ``购买赛季通行证`` hubs
   (zero ``选车`` control, never explaining ``购买``).
3. ``daily_event_garage``: Event car-selection carousel distinct from MP and Loot garages.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path
import re
from typing import Any

from .. import daily_event_screen as screen
from ..mp_classic_screen import selected_league
from ..screen_risk import auto_claim_footnote_rows, garage_logo_rows
from ..viewport import layout_of_frame
from .common_pages import RIGHT_BOTTOM, _back, _home, _result, _tabs, _wallet
from .daily_condition_parser import (
    ConditionCard,
    is_excluded_condition_title,
    parse_daily_condition_cards,
    read_header_text,
)
from .evidence import Control, Observation, PageRead, PageSpec
from .page_pack import PagePack
from .resource_pack import ResourceResolver

_PASS_LOCK_RE = re.compile(r"购买(?:赛季|至尊|传奇)?通行证|解锁通行证")
_EVENT_GARAGE_MARKERS = ("寻车赛事", "试驾赛事", "惊艳亮相", "条件赛", "每日条件", "单人奖励", "赛事门票")


def _removed_rows(original: tuple[dict, ...], filtered: list[dict] | tuple[dict, ...]) -> list[dict]:
    kept_ids = {id(r) for r in filtered}
    return [r for r in original if id(r) not in kept_ids]


def _event_images(root: Path | None, data_root: Path | None = None) -> Path | None:
    if root is None:
        return None
    if data_root is None and not (Path(root) / "overrides").exists():
        return screen.image_folder(root)
    return ResourceResolver(root, data_root).image_dir()


def _load_vehicles(root: Path | None) -> tuple[dict[str, Any], ...]:
    if root is None:
        return ()
    try:
        return screen.catalog(root)
    except (OSError, ValueError):
        return ()


def _parse_tickets_and_cost(
    obs: Observation,
    images: Path | None,
    read_line: Any = None,
) -> tuple[int | None, int | None]:
    """Read remaining daily event tickets (0..10) and single-race ticket cost (1..3)."""
    layout = layout_of_frame(obs.frame)
    ev_dir = (images / "daily_events") if images is not None else None
    left: int | None = None
    if ev_dir is not None and ev_dir.is_dir():
        line_fn = (lambda roi: read_line(obs.frame, roi)) if read_line is not None else None
        left = screen.tickets(obs.frame, list(obs.rows), ev_dir, False, read_line=line_fn)
    if left is None:
        t_rect = layout.bounds_ltrb_to_canvas((1015, 76, 1265, 168), "right", v_anchor="top")
        frac = screen.fraction(list(obs.rows), t_rect, maximum=10, minimum=0.70)
        if frac is not None and 0 <= frac[0] <= 10:
            left = frac[0]
    cost: int | None = None
    if ev_dir is not None and ev_dir.is_dir():
        cost = screen.ticket_cost(obs.frame, ev_dir, False)
    if cost is None:
        play_rect = layout.bounds_ltrb_to_canvas((960, 610, 1250, 708), "right", v_anchor="bottom")
        for _, _, txt in screen.region(list(obs.rows), play_rect, 0.70):
            m = re.fullmatch(r"比赛[今令又A]?([1-3])", txt)
            if m:
                cost = int(m.group(1))
                break
    return left, cost


def _has_trial_shields(frame: Any) -> bool:
    layout = layout_of_frame(frame)
    fh, fw = frame.shape[:2]
    if fh < 130:
        return False
    centers = [round(layout.x_to_canvas(x, "center")) for x in range(784, 1006, 55)]
    if any(x < 20 or x + 20 > fw for x in centers):
        return False
    return all(float((frame[83:124, x - 15:x + 15, 2] > 110).mean()) > 0.06 for x in centers)


def _play_button(obs: Observation) -> Control | None:
    btn = obs.button({"比赛", "比赛1", "比赛2", "比赛3"}, (955, 612, 1245, 708), threshold=0.75, **RIGHT_BOTTOM)
    if btn is None:
        return None
    return Control("比赛", btn.point, btn.size, navigates=True)


def condition_event_hub(
    obs: Observation,
    *,
    root: Path | None = None,
    data_root: Path | None = None,
    read_line: Any = None,
    vehicles: tuple[dict[str, Any], ...] = (),
) -> PageRead | None:
    """Declarative reader for Daily Condition Event hubs (e.g. PS Dragon dual-condition cards)."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" in obs.text or "每日车辆战利品" in obs.text or "寻车赛事" in obs.text
            or "精选奖励" in obs.text or obs.once(_result).confirmed):
        return None
    layout = layout_of_frame(obs.frame)
    hdr_rect = layout.bounds_ltrb_to_canvas((35, 112, 980, 178), "left", v_anchor="top")
    title = read_header_text(obs.rows, hdr_rect, 0.78)
    if not title or is_excluded_condition_title(title):
        return None
    images = _event_images(root, data_root)
    ev_dir = (images / "daily_events") if images is not None else None
    veh = vehicles or _load_vehicles(root)
    cards: tuple[ConditionCard, ...] = parse_daily_condition_cards(obs.rows, obs.frame, veh, ev_dir)
    has_solo_tab = ("单人奖励" in obs.text)
    if not cards and not has_solo_tab:
        return None
    if not cards and not any(k in title for k in ("试驾赛事", "惊艳亮相", "庆典", "狂欢", "特惠", "派对", "条件")):
        return None

    controls: dict[str, Control] = {**_back(obs), **_home(obs, root)}
    pass_locked = bool(_PASS_LOCK_RE.search(obs.text))
    play = None if pass_locked else _play_button(obs)
    if play is not None:
        controls["选车"] = play
    if not controls and not cards:
        return None

    tickets_left, ticket_cost = _parse_tickets_and_cost(obs, images, read_line=read_line)
    explained = () if pass_locked else tuple(_removed_rows(obs.rows, auto_claim_footnote_rows(list(obs.rows), obs.frame)))
    card_sig = tuple((c.label, c.done, c.total, c.locked) for c in cards)
    facts = dict(
        obs.once(_wallet),
        nav_node="daily.condition_hub",
        event_kind="condition",
        title=title,
        cards=cards,
        goals={c.label: [c.done, c.total] for c in cards},
        pending_unlocked=sum(1 for c in cards if c.actionable),
        pending_locked=sum(1 for c in cards if c.pending and c.locked),
        tickets=tickets_left,
        ticket_cost=ticket_cost,
        pass_locked=pass_locked,
        ready=(play is not None),
    )
    return PageRead(("condition_hub", title, card_sig, tickets_left, play is not None), facts, controls, explained)


def daily_hunt_hub(
    obs: Observation,
    *,
    root: Path | None = None,
    data_root: Path | None = None,
    read_line: Any = None,
    vehicles: tuple[dict[str, Any], ...] = (),
) -> PageRead | None:
    """Declarative reader for Daily Car Hunt hubs (including Pass Hunt ``Nissan Z GT4``)."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" in obs.text or "精选奖励" in obs.text or "活动规则" in obs.text
            or obs.once(_result).confirmed):
        return None
    if "寻车赛事" not in obs.text:
        return None
    veh = vehicles or _load_vehicles(root)
    car_title = screen.event_title(list(obs.rows), veh, gallery=False, frame=obs.frame) if veh else None
    if not car_title:
        layout = layout_of_frame(obs.frame)
        hdr = read_header_text(obs.rows, layout.bounds_ltrb_to_canvas((37, 112, 978, 178), "left", v_anchor="top"), 0.75)
        m = re.fullmatch(r"寻车赛事[:：]?(.+)", hdr)
        if not m or re.search(r"[\u3400-\u9fff]", m.group(1)):
            return None
        car_title = m.group(1).strip()

    badges = screen.hunt_badges(obs.frame, list(obs.rows))
    pass_locked = bool(_PASS_LOCK_RE.search(obs.text))
    controls: dict[str, Control] = {**_back(obs), **_home(obs, root)}
    play = None if pass_locked else _play_button(obs)
    if play is not None:
        controls["选车"] = play
    images = _event_images(root, data_root)
    tickets_left, ticket_cost = _parse_tickets_and_cost(obs, images, read_line=read_line)
    explained = () if pass_locked else tuple(_removed_rows(obs.rows, auto_claim_footnote_rows(list(obs.rows), obs.frame)))
    pending_count = sum(1 for done in badges.values() if not done) if badges else None
    badge_sig = tuple(sorted(badges.items()))
    facts = dict(
        obs.once(_wallet),
        nav_node="daily.hunt_hub",
        event_kind="hunt",
        car_title=car_title,
        hunt_badges=badges,
        pending_count=pending_count,
        tickets=tickets_left,
        ticket_cost=ticket_cost,
        pass_locked=pass_locked,
        ready=(play is not None and not pass_locked),
    )
    return PageRead(
        ("hunt_hub", car_title, badge_sig, tickets_left, pass_locked, play is not None),
        facts,
        controls,
        explained,
    )


def daily_event_garage(
    obs: Observation,
    *,
    root: Path | None = None,
) -> PageRead | None:
    """Vehicle selection carousel for Daily Condition Events and Daily Car Hunt."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" not in obs.text or "每日车辆战利品" in obs.text or "周末对决" in obs.text):
        return None
    if selected_league(obs.frame) is not None or _has_trial_shields(obs.frame):
        return None
    if not any(marker in obs.text for marker in _EVENT_GARAGE_MARKERS):
        return None
    controls = {**_back(obs), **_home(obs, root)}
    if not controls:
        return None
    explained = tuple(_removed_rows(obs.rows, garage_logo_rows(list(obs.rows), obs.frame)))
    return PageRead(("daily_event_garage",), dict(obs.once(_wallet), nav_node="daily.event_garage"), controls, explained)


def match_gallery_daily_entry(
    obs: Observation,
    *,
    keyword: str | None = None,
    car_name: str | None = None,
    vehicles: tuple[dict[str, Any], ...] = (),
) -> Control | None:
    """Match the bottom ``进入`` button on ``daily_gallery`` for a target condition/hunt event."""
    if obs.frame is None or "精选奖励" not in obs.text:
        return None
    layout = layout_of_frame(obs.frame)
    hdr = read_header_text(obs.rows, layout.bounds_ltrb_to_canvas((50, 185, 980, 268), "left", v_anchor="top"), 0.78)
    if not hdr:
        return None
    if car_name is not None:
        found_car = screen.event_title(list(obs.rows), vehicles, gallery=True, frame=obs.frame) if vehicles else None
        if not found_car and "寻车赛事" in hdr:
            found_car = hdr.split(":", 1)[-1].split("：", 1)[-1]
        if not found_car or screen.key(found_car) != screen.key(car_name):
            return None
    elif keyword is not None:
        if screen.compact(keyword) not in hdr:
            return None
    elif is_excluded_condition_title(hdr):
        return None
    btn = obs.button({"进入"}, (40, 620, 1240, 710), anchor="stretch", v_anchor="bottom")
    return Control("进入", btn.point, btn.size) if btn is not None else None


def build_daily_events_page_pack(
    root: Path | None = None,
    read_line: Any = None,
    *,
    data_root: Path | None = None,
    covers_loot: bool = True,
) -> PagePack:
    """Composable ``PagePack`` for PS Dragon Daily Condition Events & Daily Car Hunt."""
    veh = _load_vehicles(root)
    garage_covers = frozenset({"menu", "loot_garage"}) if covers_loot else frozenset({"menu"})
    pages = (
        PageSpec(
            "condition_event_hub",
            partial(condition_event_hub, root=root, data_root=data_root, read_line=read_line, vehicles=veh),
            covers=frozenset({"menu"}),
            rotating=True,
        ),
        PageSpec(
            "daily_hunt_hub",
            partial(daily_hunt_hub, root=root, data_root=data_root, read_line=read_line, vehicles=veh),
            covers=frozenset({"menu"}),
            rotating=True,
        ),
        PageSpec(
            "daily_event_garage",
            partial(daily_event_garage, root=root),
            covers=garage_covers,
            rotating=True,
        ),
    )
    return PagePack(
        "daily_events",
        pages,
        "Declarative PS Dragon dual-condition event and Daily Car Hunt hubs & garage",
    )


__all__ = [
    "build_daily_events_page_pack",
    "condition_event_hub",
    "daily_event_garage",
    "daily_hunt_hub",
    "match_gallery_daily_entry",
]
