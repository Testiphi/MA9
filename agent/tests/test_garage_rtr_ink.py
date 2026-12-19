"""Same-card replay of the small B Ford caption, with no OCR model or device."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import unittest

from ma9_agent import garage_label_review as review
from ma9_agent import garage_stars, global_garage_screen as screen
from ma9_agent import user_garage_processing as processing
from test_garage_recorded_labels import ROOT, saved_frame


_FG = ("MA9-evidence/20261009-05FG-user-garage-recognition-package/resume-20261009/"
       "package/MA9-preview/debug/global_garage_raw_evidence/*/segment-19/*/")
# Original PNG, card, badge score, primary OCR and the exact OCR input digests.
# The final sample has the same car body but an unreadable version suffix.
_CASES = (
    (3, "89fdadf01a5e08f60ecd59e96ea07510911116c5bf0b20d2aec4891ca75f6069", (677, 399), .994,
     (("FORD", .987428, [957, 553, 27, 14]), ("MUSTANG RIR SPEO S TUTH SNS", .745612, [960, 574, 86, 9])),
     (("3434368d267610ae4b1c011e1497f8389c5d1e6105f71caa4c3039e3400d05bb", "MUSTANG RTRSPEC STOTH ANN.", .765997),
      ("ed7ca67372e67f99e6e04789a8768dea4e2df28fc58306cce678d10ac1327775", "MUSTANG RIR SPEC S 1OTH ANNIV.", .868462))),
    (5, "f3ddc34606483fac7ce24f34e678396730f61d04faaa9f811896764fd90df1c7", (368, 399), .985,
     (("FORD", .928443, [648, 553, 27, 14]), ("MUSTANG RTRSPEC S TBTHANSTY", .757419, [652, 573, 87, 10])),
     (("654f5152b9b27d8904c79c6f5eaa3beecaa16875b72e535d2a6fa27b34d9c1d8", "MUSTANG RTRSPECS1OTH AKNY.", .804754),
      ("26191d5523e506a5b36e57251507563d9d5b7adc9e0e3c8346b0ad14e895f3b4", "MUSTANG RTR SPEC S 1OTH ANNV.", .875913))),
    (4, "01b9d3225d5650e2047cc274e96546fb9f779123e41772f8fe11fdd9bd2cffbc", (636, 399), .99,
     (("FORD", .970561, [916, 553, 27, 14]), ("MUSTAG RTESPLOSSOTHANV", .717063, [919, 575, 86, 7])),
     (("f913ab22cb306a35db84c89023116b0a2d94c42537872f36a26e2c8e5c67e6fd", "MUSTANC RTR SPEC 5 1OTH ANN", .828221),
      ("83d4a2c93f5a4331d84fdb4292cf87a5a8c58f0d45ebdb186219583de1740269", "MUSTANG RTR SPEC S 1OTH ANNIV.", .889702))),
    (5, "66734b54eba6395b3a3faee2297d414a21c2014e1aa8e467d46f54007e583a04", (352, 398), .98,
     (("FORO", .947211, [633, 554, 25, 11]), ("FUSENGRTRSPEC51ETHANONN", .704043, [634, 575, 88, 8])),
     (("70cb0d80e243b8d52f5abc0c47ce1f41aa38d3360d31ac8e5d30dfc83124860d", "RUSTANG RTR SPEC5 1OTH AN", .854009),
      ("5a87a2e464d0369daa7f8eb847ac59186800a5f815383d72a75fddc2272ac354", "FORD", .902357),
      ("91e2612cb482aac9dea2d96837faa20705bc4a8a722a87495882b4438408d311", "MUSTANG RTR SPEC5 IOTH ANNIV", .804898))),
    (7, "e7e80eaab18197dd283ff9ca5028a358146a2959909d24bcffd75435a7a8407a", (36, 399), .994,
     (("FORD", .905327, [316, 553, 28, 14]),),
     (("864e5e7c999d133a32fad790c8e84d516a29367d8a9534b22f374514ea94fa5a", "MUSTANG RIRSPECS1OTH ANNN.", .728034),
      ("1798af5fafe84f3bb21060a4042762417122c906338053a525f69a30fe160d91", "MUSTANG RTR SPEC S1OTH SNNN.", .875572))),
)


class RtrCaptionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_bytes())["vehicles"]

    def sample(self, case):
        n, digest, (x, w), confidence, primary, responses = _CASES[case]
        image = saved_frame(_FG + f"frame-{n:03d}.png", digest)
        words = [dict(text=t, confidence=c, box=b) for t, c, b in primary]
        card = dict(card=[x, 441, w, 199], owned="owned", identity_status="unknown",
                    identity_reasons=["no_confident_catalog_match" if len(words) == 2 else "no_readable_complete_name"],
                    candidate_ids=[], conflicts=[], geometry_uncertain=False, out_of_bounds=False,
                    clipped=dict(left=False, right=False), name_text=[w["text"] for w in words],
                    class_observation=dict(value="B", source="ocr_badge", confidence=confidence))
        return image, words, card, responses

    def replay(self, case, *, used=0, replace=None, stop_after=None):
        image, words, card, responses = self.sample(case)
        cards = [card]
        prior = deepcopy(card)
        records = [dict(card_index=1, field="badge")] * used
        calls = []

        def recognize(pixels, roi, *, model, only_rec):
            self.assertEqual(model, "english_v4")
            self.assertTrue(only_rec)
            self.assertEqual(roi, (0, 0, pixels.shape[1], pixels.shape[0]))
            digest, text, score = responses[len(calls)]
            self.assertEqual(hashlib.sha256(pixels.tobytes()).hexdigest(), digest)
            if replace:
                text, score = replace.get(len(calls), (text, score))
            calls.append(digest)
            return [dict(text=text, confidence=score, box=list(roi))]

        processing._review_saved_names(image, words, cards, self.catalog, {}, records, recognize,
                                       lambda: len(calls) == stop_after)
        self.assertEqual(card, prior)
        self.assertEqual(len(calls) + used, len(records))
        self.assertLessEqual(len(records), 12)
        return image, cards[0], records[used:]

    def test_distinct_jobs_and_original_letter_boxes(self):
        for number in range(4):
            with self.subTest(case=number):
                image, car, logs = self.replay(number)
                self.assertFalse(logs[0]["adoption"]["adopted"])
                self.assertEqual(car["candidate"]["id"], screen._RTR_MODEL_NAME_SOURCE["source_model_id"])
                self.assertEqual(garage_stars.observe_stars(image, car), ((1, 4), None))
                self.assertEqual(car["name_text"][0], "FORD")
                self.assertEqual(car["name_text"][1], _CASES[number][-1][-1][1])
                proof = logs[-1]["adoption"]["image_contract"]["registered_ink_and_body_review"]
                self.assertLessEqual(proof["body_edge_errors"], 14)
                self.assertGreaterEqual(min(proof["registered_bgr"]["raw"].values()), .82)
                self.assertGreaterEqual(min(proof["registered"]["filtered"].values()), .9)
                self.assertTrue(proof["registered"]["passed"])
                self.assertLessEqual(max(map(abs, proof["offset"])), .25)

    def test_incomplete_suffix_or_weak_brand_is_never_completed_from_a_neighbour(self):
        self.assertEqual(self.replay(4)[1]["identity_status"], "unknown")
        for brand, confidence in (("FORO", .98), ("FORD", .89), ("F0RD", .99)):
            with self.subTest(brand=brand):
                _, card, records = self.replay(3, replace={1: (brand, confidence)})
                self.assertEqual(card["identity_status"], "unknown")
                self.assertEqual(len(records), 2)

    def test_previous_or_current_conflict_vetoes_version(self):
        for step in (0, 1):
            for text in ("MUSTANG RTR SPEC 5-FD", "MUSTANG RTR SPEC 6 10TH ANNIV.",
                         "MUSTANG RTR SPEC 5 15TH ANNIV.", "MUSTANG RTR SPEC 5 FD 10TH ANNIV."):
                with self.subTest(step=step, text=text):
                    _, car, records = self.replay(0, replace={step: (text, .99)})
                    self.assertEqual(car["identity_status"], "unknown")
                    self.assertEqual(len(records), step + 1)

    def test_stop_and_field_budget_include_optional_brand_read(self):
        for used, expected in ((12, 0), (11, 1), (10, 1), (9, 3)):
            _, car, logs = self.replay(3, used=used)
            self.assertEqual(len(logs), expected)
            self.assertEqual(car["identity_status"] == "unique", used == 9)
        for count in (0, 1, 2, 3):
            with self.assertRaisesRegex(RuntimeError, "processing_cancelled"):
                self.replay(3, stop_after=count)

    def test_fd_body_and_erased_version_parts_cannot_supply_missing_evidence(self):
        fd = saved_frame("MA9-evidence/20261007-05DZ-raw-evidence-package/package-repaired/"
                         "MA9-preview/debug/global_garage_raw_evidence/*/segment-60/*/frame-005.png",
                         "5d679b8ec42e383d9306eb4f3990cc8912a7ca477437826f971f81e6049b351e")
        self.assertIsNone(screen._rtr_body_errors(fd, [650, 225, 399, 198]))
        image, car, logs = self.replay(0)
        evidence = logs[-1]["adoption"]["image_contract"]
        x, y, w, h = evidence["image_model_observation"]["box"]
        brand, model = logs[-1]["adoption"]["local_words"]
        for part, (left, right) in screen._RTR_MODEL_NAME_SOURCE["version_parts"].items():
            with self.subTest(part=part):
                cut = image[y:y+h, x:x+w].copy()
                cut[:, left:right] = 255
                self.assertIsNone(screen._rtr_saved_version_review(
                    image, car["card"], brand, model, car["class_observation"], cut,
                    ink_template=screen._RTR_MODEL_NAME_TEMPLATE))
