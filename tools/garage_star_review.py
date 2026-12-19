"""Optional offline review of saved 1280x720 global garage star bands."""
from base64 import b64encode
from hashlib import sha256
from pathlib import Path

import cv2
import numpy as np

from ma9_agent.garage_stars import detail_band, read_band, valid_pair
from ma9_agent.garage_frame_cache import frozen_bgr
from ma9_agent.vehicle_detail_stars import detail_stars, confirmed_star_row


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

    def review_detail(self, source, detail):
        path = Path(detail["image"])
        if not path.is_absolute() or not path.resolve().is_relative_to(self.root):
            return None
        image = frozen_bgr(detail, self.root)
        stars = detail_stars(image)
        if valid_pair(stars) and confirmed_star_row(image, *stars):
            band = detail_band(image)
            self.previews[(source["frame_ordinal"], source["card_index"])] = (
                "data:image/png;base64," + b64encode(cv2.imencode(".png", band)[1]).decode())
            return stars
