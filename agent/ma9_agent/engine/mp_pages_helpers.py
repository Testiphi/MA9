"""Independent badge checks for a free start on the shared car detail page."""
from pathlib import Path
import re

from ..currency_guard import has_blue_token_pixels
from ..daily_event_screen import _scaled_template
from ..screen_evidence import compact, confidence, only
from ..viewport import capture_overlay
from .menu_evidence import navigation_modal


def _zero_digit(frame, images: Path, peak) -> bool:
    """Check the digit at the scale and offset of the badge. Its ticket icon alone is ambiguous."""
    import cv2

    x, y, width, height = peak.box
    template = _scaled_template(images / "daily_loot", "start_zero", peak.scale)
    left = round(width * .66)
    digit = frame[y:y + height, x + left:x + width]
    expected = template[:, left:]
    if digit.shape != expected.shape or not digit.size:
        return False
    gray = cv2.cvtColor(digit, cv2.COLOR_BGR2GRAY)
    model = cv2.cvtColor(expected, cv2.COLOR_BGR2GRAY)
    # A zero has one enclosed counter. Bright sweeps and missing ink must wait for a new frame.
    if gray.std() < 26 or cv2.matchTemplate(gray, model, cv2.TM_CCOEFF_NORMED).item() < .89:
        return False
    _, ink = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    contours, links = cv2.findContours(ink, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    holes = [c for i, c in enumerate(contours) if links[0, i, 3] >= 0 and cv2.contourArea(c) > ink.size*.035]
    return len(holes) == 1 and cv2.matchTemplate(digit, expected, cv2.TM_CCOEFF_NORMED).item() >= .89


def _zero_fields(frame, peak, read_line):
    """Independently read the label and ticket digit, using the measured badge scale."""
    x, y, w, h = peak.box
    label = (x-round(.94*w), y+round(.12*h), round(.94*w), round(.72*h))
    number = (x+round(.66*w), y+round(.20*h), round(.32*w), round(.51*h))
    if not read_line:
        return True  # Reader-less catalogs describe clean offline reference images only.
    word = only(read_line(frame, label) or ())
    if not word or confidence(word) < .90 or compact(word.get("text")) != "开始":
        return False
    try:
        digit = only(read_line(frame, number, model="english_v4") or ())
    except TypeError:
        digit = only(read_line(frame, number) or ())
    return bool(digit and compact(digit.get("text")) == "0" and confidence(digit) >= .85
                and tuple(digit.get("box") or ()) == number and tuple(word.get("box") or ()) == label)


def _zero_safe(obs, peak):
    if obs.once(navigation_modal):
        return False
    x, y, w, h = peak.box
    left, top = x-round(1.8*w), y-round(.25*h)
    right, bottom = x+round(1.85*w), y+round(1.25*h)
    if (box := capture_overlay(obs.frame)) and box[0] < right and box[2] > left and box[1] < bottom and box[3] > top:
        return False
    if any(re.search(r"[1-9¥￥$€£]|广告|支付|消耗|购买|蓝币", word.text)
           for word in obs.evidence.region((left, top, right, bottom), 0)):
        return False
    return not has_blue_token_pixels(obs.frame, (left, top, right-left, bottom-top),
                                     step_x=3, step_y=3, min_hits=5)[0]
