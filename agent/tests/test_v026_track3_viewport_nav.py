"""Offline Track 3 geometry, spend checks and foreground handoff."""
from pathlib import Path
import os
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ma9_agent import nav_index as nav
from ma9_agent.engine import menu_evidence
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.free_rewards import FreeRewardsSession
from ma9_agent.viewport import (
    ViewportLayout, bind_capture, capture_canvas, captured_layout, layout_of_frame, snapshot_canvas,
)


ROOT = Path(__file__).resolve().parents[2]
GOALS, SHOP = "missions.daily_goals", "shop.packs"


def word(text, x, y, width=48):
    return dict(text=text, confidence=.99, box=[x-width//2, y-10, width, 20])


class ViewportTests(unittest.TestCase):
    def test_gray_requires_uniform_fill_ending_at_reported_inset(self):
        frame = np.full((720, 1600, 3), (80, 35, 20), np.uint8)
        frame[:, :90] = frame[:, -72:] = 42
        layout = ViewportLayout.from_frame(frame, safe_inset_left=90, safe_inset_right=72)
        self.assertEqual((layout.active_left, layout.active_right), (90, 1528))
        frame[300, 60] = 90
        layout = ViewportLayout.from_frame(frame, safe_inset_left=90, safe_inset_right=60)
        self.assertEqual((layout.active_left, layout.active_right), (0, 1600))
        self.assertEqual((layout.safe_inset_left, layout.safe_inset_right), (90, 60))

    def test_capture_and_inverse(self):
        for w, h, bar, os_left, residual in (
            (1280, 720, 0, 0, 0), (1280, 802, 0, 0, 0), (1600, 720, 0, 0, 0),
            (1600, 720, 0, 59, 59), (1570, 720, 0, 81, 81),
            (1600, 720, 136, 136, 0), (1600, 720, 40, 80, 40), (1600, 720, 80, 40, 0),
        ):
            with self.subTest(width=w, height=h, bar=bar, inset=os_left):
                frame = np.full((h, w, 3), 40, np.uint8)
                frame[:, :bar] = 0
                layout = ViewportLayout.from_frame(frame, safe_inset_left=os_left)
                self.assertEqual(layout, ViewportLayout(w, h, w, h, bar, w, os_left))
                self.assertEqual((layout.active_left, layout.safe_inset_left), (bar, residual))
                bind_capture(frame, layout=layout)
                self.assertIs(layout_of_frame(frame), layout)
                self.assertIs(captured_layout(frame, 0, 0), layout)
                self.assertEqual(layout_of_frame(snapshot_canvas(frame)), layout)
                start = bar + residual
                self.assertEqual(layout.point_to_canvas((40, 30)), (start+40, 30))
                self.assertEqual(layout.x_from_canvas(start+40), 40)
                self.assertEqual(layout.bounds_ltrb_to_canvas((5, 6, 45, 32)), (start+5, 6, start+45, 32))
                self.assertEqual(layout.roi_xywh_to_canvas((5, 6, 40, 26)), (start+5, 6, 40, 26))
                if bar == 136:
                    self.assertEqual(layout.x_to_canvas(40, "left"), 176)
                    blue, coins = DEFAULT_ROI_PROVIDER.rois_for("home", frame)[:2]
                    self.assertEqual(blue, (868, 10, 1056, 56))
                    self.assertEqual(coins, (1085, 10, 1289, 56))

    def test_resizing_with_two_margins_retains_residual_once(self):
        raw = np.full((1440, 3200, 3), 90, np.uint8)
        raw[:, :80] = raw[:, -120:] = 0
        for right in (30, 60, 90):
            frame, layout = capture_canvas(raw, safe_inset_left=80, safe_inset_right=right)
            for view in (layout, layout_of_frame(frame), layout_of_frame(snapshot_canvas(frame))):
                self.assertEqual((view.active_left, view.active_right), (40, 1540))
                self.assertEqual((view.safe_inset_left, view.safe_inset_right), (40, max(0, right-60)))
                self.assertEqual(view.x_to_canvas(40), 120)
                edge = 1600-max(right, 60)
                self.assertEqual(view.x_to_canvas(1240, "right"), edge-40)
                self.assertEqual(view.x_from_canvas(edge-40, "right"), 1240)
            self.assertEqual(layout.point_to_raw((40, 30)), (240, 60))


def home(w=1280, h=720, inset=0):
    frame = np.full((h, w, 3), 32, np.uint8)
    frame[:58] = frame[-100:] = (120, 55, 18)
    goal = round(.35*w) if w > 1280 else 429
    shop = round(.85*w)
    frame[:58, goal-40:goal+40] = (10, 220, 248)
    frame[17:46, goal-14:goal+14] = 10
    frame[25:34, goal-8:goal+8] = 230
    rows = [word("免费包！", shop, 30), word("价格", 720, 188), word("购买", 600, 400),
            word("补充 30秒", 920, 160), word("1,234+", 840, 28)]
    rows += [word(label, round(x*w/1280), h-52) for label, x in (
        ("通行证", 150), ("赛季", 365), ("每日", 575), ("多人", 780), ("俱乐部", 980))]
    return capture_canvas(frame, safe_inset_left=inset)[0], rows, goal, shop


class NavigationTests(unittest.TestCase):
    def test_projection_and_live_two_frame_route(self):
        for w, h, safe in ((1280, 720, 0), (1280, 802, 0), (1584, 720, 0),
                           (1600, 720, 59), (1570, 720, 81)):
            frame, rows, goal, shop = home(w, h, safe)
            port = Mock(action_epoch=0)
            port.stopping.return_value = False
            port.capture.return_value = frame
            port.ocr.return_value = rows
            explorer = nav.NavExplorer(port, ROOT)
            explorer.store = Mock()
            obs = explorer.observe()[2]
            self.assertTrue(obs.is_home and obs.has_top_bar)
            for dst, point in ((SHOP, (shop, 30)), (GOALS, (goal, round(29*w/1280))),
                               ("home.club", (round(980*w/1280), h-52)),
                               ("home.pass", (round(150*w/1280), h-52))):
                with self.subTest(size=(w, h), inset=safe, dst=dst):
                    edge = explorer.graph.plan_route(obs, dst)[0]
                    port.tap.reset_mock()
                    explorer.execute_edge(edge)
                    port.tap.assert_called_once_with(*point, anchor=None, v_anchor="top")

    def test_promos_do_not_authorize_costs_or_claims(self):
        frame, rows, goal, shop = home()
        for point, kwargs in (((goal, 29), dict(top_bar=GOALS)), ((shop, 30), dict(top_bar=SHOP)),
                              ((150, 668), dict(bottom_tab=True)), ((980, 668), dict(bottom_tab=True))):
            with self.subTest(point=point):
                self.assertTrue(nav.control_allowed(frame, rows, point, **kwargs))
                self.assertFalse(nav.control_allowed(frame, rows, point))
                for danger in ("¥6", "购买", "蓝币", "30", "兑换", "价格", "广告", "领取"):
                    self.assertFalse(nav.control_allowed(frame, rows+[word(danger, *point)], point, **kwargs))
                for prompt in ("确认购买", "支付密码", "异地登录"):
                    self.assertFalse(nav.control_allowed(frame, rows+[word(prompt, 640, 360)], point, **kwargs))
                for bgr in ((240, 132, 15), (190, 108, 20)):
                    priced = frame.copy()
                    x, y = point
                    priced[y-10:y+10, x-10:x+10] = bgr
                    self.assertFalse(nav.control_allowed(priced, rows, point, **kwargs))
        self.assertFalse(nav.control_allowed(frame, rows, (980, 668), shop_grid=True))
        self.assertFalse(nav.control_allowed(frame, rows, (640, 360), top_bar=SHOP))
        self.assertFalse(nav.control_allowed(frame, rows, (640, 360), bottom_tab=True))

    def test_legacy_and_general_artwork_gate(self):
        frame, rows, _, _ = home()
        for labels in (menu_evidence._ART_TARGETS, Mock(__contains__=Mock(return_value=True))):
            with patch.object(menu_evidence, "_ART_TARGETS", labels):
                self.assertTrue(nav.control_allowed(frame, rows, (980, 668), bottom_tab=True))
                self.assertFalse(nav.control_allowed(frame, [], (980, 668), shop_grid=True))


class StartupTests(unittest.TestCase):
    def run_frames(self, samples):
        exp = Mock(floor_balances=None, total_edges_executed=0, max_total_edges=10)
        exp.stop_check.return_value = False
        exp.observe.side_effect = samples
        exp.navigate_to.return_value = nav.ScreenObservation("home.daily")
        session = FreeRewardsSession(exp, targets=("shop",))
        session.process_shop_free_packs = Mock()
        with patch("ma9_agent.webhook_notifier.RoutineSessionSnapshot.load"):
            report = session.run()
        self.assertEqual(report.skipped_targets, [])
        return session, exp, report

    def test_wait_for_game_and_stop_on_modal_or_timeout(self):
        frame, rows, _, _ = home()
        unknown = frame, [], nav.ScreenObservation("unknown")
        ready = frame, rows, nav.ScreenObservation("home.daily")
        session, exp, report = self.run_frames([unknown]*6 + [ready])
        self.assertEqual(report.status, "completed")
        self.assertEqual(exp.sleep.call_count, 6)
        session.process_shop_free_packs.assert_called_once()
        for last in ("unknown", "home.daily"):
            modal = frame, [word("确认购买", 640, 360)], nav.ScreenObservation(last)
            session, exp, report = self.run_frames([unknown, modal, ready])
            self.assertEqual(report.status, "nav_stalled")
            self.assertEqual(exp.observe.call_count, 2)
            session.process_shop_free_packs.assert_not_called()
            exp.navigate_to.assert_not_called()
        session, exp, report = self.run_frames([unknown]*100)
        self.assertEqual(report.status, "nav_stalled")
        self.assertLessEqual(sum(c.args[0] for c in exp.sleep.call_args_list), 6.0)
        exp.navigate_to.assert_not_called()


class RecordedNavigationTests(unittest.TestCase):
    def test_onnx_top_bar(self):
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("optional ONNX runtime unavailable")
        from tools.replay_android_ocr import AndroidReplayOcr, DEFAULT_MODELS
        models = Path(os.environ.get("MA9_OCR_MODELS", DEFAULT_MODELS))
        if not (models / "det.onnx").is_file():
            self.skipTest("optional Android OCR models unavailable")
        ocr = AndroidReplayOcr(models)
        recorded = ROOT.parent / "v02-integration/debug/v024"
        tablet = ROOT.parents[1] / "qa-v025-112-20261229/y700/Y1_tap_splash_loot_02_18s.png"
        mumu = tablet.parents[1] / "mumu"
        phone = Path(os.environ.get("MA9_TRACK3_PHONE", "media_1798514821397_4db73204.jpg"))
        for path, goal, shop in ((recorded / "M16home-view.jpg", 429, 1100), (tablet, 429, 1100),
                                 (phone, 560, 1340), (recorded / "M20LP4.png", 567, 1350),
                                 (mumu / "g3_home2.png", 642, 1358), (mumu / "g3_cup_hub.png", 654, 1365)):
            with self.subTest(capture=path.name):
                if not path.is_file():
                    self.skipTest("optional private capture unavailable")
                frame = capture_canvas(cv2.imdecode(np.fromfile(path, np.uint8), 1))[0]
                rows = ocr(frame)
                insets = (0, 59, 81) if frame.shape[1] > 1280 else (0,)
                for left in ((136,) if path.parent == mumu else insets):
                    view = capture_canvas(frame, safe_inset_left=left)[0]
                    obs = nav.identify_screen(view, rows, root=ROOT)
                    if path.parent == mumu:
                        layout = layout_of_frame(view)
                        self.assertEqual((layout.active_left, layout.safe_inset_left), (136, 0))
                        self.assertIsNotNone(obs.balances)
                    for dest, expected in ((GOALS, goal), (SHOP, shop)):
                        point = obs.anchors[dest]
                        self.assertLessEqual(abs(point[0]-expected), 12)
                        self.assertTrue(20 <= point[1] <= 45)
                        self.assertTrue(nav.control_allowed(view, rows, point, top_bar=dest))
                    if frame.shape[1] == 1280 or path.name == "g3_home2.png":
                        self.assertTrue(obs.is_home)
                        for dest in ("home.club", "home.pass"):
                            self.assertTrue(nav.control_allowed(view, rows, obs.anchors[dest], bottom_tab=True))
