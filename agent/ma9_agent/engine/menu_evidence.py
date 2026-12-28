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
_BARE_ACTION = re.compile(r"购买|充值|价格[:]?|开通|补充|刷新")
_CARD_BADGE_ACTION = re.compile(r"解锁|升星")
_TICKET_TIMER = re.compile(r"\d{1,2}\s*[分秒]|\d{1,2}:\d{2}")
_TICKET_RATIO = re.compile(r"\d{1,2}\s*/\s*\d+\+?")
_TEXT_NAV = frozenset({"进入", "比赛", "继续", "下一步", "选择", "CONTINUE", "NEXT", "ENTER"})
_BANNER = re.compile("广告|兑换|登录|重试")


def _is_ticket_regen_hud(row, rows, layout, dim: bool) -> bool:
    """Allow passive upper-right ticket regen HUD '补充' only on bright frames with right-adjacent timer/tickets."""
    if dim:
        return False
    box = row.get("box")
    if not box or len(box) != 4:
        return False
    bx, by, bw, bh = box
    if bw <= 0 or bh <= 0:
        return False
    cx, cy = bx + bw / 2.0, by + bh / 2.0
    hud_left = max(layout.active_left + layout.active_width * 0.45, layout.x_to_canvas(580, "right"))
    hud_right = min(layout.active_right, layout.canvas_width - layout.safe_inset_right)
    hud_top = layout.y_to_canvas(60, "top")
    hud_bottom = max(layout.y_to_canvas(245, "top"), layout.y_to_canvas(235, "stretch"))
    if not (hud_left <= cx <= hud_right and hud_top <= cy <= hud_bottom):
        return False
    scale = max(layout.canvas_height / 720.0, layout.active_width / 1280.0)
    max_dx = 440.0 * scale
    neighbors = []
    for other in rows:
        if other is row:
            continue
        obox = other.get("box")
        if not obox or len(obox) != 4:
            continue
        ox, oy, ow, oh = obox
        if ow <= 0 or oh <= 0:
            continue
        dx = ox - (bx + bw)
        ocy = oy + oh / 2.0
        if -6.0 * scale <= dx <= max_dx and abs(ocy - cy) <= max(bh, oh, 24.0) * 0.9:
            neighbors.append((ox, compact(other.get("text"))))
    if not neighbors:
        return False
    neighbors.sort(key=lambda item: item[0])
    for _, otext in neighbors:
        if _TICKET_TIMER.search(otext) or _TICKET_RATIO.search(otext):
            return True
    merged_right = "".join(otext for _, otext in neighbors)
    return bool(_TICKET_TIMER.search(merged_right) or _TICKET_RATIO.search(merged_right))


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


def navigation_modal(obs):
    """Use dialog geometry for ambiguous copy. Payments and account conflicts stay explicit."""
    layout = action_layout(obs.frame)
    if not layout or purchase_visual(obs.frame) or _two_buttons(obs.frame, layout):
        return True
    # OCR order can place a rank from one car next to a stray 元 on a different card.
    # A currency suffix has to belong to the same line or to an unlocated risk fragment.
    lines = spend_text(obs.rows, frame=obs.frame)
    text = obs.text.upper() + "|" + lines
    grid = store_grid(obs.rows, frame=obs.frame)
    dim = is_modal_top_bar_dimmed(obs.frame, bgr=True)
    if (CRITICAL.search(text) or "此包内可能包含的物品" in text or "掉落几率" in text
            or "购买商品包" in text and (not grid or dim)
            or re.search(r"\d[元円]", lines) or _PROMPT.search(text if dim else _BANNER.sub("", text))):
        return True
    for row in obs.rows:
        text = compact(row.get("text")).upper()
        bare_action = bool(_BARE_ACTION.fullmatch(text)) and not (
            text == "补充" and _is_ticket_regen_hud(row, obs.rows, layout, dim)
        )
        if text == "购买商品包" or (not grid and (
                bare_action or (dim and _CARD_BADGE_ACTION.fullmatch(text)) or re.search(r"[¥￥$€]\s*\d|\d\s*[¥￥$€]", text))):
            return True
        if len(row.get("box") or ()) != 4 and (SPEND.search(text) or "价格" in text):
            return True
    return False


def navigation_blocked(seen):
    """Background offers do not grant or forbid a gesture. Never waive an active decision."""
    return (seen.risk.level >= Risk.DIALOG or bool(seen.spec and (seen.spec.hazard or seen.spec.modal))
            or seen.obs.once(navigation_modal))


def button_risk(obs, point, *, size=None):
    """Inspect the whole button, including weak numeric fragments and a blue token without a label."""
    frame = obs.frame
    layout = action_layout(frame)
    if not layout or obs.once(navigation_modal):
        return True
    x, y = point
    scale = max(layout.canvas_height/720, layout.active_width/1280)
    dx, dy = round(112*scale), round(36*scale)
    if size is not None:
        dx = max(dx, round(size[0]/2 + 20*scale))
        dy = max(dy, round(size[1]/2 + 5*scale))
    if not layout.active_left <= x < layout.active_right or not 0 <= y < layout.canvas_height:
        return True
    if (box := capture_overlay(frame)) and box[0] < x+dx and box[2] > x-dx and box[1] < y+dy and box[3] > y-dy:
        return True
    for word in obs.evidence.words:
        if abs(word.x-x) > dx + word.width/2 or abs(word.y-y) > dy + word.height/2:
            continue
        text = compact(word.text).upper()
        if SPEND.search(text) or _PROMPT.search(text) or re.search(r"\d|元|领取|解锁|升星|价格|订阅|费用|付费|[+＋]", text):
            return True
    # Text vetoes span the surrounding region. Measure icon pixels inside the
    # physical face so the adjacent blue card artwork is not read as a token.
    roi = _button_face(frame, x, y, dx, dy)
    if has_blue_token_pixels(frame, roi, step_x=3, step_y=3, min_hits=5)[0]:
        return True
    l, t, w, h = roi
    patch = frame[t:t+h, l:l+w]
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
    """Scope only a positively located, non-spending text action. Never used for a race start."""
    obs = seen.obs
    label = compact(target.label).upper()
    shop = seen.page == "shop.packs" or seen.facts.get("nav_node") == "shop.packs"
    if (seen.page == "shop.pack_detail" or seen.facts.get("nav_node") == "shop.pack_detail"):
        return RiskReport(Risk.DIALOG, ("purchase_panel",))
    if ((label not in _TEXT_NAV and not (shop and label in {"免费", "卡牌包", "限时商品包", "多人游戏", "特殊赛事"}))
            or seen.spec.modal or seen.spec.hazard or seen.read.provisional
            or not action_layout(obs.frame) or "purchase_panel" in seen.raw.words and not shop):
        return seen.risk
    if not any(w.text.upper() == label and w.score >= .8 and
               max(abs(a-b) for a, b in zip(w.point, target.point)) <= 12 for w in obs.evidence.words):
        return seen.risk
    if button_risk(obs, target.point, size=target.size):
        return RiskReport(Risk.DIALOG, ("unsafe_control",))
    if seen.risk.level >= Risk.NOUN and modal_token_price(obs):
        return seen.risk
    # The red trade token on an earned blueprint often reads as £. The button
    # check above still rejects it locally, and START_RACE always uses raw risk.
    if not shop and any(s in seen.risk.words for s in ("¥", "￥", "$", "€")) and seen.risk.level >= Risk.OFFER:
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
