"""Bounded local work on saved frames. SDK calls and all decisions stay on the caller."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, wait
import hashlib
import json
from pathlib import Path

import cv2
import numpy as np


_PARTS = ("full", "atlas", "merged", "page", "roi")


def _match_adjacent(previous, current):
    """Measure copied RAW561 patches only. All rivals count toward the same mutual margin."""
    scores = {}
    for a, (row, right, photo, name) in previous.items():
        for b, (next_row, next_right, next_photo, next_name) in current.items():
            if row != next_row or abs(right - next_right) > 500:
                continue
            photo_score = float(cv2.matchTemplate(photo, next_photo, cv2.TM_CCOEFF_NORMED)[0, 0])
            name_score = float(cv2.matchTemplate(name, next_name, cv2.TM_CCOEFF_NORMED)[0, 0])
            scores[a, b] = (min(photo_score, name_score), photo_score, name_score)
    matches = []
    for (a, b), (score, photo_score, name_score) in scores.items():
        if photo_score >= .99 and name_score >= .98:
            rivals = [v[0] for (aa, bb), v in scores.items() if (aa == a and bb != b) or (bb == b and aa != a)]
            margin = score - max(rivals + [-1])
            if margin >= .03:
                matches.append((a, b, photo_score, name_score, margin))
    return matches


def frozen_bgr(frame, root):
    """Read exactly the witnessed host pixels, whether a list page or a supplement."""
    path = Path(frame["image"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("source path is outside this scan or missing")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != frame["png_sha256"]:
        raise ValueError("saved PNG changed")
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if (image is None or image.shape != (720, 1280, 3)
            or hashlib.sha256(image).hexdigest() != frame["pixel_sha256"]):
        raise ValueError("PNG is not the bound frozen BGR")
    return image


class FrameCache:
    """Two-frame lookahead, one pending cache write and one pair of patch sets."""

    def __init__(self, folder, source, binding, *, write, stopping):
        self.root = Path(source).resolve()
        self.folder = Path(folder).resolve() / "cache"
        if self.folder.resolve() != self.folder:
            raise ValueError("redirected frame cache")
        self.binding = binding
        self._write = write
        self._stopping = stopping
        self._writer = None
        self._patches = {}
        self._matching = None
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="garage-local")

    def _check_stop(self):
        # The controller and its stopping flag must never be used by a worker.
        if self._stopping():
            raise RuntimeError("processing_cancelled")

    def _read(self, frame):
        image = frozen_bgr(frame, self.root)
        stem = f"frame-{frame['ordinal']:04d}"
        binding = dict(self.binding, ordinal=frame["ordinal"], native_job_id=frame["native_job_id"],
                       png_sha256=frame["png_sha256"], pixel_sha256=frame["pixel_sha256"])
        return frame, stem, image, binding, self._cached_page(stem, binding)

    def _cached_page(self, stem, binding):
        try:
            meta = json.loads((self.folder / (stem + ".meta.json")).read_bytes())
            if (not isinstance(meta, dict) or meta.get("binding") != binding
                    or not isinstance(meta.get("files"), dict)):
                return None
            for part in _PARTS:
                filename = f"{stem}.{part}.json"
                raw = (self.folder / filename).read_bytes()
                if hashlib.sha256(raw).hexdigest() != meta["files"].get(filename):
                    return None
                if part == "page":
                    # Parse these exact bytes only after all hashes pass.
                    page = raw
            result = json.loads(page)
            return result if isinstance(result, dict) else None
        except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
            # Only a derived checkpoint can be discarded. Source validation
            # above and actual filesystem failures still fail the operation.
            return None

    def read_ordered(self, frames):
        source = iter(frames)
        pending = deque()
        while True:
            self._check_stop()
            while len(pending) < 3:
                frame = next(source, None)
                if frame is None:
                    break
                pending.append(self._pool.submit(self._read, frame))
            if not pending:
                break
            result = pending.popleft().result()
            self._check_stop()
            if self._writer and self._writer.done():
                self._join_writer()
            yield result
        self._join_writer()

    def _store(self, stem, binding, values):
        digests = {}
        for part, value in zip(_PARTS, values, strict=True):
            path = self.folder / f"{stem}.{part}.json"
            digests[path.name] = self._write(path, value, verify=True)
        self._write(self.folder / (stem + ".meta.json"), {"binding": binding, "files": digests}, verify=True)

    def _join_writer(self):
        if self._writer:
            future, self._writer = self._writer, None
            future.result()

    def save(self, stem, binding, *, full, atlas, merged, page, roi):
        """The submitted values are read-only after submission. Only one write may be pending."""
        self._join_writer()
        self._check_stop()
        self._writer = self._pool.submit(self._store, stem, binding, (full, atlas, merged, page, roi))

    def compare(self, patches):
        """Return the preceding pair in order and overlap this pair with the next read/OCR."""
        matches = self.finish_comparisons()
        self._check_stop()
        if self._patches and patches:
            self._matching = self._pool.submit(_match_adjacent, self._patches, patches)
        self._patches = patches
        return matches

    def finish_comparisons(self):
        if self._matching is None:
            return []
        future, self._matching = self._matching, None
        return future.result()

    def close(self):
        # A stop at a progress notification must retain the checkpoint for
        # that already processed frame. Never mask the original exception.
        if self._writer is not None:
            wait([self._writer])
        self._pool.shutdown(wait=True, cancel_futures=True)
