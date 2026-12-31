"""Replay delayed TD forks, launch bursts and ticketed daily detail handoffs."""
from dataclasses import replace
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from ma9_agent import td_race_adapter as adapter
from ma9_agent.engine import daily_event_flow as flow, daily_event_host as daily, loot_host as loot
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.evidence import Car, Control
from ma9_agent.engine.loot_flow import solo_transitions
from ma9_agent.race_controller import StrategyV2Controller, TDHudSnapshot as Hud
from test_car_picker_column_memory import _detail_sighting, _garage_sighting
from test_race_strategy_v2 import sample_track_v2
from test_td_race_adapter import FakeClock, FakeContext, FakeController, _render_progress_frame


def point(action, p, end, **kw):
    return dict(action=action, progress_gte=p, not_after=end, **kw)


SWIPE = point("swipe_right", 2, 7)
SPIN = point("double_tap_360", 6, 11, post_nitro="orange", post_delay_ms=280)
ICONS = Hud(icon_count=3, selected_icon_idx=0, icon_kinds=("straight_arrow", "flat_ramp", "nitro_bottle"))


def controller(*actions, score=2228, **kw):
    return StrategyV2Controller(sample_track_v2(actions=list(actions)), adaptive_td=True, car_score=score, **kw)


@pytest.mark.parametrize("x,goal", [(563, 0), (640, 1), (717, 2)])
def test_late_three_slots_one_verified_retry(x, goal):
    tap = point("tap", 2, 7, target=[x, 127])
    c = controller(tap)
    wrong = replace(ICONS, selected_icon_idx=(goal + 1) % 3)
    assert c.step(0, 2, Hud()).route_cmd == "none"
    assert c.step(.6, 3, wrong).route_target == (x, 127)
    assert c.step(.85, 3, wrong).route_cmd == "none"
    assert c.step(.89, 3, wrong).route_target == (x, 127)
    assert c.step(1.2, 4, wrong).route_cmd == "none"
    c.reset()
    c.step(0, 2, wrong)
    assert c.step(.3, 3, replace(ICONS, selected_icon_idx=goal)).route_cmd == "none"
    assert c.step(.4, 3, wrong).route_cmd == "none"


@pytest.mark.parametrize("action", ["swipe_left", "swipe_right"])
def test_late_swipe_and_deadlines(action):
    c = controller(dict(SWIPE, action=action))
    assert c.step(0, 2, Hud()).route_cmd == "none"
    assert c.step(.4, 3, ICONS).route_cmd == action
    for t, p in [(1.3, 4), (.8, 7)]:
        c.reset()
        assert c.step(0, 2, Hud()).route_cmd == "none"
        assert c.step(t, p, Hud()).route_cmd == action
    assert controller(point("tap", 2, 7, target=[640, 545])).step(0, 2).route_cmd == "tap"


@pytest.mark.parametrize("hud", [Hud(), ICONS])
def test_missed_or_flat_fork_converts_only_next_spin(hud):
    c = controller(SWIPE, SPIN, point("double_tap_360", 18, 21))
    c.step(0, 2, hud)
    c.step(1.4, 4, Hud())
    assert c.step(2, 6).drift_cmd == "release"
    flat = c.step(2.5, 7)
    assert (flat.drift_cmd, flat.nitro_cmd) == ("release", "tap_1")
    assert c.step(2.9, 8).nitro_cmd == "none"
    assert c.step(7, 18).drift_cmd == "release"
    assert c.step(7.5, 19).drift_cmd == "double_tap_360"


def test_slow_by_progress_or_rating_but_never_after_deadline():
    c = controller(SPIN, score=4837)
    c.step(0, 2)
    assert c.step(2, 6).drift_cmd == "release"
    assert c.step(2.5, 7).drift_cmd == "double_tap_360"
    assert controller(SPIN, score=3600).step(0, 6).drift_cmd == "double_tap_360"
    assert controller(dict(SPIN, not_after=6)).step(0, 6).drift_cmd == "double_tap_360"


@pytest.mark.parametrize("ready", [Hud(nitro_fill=.15), Hud(sw_ready=True)])
def test_ramp_lip_then_empty_charge_burst_and_no_air_cut(ready):
    cut = point("nitro_cut", 8, 10, id="air_cut_p8")
    c = controller(SWIPE, SPIN, cut, enable_aerial_guard=True)
    c.step(0, 2, ICONS)
    c.step(1, 4, replace(ICONS, selected_icon_idx=1))
    assert c.step(2, 6, Hud()).drift_cmd == "release"
    assert c.step(2.4, 7).drift_cmd == "double_tap_360"
    assert c.step(2.7, 7, Hud(nitro_fill=.11)).nitro_cmd == "none"
    assert c.step(2.75, 7, Hud(nitro_fill=.149)).nitro_cmd == "none"
    burst = c.step(2.8, 8, ready)
    assert (burst.drift_cmd, burst.nitro_cmd) == ("release", "double_tap")
    assert c.step(3.2, 9, Hud(nitro_fill=.3)).nitro_cmd == "none"
    assert c.step(3.9, 10).drift_cmd == "release"


@pytest.mark.parametrize("stage", ["orange", "purple_sw"])
def test_no_burst_during_burn_or_after_timeout(stage):
    c = controller(point("double_tap_360", 6, 10))
    c.step(0, 7)
    c.step(.33, 7, Hud())
    assert c.step(.5, 8, Hud(nitro_fill=.3, nitro_stage=stage)).nitro_cmd == "none"
    assert c.step(2, 9, Hud(nitro_fill=.3)).nitro_cmd == "none"


def test_slow_air_allows_sw_in_suppression_range_and_preserves_later_cut():
    c = controller(point("double_tap_360", 61, 63), point("nitro_cut", 66, 68, id="air_cut_p66"),
                   max_progress_jump=100)
    c.step(0, 62)
    assert "auto_sw" in c.step(.2, 63, Hud(sw_ready=True)).reasons
    assert c.step(1.4, 66).drift_cmd == "tap_cut"


def test_yellow_fallback_excludes_blue_zone():
    hud = Hud(nitro_stage="yellow", nitro_fill=.55)
    assert "fallback_nitro" in controller().step(0, 2, hud).reasons
    assert "fallback_nitro" not in controller().step(0, 2, replace(hud, in_perfect_blue_zone=True)).reasons
    assert StrategyV2Controller().step(0, 2, hud).nitro_cmd == "none"


@pytest.mark.parametrize("verify,override,expected", [(False, None, 1), (True, None, 0), (True, False, 1)])
def test_adapter_default_offline_replay_swipes_immediately(verify, override, expected):
    clock = FakeClock(step_s=.05)
    device = FakeController([_render_progress_frame(p) for p in (1, 2, 3, 4, 8, 9)])
    result = adapter.run_td_strategy_race(
        FakeContext(device), sample_track_v2(actions=[SWIPE]), verify_settlement=verify, adaptive_td=override,
        monotonic=clock.monotonic, sleep=clock.sleep, car_score=2228, max_duration_s=2, tick_interval_s=.05)
    assert result.touch_counts.get("route_swipe_right", 0) == expected


@pytest.mark.parametrize("module,host", [(daily, daily.DailyEventHost), (loot, loot.LootHost)])
def test_hosts_pass_score_and_enable_aerial(module, host):
    port = Mock(_last_car_facts={"score": 2228}, route_info={}, max_race_s=90)
    port._bind_loading_strategy.return_value = (None, "unreadable")
    with patch.object(module, "resolve_progress_template_path"), patch.object(module, "TDHudReader"), \
            patch.object(module, "run_td_strategy_race", side_effect=StopIteration) as drive, \
            patch.object(daily.events, "daily"), patch.object(daily.events, "route_payload"), \
            patch.object(daily.events, "strategy", return_value=None), pytest.raises(StopIteration):
        host.drive(port, Mock(), joining=False)
    kwargs = drive.call_args.kwargs
    assert kwargs["verify_settlement"] and kwargs["enable_aerial_guard"] and kwargs["car_score"] == 2228


@pytest.mark.parametrize("refill,target", [(None, "launch"), (object(), "refill_check")])
def test_picker_carries_ticketed_detail_and_preserves_slow_path(refill, target):
    run = Mock(memo=flow.CupsRound(NS(), hub_seen=True, refill_request=refill))
    chart = flow.CUPS_EVENT_CHART
    assert not chart.problems()
    seen = _detail_sighting(2)
    picked = PickerResult(PickerStatus.READY, car=Car.of(seen.facts), detail_sighting=seen)
    assert flow._handle_picker_outcome(run, picked, from_garage=True) == flow.Go(target)
    run.carry_sighting.assert_called_once_with(seen)
    assert target in chart.states["choose"].exits
    assert flow._handle_picker_outcome(run, replace(picked, detail_sighting=None), from_garage=True) == flow.Go("check_car")
    assert chart.states["hub"].next_probes["daily_cups_hub"] == ("daily_event_garage", "loot_garage", "daily_cups_hub", "detail")
    assert solo_transitions("loot_hub", "loot_garage")["loot_hub"] == ("loot_garage", "loot_hub")


@pytest.mark.parametrize("fuel,blocked", [(0, False), (3, True)])
def test_launch_can_return_to_choose_only_before_permit(fuel, blocked):
    memo = flow.CupsRound(NS(), hub_seen=True, event_identity="D", selection=NS(facts={"vehicle_title": "J50"}))
    run = NS(memo=memo, permit=None, race=None, launched=False, purse=Mock())
    seen = _detail_sighting(3, fuel=fuel)
    seen = replace(seen, read=replace(seen.read, facts=dict(seen.facts, blocked=blocked),
                                     controls={"返回": Control("返回", (40, 28))}))
    launch = flow.CUPS_EVENT_CHART.states["launch"]
    assert isinstance(launch.on["detail"](run, seen), flow.Wait)
    run.streak = 2
    seen = replace(seen, obs=replace(seen.obs, seq=4, at=4.))
    assert launch.on["detail"](run, seen).then == "choose" and "choose" in launch.exits
    run.permit = object()
    assert isinstance(launch.on["detail"](run, seen), flow.Fail)


@pytest.mark.parametrize("clean", [True, False])
def test_daily_host_passes_clean_garage_and_produces_ticket_detail(clean):
    port = Mock(mode_key="daily.cups", hunt_session=None, options={}, _drained=set(), _fuel_skipped=set(), skipped_cup_cars=set())
    port._column_memory.tracked_keys.return_value = ()
    port._build_picker_policy_and_reader.return_value = (Mock(), Mock())
    run = Mock(memo=flow.CupsRound(port, hub_seen=True))
    garage = _garage_sighting(1, "loot_garage")
    garage = replace(garage, obs=replace(garage.obs, ocr_reused=not clean))
    detail = _detail_sighting(2)
    detail = replace(detail, read=replace(detail.read, facts=dict(detail.facts, price=1),
                                          controls={"票券发车": Control("票券发车", (1100, 650))}))
    tracker = port.host.gateway.tracker
    tracker.last = garage

    def pick(r, *, arrival):
        assert r is run and arrival is (garage if clean else None)
        tracker.last = detail
        return PickerResult(PickerStatus.READY, car=Car.of(detail.facts))

    with patch.object(daily, "CarPicker") as picker, patch.object(daily.events, "apply_policy"), \
            patch.object(daily.events, "daily"):
        picker.return_value.pick.side_effect = pick
        picker.return_value.blocked_skipped = ()
        result = daily.DailyEventHost.choose(port, run)
    assert result.detail_sighting is detail
    assert port.host.observer.invalidate_cache.call_count == int(not clean)
    assert flow._handle_picker_outcome(run, result, from_garage=True) == flow.Go("launch")
    assert flow.CUPS_EVENT_CHART.states["launch"].on["detail"](run, detail) == flow.Go("start")


def test_hairpin_sprint_authored_windows_emira():
    path = Path(__file__).resolve().parents[2] / "data/generated/all_261_strategies_v2.json"
    tracks = json.loads(path.read_text(encoding="utf8"))["tracks"]
    doc = next(d for city in tracks.values() for d in city.values() if d.get("event_id") == 385)
    c = StrategyV2Controller(doc, adaptive_td=True, car_score=2228, enable_aerial_guard=True)
    c.step(0, 1)
    assert c.step(.7, 2).route_cmd == "none"
    assert c.step(1.3, 3, ICONS).route_cmd == "swipe_right"
    c.step(2, 4, replace(ICONS, selected_icon_idx=1))
    assert c.step(3.4, 6).drift_cmd == "release"
    assert c.step(4, 7).drift_cmd == "double_tap_360"
    c.step(4.3, 7)
    assert c.step(4.4, 8, Hud(nitro_fill=.16)).nitro_cmd == "double_tap"
    c.step(8, 13, ICONS)
    c.step(9, 15, replace(ICONS, selected_icon_idx=1))
    assert c.step(11, 18).drift_cmd == "release"
    assert c.step(11.6, 19).drift_cmd == "double_tap_360"
    assert c.step(12.7, 22).drift_cmd == "release"
    for p in (25, 38, 46, 67, 73):
        c.step(p * .65, p)
    assert c.step(48, 74).route_cmd == "none"
    assert c.step(48.6, 75, ICONS).route_target == (640, 127)
    assert c.step(48.9, 75, ICONS).route_target == (640, 127)
    assert c.step(51, 79).drift_cmd == "release"
    assert c.step(51.5, 80).nitro_cmd == "tap_1"
