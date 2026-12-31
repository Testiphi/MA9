"""iQOO and v9 captures. Exercise page readers, motion and guard decisions together."""
from dataclasses import replace
from functools import lru_cache
import os
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import android_gauntlet as ga, daily_event_screen as screen, duel_home_zone as zones
from ma9_agent import season_entry
from ma9_agent.engine import cups_rotation as cups, gallery_navigation as gallery, gallery_semantics as semantics
from ma9_agent.engine import hunt_objectives as hunt, hunt_objectives_geometry as geometry, hunt_sweep
from ma9_agent.engine import loot_flow, loot_host, menu_evidence as menu
from ma9_agent.engine.chart import Go
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import action_layout, bind_capture, capture_canvas, full_frame_roi
from test_v026_track2_risk_overlay import word
from tools.replay_android_ocr import AndroidReplayOcr
import test_v8_mumu_closure_regressions as v8

ROOT = Path(__file__).resolve().parents[2]
BETA = ROOT.parents[1]/"beta_group_feedback_20261229"
QA = ROOT.parents[1]/"v026_dual_qa_20261229/v9_v029_117_b73c9ed1"


class Invariants(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ocr = ocr = AndroidReplayOcr(Path(os.getenv("MA9_OCR_MODELS", ROOT/"assets/resource/model/ocr")))
        cls.cat = DEFAULT_REGISTRY.catalog_for(("daily.cups", "daily.loot"), root=ROOT, read_part=ocr,
            read_line=lambda f, r, **kw: ocr(f, r, only_rec=True, **kw))
        cls.vehicles = screen.catalog(ROOT)
        cls.directory = screen.image_folder(ROOT)/"daily_events"

    @classmethod
    @lru_cache(maxsize=48)
    def sample(cls, name):
        path = BETA/name if name.startswith("iqoo") else QA/("y700" if name == "arena" else "mumu")/(name+".png")
        image = cv2.imdecode(np.fromfile(path, np.uint8), 1)
        frame = capture_canvas(image, safe_inset_left=71 if path.parent == BETA else 0)[0]
        return Observation(1, 0., frame, tuple(cls.ocr(frame)))

    def test_stale_heading_cannot_pin_the_sweep(self):
        # The field photo has the diagnostic log over the game. Recreate the missing
        # footer on the unobstructed capture of the same device instead of tapping that log.
        log = self.sample("iqoo15_loot_gallery.jpg")
        self.assertIn("loot_selection_unconfirmed", log.text.lower())
        self.assertNotEqual(self.cat.read(log).page, "daily_gallery")
        base = self.sample("iqoo15_loot_claimable_1584x720.png")
        self.assertEqual(self.cat.read(base).facts["entry_state"], "expired")
        frame = bind_capture(base.frame.copy(), layout=action_layout(base.frame))
        h, w = frame.shape[:2]
        frame[round(.84*h):] = 0
        rows = tuple(r for r in base.rows if "领取" not in r["text"] and r["box"][1] < .84*h)
        host = Mock()
        port = NS(host=host, _sweep=gallery.GallerySweep(direction=1), last_error_facts={})
        port.seek_gallery = lambda: loot_host.LootHost.seek_gallery(port)
        run = NS(memo=loot_flow.LootRound(port, gallery_sweeps=7), purse=Mock(), streak=3)
        for timed in (False, True):
            extra = (word("12小时30分", w//7, h//5),) if timed else ()
            seen = self.cat.read(replace(base, frame=frame, rows=rows+extra))
            self.assertEqual(seen.facts["loot_selected"], timed)
            self.assertNotIn("战利品入口", seen.read.controls)
            self.assertFalse(loot_host._loot_visible(seen))
            self.assertEqual(loot_flow.at_daily_gallery(run, seen), Go("gallery_seek"))
            host.gateway.look.return_value = seen
            with patch.object(gallery, "swipe_canvas", return_value=True) as swipe, \
                    patch.object(gallery, "settled_frame", return_value=frame):
                result = loot_flow.seek_gallery(run)
                start, end = swipe.call_args.args[1:3]
                self.assertEqual(start[0] > end[0], not timed)
                if not timed:
                    self.assertEqual(result, Go("approach"))
                    self.assertEqual(port._sweep.edges, 1)
        self.assertTrue(port._sweep.complete)

    def test_cup_panels_and_price_conflicts(self):
        obs = self.sample("iqoo15_d_cup_155blue.jpg")
        panels = obs.once(cups.cup_panels)
        self.assertEqual([p.cx for p in panels], [277, 568, 859])
        seen = self.cat.read(obs)
        self.assertEqual((seen.page, seen.facts["grade"], seen.risk.level), ("daily_cups_hub", "D", Risk.CLEAR))
        self.assertIn("选车", seen.read.controls)
        self.assertEqual([(g.done, g.total, g.tokens) for g in seen.facts["goals"]],
                         [(1, 1, 155), (1, 2, 75), (0, 2, 60)])
        for before, after in (("/1/1", "0/1"), ("155", "150"), ("155蓝币", "1,250蓝币"), ("155蓝币", "¥30")):
            rows = tuple(dict(r, text=after) if r["text"] == before else r for r in obs.rows)
            bad = replace(obs, rows=rows)
            self.assertIsNone(cups.cup_earned_card(bad, self.directory, panels[0]))
            self.assertNotEqual(self.cat.read(bad).risk.level, Risk.CLEAR)
        for p in panels[1:]:
            self.assertIsNone(cups.cup_earned_card(obs, self.directory, p))
        for text in ("购买", "蓝币", "¥30", "1,250元"):
            target = seen.read.controls["选车"]
            bad = replace(obs, rows=(*obs.rows, word(text, *target.point)))
            self.assertTrue(menu.button_risk(bad, target.point, size=target.size))
            self.assertNotEqual(self.cat.read(bad).risk.level, Risk.CLEAR)
        broken = obs.frame.copy()
        p = panels[1]
        broken[p.top:p.bottom, p.left-10:p.left+10] = 0
        self.assertFalse(cups.cup_panels(replace(obs, frame=bind_capture(broken, layout=action_layout(obs.frame)))))

    def test_rail_words_belong_to_one_card(self):
        obs = self.sample("iqoo15_r34_season_sidebar.jpg")
        def find(rows):
            return season_entry.find_sidebar_card(rows, self.vehicles, kind="special_event", frame=obs.frame)
        car, point = find(obs.rows)
        self.assertEqual(car.upper(), "NISSAN SKYLINE GT-R R34")
        layout = action_layout(obs.frame)
        self.assertLess(point[0], layout.active_width/3)
        # A verified card is tapped immediately. Seeing the same sidebar
        # again before the hub arrives must never send another input.
        session = NS(root=ROOT, images=screen.image_folder(ROOT), frame=obs.frame, rows=obs.rows,
                     vehicles=self.vehicles, tap=Mock(), read=Mock(), reader=Mock(), ctx=None)
        session.reader.read.return_value = []
        season_entry.open_season_event(session, kind="special_event", target_car=car,
                                       inside_predicate=lambda: session.read.call_count >= 2)
        self.assertEqual(session.read.call_count, 2)
        session.tap.assert_called_once_with(*point, f"{car}赛事卡")
        for delta in (-12, 8, 16):
            shifted = []
            for row in obs.rows:
                x, y, w, h = row["box"]
                shifted.append(dict(row, box=[x+delta, y, w, h]) if x < point[0] else row)
            self.assertEqual(find(shifted), (car, point))
        self.assertIsNone(find([r for r in obs.rows if "SKYLINE" not in r["text"]]))

    def test_non_modal_poster_and_exit_controls(self):
        for name in [*(f"rank_{i:03}" for i in range(90, 100)), "rank_end"]:
            obs = self.sample(name)
            seen = self.cat.read(obs)
            self.assertEqual((seen.page, seen.raw.level, seen.risk.level),
                             ("daily_gallery", Risk.OFFER, Risk.CLEAR), name)
            for label in ("返回", "主页"):
                self.assertEqual(menu.navigation_risk(seen, seen.read.controls[label]).level, Risk.CLEAR)
        slots = obs.once(semantics.carousel_slots)
        for price in ("6元", "30元", "¥30", "1,250蓝币", "立即购买", "确认充值"):
            for point in (slots[0], seen.read.controls["主页"].point):
                bad = replace(obs, rows=(*obs.rows, word(price, *point)))
                self.assertTrue(menu.button_risk(bad, point, artwork=True), price)
                self.assertNotEqual(self.cat.read(bad).risk.level, Risk.CLEAR)
        with patch.object(menu, "navigation_modal", return_value=True):
            self.assertFalse(semantics.poster_rows(replace(obs), slots))

    def test_rule_wrap_and_toast(self):
        obs = self.sample("rank_end")
        rows = [r for r in obs.rows if "期间" not in r["text"] and "稀有" not in r["text"]]
        title = next(r for r in rows if "限时充值奖励" in r["text"])
        x, y, _, size = title["box"]
        text = "充值赛事活动期间进行购买,可领取稀有奖励。"
        for cut in (5, 8, 12, 15):
            lines = [dict(title, text=part, box=[x, y+round((1.25+i*.62)*size), len(part)*20, size//2])
                     for i, part in enumerate((text[:cut], text[cut:]))]
            variant = replace(obs, rows=(*rows, *lines, word("已恢复1个燃料槽", obs.frame.shape[1]//2,
                                                             obs.frame.shape[0]-28)))
            self.assertEqual(self.cat.read(variant).risk.level, Risk.CLEAR)

    def test_second_observation_has_its_own_budget(self):
        for i in range(1, 14):
            obs = self.sample(f"shop2_{i:03}")
            view = ga.observe_gauntlet_screen(obs.rows, frame=obs.frame, strategy_data={})
            if i in (3, 12, 13):
                self.assertEqual(view.screen, ga.GauntletScreenState.HOME_DUEL_CARD)
            else:
                self.assertNotEqual(view.screen, ga.GauntletScreenState.HOME_DUEL_CARD)
        ctx = NS()
        first, last = self.sample("shop2_012"), self.sample("shop2_end")
        unknown = self.sample("shop2_010")
        for blocked in (False, True):
            frames = [unknown, first, unknown, last]
            if blocked:
                frames[2] = replace(unknown, rows=(*unknown.rows, word("购买", 320, 210)))
            with patch.object(ga, "frame_of", side_effect=[s.frame for s in frames]) as grab, \
                    patch.object(ga, "ranked_ocr", side_effect=[s.rows for s in frames]), \
                    patch.object(ga.DailyGuard, "wait") as wait:
                capture, read = ga._ranked_entry_io(ctx, {})
                for expected in (first, frames[2] if blocked else last):
                    frame = capture(ctx)
                    self.assertIs(frame, expected.frame)
                    self.assertEqual(read(ctx, frame, full_frame_roi(frame)), list(expected.rows))
                self.assertEqual((grab.call_count, wait.call_count), (3, 1) if blocked else (4, 2))

    def test_zone_glint_and_floating_overlay(self):
        for name in ("shop2_013", "arena"):
            obs = self.sample(name)
            self.assertTrue(zones.observe_home_zone(obs.frame, ocr=obs.rows)["zone_verified"])
            label = next(r for r in obs.rows if r["text"].startswith("赛区"))
            x, y, w, h = label["box"]
            prefix = dict(label, text="赛区", box=[x, y, round(.64*w), h])
            for suffix, score, expected in (("IV", .75, "四区"), ("5", .79, "五区"), ("V", .74, None)):
                digit = dict(label, text=suffix, confidence=score, box=[x+round(.7*w), y, round(.3*w), h])
                for ratio in (.1, .5, .9):
                    cy = round(obs.frame.shape[0]*ratio)
                    image = bind_capture(obs.frame.copy(), layout=action_layout(obs.frame), overlay=(0, cy-24, 48, cy+24))
                    rows = [r for r in obs.rows if r is not label]+[prefix, digit, word("M9", 24, cy)]
                    with patch.object(zones, "selected_tab_fractions", return_value=(.9, .46)):
                        self.assertEqual(zones.observe_home_zone(image, ocr=rows)["selected_zone"], expected)

    def test_end_requires_a_full_vertical_edge(self):
        previous = None
        for name in ("mid_013", "mid_014", "mid_end"):
            obs = self.sample(name)
            frame = obs.frame
            view = hunt.read_hunt_objectives(frame, obs.rows, self.vehicles)
            self.assertEqual((view.left_edge, view.right_edge), (False, True))
            self.assertEqual((view.cards[-1].reward, view.cards[-1].done, view.cards[-1].total), ("blueprint", 1, 1))
            if previous:
                self.assertTrue(hunt_sweep._stable(previous, view))
            previous = view
            panels = geometry.locate_panels(frame, action_layout(frame))[0]
            last = panels[-1]
            with patch.object(hunt, "progress_tone", return_value="green"):
                obj = hunt._objective(frame, obs.rows, self.vehicles, last, None, None)
                self.assertEqual((obj.reward, obj.done, obj.total), ("blueprint", 1, 1))
            partial = tuple(dict(r, text="0/1") if "1/1" in r["text"] else r for r in obs.rows)
            self.assertIsNone(hunt._completed_print(frame, partial, last, "complete"))
            x = last.right + round(.10*last.width)
            end = frame.shape[1]
            # A small arc plus matching lower stroke must not simulate a full card side.
            changed = frame.copy()
            for y in (last.top, last.bottom):
                cv2.line(changed, (x, y), (end-5, y), (230, 230, 230), 2)
            self.assertTrue(geometry.locate_panels(changed, action_layout(frame))[2])
            changed[last.top:last.bottom, x:] = frame[last.top:last.bottom, last.left:last.left+end-x]
            self.assertFalse(geometry.locate_panels(changed, action_layout(frame))[2])

    def test_nine_real_purchase_panels(self):
        # Reuse the purchase corpus and the complete page/control assertions.
        v8.Closure.test_purchase_panel_veto(self)
