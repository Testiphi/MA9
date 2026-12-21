"""One daily credits race. Reuse the normal daily start, HUD, result and wallet checks."""
from __future__ import annotations

from dataclasses import asdict, replace
import json
import time

from . import daily_credit_screen as credits, daily_event_screen as screen
from .daily_events import DailyEvents, Hub
from .daily_loot import Loot, game_date, read_balances, require
from .mp_control import stopping
from .viewport import snapshot_canvas
from .vision import stable_control


def game_day():
    return game_date().isoformat()


def validate_options(args):
    if (args.event != "credits" or args.mode not in ("inspect", "find", "preview", "race")
            or type(args.rounds) is not int or args.rounds != int(args.mode == "race")
            or any(getattr(args, key, False) for key in (
                "refill", "claim_old", "retry_close", "wait_recovery", "hunt_car", "skip_car",
                "available_only", "allow_weak", "unlimited_fuel", "repeat"))):
        raise ValueError("金币争夺战只允许预演或现有票油一局，不补票、不买油、不补跑")


def reserve_start(path, day, before, ready):
    """An interrupted start is still an attempt, including after restarting."""
    require(day == game_day() and before.price == 1 and 1 <= before.tickets <= ready.tickets <= before.tickets+1
            and 0 < ready.fuel <= ready.capacity and len(before.goals) == 4
            and not any(g.done for g in before.goals),
            "活动日期、进度或票油变化")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as out:
            json.dump(dict(day=day, title=before.title, before=asdict(before), ready=asdict(ready)),
                      out, ensure_ascii=False)
    except FileExistsError as exc:
        raise RuntimeError("今日已有发车尝试，不重复发车") from exc


class DailyCredits(DailyEvents):
    def __init__(self, ctx, root, log, args):
        validate_options(args)
        super().__init__(ctx, root, log, args)
        self.label = "金币争夺战"
        self.tape_mode = "daily_credits"
        self.tape_prefix = "credits"
        self.day = game_day()
        self.marker = self.root / "debug" / self.tape_mode / self.day / "attempt.json"
        self.remaining = args.rounds
        self.initial_sort = None
        self.original_hub = None
        self.leader = None
        self.result_verified = False

    def title(self, gallery=False):
        return credits.credit_title(self.frame, self.rows, gallery=gallery)

    def wanted(self, title):
        return bool(title and title.startswith(self.label + ":") and (self.event is None or self.event == title))

    def any_hub(self):
        return screen.solo_hub_button(self.frame, self.rows, self.text, self.title() or super().title())

    def observe_hub(self):
        self.safe()
        if not self.hub_button() or self.ranking():
            return None
        amount = self.current_tickets()
        balance = read_balances(self.frame, self.rows)
        if amount is None or balance is None or screen.ticket_cost(self.frame, self.directory) != 1:
            return None
        goals = credits.credit_goals(self.frame, self.rows, reread=lambda roi:
                                     self.reader.read(self.ctx, self.frame, roi, only_rec=True))
        if not goals:
            return None
        return Hub(self.title(), 1, amount, balance, goals)

    def stable_hub(self):
        last = None
        for attempt in range(10):
            if attempt:
                self.read(.42)
            hub = self.observe_hub()
            if not hub:
                last = None
                continue
            empty = credits.no_best_time(self.frame, self.rows)
            best = credits.best_time(self.frame, self.rows)
            if (last and (hub, empty, best) == last[:3]
                    and stable_control((last[3], self.frame), (self.frame.shape[0]-92, 50, 177, 62))):
                self.event, self.empty_record, self.best_time = hub.title, empty, best
                self.record("credits_hub", **asdict(hub), empty_record=empty, best_time=best)
                if self.args.evidence:
                    self.save()
                return hub
            last = hub, empty, best, snapshot_canvas(self.frame)
        raise RuntimeError("未连续确认金币争夺战、单场一票、四栏奖励与余额")

    def open_garage(self, hub):
        previous = None
        for i in range(8):
            if i:
                self.read(.36)
            current = self.observe_hub()
            q = self.hub_button()
            if not current or not q:
                previous = None
                continue
            require(current == hub, "进入车库前金币赛已变化")
            if previous:
                p, first = previous
                if (max(abs(a-b) for a, b in zip(p, q)) < 4 and stable_control(
                        (first, self.frame), (p[1]-25, p[0]-79, 158, 50))):
                    break
            previous = q, snapshot_canvas(self.frame)
        else:
            raise RuntimeError("金币赛比赛按钮不稳定")
        self.tap(*q, "查看金币赛车辆")
        self.await_list(hub.balance, 2.2)

    def await_list(self, balance, delay):
        self.read(delay)
        for _ in range(9):
            if self.car_list():
                self.safe()
                require(read_balances(self.frame, self.rows) == balance, "车辆列表余额变化")
                return
            self.read(.4)
        raise RuntimeError("未确认金币赛车库")

    def change_sort(self, balance, wanted, *, expected=None):
        from .garage_reset import _daily_list
        from .global_garage_prepare_executor import FILTER_BUTTON_ROI

        first = _daily_list(self, balance)
        self.read(.38)
        second = _daily_list(self, balance)
        x, y, w, h = FILTER_BUTTON_ROI
        require(stable_control((first, second), (y, x, w, h)), "漏斗按钮不稳定")
        self.tap(x+w//2, y+h//2, "核对车辆排序")
        self.read(.95)

        def remember(state):
            self.initial_sort = state
            self.record("credits_original_sort", **asdict(state))

        credits.apply_sort(self, balance, wanted, expected=expected, save_before=remember if not expected else None)
        self.await_list(balance, 1.15)

    def select_leader(self):
        previous = None
        for _ in range(8):
            self.read(.37)
            self.safe()
            require(self.car_list() and read_balances(self.frame, self.rows) == self.base.balance,
                    "选车页面或余额有变化")
            leader = credits.highest_owned(self.frame, self.rows, self.vehicles,
                                           lambda roi: self.reader.read(self.ctx, self.frame, roi))
            if not leader:
                previous = None
                continue
            x, y = leader.point
            if previous and previous[0] == leader and stable_control(
                    (previous[1], self.frame), (y-77, x-125, 368, 155)):
                self.leader = leader
                self.record("credits_leader", **asdict(leader))
                if self.args.evidence:
                    self.save()
                self.tap(*leader.point, "查看 " + leader.name)
                self.read(2.3)
                self._await_score_label(leader.name)
                require(self.verify_car(leader.name) and self.ready.rating == leader.rating,
                        "首车的列表与详情性能分不一致")
                return
            previous = leader, snapshot_canvas(self.frame)
        raise RuntimeError("最高性能分车辆、车序或余油未核实，不降档")

    def back_to_hub(self, balance):
        from .mp_event_screen import _back_arrow
        for _ in range(2):
            if self.hub_button():
                break
            detail = self._detail_for_return()
            before = snapshot_canvas(self.frame)
            self.safe()
            require(_back_arrow(self.frame) and (detail or self.car_list())
                    and read_balances(self.frame, self.rows) == balance, "返回前页面或余额变化")
            self.read(.32)
            self.safe()
            require(_back_arrow(self.frame) and read_balances(self.frame, self.rows) == balance
                    and (self._detail_for_return() if detail else self.car_list())
                    and stable_control((before, self.frame), (0, 0, 66, 49)), "返回按钮不稳定")
            self.tap(*self._pt((40, 28), "left", "top"), "返回金币赛")
            self.read(2.45)
            for _ in range(7):
                if self.car_list() or self.hub_button():
                    break
                self.read(.4)
            if self.initial_sort and self.car_list():
                self.restore_list(balance)
        arrived = self.stable_hub()
        require(arrived.balance == balance, "返回金币赛时余额异常")
        return arrived

    def restore_list(self, balance):
        original = self.initial_sort
        if original and original != credits.HIGHEST_OWNED:
            self.change_sort(balance, original, expected=credits.HIGHEST_OWNED)
            self.record("credits_sort_restored", **asdict(original))
        self.initial_sort = None

    def play(self):
        self.read()
        if self.args.mode == "inspect":
            self.save()
            return True
        require(not any(self.refill.pending()), "有尚未核对的补票记录")
        if self.racing and self.marker.exists():
            self.record("credits_skip", day=self.day, reason="already_attempted")
            self.note("今日已经尝试金币赛，跳过")
            return True
        self.navigate()
        self.base = self.original_hub = self.stable_hub()
        if self.args.mode == "find":
            return True
        if not self.empty_record or any(g.done for g in self.base.goals) or self.base.tickets < 1:
            self.record("credits_skip", day=self.day, reason="record_or_no_ticket")
            self.note("已有纪录、未核实空纪录或活动票不足，跳过")
            return True
        self.open_garage(self.base)
        self.change_sort(self.base.balance, credits.HIGHEST_OWNED)
        self.select_leader()
        if not self.racing:
            self.back_to_hub(self.base.balance)
            self.record("credits_preview", **asdict(self.ready))
            return True
        self.prepare_driver()
        self.race_once()
        if self.initial_sort != credits.HIGHEST_OWNED:
            self.open_garage(self.after)
            self.restore_list(self.after.balance)
            self.back_to_hub(self.after.balance)
        return True

    def prepare_driver(self):
        from .drive_recovery import DriveSession
        self.prepare_tracks()
        self.controls = DriveSession(self.ctx, self.root, self.label, self.reader.capture,
                                     self.control_rows, time.sleep, self.check)
        self.record("runtime_loaded", strategy_file_sha256=self.track_digest)

    def authorize_start(self):
        require(self.racing and self.remaining == 1 and not self.refill.enabled
                and not getattr(self.ctx, "event_start_attempted", False) and self.empty_record
                and self.ready and self.base and self.leader and self.base == self.original_hub
                and self.ready.car == self.leader.name and self.ready.rating == self.leader.rating
                and self.ready.fuel > 0 and self.base.title == self.event, "金币赛发车核验未通过")
        self.check()
        reserve_start(self.marker, self.day, self.base, self.ready)
        self.record("credits_attempt", day=self.day, title=self.event, **asdict(self.ready))

    def loading_lines(self):
        return Loot.loading_lines(self)

    def usable_track(self, actual):
        return (actual["city"] == self.event.split(":", 1)[1]
                and super().usable_track(actual))

    def bind_map(self, expected):
        return Loot.bind_map(self, expected)

    def finish(self, *, recovered_from=None):
        before, after = self.base, self.after
        require(self.race_time and self.race_time == self.best_time and not self.empty_record
                and after and before.title == after.title and after.price == before.price
                and self.bound_map and self.bound_map.get("track") and self.map_source == "loading_ocr"
                and before.title == "金币争夺战:" + (self.bound_map.get("city") or ""),
                "未核准本次用时或返回的金币赛")
        require(self.ready.tickets-1 <= after.tickets <= self.ready.tickets,
                "金币赛票数变化异常")
        net = self.without_hall(after.balance)
        require(net[0] == before.balance[0] and net[1] > before.balance[1], "金币赛余额变化异常")
        require(tuple(replace(g, done=0) for g in after.goals) == before.goals,
                "金币赛赛后奖励条件有变化")
        seconds = int(self.race_time[:2])*60 + float(self.race_time[3:])
        require(all(bool(g.done) == (self.ready.rating >= g.rating and seconds < g.seconds)
                    for g in after.goals), "奖励进度与用时或性能分不一致")
        reward = sum(g.coins for g in after.goals if g.done)
        amount = net[1] - before.balance[1]
        require(amount >= reward, "已达成目标与金币增量不一致")
        receipt = dict(title=before.title, day=self.day, car=self.ready.car, rating=self.ready.rating,
                       fuel=self.ready.fuel, time=self.race_time, tickets_used=1, tickets_left=after.tickets,
                       balance=after.balance, coins=amount, visible_goal_coins=reward,
                       visible_completed=sum(g.done for g in after.goals), recovered_from=recovered_from,
                       city=self.bound_map["city"], track=self.bound_map["track"], source=self.map_source)
        with self.marker.with_name("receipt.json").open("x", encoding="utf-8") as out:
            json.dump(receipt, out, ensure_ascii=False)
        self.record("race_receipt", **receipt)
        self.receipts.append(receipt)
        self.result_verified = True
        self.note(f"{self.event} · {self.race_time} · 金币 +{amount} · 剩余 {after.tickets} 票")
        return True

    def race_once(self):
        started = time.monotonic()
        self.hub_frames = 0
        self.tape = self.race_time = self.after = None
        self.summary = {}
        try:
            require(self.drive(None), "未确认金币赛完赛，不重发")
            self.settle(self.base.balance)
            self.finish()
            self.controls.settled(self.bound_map.get("track"))
            return True
        finally:
            if self.tape is not None and not stopping(self.ctx):
                self.tape.settings.update(event=self.event, tickets_used=1)
                self.store_tape(1, self.bound_map, self.base.balance,
                                self.after.balance if self.result_verified else None, started)
