"""Shared negative evidence. Confidence and location never erase a risk word."""
from __future__ import annotations

import re

from .screen_evidence import center, compact, confidence, merged
from .viewport import infer_row_bounds, layout_of_frame, try_to_height_720p


# Even a weak OCR read may veto an action. Only high-quality reads can permit one.
PRICE_OR_CONFIRMATION = re.compile("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE")
SPEND = re.compile(
    r"购买|买票|补票|充值|支付|消耗|花费|付款|蓝币|点券|代币|补油|补充油量|加油|"
    r"广告|礼包|门票|票数不足|[¥￥$€£]|BUY|PURCHASE|PAYNOW|SPEND|VOUCHER|TOKENS?|"
    r"REFILL|WATCHAD|TICKETS?|\d(?:元|円)"
)
CRITICAL = re.compile(
    r"异地登录|其他设备|另一台设备|重新登录|网络异常|网络中断|连接中断|断开连接|"
    r"连接超时|连接失败|连接错误|连线(?:失败|中断|错误|超时)|重新连接|网络错误|服务器错误|断线|掉线|重连|"
    r"DISCONNECT|LOGGEDINELSEWHERE|CONNECTIONLOST|CONNECTIONERROR|RECONNECT"
)


def spend_text(rows, *, frame=None):
    """Group touching words on one baseline. Retain every individual veto."""
    rows = list(rows)
    mw, mh = infer_row_bounds(rows, frame)
    lines, unknown, fragments = [], [], []
    for row in rows:
        value = compact(row.get("text")).upper()
        if not value:
            continue
        box = row.get("box")
        point = center(box, max_width=mw, max_height=mh)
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
    return "|".join(texts)


def store_grid(rows, *, frame=None):
    """Store navigation rail remains visible even if icon-only prices fail OCR."""
    rows = list(rows)
    mw, mh = infer_row_bounds(rows, frame)
    layout = layout_of_frame(frame)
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
    mw, mh = infer_row_bounds(rows, frame)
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


def reward_neighbor_reference(rows, frame):
    """Read-only identity of the two live series beside an ended reward.

    A single uncertain currency glyph may obscure the trial crest. No filtered
    rows or target ever leave this helper. Actual inputs still require clean OCR.
    """
    from .mp_hub import active_pair_before_reward
    from .mp_event_screen import TRIAL_TIERS
    from .screen_evidence import Evidence
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return None
    marks = isolated_symbols(canvas, rows) if risk_words(rows) else ()
    if marks and (compact(marks[0].get("text")) != "¥" or not 0 < confidence(marks[0]) < .55):
        return None
    pair = active_pair_before_reward([w for w in rows if w not in marks], canvas)
    if not pair:
        return None
    left, trial, master, _ = pair
    area = layout.bounds_ltrb_to_canvas((588, 193, 692, 237), "center", v_anchor="center")
    rank = Evidence.for_frame(rows, canvas).unique(area, TRIAL_TIERS, .90)
    if not rank or rank.height < 24:
        return None
    return left.text, trial.text, master.text, rank.text


def _trial_badge_stars(rows, frame, token, hub):
    """Check a single rookie star or the two smaller gold stars. Wait only."""
    import cv2
    from .mp_event_pool import Event
    from .mp_event_screen import TRIAL_TIERS
    from .mp_hub import upper_entry

    canvas, layout = try_to_height_720p(frame)
    if canvas is None or compact(token.get("text")) != "¥" or not 0 < confidence(token) < .8:
        return False
    mw, mh = canvas.shape[1], canvas.shape[0]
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
    pt = center(token["box"], max_width=mw, max_height=mh)
    if not pt:
        return False
    x, y = pt
    single = abs(x-cx) <= 5 and confidence(token) < .55
    if ((not single and abs(abs(x-cx)-14) > 5) or abs(y-(178 + dy_mid)) > 5
            or not all(9 <= z <= 32 for z in token["box"][2:])
            or not isolated_symbols(canvas, rows)):
        return False
    ranks = [r for r in rows if confidence(r) >= .90 and (q := center(r.get("box"), max_width=mw, max_height=mh))
             and abs(q[0]-cx) <= 18 and 206 + dy_mid <= q[1] <= 237 + dy_mid and r["box"][3] >= 24
             and compact(r["text"]) in TRIAL_TIERS]
    if len(ranks) != 1 or (single and compact(ranks[0]["text"]) != TRIAL_TIERS[0]):
        return False
    y0, y1 = 166 + dy_mid, 193 + dy_mid
    x0, x1 = max(0, int(cx) - 36), min(mw, int(cx) + 36)
    if y1 > mh or x1 - x0 < 72:
        return False
    gold = cv2.inRange(canvas[y0:y1, x0:x1], (75, 150, 180), (230, 255, 255))
    shapes = sorted(cv2.connectedComponentsWithStats(gold)[2][1:], key=lambda b: b[0])
    positions = (35,) if single else (21, 50)
    if len(shapes) != len(positions):
        return False
    for expected, (left, top, w, h, area) in zip(positions, shapes):
        if (abs(left+w/2-expected) > 2 or abs(top+h/2-12) > 2
                or not 12 <= w <= 15 or not 11 <= h <= 15 or not 70 <= area <= 108):
            return False
        widths = (gold[top:top+h, left:left+w] > 0).sum(axis=1)
        if max(widths[:2]) > 4 or max(widths[4:7]) < 12 or widths[-1] > 6:
            return False
    return True


def hub_price_recheck(rows, frame, *, paired_only=False):
    """Permit a fresh observation only. No price is removed from the input guard."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return False
    mw, mh = canvas.shape[1], canvas.shape[0]
    dy_mid = layout.extra_height // 2
    dx_mid = layout.active_left + layout.extra_width // 2
    suspects = [r for r in rows if SPEND.search(compact(r.get("text")).upper())]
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
    """Disambiguate a weak standalone glyph using repeated shields on the same frame.

    Preserve the original OCR for identity, audit and all action proofs. Neither a
    coordinate nor a clean risk result establishes permission to tap.
    """
    canvas, layout = try_to_height_720p(frame)
    suspects = [r for r in rows if compact(r.get("text")) in ("¥", "£", "$", "€")
                and 0 <= confidence(r, 1) < .55]
    if len(suspects) != 1 or canvas is None:
        return rows
    mw, mh = canvas.shape[1], canvas.shape[0]
    token = suspects[0]
    point = center(token.get("box"), max_width=mw, max_height=mh)
    star_y = int(round(layout.y_to_canvas(183, "top")))
    if not point or abs(point[1]-star_y) > 6 or not all(9 <= n <= 38 for n in token["box"][2:]):
        return rows
    centers = tuple(int(round(layout.x_to_canvas(cx, "right"))) for cx in range(931, 1172, 48))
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
    rx0, rx1 = layout.x_to_canvas(936, "right"), layout.x_to_canvas(1040, "right")
    lx0, lx1 = layout.x_to_canvas(120, "left"), layout.x_to_canvas(250, "left")
    stats = ("最大速度", "加速", "操控性", "氮气")
    stat_ys = (262, 328, 394, 459)
    stat_hit_top = sum(
        lx0 <= labels[k][0] <= lx1 and abs(labels[k][1]-y) <= 16
        for k, y in zip(stats, stat_ys) if k in labels)
    stat_hit_mid = sum(
        lx0 <= labels[k][0] <= lx1 and abs(labels[k][1]-layout.y_to_canvas(y, "center")) <= 16
        for k, y in zip(stats, stat_ys) if k in labels)
    if not (rx0 <= rx <= rx1 and 100 <= ry <= 130 and max(stat_hit_top, stat_hit_mid) >= 3):
        return rows

    import cv2
    from .popup_vision import is_modal_top_bar_dimmed
    from .currency_guard import is_forbidden_purchase_visual
    if is_modal_top_bar_dimmed(canvas, bgr=bgr) or is_forbidden_purchase_visual(canvas, bgr=bgr):
        return rows
    strip = cv2.cvtColor(canvas[168:199], cv2.COLOR_BGR2GRAY if bgr else cv2.COLOR_RGB2GRAY)
    if x - 19 < 0 or x + 20 > mw:
        return rows
    patch = strip[2:29, x-17:x+18]
    # Dark star surrounded by a bright rim. Compare shape across different
    # metal colours with normalized correlation and two pixels of alignment slack.
    if (patch.std() < 28 or int(patch[17,17])-int(patch[12,17]) < 50
            or int(patch[8,13])-int(patch[12,17]) < 40):
        return rows
    matches = sum(cv2.matchTemplate(strip[:, cx-19:cx+20], patch,
                                    cv2.TM_CCOEFF_NORMED).max() >= .70
                  for cx in centers if cx != x and 0 <= cx - 19 and cx + 20 <= mw)
    return remaining if matches >= 3 else rows


def risk_record(rows, action, target, *, frame=None):
    """Diagnostic only. A clean screen never grants an action."""
    rows = list(rows)
    mw, mh = infer_row_bounds(rows, frame)
    text = spend_text(rows, frame=frame)
    cues = SPEND.findall(text)
    return dict(page=dict(cues=cues, store=store_grid(rows, frame=frame),
                          price=bool(re.search(r"[¥$€£]\d|\d(?:元|円|[¥$€£])", text))),
                proposed=dict(action=action, target=target,
                              nearby=[m for row in rows if target and (p := center(row.get("box"), max_width=mw, max_height=mh))
                                      and abs(p[0]-target[0])<=145 and abs(p[1]-target[1])<=45
                                      for m in SPEND.findall(merged([row]))]))


def filter_brand_art(rows, frame, *, bgr=True):
    """Identify the static brand grid behind the two sort switches.

    The blue strokes of the third-row logo overlap the generic price ROI.
    Require *every byte* of the entire prospective button to match the clean
    artwork. Another renderer or even one extra pixel fails closed. This proof
    can only disambiguate unpaired paint, never a label, amount or modal.
    """
    from hashlib import sha256
    from .currency_guard import PURCHASE_MODAL_ROIS_720P
    from .screen_evidence import Evidence

    if getattr(frame, "shape", ()) != (720, 1280, 3):
        return False
    words = Evidence.for_frame(rows, frame)
    if not words.unique((42, 70, 245, 126), {"筛选条件"}, .9):
        return False
    if (event_menu_warning(frame, rows) or risk_words(rows)
            or re.search(r"购买|刷新|交易|是否|解锁|跳过|立即|收取|获得|券|付费|花费|[¥￥$€£]", merged(rows))):
        return False
    for rect, labels in (
        ((44, 122, 205, 173), {"品牌"}),
        ((44, 183, 205, 240), {"已拥有"}),
        ((44, 256, 235, 301), {"排序方式"}),
        ((40, 299, 148, 329), {"升序", "降序"}),
        ((44, 331, 215, 378), {"星级"}),
        ((44, 390, 215, 455), {"性能分"}),
        ((66, 570, 353, 640), {"完成"}),
    ):
        if not words.unique(rect, labels, .85):
            return False
    x, y, w, h = PURCHASE_MODAL_ROIS_720P["right_btn"]
    if any(token.text.upper() != "ARTEGA" or abs(token.x-x) > 4 or abs(token.y-(y+30)) > 4
           for token in words.region((x, y, x+w, y+h), 0)):
        return False
    pixels = frame[y:y+h, x:x+w]
    if not bgr:
        pixels = pixels[..., ::-1]
    return sha256(pixels.tobytes()).hexdigest() == "f789dcdf49fc7154b91157f7d4888edc0043b74c9005e56f493c99454be56552"


def vehicle_art(rows, frame, *, bgr=True):
    """Only discount unpaired blue paint on a verified five-card information panel."""
    canvas, layout = try_to_height_720p(frame)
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
    return tuple(CRITICAL.findall(merged(rows)) + SPEND.findall(spend_text(rows)))


def reminder_conflict(evidence):
    """Preference boxes must never double as consent, login or purchase controls."""
    # Even a fragment may veto the acknowledgement. Do not require enough
    # information to identify the specific login, consent or update dialog.
    if re.search("是否|登[录陆]|[账帐][号户]|并行存取|顶号|密码|授权|同意|隐私|协议|验证码|绑定|权限|"
                 "需要更新|更新游戏|更新版本|立即更新|取消|价格|售价|兑换|付费|订阅|续费|包月|交易|出售|"
                 "重试|放弃|退出|LOGIN|SIGNIN|ACCOUNT|PRIVACY|AGREE|AUTHORIZE|CANCEL|PRICE|"
                 "CONCURRENT|OTHERDEVICE|DIFFERENTDEVICE|PASSWORD|PINCODE|CONSENT|TERMSOFSERVICE|"
                 "UPDATEREQUIRED|UPGRADE|SUBSCRI(?:BE|PTION)|PAYMENT|EXCHANGE|RETRY", evidence.all_text):
        return True
    return any(w.text.upper() in {"允许","拒绝","回收","赠送","ALLOW","DENY","ACCEPT"}
               for w in evidence.words)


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


def clean_pair(probe, *, interval, attempts=8):
    """Each probe waits, captures, and checks identity and all guards without input.

    Only a recognized transient can return None. Hard vetoes propagate immediately.
    The calling page supplies its own fresh evidence and any cross-frame checks.
    """
    previous = False
    for i in range(attempts):
        evidence = probe(review_delay(interval, i))
        ready = evidence is not None and evidence is not False
        if ready and previous:
            return evidence
        previous = ready
    return None


def untrusted_risk(raw, reliable):
    """Weak evidence may veto, never authorize. Catch split words and duplicate hits."""
    if len(raw) == len(reliable):
        return False
    return risk_words(raw) != risk_words(reliable)


def garage_logo_rows(rows, frame):
    """Recognize two red diagonal strokes on the blue miniature above a card title."""
    canvas, layout = try_to_height_720p(frame)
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
