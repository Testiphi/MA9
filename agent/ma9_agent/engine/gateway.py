"""The only place that touches the game.

A workflow asks to press a control by name with a declared effect. The gateway
decides, with one policy table, whether the evidence is good enough. There is
no effect for spending, so a purchase cannot be asked for by name.

Evidence is a run of frames that agree on the page, on the control and on every
risk word of the whole frame. The frame before the input is read completely
once more. When reading it took a while, the whole picture is compared with a
newer capture, so whatever opened meanwhile stops the input wherever it is. One
single frame that was read has to vouch for all of the newer picture. Two halves
of a word are harmless on two frames, and the word is not. Where the picture
differs from that frame it is read now, and whatever this reading leaves
unexplained starts the evidence over. No place and no animation is exempt.

The last of these checks runs right in front of the device: behind the logs of
an activity on both hosts, and on Android also behind a pause of the player.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from itertools import combinations, product
import math
from typing import Any, Callable, Mapping
import re

from ..screen_evidence import compact, confidence, only
from ..screen_risk import SPEND
from ..settlement_watch import SettlementWindow
from ..viewport import layout_of_frame
from .closeup import SCALES, add_rows, one_place, read_difference, with_difference
from .evidence import Control, Observation, PageCatalog, Risk, Sighting, Tracker
from .ledger import PRESSED, UNRESOLVED, LedgerError, Permit, StartBlocked, StartLedger, StartWithheld
from .purse import Purse
from .recovery import Fault, FaultError, storage_failed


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
_START_WORD = re.compile(r"(?:开始(?:比赛)?|PLAY|START)[今令又A]?!?([012])?")
PULSE = "start_in_pulse"   # The only doubt that says nothing against a start. The next frame decides.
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


@dataclass(frozen=True)
class Request:
    """What a workflow asks for, and how its control is found on a frame."""

    name: str
    effect: Effect
    permit: Permit | None
    find: Callable[[Sighting], Control | None]

    def target(self, seen: Sighting) -> Control | None:
        """With a permit a control only exists on frames that leave no doubt about its start."""
        return None if self.permit and self.permit.doubt(seen) else self.find(seen)

    def idle(self, seen: Sighting) -> bool:
        return self.permit is not None and self.permit.doubt(seen) == PULSE


@dataclass(frozen=True)
class Proof:
    """A control that may be pressed, and what was seen for it."""

    seen: Sighting
    target: Control
    read: tuple[Sighting, ...]   # Every frame that was read for it, the newest first.
    at: float                    # When the latest picture was taken that agrees with one of them.


class Outdated(RuntimeError):
    """The page changed before an input that is not a start reached the device. Nothing was sent."""


class Stopped(RuntimeError):
    """The player or host asked to stop. Never treated as a failure."""


def _no_picture(exc: Exception) -> bool:
    """One capture or one reading failed. That says nothing about the run, and nothing was sent because of it."""
    return (isinstance(exc, (RuntimeError, OSError, ValueError)) and not storage_failed(exc)
            and not isinstance(exc, (Stopped, Outdated, LedgerError, StartBlocked, FaultError)))


class Observer:
    """Owns capture and OCR, and numbers every frame."""

    SLOW = .5            # Seconds a capture usually stays below.
    QUICK = .18          # A device that reads a frame in this time reads a changed one completely.

    def __init__(self, capture: Callable[[], Any], recognize: Callable[[Any], list], catalog: PageCatalog,
                 clock, stopping: Callable[[], bool], *, parts: Callable[[Any, list, float], list | None] | None = None):
        # ``recognize(frame)`` reads a whole frame, ``parts(frame, places, scale)`` only some places of it, enlarged.
        self._capture, self._recognize, self._parts = capture, recognize, parts
        self.catalog, self.clock, self.stopping = catalog, clock, stopping
        self.seq = 0
        self.reading = math.inf        # Seconds the latest complete reading took.

    @property
    def in_parts(self) -> bool:
        """Is this device too slow to read a whole frame each time something changed?"""
        return self.reading > self.QUICK

    def check(self):
        if self.stopping():
            raise Stopped

    def glance(self) -> Observation:
        """Pixels only. Good for confirming a button did not move, never for a new decision."""
        self.check()
        began = self.clock.monotonic()
        frame = self._capture()
        self.check()
        self.seq += 1
        at = self.clock.monotonic()      # A slow device may have taken the picture as early as it was asked for.
        return Observation(self.seq, began if at - began > self.SLOW else at, frame, done=at)

    def look(self) -> Sighting:
        """One frame, read completely."""
        return self.read(self.glance())

    def read(self, shot: Observation) -> Sighting:
        began = self.clock.monotonic()
        rows = tuple(self._recognize(shot.frame))
        self.reading = self.clock.monotonic() - began
        self.check()
        return self.catalog.read(replace(shot, rows=rows))

    def identify(self, frame) -> Sighting:
        """Read a frame that an activity captured. It never counts as a frame of the engine."""
        rows = tuple(self._recognize(frame))
        self.check()
        return self.catalog.read(Observation(0, self.clock.monotonic(), frame, rows))

    def reread(self, seen: Sighting, fresh: Observation, cells: Cells, *, faint=False) -> Sighting | None:
        """The newer picture, read completely or only where it differs from ``seen``.

        A slow device does the latter, and a second time larger if the picture is still new enough then. Every word that
        touches such a place is read again as a whole. Where something ``faint`` may be printed, the difference of the
        two pictures is read in the same pass. The page, its controls and all risk words are then judged from the
        beginning. That can only forbid something. A single reading can miss a word or take a price for a number, so
        ``unexplained`` decides whether it was enough. None when the host cannot read a part of a frame.
        """
        if self._parts is None:
            return None
        if not self.in_parts:
            return self.read(fresh)
        places = _areas(cells, fresh.frame.shape, [r["box"] for r in seen.obs.rows if r.get("box")])
        rows = [r for r in seen.obs.rows if not any(_overlap(p, r.get("box")) for p in places)]
        new, picture, height = [], fresh.frame, fresh.frame.shape[0]
        if faint and places:
            picture, places = with_difference(seen.obs.frame, picture, places)
        for scale in SCALES if places else ():
            began = self.clock.monotonic()
            found = self._parts(picture, places, scale)
            self.check()
            if found is None:
                if scale == SCALES[0]:
                    return self.read(fresh)     # Too much of the picture is new.
                break
            new = add_rows(new, read_difference(found, height) if faint else found)
            now = self.clock.monotonic()
            if now + (now - began) - fresh.at > self.QUICK:
                break
        return self.catalog.read(replace(fresh, rows=(*rows, *new)))

    def shows(self, page: str, *, looks=5) -> bool:
        """Is this page open? For pages that forbid something, so a single frame that says so is enough."""
        for _ in range(looks):
            if self.look().page == page:
                return True
            self.clock.sleep(.3)
        return False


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


def changed_cells(before, after, *, limit=12.0, level=16, strokes=6) -> Cells:
    """Where the whole picture differs. A resting page of the game differs nowhere, apart from its badges.

    The mean of a cell shows a shade. A faint word covers little of a cell and hides in it, so the pixels that differ
    clearly are counted as well: fewer than ``strokes`` of them were never legible for the OCR of the project.
    """
    import cv2
    import numpy as np

    if before.shape != after.shape:
        return Cells(product(range(GRID[0]), range(GRID[1])))
    apart = cv2.absdiff(before, after)
    clear = (apart.max(axis=2) > level).astype(np.float32)
    share = cv2.resize(clear, GRID, interpolation=cv2.INTER_AREA) * (clear.size / (GRID[0] * GRID[1]))
    shade = cv2.resize(apart, GRID, interpolation=cv2.INTER_AREA).max(axis=2)
    rows, columns = np.nonzero((shade > limit) | (share > strokes - .5))
    return Cells(zip(columns.tolist(), rows.tolist()))


def _box_cells(bounds, shape) -> Cells:
    across, down = GRID[0] / shape[1], GRID[1] / shape[0]
    left, top, right, bottom = bounds
    return Cells(product(range(max(0, math.floor(left * across)), min(GRID[0], math.ceil(right * across))),
                         range(max(0, math.floor(top * down)), min(GRID[1], math.ceil(bottom * down)))))


def lively_cells(seen: Sighting) -> Cells:
    """The places of this page that are known to shimmer by themselves."""
    if not seen.spec.lively:
        return Cells()
    frame = seen.obs.frame
    place = layout_of_frame(frame).bounds_ltrb_to_canvas
    return Cells().union(*(_box_cells(place(area, anchor, v_anchor=vertical), frame.shape)
                           for area, anchor, vertical in seen.spec.lively))


def new_strokes(before, after, cells: Cells, known=(), *, faint=False) -> int:
    """How long is the largest thing printed in these cells that was not there before, apart from the words in the
    boxes ``known``? In pixels, and 0 when there is none.

    Light that passes over a page has no edges, print has. Measured on real captures: the shine of the tabs and of the
    button leaves less than 24 clear pixels between any two of its phases, as a rule, and most prices leave more.

    Pale print can hide below that, above all on the lines of an icon. ``faint`` looks at the edges of the difference
    instead, of which a line that was there explains as much as it is strong itself. That missed no print which could be
    read in a whole frame, but every other change of the light looks like some, so it is only a reason to look closer.
    """
    import cv2
    import numpy as np

    if before.shape != after.shape:
        return max(after.shape[:2])
    mask = np.zeros(after.shape[:2], bool)
    for left, top, right, bottom in (_cell_place(cell, after.shape) for cell in cells):
        mask[top:bottom, left:right] = True
    for x, y, w, h in known:
        mask[max(0, y - 3):y + h + 3, max(0, x - 3):x + w + 3] = False

    def edges(part):
        return cv2.absdiff(part, cv2.GaussianBlur(part, (0, 0), 2)).max(axis=2)
    count, longest = 0, 0
    for left, top, right, bottom in _areas(cells, after.shape, ()):
        area = slice(top, bottom), slice(left, right)
        if not mask[area].any():
            continue
        there = cv2.dilate(edges(before[area]), np.ones((3, 3), np.uint8))
        if faint:
            new = edges(after[area].astype(np.float32) - before[area].astype(np.float32)) > 8.0 + there
        else:
            new = (edges(after[area]) > 24) & (there < 12)
        new = (new & mask[area]).astype(np.uint8)
        mask[area] = False           # Two areas may touch.
        count += np.count_nonzero(new)
        # The figures of a price stand closer together than this.
        _, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(new, np.ones((9, 9), np.uint8)))
        longest = max(longest, *(max(w, h) - 8 for _, _, w, h, _ in stats[1:].tolist()), 0)
    return longest if count >= (12 if faint else 24) else 0


NOISE = .3           # An icon is read as some letter now and then, with less confidence than any word.
_CLOCK = re.compile(r"(?:\d{1,2}(?:天|小时|[时分秒]))+")    # How the game prints the time that is left, on every page.


def unexplained(before: Sighting, after: Sighting, cells: Cells, strokes=new_strokes, moving=Cells(), size=0) -> str | None:
    """What a newer picture shows in the places that changed, and the older frame does not account for.

    A word is accounted for when it was there before, and so is one of which only a clock went on. Where nothing was
    read, or not the same, only the pixels can tell whether something is printed. So an empty reading of a small place
    is no answer, and neither is a number where another reading would have found a price. Of the places that are known
    to be ``moving`` the pixels say nothing, and neither do things up to a ``size`` that are known to come and go.
    """
    places = [_cell_place(cell, after.obs.frame.shape) for cell in cells]
    words = [r for r in after.obs.rows if r.get("box") and not 0 <= confidence(r, 1.0) < NOISE
             and any(_overlap(place, r["box"]) for place in places)]

    text = lambda row: _CLOCK.sub("#", compact(row.get("text")).upper())
    known = [r["box"] for r in words
             if any(text(r) == text(old) for old in before.obs.rows if old.get("box") and one_place(r, old))]
    if len(known) < len(words):
        return "words"
    return "strokes" if strokes(before.obs.frame, after.obs.frame, cells - moving, known) > size else None


def _cell_place(cell, shape) -> tuple[int, int, int, int]:
    (column, row), across, down = cell, shape[1] / GRID[0], shape[0] / GRID[1]
    return math.floor(column * across), math.floor(row * down), math.ceil((column + 1) * across), math.ceil((row + 1) * down)


def _overlap(place, box) -> bool:
    if not box:
        return False
    x, y, w, h = box
    return place[0] < x + w and x < place[2] and place[1] < y + h and y < place[3]


def _areas(cells: Cells, shape, boxes) -> list[tuple[int, int, int, int]]:
    """Few rectangles around these cells, with a cell of margin, that cut through no word of ``boxes``."""
    import cv2
    import numpy as np

    mask = np.zeros(GRID[::-1], np.uint8)
    for column, row in cells:
        mask[row, column] = 1
    _, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(mask, np.ones((3, 3), np.uint8)))
    across, down = shape[1] / GRID[0], shape[0] / GRID[1]
    todo = [(math.floor(x * across), math.floor(y * down), math.ceil((x + w) * across), math.ceil((y + h) * down))
            for x, y, w, h, _ in stats[1:].tolist()]
    boxes, done = list(boxes), []
    while todo:
        place = todo.pop()
        touched = [b for b in boxes if _overlap(place, b)]
        others = [p for p in (*todo, *done) if _overlap(place, (p[0], p[1], p[2] - p[0], p[3] - p[1]))]
        if not touched and not others:
            done.append(place)
            continue
        boxes = [b for b in boxes if b not in touched]
        todo, done = [p for p in todo if p not in others], [p for p in done if p not in others]
        around = [place, *others, *((x - 4, y - 4, x + w + 4, y + h + 4) for x, y, w, h in touched)]
        todo.append((max(0, min(p[0] for p in around)), max(0, min(p[1] for p in around)),
                     min(shape[1], max(p[2] for p in around)), min(shape[0], max(p[3] for p in around))))
    return done


class _LastCheck(SettlementWindow):
    """Asked by either host immediately before an input leaves for the device, however long its caller took.

    The kernel already has such a place for the inputs of a settlement: ``mp_control.click`` asks after everything
    it prepares, and the port of Android asks again after a pause.
    """

    def __init__(self, ask: Callable[[], Any]):
        super().__init__(math.inf)
        self._ask, self.passed, self.refused = ask, False, None

    def check(self):
        pass         # The time limits of the run are part of the question.

    def ask(self):
        try:
            self._ask()
        except Exception as exc:
            self.refused = exc     # Also when the activity catches it.
            raise

    def check_input(self, kind=None):
        if self.refused:
            raise self.refused
        if kind is not None and self.passed:
            raise RuntimeError("one permission sends one input")
        self.ask()
        self.passed = True


class Gateway:
    DANGER_FRAMES = 3    # Not pressing is always safe, so one bad frame never ends a run.
    SPENDING = frozenset({"spending_label", "hazard_page", "spending_dialog"})
    AGED = .25           # Seconds after which evidence needs another look at the pixels.
    STALE = 2.0          # Seconds one capture may take when it shows the page as it is now.
    REREADS = 3          # Times a picture that keeps changing is read again before the input is given up for now.
    LOOKS = 12           # Frames an activity may use to prove its Start button.

    def __init__(self, observer: Observer, tap: Callable[[int, int], bool], ledger: StartLedger,
                 *, moved=patch_changed, changed=changed_cells, strokes=new_strokes,
                 journal=lambda event, **fields: None):
        self.observer, self._tap, self.ledger = observer, tap, ledger
        self.tracker, self.purse = Tracker(), Purse()
        self._moved, self._changed, self._strokes, self._journal = moved, changed, strokes, journal

    def look(self) -> Sighting:
        return self._saw(self.observer.look())

    def _saw(self, sighting: Sighting) -> Sighting:
        self.tracker.push(sighting)
        self.purse.watch(sighting)
        return sighting

    def foreign_input(self):
        """Something else sent inputs. Earlier sightings no longer apply."""
        self.tracker.reset()
        self.purse.interrupt()

    def review(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        """Every precondition of an input, in one place and without side effects."""
        return self._review(_named(control, effect, permit))

    def press(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        """Press a control of the current page. A start needs a permit, and nothing else may have one."""
        return self._deliver(_named(control, effect, permit), lambda target: self._tap(*target.point))

    def start_at(self, point: tuple[int, int], pages: frozenset[str], permit: Permit,
                 send: Callable[[], Any]) -> Dispatch:
        """Start for an activity that sends the tap itself. The same proof, only the button is named by its place."""
        self.foreign_input()
        request = Request("start", Effect.START_RACE, permit, lambda seen: _start_word(seen, point, pages, permit.price))
        result = Dispatch(Verdict.HOLD, "not_seen")
        for _ in range(self.LOOKS):
            if (seen := self.look()).page in pages:
                self.purse.read(seen.facts)   # Raises when the account has less than the activity believes.
            result = self._deliver(request, lambda target: send())
            if result.verdict is not Verdict.HOLD:
                break
            self.observer.clock.sleep(.2)
        return result

    def _review(self, request: Request) -> Dispatch:
        now, permit, effect = self.tracker.last, request.permit, request.effect
        policy = POLICIES[effect]
        hold = lambda reason: Dispatch(Verdict.HOLD, reason)
        veto = lambda reason: Dispatch(Verdict.VETO, reason)
        if now is None or now.page is None or now.spec is None:
            return hold("no_page")
        target = request.target(now)
        if target is None:
            return hold(permit and permit.doubt(now) or f"no_control:{request.name}")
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
        frames = self.tracker.agreeing(request.target, strict=starting, idle=request.idle)
        # A tolerated word still costs one more agreeing frame than a clean page.
        if (len(frames) < policy.frames + (risk.level > Risk.CLEAR)
                or now.obs.at - frames[-1].obs.at < policy.span):
            return hold("unstable")
        return Dispatch(Verdict.SENT)

    def _deliver(self, request: Request, send: Callable[[Control], Any]) -> Dispatch:
        proof = self._prove(request)
        if isinstance(proof, Dispatch):
            return proof
        self._journal("press", page=proof.seen.page, control=request.name, label=proof.target.label,
                      effect=request.effect.value)
        if request.permit is None:
            def ask():
                nonlocal proof
                self.observer.check()
                try:
                    fresh = self._current(proof, request)
                except Exception as exc:
                    if _no_picture(exc):
                        raise Outdated from exc
                    raise
                if isinstance(fresh, Dispatch) or not fresh.target.same(proof.target):
                    raise Outdated
                proof = fresh
        else:
            if reason := request.permit.expired():
                raise StartWithheld(reason)      # Proving it took until now. Nothing was recorded yet.
            self.ledger.arm(request.permit)  # Raises, and so prevents the input, unless this is durable.
            proof = self._confirm(request, proof)

            def ask():
                nonlocal proof
                proof = self._confirm(request, proof, proof.target)
        sent = self._send(lambda: send(proof.target), ask)
        if sent.verdict is Verdict.SENT and request.permit:
            self.ledger.advance(PRESSED)
        return sent

    def _prove(self, request: Request) -> Proof | Dispatch:
        """One more complete look on top of the frames so far, and a last one at the pixels if that took a while."""
        verdict = self._review(request)
        if not verdict.dispatched:
            return verdict
        self.look()
        proof = self._proof(request)  # Any change started the count over and holds here.
        return proof if isinstance(proof, Dispatch) else self._current(proof, request)

    def _proof(self, request: Request) -> Proof | Dispatch:
        """What the frames so far prove, the latest of them included."""
        verdict = self._review(request)
        if not verdict.dispatched:
            return verdict
        seen = self.tracker.last
        if seen.read.provisional:
            return Dispatch(Verdict.HOLD, "provisional")
        frames = self.tracker.agreeing(request.target, strict=request.permit is not None, idle=request.idle)
        return Proof(seen, request.target(seen), tuple(frames), seen.obs.at)

    def _current(self, proof: Proof, request: Request) -> Proof | Dispatch:
        """The same proof, no older than a moment.

        One of the frames that were read has to look like all of a newer picture, as with a badge that blinks. Where even
        the most similar one differs, the picture is read before anything is sent, with the same veto of the whole frame.
        If that leaves something unexplained, nothing that was seen before counts any more, and whole frames have to prove
        everything again. Next to a Start only the places that are known to shimmer may be read so, and no art is
        excused. Any other change there starts over, and so does a pause after which nobody knows what happened.
        """
        clock, starting = self.observer.clock, request.effect is Effect.START_RACE
        for _ in range(self.REREADS):
            age = clock.monotonic() - proof.at
            if age <= self.AGED:
                return proof
            if age > Tracker.GAP:
                self._journal("gap", page=proof.seen.page, effect=request.effect.value, seconds=round(age, 1))
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "gap")
            fresh = self.observer.glance()
            seen, news = self._witness(proof, fresh.frame, starting)
            moved = self._moved(seen.obs.frame, fresh.frame, proof.target.box)
            # The dialog that is being closed is supposed to look like one.
            offered = not seen.spec.hazard and self.observer.catalog.visual(fresh.frame)
            if not (news or moved or offered):
                proof = replace(proof, at=fresh.at)
                if clock.monotonic() - fresh.at <= self.STALE:
                    return proof
                continue         # This capture was held up. What it shows may be long over.
            again = new = None
            if not offered and not (starting and news - lively_cells(seen)):
                if moved:
                    x, y, w, h = proof.target.box
                    news |= _box_cells((x, y, x + w, y + h), fresh.frame.shape)
                again = self.observer.reread(seen, fresh, news, faint=self.observer.in_parts and bool(
                    self._strokes(seen.obs.frame, fresh.frame, news, faint=True)))
                new = again and unexplained(seen, again, news, self._strokes)
                if new == "strokes" and not starting:
                    new = unexplained(seen, again, news, self._strokes, *self._art(proof))
            if again is None or new:
                self._journal("changed", page=seen.page, effect=request.effect.value, cells=len(news),
                              some=sorted(news)[:6], new=new)
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "changed_while_reading")
            self.tracker.push(again)    # Not the purse: the balance on it was compared, but not read once more.
            proof = self._proof(request)
            if isinstance(proof, Dispatch):
                return proof
        return proof if clock.monotonic() - proof.at <= self.AGED else Dispatch(Verdict.HOLD, "keeps_changing")

    def _witness(self, proof: Proof, frame, starting: bool) -> tuple[Sighting, Cells]:
        """The one frame that was read and looks most like this picture, and where it differs from it."""
        def apart(pair):
            seen, cells = pair
            return len(cells - lively_cells(seen)) if starting else 0, len(cells)
        return min(((seen, self._changed(seen.obs.frame, frame)) for seen in proof.read), key=apart)

    def _art(self, proof: Proof) -> tuple[Cells, int]:
        """What comes and goes on this page and is no print: its places, and how large such things are elsewhere.

        Three frames were read completely, and all of them were clean. Where every two of them differ something moves.
        If every two of them also differ by small things in other places, like sparks, a new one of that size is one
        more of them. Words are read in any case, and a price is longer than a spark.
        """
        frames = [seen.obs for seen in reversed(proof.read[-3:])]        # The oldest ones were read completely.
        if len(frames) < 3:
            return Cells(), 0
        pairs = [(a, b, self._changed(a.frame, b.frame)) for a, b in combinations(frames, 2)]
        shape = frames[0].frame.shape
        places = [_box_cells(area, shape) for area in _areas(Cells().union(*(cells for *_, cells in pairs)), shape, ())]
        moving = Cells().union(*(place for place in places if all(place & cells for *_, cells in pairs)))
        sizes = [self._strokes(a.frame, b.frame, cells - moving, [r["box"] for r in b.rows if r.get("box")])
                 for a, b, cells in pairs]
        return moving, max(sizes) if all(sizes) else 0

    def _confirm(self, request: Request, proof: Proof, target: Control | None = None) -> Proof:
        """Recording a start and handing it over take time as well, so everything that can forbid it is asked again.

        Nothing was sent yet. If only the picture changed, or nobody knows what happened during a pause, the page may be
        proven again from the beginning for a while, with the button where the tap will land. What the permit is bound to
        cannot be proven again: the run, the sign-in and the day. A start that is not sent in the end stays open: this
        process knows, but only a person releases it. That is worth twice the usual patience.
        """
        permit = request.permit
        try:
            for _ in range(2 * self.LOOKS):
                try:
                    if isinstance(proof, Proof):
                        proof = self._current(proof, request)
                    self.observer.check()
                    if reason := self.ledger.veto() or permit.expired():
                        break
                    if isinstance(proof, Proof) and (target is None or proof.target.same(target)):
                        return proof
                    reason = "page_changed"
                    self.observer.clock.sleep(.2)
                    self.look()
                    proof = self._prove(request)
                except Exception as exc:
                    if not _no_picture(exc):
                        raise
                    self._journal("no_picture", error=type(exc).__name__)
                    reason, proof = "no_picture", Dispatch(Verdict.HOLD, "no_picture")
        except Stopped:
            reason = "stopped"
        self.ledger.advance(UNRESOLVED, reason=f"not_sent:{reason}")
        self._journal("not_sent", id=permit.entry.id, reason=reason)
        if reason == "stopped":
            raise Stopped
        raise (StartBlocked if reason in ("page_changed", "no_picture") else StartWithheld)(f"not_sent:{reason}")

    def _send(self, send: Callable[[], Any], ask: Callable[[], None]) -> Dispatch:
        """Hand the input over. ``ask`` runs here, and again at the last point before the device."""
        last = _LastCheck(ask)
        try:
            last.ask()
            with last:
                try:
                    done = send()
                finally:
                    if last.refused:       # Whatever the activity made of it.
                        raise last.refused
            if not done:
                self.observer.check()      # A host that was told to stop answers no as well.
            return Dispatch(Verdict.SENT if done else Verdict.UNSURE)
        except Outdated:
            return Dispatch(Verdict.HOLD, "changed_while_reading")
        except (Stopped, StartBlocked, LedgerError, FaultError):
            raise
        except Exception as exc:
            self._journal("press_error", error=type(exc).__name__)
            if storage_failed(exc):
                raise FaultError(Fault.HOST, f"storage_failed:{type(exc).__name__}") from exc
            if exc is last.refused:
                raise          # The question itself failed, so nothing was sent. A start stays recorded.
            # The device may have acted before failing to answer.
            return Dispatch(Verdict.UNSURE, type(exc).__name__)
        finally:
            self.tracker.reset()


def _named(control: str, effect: Effect, permit: Permit | None) -> Request:
    return Request(control, effect, permit, lambda seen: seen.read.controls.get(control))


def _start_word(seen: Sighting, point: tuple[int, int], pages: frozenset[str], price: int | None) -> Control | None:
    """The printed Start button around one point, only on the pages where its activity expects it."""
    if seen.page not in pages:
        return None
    x, y = point
    word = only(w for w in seen.obs.evidence.region((x - 110, y - 45, x + 130, y + 45), .65)
                if _START_WORD.fullmatch(compact(w.text).upper()))
    if not word:
        return None
    printed = _START_WORD.fullmatch(compact(word.text).upper())[1]
    if None not in (printed, price) and int(printed) != price:
        return None
    return Control("开始", word.point, (round(word.width) + 24, round(word.height) + 16))
