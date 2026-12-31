"""F1 car slot range syntax (`1-20`, `1-5, 7, 10-12`) & engine policy/tracker integration tests."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from ma9_agent import car_slots
from ma9_agent.engine.car_picker import (
    CarCandidate,
    DailyEventCarPolicy,
    LootCarPolicy,
    PolicyAction,
    ScanSummary,
    SlotIndexTracker,
    format_compact_slot_spec,
    format_slot_summary_zh,
    parse_car_slot_spec,
    parse_car_slot_spec_detailed,
)
from ma9_agent.engine.classic_selection import build_classic_strategy_and_ranks
from ma9_agent.engine.loot_host import _resolve_loot_policy_config


def _cand(vid: str, slot: int | None, *, fuel: int = 3, stars: int = 3, max_stars: int = 3) -> CarCandidate:
    return CarCandidate(
        vehicle_id=vid,
        title=vid.upper(),
        score=1800,
        max_score=1900,
        fuel=fuel,
        capacity=5,
        stars=stars,
        max_stars=max_stars,
        point=(200, 300),
        box=(100, 200, 300, 200),
        playable=(fuel > 0),
        uncertain=False,
        reason="ready" if fuel > 0 else "no_fuel",
        slot=slot,
    )


class CarSlotRangesTests(unittest.TestCase):
    def test_range_parser_mixed_fullwidth_dedup_invalid_and_caps(self):
        self.assertEqual(parse_car_slot_spec("1-20"), tuple(range(1, 21)))
        self.assertEqual(parse_car_slot_spec("1-5, 7, 10-12"), (1, 2, 3, 4, 5, 7, 10, 11, 12))
        self.assertEqual(parse_car_slot_spec("１～３，２－４；７、１０—１２"), (1, 2, 3, 4, 7, 10, 11, 12))
        self.assertEqual(parse_car_slot_spec("1 - 3 2 ~ 4"), (1, 2, 3, 4))

        # Reversed range, zero, leading-zero, and garbage tokens ignored leniently with summary.
        res = parse_car_slot_spec_detailed("5-1, 0, 01, abc, 1-3, 7, 10-11")
        self.assertEqual(res.slots, (1, 2, 3, 7, 10, 11))
        self.assertEqual(res.ignored, ("5-1", "0", "01", "abc"))
        self.assertEqual(res.summary_zh, "已解析 6 个顺位：1~3, 7, 10~11")
        self.assertEqual(format_compact_slot_spec(res.slots), "1-3,7,10-11")
        self.assertEqual(format_slot_summary_zh(()), "留空=自动挑选有油可用车")

        # Per-range cap 200 and total cap 500.
        capped = parse_car_slot_spec_detailed("1-300")
        self.assertTrue(capped.truncated)
        self.assertEqual(len(capped.slots), 200)
        self.assertEqual((capped.slots[0], capped.slots[-1]), (1, 200))

        total_capped = parse_car_slot_spec_detailed("1-200, 201-400, 401-600")
        self.assertTrue(total_capped.truncated)
        self.assertEqual(len(total_capped.slots), 500)

    def test_strict_car_slots_supports_ranges_while_preserving_rejections(self):
        self.assertEqual(car_slots.slot_order("1-5, 7, 10-12"), (1, 2, 3, 4, 5, 7, 10, 11, 12))
        ord_with_total = car_slots.league_order("1-12/20")
        self.assertEqual(ord_with_total, tuple(range(1, 13)))
        self.assertEqual(ord_with_total.total, 20)
        for bad in ("", "0", "01", "201", "1,1", "5-1", "1-3, 2-4", "5/4"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                car_slots.league_order(bad)

    def test_slot_index_tracker_and_daily_loot_and_event_policies_advance_across_viewports(self):
        tracker = SlotIndexTracker()
        p0 = tracker.assign([_cand("a", 1, fuel=0), _cand("b", 2, fuel=0), _cand("c", 3, fuel=0), _cand("d", 4, fuel=0)], at_left=True)
        self.assertEqual([c.slot for c in p0], [1, 2, 3, 4])
        # Page 1 overlaps c(3), d(4) and reveals e(5), f(6)
        p1 = tracker.assign([_cand("c", 1, fuel=0), _cand("d", 2, fuel=0), _cand("e", 3, fuel=2), _cand("f", 4, fuel=3)], at_left=False)
        self.assertEqual([c.slot for c in p1], [3, 4, 5, 6])

        # LootCarPolicy with 1-10 skips drained 1-4 -> SCROLL_NEXT -> picks slot 5 on page 1.
        loot_pol = LootCarPolicy(slot_order=parse_car_slot_spec("1-10"))
        s0 = ScanSummary(0, True, False, False, 0, candidates_seen=tuple(p0))
        self.assertEqual(loot_pol.decide(p0, s0)[0], PolicyAction.SCROLL_NEXT)
        s1 = ScanSummary(1, False, False, False, 0, candidates_seen=tuple(p0) + tuple(p1))
        act, picked, reason = loot_pol.decide(p1, s1)
        self.assertEqual((act, picked.vehicle_id, reason), (PolicyAction.PICK, "e", "slot_5_ready"))

        # DailyEventCarPolicy respects explicit slot priority (6 before 5).
        ev_pol = DailyEventCarPolicy(slot_order=parse_car_slot_spec("6, 5"))
        act2, picked2, reason2 = ev_pol.decide(p1, s1)
        self.assertEqual((act2, picked2.vehicle_id, reason2), (PolicyAction.PICK, "f", "slot_6_ready"))

        # If target slot 10 is before slot 5 and unseen, DailyEventCarPolicy scrolls right first.
        ev_pol_rev = DailyEventCarPolicy(slot_order=(10, 5))
        self.assertEqual(ev_pol_rev.decide(p1, s1)[0], PolicyAction.SCROLL_NEXT)
        # Once swept_to_end without slot 10, rewinds or picks slot 5!
        s_end = replace(s1, at_right_edge=True, swept_to_end=True)
        self.assertEqual(ev_pol_rev.decide(p1, s_end)[:2], (PolicyAction.PICK, p1[2]))

    def test_loot_host_and_classic_selection_accept_slot_range_options(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_host = SimpleNamespace(context=SimpleNamespace(), root=root, data_root=root)
            prio, slots = _resolve_loot_policy_config(fake_host, {"car_slot_spec": "1-5, 7"})
            self.assertEqual(prio, ())
            self.assertEqual(slots, (1, 2, 3, 4, 5, 7))

            repo_root = Path(__file__).resolve().parents[2]
            fake_classic_host = SimpleNamespace(context=SimpleNamespace(), root=repo_root, data_root=root)
            strat, _ = build_classic_strategy_and_ranks(
                fake_classic_host,
                {"leagues": {"青铜": ["CAR_A"]}},
                {"league_slot_orders": {"青铜": "1-4"}, "allow_lower_league_fallback": True},
            )
            self.assertEqual(strat["_car_slots"]["青铜"], (1, 2, 3, 4))
            self.assertIsInstance(strat["_car_slots"]["青铜"], car_slots.SlotOrder)
            self.assertTrue(strat["allow_lower_league_fallback"])

    def test_20_9_widescreen_half_exposed_columns_never_drift_slots_9_10_11(self):
        """1600x720 (20:9) multi-step swipes with clipped left/right edge columns keep exact 9/10/11 slots."""
        def grid_cand(vid: str | None, x: int, row: int, *, w: int = 454, fuel: int = 3) -> CarCandidate:
            y = 195 if row == 0 else 432
            return CarCandidate(
                vehicle_id=vid,
                title=vid.upper() if vid else "",
                score=2200,
                max_score=2400,
                fuel=fuel,
                capacity=5,
                stars=4,
                max_stars=4,
                point=(x + w // 2, y + 113),
                box=(x, y, w, 227),
                playable=(fuel > 0 and vid is not None),
                uncertain=(vid is None),
                reason="ready" if (fuel > 0 and vid is not None) else "edge_partial",
            )

        # Case 1: Viewport 0 (1600x720) has 3 complete columns (1..6) + half-exposed right col 3
        # where ONLY bottom card (car8, row=1) was detected (top card car7 clipped/occluded).
        # Old linear tracker mislabeled car8 as slot 7, causing car11 to become slot 10!
        tracker = SlotIndexTracker()
        vp0 = tracker.assign([
            grid_cand("car1", 96, 0, fuel=0), grid_cand("car2", 96, 1, fuel=0),
            grid_cand("car3", 572, 0, fuel=0), grid_cand("car4", 572, 1, fuel=0),
            grid_cand("car5", 1048, 0, fuel=0), grid_cand("car6", 1048, 1, fuel=0),
            grid_cand("car8", 1524, 1, w=340, fuel=0),  # half-exposed right edge, bottom row ONLY
        ], at_left=True)
        self.assertEqual([(c.vehicle_id, c.slot) for c in vp0], [
            ("car1", 1), ("car2", 2), ("car3", 3), ("car4", 4),
            ("car5", 5), ("car6", 6), ("car8", 8),
        ])

        # Viewport 1 after swipe: left edge half-exposed col 2 (car6 bottom only),
        # full cols 3 (7,8) & 4 (9,10), plus half-exposed right col 5 (11,12).
        vp1 = tracker.assign([
            grid_cand("car6", 4, 1, w=330, fuel=0),
            grid_cand("car7", 480, 0, fuel=0), grid_cand("car8", 480, 1, fuel=0),
            grid_cand("car9", 956, 0, fuel=3), grid_cand("car10", 956, 1, fuel=3),
            grid_cand("car11", 1432, 0, w=350, fuel=3), grid_cand("car12", 1432, 1, w=350, fuel=3),
        ], at_left=False)
        self.assertEqual([(c.vehicle_id, c.slot) for c in vp1], [
            ("car6", 6), ("car7", 7), ("car8", 8),
            ("car9", 9), ("car10", 10), ("car11", 11), ("car12", 12),
        ])

        # Policy configured with slot 10 MUST pick exact car10 (NEVER car11!)
        pol10 = DailyEventCarPolicy(slot_order=parse_car_slot_spec("10"))
        summary = ScanSummary(1, False, False, False, 0, candidates_seen=tuple(vp0) + tuple(vp1))
        act, picked, reason = pol10.decide(vp1, summary)
        self.assertEqual((act, picked.vehicle_id, reason), (PolicyAction.PICK, "car10", "slot_10_ready"))

        # Case 2: Unidentifiable clipped edge card at right of vp0 + wide zero-overlap swipe
        # MUST NOT corrupt parity of slots 7..12.
        tracker2 = SlotIndexTracker()
        origin = [
            grid_cand("c1", 96, 0, fuel=0), grid_cand("c2", 96, 1, fuel=0),
            grid_cand("c3", 572, 0, fuel=0), grid_cand("c4", 572, 1, fuel=0),
            grid_cand("c5", 1048, 0, fuel=0), grid_cand("c6", 1048, 1, fuel=0),
            grid_cand(None, 1524, 0, w=180, fuel=0),  # unidentifiable narrow clipped sliver
        ]
        tracker2.assign(origin, at_left=True)
        vp_jump = tracker2.assign([
            grid_cand("c7", 96, 0, fuel=0), grid_cand("c8", 96, 1, fuel=0),
            grid_cand("c9", 572, 0, fuel=3), grid_cand("c10", 572, 1, fuel=3),
            grid_cand("c11", 1048, 0, fuel=3), grid_cand("c12", 1048, 1, fuel=3),
        ], at_left=False)
        # No shared vehicle proves the distance of this jump. Do not invent a slot.
        self.assertEqual([c.vehicle_id for c in vp_jump], [f"c{i}" for i in range(7, 13)])
        self.assertTrue(all(c.slot is None for c in vp_jump))

        # Case 3: Missing middle column (col 3 unreadable/skipped) still aligns col 4 to 9/10 via pitch!
        tracker2.assign(origin, at_left=True)  # Re-establish the left edge after losing overlap.
        vp_gap = tracker2.assign([
            grid_cand("c5", 96, 0, fuel=0), grid_cand("c6", 96, 1, fuel=0),
            # col 3 at x=572 skipped entirely
            grid_cand("c9", 1048, 0, fuel=3), grid_cand("c10", 1048, 1, fuel=3),
        ], at_left=False)
        self.assertEqual([(c.vehicle_id, c.slot) for c in vp_gap], [
            ("c5", 5), ("c6", 6), ("c9", 9), ("c10", 10),
        ])

    def test_top_edge_touch_clearance_avoids_android_status_bar_across_all_aspects(self):
        """Top-edge controls (close X, back, home) and swipe Y stay strictly >= 0.035 * H on 20:9/16:10/16:9."""
        import numpy as np
        from ma9_agent.popup_vision import modal_close_evidence
        from ma9_agent.screen_evidence import TOP_EDGE_SAFE_RATIO, back_arrow_point, min_top_safe_y
        from ma9_agent.viewport import layout_of_frame

        self.assertAlmostEqual(TOP_EDGE_SAFE_RATIO, 0.035)
        for h, w in ((720, 1280), (802, 1280), (720, 1600)):
            min_y = min_top_safe_y(h)
            self.assertGreaterEqual(min_y, h * 0.035)
            frame = np.zeros((h, w, 3), dtype=np.uint8)
            layout = layout_of_frame(frame)

            # 1) Garage / gallery / trial / condition horizontal swipe Y coordinates
            for ref_y, v_anc in ((345, "center"), (585, "bottom"), (374, "center")):
                _, sy = layout.point_to_canvas((640, ref_y), "center", v_anchor=v_anc)
                self.assertGreaterEqual(sy, min_y, (w, h, ref_y))

            # 2) Modal close X search bounds (pink X & white X)
            _, pink_y0 = 0, max(min_y, round(layout.y_to_canvas(73, "top")))
            _, white_y0, _, _ = layout.bounds_ltrb_to_canvas((880, 70, 1230, 270), "center", v_anchor="center")
            self.assertGreaterEqual(pink_y0, min_y, (w, h))
            self.assertGreaterEqual(white_y0, min_y, (w, h))

            # 3) Standard back & home anchor Y
            _, back_y = layout.point_to_canvas((40, 30), "left", v_anchor="top")
            _, home_y = layout.point_to_canvas((1250, 30), "right", v_anchor="top")
            self.assertGreaterEqual(back_y, min_y, (w, h))
            self.assertGreaterEqual(home_y, min_y, (w, h))

            # 4) Paint narrow top-left back chevron and verify returned touch Y >= min_y
            frame[:48, :58] = 255
            for px, py in ((32, 28), (42, 16), (42, 40)):
                frame[py:py + 4, px:px + 4] = 0
            pt = back_arrow_point(frame)
            self.assertIsNotNone(pt)
            self.assertGreaterEqual(pt[1], min_y, (w, h, pt))

            # 5) Even on a dimmed frame with pink pixels at very top edge (y=5..22), modal_close_evidence ignores them
            dim = np.zeros((h, w, 3), dtype=np.uint8)
            dim[4:22, w - 90:w - 40] = (90, 20, 235)  # BGR pink inside forbidden status bar strip
            ev = modal_close_evidence(dim, bgr=True)
            self.assertIsNone(ev.point, (w, h, ev))


if __name__ == "__main__":
    unittest.main()
