"""One free fuel unit, only when a verified fast-forward dialog interrupts car selection.

The caller still owns selection, any return to the garage and all launch checks.
This adapter never opens a dialog or returns permission to start a race.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import TYPE_CHECKING, Literal

import cv2

from .. import daily_event_screen as screen
from ..mp_classic_screen import _fuel_box
from ..mp_detail_match import Nameplate
from ..viewport import action_layout, capture_overlay
from .car_picker import CarCandidate
from .evidence import Car, Risk, Sighting
from .gateway import Stopped, Verdict
from .purse import balance_of
from .recovery import Fault, FaultError, game_day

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


def _panel(host: Host, seen: Sighting):
    from ..fuel_fast_forward import FuelFastForward, read_fuel_fast_forward

    if (seen.page not in (None, "purchase", "detail") or seen.note.startswith(("conflict:", "reader_error:"))
            or seen.facts.get("reason") in ("huawei_sdk_ad", "season_pass_unlock_needs_verification")
            or re.search(r"票券|活动票|补票|通行证|异地登录|其他设备|充值|支付|确认购买|¥|￥", seen.obs.text)):
        return None
    frame = seen.obs.frame
    panel = read_fuel_fast_forward(frame, seen.obs.rows, lambda roi: host.read_line(frame, roi),
                                   images=screen.image_folder(host.root))
    if panel is None or not isinstance(panel, FuelFastForward):
        return None
    if panel.right == "free" and re.search(r"广告|观看|WATCHAD", seen.obs.text):
        raise FaultError(Fault.HOST, "免费补油与广告提示冲突，未操作")
    return panel


def _same(a, b):
    return all(type(p) is tuple and len(p) == 2 and all(type(n) is int for n in p) for p in (a, b)) and (
        max(abs(x-y) for x, y in zip(a, b)) <= 4)


def _target(first, second, layout, frame):
    """Only a stable, independently recognized right-hand free control or the safe close mark."""
    left = max(layout.active_left, layout.safe_inset_left)
    right = min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
    mid, height = (left+right)/2, layout.canvas_height
    if (second is None or first.right != second.right or not _same(first.close_point, second.close_point)
            or not mid < second.close_point[0] < right or not 0 < second.close_point[1] < height/2):
        raise FaultError(Fault.HOST, "燃油快进弹窗或关闭按钮已变化")
    if second.right == "free":
        point = second.right_point
        if (first.remaining != second.remaining or first.remaining is not None and (
                type(first.remaining) is not int or type(second.remaining) is not int or second.remaining <= 0)
                or not _same(first.right_point, point) or not mid < point[0] < second.close_point[0]
                or not height/2 < point[1] < height-second.close_point[1]):
            raise FaultError(Fault.HOST, "未确认右侧免费补充一格燃油")
    elif second.right in ("ad", "ad_disabled", "exhausted") and first.right_point is second.right_point is None:
        point = second.close_point
    else:
        raise FaultError(Fault.HOST, "燃油快进选项不明，未操作")
    overlay = capture_overlay(frame)
    if (overlay and overlay[0]-12 <= point[0] <= overlay[2]+12 and overlay[1]-12 <= point[1] <= overlay[3]+12):
        raise FaultError(Fault.HOST, "燃油快进按钮被遮挡，未操作")
    return point


@dataclass(frozen=True)
class _Visit:
    host: Host
    run: Run
    candidate: CarCandidate
    session: str
    wallet: tuple[int, int]
    layout: object
    began: float

    def check(self):
        host, run = self.host, self.run
        host.observer.check()
        if not host.input_guard.is_ready():
            raise FaultError(Fault.INPUT, "输入通道已断开，未继续补油")
        if (run.memo.preview is not False or getattr(run.memo.port, "preview", False) is not False
                or run.memo.port.host is not host or host.gateway.purse is not run.purse
                or run.purse.session != self.session or self.wallet is None or run.purse.known != self.wallet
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
        if balance_of(seen.facts) not in (None, self.wallet):
            raise FaultError(Fault.WALLET, "燃油快进过程中余额变化，已停止")

    def next(self, previous, delay):
        self.check()
        self.run.clock.sleep(delay)
        self.check()
        seen = self.host.gateway.look(force_ocr=True, force_full=True)
        self.fresh(seen, previous)
        return seen

    def confirm(self, previous, before: _Vehicle, *, free: bool):
        """Leave the gateway on a fresh detail, with both balances independently confirmed."""
        last = None
        for step in range(10):
            seen = self.next(previous, .60 if not step else .30)
            previous = seen.obs
            if (seen.page != "detail" or seen.raw.level is not Risk.CLEAR or seen.facts.get("blocked")
                    or type(seen.facts.get("touchdrive")) is not bool
                    or seen.spec is not None and (seen.spec.modal or seen.spec.hazard)):
                last = None
                continue
            car, wallet = Car.of(seen.facts), balance_of(seen.facts)
            if wallet is None or None in car or not car.figures:
                last = None
                continue
            if (type(car.tank) is not int or car.tank != before.tank or car.score != before.score
                    or type(car.fuel) is not int
                    or not before.fuel <= car.fuel <= before.fuel+1):
                raise FaultError(Fault.HOST, "燃油快进返回后车辆或油量不符，已停止")
            if ((free and car.fuel != before.fuel+1)
                    or not _matches_title(seen.obs.rows, self.layout, before.title, screen.catalog(self.host.root))):
                last = None
                continue
            if last == car and self.run.purse.read(seen.facts) == self.wallet:
                return
            last = car
        raise FaultError(Fault.HOST, "燃油快进后未能核实原车详情和余油，不重复操作")

    def handle(self, seen, panel):
        self.fresh(seen)
        before = _vehicle(self.host, self.candidate, seen, self.layout)
        live_start, wall_start = self.run.clock.monotonic(), time.monotonic()
        current = self.next(seen.obs, .28)
        observed = time.monotonic()
        second = _panel(self.host, current)
        point = _target(panel, second, self.layout, current.obs.frame)
        if _vehicle(self.host, self.candidate, current, self.layout) != before:
            raise FaultError(Fault.HOST, "燃油快进复核时车辆或油量变化")
        free = second.right == "free"
        if free:
            # Run lives for one selection and race. Mark before dispatch, even on a lost acknowledgement.
            if getattr(self.run, "_fuel_fast_forward_used", False):
                raise FaultError(Fault.HOST, "本次已尝试免费补油，不重复操作")
            self.run._fuel_fast_forward_used = True

        def validate():
            self.fresh(current, seen.obs)
            # The engine clock may exclude a pause while the host holds this input.
            now = time.monotonic()
            suspended = (now - wall_start) - (self.run.clock.monotonic() - live_start)
            if suspended > self.host.gateway.FRESH or now - observed > self.host.gateway.STALE:
                raise FaultError(Fault.HOST, "燃油快进画面已过期，未操作")

        try:
            # The same final gate runs again at the port, after any pause or channel wait.
            sent = self.host.gateway._send(lambda: self.host.tap(*point), validate)
        finally:
            self.run.purse.interrupt()
        if sent.verdict is not Verdict.SENT:
            raise FaultError(Fault.HOST, "燃油快进操作未确认，不重复操作")
        self.confirm(current.obs, before, free=free)
        self.check()
        result = "refueled" if free else "skip"
        self.run.log("fuel_fast_forward", result=result)
        return result


def handle_fuel_fast_forward(
    host: Host, run: Run, candidate: CarCandidate, seen: Sighting,
) -> Literal["refueled", "skip"] | None:
    """Return None on any unrelated page. A touched but unconfirmed dialog must halt the job."""
    if (run is None or run.memo.preview is not False or getattr(run.memo.port, "preview", False)
            or seen.page == "detail" and "快进" not in seen.obs.text and "燃油" not in seen.obs.text):
        return None
    try:
        panel = _panel(host, seen)
        if panel is None:
            return None
        visit = _Visit(host, run, candidate, run.purse.session, run.purse.known,
                       action_layout(seen.obs.frame), run.clock.monotonic())
        return visit.handle(seen, panel)
    except Stopped:
        raise
    except FaultError as exc:
        if exc.fault in (Fault.HOST, Fault.WALLET, Fault.INPUT):
            raise
        raise FaultError(Fault.HOST, "燃油快进中断，不重复操作") from exc
    except Exception as exc:
        raise FaultError(Fault.HOST, "燃油快进核验失败，不重复操作") from exc
