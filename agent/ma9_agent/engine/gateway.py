"""The only place that touches the game.

Workflows ask to press a control by name with a declared ``Effect``; ``Gateway``
verifies multi-frame evidence via ``POLICIES``. ``PageMotionPolicy`` injects
page-specific ROI/self-motion rules while ``diff_motion.py`` owns pixel metrics.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from itertools import combinations
import math
import re
from typing import Any, Callable, Mapping

from ..screen_evidence import compact, only
from ..screen_risk import SPEND
from ..settlement_watch import SettlementWindow
from ..viewport import layout_of_frame
from .closeup import SCALES, add_rows, read_difference, with_difference
from .detail_guard import DEFAULT_MOTION_GUARD, PageMotionPolicy, unexplained
from .diff_motion import (
    GRID, NOISE, Cells, _areas, _box_cells, _cell_place, _overlap, _valid_overlay,
    changed_cells, lively_cells, new_strokes, patch_changed,
)
from .evidence import Control, Observation, PageCatalog, Risk, Sighting, Tracker
from .ledger import PRESSED, Permit, StartBlocked, StartLedger, StartWithheld, LedgerError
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
_START_WORD = re.compile(r"(?:开始(?:比赛)?|PLAY|START)[今令又A]?!?([012])?")
PULSE = "start_in_pulse"
_SPENDING_LABEL = re.compile(
    r"\d|[¥￥$€£]|买|购|充值|充能|补充|补油|补票|加油|燃料|油|票|蓝币|代币|点券|现金|金币|价|支付|付款|消耗|花费|"
    r"解锁|升级|升星|兑换|礼包|商店|商城|订阅|广告|观看|刷新|抽|开包|"
    r"BUY|PURCHASE|PAY|REFILL|FUEL|TICKET|TOKEN|CREDIT|UNLOCK|UPGRADE|SHOP|STORE|WATCH|\bADS?\b|REFRESH"
)


class Verdict(str, Enum):
    SENT, UNSURE, HOLD, VETO = "sent", "unsure", "hold", "veto"


@dataclass(frozen=True)
class Dispatch:
    verdict: Verdict
    reason: str = ""

    @property
    def dispatched(self):
        return self.verdict in (Verdict.SENT, Verdict.UNSURE)


@dataclass(frozen=True)
class Request:
    name: str
    effect: Effect
    permit: Permit | None
    find: Callable[[Sighting], Control | None]

    def target(self, seen: Sighting) -> Control | None:
        return None if self.permit and self.permit.doubt(seen) else self.find(seen)

    def idle(self, seen: Sighting) -> bool:
        return self.permit is not None and self.permit.doubt(seen) == PULSE


@dataclass(frozen=True)
class Proof:
    seen: Sighting
    target: Control
    read: tuple[Sighting, ...]
    at: float


class Outdated(RuntimeError): pass
class Stopped(RuntimeError): pass


def _no_picture(exc: Exception) -> bool:
    return (isinstance(exc, (RuntimeError, OSError, ValueError)) and not storage_failed(exc)
            and not isinstance(exc, (Stopped, Outdated, LedgerError, StartBlocked, FaultError)))


class Observer:
    """Owns capture and OCR, and numbers every frame."""

    SLOW = .5
    QUICK = .18

    def __init__(self, capture: Callable[[], Any], recognize: Callable[[Any], list], catalog: PageCatalog,
                 clock, stopping: Callable[[], bool], *, parts: Callable[[Any, list, float], list | None] | None = None,
                 roi: Callable[[Any, tuple[int, int, int, int]], list] | None = None,
                 motion_policy: PageMotionPolicy = DEFAULT_MOTION_GUARD):
        self._capture, self._recognize, self._parts, self._roi = capture, recognize, parts, roi
        self.catalog, self.clock, self.stopping = catalog, clock, stopping
        self.motion_policy = motion_policy
        self.seq = 0
        self.reading = math.inf

    @property
    def in_parts(self) -> bool:
        return self.reading > self.QUICK

    def check(self):
        if self.stopping():
            raise Stopped

    def glance(self) -> Observation:
        self.check()
        began = self.clock.monotonic()
        frame = self._capture()
        self.check()
        self.seq += 1
        at = self.clock.monotonic()
        return Observation(self.seq, began if at - began > self.SLOW else at, frame, done=at)

    def look(self) -> Sighting:
        return self.read(self.glance())

    def read(self, shot: Observation) -> Sighting:
        began = self.clock.monotonic()
        rows = tuple(self._recognize(shot.frame))
        finished = self.clock.monotonic()
        self.reading = finished - began
        self.check()
        return self.catalog.read(replace(shot, rows=rows, complete=True, ocr_done=finished))

    def identify(self, frame) -> Sighting:
        rows = tuple(self._recognize(frame))
        self.check()
        return self.catalog.read(Observation(0, self.clock.monotonic(), frame, rows))

    def _read_decision_rois(self, page: str | None, picture, places, ov) -> list[dict]:
        rois = self.motion_policy.decision_rois(page)
        if not rois or self._roi is None or not places or not hasattr(picture, "dtype"):
            return []
        new = []
        h_img, w_img = picture.shape[:2]
        place_fn = layout_of_frame(picture).bounds_ltrb_to_canvas
        for _, area, anchor, v_anchor in rois:
            rl, rt, rr, rb = place_fn(area, anchor, v_anchor=v_anchor)
            cl, ct, cr, cb = max(0, round(rl)), max(0, round(rt)), min(w_img, round(rr)), min(h_img, round(rb))
            if cr - cl < 8 or cb - ct < 8 or not any(_overlap(p, (cl, ct, cr - cl, cb - ct)) for p in places):
                continue
            found_roi = list(self._roi(picture, (cl, ct, cr - cl, cb - ct)) or ())
            if ov is not None:
                ol, ot, or_, ob = ov
                found_roi = [row for row in found_roi if not (
                    row.get("box") and ol <= row["box"][0] + row["box"][2] // 2 <= or_
                    and ot <= row["box"][1] + row["box"][3] // 2 <= ob
                )]
            new = add_rows(new, found_roi)
        return new

    def reread(self, seen: Sighting, fresh: Observation, cells: Cells, *, faint=False,
               self_moving: Cells = frozenset()) -> Sighting | None:
        if self._parts is None:
            return None
        if not self.in_parts:
            return self.read(fresh)
        places = _areas(cells, fresh.frame.shape, [r["box"] for r in seen.obs.rows if r.get("box")])
        rows = [r for r in seen.obs.rows if not any(_overlap(p, r.get("box")) for p in places)]
        picture, height = fresh.frame, fresh.frame.shape[0]
        ov = _valid_overlay(fresh.frame)
        if ov is not None:
            l, t, r, b = ov
            picture = picture.copy()
            picture[t:b, l:r] = 0
        new = self._read_decision_rois(seen.page, picture, places, ov)
        sm_places = tuple(_cell_place(c, fresh.frame.shape) for c in (cells & self_moving)) if self_moving else ()
        if faint and places:
            prev = seen.obs.frame
            if (prev_ov := _valid_overlay(prev)) is not None or ov is not None:
                prev = prev.copy()
                for mask_rect in (prev_ov, ov):
                    if mask_rect is not None:
                        ml, mt, mr, mb = mask_rect
                        prev[mt:mb, ml:mr] = 0
            mute_diff = self.motion_policy.mute_diff_regions(seen, fresh.frame)
            picture, places = with_difference(prev, picture, places, mute_diff=mute_diff)
        for scale in SCALES if places else ():
            began = self.clock.monotonic()
            found = self._parts(picture, places, scale)
            self.check()
            if found is None:
                if scale == SCALES[0]:
                    return self.read(fresh)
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
        for _ in range(looks):
            if self.look().page == page:
                return True
            self.clock.sleep(.3)
        return False


class _LastCheck(SettlementWindow):
    """Asked by either host immediately before an input leaves for the device."""

    def __init__(self, ask: Callable[[], Any]):
        super().__init__(math.inf)
        self._ask, self.passed, self.refused = ask, False, None

    def check(self): pass

    def ask(self):
        try:
            self._ask()
        except Exception as exc:
            self.refused = exc
            raise

    def check_input(self, kind=None):
        if self.refused:
            raise self.refused
        if kind is not None and self.passed:
            raise RuntimeError("one permission sends one input")
        self.ask()
        self.passed = True


class Gateway:
    DANGER_FRAMES, AGED, STALE, REREADS, LOOKS = 3, .25, 2.0, 3, 12
    SPENDING = frozenset({"spending_label", "hazard_page", "spending_dialog"})

    def __init__(self, observer: Observer, tap: Callable[[int, int], bool], ledger: StartLedger,
                 *, moved=patch_changed, changed=changed_cells, strokes=new_strokes,
                 journal=lambda event, **fields: None, motion_policy: PageMotionPolicy = DEFAULT_MOTION_GUARD):
        self.observer, self._tap, self.ledger = observer, tap, ledger
        self.tracker, self.purse, self.motion_policy = Tracker(), Purse(), motion_policy
        self._moved, self._changed, self._strokes, self._journal = moved, changed, strokes, journal

    def look(self) -> Sighting:
        sighting = self.observer.look()
        self.tracker.push(sighting)
        self.purse.watch(sighting)
        return sighting

    def foreign_input(self):
        self.tracker.reset()
        self.purse.interrupt()

    def review(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        return self._review(_named(control, effect, permit))

    def press(self, control: str, effect: Effect, permit: Permit | None = None) -> Dispatch:
        return self._deliver(_named(control, effect, permit), lambda target: self._tap(*target.point))

    def start_at(self, point: tuple[int, int], pages: frozenset[str], permit: Permit,
                 send: Callable[[], Any]) -> Dispatch:
        self.foreign_input()
        request = Request("start", Effect.START_RACE, permit, lambda seen: _start_word(seen, point, pages, permit.price))
        result = Dispatch(Verdict.HOLD, "not_seen")
        for _ in range(self.LOOKS):
            if (seen := self.look()).page in pages:
                self.purse.read(seen.facts)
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
        risk = now.raw if starting else now.risk
        if now.spec.hazard:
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
                raise StartWithheld(reason)
            self.ledger.arm(request.permit)
            proof = self._confirm(request, proof)

            def ask():
                nonlocal proof
                proof = self._confirm(request, proof, proof.target)
        sent = self._send(lambda: send(proof.target), ask)
        if sent.verdict is Verdict.SENT and request.permit:
            self.ledger.advance(PRESSED)
        return sent

    def _prove(self, request: Request) -> Proof | Dispatch:
        verdict = self._review(request)
        if not verdict.dispatched:
            return verdict
        self.look()
        proof = self._proof(request)
        return proof if isinstance(proof, Dispatch) else self._current(proof, request)

    def _proof(self, request: Request) -> Proof | Dispatch:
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
        complete = next((seen for seen in proof.read if seen.complete), None)
        obs = complete.obs if complete is not None else proof.seen.obs
        cap_done = obs.at if obs.done is None else obs.done
        ocr_time = max(0.0, (obs.ocr_done or cap_done) - cap_done)
        return obs.at, ocr_time

    def _reread_changed(self, proof: Proof, request: Request, seen: Sighting, fresh: Observation, news: Cells, *,
                        moved: bool, offered: bool, starting: bool,
                        self_moving: Cells, stroke_moving: Cells) -> tuple[Sighting | None, str | None]:
        if offered or (starting and news - (lively_cells(seen) | self_moving)):
            return None, None
        if moved:
            x, y, w, h = proof.target.box
            news |= _box_cells((x, y, x + w, y + h), fresh.frame.shape)
        faint = self.observer.in_parts and bool(self._strokes(seen.obs.frame, fresh.frame, news, faint=True))
        again = self.observer.reread(seen, fresh, news, faint=faint, self_moving=self_moving if starting else Cells())
        complete_proof = tuple(s for s in proof.read if s.complete)
        new = again and unexplained(seen, again, news, self._strokes, moving=stroke_moving if starting else Cells(),
                                    proof_frames=complete_proof, self_moving=self_moving if starting else Cells(),
                                    motion_policy=self.motion_policy)
        if new and not starting:
            art_moving, art_size = self._art(proof)
            new = unexplained(seen, again, news, self._strokes, art_moving | stroke_moving, art_size,
                              allow_icon_jitter=True, proof_frames=complete_proof, self_moving=self_moving,
                              motion_policy=self.motion_policy)
        if new and not starting and seen.spec.rotating:
            full = again if (again is not None and again.complete) else self.observer.read(fresh)
            full_target = request.target(full)
            if (full.page == seen.page and full.risk.level <= POLICIES[request.effect].risk
                    and full.risk.level <= seen.risk.level and set(full.risk.words) <= set(seen.risk.words)
                    and not self.observer.catalog.visual(fresh.frame)
                    and full_target is not None and full_target.same(proof.target)):
                return full, None
        return again, new

    def _current(self, proof: Proof, request: Request) -> Proof | Dispatch:
        clock, starting = self.observer.clock, request.effect is Effect.START_RACE
        for _ in range(self.REREADS):
            ocr_at, ocr_time = self._ocr_budget(proof)
            now = clock.monotonic()
            span = now - ocr_at
            if span - ocr_time > Tracker.GAP or span > Tracker.MAX_SPAN:
                self._journal("gap", page=proof.seen.page, effect=request.effect.value,
                              seconds=round(max(span - ocr_time, span), 1))
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "gap")
            if now - proof.at <= self.AGED:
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
            offered = not seen.spec.hazard and self.observer.catalog.visual(fresh.frame)
            if not (news or moved or offered):
                if clock.monotonic() - fresh.at <= self.STALE:
                    return replace(proof, at=fresh.at)
                continue
            again, new = self._reread_changed(proof, request, seen, fresh, news, moved=moved, offered=offered,
                                              starting=starting, self_moving=self_moving, stroke_moving=stroke_moving)
            if again is None or new:
                self._journal("changed", page=seen.page, effect=request.effect.value, cells=len(news),
                              some=sorted(news)[:6], new=new)
                self.tracker.reset()
                return Dispatch(Verdict.HOLD, "changed_while_reading")
            self.tracker.push(again)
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
        complete = [seen for seen in proof.read if seen.complete]
        if not complete:
            return None
        apart = lambda pair: (len(pair[1] - (lively_cells(pair[0]) | allowed)) if starting else 0, len(pair[1]))
        return min(((seen, self._changed(seen.obs.frame, frame)) for seen in complete), key=apart)

    def _detail_self_motion(self, proof: Proof, *, starting: bool = True) -> tuple[Cells, Cells]:
        return self.motion_policy.discover_self_motion(proof, starting=starting, changed_fn=self._changed)

    def _detail_motion(self, proof: Proof) -> Cells:
        return self._detail_self_motion(proof)[0]

    def _art(self, proof: Proof) -> tuple[Cells, int]:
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
        self.ledger.cancel_unsent(f"not_sent:{reason}")
        self._journal("not_sent", id=permit.entry.id, reason=reason)
        if reason == "stopped":
            raise Stopped
        raise (StartBlocked if reason in ("page_changed", "no_picture") else StartWithheld)(f"not_sent:{reason}")

    def _send(self, send: Callable[[], Any], ask: Callable[[], None]) -> Dispatch:
        last = _LastCheck(ask)
        try:
            last.ask()
            with last:
                try:
                    done = send()
                finally:
                    if last.refused:
                        raise last.refused
            if not done:
                self.observer.check()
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
                raise
            return Dispatch(Verdict.UNSURE, type(exc).__name__)
        finally:
            self.tracker.reset()


def _named(control: str, effect: Effect, permit: Permit | None) -> Request:
    return Request(control, effect, permit, lambda seen: seen.read.controls.get(control))


def _start_word(seen: Sighting, point: tuple[int, int], pages: frozenset[str], price: int | None) -> Control | None:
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
