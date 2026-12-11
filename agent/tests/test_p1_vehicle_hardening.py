"""Offline unit tests for P1 vehicle recognition, LEGO twin disambiguation, and selection hardening."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.duel_vehicle_screen import is_duel_card_assigned_purple
from ma9_agent.models import League, Rect, VehicleObservation
from ma9_agent.race_strategy_schema import DEFAULT_BLUE_FALLBACK_MS, RECOMMENDED_BLUE_FALLBACK_MS
from ma9_agent.vehicle_screen import (
    filter_catalog_for_lego,
    is_lego_technic_card,
    is_lego_technic_title,
    match_vehicle,
    normalize_vehicle_key,
)
from ma9_agent.vehicle_selector import (
    PageTracker,
    SelectionStatus,
    VehicleSelector,
    pixel_fingerprint_2x3,
)


class P1VehicleHardeningTest(unittest.TestCase):
    def test_accent_stripping_and_brand_aliases(self) -> None:
        self.assertEqual(normalize_vehicle_key("Lamborghini Huracán EVO™"), "lamborghinihuracanevo")
        catalog = [
            {"id": "scg003s", "title": "Scuderia Cameron Glickenhaus 003S", "league": "黄金"},
            {"id": "dsetense", "title": "DS Automobiles DS E-Tense", "league": "青铜"},
            {"id": "hyundai5n", "title": "Hyundai IONIQ 5 N", "league": "白银"},
        ]
        # SCG abbreviation matches Scuderia Cameron Glickenhaus
        m1 = match_vehicle([{"text": "SCG 003S", "confidence": 0.95, "box": [10, 10, 80, 20]}], catalog)
        self.assertIsNotNone(m1)
        assert m1 is not None
        self.assertEqual(m1["id"], "scg003s")

        # OCR typo 'loniq' -> 'IONIQ'
        m2 = match_vehicle([{"text": "Hyundai loniq 5 N", "confidence": 0.95, "box": [10, 10, 80, 20]}], catalog)
        self.assertIsNotNone(m2)
        assert m2 is not None
        self.assertEqual(m2["id"], "hyundai5n")

    def test_lego_technic_twin_disambiguation(self) -> None:
        catalog = [
            {"id": "corvette_regular", "title": "Chevrolet Corvette Stingray", "league": "白银"},
            {"id": "corvette_lego", "title": "LEGO Technic Chevrolet Corvette Stingray", "league": "白银"},
        ]
        self.assertFalse(is_lego_technic_title("Chevrolet Corvette Stingray"))
        self.assertTrue(is_lego_technic_title("LEGO Technic Chevrolet Corvette Stingray"))

        card_box = (100, 195, 452, 227)
        ocr_with_badge = [
            {"text": "LEGO", "confidence": 0.92, "box": [115, 205, 50, 24]},
            {"text": "CHEVROLET", "confidence": 0.98, "box": [410, 325, 110, 20]},
            {"text": "CORVETTE STINGRAY", "confidence": 0.98, "box": [410, 348, 120, 20]},
        ]
        ocr_no_badge = ocr_with_badge[1:]
        self.assertTrue(is_lego_technic_card(ocr_with_badge, card_box))
        self.assertFalse(is_lego_technic_card(ocr_no_badge, card_box))

        # When card_is_lego=True, even if name box only reads Corvette Stingray, select LEGO twin
        name_only = ocr_with_badge[1:]
        m_lego = match_vehicle(name_only, filter_catalog_for_lego(catalog, True), League.SILVER)
        self.assertIsNotNone(m_lego)
        assert m_lego is not None
        self.assertEqual(m_lego["id"], "corvette_lego")

        # When card_is_lego=False, select regular twin
        m_reg = match_vehicle(name_only, filter_catalog_for_lego(catalog, False), League.SILVER)
        self.assertIsNotNone(m_reg)
        assert m_reg is not None
        self.assertEqual(m_reg["id"], "corvette_regular")

    def test_page_tracker_pixel_fallback_when_ocr_empty(self) -> None:
        frame_a = np.full((720, 1280, 3), (40, 80, 120), dtype=np.uint8)
        frame_b = np.full((720, 1280, 3), (180, 60, 20), dtype=np.uint8)
        sig_a = pixel_fingerprint_2x3(frame_a, bgr=True)
        sig_b = pixel_fingerprint_2x3(frame_b, bgr=True)
        self.assertEqual(len(sig_a), 18)
        self.assertNotEqual(sig_a, sig_b)

        tracker = PageTracker(repeat_limit=2)
        # Without frame, empty observations return None (backward-compatible)
        self.assertIsNone(tracker.observe([]))
        # With same frame repeated 3 times, triggers PAGE_STALLED
        self.assertIsNone(tracker.observe([], frame=frame_a))
        self.assertIsNone(tracker.observe([], frame=frame_a))
        self.assertEqual(tracker.observe([], frame=frame_a), SelectionStatus.PAGE_STALLED)

        # Different frame does not stall
        tracker.reset()
        self.assertIsNone(tracker.observe([], frame=frame_a))
        self.assertIsNone(tracker.observe([], frame=frame_b))
        self.assertEqual(tracker.observe([], frame=frame_a), SelectionStatus.PAGE_REVISITED)

    def test_vehicle_selector_require_verified_fuel(self) -> None:
        obs = VehicleObservation(
            vehicle_id="car_a",
            name="Car A",
            league=League.GOLD,
            card_rect=Rect(100, 200, 450, 227),
            fuel=None,
            owned=True,
            unlocked=True,
            fully_visible=True,
            can_start=True,
        )
        # Default False preserves existing behavior
        sel_default = VehicleSelector(League.GOLD, ["car_a"])
        self.assertEqual(sel_default.rejection_reasons(obs), ())

        # Strict mode rejects unknown fuel
        sel_strict = VehicleSelector(League.GOLD, ["car_a"], require_verified_fuel=True)
        self.assertIn("fuel_unknown", sel_strict.rejection_reasons(obs))
        decision = sel_strict.choose([obs])
        self.assertEqual(decision.status, SelectionStatus.NO_ELIGIBLE_ON_PAGE)

    def test_duel_card_assigned_purple_detector(self) -> None:
        frame = np.full((720, 1280, 3), (30, 30, 30), dtype=np.uint8)
        self.assertFalse(is_duel_card_assigned_purple(frame, 100, 168, bgr=True))
        # Paint purple assigned banner strip across top of card (BGR: B=170, G=30, R=120)
        frame[175:190, 220:460] = (170, 30, 120)
        self.assertTrue(is_duel_card_assigned_purple(frame, 100, 168, bgr=True))

    def test_blue_fallback_constants(self) -> None:
        self.assertEqual(DEFAULT_BLUE_FALLBACK_MS, 480)
        self.assertEqual(RECOMMENDED_BLUE_FALLBACK_MS, 650)


if __name__ == "__main__":
    unittest.main()
