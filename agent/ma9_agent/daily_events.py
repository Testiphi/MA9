"""Daily car hunt and class cups. Keep this separate from the zero-ticket loot loop."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
import json
import re
import time

import cv2

from . import daily_event_screen as screen
from .daily_event_tickets import Refill, allows, full_notice, parse_quote
from .daily_loot import Loot, guard_reason, require, solo_time
from .mp_control import stopping, touch_swipe
from .mp_event_screen import _back_arrow
from .mp_stats import parse_top_bar_currencies
from .screen_risk import CRITICAL, SPEND, spend_text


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


class HuntResources:
    """Compare real hunt readings across races. Never authorize a start from a timer."""
    ticket_seconds = 600
    wait_limit = 3600
    # An observation schedule, not a prediction that the tank will be full.
    fuel_check_minutes = {"D": 5, "C": 10, "B": 15, "A": 20, "S": 30, "R": 30}

    def __init__(self):
        self.previous = None
        self.empty = None
        self.waited = self.fuel_checks = 0
        self.reset_tickets()

    def reset_tickets(self):
        self.last_count = None
        self.last_seen = self.next_possible = None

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


def result_gap_ms(rows, time_text):
    """Only the winner's time in the first result row can establish a close loss."""
    def millis(value):
        m = re.fullmatch(r"(\d\d):([0-5]\d)[.:](\d{3})", value)
        if m:
            return (int(m[1])*60 + int(m[2]))*1000 + int(m[3])
    winner = millis(screen.text_in(rows, (997, 185, 1244, 228), .90))
    player = millis(time_text)
    if winner and player and winner <= player:
        return player-winner


def read_balances(frame, rows):
    data = parse_top_bar_currencies(rows, frame=frame)
    if None not in data.values():
        return data["blue_tokens"], data["coins"]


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


def reward_labels(frame, rows, directory, ranked):
    """Exclude only printed reward captions on verified cup pages, never a price."""
    def label(row):
        caption = screen.compact(row["text"])
        if "蓝币" not in caption:
            return False
        x, y, w, h = row["box"]
        if ranked:
            return (caption == "蓝币" and 1000 < x+w/2 < 1070 and w < 65 and h < 40 and
                    261 < y < 602 and any(re.fullmatch(r"\d{1,3}枚", label)
                                           for _, _, label in screen.region(rows, (994, y-30, 1090, y+5))))
        for center in (224, 523, 822):
            earned = screen.earned_card(frame, rows, directory, center)
            if earned and ((caption == f"{earned[1]}蓝币" and abs(x+w/2-center) < 18 and 266 < y+h/2 < 298)
                           or (caption == "蓝币" and abs(x+w/2-center-42) < 12 and 300 < y+h/2 < 322)):
                return True
            if (caption == "蓝币" and abs(x+w/2-center-52) < 22 and 265 <= y+h/2 < 295 and w <= 55 and h < 25
                    and screen.match(frame, directory, "token", (center-78, 277, center+78, 430), .91)):
                return True
        return False
    return [row for row in rows if not label(row)]


def cup_home_evidence(root, frame, rows):
    """Proof for the home control only. Never pass these rows to a racing or spending action."""
    if (frame.shape != (720, 1280, 3) or not _back_arrow(frame)
            or screen.text_in(rows, (668, 164, 1210, 233)) not in ("单人奖励", "单人奖励排名奖励")
            or screen.text_in(rows, (965, 615, 1228, 706), .82) != "比赛"
            or re.search("确认|确定|取消|是否|价格|售价|兑换|放弃|充值|广告|付费|购买|补充票券",
                         "".join(screen.compact(r["text"]) for r in rows))):
        return None
    grade = screen.text_in(rows, (37, 118, 978, 171), .83)
    if not re.fullmatch("[DCBAS]级杯", grade):
        return None
    folder = root/"resource/image/daily_events"
    if not folder.is_dir():
        folder = root/"assets/resource/image/daily_events"
    if not folder.is_dir() or not (root/"data/generated/vehicle_catalog.json").is_file():
        return None
    wallet = read_balances(frame, rows)
    count = screen.tickets(frame, rows, folder)
    if not wallet or count is None or screen.ticket_cost(frame, folder) != 1:
        return None
    goals = screen.cup_goals(frame, rows, folder, screen.catalog(root), grade[0])
    if len(goals) != 3:
        return None
    clean = reward_labels(frame, rows, folder, False)
    if len(rows)-len(clean) < 3 or guard_reason(frame, clean):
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
        self.vehicles = screen.catalog(root)
        target = getattr(args, "hunt_car", None)
        self.hunt_car = None
        if target is not None:
            require(self.hunt and isinstance(target, str) and 1 <= len(target.strip()) <= 96
                    and not re.search(r"[\u3400-\u9fff\r\n]", target), "请填写寻车活动的完整英文车名")
            self.hunt_car = screen.identify(target, self.vehicles)
            require(self.hunt_car, "未能在车辆目录中唯一匹配指定的寻车车型")
        self.event = None
        self.base = None
        self.ready = None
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
        self.retry_due = set()
        self.retried = set()
        self.gap_ms = None
        self.receipts = []
        self.stop_file = getattr(args, "stop_file", None)
        self.refill = Refill(root, self.racing and getattr(args, "refill", False))

    def check(self):
        super().check()
        require(not self.stop_file or not self.stop_file.exists(), "stop")

    def note(self, message):
        from .mp_runtime import _emit_mp_gui_log
        _emit_mp_gui_log(self.ctx, f"[{self.label}] {message}")
        self.record("message", message=message)

    def swipe(self, start, end, ms=530):
        self.check()
        self.record("swipe", start=start, end=end)
        require(touch_swipe(self.ctx, start, end, ms), "滑动失败")
        self.read(1.05)

    def title(self, gallery=False):
        return screen.event_title(self.rows, self.vehicles, gallery)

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
        return (self.title() and "单人奖励" in self.text and
                self.button("比赛", (965, 615, 1228, 706)))

    def ranking(self):
        return all(t in self.text for t in ("排名奖励", "排行榜", "金币", "单人奖励"))

    def loot_card_selected(self):
        return ("每日车辆战利品" in self.text and "活动规则" in self.text
                and self.match("free", (90, 115, 380, 192), .96))

    def gallery(self):
        # The zero-ticket card has a rules paragraph instead of the featured reward pane.
        return self.frame[:50].mean() > 85 and ("精选奖励" in self.text or self.loot_card_selected()) and screen.match(
            self.frame, self.directory, "tickets", (1020, 73, 1155, 139), .91)

    def free_card_beside_promo(self):
        """A promotion is never actionable. Locate only the separate zero-ticket loot card."""
        if not self.gallery() or not _back_arrow(self.frame) or not screen.match(
                self.frame, self.directory, "promo_title", (68, 182, 353, 257), .98):
            return None
        expected = (("限时充值奖励", (74, 186, 354, 254)),
                    ("充值赛事赛事期间进行购买,领取稀有奖励。", (75, 260, 608, 323)))
        rest = self.rows.copy()
        for label, rect in expected:
            matched = [r for r in rest if screen.compact(r["text"]) == label
                       and screen.region([r], rect, .94)]
            if len(matched) != 1:
                return None
            rest.remove(matched[0])
        if guard_reason(self.frame, rest) or re.search(
                "确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE", spend_text(rest)):
            return None
        balance = read_balances(self.frame, self.rows)
        if not balance or screen.tickets(self.frame, self.rows, self.directory) is None:
            return None
        cards = [x for x in screen.timed_centers(self.frame) if 120 <= x <= 1150
                 and screen.match(self.frame, self.directory, "promo_loot_card",
                                  (x-48, 521, x+47, 619), .97)
                 and screen.match(self.frame, self.directory, "promo_free_ticket",
                                  (x+35, 481, x+87, 512), .985)
                 and screen.text_in(self.rows, (x+60, 486, x+84, 510), 0) in ("", "0")]
        if len(cards) == 1:
            return cards[0], balance

    def leave_promo(self):
        if "限时充值奖励" not in self.text:
            return
        target = self.free_card_beside_promo()
        require(target, "充值活动旁未确认独立的零票赛事卡，未操作")
        self.read(.45)
        require(self.free_card_beside_promo() == target, "充值活动旁的零票卡或余额变化，未操作")
        # This point is in the unselected card body, never in the bottom CTA strip.
        self.tap(target[0], 570, "切换到零票赛事卡，跳过充值活动")
        self.read(1.65)
        require(self.gallery() and self.loot_card_selected() and "限时充值奖励" not in self.text
                and read_balances(self.frame, self.rows) == target[1], "未确认离开充值活动，未继续")
        self.safe()

    def safe(self, cup=False):
        rows = self.rows
        if cup and self.any_hub() and self.title() in tuple(screen.GRADES):
            rows = reward_labels(self.frame, rows, self.directory, self.ranking())
        reason = guard_reason(self.frame, rows)
        if reason == "CNY":
            anchor = self.edition_anchor()
            if anchor:
                self.record("edition_recheck", frame=self.n)
                point, wallet, _ = anchor
                clean = 0
                for _ in range(6):
                    self.read(.35)
                    fresh = self.edition_anchor()
                    require(fresh and fresh[1] == wallet and abs(fresh[0][0]-point[0]) <= 1
                            and fresh[0][1] == point[1], "车辆列表的 CNY 标识或余额变化，未操作")
                    clean = clean + 1 if fresh[2] else 0
                    if clean == 2:
                        return
                raise RuntimeError("未连续确认新春版车名，保留 CNY 消费保护")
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
                fresh = guard_reason(self.frame, self.rows)
                if fresh:
                    require(fresh == reason and self.list_recheck(reason), f"车辆列表复核检测到{fresh}")
                    contrast = 1.1 if reason == "1元" else 1.15
                    reread = self.reader.read(self.ctx, cv2.convertScaleAbs(self.frame, alpha=contrast),
                                              (0, 0, 1280, 720))
                    require(not guard_reason(self.frame, reread) and "车辆选择" in "".join(w["text"] for w in reread)
                            and read_balances(self.frame, reread) == balance, "车辆列表疑似价格仍未排除")
            return
        require(not reason, f"检测到{reason}，未操作")

    def list_recheck(self, reason):
        if reason == "1元":
            return self.clipped_day()
        from .screen_risk import price_near
        # The pass icon by the full activity meter can read as a weak yen symbol.
        # This can only request stationary re-reads, never permit an input itself.
        if (reason != "¥" or not self.car_list() or "选择参与此赛事的车辆" not in self.text
                or re.search("取消|确定|是否|价格|确认|售价", self.text)
                or not screen.match(self.frame, self.directory, "list_tickets_full",
                                    (921, 75, 1149, 132), .985)):
            return False
        tokens = [r for r in self.rows if screen.compact(r["text"]) == "¥"]
        if len(tokens) != 1 or tokens[0]["confidence"] >= .4 or price_near(self.rows, tokens[0]):
            return False
        x, y, w, h = tokens[0]["box"]
        if not (abs(x+w/2-951) < 6 and abs(y+h/2-105) < 6 and 16 <= w <= 38 and 16 <= h <= 38):
            return False
        if guard_reason(self.frame, [r for r in self.rows if r is not tokens[0]]):
            return False
        meter = self.reader.read(self.ctx, self.frame, (883, 65, 300, 84))
        return (screen.text_in(meter, (1014, 76, 1152, 136), .9) == "10/10+"
                and not SPEND.search(spend_text(meter)) and not CRITICAL.search(spend_text(meter)))

    def edition_anchor(self):
        """CNY is meaningful only inside one of the two verified blueprint titles."""
        from .screen_risk import price_near, store_grid
        raw = screen.compact("".join(row["text"] for row in self.rows)).upper()
        if (not self.car_list() or "选择参与此赛事的车辆" not in raw
                or re.search("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE", raw)
                or store_grid(self.rows)):
            return None
        labels = [r for r in self.rows if "CNY" in screen.compact(r["text"]).upper()]
        if len(labels) != 1:
            return None
        label = labels[0]
        text = screen.compact(label["text"]).upper()
        if price_near(self.rows, label) or SPEND.findall(text) != ["CNY"]:
            return None
        x, y, w, h = label["box"]
        if x <= 60 or guard_reason(self.frame, [row for row in self.rows if row is not label]):
            return None
        verified = True
        if x >= 1150:
            # A right-edge blueprint may show only "GT CNY E". Check the
            # visible text twice, in addition to matching the actual pixels.
            cy = min((345, 588), key=lambda top: abs(top-y))
            if not (x+w >= 1275 and abs(y-cy) <= 3 and 54 <= w <= 107 and 14 <= h <= 23
                    and 6 <= len(text) < 12 and "GTCNYEDITION".startswith(text)
                    and label["confidence"] >= .85):
                return None
            point = screen.clipped_ford_plate(self.frame, self.directory, x, cy)
            if not point:
                return None
            left = point[0]-16
            # Only the second read omits the two partial columns at the screen
            # edge. Full-frame risk and artwork checks above use every column.
            plate = self.reader.read(self.ctx, self.frame, (left, cy-32, 1278-left, 59))
            # Half of the last printed D can disappear between two reads.
            caption = screen.text_in(plate, (left, cy-1, 1280, cy+27), .89)
            if (len(plate) != 2 or min(r["confidence"] for r in plate) < .85
                    or screen.text_in(plate, (left, cy-32, 1280, cy-1), .89) != "FORD"
                    or not (text == caption or {text, caption} == {"GTCNYE", "GTCNYED"})):
                return None
        elif text == "GTCNYEDITION" and label["confidence"] >= .89:
            cy = min((345, 588), key=lambda top: abs(top-y))
            if not (abs(y-cy) <= 4 and 96 <= w <= 115 and 14 <= h <= 23):
                return None
            point = screen.match(self.frame, self.directory, "ford_gt_cny",
                                 (x-10, cy-138, x+123, cy+25), .967)
            if not point:
                return None
            brand = screen.text_in(self.rows, (x-7, cy-21, x+80, cy-1), .78)
            if brand != "FORD":
                # At nine pixels high FORD can be clipped to ORD. Re-read both lines.
                plate = self.reader.read(self.ctx, self.frame, (x-10, cy-28, 142, 54))
                if (screen.text_in(plate, (x-10, cy-28, x+132, cy+26), .92) != "FORDGTCNYEDITION"
                        or sorted(screen.compact(r["text"]) for r in plate) != ["FORD", "GTCNYEDITION"]):
                    return None
        elif re.fullmatch(r"FEN[A-Z]{2}SUPERSPORTCNY[A-Z]{2}ITION", text) and label["confidence"] >= .80:
            cy = min((352, 595), key=lambda top: abs(top-y))
            if not (abs(y-cy) <= 4 and 104 <= w <= 128 and 9 <= h <= 19):
                return None
            area = (x-10, cy-144, x+129, cy+18)
            verified = False
            # Two sampled subpixel alignments. Require the same alignment
            # on the art, the printed brand and the 13-pixel model line.
            for name in ("fenyr_cny", "fenyr_cny_offset"):
                match = screen.match(self.frame, self.directory, name, area, .967)
                if match and screen.fenyr_nameplate(self.frame, self.directory, match, name):
                    point, verified = match, True
                    break
            else:
                point = screen.match(self.frame, self.directory, "fenyr_cny", area, .967)
            if not point:
                return None
            # Read the 13-pixel-high caption independently. A coarse OCR hit
            # on the card alone is never enough to disregard a currency code.
            if not verified:
                for dx, dy, width in ((70, 30, 139), (72, 29, 145)):
                    plate = self.reader.read(self.ctx, self.frame, (point[0]-dx, cy-dy, width, 48))
                    local = spend_text(plate)
                    if (re.search(r"\d|确认|确定|取消|价格", local) or CRITICAL.search(local)
                            or SPEND.findall(local) != ["CNY"]):
                        return None
                    if (len(plate) == 2 and min(r["confidence"] for r in plate) >= .85
                            and sorted(screen.compact(r["text"]) for r in plate)
                            == ["FENYRSUPERSPORTCNYEDITION", "WMOTORS"]):
                        verified = True
                        break
        else:
            return None
        balance = read_balances(self.frame, self.rows)
        if balance:
            return point, balance, verified

    def clipped_day(self):
        if not self.car_list() or "选择参与此赛事的车辆" not in self.text:
            return False
        hits = [r for r in self.rows if screen.compact(r["text"]) == "01元"]
        if len(hits) != 1:
            return False
        x, y, w, h = hits[0]["box"]
        if not (1195 < x < 1230 and x+w >= 1274 and 16 <= h <= 33):
            return False
        center = min((210, 452), key=lambda cy: abs(y+h/2-cy))
        if abs(y+h/2-center) > 5 or not screen.match(
                self.frame, self.directory, "car_day_clock", (1190, center-18, 1280, center+18), .94):
            return False
        other = [r for r in self.rows if r is not hits[0]]
        return not guard_reason(self.frame, other) and not re.search("取消|确定|是否|价格|确认", self.text)

    def control_rows(self, context, frame, area):
        """A control review may start on the cup's blue-reward screen."""
        rows = self.reader.read(context, frame, area)
        if (self.hunt or not self.base or not self.base.goals or tuple(area) != (0, 0, 1280, 720)
                or screen.event_title(rows, self.vehicles) != self.base.title
                or read_balances(frame, rows) != self.base.balance
                or screen.ticket_cost(frame, self.directory) != self.base.price
                or screen.tickets(frame, rows, self.directory) not in (self.base.tickets, self.base.tickets+1)
                or screen.text_in(rows, (965, 615, 1228, 706), .82) != "比赛"
                or screen.cup_goals(frame, rows, self.directory, self.vehicles, self.grade) != self.base.goals):
            return rows
        return reward_labels(frame, rows, self.directory, False)

    def home_to_gallery(self, *, allow_hub=True):
        def arrived():
            return self.gallery() or (allow_hub and self.hub_button())

        from . import huawei_overlay as hms
        if hms.LABEL in self.text and hms.candidate(self.frame):
            from .navigation import recover_navigation
            self.check()
            require(hms.observe(self.frame, self.rows), "未核实华为推广页")
            trace = {}
            require(recover_navigation(self.ctx, self.root, "main", startup="stop",
                                       huawei=True, interrupted=True, report=trace),
                    trace.get("reason") or "未确认华为推广后的游戏主页")
            self.check()
            self.read()
        # A preview may have stopped in the garage. Go back to establish the
        # event identity again instead of trusting a stale detail page.
        for _ in range(3):
            if arrived():
                return
            detail = "性能分" in self.text and screen.ticket_cost(self.frame, self.directory, True)
            listing = self.garage_visible() and "车辆选择" in self.text
            free = super().hub()
            if not (self.any_hub() or listing or detail or free) or not _back_arrow(self.frame):
                break
            self.safe(cup=True)
            wallet = read_balances(self.frame, self.rows)
            require(wallet, "返回前未能读到余额")
            if self.available_only and self.base:
                require(wallet == self.base.balance, "返回赛事列表前余额变化")
            self.tap(40, 28, "重新核验原赛事")
            self.read(3.1 if self.any_hub() or free else 1.6)
        if arrived():
            return
        if not allow_hub:
            raise RuntimeError("未能安全返回每日赛事列表")
        if not self.button("可领取", (390, 350, 880, 480)):
            from .navigation import recover_navigation
            require(recover_navigation(self.ctx, self.root, "daily"), "无法确认每日赛事入口")
            self.read()
        for _ in range(9):
            if arrived():
                return
            if self.button("可领取", (390, 350, 880, 480)) and self.frame[:50].mean() < 85:
                self.close_guide()
                continue
            def nav(name, rect):
                return self.match("../navigation/daily_"+name, rect, .91)
            selected = nav("selected", (480, 605, 660, 715))
            if selected:
                pos = nav("claim", (950, 470, 1220, 590)) or nav("explore", (940, 470, 1230, 590))
            else:
                pos = nav("unselected_reward", (450, 610, 680, 720)) or nav("unselected", (450, 610, 680, 720))
            if pos and "多人" in self.text and "赛事" in self.text:
                self.safe()
                self.tap(*pos, "打开每日赛事")
                self.read(3 if selected else 1.1)
            else:
                self.read(.45)
        raise RuntimeError("未进入每日赛事列表")

    def enter_point(self):
        pos = self.button("进入", (40, 628, 1240, 695))
        if not pos or not self.wanted(self.title(True)):
            return None
        x, y = pos
        if (self.frame[701:706, max(x-47, 0):x+47, 1] > 180).mean() < .88:
            return None
        # Expired entries still say 进入 after their rewards are claimed.
        # They have a grey button and no time left beside the ticket cost.
        if not any(re.fullmatch(r"(?:\d+天)?\d+小时(?:\d+分)?|\d+分(?:\d+秒)?", label)
                   for _, _, label in screen.region(self.rows, (52, 122, 253, 187), .77)):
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
        count = screen.tickets(self.frame, self.rows, self.directory)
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
        raise RuntimeError("交接前未连续确认每日赛事列表、余额和活动票数")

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
        previous = None
        inspected = []
        direction = 1 if self.hunt else -1
        edges = 0
        for step in range(24):
            if not self.gallery():
                self.read(.7)
                continue
            self.leave_promo()
            self.safe()
            if getattr(self.args, "evidence", False):
                self.save()
            pos = self.enter_point()
            hint = "寻车赛事" if self.hunt else self.grade + "级杯"
            if not pos and hint in screen.text_in(self.rows, (50, 192, 810, 278), .52):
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
                for _ in range(5):
                    self.read(.25)
                    self.safe()
                    fresh = self.enter_point()
                    require(self.gallery() and self.title(True) in (title, None), "赛事卡片变化")
                    if fresh and pos and abs(pos[0]-fresh[0]) < 5:
                        break
                    pos = fresh
                else:
                    raise RuntimeError("未连续确认同一活动入口")
                self.event = title
                self.tap(*fresh, "进入 "+title)
                self.read(1.65)
                for _ in range(5):
                    if self.hub_button():
                        return
                    self.read(.4)
                break
            points = screen.gallery_cards(self.frame, self.directory, self.grade)
            if self.hunt and not points and edges:
                # Some hunts have no free-trial banner. Inspect only the bodies
                # of live entries. Enter still requires the exact event title.
                points = [(x, 575) for x in sorted(screen.timed_centers(self.frame), reverse=True)]
            for x, y in points:
                tile = self.frame[542:616, x-56:x+56]
                if any(cv2.absdiff(tile, old).mean() < 9 for old in inspected):
                    continue
                inspected.append(tile.copy())
                self.tap(x, y, "查看活动卡片")
                self.read(1.3)
                break
            else:
                current = self.frame[532:619, 100:1180].copy()
                if previous is not None and cv2.absdiff(current, previous).mean() < 2:
                    direction *= -1
                    edges += 1
                    if edges > 2:
                        # Only an exhausted scan on a verified list can be skipped.
                        # A failed entry, unknown hub or receipt must still stop.
                        if allow_skip:
                            snapshot = self.gallery_snapshot()
                            self.read(.4)
                            if snapshot and self.gallery_snapshot() == snapshot and not self.enter_point():
                                self.note("已往返检查活动列表，未找到可进入的活动，本项跳过")
                                return "unavailable"
                        break
                previous = current
                start, end = ((260, 573), (1020, 573)) if direction > 0 else ((1020, 573), (260, 573))
                self.swipe(start, end, 620)
        target = f"（{self.hunt_car}）" if self.hunt_car else ""
        raise RuntimeError(f"没有找到可进入的{self.label}{target}，未点领取")

    def observe_hub(self):
        self.hub_issue = "没有确认活动标题、单人奖励和比赛按钮"
        if not self.hub_button() or self.ranking():
            return None
        price = screen.ticket_cost(self.frame, self.directory)
        amount = screen.tickets(self.frame, self.rows, self.directory)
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
            self.frame, self.rows, self.directory, self.vehicles, self.grade, issues=issues)
        if not self.hunt and not goals:
            self.hub_issue = "、".join(issues) or "没有读到指定车蓝币任务"
            return None
        self.safe(cup=True)
        self.hub_issue = "活动、票数、余额或进度连续两次读取不一致"
        return Hub(self.title(), price, amount, balance, goals)

    def stable_hub(self):
        previous = None
        shifted = None
        for attempt in range(9):
            if attempt:
                self.read(.42)
            if self.hub_button() and self.ranking():
                self.safe(cup=True)
                tab = self.button("单人奖励", (670, 170, 947, 239))
                require(tab and attempt < 2, "排名奖励无法切换到单人奖励")
                self.tap(*tab, "查看单人奖励")
                self.read(1.)
            hub = self.observe_hub()
            if hub and hub == previous:
                self.event = hub.title
                badges = screen.hunt_badges(self.frame, self.rows) if self.hunt else {}
                if (self.hunt and not shifted and hub.title == screen.MACH and attempt < 5
                        and len(badges) == 1 and "寻车赛事包" in screen.text_in(self.rows, (976, 250, 1246, 303))
                        and all("使用" in screen.text_in(self.rows, (x, 511, x+288, 578))
                                for x in (80, 380, 680))):
                    # The repeatable packs sit to the right of the three
                    # one-off vehicle missions. Never touch an information icon.
                    shifted = hub
                    self.swipe((1095, 368), (272, 368), 625)
                    previous = None
                    continue
                if shifted:
                    require(hub.title == shifted.title and hub.price == shifted.price
                            and hub.balance == shifted.balance and shifted.tickets <= hub.tickets <= shifted.tickets+1,
                            "查看寻车包后赛事状态变化")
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
            previous = hub
            if (not hub and not self.hunt and self.hub_button() and attempt in (1, 4)
                    and "蓝币" not in self.text and "最佳用时" in self.text):
                self.safe(cup=True)
                self.swipe((242, 402), (1110, 402))
        raise RuntimeError(f"{self.label} · {self.hub_issue} · 帧 {self.n}")

    def car_list(self):
        return self.garage_visible() and "车辆选择" in self.text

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
        # Prefer an eligible vehicle on the visible page. A missing car does not block the next one.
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
                self.read(.18)
                self.safe()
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
                self.swipe((254, 311), (1001, 311), 620)
                try_neighbor = False
                continue
            body = self.frame[215:655, 72:1215]
            if previous is not None and cv2.absdiff(body, previous).mean() < 4:
                if reversed_once:
                    break
                reversed_once = True
                previous = None
            else:
                previous = body.copy()
            # Hunts prefer high-end trial cards. Cup cars may be near the
            # beginning even if the list reopens far past the previous pick.
            if reversed_once == self.hunt:
                self.swipe((254, 311), (1001, 311), 620)
            else:
                self.swipe((1001, 311), (254, 311), 620)
        return None

    def observe_detail(self, car):
        self.empty_reading = None
        self.safe()
        if "性能分" not in self.text or "TOUCHDRIVE" not in self.text.upper():
            self.detail_issue = "未进入可识别的车辆详情"
            self.record("detail_unreadable", frame=self.n, field=self.detail_issue)
            return None
        from .mp_detail_match import Nameplate
        words = self.rows
        plate = Nameplate.read(words)
        if not plate.rating and not plate.conflict:
            # A narrow final "1" can disappear from a four-digit rating.
            # Never synthesize the missing digit, or overrule a conflicting read.
            detail = self.reader.read(self.ctx, self.frame, (834, 104, 211, 62))
            require(not (SPEND.search(spend_text(detail)) or CRITICAL.search(spend_text(detail))),
                    "性能分复读遇到风险提示")
            strong = [r for r in detail if r.get("confidence", 0) >= .91]
            value = Nameplate.read(strong).rating
            fragments = [t.split("/")[0].replace(",", "") for _, _, t in
                         screen.region(words, (840, 127, 1042, 161), 0) if re.fullmatch(r"[\d,]+(?:/[\d,]+)?", t)]
            if value and all(str(value).startswith(t) for t in fragments):
                words = words + strong
        rating = screen.verified_name(self.frame, words, self.directory, car, self.vehicles)
        if not rating:
            known = len(self.plate_proof.slices)
            rating = self.plate_proof.prove(words, car, self.vehicles)
            if len(self.plate_proof.slices) > known:
                self.record("plate_slices", frame=self.n, parts=sorted(self.plate_proof.slices),
                            proved=self.plate_proof.proved)
                if getattr(self.args, "evidence", False):
                    self.save()
        det = screen.start_status(self.frame, self.rows, self.directory, self.base.price)
        if det and not det.blocked_reason and det.fuel_cur is None:
            if self.match("full6", (500, 630, 595, 696), .993):
                fuel = [dict(text="6/6", confidence=1., box=[519, 647, 52, 33])]
            else:
                fuel = self.reader.read(self.ctx, self.frame, (478, 629, 178, 68))
            det = screen.start_status(self.frame, self.rows+fuel, self.directory, self.base.price)
        tickets = screen.tickets(self.frame, self.rows, self.directory, True)
        balance = read_balances(self.frame, self.rows)
        missing = []
        if not rating:
            missing.append("车名或性能分")
        if not det:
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
        if balance is None:
            missing.append("余额")
        if (self.hunt and rating and det and not det.blocked_reason and det.touchdrive_on
                and det.fuel_cur == 0 and det.fuel_max and balance == self.base.balance
                and tickets is not None and self.base.tickets <= tickets <= self.base.tickets+1):
            # Some events open a single car directly, without a list to filter.
            # A verified empty tank can end the task, never authorize a start.
            self.empty_reading = Ready(car, rating, 0, det.fuel_max, tickets)
        if missing:
            self.detail_issue = "、".join(missing) + "未确认"
            self.record("detail_unreadable", frame=self.n, rating=rating,
                        plate=screen.text_in(self.rows, (168, 104, 453, 163), .5),
                        tickets=tickets, balance_read=bool(balance), field=self.detail_issue,
                        detail=det.to_dict() if det else None)
            return None
        require(balance == self.base.balance, "开赛前蓝币或金币与赛事页不符")
        require(self.base.tickets <= tickets <= self.base.tickets+1, "票数与赛事页不符")
        self.detail_issue = "车辆详情连续两次读取不一致"
        return Ready(car, rating, det.fuel_cur, det.fuel_max, tickets)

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
                self.note(f"{car} · {ready.rating} 分 · 油 {ready.fuel}/{ready.capacity} · "
                          f"票 {ready.tickets}/10 · 单场 {self.base.price} 票")
                return True
            prev = ready
        raise RuntimeError(f"{self.label} · {car} · {self.detail_issue} · 帧 {self.n}")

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
            require(self.base == before, "补票前赛事或票数变化")
        self.read(.2)
        require(self.observe_hub() == before, "补票前赛事或票数变化")
        plus = screen.match(self.frame, self.directory, "refill_plus", (1160, 82, 1250, 135), .97)
        require(plus, "活动票补充入口未确认")
        self.tap(*plus, "查看活动票报价")
        last = None
        for attempt in range(6):
            self.read(1.25 if not attempt else .26)
            prices = self.reader.read(self.ctx, self.frame, (250, 460, 100, 80))
            quote = parse_quote(self.frame, self.rows, prices, self.directory)
            if getattr(self.args, "evidence", False):
                self.record("refill_read", frame=self.n, validated=bool(quote),
                            price_ocr=screen.text_in(prices, (250, 460, 350, 540), .6))
            if quote:
                require(allows(before, quote), "活动票价格、数量或余额与预期不符")
                if last == quote:
                    break
            last = quote
        else:
            raise RuntimeError("没有连续确认左侧蓝币补满选项，未扣款")
        if getattr(self.args, "evidence", False):
            self.save()
        self.check()
        path = self.refill.reserve(before, quote)
        self.record("refill_reserved", price=quote.price, quantity=10-quote.tickets, receipt=path.name)
        self.tap(269, 503, f"左侧补满活动票 · {quote.price} 蓝币")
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
            raise RuntimeError("未确认满票提示和扣款，保留账本，禁止重复补票")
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

    def start_race(self):
        require(self.racing and self.remaining > 0, "本轮未授权开赛")
        for _ in range(getattr(self,"start_reads",10 if self.plate_proof.proved else 5)):
            self.read(.12)
            current = self.observe_detail(self.ready.car)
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
            require(self.observe_detail(self.ready.car) == current, "寻车开赛前票油复核不一致")
            self.hunt_resources.verify_detail(current)
            self.ready = current
            self.fuel_detail = dict(fuel_cur=current.fuel, fuel_max=current.capacity)
            self.record("hunt_start_recheck", fuel=current.fuel, tickets=current.tickets, frame=self.n)
        require(current == self.ready, "开赛前最后复核不一致")
        require(self.ready.tickets >= self.base.price, "活动票不足")
        self.remaining -= 1
        self.tap(1060, 650, f"开赛 {self.ready.car} · {self.base.price} 票")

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

    def stable_hub_balance(self, before=None):
        self.after = self.stable_hub()
        return self.after.balance

    def recheck_receipt(self):
        if getattr(self.args, "evidence", False):
            self.save()
        super().recheck_receipt()
        if not self.hunt and self.ready and "比赛结果" in self.text:
            result = self.existing_result()
            if result and result[0] == self.ready.car:
                self.gap_ms = result_gap_ms(self.rows, result[1])

    def existing_result(self):
        """A standalone solo result must identify the player's car and exact time."""
        race_time = solo_time(self.text)
        if not race_time or not all(t in self.text for t in ("比赛结果", "排名", "车名", "时间", "隐藏")):
            return None
        if not self.button("继续", (885, 605, 1225, 708)):
            return None
        times = [y for y, _, t in screen.region(self.rows, (997, 181, 1244, 590), .86)
                 if t == race_time]
        if len(times) != 1:
            return None
        y = int(times[0])
        if (self.frame[y-9:y+9, 370:500].min(axis=2) > 198).mean() < .8:
            return None
        name = screen.text_in(self.rows, (521, y-18, 984, y+19))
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
            self.record("race_receipt", **receipt)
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
            self.recover_result()
        if getattr(self.args, "claim_old", False):
            from types import SimpleNamespace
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
    require(args.event in ("hunt", "cups", *screen.GRADES), "未知赛事")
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
