"""Verify a disputed wallet field between its currency icon and its top-up sign."""
from __future__ import annotations

from dataclasses import dataclass
import re
from unicodedata import bidirectional, category

from ..currency_guard import top_bar_currency_rois
from ..daily_event_screen import _green_cross
from ..mp_stats import parse_top_bar_currencies
from ..ocr_regions import verified_lines
from ..screen_risk import SPEND
from ..viewport import capture_overlay, layout_of_frame
from .closeup import NOISE
from .evidence import Risk, assess_risk
from .roi_contrast import enhanced


@dataclass(frozen=True)
class _Line:
    count: int
    icon_end: int
    plus: tuple[int, int, int, int]
    left: int
    top: int
    right: int
    bottom: int

    def crops(self):
        """Include all the ink, excluding both symbols, at two different margins."""
        h = self.bottom - self.top
        fields = []
        for dx, dy in ((round(h*.20), round(h*.15)), (round(h*.30), round(h*.25))):
            l, r = max(self.icon_end, self.left-dx), min(self.plus[0], self.right+dx)
            fields.append((l, self.top-dy, r-l, h+2*dy))
        return fields


def _components(mask, left, top):
    import cv2
    import numpy as np

    stats = cv2.connectedComponentsWithStats(mask.astype(np.uint8))[2]
    return [(left+int(x), top+int(y), int(w), int(h), int(n)) for x, y, w, h, n in stats[1:] if n >= 4]


def _line(frame, roi, *, coins):
    """Locate white digits independently of the amount reported by the OCR detector."""
    import cv2
    import numpy as np

    x, y, w, h = roi
    left = max(0, x-round(h*1.65))
    patch = frame[y:y+h, left:x+w+round(h*.35)]
    if not patch.size:
        return None
    b, g, r = (ch.astype(np.int16) for ch in cv2.split(patch))
    symbol = ((r > 175) & (g > 115) & (r > g+20) & (b < 100) if coins
              else (b >= 165) & (r <= 75) & (b-r >= 95))
    lime = (g > 175) & (r > 125) & (b < 100) & (g > r+12)
    icons = [(a, t, dw, dh) for a, t, dw, dh, n in _components(symbol, left, y)
             if .32*h <= dh <= .84*h and .7*dh <= dw <= 1.45*dh and n >= .3*dw*dh and a+dw <= x+h*.5]
    crosses = [box for box in _components(lime, left, y) if box[0] > x+w*.5 and _green_cross(frame, box[:4])]
    if len(icons) != 1 or len(crosses) != 1:
        return None
    ix, iy, iw, ih = icons[0]
    px, py, _, ph, _ = crosses[0]
    cy = iy+ih/2
    if abs(py+ph/2-cy) > ih*.3:
        return None
    white = (b > 155) & (g > 155) & (r > 155)
    digits = [(a, t, dw, dh) for a, t, dw, dh, _ in _components(white, left, y)
              if ix+iw <= a and a+dw <= px and dh >= ih*.5]
    if not digits or any(abs(t+dh/2-cy) > ih*.25 or dw > dh or dh > ih*1.10 for _, t, dw, dh in digits):
        return None
    return _Line(len(digits), ix+iw, crosses[0][:4], min(a for a, _, _, _ in digits), min(t for _, t, _, _ in digits),
                 max(a+dw for a, _, dw, _ in digits), max(t+dh for _, t, _, dh in digits))


def _agrees(text, word, line):
    """A clipped currency icon may add one leading glyph. It cannot explain any change inside the number."""
    if not re.fullmatch(r"[0-9]{1,3}(?:([.,])[0-9]{3}(?:\1[0-9]{3})*)?", text):
        return False
    if sum(c.isdigit() for c in text) != line.count:
        return False
    source = word.text
    if source.endswith(("+", "十")):
        source = source.removesuffix(source[-1])
    elif (category(source[-1]) in ("Pd", "Po") and bidirectional(source[-1]) != "ET"
          and word.x+word.width/2 >= line.plus[0]):
        source = source.removesuffix(source[-1])
    if source == text:
        return True
    if not (word.x-word.width/2 < line.icon_end and len(source) == len(text)+1 and source[1:] == text):
        return False
    # Only a single glyph entering from the icon edge. Never truncate or synthesize a missing digit.
    prefix = source[0]
    return (prefix.isascii() and prefix.isalnum() or category(prefix) == "So") and not SPEND.search(source)


def _cross_fragment(frame, line, fragment):
    """A sub-noise box entirely on the green sign still requires a fresh full-line proof."""
    if line is None or len(fragment.text) != 1 or fragment.score >= NOISE:
        return False
    x, y, w, h = line.plus
    l, t = round(fragment.x-fragment.width/2), round(fragment.y-fragment.height/2)
    r, b = round(l+fragment.width), round(t+fragment.height)
    if not (x <= fragment.x < x+w and y <= t < b <= y+h and line.right <= l < r <= x+w):
        return False
    patch = frame[t:b, l:r]
    return bool(patch.size and not (patch.min(axis=2) > 155).any())


def _review(obs, roi, words, raw, read_line, *, coins):
    x, _, _, h = roi
    line = _line(obs.frame, roi, coins=coins)
    word, *extra = sorted(words, key=lambda item: item.x)
    if extra and (len(extra) != 1 or not _cross_fragment(obs.frame, line, extra[0])):
        return None
    l, r = word.x-word.width/2, word.x+word.width/2
    digits = "".join(c for c in word.text if c.isdigit())
    if raw is not None and str(raw) != digits:
        return None
    if line is None:
        return None if l < x-h*.20 else raw
    if (not extra and raw is not None and len(digits) == line.count and line.icon_end <= l <= line.left
            and r >= line.right and re.fullmatch(r"[0-9][0-9,.]*[0-9+十]", word.text)):
        return raw
    if (not read_line or word.score < .80 or not obs.complete or obs.ocr_reused or obs.reused_from is not None
            or l > line.left or r < line.right or assess_risk(obs.rows, obs.frame).level != Risk.CLEAR
            or any(category(c) == "Sc" for c in obs.text)):
        return None
    rows = []

    def reread(roi):
        found = obs.read_digits(read_line, roi) or []
        rows.extend(found)
        return found

    lines = verified_lines(reread, line.crops())
    if not lines or lines[0] != lines[1] or not _agrees(lines[0], word, line):
        return None
    # Preserve the ordinary field position, icon and value checks on the independent rows.
    return parse_top_bar_currencies(rows, frame=obs.frame)["coins" if coins else "blue_tokens"]


def _dimmed_field(obs, roi, word, raw, read_line, *, coins):
    """Locate digits with a field-local reference and confirm them at two margins."""
    import numpy as np

    if (type(raw) is not int or word.score < .90 or not read_line or not obs.complete
            or obs.ocr_reused or obs.reused_from is not None
            or not re.fullmatch(r"[0-9]{1,3}(?:[.,][0-9]{3})*[+十]?", word.text)
            or "".join(c for c in word.text if c.isdigit()) != str(raw)):
        return None
    x, y, w, h = roi
    top = obs.frame[:y+h, :, :3]
    left, right = max(0, x-round(h*1.65)), min(top.shape[1], x+w+round(h*.35))
    sample = top[y:, left:right]
    if not sample.size:
        return None
    peak = np.percentile(sample, 99.5, axis=(0, 1))
    if peak.max() > 228:
        return None
    calibrated = top.copy()
    patch = enhanced(obs.frame, (left, y, right-left, h))
    if patch is None:
        if peak.min() < 115:
            return None
        patch = np.clip(sample.astype(np.float32) * (255.0 / peak), 0, 255).astype(np.uint8)
    calibrated[y:, left:right] = patch
    line = _line(calibrated, roi, coins=coins)
    if (not line or line.count != len(str(raw)) or word.x-word.width/2 > line.left
            or word.x+word.width/2 < line.right or line.left <= line.icon_end or line.right >= line.plus[0]):
        return None
    values = verified_lines(lambda area: obs.read_digits(read_line, area), line.crops())
    if values and values[0] == values[1] and _agrees(values[0], word, line):
        return raw
    return None


def verify_digits(obs, wallet, read_line):
    """Verify each field in this observation only. A missing value remains unknown without its own evidence."""
    if obs.frame is None or not hasattr(obs.frame, "shape") or getattr(obs.frame, "ndim", 0) != 3:
        return wallet
    layout = layout_of_frame(obs.frame)
    fields = top_bar_currency_rois(obs.frame, anchor="stretch" if layout.is_ultrawide else "right")
    result = dict(wallet)
    for key, name in (("coins", "coin_text"), ("blue_tokens", "blue_token_text")):
        if key == "blue_tokens" and layout.is_ultrawide:
            continue  # The stretched token field already has a separate suffix and icon proof.
        x, y, w, h = roi = fields[name]
        words = [word for word in obs.evidence.region((x, y, x+w, y+h), 0.) if re.search(r"\d", word.text)]
        if not words:
            continue
        if overlay := capture_overlay(obs.frame):
            l, t, r, b = overlay
            if x-h < r and x+w > l and y < b and y+h > t:
                return dict(blue_tokens=None, coins=None)
        raw = wallet.get(key)
        value = _review(obs, roi, words, raw, read_line, coins=key == "coins")
        if value is None and len(words) == 1 and assess_risk(obs.rows, obs.frame).level == Risk.CLEAR:
            value = _dimmed_field(obs, roi, words[0], raw, read_line, coins=key == "coins")
            if value is not None:
                result["wallet_rechecked"] = True
        if value is not None and (value != raw or len(words) > 1):
            result["wallet_rechecked"] = True
        result[key] = value
    return result
