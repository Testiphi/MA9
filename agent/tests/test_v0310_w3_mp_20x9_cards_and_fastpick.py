"""Wide garage geometry, fuel parsing and bounded daily car selection."""
from dataclasses import replace
import os
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from ma9_agent.engine.car_picker import (
    CardReader, CarPicker, DailyEventCarPolicy, LootCarPolicy, PickerStatus, PolicyAction, ScanSummary,
)
from ma9_agent.engine.loot_host import _CreditSinkPicker, _LootPolicy
from ma9_agent.vehicle_screen import card_roi, detect_cards, fuel_fraction, parse_fuel, read_page
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _cand, _FakeGateway, _FakeReader, _FakeScroller
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1] if ROOT.parent.name == "worktrees" else ROOT / "debug"
LOOT = DEBUG / "v026_dual_qa_20261229/v8_v029_117_63b1c1ef/mumu/loot_010.png"
KTM = "KTM X-Bow GTX"


@pytest.mark.parametrize("width,scale,inset", [(1600, 1, 60), (1600, 1.5, 85), (1680, 1, 85), (1680, 1.5, 60)])
def test_both_rows_first_frame(width, scale, inset):
    frame = np.full((720, width, 3), 24, np.uint8)
    boxes = [(x, y, 438, 219) for y in (216, 447) for x in (97, (width-438)//2, width-458)]
    for x, y, w, h in boxes:
        frame[y:y+h, x:x+w] = 175
        frame[y:y+3, x:x+w] = frame[y+h-3:y+h, x:x+w] = 245
    raw = cv2.resize(frame, None, fx=scale, fy=scale)
    canvas, _ = capture_canvas(raw, safe_inset_left=inset)
    assert detect_cards(canvas) == boxes
    rows = [dict(text=text, confidence=.99, box=card_roi(boxes[0], *roi)) for text, roi in (
        (KTM, (312, 130, 111, 22)), ("65536/7", (30, 185, 95, 30)), ("1,738", (24, 34, 69, 31)))]
    cards = read_page(canvas, rows, [dict(id="ktm", title=KTM, league="D")])
    assert cards[0]["vehicle"]["id"] == "ktm" and cards[0]["fuel"] > 0
    assert all(c["fuel"] is None for c in cards[1:])


def test_clipped_edges_do_not_create_slots():
    frame = np.full((720, 1600, 3), 24, np.uint8)
    for y in (216, 447):
        frame[y:y+219, :420] = frame[y:y+219, -420:] = 175
        frame[y:y+219, 581:1019] = 175
    assert detect_cards(frame) == [(581, 216, 438, 219), (581, 447, 438, 219)]


@pytest.mark.parametrize("text,expected", [
    ("凶7/7", 7), ("区 15 ／ 15", 15), ("65536/7", 65536), ("10/9", 10), ("200/300", 200),
    ("0/7", 0), ("--", 0), ("12:34", 0), ("01:23:45", 0), ("2026/12/31", None), ("2/0", None),
])
def test_slot_fuel(text, expected):
    assert parse_fuel([{"text": text}]) == expected
    if expected:
        assert fuel_fraction(text)[0] == expected


def _scan(swipes=0, history=(), **kwargs):
    return ScanSummary(swipes, swipes == 0, False, False, 0, candidates_seen=history, **kwargs)


def test_onnx_merged_slash_and_empty_pill():
    from test_v0310_w2_global_fuel_invariant import UPLOAD
    photo = UPLOAD / "media_1798688116296_15e424d4.jpg"
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(photo, np.uint8), cv2.IMREAD_COLOR), safe_inset_left=60)
    ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or DEBUG.parent / "assets/resource/model/ocr")
    cards = read_page(frame, ocr(frame), [])
    assert [c["fuel"] for c in cards] == [7, 7, 0, 7]


def test_onnx_loot_first_view():
    raw = cv2.imdecode(np.fromfile(LOOT, np.uint8), cv2.IMREAD_COLOR)
    frame, _ = capture_canvas(raw, safe_inset_left=60)
    ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or DEBUG.parent / "assets/resource/model/ocr")
    reader = CardReader(ROOT, use_loot_templates=True)
    cards = reader.read_visible(frame, ocr(frame), reread_roi=lambda roi: ocr(frame, roi),
                                read_line=lambda roi: ocr(frame, roi, only_rec=True))
    assert len(cards) == 6
    action, target, _ = _LootPolicy(credit_sink_mode=True).decide(cards, _scan())
    assert action is PolicyAction.PICK
    assert (target.title, target.score, target.fuel) == (KTM, 1738, 6)


@pytest.mark.parametrize("policy", [DailyEventCarPolicy(priority_cars=("ktm",)), LootCarPolicy(priority_ids=("ktm",))])
def test_greedy_budget_and_drained_priority(policy):
    prior = _cand("old", "old", 290, score=4100)
    other = _cand("new", "new", 480, score=1700)
    best = _cand("fast", "fast", 750, score=3000)
    ktm = _cand("car1", KTM, 1010, score=1738)
    fast = replace(policy, greedy_after_swipes=1)
    assert fast.decide([other, ktm], _scan())[:2] == (PolicyAction.PICK, ktm)
    assert fast.decide([prior], _scan())[0] is PolicyAction.SCROLL_NEXT
    assert fast.decide([other, best], _scan(1, (prior,)))[:2] == (PolicyAction.PICK, best)
    dry = replace(fast, drained_ids=frozenset({"ktm"}))
    assert dry.decide([other], _scan())[:2] == (PolicyAction.PICK, other)
    assert fast.decide([replace(ktm, fuel=0), best], _scan())[:2] == (PolicyAction.PICK, best)
    assert fast.decide([], _scan(1, (prior,)))[0] is PolicyAction.SCROLL_NEXT
    assert policy.decide([other], _scan())[0] is PolicyAction.SCROLL_NEXT


def test_fast_path_keeps_filters_and_slot_order():
    car = _cand("car1", KTM, 400, score=1738)
    policy = DailyEventCarPolicy(greedy_after_swipes=0)
    for change in (dict(fuel=0), dict(uncertain=True), dict(playable=False)):
        assert policy.decide([replace(car, **change)], _scan())[0] is not PolicyAction.PICK
    for restriction in (dict(min_score=1800), dict(required_keys=frozenset({"other"})),
                        dict(priority_cars=("leaf",), allow_any_fallback=False), dict(slot_order=(2,))):
        assert replace(policy, **restriction).decide([replace(car, slot=1)], _scan())[0] is not PolicyAction.PICK


@pytest.mark.parametrize("budget", [0, 1])
def test_picker_never_rewinds_for_a_stronger_previous_car(budget):
    pages = [(np.full((720, 1280, 3), 50+i, np.uint8),
              [_cand(f"c{i}", f"car{i}", 350, score=3500-i)]) for i in range(3)]
    scroller = _FakeScroller(pages)
    gateway = _FakeGateway(scroller)
    policy = _LootPolicy(credit_sink_mode=True, greedy_after_swipes=budget)

    def tap(x, y):
        gateway.in_detail = True
        return True

    picker = _CreditSinkPicker(gateway, Mock(), _FakeReader(scroller), scroller, policy, tap_fn=tap)
    result = picker.pick()
    assert result.status is PickerStatus.READY and result.candidate.vehicle_id == f"c{budget}"
    assert scroller.steps == ["next"] * budget
