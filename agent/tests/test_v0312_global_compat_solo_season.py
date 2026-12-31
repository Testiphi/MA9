"""Wave-1B solo/season contracts on a normalized Magic7 Pro canvas."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import numpy as np
import pytest

from test_v0312_solo_declarative_credits_and_hunt import IMAGES, wide_gallery, word, rig_for, Screen
from ma9_agent import daily_event_screen as screen, daily_events, season_special as season
from ma9_agent.engine import daily_event_flow as flow, daily_event_flow_helpers as helpers
from ma9_agent.engine import daily_event_host_helpers as host, daily_event_pages as pages
from ma9_agent.engine import gallery_semantics as gallery, hunt_rank_detail, hunt_picker
from ma9_agent.engine.car_picker import CarCandidate, PickerResult, PickerStatus, PolicyAction, ScanSummary
from ma9_agent.engine.condition_rotation import ConditionRotation
from ma9_agent.engine.cups_rotation import CupsRotation
from ma9_agent.engine.daily_credits_pages import passive_gallery
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.evidence import PageRead, Sighting, Control
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.viewport import ViewportLayout, capture_canvas


def carousel(title, ranked=False):
    base = wide_gallery()
    sub = (word("寻车竞赛", 310, 311, 150, 28),) if ranked else ()
    return replace(base, rows=(word(title, 355, 228, 260, 43), word("每日赛事", 200, 100, 125, 31),
                               word("3小时36分", 384, 484, 108, 24), word("2小时16分", 175, 484, 108, 24),
                               *sub, *base.rows[-2:]))


@pytest.mark.parametrize("title,opts", [
    ("D级杯", dict(cup_grade="D")), ("周年挑战赛", dict(keyword="周年")),
    ("寻车赛事:Roma", dict(hunt_any=True)), ("史诗寻车:Roma", dict(car_name="Roma")),
    ("巅峰赛事:Roma", dict(ranking=True)),
])
def test_badgeless_target_is_bound_to_one_lit_footer(title, opts):
    obs = carousel(title, opts.get("ranking"))
    read = lambda o: pages.match_gallery_daily_entry(o, **opts)
    assert passive_gallery(obs, IMAGES).explained == (obs.rows[-1],)
    ctrl = read(obs)
    assert ctrl and ctrl.point == (638, 657)
    assert ctrl.same(read(replace(obs, seq=2)))
    assert not read(replace(obs, rows=obs.rows[1:]))
    assert not read(replace(obs, rows=obs.rows + (word("购买", 1320, 311),)))
    assert not read(replace(obs, ocr_reused=True))
    assert not read(replace(obs, rows=obs.rows[:-2] + (word("进入", 1260, 657), obs.rows[-1])))
    obs.frame[:] = 35
    assert not read(obs)


def test_gallery_recheck_requires_new_sequence_and_identical_heading():
    obs = carousel("D级杯")
    port = NS(host=Mock(), hunt_session=None, _match_gallery_entry=lambda o:
              pages.match_gallery_daily_entry(o, cup_grade="cups"))
    button = port._match_gallery_entry(obs)
    for target in (obs, replace(carousel("A级杯"), seq=2)):
        port.host.gateway.look.return_value = Sighting(target, "daily_gallery", passive_gallery(target, IMAGES))
        assert not DailyEventHost._tap_confirmed_gallery_entry(port, button, obs.seq)
    port.host.tap.assert_not_called()


def session(kind, cost):
    port = NS(ticket_refiller=None, options={})
    memo = kind(port, hub_seen=True, ticket_cost=cost, tickets_before=3, event_identity="D")
    return NS(memo=memo, launched=False, race=None, permit=None, purse=Mock(), inputs=0,
              streak=2, last_input_at=.5, carry_sighting=Mock())


def seen(page, facts, controls=()):
    obs = replace(wide_gallery(), rows=(word("Roma", 330, 119, 80, 25),))
    return Sighting(obs, page, PageRead(facts=facts, controls={key: Control(key, (620, 656)) for key in controls}))


@pytest.mark.parametrize("kind,cost", [(flow.CupsRound, 1), (flow.ConditionRound, 1),
                                       (flow.ConditionRound, 2), (flow.HuntRound, 2)])
def test_shared_ticket_shortage_precedes_fuel_bounce(kind, cost):
    run = session(kind, cost)
    now = seen("detail", dict(price=cost, tickets=cost-1, fuel=0))
    for check in (flow._check_car, flow._start_event):
        assert check(run, now).facts["reason"] == "tickets_exhausted"
    if kind is flow.HuntRound:
        assert hunt_rank_detail._resources(run, now).facts["reason"] == "tickets_exhausted"
    assert not run.memo.rejected
    for left in (None, -1, False, cost):
        assert not helpers.ticket_shortage(run, seen("detail", dict(price=cost, tickets=left)), "price")
    assert not helpers.ticket_shortage(run, replace(now, obs=replace(now.obs, reused_from=1)), "price")
    run.memo.port.ticket_refiller = object()
    assert not helpers.ticket_shortage(run, now, "price")


def test_global_shortage_does_not_retire_a_car_or_event():
    cup = session(flow.CupsRound, 1)
    goals = [NS(car="Roma", pending=True)]
    out = flow.at_cups_hub(cup, seen("daily_cups_hub", dict(grade="D", ticket_cost=1, tickets=0, goals=goals)))
    assert out.facts["reason"] == "tickets_exhausted"
    no_goals = seen("daily_cups_hub", dict(grade="D", ticket_cost=1, tickets=0))
    assert flow.at_cups_hub(cup, no_goals).facts["reason"] == "tickets_exhausted"
    cond = session(flow.ConditionRound, 2)
    out = flow.at_condition_hub(cond, seen("condition_event_hub", dict(title="X", ticket_cost=2, tickets=1)))
    assert out.facts["reason"] == "tickets_exhausted"
    result = NS(kind="finished", result="empty", facts=out.facts)
    assert not CupsRotation.record(NS(), cup.memo, result)
    assert not ConditionRotation.record(NS(rules=Mock()), cond.memo, result)
    assert not host.HuntRotation.advance(NS(), cup.memo, result, Mock())


@pytest.mark.parametrize("job", [flow.CupsEventJob, flow.ConditionEventJob])
def test_ticket_dialog_closes_only_x(job):
    state = NS(page="purchase")
    def tap(*_):
        state.page = "detail"
        return True
    rig = rig_for(lambda: Screen(state.page, dict(reason="event_tickets_empty"), ("X", "购买")), tap)
    try:
        out = job(rig.gateway, rig.clock, NS(ticket_refiller=None), journal=rig.journal).run()
        assert out.kind == "finished" and out.facts["reason"] == "tickets_exhausted"
        assert rig.taps == ["X"] and not rig.ledger.entries
    finally:
        rig.close()


def test_picker_modal_requires_second_fresh_close():
    run = session(flow.CupsRound, 1)
    gate = Mock()
    run.memo.port.host = NS(gateway=gate)
    modal = seen("purchase", dict(reason="event_tickets_empty"), ("X", "购买"))
    gate.tracker.last = modal
    choice = PickerResult(PickerStatus.UNSURE)
    gate.look.return_value = modal
    assert not helpers.picker_shortage(run, choice)
    gate.press.assert_not_called()
    gate.look.return_value = replace(modal, obs=replace(modal.obs, seq=2))
    gate.press.return_value = NS(verdict=Verdict.SENT)
    assert helpers.picker_shortage(run, choice).facts["reason"] == "tickets_exhausted"
    gate.press.assert_called_once_with("X", Effect.DISMISS)


@pytest.mark.parametrize("played", [0, 3])
def test_only_settled_rounds_hand_off(played):
    summary = NS(report=NS(status="finished", reason=""), terminal="empty", race_in_flight=False,
                 starts_sent=played, booked_rounds=played, status_code="empty", facts=dict(reason="tickets_exhausted"))
    payload = dict(rounds_settled=played, unknown_coin_rounds=0)
    result = lambda: host._event_result(summary, payload.copy(), "daily_events", "杯赛", True, "D", 0, lambda *a: a)
    out = result()
    assert out[2] == ("completed" if played else "skipped")
    assert out[4] == "tickets_exhausted" and not out[-1]["fuel_exhausted"]
    summary.starts_sent += 1
    assert result()[2] == "safety_stopped"


def test_slot_preference_requires_real_origin_and_hunt_eligibility():
    def card(i):
        return CarCandidate(str(i), "Car"+str(i), 1500, 1800, 7, 7, 3, 5, (200, 310),
                            (80, 210, 430, 215), True, False, slot=i)
    plan = NS(stop=False, priority_cars=("Car1", "Car2"), allow_any_fallback=True,
              excluded_keys=frozenset(), accepts=lambda title, _: title != "Car3")
    policy = replace(hunt_picker.hunt_policy(plan, ()), slot_order=(3, 2, 1))
    summary = ScanSummary(0, False, True, True, 0)
    cards = [card(i) for i in range(1, 4)]
    assert policy.decide(cards, summary)[0] == PolicyAction.UNSURE
    assert policy.decide(cards, replace(summary, at_left_edge=True))[1] == cards[1]
    assert policy.decide(cards[1:], summary)[1] == cards[1]
    assert policy.decide([replace(cards[1], slot=None)], summary)[0] == PolicyAction.UNSURE
    assert policy.decide([replace(cards[0], slot=2)], summary)[0] == PolicyAction.UNSURE


def test_direct_cup_requires_sent_entry_unique_class_and_unchanged_detail():
    run = session(flow.CupsRound, 1)
    memo = run.memo
    memo.port._vehicles = (dict(title="Roma", id="r", **{"class": "D"}),)
    goals = [NS(car="Roma", pending=True)]
    hub = seen("daily_cups_hub", dict(grade="D", ticket_cost=1, tickets=3, goals=goals), ("选车",))
    action = flow.at_cups_hub(run, hub)
    details = dict(price=1, tickets=3, score=1500, fuel=15, tank=15, touchdrive=True, playable=True)
    now = seen("detail", details, ("票券发车",))
    assert helpers.direct_bound_car(run, now).effect == Effect.BACK
    action.on_dispatch(hub.facts, True)
    for change in (dict(price=2), dict(fuel=0), dict(touchdrive=False)):
        assert helpers.direct_bound_car(run, seen("detail", {**details, **change}, ("票券发车",))).effect == Effect.BACK
    memo.pending_cars = ("Roma", "Lancer")
    assert helpers.direct_bound_car(run, now).effect == Effect.BACK
    memo.pending_cars = ("Roma",)
    assert helpers.direct_bound_car(run, now) == flow.Go("launch")
    assert flow._check_car(run, now) == flow.Go("start")
    assert flow._start_event(run, now).effect == Effect.START_RACE
    assert isinstance(flow._start_event(run, replace(now, obs=replace(now.obs, rows=()))), flow.Wait)


@pytest.mark.parametrize("n", range(7, 16))
def test_pass_tanks_and_known_overflow(n):
    monitor = daily_events.HuntResources()
    monitor.verify_detail(daily_events.Ready("Roma", 2000, n, n, 4))
    monitor.verify_detail(daily_events.Ready("Roma", 2000, 65536, n, 4))
    for value in (None, False, 0, n+1):
        assert not screen.positive_fuel(value, n)


def test_unlimited_trial_never_fabricates_a_tank(monkeypatch):
    from ma9_agent.mp_classic_screen import MPDetailStatus
    det = MPDetailStatus(True, "开始", False, None, None, None, True, False)
    monkeypatch.setattr(season, "detail_ticket_cost", lambda *_: 1)
    monkeypatch.setattr(screen, "verified_start_rows", lambda *_: [])
    monkeypatch.setattr(season, "read_mp_detail_status", lambda *a, **k: det)
    monkeypatch.setattr(season, "unlimited_free_trial_fuel", lambda *_: True)
    frame = wide_gallery().frame
    _, trial, unlimited = season.season_start_status(frame, [], IMAGES)
    assert unlimited and trial.playable and trial.fuel_cur is trial.fuel_max is None
    det = replace(det, fuel_cur=0, fuel_max=15)
    assert not season.season_start_status(frame, [], IMAGES)[2]


def test_measured_rows_follow_wide_cards_and_reject_unbounded_bars():
    frame, _ = capture_canvas(np.full((720, 1576, 3), 30, np.uint8), safe_inset_left=79)
    rows = []
    for top in (220, 458):
        frame[top:top+218, 115:551] = 165
        y = top + round((194 if top < 360 else 200)*218/227)
        frame[y:y+19, 130:183] = (40, 240, 175)
        rows.append(word("Roma", 477, y-35, 65, 20))
    assert [c.title for c in screen.fueled_cards(frame, rows)] == ["Roma", "Roma"]
    frame[:] = 30
    frame[390:408, 130:183] = (40, 240, 175)
    assert not screen.fueled_cards(frame, rows)


def test_wide_ticket_template_extends_through_y166():
    frame = wide_gallery().frame
    layout = screen.layout_of_frame(frame)
    directory = IMAGES/"daily_events"
    icon = gallery._template(directory, "tickets")
    h, w = icon.shape[:2]
    x = layout.point_to_canvas((1070, 110), "right", "top")[0]
    frame[166-h:166, x:x+w] = icon
    assert gallery.ticket_icon_roi(layout)[-1] == 166
    crop, center = screen.season_meter_crop(frame, [], directory)
    assert crop.shape[0] == 166-77 and abs(center - (166-h/2-77)) < 2
    assert not screen.season_meter_crop(frame, [word("4/10", x+100, 155, 80, 25)], directory)
    assert screen.tickets(frame, [word("3/10", x+100, 166-h//2, 82, 25)], directory) == 3
    layout = ViewportLayout(1576, 720, 1576, 720, 75, 1576, 79, 0)
    assert layout.safe_inset_left == 4
    from ma9_agent.n74 import stage_gate_visible
    assert not stage_gate_visible(layout, 78)
    assert stage_gate_visible(layout, 79)


def test_cup_chart_preview_takes_direct_detail_without_back_or_second_open(monkeypatch):
    from engine_kit import Rig, car, spec
    from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY

    vehicle = {"id": "r", "class": "D", "title": "Roma"}
    port = NS(options={}, _vehicles=(vehicle,), ticket_refiller=None)
    monkeypatch.setattr(helpers, "detail_vehicle", lambda obs, catalog: catalog[0])
    state = NS(page="daily_cups_hub")
    pages = DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages
    specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()]

    def current():
        if state.page == "daily_cups_hub":
            return Screen(state.page, dict(blue_tokens=200, coins=500, grade="D", tickets=3,
                                          ticket_cost=1, goals=(screen.Goal("Roma", 0, 1, 155),)),
                          ("比赛#选车", "返回"))
        return car((200, 500), price=1, tickets=3, buttons=("开始#票券发车", "返回"))

    def tap(*_):
        state.page = "detail"
        return True

    rig = Rig(specs, current, tap)
    try:
        out = flow.CupsEventJob(rig.gateway, rig.clock, port, target_grade="D", preview=True, journal=rig.journal).run()
        assert out.result == "preview", (out, rig.events[-6:])
        assert rig.taps == ["比赛#选车"] and not rig.ledger.entries
    finally:
        rig.close()


def test_meter_only_badgeless_carousel_and_conflicting_button():
    obs = carousel("D级杯")
    obs.frame[:60, :] = 120
    obs = replace(obs, rows=(*obs.rows[:2], word("3/10", 1430, 130, 70, 25), *obs.rows[-2:]))
    assert pages.match_gallery_daily_entry(obs, cup_grade="D")
    obs.frame[633:682, 920:1117] = (28, 245, 195)
    assert not pages.match_gallery_daily_entry(obs, cup_grade="D")


def test_shield_crop_tracks_tall_canvas(monkeypatch):
    from ma9_agent.engine import loot_pages
    from ma9_agent.engine.car_picker import trial_vision

    monkeypatch.setattr(trial_vision, "read_trial_top_tabs", lambda frame: NS(present=False))
    frame, _ = capture_canvas(np.full((960, 1280, 3), 25, np.uint8))
    frame[137:153, :, 2] = 240
    assert loot_pages._has_trial_shields(frame)
    frame[:] = 25
    assert not loot_pages._has_trial_shields(frame)
