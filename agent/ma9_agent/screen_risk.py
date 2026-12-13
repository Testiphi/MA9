"""Shared negative evidence. Confidence and location never erase a risk word."""
from __future__ import annotations

import re

from .screen_evidence import merged


# Even a weak OCR read may veto an action. Only high-quality reads can permit one.
SPEND = re.compile(
    r"购买|买票|补票|充值|支付|消耗|花费|付款|蓝币|点券|代币|补油|补充油量|加油|"
    r"广告|礼包|门票|票数不足|[¥￥$€£]|BUY|PURCHASE|PAYNOW|SPEND|VOUCHER|TOKENS?|"
    r"REFILL|WATCHAD|TICKETS?|CNY|USD|RMB|\d(?:元|円)"
)
CRITICAL = re.compile(
    r"异地登录|其他设备|另一台设备|重新登录|网络异常|网络中断|连接中断|断开连接|"
    r"连接超时|连接失败|连接错误|重新连接|网络错误|服务器错误|断线|掉线|重连|"
    r"DISCONNECT|LOGGEDINELSEWHERE|CONNECTIONLOST|CONNECTIONERROR|RECONNECT"
)


def risk_words(rows):
    """Return the matched cues, without persisting account identifiers or OCR lines."""
    text = merged(rows)
    return tuple(m.group() for rx in (CRITICAL, SPEND) for m in rx.finditer(text))


def untrusted_risk(raw, reliable):
    """Weak evidence may veto, never authorize. Catch split words and duplicate hits."""
    if len(raw) == len(reliable):
        return False
    return risk_words(raw) != risk_words(reliable)
