"""Highest-score car picker for Daily Car Hunt garages.

Scans from the right-most (highest performance rank) end of the ascending hunt
carousel leftward, picking the highest-score verified fuelled car using the
local-ROI ``CardReader`` without ever touching Start or spending controls.
"""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from ...mp_stats import parse_top_bar_currencies
from .card_reader import CardReader
from .types import CarCandidate


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _balance_of(frame: Any, rows: Any) -> tuple[int, int] | None:
    vals = parse_top_bar_currencies(rows, frame=frame)
    b, c = vals.get("blue_tokens"), vals.get("coins")
    return (b, c) if type(b) is int and type(c) is int else None


def _body_patch(session: Any) -> np.ndarray:
    x0, y0, x1, y1 = session._bounds((72, 215, 1215, 655), "stretch", "center")
    return session.frame[y0:y1, x0:x1].copy()


def _same_body(a: np.ndarray | None, b: np.ndarray) -> bool:
    return a is not None and a.shape == b.shape and float(cv2.absdiff(a, b).mean()) < 4.0


def _read_cards(session: Any, reader: CardReader) -> tuple[CarCandidate, ...]:
    def reread_roi(roi: tuple[int, int, int, int]) -> list[dict]:
        return list(session.reader.read(session.ctx, session.frame, roi) or ())

    def read_line(roi: tuple[int, int, int, int]) -> list[dict]:
        return list(session.reader.read(session.ctx, session.frame, roi, only_rec=True) or ())

    return reader.read_visible(session.frame, session.rows, reread_roi=reread_roi, read_line=read_line)


def _best_playable(candidates: tuple[CarCandidate, ...]) -> CarCandidate | None:
    playable = [
        c for c in candidates
        if not c.uncertain and c.playable and type(c.fuel) is int and c.fuel > 0 and c.title
    ]
    if not playable:
        return None
    playable.sort(key=lambda c: (-(c.score or 0), -c.box[0], c.box[1]))
    return playable[0]


def _swipe_to_right_end(session: Any, max_swipes: int = 24) -> None:
    """Fast-scroll rightward to the highest-rank end of the Car Hunt carousel."""
    prev: np.ndarray | None = None
    for _ in range(max_swipes):
        session.safe()
        _require(session.car_list(), "车辆列表未出现或已变化")
        _require(_balance_of(session.frame, session.rows) == session.base.balance, "选车时余额不一致")
        body = _body_patch(session)
        if _same_body(prev, body):
            return
        prev = body
        session.swipe(
            session._pt((1040, 345), "center", "center"),
            session._pt((180, 345), "center", "center"),
            340,
        )


def _confirm_and_open(session: Any, reader: CardReader, target: CarCandidate) -> str | None:
    """Reconfirm stationary frame, balance, and card position before opening detail."""
    session.read(0.18)
    session.safe()
    _require(session.car_list(), "复核时已离开车辆列表")
    _require(_balance_of(session.frame, session.rows) == session.base.balance, "车辆复核时余额变化")
    again = _read_cards(session, reader)
    match = next(
        (
            c for c in again
            if not c.uncertain and c.playable and c.title == target.title
            and max(abs(c.point[0] - target.point[0]), abs(c.point[1] - target.point[1])) <= 12
        ),
        None,
    )
    if match is None:
        return None
    if getattr(session.args, "evidence", False):
        session.save()
    session.tap(match.point[0], match.point[1], f"查看 {match.title}")
    session.read(2.15)
    session._await_score_label(match.title)
    return match.title


def pick_highest_hunt_car(session: Any, *, max_pages: int = 32) -> str | None:
    """Seek the rightmost (highest-score) page and open the strongest fuelled hunt car."""
    reader = CardReader(session.bundle_root)
    _swipe_to_right_end(session)
    prev: np.ndarray | None = None
    unstable = 0
    for step in range(max_pages):
        session.safe()
        _require(session.car_list(), "车辆列表未出现或已变化")
        _require(_balance_of(session.frame, session.rows) == session.base.balance, "选车时余额不一致")
        candidates = _read_cards(session, reader)
        session.record(
            "cards",
            page=step,
            mode="hunt_highest",
            visible=[f"{c.title or '?'}({c.score or '?'},{c.fuel}/{c.capacity})" for c in candidates],
        )
        best = _best_playable(candidates)
        if best is not None:
            opened = _confirm_and_open(session, reader, best)
            if opened is not None:
                return opened
            if unstable < 3:
                unstable += 1
                session.read(0.32)
                continue
        unstable = 0
        body = _body_patch(session)
        if _same_body(prev, body):
            break
        prev = body
        session.swipe(
            session._pt((240, 345), "center", "center"),
            session._pt((1020, 345), "center", "center"),
            520,
        )
    return None
