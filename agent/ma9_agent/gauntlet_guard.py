"""Stop, frame ownership and local evidence for one Gauntlet daily run."""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Callable
import json
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

import cv2
import numpy as np

from .common_popups import PopupCategory, classify_common_popup
from .currency_guard import is_forbidden_purchase_visual
from .mp_control import cancellable_sleep, click, stopping
from .mp_stats import parse_top_bar_currencies


FULL = (0, 0, 1280, 720)
_NEW_FRAME = object()
# Even a weak OCR read may veto an action. Only high-quality reads can permit one.
_SPEND = re.compile(
    r"购买|买票|补票|充值|支付|消耗|花费|付款|蓝币|点券|代币|补油|补充油量|加油|"
    r"广告|礼包|门票|票数不足|[¥￥$€£]|BUY|PURCHASE|PAYNOW|SPEND|VOUCHER|TOKENS?|"
    r"REFILL|WATCHAD|TICKETS?|CNY|USD|RMB|\d(?:元|円)"
)
_CRITICAL = re.compile(
    r"异地登录|其他设备|另一台设备|重新登录|网络异常|网络中断|连接中断|断开连接|"
    r"连接超时|连接失败|连接错误|重新连接|网络错误|服务器错误|断线|掉线|重连|"
    r"DISCONNECT|LOGGEDINELSEWHERE|CONNECTIONLOST|CONNECTIONERROR|RECONNECT"
)


def compact(text):
    return "".join(unicodedata.normalize("NFKC", str(text)).upper().split())


def merged(words):
    return "".join(compact(w.get("text", "")) for w in words)


class Halt(Exception):
    """End the current run, including nested reads. Never request another frame."""

    def __init__(self, reason, status="stop_safety_blocked"):
        super().__init__(reason)
        self.reason = reason
        self.status = status


@dataclass(frozen=True)
class GuardedHook:
    """A hook can share the caller's frame and balance without changing its public API."""
    run: Callable

    def __call__(self, context, *args, **kwargs):
        return self.run(context, *args, guard=None, **kwargs)


@dataclass(frozen=True)
class Sample:
    frame: np.ndarray
    words: list[dict]
    blue: int | None
    coins: int | None


def reject_risk(sample, *, words=None, popup=None):
    """Check an entire screen including weak spend words, even outside a dialog."""
    text = merged(sample.words if words is None else words)
    if popup and popup.category is PopupCategory.SYSTEM_CRITICAL:
        raise Halt("popup:" + popup.kind.value, "stop_handoff_critical")
    if _CRITICAL.search(text):
        raise Halt("account_or_network_interruption", "stop_handoff_critical")
    if popup and popup.category in (PopupCategory.CURRENCY_SAFETY, PopupCategory.INTERRUPTION):
        raise Halt("popup:" + popup.kind.value)
    if _SPEND.search(text) or is_forbidden_purchase_visual(sample.frame):
        raise Halt("spend_or_refill_prompt")


def require_clear(sample, *, words=None, allow_close_x=True):
    """For a nested transaction no other popup may inherit the designated input."""
    rows = sample.words if words is None else words
    popup = classify_common_popup(rows, frame=sample.frame, inspect_loading_overlay=True,
                                  allow_generic_close_x=allow_close_x)
    reject_risk(sample, words=rows, popup=popup)
    if popup:
        raise Halt("unexpected_popup:" + popup.kind.value)


class DailyGuard:
    """The latest decision frame is kept in memory, never recaptured on error."""

    def __init__(self, context, capture_fn, ocr_fn, sleep, evidence_dir):
        self.context = context
        self.capture_fn = capture_fn
        self.ocr_fn = ocr_fn
        self._sleep = cancellable_sleep(context, sleep)
        self.evidence_dir = evidence_dir
        self.frame = None
        self.stage = "observe"
        self.baseline = self.latest = None
        self.decrease = None
        self.readings = 0

    def check(self):
        if stopping(self.context):
            raise Halt("tasker_stopping", "stopped")

    def wait(self, seconds):
        self.check()
        self._sleep(seconds)
        self.check()

    def invoke(self, hook, *args, verify_return=None):
        """Keep the two-argument boolean contract for injected race drivers.

        The production driver also waits for the caller's receipt before it
        commits a series slot. Reject every non-boolean result without reading.
        """
        self.check()
        if isinstance(hook, GuardedHook):
            if verify_return is not None:
                result = hook.run(self.context, *args, guard=self, verify_return=verify_return)
            else:
                result = hook.run(self.context, *args, guard=self)
        else:
            result = hook(self.context, *args)
            self.check()
            if result is True and verify_return is not None:
                verify_return()
        self.check()
        return result

    def tap(self, point, reason):
        self.check()
        if not point or not (0 <= point[0] < 1280 and 0 <= point[1] < 720):
            raise Halt("invalid_target:" + reason, "stop_missing_target")
        success = click(self.context, *point)
        self.check()
        if not success:
            raise Halt(reason, "stop_click_failed")

    def keep(self, frame, stage):
        self.check()
        self.stage = stage
        self.frame = None
        if not isinstance(frame, np.ndarray) or frame.shape != (720, 1280, 3) or frame.dtype != np.uint8:
            raise Halt("invalid_frame")
        self.frame = frame
        return frame

    def capture(self, stage, *, source=None):
        self.check()
        self.stage = stage
        self.frame = None
        acquire = self.capture_fn if source is None else source
        return self.keep(acquire(self.context), stage)

    def observe(self, frame, words, stage):
        """Accept only an icon-backed blue balance. Never ignore a visible decrease."""
        self.keep(frame, stage)
        raw = [parse_top_bar_currencies([row]) for row in words
               if type(row.get("confidence")) in (float, int) and .80 <= row["confidence"] <= 1]
        amounts = {r["blue_tokens"] for r in raw if r["blue_tokens"] is not None}
        gold = {r["coins"] for r in raw if r["coins"] is not None}
        if len(amounts) > 1:
            raise Halt("blue_tokens_conflicting")
        value = parse_top_bar_currencies(words, frame=frame)["blue_tokens"] if amounts else None
        if self.latest is not None and amounts and min(amounts) < self.latest:
            self.decrease = [self.latest, min(amounts)]
            if value is not None:
                self.latest = value
                self.readings += 1
            raise Halt("blue_tokens_decreased")
        if value is not None:
            if self.baseline is None:
                self.baseline = value
            self.latest = value
            self.readings += 1
        self.check()
        return Sample(frame, words, value, next(iter(gold)) if len(gold) == 1 else None)

    def read(self, stage, *, frame=_NEW_FRAME):
        if frame is _NEW_FRAME:
            frame = self.capture(stage)
        else:
            self.keep(frame, stage)
        self.check()
        words = list(self.ocr_fn(self.context, frame, FULL))
        self.check()
        return self.observe(frame, words, stage)

    def evidence(self, status, reason):
        record = dict(stage=self.stage, status=status, reason=reason)
        if self.decrease:
            record["blue_tokens_decrease"] = self.decrease
        if self.evidence_dir is None or stopping(self.context):
            return record
        try:
            folder = Path(self.evidence_dir) / uuid4().hex
            folder.mkdir(parents=True, exist_ok=False)
            record["case"] = folder.name
            if self.frame is not None:
                ok, data = cv2.imencode(".png", self.frame)
                if ok:
                    (folder / "frame.png").write_bytes(data.tobytes())
                    record["frame"] = "frame.png"
            (folder / "report.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")
        except Exception as exc:
            record["write_error"] = type(exc).__name__
        return record
