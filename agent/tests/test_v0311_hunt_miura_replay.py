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
