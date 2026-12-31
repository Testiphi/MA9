"""Read-only targets shared by shop, mission and treasure workflows.

A target is measured on the full observation and is valid for comparison with
one consecutive observation only. No device operations or implicit purchases.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .currency_guard import has_blue_token_pixels, is_safe_settlement_button, is_strictly_safe_free_label
from .nav_index import PACK_FREE_BOUNDS, control_allowed, is_gold_yellow_button
from .popup_vision import star_notice_later
from .screen_evidence import Evidence, center, compact, merged, only
from .screen_risk import PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid
from .viewport import ViewportLayout, action_layout


@dataclass(frozen=True)
class Control:
    page: str
    kind: str
    point: tuple[int, int]
    layout: ViewportLayout
    identity: object = None

    def stable_with(self, previous: Control | None) -> bool:
        return bool(previous is not None and self.page == previous.page and self.kind == previous.kind
                    and self.identity == previous.identity and self.layout == previous.layout
                    and max(abs(x-y) for x, y in zip(self.point, previous.point)) <= 6)


class EarnedReveal:
    """One explicit animation skip, only within a caller-confirmed race result.

    Use consecutive observations from the settlement loop. The cards move,
    but the header and prompt must be stationary. No inferred tap on the art.
    """
    def __init__(self):
        self.previous = None
        self.used = False

    def observe(self, index, frame, rows, *, capture=None):
        from .currency_guard import is_forbidden_purchase_visual
        from .passive_screen import reward_reveal
        from .screen_risk import risk_words
        from .vision import stable_control

        previous, self.previous = self.previous, None
        if self.used or not reward_reveal(frame, rows) or risk_words(rows):
            return None
        words = Evidence.for_frame(rows, frame)
        prompt = only(w for w in words.words if w.text == "点击任意位置跳过")
        if (not prompt or len(words.words) != sum(bool(compact(w.get("text"))) for w in rows)
                or words.all_text.count("跳过") != 1
                or re.search("名人堂|选择|挑选|任选|获取|开包|解锁|消耗|付费|升级|二选|限时|前往", words.all_text)):
            return None
        layout = action_layout(frame)
        x, y = prompt.point
        # A blank transition can retain the OCR label for an instant. Require
        # light strokes on dark background across the whole prompt, allowing
        # the same warm white point as the other host controls.
        footer = frame[y-16:y+16, x-112:x+112]
        if footer.shape[:2] != (32, 224):
            return None
        bright = (footer.min(axis=2) >= 124) & (footer.max(axis=2) >= 160)
        if not .045 <= bright.mean() <= .53 or any(
                bright[:, start:start+56].mean() < .02 for start in range(0,224,56)):
            return None
        if (not control_allowed(frame, rows, prompt.point, pad_x=154, pad_y=40)
                or has_blue_token_pixels(frame, (x-148, y-27, 296, 54), min_hits=2)[0]):
            return None
        control = Control("reward.reveal", "skip", prompt.point, layout)
        self.previous = (index, control, frame.copy())
        if not previous or previous[0]+1 != index or not control.stable_with(previous[1]):
            return None
        frames = [previous[2], self.previous[2]]
        if capture is not None:
            fresh = capture()
            if action_layout(fresh) != layout or is_forbidden_purchase_visual(fresh):
                self.previous = None
                return None
            frames.append(fresh)
        for box, edge in (((484, 14, 312, 108), "top"), ((491, 636, 298, 55), "bottom"),
                          ((1012, 614, 253, 91), "bottom")):
            left, top, width, height = layout.roi_xywh_to_canvas(box, "center", v_anchor=edge)
            if not stable_control(frames, (top, left, width, height)):
                self.previous = None
                return None
        self.used, self.previous = True, None
        return control.point


def checked(frame, rows, obs, kind, point, identity=None, *, radius=(70, 26), close_modal=False):
    shop_grid = obs.node_id == "shop.packs" and kind in ("tab", "free")
    if not point or not control_allowed(frame, rows, point, pad_x=radius[0], pad_y=radius[1],
                                        shop_grid=shop_grid, close_modal=close_modal):
        return None
    return Control(obs.node_id, kind, tuple(map(round, point)), obs.layout or action_layout(frame), identity)


def _label(frame, rows, rect, *, min_hits=2):
    """Require every read in the button (including weak OCR) to agree with one label."""
    left, top, right, bottom = rect
    roi = (max(0, left), max(0, top), right-left, bottom-top)
    if has_blue_token_pixels(frame, roi, min_hits=min_hits)[0]:
        return ""
    return "".join(w.text for w in Evidence.for_frame(rows, frame).region(rect, 0.))


def _free_preview(frame, rows, layout, point):
    """Ignore only the shelf heading wholly outside the centred preview."""
    import numpy as np

    x, y = point
    l, t, right, bottom = layout.bounds_ltrb_to_canvas(PACK_FREE_BOUNDS, "center")
    bottom += layout.extra_height
    free = only(Evidence.for_frame(rows, frame).region((l, t, right, bottom), 0.))
    if (not free or free.text != "免费" or free.score < .90 or free.point != (x, y)
            or not is_strictly_safe_free_label(free.text)):
        return False
    face = frame[y-20:y+20, x-70:x+70]
    if not face.size:
        return False
    b, g, r = np.moveaxis(face.astype(np.int16), 2, 0)
    gold = (r >= 140) & (g >= 110) & (r-g >= 5) & (r-b >= 75)
    lime = (g >= 185) & (r >= 120) & (b <= 95) & (g-r >= 18) & (g-b >= 110)
    yellow = (gold.mean() >= .55 and not ((g > 145) & (g-r > 20)).any()
              and is_gold_yellow_button(frame, (x-70, y-20, x+70, y+20)))
    if (not (yellow or lime.mean() >= .55)
            or has_blue_token_pixels(frame, (l, t, right-l, bottom-t), step_x=1, step_y=1, min_hits=1)[0]):
        return False
    left, right = layout.x_to_canvas(40, "center"), layout.x_to_canvas(1240, "center")
    panel = []
    for row in rows:
        if not center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height):
            return False
        a, _, width, _ = row["box"]
        if compact(row.get("text")) == "购买商品包" and (a+width <= left or a >= right):
            continue
        panel.append(row)
    cues = merged(panel) + "|" + spend_text(panel, frame=frame)
    return not (SPEND.search(cues) or PRICE_OR_CONFIRMATION.search(cues)
                or re.search("付费|消费|收银台|订阅|续购|现金|钻石|CNY|USD", cues))


def reward_control(frame, rows, obs, *, allow_pack=False):
    """Recognize the white star notice, free pack preview and verified reward screens."""
    layout = action_layout(frame)
    if layout is None:
        return None
    if obs.node_id == "shop.pack_detail":
        if not allow_pack:
            return None
        point = obs.discovered.get("modal_free_point")
        title = obs.discovered.get("pack_title")
        if point and _free_preview(frame, rows, layout, point):
            return checked(frame, rows, obs, "pack", point, title, radius=(160, 50))
        # No guessed X. A cooldown or priced preview may only be dismissed at a visible X.
        return checked(frame, rows, obs, "close", obs.modal_close_x, title, close_modal=True)
    star = star_notice_later(frame, rows)
    if star is not None and star[0] is not None:
        return checked(frame, rows, obs, "later", star[0], star[1])
    if obs.node_id != "reward.reveal" or store_grid(rows, frame=frame):
        return None
    words = Evidence.for_frame(rows, frame)
    prompts = ("点击任意位置跳过", "点击任意位置继续", "点按任意位置继续")
    if "获得了以下卡牌" in words.all_text:
        from .engine.evidence import Observation
        from .engine.receipt_trade import card_pack_continue

        point = card_pack_continue(Observation(0, 0., frame, tuple(rows)))
        return Control(obs.node_id, "continue", point, layout, "卡牌包") if point else None
    if any(prompt in words.all_text for prompt in prompts):
        if SPEND.search(spend_text(rows, frame=frame)):
            return None
        prompt = only(w for w in words.words if w.score >= .84 and w.text in prompts)
        if prompt is None:
            return None
        point = layout.point_to_canvas((640, 664), "center", v_anchor="bottom")
        return checked(frame, rows, obs, "skip", point, prompt.text)
    # A stray Continue on another screen or a second competing target cannot authorize a click.
    word = only(w for w in words.words if w.text == "继续")
    if (word is None or word.score < .84 or word.x < layout.x_to_canvas(520, "center")
            or word.y < layout.y_to_canvas(560, "center")):
        return None
    check_rows = rows
    if SPEND.search(spend_text(rows, frame=frame)) or "交易价格" in words.all_text:
        from .engine.common_pages import _token_titles
        from .engine.evidence import Control as EngControl, Observation
        from .engine.receipt_trade import passive_trade_pairs, single_receipt_continue

        button = EngControl("继续", word.point, (140, 50))
        passive_obs = Observation(0, 0., frame, tuple(rows))
        if re.search(r"[¥￥$€元円]|充值|支付", passive_obs.text) or not single_receipt_continue(passive_obs, button):
            return None
        # Verify trade captions and amounts separately from isolated token award titles.
        titles = _token_titles(passive_obs)
        check_rows = [r for r in rows if not any(r is t for t in titles)]
        trades = passive_trade_pairs(Observation(0, 0., frame, tuple(check_rows)), is_passive=True, button=button)
        check_rows = [r for r in check_rows if not any(r is t for t in trades)]
        remaining = spend_text(check_rows, frame=frame)
        if SPEND.search(remaining) or PRICE_OR_CONFIRMATION.search(remaining):
            return None
    x, y = word.point
    label = _label(frame, check_rows, (x-70, y-25, x+70, y+25))
    if label == "继续" and is_safe_settlement_button(label):
        return checked(frame, check_rows, obs, "continue", word.point)
    return None


def free_pack(frame, rows, obs, tab, allowed):
    if (obs.node_id != "shop.packs" or tab not in allowed or obs.discovered.get("active_tab") != tab
            or "车手联会" in tab or "车联" in tab):
        return None
    buttons = obs.discovered.get("free_buttons", [])
    if not buttons:
        return None
    x, y = buttons[0]["center"]
    # The caller chooses the first card in visual order. A moving adjacent card resets the pair.
    label = _label(frame, rows, (x-80, y-22, x+80, y+22))
    if label != "免费" or not is_strictly_safe_free_label(label):
        return None
    return checked(frame, rows, obs, "free", (x, y), tab, radius=(80, 22))


def mission_claim(frame, rows, obs):
    claims = obs.discovered.get("claimable_missions", [])
    if not claims or obs.node_id not in ("missions.daily_goals", "missions.treasure"):
        return None
    x, y = claims[0]["center"]
    layout = action_layout(frame)
    if layout is None:
        return None
    rect = (x-85, y-24, x+65, y+24)
    if _label(frame, rows, rect) != "领取":
        return None
    button = (max(round(layout.x_to_canvas(960, "center")), x-70), max(155, y-20),
              min(layout.canvas_width-8, x+45), min(layout.canvas_height-8, y+20))
    # A passing highlight near the gold threshold can make a 1 px OCR shift
    # decide a claim. Require the normal button and both vertical margins.
    l, t, r, b = button
    if not all(is_gold_yellow_button(frame, (l, t+dy, r, b+dy)) for dy in (0, -4, 4)):
        return None
    return checked(frame, rows, obs, "claim", (x, y), compact(claims[0].get("label")), radius=(85, 24))


def milestone(frame, rows, obs):
    """Apply both hosts' label and icon guards even for optional milestone targets."""
    layout = action_layout(frame)
    if not layout:
        return None
    if obs.node_id == "home.club":
        if not obs.discovered.get("club_joined"):
            return None
        point = obs.discovered.get("club_milestone_point")
        area = layout.bounds_ltrb_to_canvas((920, 470, 1210, 600+layout.extra_height), "right")
        if any(re.search(r"购买|消费|点券|[¥￥$€£]", w.text)
               for w in Evidence.for_frame(rows, frame).region(area, 0.)):
            return None
        label = "领取"
    elif obs.node_id == "pass.rewards":
        point = obs.discovered.get("claim_all_point")
        label = "全部领取"
    else:
        return None
    if point:
        x, y = point
        if _label(frame, rows, (x-85, y-24, x+85, y+24)) == label:
            return checked(frame, rows, obs, "milestone", point, label, radius=(85, 24))
    return None


def random_toss(frame, rows, obs):
    """Only use a readable existing balance and the random control costing one coin."""
    data = obs.discovered
    count = data.get("random_coins")
    point = data.get("random_toss_point")
    if (obs.node_id != "season.treasure_hunt" or not data.get("ready") or not point
            or type(count) is not int or count <= 0):
        return None
    x, y = point
    label = _label(frame, rows, (x-70, y-25, x+70, y+25))
    if (not label.startswith("随机") or label.count("随机") != 1
            or re.search(r"获取|购买|跳过|前往|自选|兑换|广告|[¥￥$€£]", label)
            or re.findall(r"\d+", label) != ["1"]):
        return None
    return checked(frame, rows, obs, "toss", point, (count, data.get("lap_progress")))
