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
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.menu_evidence import button_risk
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import capture_canvas

ROOT = Path(__file__).resolve().parents[2]
QA = ROOT.parents[1] / "v026_dual_qa_20261229"
# Direct unittest runs also import sibling fixtures by module name.
if str(ROOT / "agent/tests") not in sys.path:
    sys.path.append(str(ROOT / "agent/tests"))

from engine_kit import VirtualClock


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

    def test_ranked_hub_dispatch_after_full_and_batch_reads(self):
        token = cv2.imdecode(np.fromfile(ROOT / "assets/resource/image/daily_events/award_token.png", np.uint8), 1)
        samples = QA / "v2_y700_4947106e/repro_samples"
        paths = [samples / f"{name}.png" for name in ("07_trial", "13_check", "18_retry_check", "19_retry")]
        for path in [*paths, QA / "w3_mumu/26_upper_hub.png", ROOT / "captures/多人游戏_主页选中_无奖励.png"]:
            with self.subTest(path=path):
                raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
                observer = Observer(lambda: capture_canvas(raw)[0], self.ocr, self.catalog, VirtualClock(),
                                    lambda: False, roi_provider=DEFAULT_ROI_PROVIDER,
                                    batch_roi=lambda frame, rects: read_roi_batch(self.ocr, frame, rects))
                taps = []
                gate = Gateway(observer, lambda *pt: taps.append(pt) or True, None)
                first = gate.look()
                self.assertEqual(first.page, "hub")
                if path.stem == "07_trial":
                    for title in ("新年挑战赛", "试驾挑战特殊多人赛", "特殊多人赛"):
                        rows = [dict(r, text=title) if r["text"] == "试驾挑战" else r for r in first.obs.rows]
                        self.assertIn(title, [r["text"] for r in rows])
                        renamed = Observer(lambda: first.obs.frame, lambda _: rows, self.catalog,
                                           VirtualClock(), lambda: False)
                        self.assertEqual(Gateway(renamed, None, None).look().page, "hub", title)
                self.assertEqual(gate.review("试驾挑战", Effect.OPEN).verdict, Verdict.SENT)
                seen = gate.look()
                self.assertEqual((observer.full_ocr_calls, observer.roi_ocr_calls), (1, 1))
                self.assertEqual((seen.page, seen.risk.level), ("hub", Risk.CLEAR))
                self.assertEqual(gate.review("经典系列赛", Effect.OPEN).verdict, Verdict.SENT)
                trial = seen.read.controls["试驾挑战"]
                self.assertEqual(gate.press(trial.label, Effect.OPEN).verdict, Verdict.SENT)
                self.assertEqual(taps, [trial.point])
                for value in ("+", "1", "99999", "¥6", "50蓝币", "购买", "确认购买", "1门票"):
                    price = dict(text=value, box=trial.box, confidence=.4)
                    gate.tracker.push(replace(seen, obs=replace(seen.obs, rows=(*seen.obs.rows, price))))
                    self.assertEqual(gate.review(trial.label, Effect.OPEN).verdict, Verdict.HOLD, value)
                frame = seen.obs.frame.copy()
                x, y = trial.point
                frame[y-16:y+16, x-23:x+23] = cv2.resize(token, (46, 32))
                gate.tracker.push(replace(seen, obs=replace(seen.obs, frame=frame)))
                self.assertEqual(gate.review(trial.label, Effect.OPEN).verdict, Verdict.HOLD)

    def test_real_store_prices_remain_blocked(self):
        for name in ("w3_y700/93_store.png", "w3_mumu/12_free_inspect.png"):
            obs = self.observe(QA / name)
            prices = [w for w in obs.evidence.words if w.y > obs.frame.shape[0] * .75
                      and w.text.endswith(("65", "650", "50,000"))]
            self.assertGreaterEqual(len(prices), 2)
            for word in prices:
                self.assertTrue(button_risk(obs, word.point), word.text)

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
                if name == "84_gallery":
                    observer = Observer(lambda: obs.frame, lambda _: top, self.catalog, VirtualClock(), lambda: False)
                    self.check_exit(Gateway(observer, None, None).look(), Verdict.HOLD)
                for r in obs.rows:
                    if "试驾挑战" in r["text"] or "选择参与" in r["text"]:
                        self.check_exit(self.catalog.read(replace(obs, rows=(*top, r))), Verdict.HOLD)
                self.assertEqual(self.catalog.read(obs).page, page)
        settings = ROOT / "captures/设置_语言_中文.png"
        for cutout in (False, True):
            self.check_exit(self.catalog.read(self.observe(settings, cutout=cutout)), Verdict.SENT)

    def test_oneplus_claim_carousel_without_green_entry(self):
        path = QA.parent / "beta_group_feedback_20261229/Thumb_14cc7c90d1cb07691f29b3272033770e_0.jpg"
        raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        scaled = cv2.resize(raw, (1570, 720), interpolation=cv2.INTER_AREA)
        catalog = DEFAULT_REGISTRY.catalog_for(["daily.loot"], root=ROOT)
        for frame in (raw, capture_canvas(raw, safe_inset_left=81)[0], capture_canvas(scaled, safe_inset_left=81)[0]):
            with self.subTest(shape=frame.shape):
                observer = Observer(lambda: frame, self.ocr, catalog, VirtualClock(), lambda: False)
                gate = Gateway(observer, self.fail, None)
                seen = gate.look()
                self.assertEqual((seen.page, seen.raw.level), ("daily_gallery", Risk.CLEAR), seen.note)
                self.assertEqual(gate.review("返回", Effect.BACK).verdict, Verdict.HOLD)
                rows = tuple(r for r in seen.obs.rows if r["text"] != "每日车辆战利品")
                degraded = observer.catalog.read(replace(seen.obs, rows=rows))
                self.assertEqual(degraded.page, "daily_gallery")
                self.assertFalse(degraded.read.controls)
                self.assertFalse(can_scroll_gallery(degraded))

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
        from unittest.mock import Mock
        from ma9_agent.engine.loot_flow import Go, LootRound, at_daily_gallery

        path = QA.parent / "beta_group_feedback_20261229/iqoo15_loot_claimable_1584x720.png"
        seen = self.replay(path, (1584, 720), "daily_gallery")
        # The visible countdown belongs to a neighbouring card, not the yellow claim pack.
        self.assertEqual(seen.facts["entry_state"], "expired")
        self.assertNotIn("战利品入口", seen.read.controls)
        self.assertNotIn("战利品卡片", seen.read.controls)
        self.assertTrue(can_scroll_gallery(seen))
        self.assertEqual(at_daily_gallery(Mock(memo=LootRound(None)), seen), Go("gallery_seek"))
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
