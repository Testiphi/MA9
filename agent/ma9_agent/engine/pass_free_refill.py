"""Opt-in, zero-spend pass benefits. A panel reader alone never grants an input."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import cv2
import numpy as np

from ..mp_stats import parse_top_bar_currencies
from ..screen_evidence import center, compact, confidence, only
from ..screen_risk import CRITICAL, SPEND
from ..viewport import action_layout, capture_overlay
from .evidence import Control, Observation, Risk, assess_risk
from .menu_evidence import _button_face, button_risk, navigation_risk
from .purse import balance_of
from .gallery_claim_helpers import clear_claim_face
from .car_picker.mp_memo_adapter import pass_evidence
from .recovery import Fault, FaultError

MAX_FREE_FUEL_PER_CAR = 12
MAX_FREE_TICKETS_PER_TASK = 1
_DENY = re.compile(
    r"广告|廣告|观看|觀看|视频|視頻|播放|影音|短片|看完|AD|WATCH|VIDEO|PLAY|SPONSOR|[▶▷►▸]"
    r"|币|幣|钻石|货币|充值|购买|購買|付费|售价|价格|花费|兑换|消费|订阅|解锁|现金|支付|元|円"
    r"|[¥￥$€£₽₹₩¢▲△]|PAY|PRICE|CASH|USD|CNY|RMB|EUR|JPY|GOLD|CREDIT|COIN|GEM|BUY|SHOP|SALE"
)


def enabled(port):
    return (getattr(port, "options", None) or {}).get("allow_pass_free_refill", False) is True


def _observe_gate(rows):
    text = "".join(compact(row.get("text")) for row in rows)
    if re.search(r"(购买|購買|开通|需要)(传奇|赛季|至尊)?通行证", text):
        pass_evidence(False, "buy_pass_gate")


def _clean_text(obs):
    _observe_gate(obs.rows)
    # Include weak, unlocated and split veto words. No "inert" purchase or ad tiles.
    h, w = obs.frame.shape[:2]
    raw = []
    for row in obs.rows:
        token = compact(row.get("text")).upper()
        point = center(row.get("box"), max_width=w, max_height=h)
        if not token or not point or confidence(row) < 0:
            return False
        if .15*h < point[1] < .85*h and re.fullmatch(r"[AÁ]?\d[\d,.\s]*", token):
            return False
        raw.append(token)
    ordered = sorted(obs.evidence.words, key=lambda word: (word.y, word.x))
    spatial = [w.text.upper() for w in ordered]
    for parts in (raw, spatial):
        joined = "".join(parts)
        if _DENY.search(joined) or SPEND.search(joined) or CRITICAL.search(joined):
            return False
    return True


def _clean_face(frame, face, word):
    """Only centered dark text on a flat white/lime plate; reject extra ink, even without OCR."""
    l, t, w, h = face
    if not 2.5 <= w/h <= 5.5 or abs(word.x-l-w/2) > h*.12 or abs(word.y-t-h/2) > h*.12:
        return False
    # Small tablet OCR boxes still need two centred ink components and the exact free label.
    min_width = .32 if action_layout(frame).extra_height else .4
    if not min_width*h <= word.width <= 1.1*h or not .15*h <= word.height < .8*h:
        return False
    patch = frame[t:t+h, l:l+w]
    white = patch.min(axis=2) >= 180
    lime = cv2.inRange(patch, (0, 190, 128), (109, 255, 255)) > 0
    base = white if white.mean() > lime.mean() else lime
    if base.mean() < .89:
        return False
    # A fractional raw-to-canvas resize can leave a one-pixel rim along a whole edge.
    # Ignore only full edges with a solid interior. The token veto still covers every pixel.
    mask = (~base).astype(np.uint8)
    if action_layout(frame).extra_height and min(w, h) >= 32:
        for axis in (mask, mask.T):
            for edge, inside in ((0, 1), (-1, -2)):
                if axis[edge, 1:-1].all() and not axis[inside, 1:-1].any():
                    axis[edge] = 0
    ink = cv2.connectedComponentsWithStats(mask)[2][1:]
    letters = [(x, y, a, b) for x, y, a, b, n in ink if n >= 4]
    if len(letters) < 2:
        return False
    return all(x >= .5*w-.40*h and x+a <= .5*w+.40*h and y >= .19*h and y+b <= .81*h
               for x, y, a, b in letters)


def pure_button(frame, rows, point, *, allow_pass_free_refill=False, seen=None):
    """Require affirmative button evidence plus a clean, unredacted observation."""
    if allow_pass_free_refill is not True or not point or not action_layout(frame):
        return False
    obs = Observation(0, 0., frame, tuple(rows))
    if not _clean_text(obs) or assess_risk(obs.rows, frame).level != Risk.CLEAR:
        return False
    if seen is not None:
        if (seen.obs.frame is not frame or seen.obs.rows != obs.rows or not seen.complete
                or seen.obs.ocr_reused or seen.obs.reused_from is not None or seen.read.provisional
                or seen.note.startswith(("reader_error:", "conflict:")) or seen.page == "purchase"
                or seen.raw.level != Risk.CLEAR or seen.risk.level != Risk.CLEAR
                or navigation_risk(seen, Control("免费", point)).level != Risk.CLEAR):
            return False
    face = _button_face(frame, *point)
    if not face or button_risk(obs, point, button_rect=face):
        return False
    x, y, w, h = face
    margin = round(.12*h)
    area = x-margin, y-margin, x+w+margin, y+h+margin
    word = only(obs.evidence.region(area, 0))
    if not word or word.text != "免费" or not .97 <= word.score <= 1:
        return False
    return (clear_claim_face(frame, obs.evidence, word, face, margin=0)
            and _clean_face(frame, face, word))


def clear_panel(frame, bounds, action_band, point):
    """Reject tokens anywhere on the panel and nonempty alternatives in its action band."""
    l, t, r, b = bounds
    layout = action_layout(frame)
    if not layout or not (layout.active_left <= l < r <= layout.active_right and 0 <= t < b <= layout.canvas_height):
        return False
    cover = capture_overlay(frame)
    if cover and cover[0] < r and cover[2] > l and cover[1] < b and cover[3] > t:
        return False
    patch = frame[t:b, l:r]
    if not patch.size:
        return False
    blue, green, red = np.moveaxis(patch.astype(np.int16), 2, 0)
    if ((blue >= 165) & (red <= 75) & (blue-red >= 95)).any():
        return False
    face = _button_face(frame, *point)
    if not face:
        return False
    x, y, w, h = face
    left, top, right, bottom = action_band
    if not (l <= left <= x < x+w <= right <= r and t <= top <= y < y+h <= bottom <= b):
        return False
    # Empty space on both sides must be dark and flat, not an unrecognized ad or price.
    for strip in (frame[top:bottom, left:x], frame[top:bottom, x+w:right]):
        if strip.size and (strip.max() > 152 or np.ptp(strip, axis=(0, 1)).max() > 45):
            return False
    return True


@dataclass
class PassFreeRefill:
    allow_pass_free_refill: bool = False
    fuel: dict[str, int] = field(default_factory=dict)
    tickets: int = 0
    pending: bool = False

    def available(self, car=None):
        if self.allow_pass_free_refill is not True or self.pending:
            return False
        if car is None:
            return self.tickets < MAX_FREE_TICKETS_PER_TASK
        return bool(isinstance(car, str) and compact(car) and
                    self.fuel.get(compact(car).upper(), 0) < MAX_FREE_FUEL_PER_CAR)

    def reserve(self, purse, balance, *, car=None):
        if not self.available(car):
            raise FaultError(Fault.WALLET, "pass_refill_limit")
        verify_balance(purse, balance, balance)
        self.pending = True
        if car is None:
            self.tickets += 1
        else:
            key = compact(car).upper()
            self.fuel[key] = self.fuel.get(key, 0) + 1

    def finish(self, purse, balance, observed):
        if not self.pending:
            raise FaultError(Fault.WALLET, "pass_refill_missing")
        verify_balance(purse, balance, observed)
        purse.check(observed)
        purse.interrupt()
        self.pending = False
        pass_evidence(True)


def task_policy(port, *, allow_pass_free_refill=False):
    """One port spans rounds. Interrupting a wallet vote never replenishes the allowance."""
    if allow_pass_free_refill is not True:
        return PassFreeRefill()
    policy = getattr(port, "_pass_free_budget", None)
    if policy is None:
        policy = port._pass_free_budget = PassFreeRefill(allow_pass_free_refill=True)
    return policy


def verify_balance(purse, before, observed):
    if (not before or not purse.known or purse.blue_dropped
            or any(type(n) is not int or n < 0 for n in before)):
        raise FaultError(Fault.WALLET, "pass_wallet_unknown")
    for pair in (purse.known, observed):
        if pair and type(pair[0]) is int and pair[0] < before[0]:
            purse.blue_dropped = True
            raise FaultError(Fault.WALLET, "blue_tokens_dropped")
    if (purse.known != before or observed != before or len(before) != 2
            or any(type(n) is not int for n in observed)):
        raise FaultError(Fault.WALLET, "pass_wallet_changed")


def inspect_wallet(purse, before, frame, rows, facts=None):
    """Latch a loss on the first reading, including a partial pair or a modal frame."""
    _observe_gate(rows)
    top = parse_top_bar_currencies(rows, frame=frame)
    pair = None
    for source in (top, facts or {}):
        blue = source.get("blue_tokens")
        if type(blue) is int and before and blue < before[0]:
            purse.blue_dropped = True
            raise FaultError(Fault.WALLET, "blue_tokens_dropped")
    for source in (top, facts or {}):
        if balance_of(source):
            pair = balance_of(source)
            verify_balance(purse, before, pair)
    if purse.blue_dropped:
        raise FaultError(Fault.WALLET, "blue_tokens_dropped")
    return pair
