"""Rotating series result buttons and proof of a free promotion and matching receipt."""
from __future__ import annotations

from dataclasses import dataclass
import re

import cv2
import numpy as np

from .gauntlet_guard import Halt, require_clear
from .mp_event_screen import TRIAL_TIERS
from .popup_recognition import FREE_REWARD_TITLES
from .screen_evidence import Evidence, compact, only, words_in
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, reminder_conflict, risk_words, spend_text, store_grid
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
    from .currency_guard import is_forbidden_purchase_visual
    rows = Evidence.for_frame(words, frame)
    area = layout_of_frame(frame).bounds_ltrb_to_canvas
    # Bound the entire symbol to the badge. Its apparent size changes as
    # the reward screen fades and OCR picks up more of the dark border.
    slot = area((957, 55, 1021, 122), "right", v_anchor="top")
    l, t, r, b = slot
    crest = only(w for w in rows.region(slot, 0)
                 if w.text in ("£", "¥", "$", "€") and 0 < w.score < .25
                 and min(w.width, w.height) >= 25 and .75*w.height <= w.width <= 1.3*w.height
                 and l <= w.x-w.width/2 and w.x+w.width/2 <= r
                 and t <= w.y-w.height/2 and w.y+w.height/2 <= b)
    # The countdown caption may share the same OCR line as the XP limit.
    label = only(w for w in rows.region(area((920,119,1100,162), "right", v_anchor="top"), .9)
                 if re.fullmatch(r"名人堂每日经验上限(?:刷新时间剩余:?)?", w.text))
    return bool(crest and sorted(risk_words(words)) == sorted([crest.text, "广告"])
                and label and not reminder_conflict(rows) and not store_grid(words, frame=frame)
                and (frame is None or not is_forbidden_purchase_visual(frame))
                and not PRICE_OR_CONFIRMATION.search(rows.all_text + "|" + spend_text(words, frame=frame))
                and not any(re.search(r"\d", w.text) for w in rows.region(area((888,45,1080,123), "right", v_anchor="top"),0))
                and rows.unique(area((220,25,510,115), "left", v_anchor="top"), {"比赛奖励"}, .9)
                and rows.unique(area((40,440,250,540), "left", v_anchor="bottom"), {"总金币"}, .9)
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
    from .vision import control_pixels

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
    button = frame[y-20:y+20, x-80:x+80]
    b, g, r = cv2.split(button)
    lime = ((g > 175) & (r > 119) & (b < 90)).mean() > .7
    # A warm capture lowers the blue ceiling even on an opaque white button.
    # Keep the raw lime test and all OCR and purchase checks independent.
    b, g, r = cv2.split(control_pixels(frame, button))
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


def _award(rows, item, quantity, *, compact_card=None):
    """A denomination in the artwork and a positive amount in the card footer."""
    token = only(rows.region(item, 0))
    number = only(rows.region(quantity, 0))
    if (not token or token.text != "蓝币" or token.score < .90
            or not number or not re.fullmatch("[1-9][0-9]{0,3}", number.text) or number.score < .92):
        return None
    if token.score < .92 and not (compact_card and number.score >= .98
                                  and _compact_token_art(*compact_card, token, number)):
        return None
    return token, number


def _award_context(sample, artwork):
    # Only the exact, positively identified currency label belongs to the
    # award. All other evidence, including weak and unlocated words, can veto.
    if PRICE_OR_CONFIRMATION.search(spend_text(sample.words, frame=sample.frame)):
        return None
    other = [r for r in sample.words if Evidence.for_frame([r], sample.frame).words != (artwork,)]
    if len(other) != len(sample.words) - 1:
        return None
    try:
        require_clear(sample, words=other)
    except Halt:
        return None
    return other


def _promotion_heading(rows, area, league):
    return (rows.unique(area((210, 22, 480, 78), "left", v_anchor="top"), {"晋级奖励"}, .92),
            rows.unique(area((210, 64, 480, 128), "left", v_anchor="top"), {league + "联赛"}, .92),
            rows.unique(area((201, 125, 640, 195), "left", v_anchor="top"), {"在系列赛中晋级新联赛的奖励"}, .92),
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


def _crest_mark(frame, word, storage):
    """Verify the shared raised 9, independently of the division artwork.

    The caller already checks the tier on the shield, heading and chest.
    A possible OCR glyph is acceptable only on the logo itself.
    """
    from .viewport import template_scales
    from .vision import load_template

    if (not storage or not ((word.text == "可" and word.score < .35)
                            or re.fullmatch(r"[A-Za-z0-9日\x60]", word.text))):
        return False
    area = action_layout(frame).bounds_ltrb_to_canvas
    if not word.inside(area((102, 30, 137, 62), "left", v_anchor="top")):
        return False
    reference = load_template(storage.image_root, "navigation/loop/chest_diamond.png",
                              "1475ca12f758245d7c7deb3fbe4aac7d5ddd645c46457044c3379819cafafafd")
    if reference is None:
        return False

    def grey(img):
        return cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (3, 3), 0)

    glyph = grey(reference)[4:33, 43:70]
    x, y = word.point
    crop = grey(frame[y-28:y+28, x-28:x+28])
    # The top of the shield rocks with the light. OCR boxes can include
    # its silver border, so bind their centre to the moving logo itself.
    for scale in template_scales(frame.shape[0]):
        if word.width > 46*scale or word.height > 36*scale:
            continue
        for zoom in (scale, .94*scale, 1.04*scale):
            logo = cv2.resize(glyph, None, fx=zoom, fy=zoom)
            _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(crop, logo, cv2.TM_CCOEFF_NORMED))
            if (score >= .85 and abs(u + logo.shape[1]/2 - 28) <= 6*scale
                    and abs(v + logo.shape[0]/2 - 28) <= 7*scale):
                return True
    return False


def _diamond_crest_marks(frame, words, storage):
    """Match the raised logo and two stars on the Diamond promotion shield only."""
    from .viewport import template_scales
    from .vision import AmbiguousTemplate, best_template_peak, load_template

    if storage is None or not 1 <= len(words) <= 2:
        return False
    ref = load_template(storage.image_root, "navigation/loop/chest_diamond.png",
                        "1475ca12f758245d7c7deb3fbe4aac7d5ddd645c46457044c3379819cafafafd")
    if ref is None or ref.shape[:2] != (159,116):
        return False
    bounds = action_layout(frame).bounds_ltrb_to_canvas((30,12,229,239),"left",v_anchor="top")
    samples = ((s,cv2.resize(ref,None,fx=s,fy=s)) for s in template_scales(frame.shape[0]))
    try:
        hit = best_template_peak(frame,bounds,ref,samples,unique_above=.89,smooth=7)
    except AmbiguousTemplate:
        return False
    if not hit or hit.score < .90:
        return False
    x,y,w,h = hit.box
    seen = set()
    for word in words:
        px,py = (word.x-x)*116/w, (word.y-y)*159/h
        if (word.text in ("日","9") and abs(px-54) <= 5 and abs(py-20) <= 5
                and word.width <= .24*w and word.height <= .18*h):
            role = "logo"
        elif ((word.text in ("★","★★") or (word.text in (
                "青","南","金","食★","南★","食食","白南","青育","自吉","食1") and word.score < .60))
              and abs(px-52) <= 6 and abs(py-48) <= 4
              and word.width <= .24*w and word.height <= .095*h):
            role = "stars"
        else:
            return False
        if role in seen:
            return False
        seen.add(role)
    # The emblem rocks by a few pixels. Keep a narrow search window and
    # check each feature at a higher score than the entire shield.
    sample = cv2.GaussianBlur(cv2.resize(frame[y:y+h,x:x+w],(116,159)),(3,3),0)
    template = cv2.GaussianBlur(ref,(3,3),0)
    for top,bottom,left,right in ((4,33,43,70),(36,57,37,74)):
        window = sample[top-3:bottom+3,left-3:right+3]
        scores = cv2.matchTemplate(window,template[top:bottom,left:right],cv2.TM_CCOEFF_NORMED)
        if not cv2.minMaxLoc(scores)[1] >= .95:
            return False
    return True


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
    if (risk_words(words) or SPEND.search(text) or CRITICAL.search(text)
            or PRICE_OR_CONFIRMATION.search(text+"|"+spend_text(words,frame=frame))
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
    diamond_marks = []
    for w in rows.words:
        if w in expected:
            expected.remove(w)
        elif (w.inside(area((552, 0, 600, 26), "center", v_anchor="top"))
              and len(w.text) == 1 and not w.text.isalnum() and w.score < .90):
            continue
        elif (w.inside(area((571, 242, 602, 271), "center", v_anchor="center"))
              and w.text in ("日", "0", "i", "I") and w.score < .5):
            continue
        elif league == "钻石":
            diamond_marks.append(w)
        elif not crest_mark and _crest_mark(frame, w, storage):
            crest_mark = True
        else:
            return None
    if diamond_marks and not _diamond_crest_marks(frame,diamond_marks,storage):
        return None
    return None if expected else claim.point


def _foil_collectible(frame, rows, caption, value, scale):
    """The foil and a single collectible share a fixed pair geometry across centered or shifted layouts."""
    from .vision import control_pixels

    layout = action_layout(frame)
    cx, cy = layout.point_to_canvas((640, 360), "center", v_anchor="center")
    x, y = round(caption.x), cy + round(144*scale)
    if not (cx - round(20*scale) <= x <= cx + round(130*scale)) or abs(caption.y-y) > 6 or value.score < .90:
        return None
    label = only(w for w in rows.words if w.text == "表情符号" and w.score >= .93
                 and abs(w.x-x-71*scale) <= 10*scale and abs(w.y-cy+137*scale) <= 8*scale)
    if not label:
        return None
    bezel = layout.bounds_ltrb_to_canvas((552, 0, 600, 26), "center", v_anchor="top")
    # The two serrated seams can produce thin low-confidence strokes. All
    # other text must belong to the three page anchors, card or trade strip.
    def seam(w):
        if (w.inside(bezel) and len(w.text) == 1 and w.text not in "$¥￥€£元円"
                and ((not w.text.isalnum() and w.score < .90)
                     or (0 < w.score < .60 and max(w.width, w.height) <= 24*scale))):
            return True
        if not (0 < w.score < .70 and 1 <= len(w.text) <= 6
                and -372*scale < w.x-x < -208*scale and abs(abs(w.y-cy)-139*scale) < 16):
            return False
        # Allow at most one weak joined stroke in a run of vertical bars.
        # Never erase words, prices, currency codes or a multi-digit amount.
        strokes = re.sub("[iIl1]", "", w.text)
        if (strokes and not re.fullmatch("[.·…]+|[0-9]", w.text)
                and not (w.score < .40 and len(w.text) > 1 and re.fullmatch("[a-z]", strokes))):
            return False
        u, v = w.point
        h_f, w_f = frame.shape[:2]
        grey = cv2.cvtColor(frame[max(0, v-6):min(h_f, v+6), max(0, u-15):min(w_f, u+15), :3], cv2.COLOR_BGR2GRAY)
        return grey.size > 0 and (np.abs(cv2.Sobel(grey, cv2.CV_16S, 1, 0)) > 60).mean() > .32

    extras = [w for w in rows.words if w not in (label, caption, value) and not seam(w)]
    if len(extras) != 3 or {w.text.rstrip("!") for w in extras} != {"恭喜", "你获得了这些奖励", "继续"}:
        return None

    def patch(dx_from_card, top, width, height):
        x0 = max(0, x + round(dx_from_card*scale))
        x1 = min(frame.shape[1], x + round((dx_from_card+width)*scale))
        y0 = max(0, cy + round(top*scale))
        y1 = min(frame.shape[0], cy + round((top+height)*scale))
        return control_pixels(frame, frame[y0:y1, x0:x1, :3])

    # Verify the two separate panels, white type tab and pink conversion
    # caption. Neither the face nor the colour of the collectible is a key.
    for region in (patch(-354, -136, 156, 250), patch(-100, -114, 200, 175)):
        if region.size == 0:
            return None
        edges = cv2.Sobel(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY), cv2.CV_16S, 1, 0)
        if (np.abs(edges) > 70).mean() < .06:
            return None
    pink_patch = patch(-41, 135, 82, 17)
    white_patch = patch(33, -148, 74, 18)
    if pink_patch.size == 0 or white_patch.size == 0:
        return None
    b, g, r = cv2.split(pink_patch.astype(np.int16))
    if (((b < 160) & (r > 150) & (g < 120) & (r-g > 78)).mean() < .52
            or (white_patch.min(axis=2) > 190).mean() < .45):
        return None
    return x, y, label.text + ":" + value.text.lstrip("TfF↑")


def _trade_strip(frame, rows, caption, *, min_x=115, kind="图纸", obscured=False):
    """An earned card, its passive trade value and the red hollow T below it."""
    from .currency_guard import red_trade_icon
    from .viewport import template_scales

    layout = action_layout(frame)
    scales = template_scales(layout.canvas_height)
    x, y = caption.point
    if caption.score < .90 or not min_x <= x <= layout.canvas_width-min_x:
        return None
    cy = layout.y_to_canvas(360, "center")
    scale = min(scales, key=lambda s: abs(y - cy - 144*s))
    if abs(y-cy-144*scale) > 8:
        return None

    def field(pattern, dx, ref_y, width, height, threshold):
        return only(w for w in rows.words if w.score >= threshold and re.fullmatch(pattern, w.text)
                    and abs(w.x-x-dx*scale) <= width and abs(w.y-cy-(ref_y-360)*scale) <= height)

    prefix = "£" if obscured else "[TfF↑]?"
    value = field(prefix + r"[1-9][0-9]{0,3}", 0, 528, 14, 8, .70)
    if not value:
        return None
    icon = red_trade_icon(frame, x, round(y+24*scale)-11, scales)
    if icon is None or (not value.text.isdigit() and abs(value.x-value.width/2+10-icon) > 9):
        return None
    if obscured and (value.score >= .90 or abs(value.x-value.width/2+12-icon) > 4):
        return None
    if kind == "表情符号" and not obscured:
        return _foil_collectible(frame, rows, caption, value, scale)
    if (not field("(特殊|稀有|史诗)卡牌", 0, 192, 15, 11, .9)
            or not field(re.escape(kind), 84, 224, 18, 11, .88)
            or not field("[xX×][1-9][0-9]?", 76, 249, 18, 12, .65)):
        return None
    return x, y, value.text.lstrip("TfF↑")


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
    """Prove every visible upgrade caption belongs to an import-part card."""
    from .viewport import template_scales
    from .vision import control_pixels

    text = rows.all_text
    original = text + "|" + spend_text(words, frame=frame)
    rarity_total = text.count("特殊卡牌") + text.count("稀有卡牌")
    # The third card is clipped at the left edge. Only its stat remains.
    captions = min(rarity_total, 2)
    if (rarity_total not in (1, 2, 3) or text.count("升级") != captions
            or text.count("进口零件") != rarity_total or "史诗卡牌" in text
            or SPEND.search(original) or PRICE_OR_CONFIRMATION.search(original) or CRITICAL.search(original)
            or re.search("图纸|金币|红币|折扣|改装|应用|安装|出售|兑换", original)):
        return None
    layout = action_layout(frame)
    if not layout:
        return None
    cx = layout.x_to_canvas(640, "center")
    cy = layout.y_to_canvas(360, "center")
    cards = sorted((w for w in rows.words if w.text in ("特殊卡牌", "稀有卡牌")), key=lambda w: w.x)
    if len(cards) != rarity_total or sum(w.text == "升级" for w in rows.words) != captions:
        return None
    scale = min(template_scales(layout.canvas_height), key=lambda s: abs(cards[-1].y-cy+168*s))
    full_stat = r"最[大高]速度|加速|操控性|氮气推进"
    names = []
    for index, card in enumerate(cards):
        x = round(card.x)
        slot_offset = len(cards) - 1 - index
        clipped_left = len(cards) == 3 and index == 0

        def field(pattern, dx, y, margin=12, score=.90):
            return only(w for w in rows.words if w.score >= score and re.fullmatch(pattern, w.text)
                        and abs(w.x-x-dx*scale) <= margin and abs(w.y-cy-(y-360)*scale) <= 8)

        # A single part sits beside the pack cover. Require its class badge
        # in addition to the quantity, stat, rarity strip and passive caption.
        offset = 35 if rarity_total == 1 else slot_offset * 282
        grade = field("[DCBAS]", -82, 408, score=.92) if rarity_total == 1 else None
        if (card.score < .93 or abs(x-cx+offset*scale) > 12 or abs(card.y-cy+168*scale) > 8
                or (rarity_total == 1 and not grade)
                or not field("进口零件", 65, 226, score=.85) or not field("[xX×]1", 75, 253, score=.65)
                or (not clipped_left and not field("升级", -86, 439, score=.92))):
            return None
        if clipped_left:
            name_tok = field("气推进|推进|操控性|控性|加速|1速|速|最[大高]速度|[大高]速度|速度", -30, 464, margin=36, score=.75)
            stat_text = name_tok.text if name_tok else None
        else:
            name_tok = field(full_stat, -53, 464, margin=20)
            if name_tok:
                stat_text = name_tok.text
            else:
                parts_row = sorted(
                    (w for w in rows.words if w.score >= .90
                     and x - 105*scale <= w.x <= x + 20*scale
                     and abs(w.y - cy - (464-360)*scale) <= 8),
                    key=lambda w: w.x,
                )
                joined = "".join(w.text for w in parts_row)
                stat_text = joined if re.fullmatch(full_stat, joined) else None
        if not stat_text:
            return None
        # Exact rarity background immediately above each caption, clear of the art.
        y = round(cy+44*scale)
        patch = frame[y-4:y+5, x-12:x+13, :3]
        if patch.shape != (9, 25, 3):
            return None
        b, g, r = cv2.split(control_pixels(frame, patch))
        if card.text == "特殊卡牌":
            color_ok = ((b > 180) & (g > 85) & (g < 165) & (r < 45)).mean() >= .82
        else:
            color_ok = ((b > 180) & (g > 55) & (g < 115) & (r > 130) & (r < 195)).mean() >= .82
        if not color_ok:
            return None
        names.append((card.text + grade.text + ":" if grade else "") + stat_text + "x1")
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


def _plain_pack_cards(frame, rows, read_line=None):
    """Identify an earned carousel without trade strips by its complete printed cards."""
    from .viewport import template_scales
    layout = action_layout(frame)
    cx, cy = layout.point_to_canvas((640, 360), "center", v_anchor="center")
    cards = sorted((w for w in rows.words if w.text in ("特殊卡牌", "稀有卡牌", "史诗卡牌")),
                   key=lambda w: w.x)
    if (not 1 <= len(cards) <= 3 or "交易" in rows.all_text
            or sum(w.text in ("图纸", "进口零件") for w in rows.words) != len(cards)):
        return None
    for scale in template_scales(layout.canvas_height):
        proof = []
        for index, card in enumerate(cards):
            x = card.x
            if (card.score < .93 or abs(x-cx+(len(cards)-index-1)*282*scale) > 12
                    or abs(card.y-cy+168*scale) > 9):
                break

            def field(pattern, dx, y, width, minimum):
                return only(w for w in rows.words if w.score >= minimum and re.fullmatch(pattern, w.text)
                            and abs(w.x-x-dx*scale) <= width*scale
                            and abs(w.y-cy-(y-360)*scale) <= 10*scale)

            kind = field("图纸|进口零件", 75, 224, 22, .9)
            count = field("[xX×][1-9][0-9]?", 75, 249, 17, .60)
            brand = field(r"[A-Za-z0-9.&/-]{2,30}", -49, 436, 64, .90)
            model = field(r"[A-Z0-9.&/-]{2,36}", -42, 465, 72, .90)
            if not (kind and count and brand and model):
                break
            quantity = "x" + count.text[1:]
            if count.score < .70:
                if read_line is None:
                    break
                # Small black x1 on yellow. A weak page read can only request
                # independent exact reads of two crops anchored to the card.
                confirmed = True
                for dx, dy, w, h in ((52, -122, 41, 30), (54, -120, 37, 26)):
                    roi = (round(x+dx*scale), round(cy+dy*scale), round(w*scale), round(h*scale))
                    local = read_line(frame, roi)
                    if (len(local) != 1 or risk_words(local) or local[0].get("confidence", 0) < .93
                            or compact(local[0].get("text")).lower() != quantity
                            or tuple(local[0].get("box") or ()) != roi):
                        confirmed = False
                        break
                if not confirmed:
                    break
            if any(abs(w.x-x) < 108*scale and 132*scale <= w.y-cy <= 205*scale for w in rows.words):
                break
            proof.append("/".join((card.text, kind.text, quantity, brand.text, model.text)))
        if len(proof) == len(cards):
            return "cards:" + ",".join(proof)
    return None


def _progress_track(track, fraction):
    """Blue is the earned portion and green the remainder under the printed fraction."""
    b, g, r = cv2.split(track.astype(np.int16))
    green = (b < 75) & (g > 100) & (g-r >= 40)
    # An almost full gauge has very little green left. Let blue contribute
    # only on the filled side and require a matching green end cap.
    width = track.shape[1]
    filled = np.arange(width) < round(width*fraction)
    blue = (b > 170) & (g > 110) & (b-r > 85) & (g-r > 42) & (b >= g-6)
    cap = max(2, round(width*min(.12, (1-fraction)*.7)))
    return green[:, -cap:].mean() >= .55 and (green | (blue & filled)).mean() >= .30


def _dynamic_receipt(frame, rows, picked, *, storage=None):
    """A picked card cannot be substituted with an unrelated pack or coins page."""
    from .viewport import template_scales
    from .vision import control_pixels
    from .mp_reward_options import KINDS, vehicle_line
    from .mp_reward_strip import double_blueprint_flag
    if (not isinstance(picked, dict) or not isinstance(picked.get("model"), str) or not picked["model"]
            or type(picked.get("quantity")) is not int
            or not 1 <= picked["quantity"] <= 99 or rows.all_text.count("卡牌") != 1):
        return None
    expected_make = picked.get("maker")
    if expected_make is not None and (not isinstance(expected_make, str) or not vehicle_line(expected_make)):
        return None
    if not expected_make and (len(picked["model"]) == 1 or not picked["model"].isascii()):
        return None
    make_pattern = re.escape(expected_make) if expected_make else "[A-Z0-9.&/-]{2,25}"
    label = KINDS.get(picked.get("kind", "blueprint"))
    amount = picked.get("trade_amount")
    if (not label or rows.all_text.count(label) != 1
            or any(s in rows.all_text for s in KINDS.values() if s != label)
            or ("交易" in rows.all_text) != (amount is not None)
            or (amount is not None and (type(amount) is not int or amount <= 0))):
        return None
    cx, cy = action_layout(frame).point_to_canvas((640,360),"center",v_anchor="center")
    if amount is not None:
        caption = only(w for w in rows.words if w.text == "交易价格:")
        if not caption or abs(caption.x-cx) > 12 or rows.all_text.count("交易") != 1:
            return None
        trade = _trade_strip(frame, rows, caption, kind=label)
        if not trade or trade[2] != str(amount):
            return None
    for s in template_scales(frame.shape[0]):
        def field(pattern, dx, dy, tol, confidence):
            return only(w for w in rows.words if abs(w.x-cx-dx*s) <= tol*s and abs(w.y-cy-dy*s) <= 8*s
                        and re.fullmatch(pattern,w.text) and w.score >= confidence)

        card = field("特殊卡牌|稀有卡牌|史诗卡牌",0,-173,13,.93)
        # A conversion reserves a line below the car for the red T.
        shift = -19 if amount is not None else 0
        kind = field(label,82,-118+shift,12,.93)
        x, y = cx+round(72*s), cy+round((-91+shift)*s)
        dx, dy = round(30*s), round(18*s)
        box = (x-dx, y-dy, x+dx, y+dy)
        quantity = only(rows.region(box, 0))
        if (not quantity or quantity != field("[xX×]"+str(picked["quantity"]),72,-91+shift,15,.70)):
            continue
        if quantity.score < .82:
            # A low-confidence exact count needs the printed flag as well.
            # The receipt artwork is 1.5 times the size of the choice art.
            if (label != "图纸" or picked["quantity"] != 2
                    or not double_blueprint_flag(frame, storage, 1.5*s, box)):
                continue
        maker = field(make_pattern,-49,98+shift,46,.90)
        printed = sorted((w for w in rows.words if w.score >= .90 and abs(w.x-cx) <= 104*s
                          and abs(w.y-cy-(127+shift)*s) <= 12*s and vehicle_line(w.text)),
                         key=lambda w: w.y)
        if not (card and kind and quantity and maker and 1 <= len(printed) <= 2
                and "".join(w.text for w in printed) == picked["model"]):
            continue
        # The validated multiplication mark can be x, X or × across frames.
        proof = "/".join(("dynamic", card.text, maker.text, picked["model"], "x"+quantity.text[1:]))
        if amount is not None:
            return ((trade[0], trade[1], proof + "/" + label + "/" + trade[2]),)
        if label == "车贴":
            return proof + "/" + label
        # Anchor the fraction to the gauge, not a fixed number of digits.
        # The OCR box may also contain the blueprint glyph on the left.
        def on_gauge(w):
            mid = cx + 17*s
            left, right = w.x-w.width/2, w.x+w.width/2
            centered = abs(w.x-mid) <= 17*s and left >= cx-74*s
            grouped = (abs(left-cx+110*s) <= 6*s or
                       (abs(right-cx-104*s) <= 6*s and left >= cx-74*s))
            return ((centered or grouped) and left <= mid-14*s
                    and mid+17*s <= right <= cx+108*s)

        progress = only(w for w in rows.words if w.score >= .93 and re.fullmatch("[0-9]{1,3}/[1-9][0-9]{0,2}",w.text)
                        and abs(w.y-cy-204*s) <= 8*s and on_gauge(w))
        if not progress:
            continue
        have, need = map(int, progress.text.split("/"))
        if not picked["quantity"] <= have < need:
            continue
        x, y = cx-round(70*s), cy+round(193*s)
        track = control_pixels(frame,frame[y:y+round(21*s),x:x+round(174*s)])
        if _progress_track(track, have/need):
            return proof + "/" + progress.text
    return None


@dataclass(frozen=True)
class MilestoneCurrencies:
    """Earned card values, kept separate from the race payout."""
    coins: int
    tokens: tuple[int, ...]

    def matches(self, blue, coins, race, after_blue, after_coins):
        return (all(type(v) is int and v >= 0 for v in (blue, coins, race, after_blue, after_coins))
                and after_blue == blue + sum(self.tokens) and after_coins == coins + race + self.coins)


CREDIT_ART = ("navigation/loop/award_credits.png", "45d6959e2fe4767551b466519c3adbb4035579f4f394e44799ee28dfb2afe838")
TOKEN_ART = ("daily_events/award_token.png", "5db22b29362ab379d9dde727fbf9624634cf22154e5adfbd159c9eccd4ff5cf8")


def _compact_token_art(frame, images, token, number):
    """The promotion card uses the same currency illustration at 70% size."""
    from .vision import AmbiguousTemplate, best_template_peak, load_template

    x, y = action_layout(frame).point_to_canvas((640, 360), "center", v_anchor="center")
    if (images is None or abs(token.x-x-55) > 6 or abs(token.y-y+83) > 6
            or abs(number.x-x) > 5 or abs(number.y-y-81) > 5):
        return False
    base = load_template(images, *TOKEN_ART)
    if base is None:
        return False
    small = cv2.resize(base, None, fx=.70, fy=.70, interpolation=cv2.INTER_AREA)
    try:
        hit = best_template_peak(frame, (x-105, y-82, x+105, y+70), base, [(.70, small)],
                                 unique_above=.95, include_edge=True)
    except AmbiguousTemplate:
        return False
    if not hit or hit.score < .95:
        return False
    left, top, width, height = hit.box
    return abs(left+width/2-x-4) <= 5 and abs(top+height/2-y+5) <= 5


_CARD_PITCH = 283


def _currency_tail(frame, words, rows, images, *, count, trade_x=None, read_line=None):
    """Locate the illustration first. OCR can corroborate a card, never pick a control."""
    from .vision import match_template
    from .ocr_regions import verified_lines

    layout = action_layout(frame)
    items = reward_layout(words, frame=frame)
    if (not layout or count not in (2, 3)
            or [item[1] for item in items] != ["金币"] + ["蓝币"]*(count-1)
            or CRITICAL.search(rows.all_text)
            or not re.fullmatch(r"[1-9][0-9]{0,2},[0-9]{3}", items[0][2])
            or not all(re.fullmatch("[1-9][0-9]{0,2}", item[2]) for item in items[1:])):
        return None

    def confirmed(word, value, minimum, x, y, half):
        if not word or word.text != value or word.score < .88:
            return False
        if word.score >= minimum:
            return True
        # A weak detection is a hint only. Re-read the original pixels twice
        # relative to the template, without deleting or rewriting any OCR row.
        if read_line is None:
            return False
        fields = ((x-half, y-16, 2*half, 33), (x-half-8, y-18, 2*half+16, 36))
        return verified_lines(read_line, fields) == (value, value)

    for i, (column, name, value) in enumerate(items):
        expected, cy = layout.point_to_canvas((640-_CARD_PITCH*(count-1-i), 360), "center", v_anchor="center")
        if trade_x is not None:
            expected = trade_x + _CARD_PITCH*(i+1)
        # Use the coarse column only to bound template search. The measured
        # icon re-anchors both labels and quantities on each independent frame.
        template, digest = TOKEN_ART if i else CREDIT_ART
        rect = (max(0, column*20-113), cy-106, 226, 180)
        hit, _, box = match_template(frame, images, template, rect, .94, unique=True, digest=digest)
        if not hit or not box:
            return None
        ax, ay = box[0]+box[2]/2-4, box[1]+box[3]/2+26
        if abs(ax-expected) > 6 or abs(ay-cy) > 5:
            return None
        x, y = round(ax), round(ay)
        label = only(rows.region((x+48, y-161, x+106, y-110), 0))
        amount = only(rows.region((x-68, y+68, x+69, y+119), 0))
        if (not label or not amount or abs(label.x-expected-80) > 9 or abs(label.y-cy+136) > 5
                or abs(amount.x-expected) > 5 or abs(amount.y-cy-95) > 5
                or not confirmed(label, name, .94, x+80, y-136, 38)
                or not confirmed(amount, value, .95, x, y+95, 35 if i else 55)):
            return None
    return MilestoneCurrencies(int(items[0][2].replace(",", "")), tuple(int(item[2]) for item in items[1:]))


def _currency_cards(frame, words, rows, popup, storage):
    """Only the final, left-scrolled gold / token / token milestone showcase."""
    if (len(rows.words) != 9 or len(words) != 9 or risk_words(words) != ("蓝币", "蓝币")
            or PRICE_OR_CONFIRMATION.search(rows.all_text)):
        return None
    currencies = _currency_tail(frame, words, rows, storage.image_root, count=3)
    if not currencies:
        return None
    try:
        if settlement_button(frame, words, popup.target) != "showcase":
            return None
    except Halt:
        return None
    return popup.target, currencies


@dataclass(frozen=True)
class TradeBundle:
    """Only trade may lead to a clickable receipt. A reference cannot."""
    trade: tuple[int, int, str] | None
    currencies: MilestoneCurrencies
    reference: tuple[int, int, str] | None = None


def _trade_art_reference(frame, caption, trade, read_line):
    """Read-only evidence for a glyph fused to the earned trade amount.

    Never supplies a target. A price, partial T, absent caption or different
    digits in any complete-line crop invalidates the reference. The final
    frame must also have an unambiguous full-screen read before any input.
    """
    from .currency_guard import _hollow_trade_center
    from .ocr_regions import verified_lines

    if not read_line:
        return None
    x, y = caption.point
    digits = trade[2].removeprefix("£")
    if not re.fullmatch(r"[1-9][0-9]{0,3}", digits):
        return None
    left = max(0, x-46)
    strip = frame[y+13:y+36, left:x+4]
    hole = _hollow_trade_center(cv2.inRange(strip, (0,0,171), (149,99,255)))
    if not hole or abs(left+hole[0]-x+13) > 5 or abs(hole[1]-11) > 2:
        return None
    # Demand the distinct red caption band, white label strokes and gold
    # numerals. A freestanding cash sign or a pasted red T is insufficient.
    label = frame[y-10:y+10, x-35:x+35]
    value = frame[y+13:y+36, x-35:x+35]
    magenta = cv2.countNonZero(cv2.inRange(label, (0,0,196), (150,97,255)))
    white = cv2.countNonZero(cv2.inRange(label, (158,158,192), (255,255,255)))
    gold = cv2.countNonZero(cv2.inRange(value, (0,135,151), (125,255,255)))
    if (not 0.65 <= magenta/(70*20) <= .94 or not .04 <= white/(70*20) <= .25
            or not .04 <= gold/(70*23) <= .35):
        return None
    # Anchor both label and full value line to the detected strip. Include
    # the disputed symbol in every value read, never crop away a price.
    titles = ((x-35,y-11,74,22), (x-36,y-15,77,26))
    half = 20 + 6*len(digits)
    amounts = ((x-half,y+9,2*half+2,30), (x-half-2,y+8,2*half+6,32))
    if any(l < 0 or t < 0 or l+w > frame.shape[1] or t+h > frame.shape[0]
           for l,t,w,h in (*titles,*amounts)):
        return None
    icon = left+hole[0]
    numbers = ((icon+10,y+10,13*len(digits)+4,27), (icon+11,y+11,13*len(digits)+6,26))
    if (verified_lines(read_line, titles) != ("交易价格:", "交易价格:")
            or verified_lines(read_line, amounts) != (digits, digits)
            or verified_lines(read_line, numbers) != (digits, digits)):
        return None
    return x, y, digits


def trade_with_currencies(frame, words, images, *, read_line=None):
    """One blueprint at the left edge followed by gold and tokens. No input target."""
    layout = action_layout(frame)
    rows = Evidence.for_frame(words, frame)
    if (not layout or not images or len(rows.words) != len(words)
            or rows.all_text.count("交易价格:") != 1
            or PRICE_OR_CONFIRMATION.search(rows.all_text.replace("交易价格:", ""))
            or CRITICAL.search(rows.all_text) or store_grid(words, frame=frame)):
        return None
    # The art may be clipped, but not the rarity, quantity, caption, T or amount.
    # Horizontal scroll moves the entire card row, not the heading or
    # Continue. The leftmost 35 px must remain for the whole T/number ROI.
    cy = layout.y_to_canvas(360, "center")
    end_x = layout.canvas_width - 2*_CARD_PITCH - 106
    caption = only(w for w in rows.words if w.text == "交易价格:")
    if not caption or not 35 <= caption.x <= end_x or abs(caption.y-cy-144) > 5:
        return None
    cx = caption.x
    risks = risk_words(words)
    obscured = sorted(risks) == ["£", "蓝币"]
    if risks != ("蓝币",) and not obscured:
        return None
    trade = _trade_strip(frame, rows, caption, min_x=35, obscured=obscured)
    if not trade:
        return None
    # Only the two label/value pairs may occupy the currency columns. A tiny
    # grade glyph at the left edge of the clipped blueprint can read as a digit.
    body = [w for w in rows.words if w.x >= cx+120 and cy-180 <= w.y <= cy+190]
    footer = [w for w in rows.words if w.y > cy+190]
    strip = [w for w in rows.words if w.x < cx+120 and cy+125 <= w.y <= cy+190]
    extra_numbers = [w for w in rows.words if re.fullmatch(r"[0-9,.]+", w.text)
                     and (w.y < cy-180 or (w.x < cx+120 and w.y < cy+125))]
    if extra_numbers:
        mark = only(extra_numbers)
        if (not mark or len(mark.text) != 1 or not mark.text.isdigit()
                or max(mark.width, mark.height) >= 18):
            return None
        # A faint mark in the car picture can move with its reflection.
        # It cannot authorize Continue. A price or extra amount always stops.
        clipped_grade = mark.x < 14 and abs(mark.y-cy-43) <= 8
        if not clipped_grade:
            if mark.score >= .40 or abs(mark.x-cx) >= 85 or abs(mark.y-cy) > 60:
                return None
            obscured = True
    if (len(body) != 4 or len(footer) != 1 or footer[0].text != "继续"
            or len(strip) != 2 or not any(re.fullmatch(r"[T£]?[1-9][0-9]{0,3}", w.text) for w in strip)):
        return None
    currencies = _currency_tail(frame, words, rows, images, count=2, trade_x=cx, read_line=read_line)
    if currencies:
        reference = None if extra_numbers else _trade_art_reference(frame, caption, trade, read_line)
        return TradeBundle(None if obscured else trade, currencies, reference)


def _classic_receipt_page(frame, words, popup, *, storage=None, carousel=False, read_brand=None,
                          picked=None, earned_currency=False):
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
    risks = risk_words(words)
    if ((risks and not (earned_currency and carousel and not picked and risks == ("蓝币", "蓝币")))
            or store_grid(words, frame=frame) or is_forbidden_purchase_visual(frame)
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

    if risks:
        return _currency_cards(frame, words, rows, popup, storage)
    if picked is not None:
        if not carousel or "升级" in text or re.search("金币|进口零件|售价|是否|确定", text):
            return None
        proof = _dynamic_receipt(frame, rows, picked, storage=storage)
        if not proof:
            return None
        controls = [w for w in words if compact(w.get("text")) != "交易价格:"]
        try:
            return (popup.target, proof) if settlement_button(frame, controls, popup.target) == "showcase" else None
        except Halt:
            return None
    if "升级" in text:
        parts = _part_receipt(frame, rows, words)
        if not parts:
            return None
        # The original words (including every caption) passed all vetoes above.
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
    if carousel and "表情符号" in text:
        strip = _trade_strip(frame, rows, captions[0], kind="表情符号") if len(captions) == 1 else None
        if strip is None:
            return None
        trades = [strip]
    elif carousel:
        trades = _pack_trades(frame, rows, captions, storage=storage, read_brand=read_brand)
        if not trades and captions:
            # Mixed maxed + unmaxed blueprint packs (1..4 trade strips): verify EVERY
            # "交易价格:" pill via its exact red trade icon, blueprint header & amount.
            verified = []
            for caption in captions:
                strip = _trade_strip(frame, rows, caption, min_x=48)
                if not strip or any(abs(strip[0]-t[0]) < 150 for t in verified):
                    return None
                verified.append(strip)
            trades = tuple(verified)
        if captions and not trades:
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
        if carousel:
            # No trade caption is normal for an epic import part. Never sort
            # a missing trade list or accept an empty identity on both reads.
            cards = _plain_pack_cards(frame, rows, read_brand)
            return (popup.target, cards) if cards else None
    return popup.target, tuple(sorted(trades))


_PREVIEW_STRIPS = tuple(((x, 275, 189, 165), "center", "center") for x in (357, 546, 735))


def _preview_band(frame, rows, area, league, prior):
    """The title and shield identify the tier. The strip only proves the wipe is over.

    Check texture across the width, independently of pack titles, item count
    or artwork. With no legible shield, fall back to the full text layout.
    """
    if rows.unique(area((60, 46, 180, 110), "left", v_anchor="top"), {league}, .92):
        l, t, r, b = area((357, 275, 924, 440), "center", v_anchor="center")
        band = cv2.cvtColor(frame[t:b, l:r], cv2.COLOR_BGR2GRAY)
        edges = cv2.convertScaleAbs(cv2.Sobel(band, cv2.CV_16S, 1, 0))
        filled = [(part > 80).mean() > .04 for part in np.array_split(edges, 3, axis=1)]
        return "ready" if all(filled) else "revealing" if filled[0] else None

    def caption(left, right, name):
        return rows.unique(area((left, 436, right, 518), "center", v_anchor="center"), {name}, .92)

    if not prior or not caption(342, 500, league+"包"):
        return None
    if caption(539, 740, prior+"包") and caption(755, 965, "奖励通行证箱"):
        return "ready"
    return "revealing"


def league_preview_transition(frame, words, popup, row):
    """A moving award strip or footer only buys another observation in either series."""
    from .currency_guard import is_forbidden_purchase_visual
    from .popup_model import CommonPopupKind

    layout = action_layout(frame)
    if (not popup or not layout or not _promotion_proof(row) or row.get("promotion_claimed")
            or row.get("promotion_preview_reads", 0) >= 5
            or (popup.kind, popup.reason) not in (
                (CommonPopupKind.FORBIDDEN_PURCHASE, "unverified_spend"),
                (CommonPopupKind.SETTLEMENT_CONTINUE, "settlement_congrats_free_rewards"))):
        return False
    rows = Evidence.for_frame(words, frame)
    lobby = row.get("lobby") or {}
    if lobby.get("league_source") == "starting_shield" or rows.all_text.count("继续") != 1:
        return False
    # Trial and classic have the same animation, but different tier ladders.
    # A dimmed classic overlay can precede the complete post-race evidence.
    advance = _league_advance(frame, words, row)
    league = advance if lobby.get("title") else next_classic_chest_league(row)
    if not league:
        return False
    text = rows.all_text + "|" + spend_text(words, frame=frame)
    if (risk_words(words) or store_grid(words, frame=frame) or is_forbidden_purchase_visual(frame)
            or PRICE_OR_CONFIRMATION.search(text) or SPEND.search(text) or CRITICAL.search(text)
            or re.search("开包|商店|领取|解锁|抽取|升星|升级|付费|刷新|跳过", text)):
        return False
    area = layout.bounds_ltrb_to_canvas
    band = _preview_band(frame, rows, area, league, None if lobby.get("title") else lobby["league"])
    # The footer slides up independently of the left-to-right reveal.
    # Neither a moving footer nor a partial row supplies a target.
    if band and popup.kind == CommonPopupKind.SETTLEMENT_CONTINUE and advance == league:
        button = rows.unique(area((1090,626,1175,720),"right",v_anchor="bottom"),{"继续"},.96)
        footer = rows.unique(area((50,622,478,720),"left",v_anchor="bottom"),
                             {"保持该联赛级别以在赛季结束时获得超凡奖励!"},.92)
        if (button and footer and abs(button.y-footer.y) <= 5 and button.point == popup.target
                and (band == "revealing" or button.y >= area((1090,670,1175,700),"right",v_anchor="bottom")[1])
                and rows.unique(area((205,30,476,95),"left",v_anchor="top"),{league+"联赛"},.92)
                and rows.unique(area((202,97,460,149),"left",v_anchor="top"),{"赛季完赛奖励"},.92)
                and len(list(rows.region(area((0,590,1280,720),"stretch",v_anchor="bottom"),0))) == 2):
            return True
    if band != "ready" or lobby.get("title"):
        return False
    labels = (((205, 30, 476, 95), "left", "top", league+"联赛"),
              ((50, 632, 478, 720), "left", "bottom", "保持该联赛级别以在赛季结束时"),
              ((1030, 640, 1250, 720), "right", "bottom", "继续"))
    if any(not rows.unique(area(box, anchor, v_anchor=vertical), {text}, .87)
           for box, anchor, vertical, text in labels):
        return False
    l, t, r, b = area((1020, 610, 1240, 708), "right", v_anchor="bottom")
    return bool(frame[t:b, l:r].mean() < 114 and frame.mean() < 75)


# Compatibility for existing offline checks of the classic overlay.
classic_promotion_transition = league_preview_transition


def _next_ranked_trial(row):
    """The same pre-race league and rating must support the next shield."""
    from .mp_event_pool import Event
    from .mp_event_screen import TRIAL_RATINGS

    lobby = row.get("lobby") or {}
    before, rating = lobby.get("league"), lobby.get("rating")
    if (lobby.get("title") != Event.TRIAL.value or before not in TRIAL_TIERS[:-1]
            or before != row.get("player_league") or lobby.get("unranked") is not False
            or type(rating) is not int):
        return None
    index = TRIAL_TIERS.index(before)
    if TRIAL_RATINGS[index] <= rating < TRIAL_RATINGS[index + 1]:
        return TRIAL_TIERS[index + 1]
    return None


def _league_advance(frame, words, row):
    """Bind a league advance to this result, before any claim or pack receipt."""
    from .currency_guard import is_forbidden_purchase_visual
    from .mp_event_pool import Event

    if (not action_layout(frame) or not _promotion_proof(row)
            or any(row.get(k) for k in ("event_promotion", "promotion_claimed", "promotion_observed", "promotion_receipt",
                                        "league_preview_closed", "purchase_guard", "milestone_pack_closed"))):
        return None
    text = Evidence.for_frame(words, frame).all_text + "|" + spend_text(words, frame=frame)
    if (risk_words(words) or store_grid(words, frame=frame) or is_forbidden_purchase_visual(frame)
            or PRICE_OR_CONFIRMATION.search(text) or SPEND.search(text) or CRITICAL.search(text)
            or re.search("开包|商店|领取|解锁|抽取|升星|升级|付费|刷新|跳过|消费|免费", text)):
        return None
    lobby = row.get("lobby") or {}
    if lobby.get("title") == Event.TRIAL.value:
        return _next_ranked_trial(row) if row.get("event_last_continue") == "skip_ad" else None
    if row.get("multiplier_declined") is True and lobby.get("league_source") == "rating_threshold":
        return next_classic_chest_league(row)
    return None


def league_carousel_state(frame, words, popup, row):
    """A pager during promotion may be the first animation frame, before any text.

    Never dismiss it as a carousel. Only accept an independent preview or
    reward later, within the existing settlement budget.
    """
    from .popup_model import CommonPopupKind

    if (not popup or popup.kind != CommonPopupKind.SEASON_UPDATE_CAROUSEL
            or not _promotion_proof(row)
            or not (row.get("multiplier_declined") is True or row.get("event_last_continue") == "skip_ad")):
        return None
    if row.get("league_intro_reads", 0) >= 5 or not _league_advance(frame, words, row):
        return "blocked"
    # Partial OCR is not a proof of any league. In particular, do not
    # carry over a prior tier, target or button through this observation.
    rows = Evidence.for_frame(words, frame)
    if re.search("继续|关闭|前往|下一页|取消|返回|确定|查看", rows.all_text):
        return "blocked"
    return "welcome" if league_intro_wait(frame, words, popup, row) else "animating"


def league_intro_wait(frame, words, popup, row):
    """The animated welcome can look like pager dots. Never swipe or tap it."""
    from .popup_model import CommonPopupKind

    if (not popup or popup.kind != CommonPopupKind.SEASON_UPDATE_CAROUSEL
            or row.get("league_intro_reads", 0) >= 5):
        return False
    league = _league_advance(frame, words, row)
    if not league:
        return False
    rows = Evidence.for_frame(words, frame)
    area = action_layout(frame).bounds_ltrb_to_canvas
    if row["lobby"].get("title"):
        return ("继续" not in rows.all_text and
                all(rows.unique(area(rect, "center", v_anchor="center"), {label}, score)
                    for rect, label, score in (((525, 160, 755, 270), league, .92),
                                               ((516, 477, 770, 560), "欢迎来到", .92),
                                               ((460, 561, 820, 637), league+"联赛", .8))))
    return ("继续" not in rows.all_text
            and all(rows.unique(area(rect, "center", v_anchor="center"), {label}, .92)
                    for rect, label in (((533, 187, 754, 286), league),
                                        ((568, 296, 716, 362), "联赛"),
                                        ((516, 477, 770, 560), "欢迎来到"))))


def _trial_preview_coins(image, rows, league):
    """Two preview cards, the second behind a pass. Never an earned balance."""
    from .vision import control_pixels
    layout = action_layout(image)
    area = layout.bounds_ltrb_to_canvas
    if (not rows.unique(area((60,46,180,110),"left",v_anchor="top"), {league}, .92)
            or rows.all_text.count("金币") != 2):
        return None
    l,t,r,b = area((807,241,838,265),"center",v_anchor="center")
    blue, green, red = cv2.split(control_pixels(image,image[t:b,l:r]))
    if (((blue>180) & (green>180) & (red>180)).mean() < .07
            or ((red>175) & (green<90) & (blue<165)).mean() < .36):
        return None
    amounts = []
    for x in (532,748):
        label = rows.unique(area((x+27,254,x+83,305),"center",v_anchor="center"),{"金币"},.92)
        value = only(rows.region(area((x-60,420,x+60,465),"center",v_anchor="center"),0))
        if (not label or not value or value.score < .93
                or not re.fullmatch("[1-9][0-9]{1,2},[0-9]{3}",value.text)):
            return None
        l,t,r,b = area((x-61,297,x+61,426),"center",v_anchor="center")
        blue, green, red = cv2.split(control_pixels(image,image[t:b,l:r]))
        if (((red>180) & (green>125) & (blue<115)).mean() < .08
                or ((blue>160) & (green>95) & (red<90)).mean() < .23):
            return None
        amounts.append(int(value.text.replace(",","")))
    if amounts[0] < amounts[1]:
        return f"{league}/{amounts[0]}/{amounts[1]}"
    return None


def league_preview_target(context, row, frame, words, popup, *, capture_fn, ocr_fn, sleep):
    """Only the fully lit season finish preview. This cannot claim a chest."""
    from .popup_model import CommonPopupKind, PopupActionKind
    from .vision import control_pixels

    def page(image, labels, det):
        if (not det or det.kind != CommonPopupKind.SETTLEMENT_CONTINUE
                or det.reason != "settlement_congrats_free_rewards" or not det.target
                or det.action != PopupActionKind.CLICK_TARGET):
            return None
        league = _league_advance(image, labels, row)
        rows = Evidence.for_frame(labels, image)
        if (not league or rows.all_text.count("继续") != 1
                or sum(bool(compact(r.get("text"))) for r in labels) != len(rows.words)):
            return None
        area = action_layout(image).bounds_ltrb_to_canvas
        required = (((205, 30, 476, 95), "left", "top", league+"联赛"),
                    ((202, 97, 460, 149), "left", "top", "赛季完赛奖励"),
                    ((50, 622, 478, 699), "left", "bottom", "保持该联赛级别以在赛季结束时获得超凡奖励!"))
        identity = league
        if row["lobby"].get("title"):
            identity = _trial_preview_coins(image, rows, league)
            if not identity:
                return None
        elif _preview_band(image, rows, area, league, row["lobby"]["league"]) != "ready":
            return None
        if any(not rows.unique(area(rect, anchor, v_anchor=vertical), {label}, .92)
               for rect, anchor, vertical, label in required):
            return None
        button = rows.unique(area((1090, 626, 1174, 681), "right", v_anchor="bottom"), {"继续"}, .96)
        if not button or (round(button.x), round(button.y)) != det.target:
            return None
        footer = area((0, 590, 1280, 720), "stretch", v_anchor="bottom")
        if len(list(rows.region(footer, 0))) != 2:
            return None
        x, y = det.target
        b, g, r = cv2.split(control_pixels(image, image[y-27:y+27, x-95:x+95]))
        if ((b > 205) & (g > 215) & (r > 215)).mean() < .84:
            return None
        return det.target, identity

    areas = (((195, 27, 270, 135), "left", "top"),
             ((337, 451, 619, 44), "center", "center"),
             ((44, 620, 428, 66), "left", "bottom"),
             ((1024, 616, 215, 72), "right", "bottom"))
    if (row.get("lobby") or {}).get("title"):
        # The crest floats. Its text must agree twice. Check static card
        # values and the pass lock separately in all three captures.
        areas += (((450,262,381,209), "center","center"), ((476,419,311,48),"center","center"),
                  ((805,237,39,33),"center","center"))
    else:
        # A wipe at the far edge must not be averaged over the whole row.
        areas += _PREVIEW_STRIPS
    return _stable_promotion_target(context, frame, words, popup, page, areas, capture_fn, ocr_fn, sleep)


def promotion_step(row, words, popup):
    """Select one verifier. A blocked control can only request another observation."""
    from .popup_model import CommonPopupKind
    from .screen_evidence import merged

    claimed = row.get("promotion_claimed")
    if popup.reason == "unverified_receipt_control":
        return "wait" if claimed else None
    title = merged(words)
    chest = ("晋级宝箱" in title or "晋级奖励" in title
             or (row.get("promotion_observed") and "领取" in title))
    ordinary = popup.kind == CommonPopupKind.SETTLEMENT_CONTINUE
    if ordinary and chest:
        return "chest"
    if not claimed:
        return None
    if popup.reason == "reward_spend_overlay":
        if chest:
            return "wait"
    elif not ordinary or popup.reason != "settlement_congrats_free_rewards":
        return None
    if "进口零件" in title and "升级" in title:
        return "parts"
    return "coins" if "金币" in title and "图纸" not in title else "cards"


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
    if row.get("promotion_receipt") == "cards" and "金币" in text and "兑换" in text:
        from .mp_result_screen import conversion_notice
        return not risk_words(words) and conversion_notice(words, "金币", frame=frame)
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


def classic_reward_ready(row):
    """The verified race ad refusal can lead directly to a milestone.

    Some finishes never show a second multiplier warning. Keep both refusal
    records distinct. This only establishes provenance, never a tap target.
    """
    if not _promotion_proof(row) or row.get("purchase_guard"):
        return False
    if row.get("multiplier_declined") is True:
        return True
    lobby = row.get("lobby") or {}
    race = row.get("race_summary") or {}
    result = row.get("settlement_rewards") or {}
    return (row.get("ad_declined") is True and row.get("start_attempted") is True
            and row.get("settled") is False and row.get("returned") is False
            and not row.get("event_last_continue") and not lobby.get("title")
            and lobby.get("league_source") == "rating_threshold"
            and race.get("status") == "finished_race" and race.get("stop_reason") == "screen:result"
            and all(type(result.get(k)) is int and result[k] > 0 for k in ("finish_rank", "coins_earned")))


def classic_pack_target(
    context,
    row,
    frame,
    words,
    popup,
    *,
    capture_fn,
    ocr_fn,
    sleep,
    read_brand=None,
    storage=None,
    evidence=None,
):
    """One late milestone receipt. Never authorize an animation, a claim or a second tap."""
    from .vision_nodes import recognition_storage
    if (not classic_reward_ready(row)
            or row.get("promotion_observed") or row.get("promotion_claimed")
            or row.get("milestone_pack_closed")):
        return None
    storage = storage or getattr(context, "storage", None) or recognition_storage(context)

    def default_brand(image, roi):
        from .selection_runtime import read_ocr_region
        return read_ocr_region(context, image, roi, model="english_v4", only_rec=True)

    brand_fn = read_brand or default_brand
    picked = row.get("dynamic_card") if row.get("dynamic_reward_claimed") else None
    currencies = not row.get("dynamic_reward_claimed") and risk_words(words) == ("蓝币","蓝币")
    observed = []

    def page(image, labels, det):
        result = _classic_receipt_page(image, labels, det, storage=storage, carousel=True,
                                       read_brand=brand_fn, picked=picked, earned_currency=currencies)
        if currencies:
            if not result or not isinstance(result[1], MilestoneCurrencies):
                return None
            observed.append(result[1])
        return result

    extra = (((520, 540, 242, 50), "center", "center"),) if picked else ()
    target = _stable_promotion_target(context, frame, words, popup, page, _RECEIPT_AREAS +
                                      (((15, 412, 760, 135), "left", "center"),) + extra,
                                      capture_fn, ocr_fn, sleep, verify_last=currencies or any(
                                          compact(w.get("text")) in ("升级", "表情符号") for w in words))
    if target and currencies and evidence is not None:
        evidence["currencies"] = observed[0]
    return target


def ranked_trial_receipt(row):
    """Allow only the earned promotion sequence after the verified season preview."""
    if (row.get("league_preview_closed") is not True or not _promotion_proof(row)
            or any(row.get(k) for k in ("purchase_guard", "promotion_claimed", "promotion_observed",
                                        "promotion_receipt", "milestone_pack_closed"))):
        return False
    league = _next_ranked_trial(row)
    if league is None:
        return False
    award = row.get("event_promotion")
    if award is not None:
        if (not isinstance(award, dict) or award.get("league") != league
                or type(award.get("blue_tokens")) is not int or award["blue_tokens"] <= 0):
            return False
    if row.get("trial_token_closed") is True:
        cards = row.get("event_last_layout") or ()
        if not isinstance(cards, (tuple, list)) or len(cards) != 1 or not isinstance(cards[0], (tuple, list)):
            return False
        return bool(award and row.get("event_last_continue") == "showcase"
                    and len(cards[0]) == 3 and tuple(cards[0][1:]) == ("蓝币", str(award["blue_tokens"])))
    return (not row.get("trial_coins") and not row.get("trial_token_closed")
            and row.get("event_last_continue") == "skip_ad")


def verified_trial_payout(row, lobby, before, wallet, fresh_wallet):
    """Reconcile the race and both earned cards against the detail balance."""
    from .mp_event_pool import Event
    from .mp_event_screen import TRIAL_RATINGS

    if (not ranked_trial_receipt(row) or row.get("trial_token_closed") is not True
            or lobby.event is not Event.TRIAL or lobby.unranked is not False
            or lobby.league != row["event_promotion"]["league"]
            or type(lobby.rating) is not int or type(lobby.milestone_score) is not int
            or before.get("stage") != "detail"):
        return False
    rating = lobby.rating
    index = TRIAL_TIERS.index(lobby.league)
    payout = (row.get("settlement_rewards") or {}).get("coins_earned")
    values = (before.get("blue_tokens"), before.get("coins"), payout, row.get("trial_coins", 0))
    if (rating < TRIAL_RATINGS[index]
            or (index + 1 < len(TRIAL_TIERS) and rating >= TRIAL_RATINGS[index + 1])
            or any(type(v) is not int or v < 0 for v in values)):
        return False
    expected = (values[0] + row["event_promotion"]["blue_tokens"], sum(values[1:]))
    return all(type(w.get("blue_tokens")) is int and type(w.get("coins")) is int
               and (w["blue_tokens"], w["coins"]) == expected for w in (wallet, fresh_wallet))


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


def classic_receipt_target(context, row, frame, words, popup, *, capture_fn, ocr_fn, sleep,
                           evidence=None, read_line=None, pages=None):
    from .common_popups import classify_common_popup
    from .mp_control import stopping
    from .mp_promotion_cards import diamond_page, mixed_strips, review_amounts, weak_overlay
    from .selection_runtime import read_ocr_region
    from .viewport import full_frame_roi
    from .vision_nodes import recognition_storage
    if (not _promotion_proof(row) or not row.get("promotion_claimed") or not row.get("promotion_claims")
            or row.get("purchase_guard") or row.get("promotion_receipt") not in (None, "cards", "parts")):
        return None
    storage = getattr(context, "storage", None) or recognition_storage(context)
    index = diamond_page(row)
    disputed = weak_overlay(frame, words, popup, index)
    if disputed:
        # A possible currency sign never counts towards the three fresh observations.
        sleep(.32)
        if stopping(context):
            return None
        frame = capture_fn(context)
        words = ocr_fn(context,frame,full_frame_roi(frame))
        popup = classify_common_popup(words,frame=frame,allow_settlement=True)
    mixed = bool(index and mixed_strips(frame, words, index))
    if disputed and not mixed:
        return None
    # A damaged or repeated Diamond card page must never be reinterpreted
    # by the less specific first-receipt path. Coins and parts are separate.
    if not mixed and row.get("promotion_claims") == ["钻石"]:
        text = Evidence.for_frame(words, frame).all_text
        if "图纸" in text or "交易价格" in text:
            return None

    def line(image, roi):
        if read_line is not None:
            return read_line(image, roi)
        return read_ocr_region(context,image,roi,model="english_v4",only_rec=True)

    receipts = row.get("promotion_receipts") or []
    # Subsequent card pages require both a new verified reveal since the
    # last Continue and distinct artwork. No guessed pack size or trade values.
    another = (pages is not None and pages.reveal.used and row.get("league_preview_closed") is True
               and row.get("promotion_observed") is True and row.get("multiplier_declined") is True
               and len(pages.closed) == len(receipts) > 0 and all(k == "cards" for k in receipts)
               and row.get("promotion_receipt") == "cards")

    def page(image, labels, det):
        if mixed:
            marks = mixed_strips(image, labels, index)
            if not marks:
                return None
            risks = risk_words(labels)
            if risks and (not disputed or not weak_overlay(image, labels, det, index)):
                return None
            if disputed:
                # Even if the currency-shaped glyph vanishes, bind each
                # subsequent original frame to the same two stamps and values.
                if any(abs(a[2]-b[2]) > 2 or abs(a[3]-b[3]) > 2 for a,b in zip(disputed,marks)):
                    return None
                alternate = review_amounts(image,marks,line)
                if alternate is None:
                    return None
            if risks:
                labels = ocr_fn(context,alternate,full_frame_roi(image))
                det = classify_common_popup(labels,frame=image,allow_settlement=True)
                if not mixed_strips(image,labels,index):
                    return None
        proof = _classic_receipt_page(image, labels, det, storage=storage, carousel=mixed)
        if not proof:
            return None
        if mixed:
            target, trades = proof
            expected = tuple((x,y,value) for x,y,_,_,value in marks)
            if not _same_promotion((target,expected),proof):
                return None
            return target, trades
        previous = row.get("promotion_receipt")
        kind = proof[1].split(":", 1)[0] if isinstance(proof[1], str) else "cards"
        if another and kind == "cards":
            return proof if pages.distinct(image) else None
        if (kind in receipts
                or (previous == "cards" and kind not in ("parts", "coins"))
                or (previous == "parts" and kind != "coins")):
            return None
        return proof

    target = _stable_promotion_target(context, frame, words, popup, page, _RECEIPT_AREAS,
                                      capture_fn, ocr_fn, sleep, verify_last=mixed or another)
    if target and mixed and evidence is not None:
        evidence["diamond_page"] = index
    return target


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
    if isinstance(left, (str, MilestoneCurrencies)) or isinstance(right, (str, MilestoneCurrencies)):
        return left == right
    return (len(left) == len(right) and all(a[2] == b[2] and abs(a[0]-b[0]) <= 2 and abs(a[1]-b[1]) <= 2
                                           for a, b in zip(left, right)))


def stable_trade_currencies(images, proof):
    """Check both earned amounts at their observed positions in every frame."""
    from .vision import stable_control
    if not isinstance(proof, tuple) or len(proof) != 1:
        return False
    layout = action_layout(images[-1])
    if layout is None:
        return False
    left = proof[0][0]
    y = round(layout.y_to_canvas(455, "center"))
    return all(stable_control(images, (y-16, left+i*_CARD_PITCH-60, 120, 32)) for i in (1, 2))


def stable_trade_strips(images, proof):
    """An individual T or amount can disappear inside a stationary wide carousel."""
    from .currency_guard import is_forbidden_purchase_visual, red_trade_icon
    from .viewport import template_scales
    from .vision import stable_control

    last = images[-1]
    layout = action_layout(last)
    if layout is None or is_forbidden_purchase_visual(last):
        return False
    if not isinstance(proof, tuple) or not proof:
        return True
    scales = template_scales(layout.canvas_height)
    cy = layout.y_to_canvas(360, "center")
    for x, y, _ in proof:
        scale = min(scales, key=lambda s: abs(y-cy-144*s))
        top = round(y+24*scale)-11
        if (red_trade_icon(last, x, top, scales) is None
                or not stable_control(images, (top, x-35, 74, 23))):
            return False
    return True


def _stable_promotion_target(context, frame, words, popup, page, areas, capture_fn, ocr_fn, sleep,
                             *, verify_last=False):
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
    def matches(image):
        labels = ocr_fn(context, image, full_frame_roi(image))
        det = classify_common_popup(labels, frame=image, allow_settlement=True)
        return not stopping(context) and _same_promotion(proof, page(image, labels, det))

    second = capture_fn(context)
    if not matches(second):
        return None
    second = snapshot_canvas(second)
    if second is None or stopping(context):
        return None
    layout = action_layout(first)
    regions = [layout.roi_xywh_to_canvas(box, a, v_anchor=v) for box, a, v in areas]
    for attempt in range(2):
        last = capture_fn(context)
        if verify_last and not matches(last):
            return None
        images = first, second, last
        if not all(stable_control(images, (y, x, w, h)) for x, y, w, h in regions):
            return None
        if stable_trade_strips(images, proof[1]):
            return proof[0] if not stopping(context) else None
        # A strip can still be moving on the first readable frame after Skip.
        # Admit one fresh observation only after three matching identities,
        # a stationary panel and two already stationary, verified strips.
        if (attempt or not isinstance(proof[1], tuple) or not proof[1]
                or not stable_trade_strips((second, last), proof[1])
                or (not verify_last and not matches(last))):
            return None
        first, second = second, snapshot_canvas(last)
        verify_last = True
        sleep(.15)
        if second is None or stopping(context):
            return None
    return None


def promotion_card(sample, *, crest_noise=None, images=None, revealing=None):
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
                   area((580, 407, 700, 469), "center", v_anchor="center"),
                   compact_card=(sample.frame, images))
    if not badge or not award:
        return None
    title, tier, description, claim = _promotion_heading(rows, area, badge.text)
    if not (title and tier and description) or (not claim and revealing is None):
        return None
    if len(rows.words) != sum(bool(compact(r.get("text"))) for r in sample.words):
        return None
    # Stars and the emblem can produce weak alphanumeric fragments under
    # the badge. They do not supply any authorization or remove a risk veto.
    expected = [badge, title, tier, description, *award]
    if claim:
        expected.append(claim)
    unclear = False
    for word in rows.words:
        if word in expected:
            expected.remove(word)
        elif word.text == award[1].text:
            return None
        elif not (word.inside(area((60, 40, 186, 184), "left", v_anchor="top")) and (
                re.fullmatch("★{1,5}", word.text)
                or (word.score < .5 and re.fullmatch("[a-zA-Z0-9]{1,3}", word.text)))):
            # The ring on the animated crossed pistons can read as an O.
            # Discard the pair. This frame must never count toward a claim.
            piston = (badge.text == "菜鸟" and word.text == "O" and .5 <= word.score < .7
                      and word.inside(area((89, 125, 152, 165), "left", v_anchor="top")))
            if piston or (word.score < .35 and len(word.text) <= 2 and
                          word.inside(area((60, 40, 186, 184), "left", v_anchor="top"))):
                unclear = True
            else:
                return None
    boxes = ((1034, 626, 1232, 681), (960, 610, 1185, 676)) if layout.is_ultrawide else ((1034, 626, 1232, 681),)
    gold = any(((g > 162) & (r > 191) & (b < 67)).mean() >= .83 for r0 in boxes for x, y, r1, b1 in (area(r0, "right", v_anchor="bottom"),) for b, g, r in (cv2.split(sample.frame[y:b1, x:r1]),))
    if expected or not _award_context(sample, award[0]):
        return None
    if not claim:
        # The denomination and value can precede the claim control. Bind the
        # identity, discard this frame and require two new complete reads.
        if (not unclear and revealing is not None and risk_words(sample.words) == ("蓝币",)
                and _compact_token_art(sample.frame, images, *award)):
            revealing.append((badge.text, int(award[1].text)))
        return None
    if not gold:
        return None
    if unclear:
        if crest_noise is not None:
            crest_noise.append((badge.text, int(award[1].text)))
        return None
    return PromotionReward(badge.text, int(award[1].text), claim.point)


def first_league_reward(sample):
    reward = promotion_card(sample)
    return reward.target if reward and reward.league == TRIAL_TIERS[0] else None


def token_receipt(sample, expected_amount, *, wait_for_art=False):
    """Return the verified phase and all OCR except the single proven currency caption."""
    layout = action_layout(sample.frame)
    if layout is None:
        raise Halt("event_reward_receipt_missing")
    rows = Evidence.for_frame(sample.words, sample.frame)
    area = layout.bounds_ltrb_to_canvas
    award = _award(rows, area((650, 201, 782, 287), "center", v_anchor="center"),
                   area((576, 438, 707, 512), "center", v_anchor="center"))
    if not award and wait_for_art and "继续" not in rows.all_text:
        # The header can precede the card. A weak or absent caption is
        # read-only. Never join two good reads across this observation.
        return None, ()
    if (not award or (expected_amount is not None and int(award[1].text) != expected_amount)
            or not rows.unique(area((490, 59, 802, 138), "center", v_anchor="top"), {"你获得了这些奖励"}, .9)):
        raise Halt("event_reward_receipt_missing")
    other = _award_context(sample, award[0])
    onward = rows.unique(area((1060, 600, 1250, 703), "right", v_anchor="bottom"), {"继续"}, .9)
    opening = rows.unique(area((480, 612, 820, 704), "center", v_anchor="bottom"), {"点击任意位置跳过"}, .9)
    if not other or bool(onward) == bool(opening) or any(
            word != onward for word in rows.region(area((930, 600, 1264, 704), "right", v_anchor="bottom"), 0)):
        raise Halt("event_reward_receipt_missing")
    return bool(onward), other


def receipt_ready(sample, expected_amount):
    """A visible reward with the expected contents may still be animating."""
    return token_receipt(sample, expected_amount)[0]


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
