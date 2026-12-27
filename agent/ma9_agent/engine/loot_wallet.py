"""Recheck a clipped token field on the loot hub or a car detail page."""
from __future__ import annotations

import re

from ..currency_guard import top_bar_currency_rois
from ..mp_stats import parse_top_bar_currencies
from ..ocr_regions import verified_lines
from ..viewport import capture_overlay, layout_of_frame
from .evidence import Observation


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


def hub_wallet(obs: Observation, wallet: dict, read_line, *, visible: bool) -> dict:
    if not visible:  # Includes a trade-coin notice still covering the bottom of the hub.
        return dict(blue_tokens=None, coins=None)
    return verified_wallet(obs, wallet, read_line)


def verified_wallet(obs: Observation, wallet: dict, read_line) -> dict:
    """Two independent crops verify one observation only. Never splice balances across captures."""
    if not layout_of_frame(obs.frame).is_ultrawide:
        return wallet
    fields = top_bar_currency_rois(obs.frame, anchor="stretch")
    if overlay := capture_overlay(obs.frame):
        l, t, r, b = overlay
        # A safe inset may move the token suffix into the space between the two text fields.
        start, end = fields["blue_token_icon"][0], sum(fields["coin_text"][::2])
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
    match = re.fullmatch(r"([0-9]{1,3}(?:[,.][0-9]{3})+)-", word.text)
    if not match or word.score < .80 or credits[0].score < .80:
        return wallet
    rois = _suffix_fields(word, blue, coin)
    rows = []

    def reread(roi):
        found = read_line(obs.frame, roi) or []
        rows.extend(found)
        return found

    checked = verified_lines(reread, rois)
    if not checked or any(text != match[1] + "+" for text in checked):
        return wallet
    # Keep every original row and apply the normal icon, range, grouping and location checks.
    confirmed = parse_top_bar_currencies((*obs.rows, *rows), frame=obs.frame)
    if confirmed["blue_tokens"] is None or confirmed["coins"] != wallet["coins"]:
        return wallet
    return dict(confirmed, wallet_rechecked=True)
