"""Wave 2 offline replay of trial selection, ticket evidence and ranked options."""
from dataclasses import replace
import os
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from ma9_agent import android_gauntlet as gauntlet
from ma9_agent.engine import mp_pages
from ma9_agent.engine.car_picker import CarPicker, EventColumnMemory, PickerStatus, TrialCardReader, TrialCarPolicy
from ma9_agent.engine.evidence import Observation, Risk, RiskReport
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _detail_sighting
from test_v036_mp_fuel_and_probes import _button_frame, _word
from test_v038_ocr_car_picker_and_compat import FIRST, picker
from tools.replay_android_ocr import AndroidReplayOcr


ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT / "debug" if (ROOT / "debug/codex_pipeline").is_dir() else ROOT.parents[1]
RUN = DEBUG / "codex_pipeline/runs/v039_wave1"
CUP = RUN / "mumu_v039_patrol1.png"
TRIAL = Path(os.getenv("MA9_TRIAL_FRAME") or Path.home() / ".gemini/antigravity/brain" /
             "c00d57bb-82cc-4296-9465-d3e215d37bcb/.user_uploaded/media_1798682483945_5b0e9fdc.jpg")


@pytest.fixture(scope="module")
def replay():
    ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or DEBUG.parent / "assets/resource/model/ocr")
    line = lambda frame, roi, **kw: ocr(frame, roi, only_rec=True, **kw)
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_part=ocr, read_line=line)

    def read(path):
        if not path.is_file():
            pytest.skip(f"Missing local replay {path.name}")
        frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))
        seen = catalog.read(Observation(1, 0., frame, tuple(ocr(frame))))
        return seen, ocr, line

    return read


def test_onnx_cup_ticket_and_local_fuel(replay):
    seen, ocr, line = replay(CUP)
    assert seen.page == "detail" and seen.risk.level == Risk.CLEAR
    assert (seen.facts["fuel"], seen.facts["tank"], seen.facts["tickets"], seen.facts["price"]) == (5, 5, 3, 1)
    assert seen.facts["playable"] and not seen.facts["blocked"] and "票券发车" in seen.read.controls
    for label, playable in (("开始俞1", True), ("开始俞3", False)):
        rows = tuple(dict(w, text=label, confidence=.5) if w["text"].startswith("开始") else w for w in seen.obs.rows)
        page = mp_pages.detail(Observation(2, .5, seen.obs.frame, rows), root=ROOT, read_line=line, read_part=ocr)
        assert page.facts["fuel"] == 5 and page.facts["playable"] is playable
        assert ("票券发车" in page.controls) is playable
        assert bool(page.facts["blocked"]) is not playable


def test_onnx_trial_second_car_with_memory_and_skip(replay):
    seen, ocr, line = replay(TRIAL)
    assert seen.page == "garage" and seen.facts["league"] == "小白"
    reader = TrialCardReader(ROOT, player_league="小白")
    frame, rows = seen.obs.frame, seen.obs.rows
    part, number = lambda roi: ocr(frame, roi), lambda roi: line(frame, roi)
    cards = reader.read_visible(frame, rows, reread_roi=part, read_line=number)
    second, top, *locked = cards
    assert [(c.title.upper(), c.score, c.fuel, c.capacity) for c in cards[:2]] == [
        ("TUSHEK TS 900 RACER PRO", 4782, 4, 4), ("BUGATTI CHIRON PUR SPORT", 4821, 4, 4)]
    assert all(c.regulated and c.playable and not c.uncertain and c.tier == "小白" for c in cards[:2])
    assert len(locked) == 2 and all(c.tier == "菜鸟" and c.reason == "higher_league" for c in locked)
    assert reader.last_locked_tier_reached
    memory = EventColumnMemory()
    memory.remember("trial", top, 0, survey_complete=True)
    scroller = Mock(garage_pages={"garage"}, last_settled=seen, moves={})
    scroller.wait_settled_garage.return_value = seen
    scroller.at_origin.return_value = True
    gateway = Mock()
    gateway.tracker.streak = 2
    detail = _detail_sighting(3, score=4782)
    detail = replace(detail, read=replace(detail.read, facts=dict(detail.facts, tank=4)))
    gateway.look.side_effect = [replace(seen, obs=replace(seen.obs, seq=2, at=.3)), detail]
    tap = Mock(return_value=True)
    p = CarPicker(gateway, Mock(), reader, scroller, TrialCarPolicy("小白", allow_weak=False),
                  tap_fn=tap, column_memory=memory, event_key="trial", fuel_skipped={top.vehicle_id},
                  read_line=number, reread_roi=part)
    result = p.pick()
    assert result.status is PickerStatus.READY and result.candidate == second
    tap.assert_called_once_with(*second.point)
    scroller.step.assert_not_called()


def test_split_ticket_requires_the_same_verified_digit():
    with patch.object(mp_pages, "ticket_cost", return_value=1):
        start = _word("开始俞", w=92, confidence=.5)
        for digit, accepted in [("1", True), ("2", False), ("11", False), ("", False)]:
            obs = _button_frame(start, _word(digit, x=1140, y=632, w=20, h=32), shimmer=False)
            assert ("票券发车" in mp_pages.detail(obs, root=ROOT).controls) is accepted


def test_other_prescribed_car_survives_zero_fuel_and_strict_owned_filter():
    from ma9_agent.engine.car_picker import ScanSummary
    policy = TrialCarPolicy("菜鸟", allow_weak=False)
    other = replace(FIRST, tier="小白", regulated=True, score=3000, max_score=4000)
    dry = replace(other, vehicle_id="dry", title="Dry", fuel=0, score=4000)
    higher = replace(other, vehicle_id="locked", title="Locked", tier="职业", score=4000)
    assert policy.decide((dry, higher, other), ScanSummary(0, True, False, True, 0))[1] == other
    assert not policy.is_eligible(replace(other, regulated=False))


@pytest.mark.parametrize("label", ["开始奇3", "开始11", "开始奇12", "开始甲乙1", "开始元1", "开始円1",
                                   "开始￥1", "开始$1", "开始£1", "开始€1", "开始购买1", "开始奇2"])
def test_price_veto_on_first_frame(label):
    obs = _button_frame(_word(label), shimmer=False)
    with patch.object(mp_pages, "ticket_cost", return_value=1):
        page = mp_pages.detail(obs, root=ROOT, read_part=lambda *_: [_word("开始奇1")])
    assert not page.facts["playable"] and "票券发车" not in page.controls


@pytest.mark.parametrize("cost,label", [(1, "开始奇1"), (2, "开始◇2"), (1, "开始俞！")])
def test_verified_cost_and_green_are_required(cost, label):
    obs = _button_frame(_word(label, confidence=.5), shimmer=False)
    with patch.object(mp_pages, "ticket_cost", return_value=cost):
        assert "票券发车" in mp_pages.detail(obs, root=ROOT).controls
        obs.frame[645:653, 1110:1118] = (245, 125, 15)
        assert "票券发车" not in mp_pages.detail(Observation(2, .5, obs.frame, obs.rows), root=ROOT).controls


@pytest.mark.parametrize("repeat,offer", [(False, False), (True, False), (False, True)])
def test_transient_detail_veto(repeat, offer):
    p = picker([FIRST])
    clean = _detail_sighting(4)
    reason = "currency_guard:price_on_play_button"
    bad = replace(clean, read=replace(clean.read, facts=dict(clean.facts, blocked=reason, playable=False)),
                  risk=RiskReport(Risk.OFFER if offer else Risk.CLEAR))
    p.gateway.look.side_effect = [p.scroller._sight(), bad, replace(bad, obs=replace(bad.obs, seq=5)) if repeat else clean]
    result = p.pick()
    assert result.reason == ("detail_spend_risk" if offer else "detail_blocked:" + reason if repeat else "selected_ready")
    assert p.gateway.look.call_count == (2 if offer else 3)


@pytest.mark.parametrize("flag", ["sandbag_mode", "finish_at_three"])
def test_ranked_three_wins_stops_before_another_race(flag):
    from ma9_agent.gauntlet_daily_fsm import GauntletActionKind as Action, GauntletScreenState, GauntletStepDecision

    opts = {"mode": "race", flag: True}
    assert gauntlet.options(opts) == ("ranked", "race", 1)
    assert gauntlet.finish_at_three(opts)
    assert not gauntlet.finish_at_three({})
    with pytest.raises(ValueError):
        gauntlet.options(dict(opts, event="qualifier"))
    with pytest.raises(ValueError):
        gauntlet.options({flag: 1})
    with pytest.raises(ValueError):
        gauntlet.options(dict(opts, allow_purchase=True))
    ledger = Mock(debit=[5, 4], pending_race=None, results=[dict(outcome="win") for _ in range(2)])
    run = gauntlet._ThreeWinRun(ledger)
    advance = GauntletStepDecision(Action.ADVANCE_BO5_NEXT_RACE, "next", GauntletScreenState.BO5_RACE_RESULT,
                                   starts_race=True, metadata=dict(series_kind="attack", race_slot=4))
    assert run.decision(advance) is advance
    ledger.results.append(dict(outcome="win"))
    stop = run.decision(advance)
    assert stop.terminal and not stop.starts_race and stop.reason == "three_wins_check_finish"
    ledger.close.assert_not_called()


def test_gauntlet_form_sandbag_maps_to_three_wins():
    from ma9_agent.gauntlet_options import resolve_gauntlet_options

    with patch("ma9_agent.gauntlet_options.attachment", return_value={}):
        params = resolve_gauntlet_options(None, dict(mode="sandbag_daily", sandbag_mode=True))
    assert params["finish_at_three"] and params["prefer_sandbagger"]


def test_android_host_sandbag_mode_selects_three_win_runner(tmp_path):
    host = Mock()
    host._stop_fn.return_value = host._probe_live_account_conflict.return_value = False
    host.storage.bundle_root = ROOT
    host.storage.debug_dir = host.storage.data_root = tmp_path
    summary = Mock(status="stop_unranked", stop_reason="unranked", history=[], last_screen="home",
                   blue_tokens_baseline=None, blue_tokens_latest=None, coin_refreshes_used=0)
    with (patch("ma9_agent.mp_workflows._series_catalog"), patch("ma9_agent.engine.host.Host"),
          patch.object(gauntlet, "_prepare_ranked"), patch.object(gauntlet, "_route"),
          patch.object(gauntlet, "_position_index", return_value=(Mock(cars=list(range(5))), "visible")),
          patch.object(gauntlet, "add_td_reserves"), patch.object(gauntlet, "_runner"),
          patch.object(gauntlet, "make_attack_lineup_hook"),
          patch("ma9_agent.gauntlet_daily_fsm.run_gauntlet_daily_loop", return_value=summary) as run):
        result = gauntlet.run_android_gauntlet(host, dict(mode="race", sandbag_mode=True, finish_at_three=False), 0)
    policy = run.call_args.args[1]
    assert policy.mode.value == "sandbag_daily" and policy.prefer_sandbagger and policy.ranked_attack_only
    assert result.report["finish_at_three"] and isinstance(run.call_args.kwargs["mobile_ranked"], gauntlet._ThreeWinRun)
