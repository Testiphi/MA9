"""Verify declared effects, modal risk, spending labels and launch permits before delivery."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from functools import partial
import math
import re
from typing import Any, Callable, Mapping

from ..screen_evidence import compact, only
from ..screen_risk import SPEND
from ..settlement_watch import SettlementWindow
from .evidence import Control, PageCatalog, Risk, Sighting, Tracker
from .ledger import PRESSED, LedgerError, Permit, StartBlocked, StartLedger, StartWithheld
from .menu_evidence import complete_hub_crops, navigation_risk, positive_spend_modal, resolve_menu
from .solo_finish import CheckedResult
from .observer import DimScreenPause, Observer as _Observer, Outdated, Stopped, _frame_differs
from .purse import Purse, balance_of
from .recovery import Fault, FaultError, storage_failed


def _stale(exc):
    return not isinstance(exc, (Stopped, Outdated, FaultError)) and "capture_stale" in str(exc)


class _OcrCatalog(PageCatalog):
    """Keep an auxiliary OCR failure across PageCatalog's reader_error conversion."""

    def __init__(self, catalog):
        self._expired = None
        callbacks = {}

        def guarded(reader):
            # Optional accounting readers can catch RuntimeError themselves. Remember
            # stale OCR at the callback, preserving shared reader identity for page_wallet.
            if isinstance(reader, partial):
                overrides = {}
                for key in ("read_line", "read_part"):
                    if (fn := reader.keywords.get(key)) is not None:
                        overrides[key] = callbacks.setdefault(id(fn), partial(self._checked, fn))
                reader = partial(reader, **overrides)
            return partial(self._checked, reader)

        pages = (replace(spec, read=guarded(spec.read)) for spec in catalog.pages.values())
        super().__init__(pages, visual=catalog.visual)

    def _checked(self, reader, *args, **kwargs):
        if self._expired is not None:
            raise self._expired
        try:
            return reader(*args, **kwargs)
        except Exception as exc:
            if _stale(exc):
                self._expired = exc
            raise

    def read(self, obs):
        seen = super().read(obs)
        if self._expired is not None:
            error, self._expired = self._expired, None
            raise error
        return resolve_menu(seen, self)


def _prepare_observer(observer):
    if type(observer.catalog) is PageCatalog:
        observer.catalog = _OcrCatalog(observer.catalog)
    observer.capture_epoch = 0


def _observe(observer, first):
    """Retry a whole capture and its readers when a bridge pause expires the frame."""
    for attempt in range(4):
        try:
            if not attempt:
                return first()
            return _Observer.read(observer, observer.glance(), force_full=True)
        except Exception as exc:
            if not _stale(exc):
                raise
            observer.invalidate_cache()
            observer.capture_epoch += 1
            observer.check()
            if attempt == 3:
                raise FaultError(Fault.TRANSIENT, "capture_stale") from exc
            observer.clock.sleep(.06)


class Observer(_Observer):
    """The host's pause-aware observation boundary."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        _prepare_observer(self)

    def look(self, *, force_ocr=False, force_full=False):
        read = super().read
        return _observe(self, lambda: read(self.glance(), force_full=force_full))

    def read(self, shot, *, force_full=False):
        return _observe(self, partial(super().read, shot, force_full=force_full))

    def identify(self, frame):
        return _observe(self, partial(super().identify, frame))

    def _run_roi_ocr(self, frame, rects):
        try:
            return super()._run_roi_ocr(frame, complete_hub_crops(frame, rects))
        except Exception as exc:
            self._roi_expired = _stale(exc)
            raise

    def identify_after_hud_gap(self, frame, *, fallback=None):
        # The base result probe falls back on any OCR exception. Never reuse an expired frame there.
        self._roi_expired = False
        identify = fallback or super().identify

        def fresh(image):
            if self._roi_expired:
                raise RuntimeError("capture_stale")
            return identify(image)

        return _observe(self, partial(super().identify_after_hud_gap, frame, fallback=fresh))


class Effect(str, Enum):
    OPEN = "open"            # Move to another free page.
    BACK = "back"            # Leave the current page.
    DISMISS = "dismiss"      # Close or decline an overlay.
    CONTINUE = "continue"    # Acknowledge something already earned.
    START_RACE = "start_race"


@dataclass(frozen=True)
class Policy:
    frames: int              # Agreeing consecutive sightings required.
    span: float              # Seconds those sightings must cover.
    risk: Risk               # Highest tolerated grade.
    labels: re.Pattern | None = None  # Positive list. None accepts any label without spending words.


_CLOSE = r"[X×✕+]|关闭|取消|稍后.*|暂不|下次再说|错失机会|不用了|重试|重新连接|继续比赛|返回游戏|恢复游戏"
POLICIES: Mapping[Effect, Policy] = {
    Effect.OPEN: Policy(1, 0.0, Risk.GLYPH),
    Effect.BACK: Policy(1, 0.0, Risk.NOUN, re.compile(r"返回|主页|<")),
    Effect.DISMISS: Policy(
        1, 0.0, Risk.NOUN,
        re.compile(rf"{_CLOSE}|放弃|确定|知道了|我知道了|继续游戏|继续游玩|再玩一会(?:儿)?|仍然挑战|OK"),
    ),
    Effect.CONTINUE: Policy(1, 0.0, Risk.GLYPH,
                            re.compile(r"继续|确定|确认|选择|领取|自动领取|下一步|点击继续|点击任意位置(?:继续|跳过)|点按任意位置继续|CONTINUE|NEXT|OK")),
    Effect.START_RACE: Policy(1, 0.0, Risk.CLEAR, re.compile(r"开始|开始比赛|PLAY|START")),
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
    checked_facts: Mapping[str, Any] | None = field(default=None, repr=False, compare=False)

    @property
    def dispatched(self) -> bool:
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


def _no_picture(exc: Exception) -> bool:
    return (isinstance(exc, (RuntimeError, OSError, ValueError)) and not storage_failed(exc)
            and not isinstance(exc, (Stopped, Outdated, LedgerError, StartBlocked, FaultError)))


class _LastCheck(SettlementWindow):
    """Asked by either host immediately before an input leaves for the device."""

    def __init__(self, ask: Callable[[], Any]):
        super().__init__(math.inf)
        self._ask, self.passed, self.refused = ask, False, None

    def check(self) -> None:
        pass

    def ask(self) -> None:
        try:
            self._ask()
        except Exception as exc:
            self.refused = exc
            raise

    def check_input(self, kind=None) -> None:
        if self.refused:
            raise self.refused
        if kind is not None and self.passed:
            raise RuntimeError("one permission sends one input")
        self.ask()
        self.passed = True


class Gateway:
    DANGER_FRAMES, FRESH, STALE, CONFIRM_TRIES, LOOKS = 3, .45, 2.0, 8, 12
    NAVIGATION_FRESH = 1.8  # Relative to OCR completion, never the capture start.
    SPENDING = frozenset({"spending_label", "hazard_page", "spending_dialog"})

    def __init__(self, observer: Observer, tap: Callable[[int, int], bool], ledger: StartLedger, *,
                 changed: Callable[[Any, Any], bool] | None = None,
                 journal: Callable[..., Any] = lambda event, **fields: None,
                 diagnostics: bool = False, **_legacy: Any):
        del _legacy  # Legacy keyword compatibility only.
        self.observer, self._tap, self.ledger = observer, tap, ledger
        if type(observer) is _Observer:
            _prepare_observer(observer)
        self._epoch = getattr(observer, "capture_epoch", None)
        self.tracker, self.purse = Tracker(), Purse()
        self._checked_result = None
        self._changed = _frame_differs if changed is None else changed
        self._journal = journal
        self._diagnostics = diagnostics
        self._last_geometry = self._last_page = self._pending = None

    def _observe_stages(self, seen):
        from ..viewport import action_layout
        obs = seen.obs
        layout = action_layout(obs.frame)
        if layout and layout != self._last_geometry:
            self._journal("stage_result", stage="capture", capture_ms=self.observer.capture_ms, confirmed=True)
            self._journal("stage_result", stage="viewport", confirmed=True, canvas_width=layout.canvas_width,
                          canvas_height=layout.canvas_height, content_left=layout.active_left,
                          content_right=layout.active_right, safe_left=layout.safe_inset_left,
                          safe_right=layout.safe_inset_right)
            self._last_geometry = layout
        if self._last_page != (seen.page, seen.note):
            cause = None if seen.page else ("ambiguous_page" if seen.note.startswith("conflict:") else "unknown_page")
            self._journal("stage_result", stage="page", confirmed=bool(seen.page), cause=cause, page=seen.page,
                          method="roi_ocr" if self.observer.last_roi_mode == "roi" else "full_ocr",
                          ocr_ms=round(self.observer.reading*1000), capture_ms=self.observer.capture_ms)
            self._last_page = seen.page, seen.note
        if self._pending and seen.page:
            old, effect, at = self._pending
            elapsed = max(0, round((obs.at-at)*1000))
            if old != seen.key or elapsed >= 3000:
                self._journal("stage_result", stage="transition", page=seen.page, effect=effect,
                              elapsed_ms=elapsed, confirmed=old != seen.key,
                              cause=None if old != seen.key else "no_change")
                self._pending = None

    def look(self, *, force_ocr: bool = False, force_full: bool = False) -> Sighting:
        try:
            look = partial(self.observer.look, force_ocr=force_ocr, force_full=force_full)
            sighting = _observe(self.observer, look) if type(self.observer) is _Observer else look()
        finally:
            if self._epoch != getattr(self.observer, "capture_epoch", None):
                self._epoch = self.observer.capture_epoch
                self.tracker.reset()
                self.purse.interrupt()
        self.tracker.push(sighting)
        self.purse.watch(sighting)
        if self._diagnostics:
            self._observe_stages(sighting)
            if force_ocr and sighting.facts.get("price") is not None:
                f = sighting.facts
                starts = [c for c in sighting.read.controls.values() if not c.navigates and _START_LABEL.fullmatch(c.label)]
                self._journal("stage_result", stage="control", page=sighting.page,
                              effect=Effect.START_RACE.value, confirmed=len(starts) == 1,
                              verified=type(f.get("price")) is int, playable=f.get("playable") is True,
                              td_on=f.get("touchdrive") is True, fuel_read=type(f.get("fuel")) is int,
                              elapsed_ms=round((self.observer.clock.monotonic()-sighting.obs.at)*1000))
        return sighting

    def foreign_input(self) -> None:
        self.observer.invalidate_cache()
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
            if (seen := self.look(force_ocr=True)).page in pages:
                self.purse.read(seen.facts)
            result = self._deliver(request, lambda target: send())
            if result.verdict is not Verdict.HOLD:
                break
            self.observer.clock.sleep(.2)
        return result

    def _dim_blocked(self, seen):
        return (getattr(self.observer, "dim_hold", False) is True
                or (seen is not None and isinstance(self.observer, _Observer)
                    and self.observer.expired(seen.obs) is True))

    def _review(self, request: Request) -> Dispatch:
        now, permit, effect = self.tracker.last, request.permit, request.effect
        policy = POLICIES[effect]
        hold = lambda reason: Dispatch(Verdict.HOLD, reason)
        veto = lambda reason: Dispatch(Verdict.VETO, reason)
        if self._dim_blocked(now):
            return hold("dim_screen")
        if now is None or now.page is None or now.spec is None:
            return hold("no_page")
        cap_end = now.obs.at if now.obs.done is None else now.obs.done
        if cap_end - now.obs.at > Tracker.GAP:
            return hold("gap")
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
        if starting and now.obs.once(positive_spend_modal):
            return hold("risk:purchase_panel")
        if not starting:
            risk = navigation_risk(now, target)
        if now.spec.hazard:
            if "unsafe_control" in risk.words:
                return hold("risk:unsafe_control")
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
        complete = [seen for seen in frames if seen.complete and (not starting or not seen.obs.ocr_reused)]
        has_real_ocr = any(not seen.obs.ocr_reused for seen in complete)
        if not has_real_ocr or len(complete) < policy.frames or now.obs.at - frames[-1].obs.at < policy.span:
            return hold("unstable")
        return Dispatch(Verdict.SENT)

    def _deliver(self, request: Request, send: Callable[[Control], Any]) -> Dispatch:
        proof = self._prove(request)
        if isinstance(proof, Dispatch):
            return proof
        queued_at = self.observer.clock.monotonic()
        self._journal("press", page=proof.seen.page, control=request.name, label=proof.target.label,
                      effect=request.effect.value)
        if request.permit is None:
            def ask() -> None:
                nonlocal proof, queued_at
                self.observer.check()
                try:
                    # A blocked transport can outlive the view. OCR time is not queue time.
                    stalled = self.observer.clock.monotonic() - queued_at > self.FRESH
                    fresh = self._current(proof, request, stalled=stalled)
                    queued_at = self.observer.clock.monotonic()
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
            proof = self._confirm(request, proof, stalled=self.observer.clock.monotonic() - queued_at > .30)

            def ask() -> None:
                nonlocal proof
                proof = self._confirm(request, proof, proof.target)
        sent = self._send(lambda: send(proof.target), ask)
        if sent.verdict is Verdict.SENT and request.permit:
            self.ledger.advance(PRESSED)
        if self._diagnostics:
            self._journal("stage_result", stage="input", page=proof.seen.page, effect=request.effect.value,
                          verdict=sent.verdict.value, confirmed=sent.verdict is Verdict.SENT)
            if sent.dispatched:
                self._pending = proof.seen.key, request.effect.value, self.observer.clock.monotonic()
        self._journal("dispatch", page=proof.seen.page, control=request.name, verdict=sent.verdict.value,
                      seq=proof.seen.obs.seq, capture_age=round(self.observer.clock.monotonic() - proof.seen.obs.at, 2))
        if sent.dispatched:
            facts = proof.seen.facts
            if sent.verdict is Verdict.SENT:
                self._checked_result, facts = CheckedResult.delivered(
                    self._checked_result, getattr(self.ledger, "current", None), proof.seen, proof.target)
            return Dispatch(sent.verdict, sent.reason, facts)
        return sent

    def _prove(self, request: Request) -> Proof | Dispatch:
        proof = self._proof(request)
        if isinstance(proof, Dispatch):
            return proof
        proof = self._current(proof, request)
        if isinstance(proof, Proof) and self._moving(request, proof):
            self.observer.check()
            self.observer.clock.sleep(.15)
            return self._current(proof, request, wait_freezes=True)
        return proof

    def _moving(self, request, proof, *, confirming=False):
        return (request.effect in (Effect.DISMISS, Effect.OPEN) and isinstance(self.observer, _Observer)
                and self.observer.moving(proof.seen.obs.seq, confirming=confirming) is True)

    def _proof(self, request: Request) -> Proof | Dispatch:
        verdict = self._review(request)
        if not verdict.dispatched:
            return verdict
        seen = self.tracker.last
        if seen.read.provisional:
            return Dispatch(Verdict.HOLD, "provisional")
        frames = self.tracker.agreeing(request.target, strict=request.permit is not None, idle=request.idle)
        at = seen.obs.ocr_done
        if at is None:
            at = seen.obs.done if seen.obs.done is not None else seen.obs.at
        return Proof(seen, request.target(seen), tuple(frames), at)

    @staticmethod
    def _ocr_budget(proof: Proof) -> tuple[float, float]:
        complete = next((seen for seen in proof.read if seen.complete and not seen.obs.ocr_reused), None)
        if complete is None:
            complete = next((seen for seen in proof.read if seen.complete), None)
        obs = complete.obs if complete is not None else proof.seen.obs
        cap_done = obs.at if obs.done is None else obs.done
        ocr_time = max(0.0, (obs.ocr_done or cap_done) - cap_done)
        return obs.at, ocr_time

    def _current(self, proof: Proof, request: Request, *, stalled=False, wait_freezes=False) -> Proof | Dispatch:
        """0-blocking semantic freshness check: accept fresh proof directly or run 1 semantic re-read."""
        if self._dim_blocked(proof.seen):
            return Dispatch(Verdict.HOLD, "dim_screen")
        clock = self.observer.clock
        now = clock.monotonic()
        obs = proof.seen.obs
        cap_end = obs.at if obs.done is None else obs.done
        ocr_at, ocr_time = self._ocr_budget(proof)
        span = now - ocr_at
        if cap_end - obs.at > Tracker.GAP or span - ocr_time > Tracker.GAP or span > Tracker.MAX_SPAN:
            self._journal("gap", page=proof.seen.page, effect=request.effect.value,
                          seconds=round(max(cap_end - obs.at, span - ocr_time, span), 1))
            self.tracker.reset()
            return Dispatch(Verdict.HOLD, "gap")
        freshness = self.FRESH if request.permit is not None else self.NAVIGATION_FRESH
        # An actual purchase-sensitive launch needs a newer full observation than navigation.
        if request.permit is not None and (obs.rows or proof.seen.facts):
            freshness = min(freshness, .30)
        if not (stalled or wait_freezes) and now - proof.at <= freshness and cap_end - obs.at <= self.STALE:
            return proof
        for _ in range(1 if wait_freezes else 2):
            self.look(force_ocr=True, force_full=wait_freezes or request.permit is not None)
            fresh = self._proof(request)
            if isinstance(fresh, Dispatch):
                return fresh
            if fresh.seen.page != proof.seen.page or not fresh.target.same(proof.target):
                return Dispatch(Verdict.HOLD, "page_changed")
            if wait_freezes and fresh.seen.key != proof.seen.key:
                return Dispatch(Verdict.HOLD, "page_changed")
            if (wait_freezes or stalled) and self._moving(request, fresh, confirming=wait_freezes):
                return Dispatch(Verdict.HOLD, "keeps_changing")
            f_obs = fresh.seen.obs
            f_cap = (f_obs.done - f_obs.at) if f_obs.done is not None else 0.0
            if f_cap <= self.STALE:
                return fresh
        return Dispatch(Verdict.HOLD, "stale_capture")

    def _confirm(self, request: Request, proof: Proof, target: Control | None = None, *, stalled=False) -> Proof:
        permit = request.permit
        reason = "page_changed"
        try:
            for attempt in range(self.CONFIRM_TRIES):
                try:
                    self.observer.check()
                    if veto := self.ledger.veto() or permit.expired():
                        reason = veto
                        break
                    if attempt:
                        self.observer.clock.sleep(.2)
                        self.observer.check()
                        if veto := self.ledger.veto() or permit.expired():
                            reason = veto
                            break
                        self.look(force_ocr=True)
                        proof = self._proof(request)
                    elif isinstance(proof, Proof):
                        proof = self._current(proof, request, stalled=stalled)
                    self.observer.check()
                    if veto := self.ledger.veto() or permit.expired():
                        reason = veto
                        break
                    if isinstance(proof, Proof) and (target is None or proof.target.same(target)):
                        return proof
                    if isinstance(proof, Dispatch) and proof.verdict is Verdict.VETO:
                        reason = "page_changed"
                        break
                    reason = "page_changed"
                except Exception as exc:
                    if not _no_picture(exc):
                        raise
                    self._journal("no_picture", error=type(exc).__name__, stage="start_recheck")
                    reason, proof = "no_picture", Dispatch(Verdict.HOLD, "no_picture")
        except DimScreenPause:
            self.ledger.cancel_unsent("not_sent:dim_screen")
            raise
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
            return Dispatch(Verdict.HOLD, "page_changed")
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
            self.observer.invalidate_cache()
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
