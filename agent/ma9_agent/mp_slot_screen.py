"""Geometry and negative evidence specific to the MP1 owned vehicle grid at 720p."""
from __future__ import annotations

import hashlib
import re


from .car_slots import stationary
from .models import League
from .mp_card_screen import is_owned_filter_enabled_visual, is_blueprint_modal_open
from .mp_classic_screen import selected_league
from .screen_evidence import Evidence, center, compact, only
from .screen_risk import SPEND, price_near, risk_words, spend_text, store_grid


def _elite_shield(frame, rows):
    from .common_popups import is_modal_top_bar_dimmed
    from .currency_guard import is_forbidden_purchase_visual

    token = only(r for r in rows if SPEND.search(compact(r.get("text")).upper()))
    if not token or compact(token["text"]) != "¥" or price_near(rows, token):
        return None
    pt = center(token.get("box"))
    if not pt or abs(pt[0]-892) > 5 or abs(pt[1]-106) > 5 or max(token["box"][2:]) > 29:
        return None
    # Exact 43x40 inactive elite badge, including the entire suspected glyph
    # and its border. An overlay, theme change, or one changed pixel vetoes it.
    if hashlib.sha256(frame[86:126, 871:914].tobytes()).hexdigest() != (
            "2b905867bd44f3e296a4e65b5734eea2326aee34b972569bdd995fefd397760d"):
        return None
    rest = [r for r in rows if r is not token]
    evidence = Evidence.read(rest)
    if (selected_league(frame) is None or not is_owned_filter_enabled_visual(frame)
            or not evidence.unique((80, 60, 330, 124), {"车辆选择"}, .90)
            or "选择参与此赛事的车辆" not in evidence.all_text
            or any(re.search("[0-9]", w.text) for w in evidence.region((765, 68, 1015, 146), 0))
            or risk_words(rest) or SPEND.search(spend_text(rest)) or store_grid(rows)
            or re.search("确认|确定|取消|是否|价格|售价|兑换|CONFIRM|CANCEL|PRICE", evidence.all_text)
            or is_modal_top_bar_dimmed(frame) or is_blueprint_modal_open(frame, bgr=True)
            or is_forbidden_purchase_visual(frame)):
        return None
    return rest


def position_rows(frame, rows, previous, previous_rows):
    """Only for a navigation gesture on an unchanged list. Never used on detail or at Start."""
    if previous is None or not stationary(previous, frame):
        return rows
    shield = _elite_shield(frame, rows)
    if shield and _elite_shield(previous, previous_rows) and selected_league(frame) == selected_league(previous):
        return shield
    return rows


# MPCN renders two rows per column, a wider gap between adjacent leagues
# and, occasionally, an empty lower cell at the end of a league.
PITCH = 463
GAP = 128
FIRST = 210
BADGE_OFFSET = 69


def _gutter(frame, x):
    return 32 <= x <= 1248 and all(
        (frame[y:b, x-30:x+31].max(axis=2) < 130).mean() > .92
        for y, b in ((231, 359), (478, 645)))


def league_markers(frame, rows):
    labels = {tier.label: tier for tier in League}
    return [(labels[w.text], round(w.x)) for w in Evidence.read(rows).region((30, 392, 1250, 442), .60)
            if w.text in labels and _gutter(frame, round(w.x))]


def classic_origin(frame, view, rows, tier):
    """Read the current divider, not the first car from the preceding league."""
    if not is_owned_filter_enabled_visual(frame) or selected_league(frame) != tier:
        return None
    x = only(x for t, x in league_markers(frame, rows) if t == tier and 74 <= x <= 720)
    if x is None:
        return None
    cards = [c for c in view["cards"] if c.fully_visible and abs(c.box[0]-x-BADGE_OFFSET) <= 7]
    if not cards or len({c.box[1] for c in cards}) != len(cards):
        return None
    return min(c.box[0] for c in cards)


def measured_columns(frame, rows, tier, offset):
    """Only the next physical divider can measure a span in a forward pass."""
    if tier == League.LEGEND:
        return None
    x = only(x for t, x in league_markers(frame, rows) if t == tier+1)
    if x is None:
        return None
    width = x + BADGE_OFFSET + offset - FIRST - GAP
    cols = round(width/PITCH)
    if 0 < cols <= 100 and abs(width - cols*PITCH) <= 9:
        return cols


def validated_view(frame, view, rows, tier, offset):
    # Dotted line detectors can see dark gaps in the final empty cell. Only
    # accept a divider with a real background channel down both card rows.
    dividers = {x for x in view["dividers"] if _gutter(frame, x)}
    for t, x in league_markers(frame, rows):
        if t != tier or abs(x+BADGE_OFFSET-(FIRST-offset)) > 10:
            dividers.add(x)
    return dict(view, dividers=sorted(dividers))


def reverse_shorter(tier, ordinal, columns):
    """Compare measured drag counts. On ties prefer the directly verifiable start."""
    if tier == League.LEGEND or not columns or not 1 <= ordinal <= columns*2:
        return False
    col = (ordinal-1)//2
    forward = max(0, FIRST + col * PITCH - 814)
    backward = (columns-col) * PITCH + GAP - FIRST + 16
    # A long overlapping drag advances about 870px. This estimate chooses
    # a direction only. The two camera strips determine every actual offset.
    return (backward + 869)//870 < (forward + 869)//870


def last_column(frame, view, offset, columns):
    """Verify parity at the tail before converting a user-provided total."""
    x = FIRST + (columns-1) * PITCH - offset
    if not 2 <= x <= 818:
        return None
    cards = {c.box[1] for c in view["cards"] if c.fully_visible and abs(c.box[0]-x) <= 7}
    if 195 not in cards:
        return None
    if 432 in cards:
        return 2*columns
    if (frame[460:642, x+30:x+418].max(axis=2) < 130).mean() > .98:
        return 2*columns-1
