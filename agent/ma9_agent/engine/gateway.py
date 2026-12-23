"""The only place that touches the game.

A workflow asks to press a control by name with a declared effect. The gateway
decides, with one policy table, whether the evidence is good enough. There is
no effect for spending, so a purchase cannot be asked for by name.

Evidence is a run of frames that agree on the page, on the control and on every
risk word of the whole frame. The frame before the input is read completely
once more. When reading it took a while, the whole picture is compared with a
newer capture, so a dialog that opened meanwhile stops the input wherever it is.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from itertools import pairwise, product
from typing import Any, Callable, Mapping
import re

from ..screen_evidence import compact, only
from ..screen_risk import SPEND
from .evidence import Control, Observation, PageCatalog, Risk, Sighting, Tracker
from .ledger import PRESSED, UNRESOLVED, Permit, StartBlocked, StartLedger, StartWithheld
from .purse import Purse


class Effect(str, Enum):
    OPEN = "open"            # Move to another free page.
    BACK = "back"            # Leave the current page.
    DISMISS = "dismiss"      # Close or decline an overlay.
    CONTINUE = "continue"    # Acknowledge something already earned.
    START_RACE = "start_race"


@dataclass(frozen=True)
class Policy:
    frames: int              # Agreeing consecutive sightings required, before the last look.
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
# Daily events print the ticket icon and its number behind the word. Their session has verified both.
_START_WORD = re.compile(r"(?:开始(?:比赛)?|PLAY|START)[今令又A]?!?[012]?")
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
        """One frame, read completely."""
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


GRID = 64, 36        # Cells of 20 pixels on the 720p canvas. A short word fills one, a dialog a hundred.
Cells = frozenset    # Of (column, row).


def changed_cells(before, after, *, limit=12.0) -> Cells:
    """Where the whole picture differs. A resting page of the game differs nowhere, apart from a badge or two."""
    import cv2
    import numpy as np

    if before.shape != after.shape:
        return Cells(product(range(GRID[0]), range(GRID[1])))
    rows, columns = np.nonzero(cv2.resize(cv2.absdiff(before, after), GRID, interpolation=cv2.INTER_AREA)
                               .max(axis=2) > limit)
    return Cells(zip(columns.tolist(), rows.tolist()))


def _grown(cells: Cells) -> Cells:
    return Cells((x + i, y + j) for x, y in cells for i, j in product((-1, 0, 1), repeat=2))


class Gateway:
    DANGER_FRAMES = 3    # Not pressing is always safe, so one bad frame never ends a run.
    SPENDING = frozenset({"spending_label", "hazard_page", "spending_dialog"})
    AGED = .25           # Seconds after which evidence needs another look at the pixels.
    BADGES = 12          # Cells that may keep moving on a page with a Start. Anything larger could be a dialog.
    LOOKS = 12           # Frames an activity may use to prove its Start button.

    def __init__(self, observer: Observer, tap: Callable[[int, int], bool], ledger: StartLedger,
                 *, moved=patch_changed, changed=changed_cells, journal=lambda event, **fields: None):
        self.observer, self._tap, self.ledger = observer, tap, ledger
        self.tracker, self.purse = Tracker(), Purse()
        self._moved, self._changed, self._journal = moved, changed, journal
        self._restless: tuple[str | None, Cells] = None, Cells()   # What moved on this page before it was read again.

    def look(self) -> Sighting:
        sighting = self.observer.look()
        self.tracker.push(sighting)
        return sighting

    def foreign_input(self):
        """Something else sent inputs. Earlier sightings no longer apply."""
        self.tracker.reset()
        self._restless = None, Cells()

    def review(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        """Every precondition of an input, in one place and without side effects."""
        return self._review(lambda seen: seen.read.controls.get(control), control, effect, permit)

    def press(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        """Press a control of the current page. A start needs a permit, and nothing else may have one."""
        return self._deliver(lambda seen: seen.read.controls.get(control), control, effect, permit,
                             lambda target: self._tap(*target.point))

    def start_at(self, point: tuple[int, int], pages: frozenset[str], permit: Permit,
                 send: Callable[[], Any]) -> Dispatch:
        """Start for an activity that sends the tap itself. The same proof, only the button is named by its place."""
        self.foreign_input()
        result = Dispatch(Verdict.HOLD, "not_seen")
        for _ in range(self.LOOKS):
            if (seen := self.look()).page in pages:
                self.purse.read(seen.facts)   # Raises when the account has less than the activity believes.
            result = self._deliver(lambda seen: _start_word(seen, point, pages), "start", Effect.START_RACE, permit,
                                   lambda target: send())
            if result.verdict is not Verdict.HOLD:
                break
            self.observer.clock.sleep(.2)
        return result

    def _review(self, find, name: str, effect: Effect, permit: Permit | None) -> Dispatch:
        now, policy = self.tracker.last, POLICIES[effect]
        hold = lambda reason: Dispatch(Verdict.HOLD, reason)
        veto = lambda reason: Dispatch(Verdict.VETO, reason)
        if now is None or now.page is None or now.spec is None:
            return hold("no_page")
        find = _proven(find, permit)
        target = find(now)
        if target is None:
            return hold(permit and permit.doubt(now) or f"no_control:{name}")
        label = target.label.strip().upper()
        starting = effect is Effect.START_RACE
        if starting != (permit is not None):
            return veto("start_permit")
        if SPEND.search(label) or _SPENDING_LABEL.search(label):
            return veto("spending_label")
        if not starting and _START_LABEL.fullmatch(label) and not target.navigates:
            return veto("start_label")
        risk = now.raw if starting else now.risk   # Nothing explains a word away next to Start.
        if now.spec.hazard:
            # The page is a purchase dialog. Its close control is the only thing it can receive.
            if effect is not Effect.DISMISS or not _HAZARD_LABEL.fullmatch(label):
                return veto("hazard_page")
        else:
            if policy.labels is not None and not policy.labels.fullmatch(label):
                return veto("label_not_allowed")
            if risk.level >= Risk.DIALOG and self.tracker.danger >= self.DANGER_FRAMES:
                return veto("spending_dialog")
            if risk.level > policy.risk:
                return hold("risk:" + ",".join(risk.words))
        frames = self.tracker.agreeing(find, strict=starting)
        # A tolerated word still costs one more agreeing frame than a clean page.
        if (len(frames) < policy.frames + (risk.level > Risk.CLEAR)
                or now.obs.at - frames[-1].obs.at < policy.span):
            return hold("unstable")
        return Dispatch(Verdict.SENT)

    def _deliver(self, find, name: str, effect: Effect, permit: Permit | None,
                 send: Callable[[Control], Any]) -> Dispatch:
        verdict = self._review(find, name, effect, permit)
        if not verdict.dispatched:
            return verdict
        seen = self.look()
        verdict = self._review(find, name, effect, permit)  # Any change started the count over and holds here.
        if not verdict.dispatched:
            return verdict
        if seen.read.provisional:
            return Dispatch(Verdict.HOLD, "provisional")
        target, checked = find(seen), seen.obs.at
        read = [s.obs.frame for s in self.tracker.agreeing(_proven(find, permit), strict=permit is not None)]
        still = lambda: self._still(seen, target, read, effect)
        if self._aged(checked):
            checked = still()    # Reading took a while. Nothing may have moved or opened since.
            if checked is None:
                return Dispatch(Verdict.HOLD, "changed_while_reading")
        self._journal("press", page=seen.page, control=name, label=target.label, effect=effect.value)
        if permit is None:
            return self._send(lambda: send(target))
        self.ledger.arm(permit)  # Raises, and so prevents the input, unless this is durable.
        self._confirm(permit, lambda: not self._aged(checked) or still() is not None)
        sent = self._send(lambda: send(target))
        if sent.verdict is Verdict.SENT:
            self.ledger.advance(PRESSED)
        return sent

    def _aged(self, at: float) -> bool:
        return self.observer.clock.monotonic() - at > self.AGED

    def _still(self, seen: Sighting, target: Control, read: list, effect: Effect) -> float | None:
        """Take one more picture and compare all of it with the frame that was read. None when they differ.

        Only what already moved while the page was being read may move again. Next to a Start that may not be more
        than a few badges. Other pages can have large animations, so for them a place is also excused when it changed
        before and the page was read completely since, and nothing was wrong with it. That way no page waits forever.
        """
        fresh = self.observer.glance()
        late = self._changed(seen.obs.frame, fresh.frame)
        moving = Cells().union(*(self._changed(a, b) for a, b in pairwise(read)))
        if effect is Effect.START_RACE:
            moving = moving if len(moving) <= self.BADGES else Cells()
        elif self._restless[0] == seen.page:
            moving |= self._restless[1]
        news = late - _grown(moving)
        if (not news and not self._moved(seen.obs.frame, fresh.frame, target.box)
                and not self.observer.catalog.visual(fresh.frame)):
            return fresh.at
        self._journal("changed", page=seen.page, effect=effect.value, cells=len(news), some=sorted(news)[:6])
        self.tracker.reset()
        self._restless = seen.page, moving | late
        return None

    def _confirm(self, permit: Permit, unchanged: Callable[[], bool]) -> None:
        """Recording a start takes time as well, so everything that can forbid it is asked once more.

        The entry stays open. This process knows that nothing was sent, but only a person releases a start.
        """
        try:
            reason = None if unchanged() else "page_changed"
            self.observer.check()
            reason = reason or self.ledger.veto() or permit.expired()
        except Stopped:
            reason = "stopped"
        if reason is None:
            return
        self.ledger.advance(UNRESOLVED, reason=f"not_sent:{reason}")
        self._journal("not_sent", id=permit.entry.id, reason=reason)
        if reason == "stopped":
            raise Stopped
        raise (StartBlocked if reason == "page_changed" else StartWithheld)(f"not_sent:{reason}")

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


def _proven(find: Callable[[Sighting], Control | None], permit: Permit | None):
    """With a permit a control only exists on frames that leave no doubt about its start."""
    return find if permit is None else lambda seen: None if permit.doubt(seen) else find(seen)


def _start_word(seen: Sighting, point: tuple[int, int], pages: frozenset[str]) -> Control | None:
    """The printed Start button around one point, only on the pages where its activity expects it."""
    if seen.page not in pages:
        return None
    x, y = point
    word = only(w for w in seen.obs.evidence.region((x - 110, y - 45, x + 130, y + 45), .65)
                if _START_WORD.fullmatch(compact(w.text).upper()))
    return Control("开始", word.point, (round(word.width) + 24, round(word.height) + 16)) if word else None
