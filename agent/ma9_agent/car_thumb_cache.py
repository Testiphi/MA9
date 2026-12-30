"""Best-effort, local-only thumbnails from already identified cards."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
from threading import Lock

import cv2
import numpy as np

from .viewport import capture_overlay


_CAR_ID = re.compile(r"car_[0-9a-f]{16}")
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reward-thumb")
_lock = Lock()
_pending: set[Path] = set()
_hits: set[Path] = set()


def _data_path(source):
    source = getattr(source, "storage", None) or source
    root = source if isinstance(source, (str, os.PathLike)) else (
        getattr(source, "data_root", None) or getattr(source, "bundle_root", None)
        or getattr(source, "root", None)
    )
    if not root:
        return None
    path = Path(root)
    if path.name == "ma9_bundle":
        if path.parent.name != "no_backup":
            return None
        return path.parent.parent / "files" / "ma9_data"
    return path


def resolve_writable_data_root(root_or_storage) -> Path | None:
    """Prefer StoragePaths.data_root. Never create a root or write into a checkout."""
    try:
        root = _data_path(root_or_storage)
        if root is None:
            return None
        info = root.stat()
        if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
            return None
        if (stat.S_ISDIR(info.st_mode) and info.st_mode & 0o222
                and os.access(root, os.W_OK) and not (root / ".git").exists()):
            return root
    except Exception:
        pass
    return None


def _pixels(frame, box, *, garage=False):
    if not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
        return None
    x, y, w, h = (round(float(v)) for v in box)
    height, width = frame.shape[:2]
    if min(w, h) < 32 or x < 0 or y < 0 or x+w > width or y+h > height:
        return None
    if garage:
        # The 2:1 garage tile has a separate blueprint at 64% and fuel below 82%.
        # Keep the left badge and headlights, expanding right on narrower tiles.
        left, bottom = x + round(.02*w), y + round(.815*h)
        span = min(round(.86*w), round(.70*h * 16/9))
        top = max(y + round(.06*h), bottom - round(span * 9/16))
        x, y, w, h = left, top, span, bottom - top
    overlay = capture_overlay(frame)
    if overlay:
        l, t, r, b = overlay
        if l < x+w and r > x and t < y+h and b > y:
            return None
    return frame[y:y+h, x:x+w]


def _remember(path):
    with _lock:
        if len(_hits) >= 2048:
            _hits.clear()
        _hits.add(path)


def _save(root, relative, frame, box, *, garage=False):
    path = root / relative
    with _lock:
        if path in _hits:
            return False
    try:
        if path.stat().st_size > 300:
            _remember(path)
            return False
    except FileNotFoundError:
        pass
    if resolve_writable_data_root(root) is None:
        return False
    pixels = _pixels(frame, box, garage=garage)
    if pixels is None:
        return False
    size = (160, 90) if garage else (120, 164)
    thumb = cv2.resize(pixels, size, interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".webp", thumb, [cv2.IMWRITE_WEBP_QUALITY, 80])
    if not ok or not data.size:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    except Exception:
        Path(tmp.name).unlink(missing_ok=True)
        return False
    if data.nbytes > 300:
        _remember(path)
    return True


def maybe_cache_car_thumb(data_root, car_id, frame_bgr, card_box) -> bool:
    try:
        root = _data_path(data_root)
        if root is not None and _CAR_ID.fullmatch(car_id):
            return _save(root, f"cache/car_thumbs/{car_id}.webp", frame_bgr, card_box, garage=True)
    except Exception:
        pass
    return False


def maybe_cache_reward_thumb(data_root, car_id, kind, frame_bgr, card_box) -> bool:
    try:
        root = _data_path(data_root)
        if root is not None and _CAR_ID.fullmatch(car_id) and kind in ("blueprint", "decal"):
            return _save(root, f"reward_thumbs/{car_id}_{kind}.webp", frame_bgr, card_box)
    except Exception:
        pass
    return False


def queue_reward_thumb(storage, car_id, kind, frame, box):
    """Copy just the card before capture reuses the frame. Never wait for disk or WebP."""
    root = _data_path(storage)
    if root is None or not _CAR_ID.fullmatch(car_id) or kind not in ("blueprint", "decal"):
        return
    path = root / f"reward_thumbs/{car_id}_{kind}.webp"
    with _lock:
        if path in _hits or path in _pending or len(_pending) >= 12:
            return
        _pending.add(path)

    def write(card):
        try:
            h, w = card.shape[:2]
            maybe_cache_reward_thumb(root, car_id, kind, card, (0, 0, w, h))
        finally:
            with _lock:
                _pending.discard(path)

    try:
        pixels = _pixels(frame, box)
        if pixels is not None:
            _writer.submit(write, pixels.copy())
            return
    except Exception:
        pass
    with _lock:
        _pending.discard(path)
