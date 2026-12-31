"""Offline MuMu season rollover and slow Android garage feedback."""
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, call

import cv2
import numpy as np
import pytest

from ma9_agent.android_garage import scan_task
from ma9_agent.engine import common_pages, garage_scan as scan, menu_evidence as menu, mp_flow, mp_pages as mp
from ma9_agent.engine.cycle_bridge import map_bridge_stop_code
from ma9_agent.engine.evidence import Observation, PageCatalog
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.viewport import capture_canvas, layout_of_frame
from test_v0312_mp_widescreen_and_garage_scan import replay, word

SIZES = [(1280, 720), (1280, 800), (1600, 720)]
CLOSED = {"经典系列赛", "试驾系列赛", "周末对决", mp.Event.TRIAL.value}


def hub_frame(size, active="home.multiplayer", trial=False):
    width, height = size
    frame, layout = capture_canvas(np.full((height, width, 3), 32, np.uint8))
    rows = []
    for name, node, _, _, box in common_pages._HOME_TAB_SPECS:
        x, y, w, h = layout.roi_xywh_to_canvas(box, "center", v_anchor="bottom")
        rows.append(word(name, x+w//2, y+h//2))
        if node == active:
            frame[y:y+h, x:x+w] = 255
    cards = [("赛事结束", 354, 93), ("精英", 354, 236), ("联赛", 354, 270),
             ("奖励已就绪", 354, 486), ("领取", 354, 528), ("对决", 926, 414), ("赛区V", 926, 448)]
    if trial:
        cards.extend([("试驾系列赛", 640, 448), ("04天12小时", 640, 93)])
    else:
        cards.extend([("赛事结束", 640, 93), ("菜鸟", 640, 219), ("奖励已就绪", 640, 486), ("领取", 640, 528)])
    rows.extend(word(text, *layout.point_to_canvas((x, y), "center", "center")) for text, x, y in cards)
    return Observation(1, 0., frame, tuple(rows))


def assert_closed(seen):
    assert seen.page == "hub" and CLOSED <= set(seen.facts["closed"])
    assert (CLOSED | {"领取", "奖励已就绪"}).isdisjoint(seen.read.controls)


@pytest.mark.parametrize("size", SIZES)
def test_season_rollover_finishes_without_tapping(size):
    obs = hub_frame(size)
    catalog = PageCatalog(mp.multiplayer_pages())
    for series in (mp.CLASSIC, mp.Event.TRIAL.value, mp.Event.WEEKEND.value):
        run = NS(memo=mp_flow.Round(None, mp_flow.Goal(), series=series), purse=Mock(), arrived=1)
        for seq in range(1, 4):
            seen = catalog.read(replace(obs, seq=seq, at=float(seq)))
            assert_closed(seen)
            action = mp_flow.at_hub(run, seen)
            if seq < 3:
                assert action.control not in seen.read.controls
        assert action == mp_flow.Finish("closed")
        assert map_bridge_stop_code(NS(status="finished"), action.result, 0, preview=False,
                                    max_rounds=2) == (True, "mp_no_open_events")


@pytest.mark.parametrize("size", SIZES)
def test_open_trial_next_to_ended_classic(size):
    obs = hub_frame(size, trial=True)
    seen = PageCatalog(mp.multiplayer_pages()).read(obs)
    assert seen.page == "hub" and mp.CLASSIC in seen.facts["closed"]
    assert mp.CLASSIC not in seen.read.controls and mp.Event.TRIAL.value not in seen.facts["closed"]
    point = layout_of_frame(obs.frame).point_to_canvas((640, 448), "center", "center")
    assert seen.read.controls["试驾系列赛"].point == seen.read.controls[mp.Event.TRIAL.value].point == point
    blocked = replace(obs, rows=obs.rows + (word("领取", point[0], point[1]+80),))
    assert mp.Event.TRIAL.value not in mp.hub(blocked).controls
    expired = replace(obs, rows=obs.rows[:-1] + (dict(obs.rows[-1], text="00天00小时"),))
    assert mp.Event.TRIAL.value not in mp.hub(expired).controls


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("active", ["home.daily", "home.season", "home.single", "home.pass", "home.club", None])
def test_other_tabs_never_become_hub(size, active):
    obs = hub_frame(size, active)
    assert common_pages._active_home_tab(obs.frame) == active
    assert mp.hub(obs) is None


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("text", ["确认购买", "50蓝币", "¥30", "取消", "车辆选择", "比赛结果", "TOUCHDRIVE"])
def test_occluded_hub_veto(size, text):
    obs = hub_frame(size)
    assert mp.hub(replace(obs, rows=obs.rows + (word(text, 640, 360),))) is None


def test_partial_or_unsupported_card_evidence():
    obs = hub_frame(SIZES[0])
    assert mp.hub(replace(obs, complete=False)) is None
    assert mp.hub(replace(obs, rows=obs.rows[4:])) is None
    tabs = obs.rows[:6]
    for body in [(word("赛事结束", 354, 93),), (word("领取", 354, 528), word("联赛", 354, 270)),
                 (word("奖励已就绪", 354, 486), word("菜鸟", 640, 219))]:
        assert mp.hub(replace(obs, rows=tabs + body)) is None
    league = (word("赛事结束", 354, 93), word("精英", 354, 236), word("联赛", 354, 270))
    assert mp.hub(replace(obs, rows=tabs + league)) is not None
    assert mp.hub(replace(obs, rows=tabs + league[:-1] + (word("999", 354, 383),))) is None


def test_mumu_export_onnx():
    root = Path(__file__).resolve().parents[2]
    qa = root.parents[1] / "codex_pipeline/runs/v0313_wave1/mumu131_verify"
    if not (qa / "mp_export.png").exists():
        pytest.skip("Local MuMu verification capture unavailable")
    from tools.replay_android_ocr import AndroidReplayOcr

    def capture(name):
        return cv2.imdecode(np.fromfile(qa / name, np.uint8), 1)

    ocr = AndroidReplayOcr(root / "assets/resource/model/ocr")
    original = capture("mp_export.png")
    clean = original.copy()
    # Keep the club tab intact; the diagnostics overlay covers it in mp_end.
    clean[790:, 500:1100] = capture("mp_end.png")[790:, 500:1100]
    for raw, tabs in ((original, 4), (clean, 5)):
        frame = capture_canvas(raw)[0]
        obs = Observation(1, 0., frame, tuple(ocr(frame)))
        assert obs.once(common_pages._tabs) >= tabs and "世界系列赛" not in obs.text
        if raw is original:
            assert common_pages._active_home_tab(frame) is None
            assert mp.hub(obs) is None
        else:
            assert common_pages._active_home_tab(frame) == "home.multiplayer"
            assert_closed(PageCatalog(mp.multiplayer_pages()).read(obs))


@pytest.mark.parametrize("header,body", [("每日赛事", "D级杯"), ("赛季赛事", "赛季奖励"),
                                         ("传奇通行证", "通行证奖励"), ("商店", "限时商品包")])
def test_export_toast_cannot_prove_multiplayer(header, body):
    obs = hub_frame(SIZES[0], None)
    obs.frame[630:637, 690:730] = 255
    other = (word(header, 300, 100), word(body, 640, 220))
    rows = obs.rows[:6] + (word("已保存到下载/MA9/test.zip", 640, 666), word("赛事结束", 354, 93),
                           word("黄金", 354, 236), word("领取", 354, 528))
    assert mp.hub(replace(obs, rows=rows + other)) is None
    assert mp.hub(replace(obs, rows=rows + (word("11584", 354, 383),))) is None
    active = hub_frame(SIZES[0])
    assert mp.hub(replace(active, rows=active.rows + other)) is None
    assert mp.hub(replace(active, rows=rows)) is None
    assert mp.hub(replace(active, rows=rows + (word("11584", 354, 383),))) is not None


def assert_trial_held(obs):
    seen = PageCatalog(mp.multiplayer_pages()).read(obs)
    assert not {"试驾系列赛", mp.Event.TRIAL.value}.intersection(seen.read.controls)
    gate = Gateway(None, pytest.fail, None)
    gate.tracker.push(seen)
    assert gate.press(mp.Event.TRIAL.value, Effect.OPEN).verdict is Verdict.HOLD


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("dy", [448, 578])
@pytest.mark.parametrize("label", ["奖励已就绪", "领取"])
def test_trial_cannot_cover_closed_column(size, dy, label):
    obs = hub_frame(size, trial=True)
    layout = layout_of_frame(obs.frame)
    x, y = layout.point_to_canvas((640, dy), "center", "center")
    rows = obs.rows[:-2] + (word("试驾系列赛", x, y), obs.rows[-1])
    if dy == 578:
        assert_trial_held(replace(obs, rows=rows))
    for dx in (0, round(.12 * layout.active_width)):
        closed = dict(word(label, x+dx, y), confidence=.1)
        assert_trial_held(replace(obs, rows=rows + (closed,)))


@pytest.fixture(scope="module")
def real_icon():
    path = Path(__file__).resolve().parents[2] / "captures/多人游戏_选车_白金起点_仅拥有开启.png"
    source = cv2.imdecode(np.fromfile(path, np.uint8), 1)
    return cv2.resize(source[16:43, 648:675], (18, 18))


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("badge", ["real", "solid", None])
@pytest.mark.parametrize("offset", [None, 0, 54, 90, 96, 100])
def test_full_trial_face(size, badge, offset, real_icon):
    obs = hub_frame(size, trial=True)
    x, y = layout_of_frame(obs.frame).point_to_canvas((640, 448), "center", "center")
    obs.frame[y-30:y+30, x-132:x+132] = (8, 248, 174)
    if badge:
        left = x + (66 if badge == "real" else 21)
        obs.frame[y-9:y+9, left:left+18] = real_icon if badge == "real" else (220, 130, 20)
    if offset is not None:
        obs = replace(obs, rows=obs.rows + (word("50", x+offset, y),))
    if badge is None and offset is None:
        assert mp.Event.TRIAL.value in mp.hub(obs).controls
        return
    assert mp.hub(obs) is None
    assert_trial_held(obs)
    assert menu.button_risk(obs, (x, y), size=(160, 40), artwork=True)
    assert menu.button_risk(obs, (x, y), size=(160, 40))


@pytest.mark.parametrize("size", [(1280, 800), (2560, 1600), (3040, 1904)])
def test_wide_artwork_face_does_not_reject_car_paint(size):
    from ma9_agent.engine.car_picker.scroll_driver import main_card_point
    from ma9_agent.vehicle_screen import detect_cards

    captures = Path(__file__).resolve().parents[2] / "captures"
    paths = sorted(captures.glob("多人游戏_选车_*.png"))
    assert len(paths) >= 49
    for path in paths:
        source = cv2.imdecode(np.fromfile(path, np.uint8), 1)
        frame, _ = capture_canvas(cv2.resize(source, size))
        obs = Observation(1, 0., frame)
        boxes = detect_cards(source)
        assert boxes
        for x, y, w, h in boxes:
            card = NS(box=(x, y, w, h), point=(x+w//2, y+h//2))
            cx, cy = main_card_point(source, card)
            point = cx, round(cy*len(frame)/len(source))
            assert not menu.button_risk(obs, point, size=(90, 56), artwork=True), (path.name, point)


@pytest.mark.parametrize("age", [3., 3.8])
def test_filter_tap_rechecks_popup(replay, monkeypatch, age):
    clock = NS(t=0.)
    monkeypatch.setattr(scan, "time", NS(monotonic=lambda: clock.t))
    run = scan._Scan(replay, "", 110., None, None)
    replay.page = "list"
    view = run.capture()
    replay.ocr = Mock(return_value=[word("确认购买", 640, 320), word("¥6", 640, 410)])
    clock.t = age
    with pytest.raises(scan._Stop, match="^risk_veto$"):
        run.act(view, "filter")
    assert replay.ocr.call_count == 1 and replay.actions == []


@pytest.mark.parametrize("conflict", [False, True])
def test_android_stealth_wraps_probe_and_scan(monkeypatch, conflict):
    host = Mock()
    host.garage_bridge.waitIfPausedOrStopping.return_value = False
    host.garage_bridge.isStopping.return_value = False
    host._probe_live_account_conflict.return_value = conflict
    host.scan.return_value = {"status": "complete"}
    monkeypatch.setattr(scan, "run_android_garage_scan", host.scan)
    scan_task(host, dict(channel_package="cn.game", target_package="cn.game"), Mock())
    calls = host.mock_calls
    assert calls[1:3] == [call.garage_bridge.setOverlayStealth(True), call._probe_live_account_conflict()]
    assert calls[-1] == call.garage_bridge.setOverlayStealth(False)
    if conflict:
        host.scan.assert_not_called()
    else:
        assert host.scan.call_args.kwargs["max_seconds"] == 240.


def test_rewind_ignores_pulsing_badges_without_proving_origin(replay, monkeypatch):
    rewinds = []
    swipe = replay.swipe

    def move(*args):
        if args[0] < args[2]:
            rewinds.append(args)
            return True
        return swipe(*args)

    def view(obs, root):
        obs.frame[20:40, 20:40] = 255 if obs.seq % 2 else 0
        return replace(replay.view(obs, root), origin=False)

    monkeypatch.setattr(scan, "_identify", view)
    replay.swipe = move
    report = scan.run_android_garage_scan(replay)
    assert len(rewinds) == 1 and report["scanned_count"] == 2
    assert not report["whole_inventory_complete"] and not report["filter_restore_pending"]


@pytest.mark.parametrize("age,reads", [(3.8, 0), (5.5, 1)])
def test_scroll_revalidation(replay, monkeypatch, age, reads):
    clock = NS(t=0.)
    monkeypatch.setattr(scan, "time", NS(monotonic=lambda: clock.t))
    run = scan._Scan(replay, "", 110., None, None)
    replay.page, replay.owned = "list", True
    view = run.capture()
    run.capture = Mock(wraps=run.capture)
    clock.t = age
    run.act(view, "scroll")
    assert run.capture.call_count == reads and replay.swipes == 1


def test_slow_toggle_reserves_and_extends_cleanup(replay, monkeypatch):
    clock = NS(t=0.)
    monkeypatch.setattr(scan, "time", NS(monotonic=lambda: clock.t))
    run = scan._Scan(replay, "", 240., None, None)
    filtered = run.filtered

    def delayed(view, target, **kwargs):
        clock.t += 20.
        return filtered(view, target, **kwargs)

    run.filtered = delayed
    view, _ = run.survey(run.enter(), [])
    assert run.reserve == 25. and replay.owned
    clock.t = 241.
    run.restore(view)
    assert run.until == 265. and not run.changed and not replay.owned
