"""Offline protocol and two independent live OCR votes, without device input."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from engine_kit import VirtualClock
from ma9_agent.engine import bridge
from ma9_agent.engine.evidence import Observation, PageRead, Sighting
from ma9_agent.engine.gateway import Observer, Stopped
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.maintenance_notice import (
    CODE, MESSAGE, MaintenanceWatch, clear_maintenance_signal, detect_maintenance_state,
    write_maintenance_signal,
)

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("MA9_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MA9_ACCOUNT_MEMO_PATH", raising=False)
    return tmp_path / "state/maintenance_signal.json"


@pytest.mark.parametrize("text", [
    "服务器例行维护，即将断开连接", "停服维护", "服务器未开启", "服务器尚未开放", "暂未开服",
    "与服务器连接中断，正在维护", "服务器维护中，请稍后再试", "服务器将于今日停机维护",
])
def test_kick(text):
    match = detect_maintenance_state(text)
    assert match.active and match.kind in {"server_kick", "server_closed"} and match.matched_terms


@pytest.mark.parametrize("fragment,expected", [
    ("15:30-17:00", "17:00"), ("15：30 ～ 18：00", "18:00"), ("15:30至18:00", "18:00"),
    ("预计18:00开服", "18:00"), ("19点开服", "19:00"), ("下午6点", "18:00"), ("18点00分", "18:00"),
    ("15:30-17:00，预计17:30开服，现延长至18:00", "18:00"),
    ("15:30—18:00 推迟至19:00；20:30发放邮件", "19:00"), ("推迟至下午7点半", "19:30"),
    ("15:30~00:00", "00:00"), ("预计23:59开服", "23:59"), ("预计24:00开服", None),
    ("延长至19:61", None), ("开服时间另行通知", None), ("从15:30开始", None),
    ("活动时间11:00-12:00，维护时间15:30-18:00", None),
])
def test_reopen(fragment, expected):
    rows = [{"text": "系统公告"}, NS(text="尊敬的车手"), "本次更新期间无法登录。",
            "服务器停服维护", fragment, "。感谢各位车手的耐心等待。"]
    match = detect_maintenance_state(rows, "title")
    assert match.active and match.kind == "maintenance_notice"
    assert match.estimated_open_hhmm == expected
    if expected:
        assert expected in match.reason


@pytest.mark.parametrize("text", [
    "服务器未开放", "服务器维护中", "更新期间无法登录", "维护公告：15:30~18:00", "温馨提示 暂未开服",
])
def test_login(text):
    assert detect_maintenance_state(text, "login").kind == "maintenance_notice"


@pytest.mark.parametrize("text", [
    "", None, "活动公告，今日15:30-17:00开放精英杯", "网络连接失败 请重试",
    "与服务器的连接已中断，请重新登录", "系统公告 服务器繁忙，请稍后再试", "车手名：维护中",
    "每日车辆战利品 车辆维护", "停服维护特惠礼包", "充值 服务器维护中",
    "购买通行证 更新维护公告", "通行证购买 停机维护", "不停服更新维护公告",
    "服务器维护已结束，已恢复正常", "公告：新服开服时间 17:00", "赛事名称：例行维护杯",
])
def test_no_false_alarm(text):
    assert not detect_maintenance_state(text, "home").active


@pytest.mark.parametrize("page", ["race", "racing", "standings", "profile", "offer", "promotion"])
def test_names_and_promotion(page):
    assert not detect_maintenance_state("服务器维护中", page).active


def test_signal_protocol(tmp_path, state, monkeypatch):
    match = detect_maintenance_state("维护公告 停服 15:30-18:00")
    monkeypatch.setenv("MA9_ACCOUNT_MEMO_PATH", str(tmp_path / "other/account_memo.json"))
    with patch("os.replace", wraps=os.replace) as replace:
        assert write_maintenance_signal(match, tmp_path) == state
    tmp, path = replace.call_args.args
    assert tmp.parent == path.parent and not tmp.exists()
    data = json.loads(state.read_bytes())
    assert data["schema_version"] == 1 and data["active"] is True
    assert data["kind"] == "maintenance_notice" and data["estimated_open_hhmm"] == "18:00"
    assert {"维护公告", "停服", "15:30-18:00"} <= set(data["matched_terms"])
    assert datetime.fromisoformat(data["detected_at"]).utcoffset() == timedelta(hours=8)
    clear_maintenance_signal(tmp_path)
    assert json.loads(state.read_bytes())["active"] is False
    assert write_maintenance_signal(match) == tmp_path / "other/maintenance_signal.json"


def sight(seq, text, page="unknown", **kwargs):
    return Sighting(Observation(seq, 0, rows=({"text": text},), **kwargs), page)


@pytest.mark.parametrize("page", ["home", "main_menu"])
def test_clear_only_verified_home(page, state):
    watch = MaintenanceWatch()
    write_maintenance_signal(detect_maintenance_state("正在维护"))
    watch.observe(sight(1, "多人游戏", page), False)
    watch.observe(sight(2, "网络连接失败", "login"), True)
    watch.observe(sight(3, "多人游戏", page, ocr_reused=True), True)
    watch.observe(sight(4, "维护公告", page), True)
    assert json.loads(state.read_bytes())["active"]
    watch.observe(sight(5, "多人游戏", page), True)
    assert not json.loads(state.read_bytes())["active"]


def test_race_gaps_and_reused_frames_do_not_vote(state):
    watch = MaintenanceWatch()
    for seq in (1, 2):
        assert not watch.observe(sight(seq, "服务器维护中", "racing"), True)
    for seq in (3, 3, 5):
        assert watch.observe(sight(seq, "服务器维护中"), True)
    assert not watch.observe(sight(6, "服务器维护中", ocr_reused=True), True)
    assert watch.observe(sight(7, "服务器维护中"), True)
    assert not watch.observe(sight(8, "网络连接失败"), True)
    assert watch.observe(sight(9, "服务器维护中"), True)
    assert not state.exists()


@pytest.mark.parametrize("android", [False, True])
def test_bridge_two_live_frames(tmp_path, state, android):
    clock = VirtualClock()
    ledger = StartLedger(None, clock.wall)
    rows = iter(["维护公告，服务器停服 15:30-17:00", "服务器仍在维护中"])
    catalog = NS(read=lambda obs: Sighting(obs, "login", PageRead()))
    observer = Observer(Mock(), lambda frame: [{"text": next(rows)}], catalog, clock, lambda: False)
    host = NS(ledger=ledger, observer=observer, clock=clock, folder=tmp_path, local_android=True,
              stopping=lambda: False, journal=Mock(), start_tap_wrapper=None)
    log = Mock()
    context = NS()
    session = NS(context=context, storage=NS(data_root=tmp_path, bundle_root=tmp_path), _emit_log=log)

    def run():
        frame = np.zeros((100, 180, 3), np.uint8)
        first = observer.read(Observation(1, 0, frame), force_full=True)
        assert first.page is None and not first.complete and not state.exists()
        observer.read(Observation(2, 1, frame.copy()))
        pytest.fail("confirmed maintenance returned control to the job")

    job = NS(name="classic", run=run)
    with (patch.object(bridge, "session_roots", return_value=(tmp_path, tmp_path)),
          patch.object(bridge, "Host", return_value=host),
          patch.object(bridge, "_build_mode_job", return_value=(NS(), job, {})),
          patch.object(bridge, "local_android", return_value=True),
          patch("ma9_agent.runtime_config.load_resolved_strategies"), patch("ma9_agent.stats_history.record_stats")):
        if android:
            result = bridge.run_android_bridged_task(session, "multiplayer", {"mode": "race"}, 0, lambda *a: a)
            assert result[2] == result[4] == result[6]["status_code"] == CODE
        else:
            result = bridge.execute_bridged_job(context, tmp_path, mode_key="classic", module_label="test",
                                                 preview=False, emit_log=log)
            assert not result.ok and result.terminal == result.status_code == result.report.reason == CODE
    assert not ledger.entries and observer.full_ocr_calls == 2
    assert any(MESSAGE in call.args[0] for call in log.call_args_list)
    assert json.loads(state.read_bytes())["estimated_open_hhmm"] == "17:00"
    with pytest.raises(Stopped, match=CODE):
        observer.check()


@pytest.mark.parametrize("task,event", [("daily_loot", "loot"), ("daily_events", "cups")])
def test_android_preserves_stop_and_ledger(tmp_path, task, event):
    session = NS(context=NS(), storage=NS(data_root=tmp_path, bundle_root=tmp_path), _emit_log=Mock())
    summary = NS(status_code=CODE, race_in_flight=True, starts_sent=2, booked_rounds=1)
    with (patch.object(bridge, "execute_bridged_job", return_value=summary) as execute,
          patch("ma9_agent.engine.daily_event_host.skip_closed", return_value=None)):
        result = bridge.run_android_bridged_task(session, task, dict(mode="race", event=event), 0, lambda *a: a)
        execute.assert_called_once()
    assert result[1:3] == (task, CODE) and result[4] == CODE
    assert result[6]["race_in_flight"] and result[6]["starts_sent"] == 2 and result[6]["completed_rounds"] == 1


def test_roi_rechecked_for_commercial_context(state):
    watch = MaintenanceWatch()
    full = sight(1, "特惠礼包 服务器维护中")
    observer = NS(last_roi_mode="roi", _read_full=Mock(return_value=full))
    assert watch.verify(observer, full.obs, sight(1, "服务器维护中")) is full
    assert watch.pending is None and not state.exists()


def test_onnx_shutdown_window(state):
    import cv2
    from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
    from ma9_agent.viewport import capture_canvas
    from tools.replay_android_ocr import AndroidReplayOcr, DEFAULT_MODELS

    root = ROOT.parents[1] / "codex_pipeline/runs/v0311_wave1/maint_capture"
    models = Path(os.environ.get("MA9_OCR_MODELS", DEFAULT_MODELS))
    names = [f"kick_{i:02d}" for i in range(1, 13)] + ["cold1_14", "cold1_16", "cold1_17", "cold1_events"]
    if not (models / "det.onnx").is_file() or not all((root / f"{name}.png").is_file() for name in names):
        pytest.skip("requires local 12/31 QA captures and Android ONNX models")
    reader = Observer(Mock(), AndroidReplayOcr(models), DEFAULT_REGISTRY.catalog_for(root=ROOT),
                      VirtualClock(), lambda: False)
    write_maintenance_signal(detect_maintenance_state("服务器维护中"))
    for seq, name in enumerate(names, 1):
        image = cv2.imdecode(np.fromfile(root / f"{name}.png", np.uint8), 1)
        seen = reader.read(Observation(seq, 0, capture_canvas(image)[0]), force_full=True)
        assert not detect_maintenance_state(seen.obs.text).active, name
        assert reader.maintenance.pending is None
        if name in ("cold1_16", "cold1_17"):
            assert seen.page == "home"
        assert json.loads(state.read_bytes())["active"] is (seq <= 13), name
