"""Regression coverage for repeated MP garage entry, using the real chart and virtual clock."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from engine_kit import Rig, Screen, VirtualClock
from engine_sim import BUTTONS, SPECS
from ma9_agent.engine import ledger, mp_flow as flow, mp_pages
from ma9_agent.engine.car_picker import CarPicker, trial_swipe_points
from ma9_agent.engine.car_picker.card_reader import _parse_fuel
from ma9_agent.engine.car_picker.scroll_driver import main_card_point
from ma9_agent.engine.car_picker.types import PickerResult, PickerStatus, ScanSummary
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.mp_flow import Choice, Selection
from ma9_agent.engine.mp_picker_breaker import terminal_reason
from ma9_agent.engine.recovery import Fault
from ma9_agent.models import League
from ma9_agent.mp_classic_screen import league_tab_point
from ma9_agent.vehicle_screen import LEAGUE_CENTERS, car_row_tops, detect_cards
from ma9_agent.viewport import capture_canvas


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path / "memo.json"))
    lobby = dict(series=flow.CLASSIC, league="黄金", rating=1200, milestone=1, blue_tokens=1, coins=100)
    game = NS(page="lobby", stuck=False, choices=0)

    def screen():
        return Screen(game.page, lobby if game.page == "lobby" else {}, BUTTONS[game.page])

    def tap(x, y):
        if not game.stuck:
            game.page = "garage" if game.page == "lobby" else "lobby"
        return True

    def choose(league):
        assert league == "黄金" and game.page == "garage"
        game.choices += 1
        game.page = "lobby"
        return game.selection

    rig = Rig(SPECS, screen, tap)
    port = NS(host=None, choose=choose, last_error_facts={})
    game.job = flow.MultiplayerJob(rig.gateway, rig.clock, port, journal=rig.journal)
    game.rig = rig
    try:
        yield game
    finally:
        rig.close()


@pytest.mark.parametrize("source,expected", [
    ("ordered_search_limit", "picker_timeout"),
    ("max_swipes_exceeded", "picker_timeout"),
    ("ordered_anchor_unconfirmed", "league_filter_miss"),
    ("classic_league_recheck", "league_filter_miss"),
    ("car_not_ready", "detail_rejected"),
    ("detail_not_confirmed:timeout", "detail_rejected"),
    ("no_playable_car_found", "bottom_exhausted"),
])
def test_real_chart_stops_second_failed_visit(session, source, expected):
    low = source == "no_playable_car_found"
    session.selection = Selection(Choice.EMPTY if low else Choice.UNSURE, source,
                                  facts={"raw": {"card_counts": {"below_floor": 4}}})
    job = session.job
    out = job.run()
    assert out.fault is Fault.HOST, session.rig.events[-8:]
    assert out.facts["picker_reason"] == expected
    assert out.facts["picker_source"] == source
    assert out.facts["garage_attempts"] == 2 and not out.facts["fuel_exhausted"]
    assert "暂停" in out.result and "车单" in out.result
    assert job.run().fault is Fault.HOST
    assert session.rig.taps == ["开始#选车"] * 2 and session.choices == 2
    assert not session.rig.ledger.in_flight
    assert job.port.last_error_facts["picker_reason"] == expected


def test_lobby_never_transitions(session):
    session.stuck = True
    out = session.job.run()
    assert out.fault is Fault.HOST and out.facts["picker_reason"] == "picker_timeout"
    assert session.rig.taps == ["开始#选车"] * 2 and not session.choices


@pytest.mark.parametrize("source", ["all_empty_fuel", "wait_selected", "no_playable_car_found"])
def test_dry_pool_parks_until_real_cooldown(session, source):
    clock = session.rig.clock
    deadline = clock.wall() + 100
    verdict = dict(kind="confirmed_no_fuel", counts={"confirmed_zero_fuel": 3})
    session.selection = Selection(Choice.EMPTY, source, facts=dict(availability=verdict, next_fuel_ready_at=deadline))
    job = session.job
    first = job.run()
    assert first.result == "empty" and first.facts["fuel_exhausted"]
    assert first.facts["picker_reason"] == "all_empty_fuel" and "回油" in first.facts["message"]
    clock.sleep(30)
    assert job.run().result == "empty" and session.choices == 1
    clock.sleep(71)
    assert job.run().facts["garage_attempts"] == 1 and session.choices == 2


def test_campaign_retry_fresh_round_retains_failure(session):
    session.selection = Selection(Choice.UNSURE, "garage_cards_unreadable")
    job = session.job
    assert job.run().fault is Fault.TRANSIENT
    session.selection = Selection(Choice.UNSURE, "max_swipes_exceeded")
    assert job.run().fault is Fault.HOST
    assert job.run().facts["garage_attempts"] == 2 and session.choices == 2


def test_spend_veto_does_not_retry(session):
    session.selection = Selection(Choice.UNSURE, "detail_blocked:price", fault=Fault.SPENDING)
    assert session.job.run().fault is Fault.SPENDING
    assert session.choices == 1


def test_entry_resets_only_on_verified_start(session):
    garage = session.job.garage
    garage.failures = 1
    race = NS(phase=ledger.PRESSED)
    run = NS(race=race, memo=flow.Round(None, flow.Goal(), garage=garage),
             permit=NS(used=True, entry=race), saw=Mock())
    flow.accepted()(run, NS(facts={"matchmaking": True}, obs=NS(at=1)))
    assert garage.failures == 1
    flow.entered(run)
    run.saw.assert_called_with(ledger.ENTERED, mp_start_sent=True)
    assert garage.failures == 0


def test_lock_only_is_not_confirmed_empty():
    picked = Selection(Choice.EMPTY, "no_playable_car_found", facts=dict(
        raw=dict(attempts=[dict(detail={"blocked_by_star_up_or_unlock": True})]),
        availability=dict(kind="confirmed_no_fuel", counts={"confirmed_zero_fuel": 0})))
    assert terminal_reason(picked) == "detail_rejected"


def test_survey_evidence_survives_adapter():
    card = NS(reason="no_fuel", fuel=0, uncertain=False)
    summary = ScanSummary(3, False, True, True, 0, candidates_seen=(card,))
    picker = CarPicker(Mock(), VirtualClock(), Mock(), Mock(), Mock(), tap_fn=Mock())
    picker._scan = Mock(return_value=PickerResult(PickerStatus.EMPTY, "event_no_available_car", summary=summary))
    result = picker.pick()
    assert result.facts["bottom_exhausted"]
    assert terminal_reason(Selection(Choice.EMPTY, result.reason, facts=result.facts)) == "all_empty_fuel"


@pytest.mark.parametrize("width,height,inset", [
    (1280, 800, 0), (2560, 1600, 0), (3040, 1904, 0), (1576, 720, 73), (2800, 1260, 80),
])
def test_projected_lobby_garage_and_swipes(width, height, inset):
    canvas, layout = capture_canvas(np.full((height, width, 3), 32, np.uint8), safe_inset_left=inset)
    start = layout.point_to_canvas((1100, 650), "right", v_anchor="bottom")
    row = dict(text="选车", confidence=.99, box=[start[0]-30, start[1]-15, 60, 30])
    left = round(layout.x_to_canvas(0, "left"))
    canvas[:48, left:left+58] = 235
    for x, y in ((32, 28), (42, 16), (42, 40)):
        canvas[y:y+4, left+x:left+x+4] = 10
    league = League.PLATINUM
    lobby = NS(on_intro_screen=True, league=league, rating=1200, milestone_score=2, rank_position=1)
    with patch.object(mp_pages, "read_mp_lobby_status", return_value=lobby):
        page = mp_pages.lobby(Observation(1, 0., canvas, (row,)))
    assert page.controls["选车"].point == start
    assert page.controls["返回"].point == (left+40, 30)
    assert layout.canvas_point_to_raw(start)[1] == pytest.approx(height-70*height/layout.canvas_height, abs=1)
    if not inset:
        x = LEAGUE_CENTERS[int(league)]
        canvas[130:135, x-18:x+18] = (99, 0, 255)
        assert mp_pages.selected_league(canvas) == league
        assert league_tab_point(canvas, league) == (x, 106)
    else:
        assert layout.safe_inset_left == inset and league_tab_point(canvas, league)[0] > left
    x = round(layout.x_to_canvas(180, "center"))
    tops = (209, 446) if layout.is_ultrawide else car_row_tops(layout)
    for y in tops:
        canvas[y:y+227, x:x+454] = 200
    cards = detect_cards(canvas)
    assert len(cards) == 2
    card = NS(box=cards[0], point=(x+154, tops[0]+138))
    assert main_card_point(canvas, card) == card.point
    for direction in ("next", "prev"):
        a, b, duration = trial_swipe_points(canvas, direction)
        assert left < min(a[0], b[0]) < max(a[0], b[0]) < layout.safe_content_bounds()[1]
        assert tops[0]+227 < a[1] == b[1] < tops[1] and duration > 0
        assert (a[0] > b[0]) == (direction == "next")


@pytest.mark.parametrize("fuel", ["0/7", "1/7", "14/15", "16/15", "65536/7"])
def test_fuel_pill_zero_vs_positive(fuel):
    current, capacity = _parse_fuel(fuel)
    assert (current >= 1) == (fuel != "0/7") and capacity > 0


def test_missing_shield_hint_survives_obstructed_picker(session):
    frame = np.full((800, 1280, 3), 30, np.uint8)
    row = dict(text="车辆选择", confidence=.99, box=[100, 80, 90, 20])
    with patch("ma9_agent.vehicle_screen.classic_shield_strip", return_value=True):
        page = mp_pages.garage(Observation(1, 0., frame, (row,)))
    assert page.facts["picker_hint"] == "league_filter_miss"
    memo = flow.Round(session.job.port, flow.Goal(), lobby={"league": "黄金"})
    run = NS(memo=memo, inputs=1, permit=None, launched=False, log=session.rig.journal, clock=session.rig.clock)
    assert flow.at_lobby(run, NS(page="garage", facts=page.facts)) == flow.Go("choose")
    with patch.object(flow, "pick_car", return_value=Selection(Choice.UNSURE, "position_obstructed")):
        assert flow.choose(run) == flow.Go("approach")
    assert memo.garage.last["picker_reason"] == "league_filter_miss"


def test_ready_then_detail_relocation_is_still_same_round(session):
    job = session.job
    memo = flow.Round(job.port, flow.Goal(), lobby={"league": "黄金"}, garage=job.garage)
    run = NS(memo=memo, inputs=0, permit=None, launched=False, log=session.rig.journal,
             clock=session.rig.clock, purse=Mock())
    lobby = NS(page="lobby", facts=dict(league="黄金", series=flow.CLASSIC))
    with patch.object(flow, "pick_car", return_value=Selection(Choice.READY)):
        assert flow.choose(run) == flow.Go("launch")
        assert flow.at_lobby(run, lobby).control == "选车"
        assert flow.choose(run) == flow.Go("launch")
        assert flow.at_lobby(run, lobby).fault is Fault.HOST
    assert job.garage.last["picker_reason"] == "detail_rejected"


def test_confirmed_empty_after_first_timeout_takes_priority(session):
    job = session.job
    session.selection = Selection(Choice.UNSURE, "garage_cards_unreadable")
    assert job.run().kind == "failed"
    session.selection = Selection(Choice.EMPTY, "wait_selected")
    assert job.run().result == "empty"
    assert job.run().result == "empty" and session.choices == 2


def test_uncertain_sweep_does_not_prove_dry():
    card = NS(reason="no_fuel", fuel=0, uncertain=False)
    summary = ScanSummary(2, False, True, True, 1, candidates_seen=(card,))
    survey = PickerResult(PickerStatus.UNSURE, "uncertain_cards_seen", summary=summary).with_survey({})
    assert survey.facts["bottom_exhausted"] and not survey.facts.get("all_empty_fuel")
