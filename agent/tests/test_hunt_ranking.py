"""Local synthetic geometry only. No account data, captures or taps."""
from dataclasses import replace
import unittest

import numpy as np

from ma9_agent.engine.evidence import Observation, Risk, assess_risk
from ma9_agent.engine.hunt_ranking import hunt_gallery_title, hunt_rank_hub
from ma9_agent.viewport import bind_capture, layout_of_frame


GTR = "Nissan GTR-50 Italdesign"
MIURA = "Lamborghini Miura Concept"
Z = "Nissan Z GT4"
VEHICLES = tuple({"title": t} for t in (GTR, MIURA, Z))


def row(text, x, y, w=60, h=22, conf=.99):
    return dict(text=text, confidence=conf, box=[x, y, w, h])


def base(h=800, w=1280):
    frame = np.full((h, w, 3), 20, np.uint8)
    frame[:50] = 140
    frame[:48, :58] = 255
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+4, x:x+4] = 0
    return frame


def gallery():
    return Observation(1, 0., base(), (
        row("巅峰赛事：NISSAN GTR-50", 84, 207, 538, 48),
        row("Italdesign", 80, 253, 227, 55),
        row("寻车竞赛", 88, 312, 118, 36),
        row("规则：使用在寻车赛事中收集的车辆比赛", 88, 347, 523, 32),
        row("精选奖励", 1143, 237, 98, 33),
        row("进入", 512, 721, 49, 28),
    ))


def hub(h=800, w=1280):
    frame = base(h, w)
    dy, dx = h - 720, w - 1280
    for x in (348, 409, 470):
        frame[672+dy:676+dy, x:x+10] = 243
        frame[672+dy:676+dy, x+14:x+24] = 243
    return Observation(2, 1., frame, (
        row("巅峰赛事：NISSAN GTR-50 Italdesign", 47, 132, 687, 52),
        row("排名奖励", 1050+dx, 207, 78, 27),
        row("排行榜", 138, 645+dy, 90, 38),
        row("名次", 345, 637+dy, 34, 18),
        row("时间", 405, 637+dy, 35, 18),
        row("顶尖排名", 466, 635+dy, 68, 21),
        row("前5%", 75, 307, 76, 34),
        row("寻车赛事包", 685+dx, 321, 110, 28),
        row("150枚", 1014+dx, 316, 72, 32),
        row("蓝币", 1015+dx, 344, 46, 27),
        row("比赛", 1066+dx, 646+dy, 60, 36),
    ))


def without(obs, *tokens):
    return replace(obs, rows=tuple(r for r in obs.rows if r["text"] not in tokens))


def extra(obs, *rows):
    return replace(obs, rows=(*obs.rows, *rows))


class HuntRankingTests(unittest.TestCase):
    def test_wrapped_ranking_and_condition_names_are_disjoint(self):
        g = gallery()
        self.assertEqual(hunt_gallery_title(g, ranking=True, vehicles=VEHICLES), GTR)
        self.assertIsNone(hunt_gallery_title(g, vehicles=VEHICLES))
        self.assertIsNone(hunt_gallery_title(g, ranking=True, car_name=Z, vehicles=VEHICLES))
        self.assertIsNone(hunt_gallery_title(without(g, "寻车竞赛"), ranking=True, vehicles=VEHICLES))
        self.assertIsNone(hunt_gallery_title(without(g, "Italdesign"), ranking=True, vehicles=VEHICLES))
        m = replace(g, rows=(
            row("寻车赛事：LAMBORGHINI", 85, 208, 511, 45),
            row("IMIURA", 574, 210, 166, 43),
            row("CONCEPT", 85, 257, 197, 44),
            row("寻车赛事活动规则：参与赛事", 88, 313, 390, 36),
            *g.rows[-2:],
        ))
        self.assertEqual(hunt_gallery_title(m, vehicles=VEHICLES), MIURA)
        self.assertIsNone(hunt_gallery_title(m, ranking=True, vehicles=VEHICLES))
        z = replace(m, rows=(row("寻车赛事：Nissan Z GT4", 85, 208, 484, 45), *m.rows[3:]))
        self.assertEqual(hunt_gallery_title(z, vehicles=VEHICLES), Z)
        self.assertIsNone(hunt_gallery_title(z, ranking=True, vehicles=VEHICLES))

    def test_clipped_subtitle_can_be_read_locally_without_overruling_a_warning(self):
        g = gallery()
        clipped = without(g, "寻车竞赛")
        def part(frame, roi):
            self.assertIs(frame, g.frame)
            self.assertLess(roi[2]*roi[3], frame.shape[0]*frame.shape[1] // 4)
            return list(g.rows[:4])
        opts = dict(ranking=True, vehicles=VEHICLES, read_part=part)
        self.assertEqual(hunt_gallery_title(clipped, **opts), GTR)
        self.assertIsNone(hunt_gallery_title(extra(clipped, row("购买", 234, 450, conf=.1)), **opts))
        self.assertIsNone(hunt_gallery_title(clipped, car_name=MIURA, **opts))

    def test_new_requires_three_pairs_and_original_prize_rows(self):
        for h, w in ((720, 1280), (800, 1280), (802, 1280), (720, 1600)):
            with self.subTest(shape=(h, w)):
                obs = hub(h, w)
                result = hunt_rank_hub(obs, car_name=GTR, vehicles=VEHICLES)
                self.assertEqual((result.status, result.car_title), ("new", GTR))
                self.assertIs(result.explained[0], obs.rows[9])
                self.assertEqual(assess_risk(obs.rows, obs.frame).level, Risk.NOUN)
                self.assertEqual(assess_risk(obs.rows, obs.frame, explained=result.explained).level, Risk.CLEAR)

    def test_unidentified_event_or_wrong_car_never_matches(self):
        obs = hub()
        for token in ("排名奖励", "排行榜", obs.rows[0]["text"]):
            self.assertIsNone(hunt_rank_hub(without(obs, token), vehicles=VEHICLES))
        self.assertIsNone(hunt_rank_hub(obs, car_name=MIURA, vehicles=VEHICLES))
        self.assertIsNone(hunt_rank_hub(extra(obs, row("单人奖励", 930, 210)), vehicles=VEHICLES))
        self.assertIsNone(hunt_rank_hub(gallery(), vehicles=VEHICLES))

    def test_clipped_clock_above_hub_heading_cannot_change_the_name_or_hide_a_price(self):
        obs = extra(hub(), row("补允", 830, 108, 42, 17), row("04分4", 902, 108, 86, 18))
        self.assertEqual(hunt_rank_hub(obs, vehicles=VEHICLES).status, "new")
        bad = extra(obs, row("确认购买", 790, 108, 85, 18, .01))
        self.assertEqual(hunt_rank_hub(bad, vehicles=VEHICLES).status, "unknown")

    def test_unreadable_footer_or_extra_ink_never_counts_as_new(self):
        obs = hub()
        for token in ("名次", "时间", "顶尖排名"):
            self.assertEqual(hunt_rank_hub(without(obs, token), vehicles=VEHICLES).status, "unknown")
        for x in (348, 362, 409, 423, 470, 484):
            f = obs.frame.copy()
            f[751:758, x:x+10] = 20
            self.assertEqual(hunt_rank_hub(replace(obs, frame=f), vehicles=VEHICLES).status, "unknown")
        f = obs.frame.copy()
        f[745:759, 528:535] = 255
        self.assertEqual(hunt_rank_hub(replace(obs, frame=f)).status, "unknown")
        bind_capture(obs.frame, layout=layout_of_frame(obs.frame), overlay=(340, 731, 388, 757))
        self.assertEqual(hunt_rank_hub(obs).status, "unknown")

    def test_existing_score_is_done_and_partial_or_conflicting_ocr_stops(self):
        obs = hub()
        real = extra(obs, row("24", 345, 742), row("00:38.111", 405, 742, 110))
        self.assertEqual(hunt_rank_hub(real).status, "unknown")
        real.frame[740:775, 340:520] = 20
        self.assertEqual(hunt_rank_hub(real).status, "done")
        labeled = extra(real, row("蓝币", 635, 446))
        status = hunt_rank_hub(labeled)
        self.assertEqual((status.status, status.explained), ("done", ()))
        self.assertEqual(assess_risk(labeled.rows, labeled.frame).level, Risk.NOUN)
        self.assertEqual(hunt_rank_hub(extra(labeled, row("购买", 900, 530))).status, "unknown")
        self.assertEqual(hunt_rank_hub(without(real, "00:38.111")).status, "unknown")
        self.assertEqual(hunt_rank_hub(extra(hub(), row("1", 355, 747, conf=.08))).status, "unknown")

    def test_purchase_and_unpaired_rewards_cannot_be_explained_away(self):
        obs = hub()
        for word in ("购买", "补充票券", "确认", "30元", "蓝币", "充值", "网络中断"):
            with self.subTest(word=word):
                result = hunt_rank_hub(extra(obs, row(word, 640, 450, conf=.01)))
                self.assertEqual((result.status, result.explained), ("unknown", ()))
        for token in ("150枚", "前5%", "寻车赛事包"):
            self.assertEqual(hunt_rank_hub(without(obs, token)).status, "unknown")
        self.assertEqual(hunt_rank_hub(replace(obs, ocr_reused=True)).status, "unknown")
        self.assertEqual(hunt_rank_hub(replace(obs, complete=False)).status, "unknown")
