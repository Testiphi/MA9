"""Real pass-claim frames, with independent gallery, reveal and purchase checks."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent.engine.chart import Fail, Go, Wait
from ma9_agent.engine.common_pages import reveal
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gallery_semantics import carousel_slots, loot_clock, safe_loot_preview
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.engine.loot_flow import LOOT_STATES, LootRound, at_daily_gallery, at_loot_reveal, seek_gallery
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas
from test_popup_marks import _fixture
from test_v026_track2_risk_overlay import MODELS, ROOT, review, word
from tools.replay_android_ocr import AndroidReplayOcr


class PassClaim(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = AndroidReplayOcr(MODELS)
        cls.catalog = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT, read_part=cls.ocr,
            read_line=lambda f, roi, *, model="": cls.ocr(f, roi, only_rec=True, model=model))
        tablet = _fixture("qa-v025-112-20261229/y700")
        cls.card = cls.read(tablet / "V2_vivo_queue3_loot_cups_season_02_22s.png")
        cls.claim = cls.read(tablet / "32_vivo_loot_claim_selected.png")
        cls.price = cls.read(tablet / "V4_vivo_selected_claim_loot_02_18s.png")
        # The tablet OCR rendered one trade token as a pound sign. Keep both cases.
        cls.flip = cls.catalog.read(replace(cls.price.obs, rows=tuple(
            dict(r, text="T34") if r["text"] == "£34" else r for r in cls.price.obs.rows)))
        cls.enter = cls.read(_fixture("v026_dual_qa_20261229/v2_proactive_y700_16x10/17_gallery.png"))

    @classmethod
    def read(cls, path, left=0):
        raw = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        frame, _ = capture_canvas(raw, safe_inset_left=left)
        return cls.catalog.read(Observation(1, 4., frame, tuple(cls.ocr(frame))))

    def setUp(self):
        self.run_state = Mock(memo=LootRound(None), streak=3, watched=4., inputs=0, last_input_at=0.)
        self.run_state.clock.monotonic.return_value = 5.

    def test_timed_gold_body_then_claim_reveal_receipt_and_enter(self):
        run = self.run_state
        preview = at_daily_gallery(run, self.card)
        self.assertEqual(preview.control, "战利品卡片")
        point = self.card.read.controls[preview.control].point
        self.assertTrue(loot_clock(self.card.obs, point[0]))
        self.assertTrue(any(abs(x-point[0]) < 15 for x, _ in carousel_slots(self.card.obs)))
        self.assertEqual(review(self.card, preview.control, Effect.OPEN), Verdict.SENT)
        preview.on_dispatch({}, True)
        self.assertEqual(self.claim.facts["entry_state"], "claim_ready")
        claim = at_daily_gallery(run, self.claim)
        claim.on_dispatch({}, True)
        self.assertEqual((run.memo.claim_attempts, run.memo.entry_attempts), (1, 0))
        handlers = LOOT_STATES[claim.then].on
        self.assertEqual(self.flip.page, "reveal")
        self.assertNotEqual(self.flip.raw.level, Risk.CLEAR)
        self.assertEqual(self.flip.risk.level, Risk.CLEAR)
        self.assertIsInstance(handlers["reveal"](run, self.flip), Wait)
        fresh = self.catalog.read(replace(self.flip.obs, seq=2, at=5.))
        skip = handlers["reveal"](run, fresh)
        self.assertEqual(skip.control, "跳过")
        self.assertEqual(review(fresh, skip.control, skip.effect), Verdict.SENT)
        skip.on_dispatch({}, True)
        self.assertEqual(handlers["receipt"](run, Mock()).control, "继续")
        self.assertEqual(handlers["daily_gallery"](run, self.enter), Go("approach"))
        for _ in range(2):
            enter = at_daily_gallery(run, self.enter)
            self.assertEqual(enter.control, "战利品入口")
            enter.on_dispatch({}, True)
        self.assertIsInstance(at_daily_gallery(run, self.enter), Fail)

    def test_neighbours_clock_cannot_authorize_expired_claim(self):
        seen = self.read(_fixture("beta_group_feedback_20261229/iqoo15_loot_claimable_1584x720.png"), 71)
        self.assertEqual(seen.facts["entry_state"], "expired")
        self.assertNotIn("战利品入口", seen.read.controls)
        self.assertEqual(at_daily_gallery(self.run_state, seen), Go("gallery_seek"))
        port = self.run_state.memo.port = Mock()
        port._sweep.edges = set()
        self.assertEqual(seek_gallery(self.run_state), Go("approach"))
        self.assertEqual(port._sweep.direction, 1)
        obs = self.card.obs
        point = self.card.read.controls["战利品卡片"].point
        for text in ("", "00小时00分"):
            changed = replace(obs, rows=tuple(dict(r, text=text) if "14小时16分" in r["text"] else r for r in obs.rows))
            self.assertFalse(safe_loot_preview(changed, point))
            self.assertNotIn("战利品卡片", self.catalog.read(changed).read.controls)

    def test_two_trade_cards_amounts_wraps_toast_and_m9(self):
        obs = self.flip.obs
        layout = action_layout(obs.frame)
        h, w = obs.frame.shape[:2]
        for value, pos in (("T34", .12), ("T380", .5), ("T1,250", .87)):
            with self.subTest(value=value):
                rows = []
                for r in obs.rows:
                    x, y, width, height = r["box"]
                    if r["text"].startswith("交易") and pos > .8:
                        rows += [word("交易", x+width//2, y-height//3, width//2),
                                 word("价格:", x+width//2, y+height//2, width//2)]
                    elif r["text"].startswith("交易") and pos > .2:
                        rows += [word("交易", x+width//4, y+height//3, width//2),
                                 word("价格:", x+3*width//4, y+height//2, width//2)]
                    elif r["text"] != "M9":
                        rows.append(dict(r, text=value) if r["text"].endswith("34") else r)
                y = round(pos*h)
                rows += [word("M9", w-32, y), word("任务已完成", w//6, h-30)]
                frame = bind_capture(obs.frame.copy(), layout=layout, overlay=(w-64, y-32, w, y+32))
                seen = self.catalog.read(replace(obs, frame=frame, rows=tuple(rows)))
                self.assertEqual(seen.risk.level, Risk.CLEAR)
                self.assertEqual(sum(r["text"] == value for r in seen.read.explained), 2)
                self.assertEqual(review(seen, "跳过", Effect.CONTINUE), Verdict.SENT)

    def test_prices_and_unpaired_icons_never_explained(self):
        obs = self.flip.obs
        self.assertNotEqual(self.price.risk.level, Risk.CLEAR)
        self.assertNotEqual(review(self.price, "跳过", Effect.CONTINUE), Verdict.SENT)
        for text in ("£34", "¥34", "购买", "立即充值", "蓝币", "£1.99", "£0"):
            rows = tuple(dict(r, text=text) if "T34" in r["text"] else r for r in obs.rows)
            self.assertNotEqual(review(self.catalog.read(replace(obs, rows=rows)), "跳过", Effect.CONTINUE), Verdict.SENT, text)
        frame = bind_capture(obs.frame.copy(), layout=action_layout(obs.frame))
        for r in self.flip.read.explained:
            x, y, w, h = r["box"]
            frame[y:y+h, x:x+w] = 0
        self.assertFalse(reveal(replace(obs, frame=frame)).controls)
        frame = bind_capture(obs.frame.copy(), layout=action_layout(obs.frame))
        x, y, w, h = next(r["box"] for r in self.flip.read.explained if "T34" in r["text"])
        frame[y:y+h, x-w//2:x] = (240, 156, 8)
        self.assertFalse(reveal(replace(obs, frame=frame)).controls)
        self.assertIsInstance(at_loot_reveal(self.run_state, replace(self.flip, risk=self.flip.raw)), Wait)

    def test_nine_real_offers_even_with_a_stale_skip_prompt(self):
        base = _fixture("review/y700-a/dual-0526")
        paths = [_fixture("worktrees/v02-integration/debug/v024/M16Shop.png"),
                 ROOT / "captures/BXR氮气特效广告.png", ROOT / "captures/每日超能礼包广告.png",
                 _fixture("mumu-v02-20261227/sprint1600/gallery/nissan-packs.png"),
                 *(base / name for name in ("pc-ad-daily.png", "pc-canvas-ad.png", "pc-ad-after-check.png",
                                            "pc-league-offer-b-0550.png", "pad-ad-stop-0530.png"))]
        for path in paths:
            with self.subTest(path=path.name):
                seen = self.read(path)
                self.assertIn("购买", seen.obs.text)
                self.assertNotIn("跳过", seen.read.controls)
                h, w = seen.obs.frame.shape[:2]
                rows = seen.obs.rows + (word("点击任意位置跳过", w//2, h-60, 210),)
                self.assertFalse(reveal(replace(seen.obs, rows=rows)).controls)
