"""Synthetic saved-card regressions. No personal scans, inventory or native controller."""
from base64 import b64decode
from difflib import SequenceMatcher
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from ma9_agent import garage_label_review as review
from ma9_agent import garage_stars as stars
from ma9_agent import global_garage_mfa_two_page as atlas
from ma9_agent import global_garage_screen as screen
from ma9_agent import user_garage_processing as saved


def band(pattern):
    image = np.full((28, 119, 3), 35, np.uint8)
    for i, mark in enumerate(pattern):
        if mark == " ":
            continue
        x = round(15 + i * 16.6)
        ink = np.array([15, 230, 250] if mark == "*" else [127, 127, 127])
        part = image[5:24, x-9:x+10]
        part[:] = np.maximum(part, 35 + (ink-35) * stars.STAR[:, :, None])
    return image


def word(text, confidence=.95, box=None):
    return dict(text=text, confidence=confidence, box=box or [0, 0, 1, 1])


def car(title, idx="a", grade="B"):
    return dict(id=idx, title=title, **{"class": grade})


class SavedStarsTest(unittest.TestCase):
    def test_only_whole_contiguous_rows_with_visible_grey_slots(self):
        for pattern, pair in [("*--", (1, 3)), ("**---", (2, 5)), ("******", (6, 6)),
                              ("*-*", None), ("* **", None), ("**", None), ("-----", None)]:
            with self.subTest(pattern=pattern):
                self.assertEqual(stars.read_band(band(pattern)), pair)
        self.assertIsNone(stars.read_band(band("****")[:, :-2]))
        patchy = band("**---")
        patchy[7:22, 25:37] = 255
        self.assertIsNone(stars.read_band(patchy))
        for bad in [(True, 5), (0, 3), (4, 3), [2, 2], (5, 7), (4.0, 5), "3/5", None]:
            self.assertFalse(stars.valid_pair(bad))

    def test_only_record_on_named_owned_clear_and_complete_cards(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[10:38, 10:129] = band("**---")
        card = dict(owned="owned", card=[10, 10, 399, 198], clipped=dict(left=False))
        self.assertEqual(stars.observe_band(image, card), (2, 5))
        for bad in [dict(owned="unknown"), dict(out_of_bounds=True), dict(geometry_uncertain=True),
                    dict(conflicts=["class"]), dict(clipped=dict(right=True)), dict(card=[10, 10, 100, 198])]:
            self.assertIsNone(stars.observe_band(image, dict(card, **bad)))
        self.assertIsNone(stars.observe_band(image[:719], card))

    def test_previews_cannot_cross_scans_cars_or_native_jobs(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[10:38, 10:129] = band("**---")
        previews = stars.StarPreviews()
        sources = [dict(scan_id="a", card=[10, 10, 399, 198], native_job_id=i) for i in (1, 2)]
        profile = dict(scan_id="a", vehicles={"one": dict(observations=[dict(source=s) for s in sources])})
        row = dict(id="one", confirmed=True, starCandidate=2, cap=5)
        for src, vid in [(sources[0], "one"), (sources[0], "one"), (sources[1], "two"),
                         (dict(sources[1], scan_id="b"), "one")]:
            previews.record(image, dict(vehicle_id=vid, star_band=[2, 5], source=src))
        previews.attach(row, profile)
        self.assertNotIn("bands", row)
        previews.record(image, dict(vehicle_id="one", star_band=[2, 5], source=sources[1]))
        image[:] = 0
        previews.attach(row, dict(profile, vehicles={"one": dict(observations=[dict(source=sources[0])])}))
        self.assertNotIn("bands", row)
        previews.attach(row, profile)
        self.assertEqual(len(row["bands"]), 2)
        for uri in row["bands"]:
            prefix, encoded = uri.split(",")
            self.assertEqual(prefix, "data:image/png;base64")
            strip = cv2.imdecode(np.frombuffer(b64decode(encoded), np.uint8), cv2.IMREAD_COLOR)
            np.testing.assert_array_equal(strip, band("**---"))


class SavedLabelTest(unittest.TestCase):
    def setUp(self):
        self.image = np.zeros((720, 1280, 3), np.uint8)
        self.box = [260, 225, 399, 198]
        self.slot = dict(box=self.box, clipped_left=False, clipped_right=False, geometry_uncertain=False)
        self.card = dict(card=self.box, owned="owned", identity_status="unknown",
                         identity_reasons=["no_confident_catalog_match"], candidate_ids=[], conflicts=[],
                         geometry_uncertain=False, out_of_bounds=False, clipped=dict(left=False, right=False),
                         class_observation=dict(value="B", source="ocr"))

    def test_area_uses_whole_cards_and_reprojects_only_valid_boxes(self):
        boxes = [self.slot, dict(self.slot, box=[1, 18, 399, 198], clipped_left=True),
                 dict(self.slot, box=[901, 440, 399, 198], geometry_uncertain=True)]
        self.assertEqual(saved.saved_card_area(boxes), (248, 213, 423, 222))
        self.assertEqual(saved.saved_card_area(boxes[1:]), (0, 0, 1280, 720))
        def recognize(image, roi):
            self.assertEqual(image.shape, (147, 279, 3))
            self.assertEqual(roi, (0, 0, 279, 147))
            return [word("4286", box=[66, 33, 33, 12]), word("B", box=[-1, 0, 8, 3]),
                    word("truncated", box=[265, 144, 30, 4]), word("empty", box=[20, 21, 0, 1])]
        rows, receipt = saved.read_saved_rows(self.image, boxes, recognize)
        self.assertEqual(rows, [word("4286", box=[348, 263, 50, 18])])
        self.assertEqual(len(receipt["raw"]), 4)
        self.assertEqual(receipt["raw"][0]["box"], [66, 33, 33, 12])

    def test_reusing_geometry_never_removes_atlas_cells_or_shifts_coordinates(self):
        boxes = [self.slot, dict(self.slot, box=[715, 440, 399, 198], clipped_right=True)]
        with patch.object(atlas, "detect_card_boxes", return_value=boxes) as detect:
            expected, regions = atlas.name_atlas(self.image)
            current, mapping = atlas.name_atlas(self.image, card_boxes=boxes)
            detect.assert_called_once()
        self.assertEqual(len(regions), 2)
        self.assertEqual(regions, mapping)
        np.testing.assert_array_equal(current, expected)

    def test_small_text_reread_is_local_and_never_reclassifies_a_conflict(self):
        x, y, _, _ = screen._field_roi(self.box, "name")
        first = word("Example", box=[x+8, y+3, 43, 10])
        second = word("Complete Long Caption", box=[x+8, y+24, 93, 8])
        crop, mapping = review.prepare(self.image, [first, second], self.card)
        self.assertEqual(crop.shape, (49, 376, 3))
        native = [word("Text", box=[0, 0, 376, 49]), word("Edge", box=[0, 0, 377, 49])]
        self.assertEqual(saved.map_processing_model_row_words(native, mapping),
                         [word("Text", box=[x+8, y+25, 94, 7])])
        for conflict in [dict(clipped={"left": True}), dict(owned="unknown"), dict(candidate_ids=["other"]),
                         dict(conflicts=["badge"]), dict(geometry_uncertain=True), dict(out_of_bounds=True),
                         dict(identity_reasons=["name_is_prefix_of_longer_title"]),
                         dict(class_observation=dict(value="C", source="ocr", source_conflict=True))]:
            self.assertIsNone(review.prepare(self.image, [first, second], dict(self.card, **conflict)))
        same, receipt = review.adopt(self.image, [first, second], [], self.card, [second], mapping)
        self.assertIs(same, self.card)
        self.assertFalse(receipt["adopted"])

    def test_numeric_caption_preserves_full_row_and_roundtrips_to_original_pixels(self):
        left, top, _, _ = screen._field_roi(self.box, "name")
        first = word("EXAMPLE", box=[left+8, top+2, 54, 12])
        second = word("718 50 YEARS EXAMPLE DESIGN", box=[left+8, top+23, 89, 9])
        tile, mapping = review.prepare(self.image, [first, second], self.card)
        self.assertEqual(tile.shape, (45, 376, 3))
        self.assertTrue(mapping["only_rec"])
        local = saved.map_processing_model_row_words([word(second["text"], box=[0, 0, 376, 45])], mapping)
        self.assertEqual(local[0]["box"], [left+8, top+24, 94, 9])
        other = dict(second, text="COMET SPECIAL 50TH EDITION")
        self.assertEqual(review.prepare(self.image, [first, other], self.card)[0].shape, (32, 376, 3))

    def test_exact_mkii_uses_one_larger_field_and_never_reinterprets_iv(self):
        left, top, right, bottom = screen._field_roi(self.box, "name")
        first = word("FORD", box=[left+8, top+2, 29, 12])
        second = word("GT MK II", box=[left+13, top+16, 50, 15])
        catalog = [car("Ford GT MK II", "car_114f5f6bcdbf2ae1"), car("Ford GT MK IV", "car_cb9081d6524bec97")]
        card = dict(self.card, identity_status="ambiguous", candidate_ids=[c["id"] for c in catalog],
                    identity_reasons=["same_class_one_character_sibling"])

        def prepare(text):
            return saved.processing_mkii_english_name_atlas(
                self.image, [first, dict(second, text=text)], catalog, card, parser_flags={"enable_model_image_identity": True})

        tile, mapping = prepare("GT MK II")
        self.assertEqual(mapping["scale"], 6)
        self.assertEqual(tile.shape, (6*(bottom-top)+32, 6*(right-left)+32, 3))
        self.assertEqual(prepare("GT MK ⅡI")[1]["scale"], 3)
        for other in ("GT MK IV", "GT MK Ⅳ"):
            self.assertIsNone(prepare(other))

    def test_fuzzy_read_requires_all_version_tokens_and_no_sibling(self):
        title = "Example Comet 718 Special 50th Edition"
        catalog = [car(title)]
        brand, model = title.split(" ", 1)
        def attempt(text=model, prior=model, rows=catalog, confidence=.95, marque=brand):
            return review._long_name_identity([word(marque), word(text, confidence)],
                                              [word(brand), word(prior)], "B", rows)
        self.assertEqual(attempt()["candidate"]["id"], "a")
        self.assertIsNotNone(attempt(model.replace("50th", "SOth")))
        self.assertIsNone(attempt(model.replace("718", "719")))
        self.assertIsNone(attempt(prior=model.replace("718", "719")))
        self.assertIsNone(attempt(prior=model+" GT"))
        self.assertIsNone(attempt(model[:-1]))
        self.assertIsNone(attempt("le " + model, marque="Examp"))
        self.assertIsNone(attempt(confidence=.79))
        for variant in (title+" GT", title.replace("718", "717"), title.replace("718", "788")):
            self.assertIsNone(attempt(rows=catalog+[car(variant, "b")]))
        self.assertIsNone(attempt(prior="Comet 718", rows=catalog+[car("Example Comet 718", "base")]))

    def test_blur_cannot_rescue_a_missing_version_or_no_parts(self):
        ref = np.random.default_rng(39).integers(0, 255, (10, 48), dtype=np.uint8)
        parts = {"body": (0, 30), "suffix": (30, None)}
        self.assertTrue(screen._review_small_label(ref, ref, parts)["passed"])
        self.assertFalse(screen._review_small_label(ref, ref, {})["passed"])
        altered = ref.copy()
        altered[:, 30:] = 0
        self.assertFalse(screen._review_small_label(altered, ref, parts)["passed"])

    def test_pruning_matches_exhaustive_winner_confidence_and_margin(self):
        rows = [(str(i), k) for i, k in enumerate(
            ["abccdefgh", "abcdeefgh", "zzzqwer", "lmnspecialedition", "specialedition",
             "qrtrun", "mnspecial", "zzabccdefgh", "defgh", "111", "lmn"])]
        for observed in ["abcddeefgh", "zzzz", "specialediton", "defgh", "lmnsepcial", "qqqq", "51111"]:
            scores = sorted(((SequenceMatcher(None, observed, k).ratio(), key, k) for key, k in rows),
                            key=lambda r: -r[0])
            best, other = screen._best_title_matches(observed, rows)
            self.assertEqual(best[0], scores[0][0])
            margin = scores[0][0] - scores[1][0] >= screen.NAME_MIN_MARGIN
            self.assertEqual(best[0] - other >= screen.NAME_MIN_MARGIN, margin)
            if margin:
                self.assertEqual(best, scores[0])
