"""Vehicle fuel evidence from card pills and the bottom of the detail page."""
from functools import partial
import re

import cv2
import numpy as np

from .screen_evidence import center, compact
from .viewport import REF_HEIGHT, REF_WIDTH, layout_of_frame

_BUCKET = r"[凶区囚回因図图田口☒×XQ]?"
_FRACTION = re.compile(_BUCKET + r"(\d+)[/／](\d+)", re.I)
_EMPTY = re.compile(_BUCKET + r"(?:--+|—+|\d{1,2}[:：]\d{2}(?:[:：]\d{2})?)", re.I)


def fuel_pair(text):
    """Preserve displayed counts, including the game's unsigned overflow."""
    token = "".join(str(text).split())
    if match := _FRACTION.fullmatch(token):
        current, tank = map(int, match.groups())
        if tank:
            return current, tank
    if _EMPTY.fullmatch(token) or re.search(r"回油|买油|购买燃油|加油|补油|燃油不足|REFILL", token, re.I):
        return 0, None
    return None, None


def merged_fraction(text):
    """Use only with independent visual proof of a slash inside a green pill."""
    token = re.sub("^" + _BUCKET, "", str(text).strip(), flags=re.I)
    if not token.isdecimal():
        return None
    choices = {(int(token[:i]), int(token[i+1:])) for i in range(1, len(token)-1)
               if token[i] == "1" and not token[i+1:].startswith("0")}
    return choices.pop() if len(choices) == 1 else None


def _pill_slash(frame, box):
    from .vehicle_screen import card_patch
    # Resampling can split a thin slash at the darker threshold used for digits.
    patch = card_patch(frame, box, 30, 188, 54, 28)
    if not patch.size:
        return False
    ink = (patch[:, :, 1] < 135).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    strokes = sorted((x, i) for i, (x, _, _, h, area) in enumerate(stats)
                     if i and h >= .35 * len(ink) and area >= 10)
    for _, i in strokes[1:-1]:
        y, x = np.where(labels == i)
        if x[y <= np.percentile(y, 25)].mean() - x[y >= np.percentile(y, 75)].mean() >= 2:
            return True
    return False


def card_fuel(ev, frame, box, read_num=None, reread_roi=None):
    """Only infer a missing slash when the pill itself shows the stroke."""
    from .vehicle_screen import card_patch, card_region, card_roi
    words = list(ev.region(card_region(box, 6, 177, 126, 224), 0))
    pairs = {fuel_pair(w.text) for w in words} - {(None, None)}
    pill = card_patch(frame, box, 12, 190, 68, 24)
    if not pill.size:
        return None
    b, g, r = np.moveaxis(pill[:, :, :3].astype(np.int16), 2, 0)
    green = ((g >= 175) & (r >= 105) & (b <= 115)).mean()
    pink = ((r >= 185) & (g <= 85) & (b <= 155) & (r-b >= 120)).mean()
    if len(pairs) > 1:
        return None
    if pairs:
        current, tank = pairs.pop()
        return (min(current, tank), tank) if tank else (current, tank)
    numbers = [w for w in words if re.search(r"\d", w.text)]
    if not numbers and green < .05 and pink >= .30:
        return 0, 0
    if len(numbers) > 1:
        return None
    roi = card_roi(box, 30, 183, 45, 35)
    local = (read_num(roi) if read_num else "") or ""
    if not local and reread_roi:
        x, y, w, h = roi
        words = list(ev.for_frame(reread_roi(roi) or (), frame).region((x, y, x+w, y+h), .90))
        if len(words) == 1:
            local = words[0].text
    direct = fuel_pair(local)
    observed = merged_fraction(numbers[0].text) if numbers else None
    if direct[0] is not None and (not numbers or observed == direct):
        return direct
    inferred = merged_fraction(local)
    if numbers and not observed or observed and inferred and observed != inferred:
        return None
    if green >= .35 and _pill_slash(frame, box):
        return observed or inferred
    return None


trial_fuel = card_fuel  # Compatibility with the trial picker.


def _pulsing(frame, start) -> bool:
    from .button_frames import play_pulse
    if start is None or play_pulse(frame, start.point):
        return start is not None
    x, y = start.point
    b, g, r = (frame[y - 15:y + 15, x - 54:x + 54, i].astype(float) for i in range(3))
    on_the_way = (b >= 26) & (b < 230) & (g >= 238) & (abs(r - 195 - (b - 18) * 60 / 237) <= 12)
    return bool(on_the_way.size and on_the_way.mean() >= .35)


def _detail_italic_fuel_rows(obs, seen, start, read_part) -> list:
    """Verify an italic-slash fuel fraction (e.g. ``7/7`` or ``7/8``) via pixel slant + local crop."""
    from .detail_fuel_italic import detail_italic_fuel_rows
    read_roi = partial(read_part, obs.frame) if read_part is not None else None
    return detail_italic_fuel_rows(obs.frame, obs.rows, seen, read_roi, pulse=_pulsing(obs.frame, start))


def _relative(x, y, u, v):
    return round(x*REF_WIDTH), round(y*REF_HEIGHT), round(u*REF_WIDTH), round(v*REF_HEIGHT)


def _fuel(obs, seen, start, images, read_part) -> list:
    from .daily_event_screen import match as art
    from .daily_start_label import blocked_fuel_rows
    from .mp_classic_screen import detail_fuel_rows
    if seen.blocked_reason or (start and not seen.play_button_text):
        return blocked_fuel_rows(obs, layout_of_frame(obs.frame), read_part)
    if images and art(obs.frame, images / "daily_loot", "full6", layout_of_frame(obs.frame).bounds_ltrb_to_canvas(
            _relative(.3906, .875, .4648, .9667), "center", v_anchor="bottom"), .993):
        box = layout_of_frame(obs.frame).roi_xywh_to_canvas(_relative(.4055, .8986, .0406, .0458), "center", v_anchor="bottom")
        return [dict(text="6/6", confidence=1.0, box=list(box))]
    rows = detail_fuel_rows(obs.frame, obs.rows, partial(read_part, obs.frame), detail=seen,
                            pulse=_pulsing(obs.frame, start)) if read_part else []
    return rows or _detail_italic_fuel_rows(obs, seen, start, read_part)


def _detail_status_rows(rows, frame):
    """Exclude only the host's round-status text from the local PLAY check."""
    layout = layout_of_frame(frame)
    bounds = layout.bounds_ltrb_to_canvas(_relative(.0938, 0, .3555, .0556), "left", v_anchor="top")
    def in_strip(row):
        pt = center(row.get("box"), max_width=layout.canvas_width, max_height=layout.canvas_height)
        return pt and bounds[0] <= pt[0] < bounds[2] and bounds[1] <= pt[1] < bounds[3]
    if not any(in_strip(r) and re.fullmatch(r"第\d+局[·.]*", compact(r["text"])) for r in rows):
        return rows
    return tuple(r for r in rows if not (in_strip(r) and re.fullmatch(
        r"未?能确认(?:任务安全完成[，,]?(?:请核对)?)?", compact(r["text"]))))
