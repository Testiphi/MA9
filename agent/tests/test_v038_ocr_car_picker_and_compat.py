"""Real garage OCR plus deterministic, offline picker transitions. No device input."""
from dataclasses import replace
import os
from pathlib import Path
from unittest.mock import Mock, patch, call

import cv2
import numpy as np
import pytest

from ma9_agent.engine import menu_evidence, mp_pages
from ma9_agent.engine.car_picker import CarPicker, DailyEventCarPolicy, EventColumnMemory, PickerStatus
from ma9_agent.engine.car_picker.card_reader import CardReader, _read_card_fuel
from ma9_agent.engine.car_picker.picker import picker_diagnostics
from ma9_agent.engine.car_picker.trial_vision import detect_trial_cards
from ma9_agent.engine.evidence import Observation, Risk, RiskReport
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.recovery import Fault
from ma9_agent.mp_card_screen import scan_mp_viewport
from ma9_agent.mp_classic_screen import league_tab_point
from ma9_agent.screen_evidence import Evidence
from ma9_agent.vehicle_screen import column_pitch, detect_cards, visible_card_boxes
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _cand, _detail_sighting, _FakeReader, _FakeScroller, _garage_sighting
from test_v036_mp_fuel_and_probes import _button_frame, _word

ROOT = Path(__file__).resolve().parents[2]
FIRST, SECOND = _cand("a", "Alpha", 360), _cand("b", "Beta", 820)


def picker(cards, *, memory=None):
    scroller = _FakeScroller([(np.full((720, 1280, 3), 50, np.uint8), cards)])
    gateway = Mock()
    gateway.tracker.last = None
    gateway.tracker.streak = 2
    gateway.press.return_value.dispatched = True
    policy = DailyEventCarPolicy(priority_cars=tuple(c.title for c in cards), strict_priority_order=False)
    from engine_kit import VirtualClock
    return CarPicker(gateway, VirtualClock(), _FakeReader(scroller), scroller, policy,
                     tap_fn=Mock(return_value=True), journal=Mock(), column_memory=memory, event_key="event")


@pytest.mark.parametrize("label,expected", [("6/6", 6), ("0／6", 0)])
def test_dark_or_misleading_pill(label, expected):
    frame = np.zeros((720, 1280, 3), np.uint8)
    box = (120, 194, 454, 227)
    if expected == 0:
        frame[378:414, 130:202] = (10, 240, 180)
    row = _word(label, 145, 384, 44, 24, .93)
    ev = Evidence.for_frame([row], frame)
    assert _read_card_fuel(ev, frame, box, Mock(side_effect=AssertionError)) == ((expected, 6), False)
    weak = Evidence.for_frame([dict(row, confidence=.74)], frame)
    assert _read_card_fuel(weak, frame, box, lambda _: label) == ((expected, 6), False)
    assert _read_card_fuel(weak, frame, box, lambda _: "1/6") == (None, True)
    assert _read_card_fuel(weak, frame, box, lambda _: "") == (None, True)
    conflict = Evidence.for_frame([row, dict(row, text="1/6")], frame)
    assert _read_card_fuel(conflict, frame, box, lambda _: label) == (None, True)
    with patch("ma9_agent.mp_card_screen._detect_visible_card_boxes", return_value=[(*box, True)]):
        card, = scan_mp_viewport(frame, ocr_words=[row])["cards"]
        assert card.fuel_status == ("HAS_OIL" if expected else "NO_OIL")


@pytest.mark.parametrize("width,height,top", [(412, 215, 184), (454, 227, 195), (465, 233, 437), (472, 238, 445)])
def test_grid_edges(width, height, top):
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[top:top+height, 80:80+width] = 170
    assert detect_trial_cards(frame) == [(80, top, width, height)]


def test_ultrawide_and_glint():
    frame, layout = capture_canvas(np.zeros((720, 1680, 3), np.uint8), safe_inset_left=70)
    assert layout.safe_inset_left > 0
    with patch("ma9_agent.td_hud_ultrawide.ultrawide_shield_centers", return_value=tuple(range(610, 1150, 60))):
        assert league_tab_point(frame, 2) == (730, 152)
    with patch("ma9_agent.td_hud_ultrawide.ultrawide_shield_centers", return_value=(600,)):
        assert 0 < league_tab_point(frame, 2)[0] < frame.shape[1]
    obs = _button_frame(_word("开始"), shimmer=False)
    obs.frame[640, 1040] = (250, 120, 10)
    assert mp_pages.detail(obs, root=ROOT).facts["playable"]
    obs.frame[640:658, 1040:1060] = (250, 120, 10)
    assert not mp_pages.detail(replace(obs), root=ROOT).facts["playable"]


@pytest.mark.parametrize("next_car", [True, False])
def test_one_retap_then_skip(next_car):
    p = picker([FIRST, SECOND] if next_car else [FIRST])
    garage = [p.scroller._sight() for _ in range(11)]
    p.gateway.look.side_effect = [*garage, _detail_sighting(30)]
    result = p.pick()
    assert p.tap_fn.call_args_list == [call(*FIRST.point)]*2 + ([call(*SECOND.point)] if next_car else [])
    assert "alpha" in p.tap_skipped and not p.fuel_skipped
    if next_car:
        assert result.status == PickerStatus.READY and result.candidate == SECOND
    else:
        assert (result.status, result.reason) == (PickerStatus.UNSURE, "car_not_ready")
    p.gateway.press.assert_not_called()


@pytest.mark.parametrize("lock", [False, True])
def test_clean_repeated_detail_back(lock):
    memory = EventColumnMemory()
    p = picker([FIRST, SECOND] if lock else [FIRST], memory=memory)
    dry = _detail_sighting(5, fuel=0)
    dry.facts.update(blocked=lock, playable=False)
    p.gateway.look.side_effect = [p.scroller._sight(), dry, replace(dry, obs=replace(dry.obs, seq=6)),
                                  p.scroller._sight(), p.scroller._sight(), p.scroller._sight(), _detail_sighting(8)]
    result = p.pick()
    p.gateway.press.assert_called_once_with("返回", Effect.BACK)
    if lock:
        assert result.candidate == SECOND and "alpha" in p.blocked_skipped
        assert "alpha" not in p.fuel_skipped
    else:
        assert (result.status, result.reason) == (PickerStatus.EMPTY, "no_car_with_fuel")
        assert "alpha" in p.fuel_skipped and "alpha" in memory.cooling("event")
        assert result.facts["picker_counts"]["no_fuel_count"] == 1


@pytest.mark.parametrize("risk", [Risk.OFFER, Risk.DIALOG])
def test_spending_preempts_back_and_retry(risk):
    p = picker([FIRST])
    dry = _detail_sighting(3, fuel=0)
    p.gateway.look.side_effect = [p.scroller._sight(), dry, replace(dry, risk=RiskReport(risk))]
    assert p.pick().fault == Fault.SPENDING
    assert not p.fuel_skipped
    p.gateway.press.assert_not_called()
    p.tap_fn.assert_called_once()


def test_shared_contact_guard_and_logging(monkeypatch):
    p = picker([FIRST])
    p.gateway.look.return_value = p.scroller._sight()
    guard = Mock(return_value=True)
    monkeypatch.setattr(menu_evidence, "vehicle_card_tap_risk", guard, raising=False)
    assert p.pick().reason == "car_not_ready"
    guard.assert_called_once_with(p.gateway.look.return_value, FIRST, FIRST.point, size=(90, 56))
    p.tap_fn.assert_not_called()
    assert not any(c.kwargs.get("action") == "pick" for c in p.journal.call_args_list)
    for reason in ("seeking_target", "seeking_priority", "scan_next", "survey_highest", "trial_survey"):
        assert picker_diagnostics(reason)["reason"] == reason


def test_back_budget_and_hazard():
    cars = [_cand(str(i), f"Car{i}", 180+210*i) for i in range(5)]
    p = picker(cars)
    sequence = []
    for i in range(5):
        if i:
            sequence.extend([p.scroller._sight(), p.scroller._sight()])
        sequence.extend([p.scroller._sight(), _detail_sighting(i*3+2, fuel=0), _detail_sighting(i*3+3, fuel=0)])
    p.gateway.look.side_effect = sequence
    assert p.pick().reason == "fuel_skip_budget"
    assert p.gateway.press.call_args_list == [call("返回", Effect.BACK)]*4
    p = picker([FIRST])
    dry = _detail_sighting(3, fuel=0)
    p.gateway.look.side_effect = [p.scroller._sight(), dry, replace(dry, spec=replace(dry.spec, hazard=True))]
    assert p.pick().fault == Fault.SPENDING
    p.gateway.press.assert_not_called()


@pytest.mark.parametrize("label", ["购买", "锁定", "解锁", "补油", "￥50"])
def test_card_veto_outside_contact(label):
    p = picker([FIRST])
    seen = p.scroller._sight()
    p.gateway.look.return_value = replace(seen, obs=replace(seen.obs, rows=(_word(label, 453, 243, 40, 20),)))
    assert p.pick().status == PickerStatus.UNSURE
    p.tap_fn.assert_not_called()


def test_card_overlay_and_local_button_guard(monkeypatch):
    p = picker([FIRST])
    p.gateway.look.return_value = p.scroller._sight()
    with patch("ma9_agent.engine.car_picker.scroll_driver.capture_overlay", return_value=(440, 240, 490, 270)):
        assert p.pick().status == PickerStatus.UNSURE
    guard = Mock(return_value=False)
    monkeypatch.setattr(menu_evidence, "vehicle_card_tap_risk", guard, raising=False)
    with patch("ma9_agent.engine.car_picker.picker.button_risk", return_value=True):
        assert p.pick().status == PickerStatus.UNSURE
    guard.assert_not_called()
    p.tap_fn.assert_not_called()


def test_onnx_mumu_choice_car():
    debug = ROOT / "debug" if (ROOT / "debug/codex_pipeline").is_dir() else ROOT.parents[1]
    path = debug / "codex_pipeline/runs/v037_wave1/mumu_v038_choice_car_not_ready_lead.png"
    if not path.is_file():
        pytest.skip("Missing local MuMu capture")
    from tools.replay_android_ocr import AndroidReplayOcr
    from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY

    ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or debug.parent / "assets/resource/model/ocr")
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR))
    rows = tuple(ocr(frame))
    catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_part=ocr,
        read_line=lambda f, roi, **kw: ocr(f, roi, only_rec=True, **kw))
    seen = catalog.read(Observation(1, 0., frame, rows))
    assert seen.page in {"daily_event_garage", "loot_garage", "garage"}
    boxes = detect_cards(frame)
    assert len(boxes) == 4 and all(b[2:] == (465, 233) for b in boxes)
    assert column_pitch(boxes) == 475 and [b[:4] for b in visible_card_boxes(frame)] == boxes
    reader = CardReader(ROOT, event_grid=True)
    local = lambda roi: ocr(frame, roi)
    line = lambda roi: ocr(frame, roi, only_rec=True)
    cards = reader.read_visible(frame, rows, reread_roi=local, read_line=line)
    by_title = {c.title: c for c in cards}
    for name in ("Lotus Emeya", "Porsche 911 Carrera RS 3.8"):
        c = by_title[name]
        assert c.box[0] < 0 and not c.playable and c.reason == "locked_or_upgrade" and c.slot is None
    for name in ("Lotus Emira", "Praga R1"):
        c = by_title[name]
        assert c.playable and (c.fuel, c.capacity) == (6, 6)
    target = by_title["Lotus Emira"]
    yellow = frame.copy()
    x, y, _, _ = target.box
    yellow[y+2:y+30, x+4:x+200] = (0, 240, 235)
    assert next(c for c in reader.read_visible(yellow, rows) if c.title == target.title).playable
    missing = tuple(w for w in rows if w["text"] != "6/6")
    assert next(c for c in reader.read_visible(frame, missing) if c.title == target.title).reason == "locked_or_upgrade"
    locked = (*rows, _word("锁定", x+120, y+40, 50, 24))
    assert next(c for c in reader.read_visible(frame, locked) if c.title == target.title).reason == "locked_or_upgrade"
    p = picker([target])
    p.reader, p.reread_roi, p.read_line = reader, local, line
    p.scroller.garage_pages = {seen.page}
    p.scroller.ensure_origin = Mock(return_value=(seen, True))
    p.gateway.look.side_effect = [catalog.read(Observation(2, .2, frame, rows)),
                                  _detail_sighting(3, score=target.score, fuel=6)]
    assert p.pick().status == PickerStatus.READY
    p.tap_fn.assert_called_once_with(*target.point)
