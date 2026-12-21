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
    if getattr(frame, "shape", ()) != (720, 1280, 3):
        return False
    words = Evidence.read(rows)
    if (not words.unique((552, 18, 735, 72), {"恭喜", "恭喜!"}, .8)
            or not words.unique((494, 69, 790, 122), {"你获得了这些奖励"}, .90)
            or not words.unique((497, 625, 786, 703), {"点击任意位置跳过"}, .90)
            or len(list(words.region((0, 594, 1280, 720), 0))) != 1):
        return False
    return not (CRITICAL.search(words.all_text) or SPEND.search(spend_text(rows))
                or store_grid(rows) or is_forbidden_purchase_visual(frame)
                or re.search("是否|确认|确定|取消|领取|继续|再抽|出售|商店|立即|兑换|协议|授权|登录|"
                             "CONFIRM|CANCEL|AGREE|ACCOUNT|PRICE", words.all_text))


def reveal_symbol_wait(frame, rows, popup):
    """One weak mark in a moving pack. Authorizes no control, only a fresh observation."""
    from .screen_risk import isolated_symbols
    if (not popup or popup.reason != "unverified_spend"
            or re.search("升级|升星|解锁|激活|付费|续费|订阅", merged(rows))):
        return False
    marks = isolated_symbols(frame, rows)
    if len(marks) != 1:
        return False
    mark = marks[0]
    x, y, w, h = mark.get("box") or (0, 0, 0, 0)
    if (not 0 < confidence(mark) < .40 or not 181 <= y <= 485
            or not (9 <= w <= 42 and 9 <= h <= 40)):
        return False
    return reward_reveal(frame, [r for r in rows if r is not mark])


def _quantity_badge(frame, x):
    # 15x10 dark-ink template sampled from the unambiguous x1 blueprint.
    crop = frame[235:265, x:x+46]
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
    text = merged(rows)
    if not ("欢迎来到对决模式" in text or "恭喜" in text):
        return None
    if (getattr(frame, "shape", ()) != (720, 1280, 3) or CRITICAL.search(text)
            or store_grid(rows) or is_forbidden_purchase_visual(frame, bgr=bgr)
            or re.search("确认|确定|是否|取消|领取|继续|抽取|再抽|CONFIRM|CANCEL|AREYOUSURE", text)):
        return None
    image = frame if bgr else frame[:, :, ::-1]
    # A price/confirmation button below the card takes precedence over the art.
    mask = cv2.inRange(image[390:], (0, 190, 135), (110, 255, 255))
    if cv2.erode(mask, np.ones((17, 58), np.uint8)).any():
        return None

    def at(label, x, y, dx=40, dy=20, floor=.80):
        hits = []
        for r in rows:
            p = center(r.get("box"))
            if (p and abs(p[0]-x) <= dx and abs(p[1]-y) <= dy
                    and confidence(r) >= floor and re.fullmatch(label, compact(r.get("text")))):
                hits.append(r)
        return hits[0] if len(hits) == 1 else None

    close = modal_close_evidence(frame, bgr=bgr)
    cross = close.point
    ignored = []
    if (cross and 1140 <= cross[0] < 1220 and 100 <= cross[1] < 165
            and at("信息", 635, 130) and at("欢迎来到对决模式", 640, 215)
            and at("未取得排名", 635, 372)):
        # A checkbox requires its own risk and state checks. Never give
        # the old, close-only path ownership of the reminder version.
        if reminder_words(rows) or any(never_show_label(r.get("text")) for r in rows):
            return None
        kind = "duel_info"
    elif (not close.candidate and at("恭喜!?", 250, 52) and at("擂台币", 468, 263)
          and at("蓝币", 710, 263) and at("[0-9]+", 405, 452) and at("[0-9]+", 650, 452)):
        ignored.append(at("蓝币", 710, 263))
        kind = "rank_countup"
    elif (not close.candidate and at("恭喜!?", 630, 45) and at("你获得了这些奖励", 640, 90)
          and at("点击任意位置跳过", 640, 664)):
        for x in (640, 514):
            trade = at("交易价格:", x, 504)
            if (trade and at("史诗卡牌", x, 190) and at("图纸", x+80, 223)
                    and at("[0-9]+", x, 527) and _quantity_badge(image, x+58)):
                ignored.append(trade)
                weak = at("¥1", x+76, 248, 12, 10, 0)
                if weak and 0 < confidence(weak) < .70:
                    ignored.append(weak)
                break
        else:
            return None
        kind = "blueprint_reveal"
    else:
        return None
    remaining = spend_text([r for r in rows if all(r is not skip for skip in ignored)])
    if SPEND.search(remaining) or re.search("价格|售价|兑换|结算支付", remaining):
        return None
    return kind
