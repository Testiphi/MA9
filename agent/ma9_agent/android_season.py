"""Android season transactions using the verified season reader and the shared Start ledger."""
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
import sys
import time
from types import SimpleNamespace

from .daily_loot import Loot
from .engine.ledger import ARMED, BOOKED, ENTERED, FINISHED, Receipt, StartLedger
from .navigation import recover_navigation
from .race_limits import android_round_limit
from .season_entry import is_mp_weekend_showdown
from .season_special import SpecialEventSession, WeekendRampageSession


class _SeasonTransactions:
    def __init__(self, *args, ledger, verify, **kwargs):
        super().__init__(*args, **kwargs)
        self.ledger = ledger
        self.verify_receipt = verify
        self.rounds = []
        self._pending_rows = []

    def note(self, message):
        if message.startswith("核对") and self.args.rounds == sys.maxsize:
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

    def play_one(self):
        self._pending_rows = []
        if not super().play_one():
            if self.ledger.in_flight:
                raise RuntimeError("发车后还有一局未核对")
            return False
        entry = self.ledger.current
        checked = self.verify_receipt(self._pending_rows, race=True, attempted=self.ctx.event_start_attempted)
        if entry is None or entry.phase != ARMED or checked is None:
            raise RuntimeError("赛季发车和赛后凭据未能配对")
        latest = self._pending_rows[-1]
        marks = tuple(filter(str.isdigit, checked["time"] or ""))
        self.ledger.advance(ENTERED, witness="season_result")
        self.ledger.advance(FINISHED, witness="season_return")
        receipt = self.ledger.settle(Receipt(
            entry.job, self.log.name, entry.id, checked["coins"], tuple(latest["balance"]), marks,
        ))
        if receipt.phase != BOOKED:
            raise RuntimeError("赛季赛后余额或成绩未能核对")
        self.rounds.append(dict(
            settlement=checked, receipt=latest, start_id=entry.id, tickets_before=entry.facts["tickets"],
            blue_before=entry.facts["before"][0], blue_after=latest["balance"][0],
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
    mode, event = opts.get("mode", "preview"), opts.get("event", "special")
    live, limit = mode == "race", android_round_limit(opts)
    stage = opts.get("stage") if event == "special" else None
    if stage is not None and (type(stage) is not int or not 1 <= stage <= 25):
        raise ValueError("阶段应在 1 至 25 之间")
    klass, folder, label = {
        "special": (_AndroidSpecial, "special_event", "特殊赛事"),
        "rampage": (_AndroidRampage, "weekend_rampage", "周末爆冲"),
    }[event]
    args = SimpleNamespace(
        event="hunt", mode=mode, rounds=(limit or sys.maxsize) if live else 0, preview_car=not live,
        kind=event, refill=False, refill_limit=0, auto=False, backfill=False, wait_minutes=0,
        stage=stage, car=None, event_keyword=None, stop_file=None, evidence=False,
    )
    ledger = StartLedger(Path(host.storage.data_root) / "debug/engine/starts.jsonl", time.time)
    if ledger.in_flight:
        raise RuntimeError("有一局尚未核对结算，未进入赛季赛事")
    log = host.storage.debug_dir / folder / datetime.now().strftime("android-%Y%m%d-%H%M%S-%f")
    log.mkdir(parents=True)
    session = klass(host.context, host.storage.data_root, log, args, ledger=ledger, verify=verify_receipt)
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
        if session.n and not host._stop_fn():
            session.save()
        raise
    return _format_season(session, event, label, live, started, result_cls)


def _format_season(session, event, label, live, started, result_cls):
    count = len(session.rounds)
    if session.ledger.in_flight or count != (session.args.rounds - session.remaining if live else 0):
        raise RuntimeError("还有赛季场次尚未核对结算")
    report = dict(mode="race" if live else "preview", event=event, session=session.log.name,
                  race_in_flight=False, starts_sent=count, rounds_settled=count, rounds=session.rounds)
    coins = sum(row["settlement"]["coins"] for row in session.rounds)
    if count:
        summary, status = f"{label} · 已核对 {count} 局，金币 +{coins}", "completed"
    elif not live and is_dataclass(session.ready):
        car = asdict(session.ready)
        fuel = "无限试驾" if session.unlimited_fuel else f"燃油 {car['fuel']}/{car['capacity']}"
        summary = f"{label} · 阶段 {session.level} · {car['car']} · {fuel} · 单场 {session.stage_price} 票"
        report.update(vehicle=car, stage=dict(level=session.level, price=session.stage_price))
        status = "completed"
    elif reason := _season_skip(session):
        summary, status = f"{label} · {reason}，跳过", "skipped"
    else:
        raise RuntimeError("赛季目标或剩余票油未确认")
    report["coins_earned"] = coins
    return result_cls(True, "season_events", status, summary, None, time.monotonic() - started, report)
