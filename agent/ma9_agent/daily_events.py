"""Daily car hunt and class cups. Keep this separate from the zero-ticket loot loop."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
import json
import re
import time
from types import SimpleNamespace

import cv2

from . import daily_event_screen as screen
from .daily_event_tickets import Refill, allows, full_notice, parse_quote
from .daily_loot import Loot, SessionFault, game_date, guard_reason, read_balances, read_performance_figures, require, solo_time
from .daily_recovery import GallerySweep, home_control
from .mp_control import stopping, touch_swipe
from .mp_event_screen import _back_arrow
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, event_menu_warning, spend_text
from .viewport import full_frame_roi, layout_of_frame, snapshot_canvas, try_to_height_720p
from .vision import stable_control


@dataclass(frozen=True)
class Hub:
    title: str
    price: int
    tickets: int
    balance: tuple[int, int]
    goals: tuple[screen.Goal, ...]


@dataclass(frozen=True)
class Ready:
    car: str
    rating: int
    fuel: int
    capacity: int
    tickets: int
    figures: tuple[str, ...] | None = None


class HuntResources:
    """Compare real hunt readings across races. Never authorize a start from a timer."""
    ticket_seconds = 600
    wait_limit = 3600
    # An observation schedule, not a prediction that the tank will be full.
    fuel_check_minutes = {"D": 5, "C": 10, "B": 15, "A": 20, "S": 30, "R": 30}

    def __init__(self):
        self.previous = self.empty = None
        self.waited = self.fuel_checks = 0
        self.reset_tickets()

    def reset_tickets(self):
        self.last_count = self.last_seen = self.next_possible = None

    def observe_tickets(self, count, *, used=0, now=None, after_wait=False):
        now = time.monotonic() if now is None else now
        require(type(count) is int and 0 <= count <= 10, "寻车活动票数无效")
        if self.last_count is not None:
            restored = count - (self.last_count - used)
            require(restored >= 0 and (restored <= 1 or after_wait), "寻车票数变化与已核实的开赛次数不符")
            if restored:
                # The first timer can be anywhere in its ten-minute cycle.
                # Use the beginning of the observation interval, not the time
                # we noticed a new ticket, as the earliest possible recovery.
                first = max(self.last_seen, self.next_possible or 0)
                require(now >= first + (restored-1)*self.ticket_seconds,
                        "寻车活动票回升过快，请核对票数和余额")
                self.next_possible = first + restored*self.ticket_seconds
        if count == 10:
            # A full meter cannot already have a partly elapsed recovery.
            self.next_possible = now + self.ticket_seconds
        self.last_count, self.last_seen = count, now

    def verify_detail(self, ready, *, empty=False):
        require(1 <= ready.capacity <= 12 and (ready.fuel == 0 if empty else 0 < ready.fuel <= ready.capacity),
                "寻车油量未确认")
        previous = self.empty or self.previous
        if previous:
            require((ready.car, ready.rating, ready.capacity) ==
                    (previous.car, previous.rating, previous.capacity),
                    "寻车车辆、性能分或油箱容量发生变化")
            # Refuel speed varies by car. Never assume an exact class duration
            # or that the final unit has recovered without seeing the detail.
            require(ready.fuel >= previous.fuel-1, "寻车油量比上次开赛后应有的更低")
        self.observe_tickets(ready.tickets)
        self.empty = ready if empty else None

    def delay(self, hub, grade, *, fuel):
        if fuel:
            if self.fuel_checks >= 2 or grade not in self.fuel_check_minutes:
                return 0
            seconds = min(30, self.fuel_check_minutes[grade] * (self.fuel_checks+1)) * 60
        else:
            seconds = max(0, hub.price-hub.tickets)*self.ticket_seconds
        return seconds if self.waited + seconds <= self.wait_limit else 0

    def settled(self, ready, after):
        self.observe_tickets(after.tickets, used=after.price)
        self.previous = ready
        self.fuel_checks = 0


def result_gap_ms(rows, time_text, *, frame=None):
    """Only the winner's time in the first result row can establish a close loss."""
    def millis(value):
        m = re.fullmatch(r"(\d\d):([0-5]\d)[.:](\d{3})", value)
        if m:
            return (int(m[1])*60 + int(m[2]))*1000 + int(m[3])
    layout = layout_of_frame(frame)
    winner = millis(screen.text_in(rows, layout.bounds_ltrb_to_canvas((997, 185, 1244, 228), "right", v_anchor="center"), .90))
    player = millis(time_text)
    if winner and player and winner <= player:
        return player-winner


def hunt_drift_plan(strategy, car, rating):
    """Tune the trial Mach-E's two drift timeouts without changing shared maps."""
    if not strategy or car != screen.MACH or rating != 3097 or (
            strategy.get("city"), strategy.get("track"), strategy.get("event_id")) != (
                "西部牧场", "曲直高速", 33):
        return strategy
    from .race_strategy_schema import validate_track_strategy_v2
    plan = deepcopy(strategy)
    targets = {"curve_drift_sw": (51, 62), "late_drift_sw": (77, 88)}
    for action in plan["actions"]:
        name = action["id"]
        if name in targets and action["action"] == "hold_drift" and (
                action["progress_gte"], action["until_progress_gte"]) == targets[name]:
            # On this car the normal timers release at 59% and 83% even on
            # a clean run. Preserve the intended progress gates and exits.
            action["max_duration_ms"] = 5800
            del targets[name]
    if targets:
        return strategy
    validate_track_strategy_v2(plan)
    return plan


def reward_labels(frame, rows, directory, ranked, *, read_line=None):
    """Exclude only printed reward captions on verified cup pages, never a price."""
    canvas, layout = try_to_height_720p(frame)
    if canvas is None:
        return list(rows)
    dy = int(round(layout.y_to_canvas(295, "center") - 295))
    if ranked:
        return screen.ranked_reward_labels(rows, layout, read_line=read_line)

    def label(row):
        caption = screen.compact(row["text"])
        if "蓝币" not in caption:
            return False
        x, y, w, h = row["box"]
        for ref_center in (224, 523, 822):
            center, _, body_dy = screen.cup_column(layout, ref_center)
            earned = screen.earned_card(canvas, rows, directory, center)
            if earned and ((caption == f"{earned[1]}蓝币" and abs(x+w/2-center) < 18 and 266+dy < y+h/2 < 298+dy)
                           or (caption == "蓝币" and abs(x+w/2-center-42) < 12 and 300+dy < y+h/2 < 322+dy)):
                return True
            if (caption == "蓝币" and abs(x+w/2-center-52) < 22 and 265+dy <= y+h/2 < 295+dy and w <= 55 and h < 25
                    and screen.match(canvas, directory, "token", (center-78, 277+body_dy, center+78, 430+body_dy), .91)):
                return True
        return False
    return [row for row in rows if not label(row)]


def cup_home_evidence(root, frame, rows, *, reread=None):
    """Proof for the home control only. Never pass these rows to a racing or spending action."""
    canvas, layout = try_to_height_720p(frame)
    if (canvas is None or not _back_arrow(canvas)
            or screen.text_in(rows, layout.bounds_ltrb_to_canvas((668, 164, 1210, 233), "right", v_anchor="top")) not in ("单人奖励", "单人奖励排名奖励")
            or screen.text_in(rows, layout.bounds_ltrb_to_canvas((965, 615, 1228, 706), "right", v_anchor="bottom"), .82) != "比赛"
            or re.search("确认|确定|取消|是否|价格|售价|兑换|放弃|充值|广告|付费|购买|补充票券",
                         "".join(screen.compact(r["text"]) for r in rows))):
        return None
    grade = screen.text_in(rows, layout.bounds_ltrb_to_canvas((37, 118, 978, 171), "left", v_anchor="top"), .83)
    if not re.fullmatch("[DCBAS]级杯", grade):
        return None
    folder = root/"resource/image/daily_events"
    if not folder.is_dir():
        folder = root/"assets/resource/image/daily_events"
    if not folder.is_dir() or not (root/"data/generated/vehicle_catalog.json").is_file():
        return None
    wallet = read_balances(canvas, rows)
    count = screen.tickets(canvas, rows, folder, reread=reread)
    if not wallet or count is None or screen.ticket_cost(canvas, folder) != 1:
        return None
    goals = screen.cup_goals(canvas, rows, folder, screen.catalog(root), grade[0], reread=reread)
    if len(goals) != 3:
        return None
    clean = reward_labels(canvas, rows, folder, False)
    if len(rows)-len(clean) < 3 or guard_reason(canvas, clean):
        return None
    return Hub(grade[0], 1, count, wallet, goals), clean


class DailyEvents(Loot):
    receipt_frames = 65

    def __init__(self, ctx, root, log, args):
        super().__init__(ctx, root, log)
        self.args = args
        self.hunt = args.event == "hunt"
        self.hunt_resources = HuntResources() if self.hunt else None
        self.grade = args.event
        self.label = "寻车赛事" if self.hunt else args.event+"级杯"
        self.tape_prefix = "hunt" if self.hunt else "cup"
        self.tape_mode = "daily_" + self.tape_prefix
        self.vehicles = screen.catalog(self.bundle_root)
        target = getattr(args, "hunt_car", None)
        self.hunt_car = None
        if target is not None:
            require(self.hunt and isinstance(target, str) and 1 <= len(target.strip()) <= 96
                    and not re.search(r"[\u3400-\u9fff\r\n]", target), "请填写寻车活动的完整英文车名")
            self.hunt_car = screen.identify(target, self.vehicles)
            require(self.hunt_car, "未能在车辆目录中唯一匹配指定的寻车车型")
        self.event = self.base = self.ready = None
        self.racing = args.rounds > 0
        self.available_only = getattr(args, "available_only", False)
        self.wait_recovery = getattr(args, "wait_recovery", False)
        require(type(self.wait_recovery) is bool and (not self.wait_recovery or (
                self.hunt and self.racing and args.mode == "race" and not self.available_only
                and not getattr(args, "refill", False))),
                "等自然恢复只适用于不买票的自定义寻车实战")
        if self.available_only:
            require(self.available_only is True and self.racing and args.mode == "race"
                    and args.event in ("cups", "hunt") and not self.hunt_car
                    and not getattr(args, "refill", False) and not getattr(args, "claim_old", False),
                    "现有票模式不允许补票、领奖或指定车辆")
        self.baseline = True
        self.trial = False
        self.map_misses = 0
        self.last_map = None
        self.plate_proof = screen.ScrollingTitle()
        self.skipped = set(getattr(args, "skip_car", ()))
        self.retry_due, self.retried = set(), set()
        self.gap_ms = None
        self.receipts = []
        self.stop_file = getattr(args, "stop_file", None)
        self.refill = Refill(self.root, self.racing and getattr(args, "refill", False))

    def check(self):
        super().check()
        require(not self.stop_file or not self.stop_file.exists(), "stop")

    def note(self, message):
        from .mp_runtime import _emit_mp_gui_log
        _emit_mp_gui_log(self.ctx, f"[{self.label}] {message}")
        self.record("message", message=message)

    def swipe(self, start, end, ms=530):
        self.check()
        self._frame_valid = False
        self.record("swipe", start=start, end=end)
        if getattr(getattr(self.ctx.tasker, "controller", None), "supports_multitouch", True) is False:
            from .engine.canvas_gestures import swipe_canvas
            sent = swipe_canvas(SimpleNamespace(context=self.ctx, clock=time), start, end, ms)
        else:
            sent = touch_swipe(self.ctx, start, end, ms)
        require(sent, "滑动失败")
        self.read(1.05)

    def title(self, gallery=False):
        return screen.event_title(self.rows, self.vehicles, gallery, frame=self.frame)

    def wanted(self, title):
        if not title:
            return False
        if not self.hunt:
            return title == self.grade
        return (title not in tuple(screen.GRADES) and (not self.event or self.event == title)
                and (not self.hunt_car or self.hunt_car == title))

    def hub_button(self):
        return self.wanted(self.title()) and self.any_hub()

    def any_hub(self):
        return screen.solo_hub_button(self.frame, self.rows, self.text, self.title())

    def ranking(self):
        return all(t in self.text for t in ("排名奖励", "排行榜", "金币", "单人奖励"))

    def safe(self, cup=False):
        require(not event_menu_warning(self.frame, self.rows), "活动页有价格、确认提示或商店，未操作", kind="spending")
        rows = self.rows
        if cup and self.any_hub() and self.title() in tuple(screen.GRADES):
            def read_line(roi):
                reader = getattr(self, "reader", None)
                return reader.read(self.ctx, self.frame, roi, only_rec=True) if reader else None
            rows = reward_labels(self.frame, rows, self.directory, self.ranking(), read_line=read_line)
        reason = guard_reason(self.frame, rows)
        if "精选奖励" in self.text and self.gallery():
            if reason == "$":
                self._wait_for_trial_shelf()
            return self.check_gallery()
        if not reason and "车辆选择" in self.text:
            self._verify_list_amounts()
        if reason in ("1元", "¥") and self.list_recheck(reason):
            # A cut-off red "01天" clock on the rightmost card can read
            # "01元". Do not act on that frame or remove any other warning.
            balance = read_balances(self.frame, self.rows)
            require(balance, "车辆列表复核前余额不可读")
            self.record("edge_timer_recheck" if reason == "1元" else "ticket_glyph_recheck", frame=self.n)
            for _ in range(2):
                self.read(.35)
                require(self.car_list() and read_balances(self.frame, self.rows) == balance,
                        "车辆列表复核时页面或余额变化")
                require(not event_menu_warning(self.frame, self.rows), "复核时出现价格或确认提示，未操作")
                fresh = guard_reason(self.frame, self.rows)
                if fresh:
                    require(fresh == reason and self.list_recheck(reason), f"车辆列表复核检测到{fresh}")
                    contrast = 1.1 if reason == "1元" else 1.15
                    reread = self.reader.read(self.ctx, cv2.convertScaleAbs(self.frame, alpha=contrast),
                                              full_frame_roi(self.frame))
                    require(not event_menu_warning(self.frame, reread)
                            and not guard_reason(self.frame, reread) and "车辆选择" in "".join(w["text"] for w in reread)
                            and read_balances(self.frame, reread) == balance, "车辆列表疑似价格仍未排除")
            return
        if reason:
            if re.search(r"登录|顶号|其他设备|另一台设备|并行存取|账号|concurrent_login|account_conflict", reason):
                kind = "session"
            elif re.search(r"网络|连接|断开|服务器|connection_error|server_", reason):
                kind = "network"
            else:
                kind = "spending"
            raise SessionFault(f"检测到{reason}，未操作", kind)

    def _wait_for_trial_shelf(self):
        """After a tile moves, require two completely clean native captures.

        A weak symbol over a different card's hollow zero can request another
        observation. It can never supply a clean row or an input.
        """
        from .screen_risk import clean_pair, price_near
        from .screen_evidence import confidence

        if not self.hunt or not self.enter_point():
            return
        suspect = [r for r in self.rows if screen.compact(r["text"]) == "$0"]
        if (len(suspect) != 1 or not 0 < confidence(suspect[0]) < .65
                or price_near(self.rows, suspect[0], frame=self.frame)
                or guard_reason(self.frame, [r for r in self.rows if r is not suspect[0]])):
            return
        x, y, w, h = suspect[0]["box"]
        rect = (max(0, x-34), max(0, y-15), min(self.frame.shape[1], x+w+22), min(self.frame.shape[0], y+h+15))
        badge = screen.template_peak(self.frame, self.directory, "promo_loot_zero", rect, smooth=True)
        if (not badge or badge.score < .90 or not screen._single_zero(self.frame, badge)
                or abs(badge.center[0]-x-w/2) > 6 or abs(badge.center[1]-y-h/2) > 4
                or not any(42 <= badge.center[0]-c <= 90 for c in screen.timed_centers(self.frame))):
            return
        base = read_balances(self.frame, self.rows), self.current_tickets(), self.title(True)
        if None in base:
            return
        self.record("waiting_for_clean_shelf", frame=self.n)
        initial = snapshot_canvas(self.frame)
        l, t, bw, bh = badge.box

        def observe(delay):
            n = self.n
            self.read(delay)
            require(self.n > n and not event_menu_warning(self.frame, self.rows)
                    and self.gallery() and self.enter_point() and stable_control((initial, self.frame), (t, l, bw, bh))
                    and (read_balances(self.frame, self.rows), self.current_tickets(), self.title(True)) == base,
                    "等待列表静止时页面、余额或活动票变化")
            reason = guard_reason(self.frame, self.rows)
            if not reason:
                return True
            rows = [r for r in self.rows if screen.compact(r["text"]) == "$0"]
            require(reason == "$" and len(rows) == 1 and 0 < confidence(rows[0]) < .65
                    and all(abs(u-v) <= 3 for u, v in zip(rows[0]["box"], suspect[0]["box"]))
                    and not price_near(self.rows, rows[0], frame=self.frame)
                    and not guard_reason(self.frame, [r for r in self.rows if r is not rows[0]]),
                    "等待列表静止时出现其他消费或中断提示")
            return None

        require(clean_pair(observe, interval=.32, attempts=5), "列表仍有货币提示，未操作")

    def _list_amount_proof(self):
        """Check the raw screen before binding a two-line, numeric model name."""
        from .screen_risk import price_near, store_grid
        rows = self.rows
        require(not PRICE_OR_CONFIRMATION.search(spend_text(rows, frame=self.frame))
                and not store_grid(rows, frame=self.frame), "选车页有价格或确认提示，未操作")
        dy = int(round(self.layout().y_to_canvas(331, "center") - 331))

        def suspect(words):
            return [r for r in words if re.fullmatch(r"[0-9]+[.][0-9]{2}", screen.compact(r["text"])) or (
                    len(screen.compact(r["text"])) >= 6 and re.search("[A-Za-z]", r["text"])
                    and r.get("box") and (331+dy <= r["box"][1] <= 363+dy or 568+dy <= r["box"][1] <= 606+dy)
                    and price_near(words, r))]

        hits = suspect(rows)
        if not hits:
            return None
        blocked = "选车页存在未核实金额，未操作"
        require(self.layout().canvas_height > 730 and len(hits) == 1
                and screen.compact(hits[0]["text"]).upper() == "VISION"
                and hits[0].get("confidence", 0) >= .95 and self.car_list()
                and "选择参与此赛事的车辆" in self.text and _back_arrow(self.frame), blocked)
        name = hits[0]
        ids = [r for r in rows if screen.compact(r["text"]) == "1789"]
        require(len(ids) == 1 and ids[0].get("confidence", 0) >= .98
                and screen.identify(name["text"] + ids[0]["text"], self.vehicles) == "Vision 1789", blocked)
        number = ids[0]
        x, y, w, h = name["box"]
        u, v, a, b = number["box"]
        require(30 <= w <= 55 and 12 <= h <= 24 and 34 <= a <= 57 and 12 <= b <= 24
                and 0 <= u-x <= 12 and 12 <= v-y <= 20, blocked)
        cards = [c for c in screen.fueled_cards(self.frame, rows) if c.title.upper() == "VISION1789"
                 and abs(c.x+199-x) <= 6 and abs(c.y+21-y) <= 6]
        require(len(cards) == 1, blocked)
        plate = screen.match(self.frame, self.directory, "vision_plate_tablet",
                             (x-10, y-8, x+65, y+48), .99)
        require(plate and abs(plate[0]-x-25) <= 3 and abs(plate[1]-y-17) <= 3, blocked)
        # The card must contain exactly these two rows. Prices beside either
        # line or anywhere else in the list remain unconditional vetoes.
        require(len(screen.region(rows, (x-10, y-7, x+70, y+48), 0)) == 2, blocked)
        others = [r for r in rows if r is not number]
        require(not suspect(others) and not price_near(others, number, frame=self.frame), blocked)
        return plate

    def _verify_list_amounts(self):
        plate = self._list_amount_proof()
        if plate is None:
            return
        from .car_slots import stationary_with_wallet
        before = self.frame.copy()
        wallet = read_balances(before, self.rows)
        require(wallet, "数字车名复核前余额不可读")
        self.record("numeric_plate_recheck", frame=self.n)
        for _ in range(2):
            self.read(.32)
            require(not guard_reason(self.frame, self.rows) and self._list_amount_proof() == plate
                    and read_balances(self.frame, self.rows) == wallet
                    and stationary_with_wallet(before, self.frame), "数字车名复核未通过，未操作")

    def list_recheck(self, reason):
        if reason == "1元":
            return self.clipped_day()
        from .screen_risk import price_near
        # The pass icon by the full activity meter can read as a weak yen symbol.
        # This can only request stationary re-reads, never permit an input itself.
        if (reason != "¥" or not self.car_list() or "选择参与此赛事的车辆" not in self.text
                or re.search("取消|确定|是否|价格|确认|售价", self.text)
                or not screen.match(self.frame, self.directory, "list_tickets_full",
                                    self._bounds((921, 75, 1149, 132), "right", "top"), .985)):
            return False
        tokens = [r for r in self.rows if screen.compact(r["text"]) == "¥"]
        if len(tokens) != 1 or tokens[0]["confidence"] >= .4 or price_near(self.rows, tokens[0]):
            return False
        x, y, w, h = tokens[0]["box"]
        tx_ref, ty_ref = self._pt((951, 105), "right", "top")
        if not (abs(x+w/2-tx_ref) < 6 and abs(y+h/2-ty_ref) < 6 and 16 <= w <= 38 and 16 <= h <= 38):
            return False
        if guard_reason(self.frame, [r for r in self.rows if r is not tokens[0]]):
            return False
        meter = self.reader.read(self.ctx, self.frame, self._roi((883, 65, 300, 84), "right", "top"))
        return (screen.text_in(meter, self._bounds((1014, 76, 1152, 136), "right", "top"), .9) == "10/10+"
                and not SPEND.search(spend_text(meter)) and not CRITICAL.search(spend_text(meter)))

    def clipped_day(self):
        if not self.car_list() or "选择参与此赛事的车辆" not in self.text:
            return False
        hits = [r for r in self.rows if screen.compact(r["text"]) == "01元"]
        if len(hits) != 1:
            return False
        layout = self.layout()
        canvas_w = layout.canvas_width
        x, y, w, h = hits[0]["box"]
        if not (canvas_w - 85 < x < canvas_w - 50 and x+w >= canvas_w - 6 and 16 <= h <= 33):
            return False
        centers = tuple(int(round(layout.y_to_canvas(cy, "center"))) for cy in (210, 452))
        center = min(centers, key=lambda cy: abs(y+h/2-cy))
        if abs(y+h/2-center) > 5 or not screen.match(
                self.frame, self.directory, "car_day_clock", (canvas_w - 90, center-18, canvas_w, center+18), .94):
            return False
        other = [r for r in self.rows if r is not hits[0]]
        return not guard_reason(self.frame, other) and not re.search("取消|确定|是否|价格|确认", self.text)

    def control_rows(self, context, frame, area):
        """A control review may start on the cup's blue-reward screen."""
        rows = self.reader.read(context, frame, area)
        layout = layout_of_frame(frame)
        if (self.hunt or not self.base or not self.base.goals or tuple(area) not in ((0, 0, 1280, 720), full_frame_roi(frame))
                or screen.event_title(rows, self.vehicles, frame=frame) != self.base.title
                or read_balances(frame, rows) != self.base.balance
                or screen.ticket_cost(frame, self.directory) != self.base.price
                or screen.tickets(frame, rows, self.directory) not in (self.base.tickets, self.base.tickets+1)
                or screen.text_in(rows, layout.bounds_ltrb_to_canvas((965, 615, 1228, 706), "right", v_anchor="bottom"), .82) != "比赛"
                or screen.cup_goals(frame, rows, self.directory, self.vehicles, self.grade,
                                    reread=lambda roi: self.reader.read(context, frame, roi)) != self.base.goals):
            return rows
        return reward_labels(frame, rows, self.directory, False)

    def _detail_for_return(self):
        """Wait out start-button glare before backing out of a daily-event preview."""
        if "性能分" not in self.text:
            return False
        cost = screen.ticket_cost(self.frame, self.directory, True)
        if "TOUCHDRIVE" not in self.text.upper() or "开始" not in self.text:
            return bool(cost)
        if not _back_arrow(self.frame):
            return False
        balance = read_balances(self.frame, self.rows)
        require(balance, "返回车辆列表前余额未确认")
        previous = previous_frame = None
        for attempt in range(8):
            if attempt:
                self.read(.32)
                cost = screen.ticket_cost(self.frame, self.directory, True)
            self.safe(cup=True)
            require("性能分" in self.text and "TOUCHDRIVE" in self.text.upper() and _back_arrow(self.frame)
                    and read_balances(self.frame, self.rows) == balance, "复核详情时画面或余额变化")
            if cost is None:
                # A preceding loot preview ends on a zero-ticket D-class detail.
                # Only this Back path accepts zero. Positive event prices still
                # come exclusively from ticket_cost, including before a start.
                if (screen.verified_start_rows(self.layout(), self.rows, 0) is None
                        or not all(self.zero_detail_marks())):
                    previous = previous_frame = None
                    continue
                cost = 0
            layout = self.layout()
            if screen.obscured_single_ticket_label(layout, self.rows, cost):
                # Discard this frame. A valid return still needs two new,
                # consecutive readings with a stationary Back arrow.
                self.record("detail_return_recheck", reason="ticket_glyph", reads=attempt+1)
                previous = previous_frame = None
                continue
            require(screen.verified_start_rows(layout, self.rows, cost) is not None,
                    "开赛文字与票价不符，未操作")
            if previous is not None:
                require(previous == cost, "车辆详情票价变化")
                x, y = self._pt((40, 28), "left", "top")
                pair = previous_frame, self.frame
                if cost == 0:
                    sx, sy, sw, sh = self._roi((1080, 616, 116, 67), "right", "bottom")
                    if not stable_control(pair, (sy, sx, sw, sh)):
                        previous, previous_frame = None, None
                        continue
                if stable_control(pair, (y-15, x-20, 40, 30)):
                    self.record("detail_return_verified", reads=attempt+1, price=cost)
                    return True
            previous, previous_frame = cost, self.frame.copy()
        raise SessionFault("车辆详情按钮未稳定，未返回或发车", "transient")

    def home_to_gallery(self, *, allow_hub=True):
        def arrived():
            return self.gallery() or (allow_hub and self.hub_button())

        from . import huawei_overlay as hms
        if hms.LABEL in self.text and hms.candidate(self.frame):
            from .navigation import recover_navigation
            self.check()
            require(hms.observe(self.frame, self.rows), "未核实华为推广页")
            trace = {}
            require(recover_navigation(self.ctx, self.bundle_root, "main", startup="stop",
                                       huawei=True, interrupted=True, report=trace),
                    trace.get("reason") or "未确认华为推广后的游戏主页")
            self.check()
            self.read()
        # A preview may have stopped in the garage. Go back to establish the
        # event identity again instead of trusting a stale detail page.
        for _ in range(3):
            if arrived():
                return
            detail = self._detail_for_return()
            listing = self.garage_visible() and "车辆选择" in self.text
            free = super().hub()
            if not (self.any_hub() or listing or detail or free) or not _back_arrow(self.frame):
                break
            self.safe(cup=True)
            wallet = read_balances(self.frame, self.rows)
            require(wallet, "返回前未能读到余额")
            if self.available_only and self.base:
                require(wallet == self.base.balance, "返回赛事列表前余额变化")
            self.tap(*self._pt((40, 28), "left", "top"), "重新核验原赛事")
            self.read(3.1 if self.any_hub() or free else 1.6)
        if arrived():
            return
        if not allow_hub:
            raise SessionFault("未能安全返回每日赛事列表", "transient")
        if not self.button("可领取", self._bounds((390, 350, 880, 480), "center", "center")):
            from .navigation import recover_navigation
            require(recover_navigation(self.ctx, self.bundle_root, "daily"), "无法确认每日赛事入口")
            self.read()
        for _ in range(9):
            if arrived():
                return
            if self.button("可领取", self._bounds((390, 350, 880, 480), "center", "center")) and self.frame[:50].mean() < 85:
                self.close_guide()
                continue
            current = home_control(self)
            if current:
                selected, pos = current
                self.safe()
                self.tap(*pos, "打开每日赛事")
                self.read(3 if selected else 1.1)
            else:
                self.read(.45)
        raise SessionFault("未进入每日赛事列表", "transient")

    def enter_point(self):
        return self._active_enter_button() if self.wanted(self.title(True)) else None

    def _active_enter_button(self):
        pos = self.button("进入", self._bounds((40, 628, 1240, 695), "stretch", "bottom"))
        if not pos:
            return None
        x, y = pos
        dy_b = int(round(self.layout().y_to_canvas(701, "bottom") - 701))
        if (self.frame[701+dy_b:706+dy_b, max(x-47, 0):x+47, 1] > 180).mean() < .88:
            return None
        # Expired entries still say 进入 after their rewards are claimed.
        # They have a grey button and no time left beside the ticket cost.
        if not any(re.fullmatch(r"(?:\d+天)?\d+小时(?:\d+分)?|\d+分(?:\d+秒)?", label)
                   for _, _, label in screen.region(self.rows, self._bounds((52, 122, 253, 187), "left", "top"), .77)):
            return None
        b, g, r = cv2.split(self.frame[y-13:y+13, max(0, x-68):x-34])
        if ((g > 213) & (b < 99) & (r > 129)).mean() < .78:
            return None
        return pos

    def gallery_snapshot(self):
        if not self.gallery():
            return None
        self.safe()
        wallet = read_balances(self.frame, self.rows)
        count = self.current_tickets()
        if wallet and count is not None:
            if self.base:
                require(wallet == self.base.balance and self.base.tickets <= count <= self.base.tickets+1,
                        "返回赛事列表后余额或活动票数异常")
            return wallet, count

    def finish_available(self):
        """Hand off to the next task only from a verified daily list."""
        self.check()
        self.home_to_gallery(allow_hub=False)
        self.leave_promo()
        last = None
        for attempt in range(5):
            if attempt:
                self.read(.35)
            snapshot = self.gallery_snapshot()
            if snapshot and snapshot == last:
                if self.hunt:
                    self.hunt_resources.observe_tickets(snapshot[1])
                self.record("daily_handoff", tickets=snapshot[1], frame=self.n)
                self.check()
                return
            last = snapshot
        raise SessionFault("交接前未连续确认每日赛事列表、余额和活动票数", "transient")

    def _card_meter(self):
        # No numeric ticket value leaves this path. Never applies to a return,
        # handoff, entry button, start, refill or any resource decision.
        if self.base or not self.gallery():
            return None
        wallet = read_balances(self.frame, self.rows)
        if wallet:
            box = screen.clipped_gallery_meter_box(
                self.frame, self.rows, self.directory,
                lambda roi: self.reader.read(self.ctx, self.frame, roi, only_rec=True))
            if box:
                return wallet, box

    def preview_gallery_card(self, inspected, *, allow_slots, condition=False):
        """A re-ordered list or a missing trial banner must not select an event by index."""
        def choice():
            kind = "condition" if condition else self.grade
            return next(screen.gallery_choices(self.frame, self.directory, kind, inspected,
                                               allow_slots=allow_slots, rows=self.rows), None)

        first = choice()
        if first is None:
            return False
        x, art, tile = first
        tile = tile.copy()
        before = self.gallery_snapshot()
        proof = self._card_meter() if before is None else None
        previous = snapshot_canvas(self.frame) if proof else None
        self.read(.33)
        after = self.gallery_snapshot()
        if before and after:
            require(before[0] == after[0] and before[1] <= after[1] <= before[1]+1,
                    "查看赛事卡片前余额或活动票变化")
        elif not (previous is not None and after is None and proof == self._card_meter()
                  and stable_control((previous, self.frame), proof[1])):
            if not getattr(self, "_gallery_wait_reported", False):
                self._gallery_wait_reported = True
                self.record("gallery_unverified", frame=self.n, before=bool(before), after=bool(after))
            return True
        if not condition and self.enter_point():
            return True
        other = choice()
        if (not other or abs(x-other[0]) > 3 or other[1] != art
                or tile.shape != other[2].shape or cv2.absdiff(tile, other[2]).mean() >= 9):
            return True
        if proof:
            self.record("gallery_card_only", frame=self.n, reason="clipped_meter")
        inspected.append(other[2].copy())
        # Only the body. The button at the foot of a card may claim a reward.
        card_y = int(round(self.layout().y_to_canvas(575, "bottom")))
        self.tap(other[0], card_y, "按图标查看活动卡片" if art else "按在架顺序查看活动卡片")
        self.read(1.3)
        return True

    def _preview_at_cut_clock(self, inspected):
        """Only an unselected trial card body, never the clipped card or an entry button."""
        if (not self.hunt or not any(re.fullmatch("0[1-9]元", screen.compact(r["text"])) for r in self.rows)
                or self.base or self.event or self.available_only):
            return False
        from .screen_risk import price_near

        def observe():
            grade = self._gallery_grade()
            if (grade not in tuple(screen.GRADES) or not self.gallery() or self.enter_point()
                    or event_menu_warning(self.frame, self.rows)):
                return None
            proof = screen.clipped_day_strip(
                self.frame, self.rows,
                lambda image, roi: self.reader.read(self.ctx, image, roi, only_rec=True))
            if proof is None:
                return None
            token, rect, reference = proof
            day = screen.compact(token["text"])[:2]
            if (guard_reason(self.frame, self.rows) != day[1]+"元"
                    or guard_reason(self.frame, [r for r in self.rows if r is not token])):
                return None
            wallet, count = read_balances(self.frame, self.rows), self.current_tickets()
            if not wallet or not count:
                return None
            choices = list(screen.gallery_choices(self.frame, self.directory, "hunt", inspected,
                                                  allow_slots=False, rows=self.rows))
            if len(choices) != 1:
                return None
            target, art, _ = choices[0]
            # The trial caption is offset from the middle of the card. Bind
            # either representation to the same complete, uncut timer.
            centers = [c for c in screen.timed_centers(self.frame) if abs(target-c) <= 35]
            if not art or len(centers) != 1:
                return None
            x = centers[0]
            y = round(self.layout().y_to_canvas(575, "bottom"))
            tile = self.frame[y-33:y+41, x-56:x+56]
            if (tile.shape[:2] != (74, 112) or x+128 >= rect[0]
                    or price_near(self.rows, dict(box=[x-52, y-22, 104, 44]), frame=self.frame)):
                return None
            return (grade, wallet, count, rect, day, reference, x, y), tile.copy()

        prior = observe()
        if not prior:
            return False
        # Check two new frames before preview. Never transfer this evidence to
        # entry, launch, scrolling, rewards, wallet accounting or another screen.
        state, tile = prior
        _, _, _, (left, top, w, h), day, _, x, y = state
        first = snapshot_canvas(self.frame)
        self.record("edge_day_recheck", frame=self.n)
        for _ in range(2):
            previous = self.n
            self.read(.33)
            fresh = observe()
            require(self.n > previous and fresh and fresh[0] == state and cv2.absdiff(tile, fresh[1]).mean() < 9
                    and stable_control((first, self.frame), (top, left, w, h))
                    and stable_control((first, self.frame), (y-22, x-52, 104, 44)),
                    "卡面、倒计时、余额或余票复核未通过，未操作")
        inspected.append(tile)
        self.record("verified_edge_day", frame=self.n, day=day, point=[x, y])
        self.tap(x, y, "按图标查看活动卡片")
        self.read(1.3)
        return True

    def _confirm_gallery_entry(self, pos, title, read_title, enter_button):
        """One entry contract for cups, hunts and condition events, on either host."""
        balance = read_balances(self.frame, self.rows)
        count = self.current_tickets()
        previous = snapshot_canvas(self.frame)
        for _ in range(5):
            self.read(.25)
            self.safe()
            identity = read_title()
            require(self.gallery() and identity in (title, None), "赛事卡片变化")
            fresh = enter_button() if identity == title else None
            wallet = read_balances(self.frame, self.rows)
            now = self.current_tickets()
            require(not balance or not wallet or wallet == balance, "进入活动前余额变化")
            require(count is None or now is None or count <= now <= count+1, "进入活动前余票变化")
            if (wallet and wallet == balance and now is not None and count is not None and fresh and pos
                    and max(abs(a-b) for a, b in zip(pos, fresh)) < 5
                    and stable_control((previous, self.frame), (pos[1]-12, pos[0]-48, 96, 24))):
                return fresh
            previous = snapshot_canvas(self.frame)
            balance = balance or wallet
            if count is None:
                count = now
            pos = fresh if wallet and now is not None else None
        raise RuntimeError("未连续确认同一活动入口")

    def navigate(self, *, allow_skip=False):
        self.home_to_gallery()
        if self.hub_button():
            return
        if allow_skip:
            self.leave_promo()
            snapshot = self.gallery_snapshot()
            if snapshot and snapshot[1] == 0:
                self.read(.4)
                if self.gallery_snapshot() == snapshot:
                    self.note("已确认活动票为 0，跳过本项，不补票")
                    return "no_tickets"
        # Reset once if a previous selection has been scrolled off the screen.
        inspected = []
        sweep = GallerySweep(1 if self.hunt else -1)
        for step in range(40):
            if not self.gallery():
                sweep.reset_view()
                self.read(.7)
                continue
            self.leave_promo()
            if self._preview_at_cut_clock(inspected):
                continue
            self.safe()
            if getattr(self.args, "evidence", False):
                self.save()
            pos = self.enter_point()
            hint = self.label if self.grade == "credits" else self.grade + "级杯"
            heading = "" if pos else screen.text_in(self.rows, screen.event_heading_bounds(self.layout(), True), .52)
            if any(label in heading for label in (screen.HUNT_TITLES if self.hunt else (hint,))):
                for _ in range(4):
                    self.read(.38)
                    self.safe()
                    if not self.gallery():
                        break
                    pos = self.enter_point()
                    if pos:
                        break
                if not self.gallery():
                    continue
            if pos:
                title = self.title(True)
                fresh = self._confirm_gallery_entry(pos, title, lambda: self.title(True), self.enter_point)
                self.event = title
                self.tap(*fresh, "进入 "+title)
                self.read(1.65)
                for _ in range(5):
                    if self.hub_button():
                        return
                    self.read(.4)
                break
            if not self.preview_gallery_card(inspected, allow_slots=sweep.edges > 0 or self.grade == "credits"):
                sweep.observe(self.frame)
                if sweep.edges > 2:
                    # A failed entry, unknown hub or receipt must still stop.
                    if allow_skip:
                        snapshot = self.gallery_snapshot()
                        self.read(.4)
                        if snapshot and self.gallery_snapshot() == snapshot and not self.enter_point():
                            self.note("已往返检查活动列表，未找到可进入的活动，本项跳过")
                            return "unavailable"
                    break
                start, end = ((260, 573), (1020, 573)) if sweep.direction > 0 else ((1020, 573), (260, 573))
                self.swipe(self._pt(start, "center", "bottom"), self._pt(end, "center", "bottom"), 620)
            else:
                sweep.reset_view()
        target = f"（{self.hunt_car}）" if self.hunt_car else ""
        raise RuntimeError(f"没有找到可进入的{self.label}{target}，未点领取")


    def _cup_prize_card(self, *, verified_card=None):
        """Bind a single earned blueprint by name, quantity and hollow-token amount."""
        from .currency_guard import red_trade_icon
        from .screen_evidence import center, compact, confidence
        from .viewport import template_scales
        from .screen_risk import risk_words, store_grid
        error = "未确认原局单张满星图纸"
        labels = [r for r in self.rows if compact(r["text"]) == "交易价格:"]
        require(len(labels) == 1 and confidence(labels[0]) >= .90 and self.text.count("价格") == 1
                and not self._trade_veto() and not store_grid(self.rows, frame=self.frame), error)
        h, w = self.frame.shape[:2]
        x, y = center(labels[0]["box"], max_width=w, max_height=h)
        name = screen.text_in(self.rows, (x-120, y-86, x+120, y-13), .90)
        car = screen.identify(name, self.vehicles)
        require(car and 120 <= x <= w-120, error)
        scales = template_scales(h)
        cy = self.layout().y_to_canvas(360, "center")
        scale = min(scales, key=lambda s: abs(y-cy-144*s))
        require(abs(y-cy-144*scale) <= 5, error)
        def field(pattern, dx, dy, floor):
            values = [t for _, _, t in screen.region(self.rows,
                      (x+dx-18,y+dy*scale-10,x+dx+18,y+dy*scale+10), floor)
                      if re.fullmatch(pattern, t)]
            require(len(values) == 1, error)
            return values[0]
        rarity = field("(?:特殊|稀有|史诗)卡牌", 0, -312, .90)
        field("图纸", 84, -280, .90)
        count = field("[xX×][1-9][0-9]?", 76, -255, .8)
        y0 = round(y+24*scale)-11
        icon = red_trade_icon(self.frame, round(x), y0, scales)
        require(icon is not None, error)
        risks = risk_words(self.rows)
        if risks:
            # Only the live card can carry a joined badge. trade_prize must
            # already have certified the entire screen, including Continue.
            joined = [r for r in self.rows if "£" in compact(r["text"])]
            require(h > 730 and verified_card and risks == ("£",) and len(joined) == 1, error)
            row, = joined
            amount = field("£[1-9][0-9]{0,3}", 0, 24, .50)
            digits = amount[1:]
            require(.50 <= confidence(row) < .90 and abs(row["box"][0]+12-icon) <= 4
                    and verified_card == (icon, digits)
                    and not risk_words([r for r in self.rows if r is not row])
                    and self._confirmed_trade_amount(self.frame, icon, y0, digits), error)
        else:
            digits = field("[TfF↑]?[1-9][0-9]{0,3}", 0, 24, .70).lstrip("TfF↑")
        return car, rarity, count[1:], digits

    def saved_cup_prize(self, source, records, timer):
        """Use the stopped run's own saved reward and prize, never a second race."""
        from copy import copy
        import numpy as np
        from .daily_loot import reward_time
        from .screen_evidence import merged
        error = "杯赛原局奖励画面与记录不符"
        stopped, = [r for r in records if r["event"] == "stopped"]
        taps = [i for i,r in enumerate(records) if r["event"] == "tap"]
        rewards = [r for r in records[taps[-2]+1:taps[-1]] if r["event"] == "observation"]
        require(len(rewards) == 1, error)
        saved = copy(self)
        for row in (rewards[0], stopped):
            n = row.get("frame")
            require(type(n) is int and n > 0, error)
            frame = cv2.imdecode(np.frombuffer((source/f"{n}.png").read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            words = json.loads((source/f"{n}.json").read_bytes())
            text = merged(words)
            if row is stopped:
                saved.frame, saved.rows, saved.text = frame, words, text
                require(saved.trade_prize(), error)
                return saved._cup_prize_card()
            require("比赛奖励" in text and reward_time(text, words, frame=frame) == timer, error)

    def _show_solo_rewards(self):
        """Only switch reward tabs after two stationary readings of the same cup."""
        from .viewport import snapshot_canvas
        def observe():
            require(self.hub_button() and self.ranking(), "排名奖励页面变化")
            self.safe(cup=True)
            tab = self.button("单人奖励", self._bounds((670, 170, 947, 239), "right", "top"))
            balance = read_balances(self.frame, self.rows)
            require(tab and balance and self.text.count("单人奖励") == 1, "未确认排名页单人奖励标签或余额")
            return tab, self.title(), balance
        tab, title, balance = observe()
        first = snapshot_canvas(self.frame)
        self.read(.36)
        current, name, wallet = observe()
        require(title == name and balance == wallet
                and max(abs(a-b) for a,b in zip(tab,current)) <= 3
                and stable_control((first,self.frame), (tab[1]-13,tab[0]-48,96,26)), "排名奖励切换前复核不一致")
        self.check()
        self.tap(*current, "查看单人奖励")
        self.read(1.)

    def resume_hunt_reward(self, before, source, continued):
        return self.resume_daily_reward(before, source, continued)

    def resume_daily_reward(self, before, source, continued, *, prize_card=None):
        """Only the last passive blueprint prize can be continued. Never enter a race here."""
        from .screen_evidence import center, compact
        self.event = before.title
        self.base = before
        self.check()
        cup = prize_card is not None
        require(cup == bool(before.goals), "原局赛事类型不符")
        fresh = not continued.exists()
        self.record("resume_cup" if cup else "resume_hunt", source=source, already_continued=not fresh)
        stealth = getattr(self.ctx, "set_overlay_stealth", None)
        hidden = False
        try:
            hidden = bool(callable(stealth) and stealth(True))
            require(hidden or getattr(self.ctx, "storage", None) is None, "未能避让悬浮窗")
            if fresh:
                previous = last_frame = None
                for attempt in range(6):
                    self.read(.4 if attempt else .15)
                    self.check()
                    observed = self.trade_prize()
                    require(observed, "不是可确认的满星图纸奖励，未操作")
                    cards, pos = observed
                    if not pos:
                        previous = last_frame = None
                        continue
                    labels = [r for r in self.rows if compact(r["text"]) == "交易价格:"]
                    require(len(cards) == len(labels) == 1, "只允许续结算单张图纸")
                    h, w = self.frame.shape[:2]
                    x, y = center(labels[0]["box"], max_width=w, max_height=h)
                    name = screen.text_in(self.rows, (x-120, y-86, x+120, y-13), .90)
                    if cup:
                        require(self._cup_prize_card(verified_card=cards[0]) == prize_card
                                and cards[0][1] == prize_card[-1],
                                "图纸卡片与原局不符")
                    else:
                        require(screen.vehicle_key(name) == screen.vehicle_key(before.title), "奖励车型与原局不符")
                    if (observed == previous and stable_control((last_frame, self.frame),
                                                                (pos[1]-12, pos[0]-38, 76, 24))):
                        self.save()
                        self.check()
                        with continued.open("x", encoding="utf8") as handle:
                            handle.write(self.log.name)
                        self.tap(*pos, "prize")
                        break
                    previous, last_frame = observed, self.frame.copy()
                else:
                    raise RuntimeError("图纸奖励尚未稳定，未点继续")
            # Even a retry after a crash is read-only once the marker exists.
            last = None
            switched = False
            for _ in range(22):
                self.read(.60)
                self.check()
                if cup and fresh and not switched and self.hub_button() and self.ranking():
                    self._show_solo_rewards()
                    switched = True
                after = self.observe_hub()
                if after is not None and last == after:
                    self.save()
                    self.record("hub", **asdict(after))
                    return after
                last = after
            raise RuntimeError("未确认回到原赛事，未重复点击")
        finally:
            if hidden:
                stealth(False)

    def observe_hub(self):
        self.hub_issue = "没有确认活动标题、单人奖励和比赛按钮"
        if not self.hub_button() or self.ranking():
            return None
        price = screen.ticket_cost(self.frame, self.directory)
        amount = self.current_tickets()
        balance = read_balances(self.frame, self.rows)
        if not price or amount is None or balance is None:
            missing = [field for field, failed in (("单场票价", not price), ("剩余票数", amount is None),
                                                    ("蓝币或金币余额", balance is None)) if failed]
            self.hub_issue = "、".join(missing) + "不可读"
            return None
        if (not self.hunt and price != 1) or (self.hunt and price not in (1, 2)):
            self.hub_issue = f"单场票价不在允许范围（{price} 票）"
            return None
        issues = []
        goals = () if self.hunt else screen.cup_goals(
            self.frame, self.rows, self.directory, self.vehicles, self.grade, issues=issues,
            reread=lambda roi: self.reader.read(self.ctx, self.frame, roi))
        if not self.hunt and not goals:
            self.hub_issue = "、".join(issues) or "没有读到指定车蓝币任务"
            return None
        self.safe(cup=True)
        self.hub_issue = "活动、票数、余额或进度连续两次读取不一致"
        return Hub(self.title(), price, amount, balance, goals)

    def verified_car(self):
        """Native car identity snapshot (including four performance figures and the exact verified frame)."""
        ready = getattr(self, "ready", None)
        shown = getattr(self, "car_frame", None)
        if shown is None:
            shown = getattr(self, "frame", None)
        return dict(
            figures=getattr(ready, "figures", None) if ready else getattr(self, "car_figures", None),
            rating=getattr(ready, "rating", None) if ready else None,
            capacity=getattr(ready, "capacity", None) if ready else None,
            fuel=getattr(ready, "fuel", None) if ready else None,
            tickets=getattr(ready, "tickets", None) if ready else None,
            price=getattr(getattr(self, "base", None), "price", None),
            shown=shown,
            day=getattr(self, "verified_day", None),
        )

    def stable_hub(self, *, steady=2, on_hub=None):
        need = max(2, int(steady))
        previous = prev_start = shifted = None
        streak = 0
        for attempt in range(9 if need <= 2 else 9 + (need - 2) * 2):
            if attempt:
                self.read(.42)
            if self.hub_button() and self.ranking():
                require(attempt < 2, "排名奖励无法切换到单人奖励")
                self._show_solo_rewards()
            hub = self.observe_hub()
            start_at = getattr(self, "captured_start_at", None)
            done_at = getattr(self, "captured_at", None)
            if start_at is None:
                start_at = done_at
            if on_hub is not None:
                on_hub(hub, start_at, done_at)
            if getattr(self, "_frame_valid", True) is False:
                previous, streak, prev_start = None, 0, None
                continue
            gap = (prev_start is not None and done_at is not None and done_at - prev_start > 5.0)
            if hub and hub == previous and not gap:
                streak += 1
            elif hub:
                previous, streak = hub, 1
            else:
                previous, streak = None, 0
            prev_start = start_at if hub else None
            if hub and streak >= 2:
                self.event = hub.title
                badges = screen.hunt_badges(self.frame, self.rows) if self.hunt else {}
                if (self.hunt and not shifted and hub.title == screen.MACH and attempt < 5
                        and len(badges) == 1
                        and screen.hunt_pack_at(self.rows, *self._pt((1111, 276), "left", "center"), size=(270, 53))
                        and all("使用" in screen.text_in(self.rows, self._bounds((x, 511, x+288, 578), "left", "center"))
                                for x in (80, 380, 680))):
                    # The repeatable packs sit to the right of the three
                    # one-off vehicle missions. Never touch an information icon.
                    shifted = hub
                    self.swipe(self._pt((1095, 368), "center", "center"),
                               self._pt((272, 368), "center", "center"), 625)
                    previous, streak, prev_start = None, 0, None
                    continue
                if streak < need:
                    continue
                if shifted:
                    require(hub.title == shifted.title and hub.price == shifted.price
                            and hub.balance == shifted.balance and shifted.tickets <= hub.tickets <= shifted.tickets+1,
                            "查看寻车包后赛事状态变化")
                self.verified_day = game_date().isoformat()
                if getattr(self.args, "evidence", False):
                    self.save()
                self.record("hub", **asdict(hub), schedule=screen.rotation(self.grade, hub.goals))
                if self.hunt:
                    self.record("hunt_badges", visible=badges)
                    # Pack conditions cannot establish vehicle blueprint progress.
                    self.record("hunt_progress", car=hub.title, blueprints=None, target=None,
                                source="unobserved")
                    if badges and (getattr(self, "race_time", None) or not self.racing):
                        missing = "、".join(label for label, done in badges.items() if not done)
                        self.note(f"可见寻车包条件已达成 {sum(badges.values())}/{len(badges)}"
                                  + (f"，未达成 {missing}" if missing else ""))
                return hub
            if (not hub and not self.hunt and self.hub_button() and attempt in (1, 4)
                    and "蓝币" not in self.text and "最佳用时" in self.text):
                self.safe(cup=True)
                self.swipe(self._pt((242, 402), "center", "center"),
                           self._pt((1110, 402), "center", "center"))
                previous, streak, prev_start = None, 0, None
        raise SessionFault(f"{self.label} · {self.hub_issue} · 帧 {self.n}", "transient")

    def car_list(self):
        return self.garage_visible() and "车辆选择" in self.text

    def guard_garage_list(self, *, after_swipe):
        self.safe()
        require(self.car_list(), "garage_reset_unverified")

    def available(self, goals):
        if self.hunt:
            return [self.event]
        pending = [g.car for g in goals if g.pending and g.car not in self.skipped]
        # Try the other cars in this class first. In particular, a ticket
        # shortage for a deferred retry must not trigger a paid refill.
        return [car for car in pending if car not in self.retry_due] or pending

    def cup_outcome(self, before, won):
        car = self.ready.car
        if car in self.retry_due:
            self.retry_due.remove(car)
            self.retried.add(car)
        if won:
            return
        prior_win = any(g.car == car and g.done > 0 for g in before.goals)
        close = self.gap_ms is not None and 0 < self.gap_ms <= 1500
        eligible = (getattr(self.args, "retry_close", False) and self.remaining
                    and car not in self.retried and (prior_win or close)
                    and not self.map_misses and not self.map_conflict)
        self.record("cup_loss", car=car, gap_ms=self.gap_ms, prior_win=prior_win,
                    retry=bool(eligible), remaining=self.remaining)
        if eligible:
            self.retry_due.add(car)
            why = "这辆车赢过" if prior_win else f"距第一名 {self.gap_ms/1000:.3f} 秒"
            self.note(f"{car} · {why}，本级其他车跑完后用余票再试一次")
        else:
            self.skipped.add(car)
            self.note(f"{car} 未获胜，本轮跳过该车，检查其他指定车")

    def find_car(self, goals):
        """Inspect only fueled cards. Re-read their positions after each swipe."""
        allowed = self.available(goals)
        require(allowed, "没有未完成的指定车任务")
        last = getattr(self, "ready", None)
        try_neighbor = not self.hunt and last and last.car in allowed and last.fuel > 1
        self.safe(cup=True)
        require(self.observe_hub() == self.base, "进入选车前赛事发生变化")
        self.tap(*self.hub_button(), "打开车辆选择")
        self.read(2.)
        for _ in range(5):
            if self.car_list():
                break
            if "性能分" in self.text and "开始" in self.text:
                # Some events skip the list. The same final identity check applies.
                if self.hunt:
                    return self.event
                return next((name for name in allowed if screen.verified_name(
                    self.frame, self.rows, self.directory, name, self.vehicles)), None)
            self.read(.4)
        previous = None
        reversed_once = False
        unstable = 0
        single = False
        if self.hunt and self.car_list() and getattr(self.args, "hunt_highest", False):
            from .engine.car_picker.hunt_picker import pick_highest_hunt_car
            return pick_highest_hunt_car(self)
        if last is None and self.car_list():
            self.safe()
            self.garage_filter_used = False
            single = screen.single_target(self.frame, self.rows, allowed, self.vehicles)
            if not single:
                self.reset_garage(event_balance=self.base.balance)
        for step in range(64):
            self.safe()
            require(self.car_list(), "车辆列表未出现或已变化")
            require(read_balances(self.frame, self.rows) == self.base.balance, "选车时余额不一致")
            cards = screen.fueled_cards(self.frame, self.rows)
            self.record("cards", page=step, visible=[card.title for card in cards])
            moved = False
            for car in allowed:
                point = screen.candidate(self.frame, self.rows, car, self.hunt, self.vehicles)
                if not point:
                    continue
                first = self.frame.copy() if single else None
                self.read(.18)
                self.safe()
                if single:
                    from .car_slots import stationary
                    require(stationary(first, self.frame)
                            and screen.single_target(self.frame, self.rows, [car], self.vehicles),
                            "garage_reset_unverified")
                again = screen.candidate(self.frame, self.rows, car, self.hunt, self.vehicles)
                require(self.car_list(), "复核时已离开车辆列表")
                if not again or abs(point.x-again.x) > 4 or point.y != again.y:
                    moved = True
                    break
                require(read_balances(self.frame, self.rows) == self.base.balance, "车辆复核时余额变化")
                if getattr(self.args, "evidence", False):
                    self.save()
                self.tap(again.x, again.y, "查看 "+car)
                self.read(2.15)
                self._await_score_label(car)
                return car
            if moved and unstable < 3:
                unstable += 1
                self.read(.32)
                continue
            unstable = 0
            if try_neighbor:
                # After a win the list sometimes reopens one page past the car.
                # Try its left neighbor first. Do not reuse a previous tap position.
                self.record("check_neighbor", car=last.car)
                self.swipe(self._pt((254, 311), "center", "center"),
                           self._pt((1001, 311), "center", "center"), 620)
                try_neighbor = False
                continue
            bx0, by0, bx1, by1 = self._bounds((72, 215, 1215, 655), "stretch", "center")
            body = self.frame[by0:by1, bx0:bx1]
            if previous is not None and body.shape == previous.shape and cv2.absdiff(body, previous).mean() < 4:
                if reversed_once:
                    break
                reversed_once = True
                previous = None
            else:
                previous = body.copy()
            # Hunts prefer high-end trial cards. Cup cars may be near the
            # beginning even if the list reopens far past the previous pick.
            if reversed_once == self.hunt:
                self.swipe(self._pt((254, 311), "center", "center"),
                           self._pt((1001, 311), "center", "center"), 620)
            else:
                self.swipe(self._pt((1001, 311), "center", "center"),
                           self._pt((254, 311), "center", "center"), 620)
        return None

    def _await_score_label(self, car):
        """Never drive from a localized correction. Reacquire the original page twice."""
        from .mp_detail_match import detail_score_field
        from .screen_risk import clean_pair
        from .vision import stable_control
        from .viewport import snapshot_canvas

        from .screen_evidence import merged
        text = merged(self.rows)
        if "性能分" in text or "TOUCHDRIVE" not in text.upper():
            return
        rating = screen.merged_score_hint(self.frame, self.rows, car, self.vehicles, self.directory,
                                          lambda roi: self._detail_crop(roi, "性能分"))
        if not rating:
            return
        before = read_balances(self.frame, self.rows), self.current_tickets(detail=True)
        require(before == (self.base.balance, self.base.tickets), "性能分复读前票数或余额不符")
        self.record("score_label_recheck", frame=self.n, car=car)
        previous = None

        def observe(delay):
            nonlocal previous
            self.read(delay)
            self.safe()
            require((read_balances(self.frame, self.rows), self.current_tickets(detail=True)) == before,
                    "复核性能分时余额或票数变化")
            value = detail_score_field(self.frame, self.rows)
            if not value:
                previous = None
                return None
            require(value == (rating,) and "性能分" in self.text and "TOUCHDRIVE" in self.text.upper()
                    and screen.verified_name(self.frame, self.rows, self.directory, car, self.vehicles) == rating,
                    "性能分或车型复核不一致")
            x, y, w, h = self._roi((834, 104, 211, 62), "right", "top")
            if previous is not None:
                require(stable_control((previous, self.frame), (y, x, w, h)), "性能分仍在变化")
            previous = snapshot_canvas(self.frame)
            return True

        require(clean_pair(observe, interval=.45, attempts=4), "未连续确认车型和性能分")

    def _detail_read(self, roi, anchor, vertical, field):
        return self._detail_crop(self._roi(roi, anchor, vertical), field)

    def _detail_crop(self, roi, field):
        words = self.reader.read(self.ctx, self.frame, roi)
        text = spend_text(words, frame=self.frame)
        require(not (SPEND.search(text) or CRITICAL.search(text) or PRICE_OR_CONFIRMATION.search(text)),
                f"{field}复读遇到风险提示")
        return words

    def _detail_rating(self, car):
        from .mp_detail_match import Nameplate
        words = self.rows
        plate = Nameplate.read(words, frame=self.frame)
        if not plate.rating and not plate.conflict:
            # A narrow final "1" can disappear from a four-digit rating.
            # Never synthesize the missing digit, or overrule a conflicting read.
            detail = self._detail_read((834, 104, 211, 62), "right", "top", "性能分")
            strong = [r for r in detail if r.get("confidence", 0) >= .91]
            reread = Nameplate.read(strong, frame=self.frame)
            value = None if reread.conflict else reread.rating
            fragments = [t.split("/")[0].replace(",", "") for _, _, t in
                         screen.region(words, self._bounds((840, 127, 1042, 161), "right", "top"), 0) if re.fullmatch(r"[\d,]+(?:/[\d,]+)?", t)]
            if value and all(str(value).startswith(t) for t in fragments):
                words = words + strong
        rating = screen.verified_name(self.frame, words, self.directory, car, self.vehicles)
        if not rating:
            known = len(self.plate_proof.slices)
            rating = self.plate_proof.prove(words, car, self.vehicles, frame=self.frame)
            if len(self.plate_proof.slices) > known:
                self.record("plate_slices", frame=self.n, parts=sorted(self.plate_proof.slices),
                            proved=self.plate_proof.proved)
                if getattr(self.args, "evidence", False):
                    self.save()
        return rating

    def _fuel_rows(self, detail):
        from .detail_fuel_italic import detail_fuel_or_italic_rows
        if self.match("full6", self._bounds((500, 630, 595, 696), "center", "bottom"), .993):
            box = self._roi((519, 647, 52, 33), "center", "bottom")
            return [dict(text="6/6", confidence=1., box=list(box))]
        return detail_fuel_or_italic_rows(self.frame, self.rows, detail,
                                          lambda roi: self._detail_crop(roi, "油量"))

    def _start_reading(self, rows):
        det = screen.start_status(self.frame, rows, self.directory, self.base.price)
        return (self.base.price, det, False) if det is not None else None

    def observe_detail(self, car):
        observed = self._verified_car_detail(car)
        return observed[0] if observed is not None else None

    def _verified_car_detail(self, car):
        """Daily and seasonal events share all evidence except their ticket and free-trial rules."""
        self.empty_reading = None
        self.safe()
        if "性能分" not in self.text or "TOUCHDRIVE" not in self.text.upper():
            self.detail_issue = "未进入可识别的车辆详情"
            self.record("detail_unreadable", frame=self.n, field=self.detail_issue)
            return None
        rating = self._detail_rating(car)
        parsed = self._start_reading(self.rows)
        if parsed is not None:
            cost, det, unlimited = parsed
            if not det.blocked_reason and not unlimited and det.fuel_cur is None:
                # Keep the original words so a second conflicting reading remains a veto.
                parsed = self._start_reading(self.rows + self._fuel_rows(det))
        cost, det, unlimited = parsed if parsed is not None else (None, None, False)
        tickets = self.current_tickets(detail=True)
        balance = read_balances(self.frame, self.rows)
        missing = []
        if not rating:
            missing.append("车名或性能分")
        if not det or cost is None:
            missing.append("开赛按钮或单场票价")
        else:
            if det.blocked_reason or not det.playable:
                missing.append(f"车辆可用状态（{det.blocked_reason or '不可开赛'}）")
            if not det.touchdrive_on:
                missing.append("智能操作")
            if not det.fuel_cur or not det.fuel_max or not 0 < det.fuel_cur <= det.fuel_max <= 12:
                missing.append("剩余油量")
        if tickets is None:
            missing.append("剩余票数")
        if balance is None and not hasattr(self, "season_kind"):
            missing.append("余额")
        if (self.hunt and rating and det and not det.blocked_reason and det.touchdrive_on
                and det.fuel_cur == 0 and det.fuel_max and (hasattr(self, "season_kind") or balance == self.base.balance)
                and tickets is not None and self.base.tickets <= tickets <= self.base.tickets+1):
            # Some events open a single car directly, without a list to filter.
            # A verified empty tank can end the task, never authorize a start.
            self.empty_reading = Ready(car, rating, 0, det.fuel_max, tickets)
        if missing:
            self.detail_issue = "、".join(missing) + "未确认"
            self.record("detail_unreadable", frame=self.n, rating=rating,
                        plate=screen.text_in(self.rows, self._bounds((168, 104, 453, 163)), .5),
                        cost=cost, unlimited=unlimited,
                        tickets=tickets, balance_read=bool(balance), field=self.detail_issue,
                        detail=det.to_dict() if det else None)
            return None
        require(hasattr(self, "season_kind") or balance == self.base.balance, "开赛前蓝币或金币与赛事页不符", kind="wallet")
        require(self.base.tickets <= tickets <= self.base.tickets+1, "票数与赛事页不符")
        self.detail_issue = "车辆详情连续两次读取不一致"
        figures = read_performance_figures(self.frame, self.rows)
        return Ready(car, rating, det.fuel_cur, det.fuel_max, tickets, figures=figures), cost, unlimited

    def verify_car(self, car):
        self.plate_proof = screen.ScrollingTitle()
        prev = None
        last_empty = None
        for step in range(getattr(self, "detail_reads", 23)):
            if step:
                self.read(.38)
            ready = self.observe_detail(car)
            empty = getattr(self, "empty_reading", None)
            if self.hunt and empty and empty == last_empty and not ready:
                self.hunt_resources.verify_detail(empty, empty=True)
                self.record("hunt_empty", car=car, capacity=empty.capacity, tickets=empty.tickets, frame=self.n)
                self.note(f"{car} · 已复核油量 0/{empty.capacity}，不买油")
                self.ready = None
                return False
            last_empty = empty
            if ready and ready == prev:
                if self.hunt:
                    self.hunt_resources.verify_detail(ready)
                    previous = self.hunt_resources.previous
                    self.record("hunt_resources", car=ready.car, fuel=ready.fuel, capacity=ready.capacity,
                                previous_start_fuel=previous.fuel if previous else None,
                                tickets=ready.tickets, price=self.base.price, frame=self.n)
                self.ready = ready
                if getattr(self.args, "evidence", False):
                    self.save()
                self.car_detail = dict(vehicle_title=car, rating=ready.rating)
                self.fuel_detail = dict(fuel_cur=ready.fuel, fuel_max=ready.capacity)
                self.car_figures = ready.figures
                self.car_frame = self.frame
                self.verified_day = game_date().isoformat()
                self.note(f"{car} · {ready.rating} 分 · 油 {ready.fuel}/{ready.capacity} · "
                          f"票 {ready.tickets}/10 · 单场 {self.base.price} 票")
                return True
            prev = ready
        raise SessionFault(f"{self.label} · {car} · {self.detail_issue} · 帧 {self.n}", "transient")

    def changed_refill_hub(self, before):
        raise SessionFault("补票前赛事或票数变化", "transient")

    def refill_tickets(self):
        self.refill.check()
        before = self.base
        require(self.racing and self.remaining > 0 and before.tickets < before.price, "无需补票")
        previous = getattr(self, "ready", None)
        available = self.available(before.goals)
        if self.hunt or not (previous and previous.car in available and previous.fuel > 1):
            # Starting at zero, or changing cars: verify the fuel before buying tickets.
            car = self.find_car(before.goals)
            if not car:
                return False
            require(car in available, "未找到可用车辆，未买票")
            if not self.verify_car(car):
                return False
            self.home_to_gallery()
            self.base = self.stable_hub()
            if self.base.tickets >= self.base.price:
                return True
            if self.base != before:
                # Abandon this check before even opening a quote.
                return self.changed_refill_hub(before)
        self.read(.2)
        require(self.observe_hub() == before, "补票前赛事或票数变化")
        plus = screen.match(self.frame, self.directory, "refill_plus", self._bounds((1160, 82, 1250, 135), "right", "top"), .97)
        require(plus, "活动票补充入口未确认")
        self.tap(*plus, "查看活动票报价")
        last = None
        for attempt in range(6):
            self.read(1.25 if not attempt else .26)
            price_roi = self._roi((250, 460, 100, 80), "center", "center")
            prices = self.reader.read(self.ctx, self.frame, price_roi)
            quote = parse_quote(self.frame, self.rows, prices, self.directory)
            if getattr(self.args, "evidence", False):
                self.record("refill_read", frame=self.n, validated=bool(quote),
                            price_ocr=screen.text_in(prices, self._bounds((250, 460, 350, 540), "center", "center"), .6))
            if quote:
                require(allows(before, quote), "活动票价格、数量或余额与预期不符")
                if last == quote:
                    break
            last = quote
        else:
            raise SessionFault("没有连续确认左侧蓝币补满选项，未扣款", "spending")
        if getattr(self.args, "evidence", False):
            self.save()
        self.check()
        path = self.refill.reserve(before, quote)
        self.record("refill_reserved", price=quote.price, quantity=10-quote.tickets, receipt=path.name)
        self.tap(*self._pt((269, 503), "center", "center"), f"左侧补满活动票 · {quote.price} 蓝币")
        self.read(2.2)
        self.complete_refill(path, before, quote)
        return True

    def complete_refill(self, path, before, quote):
        last = None
        for attempt in range(10):
            if attempt:
                self.read(.41)
            if self.hub_button():
                break
            pos = full_notice(self.frame, self.rows, self.directory, quote)
            if pos and pos == last:
                if getattr(self.args, "evidence", False):
                    self.save()
                self.tap(*pos, "关闭票券已满提示")
                self.read(.8)
                break
            last = pos
        else:
            raise SessionFault("未确认满票提示和扣款，保留账本，禁止重复补票", "wallet")
        after = self.stable_hub()
        self.refill.confirm(path, before, after, quote)
        if self.hunt:
            self.hunt_resources.reset_tickets()
            self.hunt_resources.observe_tickets(after.tickets)
        self.base = after
        self.note(f"活动票已补满，核对扣款 {quote.price} 蓝币")

    def resume_refill(self):
        if "补充票券" not in self.text or "票券已满" not in self.text:
            return
        pending = list(self.refill.pending())
        require(len(pending) == 1, "没有唯一的待核对补票记录，请核对票券和余额")
        path = pending[0]
        data = json.loads(path.read_bytes()).get("hub")
        require(data, "待核对补票记录缺少赛前凭据")
        before = Hub(data["title"], data["price"], data["tickets"], tuple(data["balance"]),
                     tuple(screen.Goal(**g) for g in data["goals"]))
        if self.args.event == "cups" and before.title in tuple(screen.GRADES):
            self.grade = before.title
        require(self.wanted(before.title), "待核对的票券不属于当前赛事")
        quote = self.refill.resume(path, before)
        require(full_notice(self.frame, self.rows, self.directory, quote), "票券提示与账本不一致")
        self.complete_refill(path, before, quote)

    def _launch_observation(self):
        return self.observe_detail(self.ready.car)

    def authorize_start(self):
        """A daily mode can reserve its single attempt after the final detail read."""

    def start_race(self):
        require(self.racing and self.remaining > 0, "本轮未授权开赛")
        if getattr(self, "reject_stale_hud", False):
            from .td_race_adapter import check_drive_capture
            check_drive_capture(self.ctx, self.reader.capture, self.record)
        for _ in range(getattr(self,"start_reads",10 if self.plate_proof.proved else 5)):
            self.read(.12)
            current = self._launch_observation()
            if current:
                break
        if self.hunt and current and current != self.ready:
            # A natural recovery between the stable detail and the tap is
            # possible. Re-read it independently, keeping all identity checks.
            require((current.car, current.rating, current.capacity) ==
                    (self.ready.car, self.ready.rating, self.ready.capacity)
                    and current.fuel >= self.ready.fuel
                    and self.ready.tickets <= current.tickets <= self.ready.tickets+1,
                    "寻车开赛前车辆、油量或票数异常")
            self.read(.35)
            require(self._launch_observation() == current, "寻车开赛前票油复核不一致")
            self.hunt_resources.verify_detail(current)
            self.ready = current
            self.fuel_detail = dict(fuel_cur=current.fuel, fuel_max=current.capacity)
            self.record("hunt_start_recheck", fuel=current.fuel, tickets=current.tickets, frame=self.n)
        require(current == self.ready, "开赛前最后复核不一致")
        require(self.ready.tickets >= self.base.price, "活动票不足")
        self.authorize_start()
        if getattr(self.ctx, "storage", None) is not None:
            require(not self.refill.enabled and (getattr(self, "unlimited_fuel", False) or self.ready.fuel > 0), "仅用现有票油")
            require(not getattr(self.ctx, "event_start_attempted", False), "本轮已尝试发车，禁止重试")
            self.ctx.event_start_attempted = True
            self.record("authorized_start", price=self.base.price, tickets=self.ready.tickets,
                        balance=self.base.balance, car=self.ready.car, fuel=self.ready.fuel,
                        unlimited_fuel=getattr(self, "unlimited_fuel", False))
        self.remaining -= 1
        self.tap(*self._pt((1060, 650), "right", "bottom"), f"开赛 {self.ready.car} · {self.base.price} 票")

    def loading_lines(self):
        lines = super().loading_lines()
        if not self.hunt and any(screen.compact(line) == "城市穿梭" for line in lines):
            city = screen.cup_loading_city(self.frame, self.rows, self.directory, self.grade)
            if city:
                self.record("loading_city", frame=self.n, city=city, source="cup_background")
                lines.append(city)
        return lines

    def usable_track(self, actual):
        # Scouted plans are local trial candidates only. No edits to the route library.
        return actual.get("status") in ("verified_live", "scouted") and self.map_source == "loading_ocr"

    def bind_map(self, expected):
        plan = super().bind_map(expected)
        self.variant = None
        if self.hunt:
            local = hunt_drift_plan(plan, self.ready.car, self.ready.rating)
            if local is not plan:
                self.variant = "hunt_mach_3097_drift_500"
                self.record("hunt_strategy", variant=self.variant)
            return local
        hint = screen.rotation(self.grade, self.base.goals)
        if hint and plan:
            self.record("cup_map", expected=hint, actual=plan["track"],
                        matches=hint in (plan["track"], *plan.get("aliases", ())))
        return plan

    def hub(self):
        # The game flashes the hub before opening event packs. Do not hand
        # control back to car selection until it persists beyond that flash.
        if not self.hub_button() or "红币" in self.text or "额外图纸" in self.text:
            self.hub_frames = 0
            return False
        self.hub_frames += 1
        return self.hub_frames >= 3

    def stable_hub_balance(self, before=None, *, steady=2, on_balance=None):
        on_hub = (lambda hub, start, done: on_balance(hub and hub.balance, start, done)) if on_balance else None
        self.after = self.stable_hub(steady=steady, on_hub=on_hub)
        return self.after.balance

    def recheck_receipt(self):
        if getattr(self.args, "evidence", False):
            self.save()
        super().recheck_receipt()
        if not self.hunt and self.ready and "比赛结果" in self.text:
            result = self.existing_result()
            if result and result[0] == self.ready.car:
                self.gap_ms = result_gap_ms(self.rows, result[1], frame=self.frame)

    def existing_result(self):
        """A standalone solo result must identify the player's car and exact time."""
        race_time = solo_time(self.text)
        if not race_time or not all(t in self.text for t in ("比赛结果", "排名", "车名", "时间", "隐藏")):
            return None
        if not self.button("继续", self._bounds((885, 605, 1225, 708), "right", "bottom")):
            return None
        times = [y for y, _, t in screen.region(self.rows, self._bounds((997, 181, 1244, 590), "right", "center"), .86)
                 if t == race_time]
        if len(times) != 1:
            return None
        y = int(times[0])
        dx_c = int(round(self.layout().x_to_canvas(370, "center") - 370))
        from .vision import control_pixels
        marker = control_pixels(self.frame, self.frame[y-9:y+9, 370+dx_c:500+dx_c])
        if (marker.min(axis=2) > 198).mean() < .8:
            return None
        name = screen.text_in(self.rows, (521+dx_c, y-18, 984+dx_c, y+19))
        grade = None if self.hunt or self.grade == "cups" else self.grade
        car = screen.identify(name, self.vehicles, grade)
        return (car, race_time) if car else None

    def recover_result(self):
        first = self.existing_result()
        if not first:
            return
        self.safe()
        self.read(.28)
        self.safe()
        require(self.existing_result() == first, "单人结算页变化，未继续")
        self.note(f"接续单人结算 · {first[0]} · {first[1]}")
        self.race_time = first[1]
        self.hub_frames = 0
        self.settle(None)
        self.base = self.after

    def race(self, number, before):
        started = time.monotonic()
        self.hub_frames = 0
        self.gap_ms = None
        self.tape = self.race_time = self.after = None
        self.summary = {}
        checked = None
        try:
            require(self.drive(None), "未确认抵达结算页，停止下一场")
            self.settle(before.balance)
            from dataclasses import replace
            net = replace(self.after, balance=self.without_hall(self.after.balance))
            won, earned = verify_receipt(before, net, self.ready)
            if self.hunt:
                self.hunt_resources.settled(self.ready, self.after)
            checked = self.after.balance
            receipt = dict(round=number, title=before.title, car=self.ready.car, time=self.race_time,
                           tickets_used=before.price, tickets_left=self.after.tickets,
                           cup_win=None if self.hunt else won, tokens=earned,
                           retry=self.ready.car in self.retry_due, gap_ms=self.gap_ms)
            self.record("race_receipt", balance=self.after.balance, coins=net.balance[1]-before.balance[1], **receipt)
            self.receipts.append(receipt)
            self.controls.settled(self.bound_map.get("track"))
            if self.controls.report:
                self.record("drive_check", **self.controls.report)
            self.base = self.after
            self.note(f"{self.ready.car} · {self.race_time or '成绩未读到'} · 剩余 {self.after.tickets} 票"
                      + ("" if self.hunt else f" · 蓝币 +{earned}"))
            if not self.hunt:
                self.cup_outcome(before, won)
            if self.map_conflict or self.map_misses:
                reason = "赛道与上一局冲突" if self.map_conflict else "赛道未能连续确认"
                raise RuntimeError(f"{self.label} · {reason}，本局已结算，暂停下一局")
            return True
        finally:
            if self.tape is not None and not stopping(self.ctx):
                self.tape.settings.update(event=self.event, tickets_used=before.price)
                if self.variant:
                    self.tape.settings["route_variant"] = self.variant
                self.store_tape(number, self.bound_map, before.balance, checked, started)

    def play(self):
        self.read()
        if self.args.mode == "inspect":
            self.save()
            return True
        if self.args.mode == "claim":
            from .daily_event_claims import collect
            return collect(self)
        self.resume_refill()
        if self.available_only or self.wait_recovery:
            require(not any(self.refill.pending()), "上次活动票扣款待核对，未继续使用活动票")
        if self.available_only:
            self.note("仅用现有活动票和燃油，票不足就继续下一项，不买票、不买油")
        if self.wait_recovery:
            self.note("寻车等自然恢复，累计最多等 60 分钟。不会买票、买油，停止任务可取消等待")
        if self.args.event != "cups":
            # The floating capsule can cover the title of a previous receipt.
            stealth = getattr(self.ctx, "set_overlay_stealth", None)
            hidden = callable(stealth) and stealth(True)
            try:
                if hidden:
                    self.read(.08)
                self.recover_result()
            finally:
                if hidden:
                    stealth(False)
        if getattr(self.args, "claim_old", False):
            folder = self.log / "old-rankings"
            folder.mkdir()
            old = SimpleNamespace(event="cups", mode="claim", rounds=0, refill=False,
                                  stop_file=self.stop_file, evidence=getattr(self.args, "evidence", False))
            self.check()
            require(run(self.ctx, self.root, folder, old), "检查每日旧奖励未完成")
            self.check()
            self.base = None
            self.read()
        self.remaining = self.args.rounds
        if self.racing:
            from .drive_recovery import DriveSession
            from . import race_controller, td_race_adapter
            from .training_tape import _PROGRAM
            self.prepare_tracks()
            self.record("runtime_loaded", driver_sha256_16=_PROGRAM.get("driver_sha256_16"),
                        strategy_file_sha256=self.track_digest,
                        modules=[race_controller.__name__, td_race_adapter.__name__])
            self.controls = DriveSession(self.ctx, self.root, "寻车赛事" if self.hunt else "杯赛蓝币", self.reader.capture,
                                         self.control_rows, time.sleep, self.check)
        progress = {}
        for grade in (screen.GRADES if self.args.event == "cups" else (self.args.event,)):
            if self.racing and not self.remaining:
                break
            self.grade = grade
            self.label = "寻车赛事" if self.hunt else grade+"级杯"
            self.event = self.last_map = self.ready = None
            self.map_misses = 0
            if self.available_only and self.base and self.base.tickets == 0:
                self.note("活动票已用完，继续下一项")
                break
            skipped = self.navigate(allow_skip=True) if self.available_only else self.navigate()
            if skipped == "no_tickets":
                break
            if skipped == "unavailable":
                continue
            current = self.stable_hub()
            if self.base:
                require(current.balance == self.base.balance, "切换杯赛后余额变化")
            self.base = current
            if self.hunt:
                self.hunt_resources.observe_tickets(current.tickets)
            advance = self.play_event()
            if not self.hunt:
                goals = self.base.goals
                progress[grade] = [sum(g.done for g in goals), sum(g.total for g in goals)]
            if not advance:
                break
        if self.receipts or self.args.mode == "find":
            self.report_totals(progress)
        if self.available_only:
            self.finish_available()
        return True

    def report_totals(self, progress):
        # Receipts exclude pre-existing wins, claims and natural ticket recovery.
        count = len(self.receipts)
        tickets = sum(r["tickets_used"] for r in self.receipts)
        tokens = sum(r["tokens"] for r in self.receipts)
        wins = sum(r["cup_win"] is True for r in self.receipts)
        retries = sum(r["retry"] for r in self.receipts)
        self.record("event_totals", rounds=count, tickets_used=tickets, tickets_left=self.base.tickets,
                    cup_wins=wins, retries=retries, tokens=tokens, progress=progress)
        if self.hunt:
            self.note(f"{self.base.title} · 本次结算 {count} 场 · 用票 {tickets} 张 · 剩余 {self.base.tickets} 张")
            return
        self.label = "杯赛蓝币"
        current = "  ".join(f"{grade} {done}/{total}" for grade, (done, total) in progress.items())
        self.note(f"已检查的级别 · {current}")
        if count:
            self.note(f"本次 {count} 场 {wins} 胜 · 补试 {retries} 场 · 用票 {tickets} 张 · 胜场奖励 +{tokens} 蓝币")

    def recheck_hunt_hub(self, *, after_wait=False):
        """Require two clean readings before stopping, quoting, or resuming after an idle wait."""
        before = self.base
        last = None
        for _ in range(5):
            self.read(.35)
            self.safe()
            require(not any(label in self.text for label in ("已结束", "活动结束", "赛事结束", "结算中")),
                    "寻车活动可能已结束，未继续开赛")
            current = self.observe_hub()
            if current:
                require((current.title, current.price, current.balance, current.goals) ==
                        (before.title, before.price, before.balance, before.goals)
                        and before.tickets <= current.tickets
                        and (after_wait or current.tickets <= before.tickets+1),
                        "寻车余票复核时赛事、票数或余额变化")
                if current == last:
                    self.hunt_resources.observe_tickets(current.tickets, after_wait=after_wait)
                    self.base = current
                    self.record("hunt_ticket_recheck", tickets=current.tickets, price=current.price,
                                missing=max(0, current.price-current.tickets), frame=self.n, after_wait=after_wait)
                    return current
            last = current
        raise RuntimeError("寻车余票未连续确认，未补票或开赛")

    def idle_hunt(self, seconds):
        start = time.monotonic()
        wall = time.time()
        while True:
            self.check()
            remaining = start + seconds - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(.1, remaining))
        require(abs(time.time()-wall-seconds) < 90, "寻车等待超时或系统时间变化，未继续开赛")

    def wait_for_hunt(self, *, fuel=False):
        """Opt-in foreground wait. Return to selection only after verifying the same live event."""
        if not self.wait_recovery:
            return False
        from .player_workflow import stage
        self.check()
        require(self.remaining > 0 and not self.refill.enabled, "寻车等待配置异常")
        state = self.hunt_resources
        grade = next((v["class"] for v in self.vehicles if v["title"] == self.event), None)
        if fuel:
            # A missing, locked or unidentified car is not evidence of fuel depletion.
            if not state.empty and not (state.previous and state.previous.fuel == 1):
                return False
            self.home_to_gallery()
            self.recheck_hunt_hub()
        delay = state.delay(self.base, grade, fuel=fuel)
        reason = "燃油" if fuel else "活动票"
        if not delay:
            self.note(f"未安排更多{reason}复查，本次已等待 {state.waited//60} 分钟")
            return False
        require(not any(self.refill.pending()), "活动票扣款待核对，未等待")
        state.waited += delay
        if fuel:
            state.fuel_checks += 1
        stage(f"寻车等待{reason}自然恢复", evidence="debug/daily_events")
        self.record("hunt_wait", resource="fuel" if fuel else "tickets", grade=grade,
                    delay_seconds=delay, total_seconds=state.waited, tickets=self.base.tickets,
                    recheck_at=int(time.time())+delay, car=self.event)
        self.note(f"{self.event} · {reason}不足，{delay//60} 分钟后复查。停止任务可取消")
        self.idle_hunt(delay)
        self.check()
        require(not any(self.refill.pending()), "等待期间活动票账本变化，未继续开赛")
        current = self.recheck_hunt_hub(after_wait=True)
        if not fuel and current.tickets < current.price:
            self.note(f"等待后仍只有 {current.tickets} 张票，未开赛")
            return False
        return True

    def play_event(self):
        from .player_workflow import stage
        while not self.racing or self.remaining:
            self.check()
            number = self.args.rounds-self.remaining+1
            stage(f"{self.label}第 {number} 场", evidence="debug/daily_events")
            before = self.base
            if not self.hunt:
                self.note("，".join(f"{g.car} {g.done}/{g.total}" for g in before.goals))
                if not any(g.pending for g in before.goals):
                    self.note("指定车蓝币任务已全部完成")
                    return True
                if not self.available(before.goals):
                    self.note("剩余车型本轮已跳过")
                    return True
            if self.args.mode == "find":
                return True
            if self.controls and self.controls.review(*before.balance):
                self.read()
                self.navigate()
                self.base = self.stable_hub()
                require((self.base.title, self.base.price, self.base.goals) ==
                        (before.title, before.price, before.goals)
                        and before.tickets <= self.base.tickets <= before.tickets+1,
                        "复核操控后赛事状态变化")
                self.controls.returned(*self.base.balance)
                before = self.base
            if self.hunt and before.tickets < before.price:
                before = self.recheck_hunt_hub()
            if before.tickets < before.price:
                if self.wait_recovery and self.wait_for_hunt():
                    continue
                if not self.hunt and all(c in self.retry_due for c in self.available(before.goals)):
                    self.note("余票不足，跳过补试，不为补试购票")
                    return True
                if not self.refill.enabled or self.refill.spent:
                    missing = before.price-before.tickets
                    self.note(f"活动票还差 {missing} 张，未购票。按每 10 分钟回 1 张估算，"
                              f"约 {missing*10} 分钟内可再核对" if self.hunt else "活动票不足，未购票")
                    break
                if not self.refill_tickets():
                    self.note("没有可用的目标车，未购票")
                    return True
                before = self.base
            car = self.find_car(before.goals)
            if not car:
                if self.wait_recovery and self.wait_for_hunt(fuel=True):
                    continue
                missing = self.available(before.goals)
                self.note("未找到有油的目标车，本轮跳过 " + "、".join(missing))
                if not self.hunt and self.retry_due:
                    self.skipped.update(missing)
                    if self.available(before.goals):
                        self.home_to_gallery()
                        current = self.stable_hub()
                        require((before.title, before.price, before.balance, before.goals) ==
                                (current.title, current.price, current.balance, current.goals)
                                and before.tickets <= current.tickets <= before.tickets+1,
                                "换车后赛事发生变化，未补试")
                        self.base = current
                        continue
                return True
            if not self.verify_car(car):
                if self.wait_recovery and self.wait_for_hunt(fuel=True):
                    continue
                return True
            if car in self.retry_due:
                self.note(f"{car} · 本轮唯一一次补试，计入总场数")
            if not self.racing:
                self.note("预演完成，停在车辆详情")
                break
            if not self.race(number, before):
                break
        return False



def pending_hunt_reward(records, source):
    """Prove one interrupted hunt from its single ordered chain of game inputs."""
    return _pending_prize(records, source, None)


def pending_cup_reward(records, source, grade):
    require(grade in tuple(screen.GRADES), "无效杯赛")
    return _pending_prize(records, source, grade)


def _pending_prize(records, source, grade):
    error = "找不到唯一可续结算的杯赛完赛记录" if grade else "找不到唯一可续结算的寻车完赛记录"
    require(records and all(isinstance(r, dict) and isinstance(r.get("event"), str) for r in records), error)
    elapsed = [r.get("elapsed") for r in records]
    require(all(type(t) in (float, int) and 0 <= t <= 1800 for t in elapsed)
            and all(a <= b for a, b in zip(elapsed, elapsed[1:])), error)
    events = [r["event"] for r in records]
    require(events.count("authorized_start") == 1, error)
    i = events.index("authorized_start")
    proof = (("hub", "authorized_start", "loading_map", "cup_map") if grade else
             ("hub", "hunt_resources", "authorized_start", "loading_map"))
    proof += ("drive", "time", "tape", "stopped")
    rows = [r for r in records if r["event"] in (*proof, "receipt", "race_receipt")]
    require(tuple(r["event"] for r in rows) == proof, error)
    # Never join a different attempt to this one. Ignore only passive observations
    # between the four expected taps. A new action type must be reviewed first.
    require(not any(r["event"].startswith(("refill", "account_conflict", "reconnect"))
                    or (r["event"] == "tap" and str(r.get("action", "")).startswith(("开赛", "补票", "购")))
                    for r in records[:i]), error)
    sequence = [name for name in events[i:] if name not in
                ("observation", "strategy_bound", "gap", "message", "capture_preflight")]
    expected = ["authorized_start", "tap", "loading_map"] + (["cup_map"] if grade else [])
    require(sequence == expected + ["drive", "time", "tap", "tap", "tap", "tape", "stopped"], error)
    if grade:
        hub, start, loading, schedule, drive, timer, tape, stop = rows
    else:
        hub, resources, start, loading, drive, timer, tape, stop = rows
    # Session.save may append one final evidence frame after the stop record.
    tail = records[events.index("stopped")+1:]
    require(not tail or (len(tail) == 1 and tail[0]["event"] == "observation"
                         and type(stop.get("frame")) is int and tail[0].get("frame") == stop["frame"]), error)
    title = hub.get("title")
    car = start.get("car")
    goals = ()
    if grade:
        raw = hub.get("goals")
        fields = {"car", "done", "total", "tokens"}
        require(title == grade and hub.get("price") == 1 and isinstance(raw, list) and len(raw) == 3
                and all(isinstance(g, dict) and set(g) == fields and isinstance(g["car"], str)
                        and g["car"].strip() and all(type(g[k]) is int for k in fields-{"car"})
                        and 0 <= g["done"] <= g["total"] and min(g["total"],g["tokens"]) > 0 for g in raw), error)
        goals = tuple(screen.Goal(**g) for g in raw)
        require(len({g.car for g in goals}) == 3 and any(g.car == car and g.pending for g in goals)
                and hub.get("schedule") == screen.rotation(grade, goals) == loading.get("track")
                and loading.get("source") == "loading_ocr" and schedule.get("matches") is True
                and schedule.get("expected") == schedule.get("actual") == loading.get("track")
                and all(type(r.get(k)) is int for r in (hub,start) for k in ("price","tickets"))
                and all(start[k] == hub[k] for k in ("price","tickets")), error)
    else:
        require(isinstance(title, str) and title.strip() and title not in tuple(screen.GRADES)
                and title == resources.get("car") == car and hub.get("goals") == [], error)
        require(all(type(row.get(key)) is int and row[key] == hub[key] for row in (hub, resources, start)
                    for key in ("price", "tickets"))
                and type(resources.get("fuel")) is int and start.get("fuel") == resources["fuel"]
                and type(resources.get("capacity")) is int and start["fuel"] <= resources["capacity"], error)
    require(1 <= start["price"] <= 2 and start["price"] <= start["tickets"] <= 10
            and type(start.get("fuel")) is int and start["fuel"] > 0
            and start.get("unlimited_fuel") is False and start.get("balance") == hub.get("balance")
            and all(isinstance(row.get("balance"), list) and len(row["balance"]) == 2
                    and all(type(value) is int and value >= 0 for value in row["balance"])
                    for row in (start, hub)), error)
    actions = [row.get("action") for row in records[i:] if row["event"] == "tap"]
    prefix = "cup" if grade else "hunt"
    require(actions == [f"开赛 {car} · {start['price']} 票", "result", "reward", "decline"]
            and all(isinstance(loading.get(k), str) and loading[k].strip() for k in ("city", "track"))
            and loading.get("conflict") is False and drive.get("status") == "finished_race"
            and drive.get("reason") == "screen:result" and drive.get("track") == loading["city"]+"/"+loading["track"]
            and type(timer.get("seconds")) in (int, float) and 0 < timer["seconds"] < 3600
            and tape.get("settled") is False and tape.get("tape_id") == f"{prefix}-{source}-1"
            and stop.get("reason") == "未确认图纸红币图标或奖励页有其他消费提示", error)
    minutes, ms = divmod(round(timer["seconds"] * 1000), 60000)
    return (Hub(title, hub["price"], hub["tickets"], tuple(hub["balance"]), goals),
            f"{minutes:02d}:{ms//1000:02d}.{ms%1000:03d}")


def verify_receipt(before, after, ready):
    require(after and before.title == after.title and before.price == after.price, "结算返回了不同的赛事")
    expected = ready.tickets-before.price
    require(expected <= after.tickets <= min(10, expected+1), "赛后票数异常")
    earned = after.balance[0]-before.balance[0]
    require(earned >= 0 and after.balance[1] >= before.balance[1], "赛后余额下降，暂停")
    if before.title not in tuple(screen.GRADES):
        require(earned == 0, "寻车赛事蓝币余额变化，请核对")
        return True, earned
    require(len(before.goals) == len(after.goals) == 3, "赛后蓝币任务缺失")
    selected = None
    for old, new in zip(before.goals, after.goals):
        require((old.car, old.total, old.tokens) == (new.car, new.total, new.tokens), "蓝币任务轮换或错位")
        if old.car == ready.car:
            require(old.pending and new.done-old.done in (0, 1), "指定车胜场异常")
            selected = old, new
        else:
            require(new.done == old.done, "其他车辆进度异常")
    require(selected, "开赛车辆不属于本轮蓝币任务")
    old, new = selected
    won = new.done > old.done
    require(earned == (old.tokens if won else 0), "胜场与蓝币实际到账不一致")
    return won, earned


def run(context, root, log, args):
    require(args.event in ("credits", "hunt", "cups", *screen.GRADES), "未知赛事")
    require(args.mode in ("inspect", "find", "preview", "race", "claim"), "未知运行方式")
    if args.mode == "claim":
        require(args.event == "cups" and not getattr(args, "refill", False),
                "领取旧排名奖励不可同时补票或指定赛事")
    require(type(args.rounds) is int and 0 <= args.rounds <= 25
            and (args.mode == "race") == (args.rounds > 0), "局数或运行方式无效")
    require(type(getattr(args, "refill", False)) is bool, "活动票选项无效")
    claim = getattr(args, "claim_old", False)
    require(type(claim) is bool and (not claim or (args.mode == "race" and args.event != "hunt")),
            "只有杯赛实战支持先领取旧排名奖励")
    retry = getattr(args, "retry_close", False)
    require(type(retry) is bool and (not retry or (args.mode == "race" and args.event != "hunt")),
            "只有杯赛实战支持失利补试")
    if args.event == "credits":
        from .daily_credits import DailyCredits
        session = DailyCredits(context, root, log, args)
    else:
        session = DailyEvents(context, root, log, args)
    try:
        return session.play()
    except Exception as exc:
        session.record("stopped", reason=str(exc), frame=session.n, event_title=session.event,
                       task=session.label, mode=args.mode, completed=len(session.receipts),
                       last_verified_car=session.ready.car if getattr(session, "ready", None) else None)
        if not stopping(context) and session.n:
            session.save()
        raise
