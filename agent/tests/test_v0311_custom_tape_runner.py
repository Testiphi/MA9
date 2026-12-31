"""Offline replay integration and direct-start incident regression."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import json

import numpy as np
import pytest

from ma9_agent import daily_credit_screen as credits
from ma9_agent.daily_credits import DailyCredits
from ma9_agent.engine.custom_tape_runner import CustomTapeRunner, event_replay, run_solo_td
from ma9_agent.engine.solo_memo_and_priority import record_owned_cards, solo_priority
from ma9_agent.td_race_adapter import MaaTDTouchActuator, run_td_strategy_race
import test_td_race_adapter as td
import test_daily_credits as fixtures

from engine_kit import Screen
from test_daily_event_ticket_refill import Scenario
from ma9_agent.engine.condition_rotation import TRIAL


class DirectTrial(Scenario):
    def __init__(self, landing):
        super().__init__("condition")
        self.landing, self.transitions, self.takeovers = landing, 0, []
        self.tickets = 6
        self.hub_overrides = {"title": TRIAL, "event_kind": "condition"}

    def tap(self, x, y):
        if self.page == self.hub:
            self.page = "transition"
            self.transitions = 0
            self.launches += 1
            return True
        return super().tap(x, y)

    def screen(self):
        if self.page == "transition":
            self.transitions += 1
            if self.transitions <= 3:
                self.rig.clock.sleep(2)
                self.page = self.hub
                hub = super().screen()
                self.page = "transition"
                return hub
            if self.transitions < 9:
                return Screen(None, moved=self.transitions)
            self.tickets -= self.cost
            self.page = self.landing
        return super().screen()

    def drive(self, entered, **kwargs):
        self.takeovers.append(kwargs["joining"])
        return super().drive(entered, **kwargs)


@pytest.mark.parametrize("page", ["loading", "race"])
def test_ps_trial_direct_after_stale_hub_and_black_transition(page):
    game = DirectTrial(page)
    try:
        result = game.execute(configured=False)
        assert result.status == "completed", (result, game.rig.events[-15:])
        assert game.takeovers == [page == "race"]
        assert result.report["starts_sent"] == result.report["rounds_settled"] == game.launches == 1
        assert game.rig.taps.count("比赛#选车") == 1 and not game.rig.ledger.in_flight
        assert result.report["coins_earned"] == 400
    finally:
        game.rig.close()


@pytest.mark.parametrize("width", [1280, 1600, 1680])
def test_viewport_timing_and_release(width):
    t = 1750000000000
    emit = Mock()
    tape = CustomTapeRunner(dict(screen_w=1920, screen_h=1080, events=[
        dict(timestamp_ms=t, action="click", nx=.25, ny=.5),
        dict(timestamp_ms=t+100, action="swipe", x=1440, y=540, x2=480, y2=270, duration_ms=180),
        dict(timestamp_ms=t+400, action="hold", x=.5, y=.75, duration_ms=250),
    ]), emit)
    ctrl = td.FakeController()
    act = MaaTDTouchActuator(ctrl)
    tape.capture(lambda _: np.zeros((720, width, 3), np.uint8))(None)
    for ms, count in [(0, 1), (99, 1), (100, 2), (400, 3), (649, 3), (650, 4)]:
        act.apply(tape.step(ms, 1, True, act))
        assert len(ctrl.events) == count
    assert ctrl.events[0][:3] == ("click", width//4, 360)
    assert ctrl.events[1][:6] == ("swipe", width*3//4, 360, width//4, 180, 180)
    assert ctrl.events[2][:3] == ("touch_down", width//2, 540)
    assert ctrl.events[3][0] == "touch_up"
    assert emit.call_count == 1 and "共 3 步" in emit.call_args.args[0]


@pytest.mark.parametrize("tail", [False, True])
def test_real_td_loop_ends_at_receipt_or_extends_with_nitro(tail, monkeypatch):
    from ma9_agent import td_hud_reader as hud
    cues = [hud.HudLivenessReading(True, True, 4, 4)] * 8 + [hud.HudLivenessReading(False, False, 0, 0)] * 2
    monkeypatch.setattr(hud, "is_race_hud_alive", Mock(side_effect=cues))
    steps = [dict(offset_ms=0, action="tap", x=.25, y=.25)]
    if not tail:
        steps.append(dict(offset_ms=5000, action="left"))
    replay = CustomTapeRunner(dict(actions=steps), Mock())
    ctrl = td.FakeController([td._render_progress_frame(p) for p in (1, 1, 2, 2, 3, 3, 4, 4, None, None)])
    clock = td.FakeClock(.2)
    gaps = []

    def receipt(_):
        gaps.append(list(ctrl.events))
        return "receipt:daily"

    result = run_solo_td(run_td_strategy_race, replay, td.FakeContext(ctrl), None,
                         capture_fn=lambda ctx: ctrl.post_screencap().get(), on_hud_gap=receipt,
                         verify_settlement=True, smart_drive_fallback=True,
                         monotonic=clock.monotonic, sleep=clock.sleep)
    assert result.status == "finished_race" and replay.fired == 1
    assert len(gaps) == 2 and gaps[0] == gaps[-1] == ctrl.events
    assert ctrl.events[0][:3] == ("click", 320, 180)
    assert (len(ctrl.events) > 1) == tail


@pytest.mark.parametrize("content", [None, "{", '{"steps":[]}', '{"actions":[{"action":"tap","x":2,"y":0,"t_ms":0}]}'])
def test_invalid_enabled_recording_keeps_normal_td(tmp_path, content):
    path = tmp_path / "bad.json"
    if content:
        path.write_text(content, encoding="utf8")
    log, driver = Mock(), Mock()
    options = dict(use_custom_tape=True, custom_tape_path=str(path))
    replay = CustomTapeRunner.load("daily.loot", options, tmp_path, log)
    assert replay is None
    assert "未找到有效本地录制文件，已自动回退通用策略继续运行" in log.call_args.args[0]
    run_solo_td(driver, replay, "ctx", "original", smart_drive_fallback=True)
    driver.assert_called_once_with("ctx", "original", smart_drive_fallback=True)


@pytest.mark.parametrize("mode", ["credits", "hunt", "cups", "condition", "loot"])
def test_android_task_scope_and_fresh_cursor(tmp_path, mode):
    task = "daily_" + mode
    folder = tmp_path / "state/custom_event_tapes"
    folder.mkdir(parents=True)
    path = folder / (task + ".json")
    path.write_text(json.dumps(dict(task_id=task, steps=[dict(t_ms=0, action="nitro")])), encoding="utf8")
    port = NS(host=NS(data_root=tmp_path, journal=Mock()), options={})
    first = event_replay(port, "daily." + mode, False)
    assert first is not None
    active = folder.parent / "active_custom_tape.json"
    active.write_text(json.dumps(dict(enabled=True, task_id=task, tape_path=str(path))), encoding="utf8")
    assert event_replay(port, mode, False).fired == 0
    assert event_replay(port, "other", False) is None
    active.write_text('{"enabled":false}', encoding="utf8")
    assert event_replay(port, mode, False) is None
    port.options = dict(use_custom_tape=True, custom_tape_path=str(path))
    assert event_replay(port, mode, False).gestures == first.gestures
    port.options["use_custom_tape"] = False
    assert event_replay(port, mode, False) is None



@pytest.mark.parametrize("behavior,fuels,want", [
    ("wait_selected", [1, 2, 2], "VEHICLE2"),
    ("wait_selected", [1, 2, 0], "VEHICLE1"),
    ("wait_selected", [1, 0, 0], None),
    ("fallback_auto", [1, 0, 0], "VEHICLE0"),
])
def test_credits_real_roster_preserves_highest_reward_band(behavior, fuels, want):
    conf = dict(ordered_titles=["VEHICLE3", "VEHICLE2", "VEHICLE1"], empty_fuel_behavior=behavior)
    priority = solo_priority("credits", dict(car_priority_overrides=dict(credits=conf)))
    scan = credits.highest_owned
    with patch.object(credits, "highest_owned", lambda *a, **kw: scan(*a, priority=priority, **kw)):
        roster = fixtures.CreditFallbackTests().roster([5000, 4900, 4800, 4600], fuels+[2])
    assert roster.done and roster.threshold == 4700
    selected = credits.credit_choice(priority, roster, [])
    if want:
        assert selected == want
    else:
        assert isinstance(selected, credits.EmptyRoster) and selected.grade == "S"


def test_credits_no_navigation_on_prior_reward(tmp_path):
    run = NS(racing=True, marker=tmp_path/"absent", note=Mock(), read=Mock())
    with patch("ma9_agent.engine.solo_memo_and_priority._store") as store:
        store.return_value.should_skip_event.return_value = True, "reward_exhausted"
        assert DailyCredits.play(run)
        store.return_value.should_skip_event.assert_called_once_with("credits", "daily.credits")
    run.read.assert_not_called()
    assert "[记忆跳过]" in run.note.call_args.args[0]


def test_batch_observations_exclude_loaners_locked_unknown_and_duplicates():
    def card(name, **overrides):
        return NS(**(dict(title=name, vehicle_id="", playable=True, reason="", score=4000, stars=3,
                          tier="A", fuel=1, capacity=7, regulated=False, uncertain=False) | overrides))

    batch = [card("A"), card("A"), card("B", fuel=0, playable=False, reason="no_fuel"),
             card("C", regulated=True), card("D", uncertain=True), card("E", playable=False, reason="locked")]
    with patch("ma9_agent.engine.solo_memo_and_priority._store") as store:
        assert record_owned_cards(NS(), batch) == 2
        calls = store.return_value.record_owned_vehicle.call_args_list
        assert [c.kwargs["title"] for c in calls] == ["A", "B"]
        store.return_value.mark_pass_active.assert_called_with("fuel_ge_7")



def test_onnx_ps_trial_stall_capture():
    import os
    from pathlib import Path
    import cv2
    from test_v0310_dual_hunt_and_loot_sink import AndroidReplayOcr, DEFAULT_REGISTRY, capture_canvas, Observation

    root = Path(__file__).resolve().parents[2]
    image = root.parents[1] / "codex_pipeline/runs/v0311_wave1/mumu_patrol/stall_01.png"
    models = Path(os.getenv("MA9_OCR_MODELS", root / "assets/resource/model/ocr"))
    if not image.is_file() or not (models / "det.onnx").is_file():
        pytest.skip("PS trial patrol capture or OCR models unavailable")
    frame, _ = capture_canvas(cv2.imdecode(np.fromfile(image, np.uint8), cv2.IMREAD_COLOR))
    rows = AndroidReplayOcr(models)(frame)
    catalog = DEFAULT_REGISTRY.catalog_for(("daily.condition",), root=root)
    seen = catalog.read(Observation(1, 1., frame, tuple(rows)))
    assert seen.page == "race" and "17%" in seen.obs.text
    test_ps_trial_direct_after_stale_hub_and_black_transition(seen.page)


def test_credits_custom_tape_keeps_normal_start_and_finish(tmp_path):
    path = tmp_path / "custom.json"
    path.write_text(json.dumps(dict(steps=[dict(t_ms=0, action="nitro")])), encoding="utf8")
    run = DailyCredits.__new__(DailyCredits)
    run.args = NS(use_custom_tape=True, custom_tape_path=str(path))
    run.root, run.bundle_root = tmp_path, td.ROOT
    run.ctx, run.controls, run.reader = td.FakeContext(td.FakeController()), Mock(), Mock()
    run.start_race, run.bind_map, run.check = Mock(), Mock(), Mock()
    run.note, run.record, run.read, run.observe_time = Mock(), Mock(), Mock(), Mock()
    run.text = "比赛结果 用时 00:58.433 继续"
    run.controls.watch.return_value = dict(capture_fn=run.reader.capture)
    with patch("ma9_agent.td_race_adapter.run_td_strategy_race") as drive:
        drive.return_value.status = "finished_race"
        assert run.drive(None)
        assert isinstance(drive.call_args.kwargs["manual_replay"], CustomTapeRunner)
        assert drive.call_args.kwargs["verify_settlement"]
        run.start_race.assert_called_once_with()
        run.bind_map.assert_called_once_with(None)
        run.observe_time.assert_called_once_with(run.text)
    path.write_text("{}", encoding="utf8")
    with patch("ma9_agent.daily_events.DailyEvents.drive", return_value=True) as fallback:
        assert run.drive(None)
        fallback.assert_called_once_with(None)


def test_custom_guard_no_ledger_without_confirmed_open():
    from ma9_agent.engine.condition_rotation import condition_in_race
    from ma9_agent.engine.chart import Wait
    ledger = Mock()
    run = NS(memo=NS(port=NS(host=NS(ledger=ledger))))
    assert isinstance(condition_in_race(run, NS(page="race")), Wait)
    run.memo.opening, run.memo.preview = ("trial",), True
    assert isinstance(condition_in_race(run, NS(page="loading")), Wait)
    ledger.reserve.assert_not_called()


def test_live_card_and_hud_gap_cancels_hold(tmp_path):
    path = tmp_path / "live_X.json"
    steps = [dict(t_ms=0, action="press", x=.1, y=.9, duration_ms=2000), dict(t_ms=500, action="right")]
    path.write_text(json.dumps(dict(task_id="live_X", actions=steps)), encoding="utf8")
    port = NS(host=NS(data_root=tmp_path, journal=Mock()), options=dict(
        use_custom_tape=True, custom_tape_path=str(path), live_card_id="X", custom_tape_task_id="live_X"))
    replay = event_replay(port, "daily.condition", False)
    driver = Mock()
    run_solo_td(driver, replay, None, {}, capture_fn=lambda _: np.zeros((720, 1280, 3), np.uint8),
                on_hud_gap=lambda frame: "receipt:rewards")
    opts = driver.call_args.kwargs
    act = MaaTDTouchActuator(td.FakeController())
    frame = opts["capture_fn"](None)
    act.apply(replay.step(0, 1, True, act))
    assert act.drift_held
    act.apply(replay.step(100, 1, False, act))
    assert not act.drift_held
    assert opts["on_hud_gap"](frame) == "receipt:rewards"
    assert replay.step(500, 2, True, act).route_cmd == "none"
    port.options.update(live_card_id="Y")
    assert event_replay(port, "daily.condition", False) is None



def test_ps_trial_loops_each_tape_from_start(tmp_path):
    from ma9_agent.engine import daily_event_host as daily
    path = tmp_path / "custom.json"
    path.write_text(json.dumps(dict(steps=[dict(action="left", t_ms=0)])), encoding="utf8")
    game = DirectTrial("loading")
    game.rig.capture = Mock()
    game.drive = daily.DailyEventHost.drive
    replays = []

    def drive(context, doc, **kwargs):
        replay = kwargs["manual_replay"]
        assert not replay.fired and not kwargs["join_in_progress"]
        assert kwargs["verify_settlement"]
        replays.append(replay)
        replay.fired = 1
        kwargs["on_enter"]()
        game.page = "rewards"
        return NS(status="finished_race", stop_reason="screen:result", accepted_progress=99,
                  fired_actions=1, touch_counts={"route_swipe_left": 1})

    try:
        with patch.object(daily.DailyEventHost, "_bind_loading_strategy", return_value=(None, "unreadable")), \
                patch.object(daily, "run_td_strategy_race", side_effect=drive):
            result = game.execute(configured=False, custom_rounds=2, event_keyword=TRIAL, use_custom_tape=True,
                                  custom_tape_path=str(path), custom_tape_task_id="daily_condition")
        assert result.status == "completed", (result, game.rig.events[-12:])
        assert len(replays) == 2 and replays[0] is not replays[1]
        assert game.launches == result.report["starts_sent"] == result.report["rounds_settled"] == 2
        assert not game.rig.ledger.in_flight
    finally:
        game.rig.close()
