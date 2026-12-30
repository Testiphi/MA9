"""Regression coverage for the multiplayer hub, lobby relocation and purchase interrupt."""
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from ma9_agent.engine import mp_flow, mp_pages
from ma9_agent.engine.chart import Fail, Go, Press, Wait
from ma9_agent.engine.evidence import Control, Observation, PageRead, Risk, Sighting
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.recovery import Fault
from ma9_agent.viewport import capture_canvas
from test_engine_pages import CATALOG, shot


def hub_frame(*labels, width=1592, inset=0):
    frame, layout = capture_canvas(np.full((720, width, 3), 48, np.uint8), safe_inset_left=inset)
    tabs = (("赛季", 375, 655), ("每日", 586, 655), ("多人", 798, 655), ("俱乐部", 972, 655))
    rows = []
    for text, x, y, *score in (*tabs, *labels):
        cx, cy = layout.point_to_canvas((x, y), "center", "center")
        rows.append(dict(text=text, confidence=score[0] if score else .99, box=[cx-46, cy-12, 92, 24]))
    return Observation(1, 0., frame, tuple(rows)), layout


@pytest.mark.parametrize("width,inset", [(1592, 0), (1570, 81)])
@pytest.mark.parametrize("left", [(), (("经典系列赛", 355, 418, .89),)])
def test_partial_hub_beats_home(width, inset, left):
    obs, layout = hub_frame(("世界系列赛", 355, 455), ("试驾挑战", 640, 418), *left, width=width, inset=inset)
    assert layout.safe_inset_left == inset
    assert "多人" not in mp_pages.home(obs).controls
    page = mp_pages.hub(obs)
    assert page.controls["经典系列赛"].point == layout.point_to_canvas((355, 455), "center")
    assert page.controls["试驾挑战"].point == layout.point_to_canvas((640, 418), "center")
    seen = CATALOG.read(obs)
    assert (seen.page, seen.risk.level) == ("hub", Risk.CLEAR)
    assert {"经典系列赛", "试驾挑战"} <= seen.read.controls.keys()


def test_real_hub_without_title_still_passes_gateway_review():
    frame, rows = shot("主页选中_无奖励")
    rows = tuple(r for r in rows if r["text"] != "经典系列赛")
    gate = Gateway(None, None, None)
    for seq in (1, 2):
        seen = CATALOG.read(Observation(seq, seq * .25, frame, rows))
        assert seen.page == "hub"
        gate.tracker.push(seen)
    for name in ("试驾挑战", "经典系列赛"):
        assert gate.review(name, Effect.OPEN).verdict == Verdict.SENT


@pytest.mark.parametrize("label,y", [("周末对决", 229), ("周末系列赛", 452)])
def test_closed_left_card_does_not_block_weekend(label, y):
    obs, layout = hub_frame(("世界系列赛", 211, 455), ("未开放", 211, 331), (label, 783, y))
    page = mp_pages.hub(obs)
    assert page.facts["closed"] == ("经典系列赛",)
    assert "经典系列赛" not in page.controls
    assert page.controls["周末对决"].point == layout.point_to_canvas((783, y), "center")


def test_league_can_confirm_classic_without_guessing_rotating_cards():
    obs, _ = hub_frame(("世界系列赛", 355, 455), ("联赛", 355, 272))
    controls = mp_pages.hub(obs).controls
    assert "经典系列赛" in controls
    assert not {"试驾挑战", "周末对决"}.intersection(controls)


@pytest.mark.parametrize("extra", [(), (("试驾挑战", 355, 225),), (("试驾挑战", 640, 418, .89),)])
def test_world_alone_or_unreliable_neighbor_is_insufficient(extra):
    obs, _ = hub_frame(("世界系列赛", 355, 455), *extra)
    assert mp_pages.hub(obs) is None


@pytest.mark.parametrize("veto", ["购买", "50蓝币", "车辆选择", "比赛结果", "确定"])
def test_unsafe_or_unrelated_overlay_never_gets_fallback_controls(veto):
    obs, _ = hub_frame(("世界系列赛", 355, 455), ("试驾挑战", 640, 418), (veto, 540, 342))
    assert mp_pages.hub(obs) is None


def test_lobby_home_restarts_navigation_without_stale_garage_wait():
    state = mp_flow.STATES["lobby"]
    run = SimpleNamespace(memo=SimpleNamespace(lobby={"league": "黄金"}))
    assert state.on["menu"](run, Sighting(Observation(1, 0.), "menu")) == Wait("entering_garage")
    decision = state.on["home"](run, Sighting(Observation(2, .2), "home"))
    assert decision == Go("approach") and decision.state in state.exits
    assert run.memo.lobby == {}


def test_purchase_requires_verified_close_and_stops_on_persistent_absence():
    dismiss = mp_flow.INTERRUPTS["purchase"].handle
    now = Sighting(Observation(1, 0.), "purchase")
    assert isinstance(dismiss(SimpleNamespace(streak=2), now), Wait)
    run = SimpleNamespace(streak=3)
    assert dismiss(run, now) == Fail(Fault.SPENDING, "purchase_close_missing")
    close = PageRead(controls={"X": Control("X", (920, 120))})
    assert dismiss(run, replace(now, read=close)) == Press("X", Effect.DISMISS)
    assert dismiss(run, replace(now, read=replace(close, facts={"toast": True}))) == Wait("pass_toast")
