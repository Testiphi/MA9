"""Tests for UX-3 hot-updatable mp_reward_pools.json and multi-priority CatalogPicker."""
from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from ma9_agent.engine.resource_pack import ResourceResolver, install_override_pack, validate_resource_payload
from ma9_agent.mp_reward_options import CatalogPicker, checked_choices
from ma9_agent.mp_reward_strip import choose
from test_mp_reward_strip import window
from tools import build_rule_pack as brp

ROOT = Path(__file__).resolve().parents[2]


class Ux3RewardPoolsTests(unittest.TestCase):
    def test_mp_reward_pools_json_all_ids_valid_and_thumbnails_within_budget(self):
        pools_path = ROOT / "data/sources/mp_reward_pools.json"
        raw = pools_path.read_bytes()
        validate_resource_payload("data/sources/mp_reward_pools.json", raw)
        doc = json.loads(raw.decode("utf-8"))
        catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
        valid_ids = {v["id"] for v in catalog}
        thumb_dir = ROOT / "assets/resource/image/ui/rewards"
        required = set()
        for pool in doc["pools"]:
            kind = pool["kind"]
            self.assertIn(kind, ("blueprint", "decal"))
            for cand in pool["candidates"]:
                self.assertIn(cand["id"], valid_ids, cand)
                required.add(f"{cand['id']}_{kind}.webp")
        actual = {p.name for p in thumb_dir.glob("*.webp")}
        self.assertEqual(len(required), 79)
        self.assertFalse(required - actual, f"missing thumbnails: {required - actual}")
        allowed = required | {f"{car_id}_blueprint.webp" for car_id in valid_ids}
        self.assertFalse(actual - allowed, f"unexpected thumbnails: {actual - allowed}")
        total_thumb_bytes = 0
        for name in actual:
            data = (thumb_dir / name).read_bytes()
            self.assertEqual(data[:4], b"RIFF", name)
            self.assertEqual(data[8:12], b"WEBP", name)
            total_thumb_bytes += len(data)
        self.assertLess(total_thumb_bytes, 1536 * 1024)
        bp_pools = [p for p in doc["pools"] if p["kind"] == "blueprint"]
        decal_pools = [p for p in doc["pools"] if p["kind"] == "decal"]
        self.assertEqual(len(bp_pools), 9)
        self.assertEqual(len(decal_pools), 1)
        self.assertEqual(decal_pools[0]["id"], "decal_34000")
        bp_ids = [c["id"] for p in bp_pools for c in p["candidates"]]
        self.assertEqual(len(bp_ids), 69)
        self.assertEqual(len(set(bp_ids)), 69)
        self.assertEqual(len(decal_pools[0]["candidates"]), 10)

    def test_techrules_at96_short_card_alias_and_96_choice_limit(self):
        catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
        by_title = {v["title"]: v["id"] for v in catalog}
        at96_track = by_title["Techrules AT96 Track Version"]
        at96_dragon = by_title["Techrules AT96 Dragon Boat Edition"]

        # 34,000 decal #10 prints "TECHRULES" + "AT96" (without "Track Version")
        picker = CatalogPicker(ROOT, {"decal": at96_track})
        self.assertEqual(picker.rank("AT96", "TECHRULES", "decal"), 0)
        self.assertEqual(picker.rank("AT96", "Techrules", "decal"), 0)
        # Never matches empty maker or wrong kind, and never collides with Dragon Boat Edition
        self.assertGreater(picker.rank("AT96", "", "decal"), 0)
        self.assertGreater(picker.rank("AT96", "TECHRULES", "blueprint"), 0)
        dragon_picker = CatalogPicker(ROOT, {"decal": at96_dragon})
        self.assertGreater(dragon_picker.rank("AT96", "TECHRULES", "decal"), 0)

        # All 69 live milestone blueprint IDs (and up to 96) accepted cleanly; 97 rejected
        all_96 = [v["id"] for v in catalog[:96]]
        self.assertEqual(len(checked_choices({"blueprint": all_96})["blueprint"]), 96)
        all_97 = [v["id"] for v in catalog[:97]]
        with self.assertRaises(ValueError):
            checked_choices({"blueprint": all_97})

    def test_checked_choices_and_catalog_picker_support_ordered_priority_lists(self):
        catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]
        by_title = {v["title"]: v["id"] for v in catalog}
        vanda = by_title["Vanda Electrics Dendrobium"]
        gt3rs = by_title["Porsche 911 GT3 RS"]
        mclaren_gt = by_title["McLaren GT"]

        # Single string preserves exact legacy string representation
        self.assertEqual(checked_choices({"blueprint": vanda}), {"blueprint": vanda})
        # Ordered list deduplicates preserving priority order
        self.assertEqual(
            checked_choices({"blueprint": [vanda, gt3rs, vanda], "decal": [mclaren_gt]}),
            {"blueprint": [vanda, gt3rs], "decal": [mclaren_gt]},
        )
        # Empty list omitted cleanly
        self.assertEqual(checked_choices({"blueprint": []}), {})
        # Invalid list items still rejected
        for bad in ({"blueprint": ["car"]}, {"blueprint": [vanda, "bad"]}, {"blueprint": [123]}):
            with self.assertRaises(ValueError):
                checked_choices(bad)

        picker = CatalogPicker(ROOT, {"blueprint": [vanda, gt3rs], "decal": [mclaren_gt]})
        self.assertEqual(picker.rank("Vanda Electrics Dendrobium"), 0)
        self.assertEqual(picker.rank("Porsche 911 GT3 RS"), 1)
        self.assertEqual(picker.rank("Bugatti Chiron"), 2)
        self.assertEqual(picker.rank("GT", "McLaren", "decal"), 0)
        self.assertGreater(picker.rank("GT", "McLaren", "blueprint"), 0)

        # Tier-2 pack (contains gt3rs + non-priority cars, not vanda) picks gt3rs cleanly when complete!
        cards, _ = window(0, 130, [None, None, None, None, None])
        c_other = replace(cards[0], kind="blueprint", model="CHIRON", maker="BUGATTI")
        c_tier2 = replace(cards[3], kind="blueprint", model="911GT3RS", maker="PORSCHE")
        self.assertEqual(choose([c_other, cards[1], cards[2], c_tier2, cards[4]], picker, True), 3)
        # If both vanda (rank 0) and gt3rs (rank 1) appear, vanda wins immediately even before complete!
        c_tier1 = replace(cards[2], kind="blueprint", model="DENDROBIUM", maker="VANDAELECTRICS")
        self.assertEqual(choose([c_other, cards[1], c_tier1, c_tier2, cards[4]], picker, False), 2)

    def test_rule_pack_includes_and_validates_mp_reward_pools(self):
        self.assertIn("data/sources/mp_reward_pools.json", brp.DEFAULT_RULE_FILES)
        with self.assertRaises(ValueError):
            validate_resource_payload("data/sources/mp_reward_pools.json", b'{"schema_version":1,"pools":[]}')
        with self.assertRaises(ValueError):
            validate_resource_payload(
                "data/sources/mp_reward_pools.json",
                json.dumps({
                    "schema_version": 1,
                    "pools": [{"id": "p", "kind": "blueprint", "title": "t", "candidates": [{"id": "bad"}]}],
                }).encode("utf-8"),
            )
        with tempfile.TemporaryDirectory() as tmp:
            res = brp.build_rule_pack(repo_root=ROOT, out_dir=Path(tmp) / "out", pack_version="2026.12.28-ux3")
            self.assertIn("data/sources/mp_reward_pools.json", res["files"])
            data_dir = Path(tmp) / "data"
            st = install_override_pack(res["pack_path"], data_dir)
            self.assertTrue(st["valid"])
            resolved = ResourceResolver(ROOT, data_dir).resolve_resource("data/sources/mp_reward_pools.json")
            self.assertTrue(str(resolved).startswith(str((data_dir / "overrides").resolve())))


if __name__ == "__main__":
    unittest.main()
