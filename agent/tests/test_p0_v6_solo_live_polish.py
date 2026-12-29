"""Real Android OCR and action checks for the v6 MuMu / Y700 solo captures."""
from dataclasses import replace
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.engine import gallery_navigation as gallery
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Verdict
from ma9_agent.engine.loot_flow import LootRound
from ma9_agent.engine.loot_wallet import reconcile_loot_coins
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import provider_for_modes, read_roi_batch
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas
from test_v026_track2_risk_overlay import review, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
V6 = ROOT.parents[1] / "v026_dual_qa_20261229/v6_v029_117_fef18203"


class SoloReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT / "assets/resource/model/ocr")))
        modes = ("daily.loot", "daily.hunt", "daily.cups")
        cls.provider = provider_for_modes(modes)
        cls.catalog = DEFAULT_REGISTRY.catalog_for(
            modes, root=ROOT, read_part=ocr,
            read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model))

        def load(name):
            path = V6 / "mumu/repro_samples" / (name + ".png")
            frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))
            return Observation(1, 0., frame, tuple(ocr(frame)))

        cls.ocr = ocr
        cls.hunt = load("real_failed/huntCost")
        cls.cup = load("cup_unexpected_ticket_cost/frame")
        cls.reward = load("reward_unknown/frame")
        cls.edge = load("loot_repeated_edge/edge")
        cls.seek = load("loot_repeated_edge/lootSeek")

    def test_detail_pulse_and_unknown_price(self):
        directory = screen.image_folder(ROOT) / "daily_events"
        for obs, price in ((self.hunt, 2), (self.cup, 1)):
            frame = obs.frame
            self.assertEqual(screen.ticket_cost(frame, directory, True), price)
            self.assertEqual(self.catalog.read(obs).facts["price"], price)
            rows = read_roi_batch(self.ocr, frame, self.provider.rois_for("detail", frame))
            seen = self.catalog.read(replace(obs, rows=tuple(rows)))
            self.assertEqual((seen.page, seen.facts["price"], seen.facts["blocked"]), ("detail", price, None))
            self.assertTrue(seen.facts["pulse"])
            start = next(w for w in seen.obs.evidence.words if w.text == "开始")
            x, y = start.point
            for label in ("蓝币", "¥6", "99", "购买"):
                bad = self.catalog.read(replace(obs, rows=(*rows, word(label, x, y))))
                self.assertNotIn("票券发车", bad.read.controls)
            damaged = frame.copy()
            size = round(start.height)
            damaged[y-size//2:y+size//2, x+size:x+3*size] = (255, 145, 0)
            self.assertIsNone(screen.ticket_cost(damaged, directory, True))

    def check_continue(self, obs):
        seen = self.catalog.read(obs)
        self.assertEqual((seen.page, seen.risk.level), ("receipt", Risk.CLEAR))
        self.assertEqual(review(seen, "继续", Effect.CONTINUE), Verdict.SENT)
        x, y = seen.read.controls["继续"].point
        h, w = obs.frame.shape[:2]
        self.assertGreater(x, .75*w)
        self.assertGreater(y, .8*h)
        return x, y

    def test_white_button_and_vetoes(self):
        obs = self.reward
        self.assertNotIn("继续", obs.text)
        x, y = self.check_continue(obs)
        for text in ("¥6", "购买", "充值", "广告", "1,250", "蓝币"):
            bad = self.catalog.read(replace(obs, rows=(*obs.rows, word(text, x, y))))
            self.assertNotEqual(review(bad, "继续", Effect.CONTINUE), Verdict.SENT)
        for color in ((255, 120, 0), (255, 255, 255)):
            image = obs.frame.copy()
            image[y-20:y+20, x-36:x+36] = color
            bad = self.catalog.read(replace(obs, frame=image))
            self.assertNotEqual(review(bad, "继续", Effect.CONTINUE), Verdict.SENT)

    def test_parallel_cards_wrapping_overlay_and_toast(self):
        obs = self.reward
        h, w = obs.frame.shape[:2]
        self.assertGreaterEqual(obs.text.count("图纸"), 2)
        for pos, cut, amount in ((.1, 2, "34"), (.5, 4, "380"), (.9, 6, "1,250")):
            rows = []
            for row in obs.rows:
                text = row["text"]
                if "获得了这些奖励" in text:
                    x, y, width, height = row["box"]
                    rows.extend((dict(row, text=text[:cut]),
                                 dict(row, text=text[cut:], box=[x, y+height, width, height])))
                else:
                    rows.append(dict(row, text="x"+amount) if text.lower() == "x2" else row)
            y = round(h*pos)
            frame = bind_capture(obs.frame.copy(), layout=action_layout(obs.frame), overlay=(0, y-30, 60, y+30))
            rows.extend((word("M9", 30, y), word("已恢复1个燃料槽", w//2, h-38)))
            self.check_continue(replace(obs, frame=frame, rows=tuple(rows)))

    def test_glow_reverses_only_at_the_edge(self):
        seen = self.catalog.read(self.edge)
        self.assertEqual((seen.page, self.catalog.read(self.seek).page), ("daily_gallery",)*2)
        first, last = map(gallery._gallery_strip, (self.edge.frame, self.seek.frame))
        self.assertGreater(cv2.absdiff(first, last).mean(), 2.2)
        self.assertEqual(gallery.horizontal_shift(first, last, first.shape[1]//2), 0)
        for offset in (0, 1, last.shape[1]//2):
            frame = np.roll(self.seek.frame, -offset, axis=1)
            sweep = gallery.GallerySweep(direction=1)
            with patch.object(gallery, "swipe_canvas", return_value=True), patch.object(
                    gallery, "settled_frame", return_value=frame):
                self.assertTrue(sweep.scroll(Mock(), seen, 450))
            self.assertEqual((sweep.edges, sweep.direction), (1, -1) if offset <= 1 else (0, 1))

    def test_wallet_replay_and_uncertain_awards(self):
        events = (V6 / "y700/journal.jsonl").read_text(encoding="utf-8-sig").splitlines()
        event = next(e for e in map(json.loads, events) if e.get("event") == "loot_booked")
        memo, before = LootRound(None), (100, 50_000)
        after = before[0]+event["blue_delta"], before[1]+event["coin_delta"]
        self.assertEqual((event["passive_coins"], event["race_coins"], event["coin_delta"]), (0, 2071, 4200))
        for coins in (None, 0, event["race_coins"], 2100):
            self.assertEqual(reconcile_loot_coins(memo, before, after, coins), 4200)
        for balance in ((None, 54_200), (99, 54_200), (100, 80_000), (100, 51_000)):
            self.assertEqual(reconcile_loot_coins(memo, before, balance, 2071), 2071)
        for sent in (False, True):
            memo.record_award(dict(passive_blue=0, passive_coins=2000), sent)
            self.assertEqual(reconcile_loot_coins(memo, before, after, 2071), 2071)
