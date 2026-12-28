"""Use a measured display white for menu controls, retaining the original OCR and risk evidence."""
from __future__ import annotations

from dataclasses import replace
import re

import cv2
import numpy as np

from ..currency_guard import has_blue_token_pixels
from ..popup_vision import is_modal_top_bar_dimmed
from ..screen_evidence import back_arrow_point, center, compact
from ..screen_risk import CRITICAL, SPEND, spend_text, store_grid
from ..viewport import action_layout, bind_capture, capture_overlay
from .evidence import Observation, Risk, RiskReport, purchase_visual
from .page_rois import MODAL_GUARD_ROIS


def menu_pixels(frame):
    """Require the back chevron, dark ink and independent white regions on the active surface.

    This is a channel gain only. A modal, tinted artwork or system handle cannot provide a
    reference. Never swap channels or modify the source used by the catalog and gateway.
    """
    layout = action_layout(frame)
    if not layout:
        return frame
    view = frame[:, layout.active_left:layout.active_right]
    # Test the two possible back corners before the more expensive distribution checks.
    top = view[:60, :max(140, layout.safe_inset_left+100)]
    if not top.size or not 145 <= int(top[:, :, 2].max()) < 250:
        return frame
    sample = view[::4, ::4]
    b, g, r = peak = tuple(int(x) for x in sample.max(axis=(0, 1)))
    if (not 110 <= b <= g+3 or not g <= r+3 or b < .63*r or g < .78*r or r >= 250
            or int(sample.min(axis=(0, 1)).max()) > 14 or is_modal_top_bar_dimmed(frame, bgr=True)):
        return frame
    ceiling = cv2.inRange(view, (0, 0, 0), peak)
    if cv2.countNonZero(ceiling) != ceiling.size:
        return frame
    bright = cv2.inRange(view, (b-4, g-4, r-4), peak)
    h, w = bright.shape
    if (cv2.countNonZero(bright[:h//5, :w//4]) < 256
            or cv2.countNonZero(bright[:h//4, 3*w//4:]) < 48
            or cv2.countNonZero(bright[h//3:]) < 128
            or cv2.countNonZero(bright) > h*w//4):
        return frame
    curve = np.rint(np.arange(256, dtype=np.float32)[:, None] * (255/np.asarray(peak, np.float32)))
    adjusted = cv2.LUT(frame, curve.clip(0, 255).astype(np.uint8).reshape(256, 1, 3))
    bind_capture(adjusted, layout=layout, overlay=capture_overlay(frame))
    return adjusted if back_arrow_point(adjusted) else frame


def menu_observation(obs: Observation) -> Observation:
    adjusted = menu_pixels(obs.frame)
    if adjusted is obs.frame or purchase_visual(obs.frame) or purchase_visual(adjusted):
        return obs
    return replace(obs, frame=adjusted)


_PROMPT = re.compile(
    r"确认|确定|取消|是否|支付|付款|充值确认|立即购买|花费|消耗|补票|买票|补油|加油|补充油量|"
    r"观看广告|看广告|广告|兑换|售价|订阅|付费|授权|验证码|重试|登录|"
    r"CONFIRM|CANCEL|PURCHASE|BUY|REFILL|PAYNOW|WATCHAD|USD|CNY|EUR"
)
_MONEY = re.compile(r"[¥￥$€]\s*\d|\d\s*[元円]|(?:支付|付款)(?:密码|方式|订单|成功|失败)|收银台")
_DECISION = re.compile(r"确认购买|确定购买|是否购买|确认支付|确认付款|确认充值|是否充值|请输入验证码|支付密码|收银台|(?:支付|付款)(?:密码|方式|订单)")
_CLOSE_TARGETS = frozenset({"X", "×", "✕", "关闭", "取消", "暂不", "不用了"})
_ART_TARGETS = frozenset({"预览赛事卡", "每日车辆战利品", "战利品卡片", "卡片预览"})
_ICON_TARGETS = _CLOSE_TARGETS | {"返回", "主页", "<", "🏠"}


def _two_buttons(frame, layout):
    """Detect a modal's pair of large aligned controls, including a dim white/lime pair."""
    l, t, r, b = layout.bounds_ltrb_to_canvas((130, 341, 1150, 638), "center", v_anchor="center")
    patch = frame[t:b, l:r]
    if not patch.size:
        return False
    white = cv2.inRange(patch, (110, 132, 140), (255, 255, 255))
    lime = cv2.inRange(patch, (0, 122, 92), (92, 255, 245))
    def blocks(mask):
        solid = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((9, 25), np.uint8))
        return [(x, y+h/2, w, h) for x, y, w, h, n in cv2.connectedComponentsWithStats(solid)[2][1:].tolist()
                if y+h < mask.shape[0] and 115 <= w <= 470 and 30 <= h <= 149 and w > 2*h and n > w*h*.48]
    middle = (r-l)/2
    return any(x+w <= middle+32 and a >= middle-32 and abs(y-cy) < min(h, bh)*.35
               and min(w, bw) > .55*max(w, bw) for x, y, w, h in blocks(white)
               for a, cy, bw, bh in blocks(lime))


def navigation_modal(obs, *, exit_only=False):
    """Foreground vetoes only. Bright poster copy and car badges do not define a dialog."""
    if (layout := action_layout(obs.frame)) is None:
        return True
    lines = spend_text(obs.rows, frame=obs.frame)
    text = obs.text.upper() + "|" + lines
    if CRITICAL.search(text) or _DECISION.search(lines) or "此包内可能包含的物品" in text or "掉落几率" in text:
        return True
    dim = is_modal_top_bar_dimmed(obs.frame, bgr=True)
    grid = not dim and store_grid(obs.rows, frame=obs.frame)
    if _MONEY.search(lines) and not grid and not (exit_only and not dim):
        return True
    # Distinguish a centered pack preview or system cashier from priced cards in a flat grid.
    for row in obs.rows:
        value = compact(row.get("text"))
        if value not in {"购买商品包", "支付", "付款"}:
            continue
        pt = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        if not pt or dim or abs(pt[0] - layout.canvas_width/2) < .24*layout.active_width:
            return True
    return dim and bool(_two_buttons(obs.frame, layout) or purchase_visual(obs.frame)
                        or _PROMPT.search(text) or modal_token_price(obs)
                        or any(compact(row.get("text")) in {"购买", "充值", "补充", "解锁", "升星", "刷新", "价格"}
                               for row in obs.rows))


def navigation_blocked(seen):
    """Only an actual modal, a critical conflict or an unknown view prevents menu navigation."""
    return bool(seen.spec and (seen.spec.hazard or seen.spec.modal)) or seen.obs.once(navigation_modal)


def button_risk(obs, point, *, size=None, label="", compact_icon=False, artwork=False):
    """Inspect only the proposed contact, without reclassifying the entire screen."""
    frame = obs.frame
    layout = action_layout(frame)
    if not layout:
        return True
    x, y = point
    if not layout.active_left <= x < layout.active_right or not 0 <= y < layout.canvas_height:
        return True
    compact_icon = compact_icon or label in _ICON_TARGETS
    scale = max(layout.canvas_height/720, layout.active_width/1280)
    w, h = size or (120, 44)
    if compact_icon:
        dx, dy = min(40, w//2+4), min(34, h//2+4)
    else:
        dx, dy = max(round(80*scale), w//2+8), max(round(34*scale), h//2+4)
    if (box := capture_overlay(frame)) and box[0] < x+dx and box[2] > x-dx and box[1] < y+dy and box[3] > y-dy:
        return True
    # A blue painted tile is not a token. Its own artwork/garage recognizer is
    # responsible for the positive identity; price or action text still vetoes.
    roi = (x-dx, y-dy, 2*dx, 2*dy) if artwork or compact_icon else _button_face(frame, x, y, dx, dy)
    l, t, rw, rh = roi
    for word in obs.evidence.words:
        if (word.x-word.width/2 >= l+rw or word.x+word.width/2 <= l
                or word.y-word.height/2 >= t+rh or word.y+word.height/2 <= t):
            continue
        text = compact(word.text).upper()
        if text == label and label in _CLOSE_TARGETS | {"领取", "领取奖励", "自动领取", "领奖", "重试", "重新连接"}:
            continue
        if SPEND.search(text) or _PROMPT.search(text) or re.search(r"元|円|领取|解锁|升星|价格|订阅|费用|付费|补充|刷新|[+＋]", text):
            return True
        if re.search(r"\d", text) and not artwork:
            return True
    if artwork:
        return False
    if has_blue_token_pixels(frame, roi, step_x=3, step_y=3, min_hits=5)[0]:
        return True
    patch = frame[max(0,t):t+rh, max(0,l):l+rw]
    blue, green, red = np.moveaxis(patch.astype(np.int16), 2, 0)
    token = (blue >= 105) & (blue-red >= 80) & (blue-green >= 28) & (red < 63)
    return bool(cv2.erode(token.astype(np.uint8), np.ones((6, 6), np.uint8)).any())


def _button_face(frame, x, y, dx, dy):
    l, t = max(0, x-dx), max(0, y-dy)
    patch = frame[t:y+dy, l:x+dx]
    b, g, r = np.moveaxis(patch.astype(np.int16), 2, 0)
    lime = (g >= 110) & (r >= 90) & (g+10 >= r) & (g-b > 69)
    white = (b >= 110) & (g >= 135) & (r >= 140) & (b >= .62*r) & (g >= .78*r)
    for face in (lime, white):
        mask = cv2.morphologyEx(face.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 9), np.uint8))
        for a, c, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:].tolist():
            if (w > dx and h >= .75*dy and area > w*h*.55 and
                    a+w*.2 < x-l < a+w*.8 and c+h*.25 < y-t < c+h*.75):
                return l+a+1, t+c+1, w-2, h-2
    return l, t, patch.shape[1], patch.shape[0]


_TOKEN_PRICE = re.compile(r"\d(?:蓝币|代币|TOKENS?)|(?:蓝币|代币|TOKENS?)[:：]?\d")


def modal_token_price(obs: Observation) -> bool:
    """A token amount in a dialog cannot be scoped away as background navigation copy."""
    layout = action_layout(obs.frame)
    if not layout:
        return False
    regions = [area for roi in MODAL_GUARD_ROIS if (area := roi.project(layout, obs.frame.shape))]
    rows = [row for row in obs.rows
            if (pt := center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height))
            and any(l <= pt[0] < r and t <= pt[1] < b for l, t, r, b in regions)]
    return bool(_TOKEN_PRICE.search(spend_text(rows, frame=obs.frame)))


def navigation_risk(seen, target):
    """A page-confirmed control is scoped to its own face. Launch uses a separate permit."""
    obs, label = seen.obs, compact(target.label).upper()
    if not action_layout(obs.frame) or seen.read.provisional or seen.spec is None:
        return seen.risk
    if (seen.page == "league_change" and seen.spec.modal and not seen.spec.hazard
            and label == "确定" and target == seen.read.controls.get(label)):
        # The rank reader proved this one caption. Keep all other text and the original pixels.
        body = replace(obs, rows=tuple(row for row in obs.rows if compact(row.get("text")) != label))
        if (len(body.rows) != len(obs.rows) - 1 or seen.raw.level > Risk.ASK or navigation_modal(body)
                or button_risk(body, target.point, size=target.size, label=label)):
            return RiskReport(Risk.DIALOG, ("unsafe_control",))
        return seen.risk
    if ((seen.page == "notice" and seen.facts.get("kind") == "continue_playing"
         and label in {"继续游戏", "继续游玩"} and target == seen.read.controls.get("关闭"))
            or (seen.page == "server_error" and seen.facts.get("code") == "no_opponents"
                and label == "确定" and target == seen.read.controls.get("X"))):
        # These readers verify the full dialog body. Ignore only their own safe CTA.
        local = replace(obs, rows=tuple(row for row in obs.rows if compact(row.get("text")) != label))
        if (_two_buttons(obs.frame, action_layout(obs.frame)) or purchase_visual(obs.frame)
                or button_risk(local, target.point, size=target.size, label=label)):
            return RiskReport(Risk.DIALOG, ("unsafe_control",))
        return seen.risk
    close = label in _CLOSE_TARGETS
    shop = seen.page == "shop.pack_detail" or seen.facts.get("nav_node") == "shop.pack_detail"
    decline = (seen.page in {"offer", "triple_offer"} and target == seen.read.controls.get("错失机会")
               and label in {"放弃", "错失机会"})
    if not close and not decline and (shop or obs.once(navigation_modal)):
        from .overlay_pages import clipped_trade_continue

        if (shop or seen.page != "receipt" or label != "继续" or target != seen.read.controls.get(label)
                or target != obs.once(clipped_trade_continue)):
            return RiskReport(Risk.DIALOG, ("purchase_panel",))
    if not close and not decline and (seen.spec.hazard or seen.spec.modal):
        return seen.risk
    tile = (seen.page in {"home", "hub"} and target.point[1] >= obs.frame.shape[0]-120)
    artwork = label in _ART_TARGETS or tile or seen.page == "hub"
    if button_risk(obs, target.point, size=target.size, label=label, artwork=artwork, compact_icon=tile):
        return RiskReport(Risk.DIALOG, ("unsafe_control",))
    if decline:
        return seen.risk
    return RiskReport(Risk.CLEAR, ())


def hub_ticket_conflict(obs, images=None):
    """A printed nonzero ticket is a veto even when artwork or a second OCR row suggests zero."""
    layout = action_layout(obs.frame)
    if not layout:
        return True
    area = layout.bounds_ltrb_to_canvas((120, 148, 470, 257), "left")
    badge = None
    for word in obs.evidence.region(area, 0):
        value = compact(word.text)
        if re.search("天|小时|分钟|分|秒|战利品", value):
            continue
        if re.fullmatch(r"[今令又A票]?\d{1,3}", value) and not re.fullmatch(r"[今令又A票]?0", value):
            # A clipped pictogram can produce a tiny numeral, or a prefix merged into the zero.
            # Require the complete icon AND digit at that very position, never ignore a standalone fare.
            if images is None or word.score >= .90 or not value.isdigit():
                return True
            from ..daily_event_screen import template_peak
            if badge is None:
                badge = template_peak(obs.frame, images / "daily_loot", "hub_zero", area, unique_above=.94)
            if not badge or badge.score < .94:
                return True
            x, y, w, h = badge.box
            if x < word.x < x+w and y < word.y < y+h:
                if word.x < x+.52*w and word.height < .3*h:
                    continue
                if word.x > x+.55*w and re.fullmatch(r"\d0", value):
                    continue
            return True
    return False
