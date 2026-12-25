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
from ..viewport import capture_overlay, layout_of_frame
from .closeup import SCALES, add_rows, one_place, read_difference, with_difference
from .evidence import Control, Observation, PageCatalog, Risk, Sighting, Tracker, assess_risk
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
                            re.compile(r"继续|确定|确认|选择|领取|下一步|点击继续|点击任意位置(?:继续|跳过)|CONTINUE|NEXT|OK")),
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
    _DETAIL_DECISION_ROIS: tuple[tuple[str, tuple[int, int, int, int], str, str], ...] = (
        ("start", (968, 602, 1248, 698), "right", "bottom"),
        ("fuel", (458, 604, 716, 700), "center", "bottom"),
        ("touchdrive", (780, 606, 968, 700), "right", "bottom"),
        ("wallet", (636, 8, 998, 60), "right", "top"),
        ("score", (840, 112, 1050, 168), "right", "top"),
    )

    def __init__(self, capture: Callable[[], Any], recognize: Callable[[Any], list], catalog: PageCatalog,
                 clock, stopping: Callable[[], bool], *, parts: Callable[[Any, list, float], list | None] | None = None,
                 roi: Callable[[Any, tuple[int, int, int, int]], list] | None = None):
        # ``recognize(frame)`` reads a whole frame, ``parts(frame, places, scale)`` only some places of it, enlarged,
        # and ``roi(frame, (x, y, w, h))`` reads a critical fixed ROI directly via native 1:1 MAA crop OCR.
        self._capture, self._recognize, self._parts, self._roi = capture, recognize, parts, roi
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
        finished = self.clock.monotonic()
        self.reading = finished - began
        self.check()
        return self.catalog.read(replace(shot, rows=rows, complete=True, ocr_done=finished))

    def identify(self, frame) -> Sighting:
        """Read a frame that an activity captured. It never counts as a frame of the engine."""
        rows = tuple(self._recognize(frame))
        self.check()
        return self.catalog.read(Observation(0, self.clock.monotonic(), frame, rows))

    def reread(self, seen: Sighting, fresh: Observation, cells: Cells, *, faint=False,
               self_moving: Cells = frozenset()) -> Sighting | None:
        """The newer picture, read completely or only where it differs from ``seen``.

        A slow device does the latter, and a second time larger if the picture is still new enough then. Every word that
        touches such a place is read again as a whole. Where something ``faint`` may be printed, the difference of the
        two pictures is read in the same pass. Critical decision ROIs on ``detail`` (Start, fuel, TouchDrive, top-bar
        balances) are also read directly via native MAA local crop whenever ``roi`` is wired.
        """
        if self._parts is None:
            return None
        if not self.in_parts:
            return self.read(fresh)
        places = _areas(cells, fresh.frame.shape, [r["box"] for r in seen.obs.rows if r.get("box")])
        rows = [r for r in seen.obs.rows if not any(_overlap(p, r.get("box")) for p in places)]
        new, picture, height = [], fresh.frame, fresh.frame.shape[0]
        ov = _valid_overlay(fresh.frame)
        if ov is not None:
            l, t, r, b = ov
            picture = picture.copy()
            picture[t:b, l:r] = 0
        clean_picture = picture
        if seen.page == "detail" and self._roi is not None and places and hasattr(clean_picture, "dtype"):
            h_img, w_img = clean_picture.shape[:2]
            place_fn = layout_of_frame(clean_picture).bounds_ltrb_to_canvas
            for _, area, anchor, v_anchor in self._DETAIL_DECISION_ROIS:
                rl, rt, rr, rb = place_fn(area, anchor, v_anchor=v_anchor)
                cl, ct, cr, cb = max(0, round(rl)), max(0, round(rt)), min(w_img, round(rr)), min(h_img, round(rb))
                if cr - cl < 8 or cb - ct < 8:
                    continue
                if any(_overlap(p, (cl, ct, cr - cl, cb - ct)) for p in places):
                    found_roi = list(self._roi(clean_picture, (cl, ct, cr - cl, cb - ct)) or ())
                    if ov is not None:
                        ol, ot, or_, ob = ov
                        found_roi = [row for row in found_roi if not (
                            row.get("box") and ol <= row["box"][0] + row["box"][2] // 2 <= or_
                            and ot <= row["box"][1] + row["box"][3] // 2 <= ob
                        )]
                    new = add_rows(new, found_roi)
        sm_places = tuple(_cell_place(c, fresh.frame.shape) for c in (cells & self_moving)) if self_moving else ()
        if faint and places:
            prev = seen.obs.frame
            if (prev_ov := _valid_overlay(prev)) is not None or ov is not None:
                prev = prev.copy()
                if prev_ov is not None:
                    pl, pt, pr, pb = prev_ov
                    prev[pt:pb, pl:pr] = 0
                if ov is not None:
                    l, t, r, b = ov
                    prev[t:b, l:r] = 0
            mute_diff = []
            if seen.page == "detail" and hasattr(fresh.frame, "shape"):
                ml, mt, mr, mb = layout_of_frame(fresh.frame).bounds_ltrb_to_canvas((165, 118, 445, 166), "left", v_anchor="top")
                if any(r.get("box") and len(r["box"]) == 4
                       and ml <= r["box"][0] + r["box"][2] / 2 <= mr and mt <= r["box"][1] + r["box"][3] / 2 <= mb
                       and _clean_marquee_text(compact(r.get("text")).upper(), min_letters=6)
                       for r in seen.obs.rows):
                    mute_diff.append((int(ml), int(mt), int(mr), int(mb)))
            picture, places = with_difference(prev, picture, places, mute_diff=mute_diff)
        for scale in SCALES if places else ():
            began = self.clock.monotonic()
            found = self._parts(picture, places, scale)
            self.check()
            if found is None:
                if scale == SCALES[0]:
                    return self.read(fresh)     # Too much of the picture is new.
                break
            if ov is not None:
                l, t, r, b = ov
                found = [row for row in found if not (
                    row.get("box") and l <= row["box"][0] + row["box"][2] // 2 <= r
                    and t <= row["box"][1] + row["box"][3] // 2 <= b
                )]
            new = add_rows(new, read_difference(found, height, self_moving_places=sm_places) if faint else found)
            now = self.clock.monotonic()
            elapsed = now - began
            if now + elapsed - fresh.at > self.QUICK or now + 2.0 * elapsed - (fresh.done or fresh.at) > 0.22:
                break
        return self.catalog.read(replace(fresh, rows=(*rows, *new), complete=False, ocr_done=self.clock.monotonic()))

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


def _valid_overlay(frame) -> tuple[int, int, int, int] | None:
    if frame is None or not hasattr(frame, "shape"):
        return None
    rect = capture_overlay(frame)
    if rect is None or len(rect) != 4:
        return None
    h, w = frame.shape[:2]
    l, t, r, b = (max(0, min(w, int(rect[0]))), max(0, min(h, int(rect[1]))),
                  max(0, min(w, int(rect[2]))), max(0, min(h, int(rect[3]))))
    return (l, t, r, b) if r > l and b > t else None


def _shared_overlay(before, after) -> tuple[int, int, int, int] | None:
    a, b = _valid_overlay(before), _valid_overlay(after)
    if a is None or b is None:
        return None
    l, t, r, bot = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (l, t, r, bot) if r > l and bot > t else None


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
    if ov := _shared_overlay(before, after):
        l, t, r, b = ov
        apart[t:b, l:r] = 0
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


def _chroma(part):
    import numpy as np

    p = part.astype(np.int16)
    return np.stack([p[..., 2] - p[..., 1], p[..., 1] - p[..., 0], p[..., 2] - p[..., 0]], axis=-1)


def _box_diff_mask(before, after, box, *, is_clock=False):
    """High-contrast or novel-color new strokes inside a known word box.

    Unchanged words should never gain sharp new strokes or colors outside their original palette. A ticking clock sub-box
    may redraw digits in its existing palette, never introducing novel colors or heavy overlays.
    """
    import cv2
    import numpy as np

    h_img, w_img = after.shape[:2]
    x, y, w, h = box
    x0, y0 = max(0, x - 3), max(0, y - 3)
    x1, y1 = min(w_img, x + w + 3), min(h_img, y + h + 3)
    if x1 <= x0 or y1 <= y0:
        return None
    pa, pb = before[y0:y1, x0:x1], after[y0:y1, x0:x1]
    edges = lambda part: cv2.absdiff(part, cv2.GaussianBlur(part, (0, 0), 2)).max(axis=2)
    te = cv2.dilate(edges(pa), np.ones((3, 3), np.uint8))
    de = edges(pb.astype(np.float32) - pa.astype(np.float32))
    ad = cv2.absdiff(pa, pb).max(axis=2)
    ca, cb = _chroma(pa), _chroma(pb)
    cmin, cmax = ca.min(axis=(0, 1)), ca.max(axis=(0, 1))
    novel = ((cb < cmin - 40) | (cb > cmax + 40)).any(axis=-1) & (ad > 40) & (de > 20)
    strong = (de > 32.0 + 0.5 * te) & (ad > 40)
    if is_clock:
        hit = novel | (strong if int(np.count_nonzero(strong)) >= 160 else False)
    else:
        hit = novel | strong
    return (y0, y1, x0, x1), hit


def new_strokes(before, after, cells: Cells, known=(), *, faint=False, clocks=()) -> int:
    """How long is the largest thing printed in these cells that was not there before? In pixels, and 0 when none.

    Light that passes over a page has no edges, print has. Measured on real captures: the shine of the tabs and of the
    button leaves less than 24 clear pixels between any two of its phases, as a rule, and most prices leave more.

    Existing word boxes in ``known`` are NOT unconditionally masked: unchanged boxes still check standard edges plus
    high-contrast or novel-color difference strokes, while ``clocks`` sub-boxes only tolerate in-palette digit redraws.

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
    if ov := _shared_overlay(before, after):
        l, t, r, b = ov
        mask[t:b, l:r] = False

    def edges(part):
        return cv2.absdiff(part, cv2.GaussianBlur(part, (0, 0), 2)).max(axis=2)
    extra = np.zeros(after.shape[:2], bool)
    if not faint:
        for box in known:
            res = _box_diff_mask(before, after, box, is_clock=False)
            if res is not None:
                (y0, y1, x0, x1), hit = res
                extra[y0:y1, x0:x1] |= hit
        for box in clocks:
            res = _box_diff_mask(before, after, box, is_clock=True)
            if res is not None:
                (y0, y1, x0, x1), hit = res
                extra[y0:y1, x0:x1] |= hit
    threshold = 12 if faint else 24
    longest = 0
    kernel = np.ones((9, 9), np.uint8)
    for left, top, right, bottom in _areas(cells, after.shape, ()):
        area = slice(top, bottom), slice(left, right)
        if not mask[area].any():
            continue
        there = cv2.dilate(edges(before[area]), np.ones((3, 3), np.uint8))
        if faint:
            new = edges(after[area].astype(np.float32) - before[area].astype(np.float32)) > 8.0 + there
        else:
            new = ((edges(after[area]) > 24) & (there < 12)) | extra[area]
        new = (new & mask[area]).astype(np.uint8)
        mask[area] = False           # Two areas may touch.
        if np.count_nonzero(new) < threshold:
            continue
        # The figures of a price stand closer together than 9x9 dilation; separate animations are judged independently.
        num, labels, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(new, kernel))
        if num <= 1:
            continue
        counts = np.bincount(labels[new > 0], minlength=num)
        for idx in range(1, num):
            if int(counts[idx]) >= threshold:
                longest = max(longest, max(int(stats[idx, 2]), int(stats[idx, 3])) - 8)
    return longest


NOISE = .3           # An icon is read as some letter now and then, with less confidence than any word.
_CLOCK = re.compile(r"(?:\d{1,2}(?:天|小时|[时分秒]))+")    # How the game prints the time that is left, on every page.


def _clock_split_boxes(box, raw_text: str) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """Split a clock word's box into its ticking clock sub-boxes and any surrounding static text sub-boxes."""
    text = compact(raw_text)
    if not text:
        return [], [tuple(box)]
    weights = [2 if ord(ch) > 127 else 1 for ch in text]
    total = sum(weights)
    x, y, w, h = box
    clock_boxes, static_boxes = [], []
    pos, cur = 0, 0
    for match in _CLOCK.finditer(text):
        start_w = sum(weights[:match.start()])
        end_w = sum(weights[:match.end()])
        if start_w > cur:
            sx = x + int(w * cur / total)
            ex = x + math.ceil(w * start_w / total)
            if ex > sx:
                static_boxes.append((sx, y, ex - sx, h))
        cx = x + int(w * start_w / total)
        ce = x + math.ceil(w * end_w / total)
        if ce > cx:
            clock_boxes.append((cx, y, ce - cx, h))
        cur, pos = end_w, match.end()
    if cur < total:
        sx = x + int(w * cur / total)
        ex = x + w
        if ex > sx:
            static_boxes.append((sx, y, ex - sx, h))
    return clock_boxes, static_boxes


def _clock_tick_digit(row, before_rows, after_rows) -> bool:
    """A lone 1-2 digit residual from difference OCR strictly on a clock word whose digits actually ticked."""
    digits = compact(row.get("text"))
    if not re.fullmatch(r"\d{1,2}", digits):
        return False
    for after_row in after_rows:
        if after_row is row or not after_row.get("box") or not one_place(row, after_row):
            continue
        after_text = compact(after_row.get("text")).upper()
        if not _CLOCK.search(after_text):
            continue
        after_norm = _CLOCK.sub("#", after_text)
        for old in before_rows:
            if not old.get("box") or not one_place(after_row, old):
                continue
            old_text = compact(old.get("text")).upper()
            if old_text != after_text and _CLOCK.sub("#", old_text) == after_norm:
                old_nums = re.findall(r"\d{1,2}", "".join(_CLOCK.findall(old_text)))
                new_nums = re.findall(r"\d{1,2}", "".join(_CLOCK.findall(after_text)))
                diff_pairs = [(a, b) for a, b in zip(old_nums, new_nums) if a != b]
                if any(digits in a or digits in b for a, b in diff_pairs):
                    return True
                # When a 2-digit field ticks across a decade (e.g. '20'->'19'), difference OCR merges tens+ones ('29').
                if len(digits) == 2 and any(
                    len(a) == 2 and len(b) == 2 and digits[0] in (a[0], b[0]) and digits[1] in (a[1], b[1])
                    for a, b in diff_pairs
                ):
                    return True
    return False


_ICON_GLYPH_FORBID = re.compile(r"[¥￥$€£]|[\u4e00-\u9fff]")
_SYMBOL_ONLY_FORBID = re.compile(r"[\dA-Za-z\u4e00-\u9fff¥￥$€£]")
_DIGIT_OR_CURRENCY = re.compile(r"[\d¥￥$€£]")


def _is_icon_glyph(raw: str) -> bool:
    if not raw:
        return False
    if len(raw) == 1 and not _ICON_GLYPH_FORBID.search(raw):
        return True
    return not _SYMBOL_ONLY_FORBID.search(raw)


def _is_pure_symbol(raw: str) -> bool:
    return bool(raw) and not _SYMBOL_ONLY_FORBID.search(raw)


def _is_crop_edge_jitter(raw: str, old_raw: str) -> bool:
    """1-2 char edge clipping between full-frame and closeup OCR on an existing risk-CLEAR non-digit label."""
    if not raw or not old_raw or _DIGIT_OR_CURRENCY.search(raw) or _DIGIT_OR_CURRENCY.search(old_raw):
        return False
    short, long = (raw, old_raw) if len(raw) <= len(old_raw) else (old_raw, raw)
    return len(short) >= 4 and 0 < len(long) - len(short) <= 2 and short in long


_STORE_TOGGLE = frozenset({"商店", "免费包", "免费包!", "免费包！"})
_SHUTTER_GLYPHS = frozenset({"自", "目", "日", "口", "回", "白", "三"})
_BAD_SHORT_ASCII = frozenset({
    "BUY", "BUV", "8UY", "PAY", "VIP", "PRO", "ADS", "AD", "USD", "CNY", "RMB", "EUR", "GBP", "JPY",
    "OK", "YES", "GET",
})
_MARQUEE_FORBID = re.compile(
    r"\b(?:BUY|BUV|8UY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|ADS?|REFRESH|"
    r"USD|CNY|RMB|EUR|GBP|JPY|HKD|VIP|PRO|SALE|COST|PRICE|DEAL|PACK|PASS|FREE|SKIP|OPEN|GET|YES|OK)\b"
)
_SELF_MOTION_FORBID = re.compile(
    r"(?:开始|比赛|继续|返回|关闭|领取|选择|跳过|重试|免费|特惠|限时|折|赠|礼包|"
    r"BUY|BUV|8UY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|ADS?|REFRESH|"
    r"USD|CNY|RMB|EUR|GBP|JPY|HKD|VIP|PRO|SALE|COST|PRICE|DEAL|PACK|PASS|FREE|SKIP|OPEN|GET|YES|OK|"
    r"START|PLAY|NEXT|BACK|CLOSE|CLAIM)"
)
_FORBID_SINGLE_CJK = frozenset("买购币元円票油价费充礼券折惠钻金钱付支兑换确定认取消")
_BALANCE_PLUS = re.compile(r"^(\d{1,3}(?:,\d{3})*|\d+)[+十-]?$")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_CURRENCY = re.compile(r"[¥￥$€£¢₩₽]")

# Critical controls, decision numbers, and modal popup core on detail: NEVER auto-exempted as decorative self-motion.
_DETAIL_PROTECTED_ZONES: tuple[tuple[tuple[int, int, int, int], str, str], ...] = (
    ((0, 0, 96, 72), "left", "top"),              # Back arrow
    ((540, 22, 598, 58), "right", "top"),         # Legacy 3-slot blue-token digits
    ((636, 10, 996, 58), "right", "top"),         # Top-bar blue-token & coin balances
    ((830, 105, 1148, 435), "right", "top"),      # Performance score & event ticket meter
    ((75, 235, 1280, 595), "stretch", "center"),  # Central car showcase, performance figures & modal popup core
    ((495, 636, 605, 700), "center", "bottom"),   # Printed fuel fraction (4/4, 5/5)
    ((785, 636, 972, 700), "right", "bottom"),    # TouchDrive switch (开 / 关)
    ((972, 602, 1250, 700), "right", "bottom"),   # Start button (verified via Layer 2, never decorative)
)


def _detail_peripheral_envelope(frame) -> Cells:
    """All cells on a detail frame outside critical controls, decision numbers, and the central modal popup core."""
    if frame is None or not hasattr(frame, "dtype"):
        return Cells()
    layout = layout_of_frame(frame)
    place = layout.bounds_ltrb_to_canvas
    shape = frame.shape
    blocked = Cells().union(*(_box_cells(place(area, anchor, v_anchor=vertical), shape)
                              for area, anchor, vertical in _DETAIL_PROTECTED_ZONES))
    if layout.is_ultrawide:
        blocked |= _box_cells(place((636, 10, 996, 58), "stretch", v_anchor="top"), shape)
    return Cells(product(range(GRID[0]), range(GRID[1]))) - blocked


def _dilate_cells(cells: Cells, within: Cells) -> Cells:
    """1-cell neighborhood around proven self-moving peripheral cells, strictly clamped inside ``within``."""
    if not cells:
        return Cells()
    out = set()
    for cx, cy in cells:
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                c = (cx + dx, cy + dy)
                if c in within:
                    out.add(c)
    return Cells(out)


def _crisp_step_cells(a, b, cells: Cells) -> Cells:
    """Subset of ``cells`` where two consecutive proof frames already had crisp translating/sweeping edge changes."""
    import cv2
    import numpy as np

    if not cells or not hasattr(a, "dtype") or not hasattr(b, "dtype") or a.shape != b.shape:
        return Cells()
    edges = lambda part: cv2.absdiff(part, cv2.GaussianBlur(part, (0, 0), 2)).max(axis=2)
    kernel = np.ones((3, 3), np.uint8)
    hit = set()
    for cell in cells:
        l, t, r, bot = _cell_place(cell, a.shape)
        ea, eb = edges(a[t:bot, l:r]), edges(b[t:bot, l:r])
        fwd = (eb > 20) & (cv2.dilate(ea, kernel) < 12)
        rev = (ea > 20) & (cv2.dilate(eb, kernel) < 12)
        if int(np.count_nonzero(fwd | rev)) >= 4:
            hit.add(cell)
    return Cells(hit)


def _is_self_moving_noise(row, before: Sighting, after_frame, self_moving_places,
                          proof_frames: tuple[Sighting, ...] = ()) -> bool:
    """Zero-new-risk/price/number/button-word filter strictly inside 3-frame proven peripheral self-moving zones.

    Excuses harmless icon/shutter/foil/badge contour artifacts (e.g. '自'/'三'/'八'/'ayI'/'!') while immediately
    rejecting any risk word, currency symbol, spending/button label, multi-char Chinese text, or new/changed number.
    """
    if not self_moving_places or before.page != "detail" or not hasattr(after_frame, "dtype"):
        return False
    box = row.get("box")
    raw = compact(row.get("text"))
    if not raw or not box or len(box) != 4:
        return False
    if not any(_overlap(p, box) for p in self_moving_places):
        return False
    # Never allow a box whose center falls inside any protected critical/modal zone.
    layout = layout_of_frame(after_frame)
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    for area, anchor, vertical in _DETAIL_PROTECTED_ZONES:
        pl, pt, pr, pb = layout.bounds_ltrb_to_canvas(area, anchor, v_anchor=vertical)
        if pl <= cx <= pr and pt <= cy <= pb:
            return False
    if assess_risk([row], after_frame).level is not Risk.CLEAR:
        return False
    upper = raw.upper()
    if (_CURRENCY.search(upper) or "#" in upper
            or _SELF_MOTION_FORBID.search(upper) or _MARQUEE_FORBID.search(upper)
            or upper in _BAD_SHORT_ASCII):
        return False
    # Reject any non-digit spending word from _SPENDING_LABEL (digits are checked right below).
    no_digits = re.sub(r"\d+", "", upper)
    if no_digits and _SPENDING_LABEL.search(no_digits):
        return False
    if re.search(r"\d{2}", upper):
        return False
    if re.search(r"\d", upper):
        # Single non-consecutive digit(s) inside self-moving badge: allow if matching existing badge digit ('05'->'5',
        # '[★ 9 | i]'), isolated '0'/'1' contour of '[!]', or weak (<0.65) icon+digit echo ('0J6' over 0.99 '5').
        history = (before, *(s for s in proof_frames if s is not before))
        if any(old.get("box") and one_place(row, old)
               and compact(old.get("text")).upper().lstrip("0") == upper.lstrip("0")
               for s in history for old in s.obs.rows if re.search(r"\d", compact(old.get("text")))):
            return True
        if confidence(row, 1.0) < 0.65 and any(
            old.get("box") and one_place(row, old) and confidence(old, 1.0) >= 0.85
            for s in history for old in s.obs.rows
        ):
            return True
        return upper in {"0", "1"} and len(upper) == 1
    if _is_pure_symbol(raw):
        return True
    cjk = _CJK.findall(upper)
    if cjk:
        if upper == "图纸":
            al, at, ar, ab = layout.bounds_ltrb_to_canvas((60, 78, 170, 176), "left", v_anchor="top")
            scale = layout.canvas_height / 720.0
            return (al <= cx <= ar and at <= cy <= ab and box[3] <= round(15 * scale)
                    and cx >= al + (ar - al) * 0.45 and cy <= at + (ab - at) * 0.35)
        if len(cjk) == 1 and len(upper) == 1 and upper not in _FORBID_SINGLE_CJK:
            il, it, ir, ib = layout.bounds_ltrb_to_canvas((1156, 100, 1220, 160), "right", v_anchor="top")
            if il <= cx <= ir and it <= cy <= ib:
                return _is_garage_shutter_icon(row, before, after_frame)
            return True
        return False
    letters = re.findall(r"[A-Z]", upper)
    if 1 <= len(letters) <= 3:
        return True
    # Tiny (<=15px) zero-digit, zero-risk brand/model micro-print inside the 3-frame shimmering mini class card.
    cl, ct, cr, cb = layout.bounds_ltrb_to_canvas((60, 78, 170, 204), "left", v_anchor="top")
    scale = layout.canvas_height / 720.0
    return bool(letters) and not re.search(r"\d", upper) and cl <= cx <= cr and ct <= cy <= cb and box[3] <= round(15 * scale)


def _same_top_bar_balance(row, before_rows, frame) -> bool:
    """Top-bar currency numbers (e.g. '146', '40,777') sit beside a green '+' icon, read as '146', '146+', or '146十'."""
    if assess_risk([row]).level is not Risk.CLEAR or not hasattr(frame, "shape"):
        return False
    box = row.get("box")
    if not box or len(box) != 4:
        return False
    _, top, _, bot = layout_of_frame(frame).bounds_ltrb_to_canvas((0, 0, 1280, 64), "left", v_anchor="top")
    cy = box[1] + box[3] / 2
    if not (top <= cy <= bot):
        return False
    match = _BALANCE_PLUS.fullmatch(compact(row.get("text")))
    if not match:
        return False
    digits = match.group(1)
    for old in before_rows:
        obox = old.get("box")
        if not obox or len(obox) != 4 or not one_place(row, old):
            continue
        omatch = _BALANCE_PLUS.fullmatch(compact(old.get("text")))
        if omatch and omatch.group(1) == digits:
            return True
    return False


def _static_icon_jitter(before: Sighting, after_frame, row) -> bool:
    """True when an uncertain icon box's pixels did not change at all between two distinct real captures.

    Never applies to identical/mock frames, multi-digit numbers, currency/risk words, or words longer than 3 chars.
    """
    import cv2
    import numpy as np

    before_frame = before.obs.frame
    raw = compact(row.get("text"))
    box = row.get("box")
    if (not raw or len(raw) > 3 or re.search(r"\d{2}|[¥￥$€£]", raw)
            or assess_risk([row]).level is not Risk.CLEAR
            or before_frame is None or after_frame is None or before_frame is after_frame
            or not hasattr(before_frame, "shape") or not hasattr(after_frame, "shape")
            or before_frame.shape != after_frame.shape or not box or len(box) != 4):
        return False
    seen_before = any(old.get("box") and one_place(row, old) and confidence(old, 1.0) < 0.6 for old in before.obs.rows)
    if not seen_before:
        # On 1.5x/2.5x closeup or local ROI reread, a fixed UI icon (top-bar header icon, event ticket [A] icon left of
        # 10/10+, or fuel jerrycan [x] icon left of 6/6) can emit a weak 1-char glyph where full-frame 720p saw no text.
        layout = layout_of_frame(after_frame)
        cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
        in_icon_slot = False
        for area, anchor, v_anchor, max_conf in (
            ((0, 0, 1280, 64), "stretch", "top", 0.48),
            ((1015, 145, 1096, 224), "right", "top", 0.45),
            ((468, 638, 516, 692), "center", "bottom", 0.60),
        ):
            l, t, r, b = layout.bounds_ltrb_to_canvas(area, anchor, v_anchor=v_anchor)
            if l <= cx <= r and t <= cy <= b and len(raw) == 1 and confidence(row, 1.0) < max_conf:
                if max_conf > 0.50 and not _is_pure_symbol(raw):
                    continue
                in_icon_slot = True
                break
        if not in_icon_slot:
            return False
    h_img, w_img = after_frame.shape[:2]
    x, y, w, h = box
    x0, y0 = max(0, int(x)), max(0, int(y))
    x1, y1 = min(w_img, int(x + w)), min(h_img, int(y + h))
    if x1 <= x0 or y1 <= y0:
        return False
    if not np.any(cv2.absdiff(before_frame, after_frame) > 16):
        return False
    diff = cv2.absdiff(before_frame[y0:y1, x0:x1], after_frame[y0:y1, x0:x1])
    return int(np.count_nonzero(diff.max(axis=2) > 16)) < 6 and float(diff.mean()) <= 4.0


_TICKET_START_RE = re.compile(r"^开始[A今令4]?([012])?$")


def _same_ticketed_start_button(row, before: Sighting, frame) -> bool:
    """Daily-event Start buttons print '开始 [A] <0|1|2>', which full-frame reads merged ('开始A0') while local ROI splits ('开始' + 'A0' / '开始4')."""
    if before.page != "detail" or assess_risk([row], frame).level is not Risk.CLEAR or not hasattr(frame, "shape"):
        return False
    raw = compact(row.get("text")).upper()
    box = row.get("box")
    if not raw or not box or len(box) != 4:
        return False
    sl, st, sr, sb = layout_of_frame(frame).bounds_ltrb_to_canvas((972, 602, 1250, 700), "right", v_anchor="bottom")
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    if not (sl <= cx <= sr and st <= cy <= sb):
        return False
    costs: set[str | None] = set()
    for old in before.obs.rows:
        obox = old.get("box")
        if not obox or len(obox) != 4 or assess_risk([old], frame).level is not Risk.CLEAR:
            continue
        ocx, ocy = obox[0] + obox[2] / 2, obox[1] + obox[3] / 2
        if sl <= ocx <= sr and st <= ocy <= sb:
            if m := _TICKET_START_RE.fullmatch(compact(old.get("text")).upper()):
                costs.add(m.group(1))
    if not costs:
        return False
    if raw == "开始":
        return True
    allowed: set[str] = set()
    for cost in costs:
        if cost is not None:
            for g in ("", "A", "今", "令", "4"):
                if g:
                    allowed.add(f"开始{g}")
                allowed.add(f"{g}{cost}")
                allowed.add(f"开始{g}{cost}")
    return raw in allowed


def _is_store_toggle(row, before_rows, frame) -> bool:
    """Top-right header button alternates between '商店' and '免费包！' whenever the free pack is ready."""
    text = compact(row.get("text"))
    box = row.get("box")
    if text not in _STORE_TOGGLE or not box or len(box) != 4 or not hasattr(frame, "shape"):
        return False
    l, t, r, b = layout_of_frame(frame).bounds_ltrb_to_canvas((960, 0, 1280, 64), "right", v_anchor="top")
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    if not (l <= cx <= r and t <= cy <= b):
        return False
    return any(old.get("box") and compact(old.get("text")) in _STORE_TOGGLE
               and l <= old["box"][0] + old["box"][2] / 2 <= r and t <= old["box"][1] + old["box"][3] / 2 <= b
               for old in before_rows)


def _is_garage_shutter_icon(row, before: Sighting, after_frame) -> bool:
    """Static top-right garage-door shutter icon (≡ inside a frame, read as '自'/'目' on closeup) next to its [!] dot."""
    import cv2
    import numpy as np

    before_frame = before.obs.frame
    raw = compact(row.get("text"))
    box = row.get("box")
    if (before.page != "detail" or raw not in _SHUTTER_GLYPHS or not box or len(box) != 4
            or before_frame is None or after_frame is None or before_frame is after_frame
            or not hasattr(before_frame, "shape") or not hasattr(after_frame, "shape")
            or before_frame.shape != after_frame.shape):
        return False
    place = layout_of_frame(after_frame).bounds_ltrb_to_canvas
    il, it, ir, ib = place((1156, 100, 1220, 160), "right", v_anchor="top")
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    if not (il <= cx <= ir and it <= cy <= ib):
        return False
    # The shutter door rolls up and down (≡ <-> -), so verify the white+navy button palette has no price/overlay ink.
    sl, st, sr, sb = (max(0, round(v)) for v in place((1162, 112, 1196, 154), "right", v_anchor="top"))
    sr, sb = min(after_frame.shape[1], sr), min(after_frame.shape[0], sb)
    if sr - sl < 16 or sb - st < 16 or not np.any(cv2.absdiff(before_frame, after_frame) > 16):
        return False
    patch = after_frame[st:sb, sl:sr]
    b, g, r = patch[:, :, 0].astype(int), patch[:, :, 1].astype(int), patch[:, :, 2].astype(int)
    white = (b > 205) & (g > 205) & (r > 205)
    navy = (r < 85) & (g < 95) & (b < 135) & (b >= r - 10) & ((r + g + b) > 15)
    mid = (np.abs(r - g) <= 25) & (b >= r - 15) & (r >= 40)
    return float(white.mean()) >= 0.40 and float((white | navy | mid).mean()) >= 0.92


def _is_detail_badge_noise(row, before: Sighting, after_frame, moving_places) -> bool:
    """Low-confidence icon stroke noise on the bouncing left-mailbox [!] badge or the static [card] icon left of '最高'."""
    raw = compact(row.get("text"))
    box = row.get("box")
    if (before.page != "detail" or not raw or not box or len(box) != 4
            or _DIGIT_OR_CURRENCY.search(raw) or assess_risk([row]).level is not Risk.CLEAR
            or not hasattr(after_frame, "shape")):
        return False
    conf = confidence(row, 1.0)
    layout = layout_of_frame(after_frame)
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    ml, mt, mr, mb = layout.bounds_ltrb_to_canvas((16, 298, 60, 344), "left", v_anchor="center")
    if ml <= cx <= mr and mt <= cy <= mb:
        return len(raw) == 1 and conf < 0.50 and bool(moving_places) and any(_overlap(p, box) for p in moving_places)
    bl, bt, br, bb = layout.bounds_ltrb_to_canvas((170, 160, 218, 196), "left", v_anchor="top")
    if bl <= cx <= br and bt <= cy <= bb:
        return (not _CJK.search(raw) and len(raw) <= 3 and raw.upper() not in _BAD_SHORT_ASCII
                and conf < 0.60
                and any(old.get("box") and one_place(row, old) and confidence(old, 1.0) < 0.60
                        and not _DIGIT_OR_CURRENCY.search(compact(old.get("text")))
                        for old in before.obs.rows))
    al, at, ar, ab = layout.bounds_ltrb_to_canvas((60, 78, 170, 176), "left", v_anchor="top")
    if al <= cx <= ar and at <= cy <= ab:
        if raw in {"图纸", "八", "入", "人"} and box[3] <= round(15 * (layout.canvas_height / 720.0)):
            return cx >= al + (ar - al) * 0.45 and cy <= at + (ab - at) * 0.35
        return not _CJK.search(raw) and len(raw) == 1 and conf < 0.55
    return False


def _clean_marquee_text(raw: str, *, min_letters: int = 6) -> str | None:
    """Return uppercase ASCII marquee string (stripping at most one clipped edge 0/1), or None if unsafe/short."""
    if not raw or _CURRENCY.search(raw) or _CJK.search(raw) or _MARQUEE_FORBID.search(raw):
        return None
    stripped = re.sub(r"(?:^[01](?=[A-Z])|(?<=[A-Z])[01]$)", "", raw.strip())
    if re.search(r"\d", stripped) or _MARQUEE_FORBID.search(stripped):
        return None
    letters = "".join(ch for ch in stripped if "A" <= ch <= "Z")
    return stripped if len(letters) >= min_letters else None


def _is_car_title_scroll(row, before: Sighting, after_frame, proof_frames: tuple[Sighting, ...] = ()) -> bool:
    """Horizontal marquee scroll or mini-card micro-font shimmer on a car detail page's own Risk.CLEAR ASCII title."""
    from difflib import SequenceMatcher

    if before.page != "detail" or assess_risk([row]).level is not Risk.CLEAR or not hasattr(after_frame, "shape"):
        return False
    raw = compact(row.get("text")).upper()
    box = row.get("box")
    if not raw or not box or len(box) != 4 or _CURRENCY.search(raw) or _CJK.search(raw):
        return False
    layout = layout_of_frame(after_frame)
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2

    # 1) Scrolling car-name marquee right of the mini class card.
    ml, mt, mr, mb = layout.bounds_ltrb_to_canvas((165, 118, 445, 166), "left", v_anchor="top")
    if ml <= cx <= mr and mt <= cy <= mb:
        clean = _clean_marquee_text(raw, min_letters=2)
        if not clean:
            return False
        history_frames = (before, *(s for s in proof_frames if s is not before))
        has_before_title = False
        long_titles: set[str] = set()
        for frame_s in history_frames:
            for old in frame_s.obs.rows:
                obox = old.get("box")
                if not obox or len(obox) != 4 or assess_risk([old]).level is not Risk.CLEAR:
                    continue
                ocx, ocy = obox[0] + obox[2] / 2, obox[1] + obox[3] / 2
                if not (ml <= ocx <= mr and mt <= ocy <= mb):
                    continue
                otext = compact(old.get("text")).upper()
                if frame_s is before and _clean_marquee_text(otext, min_letters=2):
                    has_before_title = True
                if olong := _clean_marquee_text(otext, min_letters=6):
                    long_titles.add(olong)
        if not long_titles:
            return False
        letters = "".join(ch for ch in clean if "A" <= ch <= "Z")
        long_letters = ["".join(ch for ch in t if "A" <= ch <= "Z") for t in long_titles]
        if len(letters) < 6:
            # Short edge fragment (e.g. 'VA', 'VALH', 'PT CAR', or left-clipped 'BAR' for 'CAR') must match a proven title.
            if any(letters in ol for ol in long_letters):
                return True
            if len(letters) >= 4 and any(ol.endswith(letters[:2]) or ol.startswith(letters[-2:]) for ol in long_letters):
                return True
            return len(long_titles) >= 2 and len(letters) >= 3 and any(
                letters[1:] in ol or letters[:-1] in ol for ol in long_letters)
        for ol in long_letters:
            if any(letters[i:i + 4] in ol for i in range(len(letters) - 3)):
                return True
        # Proven active marquee (>= 2 distinct >=6-letter readings across complete proof frames): allow wrap-around.
        return has_before_title and len(long_titles) >= 2

    # 2) Microscopic (<=17px) foil-card brand/model text anywhere on the top-left mini class card.
    cl, ct, cr, cb = layout.bounds_ltrb_to_canvas((60, 78, 170, 204), "left", v_anchor="top")
    scale = layout.canvas_height / 720.0
    if cl <= cx <= cr and ct <= cy <= cb and box[3] <= round(17 * scale):
        digits = sum(ch.isdigit() for ch in raw)
        if digits > (1 if box[3] <= round(11 * scale) else 0) or re.search(r"\d{2}", raw):
            return False
        norm_raw = raw.translate(str.maketrans("01", "OI")) if digits else raw
        if _MARQUEE_FORBID.search(norm_raw):
            return False
        letters = "".join(ch for ch in norm_raw if "A" <= ch <= "Z")
        if (box[3] <= round(7 * scale) and digits <= 1 and 1 <= len(letters) <= 4
                and norm_raw not in _BAD_SHORT_ASCII and letters not in _BAD_SHORT_ASCII
                and confidence(row, 1.0) < 0.70):
            return True
        tl, tt, tr, tb = layout.bounds_ltrb_to_canvas((165, 90, 445, 166), "left", v_anchor="top")
        refs = []
        for frame_s in (before, *(s for s in proof_frames if s is not before)):
            for old in frame_s.obs.rows:
                obox = old.get("box")
                if not obox or len(obox) != 4 or assess_risk([old]).level is not Risk.CLEAR:
                    continue
                ocx, ocy = obox[0] + obox[2] / 2, obox[1] + obox[3] / 2
                if (tl <= ocx <= tr and tt <= ocy <= tb) or (cl <= ocx <= cr and ct <= ocy <= cb):
                    orig_upper = str(old.get("text") or "").upper()
                    oraw = compact(orig_upper)
                    if oraw and not _DIGIT_OR_CURRENCY.search(oraw) and not _CJK.search(oraw):
                        refs.append(oraw)
                        refs.extend(tok for tok in re.findall(r"[A-Z]{3,}", orig_upper))
        if 2 <= len(letters) <= 3 and box[3] <= round(13 * scale) and letters not in _BAD_SHORT_ASCII:
            return digits == 0 and any(letters in ref for ref in refs if 3 <= len(ref) <= 5)
        min_len = 4 if box[3] <= round(13 * scale) else 5
        if len(letters) < min_len:
            return False
        if len(letters) == 4:
            return any(letters in ref for ref in refs)
        return any(SequenceMatcher(None, norm_raw, ref).ratio() >= 0.48 for ref in refs)
    return False


def _merged_existing_word(row, before_rows, norm) -> bool:
    """True when closeup OCR merges 2+ adjacent existing Risk.CLEAR boxes without adding any new character (e.g. '146' + '+' -> '146+')."""
    if assess_risk([row]).level is not Risk.CLEAR:
        return False
    target = norm(row)
    if not target:
        return False
    parts = [old for old in before_rows if old.get("box") and one_place(old, row) and norm(old)]
    if len(parts) < 2:
        return False
    parts.sort(key=lambda o: (o["box"][0], o["box"][1]))
    return "".join(norm(o) for o in parts) == target


def unexplained(before: Sighting, after: Sighting, cells: Cells, strokes=new_strokes, moving=Cells(), size=0,
                *, allow_icon_jitter: bool = False, proof_frames: tuple[Sighting, ...] = (),
                self_moving: Cells = Cells()) -> str | None:
    """What a newer picture shows in the places that changed, and the older frame does not account for.

    A word is accounted for when it was there before, and so is one of which only a clock went on. Where nothing was
    read, or not the same, only the pixels can tell whether something is printed. So an empty reading of a small place
    is no answer, and neither is a number where another reading would have found a price. Of the places that are known
    to be ``moving`` (non-start animations or 3-frame proven peripheral edge animations) the pixels and harmless
    contour glyphs say nothing, while any real word, multi-digit number, currency symbol or risk word still rejects.
    """
    places = [_cell_place(cell, after.obs.frame.shape) for cell in cells]
    moving_places = [_cell_place(cell, after.obs.frame.shape) for cell in moving] if moving else ()
    eff_self_moving = self_moving if self_moving else (moving if before.page == "detail" and len(proof_frames) >= 3 else Cells())
    self_moving_places = [_cell_place(cell, after.obs.frame.shape) for cell in eff_self_moving] if eff_self_moving else ()
    words = [r for r in after.obs.rows if r.get("box") and not 0 <= confidence(r, 1.0) < NOISE
             and any(_overlap(place, r["box"]) for place in places)]

    text = lambda row: _CLOCK.sub("#", compact(row.get("text")).upper())
    known_boxes, clock_boxes = [], []
    accounted = 0
    for row in words:
        if any(text(row) == text(old) for old in before.obs.rows if old.get("box") and one_place(row, old)):
            accounted += 1
            raw = compact(row.get("text"))
            if _CLOCK.search(raw):
                cboxes, sboxes = _clock_split_boxes(row["box"], raw)
                clock_boxes.extend(cboxes)
                known_boxes.extend(sboxes)
            else:
                known_boxes.append(row["box"])
        elif _merged_existing_word(row, before.obs.rows, text):
            accounted += 1
            known_boxes.append(row["box"])
        elif _same_ticketed_start_button(row, before, after.obs.frame):
            accounted += 1
            known_boxes.append(row["box"])
        elif _same_top_bar_balance(row, before.obs.rows, after.obs.frame):
            accounted += 1
            known_boxes.append(row["box"])
        elif _is_store_toggle(row, before.obs.rows, after.obs.frame):
            accounted += 1
            clock_boxes.append(row["box"])
        elif _is_car_title_scroll(row, before, after.obs.frame, proof_frames):
            accounted += 1
            clock_boxes.append(row["box"])
        elif _is_garage_shutter_icon(row, before, after.obs.frame):
            accounted += 1
            known_boxes.append(row["box"])
        elif _is_detail_badge_noise(row, before, after.obs.frame, moving_places or self_moving_places):
            accounted += 1
            known_boxes.append(row["box"])
        elif _is_self_moving_noise(row, before, after.obs.frame, self_moving_places, proof_frames):
            accounted += 1
            known_boxes.append(row["box"])
        elif _clock_tick_digit(row, before.obs.rows, words):
            accounted += 1
        elif _static_icon_jitter(before, after.obs.frame, row):
            accounted += 1
            known_boxes.append(row["box"])
        elif _is_icon_glyph(raw := compact(row.get("text"))) and (
            (moving_places and any(_overlap(place, row["box"]) for place in moving_places))
            or (allow_icon_jitter and (
                _is_pure_symbol(raw)
                or any(old.get("box") and one_place(row, old) and _is_icon_glyph(compact(old.get("text")))
                       for old in before.obs.rows)))
        ):
            accounted += 1
        elif allow_icon_jitter and assess_risk([row]).level == Risk.CLEAR and any(
            old.get("box") and one_place(row, old)
            and _is_crop_edge_jitter(raw.upper(), compact(old.get("text")).upper())
            for old in before.obs.rows
        ):
            accounted += 1
    if accounted < len(words):
        return "words"
    if strokes is new_strokes:
        measured = strokes(before.obs.frame, after.obs.frame, cells - moving, known_boxes, clocks=clock_boxes)
    else:
        measured = strokes(before.obs.frame, after.obs.frame, cells - moving, known_boxes)
    return "strokes" if measured > size else None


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
        complete = [seen for seen in frames if seen.complete]
        # A tolerated word still costs one more agreeing frame than a clean page.
        if (len(complete) < policy.frames + (risk.level > Risk.CLEAR)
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
        at = seen.obs.done if (not seen.complete and seen.obs.done is not None) else seen.obs.at
        return Proof(seen, request.target(seen), tuple(frames), at)

    @staticmethod
    def _ocr_budget(proof: Proof) -> tuple[float, float]:
        """Start timestamp and pure in-process OCR compute duration of the latest complete proof frame."""
        complete = next((seen for seen in proof.read if seen.complete), None)
        obs = complete.obs if complete is not None else proof.seen.obs
        cap_done = obs.at if obs.done is None else obs.done
        ocr_time = max(0.0, (obs.ocr_done or cap_done) - cap_done)
        return obs.at, ocr_time

    def _current(self, proof: Proof, request: Request) -> Proof | Dispatch:
        """The same proof, no older than a moment.

        One of the frames that were read completely has to look like all of a newer picture, as with a badge that blinks.
        Where even the most similar one differs, the picture is read before anything is sent, with the same veto of the
        whole frame. If that leaves something unexplained, nothing that was seen before counts any more, and whole frames
        have to prove everything again. Next to a Start only the places that are known to shimmer may be read so, and no
        art is excused. Any other change there starts over, and so does a pause after which nobody knows what happened.
        """
        clock, starting = self.observer.clock, request.effect is Effect.START_RACE
        for _ in range(self.REREADS):
            ocr_at, ocr_time = self._ocr_budget(proof)
            now = clock.monotonic()
            age = now - proof.at
            span = now - ocr_at
            if span - ocr_time > Tracker.GAP or span > Tracker.MAX_SPAN:
                self._journal("gap", page=proof.seen.page, effect=request.effect.value,
                              seconds=round(max(span - ocr_time, span), 1))
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "gap")
            if age <= self.AGED:
                return proof
            fresh = self.observer.glance()
            done = clock.monotonic() if fresh.done is None else fresh.done
            span = done - ocr_at
            if done - fresh.at > Tracker.GAP or span - ocr_time > Tracker.GAP or span > Tracker.MAX_SPAN:
                self._journal("gap", page=proof.seen.page, effect=request.effect.value,
                              seconds=round(max(done - fresh.at, span - ocr_time, span), 1))
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "gap")
            self_moving, stroke_moving = self._detail_self_motion(proof, starting=starting)
            witness = self._witness(proof, fresh.frame, starting, self_moving if starting else Cells())
            if witness is None:
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "changed_while_reading")
            seen, news = witness
            moved = self._moved(seen.obs.frame, fresh.frame, proof.target.box)
            # The dialog that is being closed is supposed to look like one.
            offered = not seen.spec.hazard and self.observer.catalog.visual(fresh.frame)
            if not (news or moved or offered):
                if clock.monotonic() - fresh.at <= self.STALE:
                    return replace(proof, at=fresh.at)
                continue         # This capture was held up. What it shows may be long over.
            again = new = None
            if not offered and not (starting and news - (lively_cells(seen) | self_moving)):
                if moved:
                    x, y, w, h = proof.target.box
                    news |= _box_cells((x, y, x + w, y + h), fresh.frame.shape)
                again = self.observer.reread(
                    seen, fresh, news,
                    faint=self.observer.in_parts and bool(self._strokes(seen.obs.frame, fresh.frame, news, faint=True)),
                    self_moving=self_moving if starting else Cells(),
                )
                complete_proof = tuple(s for s in proof.read if s.complete)
                start_moving = stroke_moving if starting else Cells()
                new = again and unexplained(seen, again, news, self._strokes, moving=start_moving,
                                            proof_frames=complete_proof,
                                            self_moving=self_moving if starting else Cells())
                if new and not starting:
                    art_moving, art_size = self._art(proof)
                    new = unexplained(seen, again, news, self._strokes, art_moving | stroke_moving, art_size,
                                      allow_icon_jitter=True, proof_frames=complete_proof, self_moving=self_moving)
                # Rotating/animated non-start menu pages (home carousel, hub tab sheen & pulsing free-pack,
                # lobby 3D car & pulsing Start, garage card shimmer, rewards city pan): if partial reread left
                # background/sheen changes unexplained, a fresh full-frame OCR with no new risk words (within
                # policy.risk), no purchase overlay, and intact target proves it.
                if new and not starting and seen.spec.rotating:
                    full = again if (again is not None and again.complete) else self.observer.read(fresh)
                    full_target = request.target(full)
                    if (full.page == seen.page
                            and full.risk.level <= POLICIES[request.effect].risk
                            and full.risk.level <= seen.risk.level
                            and set(full.risk.words) <= set(seen.risk.words)
                            and not self.observer.catalog.visual(fresh.frame)
                            and full_target is not None and full_target.same(proof.target)):
                        again, new = full, None
            if again is None or new:
                self._journal("changed", page=seen.page, effect=request.effect.value, cells=len(news),
                              some=sorted(news)[:6], new=new)
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "changed_while_reading")
            self.tracker.push(again)    # Not the purse: the balance on it was compared, but not read once more.
            proof = self._proof(request)
            if isinstance(proof, Dispatch):
                return proof
            now = clock.monotonic()
            new_ocr_at, new_ocr_time = self._ocr_budget(proof)
            new_span = now - new_ocr_at
            ocr_end = (again.obs.ocr_done if (again.complete and again.obs.ocr_done is not None)
                       else (fresh.at if fresh.done is None else fresh.done))
            if (now - fresh.at <= self.STALE and now - ocr_end <= self.AGED
                    and new_span - new_ocr_time <= Tracker.GAP and new_span <= Tracker.MAX_SPAN):
                return replace(proof, at=ocr_end)
        now = clock.monotonic()
        ocr_at, ocr_time = self._ocr_budget(proof)
        span = now - ocr_at
        if now - proof.at <= self.AGED and span - ocr_time <= Tracker.GAP and span <= Tracker.MAX_SPAN:
            return proof
        return Dispatch(Verdict.HOLD, "keeps_changing")

    def _witness(self, proof: Proof, frame, starting: bool, allowed: Cells = frozenset()) -> tuple[Sighting, Cells] | None:
        """The one completely read frame that looks most like this picture, and where it differs from it."""
        complete = [seen for seen in proof.read if seen.complete]
        if not complete:
            return None

        def apart(pair):
            seen, cells = pair
            return len(cells - (lively_cells(seen) | allowed)) if starting else 0, len(cells)
        return min(((seen, self._changed(seen.obs.frame, frame)) for seen in complete), key=apart)

    def _detail_self_motion(self, proof: Proof, *, starting: bool = True) -> tuple[Cells, Cells]:
        """Constrained multi-frame peripheral self-motion discovery on detail pages.

        Discovers ``(self_moving, stroke_moving)`` strictly outside critical controls, decision numbers, and the
        central modal popup core across >= 3 clean complete proof frames for ``START_RACE`` (>= 2 for non-start).
        """
        if proof.seen.page != "detail":
            return Cells(), Cells()
        frames = [seen.obs for seen in proof.read if seen.complete][-4:]
        if len(frames) < (3 if starting else 2) or not hasattr(frames[0].frame, "dtype"):
            return Cells(), Cells()
        shape = frames[0].frame.shape
        envelope = _detail_peripheral_envelope(frames[0].frame)
        if not envelope:
            return Cells(), Cells()
        detect = (lambda a, b: changed_cells(a, b, limit=5.0, level=8, strokes=3)) if self._changed is changed_cells else self._changed
        raw_changed = Cells().union(*(detect(a.frame, b.frame) & envelope for a, b in combinations(frames, 2)))
        if not raw_changed:
            return Cells(), Cells()
        self_moving = set(_dilate_cells(raw_changed, envelope))
        # Cohesive peripheral decorative cards/strips whose diagonal sweep traverses the whole widget once triggered:
        place = layout_of_frame(frames[0].frame).bounds_ltrb_to_canvas
        crown_cells = _box_cells(place((228, 0, 316, 60), "left", v_anchor="top"), shape)
        for widget_area, anchor, vertical in (
            ((60, 78, 170, 204), "left", "top"),     # Mini class card foil sweep
            ((170, 118, 440, 164), "left", "top"),   # Car-name marquee strip
            ((168, 156, 290, 206), "left", "top"),   # Maxed-car gold foil '最高' shimmer bar
            ((472, 138, 566, 226), "left", "top"),   # Non-maxed wildcard star badge
            ((18, 298, 62, 344), "left", "center"),  # Left mailbox [!] badge
            ((1156, 100, 1220, 160), "right", "top"),  # Garage shutter + [!]
        ):
            wcells = _box_cells(place(widget_area, anchor, v_anchor=vertical), shape) & envelope
            if raw_changed & wcells:
                self_moving |= wcells
        sm_frozen = Cells(self_moving)
        crisp = Cells().union(*(_crisp_step_cells(a.frame, b.frame, sm_frozen) for a, b in zip(frames, frames[1:])))
        # Non-crown peripheral self-moving widgets excuse internal sweep strokes once OCR proves zero risk/price/words;
        # the crown tab itself still requires observed consecutive crisp strokes so synthetic empty-OCR crown tests hold.
        stroke_moving = (sm_frozen - crown_cells) | (_dilate_cells(_dilate_cells(crisp, sm_frozen), sm_frozen) if crisp else Cells())
        return sm_frozen, stroke_moving

    def _detail_motion(self, proof: Proof) -> Cells:
        return self._detail_self_motion(proof)[0]

    def _art(self, proof: Proof) -> tuple[Cells, int]:
        """What comes and goes on this page and is no print: its places, and how large such things are elsewhere.

        Three frames were read completely, and all of them were clean. Where every two of them differ something moves.
        If every two of them also differ by small things in other places, like sparks, a new one of that size is one
        more of them. Words are read in any case, and a price is longer than a spark.
        """
        frames = list(reversed([seen.obs for seen in proof.read if seen.complete][-3:]))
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
        reason = "page_changed"
        try:
            for _ in range(2 * self.LOOKS):
                try:
                    self.observer.check()
                    if veto := self.ledger.veto() or permit.expired():
                        reason = veto
                        break
                    if isinstance(proof, Proof):
                        proof = self._current(proof, request)
                    self.observer.check()
                    if veto := self.ledger.veto() or permit.expired():
                        reason = veto
                        break
                    if isinstance(proof, Proof) and (target is None or proof.target.same(target)):
                        return proof
                    reason = "page_changed"
                    self.observer.clock.sleep(.2)
                    self.observer.check()
                    if veto := self.ledger.veto() or permit.expired():
                        reason = veto
                        break
                    self.look()
                    proof = self._prove(request)
                except Exception as exc:
                    if not _no_picture(exc):
                        raise
                    self._journal("no_picture", error=type(exc).__name__)
                    reason, proof = "no_picture", Dispatch(Verdict.HOLD, "no_picture")
        except Stopped:
            reason = "stopped"
        # Intercepted deterministically before reaching the device: cancel instead of locking UNRESOLVED.
        self.ledger.cancel_unsent(f"not_sent:{reason}")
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
