"""Regressions for real wide layouts, including a decorated 2100 x 900 display."""
from dataclasses import replace
import unittest

import cv2
import numpy as np

from ma9_agent.daily_event_screen import image_folder
from ma9_agent.engine.evidence import Observation, PageCatalog, PageRead, PageSpec, Risk
from ma9_agent.engine.gateway import Gateway
from ma9_agent.engine.mp_pages import _start
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER as provider
from ma9_agent.engine.panel_layout import menu_panel_layout
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame
from test_loot_degraded_gallery import ROOT, _fixture
from test_loot_fast_path import CATALOG, HUB, reader, word


def covered(rects, x, y, w, h):
    return any(l <= x and t <= y and x+w <= r and y+h <= b for l, t, r, b in rects)


def bordered(left, right):
    image = np.full((720, 1560+left+right, 3), 88, np.uint8)
    image[:, :left] = (33, 14, 3)
    image[:, 1560+left:] = (31, 12, 3)
    return capture_canvas(image)[0]


class MenuSurfaceTests(unittest.TestCase):
    def test_paired_art_is_local_and_preserves_physical_mapping(self):
        for left, right in ((6, 5), (20, 21), (60, 60)):
            frame = bordered(left, right)
            raw = cv2.resize(frame, (round(frame.shape[1]*1.25), 900))
            canvas, physical = capture_canvas(raw)
            original = layout_of_frame(canvas)
            local = menu_panel_layout(canvas)
            self.assertLessEqual(abs(local.active_left-left), 1)
            self.assertLessEqual(abs(local.active_right-1560-left), 1)
            self.assertEqual(layout_of_frame(canvas), original)
            self.assertEqual(physical.canvas_point_to_raw((141, 35)), (176, 44))
            self.assertTrue(covered(provider.rois_for("detail", canvas), left+1150, 130, 113, 33))

    def test_one_side_horizontal_art_or_dark_scene_is_not_a_panel(self):
        for left, right in ((60, 0), (4, 40), (32, 60)):
            frame = bordered(left, right)
            self.assertEqual(menu_panel_layout(frame), layout_of_frame(frame))
        f = bordered(60, 60)
        f[95:] = 50
        self.assertEqual(menu_panel_layout(f), layout_of_frame(f))
        f[:] = 19
        self.assertEqual(menu_panel_layout(f), layout_of_frame(f))

    def test_ticket_digit_stays_required_on_a_decorated_surface(self):
        images = image_folder(ROOT)
        for name in ("start_zero", "start_one", "start_two"):
            with self.subTest(badge=name):
                frame = bordered(60, 60)
                panel = menu_panel_layout(frame)
                local = bind_capture(frame.view(), layout=panel)
                scale = panel.active_width / 1280
                sub = "daily_loot" if name == "start_zero" else "daily_events"
                src = cv2.imdecode(np.fromfile(images/sub/(name+".png"), np.uint8), 1)
                art = cv2.resize(src, (round(src.shape[1]*scale), round(src.shape[0]*scale)))
                h, w = art.shape[:2]
                x, y = panel.active_right-round(154*scale), 720-round(72*scale)
                l = x-w//2 if name == "start_zero" else x-round(92*scale)
                local[y-h//2:y-h//2+h, l:l+w] = art
                obs = Observation(1, .0, local, (word("开始", x-92, y-12, 52),))
                self.assertIs(_start(obs, images)[3], name == "start_zero")
                conflict = replace(obs, rows=(*obs.rows, word("1", x+5, y-12, 16)))
                self.assertFalse(_start(conflict, images)[3])

    def test_three_large_clocks_drive_title_and_tab_regions(self):
        for width in (1570, 1600, 1680):
            frame = np.full((720, width, 3), 20, np.uint8)
            mid = width//2
            for x in (mid-347, mid, mid+347):
                frame[88:119, x-70:x+70] = (75, 5, 235)
                frame[91:116, x-53:x+55:4] = 254
            regions = provider.rois_for("hub", frame)
            self.assertTrue(covered(regions, mid-347-83, 410, 166, 59), (width, regions))
            self.assertTrue(covered(regions, mid-58-35, 609, 70, 66), (width, regions))
            self.assertTrue(covered(regions, mid-562-50, 637, 100, 56), (width, regions))
            self.assertLess(provider.pixel_ratio("hub", frame), .31)

    def test_wide_button_complete_and_milestone_not_split_between_crops(self):
        frame = bordered(60, 60)
        self.assertTrue(covered(provider.rois_for("loot_hub", frame), 1334, 620, 75, 42))
        tabs = provider.rois_for("series", frame)
        self.assertEqual(sum(l < 402 < r and t < 653 and b > 628 for l,t,r,b in tabs), 1)

    def test_zero_ticket_conflict_near_lower_edge_reaches_both_readers(self):
        for size in ((1280, 720, 0), (1280, 802, 0), (1560, 720, 76), (1600, 720, 81), (1680, 720, 0)):
            frame, rows, _ = _fixture(size, "hub")
            _, _, r, b = layout_of_frame(frame).bounds_ltrb_to_canvas((120, 148, 470, 257), "left")
            charge = word("票1", r-38, b-28, 34)
            rects = provider.rois_for("loot_hub", frame)
            self.assertTrue(covered(rects, *charge["box"]), size)
            for parts in (rows, [i for i in rows if covered(rects, *i["box"])]):
                seen = CATALOG.read(Observation(1, 0., frame, (*parts, charge)))
                self.assertTrue(seen.facts.get("cost_unconfirmed"), size)
                self.assertNotIn("选车", seen.read.controls)

    def test_partial_hub_retries_full_even_with_passive_offer(self):
        # The partial read lost 比赛. Full-frame OCR sees both the label and a passive footer.
        frame, rows, _ = _fixture((1680, 720, 0), "hub")
        partial = tuple(row for row in rows if row["text"] != "比赛")
        read = CATALOG.read(Observation(1, .1, frame, partial))
        self.assertEqual(read.page, "loot_hub")
        self.assertTrue(read.read.prefer_full_ocr)
        banner = word("购买通行证", 220, 630)
        def page(obs):
            if any(r is banner for r in obs.rows):
                return PageRead(("ready",), explained=(banner,))
            return read.read
        catalog = PageCatalog((PageSpec("loot_hub", page),))
        ob, full = reader(frame, partial, HUB.probe_pages, catalog=catalog)
        full.return_value = [*rows, banner]
        gate = Gateway(ob, self.fail, None)
        for _ in range(3):
            seen = gate.look()
        self.assertEqual((ob.roi_ocr_calls, full.call_count), (1, 2))
        self.assertEqual((seen.raw.level, seen.risk.level), (Risk.OFFER, Risk.CLEAR))
        self.assertGreaterEqual(gate.tracker.streak, 2)
        ob.invalidate_cache()
        self.assertIsNone(ob._full_only)
