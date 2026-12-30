"""Offline system shade, SDK and generic consent regressions."""
from itertools import combinations
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.currency_guard import SpendDecisionStatus, evaluate_purchase_popup
from ma9_agent.engine.evidence import Risk, assess_risk
from ma9_agent.screen_evidence import Evidence
from ma9_agent.screen_risk import (
    CHANNEL_CONSENT_PAUSE_PROMPT, SYSTEM_SHADE_PAUSE_PROMPT,
    detect_channel_or_consent_gate, detect_system_shade_overlay,
    receipt_control_veto, risk_record, risk_words,
)


TOAST = "Hennessey VENOM GT已恢复1个燃料槽"
CONTROLS = (("WLAN",), ("蓝牙",), ("飞行模式",), ("自动旋转", "方向锁定"),
            ("位置信息", "定位服务"), ("移动数据",), ("手电筒",), ("免打扰",),
            ("个人热点",), ("护眼模式",))


def test_prompts():
    assert SYSTEM_SHADE_PAUSE_PROMPT == "检测到系统通知栏或控制中心遮罩，为防误触系统设置已安全暂停，请收起通知栏后点击继续"
    assert CHANNEL_CONSENT_PAUSE_PROMPT == "检测到渠道登录或协议确认页，请手动确认后点击继续"


def test_two_independent_controls_including_aliases():
    for group in CONTROLS:
        assert not detect_system_shade_overlay([*group, *group, TOAST])
    for a, b in combinations(CONTROLS, 2):
        for first in a:
            for second in b:
                assert detect_system_shade_overlay([first, TOAST, second])
    assert detect_system_shade_overlay("ｗ ｌ ａ ｎ 蓝 牙")
    assert not detect_system_shade_overlay(["ＷＬＡＮ", "wlan", "W LAN"])


@pytest.mark.parametrize("height", [720, 802])
@pytest.mark.parametrize("position", [.08, .5, .88], ids=["top", "middle", "bottom"])
@pytest.mark.parametrize("body,shade,gate", [
    ("WLAN自动旋转", True, False),
    ("蓝牙定位服务", True, False),
    ("飞行模式免打扰", True, False),
    ("灵犀互娱进入游戏", False, True),
    ("第三方SDK登录", False, True),
    ("华为帐号授权", False, True),
    ("渠道账号过期请重新登录", False, True),
    ("请勾选《个人信息保护》", False, True),
    ("已阅读并同意《隐私政策》", False, True),
    ("《用户协议》不同意同意", False, True),
    ("网络异常请重试", False, False),
    ("连接失败重试", False, False),
])
def test_every_wrap_with_floating_ball_and_fuel_toast(height, position, body, shade, gate):
    for cut in range(1, len(body)):
        rows = [{"text": body[:cut]}, {"text": "M9", "box": [12, round(position * height), 30, 24]},
                {"text": body[cut:], "confidence": .01}, {"text": TOAST}]
        for source in (rows, Evidence.read(rows), [r["text"] for r in rows]):
            assert detect_system_shade_overlay(source) is shade, (body, cut)
            assert detect_channel_or_consent_gate(source) is gate, (body, cut)
        assert ("system_shade_overlay" in risk_words(rows)) is shade


@pytest.mark.parametrize("labels", [
    [], ["蓝", "币", "飞行", "自动驾驶", "旋转", "手动", "定位", "奖励"],
    ["登录奖励", "账号等级", "同意加入俱乐部"], ["用户协议", "隐私政策", "设置"],
    ["蓝牙耳机已连接", "领取奖励"], ["移动数据", "网络异常", "重试"],
    ["系统提示", "连接失败", "重试"], ["游戏中心", "网络波动", "重新连接"],
])
def test_game_and_retry_are_not_takeover(labels):
    rows = [{"text": t} for t in [*labels, "M9", TOAST]]
    record = risk_record(rows, "check", None)
    assert not record["page"]["system_shade_overlay"]
    assert not record["page"]["channel_or_consent_gate"]
    for original in ("网络异常", "连接失败", "重新连接"):
        if original in labels:
            assert original in risk_words(rows)


def test_account_conflict_keeps_its_own_veto():
    rows = [{"text": "该账号从另一台设备登录"}]
    assert not detect_channel_or_consent_gate(rows)
    assert "另一台设备" in risk_words(rows)


def test_unlocated_login_and_consent_evidence_survive_network_message():
    assert detect_channel_or_consent_gate({"text": "连接失败，请重新登录"})
    assert detect_channel_or_consent_gate(iter(["网络异常", "请勾选", "《用户协议》", "重试"]))
    rows = [{"text": "账号授权"}, {"text": "蓝牙"}, {"text": "手电筒"}]
    original = [r.copy() for r in rows]
    assert detect_system_shade_overlay(rows) and detect_channel_or_consent_gate(rows)
    assert rows == original


@pytest.mark.parametrize("price,expected", [
    ("50蓝币", SpendDecisionStatus.BLOCKED_BLUE_TOKEN),
    ("1,250蓝币", SpendDecisionStatus.BLOCKED_BLUE_TOKEN),
    ("￥6", SpendDecisionStatus.BLOCKED_REAL_MONEY),
    ("￥648", SpendDecisionStatus.BLOCKED_REAL_MONEY),
])
@pytest.mark.parametrize("overlay", [[], ["WLAN", "手电筒"], ["账号授权"], ["同意", "隐私政策", "蓝牙", "个人热点"]])
def test_purchase_stays_blocked_across_cards_and_overlays(price, expected, overlay):
    labels = ["确认购买", "金币", "88,000", "卡包", "×1", "是否消耗", price, "取消"]
    rows = [{"text": label, "confidence": .03} for label in labels]
    before = risk_words(rows)
    rows.extend({"text": label} for label in [*overlay, TOAST, "M9"])
    verdict = evaluate_purchase_popup(labels[0], "".join(labels[1:]), "取消", price)
    assert not verdict.allowed and verdict.status == expected
    assert assess_risk(rows).level == Risk.DIALOG
    assert receipt_control_veto(rows, None)
    assert risk_words(rows)[:len(before)] == before
    record = risk_record(rows, "tap", None)
    assert set(record) == {"page", "proposed"}
    assert record["proposed"] == dict(action="tap", target=None, nearby=[])
    assert record["page"]["cues"] == list(before)
    assert record["page"]["system_shade_overlay"] is ("手电筒" in overlay or "蓝牙" in overlay)
    assert record["page"]["channel_or_consent_gate"] is ("账号授权" in overlay or "同意" in overlay)


def test_nonzero_ticket_and_shade_cannot_cancel_each_other():
    rows = [{"text": t} for t in ("确认", "购买门票", "25", "手电筒", "方向锁定")]
    assert {"购买", "门票", "system_shade_overlay"} <= set(risk_words(rows))
    assert receipt_control_veto(rows, None)
    assert assess_risk(rows).level == Risk.DIALOG


from pytest_adapter import pytest_suite

load_tests = pytest_suite(__file__)
