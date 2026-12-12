import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ma9_agent import mp_runtime as mp
from ma9_agent.duel_selection import plan_live_weak_defense
from ma9_agent.duel_defense_setup import defense_preferences, _run_task
from ma9_agent.mp_control import wait_or_stop
from ma9_agent.mp_garage_index import cumulative_choices
from ma9_agent.user_garage_processing import account_key


class PersonalOrders(unittest.TestCase):
    def setUp(self):
        self.base = {"leagues": {"青铜": ["a", "b", "c"], "白银": ["d"]}}
        self.row = dict(status="completed", selection=dict(league="青铜", card={"priority_index": 1}),
                        final_detail={"fuel_cur": 3})

    def test_rotation_starts_after_selected_not_missing_first(self):
        strategy = mp.build_effective_car_strategy(self.base)
        mp.configure_fuel_policy(strategy, "rotate")
        self.assertTrue(strategy["cross_page_priority"])
        mp.advance_fuel_order(strategy, self.row)
        self.assertEqual(strategy["leagues"], {"青铜": ["c", "a", "b"], "白银": ["d"]})
        self.assertEqual(self.base["leagues"]["青铜"], ["a", "b", "c"])

    def test_drain_and_no_advance_on_failure(self):
        strategy = mp.build_effective_car_strategy(self.base)
        mp.configure_fuel_policy(strategy, "drain")
        mp.advance_fuel_order(strategy, dict(self.row, status="result_unknown"))
        self.assertEqual(strategy["leagues"], self.base["leagues"])
        mp.advance_fuel_order(strategy, self.row)
        self.assertEqual(self.row["fuel_order"]["next"], "b")
        self.row["selection"]["card"]["priority_index"] = 0
        self.row["final_detail"]["fuel_cur"] = 1
        mp.advance_fuel_order(strategy, self.row)
        self.assertEqual(self.row["fuel_order"]["next"], "c")

    def test_rotation_moves_shorthand_but_keeps_lego_variant(self):
        strategy = {"leagues": {"青铜": ["Lamborghini Revuelto", "REVUELTO", "LEGO REVUELTO"]}}
        mp.configure_fuel_policy(strategy, "rotate")
        self.row["selection"]["card"].update(priority_index=0, vehicle_title="LAMBORGHINI REVUELTO")
        mp.advance_fuel_order(strategy, self.row)
        self.assertEqual(self.row["fuel_order"]["next"], "LEGO REVUELTO")

    def test_defaults_and_no_list(self):
        strategy = mp.build_effective_car_strategy(self.base, car_selection_mode="full_star_reverse")
        mp.configure_fuel_policy(strategy)
        mp.advance_fuel_order(strategy, self.row)
        self.assertNotIn("fuel_order", self.row)
        with self.assertRaises(ValueError):
            mp.configure_fuel_policy(strategy, "drain")
        with self.assertRaises(ValueError):
            mp.configure_fuel_policy(strategy, "invalid")

    def test_duel_only_uses_live_distinct_candidates(self):
        tracks = {"complete": True, "tracks": [dict(big="a", small=str(i)) for i in range(5)]}
        vehicles = [dict(vehicle=dict(id=c, title=c), performance=[2500-i*100, None],
                         **{"class": "D"}) for i,c in enumerate("abcdefg")]
        scan = dict(status="edge_reached", vehicles=vehicles)
        plan = plan_live_weak_defense(tracks, scan, preferred_ids=("b","absent","a"))
        self.assertEqual([s["vehicle_id"] for s in plan["slots"]], list("bagfe"))
        self.assertEqual(plan["missing_preferred_ids"], ["absent"])
        self.assertTrue(all(s["requires_detail_verification"] for s in plan["slots"]))
        self.assertFalse(plan["starts_race"])

    def test_duel_config_requires_same_grade(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            path = root / "config/mp_car_selection_strategy.json"
            path.parent.mkdir()
            catalog = [{"id":"x","class":"D"}]
            for ids in (["x","x"],["z"],["x"]):
                path.write_text(json.dumps(dict(use_duel_preferences=True,duel_by_class={"D":ids})))
                if ids == ["x"]:
                    self.assertEqual(defense_preferences(root,"D",catalog),("x",))
                else:
                    with self.assertRaises(ValueError):
                        defense_preferences(root,"D",catalog)

    def test_cumulative_cannot_join_single_observations(self):
        profile = dict(account_label="name",account_key=account_key("name"), scan_sources={},
                       vehicles={"a":dict(owned=True, name="Alpha", observations_by_scan={})})
        observations = profile["vehicles"]["a"]["observations_by_scan"]
        for i,sid in enumerate(("old","new"),1):
            profile["scan_sources"][sid] = dict(account_label="name",scan_id=sid)
            observations[sid]=[dict(source=dict(scan_id=sid,native_job_id=i))]
        with patch("ma9_agent.mp_garage_index.choices",return_value=[dict(id="a",title="Alpha",confirmed=False)]):
            self.assertFalse(cumulative_choices(None,profile)[0]["confirmed"])
            observations["new"].append(dict(source=dict(scan_id="new",native_job_id=3)))
            self.assertTrue(cumulative_choices(None,profile)[0]["confirmed"])
            profile["account_label"]="other"
            with self.assertRaises(ValueError):
                cumulative_choices(None,profile)

    def test_stop_prevents_duel_input(self):
        context = SimpleNamespace(tasker=SimpleNamespace(stopping=True))
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            _run_task(context, "test")
        with self.assertRaisesRegex(RuntimeError, "stopped"):
            wait_or_stop(context, 3)
