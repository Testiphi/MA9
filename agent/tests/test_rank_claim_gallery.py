"""Synthetic ended-ranking cards with the existing gallery art and local OCR rows."""
from dataclasses import replace
import unittest

import numpy as np

from ma9_agent.engine.evidence import Observation, Risk, assess_risk
from ma9_agent.engine.rank_claim_gallery import read_rank_claim_gallery
from ma9_agent.viewport import bind_capture, layout_of_frame
from test_ultrawide_cutout_loot import ROOT, _make_20_9_cutout_frame, _row, _stamp_template


def label(text, cx, cy, w=44, h=24, score=.99):
    return _row(cx-w//2, cy-h//2, w, h, text, score)


def _gallery(h=720, *, wide=False, grade="D"):
    if wide:
        f = _make_20_9_cutout_frame(safe_inset_left=68)
    else:
        f = np.full((h, 1280, 3), 28, np.uint8)
        f[:50] = 140
        f[:48, :58] = 255
        for x, y in ((32, 28), (42, 16), (42, 40)):
            f[y:y+4, x:x+4] = 0
    w = f.shape[1]
    _stamp_template(f, "daily_events/tickets.png", w-190, 110)
    rows = [label("精选奖励", w-99, 230+(h-720)//2, 92, 26)]
    if grade:
        rows.extend((label(grade+"级杯", 212 if wide else 145, 220, 109, 44),
                     label("个人排名特别赛事", 303, 294+(h-720)//2, 217, 28)))
    else:
        rows.extend((_row(84, 207, 538, 48, "巅峰赛事：NISSAN GTR-50"),
                     _row(80, 253, 227, 55, "Italdesign"),
                     _row(88, 312, 118, 36, "寻车竞赛"),
                     _row(88, 347, 523, 32, "规则：使用在寻车赛事中收集的车辆比赛，")))
    return Observation(1, 0., f, tuple(rows))


def _mark(obs, x=640, *, selected=True, grade="D", text="领取", score=.99):
    f = obs.frame
    scale = len(f) / 720
    px = lambda n: round(n*scale)
    y = px(670)
    f[px(555):px(573), x-px(37):x+px(37)] = (80, 125, 234)
    if grade:
        _stamp_template(f, "daily_events/cup_"+grade.lower()+".png", x, px(559), scale=1.125*scale)
    f[px(650):px(691), x-px(95):x+px(95)] = (0, 216, 255)
    if selected:
        f[px(701):px(706), x-px(90):x+px(90)] = (18, 250, 194)
    return replace(obs, rows=(*obs.rows, label(text, x, y, px(44), px(24), score)))


def _read(obs, **kwargs):
    return read_rank_claim_gallery(obs, root=ROOT, **kwargs)


def _extra(obs, *rows):
    return replace(obs, rows=(*obs.rows, *rows))


class RankClaimGalleryTests(unittest.TestCase):
    def test_complete_selected_cup_and_matching_emblem_on_each_layout(self):
        for h, wide in ((720, False), (800, False), (802, False), (720, True)):
            for grade in "DCBAS":
                with self.subTest(grade=grade, h=h, wide=wide):
                    x = 868 if wide else 640
                    obs = _mark(_gallery(h, wide=wide, grade=grade), x, grade=grade)
                    result = _read(obs)
                    self.assertEqual((result.kind, result.title), ("cup", grade+"级杯"))
                    self.assertEqual((result.entry.label, result.entry.point), ("领取", (x, round(h*670/720))))
                    self.assertIsNone(result.preview)
                    self.assertEqual(result.explained, ())

    def test_selected_precedes_leftmost_unselected_even_with_other_timed_cards(self):
        obs = _mark(_mark(_gallery(), 285, selected=False), 640)
        obs.frame[480:511, 834:950] = (45, 4, 232)
        result = _read(obs)
        self.assertEqual(result.entry.point, (640, 670))
        self.assertIsNone(result.preview)
        self.assertIsNone(_read(_mark(obs, 1030)))

    def test_unselected_markers_only_offer_the_first_safe_body(self):
        obs = _mark(_mark(_gallery(), 915, selected=False), 320, selected=False)
        result = _read(obs)
        self.assertEqual((result.kind, result.title, result.entry), (None, None, None))
        self.assertEqual((result.preview.label, result.preview.point), ("查看卡片", (320, 572)))
        obs.frame[480:511, 239:355] = (45, 4, 232)
        self.assertEqual(_read(obs).preview.point, (915, 572))
        obs.frame[480:511, 834:950] = (45, 4, 232)
        self.assertIsNone(_read(obs))

    def test_selected_hunt_requires_both_the_heading_and_the_riot_subtitle(self):
        obs = _mark(_gallery(800, grade=None), grade=None)
        found = _read(obs)
        self.assertEqual((found.kind, found.title), ("hunt_rank", "Nissan GTR-50 Italdesign"))
        self.assertEqual(found.entry.label, "领取")
        self.assertIsNone(_read(replace(obs, rows=tuple(r for r in obs.rows if r["text"] != "寻车竞赛"))))
        self.assertIsNone(_read(obs, vehicles=({"title": "Nissan Z GT4"},)))
        self.assertIsNone(_read(_mark(_gallery(800, grade=None), grade="B")))
        for wrong in ("寻车赛事：NISSAN GTR-50", "LEGO TECHNIC BUGATTI CHIRON PUR SPORT：巅峰赛"):
            rows = tuple(dict(r, text=wrong) if "巅峰赛事" in r["text"] else r for r in obs.rows)
            self.assertIsNone(_read(replace(obs, rows=rows)))

    def test_gold_does_not_override_a_heading_clock_ticket_or_same_card_timer(self):
        for h in (720, 800):
            obs = _mark(_gallery(h))
            for word in ("06小时15分", "0", "今0", "今2"):
                self.assertIsNone(_read(_extra(obs, label(word, 158, 152))))
            self.assertIsNone(_read(_extra(obs, label("今0", 261, 152, score=.18))))
            obs.frame[130:162, 75:218] = (44, 0, 233)
            self.assertIsNone(_read(obs))
            obs.frame[130:162, 75:218] = 25
            y = round(495*h/720)
            self.assertIsNone(_read(_extra(obs, label("03天06小时", 618, y, 111, 25, .1))))
            obs.frame[y-15:y+16, 559:675] = (45, 4, 232)
            self.assertIsNone(_read(obs))

    def test_guide_stale_title_unrelated_rank_or_non_gold_control_stops(self):
        self.assertIsNone(_read(_gallery()))
        self.assertIsNone(_read(_mark(_gallery(grade="A"), grade="D")))
        self.assertIsNone(_read(_mark(_gallery(), text="进入")))
        self.assertIsNone(_read(_mark(_gallery(), score=.88)))
        obs = _mark(_gallery())
        self.assertIsNone(_read(_extra(obs, label("可领取", 640, 418))))
        self.assertIsNone(_read(_extra(obs, label("进入", 935, 662))))
        self.assertIsNone(_read(replace(obs, complete=False)))
        self.assertIsNone(_read(replace(obs, ocr_reused=True)))
        for color in ((200, 200, 200), (18, 250, 194)):
            obs.frame[650:691, 545:735] = color
            self.assertIsNone(_read(obs))
        obs = _mark(_gallery())
        obs.frame[:60] = 31
        self.assertIsNone(_read(obs))

    def test_warning_price_overlay_and_extra_amount_cannot_be_ignored(self):
        obs = _mark(_gallery())
        for warning in ("购买", "确认", "蓝币", "补充票券", "解锁", "¥9", "续费", "网络中断"):
            with self.subTest(warning=warning):
                self.assertIsNone(_read(_extra(obs, label(warning, 870, 341, score=.02))))
        for warning in ("50", "+", "领取"):
            self.assertIsNone(_read(_extra(obs, label(warning, 690, 668, score=.03))))
        bind_capture(obs.frame, layout=layout_of_frame(obs.frame), overlay=(579, 620, 622, 700))
        self.assertIsNone(_read(obs))

    def test_clipped_duplicate_and_covered_gold_do_not_gain_an_entry(self):
        obs = _mark(_gallery())
        self.assertIsNone(_read(_extra(obs, obs.rows[-1])))
        self.assertIsNone(_read(_extra(obs, dict(text="领取", confidence=.5))))
        obs.frame[660:680, 670:722] = 40
        self.assertIsNone(_read(obs))
        right = replace(_gallery(), rows=(*obs.rows[:-1], label("领取", 1241, 671)))
        right.frame[650:691, 1146:] = (0, 216, 255)
        right.frame[701:706, 1151:] = (18, 250, 194)
        self.assertIsNone(_read(right))
        preview = _mark(_gallery(), selected=False)
        bind_capture(preview.frame, layout=layout_of_frame(preview.frame), overlay=(590, 541, 685, 601))
        self.assertIsNone(_read(preview))

    def test_only_existing_local_passive_sentence_proof_can_explain_a_token_word(self):
        obs = _mark(_gallery(800, grade=None), grade=None)
        text = "奖励：豪华车辆零件包、大量金币和蓝币。"
        caption = _row(87, 411, 520, 35, text)
        obs = _extra(obs, caption)
        self.assertIsNone(_read(obs))
        read = lambda f, roi: [_row(*roi, text)]
        result = _read(obs, read_line=read)
        self.assertIs(result.explained[0], caption)
        self.assertEqual(assess_risk(obs.rows, obs.frame).level, Risk.NOUN)
        self.assertIsNone(_read(_extra(obs, label("蓝币", 880, 510)), read_line=read))
        self.assertIsNone(_read(_extra(obs, label("确认购买", 464, 315)), read_line=read))
