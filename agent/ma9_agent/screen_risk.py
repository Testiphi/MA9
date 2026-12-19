"""Shared negative evidence. Confidence and location never erase a risk word."""
from __future__ import annotations

import re

from .screen_evidence import center, compact, confidence, merged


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


def spend_text(rows):
    """Group touching words on one baseline. Retain every individual veto."""
    lines, unknown, fragments = [], [], []
    for row in rows:
        value = compact(row.get("text")).upper()
        if not value:
            continue
        box = row.get("box")
        point = center(box)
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


def store_grid(rows):
    """Store navigation rail remains visible even if icon-only prices fail OCR."""
    labels = {"限时商品包", "卡牌包", "外观自定义", "传奇商店", "每日超能包",
              "限时钜惠", "专享特惠", "新手专属", "热销", "货币"}
    return len({compact(r.get("text")) for r in rows
                if (p := center(r.get("box"))) and p[0] < 265 and p[1] > 65
                and compact(r.get("text")) in labels}) >= 3


def price_near(rows, row):
    """Do not discard even a weak badge-shaped symbol next to a number."""
    pt = center(row.get("box"))
    if not pt:
        return True
    for other in rows:
        if not re.fullmatch(r"\d[\d,.]*", compact(other.get("text"))):
            continue
        q = center(other.get("box"))
        if not q or (abs(q[1]-pt[1]) <= 18 and
                     abs(q[0]-pt[0]) <= (row["box"][2]+other["box"][2])/2+20):
            return True
    return False


def _trial_badge_stars(rows, frame, token, hub):
    """Check the two small gold stars above the trial rank. Wait only."""
    import cv2
    from .mp_event_pool import Event
    from .mp_event_screen import TRIAL_TIERS
    from .mp_hub import upper_entry

    if compact(token.get("text")) != "¥" or not 0 < confidence(token) < .8:
        return False
    if hub and hub.world and upper_entry(rows):
        cx = hub.centers[Event.TRIAL]
    else:
        from .mp_closed import season_cards
        trial = next((c for c in season_cards(frame, rows) if c.slot is Event.TRIAL), None)
        if not trial:
            return False
        cx = trial.x
    x, y = center(token["box"])
    if (abs(abs(x-cx)-14) > 5 or abs(y-178) > 5
            or not all(9 <= z <= 32 for z in token["box"][2:])
            or not isolated_symbols(frame, rows)):
        return False
    ranks = [r for r in rows if confidence(r) >= .90 and (q := center(r.get("box")))
             and abs(q[0]-cx) <= 18 and 206 <= q[1] <= 237 and r["box"][3] >= 24
             and compact(r["text"]) in TRIAL_TIERS]
    if len(ranks) != 1:
        return False
    gold = cv2.inRange(frame[166:193, cx-36:cx+36], (75, 150, 180), (230, 255, 255))
    shapes = sorted(cv2.connectedComponentsWithStats(gold)[2][1:], key=lambda b: b[0])
    if len(shapes) != 2:
        return False
    for expected, (left, top, w, h, area) in zip((21, 50), shapes):
        if (abs(left+w/2-expected) > 2 or abs(top+h/2-12) > 2
                or not 12 <= w <= 15 or not 11 <= h <= 15 or not 70 <= area <= 108):
            return False
        widths = (gold[top:top+h, left:left+w] > 0).sum(axis=1)
        if max(widths[:2]) > 4 or max(widths[4:7]) < 12 or widths[-1] > 6:
            return False
    return True


def hub_price_recheck(rows, frame, *, paired_only=False):
    """Permit a fresh observation only. No price is removed from the input guard."""
    if getattr(frame, "shape", ()) != (720, 1280, 3):
        return False
    suspects = [r for r in rows if SPEND.search(compact(r.get("text")).upper())]
    if len(suspects) != 1:
        return False
    token = suspects[0]
    pt = center(token.get("box"))
    if not pt:
        return False
    from .mp_hub import read_hub
    hub = read_hub(rows)
    if _trial_badge_stars(rows, frame, token, hub):
        return True
    if paired_only:
        return False
    value = compact(token.get("text"))
    w, h = token["box"][2:]
    symbol = value in ("¥", "€", "$", "£") and 0 < confidence(token) < .55 and 9 <= w <= 32 and 9 <= h <= 32
    thin = (re.fullmatch(r"\d{1,2}[元円]", value) and 0 < confidence(token) < .25
            and h <= 8 and 2*h <= w <= 55)
    balance = symbol and abs(pt[1]-28) <= 6 and any(abs(pt[0]-x) <= 7 for x in (497,650,826))
    if not (balance or ((symbol or thin) and 160 <= pt[1] <= 295)):
        return False
    rest = [r for r in rows if r is not token]
    if (risk_words(rest) or store_grid(rows) or (not balance and price_near(rest, token))
            or re.search("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE", merged(rows))):
        return False
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_event_pool import UPPER_TITLES
    if is_forbidden_purchase_visual(frame):
        return False
    # Require independent title and rank evidence across the hub, plus a large
    # badge label adjacent to the thin fragment in the same column.
    titles = (*UPPER_TITLES, "试驾挑战", "大师系列赛", "周末系列赛", "对决", "擂台")
    centers = (*hub.centers.values(), hub.arena.x) if hub else (210, 495, 780, 1065)
    cards, ranks = set(), set()
    badge = False
    for row in rest:
        p = center(row.get("box"))
        if not p or confidence(row) < .9:
            continue
        text = compact(row.get("text"))
        col = min(centers, key=lambda x: abs(p[0]-x))
        if abs(p[0]-col) > 65:
            continue
        if text in titles and 400 <= p[1] <= 475:
            cards.add(col)
        if re.fullmatch(r"\d{1,6}", text) and 363 <= p[1] <= 395:
            ranks.add(col)
        if (abs(pt[0]-p[0]) <= 35 and 12 <= p[1]-pt[1] <= 48
                and row["box"][3] >= 24 and re.fullmatch("[一-龥]{2,6}", text)):
            badge = True
    confirmed = cards & ranks
    if balance:
        # Currency artwork beside a balance, never a proof that a transaction is safe.
        balances = {x for r in rest if confidence(r) >= .9 and
                    re.fullmatch(r"[0-9][0-9,]*[+]?", compact(r.get("text")))
                    and (q := center(r.get("box"))) and abs(q[1]-28) <= 9
                    for x in (497,650,826) if 35 <= q[0]-x <= 108}
        return len(confirmed) >= 3 and len(balances) == 3
    return badge and len(confirmed) >= 3 and any(abs(pt[0]-c) <= 45 for c in confirmed)


def vehicle_risk_rows(rows, frame, *, bgr=True):
    """Disambiguate a weak standalone glyph using repeated shields on the same frame.

    Preserve the original OCR for identity, audit and all action proofs. Neither a
    coordinate nor a clean risk result establishes permission to tap.
    """
    suspects = [r for r in rows if compact(r.get("text")) in ("¥", "£", "$", "€")
                and 0 <= confidence(r, 1) < .55]
    if len(suspects) != 1 or getattr(frame, "shape", None) != (720, 1280, 3):
        return rows
    token = suspects[0]
    point = center(token.get("box"))
    if not point or abs(point[1]-183) > 6 or not all(9 <= n <= 38 for n in token["box"][2:]):
        return rows
    centers = range(931, 1172, 48)
    x = min(centers, key=lambda cx: abs(cx-point[0]))
    if abs(point[0]-x) > 6 or price_near(rows, token):
        return rows
    for row in rows:
        if not re.search(r"\d", compact(row.get("text"))):
            continue
        q = center(row.get("box"))
        if not q or (abs(q[1]-point[1]) <= 26 and abs(q[0]-point[0]) <= 76+row["box"][2]/2):
            return rows
    remaining = [r for r in rows if r is not token]
    if (risk_words(remaining) or store_grid(rows)
            or re.search("确认|取消|价格|确定|是否|CONFIRM|CANCEL|PRICE", merged(rows))):
        return rows
    labels = {compact(r.get("text")): p for r in rows
              if confidence(r) >= .85 and (p := center(r.get("box")))}
    rx, ry = labels.get("性能分", (0, 0))
    stats = ("最大速度", "加速", "操控性", "氮气")
    if not (936 <= rx <= 1040 and 100 <= ry <= 130 and sum(
            120 <= labels[k][0] <= 250 and abs(labels[k][1]-y) <= 16
            for k, y in zip(stats, (262, 328, 394, 459)) if k in labels) >= 3):
        return rows

    import cv2
    from .popup_vision import is_modal_top_bar_dimmed
    from .currency_guard import is_forbidden_purchase_visual
    if is_modal_top_bar_dimmed(frame, bgr=bgr) or is_forbidden_purchase_visual(frame, bgr=bgr):
        return rows
    strip = cv2.cvtColor(frame[168:199], cv2.COLOR_BGR2GRAY if bgr else cv2.COLOR_RGB2GRAY)
    patch = strip[2:29, x-17:x+18]
    # Dark star surrounded by a bright rim. Compare shape across different
    # metal colours with normalized correlation and two pixels of alignment slack.
    if (patch.std() < 28 or int(patch[17,17])-int(patch[12,17]) < 50
            or int(patch[8,13])-int(patch[12,17]) < 40):
        return rows
    matches = sum(cv2.matchTemplate(strip[:, cx-19:cx+20], patch,
                                    cv2.TM_CCOEFF_NORMED).max() >= .70
                  for cx in centers if cx != x)
    return remaining if matches >= 3 else rows


def risk_record(rows, action, target):
    """Diagnostic only. A clean screen never grants an action."""
    text = spend_text(rows)
    cues = SPEND.findall(text)
    return dict(page=dict(cues=cues, store=store_grid(rows),
                          price=bool(re.search(r"[¥$€£]\d|\d(?:元|円|[¥$€£])", text))),
                proposed=dict(action=action, target=target,
                              nearby=[m for row in rows if target and (p := center(row.get("box")))
                                      and abs(p[0]-target[0])<=145 and abs(p[1]-target[1])<=45
                                      for m in SPEND.findall(merged([row]))]))


def vehicle_art(rows, frame, *, bgr=True):
    """Only discount unpaired blue paint on a verified five-card information panel."""
    if getattr(frame, "shape", ()) != (720, 1280, 3):
        return False
    located = [(compact(r.get("text")).upper(), p) for r in rows
               if confidence(r) >= .55 and (p := center(r.get("box")))]
    if not any(t in ("对手信息", "OPPONENTINFO") and abs(x-640)<100 and abs(y-150)<24
               for t,(x,y) in located):
        return False
    if SPEND.search(spend_text(rows)) or re.search(
            "确认|是否|取消|确定|CONFIRM|CANCEL|价格|立即刷新", merged(rows)):
        return False
    title = merged(rows)
    # The GP badge may merge into the club name. Require the two aligned
    # identity lines instead, never an arbitrary number elsewhere on screen.
    id_block = (any(t=="用户ID" and 455<x<545 and 180<y<215 for t,(x,y) in located)
                and any(re.fullmatch(r"\d{5,10}|(?=[A-F0-9]*\d)[A-F0-9]{7}", t)
                        and 475<x<575 and 220<y<252 for t,(x,y) in located))
    if "用户ID" not in title or not ("邀请加入俱乐部" in title or (
            (id_block or re.search(r"GP(?:\d{3,5}|\d{1,2},\d{3})", title))
            and any(t=="X" and 1125<=x<=1195 and 120<=y<=175 for t,(x,y) in located))):
        return False
    scores = {round((x-160)/219) for t,(x,y) in located
              if abs(y-464)<17 and re.fullmatch(r"\d[,.]?\d{3}[RSABCD□]?|\d{3}[CD]",t)
              and abs(x-160-219*round((x-160)/219))<42}
    if scores != set(range(5)):
        return False
    # A live lime confirmation area vetoes even when the title is visible behind it.
    patch = frame[510:596,694:989]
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
    if (not 1 <= len(marks) <= limit or store_grid(rows)
            or sorted(risk_words(rows)) != sorted(compact(r["text"]) for r in marks)
            or risk_words([r for r in rows if r not in marks])
            or re.search("确认|是否|确定|取消|价格|售价|兑换|重试|暂停|CONFIRM|CANCEL|PRICE", merged(rows))
            or any(price_near(rows, mark) for mark in marks) or is_forbidden_purchase_visual(frame)):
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
    if getattr(frame,"shape",None)!=(720,1280,3):
        return rows
    suspects=[r for r in rows if compact(r.get("text"))=="£"]
    if len(suspects)!=1:
        return rows
    token=suspects[0]
    pt=center(token.get("box"))
    if not pt or not 0<confidence(token)<.50 or price_near(rows,token):
        return rows
    x,y=map(round,pt)
    w,h=token["box"][2:]
    if not (8<=w<=14 and 5<=h<=9 and 65<x<1200):
        return rows
    if not (abs(y-229)<=3 or abs(y-471)<=3):
        return rows
    rest=[r for r in rows if r is not token]
    text=merged(rest)
    if ("车辆选择" not in text or "选择参与此赛事的车辆" not in text or risk_words(rest)
            or store_grid(rows) or re.search("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE",text)):
        return rows
    labels=[r for r in rest if r.get("box") and abs(r["box"][0]-(x-51))<=6
            and confidence(r)>.7 and re.search("[A-Z]",compact(r.get("text")))]
    if not all(any(lo<=r["box"][1]-y<=hi for r in labels) for lo,hi in [(94,104),(111,120)]):
        return rows
    import numpy as np
    center_y=229 if y<300 else 471
    patch=frame[center_y-8:center_y+8,x-10:x+10].astype(np.int16)
    blue,green,red=np.moveaxis(patch,2,0)
    if ((blue-red>55)&(blue>120)).mean()<.75:
        return rows
    strokes=(red-blue>35)&(red>120)
    template=np.array([[c=="1" for c in row] for row in (
        "000000110011","000001100110","000011001100","000110011000","001100110000")])
    if any(np.count_nonzero(strokes[6:11,j:j+12]!=template)<=2 for j in (3,4,5)):
        return rest
    return rows
