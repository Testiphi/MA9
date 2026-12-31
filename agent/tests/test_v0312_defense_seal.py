"""Defense-in-depth for post-tap interruptions and Android credit receipts."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from ma9_agent import android_host
from ma9_agent.engine.daily_event_flow import _event_purchase
from ma9_agent.engine.daily_screen_recognizers import ticket_prompt_reader
from ma9_agent.engine.evidence import Observation, Sighting
from ma9_agent.engine.ledger import StartLedger, StartBlocked, PRESSED, REJECTED
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from test_event_ticket_panel import panel, IMAGES

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("cost,before,meter,refused", [
    (1, 6, "6/10", False), (1, 6, None, False), (1, 6, "?/10", False), (1, 6, "1/10", False),
    (0, 0, "0/10", False), (1, 6, "0/10", False), (2, 6, "1/10", False), (2, 6, "2/10", False),
    (1, 1, "0/10", False), (2, 2, "0/10", False), (2, 3, "1/10", False), (2, 1, "0/10", False),
    (1, None, "0/10", False), (1, False, "0/10", False), (2, 0, "1/10", False),
    (1, 0, "0/10", True), (2, 1, "1/10", True)])
def test_top_up_panel_is_not_a_refusal_without_matching_shortage(tmp_path, cost, before, meter, refused):
    ledger = StartLedger(tmp_path/"starts.jsonl", lambda: 1.)
    permit = ledger.reserve("daily.hunt", price=cost, tickets=before)
    permit.price = cost
    ledger.arm(permit)
    ledger.advance(PRESSED)
    run = NS(race=ledger.current, start=permit.entry.id, permit=permit, idle_until=1., saw=ledger.advance)
    frame, rows, _ = panel(tickets=meter)
    obs = Observation(2, 2., frame, tuple(rows))
    spec = DEFAULT_REGISTRY.catalog_for(("daily.hunt",), root=ROOT).pages["purchase"]
    read = ticket_prompt_reader(spec, IMAGES).read(obs)
    assert set(read.controls) == {"X"}
    seen = Sighting(obs, "purchase", read)
    for stale in (replace(seen, page="detail"), replace(seen, page="home"),
                  replace(seen, obs=replace(obs, at=.5)), replace(seen, obs=replace(obs, ocr_reused=True))):
        assert _event_purchase(run, stale).then is None
        assert permit.entry.phase == PRESSED
    close = _event_purchase(run, seen)
    assert close.control == "X"
    if refused:
        assert close.then == "tickets_empty" and permit.entry.phase == REJECTED and not ledger.in_flight
    else:
        assert close.then is None and permit.entry.phase == PRESSED
        for locked in (ledger, StartLedger(tmp_path/"starts.jsonl", lambda: 3.)):
            assert locked.current.phase == PRESSED
            with pytest.raises(StartBlocked):
                locked.reserve("daily.hunt")


@pytest.mark.parametrize("cost", [0, 1])
@pytest.mark.parametrize("key,value", [
    ("cost_unconfirmed", True), ("blue_delta", -1), ("blue_delta", False),
    ("pending_debit", True), ("pending_charge", True), ("refill_pending", True),
    ("ledger_phase", "pressed"), ("ledger_phase", None), ("tickets_spent_net", 2),
    ("blue_spent", 1), ("ticket_refill", {}), ("race_in_flight", True),
])
def test_unsettled_credits_rejected_at_android_boundary(monkeypatch, cost, key, value):
    monkeypatch.syspath_prepend(str(ROOT/"android/app/src/main/python"))
    import ma9_credits
    args = ("", "", "daily_events", json.dumps(dict(event="credits", mode="race", rounds=1)), None, None)
    row = dict(ticket_cost=cost, zero_ticket_verified=cost == 0, solo_finish=True, coins=200,
               tickets_before=6, tickets_after=6-cost, tickets_spent_net=cost, blue_delta=0, ledger_phase="booked")
    report = dict(event="credits", mode="race", session="abc", starts_sent=1, rounds_settled=1,
                  race_in_flight=False, ticket_reconciliations=[row])
    result = dict(ok=True, status="completed", report=report)
    monkeypatch.setattr(android_host, "run_chaquopy_task", lambda *_: json.dumps(result))
    assert json.loads(ma9_credits.run_chaquopy_task(*args)) == result
    for node in (report, row):
        with monkeypatch.context() as patch:
            patch.setitem(node, key, value)
            with pytest.raises(RuntimeError):
                ma9_credits.run_chaquopy_task(*args)
