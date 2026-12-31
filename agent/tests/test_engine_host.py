"""The adapters around existing selection, driving and daily sessions. No device and no MaaFramework."""
import errno
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

from engine_kit import Rig, Screen, VirtualClock, car, spec
from ma9_agent import daily_events, daily_loot
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan, day_start
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.daily_flow import DailyJob
from ma9_agent.engine.evidence import Car, PageCatalog, Vote
from ma9_agent.engine.gateway import Observer, Stopped
from ma9_agent.engine.host import ClassicHost, DailyHost, Host, _hooked, build_campaign, classify, run_campaign
from ma9_agent.engine.mp_flow import Choice, Drive
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.recovery import Fault, FaultError
from ma9_agent.runtime_config import RuntimeConfig

ROOT = Path(__file__).resolve().parents[2]


def context(**extra):
    return SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=None), **extra)


class Session:
    """What the adapters rely on, with the round reduced to its four moments."""

    script = ("start", "enter", "finish", "settle")
    error = None
    taps = []
    coins, closing = 2500, (515, 2501)
    receipt_coins = 2500                        # On the result page.
    map_source, text, summary = "loading_ocr", "", {}
    goals = {}                                  # Of each visited cup. True when something is left to win.
    frame = car((500, 1), "开始", price=1, tickets=3)

    def __init__(self, ctx, root, log, args=None):
        self.args, self.stage = args, ""
        self.base = SimpleNamespace(balance=(500, 1), tickets=3, price=1, goals=())
        self.ready = SimpleNamespace(car="Ferrari J50", rating=3229, fuel=3, capacity=3, tickets=3)
        self.receipts = []

    def read(self):
        pass

    def play_event(self):
        return True

    def tap(self, x, y, why):
        self.taps.append(why)

    def record(self, event, **info):
        pass

    def start_race(self):
        self.tap(640, 312, "start")

    def drive(self, strategy):
        return True

    def play(self):
        self.tap(1, 1, "open")
        for step in self.script:
            if step == "start":
                self.start_race()
            elif step == "enter":
                self.record("strategy_bound")
            elif step == "finish":
                self.drive(None)
                self.receipt_coins = type(self).receipt_coins       # Read after the race, like all of its results.
            elif step == "hud":
                self.summary = dict(race_started=True)
                self.record("drive")
            elif step == "cups":
                for pending in self.goals:
                    self.base.goals = (SimpleNamespace(pending=pending),)
                    self.play_event()
            elif step == "settle":
                self.base.balance = self.closing
                self.record("race_receipt", coins=self.coins)
                self.receipts.append(dict(time="01:20.000"))
        if self.error:
            raise self.error


CAR_PAGE = car((500, 1), "开始", price=1, tickets=3)   # The word is where the fake session taps.


class DailyTests(unittest.TestCase):
    def round(self, script=Session.script, error=None, page=CAR_PAGE, **fields):
        self.session = type("Fake", (Session,), dict(script=script, error=error, taps=[], **fields))
        after = Screen("menu") if page is CAR_PAGE else page
        rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: after if "start" in self.session.taps else page)
        self.addCleanup(rig.close)
        self.port = DailyHost(SimpleNamespace(
            context=context(event_start_attempted=True), root=ROOT, data_root=ROOT, folder=rig.folder, clock=rig.clock,
            gateway=rig.gateway, observer=rig.gateway.observer, stopping=lambda: rig.stop, journal=rig.journal), "cups")
        self.job = DailyJob("daily.cups", rig.gateway, rig.clock, self.port, journal=rig.journal)
        return self.play(), rig, self.session

    def play(self):
        with mock.patch.object(daily_events, "DailyEvents", self.session):
            return self.job.run()

    def phases(self, rig):
        return [e.phase for e in rig.ledger.entries.values()]

    def test_a_complete_round_is_booked_with_its_receipt(self):
        outcome, rig, session = self.round()
        self.assertEqual((outcome.result, outcome.facts["coins"]), ("round", 2500))
        self.assertEqual((self.phases(rig), session.taps), ([L.BOOKED], ["open", "start"]))
        entry, = rig.ledger.entries.values()
        self.assertEqual((entry.facts["before"], entry.facts["after"], entry.facts["net"]), ((500, 1), [515, 2501], 2500))

    def test_a_round_whose_coins_did_not_arrive_does_not_count(self):
        for closing, reason in (((500, 1), "balance_disagrees"), ((500, 2500), "balance_disagrees")):
            outcome, rig, _ = self.round(closing=closing)
            self.assertEqual((outcome.result, outcome.facts["reason"], self.phases(rig)),
                             ("uncredited", reason, [L.UNCREDITED]))

    def test_a_changed_counter_does_not_lock_a_completed_round(self):
        for closing in ((499, 5000), (500, 0)):
            outcome, rig, _ = self.round(closing=closing)
            if closing[0] < 500:
                self.assertEqual(outcome.fault, Fault.WALLET)
                self.assertTrue(rig.ledger.in_flight)
                self.assertEqual(rig.ledger.income(), {})
            else:
                self.assertIsNone(outcome.fault, closing)
                self.assertFalse(rig.ledger.in_flight)

    def test_a_balance_that_does_not_fit_is_settled_by_the_numbers(self):
        """Legacy reports with an explicit error remain distinct from a changed numeric observation."""
        for sentence, seen, fault, phase in (
                ("赛后余额下降，暂停", None, Fault.WALLET, L.ENTERED), ("blue balance changed", None, Fault.WALLET, L.ENTERED),
                ("结算余额异常", None, Fault.WALLET, L.ENTERED), ("寻车赛事蓝币余额变化，请核对", (400, 1), None, L.UNCREDITED),
                ("复核期间奖励卡、余额或票数变化", (500, 0), None, L.UNCREDITED),
                ("blue balance changed", (510, 1), None, L.UNCREDITED), ("复核期间奖励卡、余额或票数变化", None, None, L.UNCREDITED)):
            with self.subTest(sentence, seen=seen), mock.patch.object(DailyHost, "_steady_balance", lambda port: seen):
                outcome, rig, _ = self.round(("start", "enter"), RuntimeError(sentence))
                self.assertEqual((outcome.fault, self.phases(rig)), (fault, [phase]))
        for sentence, seen, fault in (("选车时余额不一致", None, Fault.TRANSIENT), ("选车时余额不一致", (500, 1), Fault.TRANSIENT),
                                      ("选车时余额不一致", (499, 1), Fault.TRANSIENT), ("切换杯赛后余额变化", (500, 0), Fault.TRANSIENT)):
            with self.subTest(sentence, seen=seen), mock.patch.object(DailyHost, "_steady_balance", lambda port: seen):
                outcome, rig, _ = self.round((), RuntimeError(sentence))
                self.assertEqual((outcome.fault, self.phases(rig)), (fault, []))
                self.assertEqual(rig.gateway.purse.known, seen or (500, 1))

    def test_the_balance_is_read_from_the_page_that_is_left(self):
        for readings, pair, pause in (([(5, 1)] * 3, (5, 1), 0), ([(5, 1), (4, 1)] * 4, None, 0), ([None] * 8, None, 0),
                                      ([None, (5, 1), None, (6, 1), (6, 1), (6, 1)], (6, 1), 0), ([(5, 1)] * 8, None, 6)):
            looks, clock = iter(readings), VirtualClock()
            capture = mock.Mock(side_effect=lambda: clock.sleep(pause) or "frame")
            host = SimpleNamespace(clock=clock, observer=Observer(capture, lambda frame: [], PageCatalog([], visual=lambda f: False),
                                                                  clock, lambda: False))
            with mock.patch(
                "ma9_agent.engine.host.parse_top_bar_currencies",
                lambda rows, frame=None: (
                    dict(blue_tokens=p[0], coins=p[1]) if (p := next(looks)) else dict(blue_tokens=None, coins=None)
                ),
            ):
                self.assertEqual(DailyHost(host)._steady_balance(), pair)
        capture.side_effect = RuntimeError("no frame")
        self.assertIsNone(DailyHost(host)._steady_balance())
        capture.side_effect = Stopped
        self.assertRaises(Stopped, DailyHost(host)._steady_balance)

    def test_a_start_needs_something_that_was_read_before_it_counts_as_entered(self):
        for fields, phase in ((dict(map_source="unreadable"), L.UNCREDITED), (dict(text="性能分 开始"), L.UNCREDITED),
                              (dict(), L.UNCREDITED)):
            _, rig, _ = self.round(("start", "enter"), RuntimeError("race uncertain"), **fields)
            self.assertEqual(self.phases(rig), [phase], fields)
        _, rig, _ = self.round(("start", "enter", "hud"), RuntimeError("race uncertain"), map_source="unreadable")
        self.assertEqual(self.phases(rig), [L.UNCREDITED])       # The display of the race was there.

    def test_the_coins_come_from_the_result_page(self):
        for fields, expected in ((dict(coins=2600, closing=(500, 2601)), ("round", 2500, "result")),
                                 (dict(receipt_coins=None), ("round", 2500, "balance")),
                                 (dict(receipt_coins=None, coins=0, closing=(500, 1)), ("uncredited", None, None)),
                                 (dict(coins=0, closing=(500, 1)), ("uncredited", None, None))):
            outcome, rig, _ = self.round(**fields)
            entry, = rig.ledger.entries.values()
            self.assertEqual((outcome.result, entry.facts.get("coins"), entry.facts.get("source")), expected, fields)

    def test_a_verified_round_survives_a_later_failure(self):
        for error in (RuntimeError("赛道未能连续确认，本局已结算"), RuntimeError("无法确认每日赛事入口"), KeyError("x")):
            outcome, rig, _ = self.round(error=error)
            self.assertEqual((outcome.result, self.phases(rig)), ("round", [L.BOOKED]))
            self.assertIn("after_the_round", [e for e, _ in rig.events])

    def test_a_hard_fault_after_a_verified_round_is_reported_and_the_round_counts(self):
        full = OSError(errno.ENOSPC, "No space left on device")
        hidden = RuntimeError("无法确认每日赛事入口")
        hidden.__cause__ = full
        for error, fault in ((full, Fault.HOST), (hidden, Fault.HOST), (PermissionError(errno.EACCES, "denied"), Fault.HOST),
                             (RuntimeError("账号在其他设备登录"), Fault.SESSION), (RuntimeError("活动票扣款待核对"), Fault.SPENDING)):
            outcome, rig, _ = self.round(error=error)
            self.assertEqual((outcome.fault, self.phases(rig), rig.ledger.income()),
                             (fault, [L.BOOKED], {"daily.cups": (1, 2500)}), repr(error))
        with mock.patch.object(DailyHost, "_steady_balance", lambda port: None):
            outcome, rig, _ = self.round(error=RuntimeError("赛后余额下降，暂停"))
        self.assertEqual((outcome.fault, rig.ledger.in_flight), (Fault.WALLET, True))   # Its receipt is worth nothing.

    def test_a_storage_fault_is_one_in_every_activity(self):
        """A lost device raises the same kind of exception, and restarting the client may help there."""
        for error, fault in ((OSError(errno.ENOSPC, "full"), Fault.HOST), (OSError(errno.EIO, "disk"), Fault.HOST),
                             (OSError(errno.EHOSTUNREACH, "adb"), Fault.TRANSIENT), (ConnectionResetError(10054, "adb"), Fault.TRANSIENT),
                             (FileNotFoundError(errno.ENOENT, "one picture of one event"), Fault.TRANSIENT),
                             (TimeoutError(110, "adb"), Fault.TRANSIENT), (OSError("adb"), Fault.TRANSIENT)):
            outcome, rig, _ = self.round((), error)
            self.assertEqual((outcome.fault, self.phases(rig)), (fault, []), repr(error))

    def test_an_unwritable_ledger_ends_everything(self):
        with mock.patch("os.fsync", side_effect=OSError("disk full")):
            outcome, rig, session = self.round()
        self.assertEqual((outcome.fault, session.taps), (Fault.HOST, ["open"]))

    def test_the_cups_are_done_when_every_one_of_them_is(self):
        for goals, result in (([False] * 5, "goal"), ([True] * 4 + [False], "empty"), ([False] * 4, "empty"), ([], "empty")):
            self.assertEqual(self.round(("cups",), goals=goals)[0].result, result, goals)

    def test_the_start_of_a_session_needs_the_same_proof_as_any_other(self):
        for name, page, fault in (
                ("no button", car((500, 1)), Fault.TRANSIENT), ("another page", car((500, 1), "开始", page="menu"), Fault.TRANSIENT),
                ("a price", car((500, 1), "开始", "¥6"), Fault.TRANSIENT),
                ("a question", car((500, 1), "开始", "是否"), Fault.TRANSIENT),
                ("a purchase", car((500, 1), "开始", "购买", "确定"), Fault.SPENDING),
                ("TouchDrive off", car((500, 1), "开始", touchdrive=False), Fault.TRANSIENT),
                ("TouchDrive unknown", car((500, 1), "开始", touchdrive=None), Fault.TRANSIENT),
                ("no fuel", car((500, 1), "开始", fuel=0), Fault.TRANSIENT),
                ("no balance", car((500, None), "开始"), Fault.TRANSIENT),
                ("another balance", car((501, 1), "开始"), Fault.TRANSIENT),
                ("a smaller balance", car((499, 1), "开始"), Fault.WALLET)):
            with self.subTest(name):
                page.facts.update(price=1, tickets=3)
                outcome, rig, session = self.round(page=page)
                if "balance" in name:
                    self.assertEqual((outcome.fault, session.taps, self.phases(rig)), (None, ["open", "start"], [L.BOOKED]))
                else:
                    self.assertEqual((outcome.fault, session.taps, self.phases(rig)), (fault, ["open"], [L.CANCELLED]))

    def test_nothing_to_play(self):
        outcome, rig, _ = self.round(())
        self.assertEqual((outcome.result, self.phases(rig)), ("empty", []))

    def test_a_second_start_in_one_run_is_never_sent(self):
        outcome, rig, session = self.round(("start", "enter", "finish", "start"))
        self.assertEqual(session.taps.count("start"), 1)
        self.assertEqual((outcome.fault, rig.ledger.current.phase), (Fault.START_UNKNOWN, L.FINISHED))

    def test_a_break_after_the_start_is_accounted_for_by_the_chart(self):
        outcome, rig, _ = self.round(("start",), RuntimeError("赛道未确认"))
        self.assertEqual((outcome.fault, self.phases(rig)), (None, [L.UNCREDITED]))
        outcome, rig, _ = self.round(("start", "enter"), RuntimeError("赛道未确认"))
        self.assertEqual((outcome.result, self.phases(rig)), ("uncredited", [L.UNCREDITED]))

    def test_a_known_result_is_kept_when_the_session_cannot_settle(self):
        """The end of the race, its result and the balance are three questions. The engine answers the last one itself."""
        for coins, closing, result in ((200, 201, ("round", 200)), (200, 200, ("uncredited", None)), (None, 201, ("uncredited", None))):
            page = Screen("home", dict(blue_tokens=500, coins=closing))
            self.session = type("Fake", (Session,), dict(script=("start", "enter", "finish"), taps=[], receipt_coins=coins,
                                                         error=RuntimeError("unstable hub or balance")))
            rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: page if "start" in self.session.taps else CAR_PAGE)
            self.addCleanup(rig.close)
            port = DailyHost(SimpleNamespace(context=context(), root=ROOT, data_root=ROOT, folder=rig.folder, clock=rig.clock,
                                             observer=rig.gateway.observer, stopping=lambda: rig.stop, journal=rig.journal), "cups")
            self.job = DailyJob("daily.cups", rig.gateway, rig.clock, port, journal=rig.journal)
            with mock.patch.object(DailyHost, "_steady_balance", lambda port: None):
                outcome = self.play()
            entry, = rig.ledger.entries.values()
            self.assertEqual((outcome.result, entry.facts.get("coins")), result, (coins, closing, outcome))

    def test_the_result_of_an_older_race_says_nothing_about_this_one(self):
        """An independent review found it: a hunt closes a result that was left open, and only then starts its own race."""
        for script, start in ((("start", "enter"), True), ((), False)):
            page = Screen("home", dict(blue_tokens=500, coins=2701))
            self.session = type("Fake", (Session,), dict(script=script, taps=[], error=RuntimeError("race uncertain")))
            rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: page if "start" in self.session.taps else CAR_PAGE)
            self.addCleanup(rig.close)
            port = DailyHost(SimpleNamespace(context=context(), root=ROOT, data_root=ROOT, folder=rig.folder, clock=rig.clock,
                                             gateway=rig.gateway, observer=rig.gateway.observer,
                                             stopping=lambda: rig.stop, journal=rig.journal), "hunt")
            self.job = DailyJob("daily.hunt", rig.gateway, rig.clock, port, journal=rig.journal)
            began = rig.clock.now
            outcome = self.play()
            self.assertEqual(rig.ledger.income(), {}, outcome)
            self.assertEqual([(e.phase, e.facts["reason"]) for e in rig.ledger.entries.values()],
                             [(L.UNCREDITED, "no_result")] if start else [])
            self.assertEqual(rig.clock.now - began > 15, start)     # Nothing but menus for all that time ended it.

    def test_a_hard_fault_after_the_start_is_not_covered_by_the_menu(self):
        for sentence, fault in (("账号在其他设备登录", Fault.SESSION), ("活动票扣款待核对", Fault.SPENDING)):
            outcome, rig, _ = self.round(("start", "enter"), RuntimeError(sentence))
            self.assertEqual((outcome.fault, self.phases(rig)), (fault, [L.ENTERED]))

    def test_a_break_before_the_start_costs_nothing(self):
        for error, fault in ((RuntimeError("网络异常"), Fault.NETWORK), (OSError("adb"), Fault.TRANSIENT),
                             (KeyError("x"), Fault.BUG), (RuntimeError("购买窗口"), Fault.SPENDING)):
            with self.subTest(repr(error)):
                outcome, rig, _ = self.round((), error)
                self.assertEqual((outcome.fault, self.phases(rig)), (fault, []))

    def test_an_old_event_page_is_left_before_it_is_read_again(self):
        _, rig, _ = self.round(())
        arrived = Outcome("finished", "arrived", "navigate")
        with mock.patch("ma9_agent.engine.nav.run_navigate_to", return_value=arrived) as leave:
            self.play()
            leave.assert_not_called()
            rig.clock.now += 86400
            self.play()
            self.session.error = RuntimeError(DailyHost.MISSING)
            self.assertEqual(self.play().result, "missing")
            self.assertEqual(leave.call_count, 1)
            self.session.error = None
            self.play()
            self.assertEqual((leave.call_count, leave.call_args.args[1]), (2, "home.*"))

    def test_a_missing_event_is_looked_for_after_the_refresh_and_restarts_the_client_once(self):
        _, rig, _ = self.round((), RuntimeError(DailyHost.MISSING))
        rig.clock.now += day_start(rig.clock.wall()) + 86400 - 120 - rig.clock.wall()  # 23:58.
        restarts, visits = [], []
        campaign = Campaign([Plan(self.job, renewed_daily=True)], rig.ledger, rig.clock, rig.folder / "board.json",
                            restart=lambda: restarts.append(rig.clock.wall()) or True, journal=rig.journal)
        campaign.board["daily.cups"].rechecked = campaign.refreshed = "yesterday was used up"
        run = self.job.run
        self.job.run = lambda: visits.append(rig.clock.wall()) or run()
        midnight = day_start(rig.clock.wall()) + 86400
        arrived = Outcome("finished", "arrived", "navigate")
        with mock.patch("ma9_agent.engine.nav.run_navigate_to", return_value=arrived), \
                mock.patch.object(daily_events, "DailyEvents", self.session):
            campaign.run(seconds=1200)
        after = [round(t - midnight) for t in visits if t > midnight - 1]
        self.assertGreaterEqual(min(after), 300)
        self.assertEqual(len(restarts), 2)          # One for the evening before, one for the new day.
        self.assertGreater(restarts[1], midnight + 300)
        self.assertEqual(len([t for t in visits if t > midnight]), 3)  # First look, second look, after the restart.

    def test_a_stop_is_not_a_failure(self):
        self.assertEqual(self.round((), RuntimeError("stop"))[0].kind, "stopped")

    def test_sentences_become_kinds(self):
        for reason, fault in {"账号在其他设备登录": Fault.SESSION, "与服务器断开连接": Fault.NETWORK,
                              "活动票扣款待核对": Fault.SPENDING, "等待车库超时": Fault.STUCK,
                              "赛后余额下降，暂停": Fault.WALLET, "开赛前蓝币或金币与赛事页不符": Fault.WALLET,
                              "blue balance changed": Fault.WALLET, "balance drift": Fault.WALLET,
                              "unverified payout": Fault.WALLET, "车辆列表复核时页面或余额变化": Fault.TRANSIENT,
                              "unstable hub or balance": Fault.TRANSIENT, "车辆列表复核前余额不可读": Fault.TRANSIENT,
                              "popup guard: concurrent_login": Fault.SESSION, "popup:concurrent_login": Fault.SESSION,
                              "account_conflict": Fault.SESSION, "未识别页面": Fault.TRANSIENT}.items():
            self.assertEqual(classify(reason), fault, reason)

    def test_a_full_disk_at_the_receipt_itself_does_not_lose_the_round(self):
        """The real sessions write their receipt down before they keep it."""
        def record(session, event, **info):
            if event in ("race_receipt", "payout"):
                raise OSError(errno.ENOSPC, "No space left on device")
        outcome, rig, _ = self.round(record=record)
        self.assertEqual((outcome.fault, self.phases(rig), rig.ledger.income()),
                         (Fault.HOST, [L.BOOKED], {"daily.cups": (1, 2500)}))
        with self.assertRaises(ValueError):
            DailyHost(SimpleNamespace(), "loot").play(SimpleNamespace())

    def cup_storage_round(self, error):
        def play(session):
            session.start_race()
            session.record("strategy_bound")
            session.drive(None)
            session.base.balance = (500, 2501)
            session.record("race_receipt", coins=2500, time="01:20.000")
            raise error

        fake = type("Events", (Session,), dict(taps=[], play=play))
        rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: Screen("menu") if "start" in fake.taps else CAR_PAGE)
        self.addCleanup(rig.close)
        port = DailyHost(SimpleNamespace(context=context(), root=ROOT, data_root=ROOT, folder=rig.folder, clock=rig.clock,
                                         observer=rig.gateway.observer, stopping=lambda: rig.stop, journal=rig.journal), "cups")
        with mock.patch.object(daily_events, "DailyEvents", fake):
            return DailyJob("daily.cups", rig.gateway, rig.clock, port, journal=rig.journal).run(), rig

    def test_a_race_counts_when_only_its_recording_could_not_be_stored(self):
        """An independent review found it: below 2 GiB of space every settled round of a session was lost."""
        for error, kind, fault in ((RuntimeError("tape unavailable: low_disk_space"), "failed", Fault.HOST),
                                   (OSError("2770472 requested and 0 written"), "failed", Fault.HOST),
                                   (RuntimeError("tape unavailable: busy"), "finished", None),
                                   (OSError(errno.ENOSPC, "No space left on device"), "failed", Fault.HOST)):
            outcome, rig = self.cup_storage_round(error)
            self.assertEqual((outcome.kind, outcome.fault, self.phases(rig), rig.ledger.income()),
                             (kind, fault, [L.BOOKED], {"daily.cups": (1, 2500)}), error)


class RealSessionTests(unittest.TestCase):
    """The start of the real sessions is one tap. If that ever changes, these fail before a device sees it."""

    def start(self, kind, verified, **fields):
        order = []

        def launch(send, *, at, before, **chosen):
            self.assertEqual((at, before, chosen), ((1060, 650), (500, 1), verified))  # What the engine needs to check it.
            order.append("ledger")
            send()

        hooks = SimpleNamespace(launch=launch)
        session = object.__new__(_hooked(kind, hooks))
        session.__dict__.update(ctx=context(), frame="shown", run_progress=None, check=lambda: None,
                                check_start_budget=lambda: None, record=lambda *a, **k: None,
                                _pt=lambda p, *a: p, **fields)
        with mock.patch.object(daily_loot, "click", lambda *a: order.append("tap") or True):
            session.start_race()
            self.assertEqual(order, ["ledger", "tap"])
            session.tap(1, 1, "anything else")
        self.assertEqual(order, ["ledger", "tap", "tap"])

    def test_loot(self):
        self.start(daily_loot.Loot, dict(car=Car(None, 3229, 5, 4), tickets=None, price=0, shown="shown"), slot_balance=(500, 1),
                   car_detail=dict(rating=3229), fuel_detail=dict(fuel_cur=4, fuel_max=5))
        with self.assertRaises(AttributeError):      # No verified car, no start.
            self.start(daily_loot.Loot, None, slot_balance=(500, 1))

    def test_events(self):
        ready = SimpleNamespace(car="x", rating=3229, fuel=1, capacity=5, tickets=2)
        self.start(daily_events.DailyEvents, dict(car=Car(None, 3229, 5, 1), tickets=2, price=1, shown="shown"), racing=True, remaining=1, start_reads=1, hunt=False, ready=ready,
                   plate_proof=SimpleNamespace(proved=False),
                   base=SimpleNamespace(price=1, balance=(500, 1)), read=lambda *a: None, _launch_observation=lambda: ready,
                   authorize_start=lambda: None)

    def test_a_second_input_inside_the_start_is_refused(self):
        class Twice(Session):
            taps = []

            def start_race(self):
                self.tap(1, 2, "start")
                self.tap(1, 2, "again")

        session = _hooked(Twice, SimpleNamespace(launch=lambda send, **_: send()))(None, None, None)
        with self.assertRaisesRegex(ValueError, "second input"):
            session.start_race()
        self.assertEqual(session.taps, ["start"])


class BalanceTests(unittest.TestCase):
    """The balance loops of the real sessions, around a stream of readings. They believe two, and an income needs three."""

    A, B, MISREAD = (500, 2501), (500, 2701), (499, 2501)

    def settle(self, kind, stream, *, capture=.1, reading=.3, act=None):
        """What the session hands over, and the readings it needed. ``None`` in the stream cannot be read."""
        clock, stream, reads = VirtualClock(), iter(stream), []

        def balance(*_, **__):
            reads.append(next(stream))
            return reads[-1]
        before = lambda *_: act and act(session, len(reads) + 1)     # Between a picture and the look at its balances.
        fields = dict(ctx=context(), n=0, frame=None, record=lambda *a, **k: None, guard=before, hub=lambda: True,
                      reader=SimpleNamespace(capture=None, read=lambda *a: clock.sleep(reading) or []))
        base = type("Real", (kind,), {name: staticmethod(value) if callable(value) else value for name, value in fields.items()})
        if kind is daily_events.DailyEvents:
            for name, value in dict(hub_button=lambda s: True, ranking=lambda s: before(), hunt=False, grade="cups", args=None,
                                    hub_issue="活动、票数、余额或进度连续两次读取不一致",
                                    observe_hub=lambda s: before() or (pair := balance()) and daily_events.Hub("cup", 1, 3, pair, ())).items():
                setattr(base, name, value)
        frame = np.zeros((720, 1280, 3), np.uint8)
        session = object.__new__(_hooked(base, SimpleNamespace(), clock))
        timer = SimpleNamespace(monotonic=clock.monotonic)
        numbers = lambda *a, **k: dict(zip(("blue_tokens", "coins"), balance() or (None, None)))
        with mock.patch.object(daily_loot, "wait_or_stop", lambda ctx, delay: clock.sleep(delay)), \
                mock.patch.object(daily_loot, "capture_page", lambda *a: clock.sleep(capture) or frame), \
                mock.patch.object(daily_loot, "time", timer), mock.patch("ma9_agent.mp_stats.parse_top_bar_currencies", numbers):
            session.read()
            try:
                return session.stable_hub_balance(), reads
            except RuntimeError as exc:
                return classify(str(exc)), reads

    def test_a_session_reads_on_until_three_neighbouring_frames_agree(self):
        a, b, misread = self.A, self.B, self.MISREAD
        for kind in (daily_loot.Loot, daily_events.DailyEvents):
            for stream, result in (([a] * 9, a), ([a, a, b, b, b, b, b], b), ([a, None, a, a, None, a, a, a, a, a], a),
                                   ([a, a, misread, misread, misread, misread], misread)):       # A fall is handed over as one.
                found, reads = self.settle(kind, stream)
                self.assertEqual((found, reads[-3:]), (result, [result] * 3), (kind, stream))
                self.assertLessEqual(len(reads), len(stream))

    def test_it_never_believes_what_does_not_come_to_rest(self):
        a, b = self.A, self.B
        for kind in (daily_loot.Loot, daily_events.DailyEvents):
            for stream in ([a, a, b, b] * 30, [None] * 99, [a, a, None] * 30):
                found, reads = self.settle(kind, stream)
                self.assertEqual(found, Fault.TRANSIENT, (kind, stream[:4]))
                self.assertLess(len(reads), 50)

    def test_frames_that_lie_too_far_apart_are_no_neighbours(self):
        for kind in (daily_loot.Loot, daily_events.DailyEvents):
            self.assertEqual(self.settle(kind, [self.A] * 99, capture=2.6)[0], Fault.TRANSIENT)      # From request to answer.
            self.assertEqual(self.settle(kind, [self.A] * 99, reading=3.5)[0], self.A)       # Reading text ages no picture.

    def test_an_input_between_two_readings_starts_over(self):
        def once(send):
            done = []

            def act(session, n):
                if n == 3 and not done:
                    done.append(n)
                    session.check = lambda: None
                    with mock.patch.object(daily_loot, "click", lambda *a: True), \
                            mock.patch.object(daily_events, "touch_swipe", lambda *a: True):
                        send(session)
            return act
        tap, swipe = once(lambda s: s.tap(1, 1, "anything")), once(lambda s: s.swipe((1, 1), (9, 1)))
        # The input comes while the third one is under way. Three have to follow it, and a swipe takes the first by itself.
        for kind, act, readings in (
                (daily_loot.Loot, None, 3), (daily_loot.Loot, once(lambda s: s.tap(1, 1, "anything")), 6),
                (daily_events.DailyEvents, None, 3), (daily_events.DailyEvents, tap, 6), (daily_events.DailyEvents, swipe, 5)):
            self.assertEqual(len(self.settle(kind, [self.A] * 9, act=act)[1]), readings, (kind, readings))

    def test_a_hunt_with_nothing_to_swipe_to_is_read_and_not_swiped_again(self):
        """An independent review found it: every new look swiped once more, and so its readings never added up."""
        hub = daily_events.Hub(daily_events.screen.MACH, 1, 5, self.A, ())
        for moves, change in ((True, None), (False, None), (True, 4), (False, 4)):
            clock, swipes, page, looks = VirtualClock(), [], SimpleNamespace(moved=False), []

            def observe(session):
                looks.append(1)
                return replace(hub, tickets=6) if change and len(looks) >= change else hub

            def text(rows, area, *_):
                return "" if page.moved else "寻车赛事包" if area[0] == 976 else "使用"

            def swipe(*_):
                swipes.append(1)
                page.moved = moves
                return True
            fields = dict(ctx=context(), args=SimpleNamespace(evidence=False), hunt=True, grade="hunt", racing=True, n=0, rows=[],
                          frame=np.zeros((720, 1280, 3), np.uint8), label="hunt", hub_issue="", text="", check=lambda s: None,
                          record=lambda s, *a, **k: None, note=lambda s, m: None, hub_button=lambda s: True,
                          ranking=lambda s: False, observe_hub=observe, read=lambda s, delay=0: clock.sleep(delay + .4))
            session = object.__new__(_hooked(type("Real", (daily_events.DailyEvents,), fields), SimpleNamespace(), clock))
            session.read()
            with mock.patch.object(daily_events.screen, "hunt_badges", lambda *a: {"x": False}), \
                    mock.patch.object(daily_events.screen, "text_in", text), mock.patch.object(daily_events, "touch_swipe", swipe), \
                    mock.patch.object(daily_events.screen, "rotation", lambda *a: None):
                found = session.stable_hub()
            self.assertEqual((found.tickets, session._vote.count >= 3), (6 if change else 5, True), (moves, change))
            self.assertLessEqual(len(swipes), 1 if moves or not change else 2)

    def test_looking_twice_at_one_frame_proves_nothing_more(self):
        session = object.__new__(_hooked(Session, SimpleNamespace(), VirtualClock()))
        session._vote = Vote(3)
        for _ in range(5):
            session.read()
            for _ in range(4):
                session._count(self.A)
        self.assertEqual((session._steady, session._vote.count), (self.A, 5))
        session._vote, session._steady = Vote(3), None
        for looked in (True, True, False, True, True):       # Nobody knows what the third one showed.
            session.read()
            if looked:
                session._count(self.A)
        self.assertIsNone(session._steady)

    def test_the_sessions_still_have_what_the_adapter_extends(self):
        for kind in (daily_loot.Loot, daily_events.DailyEvents):
            for name in ("read", "amounts", "stable_hub_balance", "tap", "record", "start_race", "drive", "verified_car"):
                self.assertTrue(callable(getattr(kind, name)), (kind, name))
        self.assertTrue(callable(daily_events.DailyEvents.observe_hub) and callable(daily_events.DailyEvents.stable_hub))

    def test_native_session_interfaces_provide_steady_callbacks_timestamps_day_figures_and_typed_faults(self):
        # 1. Native steady=3 + on_balance callback + verified_day + dual capture timestamps on Loot
        clock = VirtualClock()
        seen_cb = []
        frame = np.zeros((720, 1280, 3), np.uint8)
        session = object.__new__(daily_loot.Loot)
        session.ctx, session.n, session.frame, session.rows, session.text = context(), 0, frame, [], ""
        session.record = lambda *a, **k: None
        session.guard = lambda: None
        session.hub = lambda: True
        session.reader = SimpleNamespace(capture=None, read=lambda *a: clock.sleep(.1) or [])
        seq = iter([self.A, self.A, self.A, self.A])
        session.amounts = lambda: next(seq)
        timer = SimpleNamespace(monotonic=clock.monotonic)
        with mock.patch.object(daily_loot, "wait_or_stop", lambda ctx, d: clock.sleep(d)), \
                mock.patch.object(daily_loot, "capture_page", lambda *a: clock.sleep(.05) or frame), \
                mock.patch.object(daily_loot, "time", timer):
            session.read()
            self.assertLess(session.captured_start_at, session.captured_at)
            got = session.stable_hub_balance(steady=3, on_balance=lambda p, s, d: seen_cb.append((p, s, d)))
        self.assertEqual(got, self.A)
        self.assertEqual(len(seen_cb), 3)
        self.assertTrue(all(s is not None and d is not None and s < d for _, s, d in seen_cb))
        self.assertRegex(session.verified_day, r"^\d{4}-\d{2}-\d{2}$")

        # 2. Native verified_car() with 4-stat performance figures + exact frame
        import test_engine_pages as film
        j50_frame, j50_rows = film.shot(film.J50)
        session.car_detail = dict(vehicle_title="Ferrari J50", rating=3229)
        session.fuel_detail = dict(fuel_cur=5, fuel_max=5)
        session.car_figures = daily_loot.read_performance_figures(j50_frame, j50_rows)
        session.car_frame = j50_frame
        self.assertEqual(len(session.car_figures), 4)
        vc = session.verified_car()
        self.assertEqual(vc["figures"], session.car_figures)
        self.assertIs(vc["shown"], j50_frame)

        # 3. Native SessionFault typed fault_kind honored directly by DailyHost._broke_off
        rig = Rig([])
        self.addCleanup(rig.close)
        host = Host(context(), ROOT, folder=rig.folder)
        dh = DailyHost(host, "cups")
        dh._session, dh._round = SimpleNamespace(start_sent=False), lambda: None
        hooks = SimpleNamespace(balance=lambda *a: None)
        played = dh._broke_off(hooks, daily_loot.SessionFault("custom_msg_without_keywords", "spending"))
        self.assertEqual(played.fault, Fault.SPENDING)


class ClassicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = RuntimeConfig.load(ROOT).load_race_strategies("all_261")

    def setUp(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        self.host = Host(context(), ROOT, folder=rig.folder)
        self.port = ClassicHost(self.host, self.catalog)

    def choose(self, **found):
        with mock.patch("ma9_agent.mp_car_selection.select_mp_car_smart", return_value=found) as call:
            return self.port.choose("黄金"), call

    def test_selection_results(self):
        found = dict(status="selected_ready", performance=dict(rating=3229), detail=dict(fuel_cur=5, fuel_max=5), league="黄金")
        page = dict(figures=("350.5", "80.34", "48.31", "64.48"), score=3229, tank=5, fuel=5)
        for name, facts, choice in (("detail", page, Choice.READY), ("detail", dict(page, score=None), Choice.READY),
                                    ("detail", dict(page, score=3403), Choice.UNSURE), ("detail", dict(page, tank=4), Choice.UNSURE),
                                    ("detail", dict(page, fuel=4), Choice.UNSURE), ("garage", {}, Choice.UNSURE),
                                    ("detail", dict(page, figures=None), Choice.READY)):
            with mock.patch.object(self.host, "identify", return_value=SimpleNamespace(page=name, facts=facts)):
                picked, call = self.choose(**found)      # The engine reads the last frame of the selection as well.
            self.assertEqual((picked.choice, picked.car), (choice, Car.of(facts).or_else(Car(None, 3229, 5, 5)) if choice is Choice.READY else None), facts)
        self.assertTrue(call.call_args.kwargs["require_verified_fuel"])
        empty = dict(status="no_playable_car_found", card_counts=dict(pages=2, complete=9, fuel_known=9, no_oil=9))
        self.assertEqual(self.choose(**empty)[0].choice, Choice.EMPTY)
        for status in ("not_on_car_list", "no_complete_cards", "detail_popup_guard", "position_obstructed"):
            picked = self.choose(status=status)[0]
            self.assertEqual((picked.choice, picked.fault), (Choice.UNSURE, Fault.TRANSIENT), status)
        picked = self.choose(status="account_conflict")[0]
        self.assertEqual((picked.choice, picked.fault), (Choice.UNSURE, Fault.SESSION))
        with self.assertRaises(Stopped):
            self.choose(status="stopped")

    def drive(self, status, joining=False):
        track = SimpleNamespace(method="none", canonical_key=None)
        done = SimpleNamespace(status=status, stop_reason="", accepted_progress=99)
        with mock.patch("ma9_agent.track_recognizer.recognize_mp_track_before_race", return_value=track) as look, \
                mock.patch("ma9_agent.mp_runtime.strategy_decision", return_value=(None, "fallback")), \
                mock.patch("ma9_agent.td_race_adapter.run_td_strategy_race", return_value=done) as run:
            return self.port.drive(lambda: None, joining=joining), look, run.call_args

    def test_driving_results(self):
        self.assertEqual(self.drive("finished_race")[0], Drive.FINISHED)
        for status in ("interrupt", "unconfirmed", "start_timeout", "max_duration"):
            self.assertEqual(self.drive(status)[0], Drive.LOST, status)
        with self.assertRaises(Stopped):
            self.drive("stopped")

    def test_a_race_already_running_is_joined_without_a_strategy(self):
        _, look, call = self.drive("finished_race", joining=True)
        look.assert_not_called()
        self.assertIsNone(call.args[1])
        self.assertTrue(call.kwargs["join_in_progress"] and call.kwargs["smart_drive_fallback"]
                        and call.kwargs["verify_settlement"])

    def test_a_missing_hud_is_named(self):
        for page, facts, expected in (("standings", dict(race_time="01:20"), "receipt:time:01:20"),
                                      ("rewards", {}, "receipt:rewards"), ("conflict", {}, "conflict"),
                                      ("pause", {}, "pause"), ("race", {}, None), (None, {}, None)):
            with mock.patch.object(self.host, "identify", return_value=SimpleNamespace(page=page, facts=facts)):
                self.assertEqual(self.port._gap(None), expected)

    def test_a_stop_request_reaches_every_service(self):
        self.host.context.tasker.stopping = True
        for service in (self.host.capture, lambda: self.host.read_area(None, None, None),
                        lambda: self.host.clock.sleep(1), self.host.gateway.look):
            self.assertRaises(Stopped, service)

    def test_the_whole_campaign_is_built_from_the_project_files(self):
        campaign = build_campaign(self.host, classic=dict(rating=2000), daily=("loot", "cups", "hunt"),
                                  strategies=self.catalog)
        self.assertEqual([p.job.name for p in campaign.plans], ["daily.loot", "daily.cups", "daily.hunt", "classic"])

    def test_a_rehearsal_keeps_its_own_board_and_never_starts(self):
        for preview in (False, True):
            campaign = build_campaign(self.host, classic={}, daily=("loot",), strategies=self.catalog, preview=preview)
            self.assertEqual((campaign.preview, campaign.store.name), (preview, "preview.json" if preview else "board.json"))
            self.assertEqual({p.job.engine.preview for p in campaign.plans}, {preview})

    def test_nothing_starts_without_an_explicit_choice(self):
        from tools.run_engine import options, parse

        chosen = lambda *extra: options(parse(["--address", "x", *extra]))
        plain, live = chosen(), chosen("--live", "--daily", "loot")
        self.assertEqual((plain["preview"], live["preview"]), (True, False))
        self.assertEqual((plain["classic"], list(plain["series"]), plain["daily"]), (None, ["trial"], ["loot"]))
        self.assertEqual((plain["conflict"], plain["retry_refused"], plain["protect_rating"]), ("30m", True, True))
        self.assertFalse(chosen("--stop-on-refused")["retry_refused"])
        self.assertNotIn("resolve_start", plain)
        self.assertEqual(chosen("--resolve-start", "12")["resolve_start"], 12)
        both = chosen("--series", "weekend", "trial", "--strong-cars-only")
        self.assertEqual((both["classic"], both["daily"], list(both["series"].items())),
                         (None, [], [("weekend", dict(allow_weak=False)), ("trial", dict(allow_weak=False))]))
        for given, preview in ((dict(classic={}), True), (dict(classic={}, preview=None), True), (plain, True),
                               (live, False), (both, True)):
            with mock.patch("ma9_agent.engine.host.build_campaign") as build:
                with mock.patch("ma9_agent.engine.host.Host", return_value=self.host):
                    run_campaign(self.host.context, ROOT, given)
            self.assertIs(build.call_args.kwargs["preview"], preview)
        for bad in ({}, dict(classic={}, spend=1), dict(classic={}, hours=0), dict(classic={}, hours=True),
                    dict(daily=["shop"]), dict(series=dict(duel={})), dict(series=["trial"]),
                    dict(classic={}, conflict="now"), dict(classic={}, retry_refused=1),
                    dict(classic={}, protect_rating=None), dict(classic={}, resolve_start="12")):
            with self.assertRaises(ValueError):
                run_campaign(self.host.context, ROOT, bad)

    def test_only_the_named_start_is_released_by_a_person(self):
        ledger = self.host.ledger
        ledger.arm(ledger.reserve("series.trial"))
        ledger.advance(L.UNRESOLVED)
        given = dict(classic={}, preview=False)
        with mock.patch("ma9_agent.engine.host.Host", return_value=self.host), \
                mock.patch("ma9_agent.engine.host.ClassicHost.choose", side_effect=AssertionError):
            report = run_campaign(self.host.context, ROOT, given)
            self.assertEqual(report.status, "halted")
            self.assertIn("--resolve-start 1", report.reason)
            with self.assertRaises(L.StartBlocked):
                run_campaign(self.host.context, ROOT, dict(given, resolve_start=2))
            self.assertTrue(ledger.in_flight)
            with mock.patch("ma9_agent.engine.host.build_campaign"):
                run_campaign(self.host.context, ROOT, dict(given, resolve_start=1))
        self.assertEqual((ledger.entries[1].phase, ledger.entries[1].facts["was"]), (L.RELEASED, L.UNRESOLVED))
        self.assertEqual(ledger.used("series.trial"), 1)

    def test_a_restart_signs_in_again_and_never_happens_with_an_open_start(self):
        purse = self.host.gateway.purse
        purse.check((600, 5))
        session = purse.session
        with mock.patch("ma9_agent.game_client.restart_current", return_value=True) as restart, \
                mock.patch.object(self.host.clock, "sleep"):
            self.assertTrue(self.host.restart())
            self.assertNotEqual(purse.session, session)
            purse.check((500, 1))  # A new baseline, not a loss.
            self.host.ledger.arm(self.host.ledger.reserve("classic"))
            self.assertFalse(self.host.restart())
        self.assertEqual(restart.call_count, 1)

    def test_a_client_that_was_closed_starts_a_new_sign_in_even_if_it_does_not_come_back_in_time(self):
        """An independent review found it: what was spent on another device meanwhile was taken for a loss."""
        purse = self.host.gateway.purse
        for closes, fresh in ((True, True), (False, False)):
            purse.check((600, 5))
            session = purse.session
            with mock.patch("ma9_agent.game_client.restart_current", side_effect=lambda context, confirm, checkpoint: closes and confirm() and None), \
                    mock.patch("ma9_agent.game_client.wake", return_value=dict(status="unavailable")):
                self.assertFalse(self.host.restart())
            self.assertEqual((purse.session != session, purse.known is None), (fresh, fresh))
            if fresh:
                purse.check((500, 1))
                purse.reconnect()
            else:
                purse.check((500, 1))
                self.assertEqual(purse.known, (500, 1))

    def test_the_engine_needs_no_maaframework(self):
        code = ("import sys; sys.modules['maa'] = None\n"
                "import ma9_agent.engine.host, ma9_agent.engine.campaign")
        subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT / "agent")


class AndroidBypassPreviewTests(unittest.TestCase):
    """Android explicit bypass entry (`engine_preview`) and DevicePort.tap pause `_LastCheck` chain."""

    def test_engine_preview_hard_locks_preview_and_rejects_live_overrides(self):
        from tempfile import TemporaryDirectory
        from ma9_agent.android_host import AndroidHostSession, ENGINE_BYPASS_TASK_IDS
        from ma9_agent.engine.campaign import Report

        self.assertIn("engine_preview", ENGINE_BYPASS_TASK_IDS)
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            session = AndroidHostSession(
                bundle_root=ROOT,
                data_root=data,
                capture_fn=lambda: frame,
                ocr_fn=lambda _img, _roi, **_: [],
                tap_fn=lambda x, y, c=0: True,
                swipe_fn=lambda *a: True,
            )
            seen_calls = []

            def fake_run(ctx, root, opts, *, log=None):
                seen_calls.append((ctx, root, dict(opts)))
                if log:
                    log('{"event":"campaign_end","status":"finished"}')
                return Report("finished", "preview_done", {}, {"series.trial": {"reason": "preview"}})

            with mock.patch("ma9_agent.engine.host.run_campaign", side_effect=fake_run):
                res = session.run_task("engine_preview", {"account_conflict_policy": "30m"})
                self.assertTrue(res.ok, res)
                self.assertEqual(res.status, "completed")
                self.assertTrue(res.report["preview"])
                self.assertFalse(res.report["starts_ledger_exists"])
                self.assertEqual(len(seen_calls), 1)
                self.assertIs(seen_calls[0][2]["preview"], True)
                self.assertEqual(seen_calls[0][2]["conflict"], "30m")
                self.assertEqual(seen_calls[0][2]["daily"], ("loot",))
                self.assertEqual(seen_calls[0][2]["series"], {"trial": {}})

                for bad in (
                    {"preview": False},
                    {"live": True},
                    {"resolve_start": 1},
                    {"unknown_flag": 1},
                ):
                    with self.subTest(bad=bad):
                        rejected = session.run_task("engine_preview", bad)
                        self.assertFalse(rejected.ok)
                        self.assertEqual(rejected.status, "safety_stopped")
                self.assertEqual(len(seen_calls), 1)

            with mock.patch(
                "ma9_agent.engine.host.run_campaign",
                return_value=Report("halted", "spending_dialog", {}, {}),
            ):
                halted = session.run_task("engine_preview", {})
                self.assertFalse(halted.ok)
                self.assertEqual(halted.status, "safety_stopped")
                self.assertEqual(halted.stop_reason, "spending_dialog")

            with mock.patch(
                "ma9_agent.engine.host.run_campaign",
                return_value=Report("finished", "bad_live", {"daily.loot": 1}, {}),
            ):
                bad_rounds = session.run_task("engine_preview", {})
                self.assertFalse(bad_rounds.ok)
                self.assertEqual(bad_rounds.status, "safety_stopped")

    def test_android_device_port_pause_triggers_gateway_last_check_and_blocks_stale_tap(self):
        """A pause inside DevicePort.tap must re-run Gateway._LastCheck after resume and veto stale taps."""
        from tempfile import TemporaryDirectory
        from ma9_agent.android_host import AndroidHostSession
        from ma9_agent.engine.evidence import Control, PageCatalog, PageRead, PageSpec
        from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict

        clock = VirtualClock()
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        taps = []
        paused = {"done": False}
        in_tap_delivery = {"active": False}

        def pause_wait():
            # Trigger a 6s overlay pause right when DevicePort.tap reaches before_delivery().
            if in_tap_delivery["active"] and not paused["done"]:
                paused["done"] = True
                clock.sleep(6.0)
            return False

        with TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            session = AndroidHostSession(
                bundle_root=ROOT,
                data_root=data,
                capture_fn=lambda: (clock.sleep(0.05) or frame),
                ocr_fn=lambda _img, _roi, **_: [],
                tap_fn=lambda x, y, c=0: taps.append((x, y, c)) or True,
                swipe_fn=lambda *a: True,
                pause_wait_fn=pause_wait,
            )
            page_spec = PageSpec(
                "hub",
                read=lambda obs: PageRead(controls={"多人": Control("多人", (640, 360), (120, 48))}),
            )
            host = Host(session.context, ROOT, folder=data / "debug/engine")
            host.clock = clock
            host.catalog = PageCatalog([page_spec], visual=lambda f: False)
            host.observer = Observer(host.capture, host.read, host.catalog, clock, host.stopping)

            orig_tap = host.tap

            def tracked_tap(x, y):
                in_tap_delivery["active"] = True
                try:
                    return orig_tap(x, y)
                finally:
                    in_tap_delivery["active"] = False

            gateway = Gateway(host.observer, tracked_tap, host.ledger, journal=host.journal)
            for _ in range(3):
                gateway.look()
                clock.sleep(0.25)
            dispatch = gateway.press("多人", Effect.OPEN)
            self.assertTrue(paused["done"])
            self.assertEqual(dispatch.verdict, Verdict.HOLD)
            self.assertEqual(dispatch.reason, "page_changed")
            self.assertEqual(taps, [])

    def test_run_campaign_loads_android_bundle_without_desktop_profile(self):
        """Android bundles omit data/multiplayer_profile.json and place images under resource/image."""
        import shutil
        from tempfile import TemporaryDirectory
        from ma9_agent.android_host import AndroidHostSession
        from ma9_agent.engine.campaign import Report
        from ma9_agent.engine.mp_pages import _storage

        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        with TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "ma9_bundle"
            data = Path(tmp) / "ma9_data"
            (bundle / "data/generated").mkdir(parents=True)
            (bundle / "resource/image").mkdir(parents=True)
            shutil.copy2(
                ROOT / "data/generated/all_261_strategies_v2.json",
                bundle / "data/generated/all_261_strategies_v2.json",
            )
            self.assertEqual(_storage(bundle).image_root, bundle / "resource/image")
            session = AndroidHostSession(
                bundle_root=bundle,
                data_root=data,
                capture_fn=lambda: frame,
                ocr_fn=lambda _img, _roi, **_: [],
                tap_fn=lambda x, y, c=0: True,
                swipe_fn=lambda *a: True,
            )
            with mock.patch("ma9_agent.engine.host.build_campaign") as build:
                build.return_value.run.return_value = Report("finished", "ok", {}, {})
                res = session.run_task("engine_preview", {"daily": ["loot"], "hours": 0.1})
            self.assertTrue(res.ok, res)
            self.assertIsNotNone(build.call_args.kwargs["strategies"])


if __name__ == "__main__":
    unittest.main()
