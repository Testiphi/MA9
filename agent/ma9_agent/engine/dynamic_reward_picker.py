"""Bounded preference search on a dynamic reward already verified by common_pages."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..mp_control import touch_swipe
from ..mp_dynamic_reward import _captions, _static_labels, _trade_number, cache_visible_rewards
from ..mp_reward_options import CatalogPicker
from ..mp_reward_strip import Card, Carousel, measure_strip, quantity_proof, reward_kind, signature
from ..viewport import capture_overlay
from .chart import Press, Wait
from .common_pages import _storage
from .evidence import Risk
from .gateway import Effect, Stopped, Verdict

MAX_SWIPES = 6
MAX_UNREADABLE = 2
MAX_TAP_ATTEMPTS = 2


@dataclass
class _State:
    picker: CatalogPicker
    book: Carousel = field(default_factory=Carousel)
    swipes: int = 0
    unreadable: int = 0
    tap_attempts: int = 0
    last_seq: int = -1
    fallback: bool = False

    def default(self):
        self.fallback = True
        return Press("选择", Effect.CONTINUE)

    def retry(self):
        self.unreadable += 1
        return Wait("dynamic_reward_reading") if self.unreadable < MAX_UNREADABLE else self.default()


def _visible(obs, root):
    frame, storage = obs.frame, _storage(root)
    strip = measure_strip(frame)
    static = strip and _static_labels(frame, obs.rows, storage=storage)
    if not static:
        return None, ()
    rows, _ = static
    proof = _captions(frame, rows, strip, storage)
    if not proof:
        return None, ()
    marks, _ = proof
    cards = []
    for x in strip.centers:
        kind = reward_kind(frame, x, strip, rows, storage)
        if not kind:
            continue
        model, count, maker = quantity_proof(frame, x, strip, rows, storage, kind=kind)
        if not model or not count:
            continue
        amount = _trade_number(frame, rows, x, marks[x], strip.scale) if x in marks else None
        cards.append(Card(x, model, count, x in marks, amount, signature(frame, x, strip), maker, kind))
    return strip, tuple(cards)


def _best(cards, picker):
    ranked = []
    for card in cards:
        targets = picker.choices.get(card.kind)
        if card.red or not targets:
            continue
        rank = picker.rank(card.model, card.maker, card.kind)
        if rank < (1 if isinstance(targets, str) else len(targets)):
            ranked.append((rank, card.x))
    return min(ranked, default=None)


def _scroll(port, host, strip, direction):
    n = len(strip.centers)
    a, b = strip.gap(n - 2), strip.gap(max(0, n - 4))
    if direction == "left":
        a, b = b, a
    swipe = getattr(port, "swipe_dynamic_reward", None)
    try:
        if swipe:
            ok = swipe(a, b)
        else:
            ok = host and touch_swipe(host.context, a, b, 695, end_hold_ms=285,
                                      sleep=host.clock.sleep, pace_after_stall=True)
    except Stopped:
        raise
    except Exception:
        return False
    if ok and host is not None:
        host.gateway.foreign_input()
        host.clock.sleep(.60)
    return ok


def _select(state, port, host, now, strip, index):
    if index == now.facts.get("card"):
        return Press("选择", Effect.CONTINUE)
    if state.tap_attempts >= MAX_TAP_ATTEMPTS:
        return state.default()
    x, y = strip.centers[index], strip.y(50)
    overlay = capture_overlay(now.obs.frame)
    if overlay and overlay[0]-12 <= x <= overlay[2]+12 and overlay[1]-12 <= y <= overlay[3]+12:
        return state.default()
    tap = getattr(port, "tap_dynamic_reward", None)
    if tap:
        if not tap(x, y):
            return state.default()
    else:
        sent = host.gateway._send(lambda: host.tap(x, y), lambda: None)
        if sent.verdict is not Verdict.SENT:
            return state.default()
        host.clock.sleep(.45)
    state.tap_attempts += 1
    return Wait("dynamic_reward_card_tapped")


def _step(state, port, host, now, root):
    obs = now.obs
    if state.fallback or obs is None or obs.frame is None or root is None:
        return state.default()
    # Custom gestures bypass the named control, so defer any uncertain page to Gateway.
    if getattr(getattr(now, "risk", None), "level", Risk.CLEAR) is not Risk.CLEAR:
        return state.default()
    if state.last_seq == obs.seq:
        return state.retry()
    state.last_seq = obs.seq
    strip, cards = _visible(obs, root)
    if cards:
        cache_visible_rewards(obs.frame, strip, cards, host or port, state.picker)
    if not state.picker.choices:
        return state.default()
    if strip is None:
        return state.retry()
    best = _best(cards, state.picker)
    # Partial reads preserve the original center, never a compressed list index.
    if best and best[0] == 0:
        return _select(state, port, host, now, strip, strip.centers.index(best[1]))
    if len(cards) != len(strip.centers):
        return state.retry()
    action = state.book.update(cards, strip, state.picker)
    if type(action) is int and 0 <= action < len(cards):
        return _select(state, port, host, now, strip, action)
    if action in ("left", "right") and state.swipes < MAX_SWIPES and _scroll(port, host, strip, action):
        state.swipes += 1
        return Wait("dynamic_reward_scroll")
    if best:
        return _select(state, port, host, now, strip, strip.centers.index(best[1]))
    return state.default()


def claim_dynamic_reward(run, now):
    memo = getattr(run, "memo", None)
    state = getattr(memo, "_dynamic_reward_state", None)
    if now.facts.get("selected") is not None:
        if state is not None:
            memo._dynamic_reward_state = None
        return Press("确认", Effect.CONTINUE)
    port = getattr(memo, "port", None)
    if port is None:
        return Press("选择", Effect.CONTINUE)
    try:
        host = getattr(port, "host", None)
        root = getattr(host, "root", None) if host is not None else getattr(port, "root", None)
        if state is None:
            picker = getattr(port, "reward_picker", None)
            if picker is None:
                choices = (getattr(port, "selection_options", None) or {}).get("reward_choices")
                if root is None:
                    return Press("选择", Effect.CONTINUE)
                picker = CatalogPicker(root, choices, strict=False)
            state = memo._dynamic_reward_state = _State(picker)
        return _step(state, port, host, now, root)
    except Stopped:
        raise
    except Exception:
        # Optional catalogue, OCR and gesture failures leave the verified control available.
        if state is not None:
            state.fallback = True
        return Press("选择", Effect.CONTINUE)
