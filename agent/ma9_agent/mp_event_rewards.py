"""Rotating series result buttons and strictly scoped first promotion receipt."""
from __future__ import annotations

import cv2
import re

from .gauntlet_guard import Halt, require_clear
from .mp_event_screen import only, words_in


def settlement_button(frame, words, target):
    """Return a deduplication key only for an enabled, labelled post-race control."""
    x, y = target
    if not (972 <= x <= 1190 and 608 <= y <= 693):
        return None
    labels = list(words_in(words, (930, 600, 1264, 704), 0))
    if len(labels) != 1 or labels[0][0] not in ("继续", "错失机会", "领取", "下一步"):
        return None
    label, cx, cy = labels[0]
    if (abs(x - cx) > 5 or abs(y - cy) > 5
            or not list(words_in(words, (930, 600, 1264, 704), .89))):
        return None
    text = "".join(str(r.get("text", "")) for r in words)
    if re.search(r"购买|消耗|支付|充值|点券|补票|补油|解锁车辆|车辆升星|花费|取消|确认购买|门票|加油", text):
        raise Halt("event_settlement_risk")
    b, g, r = cv2.split(frame[y-20:y+20, x-80:x+80])
    lime = ((g > 175) & (r > 119) & (b < 90)).mean() > .7
    white = ((g > 200) & (r > 200) & (b > 195)).mean() > .67
    if label == "错失机会":
        return "skip_ad" if white and "观看广告" in text else None
    if "观看广告" in text:
        return None
    if "比赛奖励" in text or "总金币" in text:
        return "rewards" if lime and label == "继续" else None
    if "你的用时" in text and "你的排名" in text:
        return "standings" if lime and label == "继续" else None
    if white or lime:
        for title in ("赛季完赛奖励", "你获得了这些奖励", "里程碑奖励", "晋级奖励", "段位奖励", "恭喜"):
            if title in text:
                return title
    return None


def first_league_reward(sample):
    """The one central card is a free award, never a currency-labelled control."""
    rows = sample.words
    anchors = (
        ("小白", (60, 56, 180, 112)),
        ("晋级奖励", (210, 22, 408, 67)),
        ("小白联赛", (210, 70, 408, 121)),
        ("在系列赛中晋级新联赛的奖励", (201, 125, 610, 195)),
        ("蓝币", (662, 253, 728, 304)),
        ("15", (580, 407, 700, 469)),
        ("领取", (1020, 612, 1240, 693)),
    )
    for expected, area in anchors:
        if [t for t, _, _ in words_in(rows, area, .92)] != [expected]:
            return None
    artwork = []
    for r in rows:
        word = only(words_in([r], (0, 0, 1280, 720), 0))
        if not word:
            if str(r.get("text", "")).strip():
                return None
            continue
        t, x, y = word
        if t == "蓝币" and 662 <= x < 728 and 253 <= y < 304:
            artwork.append(r)
        elif not (60 <= x <= 185 and 40 <= y <= 183 and (
                t == "★" or (t.isdecimal() and r.get("confidence", 1) < .3))) and not any(
                t == label and a <= x < c and b <= y < d for label, (a, b, c, d) in anchors if label != "蓝币"):
            return None
    b, g, r = cv2.split(sample.frame[626:681, 1034:1232])
    if len(artwork) != 1 or ((g > 162) & (r > 191) & (b < 67)).mean() < .83:
        return None
    require_clear(sample, words=[w for w in rows if w is not artwork[0]])
    return only(words_in(rows, anchors[-1][1], .92))[1:]


def verify_receipt(sample):
    rows = sample.words
    if not all(any(t == expected for t, _, _ in words_in(rows, area, .9)) for expected, area in (
            ("你获得了这些奖励", (490, 59, 802, 138)), ("蓝币", (650, 201, 782, 287)),
            ("15", (576, 438, 707, 512)), ("继续", (1060, 600, 1250, 703)))):
        raise Halt("event_reward_receipt_missing")
