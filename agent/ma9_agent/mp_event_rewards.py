"""Rotating series result buttons and proof of a free promotion and matching receipt."""
from __future__ import annotations

from dataclasses import dataclass
import re

import cv2

from .gauntlet_guard import Halt, require_clear
from .mp_event_screen import TRIAL_TIERS
from .popup_recognition import FREE_REWARD_TITLES
from .screen_evidence import Evidence, compact, only, words_in
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, risk_words, spend_text, store_grid
from .viewport import action_layout, layout_of_frame


# Fixed panels in (y, x, width, height) order. The replay behind them moves.
SETTLEMENT_ANCHORS = {
    "standings": ((61, 580, 300, 29), (615, 75, 386, 70), (635, 478, 200, 35)),
    "rewards": ((62, 292, 185, 33), (107, 244, 250, 32), (205, 74, 121, 24)),
    "skip_ad": ((62, 292, 185, 33), (107, 244, 250, 32), (495, 945, 220, 45)),
    "showcase": ((32, 564, 150, 40), (80, 505, 270, 28)),
}


def reward_badge_wait(words, popup, *, frame=None):
    """Reobserve a weak currency glyph on the XP crest. Never authorize a tap."""
    if not popup or popup.reason != "unverified_spend":
        return False
    rows = Evidence.for_frame(words, frame)
    area = layout_of_frame(frame).bounds_ltrb_to_canvas
    crest = only(w for w in rows.region(area((957, 55, 1021, 122), "right", v_anchor="top"), 0)
                 if w.text in ("£", "¥", "$", "€") and 0 < w.score < .25
                 and 25 <= w.width <= 46 and 25 <= w.height <= 46)
    return bool(crest and sorted(risk_words(words)) == sorted([crest.text, "广告"])
                and not store_grid(words, frame=frame)
                and not PRICE_OR_CONFIRMATION.search(rows.all_text + "|" + spend_text(words, frame=frame))
                and not any(re.search(r"\d", w.text) for w in rows.region(area((888,45,1080,123), "right", v_anchor="top"),0))
                and rows.unique(area((220,25,510,115), "left", v_anchor="top"), {"比赛奖励"}, .9)
                and rows.unique(area((40,440,250,540), "left", v_anchor="bottom"), {"总金币"}, .9)
                and rows.unique(area((920,119,1100,162), "right", v_anchor="top"), {"名人堂每日经验上限"}, .9)
                and rows.unique(area((900,473,1210,576), "right", v_anchor="bottom"), {"观看广告"}, .9)
                and rows.unique(area((930,600,1264,704), "right", v_anchor="bottom"), {"错失机会"}, .9))


def rating_offer(words, *, frame=None):
    """Only identifies the transition. Never supplies a target."""
    rows = Evidence.for_frame(words, frame)
    area = layout_of_frame(frame).bounds_ltrb_to_canvas
    return (rows.unique(area((220, 25, 510, 115), "left", v_anchor="top"), {"比赛奖励"}, .88) is not None
            and rows.unique(area((830, 473, 1210, 576), "right", v_anchor="bottom"), {"观看广告", "免费"}, .88) is not None
            and "总金币" in rows.all_text and "评级分" in rows.all_text
            and not CRITICAL.search(rows.all_text)
            and not re.search(r"购买|支付|确认|花费|充值|点券|消耗|付款|[¥￥$€£]|BUY|PAY", rows.all_text))


def settlement_button(frame, words, target):
    """Return a deduplication key only for an enabled, labelled post-race control."""
    layout = action_layout(frame)
    if layout is None:
        return None

    def bottom(rect):
        return layout.bounds_ltrb_to_canvas(rect, "right", v_anchor="bottom")

    x, y = target
    l, t, r, b = bottom((972, 608, 1190, 693))
    if not (l <= x <= r and t <= y <= b):
        return None
    rows = Evidence.for_frame(words, frame)
    label_area = bottom((930, 600, 1264, 704))
    labels = list(words_in(rows, label_area, 0))
    if len(labels) != 1 or labels[0][0] not in ("继续", "错失机会", "领取", "下一步"):
        return None
    label, cx, cy = labels[0]
    if (abs(x - cx) > 5 or abs(y - cy) > 5
            or not list(words_in(rows, label_area, .89))):
        return None
    text = rows.all_text
    if PRICE_OR_CONFIRMATION.search(text + "|" + spend_text(words, frame=frame)):
        raise Halt("event_settlement_risk")
    if (CRITICAL.search(text) or re.search(r"购买|消耗|支付|充值|点券|补票|补油|解锁车辆|车辆升星|花费|取消|"
                                          r"门票|加油|PURCHASE|SPEND|VOUCHER|REFILL|PAYNOW|CANCEL|BUY", text)):
        raise Halt("event_settlement_risk")
    if any(SPEND.search(w.text) for w in rows.region(bottom((910, 590, 1280, 720)), 0)):
        raise Halt("event_settlement_risk")
    b, g, r = cv2.split(frame[y-20:y+20, x-80:x+80])
    lime = ((g > 175) & (r > 119) & (b < 90)).mean() > .7
    white = ((g > 200) & (r > 200) & (b > 195)).mean() > .67
    if label == "错失机会":
        # The upper "free" button can start a video. Only the separate
        # lower refusal is eligible, including when the offer caption scrolls.
        offer = "观看广告" in text or (
            "比赛奖励" in text and "总金币" in text and "评级分" in text
            and rows.unique(bottom((900, 480, 1190, 572)), {"免费"}, .92))
        return "skip_ad" if white and offer and not re.search(r"[¥￥$€£]|确认|付款", text) else None
    if "观看广告" in text or rating_offer(words, frame=frame):
        return None
    if "比赛奖励" in text or "总金币" in text:
        return "rewards" if lime and label == "继续" else None
    if "你的用时" in text and "你的排名" in text:
        return "standings" if lime and label == "继续" else None
    # Use the same title vocabulary as the popup engine. A title alone
    # supplies no authority: require the labelled, enabled control and, for
    # any currency reward, prove that the text belongs to an item card.
    if not (white or lime) or label not in ("继续", "领取", "下一步"):
        return None
    top = layout.bounds_ltrb_to_canvas((28, 10, 1170, 180), "stretch", v_anchor="top")
    headings = [w for w in rows.region(top, .80)
                if any(compact(t) in w.text.upper() for t in FREE_REWARD_TITLES)]
    if not headings or re.search(r"[¥$€£]|广告|确认|解锁|升星|升级", text):
        return None
    if "蓝币" in text and not reward_layout(words, frame=frame):
        raise Halt("event_reward_layout_unverified")
    return "showcase"


@dataclass(frozen=True)
class PromotionReward:
    league: str
    amount: int
    target: tuple[int, int]


def _award(rows, item, quantity):
    """A denomination in the artwork and a positive amount in the card footer."""
    token = only(rows.region(item, 0))
    number = only(rows.region(quantity, 0))
    if (not token or token.text != "蓝币" or token.score < .92
            or not number or not re.fullmatch("[1-9][0-9]{0,3}", number.text) or number.score < .92):
        return None
    return token, number


def _clear_except_award(sample, artwork):
    # Only the exact, positively identified currency label belongs to the
    # award. All other evidence, including weak and unlocated words, can veto.
    if PRICE_OR_CONFIRMATION.search(spend_text(sample.words, frame=sample.frame)):
        return False
    other = [r for r in sample.words if Evidence.for_frame([r], sample.frame).words != (artwork,)]
    if len(other) != len(sample.words) - 1:
        return False
    try:
        require_clear(sample, words=other)
    except Halt:
        return False
    return True


def _promotion_heading(rows, area, league):
    return (rows.unique(area((210, 22, 408, 67), "left", v_anchor="top"), {"晋级奖励"}, .92),
            rows.unique(area((210, 70, 408, 121), "left", v_anchor="top"), {league + "联赛"}, .92),
            rows.unique(area((201, 125, 610, 195), "left", v_anchor="top"), {"在系列赛中晋级新联赛的奖励"}, .92),
            rows.unique(area((1020, 612, 1240, 693), "right", v_anchor="bottom"), {"领取"}, .92))


def next_classic_chest_league(row):
    """Placement can give several chests, strictly descending from the starting shield."""
    from .models import League

    lobby = row.get("lobby") or {}
    if lobby.get("league") != row.get("player_league"):
        return None
    claimed = row.get("promotion_claims", [])
    if not isinstance(claimed, list) or bool(row.get("promotion_claimed")) != bool(claimed):
        return None
    try:
        tier = League.from_label(lobby.get("league"))
        if lobby.get("league_source") != "starting_shield":
            return None if claimed else League(int(tier)+1).label
        for prior in claimed:
            if prior != tier.label:
                return None
            tier = League(int(tier)-1)
        return tier.label
    except (TypeError, ValueError):
        return None


def _crest_mark(frame, league, word, storage):
    """The raised game logo is often read as a digit. Require the crest AND its logo."""
    from .viewport import template_scales
    from .vision import AmbiguousTemplate, best_template_peak, load_template

    # The OCR of the same mark varies across frames. Use its shape and keep
    # price markers, currency signs and multi-character labels out of this rule.
    weak_crest = word.text == "可" and word.score < .35
    if storage is None or not (weak_crest or re.fullmatch(r"[A-Za-z0-9日\x60]", word.text)):
        return False
    reference = load_template(storage.image_root, f"navigation/loop/player_{league}.png", None)
    if reference is None:
        return False
    bounds = action_layout(frame).bounds_ltrb_to_canvas((30, 12, 229, 239), "left", v_anchor="top")
    base = cv2.resize(reference, (116, 159))
    # The large promotion shield and the compact division shield use the same
    # artwork with different base sizes, independent of the viewport scale.
    samples = ((s*w/116, cv2.resize(reference, (round(w*s), round(h*s))))
               for w,h in ((116,159),(120,165)) for s in template_scales(frame.shape[0]))
    try:
        hit = best_template_peak(frame, bounds, base, samples, unique_above=.89, smooth=7)
    except AmbiguousTemplate:
        return False
    if not hit or hit.score < .89:
        return False
    x, y, width, height = hit.box
    if (abs(word.x-x-width*.47) > width*.06 or abs(word.y-y-height*.12) > height*.05
            or max(word.width, word.height) > width*.27):
        return False
    # A matching outline alone is insufficient if text covers the top of the shield.
    crop = cv2.resize(frame[y:y+height, x:x+width], (116, 159))
    glyph = cv2.GaussianBlur(base, (3, 3), 0)[4:33, 43:70]
    found = cv2.matchTemplate(cv2.GaussianBlur(crop, (3, 3), 0)[:41, 35:78], glyph, cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(found)[1] >= .82


def _classic_chest_page(frame, words, popup, league, *, read_badge=None, storage=None):
    """A single free chest. Confirm both league badges, artwork caption and the gold CTA."""
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_closed import _gold_button
    from .popup_model import CommonPopupKind, PopupActionKind
    layout = action_layout(frame)
    if (not layout or not popup or popup.kind != CommonPopupKind.SETTLEMENT_CONTINUE
            or popup.action != PopupActionKind.CLICK_TARGET or not popup.target
            or popup.reason != "bottom_right_settlement_continue"):
        return None
    rows = Evidence.for_frame(words, frame)
    text = rows.all_text
    if (risk_words(words) or SPEND.search(text) or PRICE_OR_CONFIRMATION.search(text+"|"+spend_text(words,frame=frame))
            or store_grid(words,frame=frame) or is_forbidden_purchase_visual(frame)
            or re.search("商店|开包|购买|免费|再抽|确认|交易|价格|升星|升级|解锁|刷新|兑换|广告|连抽",text)
            or any(text.count(t) != 1 for t in ("晋级奖励","晋级宝箱","领取"))):
        return None
    area = layout.bounds_ltrb_to_canvas
    heading = _promotion_heading(rows, area, league)
    badge = rows.unique(area((60, 65, 180, 117), "left", v_anchor="top"), {league}, .90)
    if badge and badge.score < .92:
        # A low full-frame read must agree with a strong isolated badge read.
        roi = layout.roi_xywh_to_canvas((67, 69, 98, 52), "left", v_anchor="top")
        local = read_badge(frame, roi) if read_badge else ()
        if (len(local) != 1 or compact(local[0].get("text")) != league
                or float(local[0].get("confidence") or 0) < .95):
            return None
    expected = [*heading, badge,
                rows.unique(area((60, 118, 180, 160), "left", v_anchor="top"), {"联赛"}, .92),
                rows.unique(area((566, 325, 702, 373), "center", v_anchor="center"), {league}, .92),
                rows.unique(area((566, 374, 702, 416), "center", v_anchor="center"), {"联赛"}, .92),
                rows.unique(area((555, 435, 726, 507), "center", v_anchor="center"), {"晋级宝箱"}, .92)]
    if not all(expected):
        return None
    claim = heading[-1]
    if (claim.score < .95 or popup.target != claim.point or not _gold_button(frame, claim.point)
            or not claim.inside(area((1092, 630, 1166, 676), "right", v_anchor="bottom"))):
        return None
    # Ignore only small non-interactive glyphs in the emblem and info/system icons.
    # Weak prices and unlocated labels cannot be dismissed as decoration.
    if sum(bool(compact(r.get("text"))) for r in words) != len(rows.words):
        return None
    crest_mark = False
    for w in rows.words:
        if w in expected:
            expected.remove(w)
        elif (w.inside(area((552, 0, 600, 26), "center", v_anchor="top"))
              and len(w.text) == 1 and not w.text.isalnum() and w.score < .90):
            continue
        elif not crest_mark and _crest_mark(frame, league, w, storage):
            crest_mark = True
        elif (w.inside(area((571, 242, 602, 271), "center", v_anchor="center"))
              and w.text in ("日", "0", "i", "I") and w.score < .5):
            continue
        else:
            return None
    return None if expected else claim.point


def _trade_strip(frame, rows, caption):
    """One earned blueprint, the passive trade value and the red hollow T below it."""
    from .currency_guard import red_trade_icon
    from .viewport import template_scales

    layout = action_layout(frame)
    scales = template_scales(layout.canvas_height)
    x, y = caption.point
    if caption.score < .90 or not 115 <= x <= layout.canvas_width-115:
        return None
    cy = layout.y_to_canvas(360, "center")
    scale = min(scales, key=lambda s: abs(y - cy - 144*s))
    if abs(y-cy-144*scale) > 6:
        return None

    def field(pattern, dx, ref_y, width, height, threshold):
        return only(w for w in rows.words if w.score >= threshold and re.fullmatch(pattern, w.text)
                    and abs(w.x-x-dx*scale) <= width and abs(w.y-cy-(ref_y-360)*scale) <= height)

    value = field(r"[Tf↑]?[1-9][0-9]{0,3}", 0, 528, 12, 6, .70)
    if (not value or not field("(特殊|稀有|史诗)卡牌", 0, 192, 13, 11, .9)
            or not field("图纸", 84, 224, 16, 9, .9)
            or not field("[xX×][1-9][0-9]?", 76, 249, 16, 11, .8)):
        return None
    icon = red_trade_icon(frame, x, round(y+24*scale)-11, scales)
    if icon is None or (not value.text.isdigit() and abs(value.x-value.width/2+10-icon) > 9):
        return None
    return x, y, value.text.lstrip("Tf↑")


def _receipt_marks(frame, storage):
    """Use the same daily prize artwork and unobscured white Continue control."""
    from .vision import match_template
    if storage is None:
        return False
    layout = action_layout(frame)
    for key, box, anchor, vertical in (("prize", (470, 0, 350, 135), "center", "top"),
                                       ("prize_next", (1020, 610, 250, 104), "right", "bottom")):
        rect = layout.roi_xywh_to_canvas(box, anchor, v_anchor=vertical)
        if not match_template(frame, storage.image_root, f"daily_loot/{key}.png", rect, .93, unique=True)[0]:
            return False
    return True


def _part_receipt(frame, rows, words):
    """Prove the two passive upgrade captions on the three import-part cards."""
    from .viewport import template_scales

    text = rows.all_text
    original = text + "|" + spend_text(words, frame=frame)
    if (text.count("升级") != 2 or text.count("特殊卡牌") != 3 or text.count("进口零件") != 3
            or SPEND.search(original) or PRICE_OR_CONFIRMATION.search(original) or CRITICAL.search(original)
            or re.search("图纸|金币|红币|折扣|改装|应用|安装|出售|兑换", original)):
        return None
    layout = action_layout(frame)
    cx = layout.x_to_canvas(640, "center")
    cy = layout.y_to_canvas(360, "center")
    cards = sorted((w for w in rows.words if w.text == "特殊卡牌"), key=lambda w: w.x)
    if len(cards) != 3 or len([w for w in rows.words if w.text == "升级"]) != 2:
        return None
    scale = min(template_scales(layout.canvas_height), key=lambda s: abs(cards[-1].y-cy+168*s))
    names = []
    for index, card in enumerate(cards):
        x = round(card.x)

        def field(pattern, dx, y, margin=12, score=.90):
            return only(w for w in rows.words if w.score >= score and re.fullmatch(pattern, w.text)
                        and abs(w.x-x-dx*scale) <= margin and abs(w.y-cy-(y-360)*scale) <= 8)

        if (card.score < .93 or abs(x-cx+(2-index)*282*scale) > 12 or abs(card.y-cy+168*scale) > 8
                or not field("进口零件", 65, 226) or not field("[xX×]1", 75, 253, score=.70)
                or (index and not field("升级", -86, 439, score=.92))):
            return None
        name = (field("气推进", -30, 464) if not index
                else field("最高速度|加速|操控性|氮气推进", -53, 464, margin=20))
        if not name:
            return None
        # Cyan background immediately above each caption, clear of the art.
        y = round(cy+44*scale)
        patch = frame[y-4:y+5, x-12:x+13, :3]
        if patch.shape != (9, 25, 3):
            return None
        b, g, r = cv2.split(patch)
        if ((b > 180) & (g > 85) & (g < 165) & (r < 45)).mean() < .82:
            return None
        names.append(name.text + "x1")
    return "parts:" + ",".join(names)


def _catalog_pack_label(frame, rows, caption, scale, storage, read_brand):
    """Short codes and small long names need a complete, unambiguous blueprint card."""
    from .mp_event_selection import catalog_for_events

    if not storage or not read_brand:
        return None
    x, y = caption.point

    def field(rx, dx, dy, width, height, confidence):
        return only(w for w in rows.words if abs(w.x-x-dx*scale) <= width*scale
                    and abs(w.y-y-dy*scale) <= height*scale and w.score >= confidence
                    and re.fullmatch(rx, w.text))

    model = field(r"[A-Z0-9.&/-]{2,36}", 0, -34, 101, 8, .94)
    maker = field(r"[A-Za-z0-9.&/-]{3,22}", -44, -65, 62, 6, .75)
    grade = field("[DCBAS]", -79, -106, 11, 6, .92)
    rarity = field("特殊卡牌|稀有卡牌|史诗卡牌", 0, -312, 10, 6, .93)
    blueprint = field("图纸", 86, -281, 10, 6, .93)
    count = field(r"[xX×][1-9][0-9]?", 74, -254, 11, 6, .85)
    if not (model and maker and grade and rarity and blueprint and count):
        return None
    if len(model.text) < 4 and not re.search("[A-Z]", model.text):
        return None
    if maker.score >= .95:
        brand = maker.text
    else:
        # The black maker strip has a white border. Keep the inner text for
        # the English recognizer. The full-screen purchase veto still applies.
        mx, my = maker.point
        roi = (mx-round(maker.width*.42), my-round(9*scale), round(maker.width*.84), round(18*scale))
        if roi[0] < 0 or roi[2] < 18 or roi[0]+roi[2] > frame.shape[1]:
            return None
        local = read_brand(frame, roi)
        if len(local) != 1 or risk_words(local) or local[0].get("confidence", 0) < .93:
            return None
        brand = compact(local[0].get("text"))
        if not re.fullmatch(r"[A-Za-z0-9.&/-]{3,22}", brand):
            return None
    identity = (brand+model.text).upper()
    matches = [v for v in catalog_for_events(storage.bundle_root).values()
               if v["class"] == grade.text and compact(v["title"]).upper() == identity]
    return identity if len(matches) == 1 else None


def _pack_trades(frame, rows, captions, *, storage=None, read_brand=None):
    """A scrolled row of maxed car cards. Require the whole caption / T / amount triplet."""
    from .currency_guard import red_trade_icon
    from .viewport import template_scales

    layout = action_layout(frame)
    if not layout or len(captions) != 3:
        return None
    scales = template_scales(layout.canvas_height)
    cy = layout.y_to_canvas(360, "center")
    ordered = sorted(captions, key=lambda w: w.x)
    cx = layout.x_to_canvas(640, "center")
    for scale in scales:
        trades = []
        for index, caption in enumerate(ordered):
            x, y = caption.point
            # The left edge of card one may be clipped, never its caption.
            if (caption.score < .90 or abs(x - cx - (index-2)*283*scale) > 8
                    or abs(y - cy - 144*scale) > 5 or x < 48):
                break
            labels = [w for w in rows.words if w.score >= .88 and abs(w.y - y + 36*scale) <= 7
                      and abs(w.x-x) < 94*scale and re.fullmatch("[A-Z0-9 .&/-]{4,}", w.text)
                      and re.search("[A-Z]{2}", w.text)]
            amount = only(w for w in rows.words if w.score >= .70 and abs(w.x-x) <= 12
                          and abs(w.y-y-24*scale) <= 5 and re.fullmatch("[Tf↑]?[1-9][0-9]{0,3}", w.text))
            if not amount or len(labels) > 1:
                break
            name = labels[0].text if labels else _catalog_pack_label(
                frame, rows, caption, scale, storage, read_brand)
            if not name:
                break
            icon = red_trade_icon(frame, x, round(y + 24*scale)-11, scales)
            if icon is None or (not amount.text.isdigit() and abs(amount.x-amount.width/2+10-icon) > 9):
                break
            trades.append((x, y, name + ":" + amount.text.lstrip("Tf↑")))
        if len(trades) == 3:
            return tuple(trades)
    return None


def _classic_receipt_page(frame, words, popup, *, storage=None, carousel=False, read_brand=None):
    """Final free showcase only. No skipping the reveal or clicking a trade label."""
    from .currency_guard import is_forbidden_purchase_visual
    from .popup_model import CommonPopupKind, PopupActionKind

    layout = action_layout(frame)
    if (not layout or not popup or popup.kind != CommonPopupKind.SETTLEMENT_CONTINUE
            or popup.action != PopupActionKind.CLICK_TARGET or not popup.target
            or popup.reason != "settlement_congrats_free_rewards"):
        return None
    rows = Evidence.for_frame(words, frame)
    text = rows.all_text
    if (risk_words(words) or store_grid(words, frame=frame) or is_forbidden_purchase_visual(frame)
            or re.search(r"取消|商店|购买|抽取|再抽|确认|兑换|升星|解锁|免费|领取|广告|跳过|刷新|继续购买", text)
            or text.count("继续") != 1 or text.count("你获得了这些奖励") != 1
            or sum(bool(compact(r.get("text"))) for r in words) != len(rows.words)):
        return None
    area = layout.bounds_ltrb_to_canvas
    if (not _receipt_marks(frame, storage)
            or not rows.unique(area((538, 14, 726, 79), "center", v_anchor="top"), {"恭喜", "恭喜!"}, .80)
            or not rows.unique(area((455, 73, 830, 126), "center", v_anchor="top"), {"你获得了这些奖励"}, .93)
            or not rows.unique(area((1070, 623, 1230, 699), "right", v_anchor="bottom"), {"继续"}, .95)):
        return None

    if carousel and "升级" in text:
        return None
    if "升级" in text:
        parts = _part_receipt(frame, rows, words)
        if not parts:
            return None
        # The original words (including both captions) passed all vetoes above.
        controls = [r for r in words if compact(r.get("text")) != "升级"]
        try:
            return (popup.target, parts) if settlement_button(frame, controls, popup.target) == "showcase" else None
        except Halt:
            return None

    # Only a fully verified passive trade strip is separate from the button text.
    # All original currency, shop and price/confirmation vetoes still run.
    captions = [w for w in rows.words if w.text == "交易价格:"]
    if len(captions) > 4:
        return None
    if carousel:
        trades = _pack_trades(frame, rows, captions, storage=storage, read_brand=read_brand)
        if not trades:
            return None
    else:
        trades = []
        for caption in captions:
            strip = _trade_strip(frame, rows, caption)
            if not strip or any(abs(strip[0]-t[0]) < 150 for t in trades):
                return None
            trades.append(strip)
    controls = [w for w in words if compact(w.get("text")) != "交易价格:"]
    try:
        if settlement_button(frame, controls, popup.target) != "showcase":
            return None
    except Halt:
        return None
    if not trades:
        items = reward_layout(words, frame=frame)
        if len(items) == 1 and items[0][1] == "金币" and "图纸" not in text:
            # The coins page is distinct from the preceding blueprint summary.
            if (not rows.unique(area((645, 189, 782, 282), "center", v_anchor="center"), {"金币"}, .90)
                    or not rows.unique(area((576, 438, 707, 512), "center", v_anchor="center"), {items[0][2]}, .90)
                    or len([w for w in rows.words if w.y > 26]) != 5):
                return None
            return popup.target, "coins:" + items[0][2]
        if not any(w.text in ("图纸", "进口零件") and w.score >= .90
                   for w in rows.region(area((0, 146, 1280, 550), "stretch", v_anchor="center"))):
            return None
    return popup.target, tuple(sorted(trades))


def classic_promotion_transition(frame, words, popup, row):
    """The fading end-of-season preview is never a Continue or a Claim target."""
    from .currency_guard import is_forbidden_purchase_visual
    from .popup_model import CommonPopupKind

    layout = action_layout(frame)
    if (not popup or not layout or not _promotion_proof(row) or row.get("promotion_claimed")
            or row.get("promotion_preview_reads", 0) >= 5
            or (popup.kind, popup.reason) not in (
                (CommonPopupKind.FORBIDDEN_PURCHASE, "unverified_spend"),
                (CommonPopupKind.SETTLEMENT_CONTINUE, "settlement_congrats_free_rewards"))):
        return False
    league = next_classic_chest_league(row)
    if not league or (row.get("lobby") or {}).get("league_source") == "starting_shield":
        return False
    rows = Evidence.for_frame(words, frame)
    text = rows.all_text + "|" + spend_text(words, frame=frame)
    if (risk_words(words) or store_grid(words, frame=frame) or is_forbidden_purchase_visual(frame)
            or PRICE_OR_CONFIRMATION.search(text) or SPEND.search(text) or CRITICAL.search(text)
            or re.search("开包|商店|领取|解锁|抽取|升星|升级|付费|刷新|跳过", text)
            or rows.all_text.count("继续") != 1):
        return False
    area = layout.bounds_ltrb_to_canvas
    labels = (((205, 30, 476, 95), "left", "top", league+"联赛"),
              ((342, 436, 500, 518), "center", "center", league+"包"),
              ((539, 436, 740, 518), "center", "center", row["lobby"]["league"]+"包"),
              ((755, 436, 965, 518), "center", "center", "奖励通行证箱"),
              ((50, 632, 478, 720), "left", "bottom", "保持该联赛级别以在赛季结束时"),
              ((1030, 640, 1250, 720), "right", "bottom", "继续"))
    if any(not rows.unique(area(box, anchor, v_anchor=vertical), {text}, .87)
           for box, anchor, vertical, text in labels):
        return False
    l, t, r, b = area((1020, 610, 1240, 708), "right", v_anchor="bottom")
    return bool(frame[t:b, l:r].mean() < 114 and frame.mean() < 75)


def promotion_recheck(frame, words, popup, row):
    """Only delay, never authorize a touch. A purchase or other price still stops."""
    from .currency_guard import is_forbidden_purchase_visual

    if not popup or not _promotion_proof(row) or not action_layout(frame):
        return False
    rows = Evidence.for_frame(words, frame)
    text = rows.all_text
    if (store_grid(words, frame=frame) or is_forbidden_purchase_visual(frame)
            or re.search(r"商店|购买|补充|确认|是否|广告|开包|补票|补油|取消|消费|售价|支付|刷新", text)):
        return False
    if not risk_words(words) and not PRICE_OR_CONFIRMATION.search(text+"|"+spend_text(words, frame=frame)):
        if popup.reason == "bottom_right_settlement_continue":
            league = next_classic_chest_league(row)
            return bool(league and league+"联赛" in text and "晋级奖励" in text
                        and "晋级宝箱" in text and text.count("领取") == 1)
        return bool(row.get("promotion_claimed") and popup.reason == "settlement_congrats_free_rewards"
                    and "你获得了这些奖励" in text and "继续" in text)
    if not row.get("promotion_claimed") or "你获得了这些奖励" not in text:
        return False
    # A timed notice occludes the coin control during the transition.
    if (row.get("promotion_receipt") == "cards" and "满级车辆的额外图纸" in text and "红币" in text
            and "金币" in text and not re.search(r"[¥￥$€£]|价格|蓝币", text)):
        return True
    # A hollow T may be read as a weak pound sign. Discard the entire frame.
    if (popup.reason != "reward_spend_overlay" or tuple(risk_words(words)) != ("£",)
            or text.count("交易价格:") != 1 or text.count("价格") != 1):
        return False
    tag = only(w for w in rows.words if w.text == "交易价格:")
    weak = only(w for w in rows.words if re.fullmatch("£[1-9][0-9]{0,3}", w.text))
    return bool(tag and weak and 0 < weak.score < .90 and abs(weak.x-tag.x) <= 12
                and 17 <= weak.y-tag.y <= 32 and "图纸" in text and "卡牌" in text)


def _promotion_proof(row):
    return (all(row.get(k) is True for k in ("start_sent", "entered", "race_finished", "result_confirmed"))
            and {"result_screen", "settlement_ocr"}.issubset(row.get("result_evidence") or ()))


_RECEIPT_AREAS = (((438, 18, 414, 109), "center", "top"),
                  ((126, 178, 1028, 374), "center", "center"),
                  ((1038, 613, 213, 89), "right", "bottom"))


def classic_pack_target(context, row, frame, words, popup, *, capture_fn, ocr_fn, sleep):
    """One late milestone receipt. Never authorize an animation, a claim or a second tap."""
    from .vision_nodes import recognition_storage
    if (not _promotion_proof(row) or not row.get("multiplier_declined")
            or row.get("promotion_observed") or row.get("promotion_claimed")
            or row.get("milestone_pack_closed") or row.get("purchase_guard")):
        return None
    storage = getattr(context, "storage", None) or recognition_storage(context)

    def read_brand(image, roi):
        from .selection_runtime import read_ocr_region
        return read_ocr_region(context, image, roi, model="english_v4", only_rec=True)

    def page(image, labels, det):
        return _classic_receipt_page(image, labels, det, storage=storage, carousel=True, read_brand=read_brand)

    return _stable_promotion_target(context, frame, words, popup, page, _RECEIPT_AREAS +
                                    (((15, 412, 760, 135), "left", "center"),),
                                    capture_fn, ocr_fn, sleep)


def trial_placement_window(row):
    """The faded season preview after placement cannot be clicked to speed it up."""
    from .mp_event_pool import Event
    lobby = row.get("lobby") or {}
    if (not _promotion_proof(row) or row.get("purchase_guard") or lobby.get("title") != Event.TRIAL.value
            or lobby.get("unranked") is not True or lobby.get("rating") is not None
            or lobby.get("league") != TRIAL_TIERS[0] or lobby.get("milestone_score") != 0):
        return False
    if row.get("event_promotion"):
        return row["event_promotion"].get("league") == TRIAL_TIERS[0]
    cards = row.get("event_last_layout") or ()
    return (row.get("event_last_continue") == "showcase" and len(cards) == 2
            and all(len(c) == 3 and c[1] == "金币" for c in cards))


def trial_preview_wait(frame, words, popup):
    """A faded first-tier panel is a reason to wait for a new frame only."""
    from .currency_guard import is_forbidden_purchase_visual
    from .popup_model import CommonPopupKind

    layout = action_layout(frame)
    if (not layout or not popup or popup.kind != CommonPopupKind.SETTLEMENT_CONTINUE
            or popup.reason != "bottom_right_settlement_continue" or not popup.target
            or risk_words(words) or store_grid(words, frame=frame) or is_forbidden_purchase_visual(frame)):
        return False
    rows = Evidence.for_frame(words, frame)
    area = layout.bounds_ltrb_to_canvas
    if (not rows.unique(area((208, 38, 450, 110), "left", v_anchor="top"), {TRIAL_TIERS[0]+"联赛"}, .92)
            or "赛季完" not in rows.all_text or "参与更多赛事" not in rows.all_text
            or PRICE_OR_CONFIRMATION.search(rows.all_text) or CRITICAL.search(rows.all_text)):
        return False
    button = rows.unique(area((1050, 657, 1220, 720), "right", v_anchor="bottom"), {"继续"}, .9)
    if not button or button.point != popup.target:
        return False
    x, y = button.point
    grey = frame[y-15:y+15,x-80:x+80,:3]
    return grey.shape == (30, 160, 3) and bool(((grey.min(axis=2) > 110) & (grey.max(axis=2) < 214)).mean() > .65)


def trial_coin_target(context, row, frame, words, popup, *, capture_fn, ocr_fn, sleep):
    """A single earned coin receipt may follow a single trial promotion token card."""
    from .vision_nodes import recognition_storage
    award = row.get("event_promotion") or {}
    amount = award.get("blue_tokens")
    prior = row.get("event_last_layout") or ()
    if (not _promotion_proof(row) or row.get("purchase_guard") or row.get("trial_coins")
            or row.get("trial_token_closed") is not True
            or row.get("event_last_continue") != "showcase" or award.get("league") not in TRIAL_TIERS
            or type(amount) is not int or amount <= 0 or len(prior) != 1
            or len(prior[0]) != 3 or tuple(prior[0][1:]) != ("蓝币", str(amount))):
        return None
    storage = getattr(context, "storage", None) or recognition_storage(context)

    def page(image, labels, det):
        proof = _classic_receipt_page(image, labels, det, storage=storage)
        if proof and isinstance(proof[1], str) and proof[1].startswith("coins:"):
            return proof
        return None

    target = _stable_promotion_target(context, frame, words, popup, page, _RECEIPT_AREAS,
                                      capture_fn, ocr_fn, sleep)
    if target:
        return target, int(reward_layout(words, frame=frame)[0][2].replace(",", ""))
    return None


def classic_receipt_target(context, row, frame, words, popup, *, capture_fn, ocr_fn, sleep):
    from .vision_nodes import recognition_storage
    if (not _promotion_proof(row) or not row.get("promotion_claimed") or not row.get("promotion_claims")
            or row.get("promotion_receipt") not in (None, "cards", "parts")):
        return None
    storage = getattr(context, "storage", None) or recognition_storage(context)

    def page(image, labels, det):
        proof = _classic_receipt_page(image, labels, det, storage=storage)
        if not proof:
            return None
        previous = row.get("promotion_receipt")
        kind = proof[1].split(":", 1)[0] if isinstance(proof[1], str) else "cards"
        if (kind in (row.get("promotion_receipts") or ())
                or (previous == "cards" and kind not in ("parts", "coins"))
                or (previous == "parts" and kind != "coins")):
            return None
        return proof

    return _stable_promotion_target(context, frame, words, popup, page, _RECEIPT_AREAS,
                                    capture_fn, ocr_fn, sleep)


def classic_chest_target(context, row, frame, words, popup, *, capture_fn, ocr_fn, sleep):
    """Bind a delayed claim to this result. No input, including on an unstable frame."""
    from .vision_nodes import recognition_storage
    league = next_classic_chest_league(row)
    if not league or not _promotion_proof(row) or row.get("promotion_receipt"):
        return None
    storage = getattr(context, "storage", None) or recognition_storage(context)

    def read_badge(image, roi):
        return ocr_fn(context, image, roi)

    def page(image, labels, det):
        point = _classic_chest_page(image, labels, det, league, read_badge=read_badge, storage=storage)
        return (point, league) if point else None

    areas = (((60, 36, 540, 145), "left", "top"),
             ((574, 312, 133, 188), "center", "center"),
             ((1024, 616, 215, 72), "right", "bottom"))
    return _stable_promotion_target(context, frame, words, popup, page, areas, capture_fn, ocr_fn, sleep)


def _same_promotion(first, second):
    # A stationary caption can shift a couple of OCR pixels. The three visual
    # checks below are independent of text detection and always mandatory.
    if not second or any(abs(a-b) > 2 for a, b in zip(first[0], second[0])):
        return False
    left, right = first[1], second[1]
    if isinstance(left, str) or isinstance(right, str):
        return left == right
    return (len(left) == len(right) and all(a[2] == b[2] and abs(a[0]-b[0]) <= 2 and abs(a[1]-b[1]) <= 2
                                           for a, b in zip(left, right)))


def _stable_promotion_target(context, frame, words, popup, page, areas, capture_fn, ocr_fn, sleep):
    from .common_popups import classify_common_popup
    from .mp_control import stopping
    from .viewport import full_frame_roi, snapshot_canvas
    from .vision import stable_control

    if stopping(context):
        return None
    proof = page(frame, words, popup)
    if not proof:
        return None
    first = snapshot_canvas(frame)
    sleep(.25)
    if stopping(context) or first is None:
        return None
    second = capture_fn(context)
    labels = ocr_fn(context, second, full_frame_roi(second))
    again = classify_common_popup(labels, frame=second, allow_settlement=True)
    if stopping(context) or not _same_promotion(proof, page(second, labels, again)):
        return None
    second = snapshot_canvas(second)
    if second is None:
        return None
    last = capture_fn(context)
    layout = action_layout(first)
    for rect, anchor, vertical in areas:
        x, y, w, h = layout.roi_xywh_to_canvas(rect, anchor, v_anchor=vertical)
        if not stable_control((first, second, last), (y, x, w, h)):
            return None
    return proof[0] if not stopping(context) else None


def promotion_card(sample, *, crest_noise=None):
    """Match an independent badge, title, description, single card and claim button.

    No authorization to tap. The caller must check the league transition and
    compare two independent observations before claiming, then verify the receipt.
    """
    layout = action_layout(sample.frame)
    if layout is None:
        return None
    rows = Evidence.for_frame(sample.words, sample.frame)
    area = layout.bounds_ltrb_to_canvas
    badge = rows.unique(area((60, 56, 180, 112), "left", v_anchor="top"), TRIAL_TIERS, .92)
    award = _award(rows, area((662, 253, 728, 304), "center", v_anchor="center"),
                   area((580, 407, 700, 469), "center", v_anchor="center"))
    if not badge or not award:
        return None
    title, tier, description, claim = _promotion_heading(rows, area, badge.text)
    if not (title and tier and description and claim):
        return None
    if len(rows.words) != sum(bool(compact(r.get("text"))) for r in sample.words):
        return None
    # Stars and the emblem can produce weak alphanumeric fragments under
    # the badge. They do not supply any authorization or remove a risk veto.
    expected = [badge, title, tier, description, *award, claim]
    unclear = False
    for word in rows.words:
        if word in expected:
            expected.remove(word)
        elif not (word.inside(area((60, 40, 186, 184), "left", v_anchor="top")) and (
                re.fullmatch("★{1,5}", word.text)
                or (word.score < .5 and re.fullmatch("[a-zA-Z0-9]{1,3}", word.text)))):
            if (word.score < .35 and len(word.text) <= 2 and
                    word.inside(area((60, 40, 186, 184), "left", v_anchor="top"))):
                unclear = True
            else:
                return None
    x, y, right, bottom = area((1034, 626, 1232, 681), "right", v_anchor="bottom")
    b, g, r = cv2.split(sample.frame[y:bottom, x:right])
    if (expected or ((g > 162) & (r > 191) & (b < 67)).mean() < .83
            or not _clear_except_award(sample, award[0])):
        return None
    if unclear:
        if crest_noise is not None:
            crest_noise.append((badge.text, int(award[1].text)))
        return None
    return PromotionReward(badge.text, int(award[1].text), claim.point)


def first_league_reward(sample):
    reward = promotion_card(sample)
    return reward.target if reward and reward.league == TRIAL_TIERS[0] else None


def receipt_ready(sample, expected_amount):
    """A visible reward with the expected contents may still be animating."""
    layout = action_layout(sample.frame)
    if layout is None:
        raise Halt("event_reward_receipt_missing")
    rows = Evidence.for_frame(sample.words, sample.frame)
    area = layout.bounds_ltrb_to_canvas
    award = _award(rows, area((650, 201, 782, 287), "center", v_anchor="center"),
                   area((576, 438, 707, 512), "center", v_anchor="center"))
    if (not award or (expected_amount is not None and int(award[1].text) != expected_amount)
            or not rows.unique(area((490, 59, 802, 138), "center", v_anchor="top"), {"你获得了这些奖励"}, .9)
            or not _clear_except_award(sample, award[0])):
        raise Halt("event_reward_receipt_missing")
    onward = rows.unique(area((1060, 600, 1250, 703), "right", v_anchor="bottom"), {"继续"}, .9)
    opening = rows.unique(area((480, 612, 820, 704), "center", v_anchor="bottom"), {"点击任意位置跳过"}, .9)
    if bool(onward) == bool(opening) or any(
            word != onward for word in rows.region(area((930, 600, 1264, 704), "right", v_anchor="bottom"), 0)):
        raise Halt("event_reward_receipt_missing")
    return bool(onward)


def verify_receipt(sample, expected_amount=None):
    if not receipt_ready(sample, expected_amount):
        raise Halt("event_reward_receipt_missing")


def reward_layout(words, *, frame=None):
    """Link currency labels to quantities on the cards, far from the controls.

    The card row can scroll and be clipped. Identify columns by their own
    label/quantity alignment, independent of item type, tier or award value.
    """
    rows = Evidence.for_frame(words, frame)
    layout = layout_of_frame(frame)
    header = layout.bounds_ltrb_to_canvas((40, 197, 1248, 310), "center", v_anchor="center")
    _, top, _, bottom = layout.bounds_ltrb_to_canvas((40, 412, 1248, 509), "center", v_anchor="center")
    columns = []
    for token in rows.region(header, .88):
        if token.text not in ("蓝币", "金币", "联会币", "红币"):
            continue
        amount = only(w for w in rows.region((token.x-110, top, token.x-32, bottom), 0)
                      if re.fullmatch(r"[1-9][0-9]{0,2}(?:,?[0-9]{3})*", w.text))
        if (not amount or amount.score < .88 or not 155 < amount.y-token.y < 255
                or not 18 <= token.width <= 100):
            return ()
        columns.append((round(amount.x/20), token.text, amount.text))
    columns.sort()
    if (rows.all_text.count("蓝币") != sum(label == "蓝币" for _, label, _ in columns)
            or any(b[0]-a[0] < 8 for a, b in zip(columns, columns[1:]))):
        return ()
    return tuple(columns)
