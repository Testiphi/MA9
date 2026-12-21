"""Recognition may add corroboration. Neither a glyph nor a crop authorizes an input."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent.device_port import AndroidContextBridge, StoragePaths
from ma9_agent.gauntlet_daily_fsm import observe_daily_sample
from ma9_agent.gauntlet_guard import DailyGuard, FULL, Halt, Sample, reject_risk
from ma9_agent.gauntlet_plaques import corroborate_grades, grade_bank, grade_tile, plaques, review_short_fields
from ma9_agent.gauntlet_runtime_hooks import _attack_words
from ma9_agent.viewport import full_frame_roi
from popup_fixtures import paint_close
from test_gauntlet_counters import word, panel, reader


ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "assets/resource/image"
SIZES = ((1280, 720), (1600, 720), (1280, 802), (1280, 960))
VALUES = ("2,991", "2,494", "3,357", "4,438", "4,415")


def tile(reference):
    image = np.full((32, 32, 3), 240, np.uint8)
    image[3:29, 4:28] = np.rint(240-reference.astype(float)*205/255)[:, :, None]
    return image


def profile(width=1280, height=720, *, cross=True):
    frame, rows = panel(width, height)
    rows = rows[:1]
    dx, dy = (width-1280)//2, (height-720)//2
    rows.append(word("用户ID", (475+dx, 186+dy, 60, 25)))
    paint_close(frame, 1159+dx, 153+dy, size=48, glyph=cross)
    bank = grade_bank(IMAGES)
    for i, (v, g) in enumerate(zip(VALUES, "DDCSS")):
        x, y = 105+219*i+dx, 448+dy
        frame[y:y+32, x+93:x+125] = tile(bank[g])
        if i == 2:
            rows.extend((word(v, (x+18, y, 69, 30)), word("C", (x+93, y, 31, 32), .48)))
        else:
            rows.append(word(v+("□" if i == 1 else g), (x-4, y-3, 134, 39)))
    return frame, rows


def line_io(storage):
    io = reader([v for v in VALUES for _ in range(2)])
    io.context = AndroidContextBridge(object(), storage=storage)
    return io


def short_labels(width=1280, height=720, *, split=True):
    frame, rows = profile(width, height)
    rows = rows[:2]
    bank = grade_bank(IMAGES)
    for i, score in enumerate(("673", "782", "831", "823", "940")):
        x = 105+219*i+(width-1280)//2
        y = 448+(height-720)//2
        frame[y:y+32, x:x+125] = 32
        frame[y:y+32, x:x+69] = 240
        frame[y+2:y+30, x+18:x+67] = 35
        frame[y+5:y+27:4, x+5:x+13] = 30
        frame[y:y+32, x+73:x+105] = tile(bank["D"])
        if i == 0:
            rows.append(word("鑫6730", (x-4, y-3, 114, 39), .72))
        elif split and i == 4:
            rows.extend((word(score, (x+18, y, 50, 32)), word("D", (x+73, y, 32, 32), .77)))
        else:
            rows.append(word(score+"D", (x+18, y, 87, 32)))
    return frame, rows


SHORT_READS = ("673", "673", "673D", "673D", "D", "D", "940", "940")


def short_reader(values=SHORT_READS, root=ROOT):
    io = reader(values)
    io.context = AndroidContextBridge(object(), storage=StoragePaths.desktop(root))
    return io


class ShortPlaqueChecks(TestCase):
    def test_matching_caption_full_pair_and_letter_needed_in_each_layout(self):
        for w, h in SIZES:
            with self.subTest(size=(w, h)):
                frame, rows = short_labels(w, h)
                rows.append(word("X", (1143+(w-1280)//2, 137+(h-720)//2, 32, 32)))
                original = [dict(r) for r in rows]
                io = short_reader()
                result = DailyGuard.profile_labels(io, frame, rows)
                added = [r for r in result if r.get("source") == "verified_score_fields"]
                self.assertEqual([(r["text"], r["original_text"]) for r in added],
                                 [("673D", "鑫6730"), ("940D", "940 D")])
                self.assertEqual(io.ocr_fn.call_count, 8)
                self.assertEqual(rows, original)

    def test_price_words_nearby_numbers_and_missing_modal_evidence_veto_before_crops(self):
        frame, rows = short_labels(split=False)
        for token in ("确认", "价格", "¥", "补票", "花费", "取消", "人民币", "673", "S"):
            with self.subTest(token=token):
                marked = rows+[word(token, (151, 448, 30, 32), .01)]
                io = short_reader()
                self.assertEqual(DailyGuard.profile_labels(io, frame, marked), marked)
                io.ocr_fn.assert_not_called()
        for evidence in (rows[1:], rows[:1]+rows[2:]):
            io = short_reader()
            self.assertEqual(DailyGuard.profile_labels(io, frame, evidence), evidence)
            io.ocr_fn.assert_not_called()

    def test_original_number_real_wide_panel_low_confidence_and_unreadable_badge_preserved(self):
        frame, rows = short_labels(split=False)
        for text in ("6730", "1673", "673D", "价6730", "币6730", "¥6730", "鑫6739", "鑫67300"):
            marked = rows[:2]+[dict(rows[2], text=text)]+rows[3:]
            io = short_reader()
            self.assertEqual(review_short_fields(io, frame, marked), marked)
            io.ocr_fn.assert_not_called()
        for index, value in enumerate(("678", "6730", "673C", "6730", "S", "C")):
            for failure in (value, []):
                reads = list(SHORT_READS)
                reads[index] = failure
                self.assertEqual(review_short_fields(short_reader(reads), frame, rows), rows)
        wide = profile()[0]
        damaged = frame.copy()
        damaged[453:475, 110:118] = 240
        bad_letter = frame.copy()
        bad_letter[448:480, 178:210] = tile(grade_bank(IMAGES)["A"])
        with TemporaryDirectory() as directory:
            for image, root in ((wide, ROOT), (damaged, ROOT), (bad_letter, ROOT), (frame, Path(directory))):
                io = short_reader(root=root)
                self.assertEqual(review_short_fields(io, image, rows), rows)
                io.ocr_fn.assert_not_called()

    def test_disagreement_between_separate_boxes_and_tile_cannot_relabel(self):
        frame, rows = short_labels()
        edited = rows[:2]+[dict(rows[2], text="673D")]+rows[3:-1]+[dict(rows[-1], text="C")]
        io = short_reader()
        self.assertEqual(review_short_fields(io, frame, edited), edited)
        io.ocr_fn.assert_not_called()


class TileChecks(TestCase):
    def test_six_classes_scale_and_missing_stale_corrupt_resources(self):
        bank = grade_bank(IMAGES)
        self.assertEqual(set(bank), set("ABCDRS"))
        for g, ref in bank.items():
            for edge in (32, 34, 36, 43):
                f = cv2.resize(tile(ref), (edge, edge))
                self.assertEqual(grade_tile(f, full_frame_roi(f), bank), g)
            damaged = tile(ref)
            damaged[8:25, 8:24] = 245
            self.assertIsNone(grade_tile(damaged, full_frame_roi(damaged), bank))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "gauntlet/grade_tiles.png"
            self.assertIsNone(grade_bank(root))
            path.parent.mkdir()
            path.write_bytes((IMAGES / "gauntlet/grade_tiles.png").read_bytes())
            self.assertEqual(set(grade_bank(root)), set(bank))
            path.write_bytes(b"corrupt")
            self.assertIsNone(grade_bank(root))
        self.assertIsNone(grade_tile(tile(bank["D"]), (0, 0, 32, 32), None))
        self.assertIsNone(grade_tile(tile(bank["D"]), (0, 0, 32, 32), {"D": bank["D"]}))
        self.assertIsNone(grade_tile(tile(bank["D"]), (-1, 0, 32, 32), bank))

    def test_original_digits_and_class_evidence_required_in_each_layout(self):
        for w, h in SIZES:
            frame, rows = profile(w, h)
            with self.subTest(size=(w, h)), TemporaryDirectory() as directory:
                for storage in (StoragePaths.desktop(ROOT), StoragePaths.android(ROOT, directory)):
                    io = line_io(storage)
                    original = [dict(r) for r in rows]
                    obs = observe_daily_sample(io, Sample(frame, rows, None, None), None)
                    self.assertEqual(obs.opponent_profile.grades, tuple("DDCSS"))
                    self.assertIn("grade_tiles", obs.evidence_sources)
                    self.assertEqual(io.ocr_fn.call_count, 10)
                    self.assertEqual(rows, original)
                self.assertFalse(list(Path(directory).iterdir()))

    def test_missing_source_cross_or_rival_evidence_cannot_fill_a_blank(self):
        frame, rows = profile()
        for f, text, storage in ((frame, rows, None), (profile(cross=False)[0], rows, StoragePaths.desktop(ROOT)),
                                 (frame, rows+[word("B", (416, 448, 32, 32), .01)], StoragePaths.desktop(ROOT)),
                                 (frame, rows+[word("3,494", (342, 448, 68, 32), .01)], StoragePaths.desktop(ROOT)),
                                 (frame, rows+[word("价格", (650, 540, 70, 36), .01)], StoragePaths.desktop(ROOT))):
            io = line_io(storage)
            obs = observe_daily_sample(io, Sample(f, text, None, None), None)
            self.assertNotIn("grade_tiles", obs.evidence_sources)
            self.assertEqual(obs.opponent_profile.grades[1], "")
        io = line_io(StoragePaths.desktop(ROOT))
        sample = Sample(frame, rows+[word("￥", (390, 144, 18, 32), .01)], None, None)
        obs = observe_daily_sample(io, sample, None)
        io.ocr_fn.assert_not_called()
        self.assertIsNone(obs.opponent_profile)
        with self.assertRaisesRegex(Halt, "forbidden_purchase"):
            reject_risk(sample, popup=obs.popup)

    def test_consensus_cannot_be_circular_or_ignore_a_competing_grade(self):
        f, rows = profile()
        bank = grade_bank(IMAGES)
        ratings = tuple(int(v.replace(",", "")) for v in VALUES)
        profile_data = SimpleNamespace(grades=("", "", "C", "S", "S"), ranks=ratings)
        scores = [(n, grade, b) for n, grade, (_, b) in zip(ratings, profile_data.grades, plaques(f))]
        self.assertIsNone(corroborate_grades(f, [], profile_data, scores, bank))
        profile_data.grades = ("D", "", "C", "S", "S")
        scores[0] = (ratings[0], "D", scores[0][2])
        self.assertEqual(corroborate_grades(f, rows, profile_data, scores, bank), tuple("DDCSS"))
        self.assertIsNone(corroborate_grades(f, rows+[word("C", scores[1][2], .01)], profile_data, scores, bank))
        profile_data.grades = ("B", "", "C", "S", "S")
        self.assertIsNone(corroborate_grades(f, rows, profile_data, scores, bank))


class ExpandedGuardChecks(TestCase):
    def test_full_legacy_actual_and_missing_roi_keep_edge_risk(self):
        for w, h in SIZES:
            frame = np.zeros((h, w, 3), np.uint8)
            full = (0, 0, w, h)
            guard = Mock()
            guard.observe.side_effect = lambda img, words, stage: Sample(img, words, None, None)
            ocr = Mock(return_value=[word("￥", (w-30, h-40, 18, 22), .01)])
            for area in (None, FULL, full, list(full)):
                with self.assertRaises(Halt):
                    _attack_words(None, frame, area, ocr=ocr, guard=guard, stage="verify")
                self.assertEqual(ocr.call_args.args[2], full)
            _attack_words(None, frame, (60, 22, 360, 30), ocr=ocr, guard=guard, stage="verify")
            self.assertEqual(guard.observe.call_count, 4)

    def test_verified_cross_weak_x_recheck_is_local_and_preserves_vetoes(self):
        def probe(_context, frame, roi):
            h, w = frame.shape[:2]
            if frame[0, 0, 0] < 200:
                return []
            return [word("X", (w//4, h//4, w//2, h//2), .84)]
        for w, h in SIZES:
            frame, rows = profile(w, h)
            dx, dy = (w-1280)//2, (h-720)//2
            rows = [r for r in rows if r["text"] != "C"]
            rows[3]["text"] = "2,494D"
            rows.append(word("X", (1147+dx, 141+dy, 24, 24), .50))
            guard = DailyGuard(None, None, probe, lambda _: None, None)
            verified = guard.profile_labels(frame, rows)
            self.assertEqual(verified[:-1], rows)
            self.assertEqual(verified[-1]["source"], "two_scale_profile_glyph")
            for bad in ("￥", "确定", "取消", "购买", "价格"):
                blocked = rows+[word(bad, (300, 550, 45, 26), .03)]
                self.assertEqual(guard.profile_labels(frame, blocked), blocked)
            for bad in ("Y", "¥"):
                other = rows+[word(bad, (1149+dx, 140+dy, 21, 23), .01)]
                self.assertEqual(guard.profile_labels(frame, other), other)
            self.assertEqual(guard.profile_labels(profile(w, h, cross=False)[0], rows), rows)
            guard.ocr_fn = lambda c, f, r: (probe(c, f, r) if f[0, 0, 0] > 200
                                            else [word("￥", (70, 45, 69, 64), .01)])
            self.assertEqual(guard.profile_labels(frame, rows), rows)
            guard.ocr_fn = lambda c, f, r: probe(c, f, r) if f.shape[0] < 180 else []
            self.assertEqual(guard.profile_labels(frame, rows), rows)
