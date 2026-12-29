"""Read-only portal anchors. A product, claim, challenge or ticket is never an exit."""
from __future__ import annotations

from functools import lru_cache, partial
import re

from ..screen_evidence import compact, only
from ..screen_risk import store_grid
from ..viewport import action_layout
from .common_pages import _back, _home, _tabs, _wallet
from .evidence import Control, PageRead, PageSpec
from .menu_evidence import button_risk, positive_spend_modal
from .page_pack import PagePack

PORTALS = {"duel_lobby": "duel.lobby", "shop_packs": "shop.packs",
           "pass_rewards": "pass.rewards", "club_hub": "club.hub"}
_BLOCKED = re.compile("确认购买|确认支付|是否|确定购买|取消|确认兑换|补充票券|对手信息|资格赛结果|放弃比赛")
_ENDED = re.compile("已结束|未开放|尚未开始|即将开始|敬请期待|解锁")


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


def portal_node(obs):
    if not action_layout(obs.frame) or obs.once(_tabs) >= 3 or _BLOCKED.search(obs.text):
        return None
    if store_grid(obs.rows, frame=obs.frame):
        return "shop.packs"
    if not re.search("擂|决|赛区|防守|卡|商|通行|传奇|俱乐|声望|里程碑|成员", obs.text):
        return None
    labels = obs.once(_labels)
    text = "|".join(s for s, _, _ in labels)
    if re.search("世界系列赛|周末对决|车辆选择|TOUCHDRIVE|比赛结果|单人奖励", text):
        return None
    candidates = []
    for node, heading, body in (
        ("duel.lobby", "擂台|对决|防守阵容", "赛区|挑战对手|对决券|资格赛|未取得排名|防守车队"),
        ("shop.packs", "商城|商店|卡牌包|卡包", "限定|限时|热销|免费包|组合包|卡牌包详情|立刻获取"),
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
    controls = {**_back(obs), **_home(obs, root)}
    controls = {k: c for k, c in controls.items()
                if not button_risk(obs, c.point, size=c.size, label=c.label)}
    if not controls:
        return None
    explained = ()
    if node == "shop.packs":
        from .overlay_pages import purchase

        # Only refine the rail-only store warning. Never cover an actual offer or an X.
        popup = obs.once(purchase)
        if popup and (popup.facts.get("reason") != "store_product_grid" or popup.controls):
            return None
        if store_grid(obs.rows, frame=obs.frame):
            rail = {"限时商品包", "卡牌包", "外观自定义", "传奇商店", "每日超能包",
                    "限时钜惠", "专享特惠", "新手专属", "热销", "货币"}
            limit = action_layout(obs.frame).active_left + .32 * action_layout(obs.frame).active_width
            explained = tuple(r for r in obs.rows if compact(r.get("text")) in rail
                              and r.get("box") and r["box"][0] < limit)
    return PageRead((node,), dict(obs.once(_wallet), nav_node=node, subpage=node), controls, explained)


@lru_cache(maxsize=8)
def build_portal_page_pack(root=None):
    pages = tuple(PageSpec(name, partial(_read, node, root=root), rotating=True,
                           modal=name == "shop_packs",
                           covers=frozenset({"purchase"} if name == "shop_packs" else {"menu"}))
                  for name, node in PORTALS.items())
    return PagePack("portals", pages, "Exit-only anchors on verified menu surfaces")
