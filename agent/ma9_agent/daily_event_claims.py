"""Free rewards from ended daily rankings only. No entry, racing or refills."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re

import cv2

from . import daily_event_screen as screen
from .daily_loot import require
from .mp_event_screen import _back_arrow
from .screen_risk import CRITICAL, SPEND, spend_text


@dataclass(frozen=True)
class Award:
    title: str
    place: str
    time: str
    tokens: int
    coins: int
    balance: tuple[int, int]
    tickets: int


def title(rows, gallery):
    rect = (52, 186, 811, 279) if gallery else (37, 106, 563, 169)
    raw = screen.text_in(rows, rect, .73).upper()
    return raw if 3 <= len(raw) <= 63 else None


def claim_tiles(frame, rows):
    """Body taps only, unless the tile itself is selected and yellow."""
    tiles = []
    for word in rows:
        if screen.compact(word["text"]) != "领取" or word.get("confidence", 0) < .89:
            continue
        x, y, w, h = word["box"]
        x, y = x+w//2, y+h//2
        if not (95 <= x <= 1185 and 662 <= y <= 686 and 26 <= w <= 68 and 12 <= h <= 31):
            continue
        b, g, r = cv2.split(frame[y-8:y+8, x-74:x-28])
        if ((r > 230) & (g > 183) & (b < 137)).mean() < .80:
            continue
        if any(abs(t-x) < 96 for t in screen.timed_centers(frame)):
            continue
        b, g, r = cv2.split(frame[701:706, x-77:x+77])
        selected = bool(((r > 145) & (g > 200) & (b < 91)).mean() > .91)
        if selected and (y > 675 or screen.region(rows, (56, 115, 308, 173), .83)):
            continue
        tiles.append((selected, x, y if selected else 572))
    return sorted(tiles, reverse=True)


def risk(frame, rows):
    from .daily_events import guard_reason
    danger = spend_text(rows)
    return (CRITICAL.search(danger) or SPEND.search(danger)
            or re.search("确定|确认|取消|是否|放弃|点券|续费|解锁|广告|补充票券", danger)
            or guard_reason(frame, rows))


def rank_labels(rows):
    # The token column is before the coins in special events and after them
    # in class cups. Permit only amount + caption in the same column.
    filtered = []
    for row in rows:
        x, y, w, h = row["box"]
        if (screen.compact(row["text"]) == "蓝币" and 18 <= w <= 65 and 10 <= h <= 38
                and 254 < y+h/2 < 612 and min(abs(x-683), abs(x-1013)) < 14):
            price = screen.text_in(rows, (x-9, y-29, x+123, y+5), .80)
            if re.fullmatch(r"\d{1,4}枚", price):
                continue
        filtered.append(row)
    return filtered


def ranking(frame, rows, directory, *, claimed=False):
    from .daily_events import read_balances
    name = title(rows, False)
    if (not name or not _back_arrow(frame)
            or not screen.match(frame, directory, "ranking", (988, 163, 1199, 241), .945)
            or screen.text_in(rows, (954, 164, 1226, 233)) != "排名奖励"
            or screen.text_in(rows, (58, 625, 321, 711)) != "排行榜"
            or {text for _, _, text in screen.region(rows, (327, 620, 815, 659))} != {"名次", "时间", "顶尖排名"}
            or screen.ticket_cost(frame, directory) or risk(frame, rank_labels(rows))):
        return None
    action = screen.text_in(rows, (945, 614, 1245, 709), .65)
    if claimed:
        if action or screen.match(frame, directory, "rank_claim", (963, 619, 1227, 701), .8):
            return None
    elif action != "领取" or not screen.match(frame, directory, "rank_claim", (963, 619, 1227, 701), .978):
        return None
    rank = screen.text_in(rows, (332, 654, 427, 711), .85)
    timer = screen.text_in(rows, (428, 655, 617, 703), .84).replace("：", ":")
    if (not re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){0,2}", rank)
            or not re.fullmatch(r"\d\d:[0-5]\d[.:]\d{3}", timer)):
        return None
    # Read the highlighted band, not the largest prize on the page.
    b, g, r = cv2.split(frame[242:620, 88:210])
    mask = ((g > 145) & (b < 67) & (r > 92)) if claimed else ((r > 213) & (g < 54) & (b < 128))
    bar = (mask.mean(axis=1) > .44).astype("uint8")[:, None]
    bar = cv2.morphologyEx(bar, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (1, 19)))
    bands = cv2.connectedComponentsWithStats(bar)[2][1:]
    centers = [242 + int(y) + int(h)//2 for _, y, _, h, _ in bands if 93 <= h <= 163]
    if len(centers) != 1:
        return None
    cy, values = centers[0], {}
    for x in (676, 1007):
        label = screen.text_in(rows, (x, cy+3, x+155, cy+32), .83)
        amount = screen.text_in(rows, (x, cy-27, x+179, cy+2), .83)
        if label == "蓝币" and re.fullmatch(r"[1-9]\d{0,3}枚", amount):
            values[label] = int(amount[:-1])
        elif label == "金币" and re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3}){1,2}", amount):
            values[label] = int(amount.replace(",", ""))
        elif x == 1007 and not label and not amount and "蓝币" in values:
            # Some rankings pay only tokens. Require a genuinely empty slot,
            # not a failed recognition of a printed coin amount.
            slot = frame[cy-46:cy+46, 919:1195]
            grey = cv2.cvtColor(slot, cv2.COLOR_BGR2GRAY)
            if (not screen.region(rows, (915, cy-57, 1200, cy+57), .24)
                    and cv2.minMaxLoc(grey)[1]-cv2.minMaxLoc(grey)[0] < 37):
                values["金币"] = 0
    wallet = read_balances(frame, rows)
    tickets = screen.tickets(frame, rows, directory)
    if not wallet or tickets is None or set(values) != {"蓝币", "金币"}:
        return None
    return Award(name, rank, timer, values["蓝币"], values["金币"], wallet, tickets)


def prize(session, award):
    frame, rows = session.frame, session.rows
    if ("你获得了这些奖励" not in session.text or "恭喜" not in session.text
            or not session.match("prize", (470, 0, 820, 135), .91)
            or not session.match("prize_next", (1020, 610, 1270, 714), .93)):
        return None
    button = session.button("继续", (1020, 610, 1270, 714))
    if not button:
        return None
    layouts = ((258, 660), (660, 258)) if award.coins else ((258, None), (660, None), (640, None))
    for tx, cx in layouts:
        if cx is not None:
            if (screen.text_in(rows, (cx+24, 225, cx+123, 263)) != "金币"
                    or screen.text_in(rows, (cx-91, 439, cx+91, 504), .83) != f"{award.coins:,}"):
                continue
        elif "金币" in session.text:
            continue
        if (screen.text_in(rows, (tx+24, 225, tx+123, 263)) != "蓝币"
                or screen.text_in(rows, (tx-91, 439, tx+91, 504), .83) != str(award.tokens)
                or not screen.match(frame, session.directory, "award_token", (tx-110, 251, tx+110, 442), .94)):
            continue
        clean = [r for r in rows if not (r["text"].strip() == "蓝币" and
                                        screen.region([r], (tx+24, 225, tx+123, 263)))]
        if not risk(frame, clean):
            return button
    return None


def verify(before, after):
    if not after or (before.title, before.place, before.time, before.tokens, before.coins) != (
            after.title, after.place, after.time, after.tokens, after.coins):
        return False
    return (after.balance == (before.balance[0]+before.tokens, before.balance[1]+before.coins)
            and before.tickets <= after.tickets <= before.tickets+1)


def evidence(session):
    if getattr(session.args, "evidence", False):
        session.save()


def stable_rank(session, claimed=False):
    previous = None
    for attempt in range(16):
        if attempt:
            session.read(.44)
        award = ranking(session.frame, session.rows, session.directory, claimed=claimed)
        if award and award == previous:
            evidence(session)
            return award
        previous = award
    raise RuntimeError("旧排名奖励、名次、票数或余额未连续确认，保留现场")


def claim_one(session, before):
    require(session.args.mode == "claim" and not session.racing and not session.refill.enabled,
            "只有旧奖励任务可领取，不能同时开赛或补票")
    require(ranking(session.frame, session.rows, session.directory) == before, "旧排名奖励发生变化")
    session.record("claim_before", **asdict(before))
    session.tap(1092, 663, "领取已结束排名奖励 " + before.title)
    last = None
    for _ in range(90):
        session.read(.63)
        if CRITICAL.search(spend_text(session.rows)):
            raise RuntimeError("旧奖励遇到账号或连接提示，未继续")
        pos = prize(session, before)
        if pos and pos == last:
            evidence(session)
            session.tap(*pos, "核实旧排名奖品后继续")
            session.read(2.2)
            break
        last = pos
    else:
        raise RuntimeError("未确认旧排名奖励明细，未再次领取")
    after = stable_rank(session, claimed=True)
    require(verify(before, after), "旧排名奖励与到账不一致，未继续")
    session.record("claim_after", **asdict(after))
    session.note(f"{before.title} 旧排名奖励到账 · 蓝币 +{before.tokens} · 金币 +{before.coins}")
    return after


def back(session, award):
    from .daily_events import read_balances
    require(ranking(session.frame, session.rows, session.directory, claimed=True) == award,
            "旧奖励返回前页面变化")
    session.tap(40, 28, "离开已领取的旧排名")
    for step in range(10):
        session.read(2.35 if not step else .42)
        if session.gallery() and read_balances(session.frame, session.rows) == award.balance:
            session.leave_promo()
            session.safe()
            return
    raise RuntimeError("领取后未能返回同一余额的每日赛事列表")


def next_tile(session):
    """Never interpret an expired grey 进入, a live timer or a gift shop as 领取."""
    from .daily_events import read_balances
    previous = None
    for step in range(10):
        if step:
            session.read(.33)
        require(session.gallery(), "旧奖励查找时已离开每日赛事")
        if "限时充值奖励" in session.text:
            session.leave_promo()
        session.safe()
        balance = read_balances(session.frame, session.rows)
        if not balance:
            previous = None
            continue
        tiles = claim_tiles(session.frame, session.rows)
        if not tiles:
            if previous == (None, balance):
                return None
            previous = None, balance
            continue
        selected, x, y = tiles[0]
        name = title(session.rows, True) if selected else ""
        if (not selected or name) and previous and previous[0] is not None:
            sel, px, py, old_name, old_balance = previous
            if sel == selected and abs(x-px) < 5 and abs(y-py) < 5 and name == old_name and balance == old_balance:
                evidence(session)
                return selected, x, y, name, balance
        previous = selected, x, y, name, balance
    raise RuntimeError("待领取卡片未稳定，未点击")


def collect(session):
    require(session.args.mode == "claim" and not session.racing and not session.refill.enabled,
            "未选择旧奖励任务")
    session.label = "每日旧奖励"
    paid = set()
    if ranking(session.frame, session.rows, session.directory, claimed=True):
        back(session, stable_rank(session, claimed=True))
    elif (session.button("领取", (945, 614, 1245, 709))
          and all(label in session.text for label in ("排名奖励", "排行榜", "顶尖排名"))):
        award = claim_one(session, stable_rank(session))
        paid.add((award.title, award.place, award.time))
        back(session, award)
    else:
        session.home_to_gallery()
    previous, direction, stable = None, 1, 0
    inspected = None
    for _ in range(45):
        session.check()
        tile = next_tile(session)
        if tile:
            selected, x, y, name, balance = tile
            previous, stable = None, 0
            if not selected:
                require(inspected is None or abs(inspected-x) >= 5, "旧奖励卡片未选中")
                inspected = x
                session.tap(x, y, "查看带领取标记的已结束活动")
                session.read(1.6)
                continue
            inspected = None
            session.tap(x, y, "进入已结束活动的排名奖励")
            session.read(2.25)
            before = stable_rank(session)
            identity = before.title, before.place, before.time
            require(before.title == name and before.balance == balance and identity not in paid,
                    "旧奖励活动、余额或领取记录不一致")
            award = claim_one(session, before)
            paid.add(identity)
            back(session, award)
            continue
        inspected = None
        current = session.frame[523:614, 91:1189].copy()
        if previous is not None and cv2.absdiff(previous, current).mean() < 3:
            stable += 1
            if stable >= 2:
                if direction < 0:
                    session.note(f"已检查活动列表，核实领取 {len(paid)} 份旧排名奖励")
                    return True
                direction, stable = -1, 0
        else:
            stable = 0
        previous = current
        start, end = ((247, 572), (948, 572)) if direction > 0 else ((948, 572), (247, 572))
        session.swipe(start, end, 623)
    raise RuntimeError("旧奖励列表检查达到上限，请核对剩余卡片")
