"""Use a measured display white for menu controls, retaining the original OCR and risk evidence."""
from __future__ import annotations

from dataclasses import replace
import re

import cv2
import numpy as np

from ..currency_guard import has_blue_token_pixels
from ..screen_evidence import back_arrow_point, center, compact, confidence
from ..screen_risk import CRITICAL, SPEND, spend_text, store_grid
from ..viewport import action_layout, bind_capture, capture_canvas, capture_overlay
from .evidence import Observation, PageRead, Risk, RiskReport, assess_risk, purchase_visual
from .page_rois import MODAL_GUARD_ROIS, PAGE_ROI_TABLE


def extract_garage_total_cars_from_texts(texts, frame=None) -> int | None:
    """Only accept an explicit label or a confident integer in the left counter slot."""
    layout = action_layout(frame) if frame is not None else None
    if frame is not None:
        h, w = frame.shape[:2]
        left = layout.active_left if layout else 0
        width = layout.active_right - left if layout else w
    counts = set()
    for word in ([texts] if isinstance(texts, str) else texts):
        if isinstance(word, dict):
            text = compact(word.get("text"))
            point = center(word.get("box"))
            score = confidence(word, 1. if not point else 0.)
        elif isinstance(word, str):
            text, point, score = compact(word), None, 1.
        else:
            text, point, score = word.text, word.point, word.score
        if score < .90:
            continue
        located = frame is not None and point is not None
        if located and not (.04 * width <= point[0]-left <= .23 * width and .022*h <= point[1] <= .075*h):
            continue
        label = re.fullmatch(r"(?:车库(?:总车数|车辆)?|车辆总数|拥有车辆|总车数)[:：]?([1-9]\d{0,2})辆?", text)
        if label:
            counts.add(int(label[1]))
        elif located and score >= .97 and re.fullmatch(r"[1-9]\d{0,2}", text):
            counts.add(int(text))
    return next(iter(counts)) if len(counts) == 1 and 3 <= min(counts) <= 350 else None


def home_garage_total(seen):
    if (seen.page == "home" or seen.page == "menu" and str(seen.facts.get("nav_node")).startswith("home.")):
        if not seen.read.provisional and seen.risk.level == seen.raw.level == Risk.CLEAR:
            return extract_garage_total_cars_from_texts(seen.obs.evidence.words, seen.obs.frame)
    return None


def complete_hub_crops(frame, rects):
    """Keep the modal crop from reading the top strokes of a card title as a second price."""
    layout = action_layout(frame)
    if not layout:
        return rects
    body = next(a for a in MODAL_GUARD_ROIS if a.name == "modal_body").project(layout, frame.shape)
    cards = next(a for a in PAGE_ROI_TABLE["hub"].rois if a.name == "hub_cards").project(layout, frame.shape)
    if not body or not cards or body not in rects or cards not in rects:
        return rects
    # Extend into the already covered card band. Preserve every guard pixel and OCR veto.
    if cards[0] <= body[0] < body[2] <= cards[2] and cards[1] < body[3] < cards[3]:
        return tuple((*body[:3], cards[3]) if r == body else r for r in rects)
    return rects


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
            or int(sample.min(axis=(0, 1)).max()) > 14):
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
_MONEY = re.compile(r"[¥￥$€]\s*\d|\d\s*[元円]")
_CHECKOUT = re.compile(r"(?:支付|付款)(?:密码|方式|订单|成功|失败)|收银台")
_DECISION = re.compile(r"确认购买|确定购买|是否购买|确认支付|确认付款|确认充值|是否充值|请输入验证码|支付密码|收银台|(?:支付|付款)(?:密码|方式|订单)")
_SHOP_DECISION = re.compile(r"确认|确定|取消|是否|支付|付款|花费|消耗|不足|立即购买|验证码|CONFIRM|CANCEL|PAYNOW|SPEND")
_CLOSE_TARGETS = frozenset({"X", "×", "✕", "关闭", "取消", "暂不", "不用了"})
_ART_TARGETS = frozenset({"预览赛事卡", "每日车辆战利品", "战利品卡片", "卡片预览"})
_ICON_TARGETS = _CLOSE_TARGETS | {"返回", "主页", "<", "🏠"}


def _two_buttons(frame, layout, *, centered=False):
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
               and min(w, bw) > .55*max(w, bw)
               and (not centered or abs((x+a+bw)/2-middle) <= .3*min(w, bw))
               for x, y, w, h in blocks(white)
               for a, cy, bw, bh in blocks(lime))


_TITLE = re.compile(
    r"购买商品包|收银台|补充(?:活动)?(?:门票|票券|油量|燃料|燃油|汽油)|补满票券|购买(?:票券|燃料)|票数不足|燃料不足|"
    r"补票|补油|加油|支付|付款|此包内可能包含的物品|掉落几率"
)


def _gallery_poster(obs):
    """Require a carousel or a measured entry face before treating prices as poster copy."""
    from .gallery_semantics import carousel_slots, footer_faces, loot_heading

    if "可领取" in obs.text:
        return False
    if "进入" in obs.text:
        if not loot_heading(obs):
            return False
        faces = footer_faces(obs.frame)
        if len(faces) != 1:
            return False
        x, y, w, h = faces[0]
        return obs.evidence.unique((x, y, x+w, y+h), {"进入"}, .85) is not None
    return ("每日赛事" in obs.text or "精选奖励" in obs.text) and len(obs.once(carousel_slots)) >= 2


def _decision_area(layout):
    return layout.bounds_ltrb_to_canvas((360, 190, 920, 580), "center", v_anchor="center")


def _foreground(obs: Observation) -> bool | None:
    """Cache only frame evidence. None means a standalone price still needs page context."""
    if CRITICAL.search(obs.text.upper()):
        return True
    layout = action_layout(obs.frame)
    if not layout:
        return False
    raw = spend_text(obs.rows, frame=obs.frame)
    if purchase_visual(obs.frame) or _CHECKOUT.search(raw):
        return True
    bounds = layout.bounds_ltrb_to_canvas((210, 75, 1070, 606), "center", v_anchor="center")
    rows = [row for row in obs.rows
            if (pt := center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height))
            and bounds[0] <= pt[0] < bounds[2] and bounds[1] <= pt[1] < bounds[3]]
    lines = spend_text(rows, frame=obs.frame)
    if _DECISION.search(lines) or any(_TITLE.fullmatch(compact(r.get("text")).rstrip(":：")) for r in rows):
        return True
    decision = _decision_area(layout)
    confirm = any(w.text.upper() in {"确认", "确定", "CONFIRM"} for w in obs.evidence.region(decision, .75))
    money = _MONEY.search(raw)
    if confirm and (money or SPEND.search(lines) or re.search("兑换|订阅|付费|售价|USD|CNY|EUR", lines)):
        return True
    if store_grid(obs.rows, frame=obs.frame):
        from ..popup_vision import modal_close_evidence

        # The rail shifts the shelf buttons to the right. A dialog stays centered
        # even when its captions are unreadable and the rail is still visible.
        return bool(_SHOP_DECISION.search(obs.text+"|"+raw) or modal_close_evidence(obs.frame).candidate
                    or re.search("悬浮窗|系统通知栏|控制中心", obs.text)
                    or _two_buttons(obs.frame, layout, centered=True))
    if _two_buttons(obs.frame, layout):
        lines = spend_text([row for row in rows if row["box"][1] >= bounds[1]+60], frame=obs.frame)
        price = layout.roi_xywh_to_canvas((660, 370, 420, 235), "center", v_anchor="center")
        return bool(confirm or money or _PROMPT.search(lines) or _MONEY.search(lines) or _TOKEN_PRICE.search(lines)
                    or re.search("购买|蓝币|充值|补充|买入", lines) or has_blue_token_pixels(obs.frame, price)[0])
    return None if money else False


def positive_spend_modal(obs_or_seen, *, exit_only: bool = False) -> bool:
    """Scope only standalone amounts. Keep the original rows intact for the contact check."""
    obs = getattr(obs_or_seen, "obs", obs_or_seen)
    foreground = obs.once(_foreground)
    if foreground is not None:
        return foreground

    page = getattr(obs_or_seen, "page", None)
    if page in {"receipt", "rank_receipt"}:
        return True
    layout = action_layout(obs.frame)
    l, t, r, b = _decision_area(layout)
    from .gallery_background import clipped_timer
    poster = page in (None, "daily_gallery") and obs.once(_gallery_poster)
    description_end = layout.y_to_canvas(455, "bottom")
    rows = []
    for row in obs.rows:
        pt = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        core = pt and l <= pt[0] < r and t <= pt[1] < b
        if (pt and exit_only and not core) or any(row is r for r in obs.once(clipped_timer)):
            continue
        if pt and 140 <= pt[1] < description_end and (poster or page == "rewards"):
            continue
        # A faint unit on a vehicle card must not turn a neighbouring score into a price.
        text = compact(row.get("text"))
        if confidence(row) < .75 and (text in {"元", "円"} or not core and re.fullmatch(r"\d+[元円]", text)):
            continue
        rows.append(row)
    return bool(_MONEY.search(spend_text(rows, frame=obs.frame)))


navigation_modal = positive_spend_modal


def trial_poster_tail(rows, frame):
    """Explain only the wrapped narrative verb. Keep the token noun and all raw evidence."""
    from ..popup_vision import modal_close_evidence
    from .gallery_semantics import carousel_slots
    from .gallery_ticket import _TRIAL_INTRO

    layout = action_layout(frame)
    if not layout or not layout.is_ultrawide or capture_overlay(frame):
        return None
    obs = Observation(0, 0., frame, tuple(rows))
    parts = [r for r in rows if re.search("蓝币|购买", compact(r.get("text")))]
    if (len(parts) != 2 or any(confidence(r) < .97 or not center(r.get("box"), max_width=layout.canvas_width,
                                                               max_height=layout.canvas_height) for r in parts)
            or "".join(compact(r["text"]) for r in parts).rstrip("。.") != _TRIAL_INTRO
            or "做好购买准备" not in compact(parts[1]["text"])):
        return None
    x, y, w, h = parts[0]["box"]
    a, b, width, height = parts[1]["box"]
    if (not 20 <= h <= 46 or not .7*h <= height <= 1.35*h or abs(a-x) > h/2
            or not .65*h <= b-y <= 1.45*h or not 14*h <= w <= 30*h or not 3*h <= width <= 14*h
            or not layout.active_left <= x < x+w < layout.active_left+.7*layout.active_width
            or not 220 <= y < b+height <= 420
            or not any(t.text.endswith("试驾赛事") and t.score >= .9 and x <= t.x <= x+w
                       and h < y-t.y < 3*h for t in obs.evidence.words)
            or not any(t.text == "精选奖励" and t.score >= .9 and t.x > x+w and 0 < y-t.y < 4*h
                       for t in obs.evidence.words)):
        return None
    if (assess_risk(rows, frame, explained=parts).level != Risk.CLEAR or navigation_modal(obs)
            or _two_buttons(frame, layout) or modal_close_evidence(frame).candidate
            or not back_arrow_point(frame) or len(carousel_slots(obs)) < 3):
        return None
    return parts[1]


def navigation_blocked(seen):
    """Only an actual modal, a critical conflict or an unknown view prevents menu navigation."""
    spec = getattr(seen, "spec", None)
    return bool(spec and (spec.hazard or spec.modal)) or navigation_modal(seen)


def card_overlay_risk(cover, box, point, size=(90, 56)):
    (x, y), (w, h) = point, size
    bx, by, bw, bh = box
    return (cover[0] < bx+bw and cover[2] > bx and cover[1] < by+bh and cover[3] > by
            or cover[0] < x+w//2 and cover[2] > x-w//2 and cover[1] < y+h//2 and cover[3] > y-h//2)


def vehicle_card_tap_risk(seen, card, point: tuple[int, int], *, size: tuple[int, int] = (90, 56)) -> bool:
    """Only a verified garage card can explain paint at the measured tap."""
    obs = getattr(seen, "obs", seen)
    if getattr(seen, "page", None) not in {"loot_garage", "daily_event_garage", "garage"}:
        return True
    layout = action_layout(obs.frame)
    if (not layout or navigation_blocked(seen) or (getattr(seen, "facts", None) or {}).get("price")
            or getattr(getattr(seen, "risk", None), "level", Risk.CLEAR) >= Risk.OFFER):
        return True
    (x, y), (w, h) = point, size
    box, cover = getattr(card, "box", None), capture_overlay(obs.frame)
    valid_box = isinstance(box, (tuple, list)) and len(box) == 4
    if (not layout.active_left <= x < layout.active_right or not 0 <= y < layout.canvas_height
            or min(size) < 2 or cover and (not valid_box or card_overlay_risk(cover, box, point, size))):
        return True
    fuel, capacity = getattr(card, "fuel", None), getattr(card, "capacity", None)
    if (card is not None and not getattr(card, "uncertain", True)
            and (getattr(card, "vehicle_id", None) or getattr(card, "title", None))
            and getattr(card, "reason", "") != "locked_or_upgrade" and type(fuel) is int
            and (fuel >= 1 or fuel == 0 and type(capacity) is int and capacity > 0)
            and valid_box):
        bx, by, bw, bh = box
        if bx <= x < bx+bw and by <= y < by+bh:
            bounds = x-w//2, y-h//2, x+w//2, y+h//2
            words = tuple(obs.evidence.region((bx, by, bx+bw, by+bh), 0))
            text = ("|".join(w.text for w in words) + "|" + "".join(w.text for w in words)).upper()
            return bool(SPEND.search(text) or _PROMPT.search(text)
                        or re.search(r"[¥￥$€£]|解锁|锁定|未拥有|缺少|钥匙|购买|充值|付费", text)
                        or _contact_risk(obs, bounds, "", artwork=True, preview=True))
    return button_risk(obs, point, size=size, artwork=True)


def button_risk(obs, point, *, size=None, label="", compact_icon=False, artwork=False, button_rect=None) -> bool:
    """Check one canvas XYWH face, or a compact contact box when no face is measurable."""
    frame = obs.frame
    layout = action_layout(frame)
    x, y = point
    if not layout or not layout.active_left <= x < layout.active_right or not 0 <= y < layout.canvas_height:
        return True
    icon = compact_icon or label in _ICON_TARGETS
    w, h = size or (132, 48)
    w, h = min(w, 64 if icon else 160), min(h, 52 if icon else 90)
    if button_rect is None and not (icon or artwork):
        button_rect = _button_face(frame, x, y)
    l, t, w, h = button_rect or (x-w//2, y-h//2, w, h)
    r, b = l+w, t+h
    if not (l <= x < r and t <= y < b):
        return True
    if (box := capture_overlay(frame)) and box[0] < r and box[2] > l and box[1] < b and box[3] > t:
        return True
    preview = artwork and button_rect is None
    if _contact_risk(obs, (l, t, r, b), label, artwork=artwork, preview=preview):
        return True
    roi = (l, t, w, h)
    # Navy tabs and card art share token chroma. A measured button always uses both checks.
    if not preview and has_blue_token_pixels(frame, roi, step_x=3, step_y=3, min_hits=5)[0]:
        return True
    patch = frame[max(0, t):b, max(0, l):r]
    blue, green, red = np.moveaxis(patch.astype(np.int16), 2, 0)
    token = (blue >= (225 if preview else 105)) & (blue-red >= 80) & (blue-green >= 28) & (red < 63)
    mask = token.astype(np.uint8)
    core = cv2.erode(mask, np.ones((6, 6), np.uint8), borderValue=0)
    if not preview or not core.any():
        return bool(core.any())
    ph, pw = mask.shape
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    for i in np.unique(labels[core != 0]):
        cx, cy, cw, ch, area = stats[i]
        if (cx > 0 and cy > 0 and cx+cw < pw and cy+ch < ph
                and 6 <= cw <= 38 and 6 <= ch <= 38 and 20 <= area <= 780):
            return True
    return False


def _contact_risk(obs, bounds, label, *, artwork, preview):
    local = []
    for word in obs.evidence.words:
        if not word.inside(bounds):
            continue
        text = compact(word.text).upper()
        if (artwork and text == "元" and word.score < .75 and not navigation_modal(obs)
                and not any(re.search(r"\d", other.text) and abs(other.y-word.y) <= max(word.height, other.height)
                            and abs(other.x-word.x) <= (word.width+other.width)/2 + 2*word.height
                            for other in obs.evidence.words)):
            continue
        if text == label and label in _CLOSE_TARGETS | {"领取", "稍后领取", "领取奖励", "自动领取", "领奖", "重试", "重新连接"}:
            continue
        local.append((word.x, text))
    text = "".join(value for _, value in sorted(local))
    if (SPEND.search(text) or _PROMPT.search(text)
            or re.search(r"元|円|领取|解锁|升星|价格|订阅|费用|付费|补充|刷新|[+＋]", text)
            or not preview and re.search(r"\d", text)
            or any(re.fullmatch(r"\d[\d.,，]*", value.removeprefix(label)) for _, value in local)):
        return True
    return False


def _button_face(frame, x, y):
    """Segment a flat button at the contact. Search margins never participate in the vote."""
    l, t = max(0, x-230), max(0, y-78)
    patch = frame[t:y+78, l:x+230]
    b, g, r = np.moveaxis(patch.astype(np.int16), 2, 0)
    lime = (g >= 110) & (r >= 90) & (g+10 >= r) & (g-b > 69)
    white = (b >= 110) & (g >= 135) & (r >= 140) & (b >= .62*r) & (g >= .78*r)
    gold = (r > 220) & (g > 165) & (b < 145) & (r > g)
    for face in (lime, white, gold):
        mask = cv2.morphologyEx(face.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 9), np.uint8))
        for a, c, w, h, area in cv2.connectedComponentsWithStats(mask)[2][1:].tolist():
            if (w >= 70 and 23 <= h <= 135 and area > w*h*.50 and
                    a < x-l < a+w and c < y-t < c+h):
                return l+a, t+c, w, h
    return None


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


def resolve_menu(seen, catalog):
    """A dim claim carousel can lose both its heading and the bright navigation bar."""
    obs = seen.obs
    gallery = catalog.pages.get("daily_gallery")
    if (not gallery or not (seen.page == "menu" or seen.note == "unknown")
            or seen.spec and (seen.spec.modal or seen.spec.hazard)
            or seen.risk.level != Risk.CLEAR or seen.raw.level != Risk.CLEAR
            or not obs.complete or obs.ocr_reused or obs.reused_from is not None or obs.frame is None
            or "活动" not in obs.text
            or re.search("TOUCHDRIVE|车辆选择|单人奖励|俱乐部奖励", obs.text)):
        return seen
    h, w = obs.frame.shape[:2]
    words = obs.evidence.words
    if not any(t.score >= .85 and .25*h < t.y < .55*h and t.x < w/2
               and re.search("活动规则|活动奖励", t.text) for t in words):
        return seen
    layout = action_layout(obs.frame)
    right = layout.active_right-layout.safe_inset_right if layout else w
    if not any(t.score >= .8 and right-.4*h < t.x < right-.05*h and .10*h < t.y < .25*h
               and re.fullmatch(r"\d{1,2}/10[+十]?", t.text) for t in words):
        return seen
    from .gallery_semantics import footer_faces

    # Measure the footers on the reference canvas only. Never rescale OCR or infer a tap.
    frame = obs.frame if layout else capture_canvas(obs.frame)[0]
    # Same card pitch as unlabelled_carousel, even when every timer has disappeared.
    height = frame.shape[0]
    faces = sorted((x, y) for x, y, _, _ in footer_faces(frame, gold=True))
    if not any(max(y1, y2, y3)-min(y1, y2, y3) < .04*height and .22*height < b-a < .31*height
               and abs(c-b-(b-a)) < .04*height
               for (a, y1), (b, y2), (c, y3) in zip(faces, faces[1:], faces[2:])):
        return seen
    raw = seen.raw if seen.page else assess_risk(obs.rows, obs.frame, visual=catalog.visual)
    if raw.level != Risk.CLEAR or navigation_modal(obs):
        return seen
    facts = dict(nav_node="daily.gallery", guide="可领取" in obs.text, loot_selected=False)
    read = PageRead(("claim_carousel",), facts, provisional=not layout, prefer_full_ocr=True)
    return replace(seen, page=gallery.name, spec=gallery, read=read, raw=raw, risk=raw, note="")


def passive_menu(seen):
    """Only ordinary navigation surfaces may supply a read-only waiting hint."""
    return (seen.page in {"home", "menu", "hub"} and seen.spec and not seen.spec.modal
            and not seen.spec.hazard and seen.raw.level == seen.risk.level == Risk.CLEAR
            and seen.facts.get("nav_node") in (None, "menu.subpage", "mp.hub")
            and not {"price", "tickets", "playable", "fuel", "cost_unconfirmed", "balance"} & seen.facts.keys()
            and not re.search("发车|开始比赛|购买|充值|商店|商城|支付|确认|是否|取消|门票|补油|兑换", seen.obs.text)
            and not navigation_modal(seen))


EVENT_BODY = re.compile("系列赛分数|我的评级分|赛季结束|段位奖励")

def _pending_menu(seen, target):
    """Shared chrome, including the free-pack banner, survives a page change."""
    obs = seen.obs
    layout = action_layout(obs.frame)
    if not layout.is_ultrawide:
        return False
    if re.search("新年挑战赛|试驾挑战特殊多人赛|特殊多人赛|试驾挑战|大师系列赛|"
                 "每日车辆战利品|精选奖励|选择参与此赛事", obs.text):
        return True
    top = layout.y_to_canvas(80, "top")
    if EVENT_BODY.search(obs.text):
        return not (target == seen.read.controls.get("返回") and seen.complete and not obs.ocr_reused
                    and obs.reused_from is None and seen.raw.level == seen.risk.level == Risk.CLEAR
                    and any(w.score >= .80 and w.y >= top and EVENT_BODY.search(w.text)
                            for w in obs.evidence.words))
    return not any(w.score >= .80 and w.y >= top and re.search(r"[一-龥A-Z]{2}", w.text.upper())
                   and w.text not in {"车辆选择", "每日赛事", "单人奖励", "俱乐部奖励", "活动规则", "免费包!"}
                   for w in obs.evidence.words)


def navigation_risk(seen, target):
    """A page-confirmed control is scoped to its own face. Launch uses a separate permit."""
    obs, label = seen.obs, compact(target.label).upper()
    layout = action_layout(obs.frame)
    if not layout or seen.read.provisional or seen.spec is None:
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
            or (seen.page == "connection_error" and seen.facts.get("network_retry") is True
                and seen.raw.level == Risk.CLEAR and label == "重试" and target == seen.read.controls.get(label))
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
    guide = seen.page == "daily_gallery" and seen.facts.get("guide") and target == seen.read.controls.get("关闭引导")
    if (not close or guide) and (shop or navigation_modal(seen)):
        return RiskReport(Risk.DIALOG, ("purchase_panel",))
    tile = seen.page in {"home", "hub"} and target.point[1] >= layout.y_to_canvas(600, "bottom")
    artwork = guide or label in _ART_TARGETS or tile or seen.page == "hub"
    face = target.box if seen.page == "daily_gallery" and target == seen.read.controls.get("战利品入口") else None
    if button_risk(obs, target.point, size=target.size, label=label, artwork=artwork, compact_icon=tile, button_rect=face):
        return RiskReport(Risk.DIALOG, ("unsafe_control",))
    if not close and (seen.spec.hazard or seen.spec.modal):
        return seen.risk
    if seen.page == "menu" and label in {"返回", "主页", "<"} and _pending_menu(seen, target):
        return seen.raw if seen.raw.level >= Risk.OFFER else RiskReport(Risk.OFFER, ("unconfirmed_menu",))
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


GIFT_TITLE = re.compile("希望[你您]喜欢|礼物|赠礼|好礼|节日来信|活动来信|活动说明|活动引导")

def gift_letter(obs):
    """Two independent text zones and a single safe white footer. Never explain away a price."""
    from ..screen_risk import receipt_control_veto
    from .overlay_pages import gift_safe
    layout = action_layout(obs.frame)
    if (not layout or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or not gift_safe(obs) or receipt_control_veto(obs.rows, obs.frame)):
        return None
    h = layout.canvas_height
    title = any(w.score >= .82 and w.y < .26*h and GIFT_TITLE.search(w.text) for w in obs.evidence.words)
    body = any(w.score >= .80 and .27*h < w.y < .81*h
               and re.search("运营团队|请领取|专属好礼|节日快乐|新年快乐|活动期间|活动奖励", w.text)
               for w in obs.evidence.words)
    btn = obs.button("继续", (930, 600, 1264, 704), anchor="right", v_anchor="bottom", threshold=.89)
    if (title and body and btn and _gift_footer(obs, layout, btn)
            and not button_risk(obs, btn.point, label=btn.label, size=btn.size)):
        return PageRead(("gift_letter",), {"kind": "gift_letter"}, {"继续": btn}, prefer_full_ocr=True)


def _gift_footer(obs, layout, btn):
    # Navy lettering on a white button differs from the black receipt caption.
    top = round(layout.y_to_canvas(610, "bottom"))
    if [w.text for w in obs.evidence.words if w.y >= top] != ["继续"]:
        return False
    mask = (obs.frame[top:].max(axis=2) >= 145).astype(np.uint8)
    solid = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((11, 25), np.uint8))
    if sum(n >= .003 * layout.canvas_height**2 for *_, n in cv2.connectedComponentsWithStats(solid)[2][1:]) != 1:
        return False
    x, y = btn.point
    dx, dy = round(.11*layout.canvas_height), round(.032*layout.canvas_height)
    return (obs.frame[y-dy:y+dy, x-dx:x+dx].min(axis=2) >= 205).mean() > .68
