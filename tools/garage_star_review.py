"""Optional offline review of saved 1280x720 global garage star bands."""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

import cv2
import numpy as np


def _template():
    mask = np.zeros((19, 19), np.float32)
    points = [[9, 2], [11, 7], [17, 7], [12, 11], [14, 16],
              [9, 13], [4, 16], [6, 11], [1, 7], [7, 7]]
    cv2.fillPoly(mask, [np.array(points)], 1)
    return cv2.GaussianBlur(mask, (5, 5), 1.1)


STAR = _template()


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
        if confidence < 0.83:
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


class SavedBands:
    def __init__(self, root):
        self.root = Path(root).resolve(strict=True)
        self.last = self.frame = None
        self.previews = {}

    def __call__(self, source):
        path = Path(source["image"])
        if not path.is_absolute() or not path.resolve().is_relative_to(self.root):
            return None
        key = path, source["png_sha256"]
        if key != self.last:
            data = path.read_bytes()
            if sha256(data).hexdigest() != key[1]:
                raise ValueError("saved image digest mismatch")
            frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if frame is None or frame.shape != (720, 1280, 3):
                raise ValueError("invalid saved frame")
            self.last, self.frame = key, frame
        x, y, w, h = source["card"]
        if x < 0 or y < 0 or x+w > 1280 or y+h > 720:
            return None
        band = self.frame[y:y+28, x:x+119]
        pair = read_band(band)
        if pair:
            self.previews[(source["frame_ordinal"], source["card_index"])] = (
                "data:image/png;base64," + b64encode(cv2.imencode(".png", band)[1]).decode())
        return pair
