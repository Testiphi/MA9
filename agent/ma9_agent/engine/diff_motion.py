"""Pixel-difference grid, connected-component stroke analysis, and clock/glyph primitives.

Pure visual comparison helpers used by the input gateway and page motion policies.
Independent of specific game modes, host frameworks, and Start-button policies.
"""
from __future__ import annotations

from itertools import product
import math
import re

from ..screen_evidence import compact
from ..viewport import capture_overlay, layout_of_frame
from .closeup import one_place
from .evidence import Risk, Sighting, assess_risk

GRID = 64, 36        # Cells of 20 pixels on the 720p canvas. A short word fills one, a dialog a hundred.
Cells = frozenset    # Of (column, row).
NOISE = .3           # An icon is read as some letter now and then, with less confidence than any word.
_CLOCK = re.compile(r"(?:\d{1,2}(?:天|小时|[时分秒]))+")    # How the game prints the time that is left, on every page.

_ICON_GLYPH_FORBID = re.compile(r"[¥￥$€£]|[\u4e00-\u9fff]")
_SYMBOL_ONLY_FORBID = re.compile(r"[\dA-Za-z\u4e00-\u9fff¥￥$€£]")
_DIGIT_OR_CURRENCY = re.compile(r"[\d¥￥$€£]")


def patch_changed(before, after, box, *, limit=14.0) -> bool:
    """Compare one button between two frames of the same geometry."""
    import cv2

    if before is None or after is None or not hasattr(before, "shape"):
        return before is not after and before != after
    if before.shape != after.shape:
        return True
    x, y, w, h = box
    top, left = max(0, y), max(0, x)
    a, b = before[top:y + h, left:x + w], after[top:y + h, left:x + w]
    return not a.size or cv2.absdiff(a, b).mean() > limit


def _valid_overlay(frame) -> tuple[int, int, int, int] | None:
    if frame is None or not hasattr(frame, "shape"):
        return None
    rect = capture_overlay(frame)
    if rect is None or len(rect) != 4:
        return None
    h, w = frame.shape[:2]
    l, t, r, b = (max(0, min(w, int(rect[0]))), max(0, min(h, int(rect[1]))),
                  max(0, min(w, int(rect[2]))), max(0, min(h, int(rect[3]))))
    return (l, t, r, b) if r > l and b > t else None


def _shared_overlay(before, after) -> tuple[int, int, int, int] | None:
    a, b = _valid_overlay(before), _valid_overlay(after)
    if a is None or b is None:
        return None
    l, t, r, bot = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    return (l, t, r, bot) if r > l and bot > t else None


def changed_cells(before, after, *, limit=12.0, level=16, strokes=6) -> Cells:
    """Where the whole picture differs. A resting page of the game differs nowhere, apart from its badges."""
    import cv2
    import numpy as np

    if before.shape != after.shape:
        return Cells(product(range(GRID[0]), range(GRID[1])))
    apart = cv2.absdiff(before, after)
    if ov := _shared_overlay(before, after):
        l, t, r, b = ov
        apart[t:b, l:r] = 0
    clear = (apart.max(axis=2) > level).astype(np.float32)
    share = cv2.resize(clear, GRID, interpolation=cv2.INTER_AREA) * (clear.size / (GRID[0] * GRID[1]))
    shade = cv2.resize(apart, GRID, interpolation=cv2.INTER_AREA).max(axis=2)
    rows, columns = np.nonzero((shade > limit) | (share > strokes - .5))
    return Cells(zip(columns.tolist(), rows.tolist()))


def _box_cells(bounds, shape) -> Cells:
    across, down = GRID[0] / shape[1], GRID[1] / shape[0]
    left, top, right, bottom = bounds
    return Cells(product(range(max(0, math.floor(left * across)), min(GRID[0], math.ceil(right * across))),
                         range(max(0, math.floor(top * down)), min(GRID[1], math.ceil(bottom * down)))))


def lively_cells(seen: Sighting) -> Cells:
    """The places of this page that are known to shimmer by themselves."""
    if not seen.spec.lively:
        return Cells()
    frame = seen.obs.frame
    place = layout_of_frame(frame).bounds_ltrb_to_canvas
    return Cells().union(*(_box_cells(place(area, anchor, v_anchor=vertical), frame.shape)
                           for area, anchor, vertical in seen.spec.lively))


def _cell_place(cell, shape) -> tuple[int, int, int, int]:
    (column, row), across, down = cell, shape[1] / GRID[0], shape[0] / GRID[1]
    return math.floor(column * across), math.floor(row * down), math.ceil((column + 1) * across), math.ceil((row + 1) * down)


def _overlap(place, box) -> bool:
    if not box:
        return False
    x, y, w, h = box
    return place[0] < x + w and x < place[2] and place[1] < y + h and y < place[3]


def _areas(cells: Cells, shape, boxes) -> list[tuple[int, int, int, int]]:
    """Few rectangles around these cells, with a cell of margin, that cut through no word of ``boxes``."""
    import cv2
    import numpy as np

    mask = np.zeros(GRID[::-1], np.uint8)
    for column, row in cells:
        mask[row, column] = 1
    _, _, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(mask, np.ones((3, 3), np.uint8)))
    across, down = shape[1] / GRID[0], shape[0] / GRID[1]
    todo = [(math.floor(x * across), math.floor(y * down), math.ceil((x + w) * across), math.ceil((y + h) * down))
            for x, y, w, h, _ in stats[1:].tolist()]
    boxes, done = list(boxes), []
    while todo:
        place = todo.pop()
        touched = [b for b in boxes if _overlap(place, b)]
        others = [p for p in (*todo, *done) if _overlap(place, (p[0], p[1], p[2] - p[0], p[3] - p[1]))]
        if not touched and not others:
            done.append(place)
            continue
        boxes = [b for b in boxes if b not in touched]
        todo, done = [p for p in todo if p not in others], [p for p in done if p not in others]
        around = [place, *others, *((x - 4, y - 4, x + w + 4, y + h + 4) for x, y, w, h in touched)]
        todo.append((max(0, min(p[0] for p in around)), max(0, min(p[1] for p in around)),
                     min(shape[1], max(p[2] for p in around)), min(shape[0], max(p[3] for p in around))))
    return done


def _dilate_cells(cells: Cells, within: Cells) -> Cells:
    """1-cell neighborhood around proven self-moving peripheral cells, strictly clamped inside ``within``."""
    if not cells:
        return Cells()
    out = set()
    for cx, cy in cells:
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                c = (cx + dx, cy + dy)
                if c in within:
                    out.add(c)
    return Cells(out)


def _crisp_step_cells(a, b, cells: Cells) -> Cells:
    """Subset of ``cells`` where two consecutive proof frames already had crisp translating/sweeping edge changes."""
    import cv2
    import numpy as np

    if not cells or not hasattr(a, "dtype") or not hasattr(b, "dtype") or a.shape != b.shape:
        return Cells()
    edges = lambda part: cv2.absdiff(part, cv2.GaussianBlur(part, (0, 0), 2)).max(axis=2)
    kernel = np.ones((3, 3), np.uint8)
    hit = set()
    for cell in cells:
        l, t, r, bot = _cell_place(cell, a.shape)
        ea, eb = edges(a[t:bot, l:r]), edges(b[t:bot, l:r])
        fwd = (eb > 20) & (cv2.dilate(ea, kernel) < 12)
        rev = (ea > 20) & (cv2.dilate(eb, kernel) < 12)
        if int(np.count_nonzero(fwd | rev)) >= 4:
            hit.add(cell)
    return Cells(hit)


def _chroma(part):
    import numpy as np

    p = part.astype(np.int16)
    return np.stack([p[..., 2] - p[..., 1], p[..., 1] - p[..., 0], p[..., 2] - p[..., 0]], axis=-1)


def _box_diff_mask(before, after, box, *, is_clock=False):
    """High-contrast or novel-color new strokes inside a known word box."""
    import cv2
    import numpy as np

    h_img, w_img = after.shape[:2]
    x, y, w, h = box
    x0, y0 = max(0, x - 3), max(0, y - 3)
    x1, y1 = min(w_img, x + w + 3), min(h_img, y + h + 3)
    if x1 <= x0 or y1 <= y0:
        return None
    pa, pb = before[y0:y1, x0:x1], after[y0:y1, x0:x1]
    edges = lambda part: cv2.absdiff(part, cv2.GaussianBlur(part, (0, 0), 2)).max(axis=2)
    te = cv2.dilate(edges(pa), np.ones((3, 3), np.uint8))
    de = edges(pb.astype(np.float32) - pa.astype(np.float32))
    ad = cv2.absdiff(pa, pb).max(axis=2)
    ca, cb = _chroma(pa), _chroma(pb)
    cmin, cmax = ca.min(axis=(0, 1)), ca.max(axis=(0, 1))
    novel = ((cb < cmin - 40) | (cb > cmax + 40)).any(axis=-1) & (ad > 40) & (de > 20)
    strong = (de > 32.0 + 0.5 * te) & (ad > 40)
    if is_clock:
        hit = novel | (strong if int(np.count_nonzero(strong)) >= 160 else False)
    else:
        hit = novel | strong
    return (y0, y1, x0, x1), hit


def new_strokes(before, after, cells: Cells, known=(), *, faint=False, clocks=()) -> int:
    """How long is the largest thing printed in these cells that was not there before? In pixels, and 0 when none."""
    import cv2
    import numpy as np

    if before.shape != after.shape:
        return max(after.shape[:2])
    mask = np.zeros(after.shape[:2], bool)
    for left, top, right, bottom in (_cell_place(cell, after.shape) for cell in cells):
        mask[top:bottom, left:right] = True
    if ov := _shared_overlay(before, after):
        l, t, r, b = ov
        mask[t:b, l:r] = False
    edges = lambda part: cv2.absdiff(part, cv2.GaussianBlur(part, (0, 0), 2)).max(axis=2)
    extra = np.zeros(after.shape[:2], bool)
    if not faint:
        for box in known:
            if res := _box_diff_mask(before, after, box, is_clock=False):
                (y0, y1, x0, x1), hit = res
                extra[y0:y1, x0:x1] |= hit
        for box in clocks:
            if res := _box_diff_mask(before, after, box, is_clock=True):
                (y0, y1, x0, x1), hit = res
                extra[y0:y1, x0:x1] |= hit
    threshold = 12 if faint else 24
    longest = 0
    kernel = np.ones((9, 9), np.uint8)
    for left, top, right, bottom in _areas(cells, after.shape, ()):
        area = slice(top, bottom), slice(left, right)
        if not mask[area].any():
            continue
        there = cv2.dilate(edges(before[area]), np.ones((3, 3), np.uint8))
        if faint:
            new = edges(after[area].astype(np.float32) - before[area].astype(np.float32)) > 8.0 + there
        else:
            new = ((edges(after[area]) > 24) & (there < 12)) | extra[area]
        new = (new & mask[area]).astype(np.uint8)
        mask[area] = False
        if np.count_nonzero(new) < threshold:
            continue
        num, labels, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(new, kernel))
        if num <= 1:
            continue
        counts = np.bincount(labels[new > 0], minlength=num)
        for idx in range(1, num):
            if int(counts[idx]) >= threshold:
                longest = max(longest, max(int(stats[idx, 2]), int(stats[idx, 3])) - 8)
    return longest


def _clock_split_boxes(box, raw_text: str) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """Split a clock word's box into its ticking clock sub-boxes and any surrounding static text sub-boxes."""
    text = compact(raw_text)
    if not text:
        return [], [tuple(box)]
    weights = [2 if ord(ch) > 127 else 1 for ch in text]
    total = sum(weights)
    x, y, w, h = box
    clock_boxes, static_boxes = [], []
    cur = 0
    for match in _CLOCK.finditer(text):
        start_w = sum(weights[:match.start()])
        end_w = sum(weights[:match.end()])
        if start_w > cur:
            sx, ex = x + int(w * cur / total), x + math.ceil(w * start_w / total)
            if ex > sx:
                static_boxes.append((sx, y, ex - sx, h))
        cx, ce = x + int(w * start_w / total), x + math.ceil(w * end_w / total)
        if ce > cx:
            clock_boxes.append((cx, y, ce - cx, h))
        cur = end_w
    if cur < total:
        sx, ex = x + int(w * cur / total), x + w
        if ex > sx:
            static_boxes.append((sx, y, ex - sx, h))
    return clock_boxes, static_boxes


def _clock_tick_digit(row, before_rows, after_rows) -> bool:
    """A lone 1-2 digit residual from difference OCR strictly on a clock word whose digits actually ticked."""
    digits = compact(row.get("text"))
    if not re.fullmatch(r"\d{1,2}", digits):
        return False
    for after_row in after_rows:
        if after_row is row or not after_row.get("box") or not one_place(row, after_row):
            continue
        after_text = compact(after_row.get("text")).upper()
        if not _CLOCK.search(after_text):
            continue
        after_norm = _CLOCK.sub("#", after_text)
        for old in before_rows:
            if not old.get("box") or not one_place(after_row, old):
                continue
            old_text = compact(old.get("text")).upper()
            if old_text != after_text and _CLOCK.sub("#", old_text) == after_norm:
                old_nums = re.findall(r"\d{1,2}", "".join(_CLOCK.findall(old_text)))
                new_nums = re.findall(r"\d{1,2}", "".join(_CLOCK.findall(after_text)))
                diff_pairs = [(a, b) for a, b in zip(old_nums, new_nums) if a != b]
                if any(digits in a or digits in b for a, b in diff_pairs):
                    return True
                if len(digits) == 1 and diff_pairs:
                    cboxes, _ = _clock_split_boxes(after_row["box"], after_text)
                    if any(_overlap((cb[0], cb[1], cb[0] + cb[2], cb[1] + cb[3]), row.get("box")) for cb in cboxes):
                        return True
                if len(digits) == 2 and any(
                    len(a) == 2 and len(b) == 2 and digits[0] in (a[0], b[0]) and digits[1] in (a[1], b[1])
                    for a, b in diff_pairs
                ):
                    return True
    return False


def _is_icon_glyph(raw: str) -> bool:
    if not raw:
        return False
    if len(raw) == 1 and not _ICON_GLYPH_FORBID.search(raw):
        return True
    return not _SYMBOL_ONLY_FORBID.search(raw)


def _is_pure_symbol(raw: str) -> bool:
    return bool(raw) and not _SYMBOL_ONLY_FORBID.search(raw)


def _is_crop_edge_jitter(raw: str, old_raw: str) -> bool:
    """1-2 char edge clipping between full-frame and closeup OCR on an existing risk-CLEAR non-digit label."""
    if not raw or not old_raw or _DIGIT_OR_CURRENCY.search(raw) or _DIGIT_OR_CURRENCY.search(old_raw):
        return False
    short, long = (raw, old_raw) if len(raw) <= len(old_raw) else (old_raw, raw)
    return len(short) >= 4 and 0 < len(long) - len(short) <= 2 and short in long


def _merged_existing_word(row, before_rows, norm) -> bool:
    """True when closeup OCR merges 2+ adjacent existing Risk.CLEAR boxes without adding any new character."""
    if assess_risk([row]).level is not Risk.CLEAR:
        return False
    target = norm(row)
    if not target:
        return False
    parts = [old for old in before_rows if old.get("box") and one_place(old, row) and norm(old)]
    if len(parts) < 2:
        return False
    parts.sort(key=lambda o: (o["box"][0], o["box"][1]))
    return "".join(norm(o) for o in parts) == target
