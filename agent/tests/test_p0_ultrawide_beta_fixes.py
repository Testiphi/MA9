"""Offline regressions for rotating phones and cutout-shifted 20:9 controls."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import navigation
from ma9_agent.engine.car_picker import GarageScrollDriver
from ma9_agent.engine.chart import Fail, Go, Wait
from ma9_agent.engine.evidence import Control, Observation, PageCatalog, PageRead, Sighting, assess_risk
from ma9_agent.engine.fuel_fast_forward import handle_fuel_fast_forward
from ma9_agent.engine.gallery_navigation import GallerySweep
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.loot_flow import LootRound, at_daily_gallery, at_loot_approach_menu, seek_gallery
from ma9_agent.engine.loot_pages import daily_gallery
from ma9_agent.engine.menu_evidence import button_risk, navigation_modal
from ma9_agent.engine.observer import Observer
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.mp_event_screen import Event, read_event_lobby
from ma9_agent.nav_index import NavExplorer, ScreenObservation, control_allowed, identify_screen
from ma9_agent.popup_vision import is_modal_top_bar_dimmed
from ma9_agent.reward_controls import reward_control
from ma9_agent.screen_evidence import Evidence, back_arrow_point, center, home_icon_point
from ma9_agent.viewport import ViewportLayout, bind_capture, capture_canvas

ROOT = Path(__file__).resolve().parents[2]


def word(text, x, y, width=72, height=24):
    return dict(text=text, confidence=.98, box=[x-width//2, y-height//2, width, height])


def phone(width=1600, inset=59, right=0, overlay=None):
    frame = np.full((720, width, 3), (36, 23, 14), np.uint8)
    frame[12:46, 24:75] = 236
    frame[18:42, width-225:width-140] = 220
    layout = ViewportLayout.from_frame(frame, safe_inset_left=inset, safe_inset_right=right)
    return bind_capture(frame, layout=layout, overlay=overlay)


def arrow(frame, left=71):
    frame[:48, left:left+58] = 244
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+4, left+x:left+x+4] = 20


class CaptureTests(TestCase):
    def test_right_half_and_explicit_bounds(self):
        box = [1360, 634, 80, 34]
        self.assertEqual(center(box), (1400., 651.))
        self.assertEqual(Evidence.read([dict(text="开始", box=box)]).words[0].point, (1400, 651))
        self.assertIsNone(center([-1, 40, 40, 32]))
        self.assertIsNone(center(box, max_width=1280))

    def test_rotation_skips_ocr_then_recovers(self):
        portrait = np.zeros((1584, 720, 3), np.uint8)
        with self.assertRaises(ValueError):
            ViewportLayout.from_frame(portrait)
        frames = iter((portrait, phone()))
        clock = Mock()
        clock.monotonic.side_effect = [1., 1.25, 2., 2.1, 2.2, 2.3, 2.4, 2.5, 2.6]
        recognize = Mock(return_value=[])
        observer = Observer(lambda: capture_canvas(next(frames))[0], recognize, PageCatalog([]), clock, lambda: False)
        shot = observer.glance()
        self.assertEqual((shot.seq, shot.done, shot.complete, observer.capture_ms), (1, 1.25, False, 250))
        self.assertIsNone(observer.read(shot).page)
        recognize.assert_not_called()
        self.assertTrue(observer.look().complete)
        recognize.assert_called_once()
        port = Mock()
        port.capture.return_value = portrait
        frame, rows, obs = NavExplorer(port, ROOT).observe()
        self.assertEqual((frame.shape, rows, obs.node_id), ((720, 1280, 3), [], "unknown"))
        port.ocr.assert_not_called()

    def test_dark_samples_need_bright_controls_on_both_sides(self):
        frame = phone(1570, 81)
        self.assertLess(frame[29, 119].max(), 105)
        self.assertFalse(is_modal_top_bar_dimmed(frame))
        frame[:60] = 72
        self.assertTrue(is_modal_top_bar_dimmed(frame))
        self.assertTrue(is_modal_top_bar_dimmed(phone(1570, 81, overlay=(20, 8, 80, 50))))


class GalleryTests(TestCase):
    def test_sparse_menu_recovers_or_reapproaches(self):
        host = Mock()
        shot = Observation(1, 0., phone(1570, 80))
        menu = Sighting(shot, "menu")
        sweep = GallerySweep()
        host.gateway.look.return_value = Sighting(shot, "daily_gallery")
        with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", return_value=True) as swipe, \
                patch("ma9_agent.engine.gallery_navigation.settled_frame", return_value=None):
            self.assertTrue(sweep.scroll(host, menu, 480))
            swipe.assert_called_once()
            host.gateway.look.assert_called_once_with(force_full=True)
            host.clock.sleep.assert_called_once_with(.35)
            host.gateway.look.side_effect = [menu, Sighting(shot)]
            self.assertFalse(sweep.scroll(host, menu, 480))
            self.assertEqual(sweep.blocked, "gallery_left")
            swipe.assert_called_once()
        port = NS(seek_gallery=lambda: False, last_error_facts={"phase": sweep.blocked})
        run = NS(memo=LootRound(port, gallery_since=0.), streak=2)
        self.assertEqual(seek_gallery(run), Go("approach"))
        self.assertEqual(at_loot_approach_menu(self.fail)(run, menu), Wait("confirm_left_gallery"))
        for phase in ("gallery_risk", "gallery_input_unconfirmed"):
            port.last_error_facts["phase"] = phase
            self.assertEqual(seek_gallery(run), Fail(Fault.HOST, phase))

    def test_entry_wins_and_preview_retries_are_bounded(self):
        run = NS(memo=LootRound(NS()), clock=Mock(), streak=1, watched=0.)
        run.clock.monotonic.return_value = 1.
        card = Control("每日车辆战利品", (630, 560))
        view = NS(read=PageRead(controls={"战利品卡片": card}), facts={})
        for attempt in range(3):
            action = at_daily_gallery(run, view)
            self.assertEqual(action.control, "战利品卡片")
            self.assertEqual(run.memo.preview_retries, attempt)
            action.on_dispatch({}, False)
            run.streak = 2
            self.assertIsInstance(at_daily_gallery(run, view), Wait)
            run.streak = 3
        self.assertEqual(at_daily_gallery(run, view), Fail(Fault.HOST, "loot_selection_unconfirmed"))
        view.read = PageRead(controls={"战利品入口": Control("进入", (1400, 650))})
        self.assertEqual(at_daily_gallery(run, view).control, "战利品入口")
        self.assertFalse(run.memo.preview_uncertain)

    def test_sparse_gallery_separates_description_from_price_and_cta(self):
        frame = phone()
        arrow(frame)
        rows = (word("每日赛事", 250, 310), word("2天11小时", 410, 480, 122), word("2天12小时", 620, 480, 122))
        with patch("ma9_agent.engine.loot_pages._art_preview", return_value=(620, 575)):
            for text, y, allowed in (("奖励蓝币", 350, True), ("购买通行证", 360, True),
                                     ("蓝币", 350, True), ("购买", 350, True), ("购买蓝币", 350, True),
                                     ("蓝币", 510, True), ("确认购买", 350, False), ("¥30", 330, True),
                                     ("购买30蓝币", 360, True), ("充值", 360, True)):
                obs = Observation(1, 0., frame, (*rows, word(text, 405, y)))
                page = daily_gallery(obs, root=ROOT)
                self.assertIsNotNone(page, text)
                self.assertEqual("战利品卡片" in page.controls, allowed, text)
                self.assertNotIn("战利品入口", page.controls)


class GarageTests(TestCase):
    def test_badges_permit_scrolling_only(self):
        driver = GarageScrollDriver(Mock(), Mock(), self.fail)
        for label in ("解锁", "升星", "购买", "¥30", "购买商品包", "确认购买", "充值", "支付方式"):
            for kind in ("bright", "dim", "two_buttons", "modal"):
                frame = phone()
                if kind in ("dim", "modal"):
                    frame[:60] = 65
                if kind in ("two_buttons", "modal"):
                    frame[480:543, 410:690] = 247
                    frame[480:543, 895:1175] = (14, 233, 173)
                obs = Observation(1, .1, frame, (word(label, 330, 354),))
                seen = Sighting(obs, "loot_garage", risk=assess_risk(obs.rows, frame))
                if kind != "modal" and label not in ("确认购买", "支付方式"):
                    driver._validate_sighting(seen)
                    if kind == "bright" and label in ("解锁", "升星", "购买"):
                        self.assertFalse(navigation_modal(obs))
                        self.assertTrue(button_risk(obs, (330, 354)))
                else:
                    with self.assertRaises(FaultError, msg=(label, kind)) as caught:
                        driver._validate_sighting(seen)
                    self.assertEqual(caught.exception.fault, Fault.SPENDING)

    def test_fuel_close_only(self):
        host = Mock(root=ROOT)
        run = NS(memo=LootRound(NS()))
        frame = phone()
        frame[:60] = 65
        with patch("ma9_agent.engine.fuel_fast_forward._panel", return_value=None):
            for extra in ("票券", "补票", "活动票", "充值", "支付", "¥30", ""):
                shot = Observation(1, 0., frame, (word("快进!", 800, 210), word("购买1燃油"+extra, 800, 460)))
                seen = Sighting(shot, "purchase", PageRead(controls={"X": Control("X", (1240, 210))}))
                result = handle_fuel_fast_forward(host, run, None, seen)
                self.assertEqual(result, None if extra else "skip")
            host.gateway.press.assert_called_once_with("X", Effect.DISMISS)

    def test_shifted_back_and_scaled_house_route_to_measured_points(self):
        frame = phone()
        frame[:60] = 196
        self.assertIsNone(back_arrow_point(frame))
        arrow(frame)
        self.assertEqual(back_arrow_point(frame), (111, 30))
        rows = [word("最大速度", 380, 270)]
        self.assertEqual(navigation.route(frame, rows, "classic", None), ("back_list", (111, 30)))
        home = navigation.navigation_template(ROOT)
        self.assertIsNone(home_icon_point(frame, home))
        scaled = cv2.resize(home, (round(47*1.18), round(46*1.18)))
        frame[5:5+scaled.shape[0], 1435:1435+scaled.shape[1]] = scaled
        point = home_icon_point(frame, home)
        self.assertIsNotNone(point)
        self.assertAlmostEqual(point[0], 1462, delta=1)
        self.assertEqual(navigation.route(frame, rows, "classic", home), ("home", point))


class MultiplayerTests(TestCase):
    def test_cutout_lobbies_and_first_trial_contradictions(self):
        frame = phone(1560, 60, 35)
        for event in (Event.WEEKEND, Event.TRIAL):
            trial = event is Event.TRIAL
            rows = [word("结束倒计时：04天13小时", 273, 100), word("试驾挑战！" if trial else "周末对决", 230, 157),
                    word("大师系列赛" if trial else "周末系列赛", 232, 252), word("系列赛分数", 468, 632),
                    word("排行榜", 120, 690), word("里程碑", 495, 690), word("奖励", 900, 690),
                    word("开始", 1200, 690)]
            if trial:
                rows.append(word("从这个联赛", 260, 394))
            lobby = read_event_lobby(rows, frame, event)
            self.assertIsNotNone(lobby, event)
            self.assertEqual(lobby.unranked, trial)
        for extra in (word("7", 222, 555), word("1300", 264, 345), word("30", 470, 555)):
            self.assertIsNone(read_event_lobby([*rows, extra], frame, Event.TRIAL))

    def test_hub_coverage_and_union_budget(self):
        for width, inset in ((1586, 76), (1560, 60), (1570, 81), (1600, 59)):
            frame = phone(width, inset)
            rois = DEFAULT_ROI_PROVIDER.rois_for("hub", frame)
            self.assertTrue(any(t <= 660 and b == 708 for _, t, _, b in rois))
            for x in (345, 675, 1005):
                self.assertTrue(any(l <= x <= r and t <= 365 and b >= 510 for l, t, r, b in rois))
            self.assertTrue(any(l <= 1335 <= r and t <= 400 and b >= 445 for l, t, r, b in rois))
            self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio("hub", frame), .65)


class RewardTests(TestCase):
    def test_right_edge_anchors(self):
        frame = phone()
        tabs = [word(s, x, 665) for s, x in (("传奇通行证", 230), ("赛季", 520), ("每日", 750), ("多人", 990))]
        frame[504:556, 1310:1490] = (14, 190, 228)
        club = identify_screen(frame, tabs+[word("达成里程碑", 560, 230), word("领取", 1400, 530)])
        self.assertEqual(club.node_id, "home.club")
        self.assertEqual(club.discovered["club_milestone_point"], [1400, 530])
        daily = identify_screen(frame, tabs+[word("探索赛事", 1400, 530)])
        self.assertEqual(daily.node_id, "home.daily")
        self.assertEqual(daily.anchors["enter:daily.gallery"], [1400, 530])
        arrow(frame)
        frame[634:686, 1330:1510] = (14, 190, 228)
        track = identify_screen(frame, [word("传奇点数", 250, 190), word("全部领取", 1420, 660)])
        self.assertEqual(track.node_id, "pass.rewards")
        self.assertEqual(track.discovered["claim_all_point"], [1420, 660])

    def test_price_copy_only_allows_verified_close_and_top_bar_exit(self):
        frame = phone()
        rows = [word("购买商品包", 780, 530), word("价格", 700, 628), word("蓝币", 810, 628)]
        detail = ScreenObservation("shop.pack_detail", modal_close_x=(1320, 132))
        close = reward_control(frame, rows, detail, allow_pack=True)
        self.assertEqual((close.kind, close.point), ("close", detail.modal_close_x))
        self.assertFalse(control_allowed(frame, rows, detail.modal_close_x))
        self.assertIsNone(reward_control(frame, rows+[word("网络异常", 300, 200)], detail, allow_pack=True))
        self.assertIsNone(reward_control(phone(overlay=(1260, 90, 1360, 155)), rows, detail, allow_pack=True))
        shop = [word("限时商品包", 140, 115), word("卡牌包", 140, 260), word("货币", 140, 360),
                word("蓝币", 120, 180), word("购买商品包¥68", 1350, 530)]
        self.assertTrue(control_allowed(frame, shop, (105, 30), shop_exit=True))
        self.assertFalse(control_allowed(frame, shop+[word("蓝币", 117, 42)], (105, 30), shop_exit=True))

    def test_passive_award_needs_white_continue_and_no_payment(self):
        frame = phone()
        for prompt in ("点击任意位置继续", "点按任意位置继续", "点击任意位置跳过"):
            rows = [word(prompt, 800, 664)]
            reveal = identify_screen(frame, rows)
            self.assertEqual(reveal.node_id, "reward.reveal")
            self.assertEqual(reward_control(frame, rows, reveal).kind, "skip")
        rows = [word("获得了这些奖励", 800, 100), word("蓝币", 800, 230), word("10", 780, 450),
                word("继续", 1420, 655)]
        reveal = identify_screen(frame, rows)
        self.assertEqual(reveal.node_id, "reward.reveal")
        self.assertIsNone(reward_control(frame, rows, reveal))
        frame[625:685, 1290:1550] = 245
        self.assertEqual(reward_control(frame, rows, reveal).point, (1420, 655))
        for label in ("¥30", "30元", "确认", "购买", "价格"):
            self.assertIsNone(reward_control(frame, rows+[word(label, 340, 400)], reveal))
