"""Beijing reset, complete coverage and one-shot client recovery, with no real device."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.basic_cycle import BasicCycle
from ma9_agent.daily_loot import Loot, LootLimitReached, LootRunProgress
from ma9_agent.daily_recovery import GallerySweep, LootRecovery
from ma9_agent.daily_refresh import (
    BEIJING, GRACE, GalleryCoverage, MidnightRecovery, Slots, calculating, claim_restart, midnight_recovery,
)


def gallery(first=0, offset=0, total=6):
    f = np.zeros((720, 1280, 3), np.uint8)
    for i in range(total):
        cx = 156 + 185*i + offset
        f[482:510, cx-81:cx+42] = (70, 0, 234)
        art = np.random.default_rng(first + i).integers(15, 225, (14, 20, 3), dtype=np.uint8)
        f[552:636, cx-50:cx+50] = art.repeat(6, axis=0).repeat(5, axis=1)
    return f


class CoverageTests(TestCase):
    def test_overlap_is_spatial_and_still_edges_do_not_increase_count(self):
        c = GalleryCoverage()
        for first, offset, expected in [(0, 0, 6), (0, 0, 6), (3, 8, 9), (4, 5, 10), (4, 0, 10)]:
            c.add(gallery(first, offset), promo=False)
            self.assertTrue(c.valid)
            self.assertEqual(c.count, expected)
            self.assertEqual(c.complete, expected >= 10)

    def test_lost_swipe_jump_reverse_duplicate_and_missing_slot(self):
        for second in (gallery(6), gallery(7), gallery(0, 15), gallery(2, 0, 3)):
            c = GalleryCoverage()
            c.add(gallery(), promo=False)
            c.add(second, promo=True)
            self.assertFalse(c.complete)
        f = gallery()
        f[480:515, 407:555] = 0
        self.assertIsNone(Slots.read(f))
        f = gallery()
        f[552:636, 1031:1131] = f[552:636, 106:206]
        c = GalleryCoverage()
        c.add(f, promo=False)
        c.add(f, promo=False)
        self.assertFalse(c.valid)

    def test_calculation_text_must_be_a_single_tile_status(self):
        words = [dict(text="正在计算", box=[358, 664, 68, 28], confidence=.999),
                 dict(text="结果.…", box=[361, 685, 60, 24], confidence=.73)]
        f = np.zeros((802, 1280, 3), np.uint8)
        self.assertTrue(calculating(words, f))
        self.assertFalse(calculating(words[:1], f))
        words[1]["box"][0] += 200
        self.assertFalse(calculating(words, f))
        words[0]["box"][1] = 252
        words[1]["box"] = [361, 277, 60, 24]
        self.assertFalse(calculating(words, f))


class RefreshTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = datetime(2027, 1, 1, tzinfo=BEIJING)
        self.start = self.day.timestamp() - 40
        self.delta = self.t = 0.
        self.cycle = c = BasicCycle(self.root, "regular", "30m", scope="skip_classic",
                                    now=lambda: self.start + self.t + self.delta, clock=lambda: self.t)
        c.stop_event("trial", "掉分保护")
        self.assertEqual(json.loads(c.take_json())["task_id"], "daily_loot")
        self.t += 322  # 00:04:42
        self.s = s = Loot(SimpleNamespace(basic_cycle=c), self.root, self.root)
        s.record, s.progress, s.tap, s.read = Mock(), Mock(), Mock(), Mock()
        s.session_day = self.day.date()
        s.args = SimpleNamespace(mode="race", track="自动识别", auto_navigate=True)
        s.run_progress = LootRunProgress(2, day=s.session_day, started=-1)
        s.gallery = Mock(return_value=True)
        s.loot_card_selected = Mock(return_value=False)
        s.current_tickets = Mock(return_value=10)
        s.match = Mock(return_value=None)
        s.frame, s.text, s.rows = gallery(), "精选奖励", []
        s.check = Mock()
        self.dummy = LootRecovery(restart=False)
        self.f = midnight_recovery(s, self.dummy)
        self.assertIsInstance(self.f, MidnightRecovery)
        self.balance = (20, 5000)
        for key, value in {
            "daily_loot.game_date": lambda: s.session_day,
            "daily_refresh._back_arrow": lambda _f: True,
            "daily_refresh.mp_navigation_blocked": lambda *_: False,
            "daily_refresh.is_race_hud_alive": lambda *a, **kw: SimpleNamespace(alive=False),
            "daily_refresh.wait_or_stop": self.wait,
            "daily_refresh.home_control": lambda _: (False, (1100, 590)),
            "daily_recovery.home_control": lambda _: (False, (1100, 590)),
            "daily_loot.read_balances": lambda *_: self.balance,
            "daily_event_screen.locate_loot_tile_points": lambda *a, **kw: [],
        }.items():
            handle = patch("ma9_agent." + key, value)
            handle.start()
            self.addCleanup(handle.stop)
        self.sweep = GallerySweep(1, confirmations=2)

    def wait(self, ctx, delay):
        self.assertEqual(self.s.tap.call_count, 0)
        self.t += delay

    def reenter(self):
        self.assertEqual(self.f.page(self.s), "reenter")
        self.f.recover(self.s, self.sweep)
        self.assertEqual(self.t, 340)
        self.s.tap.assert_called_once_with(40, 28, "daily_gallery_back")
        self.assertEqual(self.f.attempts, 1)

    def cover(self):
        self.sweep.edges = 1
        for first in (0, 3, 4, 4, 4):
            self.s.frame = gallery(first)
            self.assertEqual(self.f.page(self.s), "scroll")
            self.sweep.observe(self.s.frame)
            self.f.swept(self.s, self.sweep)
        self.assertEqual(self.sweep.edges, 2)
        self.assertTrue(self.sweep.moved_between_edges)
        self.assertTrue(self.f.coverage.complete)

    def test_grace_full_proof_one_dispatch_rebase_and_no_reuse(self):
        self.reenter()
        self.cover()
        def restart(ctx, *, confirm, checkpoint):
            self.assertTrue(confirm())
            self.assertEqual(self.cycle.refresh_day, "2027-01-01")
            with self.assertRaises(RuntimeError):
                self.cycle.authorize_loot(self.balance, 0)
            self.t += 22
            self.balance = (4, 120)
            return "Vivo"
        with patch("ma9_agent.game_client.restart_current", side_effect=restart) as action, \
             patch("ma9_agent.navigation.recover_navigation", return_value=True), \
             patch("ma9_agent.game_client.wake", return_value=dict(status="inspected", foreground="Vivo")):
            self.f.recover(self.s, self.sweep)
            self.assertEqual(self.f.attempts, 2)
            self.assertEqual(self.cycle.wallet, self.balance)
            self.assertEqual(self.cycle.online_wallet()["seconds"], 340)
            self.assertFalse(self.cycle.reconnect_used)
            self.assertEqual(self.s.run_progress.wallet, self.balance)
            self.assertEqual(self.s.run_progress.wallet_rebases[0]["source"], "daily_refresh")
            with self.assertRaisesRegex(RuntimeError, "daily_loot_unavailable"):
                self.f.recover(self.s, self.sweep)
            with self.assertRaisesRegex(RuntimeError, "daily_restart_used"):
                claim_restart(self.root, self.s.session_day, "new-session")
            self.assertEqual(action.call_count, 1)
            self.assertEqual(self.s.tap.call_count, 1)
            self.assertEqual(self.cycle.reservations, 0)

    def test_android_midnight_reentry_halts_without_claiming_a_restart(self):
        self.s.ctx.daily_game_port = SimpleNamespace(inspect=lambda: "com.aligames.kuang.kybc.huawei")
        self.reenter()
        self.cover()
        with patch("ma9_agent.game_client.restart_current") as action:
            with self.assertRaisesRegex(RuntimeError, "daily_loot_unavailable"):
                self.f.recover(self.s, self.sweep)
        action.assert_not_called()
        self.assertFalse(self.f.claimed)
        self.assertEqual(self.s.tap.call_count, 1)

    def test_live_card_during_wait_and_unreadable_art_are_never_absent(self):
        self.assertEqual(self.f.page(self.s), "reenter")
        self.s.match.return_value = (410, 604)
        self.f.recover(self.s, self.sweep)
        self.s.tap.assert_not_called()
        self.assertEqual(self.f.attempts, 0)
        self.assertEqual(self.f.page(self.s), "normal")
        self.s.match.return_value = None
        with self.assertRaises(RuntimeError):
            self.f.page(self.s)

    def test_only_regular_auto_mode_and_midnight_are_eligible(self):
        for obj, attr, value in ((self.cycle, "kind", "night"), (self.cycle, "kind", "check"),
                                 (self.cycle, "pending", "trial"), (self.s.args, "arena", True),
                                 (self.s.args, "mode", "select"), (self.s.args, "track", "东方巴黎"),
                                 (self.s.args, "auto_navigate", False), (self.s.run_progress, "in_flight", True),
                                 (self.s.run_progress, "settled", 1), (self.cycle, "wall", self.day.timestamp()+GRACE)):
            with patch.object(obj, attr, value, create=True):
                self.assertIs(midnight_recovery(self.s, self.dummy), self.dummy)
        self.cycle.wall = self.day.timestamp()+234
        self.assertIsInstance(midnight_recovery(self.s, self.dummy), MidnightRecovery)

    def test_clock_stop_prior_start_pending_ticket_and_budget(self):
        for obj, attr, value in ((self.cycle, "active_start", {"index": 1}),
                                 (self.cycle, "sending", True), (self.cycle, "suspected_start", True),
                                 (self.cycle, "reservations", 1), (self.s.run_progress, "in_flight", True),
                                 (self.cycle, "lifecycle", {"state": "start_sent"}), (self, "delta", 10)):
            with patch.object(obj, attr, value), self.assertRaises(RuntimeError):
                self.f.wait_for_reset(self.s)
        with patch("ma9_agent.daily_refresh.Refill.pending", return_value=iter(["pending"])), self.assertRaises(RuntimeError):
            self.f.wait_for_reset(self.s)
        with patch("ma9_agent.daily_loot.time.monotonic", return_value=5):
            self.s.start_deadline = 12
            with self.assertRaises(LootLimitReached):
                self.f.wait_for_reset(self.s)
        self.s.start_deadline = None
        self.s.check.side_effect = RuntimeError("stop")
        with self.assertRaisesRegex(RuntimeError, "stop"):
            self.f.wait_for_reset(self.s)
        self.s.tap.assert_not_called()

    def test_pending_banner_never_receives_input_or_allows_restart(self):
        self.s.text = "限时充值奖励精选奖励正在计算结果…"
        self.s.rows = [dict(text="正在计算", box=[310, 590, 73, 24], confidence=.97),
                       dict(text="结果…", box=[314, 612, 59, 18], confidence=.77)]
        self.s._promo_evidence = Mock(return_value=(self.s.rows, self.balance, 10))
        self.reenter()
        with self.assertRaisesRegex(RuntimeError, "daily_reset_pending"):
            self.f.page(self.s)
        self.assertEqual(self.s.tap.call_count, 1)
        self.s._promo_evidence.return_value = None
        with self.assertRaises(RuntimeError):
            self.f.page(self.s)

    def test_second_frame_price_visual_changes_and_incomplete_scan_stop(self):
        for danger in ("确认", "购买", "价格", "点券", "£1", "重试", "授权", "登录", "同意", "RETRY", "隐私"):
            self.s.rows = []
            row = dict(text=danger, confidence=.08, box=[600, 360, 60, 20])
            self.s.read.side_effect = lambda delay: setattr(self.s, "rows", [row])
            with self.assertRaises(RuntimeError):
                self.f.page(self.s)
        self.s.rows = []
        self.s.read.side_effect = None
        with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True), self.assertRaises(RuntimeError):
            self.f.page(self.s)
        self.reenter()
        with self.assertRaisesRegex(RuntimeError, "daily_gallery_incomplete"):
            self.f.recover(self.s, self.sweep)
        self.assertEqual(self.s.tap.call_count, 1)

    def test_failed_dispatch_consumes_marker_and_never_enters_race(self):
        self.reenter()
        self.cover()
        def fail(ctx, *, confirm, checkpoint):
            self.assertTrue(confirm())
            return None
        with patch("ma9_agent.game_client.restart_current", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "daily_restart_unverified"):
                self.f.recover(self.s, self.sweep)
        with self.assertRaisesRegex(RuntimeError, "daily_restart_used"):
            claim_restart(self.root, self.s.session_day, "new")
        self.assertEqual(self.s.tap.call_count, 1)
        self.assertEqual(self.cycle.reservations, 0)
