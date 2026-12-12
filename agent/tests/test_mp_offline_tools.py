"""Offline only. The upload transport is intercepted before opening a socket."""
import gzip
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import mp_car_planner as cars
import mp_tape_lab as lab
from ma9_agent.mp_stats import upload_race_tape


def fixture():
    return dict(schema="ma9-race-tape-v2", id="r1", v=2, mode="classic_mp",
                car=dict(rank=4000, name="PRIVATE"), track=dict(city="city", name="layout", raw_ocr="PRIVATE"),
                strategy=dict(matched=True, takeover=False), result=dict(cycle="completed", status="finished_race",
                time_ms=90000, progress=99),
                splits=[[0, 0, 10, "Y"], [1000, 2, 80, "Y"], [2000, 5, 20, "Y"]],
                events=[[50, 0, "RL", 10, "S", "PRIVATE"], [50, 0, "D+", 10, "S", ""],
                        [1200, 3, "N2", 80, "S", ""], [1600, 4, "D-", 60, "S", ""]])


class OfflineToolsTest(unittest.TestCase):
    def test_aggregate_duplicates_and_reject_split_conflict(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("create table tapes(id text primary key,fold text,payload text)")
        calls = []
        def post(req, timeout):
            self.assertEqual(req.get_header("Content-encoding"), "gzip")
            self.assertNotIn(b"PRIVATE", gzip.decompress(req.data))
            calls.append(lab.receive(db, req.data, "train"))
            from contextlib import nullcontext
            return nullcontext(SimpleNamespace(status=201))
        tape = lab.SavedTape(fixture())
        with patch("urllib.request.build_opener", return_value=SimpleNamespace(open=post)):
            for _ in range(2):
                self.assertTrue(upload_race_tape("https://example.invalid", [tape])["uploaded"])
        self.assertEqual(calls, [1, 0])
        wire, _, _ = lab.build_race_tape_upload_payload([tape])
        with self.assertRaises(ValueError):
            lab.receive(db, wire, "test")
        tape.packet["result"]["progress"] = 98
        with self.assertRaises(ValueError):
            lab.receive(db, lab.build_race_tape_upload_payload([tape])[0], "train")

    def test_transition_labels_and_validation(self):
        t = lab.SavedTape(fixture()).to_compact_packet()
        lab.validate(t)
        rows = list(lab.samples(t))
        self.assertEqual([r["label"] for r in rows], ["RL", "none", "D+", "none", "N2", "D-"])
        self.assertFalse(rows[0]["drift_held"])
        self.assertTrue(rows[-1]["drift_held"])
        t["track"].pop("name")
        self.assertFalse(any(r["head"] == "route" for r in lab.samples(t)))
        t["events"][0][0] = 1500
        with self.assertRaises(ValueError):
            lab.validate(t)

    def test_unsettled_and_incomplete_records_excluded(self):
        record = fixture()
        row = dict(status="completed", entered=True, race_finished=True, result_confirmed=True,
                   settled=True, returned=True)
        self.assertTrue(lab.accepted(record, row))
        self.assertFalse(lab.accepted(record, dict(row, settled=False)))
        record["result"]["cycle"] = "stopped_popup_guard"
        self.assertFalse(lab.accepted(record, row))

    def test_planner_never_changes_other_leagues_or_adds_private_data(self):
        catalog = cars.load_choices()
        base = json.loads((ROOT / "data/sources/mp_car_selection_strategy.json").read_bytes())
        base["min_stars"] = 4  # Legacy field should round-trip without controlling selection.
        first, second = [c for c in catalog if c["league"] == "翡翠"][:2]
        with self.assertRaises(ValueError):
            cars.prioritize(base, catalog, [first["id"]], require_owned=True)
        first["confirmed"] = second["confirmed"] = True
        out = cars.prioritize(base, catalog, [second["id"], first["id"], first["id"]], require_owned=True)
        self.assertEqual(out["leagues"]["翡翠"][:2], [second["title"], first["title"]])
        self.assertEqual(out["leagues"]["青铜"], base["leagues"]["青铜"])
        self.assertEqual(out["min_stars"], base["min_stars"])
        self.assertNotIn("confirmed", json.dumps(out))
        page = cars.render(catalog, out, True)
        self.assertNotIn("/*BOOT*/null", page)
        self.assertIn("connect-src 'none'", page)

    def test_same_session_train_test_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(ValueError):
                lab.run([root], [root], root / "lab")
