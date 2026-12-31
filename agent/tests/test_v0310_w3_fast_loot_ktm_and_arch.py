"""Exercise loot through the chart, the real picker, and the Solo size caps."""
import ast
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from engine_kit import Rig
from ma9_agent.engine.car_picker import CarPicker, LootCarPolicy, PickerStatus
from ma9_agent.engine.loot_fastpick import LootPicker
from ma9_agent.engine.loot_host import _LootCards, _LootPolicy
from ma9_agent.screen_evidence import Evidence
from test_car_picker_column_memory import _FakeGateway, _FakeReader, _FakeScroller, _cand
from test_loot_fast_path import RoundReplay, word

ROOT = Path(__file__).resolve().parents[2]


class Replay(RoundReplay):
    """Count the pixels submitted to batch OCR after the garage arrival frame."""

    def __init__(self, rig):
        self.pixels = []
        super().__init__(rig)
        self.loot.host.journal = rig.journal

    def batch(self, frame, rects):
        if self.stage in ("garage", "detail"):
            self.pixels.append(sum((r-l)*(b-t) for l, t, r, b in rects))
        return super().batch(frame, rects)


def card(name="KTM X-BOW GTX", fuel=6, score=1738, x=400):
    return replace(_cand(name, name, x, score=score, fuel=fuel), tier="D", stars=None, max_stars=None)


def read_anonymous(fuel, extra=()):
    frame = np.zeros((720, 1280, 3), np.uint8)
    rows = [word("1,738/1,992", 230, 243, 125), word(fuel, 231, 390, 50), *extra]
    ev = Evidence.for_frame(rows, frame)
    reader = _LootCards(ROOT, use_loot_templates=True)
    return reader._candidates(frame, ev, [{"card": (200, 200, 454, 227)}], {}, lambda _: "", 0)[0]


@pytest.mark.parametrize("named", [True, False])
def test_first_view_to_verified_start(named):
    rig = Rig([])
    try:
        game = Replay(rig)
        target = card() if named else read_anonymous("6/6")
        assert target.playable and target.score == 1738
        assert bool(target.title) == named
        game.loot._card_reader.read_visible.return_value = (target,)
        out = game.job.run()
        assert out.result == "round", rig.events[-6:]
        assert game.picked.detail_sighting.facts["zero_ticket_verified"]
        assert game.picked.summary.swipes == game.picked.summary.rewinds == 0
        assert [t[0] for t in game.taps].count("detail") == 1
        assert [kind for page, kind, _ in game.reads if page == "detail"] == ["roi", "roi"]
        assert [kind for page, kind, _ in game.reads if page == "garage"] == ["roi"]
        # dd081184 on the same replay after arrival: garage ROI, full detail, detail ROI.
        old_pixels = 520125 + 1280 * 720 + 234534
        assert len(game.pixels) == 3 and sum(game.pixels[1:]) <= .40 * old_pixels
        assert game.taps[2][1] == game.picked.detail_sighting.obs.seq + 1
    finally:
        rig.close()


@pytest.mark.parametrize("change", ["identical", "motion", "price", "stale"])
def test_loot_zero_handoff_needs_an_independent_current_capture(change):
    class LiveReplay(Replay):
        def capture(self):
            frame = super().capture().copy()
            if self.stage == "detail" and self.picked:
                if change == "motion":
                    frame[0, 0, 0] ^= 1
                elif change == "price":
                    frame[635:656, 1094:1108] = (240, 128, 20)
                elif change == "stale":
                    self.rig.clock.sleep(.31)
            return frame

    rig = Rig([])
    try:
        game = LiveReplay(rig)
        game.host = game.loot.host
        game.host.root, game.host.read_line = ROOT, Mock(return_value=[])
        game.loot._card_reader.read_visible.return_value = (card(),)
        out = game.job.run()
        detail = [mode for page, mode, _ in game.reads if page == "detail"]
        starts = [seq for stage, seq, *_ in game.taps if stage == "detail"]
        if change == "price":
            assert len(detail) >= 2 and not starts and not rig.ledger.entries
            game.cycle.authorize_loot.assert_not_called()
        else:
            assert out.result == "round" and starts == [game.picked.detail_sighting.obs.seq + 1]
            assert detail == ["roi"] * (1 if change == "identical" else 2)
            game.cycle.authorize_loot.assert_called_once()
    finally:
        rig.close()


def test_anonymous_cards_require_consistent_fuel_score_and_unlocked_face():
    for fuel in ("0/6", "?", "1/0", "2026/12/31", "2026/12"):
        assert not read_anonymous(fuel).playable
    for fuel in ("1/1", "7/7", "8/6", "9/9", "15/15", "65535/7", "65536/7", "100/300"):
        car = read_anonymous(fuel)
        assert car.playable and (car.fuel, car.capacity) == tuple(map(int, fuel.split("/")))
    assert not read_anonymous("6/6", [word("解锁", 325, 300)]).playable
    assert not read_anonymous("6/6", [word("0/6", 231, 390, 50)]).playable
    candidate = read_anonymous("6/6")
    assert not _LootPolicy().matches_recheck(candidate, replace(candidate, score=1900))
    assert not _LootPolicy(required_keys=frozenset({"ktm"})).is_eligible(candidate)


def pick(picker_type, policy, pages):
    scroll = _FakeScroller([(np.full((720, 1280, 3), 40+i, np.uint8), cards)
                            for i, cards in enumerate(pages)])
    gate = _FakeGateway(scroll)
    reader = _FakeReader(scroll)
    reader.read_visible = Mock(wraps=reader.read_visible)

    def tap(*_):
        gate.in_detail = True
        return True

    picked = picker_type(gate, Mock(), reader, scroll, policy, tap_fn=tap).pick()
    return picked, scroll, reader.read_visible.call_count


def test_off_priority_card_avoids_two_pages_out_and_back():
    visible = replace(card("catalog-id"), title=None)
    pages = [[visible]] + [[card(str(i), 0)] for i in range(3)]
    old, rewind, old_reads = pick(CarPicker, LootCarPolicy(priority_swipes=2), pages)
    new, forward, reads = pick(LootPicker, _LootPolicy(), pages)
    assert old.status == new.status == PickerStatus.READY and old.candidate == new.candidate
    assert rewind.steps == ["next", "next", "prev", "prev"]
    assert not forward.steps and not forward.origin_calls
    assert reads <= old_reads * .40


def test_swipe_limit_does_not_manufacture_a_dry_garage():
    pages = [[card(str(i), 0)] for i in range(16)] + [[card()]]
    result, scroll, _ = pick(LootPicker, _LootPolicy(credit_sink_mode=True), pages)
    assert scroll.steps == ["next", "next"]
    assert result.status == PickerStatus.UNSURE
    pages[2] = [replace(card("fallback"), tier="B")]
    result, scroll, _ = pick(LootPicker, _LootPolicy(allow_cross_grade=True), pages)
    assert result.status == PickerStatus.READY and result.candidate.tier == "B"
    assert scroll.steps == ["next", "next"]


@pytest.mark.parametrize("name", ["KTM X-BOW GTX", None])
def test_seventh_round_skips_stale_fuel_until_refill(name):
    rig = Rig([])
    try:
        game = Replay(rig)
        game.loot.options = {"cars": ["ktm"], "credit_sink_mode": True}
        for i in range(8):
            if i == 7:
                rig.clock.sleep(301)
            game.stage, game.observer.seq = "hub", 0
            # Round seven can still show the stale 1/6 fraction for the exhausted car.
            first = card(name, max(1, 6-i))
            other = replace(card("other", 4, 2400, 820), tier="B")
            game.loot._card_reader.read_visible.return_value = (first, other)
            out = game.job.run()
            assert out.result == "round", rig.events[-6:]
            picked = game.picked
            assert picked.candidate == (other if i == 6 else first)
            assert picked.summary.swipes == picked.summary.rewinds == 0
            game.loot.on_settled({"selection": picked.facts, "detail": {"fuel": picked.candidate.fuel}})
    finally:
        rig.close()


def test_solo_architecture():
    limits = dict(loot_flow=540, daily_event_flow=550, daily_event_host=550, gallery_navigation=550,
                  loot_fastpick=580, gallery_claim_helpers=550, daily_event_flow_helpers=550,
                  daily_event_host_helpers=550, loot_host=580, loot_cycle_bridge=580, hunt_session=580)
    for module, cap in limits.items():
        source = (ROOT / "agent/ma9_agent/engine" / (module + ".py")).read_text("utf-8")
        assert len(source.splitlines()) <= cap, module
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                limit = 75 if node.name == "run_android_daily_event_task" else 90
                assert node.end_lineno - node.lineno + 1 <= limit, (module, node.name)
