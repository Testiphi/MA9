"""Pages of the multiplayer series, from the hub to the settled result.

Each reader proves one page and lists its controls. Where a page prints words
that also belong to a shop, its reader may explain the single rows it can prove,
such as the title of an earned token card. Every other word stays a warning.
"""
from __future__ import annotations

from dataclasses import replace
from functools import partial
from pathlib import Path
import re

from ..button_frames import play_pulse
from ..daily_event_screen import (confirm_full_detail_meter, image_folder, match as art, ticket_cost, tickets,
                                  verified_start_rows)
from ..device_port import StoragePaths
from ..gauntlet_guard import Sample
from ..mp_classic_screen import detail_fuel_rows, read_mp_detail_status, read_mp_lobby_status, selected_league
from ..mp_detail_match import detail_identity, position_title
from ..mp_event_pool import Event
from ..mp_event_rewards import _receipt_marks, _trade_strip, promotion_card, trade_with_currencies
from ..mp_event_screen import SERIES, locate_entry, read_event_lobby
from ..mp_hub import card_unavailable, home_neighbor_count, read_hub
from ..mp_interruptions import QUEUE_EMPTY, _explicit_control, _match_error_x, _rejection_code, empty_queue_notice
from ..mp_result_screen import ResultObservation
from ..mp_stats import parse_top_bar_currencies
from ..popup_model import CommonPopupKind as Kind, PopupActionKind as Action
from ..popup_recognition import classify_common_popup
from ..popup_vision import club_milestone_token_rows, find_modal_pink_close_x, is_modal_top_bar_dimmed, white_crosses
from ..screen_evidence import back_arrow, center, compact, only
from ..screen_risk import PRICE_OR_CONFIRMATION
from ..td_hud_reader import is_race_hud_alive
from ..track_recognizer import detect_mp_match_phase, mp_navigation_blocked
from ..viewport import layout_of_frame, to_canvas_rgb
from .closeup import add_rows
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk

CONTINUE_AREA = (930, 600, 1264, 704)
RIGHT_BOTTOM = dict(anchor="right", v_anchor="bottom")
CLASSIC = "经典系列赛"
_CLOCK = re.compile(r"(?:\d{1,2}天\d{1,2}小时|\d{1,2}小时\d{1,2}分(?:钟)?)")
_CLOSED = re.compile("赛事结束|已结束|未开放|不可用|尚未开始|即将开始|敬请期待|领取|解锁|奖励已就绪")
_ELSEWHERE = re.compile("异地登录|其他设备|另一台设备|并行存取|顶号|LOGGEDINELSEWHERE")
_SHOP = re.compile("购买|充值|广告|礼包|门票|蓝币|代币|点券|支付|消耗")


# ---- Readings shared by several pages of one frame. ------------------------------------------

def _popup(obs: Observation):
    return classify_common_popup(obs.rows, frame=obs.frame, allow_settlement=True, inspect_loading_overlay=True)


def _hud(obs: Observation) -> bool:
    return obs.frame is not None and is_race_hud_alive(obs.frame, bgr=True).alive


def _result(obs: Observation) -> ResultObservation:
    return ResultObservation.read(obs.rows, frame=obs.frame)


def _tabs(obs: Observation) -> int:
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((0, 610, 1280, 720), "stretch", v_anchor="bottom")
    return home_neighbor_count({w.text for w in obs.evidence.region(area, .8)})


def _wallet(obs: Observation) -> dict:
    return parse_top_bar_currencies(obs.rows, frame=obs.frame)


def _icon(label: str, point, size=(44, 44)) -> Control:
    """A control without text. Its label states what the pixels were verified to be."""
    return Control(label, (round(point[0]), round(point[1])), size)


def _back(obs: Observation) -> dict[str, Control]:
    if obs.frame is None or not back_arrow(obs.frame):
        return {}
    point = layout_of_frame(obs.frame).point_to_canvas((40, 30), "left", v_anchor="top")
    return {"返回": _icon("返回", point, (50, 40))}


def _labelled(obs: Observation, point, reach=60):
    """The printed label under a popup target. A target without one is not a control."""
    if not point:
        return None
    near = only(w for w in obs.evidence.region((0, 0, 10 ** 5, 10 ** 5), .80)
                if abs(w.x - point[0]) <= reach and abs(w.y - point[1]) <= 22)
    return Control(near.text, near.point, (round(near.width) + 24, round(near.height) + 16)) if near else None


# ---- Before the race. ------------------------------------------------------------------------

def home(obs: Observation):
    tab = obs.word({"多人", "多人游戏", "MULTIPLAYER"}, (660, 605, 908, 720), anchor="center", v_anchor="bottom")
    if not tab or obs.once(_tabs) < 3:
        return None
    # A half-read hub also shows the tabs. Selecting the tab again would restart its animation.
    cards = "系列赛" in obs.text
    controls = {} if cards else {"多人": Control(tab.text, tab.point, (90, 50))}
    return PageRead(("cards",) if cards else (), obs.once(_wallet), controls)


def _rotating_card(obs: Observation, event: Event):
    """The title of an open rotating series, "closed" on positive evidence, or None when neither is certain."""
    rows = list(obs.rows)
    entry = locate_entry(rows, event, frame=obs.frame)
    if entry:
        return Control(event.value, entry.point, (160, 40))
    seen = read_hub(rows, frame=obs.frame)
    # The number of columns says which series exist this week. An ended one keeps its column.
    gone = seen and (event not in seen.centers or card_unavailable(rows, seen.centers[event], frame=obs.frame))
    return "closed" if gone else None


def hub(obs: Observation):
    """The classic card is the one titled World Series. Its neighbours change every week.

    ``closed`` names the series that certainly cannot be entered. A series that is neither closed nor
    among the controls was not legible on this frame.
    """
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas
    if obs.once(_tabs) < 3:
        return None
    words = obs.evidence
    series = only(w for w in words.region(area((60, 380, 1240, 500), "stretch", v_anchor="center"), .90)
                  if w.text == "世界系列赛")
    if not series:
        return None
    column = [w for w in words.words if abs(w.x - series.x) <= 60 and w.y < series.y]
    title = only(w for w in column if 19 <= series.y - w.y <= 55 and w.score >= .90)
    clock = only(w for w in column if _CLOCK.fullmatch(w.text) and series.y - w.y >= 300)
    if not title or title.text.isdigit():
        return None
    closed = any(_CLOSED.search(w.text) for w in words.words
                 if abs(w.x - series.x) <= 120 and series.y - 390 <= w.y <= series.y + 110)
    cards = {CLASSIC: "closed" if closed else Control(CLASSIC, title.point, (160, 40)) if clock else None}
    cards.update({event.value: _rotating_card(obs, event) for event in Event})
    shut = tuple(name for name, card in cards.items() if card == "closed")
    # The neighbours stay out of the identity. Their artwork moves, and only their own job reads them.
    return PageRead((title.text, title.point[0] // 12, closed), dict(obs.once(_wallet), closed=shut),
                    {name: card for name, card in cards.items() if isinstance(card, Control)})


def lobby(obs: Observation, root: Path | None = None):
    seen = read_mp_lobby_status(obs.rows, frame=obs.frame, bundle_root=root)
    if not seen.on_intro_screen or "TOUCHDRIVE" in obs.text:
        return None
    start = obs.button({"开始"}, (972, 608, 1190, 693), **RIGHT_BOTTOM)
    league = seen.league.label if seen.league else None
    facts = dict(obs.once(_wallet), series=CLASSIC, league=league, rating=seen.rating,
                 milestone=seen.milestone_score, rank=seen.rank_position)
    return PageRead((league, seen.rating, seen.milestone_score), facts,
                    {**_back(obs), **({"选车": Control("开始", start.point, start.size, navigates=True)} if start else {})})


def series(obs: Observation):
    """The introduction of a rotating series. Its car list is opened by the session that also reads it."""
    for event in Event:
        seen = read_event_lobby(obs.rows, obs.frame, event) if SERIES[event] in obs.text else None
        if seen:
            facts = dict(obs.once(_wallet), series=event.value, title=seen.title, league=seen.label,
                         rating=seen.rating, milestone=seen.milestone_score, rank=seen.rank_position)
            return PageRead((event.value, seen.title, seen.label, seen.rating, seen.milestone_score), facts, _back(obs))
    return None


def garage(obs: Observation):
    league = selected_league(obs.frame) if obs.frame is not None else None
    if league is None:
        return None
    return PageRead((league.label,), dict(obs.once(_wallet), league=league.label), _back(obs))


def _score(obs: Observation, read_part=None):
    """The performance score, also when OCR split it at the thousands separator. Never a part of it."""
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((840, 108, 1050, 175), "right", v_anchor="top")
    pieces = [w for w in obs.evidence.region(area, .65) if any(c.isdigit() for c in w.text)]
    whole = detail_identity(obs.rows, frame=obs.frame)[1]
    if whole and not (whole < 1000 and len(pieces) > 1):
        return whole
    if read_part and (local := _local_detail_rows(obs.frame, read_part, (840, 112, 1050, 168), "right", "top")):
        local_whole = detail_identity(local, frame=obs.frame)[1]
        if local_whole:
            return local_whole
    line_area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((938, 128, 1040, 153), "right", v_anchor="top")
    text = "".join(w.text for w in sorted(obs.evidence.region(line_area, .80), key=lambda w: w.x))
    return int(text.replace(",", "").replace(".", "")) if re.fullmatch(r"\d[,.]\d{3}", text) else None


_CAPTIONS = "最大速度", "加速", "操控性", "氮气"
_FIGURE = re.compile(r"\D?(\d{2,3}\.\d{1,2})")   # A small arrow in front of it is sometimes read as a letter.


def _figures(obs: Observation) -> tuple[str, ...] | None:
    """The four performance values beside their captions. Together they tell any two cars apart.

    A page without a single caption has no such panel. There the printed name stands in, next to a legible score.
    """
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


_START_AREA = (972, 608, 1240, 693)


def _start(obs: Observation, images: Path | None):
    """The printed Start, the tickets it takes, and the rows without their number.

    That number is a price, so it is measured on the pixels as well, and both have to agree. Otherwise it stays in
    the rows, where every number on this button blocks it. A start for nothing may still print the mark of a ticket.
    """
    price, rows = ticket_cost(obs.frame, images / "daily_events", True) if images else None, obs.rows
    if price:
        rows = verified_start_rows(layout_of_frame(obs.frame), obs.rows, price) or obs.rows
    plain = obs.button({"开始", "开始比赛", "PLAY"}, _START_AREA, **RIGHT_BOTTOM)
    printed = {f"开始{mark}{number}" for mark in ("", *"今令又A") for number in ("", price or "")}
    return plain or obs.button(printed, _START_AREA, threshold=.65, **RIGHT_BOTTOM), price, rows


def _pulsing(frame, start: Control | None) -> bool:
    """The light of a usable Start runs from lime to white and back. The kernel knows its pale end, not the way there."""
    if start is None or play_pulse(frame, start.point):
        return start is not None
    x, y = start.point
    b, g, r = (frame[y - 15:y + 15, x - 54:x + 54, i].astype(float) for i in range(3))
    on_the_way = (b >= 30) & (b < 225) & (g >= 240) & (abs(r - 195 - (b - 18) * 60 / 237) <= 10)
    return bool(on_the_way.size and on_the_way.mean() >= .65)


def _fuel(obs: Observation, seen, start: Control | None, images: Path | None, read_part) -> list:
    """What the kernel accepts instead of a number that the reading of the whole frame missed. Never of a doubtful one."""
    if images and art(obs.frame, images / "daily_loot", "full6", layout_of_frame(obs.frame).bounds_ltrb_to_canvas(
            (500, 630, 595, 696), "center", v_anchor="bottom"), .993):
        box = layout_of_frame(obs.frame).roi_xywh_to_canvas((519, 647, 52, 33), "center", v_anchor="bottom")
        return [dict(text="6/6", confidence=1.0, box=list(box))]
    return detail_fuel_rows(obs.frame, obs.rows, partial(read_part, obs.frame), detail=seen,
                            pulse=_pulsing(obs.frame, start)) if read_part else []


def _tickets(obs: Observation, images: Path, read_line, read_part) -> int | None:
    """The meter beside the score, with every fallback of the sessions that pay from it."""
    where = obs.frame, obs.rows, images / "daily_events"
    line, part = (read and partial(read, obs.frame) for read in (read_line, read_part))
    left = tickets(*where, True, reread=part, read_line=line)
    return 10 if left is None and confirm_full_detail_meter(*where, line, previous=10) else left


def _is_duel_defense(obs: Observation) -> bool:
    """Duel qualifier defense screen also renders TouchDrive + Start, but is not a single-car detail page."""
    text = obs.text
    return ("自动选车" in text or "会选择你性能分最高的五辆车" in text
            or ("资格赛" in text and "更换车辆" in text))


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


def detail(obs: Observation, *, root: Path | None = None, read_line=None, read_part=None):
    """The page of one car, from which a race starts. ``playable`` needs a lit button, known fuel and a car that can
    be told from others. ``pulse`` is the pale moment of such a button, in which nothing is certain yet."""
    if obs.frame is None or "TOUCHDRIVE" not in obs.text or obs.once(_result).confirmed or _is_duel_defense(obs):
        return None
    images = image_folder(root) if root else None
    start, price, rows = _start(obs, images)
    if start is None and read_part and (more_start := _local_detail_rows(obs.frame, read_part, _START_AREA, "right", "bottom")):
        merged_obs = replace(obs, rows=tuple(add_rows(list(obs.rows), more_start)))
        start, price, rows = _start(merged_obs, images)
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
    tickets = _tickets(obs, images, read_line, read_part) if price else None
    wallet = dict(obs.once(_wallet))
    if (read_part and usable and (wallet.get("blue_tokens") is None or wallet.get("coins") is None)
            and (more_wallet := _local_detail_rows(obs.frame, read_part, (636, 8, 998, 60), "right", "top"))):
        wallet = parse_top_bar_currencies(add_rows(list(obs.rows), more_wallet), frame=obs.frame)
    facts = dict(wallet, fuel=seen.fuel_cur, tank=seen.fuel_max, touchdrive=seen.touchdrive_on,
                 score=score, figures=figures, price=price, tickets=tickets, playable=playable, blocked=seen.blocked_reason,
                 pulse=bool(usable and not playable and _pulsing(obs.frame, start)))
    # Only a start for nothing has a name here. An activity that pays with tickets points at its button itself.
    offered = playable and not price and start.label in ("开始", "开始比赛", "PLAY")
    return PageRead((seen.fuel_cur, seen.fuel_max, seen.touchdrive_on, score, figures, price), facts,
                    {**_back(obs), **({"发车": start} if offered else {})})


def menu(obs: Observation):
    """Any other page with the game's own back arrow. Going back is all it offers."""
    controls = _back(obs)
    if not controls:
        return None
    # Shops and event lists print such words all the time. Next to a question or a price they stay a warning.
    plain = () if PRICE_OR_CONFIRMATION.search(obs.text) else tuple(
        r for r in obs.rows if _SHOP.search(text := compact(r.get("text"))) and not re.search("[¥￥$€£]", text))
    return PageRead(("menu",), {}, controls, plain)


# ---- From the start to the finish. -----------------------------------------------------------

def _phase(obs: Observation) -> str:
    return "unknown" if obs.frame is None else detect_mp_match_phase(obs.rows, frame=obs.frame)


_MATCHMAKING = re.compile("寻找对手|正在匹配|其他玩家和地点|载入比赛|WAITINGFOROTHERPLAYERS|LOADINGRACE")


def matching(obs: Observation):
    """Something is loading, so nothing is pressed. Only words about opponents also say that a start was taken."""
    phase = obs.once(_phase)
    if obs.once(_hud) or phase == "track_banner_ready":
        return None
    named = phase in ("searching_players", "waiting_players") or bool(_MATCHMAKING.search(obs.text.upper()))
    if not named and phase == "unknown" and not mp_navigation_blocked(obs.frame, obs.rows):
        return None
    return PageRead((named,), dict(matchmaking=named))


def loading(obs: Observation):
    return PageRead() if not obs.once(_hud) and obs.once(_phase) == "track_banner_ready" else None


def race(obs: Observation):
    return PageRead() if obs.once(_hud) else None


# ---- After the finish. -----------------------------------------------------------------------

def _continue(obs: Observation, *labels):
    return obs.button(set(labels or ("继续",)), CONTINUE_AREA, threshold=.89, **RIGHT_BOTTOM)


_RATING = re.compile(r"(?:你的排名)?评级分[:：]\d,?\d{3}(\D?\d{1,2})?")
_LOSS = re.compile(r"\d?[¥￥]\d{1,2}")


def _rating_loss(obs: Observation) -> tuple:
    """The rating change printed right after the rating. The red arrow of a loss often reads as a yen sign."""
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas
    l, t, r, b = area((30, 545, 425, 605), "left", v_anchor="bottom")
    line = [(row, compact(row.get("text")), row["box"]) for row in obs.rows if len(row.get("box") or ()) == 4]
    line = [(row, text, box) for row, text, box in line
            if l <= box[0] and box[0] + box[2] <= r and t <= box[1] + box[3] / 2 <= b]
    rating = only(item for item in line if _RATING.fullmatch(item[1]))
    if not rating:
        return ()
    if re.search("[¥￥]", rating[1]):
        return (rating[0],)
    end, middle = rating[2][0] + rating[2][2], rating[2][1] + rating[2][3] / 2
    return tuple(row for row, text, box in line if _LOSS.fullmatch(text) and -12 <= box[0] - end <= 40
                 and abs(box[1] + box[3] / 2 - middle) <= 12)


def standings(obs: Observation):
    seen = obs.once(_result)
    if not seen.standings or seen.rewards or obs.once(_hud):
        return None
    button = _continue(obs)
    return PageRead((), seen.values, {"继续": button} if button else {}, explained=_rating_loss(obs))


def solo_result(obs: Observation):
    """The result of a daily race. It has no table of opponents."""
    if "比赛结果" not in obs.text or "用时" not in obs.text or obs.once(_result).standings or obs.once(_hud):
        return None
    button = _continue(obs)
    return PageRead((), obs.once(_result).values, {"继续": button} if button else {})


def _milestone_token_preview(obs: Observation) -> tuple:
    """Explain the single right-side '蓝币' ribbon on the race rewards screen's next-milestone preview card."""
    if (obs.frame is None or PRICE_OR_CONFIRMATION.search(obs.text)
            or "系列赛" not in obs.text or "总计" not in obs.text):
        return ()
    from ..currency_guard import is_forbidden_purchase_visual
    from ..screen_risk import risk_words

    if set(risk_words(obs.rows)) != {"蓝币"} or is_forbidden_purchase_visual(obs.frame):
        return ()
    layout = layout_of_frame(obs.frame)
    scale = layout.canvas_height / 720.0
    words = obs.evidence.words
    area = layout.bounds_ltrb_to_canvas((1080, 230, 1230, 310), "right", v_anchor="center")
    ribbon = only(w for w in obs.evidence.region(area, .65) if w.text == "蓝币")
    if not ribbon:
        return ()
    adj_y, adj_x = round(16 * scale), round(60 * scale)
    if any(w is not ribbon and abs(w.y - ribbon.y) <= adj_y
           and abs(w.x - ribbon.x) < (w.width + ribbon.width) / 2 + adj_x for w in words):
        return ()
    amount = only(
        w for w in words
        if w.score >= .85 and re.fullmatch(r"[1-9]\d{0,3}", w.text)
        and -100 * scale <= w.x - ribbon.x <= 20 * scale
        and 155 * scale <= w.y - ribbon.y <= 230 * scale
    )
    if not amount:
        return ()
    y0, y1 = max(0, round(ribbon.y + 18 * scale)), min(obs.frame.shape[0], round(amount.y - 20 * scale))
    x0, x1 = max(0, round(amount.x - 65 * scale)), min(obs.frame.shape[1], round(amount.x + 65 * scale))
    if y1 - y0 < 30 or x1 - x0 < 40:
        return ()
    patch = obs.frame[y0:y1, x0:x1]
    b, r = patch[:, :, 0].astype(int), patch[:, :, 2].astype(int)
    if float((((b - r) > 35) & (b > 80)).mean()) < .65:
        return ()
    return _rows_of(obs, [ribbon])


def rewards(obs: Observation):
    seen = obs.once(_result)
    if not seen.rewards or not seen.confirmed or offer(obs) is not None:
        return None
    button = _continue(obs)
    return PageRead((seen.values.get("coins_earned"),), seen.values, {"继续": button} if button else {},
                    explained=_milestone_token_preview(obs))


def offer(obs: Observation):
    """An advert for the result just earned. Only the refusal is a control."""
    refuse = _continue(obs, "错失机会")
    if not refuse or not obs.once(_result).rewards:
        return None
    values = obs.once(_result).values
    return PageRead((values.get("coins_earned"),), values, {"错失机会": refuse})


_RECEIPT = re.compile("你获得了这些奖励|赛季完赛奖励|晋级宝箱|名人堂|恭喜")


def _token_titles(obs: Observation) -> tuple:
    """The title of an earned token card. The plain amount printed low on the same card proves it."""
    words = obs.evidence.words
    scale = layout_of_frame(obs.frame).canvas_height / 720.0
    adj_y, adj_x = round(16 * scale), round(60 * scale)
    y_max = round(260 * scale)
    proven = [t for t in words if t.text == "蓝币" and t.score >= .85
              and not any(w is not t and abs(w.y - t.y) <= adj_y
                          and abs(w.x - t.x) < (w.width + t.width) / 2 + adj_x for w in words)
              and only(w for w in words if w.score >= .85 and re.fullmatch(r"[1-9]\d{0,2}", w.text)
                       and -110 <= w.x - t.x <= 20 and 190 <= w.y - t.y <= y_max)]
    return _rows_of(obs, proven)


def _trade_captions(obs: Observation) -> tuple:
    """The caption over the passive trade value of an earned card, each proven by the existing card reader."""
    if obs.frame is None:
        return ()
    passive = _passive(obs)
    return _rows_of(obs, [
        w for w in obs.evidence.words
        if w.text == "交易价格:"
        and (_trade_strip(obs.frame, obs.evidence, w, min_x=48)
             or (passive and "表情符号" in obs.text
                 and _trade_strip(obs.frame, obs.evidence, w, min_x=48, kind="表情符号")))
    ])


def _rows_of(obs: Observation, words) -> tuple:
    places = {(w.text, w.x, w.y) for w in words}
    return tuple(r for r in obs.rows if (point := center(r.get("box"), max_width=10 ** 5, max_height=10 ** 5))
                 and (compact(r.get("text")), *point) in places)


_NOT_PASSIVE = re.compile("确认|确定|是否|取消|重试|领取|账号|解锁|再抽|兑换|售价|放弃|CONFIRM|CANCEL|PRICE")


def _coloured_button(frame) -> bool:
    """A yellow or green button under the cards. A row of earned cards has none, a shop does."""
    import cv2
    import numpy as np

    _, top = layout_of_frame(frame).point_to_canvas((640, 395), "center", v_anchor="center")
    mask = cv2.inRange(frame[round(top):], (0, 190, 135), (110, 255, 255))
    return bool(cv2.erode(mask, np.ones((17, 58), np.uint8)).any())


def _passive(obs: Observation) -> bool:
    """Nothing on this page asks for a decision, and it has no coloured button."""
    return obs.frame is not None and not _NOT_PASSIVE.search(obs.text.upper()) and not _coloured_button(obs.frame)


def _storage(root: Path) -> StoragePaths:
    """Resolve desktop (assets/resource) or Android (resource/) read-only bundle paths."""
    p = Path(root)
    return StoragePaths.android(p, p) if (p / "resource/image").is_dir() else StoragePaths.desktop(p)


def _mixed_cards(obs: Observation, root: Path | None, read_line):
    """A blueprint with a trade value beside earned gold and tokens, as the daily sessions already prove it.

    The row scrolls, so its first caption can stand at the very edge. The place, the artwork, the red T and every
    amount are checked by the existing reader. What it returns accounts for exactly these rows and for nothing else.
    """
    if root is None or not _passive(obs):
        return None
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas
    heading = obs.evidence.unique(area((620, 82, 660, 102), "center", v_anchor="top"), {"你获得了这些奖励"}, .90)
    greeting = obs.evidence.unique(area((598, 36, 662, 60), "center", v_anchor="top"), {"恭喜", "恭喜!"}, .80)
    storage = _storage(root)
    if not heading or not greeting or not _receipt_marks(obs.frame, storage):
        return None
    seen = trade_with_currencies(obs.frame, list(obs.rows), storage.image_root,
                                 read_line=read_line and partial(read_line, obs.frame))
    trade = seen and (seen.trade or seen.reference)
    if not trade:
        return None     # Without a trade value that is proven somehow, its words stay warnings.
    words = obs.evidence.words
    caption = only(w for w in words if w.text == "交易价格:")
    value = only(w for w in words if re.fullmatch(rf"[T£]?{re.escape(trade[2])}", w.text)
                 and abs(w.x - caption.x) <= 20 and 10 <= w.y - caption.y <= 40)
    if not value:
        return None
    rows = _rows_of(obs, [caption, value, *(w for w in words if w.text == "蓝币")])
    # An amount whose sign was read as a currency, and only then disproved, is never the last word before an input.
    return (trade[2], seen.currencies.coins, seen.currencies.tokens), rows, seen.trade is None


def receipt(obs: Observation, root: Path | None = None, read_line=None):
    """Something already earned. It has one button, and that button only acknowledges it."""
    if not _RECEIPT.search(obs.text) or obs.once(_result).confirmed or obs.once(_tabs) >= 3:
        return None
    button = _continue(obs, "继续", "领取", "下一步")
    if not button:
        return None
    each = *_token_titles(obs), *_trade_captions(obs)
    if "交易价格" in obs.text and "蓝币" in obs.text:
        # Either the whole row is read as one, or every single card proves its own words. Anything between the two
        # leaves all of them unexplained.
        if mixed := _mixed_cards(obs, root, read_line):
            amounts, rows, provisional = mixed
            return PageRead((button.label, *amounts), {}, {"继续": button}, rows, provisional)
        words = [r for r in obs.rows if re.search("交易价格|蓝币", compact(r.get("text")))]
        if not _passive(obs) or len(words) != len(each):
            each = ()
    return PageRead((button.label,), {}, {"继续": button}, each)


def promotion(obs: Observation, root: Path | None = None):
    """The free reward for reaching the next league of the trial series. The whole page has to be accounted for."""
    if "晋级奖励" not in obs.text or "晋级宝箱" in obs.text or obs.frame is None:
        return None
    images = _storage(root).image_root if root else None
    seen = promotion_card(Sample(obs.frame, list(obs.rows), None, None), images=images)
    if not seen:
        return None
    return PageRead((seen.league, seen.amount), dict(league=seen.league, blue_award=seen.amount),
                    {"领取": Control("领取", seen.target)},
                    tuple(r for r in obs.rows if compact(r.get("text")) == "蓝币"))  # Counted by promotion_card.


def _selected_dynamic_strip(frame, button_point):
    """Recover the card strip when one card is enlarged with its green ticked rim and neighbours are dimmed."""
    import cv2
    import numpy as np
    from ..mp_dynamic_reward import _selected
    from ..mp_reward_strip import Strip
    from ..viewport import action_layout, template_scales

    layout = action_layout(frame)
    if not layout:
        return None
    cy = round(layout.y_to_canvas(360, "center"))
    b, g, r = cv2.split(frame[:, :, :3])
    mask = ((b < 120) & (g > 170) & (r > 110)).astype(np.uint8)
    joined = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    rects = cv2.connectedComponentsWithStats(joined)[2][1:].tolist()
    width = frame.shape[1]
    for scale in template_scales(frame.shape[0]):
        edges = [rc for rc in rects if abs(rc[2] - 198 * scale) <= 12 and abs(rc[3] - 253 * scale) <= 14]
        if len(edges) != 1:
            continue
        left, _, w, _, _ = edges[0]
        sel_cx = round(left + w / 2)
        if _selected(frame, (sel_cx, cy + round(50 * scale)), button_point, scale) is not True:
            continue
        pitch = 230.4 * scale
        k0 = int((sel_cx - 81 * scale) // pitch)
        start = sel_cx - k0 * pitch
        if scale == 1.0 and abs(start - 130) <= 6:
            xs = tuple(130 + i * 230 for i in range(5) if 81 <= 130 + i * 230 <= width - 81)
        else:
            xs = []
            x = start
            while x <= width - 81 * scale:
                if x >= 81 * scale:
                    xs.append(round(x))
                x += pitch
            xs = tuple(xs)
        if not 3 <= len(xs) <= 6:
            continue
        idx = only(i for i, cx in enumerate(xs) if abs(cx - sel_cx) <= 10)
        if idx is None:
            continue
        return Strip(xs, cy, scale, width), idx
    return None


def dynamic_reward(obs: Observation, root: Path | None = None):
    """Milestone free pick-one reward page ('动态奖励 / 从这组奖励中选一个').

    Reuses ``mp_dynamic_reward`` pixel & OCR proofs: never acts when any spending word, extra price,
    unverified trade badge, or forbidden purchase visual is present. Unselected picks the first
    non-red-trade card (or highest verified trade amount if all visible cards are maxed); selected
    offers ``确认`` only when a unique green ticked border matches the lit green confirm button.
    """
    if (obs.frame is None or root is None
            or "动态奖励" not in obs.text or "从这组奖励" not in obs.text):
        return None
    from ..mp_dynamic_reward import CHOICE, _captions, _price_free, _selected, _static_labels, _trade_number
    from ..mp_reward_strip import measure_strip
    from ..screen_risk import SPEND, risk_words, spend_text

    rows = [r for r in obs.rows if compact(r.get("text"))]
    if risk_words(rows) or SPEND.search(spend_text(rows, frame=obs.frame)):
        return None
    det = obs.once(_popup)
    if (not det or det.reason != CHOICE or det.kind != Kind.SETTLEMENT_CONTINUE
            or det.action != Action.CHECK_AND_CONFIRM):
        return None
    storage = _storage(root)
    static = _static_labels(obs.frame, rows, storage=storage)
    if not static:
        return None
    ev, button = static
    if det.target != button.point or SPEND.search(ev.all_text):
        return None
    strip = measure_strip(obs.frame)
    selected: int | None = None
    if strip is not None:
        if obs.frame.shape[1] != strip.width or abs(obs.frame.shape[0] / 2 - strip.cy) > 1:
            return None
        first_sel = _selected(obs.frame, (strip.centers[0], strip.y(50)), button.point, strip.scale)
        if first_sel is not False:
            selected = only(
                i for i, cx in enumerate(strip.centers)
                if _selected(obs.frame, (cx, strip.y(50)), button.point, strip.scale) is True
            )
            if selected is None:
                return None
    else:
        found = _selected_dynamic_strip(obs.frame, button.point)
        if not found:
            return None
        strip, selected = found
    proof = _captions(obs.frame, ev, strip, storage, selected)
    if not proof:
        return None
    marks, tags = proof
    if not _price_free(ev, rows, tags | {button}, obs.frame):
        return None
    explained = _rows_of(obs, tags | {button})
    if selected is not None:
        return PageRead(
            ("confirm", selected),
            dict(selected=selected),
            {"确认": Control(button.text, button.point, (round(button.width) + 24, round(button.height) + 16))},
            explained,
        )
    free = [i for i, cx in enumerate(strip.centers) if cx not in marks]
    if free:
        pick = free[0]
    else:
        ranked = [(_trade_number(obs.frame, ev, cx, marks[cx], strip.scale) or 0, -i, i)
                  for i, cx in enumerate(strip.centers)]
        pick = max(ranked)[2]
    point = (strip.centers[pick], strip.y(50))
    return PageRead(
        ("pick", pick, point[0]),
        dict(selected=None, card=pick),
        {"选择": _icon("选择", point, (150, 200))},
        explained,
    )


def reveal(obs: Observation):
    """The animation before a receipt. It ends by itself."""
    return PageRead() if "点击任意位置跳过" in obs.text else None


def league_change(obs: Observation):
    if not re.search("你已降级|你已升级|你已晋级|恭喜晋级", obs.text):
        return None
    button = obs.button({"确定"}, (520, 490, 760, 565), anchor="center", v_anchor="center")
    return PageRead((), {}, {"确定": button} if button else {})


# ---- Overlays that can appear anywhere. ------------------------------------------------------

def conflict(obs: Observation):
    popup = obs.once(_popup)
    return PageRead() if (popup and popup.kind == Kind.CONCURRENT_LOGIN) or _ELSEWHERE.search(obs.text) else None


def connection_error(obs: Observation):
    popup = obs.once(_popup)
    if not popup or popup.kind != Kind.CONNECTION_ERROR or _ELSEWHERE.search(obs.text):
        return None
    point = _explicit_control(obs.frame, obs.rows, Kind.CONNECTION_ERROR)
    return PageRead((), {}, {"重试": _icon("重试", point, (140, 50))} if point else {})


def _refusal(obs: Observation):
    """Why the server turned a match down, or None when the text does not say so."""
    if obs.frame is None or not _match_error_x(obs.frame):
        return None
    popup = obs.once(_popup)
    if popup and popup.kind == Kind.SERVER_ERROR:
        return _rejection_code(popup)
    return QUEUE_EMPTY if empty_queue_notice(obs.frame, obs.rows, settled=True) else None


def server_error(obs: Observation):
    popup = obs.once(_popup)
    code = obs.once(_refusal)
    if not code and not (popup and popup.kind == Kind.SERVER_ERROR):
        return None
    point = _match_error_x(obs.frame) if obs.frame is not None else None
    # "This may take more time" uses the word for spending. The notice was recognized as a whole.
    wait = tuple(r for r in obs.rows if "花费" in compact(r.get("text")) and "时间" in compact(r.get("text")))
    return PageRead((code,), dict(code=code), {"X": _icon("X", point)} if point else {},
                    wait if code == QUEUE_EMPTY else ())


def pause(obs: Observation):
    popup = obs.once(_popup)
    if not popup or popup.kind != Kind.IN_RACE_PAUSE_MENU:
        return None
    point = _explicit_control(obs.frame, obs.rows, Kind.IN_RACE_PAUSE_MENU)
    return PageRead((), {}, {"继续比赛": _icon("继续比赛", point, (180, 50))} if point else {})


_PURCHASE = {Kind.FORBIDDEN_PURCHASE, Kind.REFILL_MODAL, Kind.SYNDICATE_HAZARD_FULL, Kind.YELLOW_PROMO_POPUP,
             Kind.STAR_UP_OR_UNLOCK_CAR}
# These verdicts mean "some word on the frame looked like money". They name no dialog, so the
# frame is judged by its own page and the input policy instead.
_ONLY_WORDS = {"unverified_spend", "reward_spend_overlay", "unverified_interruption",
               "forbidden_purchase_no_safe_dismiss", "unresolved_spend_overlay"}


def _modal_white_close_x(obs: Observation) -> tuple[int, int] | None:
    """Unique geometric white diagonal cross in the top-right corner of a dimmed foreground modal (§8 #1)."""
    if obs.frame is None or not is_modal_top_bar_dimmed(obs.frame):
        return None
    rgb, layout = to_canvas_rgb(obs.frame, bgr=True)
    x0, y0, x1, y1 = (max(0, round(v))
                      for v in layout.bounds_ltrb_to_canvas((880, 70, 1230, 270), "center", v_anchor="center"))
    x1, y1 = min(rgb.shape[1], x1), min(rgb.shape[0], y1)
    if x1 <= x0 or y1 <= y0:
        return None
    patch = rgb[y0:y1, x0:x1]
    crosses = []
    for x, y, gw, gh in white_crosses(patch):
        cx, cy = x0 + x + gw // 2, y0 + y + gh // 2
        # Require contrasting background around the cross so bright artwork never masquerades as an X.
        bx0, by0 = max(0, cx - gw), max(0, cy - gh)
        bx1, by1 = min(rgb.shape[1], cx + gw), min(rgb.shape[0], cy + gh)
        ring = rgb[by0:by1, bx0:bx1]
        if ring.size and float((ring.min(axis=2) > 180).mean()) > 0.55:
            continue
        clash = any(
            abs(w.x - cx) <= max(gw, w.width / 2 + 12)
            and abs(w.y - cy) <= max(gh, w.height / 2 + 12)
            and w.text.upper() not in {"X", "×", "✕"}
            for w in obs.evidence.words
        )
        if not clash:
            crosses.append((cx, cy))
    return crosses[0] if len(crosses) == 1 else None


def _pass_unlock_toast(obs: Observation) -> bool:
    """Mission-complete toast sliding across the bottom of a pass-unlock modal swallows X taps."""
    if obs.frame is None:
        return False
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((0, 540, 1280, 720), "stretch", v_anchor="bottom")
    bottom = "".join(w.text for w in obs.evidence.region(area, .50))
    return "已完成" in bottom and bool(re.search(r"还差\d+点传奇点数", bottom))


def _pass_unlock_identity(obs: Observation) -> tuple[str, int | None, bool]:
    """Stable identity of a season/supreme pass tier-unlock popup across OCR jitter (e.g. '102'/'J02'/'02', '3现已解锁')."""
    text = obs.text
    kind = "supreme" if "至尊通行证" in text else "season" if "赛季通行证" in text else "other"
    tier: int | None = None
    if obs.frame is not None:
        area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((440, 105, 855, 200), "center", v_anchor="center")
        words = sorted(obs.evidence.region(area, .60), key=lambda w: w.x)
        joined = "".join(w.text for w in words)
        m = re.search(r"级别\D{0,2}(\d{1,3})现已解锁", joined) if len(words) == 1 else None
        if m:
            raw = m[1]
        else:
            prefix = []
            for w in words:
                if "现已解锁" in w.text:
                    if "级别" in w.text:
                        prefix.append(w.text.split("现已解锁", 1)[0])
                    break
                prefix.append(w.text)
            m2 = re.search(r"级别\D{0,2}(\d{1,3})", "".join(prefix))
            raw = m2[1] if m2 else None
        if raw is not None:
            val = int(raw)
            if len(raw) == 3 and raw.startswith("1") and val > 60:
                val = int(raw[1:])
            tier = val
    return kind, tier, _pass_unlock_toast(obs)


def _huawei_sdk_ad(obs: Observation) -> PageRead | None:
    """Huawei Game Center SDK cold-start splash overlay ('本应用今日不再展示' + verified circular X)."""
    if obs.frame is None or obs.frame.shape != (720, 1280, 3):
        return None
    from .. import huawei_overlay
    from ..gauntlet_guard import Halt

    if not huawei_overlay.candidate(obs.frame):
        return None
    try:
        ov = huawei_overlay.observe(obs.frame, obs.rows)
    except Halt:
        return None
    if ov is None or not ov.close:
        return None
    return PageRead(("huawei_ad", ov.checked, ov.close, ov.box), dict(reason="huawei_sdk_ad", toast=False),
                    {"X": _icon("X", ov.close)})


def purchase(obs: Observation):
    """A shop offer or promo overlay in front of the game. Nothing but its close mark is ever a control."""
    if detect_mp_match_phase(obs.rows) != "unknown":
        return None  # Car paint on the loading grid resembles a close mark. That page has no controls at all.
    popup = obs.once(_popup)
    if not popup or popup.kind not in _PURCHASE:
        return _huawei_sdk_ad(obs) if not popup else None
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((900, 70, 1220, 270), "center", v_anchor="center")
    mark = only(w for w in obs.evidence.region(area, .40) if w.text.upper() in {"X", "×", "✕"})
    close_target = popup.target if popup.action == Action.CLICK_CLOSE_X else None
    white_x = _modal_white_close_x(obs)
    if popup.reason in _ONLY_WORDS:
        # Non-pink ad/promo modals (e.g. white-X full-screen ad) only qualify when dimmed and uniquely X-marked.
        if not (popup.reason == "forbidden_purchase_no_safe_dismiss" and white_x is not None):
            return None
    point = find_modal_pink_close_x(obs.frame) or close_target or white_x or (mark.point if mark else None)
    key: tuple = (popup.kind.value, popup.reason)
    toast = False
    if popup.reason == "season_pass_unlock_needs_verification":
        pass_kind, tier, toast = _pass_unlock_identity(obs)
        key = (*key, pass_kind, tier, toast)
    return PageRead(key, dict(reason=popup.reason, toast=toast), {"X": _icon("X", point)} if point else {})


_NOTICES = {Kind.GAUNTLET_WELCOME_GUIDE, Kind.CHECK_IT_LATER_UNLOCK, Kind.WELCOME_CLUB, Kind.CLUB_MILESTONE,
            Kind.PRIME_PASS_OVER, Kind.GAMEPLAY_MECHANIC_TIP, Kind.ALL_REWARDS_COMPLETED, Kind.PACK_PREVIEW_MODAL,
            Kind.GENERIC_MODAL_CLOSE_X, Kind.EVENT_ENDED_CONVERT}


def notice(obs: Observation):
    """Guides and announcements. Closed by their mark, or by a button that says so."""
    popup = obs.once(_popup)
    if not popup or popup.kind not in _NOTICES or league_change(obs) or _ELSEWHERE.search(obs.text):
        return None
    if popup.action == Action.CLICK_CLOSE_X and popup.target:
        control = _icon("X", popup.target)
    else:
        control = _labelled(obs, popup.target)
    explained = club_milestone_token_rows(obs.rows, obs.frame) if popup.kind is Kind.CLUB_MILESTONE else ()
    return PageRead((popup.kind.value, popup.reason), dict(kind=popup.kind.value),
                    {"关闭": control} if control else {}, explained)


# On real captures of car pages: the glow of the crown & mission tabs, the three marks beside them, the top-right
# store/free-pack toggle, the scrolling car-name marquee, the card of the class, the bar under it, the bouncing [!]
# badges (left mailbox, top-right crown & garage, bottom-left customize), the time until the next fuel, which counts
# every second, and the pulse of Start. Every cell here is still re-read with OCR + difference OCR before START_RACE.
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
    ((979, 607, 1238, 691), "right", "bottom"),
)

_PAGES: tuple[PageSpec, ...] = (
    PageSpec("home", home, covers=frozenset({"menu"}), rotating=True),
    PageSpec("hub", hub, covers=frozenset({"home", "menu"}), rotating=True),
    PageSpec("garage", garage, covers=frozenset({"menu"}), rotating=True),
    PageSpec("menu", menu, rotating=True),
    PageSpec("matching", matching, covers=frozenset({"menu"})),
    PageSpec("loading", loading, covers=frozenset({"menu"})),
    PageSpec("race", race, covers=frozenset({"menu"})),
    PageSpec("standings", standings),
    PageSpec("solo_result", solo_result),
    PageSpec("rewards", rewards, covers=frozenset({"solo_result"}), rotating=True),
    PageSpec("offer", offer, covers=frozenset({"solo_result"})),
    PageSpec("league_change", league_change, modal=True),
    PageSpec("conflict", conflict, modal=True),
    PageSpec("connection_error", connection_error, modal=True),
    PageSpec("server_error", server_error, modal=True),
    PageSpec("pause", pause, modal=True),
    PageSpec("purchase", purchase, modal=True, hazard=True),
    PageSpec("notice", notice, modal=True, rotating=True),
)


def multiplayer_pages(root: Path | None = None, read_line=None, read_part=None) -> tuple[PageSpec, ...]:
    """``root`` holds the league shields, the tickets and the reward artwork. ``read_line(frame, roi)`` reads one
    single line, ``read_part(frame, roi)`` everything in a part of a frame."""
    car = partial(detail, root=root, read_line=read_line, read_part=read_part)
    return _PAGES + (PageSpec("detail", car, covers=frozenset({"menu"}), lively=_CAR_GLOW),
                     PageSpec("receipt", partial(receipt, root=root, read_line=read_line), rotating=True),
                     PageSpec("reveal", reveal, covers=frozenset({"receipt"})),
                     PageSpec("lobby", partial(lobby, root=root), covers=frozenset({"menu"}), rotating=True),
                     PageSpec("series", series, covers=frozenset({"lobby", "menu"}), rotating=True),
                     PageSpec("promotion", partial(promotion, root=root)),
                     PageSpec("dynamic_reward", partial(dynamic_reward, root=root), covers=frozenset({"menu"})))
