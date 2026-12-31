"""Fourth engine review. Interrupt the first menu observation before settlement."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import errno
from types import SimpleNamespace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2

from engine_kit import Rig, Screen, spec
import test_engine_host as adapters
import test_engine_pages as film
import test_engine_start as ports
from test_engine_start import Device
from ma9_agent import daily_events, daily_loot
from ma9_agent import daily_loot as loot
from ma9_agent.engine import ledger as L
from ma9_agent.engine.campaign import Campaign, Plan
from ma9_agent.engine.daily_flow import DailyJob
from ma9_agent.engine.evidence import Car, Observation, Risk
from ma9_agent.engine.gateway import Gateway, Observer, Stopped
from ma9_agent.engine.host import DailyHost
from ma9_agent.engine.mp_flow import Choice, Selection
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.recovery import Fault, FaultError


def word(text,box):
    return dict(text=text,box=box,confidence=.99)

def fragments(image,rows):
    whole=image.copy()
    cv2.rectangle(whole,(480,302),(629,366),(40,18,100),-1)
    cv2.putText(whole,"BUY",(486,348),cv2.FONT_HERSHEY_SIMPLEX,1.5,(255,255,255),3)
    left,right=whole.copy(),whole.copy()
    left[:,520:]=image[:,520:]
    right[:,:520]=image[:,:520]
    return ((left,[*rows,word("B",[486,313,29,36])]),
            (right,[*rows,word("UY",[520,313,62,36])]),
            (whole,[*rows,word("BUY",[486,313,96,36])]))

def event_catalog(price):
    """Preserve the captured vehicle and button. Supply the simulated event meter."""
    from ma9_agent.engine.evidence import PageCatalog
    detail = film.CATALOG.pages["detail"]

    def read(obs):
        page = detail.read(obs)
        if page is None:
            return None
        facts = dict(page.facts, price=price, tickets=3, zero_ticket_verified=price == 0)
        return replace(page, facts=facts)

    return PageCatalog([replace(p, read=read) if p is detail else p for p in film.CATALOG.pages.values()])


class LateRisk(unittest.TestCase):
    def scenario(self,variant):
        movie=film.Film(self)
        obs=movie.gateway.observer
        f,rows=film.shot(film.J50)
        first=second=late=(f,rows)
        if variant in ("composite","central"):
            a,b,late=fragments(f,rows)
            if variant=="composite":
                first,second=a,b
        elif variant!="clean":
            im=f.copy()
            cv2.rectangle(im,(231,9),(311,49),(40,18,100),-1)
            cv2.putText(im,"$99",(237,43),cv2.FONT_HERSHEY_SIMPLEX,.52,(255,255,255),2)
            late=(im,[*rows,word("$99",[237,30,32,16])])
        pages=[film.CATALOG.read(Observation(i+1,i+.1,im,tuple(r))) for i,(im,r) in enumerate((first,second,late))]
        self.assertEqual([s.raw.level for s in pages[:2]],[Risk.CLEAR]*2)
        if variant!="clean":self.assertGreaterEqual(pages[2].raw.level,Risk.OFFER)
        oldtake,oldread,oldtap,oldwrite=obs._capture,obs._recognize,movie.gateway._tap,movie.ledger._write
        armed=[];indexes=[];seen=[];parts=[];sent=[]
        def choose(league):
            movie.show(film.J50)
            return Selection(Choice.READY,"selected_ready",3229,car=Car.of(pages[0].facts))
        movie.choose=choose
        def capture():
            if movie.name!=film.J50:
                original=oldtake()
                if movie.name!=film.J50:return original
            movie.clock.sleep(.03 if armed else .2)
            index=2 if armed else len(indexes)%2
            indexes.append(index)
            return (first,second,late)[index][0]
        def read(im):
            if movie.name!=film.J50:return oldread(im)
            seen.append(indexes[-1])
            if variant in ("conflicting","recognized","empty"): movie.clock.sleep(.31)
            return (first,second,late)[indexes[-1]][1]
        def partial(im,places,scale):
            parts.append(scale)
            movie.clock.sleep(.047)
            if variant=="empty":return []
            if variant=="conflicting":
                return [word("399" if len(parts)%2 else "499",[237,30,32,16])]
            return [late[1][-1]]
        def save(entry):
            oldwrite(entry)
            if entry.phase==L.ARMED:
                armed.append(entry.id)
                movie.clock.sleep(.31)
        def tap(x,y):
            if armed:
                sent.append((x,y))
                raise Stopped
            return oldtap(x,y)
        with patch.object(obs,"_capture",capture),patch.object(obs,"_recognize",read),\
             patch.object(movie.ledger,"_write",save),patch.object(movie.gateway,"_tap",tap):
            movie.job.run()
        self.assertEqual(armed,[1])
        self.assertIn(2,indexes)
        self.assertEqual(movie.ledger.in_flight, variant == "clean")
        if variant != "clean":
            entry = list(movie.ledger.entries.values())[-1]
            self.assertEqual((entry.phase, entry.facts.get("delivered")), (L.CANCELLED, False))
        self.assertEqual(len(sent),int(variant=="clean"),(variant,indexes[:7],seen[:7],parts[:4],sent))

    def test_complete_word_requires_one_coherent_witness(self):self.scenario("composite")
    def test_clean_slow_write(self):self.scenario("clean")
    def test_center_offer(self):self.scenario("central")
    def test_crop_sees_offer(self):self.scenario("recognized")
    def test_crop_digit_disagreement_does_not_clear_offer(self):self.scenario("conflicting")
    def test_empty_crop_does_not_clear_offer(self):self.scenario("empty")


TWIN = "车辆详情_Porsche Mission R_可开始_TouchDrive开"

def pair():
    """Same wallet and lit start. Preserve each car's own name, score, fuel and performance rows."""
    a, ar = film.shot(film.J50)
    b, br = film.shot(TWIN)
    b = b.copy()
    b[:70] = a[:70]
    b[608:696,970:1240] = a[608:696,970:1240]
    replace = lambda row: row["box"][1] < 70 or row["text"] == "开始"
    br = [r for r in br if not replace(r)] + [r for r in ar if replace(r)]
    return a, ar, b, br

class DailyIdentity(unittest.TestCase):
    def drive(self, variant):
        a, ar, b, br = pair()
        def see(frame, rows):
            return film.CATALOG.read(Observation(1, .1, frame, tuple(rows)))
        first, twin = see(a, ar), see(b, br)
        for key in ("score","tank","fuel","coins","blue_tokens","touchdrive","playable"):
            self.assertEqual(first.facts[key],twin.facts[key],key)
        self.assertTrue(first.facts["playable"] and twin.facts["playable"])
        self.assertEqual(Car.of(twin.facts).doubt(Car.of(first.facts)), "another_car")
        shown = a.copy()
        short = [r for r in ar if r["text"]!="350.5"]
        if "missing" in variant:
            viewed = short
            self.assertIsNone(see(shown, viewed).facts["figures"])
            self.assertTrue(see(shown, viewed).facts["playable"])
        else:
            viewed = ar
        active = []
        clockbox = Rig([])
        self.addCleanup(clockbox.close)
        clock = clockbox.clock
        context = adapters.context()
        sent, reads, arms = [], [], []
        def post_click(x,y):
            sent.append((x,y))
            raise Stopped
        context.tasker.controller = NS(post_click=post_click)
        def capture():
            clock.sleep(.22)
            return b if active and ("swap" in variant or arms and "arm" in variant) else a
        def read(f):
            if f is shown:
                reads.append("chosen")
                return viewed
            reads.append("Mission" if f is b else "J50")
            return br if f is b else ar
        g = Gateway(Observer(capture,read,event_catalog(1),clock,lambda:False),None,clockbox.ledger)
        host = NS(context=context,root=adapters.ROOT,data_root=adapters.ROOT,folder=clockbox.folder,
                  clock=clock,observer=g.observer,stopping=lambda:False,journal=clockbox.journal)
        class Session(adapters.Session):
            tap = daily_loot.Loot.tap
            check = daily_loot.Loot.check
            def __init__(self,ctx,root,folder,args):
                super().__init__(ctx,root,folder,args)
                self.ctx,self.log,self.frame = ctx,folder,shown
                self.base.balance=(first.facts["blue_tokens"],first.facts["coins"])
                self.ready.fuel=self.ready.capacity=5
                # Session hooks carry identity from the independent confirmed selection
                # even if the final frame loses an optional performance figure.
                self.ready.figures = first.facts["figures"]
            def play(self):
                active.append(1)
                self.start_race()
                raise Stopped
            def start_race(self):
                self.tap(1108,648,"start")
        original = clockbox.ledger._write
        def write(entry):
            original(entry)
            if entry.phase=="armed":
                arms.append(1)
                clock.sleep(.32)
        job = DailyJob("daily.cups",g,clock,DailyHost(host,"cups"),journal=clockbox.journal)
        with patch.object(daily_events,"DailyEvents",Session),patch.object(clockbox.ledger,"_write",write):
            result=job.run()
        self.assertIn("chosen",reads)
        # It is also valid to stop immediately if the selected image cannot identify the car.
        if "missing" in variant and not any(x=="Mission" for x in reads) and not sent:
            self.assertEqual(result.kind,"failed",result)
            return
        if "arm" in variant:
            self.assertTrue(arms, (variant, result))
            self.assertIn("Mission",reads)
        if "swap" in variant:
            self.assertIn("Mission",reads)
        self.assertEqual(len(sent),int(variant=="same"),
                         (variant, reads[:12], result.kind, result.result, sent))

    def test_no_change(self):
        self.drive("same")
    def test_known_twin_before_arm(self):
        self.drive("swap")
    def test_known_twin_after_arm(self):
        self.drive("arm")
    def test_twin_after_activity_loses_one_figure(self):
        self.drive("missing_swap")
    def test_twin_after_arm_when_the_shown_frame_lacked_one_figure(self):
        self.drive("missing_arm")


class Dispatch(unittest.TestCase):
    def boundary(self,android,skew):
        d=ports.Device(self,android)
        permit=d.permit()
        start=[]; deadline=[]
        def expires():
            return "run_deadline" if deadline and d.clock.now>=deadline[0] else None
        permit.expired=expires
        def spend():
            d.clock.now=deadline[0]+skew
        def send():
            start.append(d.clock.now)
            deadline.append(d.clock.now+.18)
            if android:d.pause=spend
            else:spend()
            return d.click()
        try:
            d.gateway.start_at(ports.START,frozenset({"detail"}),permit,send)
        except L.StartWithheld:
            pass
        self.assertEqual(len(start),1)
        self.assertEqual(len(d.posted),int(skew<0))
        reopened = d.rig.open().ledger
        entry = reopened.entries[permit.entry.id]
        self.assertEqual(entry.phase, L.PRESSED if skew < 0 else L.CANCELLED)
        if skew < 0:
            with self.assertRaises(L.StartBlocked):
                d.rig.ledger.reserve("fresh")
        else:
            self.assertFalse(reopened.in_flight)
            self.assertIs(entry.facts.get("delivered"), False)
    def test_desktop_before(self):self.boundary(False,-.001)
    def test_android_before(self):self.boundary(True,-.001)
    def test_desktop_equal(self):self.boundary(False,0)
    def test_android_equal(self):self.boundary(True,0)
    def test_desktop_after(self):self.boundary(False,.001)
    def test_android_after(self):self.boundary(True,.001)

    def rollover(self,mode):
        r=Rig([])
        self.addCleanup(r.close)
        clock=r.clock
        china=timezone(timedelta(hours=8))
        midnight=datetime(2026,12,24,tzinfo=china).timestamp()
        clock.offset=midnight-2.6
        today=lambda:datetime.fromtimestamp(clock.wall(),china).date()
        before_day=today()
        ctx=adapters.context()
        image,ocr=film.shot(film.J50)
        facts=film.read(film.J50).facts
        before=(facts['blue_tokens'],facts['coins'])
        started=[];logged=[];sent=[];seen=[];armed=[]
        def click(x,y):
            sent.append((today().isoformat(),round(clock.now,3),x,y))
            raise Stopped
        ctx.tasker.controller=NS(post_click=click)
        def capture():
            clock.sleep(.1);seen.append(today())
            return image
        gateway=Gateway(Observer(capture,lambda _:ocr,event_catalog(0),clock,lambda:False),None,r.ledger)
        host=NS(context=ctx,root=adapters.ROOT,data_root=adapters.ROOT,folder=r.folder,
                clock=clock,observer=gateway.observer,stopping=lambda:ctx.tasker.stopping,journal=r.journal)
        def advance():
            clock.sleep(max(0,2.68-clock.now))
        class Session(loot.Loot):
            # Handoff at the verified event page. Inherit start_race, check_start_budget, tap and check.
            def __init__(self,c,root,folder,args=None):
                self.ctx,self.root,self.log,self.frame=c,root,folder,image
                self.args=args
                self.fuel_detail=dict(fuel_cur=5,fuel_max=5)
                self.car_detail=dict(rating=3229,vehicle_title="Ferrari J50")
                self.slot_balance=before
            def read(self):pass
            def play(self):
                self.session_day=before_day
                self.run_progress=loot.LootRunProgress(1)
                self.run_progress.day=before_day
                self.run_progress.observe_hub(before)
                started.append(today())
                self.start_race()
                raise Stopped
            def record(self,event,**data):
                if event=="tap":
                    logged.append((today(),clock.now))
                    if mode=="log":advance()
        original=r.ledger._write
        def write(e):
            original(e)
            if e.phase==L.ARMED:
                armed.append((today(),clock.now))
                if mode=="arm":advance()
        from ma9_agent.engine.mode_plugin import ActionIntent
        job=DailyJob("daily.cups",gateway,clock,DailyHost(host,"cups"),intent=ActionIntent("race_start"),journal=r.journal)
        c=Campaign([Plan(job)],r.ledger,clock,r.folder/"board.json",restart=lambda:False,journal=r.journal)
        with patch.object(daily_events,"DailyEvents",Session), \
             patch.object(loot,"game_date",today),patch.object(r.ledger,"_write",write):
            report=c.run(seconds=7)
        self.assertEqual(started,[before_day],report)
        self.assertTrue(armed and armed[0][0]==before_day,(report,logged,armed))
        self.assertEqual(r.ledger.in_flight, mode == "clean")
        if mode != "clean":
            entry = list(r.ledger.entries.values())[-1]
            self.assertEqual((entry.phase, entry.facts.get("delivered")), (L.CANCELLED, False))
        if mode=="log":
            self.assertEqual(logged[0][0],before_day)
        self.assertEqual(len(sent),int(mode=="clean"),(mode,armed,logged,sent))
    def test_loot_same_day(self):self.rollover("clean")
    def test_loot_midnight_during_arm(self):self.rollover("arm")
    def test_loot_midnight_during_log(self):self.rollover("log")


class DeliveryGap(unittest.TestCase):
    def exercise(self,android,mode):
        d=ports.Device(self,android)
        d.page=Screen("menu")
        obs=d.gateway.observer
        take,recognize=obs._capture,obs._recognize
        boundary=[];images=[];reads=[]
        def wait():
            if boundary:
                return
            boundary.append(d.clock.now)
            if mode=='new_session':
                d.gateway.purse.reconnect()
            d.clock.sleep(.36 if mode in ('new_session','short') else 6.1)
        def capture():
            if boundary:
                if mode in ('changed', 'one_old'):
                    d.page=replace(ports.GOOD,words=("开始","购买"))
                images.append(d.page.words)
            return take()
        def read(frame):
            if boundary:reads.append(frame.words)
            return recognize(frame)
        def send():
            if android:d.pause=wait
            else:wait()
            return d.click()
        def play(hooks):
            d.page=ports.GOOD
            hooks.launch(send,at=ports.START,before=ports.BEFORE,price=0, zero_ticket_verified=True, car=ports.CAR,shown=d.page)
            raise Stopped
        job=DailyJob("daily.loot",d.gateway,d.clock,SimpleNamespace(play=play))
        with patch.object(obs,"_capture",capture),patch.object(obs,"_recognize",read):
            out=job.run()
        self.assertEqual(len(boundary),1,out)
        self.assertEqual(d.rig.ledger.in_flight, mode in ("short", "steady"))
        if mode not in ("short", "steady"):
            entry = list(d.rig.ledger.entries.values())[-1]
            self.assertEqual((entry.phase, entry.facts.get("delivered")), (L.CANCELLED, False))
        detail=(android,mode,len(images),len(reads),d.posted,out.kind,out.result)
        self.assertEqual(len(d.posted),int(mode in ("short","steady")),detail)
        if mode=="steady" and d.posted:self.assertGreaterEqual(len(reads),1,detail)
    def test_normal_log(self):self.exercise(False,'short')
    def test_normal_pause(self):self.exercise(True,'short')
    def test_offer_on_first_capture(self):self.exercise(True,'changed')
    def test_after_long_log_only_one_old_frame(self):self.exercise(False,'one_old')
    def test_after_long_pause_only_one_old_frame(self):self.exercise(True,'one_old')
    def test_long_pause_requires_fresh_proof(self):self.exercise(True,'steady')
    def test_new_session_invalidates_unchanged_page(self):self.exercise(False,'new_session')


NAME="daily.loot"
START=(500,10000)
END=(500,10200)

class Continuity(unittest.TestCase):
    def resume(self,mode):
        r=Rig([spec(p.name) for p in multiplayer_pages()])
        self.addCleanup(r.close)
        r.gateway.purse.check(START)
        token=r.ledger.reserve(NAME,session=r.gateway.purse.session,before=START)
        r.ledger.arm(token)
        r.ledger.advance(L.PRESSED)
        r.ledger.advance(L.ENTERED)
        good=Screen("home",dict(blue_tokens=END[0],coins=END[1]))
        unknown=Screen(None)
        bad=Screen("home",dict(blue_tokens=END[0],coins=10199))
        conflict=Screen("ambiguous")
        observed=[]
        # Inject a genuine page conflict between two pages that each supply balances.
        if mode=="conflict":
            from ma9_agent.engine.evidence import PageSpec,PageRead
            for key in ("reader1","reader2"):
                r.catalog.pages[key]=PageSpec(key,lambda o:PageRead(facts=good.facts) if o.frame.page=="ambiguous" else None)
        def show():
            if not r.taps:return Screen("rewards",dict(coins_earned=200),("继续",))
            n=len(observed)
            if n==0 and mode=="within_capture":
                r.clock.sleep(6.1)
            if n==0 and mode=="external":
                r.gateway.foreign_input()
            page={"blank":unknown,"conflict":conflict,"conflicting_balance":bad}.get(mode,good) if n==0 else good
            observed.append((page.page,round(r.clock.now,3)))
            return page
        r.screen=show
        def delay(*_):
            if mode=="between" and r.taps and not observed:
                r.clock.now+=6.1
        r.clock.on_sleep=delay
        result=DailyJob(NAME,r.gateway,r.clock,NS(),journal=r.journal).run()
        self.assertEqual(r.ledger.income(),{NAME:(1,200)},result)
        self.assertEqual(r.taps,["继续"])
        # A gap before a fresh menu does not taint it. A stalled capture does.
        expected = 1 if mode in ("clean","between","external") else 2
        self.assertEqual(len(observed),expected,(mode,observed,result))
        self.assertEqual((observed[-1][0],result.facts["after"]),("home",END))
        self.assertFalse(r.ledger.in_flight)
    def test_clean_resume(self):self.resume("clean")
    def test_unknown(self):self.resume("blank")
    def test_ambiguous_read(self):self.resume("conflict")
    def test_bad_read(self):self.resume("conflicting_balance")
    def test_foreign_input(self):self.resume("external")
    def test_long_gap_between_frames(self):self.resume("between")
    def test_long_gap_inside_capture(self):self.resume("within_capture")

    def normal(self,variant):
        # Exercise the normal DailyHost._loot -> Session.settle -> Loot.stable_hub_balance
        # -> Played.after -> daily_flow.play -> StartLedger.settle path.
        r=Rig([])
        self.addCleanup(r.close)
        image,rows=film.shot(film.J50)
        facts=film.read(film.J50).facts
        before=(facts["blue_tokens"],facts["coins"])
        good=(before[0],before[1]+200)
        # Third reading disagrees with the preceding two, as could happen during an update.
        third=(before[0]-1,before[1]+200)
        stream=[good,good]+([third]*6 if variant=="fall" else [good]*6)
        if variant=="gap":stream[:0]=[good,None]
        reads=[]; taps=[]; log=[]
        ctx=adapters.context()
        ctx.tasker.controller=NS(post_click=lambda x,y:taps.append((x,y)) or NS(succeeded=True))
        def capture():
            r.clock.sleep(.15)
            return image
        gateway=Gateway(Observer(capture,lambda f:rows,event_catalog(0),r.clock,lambda:False),None,r.ledger)
        host=NS(context=ctx,root=adapters.ROOT,data_root=adapters.ROOT,folder=r.folder,clock=r.clock,
                observer=gateway.observer,stopping=lambda:False,journal=r.journal)
        class Session(loot.Loot):
            # Leave the stock balance loop, real start, tap and adapter intact.
            def __init__(self,c,root,folder,args=None):
                self.ctx,self.root,self.log,self.frame=c,root,folder,image
                self.args=args
                self.fuel_detail=dict(fuel_cur=5,fuel_max=5)
                self.car_detail=dict(rating=3229,vehicle_title="Ferrari J50")
                self.slot_balance=before
                self.base=NS(balance=before,goals=())
                self.text=""
            def read(self,delay=0):r.clock.sleep(delay)
            def record(self,event,**data):log.append(event)
            def guard(self):pass
            def hub(self):return True
            def amounts(self):
                pair=stream.pop(0)
                reads.append(pair)
                if pair is None:raise RuntimeError("balance not readable")
                return pair
            def play(self):
                self.run_progress=loot.LootRunProgress(1)
                self.run_progress.observe_hub(before)
                self.start_race()
                self.record("strategy_bound")
                self.receipt_coins=200
                self.after=NS(balance=self.settle(before))
                self.record("race_receipt",coins=200,time="00:35.000")
            def settle(self,prior):
                # Begin where the result was seen and the hub has already reappeared.
                return self.stable_hub_balance(prior)
        from ma9_agent.engine.mode_plugin import ActionIntent
        job=DailyJob("daily.cups",gateway,r.clock,DailyHost(host,"cups"),intent=ActionIntent("race_start"),journal=r.journal)
        with patch.object(daily_events,'DailyEvents',Session):
            result=job.run()
        self.assertEqual(len(taps),1,(result,log))
        self.assertGreaterEqual(len(reads),2,(result,log))
        if variant=="fall":
            self.assertEqual(r.ledger.income(),{},(reads,stream[:1],result))
        else:
            self.assertEqual(r.ledger.income(),{"daily.cups":(1,200)},(result,log))
            self.assertEqual(reads[-3:],[good]*3,(reads,result))
    def test_direct_loot_steady(self):self.normal("steady")
    def test_direct_loot_after_unreadable(self):self.normal("gap")
    def test_direct_loot_cannot_book_before_third_read(self):self.normal("fall")


class Boundaries(unittest.TestCase):
    def entered(self):
        r=Rig([])
        self.addCleanup(r.close)
        p=r.ledger.reserve("daily.loot",session="one",before=(500,10000))
        r.ledger.arm(p)
        r.ledger.advance(L.PRESSED)
        r.ledger.advance(L.ENTERED)
        return r,L.Receipt("daily.loot","one",p.entry.id,200,(500,10200))

    def test_even_correct_receipt_requires_end(self):
        r,rec=self.entered()
        with self.assertRaises(L.StartBlocked):r.ledger.settle(rec)
        self.assertEqual(r.open().ledger.current.phase,L.ENTERED)
        self.assertEqual(r.ledger.income(),{})
        with self.assertRaises(L.StartBlocked):r.ledger.reserve("another")

    def test_only_end_allows_foreign_session_to_close_without_credit(self):
        r,rec=self.entered()
        other=replace(rec,session="two")
        with self.assertRaises(L.StartBlocked):r.ledger.settle(other)
        r.open().ledger.advance(L.FINISHED)
        self.assertEqual(r.ledger.settle(other).phase,L.UNCREDITED)
        self.assertEqual(r.open().ledger.income(),{})
        self.assertFalse(r.ledger.in_flight)

    def test_wrong_job_or_number_still_blocked_after_end(self):
        r,rec=self.entered()
        r.ledger.advance(L.FINISHED)
        for wrong in (replace(rec,job="another"),replace(rec,start=rec.start+1)):
            with self.assertRaises(L.StartBlocked):r.ledger.settle(wrong)
            self.assertEqual(r.open().ledger.current.phase,L.FINISHED)
        self.assertEqual(r.ledger.settle(rec).phase,L.BOOKED)
        self.assertEqual(r.open().ledger.income(),{"daily.loot":(1,200)})
        with self.assertRaises(L.StartBlocked):r.ledger.settle(rec)
        self.assertEqual(r.open().ledger.income(),{"daily.loot":(1,200)})

    def storage(self,android,posted):
        dev=Device(self,android)
        def issue():
            if posted:dev.click()
            try:
                raise OSError(errno.ENOSPC,"no space")
            except OSError as exc:
                raise RuntimeError("record failed") from exc
        with self.assertRaises(FaultError) as failure:dev.start(issue)
        self.assertEqual(failure.exception.fault,Fault.HOST)
        self.assertEqual(len(dev.posted),int(posted))
        self.assertTrue(dev.rig.open().ledger.in_flight)
        with self.assertRaises(L.StartBlocked):dev.rig.ledger.reserve("again")
    def test_desktop_before_send(self):self.storage(False,False)
    def test_android_before_send(self):self.storage(True,False)
    def test_desktop_after_send(self):self.storage(False,True)
    def test_android_after_send(self):self.storage(True,True)


if __name__ == "__main__":
    unittest.main()
