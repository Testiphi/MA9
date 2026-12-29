import os
from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import cv2
from engine_kit import VirtualClock
from test_engine_series import Table
from tools.replay_android_ocr import AndroidReplayOcr
from ma9_agent.engine.car_picker import TrialCardReader
from ma9_agent.engine.evidence import Car, Risk
from ma9_agent.engine.gateway import Observer
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.viewport import capture_canvas


class TrialReturn(TestCase):
    def test_transient_score_mismatch_waits_for_original_car(self):
        t = Table(self)
        choose = t.port.choose

        def flicker(league):
            picked = choose(league)
            frame, rows = t.boards["detail"]
            t.boards["flicker"] = frame, [dict(r, text="4,392") if r["text"] == "4,393" else r for r in rows]
            t.page, t.later = "flicker", [(t.clock.monotonic() + 1., "detail")]
            return picked

        with patch.object(t.port, "choose", flicker):
            self.assertEqual(t.run(preview=True).result, "preview")
        self.assertEqual([p for p, _ in t.taps], ["intro", "list"])

    def test_retry_excludes_rejected_car_without_leaving_garage(self):
        t = Table(self)
        card, = TrialCardReader(t.host.root, player_league="小白").read_visible(*t.boards["list"])
        other = replace(card, vehicle_id="second", title="Second", score=card.score - 1,
                        point=(card.point[0], card.point[1] + card.box[3]))
        t.after["list"][other.point] = "second"
        t.after["second"] = t.after["detail"]
        t.after["detail"] = {(40, 30): "list"}
        frame, rows = t.boards["detail"]
        t.boards["second"] = frame, [dict(r, text=f"{other.score:,}") if r["text"] == f"{card.score:,}" else r
                                     for r in rows]
        choose = t.port.choose

        def mismatch(league):
            first = choose(league)
            return replace(first, car=first.car._replace(figures=("different",)))

        with patch.object(t.port, "choose", mismatch), patch.object(TrialCardReader, "read_visible", return_value=(card, other)):
            outcome = t.run()
        self.assertEqual(outcome.result, "round")
        self.assertEqual([p for p, _ in t.taps[:5]], ["intro", "list", "detail", "list", "second"])
        self.assertEqual([pt for p, pt in t.taps if p == "list"], [card.point, other.point])
        self.assertEqual(len(t.phases), 1)

    def test_cutout_detail_handoff_with_android_onnx(self):
        root = Path(__file__).resolve().parents[2]
        qa = root.parents[1] / "v026_dual_qa_20261229/w3_mumu"
        raw = cv2.imread(str(qa / "49_mid_detail.png"))
        ocr = AndroidReplayOcr(Path(os.environ["MA9_OCR_MODELS"]))
        catalog = DEFAULT_REGISTRY.catalog_for(
            ["series.trial"], root=root, read_part=ocr,
            read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        for width, inset in ((1584, 71), (1570, 81)):
            with self.subTest(width=width, inset=inset):
                resized = cv2.resize(raw, (width, raw.shape[0]), interpolation=cv2.INTER_AREA)
                frame, layout = capture_canvas(resized, safe_inset_left=inset)
                self.assertEqual(layout.safe_inset_left, inset)
                observer = Observer(lambda: frame, ocr, catalog, VirtualClock(), lambda: False,
                                    batch_roi=lambda f, rects: read_roi_batch(ocr, f, rects),
                                    roi_provider=DEFAULT_ROI_PROVIDER)
                chosen = Car.of(observer.look().facts)
                self.assertEqual((chosen.score, chosen.fuel, chosen.tank), (4963, 4, 4))
                self.assertEqual(len(chosen.figures), 4)
                for _ in range(2):
                    seen = observer.look(force_ocr=True)
                    self.assertEqual((seen.page, seen.risk.level), ("detail", Risk.CLEAR))
                    self.assertEqual(Car.of(seen.facts), chosen)
                    self.assertTrue(seen.facts["touchdrive"] and seen.facts["playable"])
                    self.assertIsNone(seen.facts["price"])
                    self.assertIn("发车", seen.read.controls)
