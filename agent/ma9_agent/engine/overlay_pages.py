"""Global modal overlays and channel splash pages (`PagePack("overlays")`)."""
from __future__ import annotations

from dataclasses import replace
import re

import cv2

from ..account_conflict import account_conflict_from_ocr
from ..mp_interruptions import (
    QUEUE_EMPTY, _blocked_control, _explicit_control, _match_error_x, empty_queue_notice, server_error_code,
)
from ..popup_model import CommonPopupKind as Kind, PopupActionKind as Action
from ..popup_marks import activity_notice
from ..popup_recognition import classify_common_popup
from ..popup_vision import club_milestone_token_rows, find_modal_pink_close_x, white_crosses
from ..screen_evidence import center, compact, merged, only
from ..screen_risk import CONFIRM_WORD, CRITICAL, PRICE_OR_CONFIRMATION, RECEIPT_OFFER, SPEND, spend_text, store_grid
from ..td_hud_reader import is_race_hud_alive
from ..track_recognizer import detect_mp_match_phase
from ..viewport import action_layout, capture_overlay, layout_of_frame, to_canvas_rgb
from .evidence import Control, Observation, PageRead, PageSpec, Risk, assess_risk, purchase_visual
from .menu_evidence import button_risk, positive_spend_modal
from .page_pack import PagePack
from .receipt_trade import verified_trade_receipt
from .screen_risk import league_glyph_only, pass_unlock_veto, reveal_body, token_showcase
from . import channel_login_overlay as channel

_ELSEWHERE = re.compile("异地登录|其他设备|另一台设备|并行存取|顶号|LOGGEDINELSEWHERE")
_NO_OPPONENTS = re.compile(r"未(?:能)?找到对手|NOOPPONENTS(?:WERE)?FOUND")
_SERVER_CONFIRM_BLOCK = re.compile(r"(?<!未)确认|取消|是否|价格|售价|兑换|支付|充值|购买|补油|补票|CONFIRM|CANCEL|PRICE|PAY")
_CONTINUE_PLAY = re.compile(r"是否继续|继续游玩")
_EXIT_CONFIRM = re.compile(r"退出游戏|确定退出|是否退出|离开游戏")
_NO_MORE_REWARDS = re.compile(r"(?:目前)?没有更多可获得(?:的)?奖励")
_CONTINUE_FORBID = re.compile(
    r"[¥￥$€£]|购买|充值|支付|付款|蓝币|代币|点券|门票|补油|补票|解锁|升级|升星|礼包|商店|商城|"
    r"广告|观看|花费|消耗|刷新|开包|抽奖|价格|售价|付费|消费|PRICE|BUY|PURCHASE|PAY|SHOP|STORE|REFILL|TOKEN|TICKET|WATCHAD"
)
REVEAL_PROMPTS = frozenset({"点击任意位置跳过", "点击任意位置继续", "点按任意位置继续"})
_REVEAL_FORBID = re.compile(
    r"选择|挑选|任选|开包|解锁|消耗|付费|升级|升星|限时|前往|购买|充值|支付|蓝币|点券|门票|补油|补票|广告|观看|"
    r"确认|确定|取消|是否|[¥￥$€£]|BUY|PURCHASE|PAY|CONFIRM|CANCEL|WATCHAD"
)
_PURCHASE = {Kind.FORBIDDEN_PURCHASE, Kind.REFILL_MODAL, Kind.SYNDICATE_HAZARD_FULL, Kind.YELLOW_PROMO_POPUP,
             Kind.STAR_UP_OR_UNLOCK_CAR}
_ONLY_WORDS = {"unverified_spend", "reward_spend_overlay", "unverified_interruption",
               "forbidden_purchase_no_safe_dismiss", "unresolved_spend_overlay"}
_NOTICES = {Kind.GAUNTLET_WELCOME_GUIDE, Kind.CHECK_IT_LATER_UNLOCK, Kind.WELCOME_CLUB, Kind.CLUB_MILESTONE,
            Kind.PRIME_PASS_OVER, Kind.GAMEPLAY_MECHANIC_TIP, Kind.ALL_REWARDS_COMPLETED, Kind.PACK_PREVIEW_MODAL,
            Kind.GENERIC_MODAL_CLOSE_X, Kind.EVENT_ENDED_CONVERT}

def _popup(obs: Observation):
    from . import mp_pages

    fn = getattr(mp_pages, "classify_common_popup", classify_common_popup)
    return fn(obs.rows, frame=obs.frame, allow_settlement=True, inspect_loading_overlay=True)

def _icon(label: str, point, size=(44, 44)) -> Control:
    return Control(label, (round(point[0]), round(point[1])), size)

def _labelled(obs: Observation, point, reach=60):
    if not point:
        return None
    near = only(w for w in obs.evidence.region((0, 0, 10 ** 5, 10 ** 5), .80)
                if abs(w.x - point[0]) <= reach and abs(w.y - point[1]) <= 22)
    return Control(near.text, near.point, (round(near.width) + 24, round(near.height) + 16)) if near else None

def league_change(obs: Observation):
    if not re.search("你已降级|你已升级|你已晋级|恭喜晋级", obs.text):
        return None
    button = obs.button({"确定"}, (520, 490, 760, 565), anchor="center", v_anchor="center")
    return PageRead((), {}, {"确定": button} if button else {})

def conflict(obs: Observation):
    popup = obs.once(_popup)
    if (popup and popup.kind == Kind.CONCURRENT_LOGIN) or channel.session_warning(obs.rows):
        return PageRead(prefer_full_ocr=True)

def _reserved(obs):
    return obs.once(conflict) or obs.once(channel.channel_login) or obs.once(channel.close_only)

def connection_error(obs: Observation):
    if obs.once(_reserved) or obs.once(channel.network_notice) or not channel.fresh(obs):
        return None
    popup = obs.once(_popup)
    if not popup or popup.kind != Kind.CONNECTION_ERROR or _ELSEWHERE.search(obs.text):
        return None
    point = _explicit_control(obs.frame, obs.rows, Kind.CONNECTION_ERROR)
    if obs.once(channel.system_title) and not obs.once(channel.system_message):
        point = None
    controls = {"重试": _icon("重试", point, (140, 50))} if point else {}
    facts = {"network_retry": True} if point and channel.pure_network_retry(obs) else {}
    return PageRead((), facts, controls, prefer_full_ocr=True)

def _safe_close_point(frame, point, *, radius=34) -> bool:
    if point is None or frame is None:
        return False
    from ..currency_guard import has_blue_token_pixels

    x, y = round(point[0]), round(point[1])
    box = capture_overlay(frame)
    if box and box[0] < x + radius and box[2] > x - radius and box[1] < y + radius and box[3] > y - radius:
        return False
    return not has_blue_token_pixels(frame, (x - 25, y - 25, 50, 50))[0]

def _wait_disclaimer_rows(obs: Observation) -> tuple:
    return tuple(r for r in obs.rows if "花费" in (text := compact(r.get("text"))) and "时间" in text
                 and not re.search(r"[\d¥￥$€£]|购买|充值|蓝币|金币|代币|票|油", text))

def _server_three_x(obs: Observation):
    """On expanded dialogs the close glyph moves with the title bar."""
    title = only(w for w in obs.evidence.words if w.text == "服务器错误" and w.score >= .85)
    pink = find_modal_pink_close_x(obs.frame, bgr=True)
    if not title or not pink:
        return None
    cross = _modal_white_close_x(obs)
    if not cross or max(abs(a - b) for a, b in zip(cross, pink)) > title.height / 2:
        return None
    if title.x < obs.frame.shape[1] / 2 < cross[0] and abs(cross[1] - title.y) <= title.height / 2:
        return cross
    return None

def _server_close_control(obs: Observation, code: str) -> Control | None:
    """Verify a real pixel close-X (or single CN confirm button on no-opponents) on a dimmed single-action modal."""
    from .menu_evidence import _two_buttons

    if obs.frame is None:
        return None
    layout = action_layout(obs.frame)
    if not layout or _two_buttons(obs.frame, layout):
        return None
    pt = _match_error_x(obs.frame)
    if pt is None and code == "server_3":
        pt = _server_three_x(obs)
    allow_no_opponents_button = code == "no_opponents"
    if pt is None and allow_no_opponents_button:
        cand = find_modal_pink_close_x(obs.frame, bgr=True) or _modal_white_close_x(obs)
        l, t, r, b = layout.bounds_ltrb_to_canvas((950, 148, 1205, 318), "center", v_anchor="center")
        if cand is not None and l <= cand[0] <= r and t <= cand[1] <= b:
            pt = cand
    if pt is not None and _safe_close_point(obs.frame, pt):
        return _icon("X", pt)
    if allow_no_opponents_button:
        btn = obs.button({"确定", "知道了", "OK"}, (360, 440, 920, 600), anchor="center", v_anchor="center")
        if btn is not None and _safe_close_point(obs.frame, btn.point):
            return Control(btn.label, btn.point, btn.size)
    return None

def server_error(obs: Observation):
    """Recognize server/match errors with explicit body text and a verified safe close control."""
    if obs.once(_reserved) or obs.once(channel.network_notice) or account_conflict_from_ocr(obs.rows)["detected"]:
        return None
    if obs.frame is not None and (is_race_hud_alive(obs.frame, bgr=True).alive or purchase_visual(obs.frame)):
        return None
    popup = obs.once(_popup)
    if popup and popup.kind in (_PURCHASE | {Kind.CONCURRENT_LOGIN, Kind.CONNECTION_ERROR}):
        return None
    queue_empty = bool(obs.frame is not None and _match_error_x(obs.frame)
                       and empty_queue_notice(obs.frame, obs.rows, settled=True))
    message = obs.once(channel.system_message)
    code = (QUEUE_EMPTY if queue_empty else message[2] if message else
            server_error_code(popup.observed_text if popup and popup.kind == Kind.SERVER_ERROR else obs.rows))
    if not code and not (popup and popup.kind == Kind.SERVER_ERROR) and not _NO_OPPONENTS.search(obs.text.upper()):
        return None
    wait_rows = _wait_disclaimer_rows(obs) if code in (QUEUE_EMPTY, "no_opponents") else ()
    rest_rows = [r for r in obs.rows if not any(r is w for w in wait_rows)]
    if (SPEND.search(spend_text(rest_rows, frame=obs.frame)) or store_grid(rest_rows, frame=obs.frame)
            or _SERVER_CONFIRM_BLOCK.search(merged(rest_rows).upper())):
        return None
    ctrl = _server_close_control(obs, code) if code else None
    if not ctrl and message and code:
        ctrl = channel.title_cross(obs, message[0])
    if (not channel.fresh(obs) or (obs.once(channel.system_title) and not message
                                  and code not in (QUEUE_EMPTY, "no_opponents"))):
        ctrl = None
    if ctrl is not None and ctrl.label == "X" and obs.frame is not None and _blocked_control(obs.frame, rest_rows):
        ctrl = None
    dismissible = bool(code and ctrl is not None)
    return PageRead((code,), dict(code=code, dismissible=dismissible),
                    {"X": ctrl} if dismissible else {}, wait_rows, prefer_full_ocr=True)

def _reveal_skip(obs: Observation) -> Control | None:
    """Verified safe skip/continue prompt on a reward card-flip reveal screen."""
    if sum(obs.text.count(prompt) for prompt in REVEAL_PROMPTS) != 1:
        return None
    clean = reveal_body(obs)
    if not clean or _ELSEWHERE.search(obs.text) or _REVEAL_FORBID.search(clean.text.upper()):
        return None
    popup = obs.once(_popup)
    if clean is not obs and popup and popup.reason in {"unresolved_spend_overlay", "forbidden_purchase_no_safe_dismiss"}:
        popup = clean.once(_popup)
    if popup is not None and popup.kind != Kind.SETTLEMENT_CONTINUE:
        return None
    btn = obs.button(REVEAL_PROMPTS, (420, 600, 860, 712),
                     anchor="center", v_anchor="bottom", threshold=0.84)
    return btn if btn and _safe_close_point(obs.frame, btn.point, radius=40) else None

def pause(obs: Observation):
    popup = obs.once(_popup)
    if not popup or popup.kind != Kind.IN_RACE_PAUSE_MENU:
        return None
    point = _explicit_control(obs.frame, obs.rows, Kind.IN_RACE_PAUSE_MENU)
    return PageRead((), {}, {"继续比赛": _icon("继续比赛", point, (180, 50))} if point else {})

def _modal_white_close_x(obs: Observation) -> tuple[int, int] | None:
    """Unique geometric white diagonal cross in the top-right corner of a dimmed foreground modal (§8 #1)."""
    if obs.frame is None:
        return None
    rgb, layout = to_canvas_rgb(obs.frame, bgr=True)
    x0, y0, x1, y1 = (max(0, round(v))
                      for v in layout.bounds_ltrb_to_canvas((880, 70, 1230, 270), "center", v_anchor="center"))
    x1, y1 = min(rgb.shape[1], x1), min(rgb.shape[0], y1)
    if x1 <= x0 or y1 <= y0:
        return None
    crosses = []
    for x, y, gw, gh in white_crosses(rgb[y0:y1, x0:x1]):
        cx, cy = x0 + x + gw // 2, y0 + y + gh // 2
        ring = rgb[max(0, cy - gh):min(rgb.shape[0], cy + gh), max(0, cx - gw):min(rgb.shape[1], cx + gw)]
        if ring.size and float((ring.min(axis=2) > 180).mean()) > 0.55:
            continue
        clash = any(abs(w.x - cx) <= max(gw, w.width / 2 + 12) and abs(w.y - cy) <= max(gh, w.height / 2 + 12)
                    and w.text.upper() not in {"X", "×", "✕"} for w in obs.evidence.words)
        if not clash:
            crosses.append((cx, cy))
    return crosses[0] if len(crosses) == 1 else None

def _pass_unlock_toast(obs: Observation) -> bool:
    if obs.frame is None:
        return False
    area = layout_of_frame(obs.frame).bounds_ltrb_to_canvas((0, 540, 1280, 720), "stretch", v_anchor="bottom")
    bottom = "".join(w.text for w in obs.evidence.region(area, .50))
    return "已完成" in bottom and bool(re.search(r"还差\d+点传奇点数", bottom))

def _pass_unlock_identity(obs: Observation) -> tuple[str, int | None, bool]:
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
            tier = int(raw[1:]) if (len(raw) == 3 and raw.startswith("1") and val > 60) else val
    return kind, tier, _pass_unlock_toast(obs)

_PREFERENCE = re.compile(r"[□☐]?(?:本应用)?(?:今日|本日)?不再(?:展示|提示)")

def _coupon(obs):
    if "优惠券" in obs.text and ("华为游戏中心" in obs.text or _PREFERENCE.search(obs.text)):
        return _coupon_controls(obs) or PageRead(("coupon_unverified",), prefer_full_ocr=True)

def _coupon_controls(obs):
    """Verify one centered SDK card, its channel attribution and its external close mark."""
    from .common_pages import _empty_coupon_box, _external_card_cross, _rows_of

    frame = obs.frame
    if (not channel.fresh(obs) or assess_risk(obs.rows, frame).level > Risk.OFFER
            or CRITICAL.search(obs.text) or is_race_hud_alive(frame, bgr=True).alive):
        return None
    h, w = frame.shape[:2]
    mask = cv2.inRange(frame, (90,)*3, (255,)*3)
    contours = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
    card = only((x, y, a, b) for x, y, a, b in map(cv2.boundingRect, contours)
                if .23*h < a < .55*h and .9*a < b < 1.2*a and abs(x+a/2-w/2)+abs(y+b/2-h/2) < .18*a)
    if not card:
        return None
    x, y, a, b = card
    body = tuple(obs.evidence.region((x, y, x+a, y+b), 0))
    branded = any(t.score >= .8 and "华为游戏中心" in t.text and t.y > y+.8*b for t in body)
    preference = only(t for t in obs.evidence.words if t.score >= .85 and _PREFERENCE.fullmatch(t.text)
                      and t.x > x+a and abs(t.y-y-b) < .1*b)
    if not (branded or preference) or not any(t.score >= .8 and "优惠券" in t.text for t in body):
        return None
    # Scope only the close check to the printed coupon copy. Preserve all rows for Gateway.
    copy = _rows_of(obs, (t for t in body if y+.35*b < t.y < y+.8*b
                          and re.fullmatch("支付立[减期城]|[：:]?可在支付界面查看优惠券[：:]?", t.text)))
    point = _external_card_cross(frame, card, body)
    if (_safe_close_point(frame, point) and not channel.spend_veto(replace(obs, rows=tuple(r for r in obs.rows if r not in copy)))
            and not any(t.text.upper() not in {"X", "×", "✕"} and abs(t.x-point[0]) < t.width/2+.06*a
                        and abs(t.y-point[1]) < t.height/2+.06*a for t in obs.evidence.words)
            and not button_risk(obs, point, label="X")):
        controls = {"X": _icon("X", point, (round(.1*a),)*2)}
        if preference and (box := _empty_coupon_box(obs, preference, card)):
            controls["今日不再展示"] = box
        return PageRead(("huawei_ad", point), dict(reason="huawei_sdk_ad"), controls, prefer_full_ocr=True)

def _huawei_sdk_ad(obs: Observation) -> PageRead | None:
    if not channel.fresh(obs):
        return None
    from .. import huawei_overlay
    from ..gauntlet_guard import Halt

    try:
        close = huawei_overlay.close_control(obs.frame, obs.evidence)
    except Halt:
        return None
    if not _safe_close_point(obs.frame, close):
        return None
    return PageRead(("huawei_ad", close), dict(reason="huawei_sdk_ad", toast=False),
                    {"X": _icon("X", close, (28, 28))})

def _ticket_prompt(obs):
    """A ticket panel can only be closed. Ignore both refill options and the meter."""
    from ..currency_guard import has_blue_token_pixels

    if obs.frame is None:
        return None
    layout = action_layout(obs.frame)
    if not layout:
        return None
    header = layout.bounds_ltrb_to_canvas((350, 90, 900, 255), "center", v_anchor="center")
    title = only(w for w in obs.evidence.region(header, .82) if w.text == "补充票券")
    cross = find_modal_pink_close_x(obs.frame, bgr=True)
    if not title or not cross:
        return None
    x, y = cross
    size = (x-title.x)/568
    box = capture_overlay(obs.frame)
    if (not .82 <= size <= 1.45 or abs(y-title.y) > 22*size
            or box and box[0] < x+30 and box[2] > x-30 and box[1] < y+30 and box[3] > y-30
            or has_blue_token_pixels(obs.frame, (x-23, y-23, 46, 46))[0]
            or any(w.text.upper() not in ("X", "×", "✕") for w in
                   obs.evidence.region((x-30, y-30, x+30, y+30), 0))):
        return None
    return PageRead(("event_tickets_empty",), {"reason": "event_tickets_empty"}, {"X": _icon("X", cross)})

def _gallery_cancel_noise(obs):
    """Require blank pixels under an isolated weak OCR read below a verified reward paragraph."""
    from .gallery_semantics import carousel_slots, passive_reward_row
    from .menu_evidence import _button_face

    cancel = only(w for w in obs.evidence.words if w.text == "取消")
    if (not cancel or cancel.score >= .5 or obs.text.count("取消") != 1 or _button_face(obs.frame, *cancel.point)
            or re.search("付费|消费|特惠|验证码|密码|付款", obs.text)):
        return False
    x, y = cancel.point
    dx, dy = round(cancel.width/2), round(cancel.height/2)
    patch = obs.frame[y-dy:y+dy, x-dx:x+dx]
    if not patch.size or patch.std(axis=(0, 1)).max() > 3:
        return False
    caption = passive_reward_row(obs, obs.once(carousel_slots))
    if not caption:
        return False
    _, top, _, height = caption["box"]
    return (top+height <= cancel.y <= min(top+3*height, obs.frame.shape[0]-210)
            and assess_risk(obs.rows, obs.frame, explained=(caption,)).words == ("取消",))

def _poster_host(obs, layout, root):
    """Only page ownership changes. Preserve the full offer for the contact check."""
    from ..popup_recognition import PopupObservation
    from ..popup_vision import modal_close_evidence
    from ..viewport import REF_HEIGHT, REF_WIDTH
    from .common_pages import _back, _home, _home_tab_controls
    from .menu_evidence import _CHECKOUT, _DECISION, _foreground, _two_buttons
    from .gallery_background import poster_cues, poster_foreground
    frame = obs.frame
    cues = poster_cues(obs)
    if (PopupObservation(frame, obs.rows).dimmed or modal_close_evidence(frame).candidate
            or _CHECKOUT.search(cues) or _DECISION.search(cues) or re.search(rf"{CONFIRM_WORD}|是否|CANCEL", cues)
            or "取消" in cues and not _gallery_cancel_noise(obs)
            or store_grid(obs.rows, frame=frame) or poster_foreground(obs, root).once(_foreground) or _two_buttons(frame, layout)):
        return False
    header = (0, 0, REF_WIDTH, REF_HEIGHT // 5)
    if not (_back(obs) or _home(obs, root) or len(_home_tab_controls(obs)) >= 3
            or obs.word({"每日赛事", "探索赛事", "精选奖励", "赛季赛事"}, header, anchor="stretch")):
        return False
    # Even an unlabelled, outlined dialog can leave the host bar visible.
    mid = layout.x_to_canvas(640, "center")
    edges = cv2.Canny(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), 45, 110)
    for contour in cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, w, h = cv2.boundingRect(contour)
        if (430 <= w <= 1160 and 180 <= h <= 610 and abs(x+w/2-mid) < 55
                and abs(y+h/2-layout.canvas_height/2) < 90 and cv2.contourArea(contour) > .88*w*h):
            return False
    return True

def purchase(obs: Observation, *, root=None):
    """A shop offer or promo overlay in front of the game. Nothing but its close mark is ever a control."""
    if obs.once(conflict) or obs.once(channel.channel_login):
        return None
    if coupon := obs.once(_coupon):
        return None if "今日不再展示" in coupon.controls else coupon
    if panel := obs.once(channel.close_only):
        return panel
    if detect_mp_match_phase(obs.rows) != "unknown":
        return None
    if "补充票券" in obs.text and not _ELSEWHERE.search(obs.text):
        ticket = channel.fresh(obs) and not channel.spend_veto(obs) and _ticket_prompt(obs)
        return ticket or PageRead(("ticket_prompt_unconfirmed",))
    popup = obs.once(_popup)
    if not popup or popup.kind not in _PURCHASE:
        return _huawei_sdk_ad(obs) if not popup and channel.fresh(obs) and not channel.spend_veto(obs) else None
    if popup.reason == "unverified_receipt_control" and "£" not in obs.text and not obs.once(positive_spend_modal):
        return None
    layout = channel.fresh(obs)
    if not layout or purchase_visual(obs.frame):
        return PageRead((popup.kind.value, popup.reason), dict(reason=popup.reason), prefer_full_ocr=True)
    white_x = _modal_white_close_x(obs)
    league = league_change(obs) if popup.reason == "unverified_spend" else None
    if league and league_glyph_only(obs, league.controls.get("确定"), _popup):
        return None
    if (popup.reason in _ONLY_WORDS | {"unverified_receipt_control"} and white_x is None
            and (verified_trade_receipt(obs, layout, root) or obs.once(_reveal_skip) or obs.once(token_showcase))):
        return None
    if popup.reason in _ONLY_WORDS:
        if white_x is None and "£" not in obs.text and _poster_host(obs, layout, root):
            return None
        # A token amount alone can be an award. Leave the original rows for rewards and Gateway.
        cues = obs.text + "|" + spend_text(obs.rows, frame=obs.frame)
        if (popup.reason != "forbidden_purchase_no_safe_dismiss"
                and not re.search(rf"购买|充值|支付|付费|特惠|售价|价格|花费|消耗|{CONFIRM_WORD}|取消|是否|密码|[¥￥$€£]|CANCEL", cues)
                and not store_grid(obs.rows, frame=obs.frame)):
            return None
    close = channel.title_cross(obs)
    unlock = popup.reason == "season_pass_unlock_needs_verification"
    blocked = (not close or close.point != popup.target or pass_unlock_veto(obs, layout)
               if unlock else channel.spend_veto(obs))
    if blocked:
        return PageRead((popup.kind.value, popup.reason), dict(reason=popup.reason), prefer_full_ocr=True)
    point = close.point if close else white_x
    controls = {"X": _icon("X", point)} if _safe_close_point(obs.frame, point) else {}
    extra = _pass_unlock_identity(obs) if unlock else ()
    return PageRead((popup.kind.value, popup.reason, *extra), dict(reason=popup.reason, toast=unlock and extra[-1]), controls)

def _notice_safe(obs: Observation, *, centered=False) -> bool:
    if _ELSEWHERE.search(obs.text) or league_change(obs):
        return False
    if obs.frame is not None and (is_race_hud_alive(obs.frame, bgr=True).alive or purchase_visual(obs.frame)):
        return False
    text = obs.text
    if centered and obs.frame is not None:
        layout = action_layout(obs.frame)
        if not layout or obs.once(positive_spend_modal):
            return False
        l, t, r, b = layout.bounds_ltrb_to_canvas((220, 140, 1140, 650), "center", v_anchor="center")
        # Keep unlocated rows and all payment evidence. The dim garage can show 升级 below the card.
        text = merged(row for row in obs.rows
                      if not (pt := center(row.get("box"), max_width=layout.canvas_width,
                                           max_height=layout.canvas_height))
                      or l <= pt[0] < r and t <= pt[1] < b)
    return not (_CONTINUE_FORBID.search(text.upper()) or SPEND.search(spend_text(obs.rows, frame=obs.frame))
                or store_grid(obs.rows, frame=obs.frame))

def gift_safe(obs):
    return (not RECEIPT_OFFER.search(obs.text) and _notice_safe(obs) and not PRICE_OR_CONFIRMATION.search(obs.text.upper())
            and not re.search("费用|付费|补充|订阅|刷新|开通|交易|燃油|金币|钻石|元(?!旦|宵)|円", obs.text)
            and not obs.once(positive_spend_modal) and assess_risk(obs.rows, obs.frame).level == Risk.CLEAR)

def _continue_play_notice(obs: Observation) -> PageRead | None:
    if not _CONTINUE_PLAY.search(obs.text) or not _notice_safe(obs):
        return None
    btn = obs.button({"继续游戏", "继续游玩"}, (320, 420, 960, 620), anchor="center", v_anchor="center", threshold=0.80)
    if btn is None or (obs.frame is not None and not _safe_close_point(obs.frame, btn.point)):
        return None
    # A lone 继续游玩 button cannot supply the question it answers.
    body = "".join(w.text for w in obs.evidence.words if w.score >= .80 and w.y < btn.point[1] - btn.size[1] / 2)
    if not _CONTINUE_PLAY.search(body):
        return None
    return PageRead(("continue_playing", btn.label), dict(kind="continue_playing"), {"关闭": btn})

def _exit_confirm_notice(obs: Observation) -> PageRead | None:
    """Exit confirmation dialog — strictly selects '再玩一会'/'再玩一会儿' to stay in game."""
    if not _EXIT_CONFIRM.search(obs.text) or not _notice_safe(obs):
        return None
    btn = obs.button({"再玩一会", "再玩一会儿"}, (220, 380, 1060, 650), anchor="center", v_anchor="center", threshold=0.82)
    if btn is None or (obs.frame is not None and not _safe_close_point(obs.frame, btn.point)):
        return None
    return PageRead(("exit_confirm_stay", btn.label), dict(kind="exit_confirm_stay"), {"关闭": btn})

def _no_more_rewards_notice(obs: Observation) -> PageRead | None:
    """'目前没有更多可获得奖励' prompt: expose 仍然挑战 and safe dismiss controls for task-goal routing."""
    if not _NO_MORE_REWARDS.search(obs.text) or not _notice_safe(obs, centered=True):
        return None
    controls: dict[str, Control] = {}
    challenge = obs.button({"仍然挑战"}, (200, 380, 1080, 660), anchor="center", v_anchor="center", threshold=0.82)
    if challenge is not None and (obs.frame is None or (
            _safe_close_point(obs.frame, challenge.point)
            and not button_risk(obs, challenge.point, size=challenge.size, label=challenge.label))):
        controls["仍然挑战"] = Control(challenge.label, challenge.point, challenge.size)
    close_btn = obs.button({"取消", "返回", "关闭", "确定"}, (200, 380, 1080, 660),
                           anchor="center", v_anchor="center", threshold=0.82)
    if close_btn is not None and (obs.frame is None or _safe_close_point(obs.frame, close_btn.point)):
        controls["关闭"] = Control(close_btn.label, close_btn.point, close_btn.size)
    elif obs.frame is not None:
        pt = find_modal_pink_close_x(obs.frame, bgr=True) or _modal_white_close_x(obs)
        if pt is not None and _safe_close_point(obs.frame, pt):
            controls["关闭"] = _icon("X", pt)
    if not controls:
        return None
    return PageRead(("no_more_rewards", "仍然挑战" in controls, "关闭" in controls),
                    dict(kind="no_more_rewards"), controls)

def _task_has_remaining_goal(run) -> bool:
    memo = getattr(run, "memo", None)
    remaining = getattr(memo, "has_remaining_goal", None)
    if callable(remaining):
        return bool(remaining())
    if isinstance(remaining, bool):
        return remaining
    goal = getattr(memo, "goal", None)
    if goal is not None and hasattr(goal, "reached"):
        target = any(getattr(goal, k, None) is not None for k in ("milestone", "rating", "rank"))
        return not (target or getattr(goal, "leagues", ())) or not goal.reached(getattr(memo, "lobby", None) or {})
    plan = getattr(memo, "plan", None)
    if plan is not None:
        if hasattr(plan, "all_done"):
            return not bool(plan.all_done)
        if hasattr(plan, "remaining"):
            return bool(plan.remaining)
        return True
    return memo is not None and getattr(run, "job", "") == "daily.loot"

def handle_notice(run, now):
    """Unified notice interrupt handler including task-aware '目前没有更多可获得奖励' branching."""
    from .chart_spec import Fail, Finish, Press, Wait
    from .recovery import Fault
    from .gateway import Effect

    controls = now.read.controls if now.read is not None else {}
    if "今日不再展示" in controls:
        if getattr(run, "_coupon_attempted", False):
            return Press("X", Effect.DISMISS)
        return Press("今日不再展示", Effect.DISMISS, on_dispatch=lambda *_: setattr(run, "_coupon_attempted", True))
    if now.facts.get("kind") in {"channel_blocked", "channel_login"}:
        return Fail(Fault.INPUT, channel.CHANNEL_CONSENT_PAUSE_PROMPT)
    if now.facts.get("kind") == "no_more_rewards":
        if _task_has_remaining_goal(run):
            return Press("仍然挑战", Effect.DISMISS) if "仍然挑战" in controls else Wait("no_more_rewards_unreadable")
        if getattr(run, "race", None) is None:
            if "关闭" in controls:
                def _finish_after_close(_facts, _sent):
                    run._goal_reached = "no_more_rewards"

                return Press("关闭", Effect.DISMISS, on_dispatch=_finish_after_close)
            return Finish("goal", {"reason": "no_more_rewards"})
        return Press("关闭", Effect.DISMISS) if "关闭" in controls else Wait("no_more_rewards_unreadable")
    return Press("关闭", Effect.DISMISS)

def notice(obs: Observation):
    """Guides and announcements. Closed by their mark, or by a button that says so."""
    if obs.once(conflict):
        return None
    if login := obs.once(channel.channel_login):
        return login
    if coupon := obs.once(_coupon):
        return coupon if "今日不再展示" in coupon.controls else None
    if obs.once(channel.close_only):
        return None
    if network := obs.once(channel.network_notice):
        return network
    if obs.once(channel.system_message) or "补充票券" in obs.text:
        return None
    popup = obs.once(_popup)
    if popup and popup.reason == "unresolved_spend_overlay":
        if hit := activity_notice(obs):
            return hit
    if not (popup and popup.kind in _PURCHASE and popup.reason != "unresolved_spend_overlay"):
        for reader in (_continue_play_notice, _exit_confirm_notice, _no_more_rewards_notice):
            if hit := reader(obs):
                return hit
    if obs.frame is not None and obs.once(channel.system_title):
        return None
    if not popup or popup.kind not in _NOTICES or league_change(obs) or _ELSEWHERE.search(obs.text):
        return None
    control = _icon("X", popup.target) if (popup.action == Action.CLICK_CLOSE_X and popup.target) else _labelled(
        obs, popup.target)
    explained = club_milestone_token_rows(obs.rows, obs.frame) if popup.kind is Kind.CLUB_MILESTONE else ()
    return PageRead((popup.kind.value, popup.reason), dict(kind=popup.kind.value),
                    {"关闭": control} if control else {}, explained)


OVERLAY_PAGES: tuple[PageSpec, ...] = (
    PageSpec("league_change", league_change, modal=True),
    PageSpec("conflict", conflict, modal=True),
    PageSpec("connection_error", connection_error, modal=True),
    PageSpec("server_error", server_error, modal=True),
    PageSpec("pause", pause, modal=True),
    PageSpec("purchase", purchase, modal=True, hazard=True),
    PageSpec("notice", notice, modal=True, rotating=True),
)


def build_overlay_page_pack() -> PagePack:
    return PagePack("overlays", OVERLAY_PAGES, "Global modal interruptions, hazard popups, and channel splash ads")
