"""A missed phone OCR crop must not interrupt the consecutive evidence needed to enter MP."""
from unittest import TestCase

import numpy as np

from engine_kit import VirtualClock
from ma9_agent.engine.evidence import PageCatalog, PageRead, PageSpec, Tracker
from ma9_agent.engine.mp_pages import hub
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.viewport import capture_canvas


class PhoneRoiRetryTests(TestCase):
    def make_observer(self, page, width=1584, fallback=None):
        def spec(name):
            return PageSpec(name, lambda obs: PageRead() if obs.text == name.upper() else None,
                            covers=frozenset({"menu"}) if name != "menu" else frozenset())

        def words(name):
            return [dict(text=name, confidence=.99, box=[300, 360, 110, 30])] if name else []

        self.full_page = page
        self.calls = []
        def capture():
            raw = np.full((720, width, 3), 65, np.uint8)
            return capture_canvas(raw, safe_inset_left=76 if width > 1280 else 0)[0]

        def read(frame, rects=None):
            self.calls.append((frame, bool(rects)))
            return words(fallback if rects else self.full_page)

        catalog = PageCatalog(spec(name) for name in ("hub", "series", "menu", "detail"))
        obs = Observer(capture, read, catalog, VirtualClock(), lambda: False,
                       batch_roi=read, roi_provider=DEFAULT_ROI_PROVIDER)
        obs.hint_page(page)
        return obs

    def test_first_miss_rechecks_same_capture_then_retains_full_until_input(self):
        for page in ("hub", "series"):
            for fallback in (None, "menu"):
                with self.subTest(page=page, fallback=fallback):
                    obs = self.make_observer(page, fallback=fallback)
                    tracker = Tracker()
                    first = obs.look()
                    self.assertEqual(first.page, page)
                    self.assertIs(self.calls[0][0], self.calls[1][0])
                    self.assertEqual(tracker.push(first), 1)
                    self.assertEqual(tracker.push(obs.look()), 2)
                    self.assertEqual((obs.seq, obs.roi_ocr_calls, obs.full_ocr_calls), (2, 1, 2))
                    obs.invalidate_cache()
                    obs.hint_page(page)
                    self.assertEqual(obs.look().page, page)
                    self.assertEqual(obs.roi_ocr_calls, 2)

    def test_different_page_on_immediate_or_later_full_read_can_use_crops(self):
        for switch_immediately in (False, True):
            obs = self.make_observer("hub")
            if not switch_immediately:
                self.assertEqual(obs.look().page, "hub")
            self.full_page = "series"
            self.assertEqual(obs.look().page, "series")
            self.assertEqual(obs.look().page, "series")
            self.assertEqual(obs.roi_ocr_calls, 2)

    def test_hub_recognized_but_cropped_multiplayer_tab_loses_trial_entry(self):
        def word(text, x, y):
            return dict(text=text, confidence=.98, box=[x-36, y-12, 72, 24])

        frame = capture_canvas(np.full((720, 1600, 3), 65, np.uint8), safe_inset_left=78)[0]
        rows = [word("通行证", 301, 662), word("赛季", 555, 662), word("每日", 785, 662),
                word("俱乐部", 1221, 662), word("幽灵", 344, 416), word("世界系列赛", 345, 458),
                word("试驾挑战", 675, 416), word("大师系列赛", 675, 458), word("擂台", 1335, 416),
                word("06天20小时", 345, 99), word("06天20小时", 675, 99)]
        full = rows + [dict(text="多人游戏", confidence=.98, box=[680, 660, 110, 32])]
        obs = Observer(lambda: frame, lambda _: full, PageCatalog([PageSpec("hub", hub)]),
                       VirtualClock(), lambda: False, batch_roi=lambda *_: rows, roi_provider=DEFAULT_ROI_PROVIDER)
        obs.hint_page("hub")
        self.assertIn("试驾挑战", obs.look().read.controls)
        self.assertEqual((obs.seq, obs.roi_ocr_calls, obs.full_ocr_calls), (1, 1, 1))

    def test_normal_misses_keep_two_capture_budget_and_successful_phone_crops_stay_fast(self):
        for page, width in (("detail", 1584), ("hub", 1280), ("series", 1280)):
            obs = self.make_observer(page, width)
            self.assertIsNone(obs.look().page)
            self.assertEqual(obs.look().page, page)
            self.assertEqual((obs.roi_ocr_calls, obs.full_ocr_calls), (2, 1))
        obs = self.make_observer("hub", fallback="hub")
        self.assertEqual((obs.look().page, obs.look().page), ("hub", "hub"))
        self.assertEqual((obs.roi_ocr_calls, obs.full_ocr_calls), (2, 0))
