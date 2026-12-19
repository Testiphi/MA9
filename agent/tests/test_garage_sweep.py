"""Geometry diagnostics cannot fill a missing vehicle or certify a scan."""
from copy import deepcopy
import unittest

import numpy as np

from ma9_agent.garage_sweep import SweepAudit
from ma9_agent.user_garage_tail import HINT_TEMPLATE


def card(x, row, vid, job, *, clipped=False, conflict=False):
    y = 225 if not row else 441
    return {"observation_id": f"{job}:{x}:{row}", "vehicle_id": vid,
            "source": {"native_job_id": job},
            "raw": {"row": row, "card": [x, y, 400, 198+row], "owned": "owned",
                    "clipped": {"left": clipped, "right": False}, "out_of_bounds": False,
                    "geometry_uncertain": False, "conflicts": ["conflict"] if conflict else []}}


def image(*, empty=None, photo=None):
    bgr = np.zeros((720, 1280, 3), np.uint8)
    if empty is not None:
        h, w = HINT_TEMPLATE.shape
        x = empty + 200 - w//2
        bgr[486:486+h, x:x+w] = HINT_TEMPLATE[:, :, None]
    if photo is not None:
        bgr[476:597, photo+24:photo+376] = np.random.default_rng(5).integers(
            0, 255, (121, 352, 3), dtype=np.uint8)
    return bgr


def report(pages, accepted=("top", "bottom"), mode="saved_prefix"):
    audit = SweepAudit()
    for idx, (bgr, reading) in enumerate(pages, 1):
        audit.add(idx, bgr, reading)
    return audit.report("local", set(accepted), mode=mode)


def column(x, job):
    return [card(x, 0, "top", job), card(x, 1, "bottom", job)]


class SweepTest(unittest.TestCase):
    def test_forward_scroll_stationary_and_rebound_collapse_only_same_positions(self):
        pages = [(image(), column(x, job)) for job, x in enumerate((425, 141, 141, 300), 1)]
        output = report(pages)
        self.assertEqual(output["counts"], {"named": 2})
        self.assertEqual(output["column_count"], 1)
        self.assertEqual(output["issues"] + output["breaks"], [])
        self.assertEqual([q["shift"] for q in output["transitions"]], [284, 0, -159])
        self.assertFalse(output["whole_inventory_complete"])

    def test_different_photo_confirms_shift_but_cannot_give_anonymous_slot_a_name(self):
        def page(x, job):
            return image(photo=x), [card(x, 0, "top", job), card(x, 1, None, job)]
        pages = [page(474, 1), page(189, 2)]
        originals = deepcopy([r for _, r in pages])
        out = report(pages)
        self.assertEqual(out["photo_confirmations"], 1)
        self.assertEqual(out["counts"], {"named": 1, "unassigned": 1})
        self.assertEqual(out["issues"][0]["row"], 1)
        self.assertEqual([r for _, r in pages], originals)
        pages[1] = (image(photo=215), pages[1][1])
        self.assertEqual(len(report(pages)["breaks"]), 1)

    def test_independent_matching_placeholder_views_are_required(self):
        def page(x, job):
            return image(empty=x), [card(x, 0, "top", job)]

        pages = [page(473, 1), page(188, 2)]
        output = report(pages)
        self.assertEqual(output["counts"], {"named": 1, "placeholder": 1})
        self.assertEqual(output["placeholder_confirmations"], 1)
        self.assertFalse(output["whole_inventory_complete"])
        for bad in [(image(), pages[1][1]), (image(empty=218), pages[1][1])]:
            invalid = report([pages[0], bad])
            self.assertEqual(invalid["breaks"][0]["reason"], "single_anchor_without_second_photo")
            self.assertNotIn("placeholder", invalid["counts"])
        same = report([pages[0], page(188, 1)])
        self.assertEqual(same["counts"], {"single_capture": 1, "unobserved": 1})

    def test_paired_photos_bridge_alternating_ocr_gaps_without_transferring_names(self):
        def page(x, job, top, bottom, *, bottom_shift=0):
            bgr = image()
            for row, (y, dx) in enumerate(((225, 0), (441, bottom_shift))):
                bgr[y+35:y+156, x+45+dx:x+225+dx] = np.random.default_rng(8+row).integers(
                    0, 255, (121, 180, 3), dtype=np.uint8)
            return bgr, [card(x, 0, top, job), card(x, 1, bottom, job)]

        before = page(575, 1, "top", None)
        after = page(291, 2, None, "bottom")
        result = report([before, after])
        self.assertEqual(result["photo_pair_confirmations"], 1)
        self.assertEqual(result["column_count"], 1)
        self.assertEqual(result["counts"], {"single_capture": 2})
        self.assertEqual(result["transitions"][0]["shift"], 284)
        self.assertEqual(result["unique_named_vehicles"], 0)
        for bad in (page(291, 2, None, None), page(291, 2, "other", "bottom"),
                    page(291, 2, None, "top"),
                    page(291, 2, None, "bottom", bottom_shift=18)):
            invalid = report([before, bad])
            self.assertEqual(invalid["photo_pair_confirmations"], 0)
            self.assertTrue(invalid["breaks"])
        # A changed panel invalidates the wider crop. Both independently
        # matched central photos are still present in this complete column.
        after[0][260:381, 291+265:291+350] = 247
        shared = report([page(575, 1, "top", "bottom"), after])
        self.assertEqual(shared["photo_pair_confirmations"], 1)
        self.assertEqual(shared["counts"], {"single_capture": 1, "named": 1})

    def test_empty_frame_and_ordinal_gap_cannot_disappear_from_diagnostics(self):
        single = report([(image(), [card(80, 0, "top", 1, clipped=True)])])
        self.assertEqual(single["issues"], [{"frame": 1, "reason": "no_full_card"}])
        audit = SweepAudit()
        for n in (1, 3):
            audit.add(n, image(), column(120, n))
        broken = audit.report("test", {"top", "bottom"}, mode="saved_prefix")
        self.assertEqual(broken["breaks"], [{"frame": 3, "reason": "nonconsecutive_frame"}])
        self.assertEqual(broken["unique_named_vehicles"], 0)

    def test_occupied_lower_slot_and_previously_empty_same_location_conflict(self):
        p = [(image(empty=120), column(540, 1) + [card(120, 0, "last", 1)]),
             (image(), column(540, 2) + [card(120, 0, "last", 2), card(120, 1, "other", 2)])]
        self.assertEqual(report(p, ("top", "bottom", "last"))["counts"]["conflict"], 1)
        self.assertNotIn("placeholder", report([(image(empty=120), column(120, 1)),
                                               (image(empty=120), column(120, 2))])["counts"])

    def test_discontinuities_cannot_create_a_contiguous_grid(self):
        for second, reason in [
                (column(95, 2), "large_displacement"),
                ([card(280, 0, "top", 2), card(260, 1, "bottom", 2)], "inconsistent_row_or_motion"),
                ([card(180, 0, "next", 2)], "no_common_named_card"),
                ([card(180, 1, "top", 2)], "inconsistent_row_or_motion"),
                ([], "no_common_named_card")]:
            with self.subTest(reason=reason):
                result = report([(image(), column(580, 1)), (image(), second)])
                self.assertEqual(result["breaks"], [{"frame": 2, "reason": reason}])
                self.assertNotIn("named", result["counts"])

    def test_report_gap_and_distinguish_section_separator(self):
        for pitch in (415, 520, 680):
            def entries(job):
                return column(110, job) + [card(110+pitch, 0, "a", job), card(110+pitch, 1, "b", job)]
            pages = [(image(), entries(job)) for job in (1, 2)]
            res = report(pages, ("top", "bottom", "a", "b"), mode="terminal_controls_and_successful_convergence")
            self.assertEqual(res["counts"], {"named": 4})
            self.assertEqual(bool(res["issues"]), pitch == 680)
            self.assertFalse(res["whole_inventory_complete"])

    def test_single_job_missing_and_clipped_observations_stay_separate(self):
        pages = [(image(), column(500, j) + [card(85, 0, "x", j, conflict=j == 2),
                                             card(85, 1, "y", j, clipped=True)]) for j in (1, 2)]
        out = report(pages, ("top", "bottom", "x", "y"))
        self.assertEqual(out["counts"], {"single_capture": 1, "unobserved": 1, "named": 2})
        out = report(pages, ("top", "bottom"))
        self.assertEqual(out["counts"], {"single_capture": 1, "unobserved": 1, "named": 2})
        rejected = report([(image(), column(500, j)) for j in (1, 2)], ("top",))
        self.assertEqual(rejected["counts"], {"named": 1, "not_exported": 1})
        self.assertEqual(rejected["unique_named_vehicles"], 1)

    def test_same_slot_with_different_identities_and_duplicate_positions_are_flagged(self):
        pages = [(image(), column(500, j) + [card(85, 0, vid, j), card(85, 1, "bottom", j)])
                 for j, vid in [(1, "x"), (2, "y")]]
        out = report(pages, ("top", "bottom", "x", "y"))
        self.assertTrue(out["breaks"])
        pages = [(image(), column(500, j) + [card(85, 0, vid, j), card(85, 1, "other", j)])
                 for j, vid in [(1, "x"), (2, "y")]]
        out = report(pages, ("top", "bottom", "x", "y", "other"))
        self.assertEqual(out["counts"]["conflict"], 1)
        out = report([(image(), column(500, j)) for j in (1, 2)] +
                     [(image(), column(100, j)) for j in (3, 4)])
        self.assertIn("identity_in_multiple_positions", {q["reason"] for q in out["issues"]})
        self.assertEqual(out["unique_named_vehicles"], 2)
