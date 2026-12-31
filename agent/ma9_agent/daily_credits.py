"""Daily credits adapter for a single native round and older embedded replay ports."""
from __future__ import annotations

from dataclasses import asdict, replace
import json
from pathlib import Path
import time
from types import SimpleNamespace
from uuid import uuid4

from . import daily_credit_screen as credits
from .daily_events import DailyEvents, Hub
from .daily_loot import Loot, game_date, read_balances, require
from .mp_control import stopping
from .viewport import snapshot_canvas
from .vision import stable_control
from .engine.solo_memo_and_priority import record_event_memo, should_skip_solo_event

JOB = "daily.credits"
DONE = "今日每日金币赛已完成，无需重复参加"


def game_day():
    return game_date().isoformat()


def validate_options(args):
    if (args.event != "credits" or args.mode not in ("inspect", "find", "preview", "race")
            or type(args.rounds) is not int or args.rounds != int(args.mode == "race")
            or any(getattr(args, key, False) for key in (
                "refill", "claim_old", "retry_close", "wait_recovery", "hunt_car", "skip_car",
                "available_only", "allow_weak", "unlimited_fuel", "repeat", "ticket_refill",
                "ticket_refiller", "allow_free_fuel_fast_forward", "buy_fuel"))):
        raise ValueError("金币争夺战只允许预演或现有票油一局，不补票、不买油、不补跑")


def reserve_start(path, day, before, ready):
    """An interrupted start is still an attempt, including after restarting."""
    require(day == game_day() and type(before.price) is int and before.price in (0, 1)
            and type(before.tickets) is type(ready.tickets) is int and before.price <= before.tickets <= ready.tickets <= min(10, before.tickets+1)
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
        self.best_time = None
        self.session = uuid4().hex
        self.ledger = self.start_entry = None
        self.skip_reason = ""

    def navigate(self):
        """Run one native job. The existing daily page pack also hosts the credits hub."""
        from .engine.host import Host
        from .engine.daily_event_host import build_bridged_daily_event_job
        from .runtime_config import load_resolved_strategies

        host = Host(self.ctx, self.bundle_root, modes=(JOB,), preview=not self.racing)
        self.ledger = host.ledger
        self.session = host.gateway.purse.session
        require(not self.ledger.in_flight, "有未核账的发车，禁止重复参加")
        strategies = load_resolved_strategies(host.root, host.data_root)
        port, job, _ = build_bridged_daily_event_job(
            host, strategies, mode_key=JOB, daily_options=vars(self.args),
            daily_event_arg="credits", preview=not self.racing)
        host.start_tap_wrapper = self._mark_attempt
        outcome = job.run()
        require(outcome.kind == "finished", f"金币赛未确认完成 · {outcome.result}")
        if outcome.result == "round":
            self.start_entry = host.ledger.last(JOB)
            row, = port.reconciliations
            coins = outcome.facts["coins"]
            self.receipts.append(dict(coins=coins, tickets_used=row.ticket_cost,
                ticket_reconciliations=[dict(row.to_dict(), coins=coins, coins_known=True, solo_finish=True)]))
            self.result_verified = True
        elif outcome.result in ("goal", "closed", "empty"):
            reason = outcome.facts.get("reason")
            if outcome.result == "empty" and reason not in ("tickets_exhausted", "insufficient_tickets"):
                self.skip_reason = "no_fuel"
                self.next_fuel_ready_at = outcome.facts.get("next_fuel_ready_at") or int(time.time()) + 900
            else:
                self.skip_reason = "tickets_exhausted" if reason == "insufficient_tickets" else reason or outcome.result
        else:
            require(not self.racing and outcome.result == "preview", "金币赛结算未确认")
        return True

    def _mark_attempt(self, send):
        entry = self.ledger.current
        self.check()
        require(self.racing and entry and entry.job == JOB and self.day == game_day() == entry.facts["day"],
                "金币赛发车日期或任务已变化")
        require(not getattr(self.ctx, "event_start_attempted", False), "本轮已尝试发车")
        self.start_entry = entry
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        with self.marker.open("x", encoding="utf-8") as out:
            json.dump(dict(day=self.day, start=entry.id), out)
        if getattr(self.ctx, "storage", None) is not None:
            self.ctx.event_start_attempted = True
        return send()

    def observe_hub(self):
        from .engine.daily_credits_pages import daily_credits_hub
        from .engine.evidence import Observation
        seen = daily_credits_hub(Observation(self.n, time.monotonic(), self.frame, tuple(self.rows)),
                                 root=self.bundle_root, data_root=self.root)
        if seen:
            f = seen.facts
            return Hub(f["title"], f["ticket_cost"], f["tickets"], (f["blue_tokens"], f["coins"]), f["goals"])

    def stable_hub(self, *, steady=2, on_hub=None):
        last = None
        streak = 0
        for attempt in range(10 + max(0, steady-2)):
            if attempt:
                self.read(.42)
            hub = self.observe_hub()
            if on_hub:
                on_hub(hub, getattr(self, "captured_start_at", None), getattr(self, "captured_at", None))
            if not hub or not getattr(self, "_frame_valid", True):
                last = None
                continue
            empty = credits.no_best_time(self.frame, self.rows)
            best = credits.best_time(self.frame, self.rows)
            x, y = self._pt((50, 628), "left", "bottom")
            stable = (last and (hub, empty, best) == last[:3]
                      and stable_control((last[3], self.frame), (y, x, 177, 62)))
            streak = streak + 1 if stable else 1
            if streak >= max(2, steady):
                self.event, self.empty_record, self.best_time = hub.title, empty, best
                self.record("credits_hub", **asdict(hub), empty_record=empty, best_time=best)
                if self.args.evidence:
                    self.save()
                return hub
            last = hub, empty, best, snapshot_canvas(self.frame)
        raise RuntimeError("未连续确认金币争夺战、票耗、四栏奖励与余额")

    # Older replay ports supply the garage and navigation hooks themselves.
    # A live session has no procedural garage input path.
    def open_garage(self, *args):
        raise RuntimeError("金币赛选车仅由声明式引擎执行")

    change_sort = open_garage

    def select_leader(self):
        self.read()
        self.safe()
        require(self.car_list() and read_balances(self.frame, self.rows) == self.base.balance, "选车页变化")
        roster = credits.highest_owned(self.frame, self.rows, self.vehicles,
            lambda roi: self.reader.read(self.ctx, self.frame, roi), self.base.goals)
        require(isinstance(roster, credits.EmptyRoster) and roster.done, "车辆未确认")
        return roster

    def play(self):
        previous = self.ledger.last(JOB) if getattr(self, "ledger", None) else None
        if self.racing and (self.marker.exists() or previous and previous.facts.get("day") == self.day):
            self.skip_reason = "already_attempted"
            self.record("credits_skip", day=self.day, reason=self.skip_reason)
            self.note(DONE)
            return True
        if self.racing and should_skip_solo_event("credits", JOB, port=self,
                                                  journal=lambda _, **kw: self.note(kw["message"])):
            self.skip_reason = "record_or_reward"
            return True
        if self.args.mode == "inspect":
            self.read()
            self.save()
            return True
        require(not any(self.refill.pending()), "有尚未核对的补票记录")
        if self.navigate() is True:
            return True
        return self._embedded_round()

    def _embedded_round(self):
        self.base = self.original_hub = self.stable_hub()
        require(type(self.base.price) is int and self.base.price in (0, 1), "金币赛票耗未确认")
        if self.args.mode == "find":
            return True
        if not self.empty_record or self.best_time or any(g.done for g in self.base.goals):
            if self.racing and len(self.base.goals) == 4 and all(g.done for g in self.base.goals):
                record_event_memo("credits", JOB, "reward_exhausted", port=self)
            self.skip_reason = "record_or_reward"
            self.record("credits_skip", day=self.day, reason=self.skip_reason)
            self.note(DONE)
            return True
        if self.base.tickets < self.base.price:
            self.skip_reason = "no_tickets"
            self.record("credits_skip", day=self.day, reason=self.skip_reason)
            self.note("活动票不足，跳过金币赛")
            return True
        self.open_garage(self.base)
        self.change_sort(self.base.balance, credits.HIGHEST_OWNED)
        empty = self.select_leader()
        if isinstance(empty, credits.EmptyRoster):
            from .engine.car_picker.column_memory import _MINUTES

            self.restore_list(self.base.balance)
            self.back_to_hub(self.base.balance)
            self.skip_reason = "no_fuel"
            self.next_fuel_ready_at = int(time.time()) + 60 * _MINUTES.get(empty.grade, 15)
            self.record("credits_skip", day=self.day, reason=self.skip_reason, threshold=empty.threshold)
            return True
        if not self.racing:
            self.back_to_hub(self.base.balance)
            self.record("credits_preview", **asdict(self.ready))
            return True
        self.prepare_driver()
        self.race_once()
        return True

    def prepare_driver(self):
        from .drive_recovery import DriveSession
        self.prepare_tracks()
        self.controls = DriveSession(self.ctx, self.root, self.label, self.reader.capture,
                                     self.control_rows, time.sleep, self.check)
        self.record("runtime_loaded", strategy_file_sha256=self.track_digest)

    def authorize_start(self):
        require(self.racing and self.remaining == 1 and not self.refill.enabled
                and not getattr(self.ctx, "event_start_attempted", False) and self.empty_record and not self.best_time
                and self.ready and self.base and self.leader and self.base == self.original_hub
                and self.ready.car == self.leader.name and self.ready.rating == self.leader.rating
                and self.ready.rating >= (self.leader.threshold or self.base.goals[0].rating)
                and self.ready.fuel > 0 and self.base.title == self.event, "金币赛发车核验未通过")
        self.check()
        from .engine.ledger import StartLedger
        if self.ledger is None:
            self.ledger = StartLedger(self.root / "debug/engine/starts.jsonl", time.time)
        require(self.ledger.current is None, "有未核账的发车，禁止重复参加")
        reserve_start(self.marker, self.day, self.base, self.ready)
        permit = self.ledger.reserve(JOB, session=self.session, before=self.base.balance, day=self.day,
                                     price=self.base.price, tickets=self.ready.tickets, car=self.ready.car)
        self.start_entry = permit.entry
        self.ledger.arm(permit)
        self.record("credits_attempt", day=self.day, title=self.event, **asdict(self.ready))

    def loading_lines(self):
        return Loot.loading_lines(self)

    def usable_track(self, actual):
        return (actual["city"] == self.event.split(":", 1)[1]
                and super().usable_track(actual))

    def bind_map(self, expected):
        # Loot.drive reaches loading only after the inherited single tap succeeded.
        from .engine.ledger import PRESSED
        self.ledger.advance(PRESSED)
        return Loot.bind_map(self, expected)

    def finish(self, *, recovered_from=None):
        before, after = self.base, self.after
        require(type(before.price) is int and before.price in (0, 1), "金币赛票耗未确认")
        require(self.race_time and self.race_time == self.best_time and not self.empty_record
                and after and before.title == after.title and after.price == before.price
                and self.bound_map and self.bound_map.get("track") and self.map_source == "loading_ocr"
                and before.title == "金币争夺战:" + (self.bound_map.get("city") or ""),
                "未核准本次用时或返回的金币赛")
        require(self.ready.tickets-before.price <= after.tickets <= self.ready.tickets-before.price+1,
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
        from .engine.daily_event_host import reconcile_ticket_round
        row = reconcile_ticket_round(JOB, dict(before=before.balance, after=net, ticket_cost=before.price,
                                                tickets_before=self.ready.tickets, tickets_after=after.tickets)).to_dict()
        row.update(coins=amount, coins_known=True, solo_finish=True)
        if getattr(self, "ledger", None) is not None:
            from .engine.ledger import BOOKED, Receipt
            booked = self.ledger.settle(Receipt(JOB, self.session, self.start_entry.id, amount, net,
                                                 marks=(self.day, self.race_time), source="balance"))
            require(booked.phase == BOOKED, "金币赛发车账本未确认结算")
        receipt = dict(title=before.title, day=self.day, car=self.ready.car, rating=self.ready.rating,
                       ticket_reconciliations=[row],
                       fuel=self.ready.fuel, time=self.race_time, tickets_used=before.price, tickets_left=after.tickets,
                       balance=after.balance, coins=amount, visible_goal_coins=reward,
                       visible_completed=sum(g.done for g in after.goals), recovered_from=recovered_from,
                       city=self.bound_map["city"], track=self.bound_map["track"], source=self.map_source)
        with self.marker.with_name("receipt.json").open("x", encoding="utf-8") as out:
            json.dump(receipt, out, ensure_ascii=False)
        self.record("race_receipt", **receipt)
        self.receipts.append(receipt)
        self.result_verified = True
        if len(after.goals) == 4 and all(g.done for g in after.goals):
            record_event_memo("credits", JOB, "reward_exhausted", port=self)
        self.note(f"{self.event} · {self.race_time} · 金币 +{amount} · 剩余 {after.tickets} 票")
        return True

    def _custom_gap(self, frame):
        from .daily_loot import solo_time
        from .viewport import full_frame_roi

        self.check()
        rows = self.reader.read(self.ctx, frame, full_frame_roi(frame))
        text = "".join(w["text"] for w in rows)
        if any(k in text for k in ("登录", "断开", "购买", "充值", "网络异常")):
            return "interrupted"
        if blocked := self.result_connection.observe(rows, frame):
            return blocked
        if "继续" in text and "比赛结果" in text and "用时" in text and (timer := solo_time(text)):
            return "receipt:daily:" + timer

    def drive(self, strategy):
        from .engine.custom_tape_runner import CustomTapeRunner, run_solo_td
        from .device_port import ReceiptOverlay
        from .settlement_watch import ResultConnection
        from .td_hud_reader import TDHudReader, resolve_progress_template_path
        from .td_race_adapter import run_td_strategy_race
        from .training_tape import TrainingTape

        replay = CustomTapeRunner.load(JOB, vars(self.args), self.root, self.note)
        if replay is None:
            return super().drive(strategy)
        reader = TDHudReader(resolve_progress_template_path(self.bundle_root), detect_icons=True)
        self.result_connection = ResultConnection()
        overlay = ReceiptOverlay(self.ctx, time.sleep)
        self.start_race()
        self.after_start = True
        try:
            self.bind_map(strategy)
        finally:
            self.after_start = False
        self.stage, self.decision = "race", "custom_tape"
        self.check()
        self.tape = TrainingTape(replay.plan, keep_images=False, detect_icons=True, wait_for_icons=False)
        io = self.controls.watch(self.reader.capture, self.tape, {})
        try:
            result = run_solo_td(run_td_strategy_race, replay, self.ctx, None, hud_reader=reader,
                                 verify_settlement=True, start_timeout_s=100, max_duration_s=190,
                                 training_tape=self.tape, on_hud_gap=lambda frame: overlay.gap(
                                     frame, lambda: self.reader.capture(self.ctx), self._custom_gap), **io)
            self.summary = result.to_dict()
            self.record("drive", status=result.status, reason=result.stop_reason, actions=result.fired_actions)
            if result.status != "finished_race":
                self.drive_failure = result.stop_reason
                return False
            self.read(.6)
            self.observe_time(self.text)
            return True
        finally:
            overlay.restore()

    def race_once(self):
        started = time.monotonic()
        self.hub_frames = 0
        self.tape = self.race_time = self.after = None
        self.summary = {}
        try:
            require(self.drive(None), "未确认金币赛完赛，不重发")
            from .engine.ledger import FINISHED
            self.ledger.advance(FINISHED)
            self.settle(self.base.balance)
            self.finish()
            self.controls.settled(self.bound_map.get("track"))
            return True
        finally:
            if self.tape is not None and not stopping(self.ctx):
                self.tape.settings.update(event=self.event, tickets_used=self.base.price)
                self.store_tape(1, self.bound_map, self.base.balance,
                                self.after.balance if self.result_verified else None, started)


def _write_report(run, status):
    """QueueResultProof consumes this object as the daily_events report."""
    receipt = run.receipts[-1] if run.receipts else {}
    sent = bool(run.start_entry and run.start_entry.facts.get("delivered"))
    report = dict(session=run.session, event="credits", mode=run.args.mode, status=status,
                  starts_sent=int(sent), suspected_start=bool(run.start_entry and not sent),
                  rounds_settled=len(run.receipts), completed_runs=len(run.receipts),
                  fuel_exhausted=status == "skipped" and run.skip_reason == "no_fuel",
                  race_in_flight=bool(run.ledger and run.ledger.in_flight),
                  ticket_reconciliations=receipt.get("ticket_reconciliations", []),
                  coins_earned=receipt.get("coins", 0), coins_known=not run.start_entry or run.result_verified,
                  unknown_coin_rounds=int(bool(run.start_entry) and not run.result_verified))
    if run.skip_reason:
        report["reason"] = report["skip_reason"] = run.skip_reason
        if run.skip_reason == "tickets_exhausted":
            report.update(status_code=run.skip_reason, stop_reason=run.skip_reason)
    if report["fuel_exhausted"]:
        report.update(status_code="selection_failed:no_playable_car_found",
                      next_fuel_ready_at=run.next_fuel_ready_at)
    (run.log / "report.json").write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
    run.record("credits_report", report=report)


def run_android_daily_credits(context, bundle_root, log_dir, options=None) -> tuple[bool, str]:
    """Run one existing-ticket race or a preview. Read log_dir/report.json for queue accounting."""
    from .engine.ledger import StartLedger

    run = None
    try:
        opts = dict(options or {})
        mode = opts.get("mode", "race")
        if mode not in ("preview", "race"):
            raise ValueError("金币赛仅支持预演或单局实战")
        defaults = dict(event="credits", mode=mode, rounds=int(mode == "race"), evidence=False)
        args = SimpleNamespace(**(defaults | opts))
        validate_options(args)
        folder = Path(log_dir)
        folder.mkdir(parents=True, exist_ok=True)
        run = DailyCredits(context, Path(bundle_root), folder, args)
        if run.racing:
            run.ledger = StartLedger(run.root / "debug/engine/starts.jsonl", time.time)
            require(not run.ledger.in_flight, "有未核账的发车，禁止重复参加")
        require(run.play(), "金币赛未完成")
        if run.skip_reason:
            message = {"tickets_exhausted": "活动票不足，跳过金币赛", "no_tickets": "活动票不足，跳过金币赛",
                       "no_fuel": "当前奖励档车辆油量不足，回油后再参加金币赛"}.get(run.skip_reason, DONE)
            _write_report(run, "skipped")
            return True, message
        message = "每日金币赛预演完成"
        if run.racing:
            require(run.result_verified and len(run.receipts) == 1 and not run.ledger.in_flight,
                    "金币赛结算凭据未确认")
            run.receipts[0]["ticket_reconciliations"] = [_ticket_row(run, run.receipts[0])]
            message = f"每日金币赛已完成，票价 {run.receipts[0]['tickets_used']} 票，金币 +{run.receipts[0]['coins']}"
        _write_report(run, "completed")
        return True, message
    except Exception as exc:
        if run is not None:
            try:
                run.record("stopped", reason=str(exc))
                _write_report(run, "failed")
            except OSError as log_error:
                return False, f"{exc}，战报写入失败 {log_error}"
        return False, str(exc)


def _ticket_row(race, receipt):
    cost = receipt.get("tickets_used")
    if type(cost) is not int or cost not in (0, 1):
        raise RuntimeError("金币赛票价未确认")
    coins = receipt["coins"]

    # A zero net debit can also be a one-ticket race with a regenerated ticket.
    # Only the booked start carries the independent pre-tap proof.
    from .engine.ledger import BOOKED
    entry = race.start_entry
    if (not entry or entry.job != "daily.credits" or entry.phase != BOOKED or race.ledger.in_flight
            or race.ledger.last(entry.job) is not entry):
        raise RuntimeError("金币赛票价发车账本未结清")
    facts = entry.facts
    rec, = receipt["ticket_reconciliations"]
    if (not race.session or facts.get("session") != race.session or facts.get("day") != race.day
            or facts.get("delivered") is not True or facts.get("zero_ticket_verified") is not (cost == 0)
            or type(facts.get("price")) is not int or facts["price"] != cost
            or type(rec.get("ticket_cost")) is not int or rec["ticket_cost"] != cost
            or rec.get("ok") is not True or rec.get("solo_finish") is not True
            or facts.get("cost_unconfirmed") or rec.get("cost_unconfirmed")
            or type(coins) is not int or coins <= 0 or rec.get("coins") != coins or facts.get("coins") != coins
            or type(rec.get("blue_delta")) is not int or rec["blue_delta"] != 0
            or type(rec.get("tickets_spent_net")) is not int or rec["tickets_spent_net"] not in (cost-1, cost)):
        raise RuntimeError("金币赛票价证明与结算记录不一致")
    return dict(rec, zero_ticket_verified=cost == 0, ledger_phase=entry.phase)


def bridge_credits(session, opts, started, result_cls):
    """One bounded declarative run. Never retry an ambiguous start through a second runner."""
    from .event_refill import pending_event_refill
    allowed = {"event", "mode", "rounds", "daily_event", "account_conflict_policy", "max_conflict_reconnects",
               "car_priority_overrides", "use_custom_tape", "custom_tape_task_id", "custom_tape_path"}
    root = session.storage.data_root
    if opts.keys() - allowed or not isinstance(opts.get("car_priority_overrides", {}), dict):
        raise ValueError("金币赛参数无效")
    if opts.get("use_custom_tape") and (
            opts.get("custom_tape_task_id") != "daily_credits" or
            opts.get("custom_tape_path") != str(root / "state/custom_event_tapes/daily_credits.json")):
        raise ValueError("金币赛本地录制与当前任务不匹配")
    # Credits has no refill toggle. Do not overwrite the account's pass preference.
    from .engine.bridge_priority_options import parse_car_priority_overrides, set_active_car_priority_overrides
    set_active_car_priority_overrides(parse_car_priority_overrides(opts, root))
    log = session.storage.debug_dir / "daily_events" / uuid4().hex
    ok, summary = run_android_daily_credits(session.context, session.storage.bundle_root, log, opts)
    report = json.loads(path.read_bytes()) if (path := log / "report.json").is_file() else {}
    if ok and (not report or report.get("suspected_start") or report.get("race_in_flight")
               or pending_event_refill(root) or report["starts_sent"] != report["rounds_settled"]):
        raise RuntimeError("金币赛结算凭据未确认")
    empty = report.get("reason") == "tickets_exhausted"
    return result_cls(ok, "daily_events", report["status"] if ok else "safety_stopped", summary,
                      ("tickets_exhausted" if empty else None) if ok else summary, time.monotonic()-started, report)
