import os
import site
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
from engine_kit import VirtualClock
from ma9_agent.engine.evidence import Car, Risk
from ma9_agent.engine.gateway import Effect, Observer
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Choice, Goal, Round, Selection, at_detail
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.mp_event_pool import Event
from ma9_agent.viewport import capture_canvas
from tools.replay_android_ocr import AndroidReplayOcr


class CutoutLaunch(TestCase):
    def test_trial_detail_launch(self):
        root = Path(__file__).resolve().parents[2]
        raw = cv2.imread(str(root.parents[1] / "v026_dual_qa_20261229/w3_mumu/49_mid_detail.png"))
        with patch.object(sys, "path", [*sys.path, site.getusersitepackages()]):
            ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS") or root.parents[2] / "assets/resource/model/ocr"))
        catalog = DEFAULT_REGISTRY.catalog_for(["series.trial"], root=root, read_part=ocr,
                                              read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        for width, left in ((1570, 81), (1584, 71)):
            frame, layout = capture_canvas(cv2.resize(raw, (width, raw.shape[0]), interpolation=cv2.INTER_AREA),
                                           safe_inset_left=left)
            self.assertEqual((frame.shape[:2], layout.safe_inset_left), ((720, width), left))
            observer = Observer(lambda: frame, ocr, catalog, VirtualClock(), lambda: False,
                                batch_roi=lambda f, rects: read_roi_batch(ocr, f, rects), roi_provider=DEFAULT_ROI_PROVIDER)
            car = Car.of(observer.look().facts)
            self.assertEqual((car.score, car.fuel, car.tank), (4963, 4, 4))
            memo = Round(Mock(), Goal(), series=Event.TRIAL.value, selection=Selection(Choice.READY, car=car))
            seen = observer.look(force_ocr=True)
            self.assertEqual((seen.page, seen.risk.level, seen.facts["price"]), ("detail", Risk.CLEAR, None))
            self.assertIn("发车", seen.read.controls)
            action = at_detail(Mock(memo=memo, streak=3), seen)
            self.assertEqual((action.control, action.effect), ("发车", Effect.START_RACE))
