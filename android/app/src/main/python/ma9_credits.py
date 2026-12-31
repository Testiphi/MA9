"""Android binding for the existing one-attempt DailyCredits workflow."""
import json
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from ma9_agent.android_host import (
    AccountConflictInterruption, AndroidHostSession, AndroidTaskResult, PHASE2_PILOT_TASK_IDS,
)
from ma9_agent.android_host_ext import bind_bridge_runtime_hooks
from ma9_agent.daily_credits import DailyCredits
from ma9_agent.engine.bridge import gray_engine_enabled
from ma9_agent.event_refill_budget import pending_event_refill
from ma9_agent.frame_decode import RgbaFrameDecoder, rgba_bytes_to_bgr
from ma9_agent.ocr_pipeline import BridgeOcr
from ma9_agent.viewport import ViewportLayout, bind_capture, capture_overlay


def _ticket_row(race, receipt):
    cost = receipt.get("tickets_used")
    if type(cost) is not int or cost not in (0, 1):
        raise RuntimeError("金币赛票价未确认")
    row = dict(ticket_cost=cost, coins=receipt["coins"], solo_finish=True)
    if cost == 1:
        return row

    # A zero net debit can also be a one-ticket race with a regenerated ticket.
    # Only the booked start carries the independent pre-tap proof.
    from ma9_agent.engine.ledger import BOOKED
    entry = race.start_entry
    if (not entry or entry.job != "daily.credits" or entry.phase != BOOKED or race.ledger.in_flight
            or race.ledger.last(entry.job) is not entry):
        raise RuntimeError("金币赛零票发车账本未结清")
    facts = entry.facts
    rec, = receipt["ticket_reconciliations"]
    if (not race.session or facts.get("session") != race.session or facts.get("day") != race.day
            or facts.get("delivered") is not True or facts.get("zero_ticket_verified") is not True
            or type(facts.get("price")) is not int or facts["price"] != 0
            or type(rec.get("ticket_cost")) is not int or rec["ticket_cost"] != 0
            or rec.get("ok") is not True or rec.get("solo_finish") is not True
            or facts.get("cost_unconfirmed") or rec.get("cost_unconfirmed")
            or rec.get("coins") != row["coins"] or facts.get("coins") != row["coins"]
            or type(rec.get("blue_delta")) is not int or rec["blue_delta"] != 0
            or type(rec.get("tickets_spent_net")) is not int or rec["tickets_spent_net"] not in (-1, 0)):
        raise RuntimeError("金币赛零票证明与结算记录不一致")
    return dict(row, zero_ticket_verified=True, ledger_phase=entry.phase,
                tickets_before=rec["tickets_before"], tickets_after=rec["tickets_after"],
                tickets_spent_net=rec["tickets_spent_net"], blue_delta=rec["blue_delta"])


class CreditsSession(AndroidHostSession):
    # Keep run_task's conflict handling, stop checks and durable report. Only the
    # event dispatcher differs because the generic ticket bridge lacks credits.
    def _run_ticket_event(self, tid, opts, started):
        if (tid != "daily_events" or opts.get("event") != "credits" or opts.get("mode") != "race"
                or type(opts.get("rounds")) is not int or opts["rounds"] != 1
                or opts.keys() - {"event", "mode", "rounds", "account_conflict_policy", "max_conflict_reconnects",
                                  "car_priority_overrides", "use_custom_tape", "custom_tape_task_id", "custom_tape_path"}):
            raise ValueError("每日金币赛仅限现有票油 1 局")
        root = self.storage.data_root
        if not gray_engine_enabled(root, mode=tid) or not self._can_live_drive(opts):
            raise RuntimeError("请检查每日赛事和触控设置")
        if self._stop_fn():
            raise RuntimeError("stop")
        if self._probe_live_account_conflict():
            raise AccountConflictInterruption("concurrent_login_detected")
        if pending_event_refill(root):
            raise RuntimeError("存在待核对的补票记录，未继续")

        session = uuid4().hex
        log = self.storage.debug_dir / "daily_credits" / session
        log.mkdir(parents=True)
        args = SimpleNamespace(event="credits", mode="race", rounds=1, evidence=False)
        priorities = opts.get("car_priority_overrides", {})
        if not isinstance(priorities, dict):
            raise ValueError("优先选车配置无效")
        args.car_priority_overrides = priorities
        if opts.get("use_custom_tape") is True:
            key = opts.get("custom_tape_task_id")
            if key != "daily_credits" or opts.get("custom_tape_path") != str(root / "state/custom_event_tapes/daily_credits.json"):
                raise ValueError("金币赛本地录制与当前任务不匹配")
            args.use_custom_tape = True
            args.custom_tape_task_id = key
            args.custom_tape_path = opts["custom_tape_path"]
        # Credits bypasses the normal ticket bridge. Older bundles lack the shared registry.
        try:
            from ma9_agent.engine.bridge_priority_options import set_active_car_priority_overrides
        except ModuleNotFoundError as exc:
            if exc.name != "ma9_agent.engine.bridge_priority_options":
                raise
        else:
            set_active_car_priority_overrides(priorities)
        race = DailyCredits(self.context, root, log, args)
        result = race.play()
        if not result:
            raise RuntimeError("金币赛未完成")
        attempted = self.context.event_start_attempted
        if race.result_verified != attempted or len(race.receipts) != int(attempted):
            raise RuntimeError("金币赛发车与结算记录不一致")
        if pending_event_refill(root) or (race.ledger and race.ledger.in_flight):
            raise RuntimeError("金币赛仍有待核对的发车或补票记录")
        rows = [_ticket_row(race, receipt) for receipt in race.receipts]
        report = dict(session=session, mode="race", event="credits", starts_sent=int(attempted),
                      rounds_settled=len(rows), race_in_flight=False, ticket_reconciliations=rows)
        # Only accept metadata from this session. Never overwrite verified starts or receipts.
        path = log / "report.json"
        meta = json.loads(path.read_bytes()) if path.is_file() else {}
        if isinstance(result, dict):
            meta.update(result)
        if (meta.get("ok") is False or meta.get("status", "completed" if rows else "skipped")
                != ("completed" if rows else "skipped") or meta.get("suspected_start")
                or meta.get("race_in_flight") or meta.get("starts_sent", int(attempted)) != int(attempted)
                or meta.get("rounds_settled", len(rows)) != len(rows)):
            raise RuntimeError("金币赛运行结果与结算记录不一致")
        for key in ("fuel_exhausted", "next_fuel_ready_at", "completed_runs", "status_code", "skip_reason"):
            value = meta.get(key, getattr(race, key, None))
            if value is not None:
                report[key] = value
        if not rows and report.get("skip_reason") == "tickets_exhausted":
            report["status_code"] = "tickets_exhausted"
        report.setdefault("fuel_exhausted", False)
        report.setdefault("completed_runs", len(rows))
        if not report.get("skip_reason") and meta.get("reason"):
            report["skip_reason"] = meta["reason"]
        if (type(report["fuel_exhausted"]) is not bool or type(report["completed_runs"]) is not int
                or report["completed_runs"] != len(rows)):
            raise RuntimeError("金币赛缺油或局数记录异常")
        if type(report.get("next_fuel_ready_at")) is not int:
            report.pop("next_fuel_ready_at", None)
        summary = ("车辆燃油不足，等待回油后续刷金币赛" if report["fuel_exhausted"]
                   else "今日已尝试、有成绩或门票不足，跳过金币赛")
        return AndroidTaskResult(True, tid, "completed" if rows else "skipped",
                                 f"金币争夺战 +{rows[0]['coins']}" if rows else summary,
                                 elapsed_s=time.monotonic() - started, report=report)


def run_chaquopy_task(bundle, data, task, params, bridge, cycle):
    if cycle is not None or task != "daily_events":
        raise ValueError("金币赛不参与轮转")
    host = create_session(CreditsSession, bundle, data, task, bridge)
    try:
        return host.run_task(task, json.loads(params)).to_json()
    finally:
        host.context.race_in_flight(False)
        host.port.interrupt_contacts()


def create_session(session_type, bundle, data, task, bridge):
    decoder = RgbaFrameDecoder()
    ocr = BridgeOcr(bridge, Path(bundle) / "ocr")

    def capture():
        # Inventory evidence requires the entire list unobstructed, even below the currency bar.
        meta = (bridge.captureRegionFrameMeta(0, 0, 2147483647, 2147483647)
                if task == "garage_scan" else bridge.captureFrameMeta())
        w, h, stride, left, right, *overlay = map(int, meta)
        host.port.update_safe_insets(left, right)
        frame = rgba_bytes_to_bgr(bytes(bridge.takeLastRgbaBytes()), w, h, stride, decoder=decoder)
        layout = ViewportLayout.from_frame(frame, safe_inset_left=left, safe_inset_right=right)
        return bind_capture(frame, layout=layout, overlay=tuple(overlay) or None)

    host = session_type(
        bundle, data, capture_fn=capture,
        ocr_fn=lambda image, roi, **kw: ocr(image, roi, exclude=capture_overlay(image), **kw),
        tap_fn=bridge.tap, swipe_fn=bridge.swipe, touch_down_fn=bridge.touchDown,
        touch_move_fn=bridge.touchMove, touch_up_fn=bridge.touchUp, stop_fn=bridge.isStopping,
        pause_wait_fn=bridge.waitIfPausedOrStopping, overlay_stealth_fn=bridge.setOverlayStealth,
        display_size_fn=lambda: tuple(bridge.getDisplaySize()), log_fn=bridge.onLog,
        supports_multitouch=bool(bridge.getSupportsMultitouch()), input_backend_name=str(bridge.getInputBackendName()),
        safe_inset_left=int(bridge.getSafeInsetLeft()), safe_inset_right=int(bridge.getSafeInsetRight()),
    )
    bind_bridge_runtime_hooks(host, bridge, task, PHASE2_PILOT_TASK_IDS)
    return host
