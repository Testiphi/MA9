"""Keep the saved-image refinement separate from live name and version checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent import global_garage_screen as screen
from ma9_agent import garage_stars
from ma9_agent import global_garage_prepare_observation as prepare
from ma9_agent import global_garage_prepare_plan as plan


ROOT = Path(__file__).resolve().parents[2]
_PREFIX = "build/mp-audit-1212/garage18b/MA9-baseline/debug/global_garage_raw_evidence/*/"
# Prefix frames 152-154. Each record includes its own two observed name boxes.
_SAMPLES = (
    ("segment-19/*/frame-008.png", "bbf45b173c62280265ec096361f15a5c04cbf3343ca8efc24dacb4da20dd8ebb",
     .968528, [327, 553, 27, 14], "MUSTANG RTESPEC SIETH AKNV.", .824977, [.25, -.25]),
    ("segment-20/*/frame-001.png", "dd4dfa87dfb3318028970779b4c67b54ad78ea1287e3eb87cb6fb279c046f282",
     .982332, [327, 554, 27, 12], "MUSTANG RTESPEC SIETH ANNV.", .804361, None),
    ("segment-20/*/frame-002.png", "7ad8457db387f0e41e948a70aadfa9523bb7718227e9cf2b93865adadc7efc13",
     .986243, [327, 553, 27, 14], "MUSTANG RTESPEC SIETH ANNV.", .814902, [0, -.25]),
)


def saved_frame(pattern, digest):
    for path in ROOT.glob(pattern):
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == digest:
            return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    raise unittest.SkipTest(f"missing original image for {pattern}")


class GarageCropTest(unittest.TestCase):
    def test_05aj_card_crops_prove_only_the_visible_star_band(self):
        # 2x archived inspection crops. The F5 page crops begin six native
        # pixels before the card. All-grey F5 must not supply a star count.
        crops = (
            ("dragon", "e7493a7d65fde67ca0dcc4322dc8653764fdc0e4cc85f11b13b2470b69c3b377", 0, (4, 6)),
            ("dstart_card", "212df98906f14a058bdeb90061c6f923dd71e1a68c0164213889aae0f64f1537", 0, (3, 3)),
            ("f5_r1c2", "199c73a087d06ea779a562f0101948da748a124add3e3c0e6b68dedf225a72a9", 6, None),
            ("f5_r2c2", "4cd98730ffd2edf8e4da687fc117fc2d36a6928aaae8bf376a6add5e5c704ca2", 6, (3, 6)),
            ("qiehuanqian_r1", "280d7f3d4aad818f70490bc384363df1742ed8944b942b3b7a7380f4a1c70e61", 0, (1, 6)),
            ("r_tail", "a57aa56e95e4bc34f71b4e52f79b27e8ee31361deb01a12ac9ea5383cebfb167", 0, (6, 6)),
            ("spage_card", "dd1f3079e0a44950dd32f5e69d05b38598fe6588ddf2cf8042b5add81acd5a21", 0, (5, 5)),
        )
        for role, digest, left, expected in crops:
            with self.subTest(role=role):
                crop = saved_frame(f"MA9-evidence/20260928-05AJ-global-garage-readonly/repair1/crop_{role}.png",
                                   digest)
                native = cv2.resize(crop, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
                self.assertEqual(garage_stars.read_band(native[:28, left:left+119]), expected)

    def test_other_recorded_scrolled_states_never_anchor_d(self):
        # These are separate recordings, not the missing original 05AJ pages.
        for pattern, digest in (
            ("MA9-evidence/20261002-05BB-four-page/repair2/package/MA9-preview/"
             "debug/global_garage_prepare/*/frame-007.png",
             "56c5be7b3b52d86e54cd2c8407f6d8bc05f9296db3c205e09ef59f952547c3a8"),
            ("build/g22/scan/MA9-baseline/debug/global_garage_raw_evidence/*/segment-16/*/frame-005.png",
             "c2d3b31ba28df1eb5c4da49a09d42966a321d953300b3e09719fb35a34edd93a"),
        ):
            with self.subTest(pattern=pattern):
                frame = saved_frame(pattern, digest)
                result = prepare.observe(frame, None, session_id="offline", frame_id=1)
                self.assertEqual(result.observation.page, plan.GARAGE_LIST)
                self.assertIs(result.observation.at_d_start, False)
                self.assertIn("list_scrolled_left_of_start", result.diagnostics["at_d_start"]["reasons"])


class GarageChargerReviewTest(unittest.TestCase):
    def test_unsegmented_charger_still_needs_a_full_core_after_outer_and_brand_pass(self):
        pattern = ("MA9-evidence/20261009-05FG-user-garage-recognition-package/resume-20261009/"
                   "package/MA9-preview/debug/global_garage_raw_evidence/*/segment-15/*/frame-007.png")
        frame = saved_frame(pattern, "7ddcb0508daba2e2334d186c1dc36ea1a79065cb8fc532d2958411b0107403ee")
        catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_text("utf-8-sig"))["vehicles"]
        box = [394, 441, 399, 199]
        names = [dict(text="DODGE", confidence=.812814, box=[675, 554, 32, 12]),
                 dict(text="HELLCAT REDEVEWIOEBODY", confidence=.929307, box=[676, 573, 91, 10]),
                 dict(text="CMAROER SR", confidence=.926432, box=[677, 566, 41, 9])]
        grade = dict(value="C", source="ocr_badge", confidence=.923435)
        result, evidence = screen._remaining_complete_label_image_identity(frame, names, box, catalog, grade)
        self.assertIsNone(result)
        attempt, = evidence["attempts"]
        self.assertEqual(attempt["parts"], {})
        self.assertTrue(attempt["aligned"])
        self.assertGreaterEqual(attempt["brand_score"], .9)
        self.assertGreaterEqual(attempt["outer_score"], .9)
        self.assertLess(attempt["score"], .9)
        self.assertEqual(evidence["identity_gate"], "unresolved")


class GarageRtrReviewTest(unittest.TestCase):
    def setUp(self):
        self.box = [47, 441, 399, 199]
        self.brand = dict(text="FORD", confidence=.97)
        self.model = dict(text="MUSTANG RTR SPEC 5 10TH ANNIV.", confidence=.91)
        self.grade = dict(value="B", source="ocr_badge", confidence=.962)
        self.label = screen._RTR_SAVED_RENDERING_TEMPLATE.copy()

    def review(self, *, grade=None, brand=None, model=None, label=None):
        return screen._rtr_saved_version_review(
            None, self.box, self.brand if brand is None else brand, self.model if model is None else model,
            self.grade if grade is None else grade, self.label if label is None else label)

    def test_body_descriptor_from_pinned_calibration_excludes_version_label(self):
        source = screen._RTR_MODEL_NAME_SOURCE
        native = saved_frame(source["source_png"], source["source_png_sha256"])
        image = cv2.resize(native, (1280, 720), interpolation=cv2.INTER_AREA)
        box = [440, 441, 399, 199]
        self.assertEqual(screen._rtr_body_edges(image, box), screen._RTR_BODY_EDGES)
        image[576:583, 722:816] = 0
        self.assertEqual(screen._rtr_body_edges(image, box), screen._RTR_BODY_EDGES)
        self.assertIsNone(screen._rtr_body_edges(image, [440, 441, 200, 199]))
        self.assertIsNone(screen._rtr_body_edges(image, [900, 441, 399, 199]))

    def test_saved_review_needs_original_direct_badge_brand_and_version(self):
        with patch.object(screen, "_rtr_body_edges", return_value=screen._RTR_BODY_EDGES):
            self.assertTrue(self.review()["registered"]["passed"])
            for field in (dict(value="S"), dict(value=None), dict(source="pixel_badge_bas"),
                          dict(source_conflict=True), dict(confidence=.89)):
                with self.subTest(grade=field):
                    self.assertIsNone(self.review(grade={**self.grade, **field}))
            self.assertIsNone(self.review(brand=dict(self.brand, text="F0RD")))
            self.assertIsNone(self.review(brand=dict(self.brand, confidence=.89)))
            self.assertIsNone(self.review(model=dict(self.model, confidence=.79)))
            for text in ("MUSTANG RTR SPEC 5-FD", "MUSTANG RTR SPEC 5 10TH ANNIV FD",
                         "MUSTANG RTR SPEC 6 10TH ANNIV", "MUSTANG RTR SPEC 5 15TH ANNIV",
                         "MUSTANG RTR SPEC 5", "MUSTANG XXX SPEC 5 10TH ANNIV"):
                with self.subTest(text=text):
                    self.assertIsNone(self.review(model=dict(self.model, text=text)))

    def test_no_missing_part_or_wrong_body_even_with_exact_ocr(self):
        with patch.object(screen, "_rtr_body_edges", return_value=screen._RTR_BODY_EDGES):
            for part, (left, right) in screen._RTR_MODEL_NAME_SOURCE["version_parts"].items():
                with self.subTest(part=part):
                    bad = self.label.copy()
                    bad[:, left:right] = 0
                    self.assertIsNone(self.review(label=bad))
            self.assertIsNone(self.review(label=self.label[:, :-1]))
        for bad in (None, bytes(len(screen._RTR_BODY_EDGES))):
            with patch.object(screen, "_rtr_body_edges", return_value=bad):
                self.assertIsNone(self.review())

    def test_two_distinct_saved_hits_keep_the_third_rejected_and_live_unchanged(self):
        catalog = json.loads((ROOT / "data/generated/vehicle_catalog.json").read_text("utf-8-sig"))["vehicles"]
        original = dict(status="unknown", reasons=["no_confident_catalog_match"])
        for path, digest, score, box, caption, confidence, offset in _SAMPLES:
            with self.subTest(file=path):
                image = saved_frame(_PREFIX + path, digest)
                names = [dict(text="FORD", confidence=score, box=box),
                         dict(text=caption, confidence=confidence, box=[328, 575, 94, 8])]
                args = image, names, self.box, catalog, original, self.grade
                live, _ = screen._rtr_complete_model_image_identity(*args)
                self.assertIsNone(live)
                saved, evidence = screen._rtr_complete_model_image_identity(*args, review_small_label=True)
                if offset is None:
                    self.assertIsNone(saved)
                    continue
                self.assertEqual(saved["candidate"]["id"], screen._RTR_MODEL_NAME_SOURCE["source_model_id"])
                proof = evidence["registered_version_and_body_review"]
                self.assertFalse(proof["original"]["passed"])
                self.assertEqual(proof["offset"], offset)
                self.assertTrue(proof["registered"]["passed"])
                self.assertLessEqual(proof["body_edge_errors"], 14)
