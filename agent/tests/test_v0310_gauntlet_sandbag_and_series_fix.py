"""Exercise the real TD command generator, shared page catalog and MP round boundary."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from engine_kit import VirtualClock
from test_engine_series import PROMOTION, ROOT, Table, cards, shot
from ma9_agent import android_gauntlet as android
from ma9_agent.engine.evidence import Car, Observation, Risk
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import CLASSIC, Choice, Goal, MultiplayerJob, Outcome, Round, Selection, at_detail
from ma9_agent.gauntlet_cruise import CruiseReader, cruise_options, sandbag_cruise_policy
from ma9_agent.gauntlet_daily_fsm import GauntletActionKind as Action, GauntletScreenState as Screen, GauntletStepDecision
from ma9_agent.gauntlet_daily_fsm import GauntletDailyPolicy, GauntletDailyStateMachine, GauntletObservation
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.gauntlet_runtime_hooks import make_td_race_runner_hook
from ma9_agent.mp_event_pool import Event
from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot
from ma9_agent.td_hud_reader import TDHudFrameReading


def reading(p):
    hud = TDHudSnapshot(sw_ready=True, nitro_stage="sw_ready", nitro_fill=1, in_perfect_blue_zone=True,
                        minimap_valid=True, minimap_tilt=40)
    return TDHudFrameReading(p, p, True, None, None, [], -1, hud)


@pytest.mark.parametrize("target,t,p,reason", [(None, 6, 1, "progress_stalled"), (60, 4, 2, "behind_target"),
                                              (None, 4, 90, "finish")])
def test_cruise_never_waits_or_brakes_and_releases_for_finish(target, t, p, reason):
    trace, raw = {}, Mock()
    reader = sandbag_cruise_policy(raw, target, trace)
    reader.reset()
    raw.read_frame.side_effect = [reading(1), reading(p), reading(p)]
    first = reader.read_frame(None, 100)
    assert first.hud_snapshot.nitro_fill == 1
    assert StrategyV2Controller(None).step(2, 1, reading(1).hud_snapshot).nitro_cmd == "double_tap"
    cmd = StrategyV2Controller(None).step(2, 1, first.hud_snapshot)
    assert (cmd.nitro_cmd, cmd.drift_cmd, cmd.route_cmd) == ("none", "release", "none")
    assert reader.read_frame(None, 100+t).hud_snapshot.sw_ready
    assert reader.read_frame(None, 101+t).hud_snapshot.sw_ready
    assert trace["cruise_release"] == reason


def test_same_hud_replay_reduces_actual_touch_commands():
    from test_td_race_adapter import FakeClock, FakeContext, FakeController, TDHudReader, run_td_strategy_race
    from test_td_hud_reader import _paint_nitro_bar, _render_progress_frame

    def drive(cruise):
        frames = [_render_progress_frame(None)]
        frames.extend(_paint_nitro_bar(_render_progress_frame(p), fill_ratio=1., fill_rgb=(245, 210, 40),
                                       pink_border=True) for p in range(2, 100, 3))
        frames.append(_render_progress_frame(None))
        ctx = FakeContext(FakeController(frames), recognition_hits={len(frames)-1: "多人结算_成绩继续"})
        clock, reader, trace = FakeClock(step_s=.15), TDHudReader(detect_icons=True), {}
        if cruise:
            reader = sandbag_cruise_policy(reader, None, trace)
        result = run_td_strategy_race(ctx, None, hud_reader=reader, tick_interval_s=0, monotonic=clock.monotonic,
                                      sleep=clock.sleep, smart_drive_fallback=not cruise, enable_aerial_guard=not cruise)
        assert result.status == "finished_race" and result.stop_reason == "screen:result"
        if cruise:
            assert trace["cruise_release"] == "finish"
            assert result.touch_counts["double_tap_360"] == result.touch_counts["drift_down"] == 0
        return result.touch_counts["nitro_double_tap"]

    assert drive(False) > drive(True)


def test_android_qualifier_options_and_unsent_result(tmp_path):
    opts = dict(event="qualifier", mode="race", rounds=1, sandbag_mode=True, finish_at_three=True)
    host = Mock()
    host._stop_fn.return_value = host._probe_live_account_conflict.return_value = False
    host.storage.bundle_root = ROOT
    host.storage.debug_dir = host.storage.data_root = tmp_path
    with (patch("ma9_agent.mp_workflows._series_catalog"), patch.object(android, "make_td_race_runner_hook") as hook,
          patch("ma9_agent.gauntlet_mobile_qualifier.run_qualification", return_value=[31000]*5)):
        result = android.run_android_gauntlet(host, opts, 0)
    assert hook.call_args.kwargs["cruise"] == (True, None)
    assert result.ok and result.report["hold_screen"] and not result.report["submitted"]
    assert result.report["qualifier_cruise"] and not result.report["finish_at_three"]
    assert cruise_options(dict(opts, qualifier_cruise=False)) == (False, None)
    assert cruise_options(dict(sandbag_qualifier_target_sec=65)) == (True, 65)
    assert android.options(dict(event="defense_prepare", mode="race", rounds=1, sandbag_mode=True))[2] == 1
    with pytest.raises(ValueError):
        android.options(dict(opts, allow_submit_qualification=True))


@pytest.mark.parametrize("bad", [False, -1, 0, "60", float("inf"), float("nan")])
def test_bad_target_rejected_before_start(bad):
    with pytest.raises(ValueError):
        android.options(dict(event="qualifier", mode="race", rounds=1, sandbag_qualifier_target_sec=bad))


def test_daily_qualifier_flag_survives_each_slot():
    policy = GauntletDailyPolicy(mode="sandbag_daily", sandbag_mode=True, allow_start_race=True)
    machine = GauntletDailyStateMachine(policy)
    first = machine.decide(GauntletObservation(Screen.QUALIFICATION_SETUP, "ready", ready_to_start=True))
    assert first.metadata["qualifier_cruise"] and policy.finish_at_three
    for slot in range(1, 5):
        page = GauntletObservation(Screen.BO5_RACE_RESULT, "result", bo5_race_index=slot,
                                   bo5_race_kind="qualification", observed_text=("下一场比赛",))
        step = machine.decide(page)
        assert step.metadata["qualifier_cruise"] and step.metadata["race_slot"] == slot+1


def test_hook_scopes_cruising_to_all_five_qualifiers_and_keeps_result_verification():
    race = Mock()
    summary = race.return_value
    summary.status, summary.race_started = "finished_race", True
    summary.stop_reason, summary.last_screen = "screen:result", "result"
    summary.to_dict.return_value = {}
    hook = make_td_race_runner_hook(strategy_catalog=Mock(), race_fn=race, hud_reader_factory=Mock,
                                    cruise=(True, 60))
    ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
    for kind in ("attack", "qualification"):
        for slot in range(1, 6):
            action = Action.START_QUALIFICATION_RACES if kind == "qualification" else Action.START_ATTACK_RACE
            decision = GauntletStepDecision(action if slot == 1 else Action.ADVANCE_BO5_NEXT_RACE, "test",
                                             Screen.BO5_RACE_RESULT, starts_race=True,
                                             metadata=dict(series_kind=kind, race_slot=slot))
            assert hook.run(ctx, decision, guard=Mock())
            kw = race.call_args.kwargs
            assert kw["verify_settlement"]
            assert isinstance(kw["hud_reader"], CruiseReader) == (kind == "qualification")
            assert kw["smart_drive_fallback"] == kw["enable_aerial_guard"] == (kind == "attack")
    summary.status = "max_duration"
    with pytest.raises(Halt, match="race_max_duration"):
        hook.run(ctx, decision, guard=Mock())


def test_catalog_keeps_payment_evidence_and_raw_row_identity():
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT)
    frame, rows = cards(PROMOTION, (0, 201, 255))
    good = catalog.read(Observation(1, 0, frame, tuple(rows)))
    assert good.page == "promotion" and good.raw.level == Risk.NOUN and good.risk.level == Risk.CLEAR
    frame, rows = shot("结算_成绩")
    rows = [dict(r, text="你的排名评级分：1,166", box=[44, 566, 278, 30]) if "评级分" in r["text"] else r for r in rows]
    loss = dict(text="¥12", confidence=.7, box=[330, 567, 50, 28])
    obs = Observation(2, 1, frame, (*rows, loss))
    seen = catalog.read(obs)
    assert seen.page == "purchase" and seen.risk.level >= Risk.OFFER
    assert loss not in seen.read.explained and "继续" not in seen.read.controls
    for extra in (dict(loss), dict(loss, text="购买"), dict(loss, text="¥5", box=[555, 400, 40, 24])):
        assert catalog.read(replace(obs, rows=(*obs.rows, extra))).page == "purchase"


def test_trial_slice_hands_back_after_real_settlement_without_second_tap(request):
    table = Table(SimpleNamespace(addCleanup=request.addfinalizer))
    table.host.context.task_slice_minutes = .01
    job = MultiplayerJob(table.host.gateway, table.clock, table.port, series=Event.TRIAL.value, name="series")
    first = job.run()
    assert first.result == "round" and first.facts["reason"] == "task_slice_reached"
    taps = list(table.taps)
    outcome = job.run()
    assert (outcome.kind, outcome.result, outcome.facts["reason"]) == ("finished", "goal", "task_slice_reached")
    assert table.taps == taps and table.phases == ["booked"]


@pytest.mark.parametrize("series", [CLASSIC, Event.TRIAL.value])
def test_slice_boundary_and_pending_start(series):
    clock, gateway = VirtualClock(), Mock()
    gateway.ledger.in_flight = False
    with patch("ma9_agent.engine.mp_flow.Engine") as engine:
        job = MultiplayerJob(gateway, clock, Mock(), series=series, task_slice_minutes=1)
    job.engine.clock, job.engine.ledger = clock, gateway.ledger
    play = engine.return_value.run
    play.return_value = Outcome("finished", "round", "done")
    clock.sleep(59.99)
    assert job.run().result == "round" and not job._slice_due()
    clock.sleep(.01)
    gateway.ledger.in_flight = True
    assert not job._slice_due()
    gateway.ledger.in_flight = False
    assert job.run().facts["reason"] == "task_slice_reached"
    play.assert_called_once()


def test_loss_protection_survives_expiry(request):
    table = Table(SimpleNamespace(addCleanup=request.addfinalizer), score=40)
    frame, rows = table.boards["done"]
    table.boards["done"] = frame, [dict(r, text="1,018") if r["text"] == "1,030" else r for r in rows]
    job = MultiplayerJob(table.host.gateway, table.clock, table.port, series=Event.TRIAL.value, name="series",
                         task_slice_minutes=.01)
    outcome = job.run()
    assert outcome.result == "round" and outcome.facts["guard"] == "掉分保护"
    assert table.host.ledger.last("series").facts["guard"] == "掉分保护"


def test_slice_expiring_during_selection_precedes_launch_reservation():
    facts = dict(figures=(300, 60), score=3210, tank=5, fuel=4, touchdrive=True, playable=True, start_lit=True)
    memo = Round(Mock(), Goal(), selection=Selection(Choice.READY, car=Car.of(facts)), before_launch=Mock(),
                 slice_due=lambda: True)
    finish = at_detail(SimpleNamespace(memo=memo, purse=Mock()), SimpleNamespace(facts=facts))
    assert finish.result == "goal" and finish.facts["reason"] == "task_slice_reached"
    memo.before_launch.assert_not_called()


@pytest.mark.parametrize("minutes", [0, -1, True, "1", float("nan"), float("inf")])
def test_disabled_and_invalid_slice_never_ends_a_job(minutes):
    clock = VirtualClock()
    with patch("ma9_agent.engine.mp_flow.Engine") as engine:
        job = MultiplayerJob(Mock(), clock, Mock(), task_slice_minutes=minutes)
    job.engine.clock, job.engine.ledger.in_flight = clock, False
    engine.return_value.run.return_value = Outcome("finished", "round", "done")
    clock.sleep(7200)
    assert job.run().result == job.run().result == "round"
