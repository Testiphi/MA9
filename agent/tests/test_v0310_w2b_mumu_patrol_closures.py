"""MuMu patrol 06/07. Replay private captures when available and run chart regressions everywhere."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from engine_kit import Screen, VirtualClock
from ma9_agent.engine import daily_event_flow as flow, daily_event_pages as pages
from ma9_agent.engine.car_picker import CardReader, PickerResult, PickerStatus
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import capture_canvas
from test_daily_event_ticket_refill import Scenario
from test_rank_claim_gallery import _gallery, _mark, label
from test_v0310_dual_hunt_and_loot_sink import Hunts
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def patrol():
    folder = ROOT.parents[1] / "codex_pipeline/runs/v0310_wave1"
    models = Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr"))
    if not (models / "det.onnx").is_file() or not folder.is_dir():
        pytest.skip("Local MuMu patrol captures and ONNX models required")
    ocr = AndroidReplayOcr(models)
    catalog = DEFAULT_REGISTRY.catalog_for(("daily.condition",), root=ROOT, read_part=ocr,
        read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))

    def read(index):
        src = cv2.imdecode(np.fromfile(folder / f"mumu_patrol_stall_{index}.png", np.uint8), 1)
        frame, _ = capture_canvas(cv2.resize(src, (1280, 720)))
        return Observation(1, .2, frame, tuple(ocr(frame)))

    return catalog, read("06"), read("07")


def test_06_onnx_is_a_loaded_two_row_garage(patrol):
    catalog, obs, _ = patrol
    seen = catalog.read(obs)
    assert seen.page == "daily_event_garage" and seen.risk.level == Risk.CLEAR
    cars = CardReader(ROOT, event_grid=True).read_visible(obs.frame, obs.rows)
    assert len(cars) == 4
    assert {3, 4, 5} <= {c.fuel for c in cars if c.playable}


def test_07_onnx_offer_allows_only_verified_navigation(patrol):
    catalog, _, obs = patrol
    clock, tap = VirtualClock(), Mock(return_value=True)
    observer = Observer(lambda: (clock.sleep(.2), obs.frame)[1], lambda _: obs.rows, catalog, clock, lambda: False)
    gate = Gateway(observer, tap, StartLedger(None, clock.wall))
    seen = gate.look(force_ocr=True)
    assert seen.page == "daily_hunt_hub" and seen.facts["car_title"] == "Nissan Z GT4"
    assert seen.facts["pass_locked"] and seen.raw.level == seen.risk.level == Risk.OFFER
    assert set(seen.read.controls) == {"返回", "主页"}
    run = NS(launched=False, permit=None, memo=flow.HuntRound(NS()))
    for chart in (flow.CONDITION_EVENT_CHART, flow.CUPS_EVENT_CHART):
        action = chart.states["approach"].on[seen.page](run, seen)
        assert action == flow.Press("返回", Effect.BACK)
    action = flow.at_hunt_hub(run, seen)
    assert action == flow.Press("返回", Effect.BACK, then="pass_exit")
    assert gate.press(action.control, action.effect).verdict is Verdict.SENT
    tap.assert_called_once_with(*seen.read.controls["返回"].point)
    home = replace(seen, read=replace(seen.read, controls={"主页": seen.read.controls["主页"]}))
    assert flow._event_back(run, home) == flow.Press("主页", Effect.BACK)
    modal = replace(seen, spec=replace(seen.spec, modal=True))
    assert isinstance(flow._event_back(run, modal), flow.Wait)
    run.launched = True
    assert isinstance(flow._event_back(run, seen), flow.Wait)


class Switch(Scenario):
    def __init__(self, misses, stop=False):
        super().__init__("condition")
        self.host = self.rig
        self._ev_dir = None
        self.tickets = 8
        self.page = "daily_hunt_hub"
        self.tries, self.misses, self.stop = 0, misses, stop

    def screen(self):
        if self.page == "daily_hunt_hub":
            return Screen(self.page, dict(pass_locked=True, nav_node="daily.hunt_hub"), ("返回",))
        if self.page == "daily_gallery":
            return Screen(self.page, dict(nav_node="daily.gallery"), ("进入#赛事入口",))
        return super().screen()

    def tap(self, x, y):
        if self.page == "daily_hunt_hub":
            self.page = "daily_gallery"
        elif self.page == "daily_gallery":
            self.page = self.hub
        elif self.page == self.hub:
            self.page = "loot_garage"
        else:
            return super().tap(x, y)
        return True

    def choose(self, run, *args):
        self.tries += 1
        if self.tries <= self.misses:
            self.page = "purchase" if self.stop else "daily_event_garage"
            return PickerResult(PickerStatus.UNSURE, "car_not_ready", facts={"picker_counts": {"swipes": 0}})
        return super().choose(run, *args)


@pytest.mark.parametrize("misses,stop,tries,starts", [(1, False, 2, 1), (2, False, 3, 1),
                                                     (5, False, 3, 0), (1, True, 1, 0)])
def test_switch_to_condition_and_recheck_only_clean_garage(misses, stop, tries, starts):
    game = Switch(misses, stop)
    rig = game.rig
    try:
        out = flow.ConditionEventJob(rig.gateway, rig.clock, game, journal=rig.journal).run()
        assert rig.taps[:3] == ["返回", "进入#赛事入口", "比赛#选车"]
        assert (game.tries, game.launches) == (tries, starts)
        assert out.result == ("round" if starts else "choice:car_not_ready")
        assert len(rig.taps) == 3 + 2 * starts and not rig.ledger.in_flight
    finally:
        rig.close()


@pytest.mark.parametrize("counts", [{"swipes": 1}, {"no_fuel_count": 1}, {"locked_count": 1}])
def test_condition_does_not_restart_a_survey(counts):
    pick = PickerResult(PickerStatus.UNSURE, "car_not_ready", facts={"picker_counts": counts})
    port = Mock()
    port.choose.return_value = pick
    assert flow._choose_condition(NS(memo=flow.ConditionRound(port)), None) is pick
    port.choose.assert_called_once()
    port.host.gateway.look.assert_not_called()


def test_locked_hunt_exits_to_gallery_before_second_hunt():
    game = Hunts("pass")
    try:
        result = game.play(hunt_all_open=True)
        assert result.status == "completed" and result.report["blocked_hunt_keys"] == ["ferrarij50"]
        assert game.rig.taps[0] == "返回" and game.entries == [1] and game.starts == [0, 1]
        assert ("state", dict(name="pass_exit", previous="hub")) in game.rig.events
        assert result.report["rounds_settled"] == 1
    finally:
        game.rig.close()


def test_ended_grey_enter_is_neither_claim_nor_live_cup():
    obs = _mark(_gallery(grade="B"), grade="B", text="进入")
    assert pages.match_gallery_daily_entry(obs, cup_grade="B")
    adjacent = replace(obs, rows=(*obs.rows, label("赛事已结束", 905, 540, 140, 24)))
    assert pages.match_gallery_daily_entry(adjacent, cup_grade="B")
    obs.frame[650:691, 545:735] = (110, 110, 110)
    ended = replace(obs, rows=(*obs.rows, label("赛事已结束", 156, 144, 140, 24)))
    assert pages.gallery_claim(ended, preview=True) is None
    assert pages.match_gallery_daily_entry(ended, cup_grade="B") is None
    assert pages.match_gallery_daily_entry(ended, cup_grade="cups") is None
    claim = _mark(_gallery(grade="B"), grade="B")
    claim = replace(claim, rows=(*claim.rows, ended.rows[-1]))
    assert "领取结算入口" in pages.gallery_claim(claim).controls
