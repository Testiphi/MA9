"""Root-page recovery and purchase safety through the real Engine and Gateway."""
import json
from pathlib import Path

import pytest

from engine_kit import Rig, Screen, spec
from ma9_agent.engine.chart import Chart, Effect, Engine, Finish, Go, Interrupt, Press, State
from ma9_agent.engine.recovery import Fault
from ma9_agent.engine.semantic_catalog import EVENT_SEMANTICS_REL, validate_event_semantics_schema
from ma9_agent.mp_event_pool import Event, canonical_goal


@pytest.mark.parametrize("page", ["home", "hub", "daily_gallery"])
def test_only_unexpected_roots_bypass_menu(tmp_path, page):
    rig = Rig([spec("menu"), spec(page, covers=frozenset({"menu"}))],
              lambda: Screen(page), folder=tmp_path)

    def approach(run, now):
        return Go("lobby") if run.state_visits == 1 else Finish("recovered")

    chart = Chart("test", "approach", {
        "approach": State("approach", on={page: approach}, exits=frozenset({"lobby"})),
        "lobby": State("lobby", on={"menu": lambda run, now: Finish("menu")}),
    })
    out = Engine(chart, rig.gateway, rig.clock, journal=rig.journal).run("mp")
    relocated = [fields for event, fields in rig.events if event == "relocated"]
    if page == "daily_gallery":
        assert (out.kind, out.state, out.result) == ("finished", "lobby", "menu")
        assert not relocated
    else:
        assert (out.kind, out.state, out.result) == ("finished", "approach", "recovered")
        assert relocated == [{"state": "lobby", "page": page}]
    assert not rig.taps


@pytest.mark.parametrize("leave_once", [False, True])
def test_purchase_stops_on_third_consecutive_missing_control(tmp_path, leave_once):
    # The first observation confirms no action yet. Two holds before leaving must not carry over.
    prefix = iter(["purchase"] * 3 + ["home"] if leave_once else [])
    rig = Rig([spec("home"), spec("purchase", modal=True, hazard=True)],
              lambda: Screen(next(prefix, "purchase")), folder=tmp_path)
    chart = Chart("test", "approach", {
        "approach": State("approach", on={"home": lambda run, now: Finish("ok")}),
    }, interrupts={"purchase": Interrupt(lambda run, now: Press("X", Effect.DISMISS))})
    out = Engine(chart, rig.gateway, rig.clock, journal=rig.journal).run("daily.loot")
    assert (out.kind, out.fault, out.result) == ("failed", Fault.SPENDING, "purchase:no_control:X")
    holds = [fields["reason"] for event, fields in rig.events if event == "hold"]
    assert holds == ["no_control:X"] * (5 if leave_once else 3)
    assert not rig.taps


def test_multiplayer_aliases():
    path = Path(__file__).resolve().parents[1] / "ma9_agent" / EVENT_SEMANTICS_REL
    validate_event_semantics_schema(json.loads(path.read_bytes()))
    assert canonical_goal("多人上") == "classic"
    assert canonical_goal("多人中") is Event.TRIAL
    assert canonical_goal("多人下") is Event.WEEKEND
