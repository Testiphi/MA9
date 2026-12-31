"""Shared negative evidence. Confidence and location never erase a risk word."""
from __future__ import annotations

import re
from collections.abc import Mapping

from .screen_evidence import Evidence, center, compact, confidence, merged, only

# Even a weak OCR read may veto an action. Only high-quality reads can permit one.
PRICE_OR_CONFIRMATION = re.compile("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE")
RECEIPT_OFFER = re.compile(
    r"订购|购买|充值|直购|订阅|支付|付款|特惠礼包[:：]?\d|(?:CNY|RMB|USD|HKD|[¥$])[:：]?\d|\d(?:CNY|RMB|USD|HKD|[¥$]|元(?!旦|宵))"
)
BUY_WORD = re.compile(r"(?<![A-Za-z])BUY(?![A-Za-z])", re.I)
SPEND = re.compile(
    r"购买|买票|补票|充值|支付|消耗|花费|付款|蓝币|点券|代币|补油|补充油量|加油|"
    rf"广告|礼包|门票|票数不足|[¥￥$€£]|{BUY_WORD.pattern}|PURCHASE|PAYNOW|SPEND|VOUCHER|TOKENS?|"
    r"REFILL|WATCHAD|TICKETS?|\d(?:元|円)"
)
CRITICAL = re.compile(
    r"异地登录|其他设备|另一台设备|重新登录|断网|网络异常|网络中断|连接中断|断开连接|"
    r"连接超时|连接失败|连接错误|连线(?:失败|中断|错误|超时)|重新连接|网络错误|服务器错误|断线|掉线|重连|"
    r"DISCONNECT|LOGGEDINELSEWHERE|CONNECTIONLOST|CONNECTIONERROR|RECONNECT"
)

SYSTEM_SHADE_PAUSE_PROMPT = "检测到系统通知栏或控制中心遮罩，为防误触系统设置已安全暂停，请收起通知栏后点击继续"
CHANNEL_CONSENT_PAUSE_PROMPT = "检测到渠道登录或协议确认页，请手动确认后点击继续"
_SHADE_CONTROLS = ("WLAN", "蓝牙", "飞行模式", "自动旋转|方向锁定", "位置信息|定位服务",
                   "移动数据", "手电筒", "免打扰", "个人热点", "护眼模式")
_CHANNEL = re.compile("渠道|第三方|SDK|灵犀互娱|九游|华为|小米|OPPO|VIVO|应用宝|微信|QQ|游戏中心|[账帐][号户]")

def _viewport():
    from . import viewport  # Pure-data semantic validation only needs the regexes.
    return viewport

def _overlay_text(source):
    """Join OCR wraps, including unlocated text. Never filter the purchase evidence."""
    source = getattr(source, "all_text", source)
    if not isinstance(source, str):
        rows = (source,) if isinstance(source, Mapping) else source or ()
        source = "".join(compact(r.get("text") if isinstance(r, Mapping) else getattr(r, "text", r)) for r in rows)
    return compact(source).upper().replace("M9", "")

def detect_system_shade_overlay(texts_or_evidence) -> bool:
    text = _overlay_text(texts_or_evidence)
    return sum(bool(re.search(control, text)) for control in _SHADE_CONTROLS) >= 2


def detect_channel_or_consent_gate(texts_or_evidence) -> bool:
    text = _overlay_text(texts_or_evidence)
    return bool((re.search("用户协议|隐私政策|个人信息保护", text) and re.search("同意|勾选", text))
                or (_CHANNEL.search(text) and re.search("登[录陆](?!奖励|天数)|授权|重登|进入游戏", text)
                    and not re.search("异地登录|其他设备|另一台设备|并行存取", text))
                or re.search("重新登[录陆]|一键登录|授权登录|登录授权|登录方式|登录已?(?:失效|过期)|切换[账帐]号", text))


def spend_text(rows, *, frame=None):
    """Group touching words on one baseline. Retain every individual veto."""
    rows = list(rows)
    mw, mh = _viewport().infer_row_bounds(rows, frame)
    lines, unknown, fragments = [], [], []
    standalone_buy = False
    for row in rows:
        value = compact(row.get("text")).upper()
        if not value:
            continue
        box = row.get("box")
        point = center(box, max_width=mw, max_height=mh)
        standalone_buy = standalone_buy or BUY_WORD.search(str(row.get("text")))
        fragments.append((value, point))
        if point is None:
            unknown.append(value)
            continue
        x, _, w, h = box
        lines.append((x, point[1], w, h, value))
    runs = []
    for x, y, w, h, value in sorted(lines, key=lambda a: a[0]):
        for i, (right, cy, height, text) in enumerate(runs):
            if abs(y-cy) <= .5*min(h,height) and x-right <= max(12, min(h,height)):
                runs[i] = max(right, x+w), y, h, text+value
                break
        else:
            runs.append((x+w, y, h, value))
    texts = [r[-1] for r in runs] + unknown
    # Missing coordinates cannot disprove an adjacent split warning.
    for i, (value, point) in enumerate(fragments):
        if point is None:
            left = fragments[i-1][0] if i else ""
            right = fragments[i+1][0] if i+1 < len(fragments) else ""
            for hit in SPEND.finditer(left+value+right):
                if (hit.start() < len(left) < hit.end()
                        or hit.start() < len(left+value) < hit.end()):
                    texts.append(hit.group())
    result = "|".join(texts)
    return result+"|BUY" if standalone_buy and not BUY_WORD.search(result) else result


def store_grid(rows, *, frame=None):
    """Store navigation rail remains visible even if icon-only prices fail OCR."""
    rows = list(rows)
    mw, mh = _viewport().infer_row_bounds(rows, frame)
    layout = _viewport().layout_of_frame(frame)
    x_limit = layout.x_to_canvas(265, "left")
    labels = {"限时商品包", "卡牌包", "外观自定义", "传奇商店", "每日超能包",
              "限时钜惠", "专享特惠", "新手专属", "热销", "货币"}
    return len({compact(r.get("text")) for r in rows
                if (p := center(r.get("box"), max_width=mw, max_height=mh)) and p[0] < x_limit and p[1] > 65
                and compact(r.get("text")) in labels}) >= 3


def event_menu_warning(frame, rows):
    """Check the original menu before removing any reward or car-name labels."""
    rows = list(rows)
    return bool(PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=frame))
                or PRICE_OR_CONFIRMATION.search(merged(rows))
                or store_grid(rows, frame=frame))


def price_near(rows, row, *, frame=None):
    """Do not discard even a weak badge-shaped symbol next to a number."""
    rows = list(rows)
    mw, mh = _viewport().infer_row_bounds(rows, frame)
    pt = center(row.get("box"), max_width=mw, max_height=mh)
    if not pt:
        return True
    for other in rows:
        if not re.fullmatch(r"\d[\d,.]*", compact(other.get("text"))):
            continue
        q = center(other.get("box"), max_width=mw, max_height=mh)
        if not q or (abs(q[1]-pt[1]) <= 18 and
                     abs(q[0]-pt[0]) <= (row["box"][2]+other["box"][2])/2+20):
            return True
    return False


def _tab_glint_pair(rows, canvas, layout, *, follow_up=False):
    """Identify the same two series during a tab shine. Always discard the frame."""
    import numpy as np
    from .mp_closed import _right_card_layout
    from .mp_hub import _active_pair_labels, selected_tab_fractions
    from .vision import control_pixels

    tab, neighbor = selected_tab_fractions(canvas)
    def patch(rect):
        x, y, w, h = layout.roi_xywh_to_canvas(rect, "center", v_anchor="bottom")
        return control_pixels(canvas, canvas[y:y+h, x:x+w])

    obscured = tab < .80
    if .28 < tab < .80 and neighbor <= .35:
        # The cyan sweep obscures the word 多人. Verify the selected
        # underline and the white/cyan mixture before waiting for a clean tab.
        b, g, r = patch((690, 630, 120, 55)).astype(np.int16).transpose(2, 0, 1)
        cyan = (b > 232) & (g > 190) & (r > 105) & (b-r > 30) & (g-r > 20)
        b, g, r = patch((694, 602, 141, 9)).transpose(2, 0, 1)
        if cyan.mean() < .12 or ((r > 220) & (g < 108) & (b < 172)).mean() < .32:
            return None
    elif tab >= .80 and .35 < neighbor < .68:
        white = patch((875, 630, 135, 55)).min(axis=2) >= 220
        h = len(white)
        centers = []
        for strip in (white[:10], white[h//2-5:h//2+5], white[-10:]):
            if not .09 < strip.mean() < .82:
                return None
            centers.append(np.nonzero(strip)[1].mean())
        if not all(12 < b-a < 46 for a, b in zip(centers, centers[1:])):
            return None
    elif not (follow_up and tab >= .80 and neighbor <= .35):
        return None
    else:
        # A fading underline can outlast the cyan sweep. A faint but exact
        # label may reset the recheck, never bind it or confirm an action.
        area = layout.bounds_ltrb_to_canvas((746,623,837,694), "center", v_anchor="bottom")
        word = Evidence.for_frame(rows,canvas).unique(area, {"多人","多人游戏"}, .60)
        if word and word.score < .85:
            b, g, r = patch((694,602,141,9)).transpose(2,0,1)
            obscured = ((r > 220) & (g < 108) & (b < 172)).mean() >= .32
    if _right_card_layout(canvas, rows, allow_pulse=True, obscured_tab=obscured,
                          follow_up=follow_up) != 3:
        return None
    return _active_pair_labels(rows, canvas)


def _overlapping_crest_price(rows, frame, layout):
    """Observation only. Never change spend_text, rows or vetoes for amounts and adjacent risks."""
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_event_screen import TRIAL_TIERS

    risks = risk_words(rows)
    if len(risks) != 1 or not re.fullmatch(r"\d[元円]", risks[0]):
        return ()
    # Both fragments must be weak, overprinted on the same physical detail.
    # In particular a separate digit followed by 元 is never eligible.
    unit = only(r for r in rows if compact(r.get("text")) == risks[0][-1])
    number = only(r for r in rows if re.fullmatch(r"[A-Za-z]+\d", compact(r.get("text")))
                  and compact(r.get("text")).endswith(risks[0][0]))
    if not unit or not number or not 0 < confidence(unit) < .25 or not 0 < confidence(number) < .40:
        return ()
    ev = Evidence.for_frame(rows, frame)
    if (any(SPEND.search(compact(r.get("text")).upper()) for r in rows)
            or PRICE_OR_CONFIRMATION.search(ev.all_text + "|" + spend_text(rows, frame=frame))
            or reminder_conflict(ev) or store_grid(rows, frame=frame)
            or is_forbidden_purchase_visual(frame)):
        return ()
    cx = round(layout.x_to_canvas(640, "center"))
    dy = layout.extra_height // 2
    for r in (unit, number):
        if (not center(r.get("box"), max_width=frame.shape[1], max_height=frame.shape[0])
                or price_near(rows, r, frame=frame)):
            return ()
        x, y, w, h = r["box"]
        if not (24 <= w <= 60 and 24 <= h <= 60 and cx-58 <= x and x+w <= cx+58
                and 212+dy <= y and y+h <= 289+dy):
            return ()
    x, y, w, h = number["box"]
    u, v, a, b = unit["box"]
    if (not x < u or min(x+w, u+a)-u < .40*min(w,a)
            or min(y+h, v+b)-max(v,y) < .75*min(h,b)):
        return ()
    rank = ev.unique((cx-52, 193+dy, cx+52, 237+dy), TRIAL_TIERS, .90)
    if not rank or rank.height < 24 or abs(rank.x-cx) > 18:
        return ()
    stars = _trial_star_row(frame, cx, dy, 1 + TRIAL_TIERS.index(rank.text))
    if not _matching_crest_stars(frame, cx, dy, stars):
        return ()
    return number, unit


def reward_neighbor_reference(rows, frame, *, allow_glint=False):
    """Read-only identity of two live series beside an ended reward. Input still requires clean OCR."""
    from .mp_hub import active_pair_before_reward
    from .mp_event_screen import TRIAL_TIERS
    canvas, layout = _viewport().try_to_height_720p(frame)
    if canvas is None:
        return None
    marks = isolated_symbols(canvas, rows) if risk_words(rows) else ()
    if marks and (compact(marks[0].get("text")) != "¥" or not 0 < confidence(marks[0]) < .8):
        return None
    overlap = _overlapping_crest_price(rows, canvas, layout) if not marks and risk_words(rows) else ()
    clean = [w for w in rows if w not in marks and w not in overlap]
    if overlap and risk_words(clean):
        return None
    pair = active_pair_before_reward(clean, canvas)
    # A suspect frame can establish a binding for re-observation only.
    # Every clean follow-up and every action still need the normal tab test.
    if not pair and (marks or allow_glint):
        pair = _tab_glint_pair(clean, canvas, layout, follow_up=allow_glint and not marks)
    if not pair:
        return None
    left, trial, master, _ = pair
    area = layout.bounds_ltrb_to_canvas((588, 193, 692, 237), "center", v_anchor="center")
    rank = Evidence.for_frame(rows, canvas).unique(area, TRIAL_TIERS, .90)
    if not rank or rank.height < 24:
        return None
    if marks and confidence(marks[0]) >= .55:
        cx = round(layout.x_to_canvas(640, "center"))
        if not _trial_stars_at(rows, canvas, marks[0], cx, layout.extra_height // 2, require_peer=True):
            return None
    return left.text, trial.text, master.text, rank.text


def _trial_badge_stars(rows, frame, token, hub):
    """Only a complete trial crest may trigger a new observation."""
    from .mp_event_pool import Event
    from .mp_hub import upper_entry

    canvas, layout = _viewport().try_to_height_720p(frame)
    if canvas is None or compact(token.get("text")) != "¥" or not 0 < confidence(token) < .8:
        return False
    dy_mid = layout.extra_height // 2
    if hub and hub.world and Event.TRIAL in hub.centers and upper_entry(rows, frame=canvas):
        cx = hub.centers[Event.TRIAL]
    else:
        from .mp_closed import season_cards
        trial = next((c for c in season_cards(canvas, rows) if c.slot is Event.TRIAL), None)
        if trial:
            cx = trial.x
        elif reward_neighbor_reference(rows, canvas):
            cx = round(layout.x_to_canvas(640, "center"))
        else:
            return False
    return _trial_stars_at(rows, canvas, token, cx, dy_mid)


def _trial_stars_at(rows, canvas, token, cx, dy_mid, *, require_peer=False):
    """A risk on a star can only start an input-free review of this hub."""
    from .mp_event_screen import TRIAL_TIERS

    mw, mh = canvas.shape[1], canvas.shape[0]
    pt = center(token["box"], max_width=mw, max_height=mh)
    if (not pt or abs(pt[1]-(178 + dy_mid)) > 5
            or not all(9 <= z <= 32 for z in token["box"][2:])
            or not isolated_symbols(canvas, rows)):
        return False
    ranks = [r for r in rows if confidence(r) >= .90 and (q := center(r.get("box"), max_width=mw, max_height=mh))
             and abs(q[0]-cx) <= 18 and 206 + dy_mid <= q[1] <= 237 + dy_mid and r["box"][3] >= 24
             and compact(r["text"]) in TRIAL_TIERS]
    if len(ranks) != 1:
        return False
    count = 1 + TRIAL_TIERS.index(compact(ranks[0]["text"]))
    if count == 1 and confidence(token) >= .55:
        return False
    stars = _trial_star_row(canvas, cx, dy_mid, count)
    if not any(abs(pt[0]-x) <= 5 for x, _ in stars):
        return False
    if require_peer or count > 2:
        evidence = Evidence.for_frame(rows, canvas)
        if any(abs(pt[0]-x) > 5 and evidence.unique(
                (x-6, 171+dy_mid, x+7, 185+dy_mid), {"★"}, .90) for x, _ in stars):
            return True
        # Small stars share the same animation phase and can all have weak
        # OCR. Compare them to one another under the shield's continuous rim.
        return _matching_crest_stars(canvas, cx, dy_mid, stars)
    return True


def _matching_crest_stars(canvas, cx, dy_mid, stars):
    """Independent visual peers for a passive review. No stored samples or input."""
    import cv2
    import numpy as np

    if len(stars) < 2 or not 68 <= cx <= canvas.shape[1] - 68:
        return False
    # Require a thin, connected arch above the entire row, with both
    # shoulders lower than the centre. A flat strip or a price fails.
    band = canvas[149+dy_mid:170+dy_mid, int(cx)-68:int(cx)+68]
    rim = cv2.inRange(band, (75, 150, 180), (230, 255, 255)) > 0
    thickness = rim.sum(axis=0)
    if thickness.min() < 2 or thickness.max() > 8:
        return False
    top = rim.argmax(axis=0)
    if (np.max(np.abs(np.diff(top))) > 2
            or not all(2 <= np.median(end) - np.median(top[52:84]) <= 8
                       for end in (top[:16], top[-16:]))):
        return False
    # Match the actual colour and silhouette with a one-pixel allowance
    # for subpixel rendering. The rank, count and each star were checked above.
    patches = [canvas[168+dy_mid:189+dy_mid, x-9:x+9] for x, _ in stars]
    return all(cv2.matchTemplate(a, b[1:-1, 1:-1], cv2.TM_CCOEFF_NORMED).max() >= .93
               for i, a in enumerate(patches) for b in patches[i+1:])


def _trial_star_row(canvas, cx, dy_mid, count):
    """Fit the entire row to its rank. An extra, missing or joined star fails."""
    import cv2
    if not 1 <= count <= 3:
        return ()
    mh, mw = canvas.shape[:2]
    # The badge bobs between the shield's upper edge and the rank's upper
    # stroke. Keep both strokes outside the star component measurements.
    y0, y1 = 168 + dy_mid, 188 + dy_mid
    x0, x1 = int(cx) - 36, int(cx) + 36
    if y0 < 0 or y1 > mh or x0 < 0 or x1 > mw:
        return ()
    gold = cv2.inRange(canvas[y0:y1, x0:x1], (75, 150, 180), (230, 255, 255))
    shapes = sorted(cv2.connectedComponentsWithStats(gold)[2][1:], key=lambda b: b[0])
    if len(shapes) != count:
        return ()
    # Fit one centre and one pitch to the row, instead of accumulating a
    # fixed spacing error on the outer stars as the badge changes scale.
    xs = [x0 + left + w/2 for left, _, w, _, _ in shapes]
    mid = (xs[0] + xs[-1]) / 2
    pitch = (xs[-1] - xs[0]) / (count-1) if count > 1 else 0
    if abs(mid - (cx-1)) > 2.5 or (count > 1 and not 25 <= pitch <= 30):
        return ()
    stars = []
    for index, (left, top, w, h, area) in enumerate(shapes):
        x = xs[index]
        if (abs(x - (xs[0] + index*pitch)) > 1.5 or abs(top+h/2-10) > 2.5
                or not 12 <= w <= 15 or not 11 <= h <= 15 or not 70 <= area <= 108):
            return ()
        widths = (gold[top:top+h, left:left+w] > 0).sum(axis=1)
        if max(widths[:2]) > 4 or max(widths[4:7]) < 12 or widths[-1] > (w+1)//2:
            return ()
        stars.append((round(x), int(top) + 2))  # offsets relative to y=166 for the sweep detector
    return tuple(stars)


def trial_star_tops(canvas, cx, dy_mid, *, single=False):
    """Vertical offsets for pre-OCR animation detection only."""
    return tuple(top for _, top in _trial_star_row(canvas, cx, dy_mid, 1 if single else 2))


def hub_price_recheck(rows, frame, *, paired_only=False):
    """Permit a fresh observation only. No price is removed from the input guard."""
    canvas, layout = _viewport().try_to_height_720p(frame)
    if canvas is None:
        return False
    mw, mh = canvas.shape[1], canvas.shape[0]
    dy_mid = layout.extra_height // 2
    dx_mid = layout.active_left + layout.extra_width // 2
    suspects = [r for r in rows if SPEND.search(compact(r.get("text")).upper())]
    if not suspects and not paired_only and risk_words(rows):
        # Only a fully identified hub can enter the bounded clean-pair review.
        return bool(_overlapping_crest_price(rows, canvas, layout)
                    and reward_neighbor_reference(rows, canvas))
    if len(suspects) != 1:
        return False
    token = suspects[0]
    pt = center(token.get("box"), max_width=mw, max_height=mh)
    if not pt:
        return False
    from .mp_hub import read_hub
    hub = read_hub(rows, frame=canvas)
    if _trial_badge_stars(rows, canvas, token, hub):
        return True
    if paired_only:
        return False
    value = compact(token.get("text"))
    w, h = token["box"][2:]
    symbol = value in ("¥", "€", "$", "£") and 0 < confidence(token) < .55 and 9 <= w <= 32 and 9 <= h <= 32
    thin = (re.fullmatch(r"\d{1,2}[元円]", value) and 0 < confidence(token) < .25
            and h <= 8 and 2*h <= w <= 55)
    bal_xs = tuple(layout.x_to_canvas(x, "right") for x in (497, 650, 826))
    balance = symbol and abs(pt[1]-28) <= 6 and any(abs(pt[0]-x) <= 7 for x in bal_xs)
    if not (balance or ((symbol or thin) and 160 + dy_mid <= pt[1] <= 295 + dy_mid)):
        return False
    rest = [r for r in rows if r is not token]
    if (risk_words(rest) or store_grid(rows, frame=canvas) or (not balance and price_near(rest, token, frame=canvas))
            or re.search("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE", merged(rows))):
        return False
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_event_pool import UPPER_TITLES
    if is_forbidden_purchase_visual(canvas):
        return False
    # Require independent title and rank evidence across the hub, plus a large
    # badge label adjacent to the thin fragment in the same column.
    titles = (*UPPER_TITLES, "试驾挑战", "大师系列赛", "周末系列赛", "对决", "擂台")
    centers = (*hub.centers.values(), hub.arena.x) if hub else tuple(c + dx_mid for c in (210, 495, 780, 1065))
    cards, ranks = set(), set()
    badge = False
    for row in rest:
        p = center(row.get("box"), max_width=mw, max_height=mh)
        if not p or confidence(row) < .9:
            continue
        text = compact(row.get("text"))
        col = min(centers, key=lambda x: abs(p[0]-x))
        if abs(p[0]-col) > 65:
            continue
        if text in titles and 400 + dy_mid <= p[1] <= 475 + dy_mid:
            cards.add(col)
        if re.fullmatch(r"\d{1,6}", text) and 363 + dy_mid <= p[1] <= 395 + dy_mid:
            ranks.add(col)
        if (abs(pt[0]-p[0]) <= 35 and 12 <= p[1]-pt[1] <= 48
                and row["box"][3] >= 24 and re.fullmatch("[一-龥]{2,6}", text)):
            badge = True
    confirmed = cards & ranks
    if balance:
        # Currency artwork beside a balance, never a proof that a transaction is safe.
        balances = {x for r in rest if confidence(r) >= .9 and
                    re.fullmatch(r"[0-9][0-9,]*[+]?", compact(r.get("text")))
                    and (q := center(r.get("box"), max_width=mw, max_height=mh)) and abs(q[1]-28) <= 9
                    for x in bal_xs if 35 <= q[0]-x <= 108}
        return len(confirmed) >= 3 and len(balances) == 3
    return badge and len(confirmed) >= 3 and any(abs(pt[0]-c) <= 45 for c in confirmed)


def vehicle_risk_rows(rows, frame, *, bgr=True):
    """Explain only a weak, isolated symbol matching multiple shields on a verified stats panel."""
    canvas, layout = _viewport().try_to_height_720p(frame)
    suspects = [r for r in rows if compact(r.get("text")) in ("¥", "£", "$", "€")
                and 0 <= confidence(r, 1) < .45]
    if len(suspects) != 1 or canvas is None:
        return rows
    mw, mh = canvas.shape[1], canvas.shape[0]
    token = suspects[0]
    point = center(token.get("box"), max_width=mw, max_height=mh)
    wide = layout.is_ultrawide
    star_y = round(layout.y_to_canvas(199 if wide else 183, "top"))
    if not point or abs(point[1]-star_y) > 6 or not all(9 <= n <= 38 for n in token["box"][2:]):
        return rows
    centers = (tuple(round(layout.x_to_canvas(cx, "center")) for cx in range(814, 1163, 58)) if wide else
               tuple(round(layout.x_to_canvas(cx, "right")) for cx in range(931, 1172, 48)))
    x = min(centers, key=lambda cx: abs(cx-point[0]))
    if abs(point[0]-x) > 6 or price_near(rows, token, frame=canvas):
        return rows
    for row in rows:
        if not re.search(r"\d", compact(row.get("text"))):
            continue
        q = center(row.get("box"), max_width=mw, max_height=mh)
        if not q or (abs(q[1]-point[1]) <= 26 and abs(q[0]-point[0]) <= 76+row["box"][2]/2):
            return rows
    remaining = [r for r in rows if r is not token]
    if (risk_words(remaining) or store_grid(rows, frame=canvas)
            or re.search("确认|取消|价格|确定|是否|CONFIRM|CANCEL|PRICE", merged(rows))):
        return rows
    labels = {compact(r.get("text")): p for r in rows
              if confidence(r) >= .85 and (p := center(r.get("box"), max_width=mw, max_height=mh))}
    rx, ry = labels.get("性能分", (0, 0))
    rx0, rx1 = layout.x_to_canvas(884 if wide else 936, "right"), layout.x_to_canvas(1040, "right")
    lx0, lx1 = layout.x_to_canvas(120, "left"), layout.x_to_canvas(250, "left")
    stats = ("最大速度", "加速", "操控性", "氮气")
    stat_ys = (262, 328, 394, 459)
    hits = max(sum(lx0 <= labels[k][0] <= lx1 and abs(labels[k][1]-layout.y_to_canvas(y, anchor)) <= 16
                   for k, y in zip(stats, stat_ys) if k in labels) for anchor in ("top", "center"))
    if not (rx0 <= rx <= rx1 and 100 <= ry <= 130 and hits >= 3):
        return rows

    import cv2
    from .currency_guard import is_forbidden_purchase_visual
    if is_forbidden_purchase_visual(canvas, bgr=bgr):
        return rows
    strip = cv2.cvtColor(canvas[star_y-15:star_y+16], cv2.COLOR_BGR2GRAY if bgr else cv2.COLOR_RGB2GRAY)
    if x - 19 < 0 or x + 20 > mw:
        return rows
    patch = strip[2:29, x-17:x+18]
    # Dark star surrounded by a bright rim. Compare shape across different
    # metal colours with normalized correlation and two pixels of alignment slack.
    if (patch.std() < 28 or int(patch[17,17])-int(patch[12,17]) < 50
            or int(patch[5 if wide else 8,13])-int(patch[12,17]) < 40):
        return rows
    matches = sum(cv2.matchTemplate(strip[:, cx-19:cx+20], patch,
                                    cv2.TM_CCOEFF_NORMED).max() >= .70
                  for cx in centers if cx != x and 0 <= cx - 19 and cx + 20 <= mw)
    return remaining if matches >= 3 else rows


def risk_record(rows, action, target, *, frame=None):
    """Diagnostic only. A clean screen never grants an action."""
    rows = list(rows)
    mw, mh = _viewport().infer_row_bounds(rows, frame)
    text = spend_text(rows, frame=frame)
    return dict(page=dict(cues=SPEND.findall(text), store=store_grid(rows, frame=frame),
                          system_shade_overlay=detect_system_shade_overlay(rows),
                          channel_or_consent_gate=detect_channel_or_consent_gate(rows),
                          price=bool(re.search(r"[¥$€£]\d|\d(?:元|円|[¥$€£])", text))),
                proposed=dict(action=action, target=target,
                              nearby=[m for row in rows if target and (p := center(row.get("box"), max_width=mw, max_height=mh))
                                      and abs(p[0]-target[0])<=145 and abs(p[1]-target[1])<=45
                                      for m in SPEND.findall(merged([row]))]))


def filter_brand_art(rows, frame, *, bgr=True):
    """Explain unpaired logo colour only on a complete vehicle filter panel."""
    import cv2
    from .currency_guard import PURCHASE_MODAL_ROIS_720P, is_forbidden_purchase_visual
    from .daily_credit_screen import PANEL_TITLE

    frame, layout = _viewport().try_to_height_720p(frame)
    if frame is None or not _viewport().action_layout(frame) or is_forbidden_purchase_visual(frame, bgr=bgr):
        return False
    rows = tuple(rows)
    words = Evidence.for_frame(rows, frame)
    if (risk_words(rows) or receipt_control_veto(rows, frame)
            or re.search(r"消费|不足|现金|USD|CNY|EUR|円|刷新|解锁|跳过|立即|收取|获得|券", words.all_text)
            or any("元" in compact(r.get("text")) and price_near(rows, r, frame=frame) for r in rows)):
        return False
    panel = (
        (PANEL_TITLE, {"筛选条件"}),
        ((44, 122, 205, 173), {"品牌"}),
        ((44, 183, 205, 240), {"已拥有"}),
        ((44, 256, 235, 301), {"排序方式"}),
        ((40, 299, 148, 329), {"升序", "降序"}),
        ((44, 331, 215, 378), {"星级"}),
        ((44, 390, 215, 455), {"性能分"}),
        ((66, 570, 353, 640), {"完成"}),
    )
    project = layout.bounds_ltrb_to_canvas
    if not any(all(words.unique(project(rect, a, v_anchor=v), labels, .85 if i else .9)
                   or labels == {"完成"} and words.unique(project(rect, a, v_anchor="bottom"), labels)
                   for i, (rect, labels) in enumerate(panel))
               for a in ("left", "center") for v in ("top", "center")):
        return False
    x, y, w, h = layout.roi_xywh_to_canvas(PURCHASE_MODAL_ROIS_720P["right_btn"], "center", v_anchor="center")
    if any(not re.fullmatch(r"ARTEGA|BYD|比亚迪|元|比亚迪元", token.text.upper())
           for token in words.region((x, y, x+w, y+h), 0)):
        return False
    pixels = frame[y-h:layout.canvas_height, x-w//4:layout.active_right]
    blue, green, red = cv2.split(pixels if bgr else pixels[..., ::-1])
    bright = (green >= 140) & ((red >= 125) | (blue < 95))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (w//4, h//4))
    return not cv2.erode(bright.astype("uint8"), kernel, borderValue=0).any()


def vehicle_art(rows, frame, *, bgr=True):
    """Only discount unpaired blue paint on a verified five-card information panel."""
    canvas, layout = _viewport().try_to_height_720p(frame)
    if canvas is None:
        return False
    mw, mh = canvas.shape[1], canvas.shape[0]
    dx_mid = layout.active_left + layout.extra_width / 2.0
    dy_mid = layout.extra_height / 2.0
    located = [(compact(r.get("text")).upper(), p) for r in rows
               if confidence(r) >= .55 and (p := center(r.get("box"), max_width=mw, max_height=mh))]
    if not any(t in ("对手信息", "OPPONENTINFO") and abs(x-(640 + dx_mid))<100 and abs(y-(150 + dy_mid))<24
               for t,(x,y) in located):
        return False
    if SPEND.search(spend_text(rows, frame=canvas)) or re.search(
            "确认|是否|取消|确定|CONFIRM|CANCEL|价格|立即刷新", merged(rows)):
        return False
    title = merged(rows)
    # The GP badge may merge into the club name. Require the two aligned
    # identity lines instead, never an arbitrary number elsewhere on screen.
    id_block = (any(t=="用户ID" and 455 + dx_mid < x < 545 + dx_mid and 180 + dy_mid < y < 215 + dy_mid for t,(x,y) in located)
                and any(re.fullmatch(r"\d{5,10}|(?=[A-F0-9]*\d)[A-F0-9]{7}", t)
                        and 475 + dx_mid < x < 575 + dx_mid and 220 + dy_mid < y < 252 + dy_mid for t,(x,y) in located))
    if "用户ID" not in title or not ("邀请加入俱乐部" in title or (
            (id_block or re.search(r"GP(?:\d{3,5}|\d{1,2},\d{3})", title))
            and any(t=="X" and 1125 + dx_mid <= x <= 1195 + dx_mid and 120 + dy_mid <= y <= 175 + dy_mid for t,(x,y) in located))):
        return False
    base_x = 160 + dx_mid
    scores = {round((x - base_x)/219) for t,(x,y) in located
              if abs(y-(464 + dy_mid))<17 and re.fullmatch(r"\d[,.]?\d{3}[RSABCD□]?|\d{3}[CD]",t)
              and abs(x - base_x - 219*round((x - base_x)/219))<42}
    if scores != set(range(5)):
        return False
    # A live lime confirmation area vetoes even when the title is visible behind it.
    px0, py0, pw, ph = layout.roi_xywh_to_canvas((694, 510, 295, 86), "center", v_anchor="center")
    patch = canvas[py0:py0+ph, px0:px0+pw]
    green = patch[:,:,1]
    blue = patch[:,:,0 if bgr else 2]
    return ((green > 215) & (blue < 120)).mean() < .06


def risk_words(rows):
    """Return the matched cues, without persisting account identifiers or OCR lines."""
    rows = list(rows)
    text = merged(rows)
    cues = CRITICAL.findall(text) + SPEND.findall(spend_text(rows))
    return (*cues, "system_shade_overlay") if detect_system_shade_overlay(text) else tuple(cues)


_DIALOG = re.compile(
    "是否|允许|拒绝|登[录陆]|[账帐][号户]|并行存取|顶号|密码|授权|同意|隐私|协议|验证码|绑定|权限|"
    "需要更新|更新游戏|更新版本|立即更新|取消|售价|兑换|付费|订阅|续费|包月|出售|"
    "重试|放弃|退出|LOGIN|SIGNIN|ACCOUNT|PRIVACY|AGREE|AUTHORIZE|CANCEL|PRICE|"
    "CONCURRENT|OTHERDEVICE|DIFFERENTDEVICE|PASSWORD|PINCODE|CONSENT|TERMSOFSERVICE|"
    "UPDATEREQUIRED|UPGRADE|SUBSCRI(?:BE|PTION)|PAYMENT|EXCHANGE|RETRY"
)
_CHOICES = {"回收", "赠送", "ALLOW", "DENY", "ACCEPT"}
# This recognizes a possible caption, never a valid price exception. Input
# verification still requires card geometry, artwork and a matching number.
TRADE_CAPTION = re.compile("交[一-龥]?价格:")


def _has_choice(rows):
    return any(compact(r.get("text")).upper() in _CHOICES for r in rows)


def reminder_conflict(evidence):
    """Preference boxes must never double as consent, login or purchase controls."""
    return bool(_DIALOG.search(evidence.all_text) or "价格" in evidence.all_text
                or "交易" in evidence.all_text or any(w.text.upper() in _CHOICES for w in evidence.words))


def receipt_control_veto(rows, frame, *, decline_ad=False):
    """Negative evidence for ordinary result controls. Callers also veto visual purchases."""
    rows = list(rows)
    aligned = spend_text(rows, frame=frame)
    if RECEIPT_OFFER.search(merged(rows)) or _has_choice(rows) or store_grid(rows, frame=frame):
        return True
    for text in (merged(rows), aligned):
        if (_DIALOG.search(text) or "交易" in text or CRITICAL.search(text)
                or PRICE_OR_CONFIRMATION.search(text)):
            return True
        if any(not decline_ad or cue not in ("广告", "WATCHAD") for cue in SPEND.findall(text)):
            return True
    return False


def reward_prompt_veto(rows, frame, target):
    """Veto competing prompts. Trade captions still require the earned-card verifier."""
    rows = list(rows)
    ev = Evidence.for_frame(rows, frame)
    if _has_choice(rows):
        return True
    captions = sum(bool(TRADE_CAPTION.fullmatch(w.text)) for w in ev.words)
    for text in (ev.all_text, spend_text(rows, frame=frame)):
        if CRITICAL.search(text) or _DIALOG.search(text) or text.count("价格") != captions:
            return True
        labels = re.findall("确定|确认|CONFIRM", text)
        if labels and (len(labels) != 1 or not any(
                w.point == target and w.score >= .90 and w.text.upper() == labels[0] for w in ev.words)):
            return True
    return False


def dialog_conflict(rows, frame):
    """Even one weak prompt fragment blocks gallery recovery and receipt handling."""
    return reminder_conflict(Evidence.for_frame(rows, frame))


def isolated_symbols(frame, rows, *, limit=1):
    """Return candidates for passive observation only, never a filtered OCR list."""
    from .currency_guard import is_forbidden_purchase_visual
    rows = list(rows)
    marks = [r for r in rows if compact(r.get("text")) in ("¥", "$", "€", "£")]
    if (not 1 <= len(marks) <= limit or store_grid(rows, frame=frame)
            or sorted(risk_words(rows)) != sorted(compact(r["text"]) for r in marks)
            or risk_words([r for r in rows if r not in marks])
            or re.search("确认|是否|确定|取消|价格|售价|兑换|重试|暂停|CONFIRM|CANCEL|PRICE", merged(rows))
            or any(price_near(rows, mark, frame=frame) for mark in marks) or is_forbidden_purchase_visual(frame)):
        return ()
    return tuple(marks)


def weak_receipt_symbol(frame, rows):
    """Only request a new capture. A number, another risk or a dialog vetoes retry."""
    marks = isolated_symbols(frame, rows)
    return len(marks) == 1 and 0 < confidence(marks[0], 1.) < .6


def review_delay(minimum, index):
    """Vary the interval so a periodic shine doesn't block the same field on each capture."""
    return minimum + .19 * (index % 4)


def review_wallet(blue, coins):
    """Remember each visible amount across a single, input-free recheck.

    A receipt may have no wallet. Once a field appears it must stay readable
    and unchanged, including if the original observation lacked that field.
    """
    def unchanged(current_blue, current_coins):
        nonlocal blue, coins
        if blue is None:
            blue = current_blue
        if coins is None:
            coins = current_coins
        return (current_blue, current_coins) == (blue, coins)
    return unchanged


def clean_pair(probe, *, interval, attempts=8, agrees=None):
    """Each probe waits, captures, and checks identity and all guards without input.

    Only a recognized transient can return None. Hard vetoes propagate immediately.
    The calling page supplies its own fresh evidence and any cross-frame checks.
    """
    previous = None
    for i in range(attempts):
        evidence = probe(review_delay(interval, i))
        ready = evidence is not None and evidence is not False
        if ready and previous is not None and (agrees is None or agrees(previous, evidence)):
            return evidence
        previous = evidence if ready else None
    return None


def untrusted_risk(raw, reliable):
    """Weak evidence may veto, never authorize. Catch split words and duplicate hits."""
    if len(raw) == len(reliable):
        return False
    return risk_words(raw) != risk_words(reliable)


def garage_logo_rows(rows, frame):
    """Recognize two red diagonal strokes on the blue miniature above a card title."""
    canvas, layout = _viewport().try_to_height_720p(frame)
    if canvas is None:
        return rows
    mw, mh = canvas.shape[1], canvas.shape[0]
    dy_mid = layout.extra_height // 2
    suspects=[r for r in rows if compact(r.get("text"))=="£"]
    if len(suspects)!=1:
        return rows
    token=suspects[0]
    pt=center(token.get("box"), max_width=mw, max_height=mh)
    if not pt or not 0<confidence(token)<.50 or price_near(rows,token,frame=canvas):
        return rows
    x,y=map(round,pt)
    w,h=token["box"][2:]
    if not (8<=w<=14 and 5<=h<=9 and 65<x<mw-80):
        return rows
    row_ys = (229, 471) if dy_mid == 0 else (229, 471, 229 + dy_mid, 471 + dy_mid)
    center_y = min(row_ys, key=lambda cy: abs(y - cy))
    if abs(y - center_y) > 3:
        return rows
    rest=[r for r in rows if r is not token]
    text=merged(rest)
    if ("车辆选择" not in text or "选择参与此赛事的车辆" not in text or risk_words(rest)
            or store_grid(rows, frame=canvas) or re.search("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE",text)):
        return rows
    labels=[r for r in rest if r.get("box") and abs(r["box"][0]-(x-51))<=6
            and confidence(r)>.7 and re.search("[A-Z]",compact(r.get("text")))]
    if not all(any(lo<=r["box"][1]-y<=hi for r in labels) for lo,hi in [(94,104),(111,120)]):
        return rows
    import numpy as np
    if center_y - 8 < 0 or center_y + 8 > mh or x - 10 < 0 or x + 10 > mw:
        return rows
    patch=canvas[center_y-8:center_y+8,x-10:x+10].astype(np.int16)
    blue,green,red=np.moveaxis(patch,2,0)
    if ((blue-red>55)&(blue>120)).mean()<.75:
        return rows
    strokes=(red-blue>35)&(red>120)
    template=np.array([[c=="1" for c in row] for row in (
        "000000110011","000001100110","000011001100","000110011000","001100110000")])
    if any(np.count_nonzero(strokes[6:11,j:j+12]!=template)<=2 for j in (3,4,5)):
        return rest
    return rows


def daily_loot_bg_risk_rows(rows, frame, *, bgr=True):
    """Explain only verified trial copy or a dark gallery decoration away from controls.

    The original OCR remains intact. Missing anchors, additional warnings,
    readable strokes or a changed control always retain the full veto.
    """
    if bgr and frame is not None and any("试驾赛事" in compact(r.get("text")) for r in rows):
        from .engine.screen_risk import wrapped_trial_rows
        if parts := wrapped_trial_rows(rows, frame):
            return [r for r in rows if not any(r is part for part in parts)]
    if frame is None or not any(re.search("[元円]", str(w.get("text", ""))) for w in rows):
        return rows
    canvas, layout = _viewport().try_to_height_720p(frame)
    if canvas is None or canvas.shape[:2] != frame.shape[:2]:
        return rows
    bgr_canvas = canvas if bgr else canvas[:, :, ::-1]
    from .daily_event_screen import disputed_background_amount
    mark = disputed_background_amount(bgr_canvas, rows)
    if mark is None:
        return rows
    x, y, w, h = mark["box"]
    mh, mw = bgr_canvas.shape[:2]
    if x < int(mw * 0.60):
        return rows
    patch = bgr_canvas[y - 6:y + h + 6, x - 6:x + w + 6]
    # Require genuinely dark-maroon background art (near-zero green, dark blue,
    # dim red tint). Any white, yellow, cyan, green, or sharp UI glyph fails.
    if (int(patch[:, :, 1].max()) >= 20 or int(patch[:, :, 0].max()) >= 60
            or float(patch[:, :, 2].mean()) <= float(patch[:, :, 1].mean()) + 15.0):
        return rows
    rest = [r for r in rows if r is not mark]
    if (risk_words(rest) or event_menu_warning(bgr_canvas, rows)
            or dialog_conflict(rows, bgr_canvas)):
        return rows
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_event_screen import _back_arrow
    from .mp_stats import parse_top_bar_currencies
    if (is_forbidden_purchase_visual(bgr_canvas, bgr=True)
            or not _back_arrow(bgr_canvas)):
        return rows
    ev = Evidence.for_frame(rest, bgr_canvas)
    title_rect = layout.bounds_ltrb_to_canvas((40, 170, 500, 290), "left", v_anchor="top")
    if (not ev.unique(title_rect, {"每日车辆战利品"}, .90)
            or "每日车辆战利品活动规则" not in ev.all_text
            or re.search("精选奖励|俱乐部奖励|已结束|过期|已关闭|已截止|比赛结果|比赛奖励|动态奖励", ev.all_text)):
        return rows
    controls = layout.bounds_ltrb_to_canvas((40,620,1240,710), "stretch", v_anchor="bottom")
    if (ev.all_text.count("进入")+ev.all_text.count("领取") != 1
            or not ev.unique(controls, {"进入","领取"}, .90)
            or any(rule.search(spend_text(rest, frame=bgr_canvas))
                   for rule in (PRICE_OR_CONFIRMATION, CRITICAL, SPEND))):
        return rows
    balances = parse_top_bar_currencies(rest, frame=bgr_canvas)
    if any(balances.get(key) is None for key in ("blue_tokens", "coins")):
        return rows
    carousel_top = mh - 300
    clocks = [
        word for word in ev.region((0, carousel_top, mw, mh), .85)
        if re.fullmatch(r"\d{2}天\d{2}小时|\d{2}小时\d{2}分", word.text)
    ]
    if len(clocks) < 2 or max(t.x for t in clocks)-min(t.x for t in clocks) < 120:
        return rows
    return rest


def auto_claim_footnote_rows(rows, frame, *, bgr=True):
    """Exclude only the static non-pass auto-claim footnote on verified daily event hubs."""
    if frame is None or not any("在活动期间购买至尊通行证" in compact(w.get("text")) for w in rows):
        return rows
    canvas, layout = _viewport().try_to_height_720p(frame)
    if canvas is None or canvas.shape[:2] != frame.shape[:2]:
        return rows
    bgr_canvas = canvas if bgr else canvas[:, :, ::-1]
    from .engine.menu_evidence import positive_spend_modal
    from .engine.evidence import Observation

    if positive_spend_modal(Observation(0, 0., bgr_canvas, tuple(rows))):
        return rows
    note_rect = layout.bounds_ltrb_to_canvas((180, 635, 640, 682), "left", v_anchor="bottom")
    sub_rect = layout.bounds_ltrb_to_canvas((180, 650, 640, 702), "left", v_anchor="bottom")
    best_rect = layout.bounds_ltrb_to_canvas((40, 620, 210, 680), "left", v_anchor="bottom")
    play_rect = layout.bounds_ltrb_to_canvas((965, 620, 1230, 705), "right", v_anchor="bottom")
    tab_rect = layout.bounds_ltrb_to_canvas((620, 160, 1230, 240), "right", v_anchor="top")
    mw, mh = bgr_canvas.shape[1], bgr_canvas.shape[0]
    matches = []
    for row in rows:
        txt = compact(row.get("text"))
        if not txt.startswith("在活动期间购买至尊通行证"):
            continue
        if re.search(r"\d|[¥￥$€£]|元|円|确认|确定|取消|支付|充值|立即购买|点券|蓝币", txt):
            return rows
        pt = center(row.get("box"), max_width=mw, max_height=mh)
        if pt is None or not (note_rect[0] <= pt[0] <= note_rect[2] and note_rect[1] <= pt[1] <= note_rect[3]):
            return rows
        matches.append(row)
    if len(matches) != 1:
        return rows
    rest = [r for r in rows if r is not matches[0]]
    if event_menu_warning(bgr_canvas, rows) or dialog_conflict(rows, bgr_canvas):
        return rows
    ev = Evidence.for_frame(rest, bgr_canvas)
    if (not any("最佳用时" in w.text for w in ev.region(best_rect, .85))
            or not any("车辆匹配" in w.text or "所有条件" in w.text for w in ev.region(sub_rect, .85))
            or not ev.unique(play_rect, {"比赛"}, .85)
            or not any(w.text in {"单人奖励", "俱乐部奖励", "排名奖励"} for w in ev.region(tab_rect, .80))):
        return rows
    rest_spend = spend_text(rest, frame=bgr_canvas)
    if (CRITICAL.search(rest_spend) or PRICE_OR_CONFIRMATION.search(rest_spend)
            or any(m.group() != "蓝币" for m in SPEND.finditer(rest_spend))):
        return rows
    return rest
