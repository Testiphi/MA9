"""Frame-driven observer. Its only inputs are BGR frames, timestamps and host OCR."""
from __future__ import annotations

import json
import re
import time

from ..runtime_config import load_resolved_strategies
from ..td_hud_reader import MonotonicProgressTracker, TDProgressReader, resolve_progress_template_path
from ..track_recognizer import TrackRecognizer
from .daily_condition_parser import parse_race_time_ms
from .route_share_schema import route_key


class HumanRouteCompanion:
    """One instance per race. Use the sampler's monotonic clock for frame_ms."""

    def __init__(self, bundle_root, data_root=None, *, city="", track="", on_progress=None, read_lines=None):
        self.recognizer = TrackRecognizer(load_resolved_strategies(bundle_root, data_root))
        self.tracker = MonotonicProgressTracker(TDProgressReader(resolve_progress_template_path(bundle_root)))
        self.city, self.track, self.on_progress = city, track, on_progress
        self.read_lines = read_lines
        self.started = self.crossed = self.finished = None
        self.last_ms = -1
        if track and not city:
            self._identify([track])

    def _identify(self, lines):
        hit = self.recognizer.recognize_from_lines(lines)
        if hit.in_strategy_catalog and hit.method.startswith("exact_") and hit.city and hit.track:
            self.city, self.track = hit.city, hit.track

    def sample(self, frame, frame_ms=None, *, lines=(), page="", race_time=""):
        """Supply loading/banner OCR lines and the host page when available."""
        if self.finished is not None:
            return self.finished
        now = time.monotonic_ns() // 1_000_000 if frame_ms is None else int(frame_ms)
        if now < self.last_ms:
            raise ValueError("out-of-order frame")
        self.last_ms = now
        progress, accepted = self.tracker.accepted, False
        result = page in ("solo_result", "standings", "settlement", "result")
        if not result:
            progress, _, accepted = self.tracker.update(frame, now / 1000)
        if not lines and self.read_lines and (self.started is None or not accepted or self.crossed is not None):
            lines = self.read_lines(frame)
        if self.started is None and lines:
            self._identify(lines)
        text = "".join(lines)
        result = result or ("比赛结果" in text and "你的用时" in text)
        if self.started is not None and result:
            if not race_time and (match := re.search(r"你的用时[:：\s]*(\d{1,2}:\d{2}[:.]\d{3})", text)):
                race_time = match[1].zfill(9)
            actual = parse_race_time_ms(race_time)
            lap = actual or (self.crossed if self.crossed is not None else now) - self.started
            self.finished = dict(self._state(now, 100), finished=True, lap_time_ms=lap,
                                 time_source="result" if actual else "estimated")
            if self.crossed is None and self.on_progress:
                self.on_progress(100, now)
            return self.finished
        if accepted:
            if self.started is None:
                self.started = now
            if progress == 100 and self.crossed is None:
                self.crossed = now
        if self.started is not None and self.on_progress:
            self.on_progress(progress, now)
        return dict(self._state(now, progress), accepted=accepted)

    def _state(self, now, progress):
        return dict(city=self.city, track=self.track, track_key=route_key(self.city, self.track),
                    frame_ms=now, progress=progress, finished=False, started=self.started is not None)

    def sample_json(self, image_bytes, frame_ms, lines_json="[]", page="", race_time=""):
        """Chaquopy entry point for a PNG/JPEG frame and ordered OCR strings."""
        import cv2
        import numpy as np
        frame = cv2.imdecode(np.frombuffer(bytes(image_bytes), dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError("invalid frame")
        return json.dumps(self.sample(frame, frame_ms, lines=json.loads(lines_json),
                                      page=page, race_time=race_time), ensure_ascii=False)
