"""Opt-in daily-event refill. No duel tickets, fuel, passes or advertisements."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

import cv2

from .daily_event_screen import compact, fraction, match, region, text_in
from .mp_stats import parse_top_bar_currencies
from .screen_risk import CRITICAL, SPEND, spend_text


@dataclass(frozen=True)
class Quote:
    tickets: int
    price: int
    blue: int
    coins: int


def parse_quote(frame, rows, prices, directory):
    """Read the left All Tickets tile. Both price reads must match the exact tariff."""
    if not (match(frame, directory, "refill_title", (468, 141, 727, 220), .98)
            and match(frame, directory, "refill_all", (119, 419, 398, 472), .975)
            and match(frame, directory, "refill_blue", (189, 468, 263, 537), .98)):
        return None
    labels = (
        ((422, 142, 809, 219), "补充票券"), ((400, 219, 624, 293), "补充等待时间"),
        ((455, 360, 873, 426), "你想立即补满吗?"), ((90, 420, 436, 460), "所有票券"),
        ((453, 420, 821, 460), "每日免费补充"), ((467, 462, 818, 546), "购买传奇通行证"),
        ((861, 420, 1193, 460), "1张票券"), ((978, 462, 1194, 545), "观看广告"),
    )
    if any(text_in(rows, area, .85) != label for area, label in labels):
        return None
    # The two adjacent alternatives must be present and remain outside our tap.
    # Only their exact captions at those positions are expected risk words.
    def adjacent(r):
        x, y, w, h = r["box"]
        value = compact(r["text"])
        return (460 < y+h/2 < 545 and (
            (467 <= x+w/2 < 818 and value in ("购买", "传奇通行证", "购买传奇通行证")) or
            (866 <= x+w/2 < 1194 and value == "观看广告")))
    danger = spend_text([r for r in rows if not adjacent(r)])
    if CRITICAL.search(danger) or SPEND.search(danger) or re.search("确定|确认|取消|是否|油箱|升级|不足", danger):
        return None
    if frame[:55].mean() >= 58:
        return None
    b, g, r = cv2.split(frame[467:537, 103:424])
    if ((g > 215) & (r > 138) & (b < 100)).mean() < .86:
        return None
    amount = fraction(rows, (500, 294, 797, 361), 10, .92)
    if not amount or amount[0] >= 10:
        return None
    expected = (10-amount[0])*5
    values = region(rows, (94, 461, 433, 544), 0)
    # The already template-verified token can also be a separate OCR "Á".
    # Disregard only a stand-alone symbol inside its exact bounding box.
    values = [(y, x, t) for y, x, t in values
              if not (215 <= x <= 240 and 481 <= y <= 522 and t in ("▲", "△", "A", "Á"))]
    if len(values) != 1 or not re.fullmatch(r"[▲△AÁ]?" + str(expected), values[0][2]):
        return None
    if len(prices) != 1 or text_in(prices, (250, 460, 350, 540), .96) != str(expected):
        return None
    # The modal dims the wallet. Require the usual blue currency icon as well
    # as the two numbers, after reversing that fixed dimming on the top bar.
    balances = parse_top_bar_currencies(rows, frame=cv2.convertScaleAbs(frame, alpha=3.75))
    blue, coins = balances["blue_tokens"], balances["coins"]
    if blue is None or coins is None or blue < expected:
        return None
    timer = text_in(rows, (628, 221, 889, 291), .9)
    m = re.fullmatch(r"(?:(\d{1,2})分)?(\d{1,2})秒", timer)
    if not m or int(m[2]) >= 60 or int(m[1] or 0)*60+int(m[2]) < 12:
        return None
    return Quote(amount[0], expected, blue, coins)


def full_notice(frame, rows, directory, quote):
    """Only the non-interactive receipt, never the offer or a confirmation."""
    if (frame[:55].mean() >= 58
            or text_in(rows, (422, 142, 809, 219), .85) != "补充票券"
            or fraction(rows, (608, 227, 837, 321), 10, .92) != (10, 10)
            or text_in(rows, (403, 377, 852, 480), .83) != "太棒了!你的票券已满。比赛等你来战。开始比赛吧!"
            or not match(frame, directory, "refill_title", (468, 141, 727, 220), .98)
            or not match(frame, directory, "tickets_full", (529, 227, 817, 322), .975)):
        return None
    danger = spend_text(rows)
    if CRITICAL.search(danger) or SPEND.search(danger) or re.search("确认|确定|取消|不足|是否", danger):
        return None
    wallet = parse_top_bar_currencies(rows, frame=cv2.convertScaleAbs(frame, alpha=3.75))
    if (wallet["blue_tokens"], wallet["coins"]) != (quote.blue-quote.price, quote.coins):
        return None
    return match(frame, directory, "refill_close", (1106, 140, 1207, 223), .98)


def allows(before, quote):
    return (quote is not None and before.price in (1, 2) and
            0 <= before.tickets == quote.tickets < before.price and
            before.balance == (quote.blue, quote.coins) and
            quote.price == (10-quote.tickets)*5 <= 50 and quote.blue >= quote.price)


def write_once(path, data):
    with path.open("x", encoding="utf-8") as f:
        json.dump(dict(time=datetime.now(timezone.utc).isoformat(), **data), f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())


class Refill:
    """One purchase per opt-in invocation under the existing exclusive runner lock."""
    def __init__(self, root, enabled):
        self.folder = Path(root)/"config/daily-event-tickets"
        self.enabled = enabled is True
        self.spent = False

    def pending(self):
        for path in self.folder.glob("*.json"):
            try:
                receipt = json.loads(path.with_suffix(".verified").read_bytes())
                original = json.loads(path.read_bytes())
                if (receipt["tickets"] == 10 and original["blue"]-receipt["blue"] == original["price"]
                        and receipt["coins"] == original["coins"]):
                    continue
            except (ValueError, OSError, KeyError, TypeError):
                pass
            yield path

    def check(self):
        if not self.enabled or self.spent:
            raise RuntimeError("未授权活动票补满或已用尽本轮额度")
        for path in self.pending():
            raise RuntimeError(f"上次活动票扣款待核对，未重复购买 {path.name}")

    def reserve(self, before, quote):
        self.check()
        if not allows(before, quote):
            raise RuntimeError("活动票券报价与赛事或余额不符")
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder/f"refill-{time.time_ns()}.json"
        write_once(path, dict(event=before.title, hub=asdict(before), **asdict(quote)))
        self.spent = True
        return path

    def resume(self, path, before):
        """Restore only the spent state. This path cannot authorize a purchase."""
        if self.spent or list(self.pending()) != [path] or path.with_suffix(".verified").exists():
            raise RuntimeError("无法唯一确认待核对的活动票扣款")
        data = json.loads(path.read_bytes())
        quote = Quote(*(data[k] for k in ("tickets", "price", "blue", "coins")))
        if data["event"] != before.title or not allows(before, quote):
            raise RuntimeError("待核对的活动票扣款与当前赛事不符")
        self.spent = True
        return quote

    def confirm(self, path, before, after, quote):
        if (not self.spent or not allows(before, quote) or after.tickets != 10
                or after.balance != (quote.blue-quote.price, quote.coins)
                or (before.title, before.price, before.goals) != (after.title, after.price, after.goals)):
            raise RuntimeError("活动票补满结果与预期不符，暂停并保留账本")
        write_once(path.with_suffix(".verified"), dict(blue=after.balance[0], coins=after.balance[1], tickets=10))
