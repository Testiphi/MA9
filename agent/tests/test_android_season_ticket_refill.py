"""Season top-up boundaries with virtual screens and device callbacks."""
from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.android_host import AndroidHostSession, AndroidTaskResult, _ticket_settlement
from ma9_agent.android_season import _AndroidRampage, _AndroidSpecial, _format_season, run_android_season
from ma9_agent.daily_events import Hub, Ready
from ma9_agent.daily_loot import Loot
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.event_refill import TicketRefillError as Denied, pending_event_refill, ticket_refill_for


ROOT = Path(__file__).resolve().parents[2]


class SeasonTicketRefillTests(TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.host = AndroidHostSession(
            ROOT, self.root, capture_fn=Mock(), ocr_fn=Mock(), tap_fn=Mock(side_effect=AssertionError("real input")),
        )
        records = patch.object(Loot, "record")
        records.start()
        self.addCleanup(records.stop)

    def session(self, kind="special", *, count=1, price=2, rounds=1, live=True, authorized=True):
        cls = _AndroidSpecial if kind == "special" else _AndroidRampage
        folder = self.root / kind
        folder.mkdir(exist_ok=True)
        args = NS(kind=kind, event="hunt", mode="race" if live else "preview", stage=None,
                  rounds=rounds if live else 0, refill=False, refill_limit=0)
        ref = Mock() if authorized else None
        ledger = StartLedger(folder / "starts.jsonl", time.time)
        s = cls(self.host.context, self.root, folder, args, ledger=ledger,
                verify=_ticket_settlement, ticket_refill=ref)
        self.configure(s, count, price)
        return s

    def configure(self, s, count=1, price=2):
        s.remaining = s.args.rounds
        s.level = 1 if s.args.kind == "rampage" else 3
        s.featured_car, s.assigned = "featured", "ready"
        s.current_goals, s.percent, s.targets = {"完成比赛": [0, 4]}, 0, set()
        s.required_stars, s.car_stars = {}, 3
        s.unlimited_fuel, s.no_tickets = False, False
        s.stage_price, s.map_conflict, s.failed = price, False, {}
        s.bound_map = {"track": "example"}
        s.controls = NS(settled=Mock(), io=NS(drive_blocked=False))
        s.inventory = Hub(f"{s.event_code}-{s.level}", price, count, (1000, 12000), ())
        s.frame = np.zeros((720, 1280, 3), np.uint8)
        s.rows = [dict(text="继续", box=[980, 640, 68, 36], confidence=1.)]
        s.read, s.note, s.tap, s.back = Mock(), Mock(), Mock(), Mock()
        s.hub = Mock(return_value=True)
        s.stage = Mock(side_effect=lambda: s.level)
        s.stable = Mock(side_effect=lambda: s.inventory.balance)
        s.check_page = Mock(side_effect=lambda **_: s.inventory.balance)
        s.current_tickets = Mock(side_effect=lambda: s.inventory.tickets)
        s.reject_stale_hud, s.start_reads = False, 1
        s.plate_proof = NS(proved=True)
        s._launch_observation = Mock(side_effect=lambda: s.ready)
        s.ctx.event_start_attempted = False
        s.observed = []
        s.fuel = 4
        s.busy = False
        s.charge = 0
        s.top_up = 10

        def inspect():
            s.base = s.snapshot()
            if getattr(s, "returned_ticket", None) is not None:
                self.assertIsNone(s.ready)
                self.assertEqual(s.base, s.returned_ticket)
                s.returned_ticket = None
            s.observed.append(s.base)
            s.ready = Ready(s.assigned, 1234, s.fuel, 6, s.base.tickets)
            if s.fuel:
                s.hunt_resources.verify_detail(s.ready)
            return not s.busy

        def drive(_):
            s.start_race()
            s.race_time = f"00:31.{len(s.rounds) + 1:03}"
            return True

        def settle(balance):
            self.assertEqual(balance, s.inventory.balance)
            s.after = s.inventory = replace(s.base, tickets=s.base.tickets - s.stage_price,
                                             balance=(balance[0], balance[1] + 400))

        def refill(before, *, capture, identify, read_line, tap, check, images, sleep):
            self.assertFalse(s.refill.enabled)
            self.assertFalse(s.ledger.in_flight)
            check()
            self.assertEqual(before.identity, (s.args.kind, s.level, "featured"))
            frame, rows = capture()
            self.assertEqual(identify(frame, tuple(rows)), before)
            self.assertIsNone(identify(frame.copy(), rows))
            self.assertIsNone(identify(frame, ()))
            self.assertEqual(images, ROOT / "assets/resource/image")
            self.assertEqual(tap, s.ctx.port.tap)
            self.assertTrue(callable(read_line) and callable(sleep))
            self.assertEqual(before.balance, s.inventory.balance)
            s.inventory = replace(s.inventory, tickets=s.top_up,
                                  balance=(before.balance[0] - s.charge, before.balance[1]))
            return replace(before, tickets=s.top_up, balance=s.inventory.balance)

        s.inspect_car = Mock(side_effect=inspect)
        s.drive, s.settle, s.without_hall = Mock(side_effect=drive), settle, lambda b: b
        if isinstance(s.ticket_refill, Mock):
            s.ticket_refill.refill.side_effect = refill
            s.ticket_refill.consume_transition.return_value = True
            s.ticket_refill.report.return_value = {"pending": False}

    def test_approved_resume_starts_once_with_post_refill_wallet_and_verified_receipt(self):
        for kind in ("special", "rampage"):
            with self.subTest(kind=kind):
                s = self.session(kind)
                s.charge = 45 if kind == "special" else 0
                self.assertTrue(s.play_one())
                self.assertEqual(s.ticket_refill.refill.call_count, 1)
                self.assertEqual(s.ticket_refill.consume_transition.call_count, 1)
                self.assertEqual([h.tickets for h in s.observed], [1, 10])
                self.assertEqual(s.observed[-1].balance, (1000 - s.charge, 12000))
                self.assertEqual((s.remaining, s.no_tickets, len(s.rounds)), (0, False, 1))
                self.assertEqual((s.tap.call_count, s.back.call_count), (1, 1))
                self.assertFalse(s.ledger.in_flight)
                self.assertEqual(s.ledger.income()["season." + kind], (1, 400))
                self.assertEqual((s.rounds[0]["blue_before"], s.rounds[0]["blue_after"]), (1000-s.charge,)*2)
                result = _format_season(s, kind, "season", True, time.monotonic(), AndroidTaskResult)
                self.assertEqual(result.report["starts_sent"], 1)
                self.assertEqual(result.report["ticket_refill"], {"pending": False})

    def test_missing_receipt_still_closes_start_with_unknown_coins(self):
        s = self.session(count=2)
        s.verify_receipt = Mock(return_value=None)
        self.assertTrue(s.play_one())
        self.assertFalse(s.ledger.in_flight)
        self.assertEqual(len(s.rounds), 1)
        settlement = s.rounds[0]["settlement"]
        self.assertIsNone(settlement["coins"])
        self.assertIs(settlement["coins_known"], False)
        self.assertEqual(settlement["time"], s.race_time)
        result = _format_season(s, "special", "season", True, time.monotonic(), AndroidTaskResult)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.report["unknown_coin_rounds"], 1)
        self.assertFalse(result.report["coins_known"])

    def test_missing_receipt_row_keeps_the_authorized_round(self):
        s = self.session(count=2)
        record = s.record
        s.record = lambda event, **info: record(event, **info) if event != "receipt" else None
        self.assertTrue(s.play_one())
        self.assertFalse(s.ledger.in_flight)
        self.assertEqual(s.ledger.used(), 1)
        self.assertEqual(s.rounds[0]["receipt"], {})
        self.assertEqual(s.rounds[0]["blue_after"], s.after.balance[0])
        self.assertIsNone(s.rounds[0]["settlement"]["coins"])
        self.assertFalse(s.rounds[0]["settlement"]["coins_known"])

    def test_format_uses_settled_rounds_and_skips_empty_stage(self):
        s = self.session(count=2, rounds=5)
        result = _format_season(s, "special", "season", True, time.monotonic(), AndroidTaskResult)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "skipped")
        self.assertIn("当前阶段暂无可跑条件或票油不足，跳过", result.summary)
        self.assertTrue(s.play_one())
        s.remaining = 1
        result = _format_season(s, "special", "season", True, time.monotonic(), AndroidTaskResult)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.report["rounds_settled"], 1)
        self.assertTrue(result.report["coins_known"])
        s.ledger.arm(s.ledger.reserve("season.special"))
        with self.assertRaises(RuntimeError):
            _format_season(s, "special", "season", True, time.monotonic(), AndroidTaskResult)

    def test_existing_and_zero_cost_stages_never_open_a_ticket_panel(self):
        for kind, price, count in (("special", 0, 0), ("rampage", 2, 2)):
            s = self.session(kind, count=count, price=price)
            self.assertTrue(s.play_one())
            s.ticket_refill.refill.assert_not_called()
            self.assertEqual(s.tap.call_count, 1)

    def test_absent_authorization_and_exhausted_policy_do_not_start(self):
        for enable in (False, True):
            s = self.session(authorized=enable)
            if enable:
                s.ticket_refill.refill.side_effect = lambda *args, **kwargs: None
            self.assertFalse(s.play_one())
            self.assertTrue(s.no_tickets)
            self.assertEqual(s.remaining, 1)
            self.assertEqual(s.ledger.used(), 0)
            s.tap.assert_not_called()

    def test_no_charge_when_car_fuel_or_actionable_goals_are_missing(self):
        for field, value in (("fuel", 0), ("busy", True), ("percent", 100),
                             ("current_goals", {"完成比赛": [1, 1]}),
                             ("required_stars", {"完成比赛": 5})):
            with self.subTest(field=field):
                s = self.session()
                setattr(s, field, value)
                self.assertFalse(s.play_one())
                s.ticket_refill.refill.assert_not_called()
                s.tap.assert_not_called()

    def test_no_charge_for_wrong_stage_or_event_or_preview(self):
        for override in (dict(stage=2), dict(kind="rampage"), dict(mode="preview")):
            s = self.session()
            for key, value in override.items():
                setattr(s.args, key, value)
            if s.args.mode == "preview":
                with self.assertRaises(RuntimeError):
                    s.play_one()
            else:
                self.assertFalse(s.play_one())
            s.ticket_refill.refill.assert_not_called()
            s.tap.assert_not_called()

    def test_ledger_or_channel_blocked_before_refill(self):
        for locked in (False, True):
            s = self.session("rampage" if locked else "special")
            s.ctx.input_ready_fn = lambda: locked
            if locked:
                permit = s.ledger.reserve("season.rampage", session="previous", before=(1000, 12000))
                s.ledger.arm(permit)
            with self.assertRaises(RuntimeError):
                s.play_one()
            s.ticket_refill.refill.assert_not_called()
            s.tap.assert_not_called()

    def test_unverified_debit_or_inadequate_stock_cannot_rebase_wallet(self):
        for verified, count in ((False, 10), (1, 10), (True, 1)):
            s = self.session()
            s.ticket_refill.consume_transition.return_value = verified
            s.top_up, s.charge = count, 45
            with self.assertRaises(Denied):
                s.play_one()
            self.assertEqual(s.base.balance, (1000, 12000))
            self.assertEqual(s.ledger.used(), 0)
            s.tap.assert_not_called()

    def test_natural_recovery_before_panel_avoids_charging(self):
        s = self.session()
        s.back.side_effect = lambda: setattr(s, "inventory", replace(s.inventory, tickets=2))
        self.assertTrue(s.play_one())
        self.assertEqual([h.tickets for h in s.observed], [1, 2])
        s.ticket_refill.refill.assert_not_called()

    def test_natural_recovery_while_opening_still_rechecks_vehicle(self):
        s = self.session()
        s.top_up = 2
        s.ticket_refill.consume_transition.return_value = False
        self.assertTrue(s.play_one())
        self.assertEqual([h.tickets for h in s.observed], [1, 2])
        self.assertEqual(s.rounds[0]["tickets_before"], 2)

    def test_shifted_or_unrelated_stage_cannot_resume(self):
        s = self.session()
        previous = s.ticket_refill.refill.side_effect
        def switch_stage(*args, **kwargs):
            after = previous(*args, **kwargs)
            return replace(after, identity=("rampage", 1, "other"))
        s.ticket_refill.refill.side_effect = switch_stage
        with self.assertRaises(Denied):
            s.play_one()
        s.tap.assert_not_called()

    def test_existing_legacy_switch_is_not_a_permit(self):
        with patch("ma9_agent.event_refill.ticket_refill_for") as factory, self.assertRaises(ValueError):
            run_android_season(self.host, {"refill": True, "mode": "race"}, 0., AndroidTaskResult, _ticket_settlement)
        factory.assert_not_called()

    def test_disallowed_start_or_previous_attempt_prevents_any_offer(self):
        for reason in ("veto", "attempted", "settling", "old"):
            with self.subTest(reason=reason):
                s = self.session()
                if reason == "veto":
                    s.ledger.veto = lambda: "stop"
                elif reason == "attempted":
                    s.ctx.event_start_attempted = True
                elif reason == "settling":
                    s.ledger.reserve("season.special", session="previous", before=(1000, 12000))
                else:
                    s.refill.enabled = True
                with self.assertRaises(RuntimeError):
                    s.play_one()
                s.ticket_refill.refill.assert_not_called()
                s.tap.assert_not_called()

    def test_preview_never_builds_a_refill_permission(self):
        def preview(s):
            self.assertIsNone(s.ticket_refill)
            s.level, s.stage_price, s.unlimited_fuel = 3, 2, False
            s.ready = Ready("ready", 1234, 3, 6, 0)

        opts = dict(mode="preview", event="special", ticket_refill=dict(event="special", mode="blue", limit=1))
        with patch("ma9_agent.event_refill.ticket_refill_for") as factory, \
                patch.object(Loot, "read"), patch("ma9_agent.android_season.recover_navigation", return_value=True), \
                patch("ma9_agent.android_season.is_mp_weekend_showdown", return_value=False), \
                patch.object(_AndroidSpecial, "play", preview):
            result = run_android_season(self.host, opts, time.monotonic(), AndroidTaskResult, _ticket_settlement)
        factory.assert_not_called()
        self.assertTrue(result.ok)
        self.assertEqual(result.report["starts_sent"], 0)
        self.assertNotIn("ticket_refill", result.report)

    def test_failure_is_terminal_and_never_replays_a_reserved_charge(self):
        ref = Mock()
        def play(s):
            self.configure(s)
            ref.refill.side_effect = Denied("补票操作未确认，不会重复点击")
            ref.report.return_value = {"pending": True}
            s.play_one()
        opts = {"mode": "race", "event": "special", "rounds": 1}
        with patch("ma9_agent.event_refill.ticket_refill_for", return_value=ref) as factory, \
                patch.object(Loot, "read"), patch("ma9_agent.android_season.recover_navigation", return_value=True), \
                patch("ma9_agent.android_season.is_mp_weekend_showdown", return_value=False), \
                patch.object(_AndroidSpecial, "play", play):
            result = run_android_season(self.host, opts, time.monotonic(), AndroidTaskResult, _ticket_settlement)
        self.assertEqual((result.ok, result.status), (False, "safety_stopped"))
        self.assertEqual(result.report["ticket_refill"], {"pending": True})
        self.assertEqual(result.report["starts_sent"], 0)
        self.assertIn("不会重复点击", result.summary)
        self.assertEqual(ref.refill.call_count, 1)
        factory.assert_called_once_with(opts, "season_events", "special", self.root)

    def _controller(self, s, policy, *, left="paid", delivered=True):
        """Only the image classifier, clock and device callbacks are simulated here."""
        event = s.args.kind
        options = dict(event=event, mode="race", ticket_refill=dict(
            event=event, mode=policy, limit=1 if policy == "blue" else 0))
        if isinstance(s.ticket_refill, Mock):
            s.ticket_refill = ticket_refill_for(options, "season_events", event, self.root)
        s.visible = "hub"
        touches = []
        plus, choice, close = (1220, 110), (450, 500), (1160, 190)
        s.hub.side_effect = lambda: s.visible == "hub"
        s.read.side_effect = lambda *args: setattr(s, "frame", s.frame.copy())

        def read_panel(*args, **kwargs):
            if s.visible == "hub":
                return None
            return NS(left=left, tickets=s.inventory.tickets, price=50 if left == "paid" else None,
                      left_point=choice, close_point=close, right="ad", right_point=None,
                      free_full_remaining=1 if left == "free_full" else None)

        def device(x, y):
            touches.append((x, y))
            if (x, y) == plus:
                self.assertEqual(s.visible, "hub")
                s.visible = "offer"
            elif (x, y) == close:
                self.assertEqual(s.visible, "offer")
                s.visible = "hub"
            else:
                self.assertEqual((x, y), choice)
                self.assertEqual(s.visible, "offer")
                self.assertTrue(pending_event_refill(self.root))
                if not delivered:
                    return False
                s.inventory = replace(s.inventory, tickets=s.top_up, balance=(
                    s.inventory.balance[0] - s.charge, s.inventory.balance[1]))
                s.visible = "hub"
            return True

        fakes = {
            "ma9_agent.event_ticket_panel": NS(read_ticket_panel=read_panel, read_full_notice=lambda *a, **k: None),
            "ma9_agent.event_ticket_entry": NS(find_ticket_plus=lambda *args, **kw: plus),
        }
        for replacement in (patch.dict(sys.modules, fakes), patch.object(s.ctx.port, "tap", device),
                            patch("ma9_agent.android_season.wait_or_stop")):
            replacement.start()
            self.addCleanup(replacement.stop)
        return touches, plus, choice, close

    def test_android_entry_passes_a_single_real_controller_and_reports_spend(self):
        opts = dict(mode="race", event="special", stage=3, rounds=1,
                    ticket_refill=dict(event="special", mode="blue", limit=1))

        def play(s):
            self.configure(s, count=0)
            s.charge = 50
            touches, plus, choice, _ = self._controller(s, "blue")
            self.assertTrue(s.play_one())
            self.assertEqual(touches, [plus, choice])
            self.assertIs(s.ticket_refill, ticket_refill_for(opts, "season_events", "special", self.root))

        with patch.object(Loot, "read"), patch("ma9_agent.android_season.recover_navigation", return_value=True), \
                patch("ma9_agent.android_season.is_mp_weekend_showdown", return_value=False), \
                patch.object(_AndroidSpecial, "play", play):
            result = run_android_season(self.host, opts, time.monotonic(), AndroidTaskResult, _ticket_settlement)
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(result.report["starts_sent"], 1)
        self.assertEqual(result.report["ticket_refill"]["blue_spent"], 50)
        self.assertEqual(result.report["ticket_refill"]["paid_used"], 1)
        self.assertEqual(result.report["rounds"][0]["blue_before"], 950)
        self.assertEqual(result.report["rounds"][0]["blue_after"], 950)

    def test_real_controller_limit_persists_across_rounds_and_returns_to_same_stage(self):
        s = self.session(count=0, rounds=2)
        s.top_up, s.charge = 2, 50
        touches, plus, choice, close = self._controller(s, "blue")
        self.assertTrue(s.play_one())
        self.assertFalse(s.play_one())
        self.assertEqual(touches, [plus, choice, plus, close])
        self.assertEqual((s.remaining, len(s.rounds)), (1, 1))
        self.assertEqual(s.rounds[0]["blue_before"], 950)
        self.assertEqual(s.ticket_refill.report()["paid_used"], 1)
        self.assertFalse(pending_event_refill(self.root))

    def test_real_controller_free_only_never_clicks_paid_offer_or_ad(self):
        s = self.session("rampage", count=0)
        touches, plus, _, close = self._controller(s, "free")
        self.assertFalse(s.play_one())
        self.assertEqual(touches, [plus, close])
        self.assertEqual(s.ticket_refill.report()["blue_spent"], 0)
        self.assertEqual(s.ledger.used(), 0)

    def test_real_controller_free_full_uses_no_paid_quota(self):
        s = self.session("rampage", count=0)
        touches, plus, choice, _ = self._controller(s, "free", left="free_full")
        self.assertTrue(s.play_one())
        self.assertEqual(touches, [plus, choice])
        self.assertEqual(s.ticket_refill.report()["free_used"], 1)
        self.assertEqual(s.ticket_refill.report()["paid_used"], 0)
        self.assertEqual(s.rounds[0]["blue_before"], 1000)

    def test_real_controller_uncertain_left_action_retains_pending_intent(self):
        s = self.session(count=0)
        touches, plus, choice, _ = self._controller(s, "blue", delivered=False)
        with self.assertRaises(Denied):
            s.play_one()
        self.assertEqual(touches, [plus, choice])
        self.assertTrue(pending_event_refill(self.root))
        self.assertEqual(s.ledger.used(), 0)
        s.tap.assert_not_called()
