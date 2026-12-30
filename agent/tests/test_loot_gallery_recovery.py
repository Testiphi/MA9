"""Offline coverage of a tablet gallery that becomes blocked after one swipe."""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from engine_kit import Rig
from test_gallery_ticket_review import ROOT, row, view
from test_ultrawide_cutout_loot import _stamp_template
from ma9_agent.engine.chart import Fail, Go
from ma9_agent.engine.car_picker import GarageScrollDriver
from ma9_agent.engine.evidence import Control, Risk, Sighting, assess_risk
from ma9_agent.engine.gallery_navigation import GallerySweep, can_scroll_gallery
from ma9_agent.engine.gateway import Gateway, Observer
from ma9_agent.engine.loot_flow import LootJob, LootRound, seek_gallery
from ma9_agent.engine.loot_host import LootHost
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.recovery import Fault
from ma9_agent.viewport import bind_capture


CATALOG = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
PANEL = (625, 580, 710, 744)


def tablet(overlay=PANEL, *, timer=False, dim=False, extra=()):
    shot = view(802)
    frame = bind_capture(shot.frame, overlay=overlay)
    frame[:48, :58] = 244
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y-2:y+6, x-2:x+6] = 17
    _stamp_template(frame, "navigation/home.png", 1250, 30)
    if dim:
        frame[:60] = 32
    return replace(shot, rows=(*(shot.rows if timer else shot.rows[:-1]), *extra))


def adapter(host):
    with patch.object(LootHost, "__post_init__", return_value=None):
        return LootHost(host, None)


class GalleryRecoveryTests(unittest.TestCase):
    def test_timer_swipe_then_clear_gallery_can_use_uncovered_card_bodies(self):
        seen = CATALOG.read(tablet())
        self.assertEqual((seen.page, seen.risk.level), ("daily_gallery", Risk.CLEAR))
        self.assertTrue(can_scroll_gallery(seen, None))
        host = Mock()
        # The timer fixture also includes an unconfirmed dollar amount. Never swipe through that.
        host.gateway.look.side_effect = [CATALOG.read(tablet(None, timer=True)), CATALOG.read(tablet(None)), seen]
        port = adapter(host)
        with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", return_value=True) as swipe, \
                patch("ma9_agent.engine.gallery_navigation.settled_frame", return_value=None):
            self.assertFalse(port.seek_gallery())
            self.assertEqual(port.last_error_facts["phase"], "gallery_risk")
            swipe.assert_not_called()
            self.assertTrue(port.seek_gallery())
            self.assertTrue(port.seek_gallery())
        self.assertEqual(swipe.call_count, 2)
        self.assertEqual(swipe.call_args_list[0].args[1:3], ((280, 667), (1000, 667)))
        start, end = swipe.call_args.args[1:3]
        self.assertEqual(start[1], end[1])
        self.assertGreaterEqual(end[0] - start[0], 240)
        self.assertTrue(end[1] < PANEL[1]-18 or end[0] + 42 < PANEL[0])
        host.gateway.look.assert_called_with(force_ocr=True, force_full=True)
        host.gateway.press.assert_not_called()

    def test_gallery_sweep_moves_around_y585_overlay_before_shortening(self):
        for width, height in ((1280, 720), (1280, 802), (1600, 720)):
            with self.subTest(width=width, height=height):
                shot = view(height)
                frame = shot.frame if width == 1280 else shot.frame.repeat(2, axis=1)[:, :width].copy()
                y = height - 135
                frame[:60] = 238
                frame[430:490, 190:463] = 246
                frame[430:490, 740:1010] = (14, 216, 168)
                obs = replace(shot, frame=bind_capture(frame, overlay=(100, y-25, width-100, y+25)),
                              rows=(row("确认", (1120, 180, 55, 20)),
                                    row("购买商品包 ￥30 充值", (261, y-10, 292, 20))))
                seen = Sighting(obs, "daily_gallery", risk=assess_risk(obs.rows, frame))
                host = Mock()
                with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", return_value=True) as swipe, \
                        patch("ma9_agent.engine.gallery_navigation.settled_frame", return_value=None):
                    self.assertTrue(GallerySweep().scroll(host, seen, 480))
                swipe.assert_called_once()
                a, b, duration = swipe.call_args.args[1:]
                self.assertEqual((b[0]-a[0], a[1], duration), (720, b[1], 480))
                self.assertGreaterEqual(abs(y-a[1]), 43)
                self.assertTrue(530*height/720 <= a[1] <= 625*height/720)
                host.gateway.look.assert_not_called()
                host.gateway.press.assert_not_called()
                host.gateway.foreign_input.assert_called_once()

    def test_garage_avoids_floating_panel_in_both_directions(self):
        for direction in ("next", "prev"):
            obs = view(720)
            frame = bind_capture(obs.frame, overlay=(100, 310, 1120, 390))
            obs = replace(obs, frame=frame, rows=(row("购买商品包 ¥30 升星", (315, 290, 324, 35)),))
            seen = Sighting(obs, "garage", risk=assess_risk(obs.rows, frame))
            host, swipe = Mock(), Mock(return_value=True)
            driver = GarageScrollDriver(host.gateway, host.clock, swipe, origin_detector=None)
            host.gateway.observer.glance.return_value = obs
            with patch.object(driver, "wait_settled_garage", return_value=seen):
                driver.step(direction, before=seen)
            swipe.assert_called_once()
            a, b, duration = swipe.call_args.args
            self.assertEqual(b[0]-a[0], -660 if direction == "next" else 660)
            self.assertEqual(a[1], b[1])
            self.assertEqual(a[1], 427)
            self.assertGreater(duration, 200)
            host.gateway.foreign_input.assert_called_once()
            host.gateway.press.assert_not_called()

    def test_session_payment_and_dimmed_modal_never_authorize_a_drag(self):
        modal = tablet(dim=True)
        modal.frame[430:495, 190:463] = 247
        modal.frame[430:495, 740:1013] = (14, 216, 168)
        for shot in (modal, *(tablet(extra=[row(cue, (303, 385, 134, 24), .12)])
                              for cue in ("确认购买", "是否充值", "支付方式", "订单金额", "异地登录", "顶号"))):
            host = Mock()
            seen = Sighting(shot, "daily_gallery", risk=assess_risk(shot.rows, shot.frame))
            with patch("ma9_agent.engine.gallery_navigation.swipe_canvas") as swipe:
                self.assertFalse(can_scroll_gallery(seen))
                self.assertFalse(GallerySweep().scroll(host, seen, 480))
                swipe.assert_not_called()

    def test_card_found_after_first_drag_preempts_correction_even_if_provisional(self):
        seen = CATALOG.read(tablet(None))
        controls = {"战利品卡片": Control("每日车辆战利品", (435, 580))}
        for shift in (-917, -373):
            for target, provisional in ((False, False), (True, False), (True, True), (False, True)):
                host = Mock()
                check = replace(seen, read=replace(seen.read, controls=controls if target else {},
                                                  provisional=provisional))
                host.gateway.look.side_effect = [seen, check]
                with patch("ma9_agent.engine.gallery_navigation.swipe_canvas", return_value=True) as swipe, \
                        patch("ma9_agent.engine.gallery_navigation.settled_frame", return_value=seen.obs.frame), \
                        patch("ma9_agent.engine.gallery_navigation.horizontal_shift", return_value=shift):
                    self.assertTrue(adapter(host).seek_gallery())
                self.assertEqual(swipe.call_count, 1 if target or provisional else 2)
                host.gateway.press.assert_not_called()

    def test_persistent_uncertainty_exits_the_real_chart_without_reporting_missing(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        obs = tablet((385, 127, 880, 730))
        observer = Observer(lambda: obs.frame, lambda _: obs.rows, CATALOG, rig.clock, lambda: False)
        gate = Gateway(observer, self.fail, rig.ledger)
        host = NS(gateway=gate, observer=observer, journal=rig.journal, clock=rig.clock)
        port = adapter(host)
        with patch("ma9_agent.engine.gallery_navigation.swipe_canvas") as swipe:
            outcome = LootJob(gate, rig.clock, port, preview=True, journal=rig.journal).run()
            swipe.assert_not_called()
        self.assertEqual((outcome.kind, outcome.result), ("failed", "gallery_uncertain"), rig.events)
        self.assertEqual(sum(name == "gallery_blocked" for name, _ in rig.events), 3)
        self.assertFalse(rig.ledger.entries)

    def test_late_card_preempts_swipe_and_clears_previous_failure(self):
        seen = CATALOG.read(tablet(None))
        host = Mock()
        port = adapter(host)
        port.last_error_facts = dict(phase="gallery_uncertain", consecutive=2)
        run = NS(memo=LootRound(port))
        controls = {"战利品卡片": Control("每日车辆战利品", (435, 580))}
        host.gateway.look.return_value = replace(seen, read=replace(seen.read, controls=controls))
        with patch("ma9_agent.engine.gallery_navigation.swipe_canvas") as swipe:
            self.assertEqual(seek_gallery(run), Go("approach"))
            swipe.assert_not_called()
        self.assertEqual(port.last_error_facts, {})
        host.gateway.look.return_value = CATALOG.read(tablet((385, 127, 880, 730)))
        run.memo.gallery_sweeps = 9
        self.assertEqual(seek_gallery(run), Fail(Fault.HOST, "gallery_uncertain"))
