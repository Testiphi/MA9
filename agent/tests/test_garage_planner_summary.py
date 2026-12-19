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

    def test_impossible_leading_digit_loss_is_preserved_in_the_receipt(self):
        sources = [dict(scan_id="one", native_job_id=i, card=[100, 225, 399, 199]) for i in (1, 2, 3)]
        verified = dict(profile=dict(scan_id="one", vehicles={"x": {}}, observation_ledger_sha256="bound"),
                        owned_records=[dict(vehicle_id="x", observations=[dict(source=s) for s in sources])])
        row = dict(id="x", confirmed=True, top=4500, stock=2100, cap=5,
                   tier_ranks=(2600, 3000, 3550, 4286, 4500))
        ledger = [dict(vehicle_id="x", resolution="two_independent_frame_name_support",
                       source=s, star_occlusion="countdown",
                       raw=dict(performance=[v, 4286], card=s["card"], owned="owned",
                                explicit_state="normal", explicit_flags=[]))
                  for s, v in zip(sources, (4286, 4286, 286))]
        summarize([row], verified, ledger)
        self.assertEqual(row["score"], 4286)
        self.assertEqual(row["readings"], [[286, [3]], [4286, [1, 2]]])
        self.assertEqual(row["tierStarHint"], 4)
        self.assertNotIn("starCandidate", row)
        for field in (dict(stock=100), dict(stock=4300), dict(top=4000)):
            copy = dict(row, **field)
            summarize([copy], verified, ledger)
            self.assertNotIn("score", copy)
            self.assertNotIn("tierStarHint", copy)
        ledger[2]["raw"]["performance"] = [4000, 4286]
        summarize([row], verified, ledger)
        self.assertNotIn("score", row)
        self.assertNotIn("tierStarHint", row)

    def test_conflicts_malformed_geometry_and_legacy_extras_cannot_supply_stars(self):
        sources = [dict(scan_id="one", native_job_id=i) for i in (1, 2)]
        verified = dict(profile=dict(scan_id="one", vehicles={"x": {}}),
                        owned_records=[dict(vehicle_id="x", observations=[dict(source=s) for s in sources])])
        row = dict(id="x", confirmed=True, top=4500, stock=2100, cap=5,
                   tier_ranks=(2600, 3000, 3550, 4286, 4500))
        ledger = [dict(vehicle_id="x", resolution="two_independent_frame_name_support",
                       source=s, raw=dict(performance=[3600, 4286]), star_band=[4, 5]) for s in sources]
        summarize([row], verified, ledger)
        self.assertNotIn("starCandidate", row)
        verified["profile"]["observation_ledger_sha256"] = "bound"
        summarize([row], verified, ledger)
        self.assertEqual(row["starCandidate"], 4)
        self.assertNotIn("tierStarHint", row)
        for issue in (dict(owned="unknown"), dict(clipped=None), dict(clipped={"right": True}),
                      dict(geometry_uncertain=True), dict(conflicts=["class"]), dict(out_of_bounds=True)):
            bad = dict(ledger[1], raw=dict(ledger[1]["raw"], **issue))
            summarize([row], verified, [ledger[0], bad])
            self.assertNotIn("score", row)
            self.assertNotIn("starCandidate", row)
            self.assertNotIn("tierStarHint", row)
        for pair in ([3, 5], [4, 6]):
            summarize([row], verified, [dict(o, star_band=pair) for o in ledger])
            self.assertNotIn("starCandidate", row)
            self.assertNotIn("tierStarHint", row)
