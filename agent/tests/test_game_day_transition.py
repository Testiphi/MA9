"""Beijing midnight in an active regular rotation. Synthetic clocks and no controller."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import json

from ma9_agent.basic_cycle import BasicCycle
from ma9_agent.daily_loot import Loot, LootRunProgress, LootLimitReached

class GameDayTests(TestCase):
    def setUp(self):
        data = TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.zone = timezone(timedelta(hours=8))
        self.now = datetime(2026, 12, 31, 23, 59, 50, tzinfo=self.zone)
        self.old = self.now.date()
        self.delta = 0
        self.t = 0
        self.cycle = BasicCycle(Path(data.name), "regular", "30m", scope="skip_classic",
                                now=lambda: self.now.timestamp()+self.t+self.delta, clock=lambda: self.t)
        self.cycle.stop_event("trial", "里程碑已满")
        self.assertEqual(json.loads(self.cycle.take_json())["task_id"], "daily_loot")
        self.session = Loot(SimpleNamespace(basic_cycle=self.cycle), Path(data.name), Path(data.name))
        self.session.record = Mock()
        self.session.tap = Mock()
        self.session.args = SimpleNamespace(track="自动识别", auto_navigate=True, mode="race")
        self.session.session_day = self.old
        self.progress = self.session.run_progress = LootRunProgress(2, day=self.old)
        self.progress.observe_hub((17, 200))
        fake = patch("ma9_agent.daily_loot.game_date", side_effect=lambda:
                     (self.now+timedelta(seconds=self.t+self.delta)).date())
        fake.start()
        self.addCleanup(fake.stop)

    def finish_one(self):
        self.assertTrue(self.cycle.authorize_loot(self.progress.wallet, 0))
        self.progress.begin()
        self.assertTrue(self.cycle.send_start(self.cycle.permit_tap))
        self.t += 70
        self.progress.confirm((17, 4400), (17, 4400))
        self.cycle.settled_loot(self.progress.wallet, 1, 4200, session="previous")

    def test_return_after_midnight_preserves_old_result_and_requires_a_new_task(self):
        self.finish_one()
        with self.assertRaises(LootLimitReached):
            self.session.start_race()
        self.session.tap.assert_not_called()
        self.assertEqual((self.progress.settled, self.progress.remaining), (1, 1))
        self.assertEqual(self.progress.day, self.old)
        self.assertFalse(self.progress.in_flight)
        with self.assertRaisesRegex(RuntimeError, "日期"):
            self.progress.begin()
        self.cycle.accept_json(json.dumps(dict(ok=True, task_id="daily_loot", status="completed",
            report=dict(mode="race", sessions=["previous"], limit_reason="日期已切换", **{
                k:v for k,v in self.progress.report().items() if k!="sessions"}))))
        job = json.loads(self.cycle.take_json())
        self.assertEqual(job["task_id"], "daily_loot")
        self.assertTrue(job["params"]["auto_navigate"])
        self.assertNotIn("track", job["params"])
        self.assertEqual(self.cycle.total_settled(), 1)
        self.assertEqual(self.cycle.blocked["trial"], "里程碑已满")
        self.assertEqual(self.cycle.wallet, (17, 4400))
        self.assertFalse(self.cycle.active_start)
        self.assertEqual(self.cycle.remaining(), 7130)
        self.assertFalse((self.cycle.base/"two_hours_ok.json").exists())

    def test_unstarted_date_change_only_returns_to_scheduler(self):
        self.t = 12
        with self.assertRaises(LootLimitReached):
            self.session.start_race()
        self.session.tap.assert_not_called()
        self.assertFalse(self.cycle.active_start)
        self.assertFalse(self.progress.in_flight)
        self.assertEqual(self.cycle.total_settled(), 0)

    def test_clock_jumps_manual_routes_or_unsafe_races_never_transfer(self):
        self.t = 12
        for obj, name, value in [(self, "delta", 40), (self, "delta", 86400),
                                 (self, "delta", -86430), (self.session.args, "track", "固定"),
                                 (self.session.args, "auto_navigate", False),
                                 (self.progress, "in_flight", True), (self.cycle, "suspected_start", True),
                                 (self.cycle, "active_start", {"index": 1}), (self.cycle, "sending", True),
                                 (self.cycle, "reservations", 1), (self.cycle, "kind", "once")]:
            with self.subTest(field=name, value=value), patch.object(obj, name, value):
                with self.assertRaisesRegex(RuntimeError, "日期"):
                    self.session.start_race()
                self.session.tap.assert_not_called()

    def test_midnight_while_paused_cannot_deliver_the_reserved_start(self):
        self.assertTrue(self.cycle.authorize_loot(self.progress.wallet, 0))
        self.progress.begin()
        def paused_input():
            self.t = 15
            return self.cycle.permit_tap()
        self.assertFalse(self.cycle.send_start(paused_input))
        self.assertFalse(self.cycle.delivered)
        self.assertTrue(self.cycle.active_start)
        with self.assertRaises(RuntimeError):
            self.cycle.authorize_loot(self.progress.wallet, 0)
        self.assertEqual(self.cycle.total_settled(), 0)
        self.assertTrue(self.progress.in_flight)
