"""Real Android OCR replay for the series.trial page catalogue."""
import os
from pathlib import Path
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import capture_canvas
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
QA = ROOT.parents[1] / "v026_dual_qa_20261229"


class TrialHubReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = AndroidReplayOcr(Path(os.environ["MA9_OCR_MODELS"]))
        cls.catalog = DEFAULT_REGISTRY.catalog_for(["series.trial"], root=ROOT)

    def replay(self, path, size, page):
        raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        frame, _ = capture_canvas(raw)
        self.assertEqual(frame.shape[1::-1], size)
        seen = self.catalog.read(Observation(1, 0., frame, tuple(self.ocr(frame))))
        self.assertEqual(seen.page, page, seen.note)
        self.assertEqual(seen.note, "")
        return seen

    def check_hub(self, path, size):
        seen = self.replay(path, size, "hub")
        self.assertIsNone(self.catalog.pages["garage"].read(seen.obs))
        trial = seen.read.controls["试驾挑战"]
        self.assertEqual(trial.label, "试驾挑战")
        self.assertIn(trial.point, [w.point for w in seen.obs.evidence.words if w.text == trial.label])

    def test_y700_season_shimmer(self):
        self.check_hub(QA / "w6_y700/hrun.png", (1280, 802))

    def test_regular_hubs(self):
        for path, size in (
            (QA / "w6_y700/after.png", (1280, 802)),
            (ROOT / "captures/多人游戏_主页选中_无奖励.png", (1280, 720)),
            (QA / "w3_mumu/26_upper_hub.png", (1600, 720)),
        ):
            with self.subTest(path=path):
                self.check_hub(path, size)

    def test_other_home_tabs(self):
        for name, tab in (("赛季赛事", "home.season"), ("每日赛事", "home.daily")):
            with self.subTest(tab=tab):
                seen = self.replay(ROOT / f"captures/{name}_主页选中_无奖励.png", (1280, 720), "home")
                self.assertEqual(seen.facts["active_tab"], tab)

    def test_trial_garage(self):
        seen = self.replay(QA / "w3_mumu/47_mid_garage.png", (1600, 720), "garage")
        self.assertTrue(seen.facts["trial_garage"])
