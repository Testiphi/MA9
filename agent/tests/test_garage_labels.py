"""The garage reader's picture paths, on synthetic cards built from the stored pictures."""
from __future__ import annotations

from copy import deepcopy
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import garage_cards as kit
from ma9_agent import garage_label_data as data, garage_labels, global_garage_screen as screen

FLAGS = dict(enable_pixel_badge_c=True, enable_pixel_badge_bas=True, enable_badge_r_refutation=True,
             enable_short_model_identity=True, enable_image_brand_identity=True, enable_model_image_identity=True)
#: The readings in ``garage_cards`` are too damaged for the name alone, so these paths decide.
DECIDED_BY_PICTURE = {
    "saleen": "model_image_with_ocr_brand_and_independent_class",
    "r1": "exact_short_model_with_model_image_and_independent_class",
    "amg": "model_image_with_damaged_long_name_and_independent_class",
    "halloween": "complete_Halloween_model_and_version_image_with_exact_brand_and_independent_a",
    "ford_gt": "complete_short_model_with_image_brand_and_independent_class",
    "countach": "complete_model_image_with_exact_brand_and_independent_d",
    "rtr": "complete_RTR_model_and_version_image_with_exact_brand_and_independent_b",
    "rtr_saved": "complete_RTR_model_and_version_image_with_exact_brand_and_independent_b",
    "charger": "complete_bound_model_image_with_independent_c",
    "formula_1": "complete_bound_model_image_with_independent_a",
    "formula_2": "complete_bound_model_image_with_independent_a",
}


def read(frame, rows, grade):
    return screen.read_card(frame, [*rows, kit.badge(grade)], kit.CATALOG, kit.CARD, **FLAGS)


class PicturePathTest(unittest.TestCase):
    def test_each_stored_picture_settles_its_own_car(self):
        for key, basis in DECIDED_BY_PICTURE.items():
            with self.subTest(key):
                frame, rows = kit.card(key)
                car = kit.car_of(key)
                result = read(frame, rows, car["class"])
                self.assertEqual((result["identity_status"], result["identity_basis"]), ("unique", basis))
                self.assertEqual(result["candidate"]["id"], car["id"])
                self.assertEqual(result["name_text"], kit.LABELS[key][1])

    def test_reading_and_grade_without_the_picture_settle_nothing(self):
        blank = kit.blank()
        for key in DECIDED_BY_PICTURE:
            with self.subTest(key):
                _, rows = kit.card(key)
                self.assertNotEqual(read(blank, rows, kit.car_of(key)["class"])["identity_status"], "unique")

    def test_the_picture_of_another_grade_settles_nothing(self):
        for key, basis in DECIDED_BY_PICTURE.items():
            frame, rows = kit.card(key)
            for grade in set("DCBAS") - {kit.car_of(key)["class"]}:
                with self.subTest(key, grade=grade):
                    self.assertNotEqual(read(frame, rows, grade)["identity_basis"], basis)

    def test_missing_class_paths_need_the_whole_label(self):
        for key in ("ds", "arash"):
            with self.subTest(key):
                frame, rows = kit.card(key)
                result, _ = screen._model_name_image_identity(frame, rows, kit.CARD, kit.CATALOG)
                self.assertEqual(result["candidate"]["id"], kit.car_of(key)["id"])
                x, y, w, h = rows[1]["box"]
                frame[y:y + h, x + w // 2:x + w] = 236
                self.assertIsNone(screen._model_name_image_identity(frame, rows, kit.CARD, kit.CATALOG)[0])

    def test_a_changed_version_region_is_refused(self):
        for key in ("formula_1", "formula_2"):
            for part, (start, end) in screen._WHOLE_LABELS[1]["views"][0]["parts"].items():
                with self.subTest(key, part=part):
                    frame, rows = kit.card(key)
                    x, y, _, h = rows[1]["box"]
                    frame[y:y + h, x + start:x + end] = frame[y:y + h, x + start:x + end][:, ::-1].copy()
                    self.assertNotEqual(read(frame, rows, "A")["identity_status"], "unique")


class StoredPicturesTest(unittest.TestCase):
    def test_a_damaged_picture_is_never_used(self):
        entry = data.PICTURES["ford_logo"]
        self.assertFalse(garage_labels.decode(entry).flags.writeable)
        for change in (dict(sha256="0" * 64), dict(shape=[35, 14, 3]), dict(png=entry["png"][:40])):
            with self.subTest(change=list(change)), self.assertRaises((ValueError, cv2.error)):
                garage_labels.decode({**entry, **change})

    def test_reports_cannot_change_the_stored_source(self):
        garage_labels.source("ford_logo")["shape"] = "changed"
        self.assertEqual(garage_labels.source("ford_logo")["shape"], [14, 35, 3])

    def test_small_text_rule_is_data(self):
        row = data.WHOLE_LABELS[1]
        self.assertTrue(garage_labels.allows_small_text(row, "gen3evochampionshipedition"))
        self.assertTrue(garage_labels.allows_small_text(row, "gen3evgchampionshipedition"))
        for text in ("gen2evochampionship", "gen3championship", "gen3evo"):
            self.assertFalse(garage_labels.allows_small_text(row, text), text)
        self.assertFalse(garage_labels.allows_small_text(data.WHOLE_LABELS[0], "hellcat"))


class NewCarIsOnlyDataTest(unittest.TestCase):
    """A car the reader has never heard of, added through the tool and nothing else."""

    CAR = dict(id="car_test_only", title="Zonvar Meridian Night Edition", **{"class": "S"})

    def setUp(self):
        from tools import garage_labels as tool
        self.tool = tool
        self.cars = [*kit.CATALOG, self.CAR]
        self.frame, self.label = self.drawn("MERIDIAN NIGHT EDITION")
        self.brand_box = [self.label[0], self.label[1] - 14, 40, 10]

    @staticmethod
    def drawn(text):
        frame = kit.blank()
        big = np.full((44, 376, 3), 236, np.uint8)
        cv2.putText(big, text, (4, 34), cv2.FONT_HERSHEY_SIMPLEX, .92, (25, 25, 25), 3, cv2.LINE_AA)
        x, y = kit.CARD[0] + kit.CARD[2] - 118, kit.CARD[1] + 131
        return frame, kit.paste(frame, cv2.resize(big, (94, 11), interpolation=cv2.INTER_AREA), x, y)

    def row(self, **changes):
        return self.tool.new_row(self.frame, **{**dict(
            card=kit.CARD, car=self.CAR, brand="ZONVAR", model="MERIDIAN NIGHT EDITION",
            brand_box=self.brand_box, lines=[self.label], cue="meridian", parts=[("NIGHT", 40, 60)]), **changes})

    def read(self, frame, row, pictures, text="MERIDIAN N1GMT EOITIOM"):
        rows = [kit.word("ZONVAR", self.brand_box), kit.word(text, self.label), kit.badge("S")]
        with patch.object(screen, "_WHOLE_LABELS", (*screen._WHOLE_LABELS, garage_labels.bind(row, pictures))):
            return screen.read_card(frame, rows, self.cars, kit.CARD, **FLAGS)

    def test_row_from_one_frame_is_enough(self):
        row, pictures = self.row()
        self.assertEqual(self.tool.problems({**data.PICTURES, **pictures}, [*data.WHOLE_LABELS, row], self.cars), [])
        identity, _ = self.tool.proves(self.frame, dict(row, brand_box=self.brand_box), pictures, self.cars)
        self.assertEqual(identity["candidate"]["id"], self.CAR["id"])
        result = self.read(self.frame, row, pictures, text="MERIDIAN MIGMT EOITIOM X")
        self.assertEqual((result["identity_status"], result["identity_basis"]),
                         ("unique", "complete_bound_model_image_with_independent_s"))
        other, _ = self.drawn("MERIDIAN LIGHT EDITION")
        self.assertNotEqual(self.read(other, row, pictures, text="MERIDIAN MIGMT EOITIOM X")["identity_basis"],
                            "complete_bound_model_image_with_independent_s")

    def test_a_row_that_cannot_work_is_refused(self):
        with self.assertRaises(ValueError):
            self.row(lines=[[self.label[0], self.label[1] + 30, 94, 11]])
        for change, wanted in ((dict(brand="ZONDA"), "brand and model"), (dict(parts=[("NIGHT", 40, 160)]), "part lies")):
            row, pictures = self.row(**change)
            found = self.tool.problems({**data.PICTURES, **pictures}, [*data.WHOLE_LABELS, row], self.cars)
            self.assertTrue(any(wanted in line for line in found), found)
        row, pictures = self.row()
        twin = deepcopy({**row, "id": kit.CATALOG[0]["id"], "title": kit.CATALOG[0]["title"]})
        found = self.tool.problems(pictures, [row, twin], self.cars)
        self.assertTrue(any("looks like" in line for line in found), found)

    def test_written_data_reads_back_the_same(self):
        import importlib
        import sys
        from tempfile import TemporaryDirectory

        row, pictures = self.row()
        expected_pictures = {**data.PICTURES, **pictures}
        expected_rows = [*data.WHOLE_LABELS, row]
        with TemporaryDirectory() as tmp:
            pkg_dir = self.tool.Path(tmp) / "_garage_label_roundtrip_pkg"
            pkg_dir.mkdir()
            (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
            written = self.tool.write_modules(expected_pictures, expected_rows, directory=pkg_dir)
            self.assertTrue(all(len(text.splitlines()) <= self.tool.MAX_MODULE_LINES for text in written.values()))
            self.assertEqual(self.tool.layout_problems(expected_pictures, expected_rows, directory=pkg_dir), [])
            sys.path.insert(0, tmp)
            try:
                loaded = importlib.import_module("_garage_label_roundtrip_pkg.garage_label_data")
                self.assertEqual(loaded.PICTURES, expected_pictures)
                self.assertEqual(list(loaded.PICTURES), sorted(expected_pictures))
                self.assertEqual(loaded.WHOLE_LABELS, expected_rows)
            finally:
                sys.path.remove(tmp)
                for key in list(sys.modules):
                    if key == "_garage_label_roundtrip_pkg" or key.startswith("_garage_label_roundtrip_pkg."):
                        del sys.modules[key]
        self.assertEqual(self.tool.layout_problems(data.PICTURES, data.WHOLE_LABELS), [])


class CompareReadersTest(unittest.TestCase):
    def test_every_differing_field_is_named(self):
        from tools.garage_labels import differences
        a = dict(cards=[dict(name="x", score=.9)], page="list")
        self.assertEqual(differences(a, deepcopy(a)), [])
        self.assertEqual(differences(a, dict(cards=[dict(name="y", stars=1)], page="list")),
                         [".cards[0].name: 'x' -> 'y'", ".cards[0].score: only in base",
                          ".cards[0].stars: only in current"])
        self.assertEqual(len(differences(1, True)), 1)


if __name__ == "__main__":
    unittest.main()
