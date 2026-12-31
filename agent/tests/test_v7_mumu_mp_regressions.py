"""Offline MuMu Classic launch regressions. No device or transaction is opened."""
from dataclasses import replace
from functools import partial
import os
from pathlib import Path
import site
import sys
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from engine_kit import VirtualClock
from ma9_agent.detail_fuel_italic import detail_italic_fuel_rows
from ma9_agent.engine.chart import Wait
from ma9_agent.engine.classic_detail_reader import _join_score, verify_classic_detail_identity
from ma9_agent.engine.evidence import Car, Observation, Risk, Tracker
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.menu_evidence import _button_face
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Choice, Goal, Round, Selection, STATES
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.engine.start_button_readiness import start_lit
from ma9_agent.mp_classic_screen import detail_fuel_rows, read_mp_detail_status
from ma9_agent.mp_detail_match import detail_identity, detail_score_field
from ma9_agent.screen_risk import risk_words, vehicle_risk_rows
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame
from test_v026_track3_viewport_nav import word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1]
LIVE = DEBUG / "v026_dual_qa_20261229/v7_v029_117_75b70f10/mumu"
FORD = "FORD TEAM FORDZILLA P1"
CASES = {"mp_012": 4709, "mp_015": 4709, "mp_020": 3921, "mp_036": 3921, "mp_037": 3921,
         "mp_end": 3921, "cup_110": 4461, "top_012": 4709, "top_013": 4709, "top_014": 4709, "top_end": 4709}


class ClassicReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(sys, "path", [*sys.path, site.getusersitepackages()]):
            cls.ocr = ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS") or DEBUG.parent/"assets/resource/model/ocr"))
        cls.catalog = DEFAULT_REGISTRY.catalog_for(root=ROOT, read_part=ocr,
            read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        cls.samples = {}
        for name in CASES:
            frame, _ = capture_canvas(cv2.imread(str(LIVE / (name+".png"))))
            cls.samples[name] = Observation(1, 0., frame, tuple(ocr(frame)))

    def verify(self, obs, score):
        name = {4709: FORD, 3921: "LEGO TECHNIC BUGATTI CHIRON PUR SPORT", 4461: "ASTON MARTIN VALHALLA"}[score]
        card = NS(rating=score, vehicle_title=name, to_dict=dict)
        return verify_classic_detail_identity(
            None, card, obs.frame, list(obs.rows), rank_catalog=[(name, 4515 if score == 4461 else score, None)],
            slot_model=None, league_label="Legend", capture_fn=lambda _: obs.frame,
            ocr_fn=lambda _, f, roi: self.ocr(f, roi), sleep=Mock(), is_stopping=lambda _: False, attempts=[])

    def test_real_l1_and_full_identity(self):
        for name, score in CASES.items():
            with self.subTest(name=name):
                obs = self.samples[name]
                rects = DEFAULT_ROI_PROVIDER.rois_for("detail", obs.frame)
                local = read_roi_batch(self.ocr, obs.frame, rects)
                names, value = detail_identity(local, frame=obs.frame)
                self.assertEqual(value, score)
                if score == 4709:
                    self.assertEqual(" ".join(t for _, _, t in sorted(names)), FORD)
                if name == "cup_110":
                    self.assertEqual(detail_score_field(obs.frame, local), (4461, 4515))
                for sample in (obs, replace(obs, rows=tuple(local))):
                    _, _, _, rank, perf, error = self.verify(sample, score)
                    self.assertIsNone(error)
                    self.assertEqual(rank, score)
                    self.assertIsNone(perf["reason"])
                    seen = self.catalog.read(sample)
                    self.assertEqual((seen.page, seen.facts["fuel"], seen.facts["tank"]), ("detail", 4, 4))
                    self.assertTrue(seen.facts["playable"] and seen.facts["start_lit"])
                    if sample is not obs:
                        self.assertEqual((seen.facts["score"], seen.risk.level), (score, Risk.CLEAR))

    def test_fuel_requires_independent_evidence(self):
        obs = self.samples["top_012"]
        self.assertIn("414", obs.text)
        det = read_mp_detail_status(obs.frame, obs.rows, require_verified_fuel=True)
        self.assertIsNone(det.fuel_cur)
        read = partial(self.ocr, obs.frame)
        self.assertEqual(detail_fuel_rows(obs.frame, obs.rows, read, detail=det)[0]["text"], "4/4")
        self.assertEqual(detail_italic_fuel_rows(obs.frame, obs.rows, det, read)[0]["text"], "4/4")
        for cue in ("0/4", "4/5", "BUY10", "¥6"):
            self.assertFalse(detail_italic_fuel_rows(obs.frame, obs.rows, det, lambda _: [word(cue, 50, 20)]))
        empty = [dict(r, text="0/4") if r["text"] == "414" else r for r in obs.rows]
        self.assertFalse(detail_fuel_rows(obs.frame, empty, read, detail=det))

    def test_incomplete_detail_requires_full_refresh_before_fuel(self):
        obs = self.samples["top_012"]
        observer = Observer(lambda: obs.frame, lambda _: obs.rows, DEFAULT_REGISTRY.catalog_for(root=ROOT),
                            VirtualClock(), lambda: False, batch_roi=partial(read_roi_batch, self.ocr),
                            roi_provider=DEFAULT_ROI_PROVIDER)
        first = observer.look(force_full=True)
        self.assertTrue(first.read.incomplete_fields())
        self.assertEqual(first.page, "detail")
        next_seen = observer.look()
        self.assertEqual((observer.last_roi_mode, next_seen.facts["fuel"]), ("full", None))
        self.assertEqual(observer.full_ocr_calls, 2)
        self.assertFalse(next_seen.facts.get("playable"))

    def test_first_capture_counts_only_if_lit(self):
        one, two = [self.catalog.read(self.samples[name]) for name in ("top_012", "top_013")]
        self.assertEqual(one.key, two.key)
        for delay, lit in ((.149, True), (.151, False), (.151, True)):
            memo = Round(Mock(), Goal(), selection=Selection(Choice.READY, car=Car.of(two.facts)))
            tracker = Tracker()
            run = NS(memo=memo, purse=Mock(), arrived=0., entered=0., permit=None, launched=False,
                     streak=2, _engine=NS(gateway=NS(tracker=tracker)))
            first = replace(one, obs=replace(one.obs, done=.07),
                            read=replace(one.read, facts=dict(one.facts, start_lit=lit)))
            now = replace(two, obs=replace(two.obs, seq=2, at=delay))
            tracker.push(first)
            tracker.push(now)
            check = STATES["launch"].on["detail"]
            result = check(run, now)
            if delay < .15 or not lit:
                self.assertIsInstance(result, Wait)
            else:
                self.assertEqual(result.effect, Effect.START_RACE)
            self.assertIsNone(run.permit)
            run.permit = object()
            self.assertIsInstance(check(run, now), Wait)

    def test_badge_and_buy_boundaries(self):
        obs = self.samples["cup_110"]
        glyph = next(r for r in obs.rows if r["text"] == "¥")
        x, y, w, h = glyph["box"]
        self.assertFalse(risk_words(vehicle_risk_rows(obs.rows, obs.frame)))
        for price in ("6", "1,688", "BUY", "BUY 10", "BUY10", "BUY NOW", "确认购买", "蓝币"):
            rows = (*obs.rows, word(price, x+w, y+h//2))
            self.assertTrue(risk_words(vehicle_risk_rows(rows, obs.frame)))
            self.assertIsNotNone(self.verify(replace(obs, rows=rows), 4461)[-1])
        for text in ("Buygtl Chrn r", "BuygolChr", "UNBUYABLE"):
            self.assertFalse(risk_words([word(text, x, y)]))
        for text in ("BUY", "BUY 10", "BUY10", "BUY NOW"):
            self.assertTrue(risk_words([dict(word(text, x, y), confidence=.2)]))

    def test_conflicting_scores_are_not_replaced(self):
        obs = self.samples["top_012"]
        local = read_roi_batch(self.ocr, obs.frame, DEFAULT_ROI_PROVIDER.rois_for("detail", obs.frame))
        rating = next(r for r in local if detail_identity([r], frame=obs.frame)[1] == 4709)
        mixed = replace(obs, rows=(*local, dict(rating, text="3,921")))
        with patch.object(self, "ocr", return_value=mixed.rows) as reread:
            _, _, _, rank, perf, error = self.verify(mixed, 4709)
        self.assertTrue(reread.called)
        self.assertTrue(all(call.args[1][2] == obs.frame.shape[1] for call in reread.call_args_list))
        self.assertIsNone(rank)
        self.assertTrue(error or perf["reason"])

    def test_pulse_mutations(self):
        obs = self.samples["top_013"]
        control = self.catalog.read(obs).read.controls["发车"]
        x, y = control.point
        h, w = obs.frame.shape[:2]
        left, top, width, height = _button_face(obs.frame, x, y)
        for color in ((120, 120, 120), (250, 250, 250), (20, 165, 132)):
            frame = obs.frame.copy()
            frame[top:top+height, left:left+width] = color
            self.assertFalse(start_lit(replace(obs, frame=frame), control))
        frame = obs.frame.copy()
        cv2.circle(frame, (x+width//5, y), height//8, (240, 128, 20), -1)
        token = replace(obs, frame=frame)
        self.assertFalse(start_lit(token, control))
        self.assertIsNotNone(self.verify(token, 4709)[-1])
        for amt in ("6", "1,280", "¥", "BUY10", "蓝币", "购买"):
            paid = replace(obs, rows=(*obs.rows, word(amt, x+50, y)))
            self.assertFalse(start_lit(paid, control))
            self.assertIsNotNone(self.verify(paid, 4709)[-1])
        for cut in range(1, len(FORD)):
            pos = (.1, .5, .9)[cut % 3]
            bx, by, radius = round(w*.03), round(h*pos), round(.02*h)
            frame = bind_capture(obs.frame.copy(), layout=layout_of_frame(obs.frame),
                                 overlay=(bx-radius, by-radius, bx+radius, by+radius))
            cv2.circle(frame, (bx, by), radius, (172, 90, 210), -1)
            rows = (*obs.rows, word("M9", bx, by), word("已保存", w//2, round(.96*h)),
                    word(FORD[:cut], w//3, h//3), word(FORD[cut:], w//3, h//3+30),
                    word("BuygolChr", w//4, h//2), word("12,345", w//2, h//2))
            self.assertTrue(start_lit(replace(obs, frame=frame, rows=rows), control))
        for token in ("1,237", "4,709", "5,999"):
            for cut in range(1, len(token)):
                parts = [word(token[:cut], x, y), word(token[cut:], x+48, y)]
                self.assertEqual(_join_score(parts)[0]["text"], token)
                self.assertEqual(len(_join_score([parts[0], word(token[cut:], x+180, y)])), 2)

    def test_real_purchase_veto(self):
        base = DEBUG / "review/y700-a/dual-0526"
        paths = [ROOT.parent / "v02-integration/debug/v024/M16Shop.png",
                 ROOT / "captures/BXR氮气特效广告.png", ROOT / "captures/每日超能礼包广告.png",
                 DEBUG / "mumu-v02-20261227/sprint1600/gallery/nissan-packs.png",
                 *(base / name for name in ("pc-ad-daily.png", "pc-canvas-ad.png", "pc-ad-after-check.png",
                                            "pc-league-offer-b-0550.png", "pad-ad-stop-0530.png"))]
        for path in paths:
            with self.subTest(name=path.name):
                frame, _ = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))
                obs = Observation(1, 0., frame, tuple(self.ocr(frame)))
                seen = self.catalog.read(obs)
                self.assertGreaterEqual(seen.risk.level, Risk.OFFER)
                self.assertNotIn("发车", seen.read.controls)
                self.assertEqual(self.verify(obs, 4709)[-1]["status"], "detail_popup_guard")
