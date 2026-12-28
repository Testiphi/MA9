"""Same-event car-picker column memory tests (P1-3): same col, adjacent col, and full-scan fallback."""
from __future__ import annotations

from types import SimpleNamespace as NS
import unittest

import numpy as np

from ma9_agent.engine.car_picker import (
    CarCandidate,
    CarPicker,
    DailyEventCarPolicy,
    EventColumnMemory,
    PickerStatus,
    match_in_columns,
)
from ma9_agent.engine.evidence import Observation, PageRead, PageSpec, Risk, RiskReport, Sighting


def _cand(vid: str, title: str, x: int, y: int = 300, *, fuel: int = 4, score: int = 3500) -> CarCandidate:
    return CarCandidate(
        vehicle_id=vid,
        title=title,
        score=score,
        max_score=score,
        fuel=fuel,
        capacity=6,
        stars=5,
        max_stars=5,
        point=(x, y),
        box=(x - 110, y - 90, x + 110, y + 90),
        playable=fuel > 0,
        uncertain=False,
        reason="ready" if fuel > 0 else "empty",
    )


def _garage_sighting(seq: int, page: str = "garage", *, frame: np.ndarray | None = None) -> Sighting:
    f = np.full((720, 1280, 3), 40 + (seq % 5) * 10, dtype=np.uint8) if frame is None else frame
    obs = Observation(seq=seq, at=float(seq), frame=f, rows=(), complete=True)
    spec = PageSpec(page, lambda _: None)
    return Sighting(obs, page, PageRead((page,), {}), spec, RiskReport(Risk.CLEAR), RiskReport(Risk.CLEAR))


def _detail_sighting(seq: int, *, score: int = 3500, fuel: int = 4) -> Sighting:
    f = np.full((720, 1280, 3), 60, dtype=np.uint8)
    obs = Observation(seq=seq, at=float(seq), frame=f, rows=(), complete=True)
    facts = dict(
        touchdrive=True, playable=True, fuel=fuel, tank=6, score=score,
        figures=("320.0", "80.0", "65.0", "70.0"), blocked=None,
    )
    spec = PageSpec("detail", lambda _: None)
    return Sighting(obs, "detail", PageRead(("detail",), facts), spec, RiskReport(Risk.CLEAR), RiskReport(Risk.CLEAR))


class _FakeScroller:
    def __init__(self, viewports: list[tuple[np.ndarray, list[CarCandidate]]]):
        self.garage_pages = frozenset({"garage"})
        self.viewports = viewports
        self.idx = 0
        self.seq = 1
        self.origin_calls = 0
        self.steps: list[str] = []
        self.last_settled: Sighting | None = None

    def _sight(self) -> Sighting:
        self.seq += 1
        frame = self.viewports[self.idx][0]
        s = _garage_sighting(self.seq, frame=frame)
        self.last_settled = s
        return s

    def at_origin(self, _seen) -> bool:
        return self.idx == 0

    def wait_settled_garage(self) -> Sighting:
        return self._sight()

    def ensure_origin(self, *, arrival=None):
        self.origin_calls += 1
        self.idx = 0
        return self._sight(), True

    def step(self, direction: str, *, before=None):
        self.steps.append(direction)
        old = self.idx
        if direction == "next":
            self.idx = min(len(self.viewports) - 1, self.idx + 1)
        else:
            self.idx = max(0, self.idx - 1)
        moved = self.idx != old
        s = self._sight()
        return moved, self.idx == 0, self.idx == len(self.viewports) - 1


class _FakeReader:
    def __init__(self, scroller: _FakeScroller):
        self.scroller = scroller
        self.last_locked_tier_reached = False
        self.last_at_tail = False
        self.last_active_tier = None

    def read_visible(self, frame, rows, **kwargs):
        return list(self.scroller.viewports[self.scroller.idx][1])


class _FakeGateway:
    def __init__(self, scroller: _FakeScroller):
        self.scroller = scroller
        self.in_detail = False
        self.detail_score = 3500
        self.detail_fuel = 4
        self.tracker = NS(last=None, streak=2)
        self.purse = NS(read=lambda _facts: None)
        self.seq = 100

    def foreign_input(self):
        pass

    def look(self, **kwargs):
        self.seq += 1
        if self.in_detail:
            s = _detail_sighting(self.seq, score=self.detail_score, fuel=self.detail_fuel)
        else:
            s = _garage_sighting(self.seq, frame=self.scroller.viewports[self.scroller.idx][0])
        self.tracker.last = s
        return s


class CarPickerColumnMemoryTests(unittest.TestCase):
    def _frame(self, val: int) -> np.ndarray:
        return np.full((720, 1280, 3), val, dtype=np.uint8)

    def test_match_in_columns_prefers_same_column_then_adjacent_and_rejects_far_column(self):
        mem = EventColumnMemory()
        mem.remember("daily.cups:D", _cand("ktm", "KTM X-Bow GTX", 360), swipes_from_origin=1)
        bm = mem.get("daily.cups:D")
        self.assertIsNotNone(bm)
        # Same column
        m1, z1 = match_in_columns([_cand("ktm", "KTM X-Bow GTX", 385)], bm)
        self.assertIsNotNone(m1)
        self.assertEqual(z1, "same_col")
        # Adjacent ±1 column (~280px shift)
        m2, z2 = match_in_columns([_cand("ktm", "KTM X-Bow GTX", 640)], bm)
        self.assertIsNotNone(m2)
        self.assertEqual(z2, "adjacent_col")
        # Far column (> 1.85 * col_width away) rejected unless allow_adjacent_viewport=True
        m3, z3 = match_in_columns([_cand("ktm", "KTM X-Bow GTX", 1080)], bm)
        self.assertIsNone(m3)
        self.assertEqual(z3, "")

    def test_same_event_remembers_column_hits_same_and_adjacent_col_and_never_leaks_across_events(self):
        mem = EventColumnMemory()
        target = _cand("car_b", "DS E-Tense", 640, score=1976)
        other_a = _cand("car_a", "Mitsubishi Lancer", 300, score=1381)
        other_c = _cand("car_c", "Chevrolet Camaro LT", 940, score=1900)
        viewports = [
            (self._frame(20), [other_a]),
            (self._frame(80), [other_a, target, other_c]),
        ]
        clock = NS(sleep=lambda _: None)

        # Round 1: full scan finds car_b at swipe=1, x=640 -> remembered under "daily.cups:D".
        sc1 = _FakeScroller(viewports)
        gw1 = _FakeGateway(sc1)
        pol1 = DailyEventCarPolicy(priority_cars=("DS E-Tense",), allow_any_fallback=False)
        taps1 = []

        def tap1(x, y):
            taps1.append((x, y))
            gw1.in_detail = True
            gw1.detail_score = 1976
            return True

        p1 = CarPicker(gw1, clock, _FakeReader(sc1), sc1, pol1, tap_fn=tap1, column_memory=mem, event_key="daily.cups:D")
        res1 = p1.pick()
        self.assertEqual(res1.status, PickerStatus.READY)
        self.assertEqual(mem.get("daily.cups:D").swipes_from_origin, 1)
        self.assertEqual(mem.get("daily.cups:D").col_x, 640)

        # Round 2 (same event, car shifted into adjacent column x=880 on already-settled viewport):
        # hits immediately WITHOUT calling ensure_origin() or swiping!
        shifted_views = [
            (self._frame(20), [other_a]),
            (self._frame(80), [other_a, _cand("car_b", "DS E-Tense", 880, score=1976)]),
        ]
        sc2 = _FakeScroller(shifted_views)
        sc2.idx = 1  # Already on viewport 1
        gw2 = _FakeGateway(sc2)
        taps2 = []

        def tap2(x, y):
            taps2.append((x, y))
            gw2.in_detail = True
            gw2.detail_score = 1976
            return True

        p2 = CarPicker(gw2, clock, _FakeReader(sc2), sc2, pol1, tap_fn=tap2, column_memory=mem, event_key="daily.cups:D")
        res2 = p2.pick()
        self.assertEqual(res2.status, PickerStatus.READY)
        self.assertEqual(sc2.origin_calls, 0)
        self.assertEqual(sc2.steps, [])
        self.assertEqual(taps2, [(880, 300)])

        # Different event key ("daily.cups:C") has no bookmark -> performs regular full scan.
        sc3 = _FakeScroller(viewports)
        gw3 = _FakeGateway(sc3)
        p3 = CarPicker(gw3, clock, _FakeReader(sc3), sc3, pol1, tap_fn=lambda x, y: setattr(gw3, "in_detail", True) or True,
                       column_memory=mem, event_key="daily.cups:C")
        gw3.detail_score = 1976
        res3 = p3.pick()
        self.assertEqual(res3.status, PickerStatus.READY)
        self.assertEqual(sc3.origin_calls, 1)

    def test_mismatch_or_drained_car_invalidates_memory_and_falls_back_to_regular_scan(self):
        mem = EventColumnMemory()
        mem.remember("daily.cups:D", _cand("car_b", "DS E-Tense", 640, score=1976), swipes_from_origin=1)
        fallback_car = _cand("car_z", "BMW Z4", 360, score=1800)
        # Remembered car_b is gone from swipe=1 (e.g. garage order shifted / drained); fallback_car sits at origin!
        views = [
            (self._frame(20), [fallback_car]),
            (self._frame(80), [_cand("car_x", "Empty Car", 640, fuel=0, score=1500)]),
        ]
        sc = _FakeScroller(views)
        sc.idx = 1
        gw = _FakeGateway(sc)
        gw.detail_score = 1800
        pol = DailyEventCarPolicy(priority_cars=("DS E-Tense",), allow_any_fallback=True)
        clock = NS(sleep=lambda _: None)

        def tap(x, y):
            gw.in_detail = True
            return True

        p = CarPicker(gw, clock, _FakeReader(sc), sc, pol, tap_fn=tap, column_memory=mem, event_key="daily.cups:D")
        res = p.pick()
        self.assertEqual(res.status, PickerStatus.READY)
        self.assertEqual(res.candidate.title, "BMW Z4")
        # Memory updated to the newly landed fallback car at origin (swipes=0).
        self.assertEqual(mem.get("daily.cups:D").swipes_from_origin, 0)
        self.assertEqual(mem.get("daily.cups:D").col_x, 360)


if __name__ == "__main__":
    unittest.main()
