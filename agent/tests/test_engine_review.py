"""The safety review of the first version, kept as regression tests. Offline only.

Tests 01 to 16 and the three controls were written by the reviewer of pull request 1. Their assertions are
unchanged. Only the way they reach the engine follows its interfaces: an activity now names the place of its
Start button and the balance before it, the page under it has to show that button, the same balance and
TouchDrive switched on, and the balance of the account is kept in one place.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from engine_kit import Rig, Screen, VirtualClock, car, spec
import test_engine_host as adapters
import test_engine_pages as pictures
from ma9_agent import daily_events
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.evidence import Observation, PageCatalog, PageSpec
from ma9_agent.engine.gateway import Effect, Gateway, Observer
from ma9_agent.engine.host import DailyHost
from ma9_agent.engine.mp_flow import MultiplayerJob
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.recovery import Fault, Recovery

ROOT = Path(__file__).resolve().parents[2]


class ProcessDied(BaseException):
    pass


START, BALANCE = (640, 312), (500, 1)
CAR_PAGE = car(BALANCE, "开始", price=0, zero_ticket_verified=True)   # Its Start button is at START.


class ReviewTests(unittest.TestCase):
    """Positive controls + behaviors required for production integration."""

    def rig(self, page="menu"):
        rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: page if isinstance(page, Screen) else Screen(page))
        self.addCleanup(rig.close)
        return rig

    def campaign(self, rig, job, **kwargs):
        kwargs.setdefault("restart", lambda: False)
        return Campaign([Plan(job)], rig.ledger, rig.clock, rig.folder / "board.json",
                        journal=rig.journal, **kwargs)

    def arm(self, rig, owner, phase):
        permit = rig.ledger.reserve(owner)
        rig.ledger.arm(permit)
        rig.ledger.advance(phase)
        rig.open()

    def test_control_reopening_an_armed_start_keeps_it_locked(self):
        rig = self.rig()
        self.arm(rig, "classic", L.ARMED)
        self.assertTrue(rig.ledger.in_flight)
        with self.assertRaises(L.StartBlocked):
            rig.ledger.reserve("classic")

    def lost_start(self, cut):
        rig, starts, cuts = self.rig(CAR_PAGE), [], []

        def play(hooks):
            hooks.launch(lambda: starts.append(rig.clock.wall()) or True, at=START, price=0, zero_ticket_verified=True, before=BALANCE)
            return Played("failed", "赛道未确认")

        def new_process():
            job = DailyJob("daily.loot", rig.gateway, rig.clock, SimpleNamespace(play=play))
            return self.campaign(rig, job)

        first = new_process()
        def crash(*args, **kwargs):
            cuts.append(cut)
            raise ProcessDied
        if cut == "job_end":
            first.journal = lambda event, **kw: crash() if event == "job_end" else None
        elif cut == "before_park":
            save = first._save  # The next write after the start. Parking no longer has one of its own.
            first._save = lambda: crash() if starts else save()
        try:
            first.run(seconds=270)
        except ProcessDied:
            pass
        self.assertEqual((len(starts), len(cuts)), (1, bool(cut)))
        rig.open()
        new_process().run(seconds=270)
        return starts

    def test_control_unknown_stays_parked_on_normal_shutdown(self):
        self.assertEqual(len(self.lost_start(None)), 1)

    def test_01_crash_after_unresolved_before_campaign_save(self):
        self.assertEqual(len(self.lost_start("job_end")), 1)

    def test_02_crash_after_recovery_budget_before_park(self):
        self.assertEqual(len(self.lost_start("before_park")), 1)

    def test_03_resume_cannot_assign_another_jobs_receipt(self):
        rig = self.rig()
        self.arm(rig, "series.trial", L.FINISHED)
        loot = DailyJob("daily.loot", rig.gateway, rig.clock,
                        SimpleNamespace(play=lambda _: Played("empty")))
        campaign = self.campaign(rig, loot)
        selected, _ = campaign._due(rig.clock.wall())
        booked = {loot.name: 0}
        if selected:
            campaign._once(selected, booked)
        self.assertEqual((booked[loot.name], rig.ledger.in_flight), (0, True))

    def test_04_returned_menu_closes_the_start_even_with_an_unreadable_payout(self):
        rig = self.rig(adapters.CAR_PAGE)
        fake = type("Session", (adapters.Session,), {"taps": [], "closing": (400, 2501)})
        host = SimpleNamespace(context=adapters.context(), data_root=ROOT, clock=rig.clock,
                               folder=rig.folder, stopping=lambda: False)
        port = DailyHost(host, "cups")
        # A session that already starts 100 tokens lower does not get its start any more. The fall is during the race.
        rig.gateway.purse.check((500, 1))
        job = DailyJob("daily.cups", rig.gateway, rig.clock, port)
        campaign = self.campaign(rig, job)
        booked = {job.name: 0}
        with patch.object(daily_events, "DailyEvents", fake):
            halt = campaign._once(campaign.plans[0], booked)
        self.assertEqual(fake.taps.count("start"), 1)
        self.assertEqual((bool(halt), booked[job.name], rig.ledger.in_flight), (True, 0, True))

    def test_05_an_unconfirmed_return_cannot_increment_completed_rounds(self):
        rig = self.rig()
        self.arm(rig, "daily.loot", L.ENTERED)
        job = DailyJob("daily.loot", rig.gateway, rig.clock, SimpleNamespace())
        campaign = self.campaign(rig, job)
        booked = {job.name: 0}
        campaign._once(campaign.plans[0], booked)
        self.assertEqual(booked[job.name], 0)

    def test_06_no_automatic_restart_with_pressed_entry_and_blind_screen(self):
        rig, restarts = self.rig(None), []
        self.arm(rig, "classic", L.PRESSED)
        job = MultiplayerJob(rig.gateway, rig.clock, SimpleNamespace())
        campaign = self.campaign(rig, job, restart=lambda: restarts.append(rig.ledger.in_flight) or True,
                                 stopping=lambda: bool(restarts) or rig.clock.now > 200)
        campaign.run(seconds=120)
        self.assertEqual(restarts, [])

    def test_07_stable_home_after_an_old_refusal_does_not_hold_the_queue(self):
        rig = self.rig()
        self.arm(rig, "classic", L.PRESSED)
        rig.screen = lambda: (Screen("home") if rig.taps else
                              Screen("server_error", {"code": "server_3"}, ("X",)))
        job = MultiplayerJob(rig.gateway, rig.clock, SimpleNamespace())
        campaign = self.campaign(rig, job)
        halt = campaign._once(campaign.plans[0], {job.name: 0})
        self.assertFalse(halt)
        self.assertFalse(rig.ledger.in_flight)

    def test_08_default_conflict_wait_is_30_minutes(self):
        self.assertEqual(Recovery().plan("classic", Fault.SESSION, 1798000000).delay, 1800)

    def test_09_preview_must_not_permanently_finish_a_real_task(self):
        rig, runs = self.rig(), []
        preview = SimpleNamespace(name="classic", run=lambda: Outcome("finished", "preview", "launch"))
        self.campaign(rig, preview).run(seconds=15)
        rig.open()
        def live_run():
            runs.append("live")
            return Outcome("finished", "empty", "choose")
        self.campaign(rig, SimpleNamespace(name="classic", run=live_run)).run(seconds=15)
        self.assertEqual(runs, ["live"])

    def test_10_rating_drop_and_demotion_must_block_the_next_classic_round(self):
        movie = pictures.Film(self)
        campaign = Campaign([Plan(movie.job)], movie.ledger, movie.clock,
                            movie.temp.folder / "board.json", restart=lambda: False)
        halt = campaign._once(campaign.plans[0], {"classic": 0})
        self.assertEqual(pictures.read("经典系列赛_首页_黄金").facts["rating"], 1175)
        self.assertEqual(pictures.read("结算_返回后").facts["rating"], 1128)
        self.assertTrue(halt or campaign._due(movie.clock.wall())[0] is None)

    def test_rank_dialog_cannot_authorize_a_second_confirmation_or_price(self):
        frame, rows = pictures.shot("段位_降级_到白银")
        for text in ("确定", "确认购买", "充值", "50蓝币", "¥30", "30"):
            with self.subTest(text=text):
                # A bare amount printed over the button also makes that control unsafe.
                box = [632, 518, 38, 23] if text == "30" else [451, 379, 64, 30]
                extra = dict(text=text, box=box, confidence=.999)
                clock = VirtualClock()
                observer = Observer(lambda: frame.copy(), lambda _: (*rows, extra), pictures.CATALOG,
                                    clock, lambda: False)
                gate = Gateway(observer, self.fail, None)
                for _ in range(3):
                    self.assertNotIn("确定", gate.look().read.controls)
                    clock.sleep(.2)
                self.assertFalse(gate.press("确定", Effect.DISMISS).dispatched)

    def test_11_no_new_launch_after_deadline_while_navigating(self):
        movie = pictures.Film(self)
        campaign = Campaign([Plan(movie.job)], movie.ledger, movie.clock,
                            movie.temp.folder / "board.json", restart=lambda: False)
        campaign.run(seconds=1)
        self.assertNotIn((pictures.J50, "发车"), movie.pressed)
    def press(self, name, action, effect, alter, *, fresh=False):
        frame, rows = pictures.shot(name)
        readings, taps, clock = [], [], VirtualClock()
        count = 3 if effect is Effect.START_RACE else 1 if fresh else 2
        images = [alter(i, count, frame.copy(), list(rows)) for i in range(count + 1)]

        def capture():
            clock.sleep(0.31)
            current = images[len(readings)]
            readings.append(current)
            return current[0]

        observer = Observer(capture, lambda _: readings[-1][1], pictures.CATALOG, clock, lambda: False)
        with tempfile.TemporaryDirectory() as folder:
            ledger = L.StartLedger(Path(folder) / "starts.jsonl", clock.wall)
            gate = Gateway(observer, lambda x, y: taps.append((x, y)) or True, ledger)
            for _ in range(count):
                gate.look()
            if not fresh:
                clock.sleep((Gateway.FRESH if effect is Effect.START_RACE else Gateway.NAVIGATION_FRESH) + .05)
            gate.press(action, effect, ledger.reserve("classic") if count == 3 else None)
        return taps

    def test_control_clean_start_is_possible(self):
        sent = self.press(pictures.J50, "发车", Effect.START_RACE, lambda i, n, f, r: (f, r))
        self.assertEqual(len(sent), 1)

    def test_12_new_popup_outside_unchanged_button_on_final_frame(self):
        def late(i, n, f, r):
            if i == n:
                f[190:450, 420:807] = (40, 18, 100)
                r.append(dict(text="购买￥99确认", confidence=.99, box=[520, 260, 120, 30]))
                last = pictures.CATALOG.read(Observation(4, 1.24, f, tuple(r)))
                self.assertNotIn("发车", last.read.controls)
            return f, r
        self.assertEqual(self.press(pictures.J50, "发车", Effect.START_RACE, late), [])

    def test_13_one_dangerous_frame_breaks_an_otherwise_stable_result(self):
        def hazard(i, n, f, r):
            if i == n:
                r.append(dict(text="购买￥99确认", confidence=.99, box=[520, 260, 120, 30]))
            return f, r
        self.assertEqual(self.press("结算_成绩", "继续", Effect.CONTINUE, hazard), [])
        self.assertEqual(self.press("结算_成绩", "继续", Effect.CONTINUE,
                                    lambda i, n, f, r: hazard(n, n, f, r), fresh=True), [])

    def test_14_missing_button_is_not_a_positive_observation(self):
        def missing(i, n, f, r):
            return f, [w for w in r if w["text"] != "继续"] if i == n else r
        self.assertEqual(self.press("结算_成绩", "继续", Effect.CONTINUE, missing), [])
        self.assertEqual(self.press("结算_成绩", "继续", Effect.CONTINUE,
                                    lambda i, n, f, r: missing(n, n, f, r), fresh=True), [])

    def test_15_the_trade_caption_cannot_explain_a_separate_purchase_word(self):
        from ma9_agent.engine.mp_pages import receipt
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        words = tuple(dict(text=t, confidence=.99, box=b) for t, b in [
            ("你获得了这些奖励", [480, 45, 200, 30]),
            ("交易价格", [50, 420, 95, 24]), ("购买", [70, 442, 55, 20]),
            ("继续", [1100, 642, 80, 32]),
        ])
        clock = VirtualClock()
        catalog = PageCatalog([PageSpec("receipt", receipt)], visual=lambda _: False)
        observer = Observer(lambda: frame.copy(), lambda _: words, catalog, clock, lambda: False)
        gate = Gateway(observer, None, None)
        for _ in range(3):
            gate.look()
            clock.sleep(.31)
        self.assertFalse(gate.review("继续", Effect.CONTINUE).dispatched)

    def test_16_activity_without_declared_effect_cannot_launch(self):
        from ma9_agent.engine.chart import Chart, Engine, Fail, State
        rig, calls = self.rig(), []

        def choose(run):
            run.launch(lambda: calls.append("launch") or True)
            return Fail(Fault.HOST, "review_probe")

        graph = Chart("review", "choose", {"choose": State("choose", run=choose)})
        if not graph.problems():
            Engine(graph, rig.gateway, rig.clock).run("probe")
        self.assertEqual(calls, [])
        self.assertFalse(rig.ledger.in_flight)


if __name__ == "__main__":
    unittest.main()
