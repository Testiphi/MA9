"""Android season transactions using the verified season reader and the shared Start ledger."""
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
import sys
import time
from types import SimpleNamespace

from .daily_event_screen import positive_fuel
from .daily_loot import Loot
from .engine.live_events import RAMPAGE_CLOSED, skip_closed
from .engine.input_guard import is_input_channel_ready
from .engine.ledger import ARMED, BOOKED, ENTERED, FINISHED, Receipt, StartLedger
from .mp_control import wait_or_stop
from .navigation import recover_navigation
from .n74 import pending
from .n74_cards import available_goals
from .race_limits import android_round_limit
from .season_entry import is_mp_weekend_showdown
from .season_special import SpecialEventSession, WeekendRampageSession


class _SeasonTransactions:
    def __init__(self, *args, ledger, verify, ticket_refill=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.ledger = ledger
        self.verify_receipt = verify
        self.rounds = []
        self._pending_rows = []
        self.ticket_refill = ticket_refill
        self.ticket_reviewed = False

    def note(self, message):
        if message.startswith("核对"):
            if self.ticket_refill is not None:
                message = "仅在活动票不足时按本赛事设置补票，不补油"
            elif self.args.rounds == sys.maxsize:
                message = "将使用现有活动票和燃油"
        super().note(message)

    def authorize_start(self):
        self.check()
        cost, ready = self.base.price, self.ready
        fuel_ok = self.unlimited_fuel is True or (type(ready.fuel) is int and ready.fuel > 0)
        if (not self.racing or self.refill.enabled or not fuel_ok or type(cost) is not int
                or cost not in (0, 1, 2) or type(ready.tickets) is not int
                or not cost <= ready.tickets <= 10 or self.ledger.current is not None):
            raise RuntimeError("赛前票价、燃油或上局结算未确认")
        permit = self.ledger.reserve(
            "season." + self.args.kind, session=self.log.name, before=self.base.balance,
            car=ready.car, stage=self.level, price=cost, tickets=ready.tickets,
            fuel=ready.fuel, unlimited_fuel=self.unlimited_fuel,
        )
        self.ledger.arm(permit)
        # The inherited start path permits one attempted tap. Re-arm it only
        # after this invocation booked every prior start and secured a new permit.
        if self.rounds:
            self.ctx.event_start_attempted = False

    def record(self, event, **info):
        super().record(event, **info)
        if event in ("authorized_start", "receipt"):
            self._pending_rows.append(dict(event=event, **info))

    def _ticket_check(self):
        self.check()
        if (not self.racing or self.args.mode != "race" or self.refill.enabled or not self.no_tickets
                or self.remaining <= 0 or self.remaining != self.args.rounds - len(self.rounds)
                or self.ledger.current is not None or self.ledger.veto() or self._pending_rows
                or not self.rounds and getattr(self.ctx, "event_start_attempted", False)
                or not is_input_channel_ready(self.ctx) or getattr(self.ctx, "basic_cycle", None) is not None):
            raise RuntimeError("赛季补票前置检查未通过")

    def _ticket_capture(self):
        self._ticket_check()
        self.read()
        return self.frame, self.rows

    def _ticket_home(self, tickets, balance):
        from .event_refill import TicketHome

        return TicketHome(identity=(self.args.kind, self.level, self.featured_car),
                          cost=self.stage_price, tickets=tickets, balance=balance)

    def _ticket_identify(self, frame, rows):
        # Never substitute a fresh capture for the image the controller is checking.
        if (frame is not self.frame or tuple(rows) != tuple(self.rows) or not self.hub()
                or self.stage() != self.level or not self.wanted(self.base.title)):
            return None
        balance = self.check_page(expected=self.level)
        tickets = self.current_tickets()
        if balance is None or type(tickets) is not int or not 0 <= tickets <= 10:
            return None
        return self._ticket_home(tickets, balance)

    def _can_refill(self):
        ready, base = self.ready, self.base
        if (not self.no_tickets or not ready or not base or type(self.level) is not int
                or {"special": "SE", "rampage": "WR"}.get(self.args.kind) != self.event_code
                or not self.valid_stage(self.level) or not self.featured_car or not self.wanted(base.title)
                or self.args.stage not in (None, self.level) or ready.car != self.assigned
                or type(base.price) is not int or base.price not in (1, 2)
                or type(self.stage_price) is not int or self.stage_price != base.price
                or type(base.tickets) is not int or not 0 <= base.tickets < base.price
                or type(ready.tickets) is not int or not base.tickets <= ready.tickets <= base.tickets + 1
                or not (self.unlimited_fuel is True or positive_fuel(ready.fuel, ready.capacity))
                or not self.current_goals or self.percent == 100):
            return False
        goals = available_goals(self.current_goals, self.required_stars, self.car_stars, verified_only=True)
        return bool(pending(goals) or "shockwave" in self.targets and any(a < b for a, b in goals.values()))

    def _resume_with_tickets(self):
        """Only resume from the same stage, with a fresh wallet and a new full vehicle inspection."""
        if self.ticket_refill is None or not self._can_refill():
            return False
        from .event_refill import TicketRefillError

        self._ticket_check()
        original = self._ticket_home(self.base.tickets, self.base.balance)
        self.read(.2)
        current = self.snapshot()
        if (current.title != self.base.title or current.price != self.base.price
                or current.balance != self.base.balance or type(current.tickets) is not int
                or not self.ready.tickets <= current.tickets <= self.base.tickets + 1
                or self._ticket_home(self.base.tickets, self.base.balance) != original):
            raise TicketRefillError("补票前赛事、余票或余额变化")
        if current.tickets < current.price:
            self.ticket_reviewed = True
            before = self._ticket_home(current.tickets, current.balance)
            after = self.ticket_refill.refill(
                before, capture=self._ticket_capture, identify=self._ticket_identify,
                read_line=lambda frame, roi: self.reader.read(self.ctx, frame, roi, only_rec=True),
                tap=self.ctx.port.tap, check=self._ticket_check, images=self.images,
                sleep=lambda seconds: wait_or_stop(self.ctx, seconds),
            )
            if after is None:
                return False
            self._ticket_check()
            verified = self.ticket_refill.consume_transition(before, after)
            if verified is not True and (after.balance != before.balance or after.tickets != before.tickets + 1):
                raise TicketRefillError("未确认补票回执，已停止")
            self.read(.2)
            current = self.snapshot()
            if (after.identity != before.identity or current.title != self.base.title
                    or not self.wanted(current.title) or current.price != before.cost
                    or type(current.tickets) is not int or not current.price <= current.tickets <= 10
                    or current.balance[1] < before.balance[1]
                    or self._ticket_home(current.tickets, current.balance) != after):
                raise TicketRefillError("补票后阶段、票数或余额未确认")
            if verified is True:
                self.hunt_resources.reset_tickets()
                self.hunt_resources.observe_tickets(current.tickets)
        self.base = self.returned_ticket = current
        self.no_tickets = False
        self.ready = None
        return True

    def play_one(self):
        if self.refill.enabled:
            raise RuntimeError("旧版补票参数不适用于赛季赛事")
        self._pending_rows = []
        played = super().play_one()
        if not played and self.no_tickets and self._resume_with_tickets():
            played = super().play_one()
        if not played:
            if self.ledger.in_flight:
                raise RuntimeError("发车后还有一局未核对")
            return False
        entry = self.ledger.current
        if entry is None or entry.phase != ARMED:
            raise RuntimeError("赛季发车账本状态异常")
        # The shared verifier rejects a missing row. Keep it strict for duplicate or misordered rows.
        events = [row.get("event") for row in self._pending_rows]
        checked = None
        latest = {}
        if events and events != ["authorized_start"]:
            checked = self.verify_receipt(self._pending_rows, race=True, attempted=self.ctx.event_start_attempted)
            latest = self._pending_rows[-1]
        if checked is None:
            settlement = {"coins": None, "coins_known": False, "time": getattr(self, "race_time", None)}
            after = latest.get("balance") or getattr(getattr(self, "after", None), "balance", None) or (None, None)
        else:
            settlement = {**checked, "coins_known": type(checked.get("coins")) is int}
            after = latest.get("balance") or (None, None)
        marks = tuple(filter(str.isdigit, settlement.get("time") or ""))
        self.ledger.advance(ENTERED, witness="season_result", season_start_sent=True)
        self.ledger.advance(FINISHED, witness="season_return")
        receipt = self.ledger.settle(Receipt(
            entry.job, self.log.name, entry.id, settlement.get("coins"), tuple(after), marks or (entry.id,),
        ))
        settlement["coins_known"] = bool(
            receipt.phase == BOOKED and receipt.facts.get("coins_known", type(settlement.get("coins")) is int)
        )
        self.rounds.append(dict(
            settlement=settlement, receipt=latest, start_id=entry.id, tickets_before=entry.facts["tickets"],
            blue_before=(entry.facts.get("before") or (None,))[0], blue_after=after[0],
        ))
        return True


class _AndroidSpecial(_SeasonTransactions, SpecialEventSession):
    pass


class _AndroidRampage(_SeasonTransactions, WeekendRampageSession):
    pass


def _season_skip(session) -> str | None:
    if session.no_tickets:
        return "活动票不足"
    if session.failed:
        reason = next(reversed(session.failed.values()))
        labels = {
            "缺油": "没有剩余燃油", "缺车": "没有可用车辆",
            "缺油或无可用车辆": "没有可用车辆或燃油", "已用完本次油量": "没有剩余燃油",
            "阶段完成": "已达阶段目标", "前置条件不足": "阶段尚未解锁",
            "仅余暂缓条件": "其余条件暂不可用",
        }
        return labels.get(reason)
    if getattr(session, "done", None) is not None and session.done == getattr(session, "total", None):
        return "已达赛事目标"
    return None


def run_android_season(host, opts, started, result_cls, verify_receipt):
    if opts.get("refill"):
        raise ValueError("旧版补票参数不适用于赛季赛事")
    mode, event = opts.get("mode", "preview"), opts.get("event", "special")
    live, limit = mode == "race", android_round_limit(opts)
    stage = opts.get("stage") if event == "special" else None
    if stage is not None and (type(stage) is not int or not 1 <= stage <= 30):
        raise ValueError("阶段应在 1 至 30 之间")
    auto = event == "special" and (opts.get("auto") is True or opts.get("backfill") is True)
    klass, folder, label = {
        "special": (_AndroidSpecial, "special_event", "特殊赛事"),
        "rampage": (_AndroidRampage, "weekend_rampage", "周末爆冲"),
    }[event]
    from .car_slots import parse_car_slot_spec
    car_order = parse_car_slot_spec(opts.get("car_order") or opts.get("car_slot_spec"), max_per_range=200, max_total=200, max_slot=200)
    args = SimpleNamespace(
        event="hunt", mode=mode, rounds=(limit or sys.maxsize) if live else 0, preview_car=not live,
        kind=event, refill=False, refill_limit=0, auto=auto, backfill=auto, wait_minutes=0,
        stage=stage, car=None, car_order=car_order or None, event_keyword=None, stop_file=None,
        evidence=opts.get("evidence") is True,
    )
    ledger = StartLedger(Path(host.storage.data_root) / "debug/engine/starts.jsonl" if live else None, time.time)
    if live and ledger.in_flight:
        from .engine.host import Host
        from .engine.reentry import resume_at_menu
        observer = Host(host.context, host.storage.bundle_root)
        resume_at_menu(observer, emit_log=host._emit_log)
        ledger = observer.ledger
    initial_starts = ledger.used("season." + event)
    log = host.storage.debug_dir / folder / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
    log.mkdir(parents=True)
    ref = None
    if live:
        from .event_refill import TicketRefillError, ticket_refill_for

        ref = ticket_refill_for(opts, "season_events", event, host.storage.data_root)
    if not ledger.in_flight and not host._stop_fn():
        skipped = skip_closed(host, "season_events", opts, started, result_cls, ref, log.name)
        if skipped is not None:
            return skipped
    session = klass(host.context, host.storage.data_root, log, args, ledger=ledger,
                    verify=verify_receipt, ticket_refill=ref)
    try:
        Loot.read(session)
        if is_mp_weekend_showdown(session.rows, frame=session.frame):
            raise RuntimeError("当前为多人周末对决，未进入赛季特赛")
        if not recover_navigation(host.context, host.storage.bundle_root, "main", startup="stop",
                                  menu_only=True, checkpoint=session.check):
            raise RuntimeError("赛季入口未确认，保留当前画面")
        session.play()
    except Exception as exc:
        session.record("stopped", reason=str(exc), frame=session.n)
        # A reconnect must not mint a new refill allowance after an uncertain delivery.
        if ref is not None and (session.ticket_reviewed or isinstance(exc, TicketRefillError)) and not host._stop_fn():
            report = dict(mode=mode, event=event, session=session.log.name, rounds=session.rounds,
                          race_in_flight=ledger.in_flight, rounds_settled=len(session.rounds),
                          starts_sent=ledger.used("season." + event) - initial_starts,
                          coins_earned=sum(row["settlement"]["coins"] or 0 for row in session.rounds),
                          ticket_refill=ref.report())
            note = str(exc) if isinstance(exc, TicketRefillError) else "补票后续流程未完成，请核对票券和余额"
            return result_cls(False, "season_events", "safety_stopped", f"{label} · {note}",
                              "season_refill_unconfirmed", time.monotonic() - started, report)
        from .season_entry import SeasonBoundary
        if isinstance(exc, SeasonBoundary) and not host._stop_fn() and not ledger.in_flight:
            if exc.ended:
                if event == "rampage":
                    host._emit_log(RAMPAGE_CLOSED)
                return _format_season(session, event, label, live, started, result_cls, closed=True)
            reason = "season_tab_unconfirmed"
            report = dict(event=event, reason=reason, result="failed", rounds=session.rounds,
                          starts_sent=ledger.used("season." + event) - initial_starts)
            return result_cls(False, "season_events", "failed", f"{label} · 未确认切换到赛季赛事",
                              reason, time.monotonic() - started, report)
        if session.n and not host._stop_fn():
            session.save(force=True)
        raise
    return _format_season(session, event, label, live, started, result_cls)


def _format_season(session, event, label, live, started, result_cls, *, closed=False):
    count = len(session.rounds)
    if session.ledger.in_flight:
        raise RuntimeError("还有赛季场次尚未核对结算")
    report = dict(mode="race" if live else "preview", event=event, session=session.log.name,
                  race_in_flight=False, starts_sent=count, rounds_settled=count, rounds=session.rounds)
    if session.ticket_refill is not None:
        report["ticket_refill"] = session.ticket_refill.report()
    unknown = sum(1 for row in session.rounds if row["settlement"].get("coins_known") is False
                  or row["settlement"].get("coins") is None)
    report.update(unknown_coin_rounds=unknown, coins_known=unknown == 0)
    coins = sum(row["settlement"].get("coins") or 0 for row in session.rounds)
    if closed:
        report.update(reason="season_event_ended", result="closed")
    if count:
        summary, status = f"{label} · 已核对 {count} 局，金币 +{coins}", "completed"
        if unknown:
            summary = f"{label} · 已完成 {count} 局，{unknown} 局金币数未确认"
    elif closed:
        summary, status = f"{label} · 当前赛事未开放或已结束，已自动跳过", "skipped"
    elif not live and is_dataclass(session.ready):
        car = asdict(session.ready)
        fuel = "无限试驾" if session.unlimited_fuel else f"燃油 {car['fuel']}/{car['capacity']}"
        summary = f"{label} · 阶段 {session.level} · {car['car']} · {fuel} · 单场 {session.stage_price} 票"
        report.update(vehicle=car, stage=dict(level=session.level, price=session.stage_price))
        status = "completed"
    elif reason := _season_skip(session):
        summary, status = f"{label} · {reason}，跳过", "skipped"
    else:
        summary, status = f"{label} · 当前阶段暂无可跑条件或票油不足，跳过", "skipped"
    report["coins_earned"] = coins
    stop = None
    if live and not closed and session.ticket_refill is None and session.no_tickets:
        stop = "tickets_exhausted"
        report.update(reason=stop, stop_reason=stop, status_code=stop, fuel_exhausted=False)
    return result_cls(True, "season_events", status, summary, stop, time.monotonic() - started, report)
