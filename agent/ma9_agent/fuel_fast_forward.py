"""Read a vehicle's fuel fast-forward dialog, never a ticket or payment dialog.

The left token offer is counterevidence, never an input target. The caller
still has to verify the foreground game, selected vehicle and a fresh frame.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal, Mapping

from .event_ticket_panel_visual import _mark
from .screen_evidence import Evidence, compact, confidence, only
from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, SPEND, spend_text, store_grid
from .viewport import action_layout, capture_overlay

Point = tuple[int, int]


@dataclass(frozen=True)
class FuelFastForward:
    close_point: Point
    right: Literal["free", "ad", "ad_disabled", "exhausted", "unknown"]
    right_point: Point | None = None
    remaining: int | None = None


_TITLE = "快进!"
_FUEL = "你的车正在补充燃油。"
_DETAIL = "如果要立刻使用车辆,可以跳过等待时间!"
_SINGLE = "购买1燃油"
_TIMER = re.compile(r"(?:[0-9]{1,2}小时[0-5]?[0-9]分|(?:[0-5]?[0-9]分)?[0-5]?[0-9]秒)")
_SKIP = re.compile(r"跳过[AÁ▲△]?[1-9][0-9]{0,3}")
_QUOTA = re.compile(r"剩余(?:次数)?:?([0-9]{1,3})(?:/([1-9][0-9]{0,2}))?次?\??")
_BLOCK = re.compile(
    r"票券|门票|补票|通行证|订阅|付费|解锁|续费|付款|扣款|奖励领取|授权|账号|登录|同意|允许|重试|"
    r"蓝币|点券|金币|抵扣|现金|人民币|[￥¥$£€]|PURCHASE|BUY|FUEL|SHOP|STORE|VOUCHER|TOKEN|SALE|USD"
)


@dataclass(frozen=True)
class _Panel:
    cx: int
    cy: int
    scale: float
    close: Point

    def bounds(self, l, t, r, b):
        return tuple(round(origin + offset*self.scale) for origin, offset in
                     ((self.cx, l), (self.cy, t), (self.cx, r), (self.cy, b)))

    def crop(self, frame, *bounds):
        l, t, r, b = self.bounds(*bounds)
        return frame[t:b, l:r]

    def roi(self, point, w, h):
        width, height = round(w*self.scale), round(h*self.scale)
        return point[0]-width//2, point[1]-height//2, width, height


def _header(frame, evidence, images):
    """Locate one white cross, then register the fuel panel's own geometry."""
    from .currency_guard import is_forbidden_purchase_visual
    from .popup_vision import is_modal_top_bar_dimmed, white_crosses

    title = only(w for w in evidence.words if w.text == _TITLE)
    layout = action_layout(frame)
    if (not title or title.score < .85 or not layout or not is_modal_top_bar_dimmed(frame)
            or is_forbidden_purchase_visual(frame)):
        return None
    h, width = frame.shape[:2]
    start = max(0, round(title.y-85))
    end = min(h, round(h/2 + 285))
    cross = only(white_crosses(frame[start:end, layout.active_left:layout.active_right]))
    if not cross:
        return None
    l, t, w, height = cross
    x, y = layout.active_left+l+w//2, start+t+height//2
    apparent = (x-title.x)/412
    if not .84 <= apparent <= 1.38 or abs(y-title.y) > 10*apparent:
        return None
    mids = ((layout.active_left+layout.active_right)/2,
            (max(layout.active_left, layout.safe_inset_left)
             + min(layout.active_right, width-layout.safe_inset_right))/2)
    mid = min(mids, key=lambda value: abs(x-400*apparent-value))
    sx, sy = (x-mid)/400, (h/2-y)/174
    s = (sx+sy)/2
    if (abs(sx-sy) > .065 or abs(s-apparent) > .035 or not .85 <= s <= 1.38
            or not 23*s <= min(w, height) <= max(w, height) <= 32*s):
        return None
    scales = (s*.74, s*.76, s*.78, s*.80, s*.72) if layout.is_ultrawide else (s*.76, s*.78, s*.74)
    icon = _mark(frame, images, "refill_close", (x-50, y-50, x+50, y+50),
                 scales, .95 if layout.is_ultrawide else .98)
    if not icon or max(abs(icon.center[0]-x), abs(icon.center[1]-y)) > 4*s:
        return None
    p = _Panel(round(mid), h//2, s, icon.center)
    left, top, right, bottom = p.bounds(-435, -205, 435, 205)
    if left < layout.active_left or top < 0 or right > layout.active_right or bottom > h:
        return None
    cover = capture_overlay(frame)
    if cover and cover[0] < right and cover[2] > left and cover[1] < bottom and cover[3] > top:
        return None
    marks = [w for w in evidence.words if w.text.upper() in {"X", "×", "✕"}]
    if len(marks) > 1 or any(max(abs(w.x-x), abs(w.y-y)) > 10*s for w in marks):
        return None
    return p


def _shell(frame, p):
    """Verify the frame, two body bands, title ink and red countdown."""
    import cv2

    top = p.crop(frame, -410, -211, 346, -194)
    if ((top.min(axis=2) >= 170).mean(axis=1)).max() < .91:
        return False
    for rect in ((-300, -196, 270, -150), (-310, -129, 311, -45), (-252, -36, 260, 22)):
        patch = p.crop(frame, *rect)
        b, g, r = cv2.split(patch)
        if ((b > g) & (g > r) & (b > 29) & (r < 85)).mean() < .75:
            return False
    for rect in ((-59, -196, 39, -150), (-112, -121, 97, -94),
                 (-200, -90, 183, -59), (137, 58, 254, 88)):
        ink = p.crop(frame, *rect).min(axis=2) >= 148
        if not .025 <= ink.mean() <= .36:
            return False
    clock = p.crop(frame, -150, -29, 127, 15)
    red = cv2.inRange(clock, (20, 0, 175), (154, 88, 255))
    return .045 <= cv2.countNonZero(red)/red.size <= .31


def _controls(frame, p, images):
    """Measure two disjoint plates and verify the token emblem on the left."""
    import cv2

    s = p.scale
    area = (-426, 80, 426, 181)
    l, t, _, _ = p.bounds(*area)
    section = p.crop(frame, *area)

    def rectangles(mask):
        return [(l+x, t+y, w, h) for x, y, w, h, n in cv2.connectedComponentsWithStats(mask)[2][1:].tolist()
                if w >= 80*s and h >= 20*s and n > .60*w*h]

    lime = rectangles(cv2.inRange(section, (0, 190, 128), (108, 255, 255)))
    white = rectangles(cv2.inRange(section, (182, 182, 182), (255, 255, 255)))
    if len(lime) != 1 or len(white) > 1:
        return None
    x, y, w, h = lime[0]
    left = x+w//2, y+h//2
    if (abs(w-346*s) > 10*s or abs(h-74*s) > 6*s
            or abs(left[0]-p.cx+154*s) > 10*s or abs(left[1]-p.cy-131*s) > 8*s):
        return None
    bounds = left[0]-round(60*s), left[1]-36, left[0]+round(60*s), left[1]+36
    token = _mark(frame, images, "refill_blue", bounds, (s*.73, s*.72, s*.74), .98)
    if not token or abs(token.center[0]-left[0]) > 19*s or abs(token.center[1]-left[1]) > 5*s:
        return None
    # A second sticker on the paid tile, or an overlay bridging the gap,
    # invalidates the whole pair even if the main words remain readable.
    for l0, r0 in ((-318, -254), (-53, 11)):
        edge = p.crop(frame, l0, 103, r0, 159)
        if (cv2.inRange(edge, (0, 185, 125), (111, 255, 255)) > 0).mean() < .98:
            return None
    gap = p.crop(frame, 25, 101, 39, 161)
    if (gap.max(axis=2) > 179).mean() > .025:
        return None
    if not white:
        dark = p.crop(frame, 54, 100, 326, 160)
        peak = dark.max(axis=2)
        return (left, None) if ((peak < 110).mean() > .84 and peak.mean() > 18 and peak.std() > 6) else None
    a, b, rw, rh = white[0]
    right = a+rw//2, b+rh//2
    if (abs(rw-294*s) > 10*s or abs(rh-h) > 5*s or abs(right[1]-left[1]) > 4*s
            or abs(right[0]-left[0]-347*s) > 8*s or not 18*s < a-x-w < 38*s):
        return None
    return left, right


def _play(frame, right, p):
    """Verify the dark play disk and its triangular cutout on a white ad."""
    import cv2

    x, y, w, h = p.roi((right[0]-round(51*p.scale), right[1]), 36, 36)
    dark = (frame[y:y+h, x:x+w].max(axis=2) < 130).astype("uint8")
    disks = cv2.connectedComponentsWithStats(dark)[2][1:].tolist()
    disk = only((l, t, a, b) for l, t, a, b, n in disks if
                .53*w < a < .81*w and abs(a-b) < .14*w and .51 <= n/(a*b) <= .78)
    if not disk:
        return False
    l, t, a, b = disk
    return any(l < i and i+u < l+a and t < j and j+v < t+b
               and .28*a <= u <= .55*a and .34*b <= v <= .65*b and .33 <= n/(u*v) <= .80
               for i, j, u, v, n in cv2.connectedComponentsWithStats(1-dark)[2][1:].tolist())


def _plain_free(frame, right, p):
    """Only the central free lettering may occupy the white button's face."""
    import cv2

    s = p.scale
    x, y = right
    corner = frame[y-round(32*s):y+round(32*s), x+round(85*s):x+round(142*s)]
    if (corner.min(axis=2) < 178).sum() > 8*s*s:
        # The only optional decoration is the gold-and-teal pass emblem.
        teal = cv2.inRange(corner, (80, 80, 0), (255, 255, 150))
        gold = cv2.inRange(corner, (0, 106, 160), (160, 236, 255))
        if (cv2.countNonZero(teal) < .045*teal.size or cv2.countNonZero(gold) < .03*gold.size
                or (corner.max(axis=2) < 100).mean() > .08):
            return False
    # Exclude only the far bottom-right pass badge. The entire play/price
    # area left of the text must be bare white, even if OCR lost its symbol.
    face = frame[y-round(31*s):y+round(31*s), x-round(137*s):x+round(85*s)]
    marks = cv2.connectedComponentsWithStats((face.min(axis=2) < 177).astype("uint8"))[2][1:].tolist()
    ink = [(l, t, w, h) for l, t, w, h, n in marks if n >= 5*s*s]
    if not ink or any(l < 106*s or l+w > 168*s or t < 13*s or t+h > 49*s for l, t, w, h in ink):
        return False
    left, end = min(l for l, *_ in ink), max(l+w for l, _, w, _ in ink)
    return 33*s <= end-left <= 56*s and abs((left+end)/2-137*s) < 5*s and len(ink) >= 2


def _counter(frame, p, quota):
    """Missing OCR is not permission to ignore a printed zero or a footer price."""
    import cv2

    strip = p.crop(frame, 46, 172, 341, 201)
    marks = cv2.inRange(strip, (132, 132, 132), (255, 255, 255))
    red = cv2.inRange(strip, (20, 0, 175), (154, 88, 255))
    if quota is None:
        return cv2.countNonZero(marks) < 10*p.scale**2 and cv2.countNonZero(red) < 12*p.scale**2
    if not 169*p.scale <= quota.y-p.cy <= 201*p.scale:
        return False
    left = round(quota.x-quota.width/2)
    right = round(quota.x+quota.width/2)
    top = round(quota.y-quota.height/2)
    bottom = round(quota.y+quota.height/2)
    if left < 0 or top < 0 or right <= left or bottom <= top:
        return False
    patch = frame[top:bottom, left:right]
    return .018 <= (patch.min(axis=2) > 135).mean() <= .46


def _exact(reader, roi, values):
    lines = reader(roi)
    if not isinstance(lines, (list, tuple)) or len(lines) != 1 or not isinstance(lines[0], Mapping):
        return False
    line = lines[0]
    return (isinstance(line.get("box"), (tuple, list)) and tuple(line["box"]) == roi
            and confidence(line) >= .97 and compact(line.get("text")) in values)


def _words(frame, ev, p, rows):
    """Account for each word of the modal, retaining every other risk veto."""
    body = tuple(ev.region(p.bounds(-435, -205, 435, 205), 0))

    def match(pattern, area, score=.90):
        return only(w for w in body if w.inside(p.bounds(*area))
                    and w.score >= score and re.fullmatch(pattern, w.text))

    title = match(_TITLE, (-45, -197, 24, -148), .85)
    fuel = match(_FUEL, (-36, -124, 27, -94), .92)
    detail = match(_DETAIL, (-36, -90, 27, -60), .92)
    timer = match(_TIMER, (-74, -34, 52, 24))
    caption = match(_SINGLE, (174, 51, 212, 92), .94)
    skip = match(_SKIP, (-176, 113, -134, 151), .94)
    right = match("观看广告|免费", (173, 113, 214, 151), .94)
    quota = match(_QUOTA, (57, 169, 341, 204), .92)
    cross = only(w for w in body if w.text.upper() in {"X", "×", "✕"})
    required = (title, fuel, detail, timer, caption, skip)
    if not all(required):
        return None
    accepted = (*required, right, quota, cross)
    if any(w not in accepted for w in body):
        return None
    if any(w.width > 390*p.scale or w.height > 56*p.scale for w in body):
        return None
    for w in (skip, right, quota, caption):
        if not w:
            continue
        l, r = (-325, 16) if w is skip else (48, 341)
        if w.x-w.width/2 < p.cx+l*p.scale or w.x+w.width/2 > p.cx+r*p.scale:
            return None
    rest = [row for row, word in zip(rows, ev.words) if word not in (caption, right)]
    cues = "".join(compact(r.get("text")).upper() for r in rest) + "|" + spend_text(rest, frame=frame)
    if any(pattern.search(cues) for pattern in (_BLOCK, SPEND, CRITICAL, PRICE_OR_CONFIRMATION)):
        return None
    if store_grid(rows, frame=frame):
        return None
    return caption, skip, right, quota


def _classify(frame, p, fields, controls, reader):
    caption, skip, label, quota = fields
    left, right = controls
    if (abs(skip.y-left[1]) > 7*p.scale or abs(skip.x-left[0]) > 15*p.scale
            or not _counter(frame, p, quota)):
        return None
    count = None
    if quota:
        m = _QUOTA.fullmatch(quota.text)
        count = int(m[1])
        if m[2] and count > int(m[2]):
            return None
    if right is None:
        return FuelFastForward(p.close, "exhausted" if count == 0 else "ad_disabled", remaining=count)
    if (not label or abs(label.y-right[1]) > 6*p.scale or abs(label.x-right[0]) > 10*p.scale
            or abs(caption.x-right[0]) > 10*p.scale):
        return None
    play = _play(frame, right, p)
    if label.text == "观看广告":
        return FuelFastForward(p.close, "ad") if play and count is None else None
    if play or not _plain_free(frame, right, p):
        return None
    if count == 0:
        return FuelFastForward(p.close, "exhausted", remaining=0)
    if not callable(reader) or label.score < .97:
        return FuelFastForward(p.close, "unknown", remaining=count)
    expected = ((p.roi(caption.point, 122, 30), {_SINGLE}),
                (p.roi(left, 176, 42), {skip.text}),
                (p.roi(right, 144, 40), {"免费"}),
                (p.roi(right, 158, 42), {"免费"}))
    if not all(_exact(reader, roi, values) for roi, values in expected):
        return None
    if quota and not _exact(reader, p.roi(quota.point, quota.width/p.scale+6, quota.height/p.scale+2),
                            {quota.text, quota.text.rstrip("?")}):
        return None
    return FuelFastForward(p.close, "free", right_point=right, remaining=count)


def _pass_panel(frame, ev, rows, panel, reader):
    """A lone white free offer. The legacy paid Skip + free pair cannot enter this path."""
    from .engine.pass_free_refill import clear_panel, pure_button

    if not callable(reader):
        return None
    bounds = panel.bounds(-435, -205, 435, 205)
    body = tuple(ev.region(bounds, 0))

    def label(pattern, *area):
        return only(w for w in body if w.score >= .92 and w.inside(panel.bounds(*area))
                    and re.fullmatch(pattern, w.text))

    fuel = label(_FUEL, -36, -124, 27, -94)
    detail = label(_DETAIL, -36, -90, 27, -60)
    timer = label(_TIMER, -74, -34, 52, 24)
    caption = label("燃油|1燃油|补充燃油", 174, 51, 212, 92)
    free = label("免费", 173, 113, 214, 151)
    quota = label(_QUOTA, 57, 169, 341, 204)
    if not all((fuel, detail, timer, caption, free)) or not _counter(frame, panel, quota):
        return None
    if any(w not in (fuel, detail, timer, caption, free, quota)
           and w.text not in {_TITLE, "X", "×", "✕"} for w in body):
        return None
    point = free.point
    if (not clear_panel(frame, bounds, panel.bounds(-426, 91, 426, 171), point)
            or not pure_button(frame, rows, point, allow_pass_free_refill=True)
            or _play(frame, point, panel) or not _plain_free(frame, point, panel)):
        return None
    if not (_exact(reader, panel.roi(caption.point, 122, 30), {caption.text})
            and all(_exact(reader, panel.roi(point, w, h), {"免费"}) for w, h in ((144, 40), (158, 42)))):
        return None
    count = None
    if quota:
        match = _QUOTA.fullmatch(quota.text)
        count = int(match[1])
        if not count or match[2] and count > int(match[2]):
            return None
        if not _exact(reader, panel.roi(quota.point, quota.width/panel.scale+6, quota.height/panel.scale+2),
                      {quota.text}):
            return None
    return FuelFastForward(panel.close, "free", point, count)


def read_fuel_fast_forward(frame, rows, read_line=None, *, images=None,
                           allow_pass_free_refill=False) -> FuelFastForward | None:
    """Return measured locations on this normalized BGR capture. Never issue input."""
    rows = tuple(rows or ())
    if not rows or any(not isinstance(row, Mapping) for row in rows):
        return None
    ev = Evidence.for_frame(rows, frame)
    if len(ev.words) != len(rows) or ev.all_text.count(_TITLE) != 1:
        return None
    if images is None:
        images = Path(__file__).resolve().parents[2] / "assets/resource/image"
    panel = _header(frame, ev, images)
    if panel is None or not _shell(frame, panel):
        return None
    if allow_pass_free_refill is True:
        return _pass_panel(frame, ev, rows, panel, read_line)
    fields = _words(frame, ev, panel, rows)
    if not fields:
        return None
    controls = _controls(frame, panel, images)
    return _classify(frame, panel, fields, controls, read_line) if controls else None
