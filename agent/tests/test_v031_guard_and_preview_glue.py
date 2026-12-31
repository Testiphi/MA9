"""Offline integration of manual takeover and the zero-start selection receipt."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np
import pytest

from ma9_agent.device_port import AndroidContextBridge, CallableDevicePort
from ma9_agent.engine import trial_selection
from ma9_agent.engine.canvas_gestures import swipe_canvas
from ma9_agent.engine.cycle_bridge import format_android_mp_result, map_bridge_stop_code
from ma9_agent.engine.evidence import Observation, PageCatalog, Risk, assess_risk
from ma9_agent.engine.host import Host
from ma9_agent.engine.input_guard import InputChannelGuard
from ma9_agent.engine.picker import pick_car
from ma9_agent.engine.recovery import Fault, FaultError, Recovery, Step
from ma9_agent.mp_event_pool import Event
from ma9_agent.screen_risk import CHANNEL_CONSENT_PAUSE_PROMPT, SYSTEM_SHADE_PAUSE_PROMPT


def receipt(reason="", **facts):
    report = NS(status="halted" if reason else "finished", reason=reason)
    ok, code = map_bridge_stop_code(report, "preview", 0, preview=True, max_rounds=1)
    assert (ok, code) == ((False, "stop_safety_blocked") if reason else (True, "dry_run_ready"))
    summary = NS(facts=facts, terminal="preview", status_code=code, report=report,
                 booked_rounds=0, booked_coins=0, starts_sent=0, race_in_flight=False)
    return format_android_mp_result(Mock(), "trial", "多人中", live=False, started=0, summary=summary,
                                    port_error={}, cycle=NS(preview=True), pilot=None, evidence_fn=Mock(),
                                    result_cls=lambda *args: args)


@pytest.mark.parametrize("labels,prompt", [
    (["WL", "M9", "AN", "蓝牙", "50蓝币"], SYSTEM_SHADE_PAUSE_PROMPT),
    (["移动数据", "手电筒", "账号授权"], SYSTEM_SHADE_PAUSE_PROMPT),
    (["连接失败", "请重新登录", "重试"], CHANNEL_CONSENT_PAUSE_PROMPT),
    (["请勾选", "隐私", "政策"], CHANNEL_CONSENT_PAUSE_PROMPT),
    (["九游", "用户协议"], CHANNEL_CONSENT_PAUSE_PROMPT),
])
def test_takeover_interrupts_contacts_and_latches_input(labels, prompt):
    frame = np.zeros((720, 1280, 3), np.uint8)
    rows = [dict(text=t) for t in labels]
    sent, released, messages = Mock(), [], []
    port = CallableDevicePort(capture_fn=lambda: frame, ocr_fn=lambda *_: rows, tap_fn=sent,
                              swipe_fn=sent, touch_up_fn=released.append)
    host = Host.__new__(Host)
    host.context = AndroidContextBridge(port, gui_log_fn=messages.append)
    host.input_guard = InputChannelGuard(host.context, NS())
    assert port.touch_down(20, 30, contact=1)
    with patch("ma9_agent.engine.host.ocr_roi", return_value=rows), pytest.raises(FaultError) as error:
        host.read(frame)
    assert error.value.reason == prompt and error.value.fault is Fault.INPUT
    assert released == [1] and messages == [prompt] and not host.input_guard.is_ready()
    for pending in (False, True):
        assert Recovery().plan("trial", error.value.fault, 0, open_start=pending).step is Step.HALT
    with pytest.raises(FaultError, match=prompt):
        host.tap(40, 50)
    with pytest.raises(FaultError, match=prompt):
        swipe_canvas(host, (40, 50), (80, 90), 300)
    sent.assert_not_called()
    assert prompt in receipt("input: " + prompt)[3]


def test_shade_veto_survives_explanations_and_no_page_match():
    rows = (dict(text="蓝牙"), dict(text="飞行模式"), dict(text="购买"))
    risk = assess_risk(rows, explained=rows[:2])
    assert risk.level == Risk.DIALOG and {"system_shade_overlay", "购买"} <= set(risk.words)
    seen = PageCatalog(()).read(Observation(1, 0., None, rows))
    assert seen.raw == risk and not seen.read.controls
    retry = [dict(text="网络波动"), dict(text="重试")]
    assert InputChannelGuard(NS(), NS()).check_screen(retry) is retry


@pytest.mark.parametrize("unranked", [True, False])
def test_trial_scan_survives_picker_and_android_preview(unranked):
    from pathlib import Path
    host = Mock(root=Path(__file__).resolve().parents[2], data_root=None, _trial_last_fuel=None, _trial_memory_session=None)
    car = NS(vehicle_id="best", title="Car", score=1000, fuel=2, max_score=1000, regulated=False, tier="D")
    scanned = [NS(vehicle_id=k, reason=k) for k in ("no_fuel", "below_floor", "locked")]
    result = NS(status=trial_selection.PickerStatus.READY, car=car, candidate=car,
                summary=NS(candidates_seen=[*scanned, car]))
    port = NS(host=host, choose=lambda league: trial_selection.choose_trial_car(host, league)[0])
    memo = NS(port=port, series=Event.TRIAL.value, rejected_trial={}, lobby=dict(league="黄金", unranked=unranked))
    with patch.object(trial_selection, "_open_trial_garage", return_value=None), \
            patch.object(trial_selection, "TrialCardReader"), patch.object(trial_selection, "CarPicker") as picker:
        picker.return_value.pick.return_value = result
        selected = pick_car(memo)
    outcome = receipt(selection=selected.facts, lobby=memo.lobby)
    assert outcome[2] == ("skipped" if unranked else "completed")
    assert outcome[3].endswith("候选跳过明细：#1 无油；#2 分数未达标；#3 未解锁（已避开右侧获取图纸附属卡）")
    assert outcome[-1]["starts_sent"] == 0


from pytest_adapter import pytest_suite

load_tests = pytest_suite(__file__)
