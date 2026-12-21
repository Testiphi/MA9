"""Passive natural ticket recovery on a verified N74 chapter screen."""

import re
import time

from . import daily_event_screen as screen
from .daily_loot import read_balances, require
from .screen_evidence import Evidence
from .screen_risk import risk_words, store_grid
from .viewport import layout_of_frame


def chapter_tickets(frame, rows, directory):
    """Return the actual fraction and time until the next ticket, never a quote."""
    layout = layout_of_frame(frame)

    def area(rect):
        return layout.bounds_ltrb_to_canvas(rect, "right", v_anchor="top")

    icon = screen.match(frame, directory, "tickets", area((853, 112, 927, 170)), .93)
    cx, cy = layout.point_to_canvas((896, 140), "right", v_anchor="top")
    if not icon or abs(icon[0]-cx) > 3 or abs(icon[1]-cy) > 3:
        return None
    parts = sorted(Evidence.for_frame(rows, frame).region(area((921, 119, 1032, 162)), 0),
                   key=lambda w: w.width)
    if len(parts) not in (1,2):
        return None
    line = parts[-1]
    if line.score < .9 or not 75 <= line.width <= 128 or not 23 <= line.height <= 38:
        return None
    text = line.text
    if len(parts) == 2:
        # The first zero sometimes gets its own overlapping box. Only a
        # consistent zero can extend the wait, never increase the count.
        small = parts[0]
        if not (abs(small.y-line.y) <= 4 and small.width <= 25 and 927 <= layout.x_from_canvas(small.x, "right") <= 946):
            return None
        if (small.text == "0" and small.score >= .85 and 920 <= layout.x_from_canvas(line.x-line.width/2, "right") <= 940
                and text in ("/10+", "0/10+")):
            text = "0/10+"
        elif not (small.text == "-" and small.score < .4 and small.width <= 12
                  and small.height <= 12 and line.width >= 95):
            return None
    count = re.fullmatch(r"([0-9]|10)/10\+?", text)
    if not count:
        return None
    tickets = int(count[1])
    if tickets >= 2:
        return tickets, None
    if screen.text_in(rows, area((820, 78, 911, 117)), .8) != "补充:":
        return None
    timer_area = area((911, 78, 1029, 117))
    text = screen.text_in(rows, timer_area, .9)
    timer = re.fullmatch(r"(?:([0-9]{1,2})分)?([0-5]?[0-9])秒", text)
    if timer and len(screen.region(rows, timer_area, 0)) == 1:
        seconds = int(timer[1] or 0) * 60 + int(timer[2])
        if 0 < seconds <= 600:
            return tickets, seconds


def _idle(session, delay):
    until = time.monotonic() + delay
    while (left := until - time.monotonic()) > 0:
        session.check()
        time.sleep(min(.25, left))
    session.check()


def wait_at_chapter(session, *, receipt=None):
    """Hold position until two real tickets are present, or end the sweep."""
    from .n74 import condition_dialog, stage_cards

    s = session
    require(s.gate == (21, None) and s.auto and s.racing and s.remaining > 0
            and not s.refill.enabled and not s.refill.spent, "未核实活动票")
    progress = (s.done, s.total)
    layout = layout_of_frame(s.frame)
    cards = stage_cards(s.rows, frame=s.frame)
    balance = read_balances(s.frame, s.rows)
    require(cards and balance and progress[1] == 428, "N74章节未确认")
    expected = None
    if receipt is not None:
        require(receipt.balance == balance and receipt.tickets in (0, 1), "赛后票数异常")
        expected = receipt.tickets

    def verify():
        s.check()
        require(not any(s.refill.pending()), "有待核对的补票账本，暂停")
        require(not condition_dialog(s.rows) and not store_grid(s.rows)
                and not risk_words(s.rows), "未核实活动票")
        require(tuple(s.overview()) == progress, "章节进度变化")
        require(read_balances(s.frame, s.rows) == balance, "余额变化")
        require(layout_of_frame(s.frame) == layout, "章节画面尺寸变化")
        fresh = stage_cards(s.rows, frame=s.frame)
        require(cards.keys() == fresh.keys() and all(abs(fresh[k]-x) <= 3 for k,x in cards.items()),
                "N74章节未确认")
        return chapter_tickets(s.frame, s.rows, s.directory)

    # The timer only bounds a passive pause. Independently verify each
    # 0 -> 1 and 1 -> 2 transition with another pair of fresh captures.
    for step in range(3):
        previous = None
        for attempt in range(6):
            if attempt or step:
                s.check()
                s.read(.4)
            current = verify()
            if not current:
                previous = None
                continue
            count, seconds = current
            require(expected is None or count == expected, "未核实活动票")
            if previous:
                require(count == previous[0] and (seconds is None or 0 <= previous[1]-seconds <= 4),
                        "未核实活动票")
                break
            previous = current
        else:
            raise RuntimeError("未核实活动票")
        if getattr(s.args, "evidence", False):
            s.save()
        s.record("chapter_tickets", tickets=count, seconds=seconds)
        s.check()
        if count >= 2:
            return True
        delay = seconds + 2
        if delay + (1-count)*600 > s.ticket_wait_remaining:
            return False
        s.ticket_wait_remaining -= delay
        s.record("ticket_idle", tickets=count, seconds=delay, remaining=s.ticket_wait_remaining)
        _idle(s, delay)
        expected = count + 1
    return False
