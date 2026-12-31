"""Daily credits, condition, hunt and class cup readers, including gallery and garage controls."""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
import re
from typing import Any

from .. import daily_event_screen as screen
from ..mp_classic_screen import selected_league
from ..screen_risk import PRICE_OR_CONFIRMATION, auto_claim_footnote_rows, garage_logo_rows
from ..viewport import action_layout, layout_of_frame, try_to_height_720p
from .common_pages import RIGHT_BOTTOM, _back, _home, _result, _tabs, _wallet
from .cups_rotation import aligned_cup_goals, cup_earned_card, cup_panels, cup_pass_note, pending_cup_cars, safe_cup_entry
from .loot_wallet import page_wallet
from .loot_pages import _has_trial_shields, _is_dimmed_claim_guide
from .rank_claim_gallery import _clean_gallery, _marker, _preview, _timer, _untimed
from .rank_claim_hub import _CLAIM, _ENDED, _lime_marker, _live_event, read_ended_rewards
from .rank_claim_receipt import rank_claim_receipt
from .daily_condition_parser import (ConditionCard, condition_header, is_excluded_condition_title,
                                     parse_daily_condition_cards, read_header_text)
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk
from .gallery_semantics import footer_faces, bound_footer as _green_entry, gallery_evidence
from .daily_credits_pages import credit_entry, daily_credits_hub, _side_poster, CreditEntry as EventEntry
from .gallery_ticket import _TRIAL_INTRO
from .hunt_objectives import read_hunt_title, visible_badges
from .hunt_ranking import hunt_gallery_title, hunt_rank_hub, _blocked, _gallery_name
from .menu_evidence import button_risk, positive_spend_modal
from .page_pack import PagePack
from .resource_pack import ResourceResolver

_PASS_LOCK_RE = re.compile(r"购买(?:赛季|至尊|传奇|每日赛事)?通行证|解锁通行证")
_REFILL_OVERLAY_RE = re.compile(r"补充票券|补满票券|购买票券|补充活动票")
_CUP_TITLE_RE = re.compile(r"([DCBAS])级杯")
_EVENT_GARAGE_MARKERS = (*screen.HUNT_TITLES, "金币争夺战", "试驾赛事", "惊艳亮相", "条件赛", "每日条件",
                         "单人奖励", "赛事门票", "D级杯", "C级杯", "B级杯", "A级杯", "S级杯")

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

def _uw_left_rect(layout, rect: tuple[int, int, int, int], *, v_anchor: str = "top") -> tuple[int, int, int, int]:
    l, t, r, b = layout.bounds_ltrb_to_canvas(rect, "left", v_anchor=v_anchor)
    if layout.is_ultrawide:
        l = min(max(0, layout.active_left + rect[0]), l)
    return l, t, r, b

def _non_footnote_pass_locked(obs: Observation, images=None) -> tuple[bool, list[dict]]:
    clean = auto_claim_footnote_rows(list(obs.rows), obs.frame)
    clean_text = "".join(screen.compact(str(r.get("text", ""))) for r in clean)
    if _PASS_LOCK_RE.search(clean_text) and _live_event(
            obs, layout_of_frame(obs.frame), images and images / "daily_events", obscured=False):
        play = _play_button(obs)
        if not play or obs.once(positive_spend_modal) or button_risk(obs, play.point, size=play.size):
            return True, clean
        x, y = play.point
        b, g, r = obs.frame[y-14:y+14, x-52:x+52].transpose(2, 0, 1)
        if ((b < 110) & (g > 170) & (r > 110) & (g > r)).mean() < .4:
            return True, clean
    return False, clean

def _condition_blue_reward_rows(obs: Observation) -> list[dict]:
    if obs.frame is None or "蓝币" not in obs.text or PRICE_OR_CONFIRMATION.search(obs.text):
        return []
    from .weekend_pages import _verified_blue_card_rows

    rows, _ = _verified_blue_card_rows(obs, min_label_score=0.20)
    return list(rows)

def _parse_tickets_and_cost(obs, images, read_line=None, read_part=None) -> tuple[int | None, int | None]:
    ev_dir = (images / "daily_events") if images is not None else None
    if ev_dir is None or not ev_dir.is_dir():
        return None, None
    line_fn = (lambda roi: read_line(obs.frame, roi)) if read_line is not None else None
    part_fn = (lambda roi: read_part(obs.frame, roi)) if read_part is not None else None
    left = screen.tickets(obs.frame, list(obs.rows), ev_dir, False, read_line=line_fn, reread=part_fn)
    return left, screen.ticket_cost(obs.frame, ev_dir, False)

def _play_button(obs: Observation) -> Control | None:
    btn = obs.button({"比赛", "比赛1", "比赛2", "比赛3"}, (955, 612, 1245, 708), threshold=0.75, **RIGHT_BOTTOM)
    if btn is None:
        return None
    return Control("比赛", btn.point, btn.size, navigates=True)

def condition_event_hub(obs: Observation, *, root=None, data_root=None, read_line=None,
                    read_part=None, vehicles=()) -> PageRead | None:
    """Declarative reader for Daily Condition Event hubs (e.g. PS Dragon dual-condition cards)."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" in obs.text or "每日车辆战利品" in obs.text or any(p in obs.text for p in screen.HUNT_TITLES)
            or "精选奖励" in obs.text or "排名奖励" in obs.text and "单人奖励" not in obs.text
            or obs.once(_result).confirmed
            or _REFILL_OVERLAY_RE.search(obs.text)):
        return None
    layout = layout_of_frame(obs.frame)
    hdr_rect = _uw_left_rect(layout, (35, 112, 980, 178), v_anchor="top")
    title = condition_header(read_header_text(obs.rows, hdr_rect, 0.78, left_aligned=True))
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
    pass_locked, clean_rows = _non_footnote_pass_locked(obs, images)
    play = None if pass_locked else _play_button(obs)
    if play is not None:
        controls["选车"] = play
    if not controls and not cards:
        return None

    tickets_left, ticket_cost = _parse_tickets_and_cost(obs, images, read_line=read_line, read_part=read_part)
    explained_list: list[dict] = []
    if not pass_locked:
        explained_list.extend(_removed_rows(obs.rows, clean_rows))
        explained_list.extend(_condition_blue_reward_rows(obs))
    explained = tuple({id(r): r for r in explained_list}.values())
    card_sig = tuple((c.label, c.done, c.total, c.locked) for c in cards)
    facts = dict(
        page_wallet(obs, obs.once(_wallet), read_line),
        nav_node="daily.condition_hub", event_kind="condition", title=title, cards=cards,
        goals={c.label: [c.done, c.total] for c in cards},
        pending_unlocked=sum(1 for c in cards if c.actionable),
        pending_locked=sum(1 for c in cards if c.pending and c.locked),
        tickets=tickets_left, ticket_cost=ticket_cost, pass_locked=pass_locked,
        ready=(play is not None),
    )
    return PageRead(("condition_hub", title, card_sig, tickets_left, play is not None), facts, controls, explained)

def daily_hunt_hub(obs: Observation, *, root=None, data_root=None, read_line=None,
                    read_part=None, vehicles=()) -> PageRead | None:
    """Declarative reader for Daily Car Hunt hubs (including Pass Hunt ``Nissan Z GT4``)."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" in obs.text or "精选奖励" in obs.text or "活动规则" in obs.text
            or obs.once(_result).confirmed or _REFILL_OVERLAY_RE.search(obs.text)):
        return None
    veh = vehicles or _load_vehicles(root)
    rank = None
    if "巅峰赛事" in obs.text:
        rank = hunt_rank_hub(obs, vehicles=veh, read_line=read_line, read_part=read_part)
        if rank is None:
            return None
    elif not any(p in obs.text for p in screen.HUNT_TITLES) or "排名奖励" in obs.text:
        return None
    car_title = rank.car_title if rank else read_hunt_title(obs.frame, obs.rows, veh, read_part=read_part)
    if not car_title:
        layout = layout_of_frame(obs.frame)
        hdr = read_header_text(obs.rows, _uw_left_rect(layout, (37, 112, 978, 178), v_anchor="top"),
                               0.75, left_aligned=True)
        m = re.fullmatch(screen.HUNT_PREFIX + r":?([^\u3400-\u9fff]+)", hdr)
        if veh or not m or not re.search("[A-Za-z]", m[1]):
            return None
        car_title = m.group(1).strip()

    badges, key_complete = ({}, False) if rank else visible_badges(obs, veh)
    images = _event_images(root, data_root)
    pass_locked, clean_rows = _non_footnote_pass_locked(obs, images)
    controls: dict[str, Control] = {**_back(obs), **_home(obs, root)}
    play = None if pass_locked or (rank is not None and rank.status != "new") else _play_button(obs)
    if play is not None:
        controls["选车"] = play
    tickets_left, ticket_cost = _parse_tickets_and_cost(obs, images, read_line=read_line, read_part=read_part)
    explained = () if pass_locked else tuple(_removed_rows(obs.rows, clean_rows))
    if rank and not pass_locked:
        explained += tuple(rank.explained)
    pending_count = sum(1 for done in badges.values() if not done) if badges else None
    badge_sig = tuple(sorted(badges.items()))
    facts = dict(
        page_wallet(obs, obs.once(_wallet), read_line),
        nav_node="daily.hunt_hub",
        event_kind="hunt_rank" if rank else "hunt",
        rank_status=rank.status if rank else None,
        car_title=car_title,
        hunt_badges=badges, hunt_key_complete=key_complete,
        pending_count=pending_count,
        tickets=tickets_left, ticket_cost=ticket_cost, pass_locked=pass_locked,
        ready=(play is not None and not pass_locked),
    )
    return PageRead(
        ("hunt_hub", car_title, badge_sig, tickets_left, pass_locked, play is not None,
         rank.status if rank else None),
        facts, controls, explained,
    )

def _cup_reward_explained(obs, ev_dir, *, ranking, read_line=None) -> list[dict]:
    """Explain only template-verified blue-token reward captions on a Daily Cup hub."""
    if obs.frame is None or ev_dir is None or not ev_dir.is_dir() or PRICE_OR_CONFIRMATION.search(obs.text):
        return []
    canvas, layout = try_to_height_720p(obs.frame)
    if canvas is None:
        return []
    row_list = list(obs.rows)
    if ranking:
        line_fn = (lambda roi: read_line(obs.frame, roi)) if read_line is not None else None
        return _removed_rows(obs.rows, screen.ranked_reward_labels(row_list, layout, read_line=line_fn))
    dy = int(round(layout.y_to_canvas(295, "center") - 295))
    columns = []
    panels = obs.once(cup_panels)
    for i, ref_center in enumerate((224, 523, 822)):
        center, _, body_dy = screen.cup_column(layout, ref_center)
        if panels:
            center = panels[i].cx
        earned = (cup_earned_card(obs, ev_dir, panels[i]) if panels else
                  screen.earned_card(canvas, row_list, ev_dir, center))
        has_token = False if earned else bool(
            screen.match(canvas, ev_dir, "token", (center - 78, 277 + body_dy, center + 78, 430 + body_dy), 0.91)
        )
        columns.append((center, earned, has_token))
    explained: list[dict] = []
    for row in obs.rows:
        caption = screen.compact(str(row.get("text", "")))
        box = row.get("box")
        if "蓝币" not in caption or not box or len(box) != 4:
            continue
        x, y, w, h = box
        cx, cy = x + w / 2.0, y + h / 2.0
        for center, earned, has_token in columns:
            if earned and (
                (caption == f"{earned[1]}蓝币" and abs(cx - center) < 18 and 266 + dy < cy < 298 + dy)
                or (caption == "蓝币" and abs(cx - center - 42) < 12 and 300 + dy < cy < 322 + dy)
            ):
                explained.append(row)
                break
            if (has_token and caption == "蓝币" and abs(cx-center-52) < 22
                    and 265+dy <= cy < 295+dy and w <= 55 and h < 25):
                explained.append(row)
                break
    return explained

def daily_cups_hub(obs: Observation, *, root=None, data_root=None, read_line=None,
                    read_part=None, vehicles=()) -> PageRead | None:
    """Declarative reader for Daily Class Cup hubs (``D/C/B/A/S级杯``)."""
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" in obs.text or "每日车辆战利品" in obs.text or any(p in obs.text for p in screen.HUNT_TITLES)
            or "精选奖励" in obs.text or obs.once(_result).confirmed
            or _REFILL_OVERLAY_RE.search(obs.text)):
        return None
    layout = layout_of_frame(obs.frame)
    hdr = read_header_text(obs.rows, _uw_left_rect(layout, (35, 112, 980, 178), v_anchor="top"),
                           0.78, left_aligned=True)
    m_grade = _CUP_TITLE_RE.fullmatch(hdr)
    if not m_grade or "单人奖励" not in obs.text:
        return None
    images = _event_images(root, data_root)
    if (_ENDED.search(obs.text) or any(w.text in _CLAIM for w in obs.evidence.words)) and not _live_event(
            obs, layout, images and images / "daily_events"):
        return None
    grade = m_grade.group(1)
    ranking_tab = all(tok in obs.text for tok in ("排名奖励", "排行榜", "单人奖励")) and (
        "金币" in obs.text or _play_button(obs) is None)
    pass_locked, clean_rows = _non_footnote_pass_locked(obs, images)

    controls: dict[str, Control] = {**_back(obs), **_home(obs, root)}
    play: Control | None = None
    if ranking_tab and not pass_locked:
        solo_tab = obs.button({"单人奖励"}, (670, 170, 947, 239), anchor="right", v_anchor="top", threshold=0.80)
        if solo_tab is not None:
            controls["单人奖励"] = Control("单人奖励", solo_tab.point, solo_tab.size)
    elif not pass_locked:
        play = _play_button(obs)
        if play is not None:
            controls["选车"] = play
    if not controls:
        return None

    ev_dir = (images / "daily_events") if images is not None else None
    veh = vehicles or _load_vehicles(root)
    goals: tuple[screen.Goal, ...] = ()
    if not ranking_tab and ev_dir is not None and ev_dir.is_dir() and veh:
        part_fn = (lambda roi: read_part(obs.frame, roi)) if read_part is not None else None
        goals = screen.cup_goals(obs.frame, list(obs.rows), ev_dir, veh, grade, reread=part_fn)
        if not goals:
            goals = aligned_cup_goals(obs, ev_dir, veh, grade, part_fn)

    tickets_left, ticket_cost = _parse_tickets_and_cost(obs, images, read_line=read_line, read_part=read_part)
    explained_rows: list[dict] = []
    if not pass_locked:
        explained_rows.extend(_cup_reward_explained(obs, ev_dir, ranking=ranking_tab, read_line=read_line))
        if not ranking_tab and obs.once(cup_panels):
            explained_rows.extend(cup_pass_note(obs, read_line))
        explained_rows.extend(_removed_rows(obs.rows, clean_rows))
        explained_rows = list({id(r): r for r in explained_rows}.values())
    pending_cars = pending_cup_cars(obs, goals) if goals else ()
    goal_sig = tuple((g.car, g.done, g.total, g.tokens) for g in goals)
    facts = dict(
        page_wallet(obs, obs.once(_wallet), read_line),
        nav_node="daily.cups_hub", event_kind="cups", grade=grade, title=f"{grade}级杯",
        ranking_tab=ranking_tab, goals=goals, pending_cars=pending_cars,
        pending_count=len(pending_cars) if goals else None,
        rotation_track=screen.rotation(grade, goals) if goals else None,
        tickets=tickets_left, ticket_cost=ticket_cost, pass_locked=pass_locked,
        ready=(not ranking_tab and play is not None and not pass_locked),
    )
    return PageRead(
        ("cups_hub", grade, ranking_tab, goal_sig, tickets_left, ticket_cost, play is not None, pending_cars),
        facts, controls, tuple(explained_rows),
        prefer_full_ocr=bool(not ranking_tab and not pass_locked and not goals),
    )


def _garage_meter(obs, bounds, images):
    # The ticket icon identifies the garage even when OCR loses the numerator.
    # This page marker never supplies a balance or authorizes consumption.
    words = sorted(obs.evidence.region(bounds, .70), key=lambda w: w.x)
    pairs = [(a, b) for a, b in zip(words, words[1:])
             if re.fullmatch(r"(?:[0-9]|10)", a.text) and re.fullmatch(r"/10[+?]?", b.text)
             and abs(a.y - b.y) <= min(a.height, b.height) * .35
             and abs(b.x - a.x - (a.width + b.width) / 2) <= min(a.height, b.height) * .6]
    return len(pairs) == 1 or bool(images and screen.match(obs.frame, images / "daily_events", "tickets", bounds, .95))


def daily_event_garage(obs: Observation, *, root: Path | None = None, read_line=None, images=None) -> PageRead | None:
    if (obs.frame is None or obs.once(_tabs) >= 3 or "TOUCHDRIVE" in obs.text
            or "车辆选择" not in obs.text or "每日车辆战利品" in obs.text or "周末对决" in obs.text):
        return None
    if selected_league(obs.frame) is not None or _has_trial_shields(obs.frame):
        return None
    has_marker = any(marker in obs.text for marker in _EVENT_GARAGE_MARKERS)
    if not has_marker and "选择参与此赛事的车辆" in obs.text:
        layout = layout_of_frame(obs.frame)
        t_rect = layout.bounds_ltrb_to_canvas((880, 68, 1265, 168), "right", v_anchor="top")
        has_marker = (screen.fraction(list(obs.rows), t_rect, maximum=10, minimum=0.70) is not None
                      or _garage_meter(obs, t_rect, images or _event_images(root)))
    if not has_marker:
        return None
    controls = {**_back(obs), **_home(obs, root)}
    if not controls:
        return None
    explained = tuple(_removed_rows(obs.rows, garage_logo_rows(list(obs.rows), obs.frame)))
    return PageRead(("daily_event_garage",), dict(page_wallet(obs, obs.once(_wallet), read_line),
                    nav_node="daily.event_garage"), controls, explained)

@dataclass(frozen=True, kw_only=True)
class HuntEntry(Control):
    """A carousel can replace the event but leave an Enter button in the same position."""
    title: str
    ranked: bool

    def same(self, other: Control | None) -> bool:
        return (isinstance(other, HuntEntry) and self.ranked == other.ranked
                and self.title == other.title and super().same(other))

def _hunt_status_row(obs, layout, read_part):
    """Prove the host's top-centre status text, never an in-game confirmation."""
    status = "[寻车赛事]未能确认任务安全完成,请核对当前页面"
    w, h = layout.canvas_width, layout.canvas_height
    band = (w//4, round(.072*h), w//2, round(.065*h))
    x, y, width, height = band
    area = x, y, x+width, y+height
    candidates = [r for r in obs.rows if screen.region([r], area, .95)]
    if len(candidates) != 1 or positive_spend_modal(obs):
        return None
    row = candidates[0]
    text = screen.compact(row["text"])
    if text != status:
        # The gallery atlas may clip the toast too. Never trust its prefix alone.
        if not (text.startswith("[寻车赛事]未能确认任务") and status.startswith(text) and callable(read_part)):
            return None
        lines = read_part(obs.frame, band)
        if not lines or len(lines) != 1 or screen.text_in(lines, area, .95) != status:
            return None
    return row if assess_risk(obs.rows, obs.frame, explained=(row,)).level == Risk.CLEAR else None

def _trial_poster_entry(obs, btn, area):
    """Allow only navigation from the exact trial introduction, including a wrapped last character."""
    if not obs.complete or obs.ocr_reused or obs.reused_from is not None or positive_spend_modal(obs):
        return False
    # Retain all raw rows for the modal and contact checks. No other offer is explained.
    copy = [r for r in obs.rows if screen.region([r], area, .97)
            and screen.compact(r["text"]).rstrip("。.") in _TRIAL_INTRO]
    if (not 1 <= len(copy) <= 2 or screen.text_in(copy, area).rstrip("。.") != _TRIAL_INTRO
            or assess_risk(obs.rows, obs.frame, explained=copy).level != Risk.CLEAR):
        return False
    if len(copy) == 2:
        first, last = sorted((r["box"] for r in copy), key=lambda b: b[1])
        if abs(first[0]-last[0]) > first[3]/2 or not .65*first[3] <= last[1]-first[1] <= 1.45*first[3]:
            return False
    return _green_entry(obs, btn)

def match_gallery_daily_entry(obs, *, images=None, mode_key=None, keyword=None, car_name=None, hunt_any=False, ranking=False,
                              read_line=None, read_part=None, cup_grade=None, exclude_grades=frozenset(),
                              vehicles=()) -> Control | None:
    if mode_key == "daily.credits":
        return credit_entry(obs, read_line)
    if obs.frame is None or not (layout := action_layout(obs.frame)) or _PASS_LOCK_RE.search(obs.text) or _REFILL_OVERLAY_RE.search(obs.text):
        return None
    if side := _side_poster(obs, layout):
        obs = replace(obs, rows=tuple(r for r in obs.rows if r not in side))
    if not gallery_evidence(obs, images):
        return None
    featured = obs.word("精选奖励", (978, 138, 1265, 295), anchor="right", v_anchor="center")
    hdr = read_header_text(obs.rows, _uw_left_rect(layout, (50, 185, 980, 268), v_anchor="top"), 0.78)
    if not ranking and any(p in obs.text for p in ("寻车竞赛", "巅峰赛", "专属排名赛事")):
        return None
    trial_area = None
    title = None
    if ranking or car_name is not None or hunt_any:
        def read_heading(frame, roi):
            # Both the atlas and the standard retry can cut a wrapped model mid-word.
            x, y, w, h = roi
            right = layout.active_left + round(.72 * layout.active_width)
            return read_part(frame, (x, y, max(w, right-x), h))

        evidence = obs
        if not ranking and "[寻车赛事]未能确认任务" in obs.text:
            status = _hunt_status_row(obs, layout, read_part)
            if status is None:
                return None
            evidence = replace(obs, rows=tuple(r for r in obs.rows if r is not status))
        reader = read_heading if callable(read_part) and layout.is_ultrawide and not ranking else read_part
        if featured:
            title = hunt_gallery_title(evidence, ranking=ranking, car_name=car_name, vehicles=vehicles,
                                       read_line=read_line, read_part=reader)
        elif not _blocked(evidence.frame, evidence.rows) and "排名奖励" not in evidence.text:
            title = _gallery_name(evidence.rows, evidence.frame, ranking, vehicles, car_name)
        if not title:
            return None
    elif cup_grade is not None:
        m_cup = _CUP_TITLE_RE.fullmatch(hdr)
        if not m_cup:
            return None
        found_grade = m_cup.group(1)
        if cup_grade == "cups":
            if found_grade in exclude_grades:
                return None
        elif found_grade != cup_grade.upper():
            return None
    else:
        left, top, right, _ = screen.event_heading_bounds(layout, True)
        area = left, top, right, layout.y_to_canvas(420, "center")
        desc = read_header_text(obs.rows, area, .70).rstrip("。.")
        if desc.endswith("试驾赛事" + _TRIAL_INTRO):
            trial_area = area
            desc = desc.removesuffix(_TRIAL_INTRO)
        if not hdr or is_excluded_condition_title(hdr, desc) or (keyword is not None and screen.compact(keyword) not in hdr):
            return None
    btn = obs.button({"进入"}, (40, 620, 1240, 710), anchor="stretch", v_anchor="bottom")
    if not btn or (not featured and not _green_entry(obs, btn)) or (trial_area and not _trial_poster_entry(obs, btn, trial_area)):
        return None
    if not trial_area and assess_risk(obs.rows, obs.frame).level >= Risk.OFFER:
        return None
    if cup_grade:
        # The server leaves a grey Enter in the selected slot after settlement.
        # Only gallery_claim may open an ended cup, using its own verified Claim.
        footer = layout.y_to_canvas(450, "bottom")
        if any(_ENDED.search(w.text) and (w.y < footer or abs(w.x - btn.point[0]) <= 100)
               for w in obs.evidence.words) or not safe_cup_entry(obs, btn):
            return None
    if title:
        if (evidence is not obs or any(t.text == "领取" for t in obs.evidence.words)) and not _green_entry(obs, btn):
            return None
        if button_risk(obs, btn.point, label=btn.label):
            return None
        return HuntEntry("进入", btn.point, btn.size, title=title, ranked=ranking)
    return EventEntry("进入", btn.point, btn.size, title=hdr)

def gallery_claim(obs, read_line=None, *, images=None, preview=False):
    from ..currency_guard import has_blue_token_pixels

    layout = action_layout(obs.frame)
    candidates = [r for r in obs.rows if screen.compact(r.get("text")) == "领取"]
    if not layout or not candidates or "可领取" in obs.text or _is_dimmed_claim_guide(obs, images, layout):
        return None
    directory = images / "daily_events" if images else None
    explained = _clean_gallery(obs, layout, directory, read_line, browsing=True)
    if explained is None:
        return None
    scale = layout.canvas_height / 720
    timed = tuple(screen.timed_centers(obs.frame))
    markers = []
    for row in candidates:
        m = _marker(obs, row, layout, scale) or _lime_marker(obs, row, layout, scale)
        if not m or not _untimed(obs, m, scale, timed):
            continue
        x, y = m.point
        w, h = round(89*scale), round(23*scale)
        if not has_blue_token_pixels(obs.frame, (x-w, y-h, 2*w, 2*h), step_x=1, step_y=1, min_hits=1)[0]:
            markers.append(m)
    selected = [m for m in markers if m.selected]
    if len(selected) > 1:
        return None
    choices = []
    if selected:
        left, top, right, bottom = screen.event_heading_bounds(layout, True)
        countdown = left, 2*top-bottom, left + (right-left)*2//5, top
        # A literal end caption replaces the timer on some cups. Preserve timer pixels and all other rows.
        rows = tuple(r for r in obs.rows if not _ENDED.fullmatch(screen.compact(r.get("text"))))
        heading = replace(obs, rows=rows) if len(rows) < len(obs.rows) else obs
        if _timer(heading, countdown, heading=True):
            return None
        m = selected[0]
        choices.append(("领取结算入口", Control("领取", m.point, m.size, navigates=True)))
    # Credits supplies the event assets and shares this reader without a scrolling sweep.
    if preview or directory:
        choices.extend(("预览结算卡", target) for m in markers if not m.selected
                       and (target := _preview(obs, m, scale)))
    if not choices:
        return None

    def candidate(key, target):
        facts = dict(gallery_claim=True, claim_x=target.point[0])
        return PageRead((key, target.point), facts, {key: target}, explained)
    first = candidate(*choices[0])
    facts = dict(page_wallet(obs, obs.once(_wallet), read_line), **first.facts)
    if len(choices) > 1:
        facts["alternatives"] = tuple(candidate(*pair) for pair in choices[1:])
    return replace(first, facts=facts)


def ended_daily_reward_hub(obs, *, root=None, data_root=None, images=None, vehicles=(), read_line=None, read_part=None):
    images = images or _event_images(root, data_root)

    if (not obs.complete or obs.ocr_reused or obs.reused_from is not None or not obs.rows
            or not any(t in obs.text for t in ("领取", "俱乐部奖励", "排名奖励", "排行榜", "单人奖励", "已结束", "最终排名"))
            or any(t in obs.text for t in ("比赛", "精选奖励", "车辆选择", "TOUCHDRIVE", "补充票券", "开赛"))
            or not (layout := action_layout(obs.frame)) or obs.once(_tabs) >= 3
            or obs.once(_result).confirmed or obs.once(positive_spend_modal)):
        return None
    return read_ended_rewards(obs, layout, images, vehicles, read_line, read_part)


class DailyRewardReader:
    def __init__(self, images, vehicles=(), read_line=None, read_part=None):
        self.images, self.vehicles = images, vehicles
        self.read_line, self.read_part = read_line, read_part
        self.prize = None

    def __call__(self, obs):
        if not obs.rows or obs.frame is None or "精选奖励" in obs.text:
            return None
        if self.prize and "继续" in obs.text:
            page = rank_claim_receipt(obs, images=self.images, prize=self.prize)
            if page:
                return page
        page = ended_daily_reward_hub(obs, images=self.images, vehicles=self.vehicles,
                         read_line=self.read_line, read_part=self.read_part)
        if page:
            self.prize = page.facts.get("prize") if "领取排名奖励" in page.controls else None
        return page

def build_daily_events_page_pack(root=None, read_line=None, *, read_part=None, data_root=None, covers_loot=True) -> PagePack:
    hub_args = dict(root=root, data_root=data_root, read_line=read_line, read_part=read_part, vehicles=_load_vehicles(root))
    garage_covers = frozenset({"menu", "loot_garage"}) if covers_loot else frozenset({"menu"})
    rewards = DailyRewardReader(_event_images(root, data_root), hub_args["vehicles"], read_line, read_part)
    covered = {"menu", "condition_event_hub", "daily_hunt_hub", "daily_cups_hub"}
    if covers_loot:
        covered.update(("loot_hub", "receipt", "reveal"))
    pages = (
        PageSpec("ended_daily_reward_hub", rewards, covers=frozenset(covered), rotating=True),
        PageSpec("daily_credits_hub", partial(daily_credits_hub, **hub_args), covers=frozenset({"menu"}), rotating=True),
        PageSpec("condition_event_hub", partial(condition_event_hub, **hub_args), covers=frozenset({"menu"}), rotating=True),
        PageSpec("daily_hunt_hub", partial(daily_hunt_hub, **hub_args), covers=frozenset({"menu"}), rotating=True),
        PageSpec("daily_cups_hub", partial(daily_cups_hub, **hub_args), covers=frozenset({"menu"}), rotating=True),
        PageSpec("daily_event_garage", partial(daily_event_garage, root=root, read_line=read_line, images=rewards.images),
                 covers=garage_covers, rotating=True),
    )
    return PagePack("daily_events", pages, "Daily Credits, Condition, Car Hunt and Class Cup hubs & garage")

__all__ = ["build_daily_events_page_pack", "condition_event_hub", "daily_cups_hub", "daily_event_garage",
           "daily_hunt_hub", "daily_credits_hub", "ended_daily_reward_hub", "match_gallery_daily_entry"]

def arrow_detail(picker, probe):
    from .car_picker import PickerResult, PickerStatus
    from .evidence import Car
    from .menu_evidence import navigation_blocked
    from .recovery import Fault

    gate = picker.gateway
    for _ in range(10):
        picker.clock.sleep(.23)
        seen = gate.look(force_ocr=True, force_full=True)
        if navigation_blocked(seen) or seen.risk.level >= Risk.OFFER:
            return PickerResult(PickerStatus.UNSURE, "detail_spend_risk", fault=Fault.SPENDING)
        if "blue_tokens" in seen.facts or "coins" in seen.facts:
            gate.purse.read(seen.facts)
        car = Car.of(seen.facts)
        if match := probe.observe(seen, car):
            return seen, car, *match
    return PickerResult(PickerStatus.UNSURE, "detail_change_unconfirmed")
