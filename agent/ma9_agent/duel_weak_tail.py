"""Bounded D tail search for the daily qualifier. Never exports a garage."""
import cv2
import numpy as np

from .duel_vehicle_runtime import (
    _gray_list, _stable_sample_visible, _swipe_page, _wait_selection_frame,
    _selection_title, _frame, _click, CLASS_X, assign_visible, stopping, wait_or_stop,
)


def tail(context, catalog, *, target_id=None, expected_performance=None, expected_stars=None, required=5):
    def move(gesture):
        if stopping(context) or not _selection_title(context, _frame(context)):
            raise RuntimeError("lost Duel garage")
        if not _swipe_page(context, gesture):
            raise RuntimeError("D tail gesture failed")
        wait_or_stop(context, 1.15)
        frame = _wait_selection_frame(context)
        if frame is None:
            raise RuntimeError("D tail transition lost")
        return frame

    if (_wait_selection_frame(context) is None or stopping(context)
            or not _click(context, CLASS_X["D"], 103)):
        raise RuntimeError("D class unavailable")
    wait_or_stop(context, 1.1)
    previous, unchanged = None, 0
    for _ in range(9):
        frame = move((1112, 460, 176, 460, 110))
        view = _gray_list(frame)
        same = previous is not None and np.mean(cv2.absdiff(previous, view)) < 3
        # The final column leaves a dark gutter beyond the rightmost card.
        edge = np.mean(frame[175:595, 1200:1260].max(axis=2) < 100) > .95
        unchanged = unchanged + 1 if same and edge else 0
        if unchanged >= 2:
            break
        previous = view
    else:
        raise RuntimeError("D tail not verified")
    found = {}
    for page in range(1, 8):
        if page > 1:
            move((480, 460, 902, 460, 750))
        frame, cards, stable, _ = _stable_sample_visible(context, catalog, target_id=target_id)
        if frame is None or stopping(context):
            raise RuntimeError("D tail sample lost")
        if not stable:
            continue
        for card in cards:
            if (card["class"] != "D" or card.get("prefix_of_longer_title")
                    or not card.get("performance") or not card["performance"][0]):
                continue
            key = card["vehicle"]["id"]
            if key == target_id:
                return assign_visible(context, key, catalog, expected_performance=expected_performance,
                                      expected_stars=expected_stars)
            # Later pages move toward stronger cars. Do not turn a clipped
            # thousands digit (1,827 -> 827) into a new weakest car.
            if (page > 1 and card["performance"][0] < 1000 and any(
                    v["page"] < page and v["performance"][0] >= 1000 for v in found.values())):
                continue
            found.setdefault(key, dict(card, page=page))
        if not target_id and len(found) >= required:
            return dict(status="edge_reached", scope="D_tail", scan_complete=False,
                        vehicles=sorted(found.values(), key=lambda c: -c["performance"][0]))
    raise RuntimeError("D tail insufficient verified cards: " + str(list(found)))
