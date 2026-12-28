"""Common pages shared across modes: home/menu, race lifecycle, and free reward settlements.

Modal overlays live in ``overlay_pages.py`` (re-exported here for compatibility), while
mode-specific lobbies and car lists live in ``mp_pages.py`` or future mode page packs.
"""
from __future__ import annotations

from functools import partial
from pathlib import Path
import re
from typing import Iterable

from ..device_port import StoragePaths
from ..gauntlet_guard import Sample
from ..mp_event_rewards import _receipt_marks, _trade_strip, promotion_card, trade_with_currencies
from ..mp_hub import home_neighbor_count
from ..mp_result_screen import ResultObservation, clean_total_coins
from ..mp_stats import parse_top_bar_currencies
from ..popup_model import CommonPopupKind as Kind, PopupActionKind as Action
from ..screen_evidence import back_arrow, back_arrow_point, center, compact, home_icon, navigation_template, only
from ..screen_risk import PRICE_OR_CONFIRMATION
from ..td_hud_reader import is_race_hud_alive
from ..track_recognizer import detect_mp_match_phase, mp_navigation_blocked
from ..viewport import layout_of_frame
from .evidence import Control, Observation, PageRead, PageSpec
from .loot_wallet import page_wallet
from .overlay_pages import (
    OVERLAY_PAGES,
    REVEAL_PROMPTS,
    _icon,
    _labelled,
    _pass_unlock_identity,
    _popup,
    _reveal_skip,
    build_overlay_page_pack,
    conflict,
    connection_error,
    league_change,
    notice,
    pause,
    purchase,
    server_error,
)
from .page_pack import PagePack
from .receipt_mixed import amounts_clear, blueprint_row, needs_bundle, receipt_action_conflict, single_continue, wide_trade_bundle
from .receipt_trade import passive_trade_pairs, style_part_trade_strip as _style_part_trade_strip

CONTINUE_AREA = (930, 600, 1264, 704)
RIGHT_BOTTOM = dict(anchor="right", v_anchor="bottom")
_SHOP = re.compile("购买|充值|广告|礼包|门票|蓝币|代币|点券|支付|消耗")
_OFFER_FADE = re.compile(r"立刻获得三倍|获得三倍|三倍金币|3倍金币|三倍奖励|3倍奖励|观看广告|减少你的评级分损失|TRIPLECOINS|3XCOINS")


def _hud(obs: Observation) -> bool:
    if obs.frame is None:
        return False
    if obs.rows:
        wallet = obs.once(_wallet)
        if wallet.get("blue_tokens") is not None and wallet.get("coins") is not None:
            return False
    hud = is_race_hud_alive(obs.frame, bgr=True)
    return bool(getattr(hud, "entry_signal", hud.alive))


def _result(obs: Observation) -> ResultObservation:
    return ResultObservation.read(obs.rows, frame=obs.frame)


def _tabs(obs: Observation) -> int:
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((0, 610, 1280, 720), "stretch", v_anchor="bottom")
    return home_neighbor_count({w.text for w in obs.evidence.region(area, .8)})


def _wallet(obs: Observation) -> dict:
    return parse_top_bar_currencies(obs.rows, frame=obs.frame)


def _back(obs: Observation) -> dict[str, Control]:
    if obs.frame is None:
        return {}
    point = back_arrow_point(obs.frame)
    if point is None:
        return {}
    return {"返回": _icon("返回", point, (50, 40))}


def _home(obs: Observation, root: Path | None = None) -> dict[str, Control]:
    if obs.frame is None or root is None:
        return {}
    from ..screen_evidence import home_icon_point

    hit = home_icon_point(obs.frame, navigation_template(root))
    if hit is None:
        return {}
    layout = layout_of_frame(obs.frame)
    point = hit if layout.is_ultrawide else layout.point_to_canvas((1250, 30), "right", v_anchor="top")
    return {"主页": _icon("主页", point, (46, 46))}


def _storage(root: Path) -> StoragePaths:
    p = Path(root)
    return StoragePaths.android(p, p) if (p / "resource/image").is_dir() else StoragePaths.desktop(p)


_HOME_TAB_SPECS: tuple[tuple[str, str, set[str], tuple[int, int, int, int], tuple[int, int, int, int]], ...] = (
    ("通行证", "home.pass", {"通行证", "传奇通行证"}, (20, 605, 225, 720), (55, 630, 120, 55)),
    ("赛季", "home.season", {"赛季", "赛季赛事"}, (220, 605, 430, 720), (265, 630, 120, 55)),
    ("每日", "home.daily", {"每日", "每日赛事"}, (425, 605, 650, 720), (475, 630, 120, 55)),
    ("多人", "home.multiplayer", {"多人", "多人游戏", "MULTIPLAYER"}, (640, 605, 908, 720), (690, 630, 120, 55)),
    ("俱乐部", "home.club", {"俱乐部", "我的俱乐部"}, (855, 605, 1075, 720), (875, 630, 135, 55)),
    ("单人", "home.single", {"单人", "单人模式", "生涯"}, (1065, 605, 1275, 720), (1110, 630, 120, 55)),
)


def _active_home_tab(frame) -> str | None:
    if frame is None or not hasattr(frame, "shape"):
        return None
    import cv2
    from ..viewport import try_to_height_720p
    from ..vision import control_pixels

    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    scores: list[tuple[float, str]] = []
    for _, node_id, _, _, box in _HOME_TAB_SPECS:
        x, y, w, h = layout.roi_xywh_to_canvas(box, "center", v_anchor="bottom")
        patch = control_pixels(canvas, canvas[y:y + h, x:x + w])
        if not patch.size:
            continue
        white = cv2.countNonZero(cv2.inRange(patch, (220, 220, 220), (255, 255, 255))) / float(w * h)
        scores.append((white, node_id))
    if len(scores) < 2:
        return None
    scores.sort(reverse=True)
    return scores[0][1] if (scores[0][0] >= 0.28 and scores[0][0] >= scores[1][0] + 0.14) else None


def _home_tab_controls(obs: Observation, *, exclude: Iterable[str] = ()) -> dict[str, Control]:
    skip = set(exclude)
    controls: dict[str, Control] = {}
    for ctrl_name, _, aliases, bounds, _ in _HOME_TAB_SPECS:
        if ctrl_name in skip:
            continue
        hit = obs.word(aliases, bounds, anchor="center", v_anchor="bottom")
        if hit is not None:
            controls[ctrl_name] = Control(hit.text, hit.point, (90, 50))
    return controls


def _daily_explore_control(obs: Observation, root: Path | None, active: str | None) -> dict[str, Control]:
    if obs.frame is None:
        return {}
    hit = obs.word({"探索赛事"}, (780, 400, 1265, 635), anchor="right", v_anchor="bottom")
    if hit is not None:
        return {"探索赛事": Control(hit.text, hit.point, (140, 48))}
    if active == "home.daily":
        claim = obs.word({"领取", "领奖", "领取奖励"}, (780, 400, 1265, 635), anchor="right", v_anchor="bottom")
        if claim is not None:
            return {"探索赛事": Control(claim.text, claim.point, (140, 48))}
    if root is not None and active == "home.daily":
        from ..daily_event_screen import image_folder, match as match_art

        nav_dir = image_folder(root) / "navigation"
        layout = layout_of_frame(obs.frame)
        if nav_dir.is_dir():
            for name, label in (("daily_claim", "领取"), ("daily_explore", "探索赛事")):
                for anchor in ("center", "right"):
                    rect = layout.bounds_ltrb_to_canvas((920, 460, 1245, 610), anchor, v_anchor="bottom")
                    if pt := match_art(obs.frame, nav_dir, name, rect, .91):
                        return {"探索赛事": _icon(label, pt, (140, 48))}
    return {}


def home(obs: Observation, root: Path | None = None, *, read_line=None):
    mp_tab = obs.word({"多人", "多人游戏", "MULTIPLAYER"}, (640, 605, 908, 720), anchor="center", v_anchor="bottom")
    if not mp_tab or obs.once(_tabs) < 3:
        return None
    controls = _home_tab_controls(obs)
    active = _active_home_tab(obs.frame)
    center_band = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((60, 380, 1240, 500), "stretch", v_anchor="center")
    world_cards = any(w.text == "世界系列赛" for w in obs.evidence.region(center_band, .85))
    if active is None and world_cards:
        active = "home.multiplayer"
    mp_cards_open = world_cards and active in (None, "home.multiplayer")
    if mp_cards_open:
        controls.pop("多人", None)
    controls.update(_daily_explore_control(obs, root, active))
    ident: tuple = ("cards", active) if mp_cards_open else ((active,) if active else ())
    return PageRead(ident, dict(page_wallet(obs, obs.once(_wallet), read_line), active_tab=active), controls)


def menu(obs: Observation, root: Path | None = None, *, read_line=None):
    from .nav.pages import classify_menu_subpage

    controls = {**_back(obs), **_home(obs, root)}
    if not controls:
        return None
    sub = classify_menu_subpage(obs)
    plain = () if PRICE_OR_CONFIRMATION.search(obs.text) else tuple(
        r for r in obs.rows if _SHOP.search(text := compact(r.get("text"))) and not re.search("[¥￥$€£]", text))
    return PageRead(("menu", sub), dict(page_wallet(obs, obs.once(_wallet), read_line),
                                        subpage=sub, nav_node=sub), controls, plain)


def _phase(obs: Observation) -> str:
    return "unknown" if obs.frame is None else detect_mp_match_phase(obs.rows, frame=obs.frame)


_MATCHMAKING = re.compile("寻找对手|正在匹配|其他玩家和地点|载入比赛|WAITINGFOROTHERPLAYERS|LOADINGRACE")


def matching(obs: Observation):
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


def _continue(obs: Observation, *labels):
    return obs.button(set(labels or ("继续",)), CONTINUE_AREA, threshold=.89, **RIGHT_BOTTOM)


_RATING = re.compile(r"(?:你的排名)?评级分[:：]\d,?\d{3}(\D?\d{1,2})?")
_LOSS = re.compile(r"\d?[¥￥]\d{1,2}")


def _rating_loss(obs: Observation) -> tuple:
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
    has_hdr = "比赛结果" in obs.text or ("你的用时" in obs.text and "车名" in obs.text and "隐藏" in obs.text)
    if not has_hdr or "用时" not in obs.text or obs.once(_result).standings or obs.once(_hud):
        return None
    button = _continue(obs)
    return PageRead((), obs.once(_result).values, {"继续": button} if button else {})


def _rows_of(obs: Observation, words) -> tuple:
    places = {(w.text, w.x, w.y) for w in words}
    return tuple(r for r in obs.rows if (point := center(r.get("box"), max_width=10 ** 5, max_height=10 ** 5))
                 and (compact(r.get("text")), *point) in places)


def _milestone_token_preview(obs: Observation) -> tuple:
    is_mp = "系列赛" in obs.text and "总计" in obs.text
    is_solo = "比赛奖励" in obs.text and "单人奖励" in obs.text
    if obs.frame is None or PRICE_OR_CONFIRMATION.search(obs.text) or not (is_mp or is_solo):
        return ()
    from ..currency_guard import is_forbidden_purchase_visual
    from ..screen_risk import risk_words

    if set(risk_words(obs.rows)) != {"蓝币"} or is_forbidden_purchase_visual(obs.frame):
        return ()
    layout = layout_of_frame(obs.frame)
    scale = layout.canvas_height / 720.0
    words = obs.evidence.words
    bounds = (1080, 230, 1230, 310) if is_mp else (760, 225, 1265, 325)
    area = layout.bounds_ltrb_to_canvas(bounds, "right", v_anchor="center")
    ribbons = [w for w in words if "蓝币" in w.text]
    if not ribbons or (is_mp and len(ribbons) != 1):
        return ()
    adj_y, adj_x = round(16 * scale), round(60 * scale)
    pattern = r"蓝币" if is_mp else r"([1-9]\d{0,3})?蓝币"
    for ribbon in ribbons:
        match = re.fullmatch(pattern, ribbon.text)
        if not match or not ribbon.inside(area):
            return ()
        prefix = match.group(1) if not is_mp else None
        if any(w is not ribbon and abs(w.y - ribbon.y) <= adj_y
               and abs(w.x - ribbon.x) < (w.width + ribbon.width) / 2 + adj_x for w in words):
            return ()
        amount = only(
            w for w in words
            if w.score >= .85
            and (w.text == prefix if prefix else bool(re.fullmatch(r"[1-9]\d{0,3}", w.text)))
            and (abs(w.x - ribbon.x) <= 35 * scale if prefix else -100 * scale <= w.x - ribbon.x <= 20 * scale)
            and 115 * scale <= w.y - ribbon.y <= 230 * scale
        )
        if not amount:
            return ()
        top_off = (40 if prefix else 18) * scale
        y0, y1 = max(0, round(ribbon.y + top_off)), min(obs.frame.shape[0], round(amount.y - 18 * scale))
        x0, x1 = max(0, round(amount.x - 46 * scale)), min(obs.frame.shape[1], round(amount.x + 46 * scale))
        if y1 - y0 < 28 or x1 - x0 < 40:
            return ()
        patch = obs.frame[y0:y1, x0:x1]
        b, r = patch[:, :, 0].astype(int), patch[:, :, 2].astype(int)
        if float((((b - r) > 35) & (b > 80)).mean()) < .65:
            return ()
    return _rows_of(obs, ribbons)


def rewards(obs: Observation, *, read_line=None):
    seen = obs.once(_result)
    if not seen.rewards or not seen.confirmed or offer(obs) is not None or _OFFER_FADE.search(obs.text):
        return None
    button = _continue(obs)
    values = clean_total_coins(obs.frame, obs.rows, seen.values, read_line)
    return PageRead((values.get("coins_earned"),), values, {"继续": button} if button else {},
                    explained=_milestone_token_preview(obs))


def offer(obs: Observation, *, read_line=None):
    from .weekend_pages import clean_triple_decline

    refuse = clean_triple_decline(obs)
    if not refuse or not obs.once(_result).rewards:
        return None
    values = clean_total_coins(obs.frame, obs.rows, obs.once(_result).values, read_line)
    return PageRead((values.get("coins_earned"),), values, {"错失机会": refuse})


_RECEIPT = re.compile("获得了这些奖励|赛季完赛奖励|晋级宝箱|名人堂|恭喜")
_NOT_PASSIVE = re.compile("确认|确定|是否|取消|重试|领取|账号|解锁|再抽|兑换|售价|放弃|CONFIRM|CANCEL|PRICE")


def _coloured_button(frame) -> bool:
    import cv2
    import numpy as np

    _, top = layout_of_frame(frame).point_to_canvas((640, 395), "center", v_anchor="center")
    mask = cv2.inRange(frame[round(top):], (0, 190, 135), (110, 255, 255))
    return bool(cv2.erode(mask, np.ones((17, 58), np.uint8)).any())


def _passive(obs: Observation) -> bool:
    return obs.frame is not None and not _NOT_PASSIVE.search(obs.text.upper()) and not _coloured_button(obs.frame)


def _token_titles(obs: Observation) -> tuple:
    words = obs.evidence.words
    layout = layout_of_frame(obs.frame)
    scale = layout.active_width / 1280.0 if layout.is_ultrawide else layout.canvas_height / 720.0
    adj_y, adj_x, y_max = round(16 * scale), round(60 * scale), round(260 * scale)
    x_lo, x_hi = (round(-110 * scale), round(20 * scale)) if layout.is_ultrawide else (-110, 20)
    proven = [t for t in words if t.text == "蓝币" and t.score >= .85
              and not any(w is not t and abs(w.y - t.y) <= adj_y
                          and abs(w.x - t.x) < (w.width + t.width) / 2 + adj_x for w in words)
              and only(w for w in words if w.score >= .85 and re.fullmatch(r"[1-9]\d{0,2}", w.text)
                       and x_lo <= w.x - t.x <= x_hi and 190 <= w.y - t.y <= y_max)]
    return _rows_of(obs, proven)


def _trade_captions(obs: Observation, button: Control | None = None) -> tuple:
    if obs.frame is None:
        return ()
    passive = _passive(obs)
    legacy = _rows_of(obs, [
        w for w in obs.evidence.words
        if re.fullmatch(r"交易价格[:：]?", w.text)
        and (_trade_strip(obs.frame, obs.evidence, w, min_x=48)
             or (passive and "表情符号" in obs.text
                 and _trade_strip(obs.frame, obs.evidence, w, min_x=48, kind="表情符号"))
             or (passive and _style_part_trade_strip(obs.frame, obs.evidence, w)))
    ])
    paired = passive_trade_pairs(obs, is_passive=passive, button=button)
    if not paired:
        return legacy
    seen_ids = {id(r) for r in legacy}
    return (*legacy, *(r for r in paired if id(r) not in seen_ids))


def _mixed_cards(obs: Observation, root: Path | None, read_line, button):
    if root is None or not amounts_clear(obs):
        return None
    layout = layout_of_frame(obs.frame)
    area = layout.bounds_ltrb_to_canvas
    heading = obs.evidence.unique(area((620, 82, 660, 102), "center", v_anchor="top"), {"你获得了这些奖励"}, .90)
    greeting = obs.evidence.unique(area((598, 36, 662, 60), "center", v_anchor="top"), {"恭喜", "恭喜!"}, .80)
    storage = _storage(root)
    if layout.is_ultrawide:
        seen = wide_trade_bundle(obs, storage.image_root, button, read_line)
    elif heading and greeting and _receipt_marks(obs.frame, storage):
        seen = trade_with_currencies(obs.frame, list(obs.rows), storage.image_root,
                                     read_line=read_line and partial(read_line, obs.frame))
    else:
        return None
    trade = seen and (seen.trade or seen.reference)
    if not trade:
        return None
    words = obs.evidence.words
    caption = only(w for w in words if w.text == "交易价格:")
    if not caption:
        return None
    value = only(w for w in words if re.fullmatch(rf"[T£]?{re.escape(trade[2])}", w.text)
                 and abs(w.x - caption.x) <= 20 and 10 <= w.y - caption.y <= 40)
    if not value:
        return None
    rows = _rows_of(obs, [caption, value, *(w for w in words if w.text == "蓝币")])
    return (trade[2], seen.currencies.coins, seen.currencies.tokens), rows, seen.trade is None


def receipt(obs: Observation, root: Path | None = None, read_line=None):
    if not _RECEIPT.search(obs.text) or obs.once(_result).confirmed or obs.once(_tabs) >= 3:
        return None
    button = _continue(obs, "继续", "领取", "下一步")
    if not button:
        return None
    if obs.once(receipt_action_conflict):
        return PageRead((button.label,))
    paired = obs.has("交易价格", "蓝币") and not obs.once(blueprint_row)
    full = needs_bundle(obs)
    if paired or full:
        passive = _passive(obs)
        if not passive or not single_continue(obs, button):
            safe = passive and single_continue(obs, button, navigation_only=True)
            return PageRead((button.label,), controls={"继续": button} if safe else {})
        if full:
            mixed = _mixed_cards(obs, root, read_line, button)
            if not mixed or mixed[2]:
                return PageRead((button.label,), controls={"继续": button})
            amounts, rows, _ = mixed
            facts = dict(passive_coins=amounts[1], passive_blue=sum(amounts[2]))
            return PageRead((button.label, *amounts), facts, {"继续": button}, rows)
    each = *_token_titles(obs), *_trade_captions(obs, button=button)
    if paired:
        words = [r for r in obs.rows if re.search("交易价格|蓝币", compact(r.get("text")))]
        explained_ids = {id(r) for r in each}
        if not all(id(w) in explained_ids for w in words):
            each = ()
    return PageRead((button.label,), {}, {"继续": button}, each)


def promotion(obs: Observation, root: Path | None = None):
    if "晋级奖励" not in obs.text or "晋级宝箱" in obs.text or obs.frame is None:
        return None
    images = _storage(root).image_root if root else None
    seen = promotion_card(Sample(obs.frame, obs.rows, None, None), images=images)
    if not seen:
        from .weekend_pages import tablet_promotion_card

        return tablet_promotion_card(obs)
    return PageRead((seen.league, seen.amount), dict(league=seen.league, blue_award=seen.amount),
                    {"领取": Control("领取", seen.target)},
                    tuple(r for r in obs.rows if compact(r.get("text")) == "蓝币"))


def _selected_dynamic_strip(frame, button_point):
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
        sel_cx = round(edges[0][0] + edges[0][2] / 2)
        if _selected(frame, (sel_cx, cy + round(50 * scale)), button_point, scale) is not True:
            continue
        pitch = 230.4 * scale
        start = sel_cx - int((sel_cx - 81 * scale) // pitch) * pitch
        if scale == 1.0 and abs(start - 130) <= 6:
            xs = tuple(130 + i * 230 for i in range(5) if 81 <= 130 + i * 230 <= width - 81)
        else:
            xs = tuple(round(start + k * pitch) for k in range(8) if 81 * scale <= start + k * pitch <= width - 81 * scale)
        if 3 <= len(xs) <= 6 and (idx := only(i for i, cx in enumerate(xs) if abs(cx - sel_cx) <= 10)) is not None:
            return Strip(xs, cy, scale, width), idx
    return None


def _resolve_dynamic_strip(frame, button_point):
    from ..mp_dynamic_reward import _selected
    from ..mp_reward_strip import measure_strip

    strip = measure_strip(frame)
    if strip is None:
        return _selected_dynamic_strip(frame, button_point)
    if frame.shape[1] != strip.width or abs(frame.shape[0] / 2 - strip.cy) > 1:
        return None
    if _selected(frame, (strip.centers[0], strip.y(50)), button_point, strip.scale) is False:
        return strip, None
    selected = only(i for i, cx in enumerate(strip.centers)
                    if _selected(frame, (cx, strip.y(50)), button_point, strip.scale) is True)
    return (strip, selected) if selected is not None else None


def dynamic_reward(obs: Observation, root: Path | None = None):
    if obs.frame is None or root is None or "动态奖励" not in obs.text or "从这组奖励" not in obs.text:
        return None
    from ..mp_dynamic_reward import CHOICE, _captions, _price_free, _static_labels, _trade_number
    from ..screen_risk import SPEND, risk_words, spend_text

    rows = [r for r in obs.rows if compact(r.get("text"))]
    if risk_words(rows) or SPEND.search(spend_text(rows, frame=obs.frame)):
        return None
    det = obs.once(_popup)
    if not det or det.reason != CHOICE or det.kind != Kind.SETTLEMENT_CONTINUE or det.action != Action.CHECK_AND_CONFIRM:
        return None
    storage = _storage(root)
    static = _static_labels(obs.frame, rows, storage=storage)
    if not static:
        return None
    ev, button = static
    if det.target != button.point or SPEND.search(ev.all_text):
        return None
    resolved = _resolve_dynamic_strip(obs.frame, button.point)
    if not resolved:
        return None
    strip, selected = resolved
    proof = _captions(obs.frame, ev, strip, storage, selected)
    if not proof or not _price_free(ev, rows, proof[1] | {button}, obs.frame):
        return None
    marks, tags = proof
    explained = _rows_of(obs, tags | {button})
    if selected is not None:
        ctrl = Control(button.text, button.point, (round(button.width) + 24, round(button.height) + 16))
        return PageRead(("confirm", selected), dict(selected=selected), {"确认": ctrl}, explained)
    free = [i for i, cx in enumerate(strip.centers) if cx not in marks]
    pick = free[0] if free else max((_trade_number(obs.frame, ev, cx, marks[cx], strip.scale) or 0, -i, i)
                                    for i, cx in enumerate(strip.centers))[2]
    point = (strip.centers[pick], strip.y(50))
    return PageRead(("pick", pick, point[0]), dict(selected=None, card=pick),
                    {"选择": _icon("选择", point, (150, 200))}, explained)


def reveal(obs: Observation):
    if not any(prompt in obs.text for prompt in REVEAL_PROMPTS):
        return None
    btn = _reveal_skip(obs)
    return PageRead((btn.label if btn else "",), {}, {"跳过": btn} if btn else {}, prefer_full_ocr=True)


COMMON_BASE_PAGES: tuple[PageSpec, ...] = (
    PageSpec("home", home, covers=frozenset({"menu"}), rotating=True),
    PageSpec("menu", menu, rotating=True),
    PageSpec("matching", matching, covers=frozenset({"menu"})),
    PageSpec("loading", loading, covers=frozenset({"menu"})),
    PageSpec("race", race, covers=frozenset({"menu"})),
    PageSpec("standings", standings, rotating=True),
    PageSpec("solo_result", solo_result, rotating=True),
    PageSpec("rewards", rewards, covers=frozenset({"solo_result"}), rotating=True),
    PageSpec("offer", offer, covers=frozenset({"solo_result"}), rotating=True),
) + OVERLAY_PAGES


def build_common_page_pack(root: Path | None = None, read_line=None) -> PagePack:
    """Common navigation, race, settlement, free-reward, and global overlay pages."""
    base = tuple(
        PageSpec("home", partial(home, root=root, read_line=read_line), covers=frozenset({"menu"}), rotating=True)
        if (spec.name == "home" and (root is not None or read_line is not None))
        else PageSpec("menu", partial(menu, root=root, read_line=read_line), rotating=True)
        if (spec.name == "menu" and (root is not None or read_line is not None))
        else PageSpec("rewards", partial(rewards, read_line=read_line), covers=frozenset({"solo_result"}), rotating=True)
        if (read_line is not None and spec.name == "rewards")
        else PageSpec("offer", partial(offer, read_line=read_line), covers=frozenset({"solo_result"}), rotating=True)
        if (read_line is not None and spec.name == "offer")
        else spec
        for spec in COMMON_BASE_PAGES
    )
    pages = base + (
        PageSpec("receipt", partial(receipt, root=root, read_line=read_line), rotating=True),
        PageSpec("reveal", reveal, covers=frozenset({"receipt"})),
        PageSpec("promotion", partial(promotion, root=root)),
        PageSpec("dynamic_reward", partial(dynamic_reward, root=root), covers=frozenset({"menu"})),
    )
    return PagePack("common", pages, "Shared overlays, race lifecycle, and reward settlement pages")
