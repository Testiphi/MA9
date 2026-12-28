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


if __name__ == "__main__":
    unittest.main()
