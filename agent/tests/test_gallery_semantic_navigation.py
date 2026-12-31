"""Navigate on OCR while preserving purchase and ticket checks."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.engine.chart import Go, Press
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gallery_navigation import can_scroll_gallery
from ma9_agent.engine.gateway import Effect, Gateway, Verdict
from ma9_agent.engine.loot_flow import LootRound, at_daily_gallery
from ma9_agent.engine.loot_pages import daily_gallery
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.viewport import bind_capture
from test_gallery_evidence import guide, label, REWARD
from test_ultrawide_cutout_loot import ROOT, _row


class SemanticNavigationTests(unittest.TestCase):
    def test_title_and_enter_survive_lost_color_and_missing_ticket_pixels(self):
        for w, h, left in ((1280, 720, 0), (1280, 800, 0), (1600, 720, 80)):
            frame = np.full((h, w, 3), 57, np.uint8)
            frame[:, :left] = 0
            rows = (_row(left+83, 191, 248, 42, "每日车辆战利品"), _row(335, h-71, 56, 28, "进入"))
            read = daily_gallery(Observation(1, 0., frame, rows), root=ROOT)
            self.assertEqual(set(read.controls), {"战利品入口"})
            self.assertEqual(read.controls["战利品入口"].point, (363, h-57))
            for suspect in ("确认充值", "确认", "购买", "¥19", "价格"):
                bad = daily_gallery(Observation(2, .3, frame, rows+(_row(350, 260, 120, 28, suspect),)), root=ROOT)
                self.assertFalse(bad and "战利品入口" in bad.controls)
            for caption in ("蓝币", "活动期间购买通行证", "交易价格：", "限时充值奖励"):
                view = daily_gallery(Observation(2, .3, frame, rows+(_row(350, 260, 120, 28, caption),)), root=ROOT)
                self.assertIn("战利品入口", view.controls)
                bad = daily_gallery(Observation(2, .3, frame, rows+(_row(400, h-71, 88, 28, caption),)), root=ROOT)
                self.assertFalse(bad and "战利品入口" in bad.controls)
            occluded = bind_capture(frame.copy(), overlay=(320, h-84, 440, h-30))
            hidden = daily_gallery(Observation(3, .6, occluded, rows), root=ROOT)
            self.assertFalse(hidden and "战利品入口" in hidden.controls)

    def test_confirmed_slot_bodies_once_each_before_sweep(self):
        frame = np.full((720, 1280, 3), 73, np.uint8)
        rows = [_row(1100, 195, 112, 30, "精选奖励"), _row(48, 211, 117, 37, "其他赛事"),
                _row(105, 640, 70, 34, "进入")]
        for i, x in enumerate((300, 500, 700)):
            rows.append(_row(x, 480, 116, 26, "02天01小时"))
            frame[525:614, x:x+150] = (45, 62+65*i, 120)
        obs = Observation(1, 0., frame, tuple(rows))
        with patch("ma9_agent.engine.loot_pages._art_preview", return_value=None):
            read = daily_gallery(obs, root=ROOT)
            self.assertNotIn("战利品入口", read.controls)
            run = NS(memo=LootRound(None), inputs=0, streak=3, purse=Mock())
            seen = NS(obs=obs, facts=read.facts, read=read)
            visited = []
            for _ in range(3):
                press = at_daily_gallery(run, seen)
                self.assertIsInstance(press, Press)
                self.assertNotIn(press.control, visited)
                self.assertTrue(press.control.startswith("预览赛事卡"))
                self.assertLess(read.controls[press.control].point[1], 620)
                visited.append(press.control)
                press.on_dispatch({}, True)
            self.assertEqual(at_daily_gallery(run, seen), Go("gallery_seek"))
            for cue in ("确认购买", "充值", "$5"):
                blocked = daily_gallery(Observation(2, 1., frame, tuple(rows+[_row(300, 290, 93, 35, cue)])), root=ROOT)
                self.assertFalse(blocked and any(k.startswith("预览赛事卡") for k in blocked.controls))

    def test_no_gallery_and_no_card_when_only_a_countdown_is_visible(self):
        frame = np.full((720, 1280, 3), 95, np.uint8)
        rows = tuple(_row(x, 482, 116, 26, "02天01小时") for x in (300, 500, 700))
        self.assertIsNone(daily_gallery(Observation(1, 0., frame, rows), root=ROOT))

    def test_timer_ink_recovers_missing_clock_text_but_never_the_active_card_or_button(self):
        for left, right in ((0, 80), (80, 80), (80, 0)):
            frame = np.full((720, 1600, 3), 47, np.uint8)
            frame[:, :left] = 0
            if right:
                frame[:, -right:] = 0
            rows = [_row(1300, 210, 105, 30, "精选奖励"), _row(278, 640, 62, 31, "进入"),
                    _row(684, 642, 56, 30, "领取")]
            for x in (220, 420, 620, 820):
                frame[482:510, x:x+122] = (67, 0, 235)
                frame[489:503, x+14:x+21] = 249
            frame[540:610, 450:548] = (206, 90, 45)
            obs = Observation(1, 0., frame, tuple(rows))
            with patch("ma9_agent.engine.loot_pages._art_preview", return_value=None):
                read = daily_gallery(obs, root=ROOT)
            points = [c.point for k, c in read.controls.items() if k.startswith("预览赛事卡")]
            self.assertEqual(points, [(501, 575), (901, 575)])
            self.assertNotIn("战利品入口", read.controls)


def _hunt_gallery(split):
    frame = guide().frame
    frame[305:445] = 40
    frame[:50] = 125
    rows = [label("巅峰赛事：NISSAN", (84, 197, 399, 45)), label("GTR-50", (458, 200, 162, 43)),
            label("Italdesign", (80, 242, 227, 56)), label("自动领取未激活", (1064, 158, 180, 31)),
            label("精选奖励", (1143, 216, 98, 31)), label("寻车竞赛", (87, 300, 108, 34)),
            label("规则：使用在寻车赛事中收集的车辆比赛，参加", (85, 328, 494, 36)),
            label("挑战赢取丰厚奖", (563, 332, 235, 29)), label("励！", (88, 360, 41, 31)),
            label("进入", (390, 645, 56, 31)), label("09小时07分", (535, 483, 116, 26)),
            label("02天03小时", (720, 482, 116, 26))]
    if split:
        rows.extend([label(REWARD[:split], (85, 385, 286, 36)), label(REWARD[split:]+"。", (368, 387, 189, 32))])
    else:
        rows.append(label(REWARD+"。", (85, 385, 472, 36)))
    return frame, rows


class GalleryCaptionTests(unittest.TestCase):
    def read(self, frame, rows, text=REWARD):
        cat = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT,
                                            read_line=lambda f, roi, **kw: [label(text, roi)])
        return cat.read(Observation(1, 0., frame, tuple(rows)))

    def test_status_above_featured_and_split_ocr_only_allow_other_previews(self):
        for split in (0, 11, -1):
            frame, rows = _hunt_gallery(split)
            seen = self.read(frame, rows)
            self.assertEqual(seen.page, "daily_gallery")
            self.assertEqual((seen.raw.level, seen.risk.level), (Risk.NOUN, Risk.CLEAR))
            self.assertTrue(can_scroll_gallery(seen, None))
            self.assertNotIn("战利品入口", seen.read.controls)
            self.assertNotIn("发车", seen.read.controls)
            gateway = Gateway(None, self.fail, None)
            gateway.tracker.push(seen)
            self.assertIs(gateway.review("预览赛事卡0", Effect.OPEN).verdict, Verdict.SENT)
            self.assertIsNot(gateway.review("预览赛事卡0", Effect.START_RACE).verdict, Verdict.SENT)

    def test_distant_caption_cannot_hide_previews_but_payment_and_relogin_do(self):
        frame, rows = _hunt_gallery(11)
        for cue in ("¥10", "确认", "蓝币", "广告", "继续购买", "取消", "付费", "充值", "售 价", "重新登录", ""):
            with self.subTest(cue=cue):
                extra = [label(cue, (663, 330, 85, 28), .01)] if cue else []
                seen = self.read(frame, rows + extra, text=REWARD if cue else REWARD+"50")
                self.assertEqual(can_scroll_gallery(seen, None), cue in {"", "蓝币", "广告"})
                offered = bool(seen.read and any(k.startswith("预览赛事卡") for k in seen.read.controls))
                self.assertEqual(offered, cue in {"", "蓝币", "广告"})
