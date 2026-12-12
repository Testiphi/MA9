import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "tools")]
from ma9_agent.mp_garage_index import summarize


class SummaryTest(unittest.TestCase):
    def read(self, values, **kwargs):
        sources = [{"scan_id": "one", "native_job_id": n} for n in [1, 2, 3]]
        verified = dict(profile=dict(scan_id="one", vehicles={"x": {}}),
                        owned_records=[dict(vehicle_id="x", observations=[dict(source=s) for s in sources])])
        ledger = [dict(vehicle_id="x", resolution="two_independent_frame_name_support",
                       source=dict(scan_id=sid, native_job_id=job), raw=dict(performance=[v, 9999]))
                  for sid, job, v in values]
        row = dict(id="x", confirmed=True, top=4000, cap=5)
        summarize([row], verified, ledger, **kwargs)
        return row

    def test_independent_and_bound(self):
        a = ("one", 1, 3600)
        b = ("one", 2, 3600)
        self.assertEqual(self.read([a, b])["score"], 3600)
        for extra in [a, ("two", 2, 3600), ("one", 4, 3600), ("one", 2, 3599)]:
            self.assertNotIn("score", self.read([a, extra]))
        for v in (99, 4001, True, "3600"):
            self.assertNotIn("score", self.read([("one", i, v) for i in (1, 2)]))
        self.assertNotIn("score", self.read([a, b, ("one", 3, 3599)]))
        with self.assertRaises(InterruptedError):
            self.read([a], stopping=lambda: True)

    def test_candidates_are_not_actual_stars(self):
        values = [("one", i, 3000) for i in (1, 2)]
        self.assertEqual(self.read(values, star_reader=lambda s: (3, 5))["starCandidate"], 3)
        for reader in [lambda s: (3, 6), lambda s: (s["native_job_id"], 5), lambda s: None]:
            self.assertNotIn("starCandidate", self.read(values, star_reader=reader))
