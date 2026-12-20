"""Rotating series result buttons and proof of a free promotion and matching receipt."""
from __future__ import annotations

from dataclasses import dataclass
import re

import cv2

from .gauntlet_guard import Halt, require_clear
from .mp_event_screen import TRIAL_TIERS
from .popup_recognition import FREE_REWARD_TITLES
from .screen_evidence import Evidence, compact, only, words_in
from .screen_risk import CRITICAL, SPEND, risk_words, store_grid


# Fixed panels in (y, x, width, height) order. The replay behind them moves.
SETTLEMENT_ANCHORS = {
    "standings": ((61, 580, 300, 29), (615, 75, 386, 70), (635, 478, 200, 35)),
    "rewards": ((62, 292, 185, 33), (107, 244, 250, 32), (205, 74, 121, 24)),
    "skip_ad": ((62, 292, 185, 33), (107, 244, 250, 32), (495, 945, 220, 45)),
    "showcase": ((32, 564, 150, 40), (80, 505, 270, 28)),
}


def reward_badge_wait(words, popup):
    """Reobserve a weak currency glyph on the XP crest. Never authorize a tap."""
    if not popup or popup.reason != "unverified_spend":
        return False
    rows = Evidence.read(words)
    crest = only(w for w in rows.region((957, 55, 1021, 122), 0)
                 if w.text in ("£", "¥", "$", "€") and 0 < w.score < .25
                 and 25 <= w.width <= 46 and 25 <= w.height <= 46)
    return bool(crest and sorted(risk_words(words)) == sorted([crest.text, "广告"])
                and not store_grid(words)
                and not re.search("确认|取消|是否|价格|售价|确定|CONFIRM|CANCEL|PRICE", rows.all_text)
                and not any(re.search(r"\d", w.text) for w in rows.region((888,45,1080,123),0))
                and rows.unique((220,25,510,115), {"比赛奖励"}, .9)
                and rows.unique((40,440,250,540), {"总金币"}, .9)
                and rows.unique((920,119,1100,162), {"名人堂每日经验上限"}, .9)
                and rows.unique((900,473,1210,576), {"观看广告"}, .9)
                and rows.unique((930,600,1264,704), {"错失机会"}, .9))


def rating_offer(words):
    """Only identifies the transition. Never supplies a target."""
    rows = Evidence.read(words)
    return (rows.unique((220, 25, 510, 115), {"比赛奖励"}, .88) is not None
            and rows.unique((830, 473, 1210, 576), {"观看广告", "免费"}, .88) is not None
            and "总金币" in rows.all_text and "评级分" in rows.all_text
            and not CRITICAL.search(rows.all_text)
            and not re.search(r"购买|支付|确认|花费|充值|点券|消耗|付款|[¥￥$€£]|BUY|PAY", rows.all_text))


def settlement_button(frame, words, target):
    """Return a deduplication key only for an enabled, labelled post-race control."""
    from .viewport import layout_of_frame
    layout = layout_of_frame(frame)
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
    if "观看广告" in text or rating_offer(words):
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
    headings = [w for w in rows.region((28, 10, 1170, 180), .80)
                if any(compact(t) in w.text.upper() for t in FREE_REWARD_TITLES)]
    if not headings or re.search(r"[¥$€£]|广告|确认|解锁|升星|升级", text):
        return None
    if "蓝币" in text and not reward_layout(words):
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
    other = [r for r in sample.words if Evidence.read([r]).words != (artwork,)]
    if len(other) != len(sample.words) - 1:
        return False
    try:
        require_clear(sample, words=other)
    except Halt:
        return False
    return True


def promotion_card(sample):
    """Match an independent badge, title, description, single card and claim button.

    No authorization to tap. The caller must check the league transition and
    compare two independent observations before claiming, then verify the receipt.
    """
    rows = Evidence.read(sample.words)
    badge = rows.unique((60, 56, 180, 112), TRIAL_TIERS, .92)
    award = _award(rows, (662, 253, 728, 304), (580, 407, 700, 469))
    if not badge or not award:
        return None
    title = rows.unique((210, 22, 408, 67), {"晋级奖励"}, .92)
    tier = rows.unique((210, 70, 408, 121), {badge.text + "联赛"}, .92)
    description = rows.unique((201, 125, 610, 195), {"在系列赛中晋级新联赛的奖励"}, .92)
    claim = rows.unique((1020, 612, 1240, 693), {"领取"}, .92)
    if not (title and tier and description and claim):
        return None
    if len(rows.words) != sum(bool(compact(r.get("text"))) for r in sample.words):
        return None
    # Stars and the emblem can produce weak alphanumeric fragments under
    # the badge. They do not supply any authorization or remove a risk veto.
    expected = [badge, title, tier, description, *award, claim]
    for word in rows.words:
        if word in expected:
            expected.remove(word)
        elif not (word.inside((60, 40, 186, 184)) and (
                re.fullmatch("★{1,5}", word.text)
                or (word.score < .5 and re.fullmatch("[a-zA-Z0-9]{1,3}", word.text)))):
            return None
    b, g, r = cv2.split(sample.frame[626:681, 1034:1232])
    if (expected or ((g > 162) & (r > 191) & (b < 67)).mean() < .83
            or not _clear_except_award(sample, award[0])):
        return None
    return PromotionReward(badge.text, int(award[1].text), claim.point)


def first_league_reward(sample):
    reward = promotion_card(sample)
    return reward.target if reward and reward.league == TRIAL_TIERS[0] else None


def receipt_ready(sample, expected_amount):
    """A visible reward with the expected contents may still be animating."""
    rows = Evidence.read(sample.words)
    award = _award(rows, (650, 201, 782, 287), (576, 438, 707, 512))
    if (not award or (expected_amount is not None and int(award[1].text) != expected_amount)
            or not rows.unique((490, 59, 802, 138), {"你获得了这些奖励"}, .9)
            or not _clear_except_award(sample, award[0])):
        raise Halt("event_reward_receipt_missing")
    onward = rows.unique((1060, 600, 1250, 703), {"继续"}, .9)
    opening = rows.unique((480, 612, 820, 704), {"点击任意位置跳过"}, .9)
    if bool(onward) == bool(opening) or any(
            word != onward for word in rows.region((930, 600, 1264, 704), 0)):
        raise Halt("event_reward_receipt_missing")
    return bool(onward)


def verify_receipt(sample, expected_amount=None):
    if not receipt_ready(sample, expected_amount):
        raise Halt("event_reward_receipt_missing")


def reward_layout(words):
    """Link currency labels to quantities on the cards, far from the controls.

    The card row can scroll and be clipped. Identify columns by their own
    label/quantity alignment, independent of item type, tier or award value.
    """
    rows = Evidence.read(words)
    columns = []
    for token in rows.region((40, 197, 1248, 310), .88):
        if token.text not in ("蓝币", "金币", "联会币", "红币"):
            continue
        amount = only(w for w in rows.region((token.x-110, 412, token.x-32, 509), 0)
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
