"""Recognize passive artwork. Never supply a click or a purchase exemption."""
import re

import cv2
import numpy as np

from .currency_guard import is_forbidden_purchase_visual
from .popup_vision import modal_close_evidence, never_show_label, reminder_words
from .screen_evidence import Evidence, center, compact, confidence, merged
from .screen_risk import CRITICAL, SPEND, spend_text, store_grid


def reward_reveal(frame, rows):
    """The pack carousel moves autonomously. This observation permits waiting only."""
    from .viewport import action_layout

    layout = action_layout(frame)
    if layout is None:
        return False
    words = Evidence.for_frame(rows, frame)
    area = layout.bounds_ltrb_to_canvas
    if (not words.unique(area((552, 18, 735, 72), "center", v_anchor="top"), {"恭喜", "恭喜!"}, .8)
            or not words.unique(area((494, 69, 790, 122), "center", v_anchor="top"), {"你获得了这些奖励"}, .90)
            or not words.unique(area((497, 625, 786, 703), "center", v_anchor="bottom"), {"点击任意位置跳过"}, .90)
            or len(list(words.region(area((0, 594, 1280, 720), "stretch", v_anchor="bottom"), 0))) != 1):
        return False
    return not (CRITICAL.search(words.all_text) or SPEND.search(spend_text(rows, frame=frame))
                or store_grid(rows, frame=frame) or is_forbidden_purchase_visual(frame)
                or re.search("是否|确认|确定|取消|领取|继续|再抽|出售|商店|立即|兑换|协议|授权|登录|"
                             "CONFIRM|CANCEL|AGREE|ACCOUNT|PRICE", words.all_text))


def _fading_trade_icon(frame, label, value):
    """Wait-only proof of a hollow token fading in with its own red caption."""
    from .currency_guard import _hollow_trade_center

    x, y = label.point
    top = value.point[1] - 11
    h, w = frame.shape[:2]
    if x < 46 or x + 36 > w or y < 9 or y + 9 >= top or top + 23 > h:
        return False
    caption = frame[y-9:y+9, x-36:x+36]
    blue, green, red = np.median(caption.reshape(-1, 3), axis=0)
    token = frame[top:top+23, x-46:x+4]
    # A bright, missing or unrelated label cannot relax a failed icon check.
    # Either the card is fading in from dark (135..234) or a duplicate-card
    # white flash washes out both red elements while preserving red chroma and
    # the enclosed negative-T cutout.
    flashed = False
    if 135 <= red <= 234 and green < .22*red and .12*red < blue < .58*red:
        mask = cv2.inRange(token, (0, 0, round(.72*red)), (round(.59*red), round(.32*red), 255))
    elif red > 234 and red - green >= 80 and red - blue >= 45:
        flashed = True
        rg = token[:, :, 2].astype(np.int16) - token[:, :, 1].astype(np.int16)
        rb = token[:, :, 2].astype(np.int16) - token[:, :, 0].astype(np.int16)
        mask = np.where(
            (token[:, :, 2] >= 200)
            & (rg >= max(65, round(.55*(red - green))))
            & (rb >= max(35, round(.55*(red - blue)))),
            255,
            0,
        ).astype(np.uint8)
    else:
        return False
    point = _hollow_trade_center(mask)
    if point is None:
        return False
    cx, cy = point
    icon = x - 46 + cx
    if abs(icon-(x-13)) > 5 or abs(cy-11) > 2 or abs(icon-(value.x-value.width/2+11)) > 6:
        return False
    median = np.median(token[mask > 0], axis=0)
    if flashed:
        tb, tg, tr = median
        if (
            max(green, tg) < 45 and max(blue, tb) < 120
            or tr < 220 or tr - tg < 75 or tr - tb < 40
        ):
            return False
        return bool(np.max(np.abs(median - (blue, green, red))) <= 42)
    return bool(np.max(np.abs(median - (blue, green, red))) <= 18)


def _clipped_trade_caption(frame, words, captions):
    """Prove a moving strip by its visible text pixels and an intact adjacent card."""
    from .currency_guard import red_trade_icon
    from .screen_evidence import only
    from .viewport import template_scales

    edge = only(w for w in words.words if w.text in ("价格:", "易价格:"))
    if (not edge or edge.score < .90 or edge.x - edge.width / 2 > 2
            or not 32 <= edge.width <= 84 or not 16 <= edge.height <= 36):
        return None
    # The two blueprint tags, amounts and captions must translate together.
    # The partially obscured T itself cannot establish either a price or a value.
    anchor = min(captions, key=lambda w: w.x)
    if (abs(anchor.y - edge.y) > 3 or not 66 <= anchor.width <= 104
            or not .42 <= edge.width / anchor.width <= .89 or abs(anchor.height - edge.height) > 5):
        return None
    shift = round(anchor.x + anchor.width / 2 - edge.width)
    if shift < 200 or shift > .52 * frame.shape[1]:
        return None
    tags = [w for w in words.words if w.text == "图纸" and w.score >= .90
            and 242 <= anchor.y - w.y <= 337]
    tag = only(w for w in tags if .80 * anchor.width <= w.x - anchor.x <= 1.23 * anchor.width)
    if not tag or not only(w for w in tags if abs(w.y - tag.y) <= 4 and abs(tag.x - w.x - shift) <= 9):
        return None
    values = [w for w in words.words if 12 <= w.y - anchor.y <= 38 and re.search(r"[0-9元円]", w.text)]
    if len(values) != len(captions) + 1 or not all(re.fullmatch("[0-9]{1,5}", w.text) for w in values):
        return None
    partial = only(w for w in values if w.x - w.width / 2 <= 3 and w.x < edge.width)
    if not partial or partial.score < .70:
        return None
    for caption in captions:
        value = only(w for w in values if abs(w.x - caption.x) <= 12)
        if (not value or value.score < .85 or value.text.startswith("0")
                or abs(value.y - partial.y) > 4 or not 16 <= value.y - caption.y <= 32):
            return None
        icon = red_trade_icon(frame, caption.point[0], value.point[1] - 11, template_scales(len(frame)))
        if icon is None or abs(icon - (value.x - value.width / 2 + 11)) > 6:
            return None
        values.remove(value)

    # Compare the lettering on this frame, including its contrast. Red alone
    # cannot distinguish a conversion caption from a price or a solid button.
    y = anchor.point[1]
    extent = round(edge.width) - 3
    strip = frame[y-10:y+10]
    clipped = strip[:, :extent]
    full = strip[:, shift-5:shift+extent+5]
    if clipped.shape[:2] != (20, extent) or full.shape[:2] != (20, extent+10):
        return None
    colors = []
    for part in (clipped, full):
        b, g, r = np.median(part.reshape(-1, 3), axis=0)
        if (r < 190 or g > .20*r or not .12*r < b < .52*r
                or not .055 <= (part[:, :, 1] > .42*r).mean() <= .4):
            return None
        colors.append((b, g, r))
    if np.max(np.abs(np.subtract(*colors))) > 18:
        return None
    score = cv2.matchTemplate(full[:, :, 1], clipped[:, :, 1], cv2.TM_CCOEFF_NORMED)
    return edge if float(score.max()) >= .89 else None


def trade_reveal_wait(frame, rows):
    """Moving reward cards only. An aligned red T can defer a decision, never grant one."""
    from .currency_guard import red_trade_icon
    from .screen_evidence import only
    from .screen_risk import PRICE_OR_CONFIRMATION, dialog_conflict, price_near
    from .viewport import action_layout, template_scales
    layout = action_layout(frame)
    words = Evidence.for_frame(rows, frame)
    if not layout or modal_close_evidence(frame).point:
        return False
    cy = layout.y_to_canvas(360, "center")
    captions = [w for w in words.words if w.text == "交易价格:" and w.score >= .88
                and 126 <= w.y-cy <= 204]
    if not 1 <= len(captions) <= 3 or len(captions) != words.all_text.count("交易价格:"):
        return False
    other = [r for r in rows if compact(r.get("text")) != "交易价格:"]
    if PRICE_OR_CONFIRMATION.search(merged(other)):
        if (len(captions) > 2 or len(words.words) != sum(bool(compact(r.get("text"))) for r in rows)
                or not reward_reveal(frame, rows)):
            return False
        clip = _clipped_trade_caption(frame, words, captions)
        if not clip:
            return False
        # Only this local wait decision can use the match. Never pass a
        # filtered sample on to an action, final receipt, or balance check.
        other = [r for r in other if compact(r.get("text")) != clip.text]
    if PRICE_OR_CONFIRMATION.search(merged(other)) or dialog_conflict(other, frame):
        return False
    # Only a single weak OCR currency prefix at each confirmed hollow T can
    # be isolated. The original words are retained for every later decision.
    for word in words.words:
        if "£" not in word.text:
            continue
        label = only(c for c in captions if abs(c.x-word.x) <= 14 and 16 <= word.y-c.y <= 32)
        if (not label or not .65 <= word.score < .90
                or not re.fullmatch(r"£[1-9][0-9]{0,3}", word.text)):
            return False
        icon = red_trade_icon(frame, label.point[0], word.point[1]-11, template_scales(len(frame)))
        if icon is None:
            if not _fading_trade_icon(frame, label, word):
                return False
        elif abs(icon-(word.x-word.width/2+11)) > 6:
            return False
        captions.remove(label)
    marks = [r for r in rows if "£" in compact(r.get("text"))]
    if (len(marks) != sum("£" in w.text for w in words.words)
            or any(price_near(rows, r, frame=frame) for r in marks)):
        return False
    return reward_reveal(frame, [r for r in rows if r not in marks])


def reveal_symbol_wait(frame, rows, popup):
    """One weak mark in a moving pack. Authorizes no control, only a fresh observation."""
    from .screen_risk import isolated_symbols, price_near
    from .viewport import action_layout

    layout = action_layout(frame)
    if (layout is None or not popup or popup.reason != "unverified_spend"
            or re.search("升级|升星|解锁|激活|付费|续费|订阅|确认|确定|是否|取消|继续|领取|"
                         "购买|充值|支付|售价|兑换|再抽|商店|蓝币|点券|门票|补票|补油|加油|广告|礼包|"
                         "CONFIRM|CANCEL|PRICE|BUY|PAY|SPEND", merged(rows))):
        return False
    y_min = layout.y_to_canvas(181, "center")
    y_max = layout.y_to_canvas(485, "center")
    marks = isolated_symbols(frame, rows)
    if len(marks) == 1:
        mark = marks[0]
        x, y, w, h = mark.get("box") or (0, 0, 0, 0)
        if (0 < confidence(mark) < .40 and y_min <= y <= y_max
                and 9 <= w <= 42 and 9 <= h <= 40):
            return reward_reveal(frame, [r for r in rows if r is not mark])
        return False
    # Foil-pack glints during a blueprint reveal (e.g. "□￥" at conf 0.25 on clipped foil
    # text beside "交易价格:"). Strictly non-digit, low-confidence, isolated from numbers,
    # and MUST reduce to a verified wait-only blueprint_reveal / reward_reveal screen.
    glints = []
    for r in rows:
        t = compact(r.get("text"))
        if not re.fullmatch(r"[^0-9a-zA-Z]?[¥￥$€£]", t):
            continue
        x, y, w, h = r.get("box") or (0, 0, 0, 0)
        if (not 0 < confidence(r) < .40 or not y_min <= y <= y_max
                or not (9 <= w <= 48 and 9 <= h <= 40)
                or price_near(rows, r, frame=frame)):
            return False
        glints.append(r)
    if not 1 <= len(glints) <= 2:
        return False
    cleaned = [r for r in rows if all(r is not g for g in glints)]
    return passive_screen(frame, cleaned) == "blueprint_reveal" or reward_reveal(frame, cleaned)


def _quantity_badge(frame, x, y=235):
    # 15x10 dark-ink template sampled from the unambiguous x1 blueprint.
    if y < 0 or x < 0 or y + 30 > frame.shape[0] or x + 46 > frame.shape[1]:
        return False
    crop = frame[y:y+30, x:x+46]
    if (crop[:, :, 1] > 200).mean() < .60:
        return False
    ink = cv2.resize((crop[:, :, 1] < 128).astype("float32"), (15, 10),
                     interpolation=cv2.INTER_AREA)
    mask = np.array([[int(c) for c in line] for line in (
        "000000000000000", "000000001100000", "000000011100000",
        "011011011100000", "011110001100000", "001110001100000",
        "001110001100000", "011110001100000", "011011001100000",
        "000000000000000")])
    return np.count_nonzero((ink >= .5) != mask) <= 8


def passive_screen(frame, rows, *, bgr=True):
    from .viewport import action_layout

    text = merged(rows)
    if not ("欢迎来到对决模式" in text or "恭喜" in text):
        return None
    layout = action_layout(frame)
    if (layout is None or CRITICAL.search(text)
            or store_grid(rows, frame=frame) or is_forbidden_purchase_visual(frame, bgr=bgr)
            or re.search("确认|确定|是否|取消|领取|继续|抽取|再抽|CONFIRM|CANCEL|AREYOUSURE", text)):
        return None
    image = frame if bgr else frame[:, :, ::-1]
    cw, ch = layout.canvas_width, layout.canvas_height
    cy_mid = int(round(layout.y_to_canvas(390, "center")))
    # A price/confirmation button below the card takes precedence over the art.
    mask = cv2.inRange(image[cy_mid:], (0, 190, 135), (110, 255, 255))
    if cv2.erode(mask, np.ones((17, 58), np.uint8)).any():
        return None

    def at(label, x, y, dx=40, dy=20, floor=.80, *, anchor="center", v_anchor="top"):
        px, py = layout.point_to_canvas((x, y), anchor, v_anchor=v_anchor)
        hits = []
        for r in rows:
            p = center(r.get("box"), max_width=cw, max_height=ch)
            if (p and abs(p[0]-px) <= dx and abs(p[1]-py) <= dy
                    and confidence(r) >= floor and re.fullmatch(label, compact(r.get("text")))):
                hits.append(r)
        return hits[0] if len(hits) == 1 else None

    close = modal_close_evidence(frame, bgr=bgr)
    cross = close.point
    ignored = []
    if (getattr(frame, "shape", ()) == (720, 1280, 3)
            and cross and 1140 <= cross[0] < 1220 and 100 <= cross[1] < 165
            and at("信息", 635, 130) and at("欢迎来到对决模式", 640, 215)
            and at("未取得排名", 635, 372)):
        # A checkbox requires its own risk and state checks. Never give
        # the old, close-only path ownership of the reminder version.
        if reminder_words(rows) or any(never_show_label(r.get("text")) for r in rows):
            return None
        kind = "duel_info"
    elif (getattr(frame, "shape", ()) == (720, 1280, 3)
          and not close.candidate and at("恭喜!?", 250, 52) and at("擂台币", 468, 263)
          and at("蓝币", 710, 263) and at("[0-9]+", 405, 452) and at("[0-9]+", 650, 452)):
        ignored.append(at("蓝币", 710, 263))
        kind = "rank_countup"
    elif (not close.candidate
          and at("恭喜!?", 630, 45, dx=55, dy=24)
          and at("你获得了这些奖励", 640, 90, dx=55, dy=24)
          and at("点击任意位置跳过", 640, 664, dx=55, dy=26, v_anchor="bottom")):
        # Passive wait ONLY (returns REWARD_ANIMATION, zero clicks) while a free
        # reward pack reveals maxed blueprint cards carrying "交易价格:" / "交易t".
        # Weak "¥1" badge glints still strictly require _quantity_badge verification.
        band_top = layout.y_to_canvas(465, "center")
        band_bot = layout.y_to_canvas(545, "center")
        card_top = layout.y_to_canvas(165, "center")
        card_bot = layout.y_to_canvas(260, "center")
        has_blueprint = any(
            compact(r.get("text")) == "图纸" and confidence(r) >= .80
            and (pt := center(r.get("box"), max_width=cw, max_height=ch)) is not None
            and card_top <= pt[1] <= card_bot + 20
            for r in rows
        )
        has_rarity = any(
            re.fullmatch("(特殊|稀有|史诗)?卡牌", compact(r.get("text"))) and confidence(r) >= .75
            for r in rows
        )
        if not (has_blueprint and has_rarity):
            return None
        trade_pills = [
            r for r in rows
            if (pt := center(r.get("box"), max_width=cw, max_height=ch)) is not None
            and band_top <= pt[1] <= band_bot
            and re.fullmatch(r"交易价格:?|交易[价t]?", compact(r.get("text")))
        ]
        if not trade_pills:
            return None
        for pill in trade_pills:
            pt = center(pill.get("box"), max_width=cw, max_height=ch)
            assert pt is not None
            px, py = pt
            # If a weak "¥1" OCR glint sits on this card's x1 badge, require the exact x1 artwork.
            badge_y = layout.y_to_canvas(248, "center")
            weak_hits = [
                r for r in rows
                if compact(r.get("text")) == "¥1" and 0 < confidence(r) < .70
                and (wp := center(r.get("box"), max_width=cw, max_height=ch)) is not None
                and abs(wp[0] - (px + 76)) <= 16 and abs(wp[1] - badge_y) <= 14
            ]
            if weak_hits:
                if not _quantity_badge(image, int(round(px + 58)), int(round(badge_y - 13))):
                    return None
                ignored.extend(weak_hits)
            # On 1280x802 or mid-motion frames, the hollow red T under "交易价格:" can OCR as "£20".
            # Tolerate ONLY directly underneath a verified trade pill for passive WAIT (zero clicks).
            for r in rows:
                if (re.fullmatch(r"£[1-9][0-9]{0,3}", compact(r.get("text")))
                        and 0 < confidence(r) < .90
                        and (wp := center(r.get("box"), max_width=cw, max_height=ch)) is not None
                        and abs(wp[0] - px) <= 14 and 14 <= wp[1] - py <= 36):
                    ignored.append(r)
            ignored.append(pill)
        kind = "blueprint_reveal"
    else:
        return None
    remaining = spend_text([r for r in rows if all(r is not skip for skip in ignored)])
    if SPEND.search(remaining) or re.search("价格|售价|兑换|结算支付", remaining):
        return None
    return kind
