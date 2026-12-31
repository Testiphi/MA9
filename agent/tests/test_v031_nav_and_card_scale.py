"""Offline timing, directional hints and measured fuel strips."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from engine_kit import VirtualClock
from ma9_agent import daily_event_screen as screen, mp_hub, n74, navigation
from ma9_agent.engine import gallery_navigation as gallery
from ma9_agent.engine.daily_event_host import DailyEventHost
from ma9_agent.engine.evidence import Control, Observation, Sighting
from ma9_agent.viewport import layout_of_frame


def word(text, x, y):
    return dict(text=text, confidence=.99, box=[x-20, y-10, 40, 20])


class GalleryTests(TestCase):
    def view(self, seq, *labels):
        frame = np.full((720, 1280, 3), 115, np.uint8)
        obs = Observation(seq, seq, frame, tuple(word(t, x, 560) for t, x in labels))
        return Sighting(obs, "daily_gallery")

    def test_shared_direction_reset_boundary_and_independent_session(self):
        context = SimpleNamespace()
        host = Mock(context=context)
        sweep = gallery.GallerySweep()
        sweep.observe(host, self.view(1, ("每日车辆战利品", 200), ("D级杯", 1000)))
        sweep.observe(host, self.view(2, ("D级杯", 200), ("条件赛事", 600), ("寻车赛事", 1080)))
        sweep.reset()
        left = self.view(3, ("每日车辆战利品", 200))
        right = self.view(4, ("寻车赛事", 1080))
        far = self.view(5, ("寻车赛事", 420))
        for target, view, expected in (("hunt", left, 1), ("condition", left, 1), ("loot", right, -1), ("D", far, -1)):
            other = gallery.GallerySweep(direction=-expected, targets=(target,))
            other.observe(host, view)
            with patch.object(gallery, "swipe_veto", return_value=None), patch.object(
                    gallery, "swipe_canvas", return_value=False) as swipe:
                other.scroll(Mock(context=context), view, 520)
                _, a, b, _ = swipe.call_args.args
                self.assertGreater((a[0]-b[0])*expected, 0)
            other.reset()
            other.edges, other.direction = 1, -expected
            other.observe(host, view)
            self.assertEqual(other.direction, -expected)
        sweep.direction = 1
        isolated = SimpleNamespace()
        sweep.observe(Mock(context=isolated), right)
        self.assertIsNot(isolated._gallery_order, context._gallery_order)
        self.assertEqual(sweep.direction, -1)  # Known hunt is to the right of loot.

    def test_confirmed_card_keeps_recheck(self):
        port = Mock(hunt_session=None)
        ctrl = Control("进入", (500, 650))
        port.host.gateway.look.return_value = self.view(1)
        port._match_gallery_entry.return_value = ctrl
        with patch.object(gallery, "gallery_purchase_button", return_value=False):
            self.assertTrue(DailyEventHost._tap_confirmed_gallery_entry(port, ctrl))
        port.host.gateway.look.assert_called_once_with(force_ocr=True, force_full=True)
        self.assertEqual([c.args[0] for c in port.host.clock.sleep.call_args_list], [.25, .55])


class TimingTests(TestCase):
    def test_ordinary_navigation_and_glint(self):
        frame = np.full((720, 1280, 3), 110, np.uint8)
        for goal, glint, settle in (("daily", True, False), ("classic", False, False), ("classic", True, True)):
            guard = Mock()
            guard.capture.return_value = frame
            steps = [("back_list", (50, 40))]*3 + [("ready", "hub")]*2
            with patch.object(navigation, "DailyGuard", return_value=guard), patch.object(
                    navigation, "route", side_effect=steps), patch.object(mp_hub, "_hub_sweep", return_value=glint), patch.object(
                    mp_hub, "settled_hub_capture", return_value=frame) as settled:
                self.assertTrue(navigation.recover_navigation(SimpleNamespace(), Path.cwd(), goal,
                                                             capture=lambda _: frame, ocr=lambda *_: []))
            self.assertEqual(settled.called, settle)
            guard.wait.assert_any_call(.7)
            guard.tap.assert_called_once()

    def test_prize_poll_ends_only_on_clean_stage(self):
        for restored, danger, expected in ((0, None, 1.5), (2.4, None, 2.5), (0, "价格", 7), (8, None, 7)):
            clock, season = VirtualClock(), Mock()
            season.condition_page.side_effect = lambda: clock.now >= restored
            with patch.object(n74.time, "monotonic", clock.monotonic), patch.object(
                    n74, "guard_reason", return_value=danger), patch("ma9_agent.mp_control.wait_or_stop",
                    side_effect=lambda _, seconds: clock.sleep(seconds)):
                n74.Season.passive_wait(season, 7, until_stage=True)
            self.assertEqual(clock.now, expected)
            season.tap.assert_not_called()


class FuelTests(TestCase):
    def test_card_edges_drive_geometry(self):
        for height, h in ((720, 227), (800, 245), (960, 286)):
            for nominal in (44, 45, 77, 78):
                frame = np.zeros((height, 1280, 3), np.uint8)
                layout, scale, rows = layout_of_frame(frame), h/227, []
                for ref, offset in ((195, 194), (432, 200)):
                    top = round(layout.y_to_canvas(ref, "center")) - (h-227 if ref == 195 else 0)
                    frame[top:top+h, 100:100+2*h] = 105
                    y = top + round(offset*scale)
                    frame[y:y+round(14*scale), 110:110+round(nominal*scale)] = (20, 230, 150)
                    rows.extend([word("CAR", 110+round(380*scale), y-round(30*scale)),
                                 word("免费试驾", 160, y-round(170*scale))])
                cards = screen.fueled_cards(frame, rows)
                self.assertEqual(len(cards), 2 if 45 <= nominal <= 77 else 0, (height, nominal))
                self.assertTrue(all(c.trial and c.title == "CAR" and c.x == 110+round(130*scale) for c in cards))
