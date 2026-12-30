"""V8 MuMu replay: alternate OCR paths, gallery exhaustion and ranked entry."""
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from engine_kit import Rig, Screen, spec
from ma9_agent import android_gauntlet as gauntlet, daily_event_screen as screen, duel_home_zone as zone
from ma9_agent.engine import gallery_navigation as gallery, hunt_sweep as sweep
from ma9_agent.engine.daily_event_flow import HuntEventJob
from ma9_agent.engine.daily_event_host import DailyEventHost, run_android_daily_event_task
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.hunt_objectives import _description, _green_counter, _reward
from ma9_agent.engine.hunt_objectives_geometry import locate_panels
from ma9_agent.engine.hunt_session import HuntSession
from ma9_agent.engine.menu_evidence import button_risk
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, read_roi_batch
from ma9_agent.gauntlet_daily_fsm import run_gauntlet_daily_loop
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas, full_frame_roi, to_height_720p
from test_v026_track2_risk_overlay import CATALOG, word
from tools.replay_android_ocr import AndroidReplayOcr

ROOT = Path(__file__).resolve().parents[2]
DEBUG = ROOT.parents[1]
QA = DEBUG / "v026_dual_qa_20261229"
LIVE = QA / "v8_v029_117_63b1c1ef/mumu"


class Closure(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT/"assets/resource/model/ocr")))
        cls.reader = NS(read_part=ocr, read_line=lambda f, r, *, model="": ocr(f, r, only_rec=True, model=model))
        cls.catalog = DEFAULT_REGISTRY.catalog_for(("daily.hunt",), root=ROOT, **vars(cls.reader))
        cls.vehicles = screen.catalog(ROOT)

    def load(self, name):
        return capture_canvas(cv2.imdecode(np.fromfile(LIVE/(name+".png"), np.uint8), 1))[0]

    def read(self, frame, seq=1, page=None):
        rows = read_roi_batch(self.ocr, frame, DEFAULT_ROI_PROVIDER.rois_for(page, frame)) if page else self.ocr(frame)
        return self.catalog.read(Observation(seq, float(seq), frame, tuple(rows)))

    def test_hunt_settles_on_first_atlas_full_pair(self):
        host = NS(**vars(self.reader), gateway=Mock(), clock=Mock())
        port = NS(host=host, _vehicles=self.vehicles)
        for name in ("hunt2_018", "hunt2_019", "hunt2_end", "hunt5_022", "hunt5_end"):
            with self.subTest(name=name):
                frame = self.load(name)
                atlas = self.read(frame, 1, "daily_hunt_hub")
                full = self.read(frame, 2)
                host.gateway.look.side_effect = (atlas, full)
                scan = sweep._Sweep(port, atlas.facts["car_title"])
                last, view = scan.settled()
                self.assertIs(last, full)
                first = view.cards[0]
                self.assertEqual((first.reward, first.done, first.total), ("blueprint", 1, 8))
                self.assertEqual([c.target_ms for c in view.cards if c.kind == "timed"], [35000, 36000, 37000])
                changed = replace(first, done=2)
                self.assertFalse(sweep._stable(view, replace(view, cards=(changed, *view.cards[1:]))))

    def test_badge_geometry_and_thresholds(self):
        frame = self.load("hunt5_end")
        cards = locate_panels(frame, action_layout(frame))[0]
        card, last = cards[0], cards[-1]
        text = "打破比赛用时纪录:37秒"
        for cut in range(1, len(text)):
            lines = [word(text[:cut], last.cx, last.top+round(.81*last.height)),
                     word(text[cut:], last.cx, last.top+round(.91*last.height))]
            self.assertEqual(_description(frame, lines, last, self.vehicles, None).target_ms, 37000)
        x, y = card.cx, card.top + round(.69*card.height)
        count = word("1/8", x+8, y, 44)
        for text, confidence, expected in (("困纸", .63, "blueprint"), ("图紙", .7098, "blueprint"),
                                           ("图纸", .61, "unknown"), ("车钥匙", .65, "unknown")):
            title = word(text, x, card.top+round(.12*card.height))
            self.assertEqual(_reward(frame, [dict(title, confidence=confidence)], card, None), expected)
        for extra, score, expected in (("0", .18, (1, 8)), ("0", .8, None), ("2/8", .1, None),
                                       ("6元", .15, None), ("蓝币", .16, None)):
            noise = dict(word(extra, x-round(.075*card.width), y, 12), confidence=score)
            self.assertEqual(_green_counter(frame, [noise, count], card, self.reader.read_line), expected)

    def test_artwork_and_split_currency(self):
        directory = screen.image_folder(ROOT)/"daily_events"
        for name in ("rank_030", "rank_031", "rank_end"):
            frame = self.load(name)
            seen = self.read(frame)
            obs = seen.obs
            unit = next(w for w in obs.evidence.words if w.text == "元")
            choices = screen.gallery_choices(frame, directory, "hunt", [], allow_slots=True, rows=list(obs.rows))
            choice = min(choices, key=lambda c: abs(c[0]-unit.x))
            port = NS(host=Mock(), _inspected_tiles=[])
            scan = gallery.GallerySweep()
            self.assertTrue(scan.preview(port, seen, choice))
            point = port.host.tap.call_args.args
            self.assertTrue(button_risk(obs, point))
            for currency in ("6元", "30元", "¥30", "1,250元", "蓝币", "购买", "元", "30"):
                bad = replace(obs, rows=(*obs.rows, word(currency, *point)))
                self.assertTrue(button_risk(bad, point, artwork=True), currency)
            for amount in ("6", "30", "1,250"):
                split = replace(obs, rows=(*obs.rows, word(amount, unit.x-42, unit.y)))
                self.assertTrue(button_risk(split, unit.point, artwork=True))

    def test_ranked_gallery_to_both_ends_and_skipped(self):
        host = NS(**vars(self.reader), gateway=Mock(), observer=Mock(), clock=Mock(), journal=Mock())
        scan = gallery.GallerySweep(direction=1)
        port = NS(mode_key="daily.hunt", hunt_session=HuntSession(True), hunt_car=None, host=host,
                  _sweep=scan, _vehicles=self.vehicles, last_error_facts={})
        frames = []
        for i, name in enumerate([*(f"rank2_{n:03}" for n in range(1, 20)), "rank2_end"], 1):
            seen = self.read(self.load(name), i)
            self.assertEqual(seen.page, "daily_gallery")
            self.assertIsNone(DailyEventHost._match_gallery_entry(port, seen.obs))
            frames.append(seen)
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in self.catalog.pages.values()]
        rig = Rig(specs, lambda: Screen("daily_gallery", dict(nav_node="daily.gallery")))
        self.addCleanup(rig.close)
        directions = []

        def seek():
            # Supply motion for intermediate drags and stationary observations at both edges.
            seen = frames[len(directions)]
            directions.append(scan.direction)
            image = seen.obs.frame
            if len(directions) not in (4, 16):
                image = np.roll(image, -scan.direction*round(.45*image.shape[1]), axis=1)
            with patch.object(gallery, "swipe_canvas", return_value=True), patch.object(
                    gallery, "settled_frame", return_value=image):
                return scan.scroll(host, seen, 520)

        port.seek_gallery = seek
        out = HuntEventJob(rig.gateway, rig.clock, port, name="daily.hunt", preview=True, journal=rig.journal).run()
        self.assertEqual(directions, [1]*4 + [-1]*12)
        self.assertTrue(scan.complete)
        self.assertEqual((out.kind, out.result, out.facts["reason"]), ("finished", "closed", "daily_event_unavailable"))
        self.assertFalse(rig.ledger.entries)
        summary = NS(terminal=out.result, facts=out.facts, report=NS(status=out.kind), race_in_flight=False,
                     starts_sent=0, booked_rounds=0, booked_coins=0, settled_facts=(), loot_meta={},
                     session="offline", status_code=0)
        result = run_android_daily_event_task(Mock(), "daily_events", dict(event="hunt_rank"), 0., "stop",
                                              Mock(return_value=summary), lambda *args: args)
        self.assertEqual(result[2], "skipped")

    def test_zone_split_and_diagonal_glint(self):
        frame = self.load("shop_013")
        rows = list(self.ocr(frame))
        old = next(r for r in rows if r["text"].startswith("赛区"))
        rows.remove(old)
        x, y, w, h = old["box"]
        title = dict(old, text="赛区", box=[x, y, round(w*.64), h])
        height, width = frame.shape[:2]
        for code, expected in (("V", "五区"), ("Ⅳ", "四区"), ("4", "四区"), ("5", "五区"), ("VI", None)):
            suffix = dict(old, text=code, box=[x+round(.7*w), y, round(.3*w), h])
            for pos in (.09, .5, .91):
                cy = round(height*pos)
                image = bind_capture(frame.copy(), layout=action_layout(frame), overlay=(0, cy-26, 52, cy+26))
                band = action_layout(image)
                left, top = band.point_to_canvas((700, 630), "center", v_anchor="bottom")
                cv2.line(image, (left, top), (left+50, top+52), (255, 215, 180), 14)
                labels = [*rows, suffix, title, word("M9", 26, cy), word("已恢复1个燃料槽", width//2, height-28)]
                result = zone.observe_home_zone(image, ocr=labels)
                self.assertEqual(result["selected_zone"], expected, result)
            self.assertFalse(zone.observe_home_zone(frame, ocr=[*rows, title, word(code, x+3*w, y)])["zone_verified"])

    def test_shop_transition_through_ranked_loop(self):
        frames = [self.load(f"shop_{i:03}") for i in (12, 13, 14)]
        ctx = NS()
        policy = gauntlet.GauntletDailyPolicy(mode="sandbag_daily", confirmed_only=True, ranked_attack_only=True,
                                               inspect_only=True, allow_start_race=False, daily_coin_refresh_limit=0,
                                               max_coin_refresh_cost=0, claim_daily_chests=False)
        with TemporaryDirectory() as folder, patch.object(gauntlet, "frame_of", side_effect=frames) as grab, \
                patch.object(gauntlet, "ranked_ocr", side_effect=lambda ctx, f, r: self.ocr(f, r)):
            capture, read = gauntlet._ranked_entry_io(ctx, {})
            outcome = run_gauntlet_daily_loop(ctx, policy, budget_root=Path(folder), capture_fn=capture, ocr_fn=read,
                                              evidence_dir=None, sleep=lambda _: None, strategy_data={})
        self.assertEqual((outcome.status, outcome.last_screen, grab.call_count), ("stop_unranked", "home_duel_card", 3))

    def test_unknown_retries_are_bounded_and_clear_only(self):
        frame = self.load("shop_012")
        ctx = NS()
        for text, attempts in (("", 3), ("购买", 1), ("6元", 1), ("蓝币", 1)):
            rows = [word(text, frame.shape[1]//2, frame.shape[0]//2)] if text else []
            with patch.object(gauntlet, "frame_of", return_value=frame) as grab, \
                    patch.object(gauntlet, "ranked_ocr", return_value=rows), \
                    patch.object(gauntlet.DailyGuard, "wait") as wait:
                capture, read = gauntlet._ranked_entry_io(ctx, {})
                current = capture(ctx)
                self.assertEqual(read(ctx, current, full_frame_roi(current)), rows)
                self.assertEqual((grab.call_count, wait.call_count), (attempts, attempts-1))
                capture(ctx)
                self.assertEqual(grab.call_count, attempts+1)

    def test_purchase_panel_veto(self):
        base = DEBUG/"review/y700-a/dual-0526"
        paths = [ROOT/"captures/BXR氮气特效广告.png", ROOT/"captures/每日超能礼包广告.png",
                 DEBUG/"mumu-v02-20261227/sprint1600/gallery/nissan-packs.png",
                 QA/"v5_v029_117_1c97276a/mumu/store_001.png",
                 *(base/name for name in ("pc-ad-daily.png", "pc-canvas-ad.png", "pc-ad-after-check.png",
                                          "pc-league-offer-b-0550.png", "pad-ad-stop-0530.png"))]
        for path in paths:
            with self.subTest(path=path.name):
                frame, _ = to_height_720p(cv2.imdecode(np.fromfile(path, np.uint8), 1))
                obs = Observation(1, 0., frame, tuple(self.ocr(frame)))
                seen = CATALOG.read(obs)
                self.assertGreaterEqual(seen.risk.level, Risk.OFFER)
                self.assertLessEqual(set(seen.read.controls), {"X", "返回", "主页"})
