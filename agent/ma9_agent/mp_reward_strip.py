"""Measure full cards and overlap on a multiplayer reward carousel. No input or OCR."""
from __future__ import annotations

from dataclasses import dataclass, field
import re

import cv2
import numpy as np

from .mp_reward_options import vehicle_line, verified_model
from .screen_evidence import only
from .viewport import action_layout, template_scales
from .vision import control_pixels, load_template


# The trading caption shrinks when a neighbouring prize is selected.
_CAPTION = (("dynamic_trade", "bde75a883cbb1c5d4e0d4f64f87d85e6b919ee00cbf752338749b5a3d89322bb"),
            ("dynamic_trade_dim", "f307644da6c17eb9368bee5fddac4dee42b0a8a397cf7cc7a4cf140f0f616e2e"))


@dataclass(frozen=True)
class Strip:
    centers: tuple[int, ...]
    cy: int
    scale: float
    width: int

    def y(self, offset):
        return self.cy + round(self.scale * offset)

    @property
    def left(self):
        return abs(self.centers[0] - 130*self.scale) < 10

    @property
    def right(self):
        return abs(self.width - self.centers[-1] - 134*self.scale) < 10

    def gap(self, index):
        return (self.centers[index] + self.centers[index+1]) // 2, self.y(45)


def measure_strip(frame):
    """Infer a contiguous lattice from bright card bodies, excluding clipped ends."""
    layout = action_layout(frame)
    if not layout:
        return None
    cy = round(layout.y_to_canvas(360, "center"))
    # Do not join the bottom trade markers to the bodies. Animated glows can
    # change the outer border by several pixels, but not the card pitch.
    top, bottom = cy-82, cy+128
    patch = control_pixels(frame,frame[top:bottom])
    mask = np.maximum(patch[:,:,1],patch[:,:,2]) > 83
    ink = cv2.morphologyEx(mask.astype(np.uint8),cv2.MORPH_CLOSE,np.ones((5,5),np.uint8))
    blobs = [v for v in cv2.connectedComponentsWithStats(ink)[2][1:].tolist()
             if v[4] > 13500 and v[3] >= 162]
    width = frame.shape[1]
    for scale in template_scales(frame.shape[0]):
        bodies = sorted((x+w/2, w) for x,y,w,h,n in blobs
                        if abs(w-155*scale) <= 10 and 7 < x and x+w < width-7)
        if not 3 <= len(bodies) <= 6:
            continue
        pitch = 230.4*scale
        start = float(np.median([x-2.5*scale-i*pitch for i,(x,_) in enumerate(bodies)]))
        xs = tuple(round(start+i*pitch) for i in range(len(bodies)))
        if (any(abs(x-2.5*scale-cx)>4 for (x,_),cx in zip(bodies,xs))
                or xs[0]-pitch > 81*scale or xs[-1]+pitch < width-81*scale):
            continue
        if abs(start-130) <= 2 and scale == 1.0:
            xs = tuple(130+i*230 for i in range(len(bodies)))
        return Strip(xs,cy,scale,width)
    return None


def trade_caption(frame, x, y, scale, storage, *, dimmed=False):
    if not storage:
        return False
    name, digest = _CAPTION[int(dimmed)]
    template = load_template(storage.image_root, f"navigation/loop/{name}.png", digest)
    if template is None:
        return False
    # On the magenta background the green channel contains the actual
    # lettering. Correlation is invariant to a uniform warm display tint.
    dx,dy = round(28*scale),round(10*scale)
    patch = frame[y-dy:y+dy,x-dx:x+dx,1]
    ref = cv2.resize(template[:,:,1], None, fx=scale, fy=scale)
    return (patch.shape == (2*dy,2*dx)
            and cv2.matchTemplate(patch,ref,cv2.TM_CCOEFF_NORMED).max() >= .82)


def red_ink(frame, x, y, scale):
    # The card's own purple border can be a horizontal pink line. Test
    # below that border, including the icon in case the caption is missing.
    dx = round(32*scale)
    patch = frame[y-round(3*scale):y+round(20*scale),x-dx:x+dx]
    return cv2.countNonZero(cv2.inRange(patch,(0,0,115),(158,109,255))) > 30*scale*scale


def signature(frame, x, strip):
    """Keep only a small interior crop for matching a car across overlapping pages."""
    d = round(63*strip.scale)
    patch = frame[strip.y(-9):strip.y(89),x-d:x+d]
    return cv2.resize(patch,(48,36),interpolation=cv2.INTER_AREA)


@dataclass(frozen=True)
class Card:
    x: int
    model: str
    quantity: int
    red: bool
    amount: int | None
    art: np.ndarray = field(compare=False,repr=False)
    maker: str = ""
    kind: str = "blueprint"

    @property
    def identifying_maker(self):
        return self.maker if len(self.model) <= 4 or not self.model.isascii() else ""

    def same_label(self, other):
        return self.model == other.model and self.identifying_maker == other.identifying_maker

    def same_art(self, other):
        if self.red != other.red or self.kind != other.kind:
            return False
        if self.amount and other.amount and self.amount != other.amount:
            return False
        if self.quantity and other.quantity and self.quantity != other.quantity:
            return False
        # OpenCV reports a perfect normalized correlation for a flat template.
        if self.art.shape != other.art.shape or any(np.std(a, axis=(0, 1)).max() < 8
                                                     for a in (self.art, other.art)):
            return False
        return cv2.matchTemplate(self.art,other.art,cv2.TM_CCOEFF_NORMED)[0,0] >= .92


def overlap(previous, current, direction):
    """Unique signed offset. Require at least two common cars in identical order."""
    matches = []
    for delta in range(2-len(current),len(previous)-1):
        if direction*delta < 0:
            continue
        pairs = [(previous[j+delta],card) for j,card in enumerate(current)
                 if 0 <= j+delta < len(previous)]
        if len(pairs) < 2 or not all(a.same_art(b) for a,b in pairs):
            continue
        shift = [a.x-b.x for a,b in pairs]
        if max(shift)-min(shift) <= 5 and min(v*direction for v in shift) >= -3:
            matches.append(delta)
    return only(matches)


def labels(rows, x, strip, *, lit=False, storage=None):
    """Identify the printed model, including model names split across two lines."""
    s = strip.scale
    def near(w, dx, dy, rx, ry):
        return abs(w.x-x-dx*s)<=rx*s and abs(w.y-strip.y(dy))<=ry*s
    quantity = only(w for w in rows.words if near(w,49,-28,19,16)
                    and w.score >= .80 and re.fullmatch(r"[Xx×][1-9][0-9]?",w.text))
    maker = only(w for w in rows.words if near(w,-40,101 if lit else 100,40,8)
                 and w.score >= .84 and vehicle_line(w.text))
    model = sorted((w for w in rows.words if near(w,0,126 if lit else 122,68,10)
                    and w.score >= .84 and vehicle_line(w.text)), key=lambda w:w.y)
    if len(model)>2 or (len(model)==2 and model[1].y-model[0].y < 6*s):
        model = []
    make = maker.text if maker else ""
    name = verified_model(make, "".join(w.text for w in model), storage)
    return name, int(quantity.text[1:]) if quantity else 0, make


def reward_kind(frame, x, strip, rows, storage):
    """Read the card's own tag. A blank or unreadable type is never a blueprint."""
    s = strip.scale
    labels = [w for w in rows.words if abs(w.x-x-58*s) <= 10*s
              and abs(w.y-strip.y(-43)) <= 9*s and w.score >= .90 and len(w.text) >= 2]
    if len(labels) > 1:
        return None
    tag = labels[0].text if labels else ""
    template = load_template(storage.image_root, "navigation/loop/dynamic_blueprint.png",
                             "0a12066518b7663711dda0305b6d7529ed31d472ba40ac74d719afe27f976857") if storage else None
    if template is not None:
        view = frame[strip.y(-60):strip.y(-30), x+round(39*s):x+round(79*s), 1]
        ref = cv2.resize(template[:, :, 1], None, fx=s, fy=s)
        if cv2.matchTemplate(view, ref, cv2.TM_CCOEFF_NORMED).max() >= .88:
            return "blueprint" if tag in ("", "图纸") else None
    return {"图纸": "blueprint", "车贴": "decal"}.get(tag)


def double_blueprint_flag(frame, storage, scale, bounds):
    """The same printed x2 appears on the choice and the enlarged receipt."""
    if not storage:
        return False
    ref = load_template(storage.image_root, "navigation/loop/dynamic_blueprint_x2.png",
                        "bbf1016643e6d86d4b33db01455a400ef756e6d72003069b6b6664dba3879d67")
    if ref is None:
        return False
    x0, y0, x1, y1 = bounds
    if not (0 <= x0 < x1 <= frame.shape[1] and 0 <= y0 < y1 <= frame.shape[0]):
        return False
    icon = cv2.resize(ref[:, :, 1], None, fx=scale, fy=scale)
    area = frame[y0:y1, x0:x1, 1]
    return (all(a >= b for a, b in zip(area.shape, icon.shape))
            and cv2.matchTemplate(area, icon, cv2.TM_CCOEFF_NORMED).max() >= .93)


def quantity_proof(frame, x, strip, rows, storage, *, lit=False, kind="blueprint"):
    """Same printed quantity on each blueprint, even on a very long name."""
    model, count, maker = labels(rows, x, strip, lit=lit, storage=storage)
    if count or not storage or kind != "blueprint":
        return model, count, maker
    # Never replace a conflicting quantity. The compact yellow flag is an
    # alternative when the page detector omitted the row or split the 'x'.
    s = strip.scale
    flag = [w for w in rows.words if abs(w.x-x-50*s) < 23*s and abs(w.y-strip.y(-28))<15*s]
    if any(re.search("[0-9]",w.text) and not re.fullmatch("[Xx×]?2",w.text) for w in flag):
        return model, 0, maker
    flag_box = (x+round(25*s), strip.y(-46), x+round(76*s), strip.y(-8))
    if double_blueprint_flag(frame, storage, s, flag_box):
        count = 2
    return model,count,maker


def choose(cards, picker, complete):
    """A missing higher priority can still be to the right. Never rank a partial card."""
    if not cards or any(c.kind not in ("blueprint", "decal") for c in cards):
        return None
    preferred = getattr(picker,"rank",None)
    usable = [i for i,c in enumerate(cards) if not c.red]
    if preferred:
        ranked = [(preferred(cards[i].model,cards[i].maker,cards[i].kind),i) for i in usable]
        best = min(ranked,default=None)
        if best and (best[0]==0 or complete):
            return best[1]
        if not complete:
            return None
    elif picker:
        # Explicit desktop slot selection is still relative to the first page.
        candidates = [dict(index=i,has_red_trade_badge=c.red,texts=[c.maker,c.model])
                      for i,c in enumerate(cards)]
        index = picker(candidates)
        if type(index) is int and index in usable:
            return index
    if usable:
        return usable[0]
    if complete and all(c.red and c.amount for c in cards):
        return max(range(len(cards)),key=lambda i:cards[i].amount)
    return None


class Carousel:
    """Accumulate consecutive visible windows. No inferred card between two views."""
    def __init__(self):
        self.cards = []
        self.visible = ()
        self.first = 0
        self.target = None

    def _known_window(self, visible, strip):
        """A return swipe can coast all the way to the beginning. Match every
        fully visible card against the already verified sequence, never a guess
        based on travel distance or on a single overlapping card.
        """
        if len(visible) < 3:
            return None
        n = len(visible)
        matches = [i for i in range(len(self.cards)-n+1)
                   if all(a.same_art(b) for a, b in zip(self.cards[i:i+n], visible))]
        first = only(matches)
        if (first is None or first > self.first or (strip.left and first != 0)
                or (first == self.first and visible[0].x-self.visible[0].x < 12)):
            return None
        return first

    def update(self, visible, strip, picker):
        if len(visible)!=len(strip.centers):
            return "ambiguous"
        back = self.target is not None
        if back:
            first = self._known_window(visible, strip)
            if first is None:
                return "ambiguous"
            self.first = first
        elif self.visible:
            delta = overlap(self.visible,visible,1)
            if delta is None or (delta == 0 and abs(visible[0].x-self.visible[0].x) < 12):
                return "ambiguous"
            self.first += delta
        elif not strip.left:
            return "ambiguous"
        if self.first < 0 or self.first > len(self.cards):
            return "ambiguous"
        if not back:
            self.cards.extend(visible[len(self.cards)-self.first:])
        self.visible = visible
        if not back:
            self.target = choose(self.cards,picker,strip.right)
        if self.target is None:
            return "unresolved" if strip.right else "right"
        local = self.target-self.first
        if local < 0:
            return "ambiguous" if strip.left else "left"
        if local >= len(visible):
            return "ambiguous"
        card = visible[local]
        origin = self.cards[self.target]
        if (not card.model or not card.quantity or not card.same_label(origin)
                or card.kind != origin.kind or card.quantity != origin.quantity
                or (card.red and (not card.amount or card.amount!=origin.amount))):
            return "unresolved"
        return local
