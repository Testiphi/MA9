"""Cross-mode regressions for phone garages, wallets and trial landings."""
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from ma9_agent import gauntlet_mobile_garage as mobile, mp_classic_screen as classic, mp_event_selection
from ma9_agent.engine import mp_pages, trial_selection as trial
from ma9_agent.engine.car_picker import CarPicker, DailyEventCarPolicy, TrialCarPolicy
from ma9_agent.engine.car_picker.column_memory import _usable_count
from ma9_agent.engine.car_picker.scroll_driver import settled_first_page
from ma9_agent.engine.car_picker.slot_ranges import SlotIndexTracker
from ma9_agent.engine.car_picker.types import CarCandidate, PickerStatus
from ma9_agent.engine.evidence import Car, Control, Observation, PageRead, PageSpec, Sighting
from ma9_agent.engine.overlay_pages import _ticket_prompt
from ma9_agent.engine.recovery import Fault
from ma9_agent.gauntlet_lineup_viewport import LineupViewport
from ma9_agent.viewport import ViewportLayout, bind_capture, layout_of_frame
from test_event_ticket_panel import panel
from test_v0312_mp_widescreen_and_garage_scan import icon, image, word


def grid(names):
    for i, name in enumerate(names):
        x, y = 96 + 476*(i//2), 195 + 237*(i%2)
        yield CarCandidate(name, name, 1800, 1900, 4, 7, 3, 3, (x+144, y+125),
                           (x, y, 454, 227), True, False, slot=i+1, tier="小白", regulated=True)


def sight(seq, page="garage", rows=(), **facts):
    controls = {"发车": Control("开始", (1110, 650))} if page == "detail" else {}
    return Sighting(Observation(seq, 0, image(), rows), page,
                    PageRead((), facts, controls), PageSpec(page, None))


def picker():
    driver = Mock(garage_pages={"garage"}, last_settled=None)
    return CarPicker(Mock(), Mock(), Mock(), driver, DailyEventCarPolicy(), tap_fn=Mock())


def test_slots_require_continuous_overlap():
    tracker = SlotIndexTracker()

    def slots(names, left=False):
        return [c.slot for c in tracker.assign(list(grid(names)), at_left=left)]

    assert slots("ABCD") == [None]*4
    assert slots("ABCD", True) == [1, 2, 3, 4]
    assert slots("CDEF") == [3, 4, 5, 6]
    assert slots("EFGH") == [5, 6, 7, 8]
    assert slots("IJKL") == [None]*4
    assert slots("EFGH") == [None]*4
    assert slots("ABCD", True) == [1, 2, 3, 4]
    assert slots("CBEF") == [None]*4


def test_stationary_middle_is_not_origin():
    pick = picker()
    pick.policy = DailyEventCarPolicy(slot_order=(1, 2))
    pick.scroller.ensure_origin.return_value = sight(1), True
    pick.scroller.at_origin.return_value = False
    pick.reader.read_visible.return_value = tuple(grid("ABCD"))
    assert pick._begin(None, None).reason == "slot_origin_unconfirmed"
    pick.tap_fn.assert_not_called()


@pytest.mark.parametrize("probe", [True, False])
def test_blank_entrance_resamples_before_probe(probe):
    pick = picker()
    driver, cards = pick.scroller, tuple(grid("AB"))
    driver.wait_settled_garage.side_effect = [sight(2), sight(3)]
    driver.at_origin.return_value = False
    pick._visible = Mock(side_effect=[(), cards] if probe else [cards])
    fresh, found, anchored, count = settled_first_page(pick, sight(1), (), True, False)
    assert (fresh.obs.seq, found, anchored, count) == (2+probe, cards, False, int(probe))
    assert driver.step.call_count == int(probe)


@pytest.mark.parametrize("second", [sight(1), sight(2, price=1), sight(2, "purchase")])
def test_blank_entrance_veto(second):
    pick = picker()
    pick.scroller.wait_settled_garage.return_value = second
    assert settled_first_page(pick, sight(1), (), True, False).status == PickerStatus.UNSURE
    pick.scroller.step.assert_not_called()


@pytest.mark.parametrize("mode", ["ticket", "reused", "store"])
def test_prompt_during_card_landing(mode):
    frame, rows, _ = panel(1576, 720, 79)
    obs = Observation(1, 0, frame, tuple(rows))
    read = _ticket_prompt(obs) if mode != "store" else PageRead()
    if mode == "reused":
        obs = replace(obs, ocr_reused=True)
    seen = Sighting(obs, "purchase", read, PageSpec("purchase", None, hazard=True))
    pick = picker()
    pick.gateway.look.return_value = seen
    result = pick._confirm_detail_landing(next(grid("A")), None)
    assert result.status == PickerStatus.UNSURE
    assert (result.reason == "tickets_exhausted") == (mode == "ticket")
    if mode != "ticket":
        assert result.fault == Fault.SPENDING
    pick.tap_fn.assert_not_called()


@pytest.mark.parametrize("current,tank", [(65536, 7), (15, 15), (18, 20)])
def test_raw_fuel(current, tank):
    frame = image()
    x, y, w, h = classic._fuel_box(layout_of_frame(frame))
    text = f"{current}/{tank}"
    status = classic.read_mp_detail_status(frame, [word(text, x+w//2, y+h//2)])
    assert (status.fuel_cur, status.fuel_max) == (current, tank)
    assert mp_event_selection._fuel(text) == (current, tank)
    assert _usable_count(current, tank) == (1 if current > tank else current)


@pytest.mark.parametrize("current,tank", [(65536, 7), (15, 15)])
def test_pass_fuel_normalizes_only_with_identity_and_positive_evidence(current, tank):
    card = replace(next(grid("A")), fuel=current, capacity=tank)
    policy = TrialCarPolicy("小白")
    assert policy.detail_facts(card, Car(None, 1800, None, 1))
    assert policy.detail_facts(card, Car(None, 1800, 7, 2))
    assert not policy.detail_facts(card, Car(None, 1800, 7, 0))
    assert not policy.detail_facts(card, Car(None, 1799, 7, 1))
    assert not policy.matches_recheck(card, replace(card, vehicle_id="B"))


def test_lobby_wallet_no_partial_or_conflicting_pairs():
    frame = image()
    icon(frame, "stretch")
    icon(frame, "right")
    rows = (word("世界系列赛", 220, 146), word("奖励", 610, 655), word("123+", 905))
    for extra, expected in [
        ((word("45,678", 1189),), (123, 45678)),
        ((word("45,678", 1250),), (None, None)),
        ((word("45,678", 1250), word("333+", 1030), word("7,000", 1120)), (None, None))
    ]:
        facts = mp_pages.lobby(Observation(1, 0, frame, rows+extra)).facts
        assert (facts["blue_tokens"], facts["coins"]) == expected


@pytest.mark.parametrize("fuel,tickets,full", [(None, 3, True), (1, None, True), (1, 3, False)])
def test_ticket_detail_cutout(monkeypatch, fuel, tickets, full):
    obs = Observation(1, 0, image(), (word("TOUCHDRIVE", 760, 630),))
    status = NS(touchdrive_on=True, fuel_cur=fuel, fuel_max=7, blocked_reason=None,
                play_button_lit=False, play_button_text=None, playable=False)
    monkeypatch.setattr(mp_pages, "_detail_button", lambda *a: (None, 1, obs.rows, False, False, None))
    monkeypatch.setattr(mp_pages, "read_mp_detail_status", lambda *a, **kw: status)
    monkeypatch.setattr(mp_pages, "_tickets", lambda *a: tickets)
    monkeypatch.setattr(mp_pages, "_score", lambda *a: None)
    assert mp_pages.detail(obs, read_line=Mock()).prefer_full_ocr is full


@pytest.mark.parametrize("change", [{}, {"vehicle_title": "Other"}, {"fuel": 0}, {"league": "职业"},
                                    {"price": 1}, {"start_lit": False}])
def test_bound_trial_direct_landing(change):
    host = Mock()
    lobby = sight(1, "series", series=trial.Event.TRIAL.value, league="小白", vehicle_title="Ferrari F40")
    facts = dict(vehicle_title="Ferrari F40", score=1800, fuel=1, tank=7, touchdrive=True,
                 playable=True, start_lit=True)
    host.gateway.look.side_effect = [lobby, sight(2, "detail", **facts), sight(3, "detail", **(facts | change))]
    result = trial._open_trial_garage(host, "小白")
    assert result.choice == (trial.Choice.UNSURE if change else trial.Choice.READY)
    host.tap.assert_called_once()


def test_residual_inset_and_two_rows(monkeypatch):
    frame = image()
    layout = ViewportLayout(1576, 720, 1576, 720, 75, 1576, 79, 0)
    bind_capture(frame, layout=layout)
    assert layout.safe_inset_left == 4
    view = LineupViewport(NS(tasker=Mock()))
    view.bind(frame)
    assert view.bounds[0] == 79
    rows = [word("15/15", 150, 200)]
    assert next(mobile.garage_views(frame, rows))[1][0]["box"][0] == 150-22-79
    boxes = [dict(row=i, geometry_uncertain=False) for i in range(2)]
    monkeypatch.setattr(mobile, "detect_card_boxes", lambda f: boxes)
    _, scaled = list(mobile._measured_views(frame, rows))[-1]
    assert scaled[0]["box"][0] == round((150-22-79)*1280/(1576-79))


def test_mobile_retries_once(monkeypatch):
    io = Mock()
    io.read.side_effect = [NS(blue=1, coins=100) for _ in range(3)]
    cars = {str(i): ("S", 1800, 65536) for i in range(5)}
    monkeypatch.setattr(mobile, "visible_owned", Mock(side_effect=[{}, cars, cars]))
    assert set(mobile.read_current_garage(io, ()).cars) == set(cars)
    assert io.read.call_count == 3


def test_strict_survey_stops_when_overlap_is_lost():
    pick = picker()
    pick.policy = DailyEventCarPolicy(slot_order=(5,))
    pick.reader.last_at_tail = pick.reader.last_locked_tier_reached = False
    pick.scroller.step.return_value = True, False, False
    pick.scroller.last_settled = sight(2)
    pick._visible = Mock(side_effect=[list(grid("ABCD")), list(grid("EFGH"))])
    assert pick._survey(None, sight(1), True).reason == "slot_origin_unconfirmed"
    pick.scroller.step.assert_called_once()
    pick.tap_fn.assert_not_called()


def test_no_overlap_by_shared_short_title():
    tracker = SlotIndexTracker()
    tracker.assign(list(grid("AB")), at_left=True)
    same_title = replace(next(grid("A")), vehicle_id="different")
    assert tracker.assign([same_title], at_left=False)[0].slot is None


def test_blank_priority_retries_without_input():
    pick = picker()
    pick.reader.read_visible.return_value = ()
    pick.scroller.wait_settled_garage.side_effect = [sight(2), sight(3)]
    pick.scroller.at_origin.return_value = False
    assert pick._begin(None, sight(1)).reason == "garage_cards_unreadable"
    pick.scroller.step.assert_called_once()
    pick.scroller.ensure_origin.assert_not_called()
    pick.tap_fn.assert_not_called()


def test_hunt_comparison_keeps_original_card():
    from ma9_agent.engine.car_picker.policy import comparison_card
    from ma9_agent.engine.hunt_picker import _HuntPolicy

    policy = _HuntPolicy(plan=NS(stop=False, accepts=lambda title, score: title == "A" and score == 1800))
    card = replace(next(grid("A")), fuel=65536)
    car = Car(None, 1800, 7, 1)
    candidate = comparison_card(policy, card, car)
    assert policy.detail_facts(candidate, car) is not None
    assert policy.detail_facts(candidate, car._replace(score=2000)) is None
    assert policy.detail_facts(candidate, car._replace(fuel=0)) is None
    assert card.fuel == 65536


def test_garage_wallet(monkeypatch):
    monkeypatch.setattr(mp_pages, "selected_league", lambda f: NS(label="青铜"))
    frame = image()
    icon(frame, "stretch")
    rows = (word("车辆选择", 225, 103), word("123+", 905), word("45,678", 1189))
    read = mp_pages.garage(Observation(1, 0, frame, rows))
    assert (read.facts["blue_tokens"], read.facts["coins"]) == (123, 45678)


@pytest.mark.parametrize("single", [True, False])
def test_direct_detail_requires_unique_source(single):
    host = Mock()
    lobby = sight(1, "series", series=trial.Event.TRIAL.value, league="小白", single_car_pool=single)
    facts = dict(vehicle_title="Ferrari F40", score=1800, fuel=1, tank=7, touchdrive=True,
                 playable=True, start_lit=True, rows=(word("免费试驾", 520, 210),))
    host.gateway.look.return_value = sight(3, "detail", **facts)
    result = trial.accept_bound_detail(host, lobby, sight(2, "detail", **facts))
    assert result.choice == (trial.Choice.READY if single else trial.Choice.UNSURE)
    host.tap.assert_not_called()


def test_mobile_fuel_recovery_only_inside_pill():
    card = dict(card=(90, 225, 340, 201), fuel=None)
    row = word("65536/7", 121, 400)
    assert mobile._fuel_count(card, [row]) == 65536
    assert mobile._fuel_count(card, [row, word("0/7", 121, 400)]) is None
    assert mobile._fuel_count(card, [word("65536/7", 380, 400)]) is None


def test_card_and_swipe_residual_inset():
    from ma9_agent.engine.car_picker.column_memory import jump_plan
    from ma9_agent.engine.car_picker.scroll_driver import main_card_point

    frame = image()
    layout = ViewportLayout(1576, 720, 1576, 720, 75, 1576, 79, 0)
    bind_capture(frame, layout=layout)
    card = replace(next(grid("A")), point=(120, 325), box=(-24, 195, 454, 227))
    assert main_card_point(frame, card) is None
    plan = jump_plan(2, lambda *args: ((120, 350), (500, 350), 310))
    _, end, _ = plan(frame, "next", True)
    assert end[0] == 79 + round(layout.active_width * .09)
