"""Offline round, duration, seasonal-card and ticket-budget contracts."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from engine_kit import VirtualClock
from ma9_agent.engine import bridge, cycle_bridge, live_events, loot_cycle_bridge
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.ledger import Entry, StartLedger
from ma9_agent.event_refill_budget import TicketBudget, TicketHome, TicketRefillError
from ma9_agent.mp_event_pool import Event


@pytest.mark.parametrize("raw,limit,hours", [
    (None, None, 8760), (-1, None, 8760), (1, 1, 24), (48, 48, 24),
    (50, 50, 25), (2000, 2000, 1000), (9999, 9999, 4999.5), (10**400, 9999, 4999.5),
])
def test_round_and_duration_limits(raw, limit, hours):
    assert cycle_bridge.bridge_rounds(raw) == limit
    assert cycle_bridge.bridge_hours(limit) == hours


def test_campaign_does_not_time_out_during_fifty_slow_rounds(tmp_path):
    clock = VirtualClock()
    ledger = StartLedger(None, clock.wall)
    host = NS(ledger=ledger, clock=clock, folder=tmp_path, local_android=True,
              stopping=lambda: False, journal=Mock())

    def settle():
        index = len(ledger.entries) + 1
        assert index <= 50
        clock.sleep(25 * 60)
        ledger.entries[index] = Entry(index, "classic", "booked", 1, 2, {"coins": 3})
        return Outcome("finished", "round", "done")

    job = NS(name="classic", run=settle)
    with (patch.object(bridge, "session_roots", return_value=(tmp_path, tmp_path)),
          patch.object(bridge, "Host", return_value=host),
          patch.object(bridge, "_build_mode_job", return_value=(NS(), job, {})),
          patch.object(bridge, "local_android", return_value=True),
          patch("ma9_agent.runtime_config.load_resolved_strategies"), patch("ma9_agent.stats_history.record_stats")):
        result = bridge.execute_bridged_job(NS(), tmp_path, mode_key="classic", module_label="test",
                                            preview=False, max_rounds=50)
    assert result.ok and result.terminal == "round_limit"
    assert result.booked_rounds == 50 and result.booked_coins == 150
    assert clock.monotonic() > 12 * 3600


@pytest.mark.parametrize("task,event", [
    ("multiplayer", "classic"), ("multiplayer", "trial"), ("daily_events", "hunt"),
    ("daily_events", "cups"), ("daily_condition", "condition"), ("daily_loot", "loot"),
])
@pytest.mark.parametrize("custom,limit,hours", [
    (None, None, 8760), (50, 50, 25), (2000, 2000, 1000), (10000, 9999, 4999.5),
])
def test_android_bridge_receives_full_budget(tmp_path, task, event, custom, limit, hours):
    session = NS(context=NS(), storage=NS(bundle_root=tmp_path, data_root=tmp_path), _emit_log=Mock())
    opts = dict(mode="race", event=event, rounds=-1, run_limit="available", custom_rounds=custom)
    with (patch.object(bridge, "execute_bridged_job", side_effect=StopIteration) as execute,
          patch("ma9_agent.engine.daily_event_host.skip_closed", return_value=None)):
        with pytest.raises(StopIteration):
            bridge.run_android_bridged_task(session, task, opts, 0, Mock())
    assert execute.call_args.kwargs["max_rounds"] == limit
    assert execute.call_args.kwargs["hours"] == hours
    assert opts["custom_rounds"] == custom


def test_custom_preset_preserves_refill_quota_and_validation(tmp_path):
    opts = dict(mode="race", rounds=1, event="D", custom_rounds=2000,
                ticket_refill=dict(event="D", mode="blue", limit=100))

    def service():
        preset, count = loot_cycle_bridge.android_bridge_limits(opts)
        assert count == 2000
        return loot_cycle_bridge.daily_task_options(preset, "daily_events", "D", tmp_path)["ticket_refiller"]

    assert service() is service()
    for bad in (dict(mode="preview"), dict(run_limit="five"), dict(custom_rounds=True), dict(custom_rounds=0)):
        with pytest.raises(ValueError):
            loot_cycle_bridge.android_bridge_limits({**opts, **bad})


def test_loot_respects_explicit_cycle_deadline(tmp_path):
    cycle = NS(duration=3600, remaining=lambda: 1800)
    session = NS(context=NS(basic_cycle=cycle), storage=NS(bundle_root=tmp_path), _emit_log=Mock())
    execute = Mock(side_effect=StopIteration)
    with pytest.raises(StopIteration):
        loot_cycle_bridge.run_android_loot_task(session, dict(mode="race", rounds=-1), 0, "stop", execute, Mock())
    assert execute.call_args.kwargs["hours"] == .5


@pytest.mark.parametrize("raw,limit,hours", [(-1, None, 8760), (50, 50, 25), (2000, 2000, 1000),
                                             (15000, 9999, 4999.5)])
def test_desktop_entry_points(tmp_path, raw, limit, hours):
    opts = NS(mode="race", rounds=raw, event="hunt")
    settings = NS(mode="single", live=True, repeat=False, event=Event.TRIAL, max_rounds=raw)
    with patch.object(bridge, "execute_bridged_job", side_effect=StopIteration) as execute:
        for fn, args in (
            (bridge.run_desktop_mp_classic, (dict(allow_start_race=True, max_rounds=raw),)),
            (bridge.run_desktop_mp_series, (settings,)),
            (bridge.run_desktop_daily, ("daily_events", opts)),
            (bridge.run_desktop_daily, ("daily_loot", opts)),
        ):
            with pytest.raises(StopIteration):
                fn(NS(), tmp_path, *args)
            assert execute.call_args.kwargs["max_rounds"] == limit
            assert execute.call_args.kwargs["hours"] == hours


def test_continuous_desktop_allows_a_year(tmp_path):
    params = dict(allow_start_race=True, repeat_batches=True, idle_recovery=True, max_rounds=20)
    with patch.object(bridge, "execute_bridged_job", side_effect=StopIteration) as execute:
        with pytest.raises(StopIteration):
            bridge.run_desktop_mp_classic(NS(), tmp_path, params)
    assert execute.call_args.kwargs["max_rounds"] is None
    assert execute.call_args.kwargs["hours"] == 8760


@pytest.mark.parametrize("raw,split,limit,hours", [
    (None, False, None, 8760), (-1, True, None, 8760), (1, True, 1, 24), (2000, True, 2000, 1000),
    (50000, False, 9999, 4999.5),
])
def test_batch_and_per_race_callback(tmp_path, raw, split, limit, hours):
    context = NS(tasker=NS(stopping=False))
    callbacks = []

    def after(blue):
        callbacks.append(blue)
        if limit is None and len(callbacks) == 3:
            context.tasker.stopping = True

    def execute(*args, **kwargs):
        assert kwargs["hours"] == hours and kwargs["max_rounds"] == (1 if split else limit)
        return bridge.BridgeSummary(True, "completed", "round_limit", 1, 10, 1, Mock(), facts={"after": (100, 200)})

    report = cycle_bridge.execute_bridged_batch(execute, context, tmp_path, max_rounds=raw,
                                                allow_start_race=True, after_race=after if split else None)
    assert report["max_rounds"] == limit
    if split:
        assert report["completed_rounds"] == len(callbacks) == (limit or 3)
        assert report["stats"]["coins_earned"] == 10 * len(callbacks)


def test_hundredth_ticket_refill_is_allowed_but_not_the_next(tmp_path):
    budget = TicketBudget(tmp_path, "daily_events", "D", "blue", 100)
    for i in range(100):
        balance = 1000 - i * 5
        handle = budget.reserve(TicketHome("D", 2, 1, (balance, 50)), "paid", 5)
        budget.confirm(handle, TicketHome("D", 2, 10, (balance - 5, 50)))
    assert budget.report()["paid_used"] == 100 and budget.report()["blue_spent"] == 500
    assert not budget.can_use("paid", 5)


@pytest.mark.parametrize("count", [-1, 1, 100, 1000, 2000, 9999, 10000, 0, -2, True, 1.5, "100"])
def test_ticket_and_card_limits(tmp_path, count):
    raw = dict(id="test", category="hunt", title="Test", default_rounds=count)
    if type(count) is int and (count == -1 or 1 <= count <= 9999):
        assert TicketBudget(tmp_path, "daily_events", "D", "blue", count).limit == count
        assert live_events._card(raw, set()).default_rounds == count
    else:
        with pytest.raises(TicketRefillError):
            TicketBudget(tmp_path, "daily_events", "D", "blue", count)
        with pytest.raises(ValueError, match="default_rounds"):
            live_events._card(raw, set())
