"""Recheck a clipped token field on the loot hub or a car detail page."""
from __future__ import annotations

import re
from unicodedata import bidirectional, category

from ..currency_guard import top_bar_currency_rois
from ..daily_event_screen import _green_cross
from ..mp_stats import _scan_top_bar_for_anchor, parse_top_bar_currencies, top_bar_read
from ..ocr_regions import verified_lines
from ..screen_risk import SPEND
from ..viewport import capture_overlay, layout_of_frame
from .evidence import Observation, Risk, assess_risk
from .wallet_digits import verify_digits


def _amounts(obs, roi):
    x, y, w, h = roi
    return [word for word in obs.evidence.region((x, y, x+w, y+h), 0.) if re.search(r"\d", word.text)]


def _suffix_fields(word, blue, coin):
    """Expand the whole line, even when OCR split the cropped plus into a separate glyph."""
    x, y = round(word.x - word.width/2), round(word.y - word.height/2)
    w, h = round(word.width), round(word.height)
    left, top, width, height = blue
    if not (left <= x and top <= y and 16 <= h <= height and y+h <= top+height):
        return ()
    if abs(x+w - (left+width)) > height*.55:
        return ()
    # A tight detector box omits the margins around the digits. Rebuild them from the field height.
    start = max(left, x - max(0, round((height*.82-h)/2)))
    end = max(left+width, x+w+round(height*.32))
    padded = end + round(height*.10)
    if padded >= coin[0]:
        return ()
    return ((start, top+round(height*.20), padded-start, round(height*.72)),
            (start, top+round(height*.22), end-start, round(height*.68)))


def _punctuation(text):
    """Single punctuation stroke, excluding currency, percentages and other numeric terminators."""
    return len(text) == 1 and category(text) in ("Pd", "Po") and bidirectional(text) != "ET"


def _ambiguous_amount(obs, word, blue, coin, rois):
    """An intact grouped integer with a single punctuation mark where the top-up sign belongs."""
    match = re.fullmatch(r"([0-9]{1,3}([,.])[0-9]{3}(?:\2[0-9]{3})*)(.)", word.text)
    if not rois or not match or not _punctuation(match[3]):
        return None
    if assess_risk(obs.rows, obs.frame).level != Risk.CLEAR or any(category(c) == "Sc" for c in obs.text):
        return None
    x, y, _, h = blue
    if len(_amounts(obs, (x, y, coin[0]-x, h))) != 1:
        return None  # Even a weak second number in the gutter disputes the amount.
    right = max(l+w for l, _, w, _ in rois)
    pieces = [w for w in obs.evidence.region((x, y, right, y+h), 0.) if w is not word]
    # Original clipped dash, sometimes split into a second tiny stroke by the detector.
    if match[3] == "-" and (not pieces or len(pieces) == 1 and _punctuation(pieces[0].text)
                            and max(pieces[0].width, pieces[0].height) < word.height/2):
        return match[1]
    if len(pieces) != 1:
        return None
    # The separate OCR glyph only locates the actual cross. Never infer a sign from its text.
    glyph = pieces[0]
    if (len(glyph.text) != 1 or glyph.text.isdigit() or SPEND.search(match[1] + glyph.text)
            or abs(glyph.y - word.y) > word.height*.3
            or not 0 <= glyph.x - (word.x + word.width/2) <= word.height*.75):
        return None
    left, top = round(glyph.x-glyph.width/2), round(glyph.y-glyph.height/2)
    if not all(l <= left and t <= top and left+glyph.width <= l+w and top+glyph.height <= t+h
               for l, t, w, h in rois):
        return None
    return match[1] if _green_cross(obs.frame, (left, top, glyph.width, glyph.height)) else None


def hub_wallet(obs: Observation, wallet: dict, read_line, *, visible: bool) -> dict:
    if not visible:  # Includes a trade-coin notice still covering the bottom of the hub.
        return dict(blue_tokens=None, coins=None)
    return verified_wallet(obs, wallet, read_line)


def _wallet_proofs(_obs):
    return {}


def page_wallet(obs: Observation, wallet: dict, read_line=None, *, visible=True) -> dict:
    """One accounting read per observation, shared by overlapping menu and page readers."""
    if not visible:
        return dict(blue_tokens=None, coins=None)
    proofs = obs.once(_wallet_proofs)
    key = (read_line, wallet.get("blue_tokens"), wallet.get("coins"))
    if key not in proofs:
        checked = verified_wallet(obs, wallet, read_line)
        if any(checked.get(k) is not None for k in ("blue_tokens", "coins")):
            original = checked
            checked = verify_digits(obs, checked, read_line)
            if (layout_of_frame(obs.frame).is_ultrawide and original.get("coins") is None
                    and checked.get("coins") is not None and checked.get("blue_tokens") is not None):
                # Wide digit recovery only inspects the stretched coin box.
                same = _scan_top_bar_for_anchor(obs.rows, obs.frame, "stretch")
                if same["blue_tokens"] != checked["blue_tokens"]:
                    checked = dict(blue_tokens=None, coins=None)
        proofs[key] = checked
    return dict(proofs[key])


def verified_wallet(obs: Observation, wallet: dict, read_line) -> dict:
    """Two independent crops verify one observation only. Never splice balances across captures."""
    if not layout_of_frame(obs.frame).is_ultrawide:
        return wallet
    # Re-evaluate both projections on the original observation even if a caller
    # supplied a partial right-aligned wallet. Never reuse a value from another read.
    anchor, measured = top_bar_read(obs.rows, obs.frame, layout_of_frame(obs.frame))
    if anchor is None:
        return measured
    wallet = dict(wallet, **measured)
    # Ambiguous suffix repair is calibrated only for the stretched text slots.
    fields = top_bar_currency_rois(obs.frame, anchor="stretch")
    if overlay := capture_overlay(obs.frame):
        l, t, r, b = overlay
        # A safe inset may move the token suffix into the space between the two text fields.
        active = top_bar_currency_rois(obs.frame, anchor=anchor)
        start, end = fields["blue_token_icon"][0], sum(active["coin_text"][::2])
        if start < r and end > l and any(y < b and y+h > t for _, y, _, h in fields.values()):
            return dict(blue_tokens=None, coins=None)
    blue, coin = fields["blue_token_text"], fields["coin_text"]
    amounts, credits = _amounts(obs, blue), _amounts(obs, coin)
    if len(amounts) > 1 or len(credits) > 1:
        return dict(blue_tokens=None, coins=None)
    if amounts and amounts[0].x - amounts[0].width/2 > blue[0] + blue[2]/2:
        # An isolated tail plus a top-up icon also parses as a complete small balance.
        # A genuine short value must repeat when the blank leading half is included.
        x, y, w, h = blue
        fields = (blue, (x, y+round(h*.10), w+round(h*.12), round(h*.85)))
        whole = verified_lines(lambda roi: read_line(obs.frame, roi), fields) if read_line else None
        if not whole or any(value != amounts[0].text for value in whole):
            return dict(wallet, blue_tokens=None)
    if (read_line is None or not obs.complete or obs.ocr_reused or wallet.get("coins") is None
            or wallet.get("blue_tokens") is not None or not amounts or not credits):
        return wallet
    word = amounts[0]
    if word.score < .80 or credits[0].score < .80:
        return wallet
    rois = _suffix_fields(word, blue, coin)
    amount = _ambiguous_amount(obs, word, blue, coin, rois)
    if not amount:
        return wallet
    rows = []

    def reread(roi):
        found = read_line(obs.frame, roi) or []
        rows.extend(found)
        return found

    checked = verified_lines(reread, rois)
    if not checked or any(text != amount + "+" for text in checked):
        return wallet
    # Keep every original row and apply the normal icon, range, grouping and location checks.
    confirmed = parse_top_bar_currencies((*obs.rows, *rows), frame=obs.frame)
    if confirmed["blue_tokens"] is None or confirmed["coins"] != wallet["coins"]:
        return wallet
    return dict(confirmed, wallet_rechecked=True)


def reconcile_loot_coins(memo, before, after, coins):
    """The animation may have stopped mid-count. Never attribute a passive award to driving."""
    base = memo.result.get("offer_base") or memo.result.get("base_coins")
    confirm = getattr(getattr(memo, "port", None), "confirm_loot_return", None)
    if callable(confirm):
        fresh = confirm(after, base)
        if isinstance(fresh, tuple):
            memo.result["rechecked_after"] = after = fresh
    if type(base) is int and 0 < base <= 20_000:
        return base
    awards = getattr(memo, "passive_awards", None)
    if (awards and awards[1] == 0 and not getattr(memo, "awards_uncertain", True)
            and before and after and all(type(n) is int and n >= 0 for n in (*before, *after))
            and after[0] - before[0] == awards[0]):
        delta = after[1] - before[1]
        # A one-unit discrepancy can carry over from a prior uncertain wallet.
        # It does not establish that the reward was still counting up.
        if 0 < delta <= 20_000 and (coins is None or (type(coins) is int and 0 <= coins < delta - 1)):
            return delta
    return coins
