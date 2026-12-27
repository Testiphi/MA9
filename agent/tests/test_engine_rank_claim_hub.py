"""Closed daily rankings with the bundled controls, a synthetic wallet and no legacy runner."""
from dataclasses import replace
from pathlib import Path
import unittest

import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.engine.evidence import Observation, Risk, assess_risk
from ma9_agent.engine.rank_claim_hub import read_rank_claim_hub
from ma9_agent.viewport import bind_capture, capture_canvas, layout_of_frame


ROOT = Path(__file__).resolve().parents[2]
IMAGES = screen.image_folder(ROOT) / "daily_events"
VEHICLES = screen.catalog(ROOT)
CAR = "Nissan GTR-50 Italdesign"


def row(text, x, y, w=28, h=16, score=.96):
    return dict(text=text, box=[x - w // 2, y - h // 2, w, h], confidence=score)


def stamp(frame, name, x, y):
    ref = screen._template(IMAGES, name)
    frame[y:y + ref.shape[0], x:x + ref.shape[1]] = ref


def ranking(*, claimed=False, reverse=False, empty=False, hunt=False, title="A级杯",
            width=1280, height=720, left=0, right=0):
    """The two sides of a ranking are anchored independently of the table's vertical center."""
    frame, layout = capture_canvas(np.full((height, width, 3), 24, np.uint8),
                                   safe_inset_left=left, safe_inset_right=right)
    dx, dy = width - 1280 - right, height - 720
    frame[:48, left:left + 58] = 255
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y + 4, x + left:x + left + 4] = 0
    frame[18:43, 648 + dx:673 + dx] = (240, 128, 20)
    stamp(frame, "ranking", 1023 + dx, 184)
    stamp(frame, "tickets", 1076 + dx, 90)
    middle = round(layout.y_to_canvas(435, "center"))
    frame[middle - 72:middle + 72, left + 88:left + 210] = (8, 175, 139) if claimed else (80, 0, 250)
    words = [
        row("12,345+", 744 + dx, 29, 96, 24), row("123,456+", 933 + dx, 31, 118, 24),
        row("排名奖励", 1092 + dx, 201), row("3/10+", 1162 + dx, 102),
        row("排行榜", 180 + left, 661 + dy), row("名次", 374 + left, 645 + dy),
        row("时间", 466 + left, 645 + dy), row("顶尖排名", 683 + left, 645 + dy),
        row("1,555", 385 + left, 672 + dy), row("00:39.765", 537 + left, 672 + dy),
    ]
    if not claimed:
        stamp(frame, "rank_claim", 1024 + dx, 634 + dy)
        words.append(row("领取", 1093 + dx, 663 + dy))
    token_x, coin_x = (1027, 697) if reverse or hunt else (697, 1027)
    words += [row("150枚", token_x + dx + 10, middle - 11), row("蓝币", token_x + dx, middle + 12)]
    if hunt:
        words += [row("巅峰赛事：", 137 + left, 144, 166, 34), row("NISSAN GTR-50 Italdesign", 472 + left, 145, 490, 34),
                  row("前100%", 136 + left, middle - 11, 112), row("寻车赛事包", 726 + dx, middle - 11, 108)]
    else:
        words.append(row(title, 123 + left, 144))
        if not empty:
            words += [row("132,000", coin_x + dx + 22, middle - 11), row("金币", coin_x + dx, middle + 12)]
    return Observation(1, 0., frame, tuple(words))


def without(obs, *words):
    return replace(obs, rows=tuple(r for r in obs.rows if r["text"] not in words))


def extra(obs, *words):
    return replace(obs, rows=obs.rows + tuple(words))


def read(obs, title=None):
    return read_rank_claim_hub(obs, directory=IMAGES, expected_title=title, vehicles=VEHICLES)


class RankClaimHubTests(unittest.TestCase):
    def test_all_cups_have_a_single_verified_target_and_passive_rows_by_identity(self):
        for grade in "DCBAS":
            with self.subTest(grade=grade):
                title = grade + "级杯"
                obs = ranking(title=title, reverse=grade in "BA")
                receipt = read(obs, title)
                self.assertEqual((receipt.title, receipt.kind, receipt.claimed), (title, "cup", False))
                self.assertEqual((receipt.place, receipt.time), ("1,555", "00:39.765"))
                self.assertEqual((receipt.balance, receipt.tickets), ((12345, 123456), 3))
                self.assertEqual(receipt.point, (1096, 661))
                self.assertEqual(len(receipt.explained), 1)
                self.assertIs(receipt.explained[0], next(r for r in obs.rows if r["text"] == "蓝币"))
                self.assertNotEqual(assess_risk(obs.rows, obs.frame).level, Risk.CLEAR)
                self.assertEqual(assess_risk(obs.rows, obs.frame, explained=receipt.explained).level, Risk.CLEAR)

    def test_action_anchor_on_tall_and_cutout_canvases(self):
        for w, h, l, r in ((1280, 800, 0, 0), (1280, 882, 0, 0), (1280, 960, 0, 0),
                           (1600, 720, 78, 0), (1600, 720, 0, 78)):
            with self.subTest(canvas=(w, h, l, r)):
                result = read(ranking(width=w, height=h, left=l, right=r))
                self.assertIsNotNone(result)
                self.assertEqual(result.point, (1096 + w - 1280 - r, 661 + h - 720))

    def test_hunt_requires_exact_catalog_identity_pack_and_paired_tier(self):
        obs = ranking(hunt=True)
        result = read(obs, CAR)
        self.assertEqual((result.title, result.kind, result.claimed), (CAR, "hunt_rank", False))
        self.assertIsNone(read(obs, "Nissan Z GT4"))
        self.assertIsNone(read(obs, "A级杯"))
        self.assertIsNone(read(ranking(), "D级杯"))
        for missing in ("寻车赛事包", "前100%", "巅峰赛事：", "NISSAN GTR-50 Italdesign"):
            with self.subTest(missing=missing):
                self.assertIsNone(read(without(obs, missing)))
        other = without(obs, "巅峰赛事：", "NISSAN GTR-50 Italdesign")
        for value in ("LEGO TECHNIC BUGATTI CHIRON PUR SPORT:巅峰赛事", "寻车赛事:NISSAN GTR-50 Italdesign",
                      "巅峰赛事:NISSAN GTR-50", "巅峰赛事:未登记车", "X级杯", "A级杯活动"):
            with self.subTest(value=value):
                self.assertIsNone(read(extra(other, row(value, 373, 144, 630, 38))))

    def test_a_right_cutout_wallet_suffix_cannot_replace_a_read_of_the_whole_balance(self):
        obs = without(ranking(width=1600, right=78), "12,345+")
        self.assertIsNone(read(extra(obs, row("45+", 990, 29))))

    def test_green_confirmation_has_no_target_and_red_requires_the_original_button(self):
        for hunt in (False, True):
            obs = ranking(claimed=True, hunt=hunt)
            result = read(obs)
            self.assertTrue(result.claimed)
            self.assertIsNone(result.point)
            self.assertIsNone(read(extra(obs, row("领取", 1093, 663))))
            stamp(obs.frame, "rank_claim", 1024, 634)
            self.assertIsNone(read(obs))
        obs = ranking()
        self.assertIsNone(read(without(obs, "领取")))
        obs.frame[620:699, 970:1210] = 0
        self.assertIsNone(read(obs))

    def test_duplicate_or_displaced_claim_cannot_target_another_control(self):
        obs = ranking()
        self.assertIsNone(read(extra(obs, row("领取", 650, 380))))
        self.assertIsNone(read(extra(without(obs, "领取"), row("领取", 974, 682))))
        self.assertIsNone(read(extra(without(obs, "领取"), row("领取", 1093, 663, score=.67))))
        obs.frame[610:711, 945:1245] = 0
        stamp(obs.frame, "rank_claim", 948, 634)
        stamp(obs.frame, "rank_claim", 1098, 634)
        self.assertIsNone(read(extra(without(obs, "领取"), row("领取", 1020, 663))))

    def test_dim_button_and_unsupported_action_text_do_not_qualify(self):
        obs = ranking()
        obs.frame[634:688, 1024:1168] //= 2
        self.assertIsNone(read(obs))
        for text in ("比赛", "进入", "领取10", "立即领取", "观看广告"):
            self.assertIsNone(read(extra(without(ranking(), "领取"), row(text, 1093, 663))))

    def test_tall_tablet_tab_uses_its_own_anchor_without_shifting_the_footer(self):
        obs = without(ranking(height=960), "排名奖励")
        obs.frame[184:220, 1023:1162] = 24
        stamp(obs.frame, "ranking", 1023, 246)
        obs = extra(obs, row("排名奖励", 1092, 264))
        self.assertEqual(read(obs).point, (1096, 901))

    def test_active_clock_or_entry_cost_always_vetoes_an_otherwise_proven_hunt(self):
        for value in ("06小时03分", "02天08小时", "05:32", "A2"):
            self.assertIsNone(read(extra(ranking(hunt=True), row(value, 139, 191, score=.05))))
        for name in ("cost_one", "cost_two"):
            obs = ranking(hunt=True)
            stamp(obs.frame, name, 244, 176)
            self.assertIsNone(read(obs))
        obs = ranking()
        obs.frame[175:208, 55:202] = (73, 0, 246)
        self.assertIsNone(read(obs))

    def test_unknown_or_competing_results_are_not_personal_standings(self):
        obs = ranking()
        for key in ("名次", "时间", "顶尖排名", "1,555", "00:39.765", "排行榜", "排名奖励"):
            self.assertIsNone(read(without(obs, key)), key)
        for value in ("00:60.005", "00:00.000", "00:39", "--"):
            self.assertIsNone(read(extra(without(obs, "00:39.765"), row(value, 537, 672))))
        for value in ("--", "0", "前5", "1,55"):
            self.assertIsNone(read(extra(without(obs, "1,555"), row(value, 385, 672))))
        self.assertIsNone(read(extra(obs, row("2,345", 383, 672, score=.01))))
        self.assertEqual(read(extra(without(obs, "00:39.765"), row("00:39:765", 537, 672))).time, "00:39.765")

    def test_rewards_need_a_matching_amount_and_nonempty_second_slots_must_be_read(self):
        obs = ranking(empty=True)
        self.assertIsNotNone(read(obs))
        obs.frame[408:444, 978:1002] = 200
        self.assertIsNone(read(obs))
        obs = ranking(empty=True)
        self.assertIsNone(read(extra(obs, row("000", 996, 422, score=.42))))
        self.assertIsNone(read(without(obs, "150枚")))
        self.assertIsNone(read(extra(obs, row("30枚", 704, 426, score=.02))))
        self.assertIsNone(read(extra(obs, row("蓝币", 616, 588))))
        self.assertIsNone(read(extra(obs, row("50枚", 707, 552), row("蓝币", 697, 574))))
        other = extra(obs, row("50枚", 707, 552), row("蓝币", 697, 574), row("前5%", 126, 552))
        self.assertEqual(len(read(other).explained), 2)

    def test_multiple_bands_or_missing_art_are_not_self_highlight_evidence(self):
        for color in ((80, 0, 250), (8, 175, 139)):
            obs = ranking()
            obs.frame[243:343, 88:210] = color
            self.assertIsNone(read(obs))
        for region in ((363, 507, 88, 210), (160, 245, 976, 1218), (0, 48, 0, 58)):
            obs = ranking()
            t, b, l, r = region
            obs.frame[t:b, l:r] = 0
            self.assertIsNone(read(obs))

    def test_original_risk_rows_and_torn_observations_are_never_excused(self):
        obs = ranking()
        for label in ("充值", "购买", "确认", "取消", "补充票券", "放弃", "解锁", "网络异常", "¥30", "广告", "异地登录"):
            self.assertIsNone(read(extra(obs, row(label, 510, 381, score=.01))), label)
        self.assertIsNone(read(extra(obs, row("购", 510, 381, score=.01), row("买", 537, 381, score=.02))))
        self.assertIsNone(read(extra(obs, row("50", 1089, 665))))
        for fields in ({"ocr_reused": True}, {"complete": False}, {"reused_from": 1}):
            self.assertIsNone(read(replace(obs, **fields)))
        for key in ("12,345+", "123,456+", "3/10+"):
            self.assertIsNone(read(without(obs, key)))
        bind_capture(obs.frame, layout=layout_of_frame(obs.frame), overlay=(1000, 610, 1180, 675))
        self.assertIsNone(read(obs))
