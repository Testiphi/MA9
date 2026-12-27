"""Read-only recovery of a finished hunt whose ticket OCR disagreed on return.

A later session cannot award that race any income. The only supported state
transition is the normal receipt path from FINISHED to UNCREDITED.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import time

from ..daily_event_screen import catalog
from ..event_refill_budget import pending_event_refill
from .car_picker import canonical_car_key
from .daily_condition_parser import clock_to_ms
from .evidence import Risk
from .hunt_objectives import read_hunt_objectives
from .hunt_objectives_geometry import Panel, progress_tone
from .ledger import FINISHED, UNCREDITED, Receipt
from .purse import balance_of
from .recovery import game_day
from ..viewport import layout_of_frame


def _require(test):
    if not test:
        raise ValueError("未确认同一局已完整回到寻车页，未更改记录")


def _rows(path: Path):
    return [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]


def _original_report(folder, entry, now):
    paths = sorted((folder / "android_runs").glob("*.json"), reverse=True)
    for path in paths:
        task = json.loads(path.read_bytes())
        row = task.get("report") or {}
        _require(path.name.endswith("_daily_events.json") and task.get("task_id") == "daily_events")
        if row.get("mode") == "settle" and row.get("event") == "hunt" and not task.get("ok"):
            continue
        _require(task.get("ok") is False and task.get("status") == "safety_stopped"
                 and row.get("event") == "hunt" and row.get("mode") == "race"
                 and row.get("engine") == "state_machine" and row.get("terminal") == "halted"
                 and row.get("race_in_flight") is True and row.get("starts_sent") == 1
                 and row.get("rounds_settled") == 0 and not row.get("suspected_start"))
        refill = row.get("ticket_refill") or {}
        _require(not any(refill.get(k) for k in ("paid_used", "free_used", "blue_spent", "pending")))
        session = row.get("session", "")
        _require(re.fullmatch(r"engine-\d{19}", session))
        stamp = int(session.split("-")[1]) / 1e9
        _require(entry.updated <= stamp <= now and now-stamp < 1800)
        return session, stamp, task["stop_reason"]
    raise ValueError("找不到原始寻车任务记录")


def _history(host, entry):
    now = host.clock.wall()
    ledger, folder, facts = host.ledger, host.folder, entry.facts
    _require(entry.job == "daily.hunt" and entry.phase == FINISHED and ledger.current is entry
             and max(ledger.entries) == entry.id and facts.get("delivered") is True
             and facts.get("event_identity") and facts.get("vehicle_title") and facts.get("price") in (1, 2)
             and facts.get("session") and facts["session"] != host.gateway.purse.session
             and entry.opened <= entry.updated <= now and game_day(entry.opened) == game_day(now)
             and not pending_event_refill(host.data_root))
    chain = [row for row in _rows(ledger.path) if row["id"] == entry.id]
    _require([r["phase"] for r in chain] == ["reserved", "armed", "pressed", "entered", "finished"]
             and all(r["job"] == entry.job and r["opened"] == entry.opened for r in chain))
    session, stamp, reason = _original_report(folder.parent, entry, now)
    events = _rows(folder / "journal.jsonl")
    jobs = [i for i, r in enumerate(events) if r["event"] == "job"]
    _require(jobs and events[jobs[-1]].get("name") == entry.job)
    events = events[jobs[-1]:]
    _require(events[0]["at"] <= entry.opened and all(a["at"] <= b["at"] for a, b in zip(events, events[1:]))
             and events[-1].get("event") == "campaign_end" and events[-1].get("status") == "halted"
             and events[-1].get("reason") == reason and abs(events[-1]["at"] - stamp) < 5
             and f"start {entry.id} of {entry.job} is finished" in reason)
    _require(not any(r["event"] in ("client_restart", "veto", "input_suspended", "press_error",
                                      "account_in_use", "uncredited", "ticket_reconcile") for r in events))
    dispatched = [r for r in events if r["event"] == "dispatch"]
    _require(all(r.get("verdict") == "sent" for r in dispatched))
    starts = [r for r in dispatched if r.get("control") == "票券发车"]
    _require(len(starts) == 1 and abs(starts[0]["at"] - chain[2]["updated"]) < 2)
    after = [r for r in dispatched if r["at"] > starts[0]["at"]]
    _require([(r.get("page"), r.get("control")) for r in after] == [
        ("solo_result", "继续"), ("rewards", "继续"), ("triple_offer", "错失机会"), ("receipt", "继续")])
    drive = [r for r in events if r["event"] == "race"]
    _require(len(drive) == 1 and drive[0].get("status") == "finished_race"
             and drive[0].get("reason") == "screen:result" and drive[0].get("progress", 0) >= 95
             and not drive[0].get("takeover") and drive[0].get("input_failures") == 0
             and starts[0]["at"] < drive[0]["at"] < after[0]["at"] <= entry.updated + 2)
    end = [r for r in events if r["event"] == "end"]
    _require(len(end) == 1 and end[0].get("state") == "settle" and end[0].get("fault") == "wallet")
    mismatch = re.fullmatch(r"ticket_reconcile_mismatch:(\d+)->(\d+):cost=(\d+)", end[0].get("result", ""))
    _require(mismatch and int(mismatch[1]) == facts["tickets"] and int(mismatch[3]) == facts["price"]
             and 0 <= int(mismatch[1]) < int(mismatch[2]) <= 10
             and any(r.get("event") == "page" and r.get("page") == "daily_hunt_hub"
                     and r["at"] > after[-1]["at"] for r in events))
    return session, int(mismatch[2])


def _finished_goal(host, obs, card):
    """Require the matching model and a positive badge, never a number from another card."""
    x, y, w, h = card.box
    tone = progress_tone(obs.frame, Panel(x, y, x+w, y+h))
    if tone not in ("green", "complete"):
        return False
    if type(card.done) is int:
        return type(card.total) is int and 0 < card.done <= card.total
    roi = layout_of_frame(obs.frame).roi_xywh_to_canvas((45, 643, 199, 65), "left", v_anchor="bottom")
    words = host.read_part(obs.frame, roi)
    times = [clock_to_ms(str(r.get("text", "")).replace("：", ":"))
             for r in words if r.get("confidence", 0) >= .9]
    return sum(1 for value in times if value and value < card.target_ms) == 1


def _observe_return(host, entry, meter):
    vehicles = catalog(host.root)
    facts, prev, count, last_seq = entry.facts, None, 0, -1
    for _ in range(10):
        host.clock.sleep(.23)
        seen = host.gateway.look(force_ocr=True)
        obs, row = seen.obs, seen.facts
        _require(obs.seq > last_seq and not obs.ocr_reused and obs.reused_from is None and obs.complete)
        last_seq = obs.seq
        if (seen.page != "daily_hunt_hub" or seen.risk.level != Risk.CLEAR or seen.raw.level != Risk.CLEAR
                or seen.read.provisional or row.get("pass_locked") is not False
                or row.get("event_kind") != "hunt" or row.get("car_title") != facts["event_identity"]
                or row.get("ticket_cost") != facts["price"] or "选车" not in seen.read.controls):
            prev, count = None, 0
            continue
        view = read_hunt_objectives(obs.frame, obs.rows, vehicles, expected_title=facts["event_identity"],
                                    read_line=host.read_line, read_part=host.read_part)
        cards = [c for c in view.cards if not c.locked and c.reward == "blueprint" and c.kind == "car_timed"
                 and canonical_car_key(c.car) == canonical_car_key(facts["vehicle_title"])
                 and c.target_ms and _finished_goal(host, obs, c)] if view else []
        wallet, tickets = balance_of(row), row.get("tickets")
        if len(cards) != 1 or not wallet or type(tickets) is not int:
            prev, count = None, 0
            continue
        _require(meter <= tickets <= 10 and all(a >= b for a, b in zip(wallet, facts["before"])))
        current = (wallet, tickets, cards[0].target_ms, cards[0].done, cards[0].total)
        count = count+1 if current == prev else 1
        prev = current
        if count >= 3 and host.gateway.purse.read(row) == wallet:
            return wallet
    raise ValueError("请停留在原寻车条件的图纸页，未核实连续画面，不会发车")


def close_finished_hunt(host):
    entry = host.ledger.current
    if entry is None:
        return None
    original = _history(host, entry)
    balance = _observe_return(host, entry, original[1])
    host.observer.check()
    _require(_history(host, entry) == original and not host.stopping())
    # This is a fresh session. No result, amount or active-race transition is inferred.
    closed = host.ledger.settle(Receipt(entry.job, host.gateway.purse.session, entry.id, None, balance,
                                        source="returned_without_credit"))
    _require(closed.phase == UNCREDITED and host.ledger.current is None)
    host.journal("hunt_return_closed", id=entry.id, phase=closed.phase, credited=False)
    return dict(mode="settle", event="hunt", session=original[0], resumed_from=original[0],
                terminal="finished_without_income", starts_sent=0, rounds_settled=0, race_in_flight=False,
                credited=False, phase=closed.phase, start_id=entry.id)


def resume_finished_hunt(session, started, result_cls):
    from .host import Host

    host = Host(session.context, session.storage.bundle_root, modes=("daily.hunt",))
    if not host.ledger.in_flight:
        return None
    if session._stop_fn() or session._probe_live_account_conflict():
        raise ValueError("当前无法确认原账户，未续结算")
    report = close_finished_hunt(host)
    return result_cls(True, "daily_events", "completed", "原局已结束，未计收入，未再次发车",
                      elapsed_s=time.monotonic()-started, report=report)
