"""No device or live account. The gallery and Android client are explicitly simulated."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.daily_loot import Loot
from ma9_agent.daily_recovery import BLOCKED, MISSING, GallerySweep, LootRecovery
from test_daily_events import paste
from test_mp_event_runtime import screen, word


ROOT = Path(__file__).resolve().parents[2]
WALLET = (1234, 22345)


def gallery(page=0, count=6):
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[:50] = 255
    for x, y in ((32, 28), (42, 16), (42, 40)):
        frame[y:y+4, x:x+4] = 0
    frame[532:619, 100:1180] = 20 + page * 40
    for x in (142, 348, 554, 760, 966):
        frame[482:509, x-81:x+40] = (66, 0, 240)
    paste(frame, "tickets", 1050, 87)
    return screen(frame, ("精选奖励", 236, 377), (str(count) + "/10", 1160, 101))


class Challenge(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = Path(self.temp.name)
        self.s = Loot(SimpleNamespace(tasker=SimpleNamespace(stopping=False)), ROOT, self.cwd)
        self.s.root = self.cwd
        self.s.progress, self.s.record, self.s.save = Mock(), Mock(), Mock()
        self.s.read = Mock(side_effect=self.read)
        self.s.tap = Mock(side_effect=self.tap)
        self.s.hub = lambda: self.page == "hub"
        self.s.guard = Mock()
        self.s.match = self.match
        self.s.check_milestones = Mock()
        self.s.start_race = Mock(side_effect=AssertionError("must not race"))
        self.page, self.arrival, self.visits = 1, None, 1
        self.moves = []
        self.read()
        self.r = LootRecovery(restart=True)
        self.swipe = self.enterContext(patch("ma9_agent.daily_loot.touch_swipe", side_effect=self.scroll))
        self.restart = self.enterContext(patch("ma9_agent.game_client.restart_current", side_effect=self.relaunch))
        self.wake = self.enterContext(patch("ma9_agent.game_client.wake", return_value={
            "status": "inspected", "foreground": "华为"}))
        self.route = self.enterContext(patch("ma9_agent.navigation.recover_navigation", return_value=True))

    def match(self, icon, *_):
        if self.page == "home":
            return {"../navigation/daily_selected": (540, 663),
                    "../navigation/daily_explore": (1021, 526)}.get(icon)

    def tap(self, x, y, why):
        self.s.check()
        if why == "daily_gallery_back":
            self.assertEqual((x, y), (40, 28))
            self.page = "home"
        elif why == "daily home entry":
            self.assertEqual((x, y), (1021, 526))
            self.visits += 1
            self.page = "hub" if self.visits == self.arrival else 1
        else:
            self.fail(why)

    def relaunch(self, context, *, confirm, checkpoint):
        checkpoint()
        self.assertTrue(confirm())
        self.page = "home"
        return "华为"

    def scroll(self, ctx, a, b, duration):
        self.assertGreaterEqual(self.page, 0)
        self.moves.append((self.visits, self.page))
        self.page = max(0, min(2, self.page + (1 if a[0] > b[0] else -1)))
        return True

    def read(self, *_):
        self.s.n += 1
        if self.page == "home":
            data = screen(np.zeros((720, 1280, 3), np.uint8), ("多人", 704, 650), ("每日赛事", 550, 650))
        elif self.page == "hub":
            data = screen(np.zeros((720, 1280, 3), np.uint8), ("每日车辆战利品", 322, 144))
        else:
            data = gallery(self.page)
        self.s.frame, self.s.rows = data
        self.s.text = "".join(row["text"] for row in self.s.rows)

    def test_complete_sweep_reenters_and_recovers_without_restart(self):
        self.arrival = 2
        self.s.navigate(recovery=self.r)
        self.assertEqual(self.page, "hub")
        self.assertEqual(set(self.moves), {(1, 0), (1, 1), (1, 2)})
        self.assertEqual((self.r.wallet, self.r.tickets), (WALLET, 6))
        self.s.progress.assert_called_once_with("重新进入每日赛事")
        self.restart.assert_not_called()
        self.assertEqual(self.s.tap.call_count, 2)

    def test_restart_after_second_proof_rechecks_gate_and_never_drives(self):
        self.arrival = 3
        self.s.gate_wallet = WALLET
        self.s.navigate(recovery=self.r)
        self.assertEqual(self.page, "hub")
        self.restart.assert_called_once()
        self.assertEqual(self.route.call_args.args[2], "main")
        self.assertEqual(self.route.call_args.kwargs["startup"], "stop")
        self.assertIs(self.route.call_args.kwargs["menu_only"], True)
        self.assertIs(self.route.call_args.kwargs["huawei"], True)
        self.assertEqual(self.s.progress.call_args_list[-1].args, ("重启当前游戏后再检查一次",))
        self.s.check_milestones.assert_called_once()
        self.s.start_race.assert_not_called()

    def test_preview_default_and_opt_in_have_strict_attempt_limits(self):
        for option, expected, restarts in ((None, 1, 0), (False, 2, 0), (True, 3, 1)):
            with self.subTest(option=option):
                self.visits, self.page = 1, 1
                self.read()
                self.restart.reset_mock()
                recovery = None if option is None else LootRecovery(restart=option)
                with self.assertRaisesRegex(RuntimeError, MISSING):
                    self.s.navigate(recovery=recovery)
                self.assertEqual(self.visits, expected)
                self.assertEqual(self.restart.call_count, restarts)
                self.s.start_race.assert_not_called()

    def exhausted(self):
        sweep = GallerySweep(1, confirmations=2)
        for self.page in (1, 0, 0, 0, 1, 2, 2, 2):
            self.read()
            self.r.observe(self.s)
            sweep.observe(self.s.frame)
        return sweep

    def test_lost_swipes_or_single_edge_never_authorize_back(self):
        self.swipe.side_effect = None
        self.swipe.return_value = True
        with self.assertRaisesRegex(RuntimeError, BLOCKED):
            self.s.navigate(recovery=self.r)
        self.assertEqual(self.swipe.call_count, 4)
        self.s.tap.assert_not_called()
        self.restart.assert_not_called()

    def test_no_recovery_for_unknown_frame_or_failed_entry(self):
        self.s.text = "每日车辆战利品活动规则"
        self.s.enter = Mock()
        self.s.read.side_effect = None
        with self.assertRaisesRegex(RuntimeError, MISSING):
            self.s.navigate(recovery=self.r)
        self.s.enter.assert_called_once()
        self.s.text = "loading"
        with self.assertRaisesRegex(RuntimeError, MISSING):
            self.s.navigate(recovery=self.r)
        self.assertFalse(self.s.tap.called or self.swipe.called or self.restart.called)

    def test_second_frame_vetoes_never_return_or_restart(self):
        for defect in ("price", "account", "wallet", "ticket", "arrow", "cards", "changed", "stop"):
            with self.subTest(defect=defect):
                self.r = LootRecovery(restart=True)
                self.s.ctx.tasker.stopping = False
                sweep = self.exhausted()
                previous = self.s.n
                def read(delay):
                    self.read()
                    if self.s.n != previous + 2:
                        return
                    if defect in ("price", "account"):
                        self.s.rows.append(word("确认购买" if defect == "price" else "异地登录", 580, 330))
                    elif defect == "wallet":
                        self.s.rows[0]["text"] = "1,233+"
                    elif defect == "ticket":
                        self.s.rows[-1]["text"] = "5/10"
                    elif defect == "arrow":
                        self.s.frame[0:48, 0:58] = 255
                    elif defect == "cards":
                        self.s.frame[480:511] = 0
                    elif defect == "changed":
                        self.s.frame[532:619] = 0
                    else:
                        self.s.ctx.tasker.stopping = True
                self.s.read.side_effect = read
                with self.assertRaisesRegex(RuntimeError, BLOCKED + "|stop"):
                    self.r.recover(self.s, sweep)
                self.s.tap.assert_not_called()
                self.restart.assert_not_called()

    def test_unsettled_activity_receipt_disallows_recovery(self):
        sweep = self.exhausted()
        ledger = self.cwd / "config/daily-event-tickets"
        ledger.mkdir(parents=True)
        (ledger / "unconfirmed.json").write_text("{}")
        with self.assertRaisesRegex(RuntimeError, BLOCKED):
            self.r.recover(self.s, sweep)
        self.s.tap.assert_not_called()
        self.restart.assert_not_called()

    def test_wrong_foreground_or_unconfirmed_menu_blocks_after_restart(self):
        for defect in ("channel", "overlay", "menu", "launch"):
            with self.subTest(defect=defect):
                self.r = LootRecovery(restart=True)
                self.r.attempts = 1
                self.route.return_value = defect != "menu"
                self.wake.return_value = {"status": "inspected", "huawei_overlay": defect == "overlay",
                                          "foreground": "小米" if defect == "channel" else "华为"}
                if defect == "launch":
                    self.restart.side_effect = None
                    self.restart.return_value = None
                with self.assertRaisesRegex(RuntimeError, BLOCKED):
                    self.r.recover(self.s, self.exhausted())
                self.s.tap.assert_not_called()
                self.s.check_milestones.assert_not_called()
