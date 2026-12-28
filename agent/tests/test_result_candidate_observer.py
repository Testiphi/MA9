"""HUD-gap ROI readings are candidates only; normal page safety remains unrestricted."""
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.engine.result_candidates import result_regions
from ma9_agent.viewport import bind_capture, layout_of_frame


def row(text):
    return dict(text=text, box=(90, 99, 168, 26), confidence=.99)


def reward(obs):
    if "比赛奖励" in obs.text:
        return PageRead(
            facts={"coins_earned": 4200 if "4200" in obs.text else None},
            controls={"继续": Control("继续", (1300, 650))} if "继续" in obs.text else {},
        )


class ResultCandidateObserverTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.full((720, 1600, 3), 180, dtype=np.uint8)
        self.full = Mock(return_value=[row(text) for text in ("比赛奖励", "4200", "继续")])
        self.batch = Mock(return_value=list(self.full.return_value))
        self.catalog = PageCatalog((PageSpec("rewards", reward),), visual=lambda _: False)
        self.observer = Observer(lambda: self.frame, self.full, self.catalog, time, lambda: False,
                                 batch_roi=self.batch, roi_provider=DEFAULT_ROI_PROVIDER)

    def test_safe_candidate_is_incomplete_and_cannot_provide_a_gateway_control(self):
        self.observer.hint_page("rewards")
        result = self.observer.identify_after_hud_gap(self.frame)
        self.assertEqual(result.page, "rewards")
        self.assertEqual(result.facts["coins_earned"], 4200)
        self.assertFalse(result.complete)
        self.assertTrue(result.read.provisional)
        self.assertEqual(result.read.controls, {})
        self.assertLess(self.observer.last_pixel_ratio, .255)
        self.full.assert_not_called()

        # An ordinary look starts fresh and can see the original full proof.
        checked = self.observer.look()
        self.assertTrue(checked.complete)
        self.assertIn("继续", checked.read.controls)
        self.full.assert_called_once()

    def test_unknown_missing_evidence_or_risk_falls_back_to_original_identification(self):
        for words in ((), ("比赛奖励", "4200"), ("比赛奖励", "继续"), ("比赛奖励", "4200", "继续", "购买")):
            with self.subTest(words=words):
                self.full.reset_mock()
                self.batch.reset_mock(return_value=True)
                self.batch.return_value = [row(text) for text in words]
                result = self.observer.identify_after_hud_gap(self.frame)
                self.assertEqual(result.page, "rewards")
                self.assertTrue(result.complete)
                self.assertIn("继续", result.read.controls)
                self.full.assert_called_once()
                self.batch.assert_called_once()

    def test_failed_candidate_reader_uses_original_recognition(self):
        self.batch.side_effect = ValueError("crop unreadable")
        self.assertTrue(self.observer.identify_after_hud_gap(self.frame).complete)
        self.full.assert_called_once()

    def test_modal_occlusion_and_live_hud_skip_candidate_ocr_entirely(self):
        for guard, outcome in (
            ("is_modal_top_bar_dimmed", True),
            ("modal_close_evidence", SimpleNamespace(candidate=True)),
            ("is_race_hud_alive", SimpleNamespace(alive=True)),
        ):
            with self.subTest(guard=guard):
                self.full.reset_mock()
                with patch("ma9_agent.engine.result_candidates." + guard, return_value=outcome):
                    self.assertTrue(self.observer.identify_after_hud_gap(self.frame).complete)
                self.full.assert_called_once()
                self.batch.assert_not_called()
        covered = bind_capture(self.frame.copy(), layout=layout_of_frame(self.frame), overlay=(100, 80, 600, 300))
        self.assertEqual(result_regions(covered, DEFAULT_ROI_PROVIDER), ())

    def test_plain_identify_still_uses_full_frame_ocr_without_candidate_hint(self):
        self.observer.hint_page("rewards")
        self.assertIn("继续", self.observer.identify(self.frame).read.controls)
        self.full.assert_called_once()
        self.batch.assert_not_called()
