"""Post-race 720p HUD decoding. No game or controller access."""
import cv2
import numpy as np

# Tight 16x24 binary glyphs, 0..9, sampled from the weekend HUD.
_GLYPHS = np.unpackbits(np.frombuffer(bytes.fromhex(
    "07fc1ffe3fff3fff7c0f780f780f780f780f780f781f781ff81ef81ef01ef01ef01ef01ef01ef83efffcfffc7ff83fe0"
    "01ff0fff7ffffffefffef9fec1fe01fe01fe01fe01fc01fc03fc03fc03fc03f803f807f807f807f007f007f00ff00ff0"
    "07fc1ffe1fff3fbf3c0f3c0f3c0f3c1f001f003e007e00fc01f803f00fc01f803f007e007c00f800fffcfffcfffcfffc"
    "07fc1ffe3ffe3fff7c1f7c0f780f381f001e001e01fc03f803f801fc003e003ef01ef03ef03cf83cfffcfff87ff83fe0"
    "007c00fc00fc01fc03dc03dc079c079c0f1c0f181e181e383c387c3878387838ffffffffffff7ffe0078007800700070"
    "3fff3fff3fff3fff3c003c003c007c007df87ffc7ffe7ffe781e001e001e001e001ef81ef81ef83efffcfffc7ff83fe0"
    "07ff1fff3fff3ffe3c007c007c007c007c007ffc7ffe7ffe7ffff81ff81ff81ff81ff81ff81ef83efffefffc7ffc3ff0"
    "7fff7fffffff7fff003e003e007c007c00f801f801f003f003e007e007c00fc00f801f801f003e003e007c007c00f800"
    "0ffc1ffe3fff3fff7c0f780f780f780f780f7c1e7ffe3ffc3ffc7ffe781ef01ef01ef01ef01ef83efffcfffc7ff83ff0"
    "0ffc1ffe3fff7fff7c1f781f781f781ff81ff81ff81ffc1f7ffe7ffe3ffe003e001e001e003e003c7ffcfffcfff8ffe0"
), np.uint8)).reshape(10, 24, 16)


RECOGNIZER_VERSION = "hud720-glyph-1.1"


def _number(image, height, length):
    mask = (image > 175).astype(np.uint8) * 255
    boxes = sorted((x, y, w, h) for x, y, w, h, _ in cv2.connectedComponentsWithStats(mask)[2][1:]
                   if height - 3 <= h <= height + 3 and .29 <= w / h <= .94)
    if len(boxes) not in length:
        return None, None
    value, quality = 0, 100
    for x, y, w, h in boxes:
        glyph = cv2.resize(image[y:y+h, x:x+w], (16, 24)) > 175
        scores = np.count_nonzero(_GLYPHS != glyph, axis=(1, 2))
        best, second = scores.argsort()[:2]
        if scores[best] > 68 or scores[second] - scores[best] < 10:
            return None, None
        # Worst digit wins. Limit by both fit and distance to the runner-up.
        fit = 100 - int(scores[best]) * 100 // 192
        margin = int(scores[second] - scores[best]) * 100 // 48
        quality = min(quality, fit, margin)
        value = value * 10 + int(best)
    return value, quality


def decode(pixels):
    speed = np.frombuffer(pixels, np.uint8, 84*202).reshape(84, 202)
    rank = np.frombuffer(pixels, np.uint8, 80*96, 84*202).reshape(80, 96)
    clock = np.frombuffer(pixels, np.uint8, 32*162, 84*202+80*96).reshape(32, 162)
    kmh, kmh_q = _number(speed[10:78, 42:191], 56, (1, 2, 3))
    place, place_q = _number(rank[10:39, 32:54], 20, (1,))
    digits, digits_q = _number(clock, 23, (7,))
    game_ms = None
    if digits is not None and digits % 100000 < 60000 and digits < 1000000:
        game_ms = digits // 100000 * 60000 + digits % 100000
    return dict(kmh=kmh if kmh is not None and kmh <= 700 else None,
                position=place or None, game_ms=game_ms,
                kmh_q=kmh_q if kmh is not None and kmh <= 700 else None,
                position_q=place_q if place else None,
                game_ms_q=digits_q if game_ms is not None else None)


def summarize(points):
    """Sampled speed curve and 10% crossing estimates, never bridge long gaps."""
    curve, splits = [], []
    previous = last_clock = None
    marks = {0: 0}
    for point in points:
        ms, progress = point["game_ms"], point["progress"]
        if ms is None:
            continue
        if last_clock and (ms <= last_clock[0] or ms - last_clock[0] > 2*(point["ms"]-last_clock[1])+500):
            point["game_ms"] = point["game_ms_q"] = None
            continue
        last_clock = ms, point["ms"]
        if point["kmh"] is not None:
            curve.append([ms, point["kmh"]])
        if progress is None or (previous and progress < previous[1]):
            continue
        if previous:
            t, p = previous
            if 0 < progress - p <= 5 and ms - t <= 1500:
                for mark in range(10, 101, 10):
                    if p < mark <= progress and mark not in marks:
                        marks[mark] = round(t + (ms-t)*(mark-p)/(progress-p))
        previous = ms, progress
    for mark in range(10, 101, 10):
        if mark in marks and mark-10 in marks:
            splits.append([mark-10, mark, marks[mark]-marks[mark-10]])
    return dict(speed_curve=curve, splits=splits)

