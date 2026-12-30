"""Spec-Solo v0.3.6 Android fuel receipts, gallery bearings and guarded probe transitions."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.engine import daily_event_flow as daily, gallery_navigation as gallery
from ma9_agent.engine.bridge import BridgeSummary
from ma9_agent.engine.car_picker import CarCandidate, DailyEventCarPolicy, EventColumnMemory, PickerResult, PickerStatus, ScanSummary
from ma9_agent.engine.daily_event_host import run_android_daily_event_task
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.loot_cycle_bridge import condition_pool_result, format_android_loot_result
from ma9_agent.engine.loot_flow import LOOT_STATES
from ma9_agent.engine.loot_host import empty_pool_result
from test_daily_credits import word
from test_v026_w4d_gallery_1584 import gallery as view

EMPTY = "selection_failed:no_playable_car_found"


def run_task(event, played=0, reason=None, term="empty", limit=5, ready=None, **facts):
    if reason:
        facts["reason"] = reason
    summary = BridgeSummary(bool(played), "completed" if played else EMPTY, term, played, 0, played,
                            NS(status="finished", reason=""), facts=facts, session="solo")
    summary.next_fuel_ready_at = ready
    session = NS(storage=NS(bundle_root=None), context=NS(), _emit_log=Mock())
    with patch("time.time", return_value=1000):
        if event == "loot":
            return format_android_loot_result(session, "战利品", live=True, rounds=limit, started=0,
                                              summary=summary, result_cls=AndroidTaskResult)
        options = dict(event=event, mode="race", rounds=limit)
        return run_android_daily_event_task(session, "daily_events", options, 0, "stop",
                                            Mock(return_value=summary), AndroidTaskResult)


@pytest.mark.parametrize("event", ["hunt", "condition", "D", "loot"])
@pytest.mark.parametrize("played", [0, 2])
def test_clean_exhaustion_and_preserved_progress(event, played):
    result = run_task(event, played)
    assert result.ok and result.status == ("completed" if played else "skipped")
    report = result.report
    assert report["completed_runs"] == report["rounds_settled"] == played
    assert report["fuel_exhausted"] is True and report["next_fuel_ready_at"] == 1300
    assert report["engine"] == "state_machine" and not report["race_in_flight"]
    if event == "loot":
        assert report["sessions"] == [report["session"]] and report["rounds_requested"] == 5
    report = run_task(event, played, "no_car_with_fuel", ready=1210.8, limit=-1).report
    assert type(report["next_fuel_ready_at"]) is int and report["next_fuel_ready_at"] == 1210


@pytest.mark.parametrize("event,reason,term,played", [
    ("cups_all", "all_open_cups_finished", "empty", 2), ("cups", "no_open_cups", "closed", 0),
    ("hunt", "hunt_stop_loss", "empty", 1), ("condition", "insufficient_tickets", "empty", 0),
    ("D", "refill_unavailable", "empty", 2), ("S", "cup_goals_completed", "goal", 1),
    ("loot", None, "round_limit", 5), ("loot", None, "empty", 5),
    ("condition", "score_below_threshold", "empty", 1), ("hunt", "no_eligible_car", "empty", 0),
])
def test_no_deferral_after_nonfuel_stop_or_limit(event, reason, term, played):
    result = run_task(event, played, reason, term, ready=1500)
    assert result.ok and result.status == ("completed" if played else "skipped")
    assert result.report["completed_runs"] == played
    assert result.report["fuel_exhausted"] is False and result.report.get("next_fuel_ready_at") is None


def test_only_eligible_empty_bookmarks_determine_first_ready_time():
    car = CarCandidate("a", "Alpha", 3000, 3200, 0, 3, 4, 4, (10, 10), (0, 0, 10, 10),
                       False, False, "no_fuel", tier="A")
    candidates = (car, replace(car, vehicle_id="b", title="Bravo", tier="B"),
                  replace(car, vehicle_id="d", title="Delta", tier="D", score=999))
    summary = ScanSummary(1, False, True, True, 0, candidates_seen=candidates)
    picked = PickerResult(PickerStatus.EMPTY, "no_car_with_fuel", summary=summary)
    memory = EventColumnMemory()
    with patch("time.time", return_value=900):
        memory.remember("test", candidates[1], 1)
    with patch("time.time", return_value=1000):
        result = empty_pool_result(picked, DailyEventCarPolicy(min_score=2000), memory, "test")
        assert result.facts["next_fuel_ready_at"] == 2700
        assert empty_pool_result(picked, DailyEventCarPolicy(min_score=4000), memory, "test").reason == "no_eligible_car"
    assert run_task("B", reason="no_car_with_fuel").report["next_fuel_ready_at"] == 2800


def test_condition_rotation_retains_only_confirmed_depletions():
    cooling = {}
    end = Outcome("finished", "empty", "gallery", facts={"exhausted_events": 2})
    for identity, reason, when in (("a", "score_below_threshold", None), ("b", "no_car_with_fuel", 6000),
                                   ("c", "no_car_with_fuel", 3000)):
        facts = dict(reason=reason, next_fuel_ready_at=when)
        condition_pool_result(replace(end, facts=facts), identity, cooling)
    assert condition_pool_result(end, None, cooling).facts["next_fuel_ready_at"] == 3000
    condition_pool_result(replace(end, result="goal"), "c", cooling)
    assert condition_pool_result(end, None, cooling).facts["next_fuel_ready_at"] == 6000
    assert condition_pool_result(end, None, {}).facts["reason"] == "no_eligible_car"


def landing(*labels, seq=1):
    seen = view(1280, 720)
    rows = tuple(word(text, x, 570) for text, x in labels)
    return replace(seen, obs=replace(seen.obs, rows=rows, seq=seq))


@pytest.mark.parametrize("label,target,direction", [
    ("促销海报", "loot", 1), ("金币争夺战", "loot", -1), ("寻车竞赛", "condition", -1),
    ("热带天堂", "loot", -1), ("S级杯", "condition", -1), ("车辆战利品", "D", 1),
    ("条件赛", "hunt", 1), ("车辆战利品", "credits", 1),
])
def test_first_bearing_from_landing(label, target, direction):
    sweep = gallery.GallerySweep(direction=-direction, targets=(target,), cup_search=target == "D")
    sweep.observe(NS(context=NS()), landing((label, 190)))
    assert sweep.direction == direction and sweep.directed


def test_shared_order_beats_default_cup_bearing_and_chooses_nearest():
    context = NS()
    first = gallery.GallerySweep()
    first.observe(NS(context=context), landing(("D级杯", 100), ("车辆战利品", 1000)))
    first.observe(NS(context=context), landing(("车辆战利品", 200), ("条件赛", 900), seq=2))
    first.observe(NS(context=context), landing(("条件赛", 200), ("S级杯", 1240), seq=3))
    for targets, direction in [(("D",), -1), (("S",), 1), (("S", "D"), -1)]:
        sweep = gallery.GallerySweep(direction=-direction, targets=targets, cup_search=True)
        sweep.observe(NS(context=context), landing(("车辆战利品", 540)))
        assert sweep.directed and sweep.direction == direction


def test_stationary_cards_reverse_despite_animation_outside_faces():
    seen = landing(("寻车", 240))
    frame = seen.obs.frame
    for x in (240, 520):
        frame[550:600, x:x+40] = (10, 200, 150)
    after = frame.copy()
    after[532:544] = 245
    host = Mock()
    sweep = gallery.GallerySweep()
    with patch("ma9_agent.daily_event_screen.timed_centers", return_value=[240, 520]), patch.object(
            gallery, "swipe_canvas", return_value=True), patch.object(gallery, "settled_frame", return_value=after), patch.object(
            gallery, "horizontal_shift", return_value=None):
        assert sweep.scroll(host, seen, 480)
        assert (sweep.direction, sweep.edges) == (1, 1)
        sweep.observe(host, landing(("寻车", 240), seq=2))
        assert sweep.direction == 1
        assert not gallery._same_cards(frame, np.roll(after, 80, axis=1))


@pytest.mark.parametrize("states,hub,garage", [
    (daily.CONDITION_EVENT_CHART.states, "condition_event_hub", "daily_event_garage"),
    (daily.CUPS_EVENT_CHART.states, "daily_cups_hub", "daily_event_garage"),
    (daily.HUNT_EVENT_CHART.states, "daily_hunt_hub", "daily_event_garage"),
    (LOOT_STATES, "loot_hub", "loot_garage"),
])
def test_post_input_roi_priorities(states, hub, garage):
    assert "daily_gallery" in states["approach"].probe_pages
    assert states["approach"].next_probes["daily_gallery"][0] == hub
    assert states["hub"].probe_pages[0] == hub and states["hub"].next_probes[hub][0] == garage
    assert "solo_result" in states["settle"].probe_pages
    assert "receipt" in states["settle"].next_probes["rewards"]
    assert states["settle"].next_probes["receipt"][0] == hub
    assert hub in states["reconcile"].probe_pages
