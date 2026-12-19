"""Two bound detail jobs are supplemental evidence, never separate ownership."""
from copy import deepcopy
import unittest

from ma9_agent.mp_garage_index import summarize
from test_garage_star_covers import card


class DetailPairTest(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(id="a", confirmed=True, grade="C", cap=5, stock=1400, top=3900,
                          tier_ranks=(1900, 2400, 2900, 3400, 3900))]
        self.refs = [dict(scan_id="this", session_id="lot", native_job_id=n, card=[104, 225, 399, 199])
                     for n in (1, 2, 9, 10)]
        self.verified = dict(profile=dict(vehicles={"a": {}}, coverage={"scan_mode": "deep"},
                                         scan_id="this", observation_ledger_sha256="bound"),
                             owned_records=[dict(vehicle_id="a", observations=[dict(source=s) for s in self.refs])])
        self.originals = [dict(vehicle_id="a", source=s, resolution="two_independent_frame_name_support",
                               raw=dict(card(104, 225), performance=[2800, 2900]), star_occlusion="countdown")
                          for s in self.refs]
        self.ledger = deepcopy(self.originals[:2])
        for i, o in enumerate(self.ledger):
            o["detail_status"] = "verified"
            o["detail_star"] = dict(scan_id="this", vehicle_id="a", stars=[3, 5], list_jobs=[1, 2],
                return_jobs=[7, 8], source=dict(native_job_id=4+i, session_id="lot", request_id="req",
                pixel_sha256=str(i)*64, png_sha256=str(i+3)*64))

    def vote(self, ledger=None, reader=None):
        rows = deepcopy(self.rows)
        extra = summarize(rows, self.verified, self.ledger if ledger is None else ledger, star_reader=reader)
        return rows[0].get("starCandidate"), rows[0].get("tierStarHint"), extra

    def test_separate_from_estimates_and_manual_stars(self):
        self.assertEqual(self.vote(self.originals), (None, 3, set()))
        self.assertEqual(self.vote(), (3, None, {"a"}))
        self.rows[0]["stars"] = 1
        summarize(self.rows, self.verified, self.ledger)
        self.assertEqual(self.rows[0]["stars"], 1)
        self.assertEqual(self.rows[0]["starCandidate"], 3)
        self.verified["profile"]["coverage"].clear()
        self.assertEqual(self.vote(), (None, None, set()))
        self.verified["profile"].pop("observation_ledger_sha256")
        self.assertEqual(self.vote(), (None, None, set()))

    def test_reject_conflicts_duplicates_foreign_evidence_and_missing_proof(self):
        for change in (lambda x: x.update(vehicle_id="other"),
                       lambda x: x.update(scan_id="another"),
                       lambda x: x.update(stars=[4, 5]),
                       lambda x: x.update(list_jobs=[2, 1]),
                       lambda x: x.update(return_jobs=[7, 7]),
                       lambda x: x["source"].update(request_id="foreign"),
                       lambda x: x["source"].update(session_id="foreign"),
                       lambda x: x["source"].update(native_job_id=4),
                       lambda x: x["source"].update(native_job_id=1),
                       lambda x: x["source"].update(native_job_id=7),
                       lambda x: x["source"].update(pixel_sha256="0"*64),
                       lambda x: x["source"].update(png_sha256="3"*64)):
            ledger = deepcopy(self.ledger)
            change(ledger[1]["detail_star"])
            self.assertEqual(self.vote(ledger), (None, None, set()))
        self.assertEqual(self.vote(self.ledger[:1]+self.originals[1:]), (None, None, set()))
        self.assertEqual(self.vote(self.ledger+self.ledger), (None, None, set()))
        self.ledger[1].pop("detail_star")
        self.ledger[1]["detail_status"] = "unverified"
        self.assertEqual(self.vote(), (None, None, set()))

    def test_unreadable_exposed_detail_vetoes_rating_fallback(self):
        for o in self.ledger:
            o["detail_status"] = "unverified"
            del o["detail_star"]
        self.assertEqual(self.vote(), (None, None, set()))

    def test_consumer_conflicts_and_existing_list_confirmation_do_not_count(self):
        direct = deepcopy(self.originals[2:])
        for o in direct:
            o.pop("star_occlusion")
            o["star_band"] = [3, 5]
        self.assertEqual(self.vote(self.ledger+direct), (3, None, set()))
        direct[1]["star_band"] = [2, 5]
        self.assertEqual(self.vote(self.ledger+direct), (None, None, set()))
        for o in self.ledger:
            o["detail_star"]["stars"] = [4, 5]
        self.assertEqual(self.vote(), (None, None, set()))
        self.rows[0]["confirmed"] = False
        self.assertEqual(self.vote(), (None, None, set()))

    def test_external_frame_reader_must_validate_both_detail_sources(self):
        class Reader:
            def __call__(self, _):
                return None
            def review_detail(self, source, frame):
                return (3, 5) if frame["native_job_id"] == source["native_job_id"]+3 else None
        reader = Reader()
        self.assertEqual(self.vote(reader=reader), (3, None, {"a"}))
        self.ledger[0]["detail_star"]["source"]["native_job_id"] = 15
        self.assertEqual(self.vote(reader=reader), (None, None, set()))
