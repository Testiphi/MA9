"""Read complete star rows in saved garage cards. Never establish car identity here."""

from base64 import b64encode

import cv2
import numpy as np


def _template():
    mask = np.zeros((19, 19), np.float32)
    points = [[9, 2], [11, 7], [17, 7], [12, 11], [14, 16],
              [9, 13], [4, 16], [6, 11], [1, 7], [7, 7]]
    cv2.fillPoly(mask, [np.array(points)], 1)
    return cv2.GaussianBlur(mask, (5, 5), 1.1)


STAR = _template()
_MIN_STAR_MATCH = .83


def _stopwatch():
    mask = np.zeros((23, 21), np.float32)
    cv2.circle(mask, (10, 13), 7, 1, 2)
    cv2.ellipse(mask, (10, 13), (6, 6), 0, 270, 360, 1, -1)
    cv2.rectangle(mask, (8, 3), (12, 6), 1, -1)
    return cv2.GaussianBlur(mask, (3, 3), .8)


_STOPWATCH = _stopwatch()


def read_band(band):
    """Match the full row, including grey slots. Reject banners and partial rows."""
    if band.shape != (28, 119, 3):
        return None
    green = band[:, :, 1].astype(np.float32)
    response = cv2.matchTemplate(green, STAR, cv2.TM_CCOEFF_NORMED)
    lit = total = 0
    for i in range(6):
        x = round(15 + i * 16.6)
        _, confidence, _, (dx, dy) = cv2.minMaxLoc(response[2:10, x-12:x-5])
        if confidence < _MIN_STAR_MATCH:
            if np.ptp(green[6:23, x-6:109]) > 32:
                return None
            break
        cx, cy = x + dx - 3, 11 + dy
        b, g, r = np.mean(band[cy-2:cy+3, cx-2:cx+3], axis=(0, 1))
        if r > 216 and g > 184 and r - b > 75:
            if total != lit:
                return None
            lit += 1
        elif not (75 < g < 155 and max(b, g, r) - min(b, g, r) < 34):
            return None
        total += 1
    return (lit, total) if lit and total >= 3 else None


def _cover_state(card):
    state = card.get("explicit_state")
    if state == "normal" and not card.get("explicit_flags"):
        return "countdown"
    if state == "upgrade_ready" and card.get("explicit_flags") == ["upgrade_ready"]:
        return "upgrade_ready"


def _colour(b, g, r, label):
    if label == "countdown":
        return (170 <= r) & (r < 236) & (37 <= b) & (b <= 104) & (g < 41)
    if label == "upgrade_ready":
        return (r >= 210) & (g >= 152) & (b < 42) & (r - g >= 34)


def possible_banner(header):
    """Cheap OCR scheduling hint only. It can never authorize a visit or a rating hint."""
    if header.shape != (28, 200, 3) or read_band(header[:, :119]):
        return False
    b, g, r = cv2.split(header[2:24, 3:169].astype(np.int16))
    return any(_colour(b, g, r, label).mean() >= .65 for label in ("countdown", "upgrade_ready"))


def _banner(header, card):
    """Only known masks over the entire row. R cards and gold cards also have coloured headers."""
    return _ribbon_pixels(header, _cover_state(card))


def upgrade_ribbon_pixels(header):
    """Text disambiguation only. This alone cannot prove a cover or an owned car."""
    return _ribbon_pixels(header, "upgrade_ready") == "upgrade_ready"


def _ribbon_pixels(header, label):
    if header.shape != (28, 200, 3):
        return None
    b, g, r = cv2.split(header.astype(np.int16))
    background = _colour(b, g, r, label)
    if background is None:
        return None
    # The sloping end of the ribbon is well to the right of the sixth star.
    if background[2:24, 3:169].mean() < .65:
        return None
    tip = background[3:24, 156:].sum(axis=1) + 156
    if np.max(np.abs(tip + np.arange(3, 24) - 198)) > 3:
        return None
    if label == "countdown":
        response = cv2.matchTemplate(g[:, :34].astype(np.float32), _STOPWATCH, cv2.TM_CCOEFF_NORMED)
        if response[:3, 4:9].max() < .80:
            return None
        ink = (g > 100) & (b > 116) & (r > 180)
        spans = ((30, 65), (65, 101), (101, 133))
    else:
        # Same-card OCR already found the upgrade message. Check its printed position too.
        ink = (r < 161) & (g < 125) & (b < 46)
        spans = ((50, 74), (74, 97), (97, 120))
    if not all(.12 <= ink[3:24, left:right].mean() <= .45 for left, right in spans):
        return None
    # An animation can expose just one star. This is neither a readable
    # whole row nor a proven cover, even with a positive timer/upgrade cue.
    shapes = cv2.matchTemplate(g[:, :119].astype(np.float32), STAR, cv2.TM_CCOEFF_NORMED)
    if shapes[2:10].max() >= _MIN_STAR_MATCH:
        return None
    return label


def _fits_frame(box, minimum_width):
    if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(type(v) is int for v in box):
        return False
    x, y, w, h = box
    return x >= 0 and y >= 0 and w >= minimum_width and h >= 28 and x+w <= 1280 and y+h <= 720


def observe_stars(image, card):
    """Return either a visible row, a positively identified cover, or neither."""
    if (image.shape != (720, 1280, 3) or card.get("owned") != "owned"
            or card.get("conflicts") or card.get("geometry_uncertain") or card.get("out_of_bounds")
            or not isinstance(card.get("clipped", {}), dict) or any(card.get("clipped", {}).values())):
        return None, None
    if not _fits_frame(card.get("card"), 119):
        return None, None
    x, y, w, _ = card["card"]
    header = image[y:y+28, x:x+min(200, w)]
    pair = read_band(header[:, :119])
    if pair:
        return pair, None
    return None, _banner(header, card)


def observe_band(image, card):
    return observe_stars(image, card)[0]


def confirmed_cover(observation):
    """Check the bound cover and its independent state on the same card."""
    raw = observation["raw"]
    kind = observation.get("star_occlusion")
    if ("star_band" in observation or raw.get("owned") != "owned" or raw.get("stars") is not None
            or not _fits_frame(raw.get("card"), 200) or raw["card"] != observation["source"].get("card")):
        return None
    if kind == _cover_state(raw):
        return kind


def valid_pair(pair):
    return (isinstance(pair, (list, tuple)) and len(pair) == 2
            and all(type(value) is int for value in pair)
            and 1 <= pair[0] <= pair[1] and 3 <= pair[1] <= 6)


class StarPreviews:
    """Keep up to two small local review strips per reading, never whole screenshots."""

    def __init__(self):
        self.samples = {}

    def record(self, image, observation):
        src = observation["source"]
        x, y = src["card"][:2]
        self._record(observation, observation["star_band"], src["native_job_id"], image[y:y+28, x:x+119])

    def record_detail(self, image, observation):
        proof = observation["detail_star"]
        self._record(observation, proof["stars"], proof["source"]["native_job_id"], detail_band(image))

    def _record(self, observation, stars, job, band):
        src = observation["source"]
        key = (src["scan_id"], observation["vehicle_id"], *stars)
        samples = self.samples.setdefault(key, {})
        if len(samples) < 2 and job not in samples:
            samples[job] = (src, band.copy())

    def attach(self, row, profile):
        if "starCandidate" not in row or not row["confirmed"]:
            return
        key = (profile["scan_id"], row["id"], row["starCandidate"], row["cap"])
        samples = self.samples.get(key, {})
        sources = [o["source"] for o in profile["vehicles"][row["id"]]["observations"]]
        if len(samples) != 2 or any(src not in sources for src, _ in samples.values()):
            return
        row["bands"] = ["data:image/png;base64," + b64encode(cv2.imencode(".png", strip)[1]).decode("ascii")
                        for _, strip in samples.values()]


def detail_band(image):
    return image[82:110, 168:313]
