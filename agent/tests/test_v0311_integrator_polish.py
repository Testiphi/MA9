"""Integration boundaries for the solo garage, preflight and Android options."""
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from engine_kit import Rig
from ma9_agent.engine import bridge, condition_rotation, custom_tape_runner, daily_event_flow as daily
from ma9_agent.engine import solo_memo_and_priority as solo
from ma9_agent.engine.account_memo import get_account_memo_store
from ma9_agent.engine.bridge_priority_options import parse_car_priority_overrides
from ma9_agent.engine.car_picker import (CarPicker, PickerResult, PickerStatus,
                                         PolicyAction, ScanSummary)
from ma9_agent.engine.chart import Fail, Press, Wait
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.evidence import Car, Observation, PageRead, PageSpec, Risk, Sighting
from ma9_agent.engine.hunt_efficiency import HuntPlan
from ma9_agent.engine.hunt_picker import HuntGaragePicker, hunt_policy
from ma9_agent.engine.loot_fastpick import LootPicker, LootRound, _LootPolicy, at_loot_detail
from ma9_agent.engine.loot_flow import LOOT_CHART
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from test_car_picker_column_memory import _FakeGateway, _FakeReader, _FakeScroller, _cand
from test_v0310_w3_fast_loot_ktm_and_arch import Replay

ROOT = Path(__file__).resolve().parents[2]
VIPER = "Dodge Viper ACR"
VID = "car_8cafd9cbd7cf839d"


def sighting(seq, page="detail", rows=(), **facts):
    obs = Observation(seq, seq * .25, np.zeros((720, 1280, 3), np.uint8), rows)
    return Sighting(obs, page, PageRead((), facts, {"返回": True}), PageSpec(page, lambda _: None))


def test_stall_02_hunt_onnx(monkeypatch, tmp_path):
    path = Path(os.getenv("MA9_STALL_02_PNG", ROOT.parents[1] /
                "codex_pipeline/runs/v0311_wave1/mumu_patrol/stall_02.png"))
    if not path.is_file():
        pytest.skip("External MuMu capture unavailable")
    import cv2
    from tools.replay_android_ocr import AndroidReplayOcr

    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path / "state" / "account_memo.json"))
    ocr = AndroidReplayOcr()
    frame = cv2.resize(cv2.imread(str(path)), (1280, 720), interpolation=cv2.INTER_AREA)
    catalog = DEFAULT_REGISTRY.catalog_for(["daily.hunt"], root=ROOT)
    captures, taps = [], []

    def look(**kwargs):
        seq = len(captures) + 1
        seen = catalog.read(Observation(seq, seq * .3, frame.copy(), tuple(ocr(frame))))
        captures.append(seen)
        return seen

    first = look()
    assert first.page == "daily_event_garage" and first.risk.level == Risk.CLEAR
    gate = NS(look=look, tracker=NS(last=first), foreign_input=Mock())
    host = Mock(gateway=gate, clock=NS(sleep=lambda _: None), root=ROOT, data_root=tmp_path, shown=frame,
                ledger=None, tap=lambda *pt: taps.append(pt) or True, read_line=lambda _, r: ocr(frame, r, only_rec=True),
                read_part=lambda _, r: ocr(frame, r))
    port = DailyEventHost(host, Mock(bundle={}), mode_key="daily.hunt", event_arg="hunt",
                          options={"car_priority_overrides": {}})
    port.hunt_session.title = "Miura Concept"
    port.hunt_session.plan = HuntPlan((VIPER,))
    run = NS(memo=daily.HuntRound(port, hub_seen=True, car_title="Miura Concept"), carry_sighting=Mock(), log=Mock())
    assert daily.HUNT_EVENT_CHART.states["hub"].on[first.page](run, first).state == "choose"
    run.carry_sighting.assert_called_once_with(first)
    monkeypatch.setattr("ma9_agent.mp_car_selection.queue_car_thumb", lambda *args: None)
    # Only the garage was captured. Stop at the detail boundary.
    monkeypatch.setattr(HuntGaragePicker, "_confirm_detail_landing",
                        lambda self, c, s: PickerResult(PickerStatus.UNSURE, "end_of_capture", c))
    result = port.choose(run, run.memo.car_title)
    assert result.reason == "end_of_capture"
    assert len(captures) >= 2 and taps == [(729, 336)]
    c = result.candidate
    assert (c.title, c.vehicle_id, c.score, c.fuel, c.capacity) == (VIPER, VID, 2827, 6, 6)


@pytest.mark.parametrize("changed", [False, True])
def test_hunt_reacquires_only_same_car(monkeypatch, changed):
    before, moving, settled = [sighting(i, "daily_event_garage") for i in (1, 2, 3)]
    car = _cand(VID, VIPER, 400)
    fresh = replace(car, point=(500, 300), score=car.score + int(changed))
    gate = NS(tracker=NS(last=moving))
    scroll = NS(garage_pages={"daily_event_garage"}, wait_settled_garage=lambda: settled)
    picker = HuntGaragePicker(gate, Mock(), Mock(), scroll, hunt_policy(HuntPlan((VIPER,)), ()), tap_fn=Mock())
    picker._visible = lambda _: [fresh]
    checks = Mock(side_effect=[False, True])
    monkeypatch.setattr(CarPicker, "_reconfirm_and_tap_card", checks)
    assert picker._reconfirm_and_tap_card(before, car) is (not changed)
    assert checks.call_count == (1 if changed else 2)
    if not changed:
        checks.assert_called_with(settled, fresh, discovery=True)


def test_hunt_does_not_repeat_unacknowledged_input(monkeypatch):
    scroll = NS(wait_settled_garage=Mock())
    gate = NS(tracker=NS(last=None))
    picker = HuntGaragePicker(gate, Mock(), Mock(), scroll, hunt_policy(HuntPlan((VIPER,)), ()), tap_fn=Mock())
    check = Mock(return_value=False)
    monkeypatch.setattr(CarPicker, "_reconfirm_and_tap_card", check)
    assert not picker._reconfirm_and_tap_card(sighting(1, "daily_event_garage"), _cand(VID, VIPER, 400))
    check.assert_called_once()
    scroll.wait_settled_garage.assert_not_called()


def test_loot_slot_priority_and_no_initial_rewind():
    first = replace(_cand("a", "a", 400), slot=1)
    third = replace(_cand("c", "c", 900), slot=3)
    scan = ScanSummary(0, True, False, False, 0)
    policy = _LootPolicy(slot_order=(3, 1))
    assert policy.decide([first], scan)[0] == PolicyAction.SCROLL_NEXT
    assert policy.decide([first, third], scan)[:2] == (PolicyAction.PICK, third)
    mid = replace(scan, at_left_edge=False, candidates_seen=(third,))
    assert policy.decide([first], mid)[0] == PolicyAction.UNSURE
    assert policy.decide([first], replace(mid, swipes=3))[0] == PolicyAction.SCROLL_PREV


@pytest.mark.parametrize("opts,budget", [
    ({}, 2), ({"car_order": "8,3"}, 24), ({"cars": [VIPER]}, 24),
    ({"car_priority_overrides": {"loot": {"ordered_ids": [VID]}}}, 24),
])
def test_loot_search_budget(monkeypatch, tmp_path, opts, budget):
    rig = Rig([])
    try:
        port = Replay(rig).loot
        port.host.context, port.host.data_root, port.host.root = NS(), tmp_path, ROOT
        port.options = {"car_priority_overrides": {}, **opts}
        def pick(self, run, *, arrival):
            assert self.max_swipes == budget
            assert self.policy.priority_swipes == budget
            return PickerResult(PickerStatus.UNSURE, "fixture")
        monkeypatch.setattr(LootPicker, "pick", pick)
        assert port.choose(NS(memo=NS(garage_arrival=sighting(1, "loot_garage")))).reason == "fixture"
    finally:
        rig.close()


@pytest.mark.parametrize("slots", [True, False])
def test_explicit_loot_can_reach_fourth_page(slots):
    cards = [replace(_cand(str(i), str(i), 400), slot=i) for i in range(1, 5)]
    scroll = _FakeScroller([(np.full((720, 1280, 3), 40+i, np.uint8), [card]) for i, card in enumerate(cards)])
    gate = _FakeGateway(scroll)
    port = NS(host=NS(root=ROOT), options={"car_priority_overrides": {"loot": {"ordered_titles": ["4"]}}})
    policy = _LootPolicy(slot_order=(4,)) if slots else solo.ordered_policy(_LootPolicy(), "loot", port)

    def tap(*args):
        gate.in_detail = True
        return True

    picker = LootPicker(gate, Mock(), _FakeReader(scroll), scroll, policy, tap_fn=tap, max_swipes=policy.swipe_budget)
    result = picker.pick()
    assert result.status is PickerStatus.READY and result.candidate.title == "4"
    assert scroll.steps == ["next"] * 3


@pytest.mark.parametrize("wrong", [True, False])
def test_loot_rejects_conflicting_detail_title(monkeypatch, wrong):
    rows = tuple(dict(text=text, confidence=.99, box=[180, y, 80, 18])
                 for text, y in (("Dodge", 110), ("Viper ACR", 138)))
    seen = sighting(3, rows=rows, zero_ticket_verified=True, fuel=4, touchdrive=True, playable=True)
    reader = NS(catalog={VID: {"title": VIPER, "id": VID}})
    candidate = _cand("other", "Other", 400) if wrong else _cand(VID, VIPER, 400)
    picker = LootPicker(Mock(), Mock(), reader, Mock(), _LootPolicy(slot_order=(1,)), tap_fn=Mock())
    ready = PickerResult(PickerStatus.READY, candidate=candidate, detail_sighting=seen, car=Car.of(seen.facts))
    monkeypatch.setattr(CarPicker, "_confirm_detail_landing", lambda *args: ready)
    result = picker._confirm_detail_landing(candidate, None)
    assert result.status == (PickerStatus.UNSURE if wrong else PickerStatus.READY)
    memo = LootRound(NS(_card_reader=reader), selection=ready)
    launch = at_loot_detail(NS(memo=memo, purse=Mock()), seen)
    assert isinstance(launch, Fail if wrong else Press)


def test_zero_fuel_recovers_without_blacklisting():
    picked = PickerResult(PickerStatus.READY, facts={"vehicle_title": VIPER})
    memo = daily.CupsRound(NS(), hub_seen=True, event_identity="D", selection=picked)
    run = NS(memo=memo, purse=Mock(), permit=None, launched=False, race=None, streak=2, carry_sighting=Mock())
    assert isinstance(daily._check_car(run, sighting(1, fuel=0)), Wait)
    assert daily._check_car(run, sighting(2, fuel=6)).state == "start"
    assert not memo.rejected and memo.rejection_sample is None
    assert isinstance(daily._check_car(run, sighting(3, fuel=0)), Wait)
    assert isinstance(daily._check_car(run, sighting(4, fuel=0)), Press)


def test_reject_requires_two_consecutive_same_car_and_reason():
    picked = PickerResult(PickerStatus.READY, facts={"vehicle_title": VIPER})
    memo = daily.CupsRound(NS(), hub_seen=True, event_identity="D", selection=picked)
    run = NS(memo=memo, purse=Mock(), permit=None, launched=False, race=None, streak=2)
    for seq, score, reason in [(1, 100, None), (2, 200, None), (3, 200, "locked"), (5, 200, "locked")]:
        assert isinstance(daily._check_car(run, sighting(seq, fuel=0, score=score, blocked=reason)), Wait)
    action = daily._check_car(run, sighting(6, fuel=0, score=200, blocked="locked"))
    assert isinstance(action, Press)
    action.on_dispatch({}, False)
    assert not memo.rejected
    action.on_dispatch({}, True)
    assert memo.rejected == memo.skipped_cars == {VIPER}
    assert isinstance(daily._check_car(run, sighting(7, blocked="currency_guard:offer")), Fail)


@pytest.mark.parametrize("chart", [LOOT_CHART, daily.CUPS_EVENT_CHART, daily.HUNT_EVENT_CHART])
def test_detail_after_open_waits_one_frame(chart):
    handler = chart.states["hub"].on["detail"]
    memo = LootRound(NS(), garage_request_input=0) if chart is LOOT_CHART else NS(hub_seen=True, port=NS())
    run = NS(memo=memo, inputs=1, streak=1)
    assert isinstance(handler(run, sighting(1)), Wait)
    run.streak = 2
    assert isinstance(handler(run, sighting(2)), Press)


def test_direct_trial_after_open_does_not_back(monkeypatch):
    memo = daily.ConditionRound(NS(), hub_seen=True, event_identity=condition_rotation.TRIAL)
    run = NS(memo=memo, inputs=1, streak=1, log=Mock())
    monkeypatch.setattr(condition_rotation.events, "lookup", lambda *args: None)
    monkeypatch.setattr(condition_rotation, "navigation_blocked", lambda _: False)
    seen = NS(obs=NS(text="规定车辆"), facts=dict(playable=True, fuel=4, tank=6, score=3250, touchdrive=True),
              read=NS(controls={"票券发车": True}))
    assert daily.CONDITION_EVENT_CHART.states["hub"].on["detail"](run, seen).state == "launch"


def test_android_loot_options_and_state_roundtrip(monkeypatch, tmp_path):
    state = tmp_path / "ma9_data" / "state"
    tapes = state / "custom_event_tapes"
    tapes.mkdir(parents=True)
    monkeypatch.setenv("MA9_DATA_DIR", str(state.parent))
    for key in ("MA9_ACCOUNT_MEMO_PATH", "MA9_CAR_PRIORITY_JSON"):
        monkeypatch.delenv(key, raising=False)
    config = {"loot": {"ordered_ids": [VID], "ordered_titles": [VIPER], "empty_fuel_behavior": "wait_selected"}}
    (state / "car_priority_overrides.json").write_text(json.dumps(config))
    assert parse_car_priority_overrides() == config
    store = get_account_memo_store()
    store.record_owned_vehicle(VID, VIPER, "B", 4, 2827, 6)
    assert json.loads((state / "account_memo.json").read_text("utf8"))["owned_vehicles"][VID]["rank"] == 2827
    path = tapes / "daily_loot.json"
    doc = {"task_id": "daily_loot", "steps": [dict(action="tap", t_ms=250, x=.3, y=.4, x2=.3, y2=.4, duration_ms=0)]}
    path.write_text(json.dumps(doc))
    assert custom_tape_runner.parse_steps(doc)[0]["xy"] == (.3, .4)
    active = dict(enabled=True, task_id="daily_loot", tape_path=str(path))
    (state / "active_custom_tape.json").write_text(json.dumps(active))
    assert custom_tape_runner._source("daily.loot", {}, state.parent) == doc
    opts = dict(use_custom_tape=True, custom_tape_task_id="daily_loot", custom_tape_path=str(path),
                car_priority_overrides=config)
    monkeypatch.setattr(bridge, "run_android_loot_task",
                        lambda s, o, t, c, execute, r: execute(mode_key="daily.loot", daily_options={}))
    monkeypatch.setattr(bridge, "execute_bridged_job", lambda **kw: kw["daily_options"])
    result = bridge.run_android_bridged_task(NS(), "daily_loot", dict(opts, mode="race"), 0, Mock())
    assert custom_tape_runner.solo_options(result) == opts
    assert solo.solo_priority("loot", result).wait
    assert custom_tape_runner._source("daily.loot", result, state.parent) == doc
