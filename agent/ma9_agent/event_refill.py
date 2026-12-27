"""Explicit event-scoped ticket top-ups, separate from the permission to start a race."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
import time

from .event_refill_budget import (
    TicketBudget, TicketHome, TicketRefillError, pending_event_refill, refill_budget_for,
)
from .viewport import action_layout, capture_overlay


def _near(a, b):
    return a is not None and b is not None and max(abs(v-w) for v, w in zip(a, b)) <= 4


def _same_offer(a, b):
    # An ad changing colour on the right is not a change to the left offer.
    return (a is not None and b is not None and a.right_point is None and b.right_point is None
            and a.left == b.left and a.price == b.price
            and a.tickets == b.tickets and a.free_full_remaining == b.free_full_remaining
            and _near(a.close_point, b.close_point) and _near(a.left_point, b.left_point))


@dataclass
class _Screen:
    capture: Callable
    read_line: Callable
    tap: Callable
    identify: Callable
    check: Callable
    images: Path
    sleep: Callable
    layout: Any = None
    stamp: float = 0.

    def take(self, delay=.27):
        self.check()
        if delay:
            self.sleep(delay)
        self.check()
        start = time.monotonic()
        frame, rows = self.capture()
        self.check()
        layout = action_layout(frame)
        if layout is None or (self.layout is not None and self.layout != layout):
            raise TicketRefillError("屏幕方向或尺寸变化，未继续补票")
        self.layout = layout
        if time.monotonic() - start > 8.:
            raise TicketRefillError("画面过期，未继续补票")
        self.stamp = time.monotonic()
        return frame, tuple(rows or ())

    def press(self, frame, point):
        from .engine.gateway import _LastCheck

        def verify():
            self.check()
            if point is None or self.layout != action_layout(frame) or not 0 <= time.monotonic()-self.stamp <= 3.:
                raise TicketRefillError("补票画面或按钮未确认")

        verify()
        x, y = point
        overlay = capture_overlay(frame)
        if (not 0 <= x < self.layout.canvas_width or not 0 <= y < self.layout.canvas_height
                or overlay and overlay[0]-12 <= x <= overlay[2]+12 and overlay[1]-12 <= y <= overlay[3]+12):
            raise TicketRefillError("补票按钮被遮挡，已停止")
        # Touch dispatch can wait on accessibility or pause. Recheck the original
        # observation at the port and grant a single input, including on season pages.
        guard = _LastCheck(verify)
        with guard:
            if not self.tap(x, y) or guard.refused:
                raise TicketRefillError("补票操作未确认，不会重复点击")

    def panel(self, frame, rows):
        from .event_ticket_panel import read_ticket_panel

        panel = read_ticket_panel(frame, rows, lambda roi: self.read_line(frame, roi), images=self.images)
        if panel is None:
            return None
        left = max(self.layout.active_left, self.layout.safe_inset_left)
        right = min(self.layout.active_right, self.layout.canvas_width - self.layout.safe_inset_right)
        mid, height = (left+right)/2, self.layout.canvas_height
        if (panel.right_point is not None or not panel.close_point or
                not mid < panel.close_point[0] < right or not 0 < panel.close_point[1] < height/2):
            raise TicketRefillError("补票面板按钮位置不明确，未操作")
        if panel.left_point is not None and not (
                left < panel.left_point[0] < mid and height/2 < panel.left_point[1] < height):
            raise TicketRefillError("未确认左侧补满按钮")
        return panel

    def open(self, before):
        from .event_ticket_entry import find_ticket_plus

        previous = None
        for n in range(4):
            frame, rows = self.take(.25 if n else 0)
            if self.panel(frame, rows) is not None:
                return None  # An automatically displayed dialog must still pass the fresh pair below.
            home = self.identify(frame, rows)
            if not isinstance(home, TicketHome) or home.identity != before.identity or home.cost != before.cost:
                previous = None
                continue
            if home.balance != before.balance:
                raise TicketRefillError("补票前余额已变化")
            if home.tickets >= home.cost:
                return home  # Natural recovery during selection.
            if home.tickets != before.tickets:
                raise TicketRefillError("活动票数量已变化，请重新检查")
            point = find_ticket_plus(frame, rows, images=self.images, tickets=home.tickets, read_line=self.read_line)
            if _near(point, previous):
                self.press(frame, point)
                return None
            previous = point
        raise TicketRefillError("未找到本场活动票的补充入口")

    def offer(self, before, budget):
        previous = None
        for n in range(6):
            frame, rows = self.take(.65 if not n else .26)
            panel = self.panel(frame, rows)
            if panel is None or not panel.close_point:
                previous = None
                continue
            if previous is not None and _near(panel.close_point, previous.close_point):
                if panel.left == "unknown" and previous.left == "unknown":
                    self.press(frame, panel.close_point)
                    raise TicketRefillError("未确认左侧补满方式，已关闭补票页")
                if _same_offer(panel, previous):
                    if (type(panel.tickets) is not int or not 0 <= panel.tickets < before.cost
                            or panel.tickets != before.tickets or panel.right_point is not None):
                        self.press(frame, panel.close_point)
                        raise TicketRefillError("活动票发生变化，未补票")
                    if not budget.can_use(panel.left, panel.price):
                        self.press(frame, panel.close_point)
                        if budget.report()["pending"]:
                            raise TicketRefillError("有补票记录待核对，未重复操作")
                        return None
                    return frame, panel
                if previous.left != "unknown" and panel.left != "unknown":
                    raise TicketRefillError("补票选项发生变化，未点击")
            previous = panel
        raise TicketRefillError("未能确认补票页面，未点击")

    def returned(self, before):
        from .event_ticket_panel import read_full_notice

        previous = notice = None
        closed = False
        streak = 0
        for n in range(12):
            frame, rows = self.take(1. if not n else .38)
            close = read_full_notice(frame, rows, images=self.images)
            if close is not None:
                if not closed and _near(notice, close):
                    self.press(frame, close)
                    closed = True
                notice, previous, streak = close, None, 0
                continue
            notice = None
            after = self.identify(frame, rows)
            if after is None:
                previous, streak = None, 0
                continue
            if not isinstance(after, TicketHome) or after.identity != before.identity or after.cost != before.cost:
                raise TicketRefillError("补票后赛事或车辆已变化，请核对")
            if after.tickets < after.cost or after.tickets <= before.tickets:
                previous, streak = None, 0
                continue
            streak = streak + 1 if after == previous else 1
            if streak >= 3:
                return after
            previous = after
        raise TicketRefillError("未确认活动票已补足，请先核对")


class EventRefiller:
    def __init__(self, budget: TicketBudget, scope: tuple):
        self._budget = budget
        self.scope = scope
        self._verified = None

    def report(self) -> dict:
        return self._budget.report()

    def consume_transition(self, before, after) -> bool:
        verified, self._verified = self._verified, None
        return verified is not None and before is verified[0] and after is verified[1]

    def refill(self, before: TicketHome, *, capture, read_line, tap, identify, check, images, sleep):
        self._verified = None
        if (not isinstance(before, TicketHome) or type(before.cost) is not int or before.cost not in (1, 2)
                or type(before.tickets) is not int or not 0 <= before.tickets < before.cost):
            raise TicketRefillError("本场无需补票或票数未确认")
        if self._budget.report()["pending"]:
            raise TicketRefillError("有补票记录待核对，未重复操作")
        screen = _Screen(capture, read_line, tap, identify, check, images, sleep)
        natural = screen.open(before)
        if natural is not None:
            return natural
        offered = screen.offer(before, self._budget)
        if offered is None:
            return None
        frame, panel = offered
        check()
        if panel.left not in ("paid", "free_full") or panel.left_point is None:
            raise TicketRefillError("仅支持左侧补满")
        handle = self._budget.reserve(before, panel.left, panel.price)
        # From reservation to receipt there is no path back to the action, even on restart.
        screen.press(frame, panel.left_point)
        after = screen.returned(before)
        self._budget.confirm(handle, after)
        self._verified = (before, after)
        return after


_SESSION_KEY = object()  # A JSON document cannot provide a live controller.


def ticket_refill_for(opts: Mapping[str, Any], task_id: str, event: str, data_root):
    """Keep the same quota through account reconnects within the same host invocation."""
    if "ticket_refill" not in opts:
        return None
    budget = refill_budget_for(opts, task_id, event, data_root)
    if budget is None or not isinstance(opts, dict):
        raise TicketRefillError("未取得本次赛事补票授权")
    scope = (task_id, event, opts.get("stage"), budget.mode, budget.limit, Path(data_root))
    existing = opts.get(_SESSION_KEY)
    if existing is None:
        existing = opts[_SESSION_KEY] = EventRefiller(budget, scope)
    if not isinstance(existing, EventRefiller) or existing.scope != scope:
        raise TicketRefillError("本轮赛事补票设置已变化，请重新启动")
    return existing
