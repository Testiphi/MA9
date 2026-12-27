"""Local shape and artwork checks for the two-column event ticket dialog."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .screen_evidence import only
from .viewport import action_layout, capture_overlay


# Already-shipped controls, never a whole dialog or a user's capture.
_ART = {
    "refill_title": "a664e5bf9146a2cdd08f4272d55c064c524808dfc7b4a35d41775968be78defa",
    "refill_close": "ffb69a35f50c38ff4851cb02a9fafe5e7a07f2c8778ebd0ad0e5a74b1b28a4b3",
    "refill_blue": "96fc50ee87e26385b7d36311dd06ffb555a469576dea3376e8c893c4e5049e46",
    "tickets": "4ffd5ba65d8ca39eb7c246e6c4203485a4ae8dc28cd8c7956451bd84b5a0902b",
    "tickets_full": "967c2ebcce229ebc7216a5fa2441a83a4c7d4331beb2ddc73866336f5ef47268",
}


def _registered(frame, sample, hit, minimum):
    """Resolve one subpixel sampling offset on a fixed, already localized glyph."""
    import cv2
    import numpy as np

    l, t, w, h = hit.box
    padded = frame[t-1:t+h+1, l-1:l+w+1]
    if padded.shape[:2] != (h+2, w+2):
        return None
    scores = cv2.matchTemplate(padded, sample, cv2.TM_CCOEFF_NORMED)
    if (not np.isfinite(scores).all() or scores[1, 1] < .95
            or np.count_nonzero(scores >= scores[1, 1]) != 1):
        return None

    def offset(line):
        a, b, c = map(float, line)
        curvature = a-2*b+c
        return (a-c)/(2*curvature) if curvature < -.01 else 1.

    dx, dy = offset(scores[1]), offset(scores[:, 1])
    if max(abs(dx), abs(dy)) >= .5:
        return None
    patch = cv2.getRectSubPix(padded, (w, h), ((w+1)/2+dx, (h+1)/2+dy))
    score = float(cv2.matchTemplate(patch, sample, cv2.TM_CCOEFF_NORMED)[0, 0])
    return hit._replace(score=score) if score >= minimum and cv2.absdiff(patch, sample).mean() < 9 else None


def _mark(frame, images, name, bounds, scales, minimum):
    import cv2
    from .vision import AmbiguousTemplate, best_template_peak, load_template

    base = load_template(images, "daily_events/" + name + ".png", _ART[name])
    if base is None:
        return None
    samples = {s: cv2.resize(base, None, fx=s, fy=s) for s in dict.fromkeys(scales)}
    register = name in {"refill_title", "refill_blue", "tickets_full"}
    try:
        hit = best_template_peak(frame, bounds, base, samples.items(),
                                 unique_above=.95 if register else minimum, include_edge=True)
    except AmbiguousTemplate:
        return None
    if hit and hit.score >= minimum:
        return hit
    return _registered(frame, samples[hit.scale], hit, minimum) if hit and register else None


@dataclass(frozen=True)
class Header:
    """All offsets are relative to the measured ticket header on this capture."""
    cx: int
    cy: int
    scale: float
    close: tuple[int, int]
    images: Path

    def box(self, l, t, r, b):
        return tuple(round(origin + v * self.scale) for origin, v in
                     ((self.cx, l), (self.cy, t), (self.cx, r), (self.cy, b)))

    def patch(self, frame, *bounds):
        l, t, r, b = self.box(*bounds)
        return frame[t:b, l:r]

    def covered(self, frame, *bounds):
        overlay = capture_overlay(frame)
        if not overlay:
            return False
        l, t, r, b = self.box(*bounds)
        return overlay[0] < r and overlay[1] < b and overlay[2] > l and overlay[3] > t

    def meter(self, frame, *, full=False) -> bool:
        if full:
            hit = _mark(frame, self.images, "tickets_full", self.box(-112, -135, 184, -36),
                        (self.scale,), .975)
            return bool(hit and abs(hit.center[0]-self.cx-33*self.scale) <= 10*self.scale
                        and abs(hit.center[1]-self.cy+82*self.scale) <= 10*self.scale)
        hit = _mark(frame, self.images, "tickets", self.box(-83, -65, 7, 3),
                    (self.scale*s for s in (1.40, 1.45, 1.50)), .94)
        return bool(hit and abs(hit.center[0]-self.cx+38*self.scale) <= 8*self.scale
                    and abs(hit.center[1]-self.cy+31*self.scale) <= 6*self.scale)


def ticket_header(frame, evidence, images=None):
    from .currency_guard import is_forbidden_purchase_visual
    from .popup_vision import is_modal_top_bar_dimmed, white_crosses

    title = only(w for w in evidence.words if w.text == "补充票券")
    layout = action_layout(frame)
    if (not title or title.score < .90 or not layout or not is_modal_top_bar_dimmed(frame)
            or is_forbidden_purchase_visual(frame)):
        return None
    if images is None:
        images = Path(__file__).resolve().parents[2] / "assets/resource/image"
    # A second close glyph can belong to a modal on top, even when its text
    # was missed. Require one connected diagonal cross on the pink tab.
    h, w = frame.shape[:2]
    y0, y1 = max(0, round(title.y-86)), min(h, round(h/2+290))
    cross = only(white_crosses(frame[y0:y1, layout.active_left:layout.active_right]))
    if not cross:
        return None
    x, y, gw, gh = cross
    x, y = x + layout.active_left + gw//2, y + y0 + gh//2
    extent = (x-title.x)/568
    if not .85 <= extent <= 1.40 or abs(y-title.y) > 12*extent:
        return None
    mids = ((layout.active_left+layout.active_right)/2,
            (max(layout.active_left, layout.safe_inset_left)
             + min(layout.active_right, w-layout.safe_inset_right))/2)
    mid = min(mids, key=lambda m: abs(x-520*extent-m))
    sx, sy = (x-mid)/520, (h/2-y)/179
    if abs(sx-extent) > .055 or abs(sy-sx) > .095 or not .86 <= sx <= 1.38:
        return None
    scales = tuple(round(s, 4) for s in (1., sx, sy, (sx+sy)/2, extent) if abs(s-sx) <= .095)
    tx, ty = title.point
    banner = _mark(frame, images, "refill_title", (tx-162, ty-54, tx+162, ty+54), scales, .98)
    icon = _mark(frame, images, "refill_close", (x-52, y-52, x+53, y+53), scales, .98)
    if not banner or not icon or abs(banner.scale-icon.scale) > .065:
        return None
    if (abs(tx-banner.center[0]) > 22*sx or abs(ty-banner.center[1]) > 9*sx
            or max(abs(x-icon.center[0]), abs(y-icon.center[1])) > 4*sx):
        return None
    s = banner.scale
    cx, cy = round(banner.center[0]+50*s), round(icon.center[1]+179*s)
    if abs(cx-mid) > 18*s or abs(cy-h/2) > 16*s:
        return None
    panel = Header(cx, cy, s, icon.center, Path(images))
    l, t, r, b = panel.box(-563, -217, 563, 218)
    if (l < layout.active_left or t < 0 or r > layout.active_right or b > h
            or panel.covered(frame, -563, -217, 563, -139)):
        return None
    marks = [a for a in evidence.words if a.text.upper() in {"X", "×", "✕"}]
    if len(marks) > 1 or any(max(abs(a.x-x), abs(a.y-y)) > 12*s for a in marks):
        return None
    if any(a != title and a not in marks for a in evidence.region(panel.box(-565, -218, 565, -139), 0)):
        return None
    return panel


@dataclass(frozen=True)
class Slot:
    """Measured caption ribbon, with the action immediately beneath it."""
    x: int
    top: int
    width: int
    height: int
    scale: float

    @property
    def center(self):
        return self.x + self.width//2, self.top + self.height + round(42.5*self.scale)

    @property
    def bounds(self):
        return self.x, self.top, self.x+self.width, self.top+self.height+round(85*self.scale)

    def roi(self, w, h, *, caption=False):
        x, y = self.center
        if caption:
            y = self.top + self.height//2
        w, h = round(w*self.scale), round(h*self.scale)
        return x-w//2, y-h//2, w, h

    def body(self, frame):
        l, t, r, b = self.bounds
        pad = round(5*self.scale)
        return frame[t+self.height+pad:b-pad, l+pad:r-pad]


def pass_tile(frame, panel):
    """Verify the isolated central pass ad visually. Never supply a target."""
    import cv2

    s = panel.scale
    if panel.covered(frame, -198, 62, 198, 190):
        return False
    crop = panel.patch(frame, -207, 57, 207, 112)
    pink = cv2.inRange(crop, (20, 0, 179), (154, 83, 255))
    ribbons = cv2.connectedComponentsWithStats(pink)[2][1:].tolist()
    if not only((l, t, w, h) for l, t, w, h, n in ribbons if
                abs(w-386*s) <= 9*s and abs(h-32*s) <= 5*s and n >= .78*w*h
                and abs(l+w/2-crop.shape[1]/2) < 5*s and abs(t+h/2-30*s) < 6*s):
        return False
    gold = panel.patch(frame, -190, 107, 190, 181)
    yellow = cv2.inRange(gold, (0, 135, 170), (110, 255, 255))
    return (cv2.countNonZero(yellow) >= .76*yellow.size
            and (yellow[:, round(210*s):] > 0).mean() >= .92
            and .03 <= (gold.max(axis=2) < 100).mean() <= .18)


def meter_badge(frame, panel, word):
    """The adjacent gold club emblem can produce a weak, single non-numeric glyph."""
    import cv2

    if (word.score > .40 or len(word.text) != 1 or word.text.isdigit()
            or not word.inside(panel.box(-128, -48, -88, -11))):
        return False
    badge = panel.patch(frame, -142, -56, -80, -7)
    gold = cv2.inRange(badge, (0, 105, 126), (136, 255, 255))
    return .21 <= cv2.countNonZero(gold)/gold.size <= .48 and .30 <= (badge.max(axis=2) < 80).mean() <= .62


def ribbon(frame, panel, side, *, three=False):
    """Locate each caption independently. A merged or shifted banner fails."""
    import cv2

    s = panel.scale
    area = (-563, 54, 563, 116)
    l, t, _, _ = panel.box(*area)
    patch = panel.patch(frame, *area)
    pink = cv2.inRange(patch, (20, 0, 179), (154, 83, 255))
    blocks = cv2.connectedComponentsWithStats(pink)[2][1:].tolist()
    offset = 376 if three else 177
    hit = only((x+l, y+t, w, h) for x, y, w, h, n in blocks
               if abs(w-342*s) <= 10*s and abs(h-30*s) <= 4*s and n > .78*w*h
               and abs(x+l+w/2-panel.cx-side*offset*s) <= 8*s and abs(y+t+h/2-panel.cy-85*s) <= 6*s)
    if not hit:
        return None
    x, y, w, h = hit
    margin = (197 if three else 2)*s
    if (side < 0 and x+w >= panel.cx-margin) or (side > 0 and x <= panel.cx+margin):
        return None
    if side < 0:
        # The all-tickets banner is printed in white on an uninterrupted
        # pink ribbon. Refuse unlabelled, split or overprinted controls.
        edge, gap, mid = round(4*s), round(56*s), x+w//2
        strip = frame[y+edge:y+h-edge, x+edge:x+w-edge]
        red = cv2.inRange(strip, (20, 0, 179), (154, 83, 255))
        central = frame[y+edge:y+h-edge, mid-gap:mid+gap]
        if (not .025 <= (central.min(axis=2) > 155).mean() <= .30
                or (red[:, :w//2-gap-edge] > 0).mean() < .99
                or (red[:, w//2+gap-edge:] > 0).mean() < .99):
            return None
    return Slot(x, y, w, h, s)


def _lime(frame):
    import cv2
    return cv2.inRange(frame, (0, 190, 128), (109, 255, 255))


def left_ink(frame, slot):
    """A single lime plate must contain the complete printed offer and nothing else."""
    import cv2

    s = slot.scale
    x, y = slot.center
    l, t, _, _ = slot.bounds
    body = slot.body(frame)
    lime = _lime(body)
    if (cv2.countNonZero(lime) < .88*lime.size or (body.min(axis=2) > 175).sum() > 10
            or not .009 <= (body.max(axis=2) < 150).mean() <= .09):
        return None
    pad = round(5*s)
    ink = cv2.connectedComponentsWithStats(cv2.bitwise_not(lime))[2][1:].tolist()
    pieces = sorted((l+pad+xx, t+slot.height+pad+yy, w, h)
                    for xx, yy, w, h, n in ink if n >= 6*s*s)
    if (not pieces or any(yy < y-23*s or yy+h > y+23*s or xx < x-77*s or xx+w > x+77*s
                          for xx, yy, w, h in pieces)):
        return None
    if abs((pieces[0][0]+pieces[-1][0]+pieces[-1][2])/2-x) > 7*s:
        return None
    return pieces


def blue_price(frame, panel, slot, pieces, amount):
    """Require the pinned pentagonal token and one separate glyph per digit."""
    import cv2

    s = slot.scale
    x, y = slot.center
    if len(pieces) != len(amount)+1:
        return None
    ix, iy, iw, ih = pieces[0]
    if not (25*s <= iw <= 35*s and 25*s <= ih <= 34*s):
        return None
    bounds = x-round(67*s), y-round(31*s), x+round(14*s), y+round(31*s)
    icon = _mark(frame, panel.images, "refill_blue", bounds, (s,), .98)
    if (not icon or abs(icon.center[0]-ix-iw/2) > 3*s or abs(icon.center[1]-y) > 4*s
            or not 7*s <= pieces[1][0]-ix-iw <= 19*s):
        return None
    badge = frame[iy:iy+ih, ix:ix+iw]
    navy = cv2.inRange(badge, (10, 0, 0), (117, 85, 69))
    if not .37 <= cv2.countNonZero(navy)/navy.size <= .68:
        return None
    if not all(6*s <= w <= 23*s and 24*s <= h <= 34*s and abs(yy+h/2-y) <= 4*s
               for _, yy, w, h in pieces[1:]):
        return None
    return icon.center


def free_text(slot, pieces):
    """The longer free label spans four characters plus its remaining count."""
    s = slot.scale
    return (5 <= len(pieces) <= 13 and 95*s <= pieces[-1][0]+pieces[-1][2]-pieces[0][0] <= 133*s
            and max(h for _, _, _, h in pieces) <= 26*s
            and sum(h >= 15*s for _, _, _, h in pieces) >= 4)


def right_style(frame, slot, ad):
    """Classify the read-only single-ticket button. Never return a point."""
    import cv2

    raw = slot.body(frame)
    patch = raw[:, :round(raw.shape[1]*.80)]
    white = (patch.min(axis=2) >= 190).mean()
    dark = (patch.max(axis=2) < 125).mean()
    x, y = slot.center
    s = slot.scale
    glyph = frame[y-round(18*s):y+round(18*s), x-round(70*s):x-round(32*s)]
    if not ad:
        blank = (glyph.min(axis=2) >= 190).mean() >= .99
        return "free_one" if blank and white >= .86 and .004 <= dark <= .09 else "unknown"
    if white < .84 and dark < .84:
        return "unknown"
    # A watch button has a small play glyph to the left of its caption.
    mask = (glyph.max(axis=2) < 130) if white >= .84 else (glyph.min(axis=2) >= 75)
    marks = cv2.connectedComponentsWithStats(mask.astype("uint8"))[2][1:]
    if white >= .84:
        # A white watch button can instead have a solid navy disk with a
        # white triangle cut into it. It is always an inert advertisement.
        disk = only((l, t, w, h) for l, t, w, h, n in marks
                    if 20*s <= w <= 29*s and abs(w-h) < 4*s and .56 <= n/(w*h) <= .81)
        if disk:
            l, t, w, h = disk
            holes = cv2.connectedComponentsWithStats((~mask).astype("uint8"))[2][1:]
            if any(l < x and x+a < l+w and t < y and y+b < t+h and .31*w <= a <= .53*w
                   and .35*h <= b <= .60*h and .35 <= n/(a*b) <= .76 for x,y,a,b,n in holes):
                return "ad"
    ring = only((l, t, w, h) for l, t, w, h, n in marks
                if 20*s <= w <= 33*s and 20*s <= h <= 33*s and abs(w-h) < 5*s and .08 <= n/(w*h) <= .45)
    if not ring:
        return "unknown"
    l, t, w, h = ring
    if not any(l < x and x+a < l+w and t < y and y+b < t+h
               and 6*s <= a <= 14*s and 7*s <= b <= 16*s and .30 <= n/(a*b) <= .78
               for x, y, a, b, n in marks):
        return "unknown"
    return "ad" if white >= .84 else "ad_disabled"
