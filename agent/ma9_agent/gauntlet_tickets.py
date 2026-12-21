"""Guarded single-ticket purchases and legacy acceptance-only quotes."""
import re

from .currency_guard import has_blue_token_pixels
from .gauntlet_controls import center, credible, inside, nearby, race_button_lit
from .gauntlet_guard import compact, Halt, merged, require_clear
from .screen_risk import CRITICAL
from .gauntlet_budget import active


def ticket_quote(sample, capacity):
    if "补充对决券" in merged(sample.words) and "购买1张票券" in merged(sample.words):
        raise Halt("ticket_single_only_multiple_currencies")
    # Reject extra items, extra numbers, alternate currencies and ambiguous controls.
    if CRITICAL.search(merged(sample.words)) or re.search(
            r"充值|礼包|补油|升级|解锁|人民币|[¥￥$€£]|元|赠送|广告|额外|折扣", merged(sample.words)):
        raise Halt("ticket_conflict")
    rows = []
    for row in sample.words:
        point = center(row)
        if not point:
            raise Halt("ticket_unknown_control")
        if point[1] <= 64:
            continue
        if not credible(row):
            raise Halt("ticket_weak_text")
        rows.append((compact(row["text"]), point))
    buttons = [p for t, p in rows if t == "确认购买"]
    prices = [(m[1], p) for t, p in rows if (m := re.fullmatch(r"([1-9]\d{0,4})蓝币", t))]
    if (len(prices) != 1 or len(buttons) != 1 or len(rows) != 5
            or {t for t, _ in rows} != {"购买擂台挑战票", f"数量{capacity}", "取消",
                                       "确认购买", prices[0][0] + "蓝币"}):
        raise Halt("ticket_quote_unverified")
    x, y = prices[0][1]
    if (not inside(buttons[0], (640, 400, 570, 270))
            or not race_button_lit(sample.frame, buttons[0], start=True)
            or not has_blue_token_pixels(sample.frame, (x-125, y-26, 110, 52))[0]):
        raise Halt("ticket_currency_or_button_unverified")
    return int(prices[0][0]), buttons[0]


def counter_point(sample, screen, current, capacity):
    """Require the orange ticket and fraction together, away from shop balances."""
    if screen == "ranked_lobby":
        x, y, area = 806, 119, (832, 102, 79, 36)
    elif screen == "challenge_opponents":
        area = (478, 134, 154, 37)
        hits = [center(row) for row in sample.words if inside(center(row), area)]
        if len(hits) != 1:
            raise Halt("ticket_counter_unverified")
        x, y = hits[0][0] - 68, 151
    else:
        raise Halt("ticket_page_unverified")
    b, g, r = sample.frame[y-16:y+16, x-16:x+16].transpose(2,0,1)
    orange = ((b < 60) & (g > 80) & (g < 190) & (r > 200)).sum()
    rows = [row for row in sample.words if inside(center(row), area)]
    if (not 290 <= orange <= 480 or len(rows) != 1 or not credible(rows[0])
            or compact(rows[0]["text"]) != f"{current}/{capacity}"):
        raise Halt("ticket_counter_unverified")
    return center(rows[0])


def fill_once(io, sample, obs, classify):
    capacity = obs.tickets_max
    if (not active() or obs.screen.value not in ("ranked_lobby", "challenge_opponents")
            or obs.tickets_cur != 0 or type(capacity) is not int or capacity <= 0
            or sample.coins is None or sample.blue is None):
        raise Halt("ticket_baseline_unverified")

    def entry(current):
        require_clear(current)
        page = classify(current)
        point = counter_point(current, page.screen.value, 0, capacity)
        if (page.screen != obs.screen or page.tickets_cur != 0
                or page.tickets_max != capacity or current.blue != sample.blue or current.coins != sample.coins):
            raise Halt("ticket_counter_unverified")
        return point

    point = entry(sample)
    io.wait(.25)
    fresh = entry(io.read("ticket_counter"))
    if not nearby(point, fresh):
        raise Halt("ticket_counter_changed")
    io.tap(fresh, "ticket_open_failed")
    io.wait(1)
    previous = None
    for _ in range(2):
        modal = io.read("ticket_offer")
        if modal.blue != sample.blue or modal.coins != sample.coins:
            raise Halt("ticket_balance_changed")
        price, button = ticket_quote(modal, capacity)
        if previous and (previous[0] != price or not nearby(previous[1], button)):
            raise Halt("ticket_offer_changed")
        previous = price, button
        io.wait(.2)
    io.evidence("ticket_quote", str(price))
    reservation = io.budget.reserve("ticket", price, sample, capacity)
    io.tap(button, "ticket_confirm_failed")
    io.wait(1.2)
    for _ in range(2):
        current = io.read("ticket_receipt", expected_blue=sample.blue - price)
        require_clear(current)
        page = classify(current)
        counter_point(current, page.screen.value, capacity, capacity)
        if (page.screen != obs.screen or page.tickets_cur != capacity or page.tickets_max != capacity
                or current.coins != sample.coins or current.blue != sample.blue - price):
            raise Halt("ticket_debit_unverified")
        io.wait(.2)
    io.budget.verify(reservation, current)
    io.evidence("ticket_verified", str(price))
    return current


# Binary silhouettes of the CN A40 and diamond-8 labels at 1280x720.
_BLUE40 = "eJzF0DFuAyEQBdA/oqAzF4iWi6y0V3KZIvIiuXCXM3GCnGGkFG5RKgrEtwZWiU/gTAP8hwQzwCvKpafD5Wkfi2mWZgvz0N0ydgBeg2WRlnQpH4CnJYsuTgHaLfmSvACx7RVYdRWF55UZ7tMZsG4dOA+IFBb4k4HwJzKhTOhnFiwH3D0heUBodVesA8DbtcOlCRWb4n3CDmnwmI8XxIwaB1z20hDYDdydIYH8NtjIavBmQDIBJ1Hrg6NbjT5DSMKA7Q+C3T3AvoBA6u9Ax0iOmrP6n3oAMuSGJQ=="
_POINTS8 = "eJy9kLENwjAQRV/kwh03gjfBK1GmwlBRslJQCkpWsMQCpnMR+dA5EQUD5Mr/9d+/O9hhpABDA6cTEAukBnidkKuZ2qCIeVo4cDJPIXsg3eoqSYlTl4Y2NMSkMEvuQVfHhH9kiDIXopV9WsSpSfdn4XwEt4yKUCC8LWgsdW3D17TiSa+t0f2WCJrXILpADX37C97w/SBrhMWAlz1++jdf/SpLOQ=="


_TIERS = (
    (40, _BLUE40, _POINTS8),
    (50, "eJzF0LFtRCEMBuAfUVCyQHSs8QokVsoA0UH0iqzFKHTXWqkoEH9k3110EySuwJ8FtoG/CN9eLteXcxLAUdzSInagsFUBwK2JGTWXKEDZTj6AQHb4josfALUqw/ULkFadCtkNBJ7syPAKnGU/IdFRkKeC43di8xSD/U5B4R1ugfBjKsQ160AOpz31dW4Ah8FEGYA3qLAJDIIg9Sdcqyz4ZuBvjA3HHQqp7R5vCiQbcvgcOgcp+nkKHY6kZhzXA8AR2XRyAn5ZC5Ecvwu1lTzCdvVP8QNDYIib", "eJzFkbsNwzAMBU9woVIbhIsY8SoZJIA8mjuXWcFAFqA7FYYYKIFlBUhqs3nF8fNIwvlxQ6aiERC8jUU38IptQGcLGOJLVjQQdUsPBEu4B71bwFmcQLvpAgzPDOED/CZaQRytgrDOqYJ8HcYK5vUAKcpvkPumom0Vmxlfw1tXzuywG0wLuLh9QdTpfd88ICX3fRIUS/utPF0++3f/4gWzIlwU"),  # diamond 10
    (60, "eJzF0LFtwzAQheGfYMFSCwTmGimEaKWULgyLgYqsxSCLsHNLpGJB6BmnSIYnSK4i7zsQvAd/UT49Xa5P51iBqbpuQ8owiNl6WsGpDtaLqvCGqxcIUsZnTr6AbOoVl08Q+9wIidEVghZlzngDtWk9IMqp7uD0E5WC8gbruyqzfuEWRFAzGHqbC5dh2Z76XOypcYPGVDj7b4MZ1w8IlZgPuM71Af6mIR0wSQ2fxhcDSYnRfxXbQ6r40mLIOEnW+VDfAYsk2eaC0O0LDFJ5BLpFsteW1T/VHbFBiUY=", "eJzNkMENwjAMRV/UQ45ZAOFFKliFQZCa0XrrkRUqsUC49YBq9A0RI4AvdvR+7G/D7+OCzcoTYGRXbU/IDd+AwVdwLFeJHKyldQSKb6Qbh2GG5NMMLc0C5/sO5Q3y0xo0EJiqCyBQHssW4Arsp3MVKBXK8giQGrBNFuDEF2TZ3cf4keSwt5KozwhRHy5Rd2Wqk3vYXfUo3gSOcQ0t2EFsXjBp4yS05Epxq/wB/xgvq8lVpg=="),  # diamond 12
)


def _label_matches(frame, x, width, encoded):
    import base64
    import cv2
    import numpy as np
    import zlib
    packed = np.frombuffer(zlib.decompress(base64.b64decode(encoded)), dtype=np.uint8)
    reference = np.unpackbits(packed).reshape(48, width)
    binary = (frame[484:548,x-10:x+width+10].max(2)<120).astype(np.uint8)
    return cv2.matchTemplate(binary, reference, cv2.TM_CCOEFF_NORMED).max() >= .87


_LAST_OFFER = (90, 20)  # Blue tokens on the left, points on the right.


def later_price(sample, *, final_io=None):
    """Cross-check independent button labels and both icon shapes on later offers."""
    import base64
    import cv2
    import numpy as np
    import zlib

    def read(x, encoded, offset, width, prefix):
        region = sample.frame[488:544, x:x+220]
        mask = (region.max(2) < 120).astype(np.uint8)
        ref = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(encoded)),
                                        dtype=np.uint8)).reshape(48, 100)
        icon = ref[:, offset:offset+width]
        match = cv2.matchTemplate(mask, icon, cv2.TM_CCOEFF_NORMED)
        _, score, _, (u, _) = cv2.minMaxLoc(match)
        labels = [r for r in sample.words if inside(center(r),(x-30,475,280,76))
                  and compact(r["text"])]
        if score < .94 or not 62 <= u <= 82 or len(labels)!=1:
            raise Halt("daily_price_unverified")
        number = re.fullmatch(prefix + r"([1-9][0-9]{1,2})", compact(labels[0]["text"]))
        if not number:
            raise Halt("daily_price_unverified")
        # Require one connected glyph per digit, with no stray product symbols.
        stats = cv2.connectedComponentsWithStats(mask)[2][1:]
        glyphs = sorted((int(a),int(w),int(h)) for a,_,w,h,n in stats if n>50)
        if (len(glyphs)!=1+len(number[1]) or abs(glyphs[0][0]-u)>6
                or any(not 23<=h<=29 or not 7<=w<=21 for a,w,h in glyphs[1:])):
            raise Halt("daily_label_geometry")
        if final_io is None:
            if labels[0].get("confidence",0) < .84:
                raise Halt("daily_price_unverified")
        else:
            # A merged A icon reads as a weak triangle. Require both whole
            # labels plus two independent high-confidence digit-only reads.
            expected, left, right = ((_LAST_OFFER[0], 438, 495) if x == 320
                                     else (_LAST_OFFER[1], 825, 883))
            merged_icon = x == 320 and compact(labels[0]["text"]) == "▲" + str(expected)
            if (number[1] != str(expected) or score < .97
                    or not (.75 if merged_icon else .84) <= labels[0].get("confidence", 0) <= 1
                    or any(not left <= x+a < x+a+w <= right for a,w,h in glyphs[1:])):
                raise Halt("daily_price_conflict")
            for factor in (3, 4):
                final_io.check()
                zoom = cv2.resize(sample.frame[484:547, left:right], None, fx=factor, fy=factor,
                                  interpolation=cv2.INTER_CUBIC)
                rows = final_io.ocr_fn(final_io.context, zoom, (0, 0, zoom.shape[1], zoom.shape[0]))
                final_io.check()
                if (len(rows) != 1 or not .97 <= rows[0].get("confidence", 0) <= 1
                        or compact(rows[0]["text"]) != number[1]):
                    raise Halt("daily_price_unverified")
        return int(number[1])

    left = read(320, _TIERS[1][1], 4, 40, "[A▲]?")
    right = read(720, _TIERS[1][2], 9, 31, "[◇◆]?")
    if final_io is not None:
        if (left, right) != _LAST_OFFER:
            raise Halt("daily_price_conflict")
        return left
    if left != 5*right or not 50 <= left <= 100:
        raise Halt("daily_price_conflict")
    return left


def daily_quote(sample, count, baseline, *, io=None):
    from .mp_stats import parse_top_bar_currencies
    text = merged(sample.words)
    if (CRITICAL.search(text) or re.search(r"充值|额外|礼包|补油|升级|解锁|人民币|[¥￥$€£]|赠送|广告|折扣|确认|取消", text)
            or not 0 <= count < 5):
        raise Halt("daily_ticket_conflict")
    balance = parse_top_bar_currencies([r for r in sample.words if credible(r)])
    if (balance["blue_tokens"] != baseline.blue or balance["coins"] != baseline.coins
            or sample.blue not in (None, baseline.blue) or sample.coins != baseline.coins):
        raise Halt("daily_quote_balance")
    def one(area, pattern):
        hits = [r for r in sample.words if inside(center(r), area) and compact(r["text"])]
        if len(hits)!=1 or not credible(hits[0]) or not re.fullmatch(pattern, compact(hits[0]["text"])):
            raise Halt("daily_ticket_quote_unverified")
    one((495,145,280,80), "补充对决券")
    one((555,320,175,75), "0/5")
    one((440,390,400,85), "要立刻购买1张票券吗[?]?")
    one((500,552,280,64), f"还可购买:?{5-count}张")
    # Require both icons, the exact prices and the layout. Never return a
    # coordinate on the points side. OCR may merge the A icon with 40.
    labels = [compact(r["text"]) for r in sample.words
              if inside(center(r),(285,475,320,76)) and compact(r["text"])]
    if count >= len(_TIERS):
        if count == 4 and io is None:
            raise Halt("daily_price_unverified")
        later_price(sample, final_io=io if count == 4 else None)
        if not all(race_button_lit(sample.frame,p,start=False) for p in ((360,515),(920,515))):
            raise Halt("daily_price_unverified")
        return (360,515)
    amount, blue_mask, points_mask = _TIERS[count]
    price = str(amount)
    if (labels not in ([price],["△"+price],["▲"+price],["A"+price],["A",price],["▲",price])
            or not _label_matches(sample.frame,394,100,blue_mask)
            or not _label_matches(sample.frame,798 if count==0 else 786,76 if count==0 else 100,points_mask)
            or not race_button_lit(sample.frame,(360,515),start=False)
            or not race_button_lit(sample.frame,(920,515),start=False)):
        raise Halt("daily_ticket_not_left_blue")
    return (360,515)


def ticket_progress(sample):
    """Only a single explicit live progress counter can support opening a quote."""
    from .gauntlet_progress import live_progress
    progress = live_progress(sample.words, frame=sample.frame)
    if not progress or progress[0] >= 22:
        raise Halt("daily_progress_unverified")
    return progress[0]


def daily_plus(sample, count, classify):
    page = classify(sample)
    if (page.screen.value != "ranked_lobby" or page.tickets_cur != count or page.tickets_max != 5
            or sample.blue is None or sample.coins is None):
        raise Halt("daily_ticket_lobby_unverified")
    require_clear(sample)
    rows = [r for r in sample.words if inside(center(r),(830,99,90,40)) and compact(r["text"])]
    if len(rows)!=1 or not credible(rows[0]) or compact(rows[0]["text"]) not in (f"{count}/5+",f"{count}/5"):
        raise Halt("daily_counter_ambiguous")
    b,g,r=sample.frame[103:135,790:822].transpose(2,0,1)
    plus=sample.frame[108:133,892:917]
    if not (290 <= ((b<60)&(g>80)&(g<190)&(r>200)).sum() <= 490
            and ((plus[:,:,0]<100)&(plus[:,:,1]>185)&(plus[:,:,2]>120)).sum() >= 35):
        raise Halt("daily_plus_missing")
    return (904,120)


def fill_daily(io, sample, classify):
    return _buy_single(io, sample, classify, ticket_progress)


def fill_defense_ticket(io, sample, classify, *, day, expected_count):
    """One explicit ranked-defense refill. Never called by the daily loop."""
    from .gauntlet_budget import game_day
    from .gauntlet_progress import completion, live_progress

    def check_day():
        if (day != game_day() or type(expected_count) is not int
                or not 0 <= expected_count < 5 or io.budget.daily_count() != expected_count):
            raise Halt("daily_ticket_limit_or_balance")

    def finished(current):
        check_day()
        progress = live_progress(current.words, frame=current.frame)
        if (not progress or progress[0] < 22
                or completion(io.budget.folder.parent, day) != progress[0]):
            raise Halt("daily_progress_unverified")
        return progress[0]

    check_day()
    return _buy_single(io, sample, classify, finished, check_day)


def _buy_single(io, sample, classify, check_progress, before_debit=None):
    from .gauntlet_budget import game_day, season_buffer
    day=game_day()
    current=sample
    count = io.budget.daily_count()
    if count >= 5:
        raise Halt("daily_ticket_limit")
    if season_buffer() or game_day()!=day:
        raise Halt("daily_window_ended")
    price = _TIERS[count][0] if count < len(_TIERS) else (_LAST_OFFER[0] if count == 4 else None)
    progress = check_progress(current)
    daily_plus(current,0,classify)
    io.wait(.25)
    check=io.read("daily_lobby")
    if check_progress(check) != progress:
        raise Halt("daily_progress_changed")
    plus=daily_plus(check,0,classify)
    if (check.blue,check.coins)!=(current.blue,current.coins) or current.blue<(price or 50):
        raise Halt("daily_baseline_changed")
    io.tap(plus,"daily_open_failed")
    io.wait(1.2)
    for _ in range(2):
        modal=io.read("daily_quote")
        point=daily_quote(modal,count,current,io=io)
        quoted = later_price(modal) if count == 3 else price
        if price not in (None,quoted) or current.blue < quoted:
            raise Halt("daily_price_changed")
        price = quoted
        io.wait(.22)
    io.evidence(f"blue_{price}",str(count))
    if before_debit is not None:
        before_debit()
    path=io.budget.daily_reserve(current,0,day,price,count)
    io.tap(point,"daily_buy_failed")
    io.wait(2)
    for _ in range(2):
        after=io.read("daily_receipt",expected_blue=current.blue-price)
        page=classify(after)
        require_clear(after)
        if (after.coins!=current.coins or after.blue!=current.blue-price
                or page.screen.value!="ranked_lobby" or page.tickets_cur!=1
                or page.tickets_max!=5 or game_day()!=day):
            raise Halt("daily_ticket_receipt_unverified")
        io.wait(.3)
    io.budget.write(path.with_suffix(".verified"),dict(blue=after.blue,coins=after.coins,tickets=1))
    io.evidence("daily_verified",str(1))
    current=after
    return current
