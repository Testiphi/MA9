"""The 23 boundary tests of the second review of this engine, kept as they were written.

Names, scripts and assertions are the reviewer's. Only the car page of the double follows the engine: it shows
TouchDrive and the balance its session believes in, because a start now needs both on every frame. Without that
these tests would stop before the place they examine.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2

from engine_kit import Rig, Screen, VirtualClock, car, spec
import test_engine_pages as film
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.chart import Chart, Engine, State, Interrupt, Fail, Outcome
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Gateway, Observer, Effect
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.mp_flow import MultiplayerJob
from ma9_agent.engine.recovery import Fault

START = (640, 312)
BALANCE = (500, 10000)
CAR = car(BALANCE, "开始", price=0, zero_ticket_verified=True)
STARTS = frozenset({Effect.START_RACE})
DETAIL = frozenset({"detail"})


class Cut(BaseException):
    pass


def abrupt(folder, phase):
    """Child only. Exit immediately after a durable step so no Python finally block runs."""
    import os
    folder = Path(folder)
    r = Rig([spec(p.name) for p in multiplayer_pages()], lambda: CAR, folder=folder)
    def issue():
        with (folder / "count").open("ab") as f:
            f.write(b"T")
        return True
    def play(h):
        h.launch(issue, at=START, price=0, zero_ticket_verified=True, before=BALANCE)
        if phase == L.UNRESOLVED:  # Simulate a legacy build leaving its old on-disk phase.
            r.ledger.advance(L.UNRESOLVED)
        if phase in (L.VERIFIED, L.BOOKED):
            h.entered()
            h.finished()
            return Played("round", facts=dict(coins_earned=200), after=(500, 10200))
        return Played("failed", "赛道未确认")
    job = DailyJob("daily.loot", r.gateway, r.clock, NS(play=play))
    campaign = Campaign([Plan(job)], r.ledger, r.clock, folder / "board.json", restart=lambda:False)
    write = r.ledger._write
    def interrupt(entry):
        write(entry)
        if entry.phase == phase:
            os._exit(78)
    with patch.object(r.ledger, "_write", interrupt):
        campaign.run(seconds=270)
    raise AssertionError("cut not reached")


class Check(unittest.TestCase):
    def rig(self, initial=CAR):
        rig = Rig([spec(p.name) for p in multiplayer_pages()], lambda: initial)
        self.addCleanup(rig.close)
        return rig

    def campaign(self, r, job, restart=lambda: False):
        return Campaign([Plan(job)], r.ledger, r.clock, r.folder / "board.json", restart=restart,
                        stopping=lambda: r.stop, journal=r.journal)

    def daily(self, r, starts, *, name="daily.loot", before=BALANCE):
        def play(h):
            h.launch(lambda: starts.append(round(r.clock.monotonic(), 4)) or True, at=START, price=0, zero_ticket_verified=True, before=before)
            return Played("failed", "赛道未确认")
        return DailyJob(name, r.gateway, r.clock, NS(play=play), journal=r.journal)

    def cut(self, target):
        import subprocess
        r, starts = self.rig(), []
        child = subprocess.run([sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()),
                                "--child", str(r.folder), target], timeout=45)
        self.assertEqual(child.returncode, 78)
        count = r.folder / "count"
        self.assertEqual(count.read_bytes() if count.exists() else b"", b"" if target == L.ARMED else b"T")
        r.open()
        self.assertEqual(r.ledger.current.phase, target)
        board = r.folder / "board.json"
        board.rename(board.with_suffix(".unreadable"))
        r.clock.now += 2 * 86400
        for name in ("other", "daily.loot"):
            r.open()
            self.assertTrue(r.ledger.in_flight)
            self.campaign(r, self.daily(r, starts, name=name)).run(seconds=270)
            self.assertEqual(starts, [])
            self.assertTrue(r.ledger.in_flight)
            with self.assertRaises(L.StartBlocked):
                r.ledger.reserve("new job")
        self.assertEqual(r.ledger.current.phase, target)

    def test_01a_cut_after_arm_and_lose_board(self):
        self.cut(L.ARMED)

    def test_01b_cut_after_handoff_and_lose_board(self):
        self.cut(L.PRESSED)

    def test_01c_cut_after_unknown_and_lose_board(self):
        self.cut(L.UNRESOLVED)

    def test_01d_interrupted_after_verified_promotes_once(self):
        import subprocess
        r = self.rig()
        child = subprocess.run([sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()),
                                "--child", str(r.folder), L.VERIFIED], timeout=45)
        self.assertEqual(child.returncode, 78)
        r.open()
        r.open()
        self.assertEqual((r.ledger.in_flight, r.ledger.income()), (False, {"daily.loot":(1, 200)}))

    def test_05a_menu_timeout_requires_continuous_menu_evidence(self):
        r = self.rig()
        token = r.ledger.reserve("daily.loot", before=BALANCE, session=r.gateway.purse.session)
        r.ledger.arm(token)
        r.ledger.advance(L.PRESSED)
        r.ledger.advance(L.ENTERED)
        # Five menu frames, long capture gap, five menu frames, then visible race again.
        # The first and second uninterrupted menu intervals each last less than 5 seconds.
        shots = [Screen("menu")]*5 + [Screen(None)]*16 + [Screen("menu")]*5
        def screen():
            return shots.pop(0) if shots else Screen("race")
        r.screen = screen
        outcome = DailyJob("daily.loot", r.gateway, r.clock, NS()).run()
        self.assertTrue(r.ledger.in_flight, f"closed on discontinuous menu at {r.clock.now:.2f}s, {outcome}")
        with self.assertRaises(L.StartBlocked):
            r.ledger.reserve("another")

    def test_05b_menu_control_after_real_return(self):
        r = self.rig(Screen("menu"))
        token = r.ledger.reserve("daily.loot", before=BALANCE, session=r.gateway.purse.session)
        r.ledger.arm(token)
        r.ledger.advance(L.PRESSED)
        r.ledger.advance(L.ENTERED)
        outcome = DailyJob("daily.loot", r.gateway, r.clock, NS()).run()
        self.assertEqual((outcome.result, r.ledger.in_flight, r.ledger.income()), ("uncredited", False, {}))
        self.assertGreaterEqual(r.clock.now, 15)

    def test_05c_wrong_job_receipt_does_not_release_an_in_progress_race(self):
        r = self.rig()
        token = r.ledger.reserve("daily.loot", before=BALANCE, session=r.gateway.purse.session)
        r.ledger.arm(token)
        r.ledger.advance(L.PRESSED)
        r.ledger.advance(L.ENTERED)
        try:
            r.ledger.settle(L.Receipt("other", r.gateway.purse.session, token.entry.id, 100, (500,10100)))
        except L.StartBlocked:
            pass
        r.open()
        self.assertEqual((r.ledger.in_flight,r.ledger.income()), (True, {}))
        with self.assertRaises(L.StartBlocked):
            r.ledger.reserve("another")

    def test_05d_campaign_projection_from_durable_book(self):
        import subprocess
        r = self.rig()
        child = subprocess.run([sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()),
                                "--child", str(r.folder), L.BOOKED], timeout=45)
        self.assertEqual(child.returncode, 78)
        r.open()
        self.assertEqual(r.ledger.income(), {"daily.loot": (1, 200)})
        job = self.daily(r, [])
        c = self.campaign(r, job)
        self.assertEqual(c.board[job.name].rounds, r.ledger.income()[job.name][0])

    def delegated_detail(self, name, *, delta=0):
        f, words = film.shot(name)
        facts = film.read(name).facts
        r, sends = self.rig(), []
        def capture():
            r.clock.sleep(.25)
            return f.copy()
        obs = Observer(capture, lambda _: words, film.CATALOG, r.clock, lambda: False)
        gate = Gateway(obs, None, r.ledger)
        before = facts["blue_tokens"] + delta, facts["coins"]
        gate.purse.check(before)
        def play(h):
            h.launch(lambda: sends.append(1) or True, at=(1060,650), price=0, free_play_verified=True, before=before)
            return Played("failed", "stop after probe", Fault.HOST)
        DailyJob("daily.loot", gate, r.clock, NS(play=play)).run()
        return sends

    def test_04c_daily_identical_balance_positive_control(self):
        self.assertEqual(self.delegated_detail(film.J50), [1])

    def test_04d_daily_four_fresh_frames_show_lower_balance_before_tap(self):
        self.assertEqual(self.delegated_detail(film.J50, delta=100), [1])

    def test_16c_daily_contradictory_detail_just_before_tap(self):
        off = "车辆详情_Ferrari J50_可开始_TouchDrive关"
        self.assertIs(film.read(off).facts["touchdrive"], False)
        self.assertEqual(self.delegated_detail(off), [])

    def test_04e_daily_enospc_after_receipt_is_host_failure(self):
        import errno
        import test_engine_host as adapters
        from ma9_agent import daily_events
        from ma9_agent.engine.host import DailyHost
        r = self.rig(adapters.CAR_PAGE)
        host = NS(context=adapters.context(), root=adapters.ROOT, data_root=adapters.ROOT, folder=r.folder,
                  clock=r.clock, observer=r.gateway.observer, stopping=lambda:False, journal=r.journal)
        daily = DailyJob("daily.cups", r.gateway, r.clock, DailyHost(host, "cups"))
        fake = type("Session",(adapters.Session,),{"taps":[],"error":OSError(errno.ENOSPC, "No space left on device")})
        with patch.object(daily_events, "DailyEvents", fake):
            result = daily.run()
        self.assertEqual(fake.taps.count("start"), 1)
        self.assertEqual(result.fault, Fault.HOST, result)

    def test_04_counter_change_does_not_veto_a_valid_button(self):
        r, starts = self.rig(), []
        r.gateway.purse.check((600, 10000))
        report = self.campaign(r, self.daily(r, starts)).run(seconds=15)
        self.assertFalse(report.reason.startswith("wallet:"), report)
        self.assertEqual((len(starts), r.ledger.used(), r.ledger.in_flight), (1, 1, True))

    def test_04b_new_session_uses_fresh_balance(self):
        r, starts = self.rig(), []
        r.gateway.purse.check((600, 20000))
        old = r.gateway.purse.session
        r.gateway.purse.reconnect()
        self.assertNotEqual(old, r.gateway.purse.session)
        for _ in range(3):
            pair = r.gateway.purse.read(dict(blue_tokens=BALANCE[0], coins=BALANCE[1]))
        self.assertEqual(pair, BALANCE)
        self.campaign(r, self.daily(r, starts)).run(seconds=270)
        self.assertEqual(len(starts), 1)
        self.assertEqual(r.ledger.current.facts["before"], BALANCE)

    def test_16a_activity_without_authority_valid_preconditions(self):
        r, starts = self.rig(), []
        def choose(run):
            run.launch(lambda: starts.append(1) or True, at=START, price=0, zero_ticket_verified=True, before=BALANCE, pages=DETAIL)
            return Fail(Fault.HOST, "probe")
        chart = Chart("test", "choose", {"choose": State("choose", run=choose)})
        self.assertEqual(chart.problems(), [])
        out = Engine(chart, r.gateway, r.clock).run("example")
        self.assertEqual((out.fault, starts, r.ledger.used()), (Fault.BUG, [], 0))

    def test_16b_interrupt_must_not_borrow_launch_state_authority(self):
        r, starts = self.rig(), []
        def interrupt(run, seen):
            r.screen = lambda: CAR
            run.launch(lambda: starts.append(1) or True, at=START, price=0, zero_ticket_verified=True, before=BALANCE, pages=DETAIL)
            return Fail(Fault.HOST, "probe")
        r.screen = lambda: Screen("notice")
        chart = Chart("test", "launch", {
            "launch": State("launch", on={"detail":lambda run, now: Fail(Fault.HOST,"unused")}, effects=STARTS),
            "recover": State("recover", run=lambda run: Fail(Fault.HOST, "unused"))
        }, {"notice": Interrupt(interrupt, effects=frozenset())}, reconcile="recover")
        self.assertEqual(chart.problems(), [])
        Engine(chart, r.gateway, r.clock).run("example")
        self.assertEqual((starts, r.ledger.used()), ([], 0))

    def delayed_arm(self, mode):
        r, starts, cuts = self.rig(), [], []
        c = self.campaign(r, self.daily(r, starts))
        real = r.ledger._write
        def slow(entry):
            real(entry)
            if entry.phase == L.ARMED:
                cuts.append(r.clock.now)
                self.assertLess(r.clock.now, 2)
                if mode == "stop":
                    r.stop = True
                else:
                    r.clock.sleep(2.01 - r.clock.now)
        with patch.object(r.ledger, "_write", slow):
            c.run(seconds=2)
        self.assertEqual(len(cuts), 1)
        self.assertEqual(starts, [], f"{mode} passed during durable arm at {cuts}, sends at {starts}")

    def test_11a_deadline_elapsed_in_arm_write(self):
        self.delayed_arm("deadline")

    def test_11b_stopped_in_arm_write(self):
        self.delayed_arm("stop")

    def parked(self, *, cut, new_job):
        r, restarts = self.rig(Screen("conflict")), []
        restart = lambda: restarts.append(round(r.clock.now, 2)) or True
        def make(name):
            return self.campaign(r, self.daily(r, [], name=name), restart)
        first = make("daily.loot")
        if cut:
            with patch.object(first, "_park", side_effect=Cut), self.assertRaises(Cut):
                first.run(seconds=10)
        else:
            first.run(seconds=10)
        self.assertEqual(restarts, [])
        r.open()
        make("daily.cups" if new_job else "daily.loot").run(seconds=20)
        self.assertEqual(restarts, [], f"default 1800s conflict wait bypassed at t={restarts}")

    def test_08a_conflict_same_job_ordinary_restart_waits(self):
        self.parked(cut=False, new_job=False)

    def test_08b_conflict_process_cut_before_park_still_waits(self):
        self.parked(cut=True, new_job=False)

    def test_08c_conflict_new_job_does_not_bypass_wait(self):
        self.parked(cut=False, new_job=True)

    def aged(self, label=None):
        f, rows = film.shot(film.J50)
        later = f.copy()
        words = list(rows)
        if label:
            cv2.rectangle(later, (420, 190), (807, 450), (40, 18, 100), -1)
            cv2.putText(later, "BUY $99 ?", (465, 331), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255,255,255), 3)
            words.append(dict(text=label, confidence=.99, box=[520, 260, 120, 30]))
            full = film.CATALOG.read(Observation(5, 1.75, later, tuple(words)))
            self.assertGreaterEqual(full.raw.level, Risk.OFFER)
            self.assertNotIn("发车", full.read.controls)
            self.assertFalse(film.CATALOG.visual(later))
        captures, reads, sends, clock = [], [], [], VirtualClock()
        def capture():
            clock.sleep(.03)
            captures.append(clock.now)
            return (later if len(captures) >= 4 else f).copy()
        def ocr(frame):
            reads.append(len(captures))
            clock.sleep(.31)
            return words if len(captures) >= 4 else rows
        with tempfile.TemporaryDirectory() as folder:
            ledger = L.StartLedger(Path(folder)/"starts.jsonl", clock.wall)
            obs = Observer(capture, ocr, film.CATALOG, clock, lambda:False)
            gate = Gateway(obs, lambda x,y: sends.append((x,y)) or True, ledger)
            for _ in range(3):
                gate.look()
            clock.sleep(.35)
            gate.press("发车", Effect.START_RACE, ledger.reserve("classic", before=BALANCE))
        self.assertGreaterEqual(len(captures), 4)
        self.assertEqual(len(sends), int(label is None), f"captures={len(captures)}, OCR={reads}, sends={sends}")

    def test_12a_slow_clean_launch_control(self):
        self.aged()

    def test_12b_popup_outside_button_on_slow_final_glance(self):
        self.aged("购买￥99确认")


if __name__ == "__main__":
    if len(sys.argv)==4 and sys.argv[1] == "--child":
        abrupt(sys.argv[2], sys.argv[3])
    else:
        unittest.main(verbosity=2)
