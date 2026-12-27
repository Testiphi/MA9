"""Shared, observation-only image primitives. No controller actions or Maa imports."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from math import isfinite
from pathlib import Path
from typing import Mapping, NamedTuple

import cv2
import numpy as np

from .viewport import action_layout, template_scales


class InvalidOcr(ValueError):
    """A malformed observation cannot be used to infer a clean page."""


def ocr_rows(items, *, strict=True):
    """Normalize either host's rows without dropping weak or conflicting text.

    Runtime input with a malformed nonempty row cannot prove a clean screen.
    The lenient mode is solely for parsing diagnostic exports.
    """
    rows = []
    for item in items or ():
        if isinstance(item, Mapping):
            text, confidence, box = item.get("text"), item.get("confidence", 0.), item.get("box")
        else:
            text, confidence, box = (getattr(item, field, None) for field in ("text", "score", "box"))
        if isinstance(text, str) and not text.strip():
            continue
        try:
            if not isinstance(text, str) or isinstance(box, (str, bytes, Mapping)):
                raise ValueError
            coords = tuple(box)
            if any(isinstance(n, (bool, str, bytes)) for n in (*coords, confidence)):
                raise ValueError
            x, y, w, h = map(float, coords)
            score = float(confidence)
            if not all(map(isfinite, (x, y, w, h, score))) or w <= 0 or h <= 0 or not 0 <= score <= 1:
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            if strict:
                raise InvalidOcr("OCR 返回的文字、置信度或识别框无效，未继续") from None
            continue
        rows.append(dict(text=text.strip(), confidence=score,
                         box=[round(x), round(y), max(1, round(w)), max(1, round(h))]))
    return rows


@lru_cache(maxsize=192)
def _load(path, identity, size, digest):
    raw = path.read_bytes()
    if not raw or (digest and sha256(raw).hexdigest() != digest):
        return None
    # A flat template gets a perfect CCOEFF_NORMED score on any frame.
    base = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if base is None or not cv2.meanStdDev(base)[1].any():
        return None
    return base


@lru_cache(maxsize=384)
def _scaled(key, scale):
    base = _load(*key)
    if base is None or scale == 1:
        return base
    return cv2.resize(base, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)


@lru_cache(maxsize=512)
def _pinned_path(root, relative, digest):
    # Only package paths with mandatory content hashes are stable between reads.
    # Keep checking file identity on each call to invalidate deleted/replaced files.
    return _resolve(root, relative)


def _resolve(root, relative):
    root = root.resolve()
    path = (root / relative).resolve()
    if root not in path.parents:
        raise ValueError("invalid image resource")
    return path


def _scale_window(bounds, base, sample, frame_shape):
    """Allow larger glyphs, never a new integer centre for an anchored action."""
    x0, y0, x1, y1 = bounds
    h0, w0 = base
    h, w = sample
    # Integer centres use the same floor as box-to-tap conversion, even if
    # one of the two widths is odd. Clipping can only remove edge centres.
    left, top = w//2-w0//2, h//2-h0//2
    return (max(0, x0-left), max(0, y0-top),
            min(frame_shape[1], x1+w-w0-left), min(frame_shape[0], y1+h-h0-top))


class AmbiguousTemplate(ValueError):
    """Separate controls passed the same rule, possibly at different scales."""


class TemplatePeak(NamedTuple):
    score: float
    box: tuple[int, int, int, int]
    scale: float

    @property
    def center(self):
        x, y, w, h = self.box
        return x + w // 2, y + h // 2


def best_template_peak(image, bounds, base, samples, *, fixed_centers=False, smooth=False,
                       unique_above=None, include_edge=False):
    """Compare scaled samples on one canvas. Bounds are LTRB, never raw-screen XYWH.

    Literal crops remain the default for costs and price exceptions. For a
    control, fixed_centers adds only the pixels its enlarged outline needs.
    Keep the original half-open suppression box for business card searches.
    """
    h, w = image.shape[:2]
    l, t, r, b = map(int, bounds)
    bounds = max(0, l), max(0, t), min(w, r), min(h, b)
    if bounds[2] - bounds[0] < base.shape[1] or bounds[3] - bounds[1] < base.shape[0]:
        return None
    best = None
    for scale, sample in samples:
        th, tw = sample.shape[:2]
        x0, y0, x1, y1 = (_scale_window(bounds, base.shape[:2], (th, tw), image.shape)
                          if fixed_centers and scale != 1 else bounds)
        if th > y1 - y0 or tw > x1 - x0:
            continue
        region = image[y0:y1, x0:x1]
        if smooth:
            # Existing rules use the 3x3 filter. A named control may request
            # a larger odd kernel when tiny animated lettering is not its key.
            size = 3 if smooth is True else int(smooth)
            if size not in (3, 5, 7):
                raise ValueError("invalid template blur kernel")
            region = cv2.GaussianBlur(region, (size, size), 0)
            sample = cv2.GaussianBlur(sample, (size, size), 0)
        scores = cv2.matchTemplate(region, sample, cv2.TM_CCOEFF_NORMED)
        _, score, _, (cx, cy) = cv2.minMaxLoc(scores)
        if not isfinite(score) or score <= -1:
            continue
        box = (x0 + cx, y0 + cy, tw, th)
        if unique_above is not None and score >= unique_above:
            edge = int(include_edge)
            scores[max(0, cy-th//2):cy+th//2+edge, max(0, cx-tw//2):cx+tw//2+edge] = -1.
            if (cv2.minMaxLoc(scores)[1] >= unique_above
                    or (best and best.score >= unique_above and not same_target(best.box, box))):
                raise AmbiguousTemplate("multiple matching controls")
        if best is None or score > best.score:
            best = TemplatePeak(float(score), box, scale)
    return best


def _template_key(image_root, relative, digest):
    root = Path(image_root)
    path = (_pinned_path(root, relative, digest) if digest and root.is_absolute()
            else _resolve(root, relative))
    stat = path.stat()
    return path, (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino), stat.st_size, digest


def load_template(image_root, relative, digest):
    """Load an immutable reference through the same digest and cache as named rules."""
    try:
        return _load(*_template_key(image_root, relative, digest))
    except (OSError, ValueError, cv2.error):
        return None


def match_template(image, image_root, relative, roi=None, threshold=.9, *, digest=None, unique=False,
                   fixed_centers=False, smooth=False):
    """Match inside a literal ROI, or preserve a named rule's original centre range."""
    miss = (False, 0., None)
    if (image is None or getattr(image, "ndim", 0) != 3 or image.shape[2] != 3
            or image.dtype != np.uint8 or not 0 < threshold <= 1):
        return miss
    try:
        key = _template_key(image_root, relative, digest)
        tpl = _load(*key)
    except (OSError, ValueError, cv2.error):
        return miss
    if tpl is None:
        return miss
    h, w = image.shape[:2]
    x, y, rw, rh = map(int, roi if roi is not None else (0, 0, w, h))
    samples = ((s, _scaled(key, s)) for s in template_scales(h if w == 1280 else 720))
    try:
        peak = best_template_peak(image, (x, y, x + rw, y + rh), tpl, samples,
                                  fixed_centers=fixed_centers, include_edge=True, smooth=smooth,
                                  unique_above=threshold if unique else None)
    except AmbiguousTemplate:
        return miss
    if peak is None:
        return miss
    hit = peak.score >= threshold
    return hit, peak.score, peak.box if hit else None


def _isolated_edge_rounding(frame, within, peak):
    """One blue-channel step on the outer edge of a warm projection.

    A resampled edge may overshoot its neighbours by one code value. A
    saturated highlight, a different colour or any interior excess remains
    counterevidence. Never alter the source pixels used for risk checks.
    """
    h, w = within.shape
    if h*w - cv2.countNonZero(within) != 1:
        return False
    x, y = map(int, cv2.findNonZero(cv2.bitwise_not(within)).reshape(-1, 2)[0])
    if min(x, w-1-x) >= min(h, w)//100:
        return False
    b, g, _ = peak
    blue, green, red = map(int, frame[y, x])
    if not (blue == b+1 <= 242 and blue < green < g and green < red < 255):
        return False
    # The bright warm edge must continue into adjacent pixels. An isolated
    # bright dot on an unrelated dark region cannot justify a correction.
    area = frame[max(0, y-1):y+2, max(0, x-1):x+2]
    return cv2.countNonZero(cv2.inRange(area, (b-1, green-8, red-8),
                                      (b, min(g, green+8), min(254, red+8)))) >= 2


def _measured_white(frame):
    """Accept a channel ceiling only if many independent highlights agree.

    A projection can scale the blue and green channels uniformly. Avoid using
    an arbitrary bright pixel, a single banner, a dim modal or a coloured
    scene as a white reference. Check the whole image for counterexamples.
    """
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3
            or frame.shape[2] != 3 or min(frame.shape[:2]) < 720):
        return None
    sample = frame[4::12, 3::12]
    if int(sample[:, :, 0].max()) > 242:
        return None
    # Derive the candidate only from saturated highlights. The same edge
    # rounding must not change the candidate when it lands on a sample.
    bright = sample[sample[:, :, 2] == 255]
    if not len(bright):
        return None
    b, g, r = peak = tuple(map(int, bright.max(axis=0)))
    if not (r == 255 and 212 <= g <= 250 and 164 <= b <= g-7):
        return None
    if any(int(v) > 10 for v in sample.min(axis=(0, 1))):
        return None
    high = cv2.inRange(sample, peak, peak)
    h, w = high.shape
    # Independent patches, including both sides of the screen. A single
    # rectangle spanning an entire page is not independent evidence.
    counts = [cv2.countNonZero(high[i*h//3:(i+1)*h//3,j*w//4:(j+1)*w//4])
              for i in range(3) for j in range(4)]
    n = sum(counts)
    if n < 16 or n > h*w//4 or sum(c >= 2 for c in counts) < 3:
        return None
    if any(sum(counts[j::4]) < 2 for j in (0, 3)):
        # Small edge glyphs can land between samples. Retry at four times
        # the density, requiring the same area and independent highlights.
        dense = cv2.inRange(frame[2::6, 1::6], peak, peak)
        dh, dw = dense.shape
        areas = [cv2.countNonZero(dense[i*dh//3:(i+1)*dh//3, j*dw//4:(j+1)*dw//4])
                 for i in range(3) for j in range(4)]
        if (not 64 <= sum(areas) <= dh*dw//4 or sum(n >= 8 for n in areas) < 3
                or sum(areas[0::4]) < 8
                or sum(sum(areas[i:i+4]) >= 8 for i in (0, 4, 8)) < 2):
            return None
        # A narrow home glyph beside a coloured offer can fall between
        # both grids. Confirm the deficient edge alone at 3 px and check
        # its actual ink area so isolated samples cannot establish white.
        if sum(areas[3::4]) < 8:
            edge = frame[:, 3*frame.shape[1]//4:]
            ink = cv2.inRange(edge, peak, peak)
            if cv2.countNonZero(ink[1::3, 1::3]) < 12 or cv2.countNonZero(ink) < 108:
                return None
    within = cv2.inRange(frame, (0, 0, 0), peak)
    if cv2.countNonZero(within) != within.size:
        if (n < 64 or sum(c >= 2 for c in counts) < 4
                or any(sum(counts[j::4]) < 2 for j in (0, 3))
                or not _isolated_edge_rounding(frame, within, peak)):
            return None
    return peak


@lru_cache(maxsize=8)
def _reference_curve(peak):
    values = np.arange(256, dtype=np.float32)[:, None] * (255. / np.float32(peak))
    return values.round().clip(0,255).astype(np.uint8).reshape(256,1,3)


def control_pixels(frame, patch):
    """Reference colours for a visual control. Never change capture, OCR or stored evidence."""
    if not isinstance(patch, np.ndarray) or patch.size == 0:
        return patch
    from .viewport import capture_white_point
    peak = capture_white_point(frame, _measured_white)
    return cv2.LUT(patch, _reference_curve(peak)) if peak is not None else patch


def gold_reflection(b, g, r):
    """A bright sweep on a known gold control. Only postpone observation."""
    return bool(b.size and ((r > 224) & (g > 180) & (b > 95)).mean() > .20)


def align_control_prefix(padded, template, prefix_width):
    """Register a confirmed control by its fixed prefix, never by a variable field.

    The caller passes the measured patch with one real pixel on every side.
    A concave peak at the original integer position is mandatory. Estimate the
    hardware sampling offset from its neighbours and resample exactly once.
    """
    if (not isinstance(padded, np.ndarray) or not isinstance(template, np.ndarray)
            or template.ndim != 3 or padded.ndim != 3 or template.shape[2] != 3
            or template.dtype != np.uint8 or padded.dtype != np.uint8):
        return None
    h, w = template.shape[:2]
    if padded.shape != (h+2, w+2, 3) or h < 8 or not 16 <= prefix_width < w:
        return None
    # Keep both +1 and -1 neighbours clear of the first unknown pixel.
    fixed = template[:, :prefix_width-1]
    if max(cv2.meanStdDev(fixed)[1].flat) < 16:
        return None
    scores = cv2.matchTemplate(padded[:, :prefix_width+1], fixed, cv2.TM_CCOEFF_NORMED)
    if (scores[1, 1] < .97 or not np.isfinite(scores).all()
            or np.count_nonzero(scores >= scores[1, 1]) != 1):
        return None

    def offset(line):
        l, middle, r = map(float, line)
        curvature = l - 2*middle + r
        return (l-r)/(2*curvature) if curvature < -.01 else None

    dx, dy = offset(scores[1]), offset(scores[:, 1])
    if dx is None or dy is None or max(abs(dx), abs(dy)) >= .5:
        return None
    return cv2.getRectSubPix(padded, (w, h), ((w+1)/2+dx, (h+1)/2+dy))


def notification_mask(patch):
    """Yellow and lime notifications, excluding the pink/red promotion tags."""
    return cv2.inRange(cv2.cvtColor(patch, cv2.COLOR_BGR2HSV), (18, 135, 165), (44, 255, 255))


def notification_glyph(patch):
    """Require one shield with both a dark vertical stem and a separate dot."""
    if patch.size == 0:
        return None
    tags = [box for box in cv2.connectedComponentsWithStats(notification_mask(patch))[2][1:]
            if box[4] >= 60]
    if len(tags) != 1:
        return None
    x, y, w, h, ink = map(int, tags[0])
    if not (.76 <= w/h <= 1.04 and .67 < ink/(w*h) < .96 and 14 <= w <= 38):
        return None
    dark = cv2.inRange(patch[y:y+h, x:x+w], (0, 0, 0), (99, 112, 107))
    pieces = [(l, t, bw, bh) for l, t, bw, bh, n in cv2.connectedComponentsWithStats(dark)[2][1:]
              if n >= 3 and l > 0 and l+bw < w and t > 0 and t+bh < h]
    if len(pieces) != 2:
        return None
    stem, dot = sorted(pieces, key=lambda b: b[1])
    if (not .23*h <= stem[3] <= .48*h or not .06*h <= dot[3] <= .21*h
            or not .10*h < stem[1] < .35*h or not .54*h < dot[1] < .81*h
            or not 0 < dot[1] - stem[1] - stem[3] <= .22*h
            or any(abs(l+bw/2-w/2) > .10*w or not .07*w <= bw <= .25*w for l, _, bw, _ in pieces)):
        return None
    return x, y, w, h


def changed_fraction(left, right, threshold=40):
    """Fraction of pixels with a mean absolute BGR difference above threshold.

    For thresholds below 85, a channel sum saturated at 255 has exactly
    the same comparison with 3 * threshold as an unbounded sum. OpenCV
    writes into the split buffers, leaving both observations untouched.
    Incompatible or empty patches cannot be treated as stationary.
    """
    if not 0 <= threshold < 85:
        raise ValueError("expected a BGR difference threshold in [0, 85)")
    if (not isinstance(left, np.ndarray) or not isinstance(right, np.ndarray) or not left.size
            or left.ndim != 3 or left.shape[2] != 3 or left.shape != right.shape
            or left.dtype != np.uint8 or right.dtype != np.uint8):
        return 1.
    b, g, r = cv2.split(cv2.absdiff(left, right))
    cv2.add(b, g, dst=b)
    cv2.add(b, r, dst=b)
    return float((b > 3 * threshold).mean())


def stable_control(images, box):
    """Require the same physical layout and stationary pixels in a (y, x, width, height) box."""
    y, x, width, height = box
    layout = action_layout(images[0]) if images else None
    if (layout is None or len(images) < 2 or any(action_layout(image) != layout for image in images[1:])
            or min(x, y) < 0 or min(width, height) <= 0
            or x + width > layout.canvas_width or y + height > layout.canvas_height):
        return False
    samples = [image[y:y+height, x:x+width] for image in images]
    return all(changed_fraction(a, b) <= .08 for a, b in zip(samples, samples[1:]))


def same_target(first, second):
    return all(abs(2*(a-b)+wa-wb) <= min(wa, wb)
               for a, b, wa, wb in zip(first[:2], second[:2], first[2:], second[2:]))
