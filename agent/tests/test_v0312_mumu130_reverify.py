"""Wave 3D. Separate real ONNX observations from simulated post-archive inputs."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import os

import cv2
import numpy as np
import pytest

from ma9_agent.engine import daily_credits_pages as credits, daily_event_host as daily, garage_scan as scan
from ma9_agent.engine.canvas_gestures import horizontal_drag
from ma9_agent.engine.car_picker.column_memory import jump_plan
from ma9_agent.engine.car_picker.credits import CreditsCarPolicy
from ma9_agent.engine.car_picker.types import CarCandidate, PickerResult, PickerStatus, PolicyAction, ScanSummary
from ma9_agent.engine.evidence import Observation
from ma9_agent.viewport import capture_canvas
from test_v0312_mp_widescreen_and_garage_scan import replay
from test_v0312_mumu130 import ROOT, RUN, AndroidReplayOcr, catalog


@pytest.fixture(scope="module")
def field():
    folder = RUN.with_name("mumu130_reverify")
    if not folder.is_dir():
        pytest.skip("MuMu 130 reverify archive absent")
    ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))

    def capture(name):
        frame = capture_canvas(cv2.imdecode(np.fromfile(folder / (name+".png"), np.uint8), 1))[0]
        return Observation(1, 0., frame, tuple(ocr(frame)))

    return ocr, capture


def test_credits_goals_and_both_garages(field, monkeypatch):
    ocr, capture = field
    pages = catalog(ocr, "daily.credits")
    hub = pages.read(capture("creditHub"))
    goals = hub.facts["goals"]
    assert hub.page == "daily_credits_hub" and [g.rating for g in goals] == [4700, 4400, 4100, 3700]
    assert not any(g.done for g in goals)
    policy = CreditsCarPolicy(min_score=goals[-1].rating, top_rating=goals[0].rating)
    reader = daily.CardReader(ROOT, event_grid=True)
    for name in ("selectcar", "retryCar", "race_221128", "race_222002"):
        obs = capture(name)
        assert pages.read(obs).page == "daily_event_garage"
        gesture = jump_plan(2, None)(obs.frame, "next", True)
        assert gesture[0][0] > gesture[1][0] and horizontal_drag(obs.frame, *gesture)
        cards = reader.read_visible(obs.frame, obs.rows, reread_roi=lambda r: ocr(obs.frame, r),
                                    read_line=lambda r: ocr(obs.frame, r, only_rec=True))
        assert any(c.playable and c.fuel and c.score < 3700 for c in cards), name
        assert not any(policy.is_eligible(c) for c in cards)
        summary = ScanSummary(24, False, False, False, 0, max_swipes=policy.survey_limit)
        assert policy.decide(cards, summary)[0] == PolicyAction.SCROLL_NEXT

    # Simulate a later, fully checked hub. It must not reopen selection.
    record = Mock()
    monkeypatch.setattr(credits, "record_event_memo", record)
    done = dict(hub.facts, goals=tuple(replace(g, done=1) for g in goals))
    memo = NS(port=NS(), preview=False, event_identity=None)
    outcome = credits.at_credits_hub(NS(memo=memo, streak=2), replace(hub, read=replace(hub.read, facts=done)))
    assert outcome.result == "goal" and outcome.facts["reason"] == "reward_exhausted"
    record.assert_called_once_with("credits", "daily.credits", "reward_exhausted", port=memo.port)


def card(name, score, fuel=3):
    return CarCandidate(name, name, score, score, fuel, 6, 3, 6, (240, 250), (100, 150, 280, 200), True, False)


def test_long_credit_survey_rechecks_live_best_after_24(monkeypatch):
    port = daily.DailyEventHost.__new__(daily.DailyEventHost)
    port.host = NS(gateway=NS(), clock=Mock(), tap=Mock(), observer=Mock())
    port.options, port.mode_key, port.hunt_session = {}, "daily.credits", None
    port._catalog_root, port._drained, port._fuel_skipped = ROOT, set(), set()
    port._column_memory = NS(tracked_keys=lambda *_: ())
    run = NS(memo=NS(before_goals=[NS(rating=n) for n in (4700, 4400, 4100, 3700)]))
    low, best, dry = card("D", 1381), card("A", 4114), card("S", 4700, 0)
    # Synthesized continuation beyond the two recorded failed surveys.
    pages = iter([(low,)] * 24 + [(best,), (dry,), (best,)])
    checked = Mock(return_value=True)

    def survey(picker, run, arrival):
        assert isinstance(picker.policy, CreditsCarPolicy) and picker.policy.min_score == 3700
        driver = NS(last_settled=object(), seek_step=Mock(side_effect=[(True, False, False)] * 25 + [(True, False, True)]),
                    step=Mock(return_value=(True, False, False)))
        picker.scroller, picker._visible, picker._reconfirm_and_tap_card = driver, lambda _: next(pages), checked
        picker._confirm_detail_landing = lambda target, summary: PickerResult(
            PickerStatus.READY, candidate=target, summary=summary)
        result = picker._survey(None, object(), True, initial=(low,))
        assert driver.seek_step.call_count == 26 and all(c.kwargs["wide"] for c in driver.seek_step.call_args_list)
        assert driver.step.call_count == 1 and driver.step.call_args.args == ("prev",)
        return result

    monkeypatch.setattr(daily.CarPicker, "pick", survey)
    monkeypatch.setattr(daily, "observe_pick", Mock())
    picked = port.choose(run, 3700)
    assert picked.status is PickerStatus.READY and picked.candidate == best
    assert checked.call_count == 1 and checked.call_args.args[1] == best


def test_credit_top_goal_and_incomplete_search():
    policy = CreditsCarPolicy(min_score=3700, top_rating=4700)
    top = card("S", 4700)
    base = ScanSummary(1, False, False, False, 0)
    assert policy.decide([top], base)[:2] == (PolicyAction.PICK, top)
    assert not policy.matches_recheck(top, replace(top, fuel=0))
    assert not policy.matches_recheck(top, replace(top, uncertain=True))
    partial = replace(base, swipes=8, at_left_edge=True)
    assert policy.decide([card("C", 2803)], partial)[0] == PolicyAction.UNSURE


def test_restore_observations(field):
    _, capture = field
    for name, page, owned in (("scan22", "filter", "on"), ("scan23", "filter", "off"),
                              ("scan24", "list", None), ("scan25", "filter", "off"),
                              ("scan26", "filter", "off"), ("postScan", "filter", "off")):
        view = scan._safe_view(capture(name), ROOT)
        assert view.page == page and (owned is None or view.owned == owned), name


def test_slow_apply_and_reopen_get_cleanup_only_window(replay, monkeypatch):
    clock = NS(t=0.)
    monkeypatch.setattr(scan, "time", NS(monotonic=lambda: clock.t))
    original = replay.ocr

    def slow(frame, roi):
        if clock.t >= 90:
            clock.t += 2.4
        return original(frame, roi)

    replay.ocr = slow
    result = scan.run_android_garage_scan(replay, on_progress=lambda *_: setattr(clock, "t", max(clock.t, 90.)))
    assert 110 < clock.t < 120 and result["status"] == "partial" and result["scanned_count"] == 1
    assert replay.page == "list" and not replay.owned and not result["filter_restore_pending"]
    assert not replay.swipes
