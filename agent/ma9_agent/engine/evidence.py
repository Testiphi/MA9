"""What one capture proves. One frame in, one page verdict out.

Recognizers answer "which page is this, and which labelled controls does it
offer". They never decide what to do. Risk words are graded here once for the
whole frame, instead of being re-checked by every workflow with its own
exceptions. A page may explain single rows whose meaning it can prove, such as
the token card of a receipt. It cannot switch off a word for the whole frame.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from enum import IntEnum
from functools import cached_property
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, NamedTuple
import re

from ..receipt_ocr_risk import receipt_offer
from ..screen_evidence import Evidence, compact, confidence, merged
from ..screen_risk import (PRICE_OR_CONFIRMATION, SPEND, detect_system_shade_overlay,
                           price_near, spend_text, store_grid)


class Risk(IntEnum):
    """How strongly a frame suggests spending or asks for a decision."""

    CLEAR = 0
    GLYPH = 1   # A lone currency symbol. OCR invents these over artwork and avatars.
    ASK = 2     # A price caption or a confirmation, with nothing offered. Notices look like this.
    NOUN = 3    # A currency or advert is mentioned, nothing is offered.
    OFFER = 4   # A spending verb, or a symbol attached to a number.
    DIALOG = 5  # An offer together with a confirmation, or a purchase panel in pixels.


_SYMBOL = re.compile(r"[¥￥$€£]|\d(?:元|円)")
_NOUN = re.compile(r"蓝币|代币|广告|礼包|门票|WATCHAD|TOKENS?|TICKETS?")
_KEEP_TOP_EDGE_CHARS = re.compile(r"[\dA-Za-z\u4e00-\u9fff¥￥$€£¢₩₽+#!！×✕X<>]")


def strip_system_edge_noise(rows: Iterable[Mapping], frame: Any) -> tuple[Mapping, ...]:
    """Filter y=0 top-bezel OS/floating-dock handle emoji hallucinations without touching any text, digit, or currency."""
    rows_tup = tuple(rows)
    if frame is None or not rows_tup or not hasattr(frame, "shape"):
        return rows_tup
    from ..viewport import layout_of_frame

    scale = layout_of_frame(frame).canvas_height / 720.0
    max_top = round(4 * scale)
    max_bottom = round(32 * scale)
    kept: list[Mapping] = []
    changed = False
    for row in rows_tup:
        box = row.get("box") if isinstance(row, Mapping) else None
        txt = compact(row.get("text")) if isinstance(row, Mapping) else ""
        if (box and len(box) == 4 and box[1] <= max_top and box[1] + box[3] <= max_bottom
                and 0.0 <= confidence(row, 1.0) < 0.55 and txt and not _KEEP_TOP_EDGE_CHARS.search(txt)):
            changed = True
            continue
        kept.append(row)
    return tuple(kept) if changed else rows_tup


@dataclass(frozen=True)
class RiskReport:
    level: Risk
    words: tuple[str, ...] = ()


def purchase_visual(frame) -> bool:
    from ..currency_guard import is_forbidden_purchase_visual

    return is_forbidden_purchase_visual(frame)


def _receipt_offer(rows, proven=()):
    if re.search("继续(?!比赛|游戏|游玩)|恭喜|获得了这些奖励|礼物|赠礼|专属好礼|来信|活动说明|活动引导", merged(rows)):
        return receipt_offer(rows, proven)


def assess_risk(rows, frame=None, *, explained=(), visual=None) -> RiskReport:
    """Grade negative evidence. ``explained`` are rows of this very frame whose meaning a page proved."""
    rows = tuple(rows)
    # A receipt may explain passive reward labels, never a price elsewhere on the capture.
    offer = _receipt_offer(rows, explained)
    shade = detect_system_shade_overlay(rows)
    rows = [r for r in rows if isinstance(r, Mapping) and not any(r is e for e in explained)]
    level, words = (Risk.DIALOG, ["system_shade_overlay"]) if shade else (Risk.CLEAR, [])
    if offer:
        level = max(level, Risk.OFFER)
        words.append(offer.group() or "promotional_price")
    cues = spend_text(rows, frame=frame)
    for hit in SPEND.finditer(cues):
        word = hit.group()
        if _SYMBOL.fullmatch(word):
            # Attached to an amount it is a price, on its own it is noise.
            source = [r for r in rows if word[-1] in compact(r.get("text"))]
            priced = any(re.search(r"\d", compact(r.get("text"))) or price_near(rows, r, frame=frame)
                         for r in source)
            grade = Risk.OFFER if priced else Risk.GLYPH
        else:
            grade = Risk.NOUN if _NOUN.fullmatch(word) else Risk.OFFER
        words.append(word)
        level = max(level, grade)
    asks = [m.group() for m in PRICE_OR_CONFIRMATION.finditer(cues + "|" + merged(rows))]
    if asks:
        words += asks
        level = Risk.DIALOG if level >= Risk.OFFER else max(level, Risk.ASK)
    if store_grid(rows, frame=frame) or (frame is not None and (visual or purchase_visual)(frame)):
        level = Risk.DIALOG
        words.append("purchase_panel")
    return RiskReport(level, tuple(sorted(set(words))))


@dataclass(frozen=True)
class Control:
    """A labelled button on the current page. Workflows name it, never its coordinates."""

    label: str
    point: tuple[int, int]
    size: tuple[int, int] = (120, 44)
    navigates: bool = False   # A "Start" that is proven to only open the next page.

    NEAR = 12        # Pixels the text box of a resting button may jitter. Not a field.

    @property
    def box(self) -> tuple[int, int, int, int]:
        w, h = self.size
        return self.point[0] - w // 2, self.point[1] - h // 2, w, h

    def same(self, other: "Control | None") -> bool:
        return (other is not None and other.label == self.label
                and max(abs(a - b) for a, b in zip(self.point, other.point)) <= self.NEAR)


class Car(NamedTuple):
    """What tells one car page from another, and what its start would use. Saved with the start."""

    figures: tuple | None    # Its printed performance values. Two cars may well share a score and a tank.
    score: int | None
    tank: int | None
    fuel: int | None

    @classmethod
    def of(cls, facts: Mapping) -> "Car":
        return cls(*(facts.get(name) for name in ("figures", "score", "tank", "fuel")))

    def or_else(self, chosen: "Car") -> "Car":
        """The same car, with what was legible only on the other page."""
        return Car(*(now if now is not None else then for now, then in zip(self, chosen)))

    def doubt(self, chosen: "Car") -> str | None:
        """Missing optional figures are not a conflict. Readable fields must agree."""
        pairs = [pair for pair in zip(self[:3], chosen[:3]) if None not in pair]
        if any(now != then for now, then in pairs) or None not in (self.fuel, chosen.fuel) and self.fuel < chosen.fuel:
            return "another_car"
        return None


@dataclass(frozen=True)
class Observation:
    """One capture and its OCR. ``seq`` increases with every capture, including pixel-only ones."""

    seq: int
    at: float
    frame: Any = None
    rows: tuple[Mapping, ...] = ()
    done: float | None = None      # When the capture returned. The picture was taken at some moment since ``at``.
    complete: bool = True          # False when rows were only partially reread from an earlier complete frame.
    ocr_done: float | None = None  # When full-frame OCR finished, separating own compute from external pauses.
    ocr_reused: bool = False       # True when rows were reused via conservative static-frame pixel verification.
    reused_from: int | None = None # Sequence number of the genuine full-frame OCR observation that was reused.

    def apart(self, earlier: "Observation") -> bool:
        """May so much time lie between the two pictures that nobody knows what happened in between?"""
        end = self.at if self.done is None else self.done
        if earlier.ocr_done is None:
            return _apart(self.at, self.done, earlier.at)
        ocr_time = max(0.0, earlier.ocr_done - (earlier.at if earlier.done is None else earlier.done))
        span = end - earlier.at
        return (span - ocr_time > Tracker.GAP) or (span > Tracker.MAX_SPAN)

    @cached_property
    def text(self) -> str:
        return merged(self.rows)

    @cached_property
    def evidence(self) -> Evidence:
        return Evidence.for_frame(self.rows, self.frame)

    def once(self, read: Callable[["Observation"], Any]):
        """Share one expensive reading of this frame between several page readers."""
        cache = self.__dict__.setdefault("_shared", {})
        if read not in cache:
            value = read(self)
            if value is self:
                return self  # Never keep the captured image alive via a self-reference.
            cache[read] = value
        return cache[read]

    def has(self, *labels: str) -> bool:
        return all(label in self.text for label in labels)

    def read_digits(self, read_line, roi):
        """Retry an empty crop only. Never discard a conflicting or low-score line."""
        from .roi_contrast import enhanced

        rows = read_line(self.frame, roi)
        if rows or not self.complete or self.ocr_reused or self.reused_from is not None:
            return rows
        crop = enhanced(self.frame, roi)
        if crop is None:
            return rows
        x, y, w, h = roi
        local = read_line(crop, (0, 0, w, h)) or ()
        if len(local) == 1 and tuple(local[0].get("box") or ()) == (0, 0, w, h):
            return [dict(local[0], box=roi)]
        return None

    def word(self, labels, area, *, anchor="left", v_anchor="top", threshold=.85):
        """The only confident word in a 720p reference area, projected onto this canvas."""
        from ..viewport import layout_of_frame

        labels = {labels} if isinstance(labels, str) else set(labels)
        bounds = layout_of_frame(self.frame).bounds_ltrb_to_canvas(area, anchor, v_anchor=v_anchor)
        return self.evidence.unique(bounds, labels, threshold)

    def button(self, labels, area, **where) -> Control | None:
        hit = self.word(labels, area, **where)
        return Control(hit.text, hit.point, (round(hit.width) + 24, round(hit.height) + 16)) if hit else None


def frozen(values: Mapping | None) -> Mapping:
    return MappingProxyType(dict(values or {}))


@dataclass(frozen=True)
class PageRead:
    """A positive identification. ``identity`` must repeat on the next frame to count as stable."""

    identity: tuple = ()
    facts: Mapping[str, Any] = field(default_factory=dict)
    controls: Mapping[str, Control] = field(default_factory=dict)
    explained: tuple[Mapping, ...] = ()   # Single rows whose meaning the page proves by layout or pixels.
    provisional: bool = False             # Good for confirming other frames. No input is based on this one.
    prefer_full_ocr: bool = False         # An anchor crop missed critical evidence on this otherwise known page.

    def incomplete_fields(self) -> bool:
        """A partial recognition is a reason to localize again, never a second observation."""
        facts = self.facts
        return bool(self.provisional or facts.get("cost_unconfirmed") or
                    any(k in facts and facts[k] is None for k in ("figures", "fuel", "tank")))


@dataclass(frozen=True)
class PageSpec:
    name: str
    read: Callable[[Observation], PageRead | None]
    modal: bool = False              # An overlay hides whatever base page is still legible behind it.
    hazard: bool = False             # A spending dialog. Closing it is the only input it may receive.
    covers: frozenset[str] = frozenset()  # Pages of the same layer this one is a stricter reading of.
    # Places that shimmer by themselves, as (720p area, anchor, vertical anchor). They may change without the
    # evidence starting over, but only when what they show now was read as well.
    lively: tuple[tuple[tuple[int, int, int, int], str, str], ...] = ()
    # Non-start menu pages whose promotional banner rotates continuously (e.g. home tab carousel).
    rotating: bool = False
    vote_earnings: bool = False  # Opt in only for accounting pages that can wait for another capture.


@dataclass(frozen=True)
class Sighting:
    """The verdict for one observation. ``page`` is None when nothing, or too much, matched."""

    obs: Observation
    page: str | None = None
    read: PageRead = PageRead()
    spec: PageSpec | None = None
    risk: RiskReport = RiskReport(Risk.CLEAR)
    raw: RiskReport = RiskReport(Risk.CLEAR)   # The same frame without any explanation.
    note: str = ""

    @property
    def facts(self):
        return self.read.facts

    @property
    def key(self):
        return (self.page, self.read.identity)

    @property
    def complete(self) -> bool:
        return self.obs.complete


class PageCatalog:
    """All pages are evaluated against one frame. Order never decides between two matches."""

    def __init__(self, pages: Iterable[PageSpec], *, visual=None):
        from .purse import SettlementVote
        self._settlement = SettlementVote()
        self.pages = {p.name: p for p in pages}
        self.visual = visual or purchase_visual   # Also asked about frames that were not read.
        for page in self.pages.values():
            unknown = page.covers - set(self.pages)
            if unknown:
                raise ValueError(f"{page.name} covers unknown pages {sorted(unknown)}")

    def read(self, obs: Observation) -> Sighting:
        if "MA9" in obs.text and "免ROOT无障碍" in obs.text:
            self._settlement.reset()
            return Sighting(obs, note="host_overlay", raw=assess_risk(obs.rows, obs.frame, visual=self.visual))
        if detect_system_shade_overlay(obs.rows):
            self._settlement.reset()
            risk = assess_risk(obs.rows, obs.frame, visual=self.visual)
            return Sighting(obs, risk=risk, raw=risk, note="system_shade_overlay")
        seen = self._classify(obs)
        if seen.page == "daily_gallery":
            from .gallery_background import poster_veto
            if poster_veto(obs):
                self._settlement.reset()
                risk = RiskReport(max(Risk.OFFER, seen.raw.level), (*seen.raw.words, "poster_spend"))
                return Sighting(obs, risk=risk, raw=risk, note="poster_spend_veto")
        if seen.page == "purchase" and not seen.read.controls and "限时充值奖励" in obs.text:
            from .gallery_background import moving_poster
            if moving_poster(obs):
                self._settlement.reset()
                return Sighting(obs, raw=seen.raw, note="gallery_transition")
        # Keep a recognized purchase on its hazard page, but expose no control on a vetoed receipt.
        if _receipt_offer(obs.rows, seen.read.explained if seen.page == "receipt" else ()):
            self._settlement.reset()
            risk = assess_risk(obs.rows, obs.frame, visual=self.visual)
            if seen.page == "purchase" and seen.spec and seen.spec.hazard:
                return replace(seen, read=replace(seen.read, controls={}), risk=risk, raw=risk)
            return Sighting(obs, risk=risk, raw=risk, note="receipt_spend_veto")
        if (seen.spec and seen.spec.vote_earnings and not seen.spec.rotating
                and "coins_earned" in seen.facts and obs.seq > 0 and obs.ocr_done is not None):
            return self._settlement.observe(seen)
        if self._settlement.seq is not None:
            self._settlement.reset()
        return seen

    def _classify(self, obs):
        if obs.frame is not None and obs.rows:
            cleaned = strip_system_edge_noise(obs.rows, obs.frame)
            if cleaned is not obs.rows:
                obs = replace(obs, rows=cleaned)
        hits = []
        for spec in self.pages.values():
            try:
                found = spec.read(obs)
            except Exception as exc:  # A broken reader must not let another page be acted on.
                return Sighting(obs, note=f"reader_error:{spec.name}:{type(exc).__name__}")
            if found is not None:
                hits.append((spec, found))
        if not hits and obs.frame is not None and ("race" in self.pages or "loading" in self.pages):
            from .roi_contrast import race_view
            if ((view := race_view(obs.frame)) is not None
                    and assess_risk(obs.rows, obs.frame, visual=self.visual).level == Risk.CLEAR):
                retry = replace(obs, frame=view)
                for name in ("race", "loading"):
                    if (spec := self.pages.get(name)) is not None:
                        try:
                            found = spec.read(retry)
                        except Exception as exc:
                            return Sighting(obs, note=f"reader_error:{name}:{type(exc).__name__}")
                        if found is not None and not found.controls:
                            hits.append((spec, found))
        layer = [h for h in hits if h[0].modal] or hits
        best = [h for h in layer if not any(h[0].name in o[0].covers for o in layer if o is not h)]
        if len(best) != 1:
            return Sighting(obs, note="conflict:" + ",".join(sorted(h[0].name for h in best)) if best else "unknown")
        spec, found = best[0]
        # A symbolic replay has named buttons instead of pixels. Normalize before
        # Purse.watch so the handler sees the very same facts object.
        if (spec.name == "detail" and "start_lit" not in found.facts and "发车" in found.controls
                and not hasattr(obs.frame, "dtype") and getattr(obs.frame, "page", None) == spec.name
                and getattr(obs.frame, "buttons", ())):
            lit = found.facts.get("playable") is True and found.controls["发车"].label in {"开始", "开始比赛", "PLAY"}
            found = replace(found, facts=dict(found.facts, start_lit=lit))
        raw = assess_risk(obs.rows, obs.frame, visual=self.visual)
        risk = assess_risk(obs.rows, obs.frame, explained=found.explained, visual=self.visual) if found.explained else raw
        return Sighting(obs, spec.name, found, spec, risk, raw)


def _apart(at: float, done: float | None, earlier: float) -> bool:
    return (at if done is None else done) - earlier > Tracker.GAP


class Tracker:
    """The latest sightings of one identical page. Another page or any input starts over."""

    GAP = 5.0        # Seconds of external pause or capture stall after which nobody knows what happened in between.
    MAX_SPAN = 12.0  # Absolute ceiling on frame-to-frame wall span even during continuous slow OCR.

    def __init__(self):
        self.reset()

    def reset(self):
        self.last: Sighting | None = None
        self.streak = 0      # Distinct captures of this page, whatever else was on them.
        self.danger = 0      # Consecutive sightings that look like a purchase dialog.
        self.since = 0.0     # When the first of these captures was taken.
        self._seen: deque[Sighting] = deque(maxlen=48)

    def push(self, sighting: Sighting) -> int:
        last = self.last
        if sighting.page is None:
            self.reset()
        elif last is None or last.key != sighting.key or sighting.obs.apart(last.obs):
            self._seen.clear()
            self._seen.append(sighting)
            self.streak, self.since = 1, sighting.obs.at
        elif sighting.obs.seq > last.obs.seq:
            if sighting.obs.ocr_reused and len(self._seen) == self._seen.maxlen:
                # Keep the first real reading and its timestamp even at very high poll rates.
                oldest_reuse = next((i for i, s in enumerate(self._seen) if s.obs.ocr_reused), 1)
                del self._seen[oldest_reuse]
            self._seen.append(sighting)
            self.streak += 1
        self.danger = self.danger + 1 if sighting.risk.level >= Risk.DIALOG else 0
        self.last = sighting
        return self.streak

    def agreeing(self, find: Callable[[Sighting], Control | None], *, strict=False,
                 idle: Callable[[Sighting], bool] = lambda seen: False) -> list[Sighting]:
        """The latest frames, newest first, that agree on this control and on every risk word.

        A frame without the control, with another label or place, or with any other word that could
        mean spending does not count, and neither does anything before it or before a gap.
        ``strict`` compares the words that a page explained as well. A frame on which the control is only ``idle``,
        such as a button in the pale phase of its pulse, does not count either, but it interrupts nothing.
        """
        newest, frames = self.last, []
        target = find(newest) if newest and self._seen else None
        for seen in reversed(self._seen if target else ()):
            if seen.risk != newest.risk or (strict and seen.raw != newest.raw):
                break
            if idle(seen):
                continue
            if not target.same(find(seen)):
                break
            frames.append(seen)
        return frames


class Vote:
    """A number is believed after ``need`` equal consecutive readings. An unreadable one or a gap starts over."""

    def __init__(self, need=2):
        self.need, self.value, self.count, self.at, self.ocr_time = need, None, 0, None, 0.0

    def push(self, value, at: float | None = None, done: float | None = None, ocr_done: float | None = None):
        """``at`` and ``done`` say when the capture of this reading began and when it returned."""
        end = at if done is None else done
        if None not in (at, self.at):
            span = end - self.at
            gap = (span - self.ocr_time > Tracker.GAP) or (span > Tracker.MAX_SPAN)
        else:
            gap = False
        self.at = at
        self.ocr_time = max(0.0, ocr_done - end) if None not in (ocr_done, end) else 0.0
        if value is None:
            self.value, self.count = None, 0
        elif value == self.value and not gap:
            self.count += 1
        else:
            self.value, self.count = value, 1
        return self.value if self.count >= self.need else None


__all__ = ["Car", "Control", "Observation", "PageCatalog", "PageRead", "PageSpec", "Risk", "RiskReport",
           "Sighting", "Tracker", "Vote", "assess_risk", "compact", "confidence", "frozen"]
