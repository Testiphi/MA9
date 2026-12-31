"""Offline Android jobs with real navigation, accounting and virtual game screens."""
from dataclasses import replace
import os
from pathlib import Path
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from engine_kit import Screen, VirtualClock
from ma9_agent.android_host import AndroidTaskResult
from ma9_agent.engine import bridge, daily_event_host as daily, gallery_navigation as gallery
from ma9_agent.engine.car_picker import PickerResult, PickerStatus
from ma9_agent.engine.daily_event_pages import HuntEntry
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.loot_cycle_bridge import run_android_loot_task
from ma9_agent.engine.loot_flow import reward_notice_controls
from ma9_agent.engine.loot_host import _CreditSinkPicker, _LootPolicy
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import capture_canvas
from test_car_picker_column_memory import _cand, _FakeGateway, _FakeReader, _FakeScroller
from test_daily_event_ticket_refill import Scenario
from test_loot_accounting_path import ScriptedLoot
from tools.replay_android_ocr import AndroidReplayOcr


@pytest.mark.parametrize("mode,control", [("daily.loot", "仍然挑战"), ("daily.hunt", "关闭")])
def test_reward_prompt_is_verified_by_catalog_and_gateway(mode, control):
    frame = np.full((720, 1280, 3), 24, np.uint8)
    rows = [dict(text=text, box=box, confidence=.99) for text, box in (
        ("目前没有更多可获得奖励", [450, 300, 360, 38]),
        ("取消", [410, 495, 110, 44]), ("仍然挑战", [740, 495, 140, 44]))]
    catalog = DEFAULT_REGISTRY.catalog_for((mode,), root=Path(__file__).resolve().parents[2])
    clock, tap = VirtualClock(), Mock(return_value=True)
    observer = Observer(lambda: (clock.sleep(.2), frame)[1], lambda _: rows, catalog, clock, lambda: False)
    gateway = Gateway(observer, tap, StartLedger(None, clock.wall))
    original = observer.catalog.pages["purchase"]
    with reward_notice_controls(observer.catalog):
        assert gateway.look(force_ocr=True).page == "notice"
        assert gateway.press(control, Effect.DISMISS).verdict is Verdict.SENT
        tap.assert_called_once()
        assert (tap.call_args.args[0] > 700) == (mode == "daily.loot")
        for price in ("确认购买", "50蓝币", "¥6"):
            extra = dict(text=price, box=[610, 370, 110, 32], confidence=.99)
            assert observer.catalog.read(Observation(5, 2., frame, (*rows, extra))).page != "notice"
    assert observer.catalog.pages["purchase"] is original


def test_onnx_adjacent_hunt_preview_rechecks_second_heading():
    root = Path(__file__).resolve().parents[2]
    samples = root.parents[1] / "v026_dual_qa_20261229/v2_proactive_matrix_mumu/repro_samples/hunt"
    models = Path(os.getenv("MA9_OCR_MODELS", root / "assets/resource/model/ocr"))
    if not samples.is_dir() or not (models / "det.onnx").is_file():
        pytest.skip("Local dual-hunt captures or OCR models unavailable")
    ocr = AndroidReplayOcr(models)
    catalog = DEFAULT_REGISTRY.catalog_for(("daily.hunt",), root=root)
    host = Mock(root=root, data_root=root, read_line=None, read_part=None)
    port = daily.DailyEventHost(host, Mock(bundle={}), mode_key="daily.hunt", event_arg="hunt")

    def capture(name, seq):
        raw = cv2.imdecode(np.fromfile(samples / f"{name}.png", np.uint8), cv2.IMREAD_COLOR)
        frame, _ = capture_canvas(raw)
        return catalog.read(Observation(seq, float(seq), frame, tuple(ocr(frame))))

    first = capture("hunt_current", 1)
    title = port._match_gallery_entry(first.obs).title
    assert title == "Lamborghini Miura Concept"
    port.hunt_rotation.completed_hunt_keys.add(gallery.hunt_key(title, first.obs, gallery=True))
    host.gateway.look.side_effect = [first, capture("hunt_next", 2), capture("hunt_next", 3)]
    assert port.seek_gallery() and not port.hunt_session.title
    x, y = host.tap.call_args.args
    assert abs(x - 400) < 35 and 540 < y < 620
    assert port.seek_gallery() and port.hunt_session.title == "Nissan Z GT4"
    assert host.tap.call_count == 2 and host.tap.call_args.args[1] > 620


def test_preview_uses_strip_position_after_scroll_and_resets_for_a_new_sweep():
    group = object()
    sweep = gallery.GallerySweep(hunt_search=True, origin=(group, 200), hunt_slots=[(group, 600)])
    assert not sweep.can_preview(400) and sweep.can_preview(600)
    sweep._advance(150)
    assert not sweep.can_preview(250) and sweep.can_preview(400)
    sweep.reset()
    assert sweep.can_preview(250) and not sweep.hunt_slots


class Hunts(Scenario):
    """Start in the first hub. Only a return and a rightward search expose the second."""

    def __init__(self, first, second="play"):
        super().__init__("hunt")
        self.rig.read_part = lambda *_: []
        self.cards = (first, second)
        self.selected = 0
        self.tickets = 10
        self.ready = (int(time.time()) + 840, int(time.time()) + 180)
        self.entries = []
        self.swipes = []
        self.confirm_end = True
        self.starts = [0, 0]

    def screen(self):
        if self.page == "daily_gallery":
            return Screen(self.page, dict(blue_tokens=self.balance[0], coins=self.balance[1],
                                          nav_node="daily.gallery"), buttons=("返回",))
        if self.page == "notice":
            return Screen("notice", dict(kind="no_more_rewards"), buttons=("仍然挑战", "取消#关闭"))
        if self.page == "daily_event_garage":
            return Screen(self.page, buttons=("返回",))
        kind = self.cards[self.selected]
        self.hub_overrides = dict(pass_locked=kind == "pass", hunt_key_complete=kind == "maxed")
        return super().screen()

    def tap(self, x, y):
        if self.page == "detail":
            self.starts[self.selected] += 1
        if self.page == "daily_gallery":
            self.entries.append(self.selected)
            self.page = self.hub
        elif self.page == "daily_event_garage":
            self.page = self.hub
        elif self.page == "notice":
            assert self.rig.taps[-1] == "取消#关闭"
            self.page = self.hub
        elif self.page == self.hub and self.rig.taps[-1] == "返回":
            self.page = "daily_gallery"
        elif self.page == self.hub and self.cards[self.selected] == "notice":
            self.page = "notice"
        else:
            return super().tap(x, y)
        return True

    def read_board(self, port, title):
        cards, complete = super().read_board(port, title)
        if self.cards[self.selected] == "finish":
            return (replace(cards[0], done=1 + self.starts[self.selected]),), complete
        return cards, complete

    def choose(self, run, *args):
        if self.cards[self.selected] == "dry":
            return PickerResult(PickerStatus.EMPTY, "no_car_with_fuel",
                                facts=dict(next_fuel_ready_at=self.ready[self.selected]))
        return super().choose(run, *args)

    def scroll(self, sweep, host, seen, duration):
        self.swipes.append(sweep.direction)
        if self.selected == 0:
            self.selected = 1
            self.car_title = "Nissan Z GT4"
            return True
        sweep.complete = self.confirm_end
        return False

    def play(self, **opts):
        def match(obs, **kwargs):
            return HuntEntry("进入", (215, 665), title=self.car_title, ranked=False)

        with (patch.object(daily, "match_gallery_daily_entry", match),
              patch.object(daily, "gallery_blueprint_maxed", return_value=False),
              patch.object(daily, "gallery_failure", return_value=None),
              patch.object(daily, "gallery_blocked", return_value=False),
              patch.object(gallery, "gallery_blocked", return_value=False),
              patch.object(daily, "button_risk", return_value=False),
              patch.object(daily, "preview_from_trial", return_value=False),
              patch.object(gallery.GallerySweep, "observe"),
              patch.object(gallery.GallerySweep, "scroll", autospec=True, side_effect=self.scroll),
              patch("ma9_agent.engine.rank_claim_hub.flashing_claim", return_value=None)):
            return self.execute(configured=False, **opts)


@pytest.mark.parametrize("first,group", [
    ("maxed", "completed_hunt_keys"), ("notice", "completed_hunt_keys"),
    ("dry", "fuel_dry_hunt_keys"), ("pass", "blocked_hunt_keys"),
])
def test_retire_first_hunt_return_search_and_settle_second(first, group):
    game = Hunts(first)
    try:
        result = game.play()
        assert result.status == "completed", (result, game.rig.events[-6:])
        assert game.entries == [1] and game.swipes == [1]
        assert game.rig.taps.count("返回") >= 1
        assert result.report[group] == ["ferrarij50"]
        assert game.launches == result.report["rounds_settled"] == 1
        assert game.tickets == 8 and not game.rig.ledger.in_flight
    finally:
        game.rig.close()


@pytest.mark.parametrize("cards,reason", [
    (("dry", "dry"), "no_fuel"), (("dry", "maxed"), "no_fuel"),
    (("maxed", "maxed"), "all_open_hunts_finished"), (("pass", "maxed"), "all_open_hunts_finished"),
])
def test_only_confirmed_gallery_end_aggregates_hunts(cards, reason):
    game = Hunts(*cards)
    try:
        result = game.play(hunt_all_open=True, rounds=-1)
        assert result.ok and result.stop_reason == reason, (result, game.rig.events[-6:])
        assert game.entries == [1] and game.launches == 0
        assert result.report["fuel_exhausted"] == ("dry" in cards)
        if "dry" in cards:
            assert result.report["next_fuel_ready_at"] == min(t for t, c in zip(game.ready, cards) if c == "dry")
        else:
            assert result.status == "completed"
    finally:
        game.rig.close()


def test_settlement_maxes_first_hunt_and_keeps_both_ledger_entries():
    game = Hunts("finish", "finish")
    try:
        result = game.play(rounds=-1)
        assert result.stop_reason == "all_open_hunts_finished", (result, game.rig.events[-6:])
        assert game.starts == [1, 1] and game.entries == [1]
        assert result.report["rounds_settled"] == len(result.report["ticket_reconciliations"]) == 2
        assert result.report["coins_earned"] == 800
        assert len(result.report["completed_hunt_keys"]) == 2
    finally:
        game.rig.close()


def test_unconfirmed_sweep_cannot_defer_or_claim_success():
    game = Hunts("maxed", "dry")
    game.confirm_end = False
    try:
        result = game.play(rounds=-1)
        assert not result.ok and not result.report["fuel_exhausted"]
    finally:
        game.rig.close()


@pytest.mark.parametrize("opts", [{"hunt_all_open": False}, {"target_car": "Ferrari J50"}, {"hunt_car": "Ferrari J50"}])
def test_single_hunt_stays_pinned(opts):
    game = Hunts("maxed")
    try:
        result = game.play(**opts)
        assert result.ok and not game.swipes and not game.rig.taps
    finally:
        game.rig.close()


class Sink(ScriptedLoot):
    def __init__(self, **kwargs):
        super().__init__([(905, 16400), (905, 16800)], **kwargs)
        self.page = "notice"
        self.cars = []
        self.epoch = 1000

    def screen(self):
        if self.page == "notice":
            return Screen("notice", dict(kind="no_more_rewards"), buttons=("仍然挑战", "取消#关闭"))
        return super().screen()

    def tap(self, *args):
        if self.page == "notice":
            self.page = "loot_hub"
            return True
        return super().tap(*args)

    def choose(self, run):
        if self.launches == 2:
            return PickerResult(PickerStatus.EMPTY, "no_car_with_fuel")
        self.cars.append(("KTM", "LEAF")[self.launches])
        return replace(super().choose(run), facts=dict(vehicle_title=self.cars[-1]))

    def drive(self, entered, *, joining):
        self.epoch += 60
        self.rig.clock.sleep(60)
        return super().drive(entered, joining=joining)

    def play(self, **opts):
        rig = self.rig
        session = NS(context=NS(), storage=NS(bundle_root=rig.folder), _emit_log=lambda *_: None)
        host = NS(gateway=rig.gateway, ledger=rig.ledger, clock=rig.clock, folder=rig.folder,
                  journal=rig.journal, restart=lambda: False, stopping=lambda: False, start_tap_wrapper=None)

        def make_port(*args, options):
            self.options = options
            return self

        with (patch.object(bridge, "Host", return_value=host),
              patch("ma9_agent.runtime_config.load_resolved_strategies", return_value={}),
              patch("ma9_agent.engine.loot_host.LootHost", side_effect=make_port),
              patch("ma9_agent.engine.loot_cycle_bridge.time.time", side_effect=lambda: self.epoch)):
            return run_android_loot_task(session, dict(mode="race", rounds=1, **opts), 0, "stop",
                                         bridge.execute_bridged_job, AndroidTaskResult)


@pytest.mark.parametrize("opts,rounds,reason", [
    (dict(preempt_at_epoch=1120), 2, "preempt_for_main_fuel"),
    (dict(preempt_at_epoch=1000), 0, "preempt_for_main_fuel"),
    (dict(task_slice_minutes=1), 1, "task_slice_reached"),
    (dict(task_slice_minutes=1, preempt_at_epoch=1040), 1, "preempt_for_main_fuel"),
    ({}, 2, None),
])
def test_sink_waits_for_booked_rounds_or_dry_pool(opts, rounds, reason):
    game = Sink()
    try:
        result = game.play(credit_sink_mode=True, **opts)
        assert result.status == "completed" and result.stop_reason == reason, result
        assert result.report["fuel_exhausted"] == (reason is None)
        assert game.launches == result.report["rounds_settled"] == rounds
        assert game.cars == ["KTM", "LEAF"][:rounds]
        assert game.rig.taps.count("仍然挑战") == int(rounds > 0)
        assert not game.rig.ledger.in_flight and result.report["coins_earned"] == 400 * rounds
    finally:
        game.rig.close()


@pytest.mark.parametrize("sink,price", [(False, 0), (True, 1)])
def test_default_goal_and_nonzero_price_never_start(sink, price):
    game = Sink(price=price)
    try:
        result = game.play(credit_sink_mode=sink)
        assert not game.launches and not game.rig.ledger.in_flight
        assert result.status == ("safety_stopped" if price else "skipped")
    finally:
        game.rig.close()


def test_sink_policy_still_requires_positive_fuel_and_confirmed_cards():
    car = NS(tier="B", playable=True, uncertain=False, fuel=1)
    policy = _LootPolicy(credit_sink_mode=True)
    assert policy.is_eligible(car) and not _LootPolicy().is_eligible(car)
    car.fuel = 0
    assert not policy.is_eligible(car)
    car.fuel, car.uncertain = 2, True
    assert not policy.is_eligible(car)


def test_sink_picker_continues_past_dry_d_and_c_to_fuelled_b():
    cards = [replace(_cand(t, t, 400, fuel=4 if t == "B" else 0), tier=t) for t in "DCB"]
    scroller = _FakeScroller([(np.full((720, 1280, 3), 40+i, np.uint8), [c]) for i, c in enumerate(cards)])
    gateway = _FakeGateway(scroller)

    def tap(*args):
        gateway.in_detail = True
        return True

    picker = _CreditSinkPicker(gateway, Mock(), _FakeReader(scroller), scroller,
                               _LootPolicy(credit_sink_mode=True), tap_fn=tap)
    picked = picker.pick()
    assert picked.status is PickerStatus.READY and picked.candidate.tier == "B"
    assert scroller.steps == ["next", "next"]


def test_preempt_during_selection_vetoes_start_before_cycle_reservation():
    game = Sink()
    choose = game.choose

    def slow_choice(run):
        game.epoch += 60
        return choose(run)

    game.choose = slow_choice
    try:
        result = game.play(credit_sink_mode=True, preempt_at_epoch=1050)
        assert result.stop_reason == "preempt_for_main_fuel" and game.cars == ["KTM"]
        assert game.launches == 0 and not game.rig.ledger.entries
    finally:
        game.rig.close()


@pytest.mark.parametrize("event", ["D", "hunt", "condition"])
def test_ticketed_slice_only_after_settlement(event):
    game = Scenario(event)
    game.tickets = 10
    try:
        result = game.execute(configured=False, rounds=-1, task_slice_minutes=.001)
        assert result.status == "completed" and result.stop_reason == "task_slice_reached", result
        assert game.launches == result.report["rounds_settled"] == 1
        assert not game.rig.ledger.in_flight
    finally:
        game.rig.close()
