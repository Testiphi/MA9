"""Global admission, fuel availability and residual safe-area regressions."""
from types import SimpleNamespace as NS
from unittest.mock import patch

import numpy as np
import pytest

from engine_kit import Rig, Screen, car, spec
from ma9_agent.engine.canvas_gestures import horizontal_drag
from ma9_agent.engine.carousel_controller import _span, column_pitch
from ma9_agent.engine.chart import Budget, Chart, Effect, Engine, Finish, Press, State
from ma9_agent.engine.evidence import Car, Observation, PageRead, Sighting
from ma9_agent.engine.page_rois import AnchorRoi, _wallet_slots
from ma9_agent.engine.purse import ticket_admission, verified_cost
from ma9_agent.viewport import REF_WIDTH, ViewportLayout, action_layout, bind_capture


def _run(rig, page, effect, handler, memo=None):
    first = State("first", {page: handler}, effects=frozenset({effect}), exits=frozenset({"done"}),
                  budget=Budget(10, polls=8))

    def finish(run):
        if run.launched:
            run.saw("entered")
            run.saw("finished")
            run.saw("uncredited")
        return Finish("done")

    chart = Chart("test", "first", {"first": first, "done": State("done", run=finish)}, reconcile="done")
    return Engine(chart, rig.gateway, rig.clock, journal=rig.journal).run("test", memo)


def _open(run, now):
    return Press("选车", Effect.OPEN, then="done")


def _hub(cost, left, **extra):
    return Screen("event", dict(ticket_cost=cost, tickets=left, **extra), ("比赛#选车",))


def _start(cost, left, **extras):
    def request(run, now):
        facts = dict(before=(30, 40), price=cost, tickets=left, car=Car.of(now.facts), **extras)
        return Press("发车", Effect.START_RACE, then="done", facts=facts)
    return request


@pytest.mark.parametrize("cost,left", [(1, 0), (2, 1), (2, 0), (3, 2)])
def test_shortage_stops_direct_start_and_prescribed_car(tmp_path, cost, left):
    facts = dict(price=cost, tickets=left, ticket_button_verified=True)
    assert not verified_cost(facts)
    assert ticket_admission(facts) == "tickets_exhausted"
    for screen, effect, handler in [
        (_hub(cost, left), Effect.OPEN, _open),
        (car((30, 40), buttons=("开始#发车",), **facts), Effect.START_RACE,
         _start(cost, left, ticket_button_verified=True)),
    ]:
        rig = Rig([spec(screen.page)], lambda: screen, folder=tmp_path)
        outcome = _run(rig, screen.page, effect, handler)
        assert (outcome.kind, outcome.result) == ("finished", "empty"), rig.events
        assert outcome.facts == dict(reason="insufficient_tickets", cause="tickets_exhausted")
        assert not rig.taps and not rig.ledger.entries


@pytest.mark.parametrize("proof", [dict(price=2, tickets=2, ticket_button_verified=True),
                                   dict(price=0, tickets=None, zero_ticket_verified=True),
                                   dict(price=0, tickets=None, free_play_verified=True)])
def test_overflow_reaches_exactly_one_authorized_tap(tmp_path, proof):
    screen = car((30, 40), buttons=("开始#发车",), fuel=65536, tank=7, price=proof["price"],
                 tickets=proof["tickets"], zero_ticket_verified=proof.get("zero_ticket_verified"))
    rig = Rig([spec("detail")], lambda: screen, folder=tmp_path)
    facts = proof.copy()
    handler = _start(facts.pop("price"), facts.pop("tickets"), **facts)
    outcome = _run(rig, "detail", Effect.START_RACE, handler)
    assert outcome.result == "done" and rig.taps == ["开始#发车"], rig.events
    assert rig.ledger.last("test").facts["car"].fuel == 65536


def test_late_shortage_cancels_armed_permit(tmp_path):
    def detail(tickets):
        return car((30, 40), buttons=("开始#发车",), price=2, tickets=tickets)

    rig = Rig([spec("detail")], lambda: detail(2), folder=tmp_path)
    arm = rig.ledger.arm

    def delayed_arm(permit):
        arm(permit)
        rig.clock.sleep(.5)
        rig.screen = lambda: detail(1)

    with patch.object(rig.ledger, "arm", side_effect=delayed_arm):
        outcome = _run(rig, "detail", Effect.START_RACE, _start(2, 2, ticket_button_verified=True))
    assert not rig.taps and outcome.facts.get("cause") == "tickets_exhausted", rig.events
    entry, = rig.ledger.entries.values()
    assert entry.phase == "cancelled" and entry.facts["delivered"] is False
    assert not rig.ledger.in_flight and not rig.ledger.used()


def test_button_recheck_catches_shortage_after_reserving(tmp_path):
    screen = car((30, 40), buttons=("开始#发车",), price=2, tickets=1)
    rig = Rig([spec("detail")], lambda: screen, folder=tmp_path)
    outcome = _run(rig, "detail", Effect.START_RACE, _start(2, 2, ticket_button_verified=True))
    assert outcome.facts["cause"] == "tickets_exhausted"
    assert not rig.taps and not rig.ledger.in_flight and not rig.ledger.used()


@pytest.mark.parametrize("price,tickets", [(1, None), (2, 3), (None, 3)])
def test_unknown_meter_or_changed_cost_demands_full_recapture(tmp_path, price, tickets):
    screen = car((30, 40), buttons=("开始#发车",), price=price, tickets=tickets)
    rig = Rig([spec("detail")], lambda: screen, folder=tmp_path)
    with patch.object(rig.gateway, "look", wraps=rig.gateway.look) as look:
        _run(rig, "detail", Effect.START_RACE, _start(1, 3, ticket_button_verified=True))
    look.assert_any_call(force_ocr=True, force_full=True)
    assert not rig.taps and not rig.ledger.in_flight


def test_hub_cost_is_binding_even_when_detail_and_request_agree(tmp_path):
    rig = Rig([spec("event"), spec("detail")], lambda: _hub(1, 4), folder=tmp_path)

    def enter_detail(x, y):
        rig.screen = lambda: car((30, 40), buttons=("开始#发车",), price=2, tickets=4)
        return True

    rig.tap = enter_detail
    states = {
        "hub": State("hub", {"event": lambda *_: Press("选车", Effect.OPEN, then="start")},
                     effects=frozenset({Effect.OPEN}), exits=frozenset({"start"})),
        "start": State("start", {"detail": _start(2, 4, ticket_button_verified=True)},
                       effects=frozenset({Effect.START_RACE}), exits=frozenset({"done"}), budget=Budget(5, polls=5)),
        "done": State("done", run=lambda run: Finish("done")),
    }
    chart = Chart("test", "hub", states, reconcile="done")
    with patch.object(rig.gateway, "look", wraps=rig.gateway.look) as look:
        Engine(chart, rig.gateway, rig.clock, journal=rig.journal).run("test")
    look.assert_any_call(force_ocr=True, force_full=True)
    assert rig.taps == ["比赛#选车"] and not rig.ledger.entries, rig.events


@pytest.mark.parametrize("left", [None, 0])
def test_delegated_detail_cannot_bypass_stock_proof(tmp_path, left):
    screen = car((30, 40), price=1, tickets=left)
    rig = Rig([spec("detail")], lambda: screen, folder=tmp_path)

    def delegated(run):
        run.launch(lambda: pytest.fail("no tap"), pages={"detail"}, shown=screen,
                   before=(30, 40), price=1, tickets=2, ticket_button_verified=True)

    states = {"activity": State("activity", run=delegated, effects=frozenset({Effect.START_RACE})),
              "done": State("done", run=lambda run: Finish("done"))}
    chart = Chart("test", "activity", states, reconcile="done")
    with patch.object(rig.gateway, "look", wraps=rig.gateway.look) as look:
        outcome = Engine(chart, rig.gateway, rig.clock, journal=rig.journal).run("test")
    if left is None:
        look.assert_any_call(force_ocr=True, force_full=True)
        assert outcome.result == "start_not_proven:tickets_not_confirmed"
    else:
        assert outcome.facts.get("cause") == "tickets_exhausted"
    assert not rig.ledger.entries


def test_unknown_selection_recovers_only_after_real_recheck(tmp_path):
    rig = Rig([spec("event")], lambda: _hub(1, None), folder=tmp_path)
    original = rig.gateway.look

    def inspect(**flags):
        if flags.get("force_ocr") and flags.get("force_full"):
            rig.screen = lambda: _hub(1, 1)
        return original(**flags)

    with patch.object(rig.gateway, "look", side_effect=inspect):
        outcome = _run(rig, "event", Effect.OPEN, _open)
    assert outcome.result == "done" and rig.taps == ["比赛#选车"], rig.events


def test_selection_rechecks_meter_after_transport_delay(tmp_path):
    rig = Rig([spec("event")], lambda: _hub(2, 2), folder=tmp_path)

    def stale(run, now):
        rig.screen = lambda: _hub(2, 1)
        rig.clock.sleep(rig.gateway.NAVIGATION_FRESH + .01)
        return _open(run, now)

    outcome = _run(rig, "event", Effect.OPEN, stale)
    assert not rig.taps and outcome.facts.get("cause") == "tickets_exhausted", rig.events


@pytest.mark.parametrize("valid", [True, False])
def test_refill_grant_is_scoped_to_selection_only(tmp_path, valid):
    rig = Rig([spec("event")], lambda: _hub(2, 1, blue_tokens=30, coins=40), folder=tmp_path)
    rig.gateway.purse.check((30, 40))
    service = NS(refill=lambda: pytest.fail("no purchase"))
    request = NS(identity="event", service=service, cost=2, tickets=1, balance=(30, 40),
                 session=rig.gateway.purse.session if valid else "expired")
    memo = NS(refill_request=request, preview=False, refill_attempted=False, event_identity="event",
              port=NS(ticket_refiller=service))
    outcome = _run(rig, "event", Effect.OPEN, _open, memo)
    assert outcome.result == ("done" if valid else "empty"), rig.events
    assert rig.taps == (["比赛#选车"] if valid else [])
    assert ticket_admission(dict(price=2, tickets=1, refill_request=request)) == "tickets_exhausted"


def test_free_proof_and_paid_limits():
    assert not verified_cost(dict(price=0, ticket_button_verified=True))
    assert not verified_cost(dict(price=False, zero_ticket_verified=True))
    assert not verified_cost(dict(price=1, tickets=True))
    assert not verified_cost(dict(price=1, tickets=None, ticket_button_verified=True))
    assert not verified_cost(dict(price=2, ticket_cost=1, tickets=3))
    zero = dict(price=0, zero_ticket_verified=True)
    assert verified_cost(zero)
    assert ticket_admission(dict(price=0), zero) == "zero_ticket_unconfirmed"
    assert ticket_admission(dict(start_lit=True), zero)
    assert ticket_admission(dict(price=1, tickets=3), dict(price=1, tickets=2)) is None
    assert ticket_admission(dict(price=1, tickets=4), dict(price=1, tickets=2))


def _doubt(proof, *, reused=False, **changes):
    chosen = Car(("A",), 3100, 7, 65536)
    permit = NS(entry=NS(facts=dict(session="s")), facts=dict(proof, vehicle_title="A", score=3100))
    run = NS(permit=permit, purse=NS(session="s"), car=chosen)
    facts = dict(touchdrive=True, playable=True, fuel=1, tank=None, figures=("A",), score=3100,
                 vehicle_title="A", price=proof["price"], tickets=proof.get("tickets"),
                 zero_ticket_verified=proof.get("zero_ticket_verified"), start_lit=True)
    facts.update(changes)
    seen = Sighting(Observation(1, 0., ocr_reused=reused), "detail", PageRead(facts=facts))
    return Engine._doubt(run, None, seen)


@pytest.mark.parametrize("proof", [dict(price=1, tickets=1), dict(price=2, tickets=2, ticket_button_verified=True),
                                   dict(price=0, zero_ticket_verified=True), dict(price=0, free_play_verified=True)])
def test_positive_fuel_does_not_require_same_tank_or_raw_count(proof):
    for fuel, tank in [(65536, 7), (1, None), (1, 15), *((n, n) for n in range(7, 16))]:
        assert _doubt(proof, fuel=fuel, tank=tank) is None
    for contradiction in [dict(score=3101), dict(vehicle_title="B"), dict(figures=("B",))]:
        assert _doubt(proof, **contradiction) == "another_car"
    assert _doubt(proof, reused=True) == "tickets_not_confirmed"


@pytest.mark.parametrize("changes", [dict(fuel=0), dict(fuel=None), dict(fuel=True), dict(dry_label_visible=True),
                                     dict(fuel_countdown=True), dict(blocked="spend_prompt"),
                                     *[dict(fuel_text=s) for s in ("0/7", "--", "00:57", "买油", "购买燃油")]])
def test_fuel_veto_overrides_chosen_full_tank(changes):
    assert _doubt(dict(price=1, tickets=1), **changes) == "fuel_not_confirmed"


@pytest.mark.parametrize("margin,os_inset,edge", [(75, 79, 79), (0, 79, 79), (75, 40, 75), (0, 0, 0)])
def test_content_span_projects_residual_once(margin, os_inset, edge):
    width, height = 1576, 720
    layout = ViewportLayout(width, height, width, height, margin, width-margin, os_inset, os_inset)
    frame = bind_capture(np.full((height, width, 3), 90, np.uint8), layout=layout)
    assert layout.safe_inset_left == layout.safe_inset_right == edge-margin
    assert layout.safe_content_bounds() == _span(layout) == (edge, width-edge)
    assert layout.x_to_canvas(0, "left") == edge
    assert layout.x_from_canvas(width-edge, "right") == REF_WIDTH
    slot = AnchorRoi("wallet", (0, 0, REF_WIDTH, 40), "stretch")
    assert _wallet_slots(layout, frame.shape, (slot,)) == ((edge, 0, width-edge, 40),)
    y = height // 2
    assert horizontal_drag(frame, (edge, y), (width-edge-1, y), 400)
    assert horizontal_drag(frame, (edge-1, y), (width-edge-1, y), 400) is None
    assert horizontal_drag(frame, (width-edge, y), (edge, y), 400) is None
    assert column_pitch(layout, [edge-1, edge+199, edge+399]) is None


@pytest.mark.parametrize("insets", [(-1, 0), (0, -2), (800, 800)])
def test_invalid_safe_bounds_fail_closed(insets):
    layout = ViewportLayout(1576, 720, 1576, 720, 75, 1501, *insets)
    frame = bind_capture(np.zeros((720, 1576, 3), np.uint8), layout=layout)
    assert layout.safe_content_bounds() == (0, 0)
    assert action_layout(frame) is None
    assert not _wallet_slots(layout, frame.shape, (AnchorRoi("wallet", (0, 0, REF_WIDTH, 40)),))
