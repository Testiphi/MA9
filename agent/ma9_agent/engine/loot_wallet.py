"""Recheck a clipped top-bar token suffix on the identified Daily Car Loot hub."""
from __future__ import annotations

import re

from ..currency_guard import top_bar_currency_rois
from ..mp_stats import parse_top_bar_currencies
from ..ocr_regions import verified_lines
from ..viewport import capture_overlay, layout_of_frame
from .evidence import Observation
from .page_rois import DEFAULT_ROI_PROVIDER


def _amounts(obs, roi):
    x, y, w, h = roi
    return [word for word in obs.evidence.region((x, y, x+w, y+h), 0.) if re.search(r"\d", word.text)]


def _suffix_fields(obs, word, blue, coin):
    """The atlas can cut through the plus sign at the right edge of its token slot."""
    x, y = round(word.x - word.width/2), round(word.y - word.height/2)
    w, h = round(word.width), round(word.height)
    if not (blue[0] <= x and blue[1] <= y and 16 <= h <= blue[3] and y+h <= blue[1]+blue[3]):
        return ()
    rects = DEFAULT_ROI_PROVIDER.rois_for("loot_hub", obs.frame)
    if not any(l <= x and t <= y and y+h <= b and 0 <= r-(x+w) <= 2 for l, t, r, b in rects):
        return ()
    # Use both the full projected field and the detected line's height. Stay clear of the coin slot.
    right = blue[0] + blue[2] + round(h*.10)
    second = x + w + round(h*.40)
    if not x+w < min(right, second) <= max(right, second) < coin[0]:
        return ()
    return tuple((x, y+pad, end-x, h-2*pad) for pad, end in ((round(h*.06), right), (round(h*.08), second)))


def hub_wallet(obs: Observation, wallet: dict, read_line, *, visible: bool) -> dict:
    """Two independent crops verify one observation only. Never splice balances across captures."""
    if not visible:  # Includes a trade-coin notice still covering the bottom of the hub.
        return dict(blue_tokens=None, coins=None)
    if not layout_of_frame(obs.frame).is_ultrawide:
        return wallet
    fields = top_bar_currency_rois(obs.frame, anchor="stretch")
    if overlay := capture_overlay(obs.frame):
        l, t, r, b = overlay
        if any(x < r and x+w > l and y < b and y+h > t for x, y, w, h in fields.values()):
            return dict(blue_tokens=None, coins=None)
    blue, coin = fields["blue_token_text"], fields["coin_text"]
    amounts, credits = _amounts(obs, blue), _amounts(obs, coin)
    if len(amounts) > 1 or len(credits) > 1:
        return dict(blue_tokens=None, coins=None)
    if (read_line is None or not obs.complete or obs.ocr_reused or wallet.get("coins") is None
            or wallet.get("blue_tokens") is not None or not amounts or not credits):
        return wallet
    word = amounts[0]
    match = re.fullmatch(r"([0-9]{1,3}(?:[,.][0-9]{3})+)-", word.text)
    if not match or word.score < .80 or credits[0].score < .80:
        return wallet
    rois = _suffix_fields(obs, word, blue, coin)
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
