"""Multiplayer and car-detail pages, composed with ``common_pages`` via ``PagePack``.

Mode-specific pages (`hub`, `lobby`, `series`, `garage`, `detail`) live here while shared
race/settlement/overlay pages live in ``common_pages.py``. ``multiplayer_pages(...)``
preserves the existing tuple return contract by merging ``common`` and ``multiplayer`` packs.
"""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
import re

from ..button_frames import play_pulse
from ..daily_event_screen import (confirm_full_detail_meter, image_folder, match as art, template_peak,
                                  ticket_cost, tickets, verified_start_rows)
from ..mp_classic_screen import detail_fuel_rows, read_mp_detail_status, read_mp_lobby_status, selected_league
from ..mp_detail_match import detail_identity, position_title
from ..mp_event_pool import Event
from ..mp_event_screen import SERIES, locate_entry, read_event_lobby
from ..mp_hub import card_unavailable, read_hub
from ..mp_stats import parse_top_bar_currencies
from ..popup_recognition import classify_common_popup
from ..screen_evidence import compact, only
from ..screen_risk import PRICE_OR_CONFIRMATION, SPEND
from ..viewport import layout_of_frame
from .closeup import add_rows
from .common_pages import (
    CONTINUE_AREA,
    RIGHT_BOTTOM,
    _back,
    _home,
    _home_tab_controls,
    _icon,
    _pass_unlock_identity,
    _popup,
    _result,
    _rows_of,
    _storage,
    _tabs,
    _wallet,
    build_common_page_pack,
    conflict,
    connection_error,
    dynamic_reward,
    home,
    league_change,
    loading,
    matching,
    menu,
    notice,
    offer,
    pause,
    promotion,
    purchase,
    race,
    receipt,
    reveal,
    rewards,
    server_error,
    solo_result,
    standings,
)
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk
from .page_pack import PagePack, merge_page_specs

CLASSIC = "经典系列赛"
_CLOCK = re.compile(r"(?:\d{1,2}天\d{1,2}小时|\d{1,2}小时\d{1,2}分(?:钟)?)")
_CLOSED = re.compile("赛事结束|已结束|未开放|不可用|尚未开始|即将开始|敬请期待|领取|解锁|奖励已就绪")
_CAPTIONS = "最大速度", "加速", "操控性", "氮气"
_FIGURE = re.compile(r"\D?(\d{2,3}\.\d{1,2})")
_START_AREA = (972, 608, 1240, 693)

# Baseline self-motion regions on car detail pages; Gateway's DetailMotionGuard also discovers 3-frame self-motion.
_CAR_GLOW = (
    *(((*area,), "left", "top") for area in (
        (228, 0, 316, 60), (366, 0, 388, 20), (380, 0, 500, 60), (604, 0, 624, 20),
        (60, 78, 170, 204), (170, 120, 435, 162), (175, 163, 360, 194))),
    ((995, 0, 1235, 60), "right", "top"),
    ((20, 300, 60, 340), "left", "center"),
    ((340, 600, 440, 680), "left", "bottom"),
    ((680, 100, 740, 160), "right", "top"),
    ((1156, 100, 1220, 160), "right", "top"),
    ((470, 608, 712, 633), "center", "bottom"),
    ((968, 600, 1255, 720), "right", "bottom"),
)


def _rotating_card(obs: Observation, event: Event):
    """The title of an open rotating series, 'closed' on positive evidence, or None when neither is certain."""
    rows = list(obs.rows)
    entry = locate_entry(rows, event, frame=obs.frame)
    if entry:
        return Control(event.value, entry.point, (160, 40))
    seen = read_hub(rows, frame=obs.frame)
    gone = seen and (event not in seen.centers or card_unavailable(rows, seen.centers[event], frame=obs.frame))
    return "closed" if gone else None


def hub(obs: Observation):
    """Multiplayer hub showing Classic World Series and weekly rotating cards."""
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas
    if obs.once(_tabs) < 3:
        return None
    words = obs.evidence
    series_word = only(w for w in words.region(area((60, 380, 1240, 500), "stretch", v_anchor="center"), .90)
                       if w.text == "世界系列赛")
    if not series_word:
        return None
    column = [w for w in words.words if abs(w.x - series_word.x) <= 60 and w.y < series_word.y]
    title = only(w for w in column if 19 <= series_word.y - w.y <= 55 and w.score >= .90)
    clock = only(w for w in column if _CLOCK.fullmatch(w.text) and series_word.y - w.y >= 300)
    if not title or title.text.isdigit():
        return None
    closed = any(_CLOSED.search(w.text) for w in words.words
                 if abs(w.x - series_word.x) <= 120 and series_word.y - 390 <= w.y <= series_word.y + 110)
    cards = {CLASSIC: "closed" if closed else Control(CLASSIC, title.point, (160, 40)) if clock else None}
    cards.update({event.value: _rotating_card(obs, event) for event in Event})
    shut = tuple(name for name, card in cards.items() if card == "closed")
    controls = {
        **_home_tab_controls(obs, exclude=("多人",)),
        **{name: card for name, card in cards.items() if isinstance(card, Control)},
    }
    return PageRead((title.text, title.point[0] // 12, closed), dict(obs.once(_wallet), closed=shut), controls)


def lobby(obs: Observation, root: Path | None = None):
    seen = read_mp_lobby_status(obs.rows, frame=obs.frame, bundle_root=root)
    if not seen.on_intro_screen or "TOUCHDRIVE" in obs.text:
        return None
    start = obs.button({"开始"}, (972, 608, 1190, 693), **RIGHT_BOTTOM)
    league = seen.league.label if seen.league else None
    facts = dict(obs.once(_wallet), series=CLASSIC, league=league, rating=seen.rating,
                 milestone=seen.milestone_score, rank=seen.rank_position)
    return PageRead((league, seen.rating, seen.milestone_score), facts,
                    {**_back(obs),
                     **({"选车": Control("开始", start.point, start.size, navigates=True)} if start else {})})


def series(obs: Observation, root: Path | None = None):
    """The introduction of a rotating series. Its car list is opened by the session that also reads it."""
    for event in Event:
        seen = read_event_lobby(obs.rows, obs.frame, event) if SERIES[event] in obs.text else None
        if seen:
            facts = dict(obs.once(_wallet), series=event.value, title=seen.title, league=seen.label,
                         raw_league=seen.league, unranked=seen.unranked, rating=seen.rating,
                         milestone=seen.milestone_score, rank=seen.rank_position)
            return PageRead((event.value, seen.title, seen.label, seen.rating, seen.milestone_score),
                            facts, {**_back(obs), **_home(obs, root)})
    return None


def garage(obs: Observation, root: Path | None = None):
    if obs.frame is None:
        return None
    from .car_picker.trial_vision import is_trial_garage_frame

    is_trial, active_tier = is_trial_garage_frame(obs.frame, obs.evidence)
    if is_trial:
        return PageRead(("trial", active_tier), dict(obs.once(_wallet), league=active_tier, trial_garage=True),
                        {**_back(obs), **_home(obs, root)})
    league = selected_league(obs.frame)
    if league is None:
        return None
    return PageRead((league.label,), dict(obs.once(_wallet), league=league.label),
                    {**_back(obs), **_home(obs, root)})


def _local_detail_rows(frame, read_part, area, anchor: str, v_anchor: str) -> list[dict]:
    """Read one critical decision ROI directly via MAA local crop without erasing any full-frame row."""
    if not read_part or frame is None or not hasattr(frame, "shape"):
        return []
    h, w = frame.shape[:2]
    l, t, r, b = layout_of_frame(frame).bounds_ltrb_to_canvas(area, anchor, v_anchor=v_anchor)
    cl, ct, cr, cb = max(0, round(l)), max(0, round(t)), min(w, round(r)), min(h, round(b))
    if cr - cl < 8 or cb - ct < 8:
        return []
    found = list(read_part(frame, (cl, ct, cr - cl, cb - ct)) or ())
    return found if assess_risk(found, frame).level is Risk.CLEAR else []


def _score(obs: Observation, read_part=None):
    """The performance score, also when OCR split it at the thousands separator. Never a part of it."""
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((840, 108, 1050, 175), "right", v_anchor="top")
    pieces = [w for w in obs.evidence.region(area, .65) if any(c.isdigit() for c in w.text)]
    whole = detail_identity(obs.rows, frame=obs.frame)[1]
    if whole and not (whole < 1000 and len(pieces) > 1):
        return whole
    if read_part and (local := _local_detail_rows(obs.frame, read_part, (840, 112, 1050, 168), "right", "top")):
        if local_whole := detail_identity(local, frame=obs.frame)[1]:
            return local_whole
    line_area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((938, 128, 1040, 153), "right", v_anchor="top")
    text = "".join(w.text for w in sorted(obs.evidence.region(line_area, .80), key=lambda w: w.x))
    return int(text.replace(",", "").replace(".", "")) if re.fullmatch(r"\d[,.]\d{3}", text) else None


def _figures(obs: Observation) -> tuple[str, ...] | None:
    """The four performance values beside their captions, or printed title + score when no stats panel exists."""
    scale, found = layout_of_frame(obs.frame).canvas_height / 720, []
    words = [w for w in obs.evidence.words if w.score >= .80]
    if not any(w.text in _CAPTIONS for w in words):
        name = position_title(obs.rows)
        return (name,) if len(name) >= 4 and _score(obs) else None
    for caption in _CAPTIONS:
        name = only(w for w in words if w.text == caption)
        value = name and only(m[1] for w in words if 0 < w.x - name.x < 300 * scale and abs(w.y - name.y) < 20 * scale
                              and (m := _FIGURE.fullmatch(w.text)))
        if not value:
            return None
        found.append(value)
    return tuple(found)


def _normalize_zero_start_rows(layout, rows, zero_box: tuple[int, int, int, int]):
    """Normalize split or merged '开始' + '[ticket] 0' rows only inside a template-verified start_zero badge."""
    bx0, by0, bx1, by1 = layout.bounds_ltrb_to_canvas((1020, 606, 1215, 690), "right", v_anchor="bottom")
    zx, zy, zw, zh = zero_box
    clean: list[dict] = []
    saw_start = False
    for word in rows:
        box = word.get("box") or ()
        if len(box) != 4:
            clean.append(word)
            continue
        cx, cy = box[0] + box[2] / 2.0, box[1] + box[3] / 2.0
        text = compact(str(word.get("text", "")))
        if bx0 < cx < bx1 and by0 < cy < by1 and text:
            if (re.search(r"[1-9]", text) or PRICE_OR_CONFIRMATION.search(text.upper())
                    or SPEND.search(text.upper())):
                return None
            if re.fullmatch(r"开始[今令又A小]?0?", text) and word.get("confidence", 0) >= .60:
                saw_start = True
                clean.append(dict(word, text="开始"))
                continue
            if re.fullmatch(r"[今令又A小]?0", text) and (zx - 10 <= cx <= zx + zw + 10 and zy - 10 <= cy <= zy + zh + 10):
                continue
            if re.search(r"\d", text):
                return None
        clean.append(word)
    return tuple(clean) if saw_start else None


def _start(obs: Observation, images: Path | None):
    """The printed Start, the tickets it takes, and the rows without their verified ticket number."""
    layout = layout_of_frame(obs.frame)
    price, rows = ticket_cost(obs.frame, images / "daily_events", True) if images else None, obs.rows
    if price:
        rows = verified_start_rows(layout, obs.rows, price) or obs.rows
    elif images and obs.frame is not None:
        tall = layout.canvas_height > 730
        z_area = layout.bounds_ltrb_to_canvas(
            (1060, 595, 1225, 700) if tall else (1080, 606, 1210, 692), "right", v_anchor="bottom"
        )
        peak = template_peak(obs.frame, images / "daily_loot", "start_zero", z_area)
        if peak is not None and peak.score >= (.88 if tall else .92):
            rows = _normalize_zero_start_rows(layout, obs.rows, peak.box) or verified_start_rows(layout, obs.rows, 0) or obs.rows
    clean_obs = obs if rows is obs.rows else replace(obs, rows=tuple(rows))
    plain = clean_obs.button({"开始", "开始比赛", "PLAY"}, _START_AREA, **RIGHT_BOTTOM)
    printed = {f"开始{mark}{number}" for mark in ("", *"今令又A") for number in ("", price or "")}
    return plain or clean_obs.button(printed, _START_AREA, threshold=.65, **RIGHT_BOTTOM), price, rows


def _pulsing(frame, start: Control | None) -> bool:
    if start is None or play_pulse(frame, start.point):
        return start is not None
    x, y = start.point
    b, g, r = (frame[y - 15:y + 15, x - 54:x + 54, i].astype(float) for i in range(3))
    on_the_way = (b >= 26) & (b < 230) & (g >= 238) & (abs(r - 195 - (b - 18) * 60 / 237) <= 12)
    return bool(on_the_way.size and on_the_way.mean() >= .35)


def _detail_fuel_glyph_proof(frame, bx: int, by: int, bw: int, bh: int) -> bool:
    """Verify white numerator, non-red right-slanted `/`, white/yellow denominator, and lit can."""
    import cv2
    import numpy as np

    fh_img, fw_img = frame.shape[:2]
    patch = frame[max(0, by - 4):min(fh_img, by + bh + 4), max(0, bx - 4):min(fw_img, bx + bw + 4)]
    if patch.size == 0:
        return False
    bright = (patch.max(axis=2) >= 140).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(bright)
    comps = sorted((int(x), int(y), int(w), int(h)) for x, y, w, h, a in stats[1:] if h >= 10 and a >= 14)
    if len(comps) < 3:
        return False

    def _mean_bgr(comp: tuple[int, int, int, int]) -> tuple[float, float, float]:
        cx, cy, cw, ch = comp
        pix = patch[cy:cy + ch, cx:cx + cw][bright[cy:cy + ch, cx:cx + cw] > 0]
        return tuple(float(v) for v in pix.mean(axis=0))

    # 1) Left numerator must be bright white (never red empty-tank text).
    lb, lg, lr = _mean_bgr(comps[0])
    if not (lr >= 165 and lg >= 165 and lb >= 150):
        return False
    # 2) Right denominator must be bright yellow/gold or white (never red).
    rb, rg, rr = _mean_bgr(comps[-1])
    if not (rr >= 165 and rg >= 145):
        return False
    # 3) Inner slash must be white/yellow and right-slanted (top_x - bot_x >= 3.0px).
    has_slash = False
    for cx, cy, cw, ch in comps[1:-1]:
        sb, sg, sr = _mean_bgr((cx, cy, cw, ch))
        if not (sr >= 165 and sg >= 145):
            continue
        ys, xs = np.where(bright[cy:cy + ch, cx:cx + cw] > 0)
        tm, bm = ys < ch * 0.35, ys > ch * 0.65
        if tm.any() and bm.any() and float(xs[tm].mean() - xs[bm].mean()) >= 3.0:
            has_slash = True
            break
    if not has_slash:
        return False
    can = frame[max(0, by - 4):min(fh_img, by + bh + 4), max(0, bx - 44):max(0, bx - 4)]
    return bool(can.size and float(((can[:, :, 2] >= 170) & (can[:, :, 1] >= 150) & (can[:, :, 0] <= 90)).mean()) >= 0.15)


def _detail_italic_fuel_rows(obs: Observation, seen, start: Control | None, read_part) -> list:
    """Verify an italic-slash fuel fraction (e.g. ``7/7`` OCR'd as ``717``) via pixel slant + local crop."""
    from ..mp_classic_screen import FUEL_READ_ROI, _fuel_box
    from ..screen_risk import PRICE_OR_CONFIRMATION, risk_words
    from .car_picker.card_reader import _parse_fuel_detail

    btn = (seen.play_button_text or "").strip().upper()
    if (read_part is None or obs.frame is None or seen.blocked_reason or seen.fuel_cur is not None
            or seen.touchdrive_on is None or not (seen.play_button_lit or _pulsing(obs.frame, start))
            or btn not in ("开始", "开始比赛", "PLAY")
            or risk_words(obs.rows) or PRICE_OR_CONFIRMATION.search(obs.text)):
        return []
    frame = obs.frame
    layout = layout_of_frame(frame)
    fx, fy, fw, fh = _fuel_box(layout)
    hits = [w for w in obs.evidence.region((fx, fy, fx + fw + 1, fy + fh + 1), 0.0) if re.search(r"\d", w.text)]
    if len(hits) != 1 or hits[0].score < 0.85:
        return []
    word = hits[0]
    pair, inferred = _parse_fuel_detail(word.text)
    if pair is None or not inferred or pair[0] <= 0:
        return []
    bx = max(0, round(word.x - word.width / 2))
    by = max(0, round(word.y - word.height / 2))
    bw, bh = round(word.width), round(word.height)
    if not _detail_fuel_glyph_proof(frame, bx, by, bw, bh):
        return []
    roi = layout.roi_xywh_to_canvas(FUEL_READ_ROI, "center", v_anchor="bottom")
    local = list(read_part(frame, roi) or ())
    if risk_words(local) or PRICE_OR_CONFIRMATION.search(" ".join(str(r.get("text", "")) for r in local)):
        return []
    loc_nums = [r for r in local if re.search(r"\d", compact(r.get("text")))]
    if len(loc_nums) != 1 or float(loc_nums[0].get("confidence", 0.0)) < 0.85:
        return []
    loc_pair, _ = _parse_fuel_detail(compact(loc_nums[0].get("text")))
    if loc_pair != pair:
        return []
    return [dict(text=f"{pair[0]}/{pair[1]}", confidence=1.0, box=[bx, by, bw, bh])]


def _fuel(obs: Observation, seen, start: Control | None, images: Path | None, read_part) -> list:
    if images and art(obs.frame, images / "daily_loot", "full6", layout_of_frame(obs.frame).bounds_ltrb_to_canvas(
            (500, 630, 595, 696), "center", v_anchor="bottom"), .993):
        box = layout_of_frame(obs.frame).roi_xywh_to_canvas((519, 647, 52, 33), "center", v_anchor="bottom")
        return [dict(text="6/6", confidence=1.0, box=list(box))]
    rows = detail_fuel_rows(obs.frame, obs.rows, partial(read_part, obs.frame), detail=seen,
                            pulse=_pulsing(obs.frame, start)) if read_part else []
    return rows or _detail_italic_fuel_rows(obs, seen, start, read_part)


def _tickets(obs: Observation, images: Path, read_line, read_part) -> int | None:
    where = obs.frame, obs.rows, images / "daily_events"
    line, part = (read and partial(read, obs.frame) for read in (read_line, read_part))
    left = tickets(*where, True, reread=part, read_line=line)
    return 10 if left is None and confirm_full_detail_meter(*where, line, previous=10) else left


def _is_duel_defense(obs: Observation) -> bool:
    text = obs.text
    return ("自动选车" in text or "会选择你性能分最高的五辆车" in text
            or ("资格赛" in text and "更换车辆" in text))


def detail(obs: Observation, *, root: Path | None = None, read_line=None, read_part=None):
    """Single-car detail page from which free multiplayer or ticketed daily races launch."""
    if obs.frame is None or "TOUCHDRIVE" not in obs.text or obs.once(_result).confirmed or _is_duel_defense(obs):
        return None
    images = image_folder(root) if root else None
    start, price, rows = _start(obs, images)
    if start is None and read_part and (more_start := _local_detail_rows(obs.frame, read_part, _START_AREA, "right", "bottom")):
        start, price, rows = _start(replace(obs, rows=tuple(add_rows(list(obs.rows), more_start))), images)
    seen = read_mp_detail_status(obs.frame, rows, require_verified_fuel=True)
    if seen.touchdrive_on is None and read_part and not seen.blocked_reason:
        if more_td := _local_detail_rows(obs.frame, read_part, (780, 606, 968, 700), "right", "bottom"):
            rows = tuple(add_rows(list(rows), more_td))
            seen = read_mp_detail_status(obs.frame, rows, require_verified_fuel=True)
    if seen.touchdrive_on is None:
        return None
    if seen.fuel_cur is None and not seen.blocked_reason and (more := _fuel(obs, seen, start, images, read_part)):
        seen = read_mp_detail_status(obs.frame, [*rows, *more], require_verified_fuel=True)
    score, figures = _score(obs, read_part), _figures(obs)
    usable = figures is not None and start is not None and not seen.blocked_reason and bool(seen.fuel_cur)
    playable = bool(usable and seen.playable)
    ticket_cnt = _tickets(obs, images, read_line, read_part) if price else None
    wallet = dict(obs.once(_wallet))
    if (read_part and usable and (wallet.get("blue_tokens") is None or wallet.get("coins") is None)
            and (more_wallet := _local_detail_rows(obs.frame, read_part, (636, 8, 998, 60), "right", "top"))):
        wallet = parse_top_bar_currencies(add_rows(list(obs.rows), more_wallet), frame=obs.frame)
    facts = dict(wallet, fuel=seen.fuel_cur, tank=seen.fuel_max, touchdrive=seen.touchdrive_on,
                 score=score, figures=figures, price=price, tickets=ticket_cnt, playable=playable,
                 blocked=seen.blocked_reason, pulse=bool(usable and not playable and _pulsing(obs.frame, start)))
    offered = playable and not price and start.label in ("开始", "开始比赛", "PLAY")
    return PageRead((seen.fuel_cur, seen.fuel_max, seen.touchdrive_on, score, figures, price), facts,
                    {**_back(obs), **({"发车": start} if offered else {})})


def build_car_detail_page_pack(root: Path | None = None, read_line=None, read_part=None) -> PagePack:
    """Shared car-detail launch screen used by both multiplayer and daily event modes."""
    car = partial(detail, root=root, read_line=read_line, read_part=read_part)
    return PagePack(
        "car_detail",
        (PageSpec("detail", car, covers=frozenset({"menu"}), lively=_CAR_GLOW),),
        "Single-car detail page with verified fuel, TouchDrive, and Start button",
    )


def build_multiplayer_page_pack(root: Path | None = None) -> PagePack:
    """Multiplayer hub, lobbies, and car-selection garage pages."""
    pages = (
        PageSpec("hub", hub, covers=frozenset({"home", "menu"}), rotating=True),
        PageSpec("garage", partial(garage, root=root), covers=frozenset({"menu"}), rotating=True),
        PageSpec("lobby", partial(lobby, root=root), covers=frozenset({"menu"}), rotating=True),
        PageSpec("series", partial(series, root=root), covers=frozenset({"lobby", "menu"}), rotating=True),
    )
    return PagePack("multiplayer", pages, "Multiplayer hub, lobbies, and car garage")


_CANONICAL_MP_ORDER: tuple[str, ...] = (
    "home", "hub", "garage", "menu", "matching", "loading", "race", "standings", "solo_result",
    "rewards", "offer", "league_change", "conflict", "connection_error", "server_error", "pause",
    "purchase", "notice", "detail", "receipt", "reveal", "lobby", "series", "promotion", "dynamic_reward",
)


def multiplayer_pages(root: Path | None = None, read_line=None, read_part=None) -> tuple[PageSpec, ...]:
    """Assemble the complete page tuple while preserving exact PageCatalog evaluation order."""
    merged = {spec.name: spec for spec in merge_page_specs((
        build_common_page_pack(root=root, read_line=read_line),
        build_car_detail_page_pack(root=root, read_line=read_line, read_part=read_part),
        build_multiplayer_page_pack(root=root),
    ))}
    ordered = [merged.pop(name) for name in _CANONICAL_MP_ORDER if name in merged]
    return tuple(ordered + list(merged.values()))


__all__ = [
    "CLASSIC",
    "CONTINUE_AREA",
    "RIGHT_BOTTOM",
    "_CAR_GLOW",
    "_back",
    "_home",
    "_home_tab_controls",
    "_icon",
    "_pass_unlock_identity",
    "_popup",
    "_result",
    "_rows_of",
    "_storage",
    "_tabs",
    "_wallet",
    "build_car_detail_page_pack",
    "build_common_page_pack",
    "build_multiplayer_page_pack",
    "classify_common_popup",
    "conflict",
    "connection_error",
    "detail",
    "dynamic_reward",
    "garage",
    "home",
    "hub",
    "league_change",
    "loading",
    "lobby",
    "matching",
    "menu",
    "multiplayer_pages",
    "notice",
    "offer",
    "pause",
    "promotion",
    "purchase",
    "race",
    "receipt",
    "reveal",
    "rewards",
    "series",
    "server_error",
    "solo_result",
    "standings",
]
