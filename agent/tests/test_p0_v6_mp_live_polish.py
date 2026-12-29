"""Dual-device hub and club captures, with independent negative controls."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

import cv2

import test_mobile_gauntlet as mobile
from test_p0a3_portal_pages_and_takeover import CAT, QA, replay
from test_v026_track3_viewport_nav import word
from ma9_agent.duel_home_zone import duel_home_rank, observe_home_zone
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.nav.navigator import reset_portal
from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen
from ma9_agent.gauntlet_guard import Halt, Sample
from ma9_agent.gauntlet_mobile_ranked import _ranked_home_pair, ranked_ocr
from ma9_agent.mp_hub import hub_canvas, read_hub
from ma9_agent.mp_stats import parse_top_bar_currencies
from ma9_agent.viewport import bind_capture, capture_canvas, full_frame_roi, layout_of_frame

V6 = QA / "v6_v029_117_fef18203"
MUMU = V6 / "mumu/repro_samples"
HUBS = (MUMU / "test1570_20261230-034148-077887_gauntlet/frame.png",
        MUMU / "club_20261230-034010-217443_gauntlet/frame.png",
        QA / "w6_y700/hrun.png", QA / "v3_mumu_5e2ee592/g_hub.png")


def observe(frame, rows):
    with patch("ma9_agent.gauntlet_mobile_ranked.ocr_roi", return_value=rows):
        words = ranked_ocr(None, frame, full_frame_roi(frame))
    canvas, projected = hub_canvas(frame, words)
    wallet = parse_top_bar_currencies(projected, frame=canvas)
    sample = Sample(frame, words, wallet["blue_tokens"], wallet["coins"])
    return sample, observe_gauntlet_screen(words, frame=frame)


def move_title(rows, dx):
    return [dict(r, box=[r["box"][0]+dx, *r["box"][1:]]) if r["text"] == "对决" else r for r in rows]


class LivePolish(TestCase):
    def setUp(self):
        self.runner = mobile.MobileGauntlet()
        self.runner.setUp()
        self.addCleanup(self.runner.doCleanups)
        _, self.ocr = self.runner._hub_fixtures()

    def test_club_and_mumu_ranked_onnx(self):
        for path in HUBS:
            raw = cv2.imread(str(path))
            canvas, _ = capture_canvas(raw)
            for frame in ((raw, canvas) if raw.shape != canvas.shape else (canvas,)):
                with self.subTest(source=path, shape=frame.shape):
                    rows = self.ocr(frame)
                    zone = observe_home_zone(frame, ocr=rows)
                    self.assertEqual(zone["selected_zone"], "五区")
                    target = read_hub(rows, frame).arena.point
                    self.assertEqual(zone["evidence"]["duel_card_center"], list(target))
                    self.assertEqual(duel_home_rank(frame, rows, target), "unranked")
                    first = observe(frame, rows)
                    next_rows = move_title(rows, 2)
                    second = observe(frame, next_rows)
                    self.assertEqual(_ranked_home_pair(*first, *second), "unranked")
                    if frame is canvas:
                        self.runner._assert_unranked(*self.runner._preview((frame, rows), (frame, next_rows)))
                        with self.assertRaises(Halt):
                            _ranked_home_pair(*first, *second, qualification=True)

    def test_zone_rank_balance_and_spending_vetoes(self):
        frame = cv2.imread(str(HUBS[0]))
        rows = self.ocr(frame)
        first = observe(frame, rows)
        zone = next(r for r in rows if r["text"] == "赛区V")
        ranked = [dict(r, text="第128名") if r["text"] == "未取得排名" else r for r in rows]
        confirmed = observe(frame, ranked)
        self.assertEqual(_ranked_home_pair(*confirmed, *confirmed), "第128名")
        for other in (ranked, move_title(rows, 12), rows + [dict(zone, text="赛区IV")],
                      rows + [word("购买蓝币", *first[1].home_duel_target)],
                      [r for r in rows if r["text"] != "未取得排名"]):
            with self.assertRaises(Halt):
                _ranked_home_pair(*first, *observe(frame, other))
        with self.assertRaises(Halt):
            _ranked_home_pair(*first, replace(first[0], blue=first[0].blue-1), first[1])
        with self.assertRaises(Halt):
            _ranked_home_pair(*confirmed, *observe(frame, move_title(ranked, 2)))

    def test_club_tabs_and_foreground_onnx(self):
        frame, layout = capture_canvas(cv2.imread(str(V6 / "y700/repro_samples/club.png")))
        rows = tuple(self.ocr(frame))
        h, w = frame.shape[:2]
        original = Observation(1, 0., frame, rows)
        hub, _ = capture_canvas(cv2.imread(str(QA / "w6_y700/hrun.png")))
        host, taps = replay(original, Observation(2, 1., hub, tuple(self.ocr(hub))))
        self.assertTrue(reset_portal(host, duel=True))
        self.assertEqual(taps, [CAT.read(original).read.controls["主页"].point])
        for i, pos in enumerate((.14, .5, .86), 1):
            x, y, r = round(.08*w), round(h*pos), round(.025*h)
            copy = bind_capture(frame.copy(), layout=layout_of_frame(frame), overlay=(x-r, y-r, x+r, y+r))
            cv2.circle(copy, (x, y), r, (160, 90, 220), -1)
            title = "俱乐部赛事"
            body = tuple(row for row in rows if row["text"] != title)
            extra = (word("M9", x, y), word("条件已保存", w//2, round(.96*h)),
                     word("12,345", w//2, h//2), word("125", w//3, h//2),
                     word(title[:i], round(.8*w), round(.83*h)), word(title[i:], round(.8*w), round(.87*h)))
            with self.subTest(overlay=pos, split=i):
                obs = replace(original, frame=copy, rows=body+extra)
                seen = CAT.read(obs)
                self.assertEqual((seen.page, seen.risk.level), ("club_hub", Risk.CLEAR))
                self.assertEqual(set(seen.read.controls), {"返回", "主页"})
                self.assertTrue(all(c.point[1] < .1*layout.canvas_height for c in seen.read.controls.values()))
        for label in ("稍后领取", "确认领取", "你的俱乐部达成了", "确认购买", "1,580蓝币", "¥68"):
            with self.subTest(label=label):
                modal = replace(original, rows=rows+(word(label, w//2, round(.68*h)),))
                result = CAT.read(modal)
                if "领取" in label or "达成" in label:
                    self.assertEqual(result.facts.get("kind"), "club_milestone")
                else:
                    self.assertNotEqual(result.risk.level, Risk.CLEAR)
                    host, taps = replay(modal)
                    self.assertFalse(reset_portal(host, duel=True))
                    self.assertEqual(taps, [])
