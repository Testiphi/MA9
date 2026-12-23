"""The only place that touches the game.

A workflow asks to press a control by name with a declared effect. The gateway
decides, with one policy table, whether the evidence is good enough. There is
no effect for spending, so a purchase cannot be expressed, let alone allowed.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Mapping
import re

from ..screen_risk import SPEND
from .evidence import Observation, PageCatalog, Risk, Sighting, Tracker
from .ledger import PRESSED, Permit, StartLedger


class Effect(str, Enum):
    OPEN = "open"            # Move to another free page.
    BACK = "back"            # Leave the current page.
    DISMISS = "dismiss"      # Close or decline an overlay.
    CONTINUE = "continue"    # Acknowledge something already earned.
    START_RACE = "start_race"


@dataclass(frozen=True)
class Policy:
    frames: int              # Identical consecutive sightings required.
    span: float              # Seconds those sightings must cover.
    risk: Risk               # Highest tolerated grade.
    labels: re.Pattern | None = None  # Positive list. None accepts any label without spending words.


_CLOSE = r"[X×✕+]|关闭|取消|稍后.*|暂不|下次再说|错失机会|不用了|重试|重新连接|继续比赛|返回游戏|恢复游戏"
POLICIES: Mapping[Effect, Policy] = {
    Effect.OPEN: Policy(2, .15, Risk.GLYPH),
    Effect.BACK: Policy(2, .15, Risk.NOUN, re.compile(r"返回|主页|<")),
    Effect.DISMISS: Policy(2, .15, Risk.NOUN, re.compile(rf"{_CLOSE}|确定|知道了|我知道了|OK")),
    Effect.CONTINUE: Policy(2, .15, Risk.GLYPH,
                            re.compile(r"继续|确定|领取|下一步|点击继续|点击任意位置(?:继续|跳过)|CONTINUE|NEXT|OK")),
    Effect.START_RACE: Policy(3, .40, Risk.CLEAR, re.compile(r"开始|开始比赛|PLAY|START")),
}
_HAZARD_LABEL = re.compile(_CLOSE)
_START_LABEL = POLICIES[Effect.START_RACE].labels
# Labels are short, so this list can be far broader than one applied to a whole frame.
# "跳过" is left out on purpose: it is a page of its own, declared by the workflow that owns it.
_SPENDING_LABEL = re.compile(
    r"\d|[¥￥$€£]|买|购|充值|充能|补充|补油|补票|加油|燃料|油|票|蓝币|代币|点券|现金|金币|价|支付|付款|消耗|花费|"
    r"解锁|升级|升星|兑换|礼包|商店|商城|订阅|广告|观看|刷新|抽|开包|"
    r"BUY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|\bADS?\b|REFRESH")


class Verdict(str, Enum):
    SENT = "sent"        # Dispatched and acknowledged.
    UNSURE = "unsure"    # Dispatched, but the device did not confirm it.
    HOLD = "hold"        # Not sent. Look again.
    VETO = "veto"        # Not sent. Looking again will not help.


@dataclass(frozen=True)
class Dispatch:
    verdict: Verdict
    reason: str = ""

    @property
    def dispatched(self):
        return self.verdict in (Verdict.SENT, Verdict.UNSURE)


class Stopped(RuntimeError):
    """The player or host asked to stop. Never treated as a failure."""


class Observer:
    """Owns capture and OCR, and numbers every frame."""

    def __init__(self, capture: Callable[[], Any], recognize: Callable[[Any], list], catalog: PageCatalog,
                 clock, stopping: Callable[[], bool]):
        self._capture, self._recognize = capture, recognize
        self.catalog, self.clock, self.stopping = catalog, clock, stopping
        self.seq = 0

    def check(self):
        if self.stopping():
            raise Stopped

    def glance(self) -> Observation:
        """Pixels only. Good for confirming a button did not move, never for a new decision."""
        self.check()
        frame = self._capture()
        self.check()
        self.seq += 1
        return Observation(self.seq, self.clock.monotonic(), frame)

    def look(self) -> Sighting:
        shot = self.glance()
        rows = tuple(self._recognize(shot.frame))
        self.check()
        return self.catalog.read(Observation(shot.seq, shot.at, shot.frame, rows))


def patch_changed(before, after, box, *, limit=14.0) -> bool:
    """Compare one button between two frames of the same geometry."""
    import cv2

    if before is None or after is None or not hasattr(before, "shape"):
        return before is not after and before != after
    if before.shape != after.shape:
        return True
    x, y, w, h = box
    top, left = max(0, y), max(0, x)
    a, b = before[top:y + h, left:x + w], after[top:y + h, left:x + w]
    return not a.size or cv2.absdiff(a, b).mean() > limit


class Gateway:
    DANGER_FRAMES = 3    # Not pressing is always safe, so one bad frame never ends a run.
    SPENDING = frozenset({"spending_label", "hazard_page", "spending_dialog"})

    def __init__(self, observer: Observer, tap: Callable[[int, int], bool], ledger: StartLedger,
                 *, moved=patch_changed, journal=lambda event, **fields: None):
        self.observer, self._tap, self.ledger = observer, tap, ledger
        self.tracker = Tracker()
        self._moved, self._journal = moved, journal
        self.inputs = 0

    def look(self) -> Sighting:
        sighting = self.observer.look()
        self.tracker.push(sighting)
        return sighting

    def foreign_input(self):
        """A delegated activity sent its own inputs. Earlier sightings no longer apply."""
        self.inputs += 1
        self.tracker.reset()

    def review(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        """Every precondition of an input, in one place and without side effects."""
        now, policy = self.tracker.last, POLICIES[effect]
        hold = lambda reason: Dispatch(Verdict.HOLD, reason)
        veto = lambda reason: Dispatch(Verdict.VETO, reason)
        if now is None or now.page is None or now.spec is None:
            return hold("no_page")
        target = now.read.controls.get(control)
        if target is None:
            return hold(f"no_control:{control}")
        label = target.label.strip().upper()
        if (effect is Effect.START_RACE) != (permit is not None):
            return veto("start_permit")
        if SPEND.search(label) or _SPENDING_LABEL.search(label):
            return veto("spending_label")
        if permit is None and _START_LABEL.fullmatch(label) and not target.navigates:
            return veto("start_label")
        if now.spec.hazard:
            # The page is a purchase dialog. Its close control is the only thing it can receive.
            if effect is not Effect.DISMISS or not _HAZARD_LABEL.fullmatch(label):
                return veto("hazard_page")
        else:
            if policy.labels is not None and not policy.labels.fullmatch(label):
                return veto("label_not_allowed")
            if now.risk.level >= Risk.DIALOG and self.tracker.danger >= self.DANGER_FRAMES:
                return veto("spending_dialog")
            if now.risk.level > policy.risk:
                return hold("risk:" + ",".join(now.risk.words))
        # A tolerated symbol still costs one more agreeing frame than a clean page.
        need = policy.frames + (now.risk.level > Risk.CLEAR)
        if self.tracker.streak < need or self.tracker.span < policy.span:
            return hold("unstable")
        return Dispatch(Verdict.SENT)

    def press(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        verdict = self.review(control, effect, permit)
        if not verdict.dispatched:
            return verdict
        seen = self.tracker.last
        target = seen.read.controls[control]
        fresh = self.observer.glance()
        if self._moved(seen.obs.frame, fresh.frame, target.box):
            self.tracker.reset()
            return Dispatch(Verdict.HOLD, "control_moved")
        self._journal("press", page=seen.page, control=control, label=target.label, effect=effect.value)
        send = lambda: self._tap(*target.point)
        return self.launch(permit, send) if permit is not None else self._send(send)

    def launch(self, permit: Permit, send: Callable[[], Any]) -> Dispatch:
        """Send the one input a permit allows, for a control or on behalf of an activity."""
        self.ledger.arm(permit)  # Raises, and so prevents the input, unless this is durable.
        sent = self._send(send)
        if sent.verdict is Verdict.SENT:
            self.ledger.advance(PRESSED)
        return sent

    def _send(self, send: Callable[[], Any]) -> Dispatch:
        self.foreign_input()
        try:
            return Dispatch(Verdict.SENT if send() else Verdict.UNSURE)
        except Stopped:
            raise
        except Exception as exc:
            # The device may have acted before failing to answer.
            self._journal("press_error", error=type(exc).__name__)
            return Dispatch(Verdict.UNSURE, type(exc).__name__)
