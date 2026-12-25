"""No hardware. A transient suspicion may delay navigation, never authorize input."""
from unittest import TestCase
from unittest.mock import patch
import test_mp_entry as ui
from ma9_agent.common_popups import classify_common_popup, dismiss_common_popups
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.navigation import recover_navigation, route
from ma9_agent.mp_runtime import _intro_observation
from ma9_agent.screen_risk import hub_price_recheck


def token(text="2元", score=.13234, box=(192,199,37,6)):
    return dict(text=text, confidence=score, box=list(box))


class NoticeTests(TestCase):
    def test_hub_sweep_only_delays_acquisition_and_never_masks_a_new_panel(self):
        import numpy as np
        from unittest.mock import patch
        from ma9_agent.mp_hub import settled_hub_capture
        for h in (720,802):
            dy = (h-720)//2
            clear = np.zeros((h,1280,3),np.uint8)
            clear[h-90:h-35,690:810] = 255
            clear[h-118:h-109,694:835] = (77,25,249)
            clear[501+dy:553+dy,797:1053] = (119,25,110)
            clear[506+dy:548+dy,808:1042] = (8,217,255)
            sweep = clear.copy()
            sweep[506+dy:548+dy,808:1042] = (60,224,255)
            for i in range(42):
                x = 900+2*i//3
                sweep[506+dy+i,x:x+26] = (239,250,255)
            last = clear.copy()
            warm = clear.copy()
            warm[h-90:h-35,690:810] = (210,249,255)
            steady = iter((clear,last))
            self.assertIs(settled_hub_capture(warm,lambda:next(steady),lambda _:None),last)
            self.assertIsNone(settled_hub_capture(warm,lambda:warm,lambda _:None))
            with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual",return_value=True):
                self.assertIs(settled_hub_capture(warm,lambda:self.fail("purchase"),lambda _:None),warm)
            samples = iter((clear,sweep,clear,last))
            pauses = []
            self.assertIs(settled_hub_capture(sweep,lambda:next(samples),pauses.append),last)
            self.assertEqual(len(pauses),4)
            self.assertIsNone(settled_hub_capture(sweep,lambda:sweep,lambda _:None))
            other = np.zeros_like(clear)
            self.assertIs(settled_hub_capture(sweep,lambda:other,lambda _:None),other)
            with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual",return_value=True):
                self.assertIs(settled_hub_capture(sweep,lambda:self.fail("必须保留原帧"),lambda _:None),sweep)
            self.assertIs(settled_hub_capture(clear,lambda:self.fail("静止帧无需等待"),lambda _:None),clear)
            # The reflection may cover the entire gold control. It can only
            # postpone OCR when both tinted sides and the lettering remain.
            pulse = clear.copy()
            pulse[506+dy:548+dy,808:1042] = (228,251,255)
            pulse[516+dy:537+dy,907:943] = (229,231,234)
            frames = iter([clear, last])
            self.assertIs(settled_hub_capture(pulse,lambda:next(frames),pauses.append),last)
            self.assertIsNone(settled_hub_capture(pulse,lambda:pulse,lambda _:None))
            for color in ((255,255,255), (228,251,255), (65,30,95)):
                blank = pulse.copy()
                blank[506+dy:548+dy,808:1042] = color
                self.assertIs(settled_hub_capture(blank,lambda:self.fail("无字面板须重新识别"),lambda _:None),blank)
            stars = clear.copy()
            for x in (625,654):
                for j, width in enumerate([2,3,3,6,13,12,10,9,8,8,8,4]):
                    stars[172+dy+j,x-width//2:x-width//2+width] = (121,192,225)
            samples = iter((clear,stars,clear,last))
            self.assertIs(settled_hub_capture(stars,lambda:next(samples),pauses.append),last)
            self.assertIsNone(settled_hub_capture(stars,lambda:stars,lambda _:None))
            self.assertIs(settled_hub_capture(stars,lambda:other,lambda _:None),other)
            # Three animations can overlap for more than twelve captures.
            samples = iter([sweep,stars,clear,sweep]*3+[stars,clear,last])
            waits = []
            self.assertIs(settled_hub_capture(stars,lambda:next(samples),waits.append),last)
            self.assertEqual(len(waits),15)
            self.assertGreater(len(set(waits)),1)
            with patch("time.monotonic",side_effect=[0.,0.,4.1]):
                self.assertIsNone(settled_hub_capture(stars,lambda:clear,lambda _:None))
            with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual",return_value=True):
                self.assertIs(settled_hub_capture(stars,lambda:self.fail("不能跳过付费面板"),lambda _:None),stars)
            one = stars.copy()
            one[166+dy:193+dy,639:670] = 0
            self.assertIs(settled_hub_capture(one,lambda:self.fail("单星不适用"),lambda _:None),one)

            # Leaving the hub must use the same acquisition as entering it.
            # No OCR from the crest animation can count toward either proof.
            tabs = [ui.word("每日", 566, h-65), ui.word("多人", 780, h-65)]
            for extra in ([], [ui.word("确认购买", 505, 370), ui.word("￥30", 725, 370)]):
                frames = iter((stars, clear, last, clear))
                observed, trace = [], {}
                def read(ctx, image, roi):
                    observed.append(image)
                    return tabs + (extra if len(observed) == 2 else [])
                ok = recover_navigation(self.ctx, ui.ROOT, "daily", capture=lambda _:next(frames),
                                        ocr=read, sleep=lambda _:None, report=trace)
                self.assertEqual(ok, not extra, trace)
                self.assertEqual(len(observed), 2)
                self.assertIs(observed[0], last)
                self.assertIs(observed[1], clear)
                self.assertEqual(self.ctrl.actions, [])

    def setUp(self):
        self.frame, self.hub = ui.hub()
        self.hub += [ui.word("1234", x, 380) for x in (210,495,780,1065)]
        self.hub += [token("精英", .99, (172,213,76,45)), token("小白",.99,(1029,197,73,39))]
        self.hub.append(ui.word("123+", 563, 27))
        self.banner = ui.word("你离开时所有车的汽油已加满！",670,640)
        self.ctrl = ui._FakeController()
        self.ctx = ui._FakeContext(self.ctrl)

    def replay(self, pages, stop=False):
        trace = {}
        seq = iter(pages)
        def sleep(_):
            if stop:
                self.ctx.tasker.stopping = True
        with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            ok = recover_navigation(self.ctx,ui.ROOT,"classic",capture=lambda _:self.frame,
                ocr=lambda *_:next(seq,pages[-1]),sleep=sleep,report=trace)
        self.assertEqual(self.ctrl.actions,[])
        return ok,trace

    def test_two_new_confirmations_after_obstruction(self):
        hub = self.hub
        ok,trace = self.replay([hub,hub+[self.banner],hub+[self.banner,token()],hub,hub])
        self.assertTrue(ok,trace)
        self.assertEqual([s["page"] for s in trace["steps"]],
                         ["ready","bottom_notice","recheck_price","ready","ready"])
        for goal in ("all","garage","gauntlet",ui.Event.TRIAL,ui.Event.WEEKEND):
            self.assertEqual(route(self.frame,hub+[self.banner],goal,None),("bottom_notice",None))

    def test_wait_only_never_whitelist(self):
        for weak in (token(),token("€",.149,(485,15,24,24)),token("￥",.48,(1058,177,18,17))):
            rows = self.hub+[weak]
            self.assertEqual(classify_common_popup(rows,frame=self.frame).reason,"unverified_spend")
            self.assertTrue(hub_price_recheck(rows,self.frame))
            ok,trace = self.replay([rows])
            self.assertFalse(ok)
            self.assertEqual(trace["reason"],"popup:unverified_price_persisted")
        self.assertFalse(self.replay([self.hub+[self.banner],self.hub],True)[0])

    def test_real_risk_not_deferred(self):
        for extra in ([token(score=.88)], [token(box=(192,199,37,18))],
                      [token(box=(600,500,37,6))], [token(),ui.word("30",235,200)],
                      [token(),ui.word("确认支付",500,320)], [token(),ui.word("充值",380,270)],
                      [token(),ui.word("其他设备登录",520,290)], [token(),ui.word("点券",460,365)]):
            rows = self.hub+[self.banner]+extra
            self.assertFalse(hub_price_recheck(rows,self.frame))
            with self.assertRaises(Halt):
                route(self.frame,rows,"classic",None)
        self.assertFalse(hub_price_recheck([token()],self.frame))

    def test_recovery_recaptures_without_consuming_popup_budget(self):
        for intro in (False,True):
            pages=iter([self.hub+[token()],self.hub+[self.banner],self.hub,self.hub])
            io=dict(capture_fn=lambda _:self.frame,ocr_fn=lambda *_:next(pages),sleep=lambda _:None)
            if intro:
                _,words,ok=_intro_observation(self.ctx,self.frame,next(pages),**io)
                self.assertTrue(ok)
                self.assertIs(words,self.hub)
            else:
                out=dismiss_common_popups(self.ctx,stop_on_spend=True,allow_settlement=True,max_rounds=1,**io)
                self.assertEqual((out.stop_reason,out.handled_count),("clean",0))
            self.assertEqual(self.ctrl.actions,[])
            self.assertIsNone(next(pages, None))

    def test_interrupted_clean_pair_or_changed_hub_still_denies_input(self):
        initial = self.hub+[token()]
        for last in ([*self.hub, token("￥40", .98)], [*self.hub, ui.word("购买", 655, 511)],
                     [r for r in self.hub if r["text"] != "对决"]):
            pages = iter([self.hub, last])
            _, _, ok = _intro_observation(self.ctx, self.frame, initial,
                capture_fn=lambda _: self.frame, ocr_fn=lambda *_: next(pages), sleep=lambda _: None)
            self.assertFalse(ok)
            self.assertEqual(self.ctrl.actions, [])

    def test_navigation_and_intro_bind_the_hub_and_both_balances(self):
        initial = self.hub+[token()]
        for last in ([dict(r, text="1,233+") if r["text"] == "1,234+" else r for r in self.hub],
                     [dict(r, text="22,346+") if r["text"] == "22,345+" else r for r in self.hub],
                     [r for r in self.hub if r["text"] not in ("1,234+", "22,345+")],
                     [r for r in self.hub if r["text"] != "对决"],
                     [*self.hub, ui.word("确认", 501, 376)]):
            ok, trace = self.replay([initial, self.hub, last])
            self.assertFalse(ok)
            self.assertEqual(len(trace["steps"]), 3)
            pages = iter([self.hub, last])
            _, _, ok = _intro_observation(self.ctx, self.frame, initial,
                capture_fn=lambda _: self.frame, ocr_fn=lambda *_: next(pages), sleep=lambda _: None)
            self.assertFalse(ok)
            self.assertEqual(self.ctrl.actions, [])

    def test_rookie_star_beside_closed_reward_needs_two_new_clean_frames(self):
        import numpy as np
        from types import SimpleNamespace
        from ma9_agent.common_popups import hub_reference
        from ma9_agent.daily_loot import Loot

        for h in (720,802):
            dy=(h-720)//2
            f, wallet = ui.screen(np.zeros((h,1280,3),np.uint8))
            f[h-90:h-35,690:810] = 255
            f[512+dy:544+dy,825:1025] = (15,202,251)
            for j, width in enumerate([2,2,3,6,12,12,10,8,8,8,8,4]):
                f[173+dy+j,639-width//2:639-width//2+width] = (121,192,225)
            base = [ui.word(t,x,y+dy) for t,x,y in (
                ("幽灵系列赛",355,419),("世界系列赛",355,456),("10天01小时",355,90),
                ("试驾挑战",640,418),("大师系列赛",640,455),("03天01小时",640,90),
                ("赛事结束",925,92),("奖励已就绪",925,480),("领取",925,528))]
            base.extend([*wallet,ui.word("多人",780,h-62),token("小白",.998,(600,193+dy,77,45))])
            glyph = token("￥",.17,(629,169+dy,17,17))
            rows = [*base,glyph]
            self.assertTrue(hub_price_recheck(rows,f))
            self.assertEqual(hub_reference(f,rows),hub_reference(f,base))
            self.assertIsNotNone(hub_reference(f,rows))
            self.assertEqual(classify_common_popup(rows,frame=f).kind.value,"forbidden_purchase")
            for bad in ([*base,dict(glyph,confidence=.80)],[*rows,ui.word("确认购买",300,301,.01)],
                        [*rows,ui.word("35",662,180+dy)], [w for w in rows if w["text"]!="领取"],
                        [dict(w,text="职业") if w["text"]=="小白" else w for w in rows]):
                self.assertFalse(hub_price_recheck(bad,f))
            def review(pages):
                state = SimpleNamespace(frame=f,rows=rows,ctx=self.ctx,n=0,record=lambda *_a,**_k:None)
                def read():
                    state.n += 1
                    state.rows = next(pages)
                state.read = read
                with patch("ma9_agent.daily_loot.wait_or_stop"):
                    return Loot._recheck_multiplayer_tab(state), state.n

            self.assertEqual(review(iter([base,rows,base,base])),(True,4))
            for pages in ([rows]*6,[base,[*base,ui.word("确认",505,530,.02)]],
                          [base,[dict(w,text="1,220+") if w["text"]=="1,234+" else w for w in base]]):
                with self.assertRaises(RuntimeError):
                    review(iter(pages))
            self.assertEqual(self.ctrl.actions,[])
            f[166+dy:193+dy,608:662] = 0
            self.assertFalse(hub_price_recheck(rows,f))

    def test_two_stars_beside_ended_reward_and_club_shine_are_wait_only(self):
        import numpy as np
        from ma9_agent.common_popups import hub_reference, recheck_hub
        from ma9_agent.mp_hub import active_pair_before_reward, upper_entry
        for h in (720, 802):
            dy = (h-720)//2
            f, wallet = ui.screen(np.zeros((h,1280,3), np.uint8))
            f[h-90:h-35,690:810] = 255
            f[512+dy:544+dy,825:1025] = (15,202,251)
            for x in (625,654):
                for j, width in enumerate([2,3,3,6,13,12,10,9,8,8,8,4]):
                    f[172+dy+j, x-width//2:x-width//2+width] = (121,192,225)
            base = [ui.word(t,x,y+dy) for t,x,y in (
                ("幽灵系列赛",355,419),("世界系列赛",355,456),("10天01小时",355,90),
                ("试驾挑战",640,418),("大师系列赛",640,455),("03天01小时",640,90),
                ("赛事结束",925,92),("奖励已就绪",925,480),("领取",925,528))]
            base.extend([*wallet,ui.word("多人",780,h-62),token("菜鸟",.998,(598,194+dy,79,49))])
            star = token("★",.995,(642,168+dy,20,18))
            glyph = token("￥",.763,(613,165+dy,25,24))
            rows = base + [star, glyph]
            shine = f.copy()
            for i in range(55):
                shine[h-90+i, 875+10+i:875+79+i] = 255
            self.assertIsNotNone(active_pair_before_reward(base, f))
            self.assertIsNone(active_pair_before_reward(base, shine))
            self.assertIsNone(upper_entry(rows, frame=shine))
            self.assertIsNone(upper_entry(base, frame=shine))
            self.assertIsNone(hub_reference(shine, base))
            self.assertIsNotNone(hub_reference(f, base))
            # A missing label cannot bind the initial price review. During
            # re-observation a matching diagonal highlight only resets it.
            blink = f.copy()
            blink[h-90:h-35,690:764] = (255, 230, 155)
            blink[h-118:h-109,694:835] = (77, 25, 249)
            blink[501+dy:553+dy,797:1053] = (119,25,110)
            blink[506+dy:548+dy,808:1042] = (60,224,255)
            for i in range(42):
                x = 900 + 2*i//3
                blink[506+dy+i,x:x+26] = (239,250,255)
            partial = [w for w in base if w["text"] not in ("多人", "领取")]
            self.assertIsNone(hub_reference(blink, partial))
            self.assertIsNone(upper_entry(partial, frame=blink))
            self.assertFalse(hub_price_recheck(partial+[star,glyph], blink))
            def replay(pages, event=False):
                frames, labels = map(iter, zip(*pages))
                grab = lambda _: next(frames)
                read = lambda *_: next(labels)
                if event:
                    obj = ui.EventSession(ui.Event.TRIAL, ui.ROOT)
                    obj.guard = ui.DailyGuard(self.ctx, grab, read, lambda _: None, None)
                    return obj._entry_read("event_entry")
                return recheck_hub(self.ctx, f, rows, capture_fn=grab, ocr_fn=read, sleep=lambda _:None)
            tail = f.copy()
            follow = [(f,base), (shine,base), (f,base), (blink,partial), (f,base), (tail,base)]
            self.assertIs(replay(follow)[0], tail)
            weak = [dict(w,confidence=.67) if w["text"]=="多人" else w for w in base]
            fade = f.copy()
            fade[h-118:h-109,694:835] = (77,25,249)
            self.assertIsNone(hub_reference(fade,weak))
            self.assertIsNone(upper_entry(weak,frame=fade))
            self.assertIsNone(replay([(f,weak),(f,base),(f,base)]))
            self.assertIsNone(replay([(fade,weak)]*6))
            self.assertIs(replay([(f,base),(fade,weak),(f,base),(tail,base)])[0],tail)
            residual = token("取",.989,(924,518+dy,22,19))
            half = partial + [residual]
            self.assertIsNone(hub_reference(blink,half))
            self.assertIsNone(upper_entry(half,frame=blink))
            self.assertIs(replay([(f,base),(blink,half),(f,base),(tail,base)])[0],tail)
            self.assertIsNone(replay([(blink,half)]*6))
            for extras in ([residual,residual],[dict(residual,text="领")],[dict(residual,text="0")],
                           [dict(residual,confidence=.89)],[residual,ui.word("确认",725,363,.1)]):
                self.assertIsNone(replay([(blink,partial+extras),(f,base),(f,base)]))
            self.assertIs(replay([(f,rows), *follow], event=True).frame, tail)
            # The reflected stripe can cross the left edge, leaving 领取
            # visible but the gold template momentarily unverifiable.
            edge = blink.copy()
            edge[h-90:h-35,690:810] = 255
            edge[506+dy:548+dy,808:1042] = (90,230,255)
            edge[553+dy,797:1053] = (119,25,110)
            edge[515+dy:539+dy,913:937] = (41,85,103)
            for i in range(42):
                x = 841 + 2*i//3
                edge[506+dy+i,x:x+26] = (239,250,255)
            self.assertIsNone(hub_reference(edge, base))
            self.assertIs(replay([(f,base),(edge,base),(f,base),(tail,base)])[0],tail)
            edge[513+dy:541+dy,961:1010] = 0
            self.assertIsNone(replay([(edge,base)]))
            self.assertIsNone(replay([(shine,base)]*6))
            self.assertIsNone(replay([(f,partial)]))
            different = [dict(w,text="1,233+") if w["text"]=="1,234+" else w for w in partial]
            self.assertIsNone(replay([(blink,different)]))
            with self.assertRaises(Halt):
                replay([(f,rows), (blink,different)], event=True)
            self.assertIsNone(replay([(blink, partial + [ui.word("¥6", 921, 528+dy)])]))
            for first in (f, shine):
                self.assertEqual(hub_reference(first, rows), hub_reference(f, base))
                self.assertEqual(classify_common_popup(rows, frame=first).kind.value, "forbidden_purchase")
                self.assertEqual(route(first, rows, "classic", None), ("recheck_price", None))
                def review(pages):
                    seq = iter(pages)
                    return recheck_hub(self.ctx, first, rows, capture_fn=lambda _: f,
                                       ocr_fn=lambda *_: next(seq), sleep=lambda _: None)
                self.assertIs(review([base, rows, base, base])[1], base)
                self.assertIsNone(review([rows]*6))
                self.assertIsNone(review([base, base+[ui.word("确认", 480, 523, .01)]]))
                self.assertIsNone(review([base, [dict(w,text="职业") if w["text"]=="菜鸟" else w for w in base]]))
                for bad in (base+[glyph], base+[star,dict(glyph,confidence=.8)],
                            rows+[ui.word("25",662,177+dy)], rows+[ui.word("购买",670,302,.01)],
                            rows+[ui.word("¥6",860,257,.1)], [w for w in rows if w["text"]!="领取"]):
                    self.assertFalse(hub_price_recheck(bad, first))
                self.assertEqual(self.ctrl.actions, [])
            shine[h-90:h-35,875:1010] = 255
            self.assertFalse(hub_price_recheck(rows, shine))
            f[166+dy:193+dy,641:670] = 0
            self.assertFalse(hub_price_recheck(rows, f))

    def test_trial_rank_stars_bind_a_passive_review_to_the_same_wallet(self):
        import numpy as np
        from ma9_agent.common_popups import hub_reference, recheck_hub
        for h in (720, 802):
            dy = (h-720)//2
            f, wallet = ui.screen(np.zeros((h, 1280, 3), np.uint8))
            f[h-90:h-35, 690:810] = 255
            f[512+dy:544+dy, 825:1025] = (15, 202, 251)
            for x, top in ((610, 173), (637, 171), (664, 173)):
                for j, width in enumerate([1, 3, 3, 5, 13, 11, 10, 7, 7, 8, 8, 3]):
                    f[top+dy+j, x-width//2:x-width//2+width] = (121, 192, 225)
            base = [ui.word(t, x, y+dy) for t, x, y in (
                ("幽灵系列赛", 355, 419), ("世界系列赛", 355, 456), ("10天01小时", 355, 90),
                ("试驾挑战", 640, 418), ("大师系列赛", 640, 455), ("03天01小时", 640, 90),
                ("赛事结束", 925, 92), ("奖励已就绪", 925, 480), ("领取", 925, 528))]
            base.extend([*wallet, ui.word("多人", 780, h-62), token("职业", .999, (592, 187+dy, 90, 48))])
            peer = token("★", .99, (604, 173+dy, 14, 12))
            glyph = token("￥", .753, (650, 169+dy, 23, 20))
            rows = [*base, peer, glyph]
            self.assertEqual(classify_common_popup(rows, frame=f).kind.value, "forbidden_purchase")
            self.assertEqual(route(f, rows, "classic", None), ("recheck_price", None))
            self.assertEqual(hub_reference(f, rows), hub_reference(f, base))

            def review(pages):
                seq = iter(pages)
                return recheck_hub(self.ctx, f, rows, capture_fn=lambda _: f,
                                   ocr_fn=lambda *_: next(seq), sleep=lambda _: None)

            tail = base[:]
            self.assertIs(review([base, rows, base, tail])[1], tail)
            self.assertIsNone(review([rows]*6))
            changed = [dict(w, text="1,233+") if w["text"] == "1,234+" else w for w in base]
            self.assertIsNone(review([base, changed]))
            for bad in (base+[glyph], base+[dict(peer, confidence=.89), glyph],
                        base+[peer, dict(glyph, confidence=.8)], base+[peer, dict(glyph, text="￥6")],
                        [dict(w, text="菜鸟") if w["text"] == "职业" else w for w in rows],
                        rows+[ui.word("7", 681, 179+dy, .03)], rows+[ui.word("确认", 621, 555, .01)]):
                self.assertFalse(hub_price_recheck(bad, f))
            for left, right in ((604, 617), (630, 645), (658, 671)):
                partial = f.copy()
                partial[166+dy:190+dy, left:right] = 0
                self.assertFalse(hub_price_recheck(rows, partial))
            with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True):
                self.assertFalse(hub_price_recheck(rows, f))
            # A bobbing crest can lose all peer OCR. A complete rim and
            # matching silhouettes are independent evidence for a wait only.
            crest = f.copy()
            crest[166+dy:189+dy,628:647] = f[165+dy:188+dy,628:647]
            for x in range(572, 708):
                top = 159 + dy + round(5 * ((x - 640) / 63) ** 2)
                crest[top:top+4, x] = (121, 192, 225)
            weak = base + [dict(peer, confidence=.33), glyph]
            self.assertEqual(route(crest, weak, "classic", None), ("recheck_price", None))
            self.assertIsNone(classify_common_popup(weak, frame=crest).target)
            # Partly overlapping low-confidence glyphs under the rank label
            # can concatenate into a price. Nothing here suppresses that veto.
            from ma9_agent.screen_risk import risk_words
            left = token("A3", .35, (604, 227+dy, 40, 37))
            right = token("元", .11, (625, 223+dy, 51, 50))
            joined = base + [left, right]
            self.assertEqual(risk_words(joined), ("3元",))
            self.assertEqual(route(crest, joined, "classic", None), ("recheck_price", None))
            self.assertEqual(hub_reference(crest, joined), hub_reference(crest, base))
            self.assertIsNone(classify_common_popup(joined, frame=crest).target)
            self.assertFalse(hub_price_recheck(joined, f))
            for a, b in ((dict(left, text="3"),right), (dict(left,confidence=.4),right),
                         (left,dict(right,confidence=.25)), (left,dict(right,box=[644,223+dy,51,50]))):
                self.assertFalse(hub_price_recheck(base+[a,b],crest))
            for price in ("确认","同意","重试","授权","登录","购买","7元","支付","蓝币","兑换","¥9","6"):
                self.assertFalse(hub_price_recheck(joined+[token(price,.01,(675,224+dy,28,33))],crest))
            self.assertEqual(self.ctrl.actions, [])
            scaled = crest.copy()
            scaled[168+dy:188+dy, 650:674] = crest[168+dy:188+dy, 651:675]
            scaled[189+dy, 624:658] = (121, 192, 225)  # lettering below the star row
            self.assertTrue(hub_price_recheck(weak, scaled))
            for a, b in ((615, 628), (647, 660)):
                joined = scaled.copy()
                joined[177+dy:179+dy, a:b] = (121, 192, 225)
                self.assertFalse(hub_price_recheck(weak, joined))
            off_axis = scaled.copy()
            off_axis[168+dy:188+dy, 626:650] = scaled[168+dy:188+dy, 622:646]
            self.assertFalse(hub_price_recheck(weak, off_axis))
            for bad in (weak + [ui.word("6", 681, 179+dy, .01)],
                        weak + [ui.word("确定", 641, 410, .02)], base + [dict(glyph, text="￥6")]):
                self.assertFalse(hub_price_recheck(bad, crest))
            broken = crest.copy()
            broken[149+dy:170+dy, 597:603] = 0
            self.assertFalse(hub_price_recheck(weak, broken))
            changed_star = crest.copy()
            changed_star[169+dy:188+dy,655:674,0] = 255
            self.assertFalse(hub_price_recheck(weak, changed_star))
            with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual", return_value=True):
                self.assertFalse(hub_price_recheck(weak, crest))
            self.assertEqual(self.ctrl.actions, [])

    def test_three_card_ranks_need_both_gold_stars_and_an_isolated_symbol(self):
        f, wallet = ui.screen(ui.blank())
        for x in (625, 654):
            for j, width in enumerate([2, 3, 3, 6, 13, 12, 10, 9, 8, 8, 8, 4]):
                f[172+j, x-width//2:x-width//2+width] = (121, 192, 225)
        base = [ui.word(t, x, y) for t,x,y in (
            ("多人",780,658), ("经典系列赛",355,419), ("世界系列赛",355,456),
            ("试驾挑战",640,418), ("大师系列赛",640,455), ("对决",925,415))]
        base.extend([*wallet, token("菜鸟", .998, (598,194,79,49))])
        glyph = token("￥", .691, (637,162,29,29))
        rows = [*base, glyph]
        self.assertEqual(classify_common_popup(rows,frame=f).kind.value, "forbidden_purchase")
        self.assertEqual(route(f,rows,"classic",None), ("recheck_price",None))
        seq = iter([base, rows, base, base])
        _, words, ok = _intro_observation(self.ctx, f, rows,
            capture_fn=lambda _:f, ocr_fn=lambda *_:next(seq), sleep=lambda _:None)
        self.assertTrue(ok)
        self.assertIs(words, base)
        self.assertIsNone(next(seq, None))
        self.assertEqual(self.ctrl.actions, [])
        for extra in (ui.word("45",679,176), ui.word("确认",598,550), ui.word("支付",640,420)):
            self.assertFalse(hub_price_recheck(rows+[extra],f))
        f[168:187,615:637] = 0
        self.assertFalse(hub_price_recheck(rows,f))
