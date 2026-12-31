"""Regression for the 129 Miura hunt. Replay stops at the device's card tap."""
import json
import os
from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent import mp_car_selection
from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort, StoragePaths
from ma9_agent.engine import bridge, host as hs
from ma9_agent.engine.car_picker import card_reader as reader
from ma9_agent.engine.hunt_sweep import _read_view
from ma9_agent.screen_evidence import Evidence
from ma9_agent.viewport import bind_capture, capture_overlay

ROOT = Path(__file__).resolve().parents[2]
CAPTURES = Path(os.environ.get("MA9_MUMU129_VERIFY",
                ROOT.parents[1] / "codex_pipeline/runs/v0311_wave1/mumu129_verify"))


@pytest.mark.parametrize("digit,score,slash,expected", [
    ("6/6", .96, True, ((6, 6), False)),
    ("5/6", .96, True, (None, True)),
    ("0/6", .96, True, (None, True)),
    ("6/6", .65, True, (None, True)),
    ("6/6", .96, False, (None, True)),
])
def test_fuel_icon_needs_agreeing_numeric_crop(monkeypatch, digit, score, slash, expected):
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    box = (571, 437, 465, 233)
    row = dict(text="č6/6", confidence=.83, box=[578, 629, 71, 31])
    local = reader._Number(digit)
    local.confidence = score
    monkeypatch.setattr(reader, "_has_fuel_slash_ink", lambda *_: slash)
    monkeypatch.setattr(reader, "_lime_ratio", lambda _: .55)

    def read(*rows):
        return reader._read_card_fuel(Evidence.for_frame(rows, frame), frame, box, lambda _: local)

    assert read(row) == expected
    assert read(row, dict(row, text="0/6")) == (None, True)
    assert read(dict(row, text="16/6?")) == (None, True)
    assert read(dict(row, box=[606, 629, 42, 31])) == (None, True)


class CardTapped(BaseException):
    """End the replay before the unseen detail page."""


@pytest.mark.parametrize("custom,expected", [(False, (729, 579)), (True, (729, 336))],
                         ids=["board-roma", "override-viper"])
def test_miura_hunt_android_job(monkeypatch, tmp_path, custom, expected):
    if not (CAPTURES / "stall_129_01.png").is_file():
        pytest.skip("set MA9_MUMU129_VERIFY to the external MuMu 129 capture directory")
    from tools.replay_android_ocr import AndroidReplayOcr

    log = [json.loads(line) for line in (CAPTURES / "hunt_run.jsonl").read_text("utf-8-sig").splitlines()]
    plan = next(row for row in log if row["event"] == "hunt_board")
    times = {}
    for row in log:
        if row.get("stage") == "page" and row.get("page") in ("daily_event_garage", "loot_garage"):
            times.setdefault(row["method"], row["ocr_ms"] / 1000)
    clock = VirtualClock()
    monkeypatch.setenv("MA9_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MA9_ACCOUNT_MEMO_PATH", raising=False)
    monkeypatch.setattr(hs, "make_host_clock", lambda *a, **kw: clock)
    selected = []
    monkeypatch.setattr(mp_car_selection, "queue_car_thumb", lambda _, frame, car: selected.append(car))
    ocr = AndroidReplayOcr()
    stage = "h_board"
    captures, taps, swipes = [], [], []

    def capture():
        clock.sleep(.022)
        if len(captures) >= 50:
            pytest.fail("hunt failed to dispatch a card tap")
        # Distinct real countdown frames force point-of-tap ROI verification.
        frames = ("stall_129_01", "stall_129_02")
        name = stage if stage != "origin" else frames[(len(captures) + 1) % 2]
        captures.append(name)
        return bind_capture(cv2.imread(str(CAPTURES / (name + ".png"))), overlay=(1520, 419, 1598, 507))

    def swipe(*args, **kwargs):
        nonlocal stage
        swipes.append(args)
        stage = "origin"
        return True

    def tap(x, y, *args, **kwargs):
        nonlocal stage
        taps.append((x, y))
        if stage == "h_board":
            stage = "h_garage"
            return True
        raise CardTapped

    def recognize(image, roi, **kwargs):
        if not kwargs.get("only_rec"):
            clock.sleep(times["full_ocr" if image.shape[0] > 650 else "roi_ocr"])
        return ocr(image, roi, exclude=capture_overlay(image), **kwargs)

    device = CallableDevicePort(capture_fn=capture, ocr_fn=recognize, tap_fn=tap, swipe_fn=swipe,
                                supports_multitouch=False, sleep_fn=clock.sleep)
    context = AndroidContextBridge(device, storage=StoragePaths.android(ROOT, tmp_path))
    host = hs.Host(context, ROOT, modes=("daily.hunt",))
    pages = []
    observe = host.gateway.look

    def look(**kwargs):
        seen = observe(**kwargs)
        pages.append(seen.page)
        return seen

    monkeypatch.setattr(host.gateway, "look", look)
    overrides = {"hunt": {"ordered_titles": ["Dodge Viper ACR"]}} if custom else {}
    port, job, _ = bridge._build_mode_job(
        context, host, Mock(bundle={}), mode_key="daily.hunt", preview=False, goal=None,
        use_default_series_goal=False, protect_rating=False, strategy_override=None,
        selection_options=None, daily_options={"car_priority_overrides": overrides},
        daily_event_arg="hunt", allow_weak=False, cycle=None, require_post_lobby=False, on_loot_progress=None,
    )
    # Resume after the sweep. The captured board contains all three priority objectives.
    board = host.gateway.look(force_full=True)
    assert board.facts["car_title"] == "Lamborghini Miura Concept"
    view = _read_view(port, board.facts["car_title"], board.obs)
    port.hunt_session.plan = port.hunt_session.efficiency.plan(view.cards, complete=plan["complete"])
    assert len(port.hunt_session.plan.priority_cars) == plan["priority"] == 3
    with pytest.raises(CardTapped):
        job.run()
    assert len(swipes) == 1 and captures[-1] == "stall_129_01"
    assert pages[-1] == "daily_event_garage" and "loot_garage" not in pages
    car = selected[-1]  # The survey also queues thumbnails before the final verified card.
    assert car.title == ("Dodge Viper ACR" if custom else "Ferrari Roma")
    assert car.fuel == car.capacity == 6
    assert len(taps) == 2 and taps[-1] == expected


@pytest.fixture
def mumu223(monkeypatch, tmp_path):
    from types import SimpleNamespace

    if not (CAPTURES / "223_second_car_not_ready.png").is_file():
        pytest.skip("set MA9_MUMU129_VERIFY to the external MuMu 129 capture directory")
    from tools.replay_android_ocr import AndroidReplayOcr

    monkeypatch.setenv("MA9_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MA9_ACCOUNT_MEMO_PATH", raising=False)
    clock = VirtualClock()
    monkeypatch.setattr(hs, "make_host_clock", lambda *a, **kw: clock)
    ocr = AndroidReplayOcr()
    state = SimpleNamespace(name="223_second_car_not_ready", taps=[], swipes=[], cubic=False)

    def capture():
        clock.sleep(.02)
        image = cv2.imread(str(CAPTURES / (state.name + ".png")))
        if state.cubic:
            image = cv2.resize(image, (1280, 720), interpolation=cv2.INTER_CUBIC)
        return bind_capture(image, overlay=(1520, 419, 1598, 507) if not state.cubic else (1216, 335, 1278, 406))

    def recognize(image, roi, **kw):
        # End screenshots include the post-failure HUD toast. Recreate the logged
        # CLEAR gallery by excluding the host status strip, never the game dialog.
        overlay = capture_overlay(image)
        if state.name in ("223_third_end", "223_retry_end") and image.shape[0] == 720:
            overlay = (164, 0, 410, 40)
        return ocr(image, roi, exclude=overlay, **kw)

    def tap(x, y, *args, **kw):
        state.taps.append((x, y))
        return True

    def swipe(x, y, u, v, *args, **kw):
        state.swipes.append((x, y, u, v))
        if x < u:
            state.name = "223_third_end"
        return True

    device = CallableDevicePort(capture_fn=capture, ocr_fn=recognize, tap_fn=tap, swipe_fn=swipe,
                                supports_multitouch=False, sleep_fn=clock.sleep)
    context = AndroidContextBridge(device, storage=StoragePaths.android(ROOT, tmp_path))
    host = hs.Host(context, ROOT, modes=("daily.hunt",))
    host.gateway._diagnostics = True
    port, _, _ = bridge._build_mode_job(
        context, host, Mock(bundle={}), mode_key="daily.hunt", preview=False, goal=None,
        use_default_series_goal=False, protect_rating=False, strategy_override=None, selection_options=None,
        daily_options={}, daily_event_arg="hunt", allow_weak=False, cycle=None, require_post_lobby=False,
        on_loot_progress=None,
    )
    return state, host, port


@pytest.mark.parametrize("cubic", [False, True], ids=["capture", "weak-second-crop"])
def test_second_round_detail_onnx(mumu223, cubic):
    from types import SimpleNamespace
    from ma9_agent.engine.daily_event_flow_helpers import HuntRound, _at_ticketed_detail
    from ma9_agent.engine.evidence import Car
    from ma9_agent.engine.gateway import Effect

    state, host, port = mumu223
    state.cubic = cubic
    seen = host.gateway.look(force_ocr=True, force_full=True)
    assert seen.page == "detail" and seen.facts["playable"]
    assert (seen.facts["fuel"], seen.facts["tank"]) == (5, 6)
    controls = [json.loads(row) for row in host.journal.path.read_text("utf8").splitlines()]
    assert any(row.get("stage") == "control" and row["fuel_read"] and row["confirmed"] for row in controls)
    chosen = SimpleNamespace(car=Car(None, 3061, 6, 5), facts={"vehicle_title": "Ferrari Roma"})
    memo = HuntRound(port, hub_seen=True, event_identity="Lamborghini Miura Concept", selection=chosen)
    run = SimpleNamespace(memo=memo, purse=host.gateway.purse, streak=4)
    press = _at_ticketed_detail(run, seen, allow_back=False)
    assert press.effect == Effect.START_RACE and press.facts["price"] == 2 and press.facts["tickets"] == 7
    assert not state.taps


@pytest.mark.parametrize("landing", ["223_retry_end", "223_third_end"])
def test_hunt_gallery_wrapped_title_and_reverse(mumu223, landing):
    state, _, port = mumu223
    state.name = landing
    # The first swipe is acknowledged but the same winter event remains on screen.
    if landing == "223_third_end":
        state.name = "223_hunt_01"
        for _ in range(8):
            assert port.seek_gallery()
            if state.name == landing:
                break
        assert state.swipes == [(1000, 585, 280, 585), (280, 585, 1000, 585)]
        assert all(y == 575 for _, y in state.taps)
    previews = len(state.taps)
    assert state.name == landing and port.seek_gallery()
    assert not port.last_error_facts and port.hunt_session.title == "Lamborghini Miura Concept"
    assert len(state.taps) == previews + 1 and abs(state.taps[-1][0] - 382) <= 3


@pytest.mark.parametrize("count", [1, 4, 5])
def test_detail_verified_fraction_with_weak_crop(monkeypatch, count):
    from types import SimpleNamespace
    from ma9_agent import detail_fuel_italic
    from ma9_agent.mp_classic_screen import detail_fuel_rows

    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    status = SimpleNamespace(fuel_cur=None, blocked_reason=None, play_button_lit=True,
                             touchdrive_on=True, play_button_text="开始")
    word = dict(text=f"{count}/6", box=[512, 647, 53, 32], confidence=.98)
    weak = dict(word, confidence=.88)
    prior = dict(word, text=f"{count}76")

    def verify(other, *extra):
        crops = iter(([word], [other]))
        return detail_fuel_rows(frame, [prior, *extra], lambda _: next(crops), detail=status)

    assert not verify(weak)  # No physical glyphs.
    monkeypatch.setattr(detail_fuel_italic, "detail_fuel_glyph_proof", lambda *args: True)
    assert verify(weak) == [word]
    assert not verify(dict(weak, text="2/6"))
    for veto in ("0/6", "--", "00:32", "回油", "买油", "加油", "确认购买"):
        assert not verify(dict(weak, text=veto))
        assert not verify(weak, dict(word, text=veto, confidence=.05))


@pytest.mark.parametrize("sent,visible", [(True, True), (False, True), (False, False)])
def test_hunt_full_stop_requires_both_directions_and_no_cards(monkeypatch, sent, visible):
    from ma9_agent.engine import gallery_navigation as nav
    from ma9_agent.engine.evidence import Observation, Sighting

    frame = np.full((720, 1280, 3), 120, dtype=np.uint8)
    rows = (dict(text="进入", box=[350, 640, 72, 46], confidence=.99),) if visible else ()
    first = Sighting(Observation(1, .1, frame, rows), "daily_gallery")
    second = Sighting(Observation(2, .3, frame, rows), "daily_gallery")
    port = Mock(cups_rotation=None, condition_rotation=None, cup_grade=None)
    port.host.gateway.look.return_value = second
    port._match_gallery_entry.return_value = None
    swipe = Mock(return_value=sent)
    monkeypatch.setattr(nav, "swipe_canvas", swipe)
    monkeypatch.setattr(nav, "settled_frame", lambda *args, **kw: frame)
    sweep = nav.GallerySweep(direction=-1, hunt_search=True)
    sweep.scroll_hunt(port, first)
    assert [call.args[1][0] for call in swipe.call_args_list] == [280, 1000]
    assert (sweep.blocked == "gallery_input_unconfirmed") is (not visible)
    assert not sweep.complete
