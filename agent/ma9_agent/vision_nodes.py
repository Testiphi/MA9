"""Observation-only interpreter for the visual subset of the shared MFA pipeline.

Coordinates belong to the normalized Expand canvas. The host decides how to
capture, run the OCR model and send input. No action is reachable from here.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys

import cv2
import numpy as np

from .device_port import AndroidContextBridge, MaaDeviceAdapter, StoragePaths
from . import ocr_regions
from .viewport import layout_of_frame
from .vision import match_template, same_target
from .vision_rules import FILENAME, SCHEMA, compile_rules


@dataclass(frozen=True)
class Match:
    score: float
    box: tuple[int, int, int, int]
    text: str = ""


@dataclass(frozen=True)
class Recognition:
    best_result: Match | None = None
    all_results: tuple[Match, ...] = ()

    @property
    def hit(self):
        return self.best_result is not None

    @property
    def box(self):
        return self.best_result.box if self.hit else None


MISS = Recognition()


@lru_cache(maxsize=6)
def _rules(resource):
    # Assets are immutable for one running host. A new session/process can
    # reload a newly installed bundle without any cross-frame evidence cache.
    path = resource / FILENAME
    rules = json.loads(path.read_bytes()) if path.is_file() else compile_rules(resource)
    if rules["schema"] != SCHEMA:
        raise ValueError("识别资源版本不匹配")
    return rules


@lru_cache(maxsize=4)
def _desktop_storage(configured, executable):
    if configured:
        return StoragePaths.desktop(configured)
    for candidate in Path(executable).resolve().parents:
        if (candidate / ".ma9-portable-root").is_file():
            return StoragePaths.desktop(candidate)
    return StoragePaths.desktop(Path(__file__).resolve().parents[2])


def recognition_storage(context):
    if isinstance(context, AndroidContextBridge):
        return context.storage
    if isinstance(context, MaaDeviceAdapter):
        context = context.context
    # Don't import Maa for mobile or injected offline controllers.
    sdk_context = getattr(sys.modules.get("maa.context"), "Context", ())
    if isinstance(context, sdk_context):
        return _desktop_storage(os.getenv("MA9_PROJECT_ROOT"), sys.executable)
    return None


def anchors(node):
    """Unity's fixed bar, centered modal, list and edge control anchors."""
    roi = tuple(node.get("roi", (0, 0, 1280, 720)))
    x, y, w, h = roi
    key = node.get("template", [""])[0]
    name = key.rsplit("/", 1)[-1]
    if w == 1280 and h == 720:
        return "stretch", "stretch"
    if node["recognition"] == "OCR" and node.get("only_rec"):
        return "right", "top"
    if key.startswith("navigation/home/") or name.startswith(("daily_selected", "daily_unselected", "home_en_")):
        return ("stretch" if w == 1280 else "center"), "bottom"
    if (name.startswith(("ad_close_", "pass_level_", "pass_claim", "connection_", "restart_",
                         "garage_", "server_", "qualifier_restart_popup_", "downgrade_"))
            or (key.startswith("navigation/language/") and name != "back_arrow.png")):
        return "center", "center"
    if w == 1280 and y == 190:
        return "stretch", "center"
    if name.startswith(("race_", "track_", "detail_back", "back_arrow")):
        return "left", "top"
    if key.startswith("navigation/duel/defense_select") or key.startswith("navigation/duel/defense_auto"):
        return "center", "center"
    if node["recognition"] == "ColorMatch":
        return "center", "center" if y == 502 else "bottom"
    if name.startswith(("selection_tools", "owned_")):
        return "right", "top"
    if name.startswith(("touchdrive", "detail_start")):
        return "right", "bottom"
    # Edge-aligned fixed controls. Boxes are never scaled independently of
    # their reference anchor. Scaled templates keep the same allowed centres.
    horizontal = "left" if x+w/2 < 395 else "right" if x+w/2 > 885 else "center"
    vertical = "top" if y+h/2 < 235 else "bottom" if y+h/2 >= 575 else "center"
    return horizontal, vertical


def projected_roi(node, layout):
    roi = tuple(node.get("roi", ocr_regions.FULL))
    if node["recognition"] == "OCR" and roi in ocr_regions.OCR_NODES:
        return ocr_regions.project(roi, layout)
    horizontal, vertical = anchors(node)
    return layout.roi_xywh_to_canvas(roi, horizontal, v_anchor=vertical)


class VisionNodes:
    """One immutable rule set shared by both hosts. No frame or tap state."""

    def __init__(self, resource):
        self.resource = Path(resource)
        self.rules = _rules(self.resource)
        self.images = self.resource / "image"

    def recognize(self, name, frame, *, ocr=None):
        node = self.rules["nodes"].get(name)
        if node is None or (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
                            or frame.ndim != 3 or frame.shape[2] != 3):
            return MISS
        layout = layout_of_frame(frame)
        if (layout.canvas_height, layout.canvas_width) != frame.shape[:2]:
            return MISS
        return self._evaluate(node, frame, layout, ocr)

    def _evaluate(self, node, frame, layout, ocr):
        kind = node["recognition"]
        if kind == "And":
            selected = MISS
            for index, child in enumerate(node["all_of"]):
                found = self._evaluate(child, frame, layout, ocr)
                if not found.hit:
                    return MISS
                if index == node.get("box_index", 0):
                    selected = found
            return selected
        if kind == "Or":
            for child in node["any_of"]:
                found = self._evaluate(child, frame, layout, ocr)
                if found.hit:
                    return found
            return MISS
        roi = projected_roi(node, layout)
        if kind == "TemplateMatch":
            best = None
            for key in node["template"]:
                digest = self.rules["images"].get(key)
                if not digest:
                    return MISS
                hit, score, box = match_template(frame, self.images, key, roi,
                                                 node["threshold"], digest=digest, unique=True, fixed_centers=True)
                if not hit:
                    continue
                if best and not same_target(best.box, box):
                    return MISS
                if best is None or score > best.score:
                    best = Match(score, box)
            return Recognition(best, (best,)) if best else MISS
        if kind == "ColorMatch" and node["method"] == cv2.COLOR_BGR2RGB:
            x, y, w, h = roi
            mask = cv2.inRange(frame[y:y+h, x:x+w], tuple(reversed(node["lower"])),
                               tuple(reversed(node["upper"])))
            count = cv2.countNonZero(mask)
            if count < node["count"]:
                return MISS
            dx, dy, dw, dh = cv2.boundingRect(mask)
            item = Match(count / (w*h), (x+dx, y+dy, dw, dh))
            return Recognition(item, (item,))
        if kind == "OCR" and ocr:
            rows = ocr(frame, roi, only_rec=node.get("only_rec", False))
            results = tuple(Match(r["confidence"], tuple(r["box"]), r["text"]) for r in rows)
            targets = (r for r in results if r.score >= node.get("threshold", .3)
                       and re.search(node.get("expected", ""), r.text))
            return Recognition(max(targets, key=lambda r: r.score, default=None), results)
        return MISS


def recognize(context, name, frame):
    """Evaluate MA9 rules locally. Preserve explicit third-party replay adapters."""
    storage = recognition_storage(context)
    if storage is None:
        if isinstance(context, AndroidContextBridge):
            return MISS
        injected = getattr(context, "run_recognition", None)
        return injected(name, frame) if callable(injected) else MISS

    def read(image, roi, *, only_rec):
        from .selection_runtime import read_ocr_region
        return read_ocr_region(context, image, roi, only_rec=only_rec)

    return VisionNodes(storage.image_root.parent).recognize(name, frame, ocr=read)


def has_recognizer(context):
    return (recognition_storage(context) is not None
            or (not isinstance(context, AndroidContextBridge)
                and callable(getattr(context, "run_recognition", None))))


def template_hit(context, image, name, roi, threshold):
    """Read-only single-template evidence, including guarded selection scans."""
    storage = recognition_storage(context)
    if storage:
        hit, _, _ = match_template(image, storage.image_root, name, roi, threshold, unique=True)
        return hit
    if isinstance(context, AndroidContextBridge):
        return False
    # External recording/replay contexts own their recognition seam.
    from maa.pipeline import JRecognitionType, JTemplateMatch
    detail = context.run_recognition_direct(JRecognitionType.TemplateMatch,
        JTemplateMatch(template=[name], roi=roi, threshold=[threshold]), image)
    return bool(detail and detail.hit)
