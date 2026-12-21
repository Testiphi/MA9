"""Bounded OCR-based recommended selection for the existing multiplayer loop."""

from __future__ import annotations

from .vision_nodes import recognize

import json
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from .models import League
from .selection_strategy import planned_vehicles
from .vehicle_screen import (LEAGUE_CENTERS,
                             parse_fuel, read_page, selected_league)
from .viewport import (
    ViewportLayout,
    canvas_point_to_controller,
    controller_layout,
    layout_of_frame,
    record_controller_layout,
    capture_canvas,
)


__all__ = ["frame_of", "ocr_roi", "scan_rank", "select_recommended", "_frame", "_ocr"]


def ocr_roi(context: Any, image: np.ndarray, roi: tuple[int, int, int, int]) -> list[dict[str, Any]]:
    """The three-argument desktop and injected-reader contract."""
    return read_ocr_region(context, image, roi)


def read_ocr_region(context: Any, image: np.ndarray, roi: tuple[int, int, int, int], *,
                    model="", only_rec=False, required=False, node=None) -> list[dict[str, Any]]:
    """One canvas coordinate and model contract, including the direct line reader.

    Named desktop OCR nodes are only a faster transport of the exact same
    request. Arbitrary ROIs never inherit parameters from a nearby node.
    """
    from .device_port import AndroidContextBridge, CallableDevicePort, MaaDeviceAdapter, DevicePort
    from .vision import ocr_rows

    from .ocr_pipeline import request_roi
    roi = request_roi(image, roi, model=model, only_rec=only_rec)
    if hasattr(type(context), "observe_ocr"):
        if only_rec or model or node:
            raise PermissionError("survey only allows direct OCR")
        return context.observe_ocr(image, roi)
    if isinstance(context, AndroidContextBridge):
        context = context.port
    if isinstance(context, MaaDeviceAdapter):
        context = context.context
    if isinstance(context, CallableDevicePort) or (not hasattr(type(context), "run_recognition_direct")
                                                  and isinstance(context, DevicePort)):
        options = {"model": model, "only_rec": only_rec} if model or only_rec else {}
        return context.ocr(image, roi, **options)
    if node and not model and callable(getattr(context, "run_recognition", None)):
        detail = context.run_recognition(node, image)
    else:
        from maa.pipeline import JOCR, JRecognitionType
        param = JOCR(roi=roi, only_rec=only_rec, model=model)
        detail = context.run_recognition_direct(JRecognitionType.OCR, param, image)
    if required and detail is None:
        raise RuntimeError(required if isinstance(required, str) else "context_ocr_not_started")
    return ocr_rows(detail.all_results if detail else ())


def frame_of(context: Any) -> np.ndarray:
    from .device_port import AndroidContextBridge, DevicePort

    if isinstance(context, AndroidContextBridge):
        return context.port.capture()
    if isinstance(context, DevicePort):
        return context.capture()
    ctrl = context.tasker.controller
    raw = ctrl.post_screencap().get(wait=True)
    canvas, layout = capture_canvas(raw)
    record_controller_layout(ctrl, layout)
    return canvas


# Compatibility for existing callers and their patch points. New integrations
# use the public names; both names initially refer to the same callable.
_frame = frame_of
_ocr = ocr_roi


def _context_layout(context: Any, image: np.ndarray | None = None) -> ViewportLayout:
    if image is not None:
        return layout_of_frame(image)
    from .device_port import AndroidContextBridge, DevicePort

    if isinstance(context, AndroidContextBridge):
        return context.port.layout_of()
    if isinstance(context, DevicePort):
        return context.layout_of()
    ctrl = getattr(getattr(context, "tasker", None), "controller", None)
    return controller_layout(ctrl) or ViewportLayout.from_frame(None)


def _click(context: Any, x: int, y: int) -> bool:
    ctrl = context.tasker.controller
    cx, cy = canvas_point_to_controller(ctrl, int(x), int(y))
    return bool(ctrl.post_click(cx, cy).wait().succeeded)


def _swipe(context: Any, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> bool:
    ctrl = context.tasker.controller
    sx1, sy1 = canvas_point_to_controller(ctrl, int(x1), int(y1))
    sx2, sy2 = canvas_point_to_controller(ctrl, int(x2), int(y2))
    return bool(ctrl.post_swipe(sx1, sy1, sx2, sy2, int(duration_ms)).wait().succeeded)


def _rank_start(context: Any, rank: League) -> bool:
    layout = _context_layout(context)
    tx, ty = layout.point_to_canvas((LEAGUE_CENTERS[int(rank)], 106), "center", v_anchor="top")
    if not _click(context, tx, ty):
        return False
    for _ in range(15):
        time.sleep(.4)
        image = _frame(context)
        result = recognize(context, "多人准备_仅拥有已开启", image)
        if selected_league(image) == rank and result and result.hit:
            return True
    return False


def _rank_end(context: Any, rank: League) -> bool:
    """Anchor at the previous rank's right edge via the next rank's start."""
    if rank == League.LEGEND or not _rank_start(context, League(int(rank) + 1)):
        return False
    for _ in range(5):
        layout = _context_layout(context)
        x1, y1 = layout.point_to_canvas((600, 420), "center", v_anchor="center")
        x2, y2 = layout.point_to_canvas((1000, 420), "center", v_anchor="center")
        if not _swipe(context, x1, y1, x2, y2, 320):
            return False
        time.sleep(.6)
        image = _frame(context)
        owned = recognize(context, "多人准备_仅拥有已开启", image)
        if selected_league(image) == rank and owned and owned.hit:
            return True
    return False


def _fingerprint(records: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple((item["vehicle"] or {}).get("id", "?") for item in records)


def _read_records(context: Any, image: np.ndarray, rank: League,
                  catalog: list[dict[str, Any]]) -> tuple[np.ndarray, list[dict[str, Any]], bool]:
    """Retry an unsettled page; never silently skip an unidentified car."""
    records: list[dict[str, Any]] = []
    for attempt in range(5):
        if attempt:
            time.sleep(.6)
            image = _frame(context)
            if selected_league(image) != rank:
                return image, [], False
            owned = recognize(context, "多人准备_仅拥有已开启", image)
            if not owned or not owned.hit:
                return image, [], False
        layout = _context_layout(context, image)
        list_roi = layout.roi_xywh_to_canvas((0, 190, 1280, 480), "stretch", v_anchor="center")
        words = _ocr(context, image, list_roi)
        records = read_page(image, words, catalog, retry_ocr=lambda roi: _ocr(context, image, roi))
        if records and all(item["vehicle"] is not None for item in records):
            return image, records, True
    return image, records, False


def scan_rank(context: Any, rank: League, catalog: list[dict[str, Any]],
              max_pages: int = 50, stop_when: str | None = None) -> tuple[dict[str, dict[str, Any]], str, int]:
    if not _rank_start(context, rank):
        return {}, "rank_not_ready", 0
    found: dict[str, dict[str, Any]] = {}
    previous_fingerprint: tuple[str, ...] | None = None
    previous_image: np.ndarray | None = None
    repeats = 0
    for page in range(1, max_pages + 1):
        image = _frame(context)
        current = selected_league(image)
        if current != rank:
            return found, "league_boundary" if current is not None else "rank_unknown", page - 1
        result = recognize(context, "多人准备_仅拥有已开启", image)
        if not result or not result.hit:
            return found, "owned_filter_lost", page - 1
        image, records, complete = _read_records(context, image, rank, catalog)
        if not complete:
            return found, "ocr_incomplete", page - 1
        fingerprint = _fingerprint(records)
        layout = _context_layout(context, image)
        if previous_image is not None:
            y0 = max(0, int(round(layout.y_to_canvas(190, "center"))))
            y1 = min(int(image.shape[0]), int(round(layout.y_to_canvas(665, "center"))))
            py1 = min(int(previous_image.shape[0]), y1)
            first = cv2.resize(cv2.cvtColor(previous_image[y0:py1], cv2.COLOR_BGR2GRAY), (160, 60))
            second = cv2.resize(cv2.cvtColor(image[y0:y1], cv2.COLOR_BGR2GRAY), (160, 60))
            distance = float(np.mean(cv2.absdiff(first, second)))
            repeats = repeats + 1 if fingerprint == previous_fingerprint and distance < 3 else 0
            if repeats >= 2:
                return found, "edge_reached", page
        for item in records:
            vehicle = item["vehicle"]
            if vehicle and vehicle["id"] not in found:
                found[vehicle["id"]] = {**item, "page": page, "league": rank.label}
        # A dry priority car is still a resolved candidate. Stop here so the
        # next priority can be searched without sweeping to the rank boundary.
        if stop_when and stop_when in found:
            return found, "target_visible", page
        previous_image, previous_fingerprint = image, fingerprint
        if page == max_pages:
            break
        x1, y1_s = layout.point_to_canvas((1000, 420), "center", v_anchor="center")
        x2, y2_s = layout.point_to_canvas((600, 420), "center", v_anchor="center")
        if not _swipe(context, x1, y1_s, x2, y2_s, 320):
            return found, "swipe_failed", page
        time.sleep(.55)
    return found, "page_limit", max_pages


def _detail_ready(context: Any) -> bool:
    for attempt in range(3):
        if attempt:
            time.sleep(.6)
        image = _frame(context)
        detail = recognize(context, "多人运行时_车辆详情通用", image)
        if not detail or not detail.hit:
            continue
        # The list card establishes identity before the safe car-body click.
        # Long detail names scroll and can OCR as a different catalog variant.
        layout = _context_layout(context, image)
        fuel_roi = layout.roi_xywh_to_canvas((460, 623, 260, 70), "center", v_anchor="bottom")
        fuel = parse_fuel(_ocr(context, image, fuel_roi))
        if fuel is None:
            continue
        if fuel <= 0:
            return False
        if any((result := recognize(context, node, image)) and result.hit
               for node in ("TouchDrive_已开启", "TouchDrive_点击开")):
            return True
    return False


def _back_to_list(context: Any) -> bool:
    layout = _context_layout(context)
    bx, by = layout.point_to_canvas((40, 30), "left", v_anchor="top")
    if not _click(context, bx, by):
        return False
    for _ in range(15):
        time.sleep(.4)
        image = _frame(context)
        result = recognize(context, "多人准备_仅拥有已开启", image)
        if result and result.hit:
            return True
    return False


def _open_visible_card(context: Any, card: dict[str, Any]) -> bool | None:
    """Open an OCR-identified card while it is still visible on the current page."""
    if not _click(context, *card["target"]):
        return None
    time.sleep(.8)
    if _detail_ready(context):
        return True
    return False if _back_to_list(context) else None


def _search_and_open(context: Any, rank: League, expected_id: str,
                     catalog: list[dict[str, Any]], reverse: bool,
                     max_pages: int) -> bool | None:
    anchored = _rank_end(context, rank) if reverse else _rank_start(context, rank)
    if not anchored:
        return None
    previous_image: np.ndarray | None = None
    previous_fingerprint: tuple[str, ...] | None = None
    repeats = 0
    for page in range(max_pages):
        image = _frame(context)
        if selected_league(image) != rank:
            return None
        owned = recognize(context, "多人准备_仅拥有已开启", image)
        if not owned or not owned.hit:
            return None
        image, visible, complete = _read_records(context, image, rank, catalog)
        if not complete:
            return None
        choice = next((card for card in visible if card["vehicle"] and card["vehicle"]["id"] == expected_id), None)
        if choice is not None:
            return _open_visible_card(context, choice)
        layout = _context_layout(context, image)
        if previous_image is not None:
            y0 = max(0, int(round(layout.y_to_canvas(190, "center"))))
            y1 = min(int(image.shape[0]), int(round(layout.y_to_canvas(665, "center"))))
            py1 = min(int(previous_image.shape[0]), y1)
            first = cv2.resize(cv2.cvtColor(previous_image[y0:py1], cv2.COLOR_BGR2GRAY), (160, 60))
            second = cv2.resize(cv2.cvtColor(image[y0:y1], cv2.COLOR_BGR2GRAY), (160, 60))
            distance = float(np.mean(cv2.absdiff(first, second)))
            fingerprint = _fingerprint(visible)
            repeats = repeats + 1 if fingerprint == previous_fingerprint and distance < 3 else 0
            if repeats >= 2:
                return None
        previous_image, previous_fingerprint = image, _fingerprint(visible)
        if page == max_pages - 1:
            break
        begin, end = ((600, 1000) if reverse else (1000, 600))
        x1, y1_s = layout.point_to_canvas((begin, 420), "center", v_anchor="center")
        x2, y2_s = layout.point_to_canvas((end, 420), "center", v_anchor="center")
        if not _swipe(context, x1, y1_s, x2, y2_s, 320):
            return None
        time.sleep(.55)
    return None


def _open_vehicle(context: Any, rank: League, expected_id: str,
                  catalog: list[dict[str, Any]], max_pages: int = 50) -> bool | None:
    """Re-find by OCR, preferring the right edge where priority cars cluster."""
    if rank != League.LEGEND:
        opened = _search_and_open(context, rank, expected_id, catalog, True, max_pages)
        if opened is not None:
            return opened
    return _search_and_open(context, rank, expected_id, catalog, False, max_pages)


def select_recommended(context: Any, root: Path, player_league: str,
                       catalog: dict[str, Any], rotation: dict[str, Any],
                       strategy: dict[str, Any]) -> dict[str, Any]:
    """Select the first usable priority; leave the list ready for reverse fallback otherwise."""
    planned = planned_vehicles(player_league, catalog, rotation, strategy)
    by_rank: dict[League, tuple[dict[str, dict[str, Any]], str, int]] = {}
    report: dict[str, Any] = {"player_league": player_league, "priority_count": len(planned),
                              "rank_scans": {}, "attempted": [], "status": "fallback"}
    rejected: set[str] = set()
    for car in planned:
        rank = League.from_label(car["league"])
        if rank not in by_rank:
            result = scan_rank(context, rank, catalog["vehicles"], stop_when=car["catalog_id"])
            if result[1] == "target_visible":
                report["rank_scans"][rank.label] = {"status": "target_visible", "pages": result[2],
                                                     "recognized": len(result[0])}
                card = result[0][car["catalog_id"]]
                if card["fuel"] != 0:
                    report["attempted"].append(car["catalog_id"])
                    opened = _open_visible_card(context, card)
                    if opened is None:
                        report["status"] = "scan_error"
                        return report
                    if opened:
                        report["status"] = "selected"
                        report["vehicle_id"] = car["catalog_id"]
                        report["vehicle_name"] = car["title"]
                        return report
                # The next car gets its own bounded first-pass search. The
                # old full-rank rescan caused 599 to be found only on return.
                rejected.add(car["catalog_id"])
                continue
            by_rank[rank] = result
            report["rank_scans"][rank.label] = {"status": result[1], "pages": result[2],
                                                 "recognized": len(result[0])}
            if result[1] not in {"league_boundary", "edge_reached"}:
                if result[1] == "ocr_incomplete":
                    snapshot = root / "debug" / "selection_ocr_failure.png"
                    snapshot.parent.mkdir(parents=True, exist_ok=True)
                    cv2.imwrite(str(snapshot), _frame(context))
                    report["diagnostic_image"] = str(snapshot)
                report["status"] = "scan_error"
                return report
        card = by_rank[rank][0].get(car["catalog_id"])
        if card is None or card["fuel"] == 0 or car["catalog_id"] in rejected:
            continue
        report["attempted"].append(car["catalog_id"])
        opened = _open_vehicle(context, rank, car["catalog_id"], catalog["vehicles"])
        if opened is None:
            report["status"] = "scan_error"
            return report
        if opened:
            report["status"] = "selected"
            report["vehicle_id"] = car["catalog_id"]
            report["vehicle_name"] = car["title"]
            return report
        image = _frame(context)
        if not (result := recognize(context, "多人准备_仅拥有已开启", image)) or not result.hit:
            report["status"] = "unexpected_screen"
            return report
    return report
