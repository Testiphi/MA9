"""Recognition-only checks for navigation evidence and shared popup controls."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

import cv2
import numpy as np

from ma9_agent import daily_event_screen as events
from ma9_agent.common_popups import classify_common_popup, dismiss_common_popups, PopupActionKind
from ma9_agent.daily_loot import solo_headers
from ma9_agent.nav_index import identify_screen, NavGraph
from ma9_agent.navigation import route
from ma9_agent.popup_vision import modal_close_evidence, season_welcome_notice
from ma9_agent.reward_controls import reward_control
from ma9_agent.screen_evidence import merged
from ma9_agent.startup import JoinRace
from ma9_agent.td_hud_reader import is_race_hud_alive
from ma9_agent.viewport import full_frame_roi, template_scales

from popup_fixtures import paint_close
from test_common_popups import _FakeController
from test_nav_geometry import arrows, image, missions, word

ROOT = Path(__file__).resolve().parents[2]
SIZES = ((1280, 720), (1280, 802), (1280, 960), (1600, 720), (1800, 720))


def notice(width=1280, height=720):
    f = image(width, height)
    dx, dy = (width-1280)//2, (height-720)//2
    rows = [word(label, dx+x, dy+y) for label, x, y in (
        ("欢迎来到", 639, 156), ("新的赛季", 639, 211), ("稍后查看", 323, 526), ("立刻查看!", 951, 526))]
    f[dy+500:dy+550, dx+211:dx+434] = 255
    f[dy+500:dy+550, dx+840:dx+1061] = (15, 216, 234)
    return f, rows


def dismiss(first, rows, second, after, *, reuse=False):
    ctrl = _FakeController()
    context = SimpleNamespace(tasker=SimpleNamespace(controller=ctrl))
    frames = iter([first, second])
    reads = iter([rows, after])

    def capture(_):
        f = next(frames)
        if reuse:
            first[:] = f
            return first
        return f

    def ocr(_, f, roi):
        assert roi == full_frame_roi(f)
        return next(reads)

    out = dismiss_common_popups(context, max_rounds=1, stop_on_spend=True, capture_fn=capture,
                                ocr_fn=ocr, sleep=lambda _: None)
    return ctrl.clicks, out


class NavigationSurfaceTests(TestCase):
    def assert_inert(self, frame, rows, page):
        obs = identify_screen(frame, rows, root=ROOT)
        self.assertEqual(obs.node_id, page)
        self.assertIsNone(obs.modal_close_x)
        self.assertFalse(obs.anchors)
        self.assertIsNone(NavGraph().plan_route(obs, "home.daily"))
        self.assertIsNone(reward_control(frame, rows, obs, allow_pack=True))

    def test_hidden_result_can_block_navigation_but_cannot_authorize_a_receipt(self):
        for w, h in SIZES:
            with self.subTest(size=(w, h)):
                f = image(w, h)
                rows = [word("排名", 119, 171), word("车名", w//2-40, 171), word("时间", w-190, 171),
                        word("你的用时00:31:475", 338, 119), word("继续", w-224, h-69)]
                self.assert_inert(f, rows, "race.result")
                self.assertEqual(solo_headers(merged(rows)), (False, False))
                self.assertIsNone(JoinRace(None, ROOT, "stop", None, {}).solo_receipt(f, rows, set()))
                self.assertNotEqual(identify_screen(f, rows[1:]).node_id, "race.result")

    def test_no_close_or_reward_on_multiplier_with_or_without_overlay(self):
        for w, h in SIZES:
            f = image(w, h)
            paint_close(f, w-98, 105)
            rows = [word("你的用时", 317, 119), word("总金币", 120, h-225), word("三倍", 560, 220),
                    word("观看广告", w-202, h-182), word("错失机会", w-245, h-70)]
            for header in ([], [word("比赛奖励", 363, 78)]):
                self.assert_inert(f, rows+header, "race.rewards")
                self.assertFalse((popup := classify_common_popup(rows+header, frame=f)) and popup.target)

    def test_rim_only_does_not_turn_mission_art_into_a_race(self):
        from ma9_agent.td_hud_reader import _MM_PLAYER_X_720P, _MM_PLAYER_Y_720P, _MM_RIM6_720P
        f = image(1280)
        for dx, dy in _MM_RIM6_720P:
            f[_MM_PLAYER_Y_720P+dy, _MM_PLAYER_X_720P+dx] = (45, 0, 220)
        self.assertTrue(is_race_hud_alive(f).alive)
        self.assertNotEqual(identify_screen(f, missions()).node_id, "race.active")
        f[53, [51, 71]] = 245
        self.assert_inert(f, missions(), "race.active")

    def test_expanded_console_preempts_background_actions_but_not_account_conflict(self):
        f = image(1280, 802)
        rows = missions()+[word(k, 348, 201+35*i) for i,k in enumerate(("MA9","任务","日志","开始执行"))]
        self.assert_inert(f, rows, "unknown")
        rows += [word("并行存取行为", 450, 305), word("该账号从另一台设备登录", 435, 403)]
        self.assert_inert(f, rows, "modal.account_conflict")

    def test_cup_requires_rules_ticket_and_one_bottom_right_race_label(self):
        source = events.image_folder(ROOT)/"daily_events"
        with TemporaryDirectory() as temp:
            mobile = Path(temp)/"bundle"
            target = mobile/"resource/image"
            (target/"daily_events").mkdir(parents=True)
            (target/"daily_loot").mkdir()
            shutil.copyfile(source/"tickets.png", target/"daily_events/tickets.png")
            files = sorted(mobile.rglob("*"))
            for w,h in SIZES:
                for scale in template_scales(h):
                    with self.subTest(size=(w,h), scale=scale):
                        f = image(w,h)
                        arrows(f,0,w)
                        ticket = events._scaled_template(source, "tickets", scale)
                        th,tw = ticket.shape[:2]
                        x,y = w-186-tw//2,109-th//2
                        f[y:y+th,x:x+tw] = ticket
                        rows = [word("D级杯", 113, 147), word("单人奖励", w-205, 199),
                                word("比赛", w-185, h-58)]
                        self.assertEqual(events.solo_hub_button(f,rows,merged(rows),"D"), (w-185,h-58))
                        for bundle in (ROOT,mobile):
                            obs = identify_screen(f,rows,root=bundle,vehicles=())
                            self.assertEqual(obs.node_id,"daily.event_hub")
                            self.assertFalse(any("race" in name for name in obs.anchors))
                        for bad in (rows[:-1],rows+[rows[-1]],rows+[word("购买商品包",300,215)]):
                            self.assertNotEqual(identify_screen(f,bad,root=mobile,vehicles=()).node_id,"daily.event_hub")
                        f[y:y+th,x:x+tw] = 35
                        self.assertNotEqual(identify_screen(f,rows,root=mobile,vehicles=()).node_id,"daily.event_hub")
            self.assertEqual(sorted(mobile.rglob("*")),files)

    def test_invalid_button_evidence_never_breaks_a_tie(self):
        frame = image(1280,802)
        rect = (943,700,1210,790)
        row = word("比赛",1090,745)
        for bad in [dict(row,box=b) for b in ([1090,745,0,18],[1080,733,28,-1],None,
                    [1090,737,20,90], ["x",745,20,8], [1090,745,20])]+[
                dict(row,confidence=float("nan")),dict(row,confidence=True),dict(row,confidence=1.5)]:
            self.assertIsNone(events.button([row,bad],"比赛",rect,frame=frame))


class SharedPopupControlTests(TestCase):
    def test_only_the_real_left_button_can_defer_a_welcome_notice(self):
        for w,h in SIZES:
            with self.subTest(size=(w,h)):
                f,rows = notice(w,h)
                target = (323+(w-1280)//2,526+(h-720)//2)
                self.assertEqual(season_welcome_notice(f,rows), (target,"新的赛季"))
                self.assertEqual(season_welcome_notice(f[:,:,::-1],rows,bgr=False), (target,"新的赛季"))
                obs = identify_screen(f,rows)
                self.assertEqual(obs.node_id,"modal.season_welcome")
                self.assertIsNone(NavGraph().plan_route(obs, "home.daily"))
                self.assertEqual(route(f,rows,"daily",None), ("event_unlock_later",target))
                clicks, result = dismiss(f,rows,f.copy(),rows)
                self.assertFalse(result.aborted)
                self.assertEqual(clicks,[target])

    def test_partial_unsafe_duplicate_and_misplaced_notices_do_not_use_fallback(self):
        f,rows = notice(1280,802)
        background = missions()
        bad = [rows[:-1],rows+[rows[2]],rows+[dict(rows[2],confidence=.07)],
               [rows[0],dict(rows[1],confidence=.1),*rows[2:]],rows[:2]+[dict(rows[2],box=[1024,555,94,22]),rows[3]],
               rows[:2]+[dict(rows[2],confidence=.89),rows[3]]]
        for a in bad:
            popup = classify_common_popup(a,frame=f)
            self.assertIsNotNone(popup)
            self.assertEqual(popup.action,PopupActionKind.ABORT_SAFE)
            self.assertIsNone(popup.target)
            self.assertIsNone(NavGraph().plan_route(identify_screen(f,a+background), "home.daily"))
        for warning in ("确认", "确定", "取消", "¥68", "购买", "账号授权", "广告", "蓝币", "登录"):
            extra = [word(warning,1212,764,.07)]
            with self.subTest(warning=warning):
                self.assertFalse(season_welcome_notice(f, rows+extra)[0])
                self.assertFalse(dismiss(f, rows, f.copy(), rows+extra)[0])

    def test_recheck_stops_on_layout_title_or_pixel_change_and_borrowed_buffer(self):
        f,rows = notice()
        unlabeled = f.copy()
        unlabeled[506:546,235:411] = (20,209,250)
        after = f.copy()
        # The defer button still passes the colour test but the centre is moving.
        after[515:537,311:335] = 42
        self.assertTrue(season_welcome_notice(after,rows)[0])
        for second,words in [(after,rows),(unlabeled,rows),notice(1280,802),
                             (f,[rows[0],word("另一赛季",639,211),*rows[2:]])]:
            clicks,result = dismiss(f.copy(),rows,second,words)
            self.assertTrue(result.aborted)
            self.assertEqual(clicks,[])
        self.assertFalse(dismiss(f.copy(),rows,after,rows,reuse=True)[0])

    def test_true_cross_is_unique_and_must_not_be_a_tile_plus_or_question_mark(self):
        for w,h in SIZES:
            x,y = w-141,153+(h-720)//2
            for glyph in ("X","?","solid","+","/","two"):
                f = image(w,h)
                paint_close(f,x,y,size=48,glyph=glyph in ("X","two"))
                if glyph in ("?","+","/"):
                    cv2.putText(f,glyph,(x-13,y+12),cv2.FONT_HERSHEY_SIMPLEX,1.,(249,249,249),3)
                if glyph == "two":
                    paint_close(f,x-80,y+76)
                with self.subTest(size=(w,h),glyph=glyph):
                    e = modal_close_evidence(f)
                    self.assertTrue(e.candidate)
                    self.assertEqual(e,modal_close_evidence(f[:,:,::-1],bgr=False))
                    self.assertEqual(e.point is not None,glyph=="X")
                    dx,dy = (w-1280)//2,(h-720)//2
                    popup = classify_common_popup([word("购买",546+dx,230+dy),
                                                   word("消耗蓝币",544+dx,344+dy)],frame=f)
                    if h == 960:
                        off_panel = classify_common_popup([word("购买",546,230),
                                                           word("消耗蓝币",544,344)],frame=f)
                        self.assertIsNone(off_panel.target)
                        self.assertEqual(off_panel.action,PopupActionKind.ABORT_SAFE)
                    self.assertEqual(popup.target,e.point)
                    if not e.point:
                        self.assertEqual(popup.action,PopupActionKind.ABORT_SAFE)

    def test_partial_edge_box_uses_only_matching_pixels_and_preserves_candidate_zone(self):
        for w,h in SIZES:
            f = image(w,h)
            x = w-114
            paint_close(f,x,84,size=54)
            evidence = modal_close_evidence(f)
            self.assertTrue(evidence.candidate)
            self.assertIsNotNone(evidence.point)
            self.assertGreaterEqual(evidence.point[1],73)
            wrong = image(w,h)
            paint_close(wrong,x,68,size=54)
            self.assertIsNone(modal_close_evidence(wrong).point)

    def test_generic_close_requires_stationary_x_and_clean_second_screen(self):
        f = image(1280)
        paint_close(f,1090,202)
        rows = [word("公告",589,239)]
        popup = classify_common_popup(rows,frame=f)
        self.assertEqual(dismiss(f,rows,f.copy(),rows)[0],[popup.target])
        other = image(1280)
        paint_close(other,1094,202)
        for fresh,words in ((other,rows),(image(1280),rows),(f,rows+[word("￥6",101,671,.1)]),
                            (f,[word("卡包内容",352,100)]),(f,[word("该账号从另一台设备登录",443,235)])):
            self.assertFalse(dismiss(f,rows,fresh,words)[0])

    def test_welcome_and_hazard_cannot_substitute_static_cross(self):
        for label in ("欢迎来到擂台赛","危险度已满"):
            popup = classify_common_popup([word(label,612,274)],frame=image(1280))
            self.assertEqual(popup.action,PopupActionKind.ABORT_SAFE)
            self.assertIsNone(popup.target)
