"""Verify the prize display for one previously witnessed daily ranking."""
from __future__ import annotations

from dataclasses import replace
import re

from .. import daily_event_screen as screen
from ..mp_event_rewards import CREDIT_ART
from ..screen_evidence import only
from ..viewport import action_layout
from ..vision import AmbiguousTemplate, match_template
from .evidence import Control, PageRead
from .rank_claim_hub import _clear
from .receipt_mixed import single_continue


def _art(frame, directory, name, bounds, minimum, *, vertical="center"):
    layout = action_layout(frame)
    l, t, r, b = layout.bounds_ltrb_to_canvas(bounds, "center", v_anchor=vertical)
    return screen.template_peak(frame, directory, name, (l, t, r, b), unique_above=minimum)


def _marks(obs, images, layout):
    greeting = obs.word({"恭喜", "恭喜!"}, (510, 22, 770, 68), anchor="center", threshold=.80)
    heading = obs.word("你获得了这些奖励", (469, 64, 811, 140), anchor="center", threshold=.90)
    label = obs.word("继续", (1020, 610, 1270, 714), anchor="right", v_anchor="bottom", threshold=.90)
    if not (greeting and heading and label):
        return None
    footer = layout.bounds_ltrb_to_canvas((1020, 610, 1270, 714), "right", v_anchor="bottom")
    hit = screen.template_peak(obs.frame, images / "daily_loot", "prize_next", footer, unique_above=.93)
    title = _art(obs.frame, images / "daily_loot", "prize", (470, 0, 820, 135), .91, vertical="top")
    if not title or title.score < .91 or not hit or hit.score < .93:
        return None
    if abs(hit.center[0] - label.x) > 25 or abs(hit.center[1] - label.y) > 12:
        return None
    button = Control("继续", label.point, (round(label.width)+24, round(label.height)+16))
    return (greeting, heading, label), button


def _card(obs, layout, title, value, x):
    """Recognize just one card and bind the caption's amount to the same column."""
    name_bounds = layout.bounds_ltrb_to_canvas((x+24, 205, x+147, 278), "center", v_anchor="center")
    value_bounds = layout.bounds_ltrb_to_canvas((x-94, 431, x+100, 516), "center", v_anchor="center")
    label = only(obs.evidence.region(name_bounds, 0))
    amount = only(obs.evidence.region(value_bounds, 0))
    if not label or label.text != title or label.score < .85 or not amount or amount.score < .83:
        return None
    if value is not None and amount.text != value:
        return None
    if value is None and not re.fullmatch(r"[xX×][1-9]\d?", amount.text):
        return None
    return label, amount


def _contents(obs, images, layout, prize):
    second = "金币" if prize.coins else prize.pack
    slots = ((258, 660), (660, 258)) if second else ((640, None), (660, None), (258, None))
    for tx, other_x in slots:
        token = _card(obs, layout, "蓝币", str(prize.tokens), tx)
        if not token:
            continue
        art = _art(obs.frame, images / "daily_events", "award_token", (tx-110, 251, tx+110, 442), .94)
        if not art or art.score < .94:
            continue
        if second is None:
            return token
        other = _card(obs, layout, second, f"{prize.coins:,}" if prize.coins else None, other_x)
        if other is None:
            continue
        if prize.coins:
            roi = layout.roi_xywh_to_canvas((other_x-110, 251, 220, 191), "center", v_anchor="center")
            if not match_template(obs.frame, images, CREDIT_ART[0], roi, .90, digest=CREDIT_ART[1], unique=True)[0]:
                continue
        return token + other
    return None


def rank_claim_receipt(obs, *, images, prize):
    if (prize is None or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or not obs.has("你获得了这些奖励", "恭喜", "继续")
            or len(obs.rows) != len(obs.evidence.words) or not (layout := action_layout(obs.frame))):
        return None
    try:
        marks = _marks(obs, images, layout)
        cards = _contents(obs, images, layout, prize) if marks else None
    except (AmbiguousTemplate, OSError, ValueError):
        return None
    if not marks or not cards:
        return None
    labels, button = marks
    if any(w not in (*labels, *cards) and w.text != "M9" for w in obs.evidence.words):
        return None
    explained = tuple(r for r, w in zip(obs.rows, obs.evidence.words) if w is cards[0])
    # A trailing + belongs to the verified hunt-pack name, not a second action.
    action_obs = obs
    if prize.pack and prize.pack.endswith("+"):
        action_obs = replace(obs, rows=tuple(r for r, w in zip(obs.rows, obs.evidence.words) if w is not cards[2]))
    if len(explained) != 1 or not _clear(obs, explained) or not single_continue(action_obs, button):
        return None
    return PageRead((prize, button.point), controls={"rank_continue": button}, explained=explained)
