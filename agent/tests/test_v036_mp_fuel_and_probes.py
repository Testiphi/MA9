"""Offline multiplayer fuel deferral, navigation controls and first-frame probes."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.engine import mp_pages, trial_selection
from ma9_agent.engine.bridge import BridgeSummary
from ma9_agent.engine.campaign import Report
from ma9_agent.engine.car_picker import CarCandidate, EventColumnMemory, PickerStatus
from ma9_agent.engine.classic_selection import fuel_ready_at
from ma9_agent.engine.cycle_bridge import format_android_mp_result
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.fast_roi_probe import probe_plan_for
from ma9_agent.engine.host import ClassicHost, SeriesHost
from ma9_agent.engine.mp_flow import Choice, MULTIPLAYER
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.mp_event_pool import Event
from test_engine_pages import ROOT, shot


NOW = 1_800_000_000


def report(event, facts, done, term="empty", *, limit=4, port_error=None, live=True):
    summary = BridgeSummary(True, "completed", term, done, 0, done, Report("finished", "", {}),
                            facts=facts, settled_facts=({},) * done)
    return format_android_mp_result(
        None, event, event, live=live, started=0, summary=summary, port_error=port_error or {},
        cycle=None, pilot=None, evidence_fn=None, result_cls=AndroidTaskResult, max_rounds=limit,
    ).report


def classic(locked):
    host = Mock(root=ROOT)
    with patch.object(ClassicHost, "__post_init__"):
        port = ClassicHost(host, {})
    port._strategy, port._ranks = {}, []
    attempts = [dict(card={"grade": grade}, detail=dict(fuel_cur=0, blocked_by_star_up_or_unlock=locked))
                for grade in ("S", "B")]
    found = dict(status="no_playable_car_found", attempts=attempts,
                 card_counts=dict(complete=2, fuel_known=2, no_oil=0))
    with patch("ma9_agent.mp_car_selection.select_mp_car_smart", return_value=found):
        return port, port.choose("黄金")


def trial(locked):
    host = Mock(root=ROOT, data_root=None)
    with patch.object(SeriesHost, "__post_init__"):
        port = SeriesHost(host, {}, event=Event.TRIAL)
    memory = host._trial_memory = EventColumnMemory()
    key = "series.trial:小白:True"
    memory.catalog = {vid: {"class": vid} for vid in "ASD"}
    cards = []
    for vid in "ASD":
        card = CarCandidate(vid, vid, 3900, 4000, 0, 3, None, None, (250, 300), (10, 50, 240, 250),
                            False, False, "locked_or_upgrade" if locked else "no_fuel",
                            tier="大师" if vid == "D" else "小白")
        memory.remember(key, card, 0)
        cards.append(card)
    next(r for r in memory.events[key] if r["vehicle_id"] == "A")["updated_at"] = NOW - 120
    scan = NS(swept_to_end=True, swipes=0)
    result = NS(status=PickerStatus.EMPTY, summary=scan, reason="event_no_available_car", facts={})
    with (patch.object(trial_selection, "_open_trial_garage", return_value=None),
          patch.object(trial_selection, "_trial_memory", return_value=memory),
          patch.object(trial_selection, "CarPicker") as picker):
        def scan_cards():
            picker.call_args.kwargs["on_page"](cards)
            return result
        picker.return_value.pick.side_effect = scan_cards
        return port, port.choose("小白")


def weekend(locked):
    host = Mock(root=ROOT, data_root=None)
    host.stopping.return_value = False
    with patch.object(SeriesHost, "__post_init__"):
        port = SeriesHost(host, {}, event=Event.WEEKEND)

    def survey(session, row):
        row["event_candidates"] = 0
        row["event_pages"] = [[dict(vehicle_id=g, grade=g, fuel=(0, 4),
                                    reason="locked_or_upgrade" if locked or g == "D" else "no_fuel_indicator")
                               for g in "SCD"]]
        raise Halt("event_no_available_car")

    with patch.object(port, "_prepare", side_effect=survey):
        return port, port.choose("小白")


@pytest.mark.parametrize("factory,delay", [(classic, 1800), (trial, 3480), (weekend, 900)])
@pytest.mark.parametrize("done", [0, 2])
def test_fuel_contract(factory, delay, done):
    with patch("time.time", return_value=NOW):
        port, picked = factory(False)
        assert picked.choice is Choice.EMPTY
        assert port.next_fuel_ready_at == NOW + delay
        result = report(factory.__name__, picked.facts if not done else {}, done, port_error=port.last_error_facts)
        assert result["completed_runs"] == result["rounds_settled"] == done
        assert result["fuel_exhausted"] is True
        assert type(result["next_fuel_ready_at"]) is int
        assert result["next_fuel_ready_at"] == NOW + delay


@pytest.mark.parametrize("factory", [classic, trial, weekend])
def test_only_locked(factory):
    port, picked = factory(True)
    assert picked.choice is Choice.EMPTY
    assert port.next_fuel_ready_at is None
    result = report(factory.__name__, picked.facts, 0)
    assert result["fuel_exhausted"] is False
    assert "next_fuel_ready_at" not in result


@pytest.mark.parametrize("term,done", [("closed", 0), ("guarded", 2), ("rating_guard", 1),
                                      ("goal", 0), ("round_limit", 4), ("empty", 4)])
def test_non_fuel_stop_ignores_stale_deadline(term, done):
    stale = dict(availability={"kind": "confirmed_no_fuel"}, next_fuel_ready_at=NOW + 600)
    result = report("weekend", {}, done, term, port_error=stale)
    assert result["completed_runs"] == done
    assert result["fuel_exhausted"] is False
    assert "next_fuel_ready_at" not in result


def test_unknown_grade_only_defers_confirmed_dry_live_run():
    with patch("time.time", return_value=NOW):
        assert fuel_ready_at([("D", None)]) == NOW + 300
        assert fuel_ready_at([("S", None)]) == NOW + 7200
        facts = dict(phase="event_no_available_car", availability={"kind": "confirmed_no_fuel"})
        assert report("trial", facts, 0)["next_fuel_ready_at"] == NOW + 300
        assert not report("trial", facts, 0, live=False)["fuel_exhausted"]
        facts["availability"] = {"reason": "no_usable_car_seen", "wait_eligible": True}
        assert not report("trial", facts, 0)["fuel_exhausted"]


def test_classic_last_unit_uses_booked_car_grade_only_in_same_league():
    with patch.object(ClassicHost, "__post_init__"):
        port = ClassicHost(Mock(root=ROOT), {})
    port._strategy, port._ranks = {}, []
    raw = dict(card=dict(vehicle_title="Ferrari J50"), league="黄金")
    with patch("time.time", return_value=NOW - 60):
        port.advance_fuel(dict(selection=dict(raw=raw), lobby=dict(league="黄金"), detail=dict(fuel=1, tank=5)))
    found = dict(status="no_playable_car_found", card_counts=dict(complete=1, fuel_known=1, no_oil=1))
    with (patch("ma9_agent.mp_car_selection.select_mp_car_smart", return_value=found),
          patch("time.time", return_value=NOW)):
        assert port.choose("黄金").facts["next_fuel_ready_at"] == NOW + 1740
        assert port.choose("白银").facts["next_fuel_ready_at"] == NOW + 300
        found["card_counts"]["no_oil"] = 0
        assert port.choose("黄金").choice is Choice.EMPTY
        assert port.next_fuel_ready_at is None


def test_trial_retry_needs_a_dry_car():
    facts = dict(reason="event_no_available_car", picker_counts={"locked_count": 3})
    assert not report("trial", facts, 1)["fuel_exhausted"]
    assert report("trial", dict(facts, retry_dry=True), 1)["fuel_exhausted"]
    assert not report("trial", dict(facts, retry_dry=True, rating_guard=True), 1)["fuel_exhausted"]


@pytest.mark.parametrize("reader,name", [(mp_pages.lobby, "经典系列赛_首页_白金"),
                                         (mp_pages.detail, "车辆详情_Ferrari J50_可开始_TouchDrive开")])
def test_home_requires_visible_icon(reader, name):
    frame, rows = shot(name)
    controls = reader(Observation(1, 0., frame, rows), root=ROOT).controls
    assert {"主页", "返回"} <= controls.keys()
    hidden = frame.copy()
    hidden[:65, -75:] = 0
    fallback = reader(Observation(2, 0., hidden, rows), root=ROOT).controls
    assert "主页" not in fallback
    assert fallback["返回"] == controls["返回"]


def test_first_frame_probes_fit_the_roi_budget():
    approach, lobby = (MULTIPLAYER.states[k] for k in ("approach", "lobby"))
    frame, _ = shot("经典系列赛_首页_白金")
    for pages, expected in ((approach.probe_pages, ("hub",)), (approach.next_probes["hub"], ("lobby", "series")),
                            (lobby.probe_pages, ("lobby", "series"))):
        assert probe_plan_for(pages, frame, DEFAULT_ROI_PROVIDER)[0] == expected
    assert "garage" in lobby.next_probes["lobby"]
