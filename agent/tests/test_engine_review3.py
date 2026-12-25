"""The 28 boundary tests of the third review of this engine, kept as they were written.

Names, scripts and assertions are the reviewer's. Their four files are joined here, with their imports in one place.
"""
from __future__ import annotations

import errno
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2

from engine_kit import Rig, Screen, car, spec
import test_engine_host as adapters
import test_engine_pages as film
from ma9_agent import daily_events, daily_loot
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.chart import Outcome
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.evidence import Observation, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Stopped, changed_cells, lively_cells
from ma9_agent.engine.host import DailyHost
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.recovery import Fault


class FullPath(unittest.TestCase):
    def launch(self,location):
        movie=film.Film(self)
        f,r=film.shot(film.J50)
        later=f.copy()
        words=list(r)
        if location:
            x,y=location
            cv2.rectangle(later,(x,y),(x+162,y+29),(40,18,100),-1)
            cv2.putText(later,"BUY $99",(x+6,y+23),cv2.FONT_HERSHEY_SIMPLEX,.78,(255,255,255),2)
            words.append(dict(text="BUY $99",confidence=.99,box=[x+6,y+4,125,22]))
            self.assertGreaterEqual(film.CATALOG.read(Observation(5,1.8,later,tuple(words))).raw.level,Risk.OFFER)
        obs=movie.gateway.observer
        old_write,old_tap,old_capture,old_read=movie.ledger._write,movie.gateway._tap,obs._capture,obs._recognize
        armed,observed,read,sent=[],[],[],[]
        def write(entry):
            old_write(entry)
            if entry.phase==L.ARMED:
                armed.append((movie.name,entry.facts.get("score")))
                movie.clock.sleep(.31)
        def capture():
            if armed:
                observed.append(1)
                movie.clock.sleep(.03)
                return later.copy()
            return old_capture()
        def ocr(frame):
            if armed:
                read.append(1)
                return words
            return old_read(frame)
        def tap(x,y):
            if armed:
                sent.append((x,y))
                raise Stopped
            return old_tap(x,y)
        with patch.object(movie.ledger,"_write",write),patch.object(obs,"_capture",capture), \
             patch.object(obs,"_recognize",ocr),patch.object(movie.gateway,"_tap",tap):
            movie.job.run()
        self.assertEqual(armed,[(film.J50,3229)])
        self.assertTrue(observed)
        self.assertEqual(movie.ledger.in_flight, location is None)
        if location is not None:
            entry = list(movie.ledger.entries.values())[-1]
            self.assertEqual((entry.phase, entry.facts.get("delivered")), (L.CANCELLED, False))
        self.assertEqual(len(sent),int(location is None),
                         f"post-arm captures={len(observed)}, OCR={len(read)}, sends={sent}")

    def test_12_same_car_after_arm(self):
        self.launch(None)

    def test_12_center_after_arm(self):
        self.launch((482,310))

    def test_12_offer_on_bar_after_arm(self):
        self.launch((184,164))


class Edges(unittest.TestCase):
    def rig(self, screen=None):
        r = Rig([spec(p.name) for p in multiplayer_pages()], screen or (lambda:Screen("menu")))
        self.addCleanup(r.close)
        return r

    def daily(self, variant):
        r, sent, checks = self.rig(), [], []
        frame, rows = film.shot(film.J50)
        frame, rows = frame.copy(), list(rows)
        original = next(x for x in rows if x["text"]=="5/5")
        if variant == "missing":
            rows.remove(original)
        if variant == "conflict":
            rows.append({**original, "text":"0/5"})
        if variant == "empty":
            rows[rows.index(original)] = {**original, "text":"0/5"}
        if variant == "unlit":
            frame[611:696, 993:1223] = (75,75,75)
        first = film.read(film.J50).facts
        before = (first["blue_tokens"], first["coins"])
        snap = film.CATALOG.read(Observation(1,.1,frame,tuple(rows)))
        self.assertEqual(snap.page, "detail")
        self.assertTrue(snap.facts["touchdrive"])
        if variant in ("missing","conflict"):
            self.assertIsNone(snap.facts["fuel"])
        if variant == "conflict":
            self.assertEqual(snap.facts["blocked"], "conflicting_fuel")
        if variant == "empty":
            self.assertEqual(snap.facts["fuel"], 0)
        self.assertEqual(snap.facts["playable"], variant=="clean")
        def capture():
            r.clock.sleep(.25)
            return frame.copy()
        g = Gateway(Observer(capture,lambda _:rows,film.CATALOG,r.clock,lambda:False),None,r.ledger)
        g.purse.check(before)
        def play(hooks):
            checks.append("called")
            hooks.launch(lambda:sent.append(1) or True,at=(1060,650),before=before)
            return Played("failed", "done", Fault.HOST)
        out=DailyJob("daily.loot",g,r.clock,NS(play=play)).run()
        self.assertEqual(checks,["called"])
        self.assertEqual(sent,[1] if variant=="clean" else [],
                         (variant,snap.facts["fuel"],snap.facts["blocked"],out.result))

    def test_04_16_clean_daily_control(self):
        self.daily("clean")

    def test_04_16_known_empty_fuel_control(self):
        self.daily("empty")

    def test_04_16_unreadable_fuel(self):
        self.daily("missing")

    def test_04_16_conflicting_fuel(self):
        self.daily("conflict")

    def test_04_16_unlit_start(self):
        self.daily("unlit")

    def late_price(self,x,y):
        f, words = film.shot(film.J50)
        late = f.copy()
        cv2.rectangle(late,(x,y),(x+162,y+29),(40,18,100),-1)
        cv2.putText(late,"BUY $99",(x+6,y+23),cv2.FONT_HERSHEY_SIMPLEX,.78,(255,255,255),2)
        danger = [*words,dict(text="BUY $99",confidence=.99,box=[x+6,y+4,125,22])]
        self.assertGreaterEqual(film.CATALOG.read(Observation(5,1.7,late,tuple(danger))).raw.level, Risk.OFFER)
        diff = changed_cells(f,late)
        self.assertTrue(diff)
        free = diff-lively_cells(film.read(film.J50))
        r, reads, frames, taps = self.rig(),[],[],[]
        def capture():
            frames.append(1)
            r.clock.sleep(.03)
            return (late if len(frames)>=5 else f).copy()
        def ocr(_):
            reads.append(len(frames))
            r.clock.sleep(.31)
            return danger if len(frames)>=5 else words
        gate=Gateway(Observer(capture,ocr,film.CATALOG,r.clock,lambda:False),
                     lambda x,y:taps.append((x,y)) or True,r.ledger)
        for _ in range(3):
            gate.look()
        gate.press("发车",Effect.START_RACE,r.ledger.reserve("classic"))
        self.assertGreaterEqual(len(frames),5)
        self.assertEqual(taps,[],f"read {reads}, {len(diff)} cells changed, {len(free)} outside glow")

    def test_12_center_control(self):
        self.late_price(482,310)

    def test_12_new_text_inside_glow(self):
        self.late_price(184,164)

    def test_12_repeated_changes_cannot_authorize_a_new_offer(self):
        # The first three changes are benign flashes. A different text appears at the same place.
        f, words=film.shot("名人堂奖励")
        r, taps=self.rig(),[]
        late=f.copy()
        cv2.rectangle(late,(400,195),(796,425),(40,18,100),-1)
        cv2.putText(late,"BUY $99",(440,326),cv2.FONT_HERSHEY_SIMPLEX,1.5,(255,255,255),3)
        label=dict(text="BUY $99",confidence=.99,box=[440,288,185,42])
        self.assertGreaterEqual(film.CATALOG.read(Observation(12,6.,late,tuple([*words,label]))).raw.level,Risk.OFFER)
        self.assertFalse(film.CATALOG.visual(late))
        pos=[]
        def capture():
            pos.append(1)
            r.clock.sleep(.03)
            if len(pos)%4:
                return f.copy()
            if len(pos)>=16:
                return late.copy()
            flash=f.copy()
            cv2.rectangle(flash,(383,174),(817,451),(40,18,100),-1)
            return flash
        def ocr(_):
            r.clock.sleep(.31)
            return [*words,label] if len(pos)>=16 and len(pos)%4==0 else words
        gate=Gateway(Observer(capture,ocr,film.CATALOG,r.clock,lambda:False),lambda x,y:taps.append(len(pos)) or True,r.ledger)
        for attempt in range(4):
            gate.look()
            gate.look()
            gate.press("继续",Effect.CONTINUE)
            self.assertEqual(len(pos), 4*(attempt+1))
            if attempt<3:
                self.assertEqual(taps,[])
        self.assertEqual(taps,[])

    def after_arm(self,change):
        # The dedicated multiplayer handler checked this car's score before requesting the start.
        movie=film.Film(self)
        other="车辆详情_Porsche Panamera Turbo S_可开始_TouchDrive开"
        self.assertNotEqual(film.read(film.J50).facts["score"], film.read(other).facts["score"])
        for k in ("coins","blue_tokens","touchdrive"):
            self.assertEqual(film.read(film.J50).facts[k], film.read(other).facts[k])
        cut, starts=[],[]
        write, tap=movie.ledger._write,movie.gateway._tap
        def arm(entry):
            write(entry)
            if entry.phase==L.ARMED:
                cut.append((entry.facts.get("score"),movie.name))
                movie.clock.sleep(.32)
                if change:
                    movie.later=[]
                    movie.name=other
        def intercept(x,y):
            if movie.name in (film.J50,other):
                starts.append((movie.name,film.read(movie.name).facts["score"]))
                raise Stopped
            return tap(x,y)
        with patch.object(movie.ledger,"_write",arm), patch.object(movie.gateway,"_tap",intercept):
            movie.job.run()
        self.assertEqual(cut,[(3229,film.J50)])
        self.assertEqual(starts,[] if change else [(film.J50,3229)])

    def test_11_16_same_car_after_slow_write_control(self):
        self.after_arm(False)

    def test_11_16_different_car_after_slow_write(self):
        self.after_arm(True)


class DispatchTiming(unittest.TestCase):
    def simulate(self, mode):
        when, sent = [], []
        r = Rig([spec(p.name) for p in multiplayer_pages()],
                lambda:car((500,1),"开始",fuel=3,tank=3,score=3229,playable=True))
        self.addCleanup(r.close)
        ctx = adapters.context()
        def post_click(x,y):
            sent.append((round(r.clock.now,2),x,y))
            return NS(succeeded=True)
        ctx.tasker.controller = NS(post_click=post_click)
        class Session(adapters.Session):
            tap = daily_loot.Loot.tap
            check = daily_loot.Loot.check
            def __init__(self,c,root,folder,args):
                super().__init__(c,root,folder,args)
                self.ctx,self.log=c,folder
            def record(self,event,**info):
                if event=="tap":
                    when.append(round(r.clock.now,2))
                    if mode=="delay":
                        r.clock.sleep(2.04-r.clock.now)
                    if mode=="stop":
                        ctx.tasker.stopping=True
                    if mode=="full":
                        raise OSError(errno.ENOSPC,"disk full")
            def play(self):
                self.start_race()
                raise RuntimeError("赛道未确认")
        host = NS(context=ctx,root=adapters.ROOT,data_root=adapters.ROOT,folder=r.folder,
                  clock=r.clock,observer=r.gateway.observer,stopping=lambda:ctx.tasker.stopping,journal=r.journal)
        job = DailyJob("daily.cups",r.gateway,r.clock,DailyHost(host,"cups"),journal=r.journal)
        c = Campaign([Plan(job)],r.ledger,r.clock,r.folder/"board.json",restart=lambda:False,
                     stopping=host.stopping,journal=r.journal)
        with patch.object(daily_events,"DailyEvents",Session):
            report = c.run(seconds=2.0)
        self.assertEqual(len(when),1)
        self.assertLess(when[0],2.0)
        if mode == "delay":
            self.assertFalse(r.ledger.in_flight)
            entry = list(r.ledger.entries.values())[-1]
            self.assertEqual((entry.phase, entry.facts.get("delivered")), (L.CANCELLED, False))
        else:
            self.assertTrue(r.ledger.in_flight)
        self.assertEqual(r.ledger.income(),{})
        return when,sent,report

    def test_11_control_tap_in_time(self):
        when,sent,_=self.simulate("normal")
        self.assertEqual(sent,[(when[0],640,312)])

    def test_11_stop_after_launch_before_controller(self):
        _,sent,_=self.simulate("stop")
        self.assertEqual(sent,[])

    def test_11_deadline_during_log_before_controller(self):
        when,sent,_=self.simulate("delay")
        self.assertEqual(sent,[],f"log began at {when} deadline=2 controller got {sent}")

    def test_04_log_failure_should_be_reported_as_storage_error(self):
        _,sent,report=self.simulate("full")
        self.assertEqual(sent,[])
        self.assertTrue(report.reason.startswith("host:"),report.reason)


JOB = "daily.loot"
BEFORE, AFTER = (500,10000), (500,10200)

class Continuity(unittest.TestCase):
    def rig(self, page=None):
        r=Rig([spec(p.name) for p in multiplayer_pages()],lambda:page or Screen("menu"))
        self.addCleanup(r.close)
        return r

    def entered(self,r):
        token=r.ledger.reserve(JOB,session=r.gateway.purse.session,before=BEFORE)
        r.ledger.arm(token)
        r.ledger.advance(L.PRESSED)
        r.ledger.advance(L.ENTERED)
        return token.entry.id

    def credit(self,fragmented,later=False):
        r=self.rig()
        r.gateway.purse.check(BEFORE)
        self.entered(r)
        good=Screen("home",dict(blue_tokens=AFTER[0],coins=AFTER[1]))
        frames=([good]*2+[Screen(None)]*6)*2+[good]*2 if fragmented else [good]*4
        if later:
            frames.extend([good]*4)
        seen=[]
        def show():
            if not r.taps:
                return Screen("rewards",dict(coins_earned=200),("继续",))
            s=frames.pop(0) if frames else Screen(None)
            seen.append(s.page)
            return s
        r.screen=show
        result=DailyJob(JOB,r.gateway,r.clock,NS(),journal=r.journal).run()
        self.assertEqual(r.taps,["继续"])
        expected={JOB:(1,200)} if (later or not fragmented) else {}
        self.assertEqual(r.ledger.income(),expected,(seen[:24],result.kind,result.result))
        if expected:
            self.assertEqual(seen[-3:],["home"]*3,seen)
        else:
            self.assertTrue(r.ledger.in_flight)

    def test_05_stable_balance_control(self):
        self.credit(False)

    def test_05_disjoint_pairs_cannot_prove_three_consecutive_balance_votes(self):
        self.credit(True)

    def test_05_wait_for_recovered_steady_balance(self):
        self.credit(True,True)

    def foreign(self,field):
        r=self.rig()
        number=self.entered(r)
        rec=dict(job=JOB,session=r.gateway.purse.session,start=number,coins=200,after=AFTER)
        rec[field]={"job":"other","start":number+1,"session":"other-session"}[field]
        try:
            r.ledger.settle(L.Receipt(**rec))
        except L.StartBlocked:
            pass
        r.open()
        self.assertEqual(r.ledger.income(),{})
        self.assertTrue(r.ledger.in_flight,r.ledger.entries[number].phase)
        with self.assertRaises(L.StartBlocked):
            r.ledger.reserve("different")

    def test_05_foreign_job(self):
        self.foreign("job")

    def test_05_foreign_number(self):
        self.foreign("start")

    def test_05_foreign_session_no_end_witness_at_ledger_boundary(self):
        self.foreign("session")

    def test_05_compaction_after_receipts_and_open_record(self):
        r=self.rig()
        path=r.ledger.path
        for k in range(11):
            n=self.entered(r)
            r.ledger.advance(L.FINISHED)
            r.ledger.settle(L.Receipt(JOB,r.gateway.purse.session,n,200,AFTER,(str(k),1)))
            r.ledger=L.StartLedger(path,r.clock.wall,keep=2,limit=1)
            self.assertEqual(r.ledger.income(),{JOB:(k+1,200*(k+1))})
        n=self.entered(r)
        r.ledger=L.StartLedger(path,r.clock.wall,keep=2,limit=1)
        self.assertEqual(r.ledger.income(),{JOB:(11,2200)})
        self.assertEqual((r.ledger.current.id,r.ledger.current.phase),(n,L.ENTERED))
        with self.assertRaises(L.StartBlocked):
            r.ledger.reserve(JOB)

    def test_08_preview_and_new_job_observe_existing_cooldown(self):
        r=self.rig()
        runs,restarts=[],[]
        def campaign(name,preview):
            job=NS(name=name,run=lambda:runs.append(r.clock.now) or Outcome("failed","conflict","ready",Fault.SESSION))
            return Campaign([Plan(job)],r.ledger,r.clock,r.folder/("preview.json" if preview else "board.json"),
                             restart=lambda:restarts.append(r.clock.now) or True,preview=preview)
        campaign("daily.loot",False).run(seconds=10)
        self.assertEqual(runs,[0.0])
        r.open()
        campaign("series.trial",True).run(seconds=1100)
        r.open()
        campaign("daily.cups",False).run(seconds=680)
        self.assertEqual((runs,restarts),([0.0],[]))
        r.open()
        campaign("daily.cups",False).run(seconds=120)
        self.assertEqual(len(restarts),1)
        self.assertGreaterEqual(restarts[0],1800)

    def test_08_no_restart_under_unfinished_race(self):
        r=self.rig(Screen("conflict"))
        self.entered(r)
        restarts=[]
        job=DailyJob(JOB,r.gateway,r.clock,NS())
        c=Campaign([Plan(job)],r.ledger,r.clock,r.folder/"board.json",restart=lambda:restarts.append(1) or True)
        report=c.run(seconds=1900)
        self.assertEqual((report.status,restarts,r.ledger.in_flight),("halted",[],True))

    def storage(self,moment):
        r=self.rig(car((500,1),"开始",playable=True,fuel=3,tank=3,score=3229))
        crashes=[]
        def no_space():
            crashes.append(moment)
            raise OSError(errno.ENOSPC,"No space left on device")
        class Session(adapters.Session):
            taps=[]
            def tap(self,x,y,why):
                if moment=="start" and why=="start":
                    no_space()
                super().tap(x,y,why)
            def play(self):
                self.start_race()
                if moment=="start":
                    raise RuntimeError("赛道未确认")
                self.record("strategy_bound")
                self.drive(None)
                self.base.balance=self.closing
                self.record("race_receipt",coins=self.coins)
                no_space()
        host=NS(context=adapters.context(),root=adapters.ROOT,data_root=adapters.ROOT,folder=r.folder,
                clock=r.clock,observer=r.gateway.observer,stopping=lambda:False,journal=r.journal)
        job=DailyJob("daily.cups",r.gateway,r.clock,DailyHost(host,"cups"),journal=r.journal)
        with patch.object(daily_events,"DailyEvents",Session):
            result=job.run()
        self.assertEqual(crashes,[moment])
        self.assertEqual(r.ledger.income(),{} if moment=="start" else {"daily.cups":(1,2500)})
        if moment=="start":
            self.assertTrue(r.ledger.in_flight)
        self.assertEqual(result.fault,Fault.HOST,(result,r.clock.now))

    def test_04_after_receipt_storage_error(self):
        self.storage("receipt")

    def test_04_enospc_from_delegated_send_reports_storage_fault(self):
        self.storage("start")


if __name__ == "__main__":
    unittest.main()
