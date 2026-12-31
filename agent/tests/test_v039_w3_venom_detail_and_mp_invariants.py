"""Wave 3 production OCR replay and multiplayer recovery invariants."""
from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from ma9_agent.engine import mp_flow as flow, mp_pages
from ma9_agent.engine.car_picker import (
    CarCandidate, CarPicker, PickerStatus, ScanSummary, TrialCardReader, TrialCarPolicy, candidate_keys,
)
from ma9_agent.engine.cycle_bridge import _fuel_deadline
from ma9_agent.engine.evidence import Observation, Risk, RiskReport
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.trial_selection import _trial_availability
from ma9_agent.mp_classic_screen import _parse_fuel_pair
from ma9_agent.viewport import capture_canvas
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT / "debug" if (ROOT / "debug/codex_pipeline").is_dir() else ROOT.parents[1]
UPLOAD = Path(os.getenv("MA9_W3_IMAGES") or Path.home() / ".gemini/antigravity/brain" /
              "c00d57bb-82cc-4296-9465-d3e215d37bcb/.user_uploaded")
VENOM = UPLOAD / "media_1798684390045_606c925c.jpg"
RECEIPT = UPLOAD / "media_1798682422156_579cf9b7.jpg"
GARAGE = UPLOAD / "media_1798682483945_5b0e9fdc.jpg"
CUP = DEBUG / "codex_pipeline/runs/v039_wave1/mumu_live_stall_05.png"


@pytest.fixture(scope="module")
def replay():
    ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or DEBUG.parent / "assets/resource/model/ocr")
    line = lambda frame, roi, **kw: ocr(frame, roi, only_rec=True, **kw)
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_part=ocr, read_line=line)

    def read(path, size=None):
        if not path.is_file():
            pytest.skip(f"Missing local replay {path.name}")
        raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if size:
            raw = cv2.resize(raw, size)
        frame, _ = capture_canvas(raw)
        return catalog.read(Observation(1, 0., frame, tuple(ocr(frame))))

    return read


@pytest.mark.parametrize("size", [None, (2400, 1080), (1600, 720)])
def test_venom_trial_detail_to_start(replay, size):
    seen = replay(VENOM, size)
    assert seen.obs.frame.shape[:2] == (720, 1600)
    assert seen.page == "detail" and seen.risk.level == Risk.CLEAR
    assert seen.facts["playable"] and seen.facts["start_lit"] and "发车" in seen.read.controls
    assert (seen.facts["score"], seen.facts["fuel"], seen.facts["tank"]) == (4963, 7, 7)
    assert seen.facts["touchdrive"] and not seen.facts["blocked"]
    candidate = CarCandidate("venom", "Hennessey VENOM GT", 4963, 4963, 7, 7, 6, 6, (900, 500),
                             (800, 430, 454, 227), True, False, "ready", tier="菜鸟", regulated=True)
    gateway = Mock()
    gateway.tracker.streak = 2
    gateway.look.side_effect = [replace(seen, page="menu"), seen]
    picker = CarPicker(gateway, Mock(), Mock(), Mock(garage_pages={"garage"}), TrialCarPolicy("菜鸟"), tap_fn=Mock())
    result = picker._confirm_detail_landing(candidate, ScanSummary(0, True, True, True, 0))
    assert result.status is PickerStatus.READY, result
    memo = flow.Round(Mock(), flow.Goal(), series=flow.Event.TRIAL.value)
    memo.selection = flow.Selection(flow.Choice.READY, result.reason, result.car.score, result.facts, car=result.car)
    press = flow.at_detail(SimpleNamespace(memo=memo, purse=Mock()), seen)
    assert press.control == "发车" and press.effect is Effect.START_RACE
    assert press.facts["price"] == 0 and press.facts["free_play_verified"]
    assert picker.policy.detail_facts(replace(candidate, score=1963), result.car) is None
    assert picker.policy.detail_facts(replace(candidate, capacity=8), result.car) is None


def test_berlinetta_stall(replay):
    seen = replay(CUP)
    assert seen.page == "detail" and seen.risk.level == Risk.CLEAR
    assert (seen.facts["fuel"], seen.facts["tank"], seen.facts["price"], seen.facts["tickets"]) == (5, 5, 1, 6)
    assert seen.facts["playable"] and seen.facts["touchdrive"] and "票券发车" in seen.read.controls


def test_import_parts_never_garage(replay):
    seen = replay(RECEIPT)
    assert "进口零件" in seen.obs.text and mp_pages.garage(seen.obs) is None
    assert seen.page == "receipt" and "继续" in seen.read.controls, seen.note
    with patch.object(mp_pages, "selected_league", return_value=Mock(label="青铜")):
        assert mp_pages.garage(replace(seen.obs, rows=())) is None


@pytest.mark.parametrize("cap", [7, 8, 9, 10, 12, 13, 15])
def test_tank_capacity(cap):
    for cur in [0, 1, cap, cap+1, 65535, 65536]:
        assert _parse_fuel_pair([{"text": f"{cur}/{cap}"}]) == (cur, cap)
    assert _parse_fuel_pair([{"text": "10/16"}]) == (10, 16)
    for text in ["0/0", "2026/1/1", "7/7/12", "比分7/7", "717"]:
        assert _parse_fuel_pair([{"text": text}]) == (None, None)


def test_speed_integer_only_in_speed_row(replay):
    obs = replay(VENOM).obs
    for number in ("150", "395", "600", "149", "601"):
        rows = tuple(dict(w, text=number) if w["text"] in ("468,4", "468.4") else w for w in obs.rows)
        figures = mp_pages._figures(replace(obs, rows=rows))
        assert figures == ((number, "78.54", "47.88", "46.91") if 150 <= int(number) <= 600 else None)
    rows = tuple(dict(w, text="395") if w["text"] == "78.54" else w for w in obs.rows)
    assert mp_pages._figures(replace(obs, rows=rows)) is None


@pytest.mark.parametrize("series", [flow.CLASSIC, flow.Event.TRIAL.value])
def test_initial_and_failed_detail_return_once(series, replay):
    memo = flow.Round(SimpleNamespace(), flow.Goal(), series=series, lobby={"league": "菜鸟"})
    run = SimpleNamespace(memo=memo, inputs=0, launched=False, permit=None, log=Mock())
    seen = replay(VENOM)
    for state in ("approach", "lobby"):
        back = flow.STATES[state].on["detail"](run, seen)
        assert (back.control, back.effect) == ("返回", Effect.BACK)
    with patch.object(flow, "pick_car", return_value=flow.Selection(flow.Choice.UNSURE, "detail_identity_mismatch")):
        assert flow.choose(run) == flow.Go("approach")
        assert isinstance(flow.choose(run), flow.Fail)


@pytest.mark.parametrize("message", ["购买传奇通行证", "购买赛季通行证"])
def test_crown_restriction_excluded_before_dry_verdict(replay, message):
    seen = replay(GARAGE)
    assert seen.page == "garage" and seen.facts["trial_garage"]
    reader = TrialCardReader(ROOT, player_league="小白")
    crown, top, *locked = reader.read_visible(seen.obs.frame, seen.obs.rows)
    assert crown.score == 4782 and top.score == 4821 and crown.regulated
    dry = replace(top, fuel=0, playable=False, reason="no_fuel")
    reader.read_visible = Mock(return_value=(crown, dry, *locked))
    scroller = Mock(garage_pages={"garage"}, last_settled=seen, moves={})
    scroller.wait_settled_garage.return_value = seen
    scroller.at_origin.return_value = True
    gateway, tap, pages = Mock(), Mock(return_value=True), []
    gateway.press.return_value.dispatched = True
    rows = (dict(text=message, confidence=.99, box=[400, 80, 250, 50]),)
    popup = replace(seen, page="purchase", obs=replace(seen.obs, seq=3, rows=rows), risk=RiskReport(Risk.OFFER),
                    spec=replace(seen.spec, hazard=True), read=replace(seen.read, controls={"X": Mock()}))
    gateway.look.side_effect = [replace(seen, obs=replace(seen.obs, seq=2)), popup, seen]
    picker = CarPicker(gateway, Mock(), reader, scroller, TrialCarPolicy("小白"), tap_fn=tap, on_page=pages.append)
    result = picker.pick()
    assert result.status is PickerStatus.EMPTY and result.reason == "event_no_available_car"
    assert candidate_keys(crown) <= picker.blocked_skipped
    tap.assert_called_once_with(*crown.point)
    gateway.press.assert_called_once_with("X", Effect.DISMISS)
    verdict = _trial_availability("小白", result, pages)
    assert verdict.kind == "confirmed_no_fuel" and verdict.wait_eligible
    base = dict(facts=dict(phase=result.reason), terminal="empty", mode="race", event="trial",
                starts_sent=0, completed_runs=0)
    assert _fuel_deadline(base, {}, verdict.to_dict(), 1)
    assert picker.policy.pass_exit("purchase", "购买蓝币", {"X": Mock()}) is None
    assert picker.policy.pass_exit("purchase", message, {"购买": Mock()}) is None


def test_split_thousands_requires_independent_exact_score(replay):
    obs = replay(VENOM).obs
    assert mp_pages._score(obs, lambda *_: []) is None
    for label in ("4,962", "1,963", "963"):
        wrong = dict(text=label, confidence=.99, box=[1170, 132, 108, 35])
        assert mp_pages._score(obs, lambda *_: [wrong]) is None


def test_trial_positive_fractions_include_overflow(replay):
    seen = replay(GARAGE)
    reader = TrialCardReader(ROOT, player_league="小白")
    for label in ("7/7", "10/10", "12/12", "13/13", "14/15", "0/15", "16/15", "16/16", "65536/7", "0/7"):
        rows = tuple(dict(w, text=label) if w["text"] == "4/4" else w for w in seen.obs.rows)
        card = reader.read_visible(seen.obs.frame, rows)[0]
        cur, cap = map(int, label.split("/"))
        assert card.playable is (cur > 0)
        assert (card.fuel, card.capacity) == (min(cur, cap), cap)
        assert card.reason == ("ready" if cur else "no_fuel")


def test_detail_retry_never_replays_a_pending_start():
    memo = flow.Round(Mock(), flow.Goal(), lobby={"league": "青铜"})
    run = SimpleNamespace(memo=memo, launched=False, permit=object(), log=Mock())
    with patch.object(flow, "pick_car", return_value=flow.Selection(flow.Choice.UNSURE, "car_not_ready")):
        assert isinstance(flow.choose(run), flow.Fail)
        run.permit = None
        with patch.object(flow, "pick_car", return_value=flow.Selection(flow.Choice.UNSURE, "detail_blocked:price")):
            assert isinstance(flow.choose(run), flow.Fail)
        assert flow.choose(run) == flow.Go("approach")
