"""Read-only portal anchors. A product, claim, challenge or ticket is never an exit."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache, partial
import re

import cv2

from ..popup_vision import modal_close_evidence
from ..screen_evidence import center, compact, home_icon_point, only
from ..screen_risk import CRITICAL, SPEND, spend_text, store_grid
from ..viewport import action_layout, capture_overlay
from .common_pages import _back, _home, _home_tab_controls, _tabs, _wallet
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk, frozen
from .menu_evidence import EVENT_BODY, button_risk, extract_garage_total_cars_from_texts, positive_spend_modal
from .page_pack import PagePack

PORTALS = {"duel_lobby": "duel.lobby", "shop_packs": "shop.packs",
           "pass_rewards": "pass.rewards", "club_hub": "club.hub"}
_BLOCKED = re.compile("确认购买|确认支付|是否|确定购买|取消|确认兑换|补充票券|对手信息|资格赛结果|放弃比赛")
_ENDED = re.compile("已结束|未开放|尚未开始|即将开始|敬请期待|解锁")


DEEP_MENUS = frozenset({"detail", "lobby", "series", "garage"})


def _car_icon(obs, layout):
    """The compact header has a front-facing white car followed by the fleet count."""
    count = extract_garage_total_cars_from_texts(obs.evidence.words, obs.frame)
    if count is None:
        return None
    left, top, right, bottom = layout.bounds_ltrb_to_canvas((0, 0, 215, 58), "left", v_anchor="top")
    counters = [w for w in obs.evidence.region((left, top, right, bottom), .97) if w.text == str(count)]
    if not (number := only(counters)):
        return None
    ink = (obs.frame[top:bottom, left:right].min(axis=2) > 165).astype("uint8")
    scale = layout.canvas_height / 720
    icons = []
    for x, y, w, h, area in cv2.connectedComponentsWithStats(ink)[2][1:].tolist():
        if not (40*scale <= w <= 59*scale and 24*scale <= h <= 37*scale and .42 < area/(w*h) < .72
                and .4*w < number.x-left-x-w/2 < 1.8*w and abs(number.y-top-y-h/2) < .4*h):
            continue
        mask = ink[y:y+h, x:x+w]
        # Dark windshield above a broad bonnet, with a roof and two wheel ends.
        if (mask[:h//3, w//3:2*w//3].mean() < .25 and mask[0:h//6].any()
                and mask[h//3:4*h//5, w//3:2*w//3].mean() > .85
                and mask[-h//8:, :w//5].any() and mask[-h//8:, -w//5:].any()):
            icons.append(Control("车库", (left+x+w//2, top+y+h//2), (w, h)))
    return only(icons)


def garage_controls(obs):
    layout = action_layout(obs.frame)
    if (not layout or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or obs.once(positive_spend_modal) or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR):
        return {}
    button = obs.button({"车库", "我的车库", "GARAGE"}, (0, 0, 460, 135), threshold=.93)
    button = button or _car_icon(obs, layout)
    if not button or button_risk(obs, button.point, label=button.label, size=button.size):
        return {}
    return {"车库": button}


def with_navigation_controls(seen, root):
    """Publish only verified shortcuts on a non-modal deep menu, including on Gateway rechecks."""
    obs = seen.obs
    if (seen.page == "menu" and {"返回", "主页"} <= seen.read.controls.keys() and EVENT_BODY.search(obs.text)
            and (layout := action_layout(obs.frame)) and layout.is_ultrawide):
        # The graph prefers Home on cost. Partial event evidence only authorizes Back.
        exits = {k: v for k, v in seen.read.controls.items() if k != "主页"}
        return replace(seen, read=replace(seen.read, controls=frozen(exits)))
    if (seen.page not in DEEP_MENUS | {"hub"} or not seen.complete or obs.ocr_reused or obs.reused_from is not None
            or not seen.spec or seen.spec.modal or seen.spec.hazard or seen.read.provisional
            or seen.raw.level >= Risk.OFFER or seen.risk.level >= Risk.OFFER
            or not action_layout(obs.frame) or obs.once(positive_spend_modal)):
        return seen
    if seen.page == "hub":
        return replace(seen, read=replace(seen.read, controls=frozen({**seen.read.controls, **garage_controls(obs)})))
    extra = _home(obs, root) if "主页" not in seen.read.controls else {}
    if obs.once(_tabs) >= 3:
        extra.update(_home_tab_controls(obs))
    safe = {k: c for k, c in extra.items() if not button_risk(obs, c.point, size=c.size, label=c.label)}
    if not safe:
        return seen
    return replace(seen, read=replace(seen.read, controls=frozen({**safe, **seen.read.controls})))


def _labels(obs):
    """Join neighbouring fragments only within the same text column or row."""
    layout = action_layout(obs.frame)
    if not layout:
        return ()
    h = layout.canvas_height
    words = [w for w in obs.evidence.words if w.score >= .78 and .09*h < w.y < .93*h
             and layout.active_left <= w.x < layout.active_right]
    labels = [(compact(w.text), w.x, w.y) for w in words]
    for a in words:
        if not re.search("[一-龥]", a.text):
            continue
        for b in words:
            dy, dx = b.y-a.y, b.x-a.x
            if ((.015*h < dy < .075*h and abs(dx) < .065*h)
                    or (abs(dy) < .015*h and 0 < dx < (a.width+b.width)/2 + .035*h)):
                labels.append((compact(a.text+b.text), (a.x+b.x)/2, (a.y+b.y)/2))
    return labels


def duel_controls(obs):
    """Called only on a confirmed multiplayer hub, with an independent division/rank on the card."""
    layout = action_layout(obs.frame)
    if not layout or obs.once(_tabs) < 3 or "世界系列赛" not in obs.text or obs.once(positive_spend_modal):
        return {}
    h, left, width = layout.canvas_height, layout.active_left, layout.active_width
    labels = obs.once(_labels)
    candidates = set()
    for text, x, y in labels:
        if text not in {"擂台", "对决"} or x < left+.60*width or not .44*h < y < .74*h:
            continue
        column = [(s, v) for s, u, v in labels if abs(x-u) < .12*h]
        if any(_ENDED.search(s) or "周末对决" in s for s, _ in column):
            continue
        if any(("赛区" in s and 0 < v-y < .14*h) or ("未取得排名" in s and v < y)
               for s, v in column):
            candidates.add((round(x), round(y)))
    point = only(candidates)
    if not point or button_risk(obs, point, size=(100, 42), artwork=True):
        return {}
    return {"对决": Control("对决", point, (100, 42))}


def _store_grid(obs):
    return store_grid(obs.rows, frame=obs.frame)


def _pack_columns(obs):
    """A shelf has separate pack descriptions above aligned acquisition captions."""
    layout = action_layout(obs.frame)
    h, left, width = layout.canvas_height, layout.active_left, layout.active_width
    labels = obs.once(_labels)
    descriptions = [x for s, x, y in labels if .32*h < y < .58*h
                    and re.fullmatch(r"(?:最多)?可获得\d+(?:[,，]\d{3})*张卡牌", s)]
    columns = [(x, y) for s, x, y in labels if s == "立刻获取" and .62*h < y < .88*h
               and x > left+.27*width and any(abs(x-u) < .16*h for u in descriptions)]
    return any(x-u > .32*h and abs(y-v) < .04*h for x, y in columns for u, v in columns)


def _shop_titles(obs):
    layout = action_layout(obs.frame)
    return [y for s, x, y in obs.once(_labels) if y < .36*layout.canvas_height
            and x > layout.active_left+.18*layout.active_width
            and re.fullmatch("商城|(?:传奇)?商店|卡牌?包(?:详情)?", s)]


_CATEGORIES = {"高级通行证", "新手专属", "限时钜惠", "热销", "每日超能包", "限时商品包", "卡牌包",
               "多人游戏", "特殊赛事", "狂飙寻宝", "车手联会", "对决", "专享特惠", "传奇商店",
               "外观自定义", "货币", "每日特惠", "免费福利", "精选特惠", "超值特惠", "点券", "车库包", "特惠包"}


def _category_shelf(obs):
    """Require a real category rail and independent product evidence outside it."""
    layout = action_layout(obs.frame)
    h, left, width = layout.canvas_height, layout.active_left, layout.active_width
    rail = {w.text for w in obs.evidence.words if w.score >= .75 and w.text in _CATEGORIES
            and left < w.x < left+.21*width and w.y > .10*h}
    if not rail or len(rail) < 2 and not obs.once(_shop_titles):
        return False
    return any(x > left+.22*width and y > .10*h and re.search(
        r"购买商品包|观看广告|免费福利|购买限制|多种货币|限时商品包|免费组合包|礼包|[¥￥$€]|蓝币|售价", s)
        for s, x, y in obs.once(_labels))


def _shelf_rows(obs):
    """An isolated price in the central dialog area is not evidence of a product column."""
    h, w = obs.frame.shape[:2]
    body = []
    for row in obs.rows:
        p = center(row.get("box"), max_width=w, max_height=h)
        if not p or p[1] <= .10*h:
            continue
        if (.38*w < p[0] < .62*w and .26*h < p[1] < .72*h
                and SPEND.search(compact(row.get("text")))):
            return None
        body.append(row)
    return tuple(body)


def _shop_surface(obs):
    """Explain shelf rows only for a verified exit-only shop surface."""
    from .overlay_pages import _modal_white_close_x, purchase

    layout = action_layout(obs.frame)
    h, left, width = layout.canvas_height, layout.active_left, layout.active_width
    labels = obs.once(_labels)
    grid = obs.once(_store_grid)
    cues = obs.text + "|" + spend_text(obs.rows, frame=obs.frame)
    if (CRITICAL.search(cues) or re.search(
            "确认|确定|是否|取消|付款|支付|花费|消耗|不足|收银台|掉落几率|此包内可能包含|CONFIRM|CANCEL", cues)
            or "MA9" in cues and "日志" in cues):
        return None
    category = obs.once(_category_shelf)
    if not category:
        titles = obs.once(_shop_titles)
        if not titles and not (grid and obs.once(_pack_columns)):
            return None
        below = .6*h if grid else min(titles)+.08*h
        if not any(x > left+.22*width and y > below and re.match("免费包|免费组合包|立刻获取|限时商品包|热销", s)
                   for s, x, y in labels):
            return None
    popup = obs.once(purchase)
    if popup and (not grid or popup.facts.get("reason") != "store_product_grid" or popup.controls):
        return None
    if (obs.once(positive_spend_modal)
            or modal_close_evidence(obs.frame).candidate
            or obs.once(_modal_white_close_x)):
        return None
    explained = _shelf_rows(obs) if grid or category else ()
    if explained is None:
        return None
    return explained if assess_risk(obs.rows, obs.frame, explained=explained).level == Risk.CLEAR else None


def portal_node(obs):
    if not action_layout(obs.frame) or obs.once(_tabs) >= 3 or _BLOCKED.search(obs.text):
        return None
    if obs.once(_store_grid) or obs.once(_category_shelf):
        return "shop.packs" if obs.once(_shop_surface) is not None else None
    if (re.search("我的车库|车库等级|车辆收藏|GARAGE", obs.text)
            and re.search("已拥有|筛选|排序|车辆总数", obs.text)
            and not re.search("车辆选择|TOUCHDRIVE|对手信息", obs.text)):
        return "garage.hub"
    if not re.search("擂|决|赛区|防守|卡|商|通行|传奇|俱乐|声望|里程碑|成员", obs.text):
        return None
    labels = obs.once(_labels)
    text = "|".join(s for s, _, _ in labels)
    if re.search("世界系列赛|周末对决|车辆选择|TOUCHDRIVE|比赛结果|单人奖励", text):
        return None
    candidates = ["shop.packs"] if obs.once(_shop_surface) is not None else []
    for node, heading, body in (
        ("duel.lobby", "擂台|对决|防守阵容", "赛区|挑战对手|对决券|资格赛|未取得排名|防守车队"),
        ("pass.rewards", "通行证|传奇点数", "全部领取|购买级别|专属奖励|通行证奖励|免费奖励|通行证任务"),
        ("club.hub", "俱乐部", "成员|里程碑|俱乐部声望|俱乐部排名|俱乐部奖励"),
    ):
        if (re.search(heading, text) and re.search(body, text)
                or node == "duel.lobby" and "防守阵容" in text and re.search("擂台|对决", text)
                or node == "pass.rewards" and "传奇点数" in text and "通行证" in text):
            candidates.append(node)
    return only(candidates)


def _read(node, obs, *, root):
    if obs.once(portal_node) != node or obs.once(positive_spend_modal):
        return None
    # A static, partial or recycled reading cannot clear a cash offer. Only the
    # live observer supplies capture/OCR timing and repeats the exit through Gateway.
    if (node == "shop.packs" and re.search(r"[¥￥$€£]|\d[元円]", obs.text)
            and (not obs.complete or obs.ocr_reused or obs.reused_from is not None
                 or obs.done is None or obs.ocr_done is None or obs.ocr_done < obs.done)):
        return None
    return _exit_read(node, obs, {**_back(obs), **_home(obs, root)})


def _exit_read(node, obs, icons):
    controls = {k: c for k, c in icons.items()
                if not button_risk(obs, c.point, size=c.size, label=c.label)}
    if not controls:
        return None
    explained = obs.once(_shop_surface) if node == "shop.packs" else ()
    # A missing icon is tolerable on a corroborated shelf, never an obscured or risky exit.
    if explained and not {"返回", "主页"} <= controls.keys():
        layout = action_layout(obs.frame)
        h, left, right = layout.canvas_height, layout.active_left, layout.active_right
        cover = capture_overlay(obs.frame)
        corroborated = obs.once(_category_shelf) or obs.once(_shop_titles) and obs.once(_pack_columns)
        if (len(icons) != len(controls) or not corroborated
                or cover and cover[1] < .10*h and (cover[0] < left+.16*h or cover[2] > right-.16*h)):
            return None
    return PageRead((node,), dict(obs.once(_wallet), nav_node=node, subpage=node), controls, explained)


def shop_exit(frame, rows, home):
    """Use the same shelf and contact checks in legacy navigation, without fallback points."""
    obs = Observation(0, 0., frame, tuple(rows))
    if not action_layout(frame) or not (obs.once(_store_grid) or obs.once(_category_shelf)):
        return None
    if obs.once(portal_node) != "shop.packs":
        return None
    icons = _back(obs)
    if point := home_icon_point(frame, home):
        icons["主页"] = Control("主页", point)
    read = _exit_read("shop.packs", obs, icons)
    if read:
        for label, key in (("主页", "home"), ("返回", "back_menu")):
            if label in read.controls:
                return key, read.controls[label].point
    return None


@lru_cache(maxsize=8)
def build_portal_page_pack(root=None):
    pages = tuple(PageSpec(name, partial(_read, node, root=root), rotating=True,
                           modal=name == "shop_packs",
                           covers=frozenset({"purchase"} if name == "shop_packs" else {"menu"}))
                  for name, node in PORTALS.items())
    return PagePack("portals", pages, "Exit-only anchors on verified menu surfaces")
