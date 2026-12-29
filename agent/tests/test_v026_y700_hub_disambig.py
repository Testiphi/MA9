"""Real Android OCR replay for the series.trial page catalogue."""
import os
import sys
from dataclasses import replace
from pathlib import Path
from unittest import SkipTest, TestCase

import cv2
import numpy as np

from tools.replay_android_ocr import DEFAULT_MODELS, AndroidReplayOcr
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gallery_navigation import can_scroll_gallery
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import capture_canvas

ROOT = Path(__file__).resolve().parents[2]
QA = ROOT.parents[1] / "v026_dual_qa_20261229"
# Direct unittest runs also import sibling fixtures by module name.
if str(ROOT / "agent/tests") not in sys.path:
    sys.path.append(str(ROOT / "agent/tests"))


class TrialHubReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        models = DEFAULT_MODELS
        if ROOT.parent.name == "worktrees" and not models.is_dir():
            models = ROOT.parents[2] / "assets/resource/model/ocr"
        try:
            cls.ocr = AndroidReplayOcr(os.getenv("MA9_OCR_MODELS") or models)
        except ModuleNotFoundError as exc:
            if exc.name != "onnxruntime" or Path(sys.prefix).name.lower() == "myenv":
                raise
            raise SkipTest("optional ONNX Runtime unavailable") from exc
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

    def observe(self, path, *, cutout=False):
        raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if cutout:
            raw = cv2.resize(raw, (1570, 720), interpolation=cv2.INTER_AREA)
        frame, _ = capture_canvas(raw, safe_inset_left=81 if cutout else 0)
        return Observation(1, 0., frame, tuple(self.ocr(frame)))

    def check_exit(self, seen, expected):
        self.assertEqual(seen.page, "menu", seen.note)
        gate = Gateway(None, None, None)
        gate.tracker.push(seen)
        exits = {"返回", "主页"}.intersection(seen.read.controls)
        self.assertTrue(exits)
        for name in exits:
            self.assertEqual(gate.review(name, Effect.BACK).verdict, expected)

    def test_cutout_chrome_is_not_exit_evidence(self):
        for name, page in (("46_mid_series", "series"), ("84_gallery", "daily_gallery"),
                           ("88_loot_hub", "loot_hub"), ("90_loot_choose", "loot_garage")):
            with self.subTest(name=name):
                obs = self.observe(QA / f"w3_mumu/{name}.png", cutout=True)
                top = tuple(r for r in obs.rows if r["box"][1] < 60)
                self.check_exit(self.catalog.read(replace(obs, rows=top)), Verdict.HOLD)
                for r in obs.rows:
                    if "试驾挑战" in r["text"] or "选择参与" in r["text"]:
                        self.check_exit(self.catalog.read(replace(obs, rows=(*top, r))), Verdict.HOLD)
                self.assertEqual(self.catalog.read(obs).page, page)
        settings = ROOT / "captures/设置_语言_中文.png"
        for cutout in (False, True):
            self.check_exit(self.catalog.read(self.observe(settings, cutout=cutout)), Verdict.SENT)

    def test_gallery_copy_keeps_original_offer_and_every_extra_warning(self):
        path = QA.parent / "mumu-v02-20261227/sprint1600/rc2-accept/P0-1/ps-rear-card.png"
        obs = self.observe(path, cutout=True)
        seen = self.catalog.read(obs)
        self.assertEqual((seen.page, seen.raw.level, seen.risk.level), ("daily_gallery", Risk.OFFER, Risk.NOUN))
        self.assertEqual(seen.risk.words, ("蓝币",))
        self.assertTrue(can_scroll_gallery(seen))
        for text in ("确认购买", "支付", "￥68", "50蓝币", "购买门票", "补票", "立即购买"):
            row = dict(text=text, confidence=.99, box=[obs.frame.shape[1]//2, 365, 95, 32])
            bad = self.catalog.read(replace(obs, rows=(*obs.rows, row)))
            self.assertGreaterEqual(bad.risk.level, Risk.OFFER, text)
            self.assertIn("购买", bad.risk.words)
            if text == "确认购买":
                self.assertFalse(can_scroll_gallery(bad))

    def test_feedback_and_repro_samples(self):
        path = QA.parent / "beta_group_feedback_20261229/iqoo15_loot_claimable_1584x720.png"
        seen = self.replay(path, (1584, 720), "daily_gallery")
        self.assertEqual(seen.read.controls["战利品入口"].label, "领取")
        catalog = DEFAULT_REGISTRY.catalog_for(["daily.cups"], root=ROOT)
        folder = QA / "v2_mumu_3455472f/repro_samples"
        files = sorted(folder.glob("*.png"))
        self.assertGreaterEqual(len(files), 8)
        for path in files:
            with self.subTest(path=path):
                seen = catalog.read(self.observe(path))
                expected = {"cup_seek": "daily_gallery", "cup_first_swipe_check": "daily_gallery",
                            "w6_stage_engine": None}.get(path.stem, "condition_event_hub")
                self.assertEqual(seen.page, expected, seen.note)
                self.assertEqual(seen.note, "" if expected else "unknown")
