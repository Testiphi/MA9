"""Player-defined slot orders and optional exact-model fallbacks."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent import car_slots as slots
from ma9_agent.daily_loot import Loot


class SlotTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file = self.root / "config/car-slots.json"
        self.file.parent.mkdir()
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    def test_scope_model_and_ordinal_are_not_transferable(self):
        title = "KTM X-Bow GTX"
        config = {"loot": {title: 6}, "classic.青铜": {title: 3}, "weekend": {"Another Car": 1}}
        self.assertIsNone(slots.choose_hint(self.root, "loot", [title]))
        self.file.write_text(json.dumps(config), encoding="utf-8-sig")
        self.assertEqual(slots.choose_hint(self.root, "loot", ["KTM X BOW GTX"]), ("KTM X BOW GTX", 6))
        self.assertEqual(slots.choose_hint(self.root, "classic.青铜", [title]), (title, 3))
        self.assertIsNone(slots.choose_hint(self.root, "classic.白银", [title]))
        self.assertIsNone(slots.choose_hint(self.root, "weekend", [title]))
        self.assertEqual(slots.choose_hint(self.root, "weekend", [title], 9), (title, 9))
        with self.assertRaises(ValueError):
            slots.choose_hint(self.root, "classic.青铜", [title, "Another Car"], 6)
        for value in (False, True, 0, -1, 201, "2", 2.0, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                slots.slot_number(value)

    def test_player_order_and_optional_classic_total_use_only_explicit_values(self):
        order = slots.league_order("３３，３４／３４")
        self.assertEqual(order, (33, 34))
        self.assertEqual(order.total, 34)
        self.assertIsNone(getattr(slots.league_order("17,5"), "total", None))
        self.assertEqual(slots.slot_order("3、1；5  7"), (3, 1, 5, 7))
        for text in ("", "0", "01", "201", "1,1", "5/4", "1//2", "2/", "1/201", "1/1/9"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                slots.league_order(text)
        self.file.write_text(json.dumps({"classic.翡翠": "33,34/34", "loot": [12, 6]}), encoding="utf8")
        self.assertEqual(slots.read_slots(self.root, "classic.翡翠").total, 34)
        self.assertEqual(slots.read_slots(self.root, "classic.白金"), {})
        self.assertEqual(slots.choose_hint(self.root, "loot", []), (12, 6))
        self.assertIsNone(slots.choose_hint(self.root, "weekend", []))

    def test_only_active_mode_and_current_league_may_use_persisted_inputs(self):
        mode = {"slot_mode": "classic"}
        data = {"classic_0": "3,1", "classic_4": "33,34/34", "trial_1": "6", "slot_order": "9"}
        ctx = SimpleNamespace(get_node_data=lambda name: {"attach": mode if name.endswith("模式") else data})
        classic = slots.interface_slots(ctx, scope="classic")
        self.assertEqual(classic, {"青铜": (3, 1), "翡翠": (33, 34)})
        self.assertEqual(classic["翡翠"].total, 34)
        self.assertEqual(slots.interface_slots(ctx, scope="trial"), {})
        self.assertEqual(slots.interface_slots(ctx, scope="loot"), {})
        mode["slot_mode"] = "trial"
        self.assertEqual(slots.interface_slots(ctx, scope="trial"), {"菜鸟": (6,)})
        mode["slot_mode"] = "order"
        self.assertEqual(slots.interface_slots(ctx, scope="classic"), {})
        self.assertEqual(slots.interface_slots(ctx, scope="weekend"), (9,))
        mode["slot_mode"] = "off"
        self.assertEqual(slots.interface_slots(ctx), {})
        mode["slot_mode"] = "local"
        self.assertIsNone(slots.interface_slots(ctx))

    def test_duplicates_are_invalid(self):
        for text in (
            '{"loot":{"GT-X":2,"GT X":4}}',
            '{"loot":{"GT":2,"GT":5}}',
            '{"loot":{"GT":5,"GTS":5}}',
            '{"loot":{"GT":false}}',
            "[]",
        ):
            self.file.write_text(text, encoding="utf8")
            with self.assertRaises(ValueError):
                slots.read_slots(self.root, "loot")

    def test_scroll_requires_two_independent_overlaps(self):
        f = np.random.default_rng(11).integers(0, 255, self.frame.shape, dtype="uint8")
        shifted = np.roll(f, -459, axis=1)
        self.assertEqual(slots.displacement(f, shifted), 459)
        shifted[480:] = np.roll(f[480:], -432, axis=1)
        self.assertIsNone(slots.displacement(f, shifted))
        self.assertIsNone(slots.displacement(self.frame, self.frame))
        repeated = np.tile(f[:, :320], (1, 4, 1))
        self.assertIsNone(slots.displacement(repeated, np.roll(repeated, -459, axis=1)))
        wide = np.roll(f, -932, axis=1)
        self.assertEqual(slots.displacement(f, wide, wide=True), 932)
        self.assertFalse(slots.stationary(f, wide))
        self.assertTrue(slots.stationary(wide, wide.copy()))

    def test_physical_holes_empty_tank_other_model_and_blocked_card(self):
        f = self.frame
        f[632:657, 581:640] = (5, 235, 153)
        title = "KTM X-Bow GTX"
        catalog = [{"title": title}, {"title": "Other car"}]

        def card(n, rows=()):
            return slots.daily_card(f, rows, n, 0, title, catalog)

        self.assertIsNone(card(1))
        self.assertEqual((card(4).x, card(4).y), (711, 557))
        self.assertIsNone(card(3))
        for condition in ("解锁", "升星", "购买", "Other car"):
            r = dict(text=condition, confidence=0.98, box=[891, 572, 114, 19])
            self.assertIsNone(card(4, [r]))
        f[632:657] = 0
        self.assertIsNone(card(4))

    def test_wrong_wallet_or_changed_card_cannot_tap(self):
        e = Loot(None, self.root, self.root)
        e.frame = self.frame
        e.rows = []
        e.text = "车辆选择"
        e.frame[632:657, 581:640] = (5, 235, 153)
        self.frame[193:657, 96:99] = 240
        e.tap, e.record, e.safe, e.read, e.check = Mock(), Mock(), Mock(), Mock(), Mock()
        e.garage_visible = Mock(return_value=True)
        with patch("ma9_agent.daily_loot.screen.catalog", return_value=[]), patch(
            "ma9_agent.daily_loot.read_balances", return_value=(2, 5)
        ):
            with self.assertRaisesRegex(RuntimeError, "余额"):
                e.numbered_card("Title", 4, (1, 5))

            def changed(*_, **kwargs):
                if kwargs.get("visual_only"):
                    e.frame[515:600, 662:831] = 211

            e.read.side_effect = changed
            self.assertIsNone(e.numbered_card("Title", 4, (2, 5)))
            e.tap.assert_not_called()
            e.read.side_effect = None
            self.assertEqual(e.numbered_card("Title", 4, (2, 5)), "Title")
            e.tap.assert_called_once_with(711, 557, "按顺位 4 查看 Title")

    def test_series_counts_locked_and_missing_cards_and_requires_overlap(self):
        def info(x, y, vid):
            return dict(box=[x, y, 452, 227], vehicle_id=vid, required_league="小白")

        a, b, c = (SimpleNamespace(vehicle_id=v, title="Model " + v) for v in "ABC")
        pages = [
            [info(210, 195, "A"), info(210, 432, None), info(673, 432, "B")],
            [info(211, 432, "B"), info(674, 195, "C")],
        ]
        self.assertEqual(slots.series_positions(pages, False), {"A": 1, "B": 4, "C": 5})
        self.assertEqual(slots.series_fallback([a, b, c], {"modelc": 5}, pages, False), (c, 5))
        self.assertIsNone(slots.series_fallback([a, b], {"modelc": 5}, pages, False))
        self.assertIsNone(slots.series_fallback([a, b, c], {"modelc": 4}, pages, False))
        pages[1][0]["vehicle_id"] = "D"
        self.assertFalse(slots.series_positions(pages, False))
        trial = [[info(210, 195, "A"), info(800, 432, "C")]]
        self.assertEqual(slots.series_positions(trial, True), {"A": 1, "C": 4})
        trial[0][0]["required_league"] = "大师"
        self.assertFalse(slots.series_positions(trial, True))

    def test_classic_respects_the_current_priority_list_and_dividers(self):
        catalog = [("KTM X BOW GTX", 1738, 3), ("BMW Z4", 1476, 3)]
        mapping = {"ktmxbowgtx": 6}
        self.assertIsNone(slots.classic_target(mapping, catalog, ["BMW"], {}, True))
        self.assertEqual(slots.classic_target(mapping, catalog, ["KTM"], {}, True), ("KTM X BOW GTX", 6))
        car = SimpleNamespace(
            fully_visible=True,
            box=(673, 432, 452, 227),
            is_event_free_try=False,
            rating=1738,
            fuel_status="HAS_OIL",
        )
        view = {"cards": [car], "dividers": []}
        self.assertIs(slots.classic_card(view, 6, 463), car)
        self.assertIsNone(slots.classic_card(view, 5, 463))
        view["dividers"] = [625]
        self.assertIsNone(slots.classic_card(view, 6, 463))
        view["dividers"] = []
        car.fuel_status = "NO_OIL"
        self.assertIsNone(slots.classic_card(view, 6, 463))
