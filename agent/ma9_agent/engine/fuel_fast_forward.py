"""Close a verified fuel dialog or use a separately authorized, pure-free refill.

The caller still owns selection, any return to the garage and all launch checks.
This adapter never opens a dialog or returns permission to start a race.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
import time
from typing import TYPE_CHECKING, Literal

import cv2

from .. import daily_event_screen as screen
from ..currency_guard import has_blue_token_pixels
from ..mp_classic_screen import _fuel_box
from ..mp_detail_match import Nameplate
from ..viewport import action_layout, capture_overlay
from .car_picker import CarCandidate
from .evidence import Car, Risk, Sighting
from .gateway import Effect, Stopped, Verdict
from .recovery import Fault, FaultError, game_day

from .pass_free_refill import MAX_FREE_FUEL_PER_CAR, enabled, inspect_wallet, pure_button, task_policy, verify_balance

if TYPE_CHECKING:
    from .chart import Run
    from .host import Host


@dataclass(frozen=True)
class _Vehicle:
    title: str
    score: int
    fuel: int
    tank: int


def _matches_title(rows, layout, title, catalog) -> bool:
    """An exact plate, or a unique scrolling model fragment under the exact make."""
    make, model = (screen.region(rows, area, .83) for area in screen.title_rows(rows, layout))
    if len(make) != 1 or len(model) != 1:
        return False
    brand, part = screen.vehicle_key(make[0][2]), screen.vehicle_key(model[0][2])
    if not brand or not part:
        return False
    if exact := screen.identify(make[0][2] + model[0][2], catalog):
        return exact == title
    if len(part) < 10 or not any(screen.vehicle_key(title[:i]) == brand
                                 for i, ch in enumerate(title) if ch == " "):
        return False
    # Only the glyph touching the scrolling strip's left boundary may be clipped.
    # Interior letters and the full make must identify a unique edition at this rating.
    if model[0][1] <= layout.x_to_canvas(175, "left") and len(part) > 10:
        part = part[1:]
    return [v["title"] for v in catalog if screen.vehicle_key(v["title"]).startswith(brand)
            and part in screen.vehicle_key(v["title"])[len(brand):]] == [title]


def _meter(rows, area):
    fractions = [word for word in screen.region(rows, area, 0) if "/" in word[2] or "／" in word[2]]
    if not fractions:
        return None
    if (len(fractions) != 1 or fractions[0] not in screen.region(rows, area, .85)
            or not re.fullmatch(r"[0-9]{1,2}[/／][0-9]{1,2}", fractions[0][2])):
        raise FaultError(Fault.HOST, "燃油快进页油量有歧义，未继续")
    return tuple(map(int, fractions[0][2].replace("／", "/").split("/")))


def _vehicle(host: Host, candidate: CarCandidate, seen: Sighting, layout) -> _Vehicle:
    obs = seen.obs
    plate = Nameplate.read(obs.rows, frame=obs.frame)
    if (plate.conflict or not plate.rating or not candidate.title
            or candidate.playable is not True or candidate.uncertain is not False
            or not _matches_title(obs.rows, layout, candidate.title, screen.catalog(host.root))):
        raise FaultError(Fault.HOST, "燃油快进页未确认所选车辆，未继续")
    x, y, w, h = _fuel_box(layout)
    pair = _meter(obs.rows, (x, y, x+w, y+h))
    if pair is None:
        # The game dims the underlying detail. Re-read only its original fuel ROI, never a ticket counter.
        crop = cv2.convertScaleAbs(obs.frame[y:y+h, x:x+w], alpha=8.)
        pair = _meter(host.read_part(crop, (0, 0, w, h)), (0, 0, w, h))
    if pair is None or not 0 <= pair[0] < pair[1] <= 12:
        raise FaultError(Fault.HOST, "燃油快进页余油未确认，未继续")
    if candidate.reason == "template_ready":
        # These cards prove a green badge only. Their score is the catalog maximum.
        if pair[0] == 0 or (candidate.max_score is not None and plate.rating > candidate.max_score):
            raise FaultError(Fault.HOST, "燃油快进页与车库信息不符")
    elif (candidate.score is not None and candidate.score != plate.rating
          or type(candidate.capacity) is not int or candidate.capacity != pair[1]
          or type(candidate.fuel) is not int or candidate.fuel != pair[0]):
        raise FaultError(Fault.HOST, "燃油快进页与选车时的车辆信息不符")
    return _Vehicle(candidate.title, plate.rating, *pair)


def _vehicle_or_none(host: Host, candidate: CarCandidate, seen: Sighting, layout) -> _Vehicle | None:
    """Dimmed vehicle evidence can only disqualify the refill, never the close."""
    try:
        return _vehicle(host, candidate, seen, layout)
    except Stopped:
        raise
    except FaultError as exc:
        if exc.fault is not Fault.HOST:
            raise
    except (ValueError, TypeError, IndexError, RuntimeError, cv2.error):
        pass
    return None


def _panel(host: Host, seen: Sighting, *, allow_pass_free_refill=False):
    from ..fuel_fast_forward import FuelFastForward, read_fuel_fast_forward

    pages = (None, "notice", "detail") if allow_pass_free_refill is True else (None, "purchase", "detail")
    if (seen.page not in pages or seen.note.startswith(("conflict:", "reader_error:"))
            or seen.facts.get("reason") in ("huawei_sdk_ad", "season_pass_unlock_needs_verification")
            or re.search(r"票券|活动票|补票|通行证|异地登录|其他设备|充值|支付|确认购买|[¥￥$€元]", seen.obs.text)):
        return None
    frame = seen.obs.frame
    panel = read_fuel_fast_forward(frame, seen.obs.rows, lambda roi: host.read_line(frame, roi),
                                   images=screen.image_folder(host.root),
                                   **({"allow_pass_free_refill": True} if allow_pass_free_refill is True else {}))
    if panel is None or not isinstance(panel, FuelFastForward):
        return None
    if panel.right == "free" and re.search(r"广告|视频|观看|WATCHAD", seen.obs.text):
        return replace(panel, right="unknown", right_point=None)
    return panel


def _same(a, b):
    return all(type(p) is tuple and len(p) == 2 and all(type(n) is int for n in p) for p in (a, b)) and (
        max(abs(x-y) for x, y in zip(a, b)) <= 4)


def _right_button_clean(frame, obs, point) -> bool:
    """Defense-in-depth: right button must be pure '免费' with zero ad/video/digit/blue cues."""
    h, w = frame.shape[:2]
    x, y = point
    l, t = max(0, x - 145), max(0, y - 36)
    r, b = min(w, x + 145), min(h, y + 36)
    if r <= l or b <= t:
        return False
    if has_blue_token_pixels(frame, (l, t, r - l, b - t), min_hits=1)[0]:
        return False
    words = [wd for wd in obs.evidence.words if l <= wd.x <= r and t <= wd.y <= b]
    if not words or any(wd.text != "免费" for wd in words):
        return False
    return True


def _target(first, second, layout, frame, *, allow_free_refill: bool = False,
            can_refill_car: bool = False, obs=None) -> tuple[tuple[int, int], bool]:
    """Default OFF (close only). Only explicitly authorized pure-free right slot may tap refill."""
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
    mid, height = (left+right)/2, layout.canvas_height
    if (second is None or not _same(first.close_point, second.close_point)
            or not mid < second.close_point[0] < right or not 0 < second.close_point[1] < height/2):
        raise FaultError(Fault.HOST, "燃油快进弹窗或关闭按钮已变化")
    overlay = capture_overlay(frame)

    def covered(x, y):
        return overlay and overlay[0]-12 <= x <= overlay[2]+12 and overlay[1]-12 <= y <= overlay[3]+12

    if covered(*second.close_point):
        raise FaultError(Fault.HOST, "关闭按钮被遮挡，未操作")
    point = second.right_point
    if (allow_free_refill is True and can_refill_car is True and first.right == second.right == "free"
            and first.remaining == second.remaining
            and (second.remaining is None or type(first.remaining) is type(second.remaining) is int
                 and second.remaining > 0)
            and _same(first.right_point, point) and mid < point[0] < second.close_point[0]
            and height/2 < point[1] < height-second.close_point[1] and not covered(*point)
            and obs is not None and not re.search(r"广告|视频|观看|WATCHAD", obs.text)
            and _right_button_clean(frame, obs, point)):
        return point, True
    return second.close_point, False


def _clean_detail(seen):
    return (seen is not None and seen.page == "detail" and seen.raw.level is Risk.CLEAR and not seen.facts.get("blocked")
            and not (seen.spec is not None and (seen.spec.modal or seen.spec.hazard)))


@dataclass(frozen=True)
class _Visit:
    host: Host
    run: Run
    candidate: CarCandidate
    session: str
    layout: object
    began: float
    initial_panel: object
    allow_free_refill: bool = False
    refill_counts: dict[str, int] | None = None
    exhausted_cars: set[str] | None = None

    pass_policy: object = None
    balance: tuple | None = None
    from_options: bool = False

    def wallet(self, seen):
        return inspect_wallet(self.run.purse, self.balance, seen.obs.frame, seen.obs.rows, seen.facts)

    def check(self):
        host, run = self.host, self.run
        host.observer.check()
        if self.from_options and not enabled(run.memo.port):
            raise FaultError(Fault.WALLET, "pass_refill_revoked")
        if not host.input_guard.is_ready():
            raise FaultError(Fault.INPUT, "输入通道已断开，未继续补油")
        if (run.memo.preview is not False or getattr(run.memo.port, "preview", False) is not False
                or run.memo.port.host is not host or host.gateway.purse is not run.purse
                or run.purse.session != self.session
                or host.ledger.current is not None or host.ledger.veto() or run.permit is not None
                or run.launched or run.race is not None or run.day != game_day(run.clock.wall())
                or run.clock.monotonic()-self.began >= 30):
            raise FaultError(Fault.HOST, "燃油快进的车辆选择状态已变化，已停止")

    def fresh(self, seen, previous=None):
        self.check()
        obs = seen.obs
        if (self.layout is None or action_layout(obs.frame) != self.layout or obs.seq != self.host.observer.seq
                or not seen.complete or obs.ocr_reused or obs.reused_from is not None or seen.read.provisional
                or previous and (obs.seq <= previous.seq or obs.apart(previous))
                or obs.ocr_done is not None and self.run.clock.monotonic()-obs.ocr_done > 3.
                or not 0 <= self.run.clock.monotonic()-obs.at <= 8):
            raise FaultError(Fault.HOST, "燃油快进画面过期或尺寸变化，未继续")

    def next(self, previous, delay):
        self.check()
        self.run.clock.sleep(delay)
        self.check()
        seen = self.host.gateway.look(force_ocr=True, force_full=True)
        self.fresh(seen, previous)
        if self.pass_policy:
            wallet = self.wallet(seen)
            if self.pass_policy.pending and _clean_detail(seen):
                verify_balance(self.run.purse, self.balance, wallet)
        return seen

    def confirm(self, previous, before: _Vehicle | None):
        """Closing authorizes no launch. Only verify two clean returns to detail."""
        clean = False
        for step in range(10):
            seen = self.next(previous, .60 if not step else .30)
            previous = seen.obs
            if _clean_detail(seen):
                if clean:
                    return
                clean = True
            else:
                clean = False
        raise FaultError(Fault.HOST, "燃油快进关闭后未能确认已返回车辆详情")

    def _close_after_no_change(self, previous, panel_now, before: _Vehicle) -> None:
        """Close a still-open fuel dialog once after a free tap yielded no fuel change."""
        x, y = panel_now.close_point
        overlay = capture_overlay(previous.frame)
        if overlay and overlay[0]-12 <= x <= overlay[2]+12 and overlay[1]-12 <= y <= overlay[3]+12:
            raise FaultError(Fault.HOST, "关闭按钮被遮挡，未操作")
        try:
            sent = self.host.gateway._send(lambda: self.host.tap(x, y), lambda: self.check())
        finally:
            self.run.purse.interrupt()
        if sent.verdict is not Verdict.SENT:
            self.run._fuel_close_uncertain = True
            raise FaultError(Fault.HOST, "燃油快进关闭未确认，不重复操作")
        self.confirm(previous, before)

    def _confirm_refill(self, previous, before: _Vehicle, count: int) -> Literal["refueled", "skip"]:
        """Only two matching fuel +1 readings prove success. Never retry an ambiguous fill."""
        last_fuel = None
        still_open = 0
        result = "unverified_skip"
        for step in range(10):
            seen = self.next(previous, .60 if not step else .30)
            previous = seen.obs
            if _clean_detail(seen):
                still_open = 0
                car = Car.of(seen.facts)
                if (car.tank != before.tank or car.score != before.score or type(car.fuel) is not int
                        or car.fuel not in (before.fuel, before.fuel + 1)
                        or not _matches_title(seen.obs.rows, self.layout, before.title, screen.catalog(self.host.root))):
                    last_fuel = None
                    continue
                if last_fuel == car.fuel:
                    if car.fuel == before.fuel + 1:
                        if self.pass_policy:
                            self.pass_policy.finish(self.run.purse, self.balance, self.wallet(seen))
                        self.run.log("fuel_fast_forward", result="refueled", car_count=count)
                        return "refueled"
                    result = "no_change_skip"
                    break
                last_fuel = car.fuel
                continue
            last_fuel = None
            if self.pass_policy:
                continue  # No automatic second input on a missing pass receipt.
            panel_now = _panel(self.host, seen)
            still_open = still_open + 1 if panel_now is not None else 0
            if panel_now is not None and (still_open >= 2 or step == 9):
                # The X must still match the dialog seen before the free tap.
                _target(self.initial_panel, panel_now, self.layout, seen.obs.frame)
                try:
                    self._close_after_no_change(seen.obs, panel_now, before)
                except FaultError as exc:
                    if step != 9 or exc.fault is not Fault.HOST:
                        raise
                    self.check()
                    if not _clean_detail(self.host.gateway.tracker.last):
                        raise
                if still_open >= 2:
                    result = "no_change_closed_skip"
                break
        if self.exhausted_cars is not None:
            self.exhausted_cars.add(before.title)
        self.run.log("fuel_fast_forward", result=result, car_count=count)
        return "skip"

    def handle(self, seen, panel):
        self.fresh(seen)
        policy = self.pass_policy
        if policy:
            if getattr(self.host.observer, "last_roi_mode", "full") != "full":
                return None
            verify_balance(self.run.purse, self.balance, self.wallet(seen))
        before = _vehicle_or_none(self.host, self.candidate, seen, self.layout)
        live_start, wall_start = self.run.clock.monotonic(), time.monotonic()
        current = self.next(seen.obs, .28)
        observed = time.monotonic()
        second = _panel(self.host, current, allow_pass_free_refill=bool(policy))
        if policy and (second is None or current.obs.frame is seen.obs.frame):
            return None
        after_vehicle = (_vehicle_or_none(self.host, self.candidate, current, self.layout)
                         if before is not None else None)
        vehicle_confirmed = before is not None and after_vehicle == before
        used = 0 if self.refill_counts is None else self.refill_counts.get(self.candidate.title, 0)
        exhausted = self.exhausted_cars is not None and self.candidate.title in self.exhausted_cars
        can_refill = (self.allow_free_refill is True and vehicle_confirmed and not exhausted
                      and used < MAX_FREE_FUEL_PER_CAR and panel.right == "free"
                      and second is not None and _same(panel.right_point, second.right_point)
                      and _right_button_clean(seen.obs.frame, seen.obs, panel.right_point))
        point, is_refill = _target(
            panel, second, self.layout, current.obs.frame,
            allow_free_refill=self.allow_free_refill, can_refill_car=can_refill, obs=current.obs,
        )
        if policy:
            if (not is_refill or not policy.available(before.title)
                    or not all(pure_button(s.obs.frame, s.obs.rows, p.right_point,
                                           allow_pass_free_refill=True, seen=s)
                               for s, p in ((seen, panel), (current, second)))):
                return None
            verify_balance(self.run.purse, self.balance, self.wallet(current))
        if getattr(self.run, "_fuel_close_uncertain", False):
            raise FaultError(Fault.HOST, "上次关闭未确认，不重复操作")

        def validate():
            self.fresh(current, seen.obs)
            if policy:
                verify_balance(self.run.purse, self.balance, self.wallet(current))
                if not pure_button(current.obs.frame, current.obs.rows, point, allow_pass_free_refill=True, seen=current):
                    raise FaultError(Fault.WALLET, "pass_offer_changed")
            # The engine clock may exclude a pause while the host holds this input.
            now = time.monotonic()
            suspended = (now - wall_start) - (self.run.clock.monotonic() - live_start)
            if suspended > self.host.gateway.FRESH or now - observed > self.host.gateway.STALE:
                raise FaultError(Fault.HOST, "燃油快进画面已过期，未操作")

        if policy:
            policy.reserve(self.run.purse, self.balance, car=before.title)
        try:
            # The same final gate runs again at the port, after any pause or channel wait.
            sent = self.host.gateway._send(lambda: self.host.tap(*point), validate)
        finally:
            self.run.purse.interrupt()
        if sent.verdict is not Verdict.SENT:
            self.run._fuel_close_uncertain = True
            raise FaultError(Fault.HOST, "燃油快进操作未确认，不重复操作")
        if is_refill:
            next_count = used + 1
            if self.refill_counts is not None:
                self.refill_counts[before.title] = next_count
            result = self._confirm_refill(current.obs, before, next_count)
            if policy and result != "refueled":
                raise FaultError(Fault.WALLET, "pass_fuel_unconfirmed")
            self.check()
            return result
        self.confirm(current.obs, before)
        self.check()
        self.run.log("fuel_fast_forward", result="skip")
        return "skip"


def handle_fuel_fast_forward(
    host: Host, run: Run, candidate: CarCandidate, seen: Sighting, *,
    allow_free_refill: bool = False,
    allow_pass_free_refill: bool = False,
    refill_counts: dict[str, int] | None = None,
    exhausted_cars: set[str] | None = None,
) -> Literal["refueled", "skip"] | None:
    """Return None on any unrelated page. Free refill is default OFF unless explicitly authorized."""
    if (run is None or run.memo.preview is not False or getattr(run.memo.port, "preview", False)
            or seen.page == "detail" and "快进" not in seen.obs.text and "燃油" not in seen.obs.text):
        return None
    try:
        use_pass = allow_pass_free_refill is True or enabled(run.memo.port)
        policy = task_policy(run.memo.port, allow_pass_free_refill=use_pass) if use_pass else None
        panel = _panel(host, seen, allow_pass_free_refill=use_pass)
        if use_pass and panel is None:
            return None
        if panel is None:
            text = seen.obs.text
            if (allow_free_refill is False and seen.page == "purchase" and "X" in seen.read.controls
                    and "快进" in text and "燃油" in text
                    and not re.search(r"票券|补票|活动票|通行证|其他设备|异地登录|确认购买|充值|支付|付款|[¥￥$€£元円]", text)):
                host.gateway.press("X", Effect.DISMISS)
                return "skip"
            return None
        visit = _Visit(host, run, candidate, run.purse.session,
                       action_layout(seen.obs.frame), run.clock.monotonic(), panel,
                       allow_free_refill=use_pass or allow_free_refill is True,
                       pass_policy=policy, balance=run.purse.known if use_pass else None,
                       from_options=use_pass and allow_pass_free_refill is not True,
                       refill_counts=refill_counts, exhausted_cars=exhausted_cars)
        return visit.handle(seen, panel)
    except Stopped:
        raise
    except FaultError as exc:
        if exc.fault in (Fault.HOST, Fault.WALLET, Fault.INPUT):
            raise
        raise FaultError(Fault.HOST, "燃油快进中断，不重复操作") from exc
    except Exception as exc:
        raise FaultError(Fault.HOST, "燃油快进核验失败，不重复操作") from exc
