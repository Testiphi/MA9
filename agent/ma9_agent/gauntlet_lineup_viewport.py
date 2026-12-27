"""Project a guarded lineup frame and its inputs to the legacy selector canvas."""
from __future__ import annotations

import math

import cv2

from .gauntlet_guard import Halt
from .viewport import capture_overlay, full_frame_roi, layout_of_frame


_WIDTH, _HEIGHT = 1280, 720


class LineupViewport:
    """Bind one checked frame at a time. The guard reads the full original."""

    def __init__(self, context):
        self.context = context
        self.raw = self.image = self.bounds = None
        self.tasker = _Tasker(context.tasker, self)

    def __getattr__(self, name):
        return getattr(self.context, name)

    def bind(self, frame):
        layout = layout_of_frame(frame)
        left = max(layout.active_left, layout.safe_inset_left)
        right = min(layout.active_right, layout.canvas_width-layout.safe_inset_right)
        bounds = (left, right, frame.shape[0])
        if right-left < 1200 or frame.shape[0] < 720 or (self.bounds is not None and self.bounds != bounds):
            raise Halt("擂台选车画面大小发生变化")
        self.raw, self.bounds = frame, bounds
        if bounds == (0, _WIDTH, _HEIGHT) and frame.shape[1] == _WIDTH:
            self.image = frame
        else:
            self.image = cv2.resize(frame[:, left:right], (_WIDTH, _HEIGHT), interpolation=cv2.INTER_AREA)
        return self.image

    def point(self, x, y):
        if not self.bounds or not (0 <= x < _WIDTH and 0 <= y < _HEIGHT):
            raise Halt("擂台选车触点超出安全画面")
        left, right, height = self.bounds
        target = left + round(x*(right-left)/_WIDTH), round(y*height/_HEIGHT)
        overlay = capture_overlay(self.raw)
        if overlay and overlay[0] <= target[0] < overlay[2] and overlay[1] <= target[1] < overlay[3]:
            raise Halt("悬浮窗遮住了擂台选车按钮")
        return target

    def read(self, image, roi, reader):
        if image is not self.image or image is self.raw:
            return reader(image, roi)
        left, right, height = self.bounds
        sx, sy = (right-left)/_WIDTH, height/_HEIGHT
        if roi is None or roi == full_frame_roi(image):
            raw_roi = full_frame_roi(self.raw)
        else:
            x, y, width, rows = roi
            x0, y0 = math.floor(left + x*sx), math.floor(y*sy)
            x1, y1 = math.ceil(left + (x+width)*sx), math.ceil((y+rows)*sy)
            raw_roi = x0, y0, x1-x0, y1-y0
        words = []
        for row in reader(self.raw, raw_roi):
            box = row.get("box") or ()
            if len(box) != 4:
                continue
            x, y, width, rows = box
            if not left <= x < x+width <= right:
                continue
            words.append(dict(row, box=[round((x-left)/sx), round(y/sy), round(width/sx), round(rows/sy)]))
        return words


class _Tasker:
    def __init__(self, tasker, viewport):
        self._tasker = tasker
        self.controller = _Controller(tasker.controller, viewport)

    @property
    def stopping(self):
        return self._tasker.stopping


class _Controller:
    def __init__(self, controller, viewport):
        self._controller = controller
        self._point = viewport.point

    def post_click(self, x, y):
        return self._controller.post_click(*self._point(x, y))

    def post_touch_down(self, x, y, *, contact):
        return self._controller.post_touch_down(*self._point(x, y), contact=contact)

    def post_touch_move(self, x, y, *, contact):
        return self._controller.post_touch_move(*self._point(x, y), contact=contact)

    def post_touch_up(self, *, contact):
        return self._controller.post_touch_up(contact=contact)
