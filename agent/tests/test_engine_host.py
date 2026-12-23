"""The adapters around existing selection, driving and daily sessions. No device and no MaaFramework."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

from engine_kit import Rig, Screen, spec
from ma9_agent import daily_events, daily_loot
from ma9_agent.engine import ledger as L
from ma9_agent.engine.daily_flow import DailyJob
from ma9_agent.engine.gateway import Stopped
from ma9_agent.engine.host import ClassicHost, DailyHost, Host, _hooked, build_campaign, classify, run_campaign
from ma9_agent.engine.mp_flow import Choice, Drive
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.recovery import Fault
from ma9_agent.runtime_config import RuntimeConfig

ROOT = Path(__file__).resolve().parents[2]


def context(**extra):
    return SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=None), **extra)


class Session:
    """What the adapters rely on, with the round reduced to its four moments."""

    script = ("start", "enter", "finish", "settle")
    error = None
    taps = []

    def __init__(self, ctx, root, log, args=None):
        self.args, self.stage = args, ""
        self.base = SimpleNamespace(balance=(500, 1), tickets=3, goals=())
        self.receipts = []

    def read(self):
        pass

    def tap(self, x, y, why):
        self.taps.append(why)

    def record(self, event, **info):
        pass

    def start_race(self):
        self.tap(1, 2, "start")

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
            elif step == "settle":
                self.receipts.append(1)
        if self.error:
            raise self.error


class DailyTests(unittest.TestCase):
    def round(self, script=Session.script, error=None, pages=("menu",)):
        session = type("Fake", (Session,), dict(script=script, error=error, taps=[]))
        rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: Screen(pages[0]))
        self.addCleanup(rig.close)
        host = SimpleNamespace(context=context(event_start_attempted=True), data_root=ROOT, folder=rig.folder,
                               stopping=lambda: rig.stop)
        job = DailyJob("daily.cups", rig.gateway, rig.clock, DailyHost(host, "cups"), journal=rig.journal)
        with mock.patch.object(daily_events, "DailyEvents", session):
            outcome = job.run()
        return outcome, rig, session

    def phases(self, rig):
        return [e.phase for e in rig.ledger.entries.values()]

    def test_a_complete_round_is_settled(self):
        outcome, rig, session = self.round()
        self.assertEqual((outcome.result, outcome.facts["tickets_left"]), ("round", 3))
        self.assertEqual((self.phases(rig), session.taps), ([L.SETTLED], ["open", "start"]))

    def test_nothing_to_play(self):
        outcome, rig, _ = self.round(())
        self.assertEqual((outcome.result, self.phases(rig)), ("empty", []))

    def test_a_second_start_in_one_run_is_never_sent(self):
        outcome, rig, session = self.round(("start", "enter", "finish", "start"))
        self.assertEqual(session.taps.count("start"), 1)
        self.assertEqual((outcome.result, self.phases(rig)), ("round", [L.SETTLED]))  # Reconciled from the menu.

    def test_a_break_after_the_start_is_accounted_for_by_the_chart(self):
        outcome, rig, _ = self.round(("start",), RuntimeError("赛道未确认"))
        self.assertEqual((outcome.fault, self.phases(rig)), (Fault.START_UNKNOWN, [L.UNRESOLVED]))
        outcome, rig, _ = self.round(("start", "enter"), RuntimeError("赛道未确认"))
        self.assertEqual((outcome.result, self.phases(rig)), ("round", [L.SETTLED]))

    def test_a_break_before_the_start_costs_nothing(self):
        for error, fault in ((RuntimeError("网络异常"), Fault.NETWORK), (OSError("adb"), Fault.TRANSIENT),
                             (KeyError("x"), Fault.BUG), (RuntimeError("购买窗口"), Fault.SPENDING)):
            with self.subTest(repr(error)):
                outcome, rig, _ = self.round((), error)
                self.assertEqual((outcome.fault, self.phases(rig)), (fault, []))

    def test_a_stop_is_not_a_failure(self):
        self.assertEqual(self.round((), RuntimeError("stop"))[0].kind, "stopped")

    def test_sentences_become_kinds(self):
        for reason, fault in {"账号在其他设备登录": Fault.SESSION, "与服务器断开连接": Fault.NETWORK,
                              "活动票扣款待核对": Fault.SPENDING, "等待车库超时": Fault.STUCK,
                              "未识别页面": Fault.TRANSIENT}.items():
            self.assertEqual(classify(reason), fault, reason)


class RealSessionTests(unittest.TestCase):
    """The start of the real sessions is one tap. If that ever changes, these fail before a device sees it."""

    def start(self, kind, **fields):
        order = []
        hooks = SimpleNamespace(launch=lambda send: (order.append("ledger"), send()))
        session = object.__new__(_hooked(kind, hooks))
        session.__dict__.update(ctx=context(), frame=None, run_progress=None, check=lambda: None,
                                check_start_budget=lambda: None, record=lambda *a, **k: None,
                                _pt=lambda p, *a: p, **fields)
        with mock.patch.object(daily_loot, "click", lambda *a: order.append("tap") or True):
            session.start_race()
            self.assertEqual(order, ["ledger", "tap"])
            session.tap(1, 1, "anything else")
        self.assertEqual(order, ["ledger", "tap", "tap"])

    def test_loot(self):
        self.start(daily_loot.Loot)

    def test_events(self):
        ready = SimpleNamespace(car="x", fuel=1, tickets=2)
        self.start(daily_events.DailyEvents, racing=True, remaining=1, start_reads=1, hunt=False, ready=ready,
                   plate_proof=SimpleNamespace(proved=False),
                   base=SimpleNamespace(price=1), read=lambda *a: None, _launch_observation=lambda: ready,
                   authorize_start=lambda: None)

    def test_a_second_input_inside_the_start_is_refused(self):
        class Twice(Session):
            taps = []

            def start_race(self):
                self.tap(1, 2, "start")
                self.tap(1, 2, "again")

        session = _hooked(Twice, SimpleNamespace(launch=lambda send: send()))(None, None, None)
        with self.assertRaisesRegex(ValueError, "second input"):
            session.start_race()
        self.assertEqual(session.taps, ["start"])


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
        picked, call = self.choose(status="selected_ready", performance=dict(rating=3229), league="黄金")
        self.assertEqual((picked.choice, picked.score), (Choice.READY, 3229))
        self.assertTrue(call.call_args.kwargs["require_verified_fuel"])
        empty = dict(status="no_playable_car_found", card_counts=dict(pages=2, complete=9, fuel_known=9, no_oil=9))
        self.assertEqual(self.choose(**empty)[0].choice, Choice.EMPTY)
        for status in ("not_on_car_list", "no_complete_cards", "detail_popup_guard", "position_obstructed"):
            self.assertEqual(self.choose(status=status)[0].choice, Choice.UNSURE, status)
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

    def test_nothing_starts_without_an_explicit_choice(self):
        from tools.run_engine import options, parse

        plain, live = (options(parse(["--address", "x", *extra])) for extra in ((), ("--live", "--daily", "loot")))
        self.assertEqual((plain["preview"], live["preview"], plain["series"]), (True, False, {}))
        chosen = options(parse(["--address", "x", "--no-classic", "--series", "weekend", "trial", "--strong-cars-only"]))
        self.assertEqual((chosen["classic"], list(chosen["series"].items())),
                         (None, [("weekend", dict(allow_weak=False)), ("trial", dict(allow_weak=False))]))
        for given, preview in ((dict(classic={}), True), (dict(classic={}, preview=None), True), (plain, True),
                               (live, False), (chosen, True)):
            with mock.patch("ma9_agent.engine.host.build_campaign") as build:
                with mock.patch("ma9_agent.engine.host.Host", return_value=self.host):
                    run_campaign(self.host.context, ROOT, given)
            self.assertIs(build.call_args.kwargs["preview"], preview)
        for bad in ({}, dict(classic={}, spend=1), dict(classic={}, hours=0), dict(classic={}, hours=True),
                    dict(daily=["shop"]), dict(series=dict(duel={})), dict(series=["trial"])):
            with self.assertRaises(ValueError):
                run_campaign(self.host.context, ROOT, bad)

    def test_the_engine_needs_no_maaframework(self):
        code = ("import sys; sys.modules['maa'] = None\n"
                "import ma9_agent.engine.host, ma9_agent.engine.campaign")
        subprocess.run([sys.executable, "-c", code], check=True, cwd=ROOT / "agent")


if __name__ == "__main__":
    unittest.main()
