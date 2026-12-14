"""Synthetic generation tests. Never read the local config directory."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))
from ma9_agent import mp_garage_index as index


class RacePickPages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("tools/mp_car_planner.html", "data/generated/vehicle_catalog.json",
                     "data/generated/duel_mea_strategy.json", "data/sources/planner_names.json",
                     "data/sources/国服_a9mmgj_top.csv", "data/sources/mp_car_selection_strategy.json"):
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dest)
        self.path = self.root / "data/generated/duel_mea_strategy.json"
        self.data = json.loads(self.path.read_bytes())
        self.car = next(c for c in self.data["cars"] if c["zones"])

    def test_reference(self):
        vid = self.car["vehicle_id"]
        self.data["server"] = "global"
        self.path.write_text(json.dumps(self.data))
        self.assertIn("服别", index.racepick_pool(self.path)["error"])
        self.data["server"] = "cn"
        self.data["cars"].append(dict(self.car, zones=[]))
        self.path.write_text(json.dumps(self.data))
        self.assertIs(index.racepick_pool(self.path)["pool"][vid], False)
        self.path.write_text("{")
        self.assertIn("error", index.racepick_pool(self.path))

    def test_pages(self):
        vid, name = self.car["vehicle_id"], self.car["title"]
        key = index.account_key("fake-a")
        cfg = self.root / "config/mp_car_selection_strategy.json"
        cfg.parent.mkdir()
        before = json.dumps(dict(garage_key=index.account_key("fake-b"), personal_vehicle_ids=[vid]))
        cfg.write_text(before)
        (self.root / "scan-session.json").write_text(json.dumps(dict(account_label="fake-a")))
        evidence = [dict(source=dict(scan_id="s", native_job_id=i)) for i in (1, 2)]
        profile = dict(account_label="fake-a", account_key=key,
                       scan_sources={"s": dict(account_label="fake-a", scan_id="s")},
                       vehicles={vid: dict(name=name, owned=True, observations_by_scan={"s": evidence})})
        verified = dict(owned_records=[dict(vehicle_id=vid, name=name)])
        with patch.object(index, "load_user_garage_scan", return_value=verified):
            for filename, cumulative in (("personal.html", None), ("cumulative.html", profile)):
                count = index.write_planner(self.root, self.root, cumulative=cumulative, filename=filename)
                self.assertEqual(count, 1)
                page = (self.root / filename).read_text("utf8")
                boot = json.JSONDecoder().raw_decode(page.split("const boot=", 1)[1])[0]
                self.assertEqual(boot["garageKey"], key)
                self.assertNotIn(vid, boot["base"].get("personal_vehicle_ids", []))
                self.assertEqual(boot["racepick"]["pool"][vid]["nick"], self.car["nickname"])
                self.assertEqual(cfg.read_text(), before)
