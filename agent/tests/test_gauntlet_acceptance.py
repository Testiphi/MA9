import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock

from ma9_agent.gauntlet_budget import Budget
from ma9_agent.gauntlet_guard import Halt
from ma9_agent.gauntlet_controls import handle_guide


class Acceptance(unittest.TestCase):
    @patch("ma9_agent.gauntlet_reconnect.find_modal_pink_close_x", return_value=(1082,247))
    def test_conflict_wait_and_cancel(self, _):
        from ma9_agent.gauntlet_reconnect import delayed_return
        from ma9_agent.gauntlet_daily_fsm import GauntletScreenState as Screen
        import numpy as np
        words = [dict(text=t,confidence=.98) for t in ("检测到并行存取行为","该账号从另一台设备登录。")]
        popup = SimpleNamespace(words=words,frame=None)
        lobby = SimpleNamespace(words=[],frame=np.zeros((720,1280,3),np.uint8))
        for minutes in (0, True, "10", 1, 10, 30, 60):
            io = Mock()
            io.read.side_effect = [popup,popup,popup,lobby]
            ok = delayed_return(io,minutes,lambda s: SimpleNamespace(screen=Screen.RANKED_LOBBY),
                                emit=Mock())
            if not ok:
                self.assertNotIn(minutes,(10,30,60))
                io.read.assert_not_called()
                continue
            self.assertEqual(sum(x.args[0] for x in io.wait.call_args_list),minutes*60+2.35)
            io.tap.assert_called_once_with((1082,247),"phone_close_failed")
        for changed in (lobby, SimpleNamespace(words=words+[dict(text="购买")],frame=None),None):
            io = Mock()
            io.read.side_effect = [popup,popup,changed]
            if changed is None:
                io.wait.side_effect = Halt("tasker_stopping","stopped")
            with self.assertRaises(Halt):
                delayed_return(io,10,Mock(),emit=Mock())
            io.tap.assert_not_called()

    def test_phone_interrupt_before_hud(self):
        import numpy as np
        from ma9_agent.gauntlet_race_guard import RaceMonitor
        io = Mock()
        frame = np.zeros((720,1280,3),np.uint8)
        frame[222:270,1070:1120] = (104,30,254)
        io.capture.return_value = frame
        io.read.return_value.words = [dict(text=t,confidence=.98)
                                      for t in ("检测到并行存取行为","该账号从另一台设备登录。")]
        with self.assertRaisesRegex(Halt, "account_conflict"):
            RaceMonitor(io,Mock()).capture(None)
        io.tap.assert_not_called()

    def test_split_ticket_is_one_adjacent_counter(self):
        from ma9_agent.gauntlet_guard import join_ticket_parts
        first = dict(box=[497,138,17,18], text="2", confidence=.99)
        second = dict(box=[514,135,35,29], text="/5", confidence=.92)
        self.assertEqual(join_ticket_parts([second,first])[0]["text"], "2/5")
        for changes in (dict(confidence=.8), dict(box=[558,135,35,29]), dict(text="/3")):
            rows = [first, dict(second, **changes)]
            self.assertEqual(join_ticket_parts(rows), rows)

    def test_missing_ticket_digit_requires_two_zoom_reads(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import DailyGuard
        frame = np.zeros((720,1280,3),dtype=np.uint8)
        rows = [dict(text="挑战1",confidence=.99,box=[x,516,120,39]) for x in (189,594,997)]
        rows.append(dict(text="/5",confidence=.97,box=[516,135,33,29]))
        for second in ("1/5","2/5"):
            io=Mock()
            io.ocr_fn.side_effect=[rows,[dict(text="1/5",confidence=.98)],[dict(text=second,confidence=.98)]]
            DailyGuard.read(io,"counter",frame=frame)
            observed = io.observe.call_args.args[1]
            self.assertEqual(observed[-1]["text"],"1/5" if second=="1/5" else "/5")

    def test_recentered_orange_ticket_and_red_fragment_need_two_full_fractions(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import DailyGuard
        frame = np.zeros((720,1280,3),np.uint8)
        frame[143:158,439:465] = (0,145,245)
        frame[139:162,495:499] = (60,8,246)
        frame[148:152,495:512] = (60,8,246)
        buttons = [dict(text="挑战1",confidence=.99,box=[x,516,120,39]) for x in (189,594,997)]
        suffix = dict(text="/5",confidence=.97,box=[516,135,33,29])
        weak = dict(text="7",confidence=.11,box=[497,142,13,15])
        def observe(token, last="4/5", image=frame):
            io = Mock()
            io.ocr_fn.side_effect = [buttons+[token,suffix], [dict(text="4/5",confidence=.98)],
                                     [dict(text=last,confidence=.98)]]
            DailyGuard.read(io,"counter",frame=image)
            return io.observe.call_args.args[1]
        for t in (weak,dict(weak,text="1",confidence=.38,box=[494,138,19,19])):
            self.assertEqual(observe(t)[-1]["text"],"4/5")
            self.assertEqual(observe(t,"1/5")[-1],suffix)
        for changed in (dict(weak,text="¥"),dict(weak,confidence=.93),dict(weak,box=[509,142,13,15])):
            self.assertIn(changed,observe(changed))
        frame[134:168,480:544] = 0
        self.assertIn(weak,observe(weak))

    @patch("ma9_agent.gauntlet_controls.require_clear")
    def test_summary_mission_banner_waits_for_two_buttons(self, clear):
        import numpy as np
        from ma9_agent.gauntlet_controls import verified_race_target
        frame = np.zeros((720,1280,3),np.uint8)
        frame[620:700,940:1200] = [0,240,200]
        banner = SimpleNamespace(frame=frame, words=[dict(text="在对决中完成桶滚 已完成 等级50")])
        done = SimpleNamespace(frame=frame, words=[dict(text="继续",box=[1020,650,80,30],confidence=.99)])
        obs = Mock()
        io = Mock()
        io.read.side_effect = [done,done]
        point = verified_race_target(io,banner,obs,lambda s: obs,labels=("继续","CONTINUE"))
        self.assertEqual(point,(1060,665))
        self.assertEqual(io.read.call_count,2)
        io.tap.assert_not_called()

    def test_summary_curtain_discards_previous_button_and_never_accepts_price(self):
        import numpy as np
        from ma9_agent.gauntlet_controls import verified_race_target
        from ma9_agent.gauntlet_daily_fsm import GauntletScreenState
        frame = np.zeros((720,1280,3),np.uint8)
        frame[620:700,940:1200] = [0,240,200]
        obs = Mock(screen=GauntletScreenState.ATTACK_RESULT_SUMMARY, attack_summary_won=False)
        clear = SimpleNamespace(frame=frame, words=[dict(text="继续",box=[1020,650,80,30],confidence=.99)])
        curtain = SimpleNamespace(frame=frame, words=[])
        io = Mock()
        io.read.side_effect = [curtain,clear,clear]
        self.assertEqual(verified_race_target(io,clear,obs,lambda s: obs,labels=("继续","CONTINUE")),
                         (1060,665))
        self.assertEqual(io.read.call_count,3)
        io.read.side_effect = [SimpleNamespace(frame=frame,words=[
            dict(text="购买",box=[1020,650,80,30],confidence=.25)])]
        with self.assertRaises(Halt):
            verified_race_target(io,curtain,obs,lambda s: obs,labels=("继续","CONTINUE"))
        io.tap.assert_not_called()

    def test_tiered_icon_and_price_conflicts(self):
        import numpy as np
        import base64, zlib
        from ma9_agent.gauntlet_tickets import _TIERS, later_price
        frame = np.full((720,1280,3),255,np.uint8)
        for x, encoded in zip((394,786), _TIERS[1][1:]):
            mask = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(encoded)),
                                               dtype=np.uint8)).reshape(48,100)
            frame[492:540,x:x+100][mask>0] = 0
        words = [dict(text=t,confidence=.95,box=[x,492,90,44])
                 for t,x in [("50",396),("10",793)]]
        sample = SimpleNamespace(frame=frame,words=words)
        self.assertEqual(later_price(sample),50)
        for text in ("15", "点券", "0", "8"):
            words[1]["text"] = text
            with self.assertRaises(Halt):
                later_price(sample)
        words[1]["text"] = "10"
        frame[492:540,394:494] = frame[492:540,786:886]
        with self.assertRaises(Halt):
            later_price(sample)

    def test_last_ticket_requires_both_icons_and_four_independent_digit_reads(self):
        import base64
        import zlib
        import numpy as np
        from ma9_agent.gauntlet_guard import Sample
        from ma9_agent.gauntlet_tickets import _TIERS, daily_quote, later_price
        frame = np.full((720,1280,3),255,np.uint8)
        for x,encoded in zip((394,786), _TIERS[1][1:]):
            frame[478:553,x-94:x+192] = (0,245,190)
            mask = np.unpackbits(np.frombuffer(zlib.decompress(base64.b64decode(encoded)),
                                              dtype=np.uint8)).reshape(48,100)
            frame[492:540,x:x+45][mask[:,:45]>0] = 0
        for x in (447,468,836,856):
            frame[502:528,x:x+16] = 0
        def tag(text,x,y,confidence=.98):
            return dict(text=text,confidence=confidence,box=[x-36,y-10,72,20])
        words = [tag("补充对决券",640,180),tag("0/5",640,360),tag("要立刻购买1张票券吗?",640,427),
                 tag("还可购买：1张",640,581),tag("30,000+",740,30),tag("1,234,567+",920,30),
                 tag("▲90",444,515,.751),tag("20",836,515)]
        page = Sample(frame,words,30000,1234567)
        io = Mock()
        def digits(*values):
            return [[tag(t,52,60)] for t in values]
        reads = digits("90","90","20","20")
        io.ocr_fn.side_effect = reads
        self.assertEqual(daily_quote(page,4,page,io=io), (360,515))
        self.assertEqual(io.ocr_fn.call_count,4)
        with self.assertRaises(Halt):
            later_price(page)
        with self.assertRaises(Halt):
            daily_quote(page,3,page,io=io)
        for mismatch in (digits("90","90","20","19"), digits("90","90","21","20"),
                         digits("90","80","20","20"), digits("90","90","20")+[[]],
                         [[tag("90",54,70,.94)]]):
            io.ocr_fn.side_effect = mismatch
            with self.assertRaises(Halt):
                daily_quote(page,4,page,io=io)
        for index,value in ((1,"1/5"),(2,"要立刻购买5张票券吗?"),(3,"还可购买：2张"),
                            (4,"29,999+"),(-2,"▲100"),(-2,"90"),(-1,"18")):
            with patch.dict(words[index], text=value), self.assertRaises(Halt):
                io.ocr_fn.side_effect = reads
                daily_quote(page,4,page,io=io)
        with patch.dict(words[-1], confidence=.81), self.assertRaises(Halt):
            io.ocr_fn.side_effect = reads
            daily_quote(page,4,page,io=io)
        frame[492:540,394:439] = frame[492:540,786:831]
        io.ocr_fn.side_effect = reads
        with self.assertRaises(Halt):
            daily_quote(page,4,page,io=io)
        io.tap.assert_not_called()

    def test_race_target_time_is_not_opponent_selection(self):
        from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen, GauntletScreenState
        rows = [dict(text=t, confidence=.97, box=[980, y, 234, 32])
                for y, t in [(160, "要挑战的对手时间:"), (196, "00:29.128")]]
        self.assertEqual(observe_gauntlet_screen(rows).screen, GauntletScreenState.UNKNOWN)

    def test_late_result_after_finish_animation(self):
        from ma9_agent.gauntlet_race_guard import RaceMonitor, GauntletScreenState
        summary = SimpleNamespace(status="finished_race", race_started=True,
            stop_reason="hud_absent_after_race", last_screen="unknown", accepted_progress=99)
        io = Mock()
        monitor = RaceMonitor(io, Mock())
        monitor.inspected = SimpleNamespace(screen=GauntletScreenState.UNKNOWN)
        monitor.frame = object()
        monitor.finish_animation = True
        def result(*args):
            monitor.finish_animation = False
            return SimpleNamespace(screen=GauntletScreenState.BO5_RACE_RESULT)
        monitor.inspect = result
        monitor.verify(summary)
        io.capture.assert_called_once_with("finish_animation")
        io.tap.assert_not_called()

    def test_detail_header_excludes_blueprint_count(self):
        from ma9_agent.duel_attack_lineup import AttackSlotRunner
        runner = Mock()
        runner.full_rows = [dict(text=t,confidence=.93,box=[172,y,96,24])
                            for t,y in [("CZINGER",109),("21C",132),("36/40",160)]]
        rows = AttackSlotRunner.ocr(runner, runner.frame, (160,76,300,110))
        self.assertEqual([w["text"] for w in rows], ["CZINGER","21C"])
        runner.ocr_fn.assert_not_called()

    def test_non_target_truncated_rating_requires_matching_suffix_and_vehicle(self):
        from ma9_agent import duel_vehicle_runtime as dv
        def card(vid, value):
            return dict(vehicle={"id":vid}, performance=[value,None])
        with (patch.object(dv, "_frame"), patch.object(dv, "_selection_title",return_value=True),
              patch.object(dv, "_visible") as visible, patch.object(dv, "_same_target_card",return_value=True),
              patch.object(dv, "wait_or_stop") as wait):
            original = [card("other",4264)]
            visible.side_effect = [([card("other",264)],[]), ([card("other",4265)],[]),
                                   ([card("third",4264)],[])]
            self.assertTrue(dv._unchanged_page(None, [], original, "target", rolling_retries=1))
            self.assertFalse(dv._unchanged_page(None, [], original, "target", rolling_retries=1))
            self.assertFalse(dv._unchanged_page(None, [], original, "target", rolling_retries=1))
            wait.assert_not_called()

    @patch("ma9_agent.gauntlet_controls.require_clear")
    def test_expand_only_unread_track_without_changing_challenge(self, _):
        from ma9_agent.gauntlet_controls import expand_unread_map
        def page(opened, tickets=2):
            snap = dict(tracks=["A","B","C","D" if opened else None,"E"],
                        opponent_times=[33,28,25,26,37], slot_outcomes=["pending"]*5,
                        complete=opened)
            return SimpleNamespace(screen="attack_squad", tickets_cur=tickets,
                attack_snapshot=snap, observed_text=["自动选车","开始"],
                layout_result=dict(layout="challenge", diagnostics=dict(
                    expanded_slot=4 if opened else 1, cells=[(1018,1132)]*5)))
        before = page(False)
        before.attack_snapshot["tracks"] = [None,None,"C","D","E"]
        before.layout_result["diagnostics"].update(expanded_slot=5,cells=[(60,173)]*5)
        after = page(True)
        after.layout_result["diagnostics"]["expanded_slot"] = 1
        io = Mock()
        io.read.return_value.words = []
        expand_unread_map(io, Mock(), before, Mock(side_effect=[before,after]))
        io.tap.assert_called_once_with((116,300),"map_expand_failed")
        before.attack_snapshot["tracks"] = ["A",None,"C","D",None]
        before.layout_result["diagnostics"].update(expanded_slot=1,cells=[(787,900)]*5)
        after.layout_result["diagnostics"]["expanded_slot"] = 2
        io = Mock()
        io.read.return_value.words = []
        expand_unread_map(io, Mock(), before, Mock(side_effect=[before,after]))
        io.tap.assert_called_once_with((844,300),"map_expand_failed")
        for changed in ("before", "after", "none"):
            io = Mock()
            io.read.return_value.words = []
            classify = Mock(side_effect=[page(False, 1 if changed=="before" else 2),
                                         page(True, 1 if changed=="after" else 2)])
            if changed=="after":
                with self.assertRaises(Halt):
                    expand_unread_map(io, Mock(), page(False), classify)
            else:
                expand_unread_map(io, Mock(), page(False), classify)
            self.assertEqual(io.tap.call_count, int(changed!="before"))

    def test_truncated_score_does_not_guess_thousands(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import DailyGuard
        frame = np.zeros((720,1280,3), dtype=np.uint8)
        rows = [dict(text="574",box=[774,450,80,27],confidence=.27),
                dict(text="S",box=[841,444,48,39],confidence=.93)]
        guard = Mock()
        def crop(value):
            return [dict(text=value,confidence=.96)]
        a, b, c = map(crop, ("4,574", "3,574", "4,579"))
        guard.ocr_fn.side_effect = [a, b, c, c, a, a]
        for _ in range(2):
            self.assertEqual(DailyGuard.profile_scores(guard,frame,rows), rows)
        self.assertEqual(DailyGuard.profile_scores(guard,frame,rows)[-1]["text"], "4574")

    def test_short_score_needs_matching_separate_digits_and_grade_at_both_scales(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import DailyGuard
        from ma9_agent.gauntlet_daily_fsm import card_profile
        frame = np.zeros((720,1280,3), dtype=np.uint8)
        rows = [dict(text="对手信息"), dict(text="用户ID")]
        rows += [dict(text=text, box=[101+219*i,444,112,39], confidence=.78)
                 for i,text in enumerate(("7210","889□","1,100D","4,007B","3,977A"))]
        def crop(scale, digits="721", grade="D", x=58):
            return [dict(text=s, box=[left*scale,2*scale,w*scale,27*scale], confidence=.95)
                    for s,left,w in ((grade,x,26),(digits,2,46))]
        guard = Mock()
        guard.ocr_fn.side_effect = [crop(n,d) for d in ("721","889") for n in (3,4)]
        read = DailyGuard.profile_scores(guard,frame,rows)
        self.assertEqual(card_profile(read).ranks,(721,889,1100,4007,3977))
        self.assertEqual(card_profile(read).grades,("D","D","D","B","A"))
        for glyph in "O口〇○":
            guard.ocr_fn.side_effect = [crop(3),crop(4)]
            other = rows[:2]+[dict(rows[2], text="721"+glyph)]
            self.assertEqual(DailyGuard.profile_scores(guard,frame,other)[2]["text"],"721D")
        for conflicting in (crop(4,"722"), crop(4,grade="C"), crop(4,x=8), crop(4)[:1], []):
            guard.ocr_fn.side_effect = [crop(3), conflicting]
            self.assertEqual(DailyGuard.profile_scores(guard,frame,rows[:3]), rows[:3])
        guard.ocr_fn.reset_mock()
        for unsafe in (rows[1:], rows + [dict(text="确认购买")]):
            self.assertEqual(DailyGuard.profile_scores(guard,frame,unsafe), unsafe)
        guard.ocr_fn.assert_not_called()

    def test_loss_summary_is_not_the_profile_button(self):
        from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen, GauntletScreenState
        for title in ("挑战失败", "挑战失利"):
            page = observe_gauntlet_screen([dict(text=t, confidence=.99) for t in (title, "对手信息", "继续")])
            self.assertIs(page.screen, GauntletScreenState.ATTACK_RESULT_SUMMARY)
            self.assertFalse(page.attack_summary_won)

    def test_ticket_requires_page_specific_counter_and_orange_icon(self):
        import numpy as np
        from ma9_agent.gauntlet_tickets import counter_point
        frame = np.zeros((720,1280,3), dtype=np.uint8)
        sample = SimpleNamespace(frame=frame, words=[dict(box=[498,138,72,24],
                                                         text="0/5",confidence=.97)])
        with self.assertRaises(Halt):
            counter_point(sample, "challenge_opponents", 0, 5)
        frame[141:161,463:481] = (0,135,236)
        self.assertEqual(counter_point(sample, "challenge_opponents", 0, 5), (534,150))
        for page, value in (("ranked_lobby",0), ("challenge_opponents",5)):
            with self.assertRaises(Halt):
                counter_point(sample, page, value, 5)

    def test_missing_map_needs_two_matching_crops(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import DailyGuard
        sample = SimpleNamespace(frame=np.zeros((720, 1280, 3), dtype=np.uint8))
        layout = dict(layout="challenge", diagnostics={"cells": [(1132,1246)]*5},
                      slots=[dict(reason="missing_map", opponent_time=36.183)])
        def read(name):
            return [dict(text=t, confidence=.95, box=[60,y,180,33])
                    for t,y in [("旷野飙车",18),(name,57)]]
        a, b = read("山野小路"), read("其他赛道")
        guard = Mock()
        guard.ocr_fn.side_effect = [a, b, a, a]
        self.assertFalse(DailyGuard.missing_map_rows(guard, sample, layout))
        self.assertEqual([r["text"] for r in DailyGuard.missing_map_rows(guard, sample, layout)],
                         ["旷野飙车", "山野小路"])
        layout["slots"][0]["observed"] = ["冲突"]
        self.assertFalse(DailyGuard.missing_map_rows(guard, sample, layout))

    def test_merged_map_caption_must_preserve_known_names_and_require_two_clear_reads(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import DailyGuard
        frame = np.zeros((720,1280,3),np.uint8)
        catalog = {("花都疾驰","铁塔飞跃"),("花都疾风","其他赛道")}
        def read(text, confidence=.78, height=34, second="铁塔飞跃", zoom_score=.98):
            source = dict(text=text,box=[1140,218,93,height],confidence=confidence)
            slot = dict(reason="missing_map",opponent_time=36.416,observed=[text],boxes=[source["box"]])
            layout = dict(layout="challenge",diagnostics={"cells":[(1132,1246)]*5},slots=[slot])
            def crop(k,small):
                return [dict(text=t,box=[10*k,y*k,82*k,13*k],confidence=zoom_score)
                        for t,y in [("花都疾驰",4),(small,22)]]
            io = Mock()
            io.ocr_fn.side_effect = [crop(3,"铁塔飞跃"),crop(4,second)]
            replaced = []
            sample = SimpleNamespace(frame=frame,words=[source])
            extra = DailyGuard.missing_map_rows(io,sample,layout,catalog=catalog,replaced=replaced)
            self.assertEqual(sample.words,[source])
            self.assertEqual(replaced, [source] if extra else [])
            return [r["text"] for r in extra]
        for name in ("花都疾驰","铁塔飞跃","花都疾跌","花疾驰"):
            self.assertEqual(read(name), ["花都疾驰","铁塔飞跃"])
        for name in ("花都疾风","其他赛道","错误地图","购买","花都疾驰1"):
            self.assertFalse(read(name))
        for kwargs in (dict(height=18),dict(confidence=.96),dict(second="其他赛道"),dict(zoom_score=.94)):
            self.assertFalse(read("花都疾跌",**kwargs))

    def test_collapsed_header_needs_two_matching_tight_reads_after_a_weak_full_width_line(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import DailyGuard
        source = dict(text="花都疾跌", box=[85,217,71,42], confidence=.76)
        slot = dict(reason="missing_map",opponent_time=66.241,observed=[source["text"]],boxes=[source["box"]])
        layout = dict(layout="challenge",diagnostics={"cells":[(58,171)]*5},slots=[slot])
        def pair(k, name="铁塔飞跃", confidence=.99):
            return [dict(text="花都疾驰",box=[11*k,5*k,57*k,12*k],confidence=.99),
                    dict(text=name,box=[11*k,21*k,57*k,12*k],confidence=confidence)]
        sample = SimpleNamespace(frame=np.zeros((720,1280,3),np.uint8),words=[source])
        for good,last in [(True,pair(3)),(False,pair(3,"其他赛道")),(False,pair(3,confidence=.94)),(False,[])]:
            io = Mock()
            io.ocr_fn.side_effect = [pair(3,confidence=.88),pair(4),pair(2),last]
            replaced = []
            extra = DailyGuard.missing_map_rows(io,sample,layout,catalog={("花都疾驰","铁塔飞跃")},replaced=replaced)
            self.assertEqual(bool(extra),good)
            self.assertEqual(replaced,[source] if good else [])
            self.assertEqual(sample.words,[source])
            io.tap.assert_not_called()

    def test_rolling_fragment_is_only_excluded_from_other_searches(self):
        from ma9_agent.duel_vehicle_runtime import _unrelated_fragment
        note = dict(reason="identity_declined", visible_name=[":TH0RE LC750","HTI","LOC"])
        cars = [dict(id="htt",title="HTT Locus Plethore LC750"),dict(id="v",title="Vanda Electrics Dendrobium")]
        self.assertTrue(_unrelated_fragment(note,cars,"v"))
        self.assertFalse(_unrelated_fragment(note,cars,"htt"))
        self.assertFalse(_unrelated_fragment(note,cars+[dict(id="edition",title="Plethore LC750 Edition")],"v"))

    def profile_panel(self):
        import numpy as np
        frame = np.zeros((720,1280,3),np.uint8)
        frame[540:575,780:850] = (240,120,10)
        rows = [dict(text="对手信息",box=[580,130,112,34],confidence=.98),
                dict(text="用户ID",confidence=.98)]
        rows.extend(dict(text="1,971D",box=[110+219*i,445,120,36],confidence=.95)
                    for i in range(5))
        return rows, frame

    def test_profile_without_club_invite_requires_close_and_gp(self):
        from ma9_agent.screen_risk import vehicle_art
        rows, frame = self.profile_panel()
        rows.append(dict(text="GP1,000",confidence=.9))
        self.assertFalse(vehicle_art(rows,frame))
        rows.append(dict(text="X",box=[1149,132,33,32],confidence=.99))
        self.assertTrue(vehicle_art(rows,frame))
        del rows[-2]
        self.assertFalse(vehicle_art(rows,frame))

    def test_profile_when_gp_badge_merges_with_club(self):
        from ma9_agent.screen_risk import vehicle_art
        rows, frame = self.profile_panel()
        rows.extend([dict(text="X",box=[1149,132,33,32],confidence=.99),
                     dict(text="用户ID",box=[450,182,86,33],confidence=.99),
                     dict(text="1234567",box=[453,218,136,32],confidence=.99)])
        self.assertTrue(vehicle_art(rows,frame))
        self.assertFalse(vehicle_art(rows+[dict(text="取消",confidence=.1)],frame))
        for value in ("abcdxyz", "ABCDEF1A", "abcdefa"):
            rows[-1]["text"] = value
            self.assertFalse(vehicle_art(rows,frame))
        rows[-1]["text"] = "a1b234c"
        self.assertTrue(vehicle_art(rows,frame))
        self.assertFalse(vehicle_art(rows+[dict(text="购买",confidence=.1)],frame))
        rows[-1]["box"][0] += 300
        self.assertFalse(vehicle_art(rows,frame))

    def test_blue_car_in_profile_requires_five_cards_and_no_purchase_signal(self):
        from ma9_agent.screen_risk import vehicle_art
        from ma9_agent.popup_recognition import PopupObservation
        rows, frame = self.profile_panel()
        rows.append(dict(text="邀请加入俱乐部",confidence=.9))
        self.assertTrue(vehicle_art(rows,frame))
        self.assertIsNone(PopupObservation(frame, rows).payment())
        for text in ("购买","￥30.00","取消","支付","蓝币"):
            self.assertFalse(vehicle_art(rows+[dict(text=text,confidence=.02)],frame))
        self.assertFalse(vehicle_art(rows[:2]+rows[3:],frame))
        frame[520:580,720:950] = (10,245,200)
        self.assertFalse(vehicle_art(rows,frame))

    def test_store_rail_and_split_price(self):
        from ma9_agent.screen_risk import store_grid, risk_words, price_near
        rows = [dict(text=t,box=[60,120+70*i,110,24],confidence=.9)
                for i,t in enumerate(("传奇商店","外观自定义","卡牌包"))]
        self.assertTrue(store_grid(rows))
        self.assertFalse(store_grid(rows[:1]))
        rows = [dict(text=t,box=[300+22*i,250,21,20]) for i,t in enumerate(("购","买"))]
        self.assertIn("购买",risk_words(rows))
        rows[0]["text"], rows[1]["text"] = "￥","12.00"
        self.assertTrue(price_near(rows,rows[0]))

    @patch("ma9_agent.gauntlet_budget.active", return_value=True)
    def test_pending_and_restart(self, _):
        sample = SimpleNamespace(blue=300, coins=500000)
        with tempfile.TemporaryDirectory() as root:
            for i in range(10):
                budget = Budget(root)
                self.assertEqual(budget.used("coin"), i)
                path = budget.reserve("coin", 200000, sample)
                with self.assertRaises(Halt):
                    Budget(root).reserve("coin", 1, sample)
                budget.verify(path, sample)
            with self.assertRaises(Halt):
                Budget(root).reserve("coin", 1, sample)
            path = Budget(root).reserve("ticket", 50, sample, 5)
            Budget(root).verify(path, sample)
            with self.assertRaises(Halt):
                Budget(root).reserve("ticket", 50, sample, 5)

    @patch("ma9_agent.gauntlet_controls.reject_risk")
    @patch("ma9_agent.popup_vision.mechanic_controls")
    def test_guide(self, controls, _):
        for checked in (False, True):
            io = Mock()
            sample = SimpleNamespace(frame=None, words=[{"text": "资格赛说明"}])
            io.read.return_value = sample
            before = ((100, 620), checked, (980, 630), "下一步")
            controls.side_effect = [before, before, (before[0], True, *before[2:])]
            handle_guide(io, sample)
            self.assertEqual(io.tap.call_count, 1 if checked else 2)
            sample.words.append({"text": "升级"})
            with self.assertRaises(Halt):
                handle_guide(io, sample)

    @patch("ma9_agent.gauntlet_controls.reject_risk")
    @patch("ma9_agent.popup_vision.mechanic_controls")
    def test_guide_late_checkmark_can_only_be_ticked_once(self, controls, _):
        before = ((100, 620), False, (980, 630), "下一步")
        after = (before[0], True, *before[2:])
        for reads, ok in (([before, before, after], True), ([before] * 3, False),
                          ([(before[0], False, (800, 640), before[3]), after], False),
                          ([None, after], False)):
            sample = SimpleNamespace(frame=None, words=[{"text": "资格赛说明"}])
            io = Mock()
            io.read.return_value = sample
            controls.side_effect = [before, before, *reads]
            if ok:
                handle_guide(io, sample)
            else:
                with self.assertRaises(Halt):
                    handle_guide(io, sample)
            self.assertEqual([c.args[0] for c in io.tap.call_args_list],
                             [before[0]] + ([before[2]] if ok else []))

    @patch("ma9_agent.gauntlet_controls.reject_risk")
    @patch("ma9_agent.popup_vision.mechanic_controls")
    def test_duel_guide_waits_out_small_movement_and_rejects_new_content(self, controls, _):
        before = ((100, 620), False, (980, 630), "下一步")
        shifted = ((101, 620), False, (982, 630), "下一步")
        checked = (shifted[0], True, *shifted[2:])
        sample = SimpleNamespace(frame=None, words=[{"text": "资格赛说明"}])
        for tail, ok in (([shifted, checked], True), ([before], False), ([checked], False),
                         ([(*shifted[:3], "确认")], False), ([None], False)):
            io = Mock()
            io.read.return_value = sample
            controls.side_effect = [before, shifted, *tail]
            if ok:
                handle_guide(io, sample)
            else:
                with self.assertRaises(Halt):
                    handle_guide(io, sample)
            self.assertEqual([c.args[0] for c in io.tap.call_args_list],
                             [shifted[0], shifted[2]] if ok else [])

    def test_duel_completed_reward_reminder_rechecks_heading_and_box_before_continue(self):
        import numpy as np
        from ma9_agent.common_popups import CommonPopupKind as Kind, is_checkbox_guide
        from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen
        from ma9_agent.gauntlet_guard import Sample

        def page(checked=False, heading="全部奖励已领取", button="继续", extra=""):
            frame = np.zeros((720,1280,3),np.uint8)
            frame[620:700,1060:1240] = (10,245,180)
            frame[638:682,148:192] = 170
            frame[640:680,150:190] = 0
            frame[650:670,205:300] = 255
            if checked:
                frame[655:665,163:177] = 255
            words = [dict(text=t,box=box,confidence=.98) for t,box in (
                (heading,[490,130,300,60]),("今日不再提醒",[200,640,160,40]),
                (button,[1100,640,100,40]),(extra,[430,347,160,40])) if t]
            return Sample(frame,words,None,None)

        for heading, kind in (
            ("全部奖励已领取",Kind.ALL_REWARDS_COMPLETED), ("全部奖励已完成",Kind.ALL_REWARDS_COMPLETED),
            ("ALL REWARDS CLAIMED",Kind.ALL_REWARDS_COMPLETED), ("欢迎来到擂台赛",Kind.GAUNTLET_WELCOME_GUIDE),
            ("欢迎加入俱乐部",Kind.WELCOME_CLUB), ("WELCOME TO THE CLUB",Kind.WELCOME_CLUB)
        ):
            before, after = page(heading=heading), page(True,heading)
            det = observe_gauntlet_screen(before.words,frame=before.frame).popup
            self.assertTrue(is_checkbox_guide(det))
            self.assertEqual(det.kind,kind)
            for initial, clicks in ((before,[(170,660),(1150,660)]),(after,[(1150,660)])):
                io = Mock()
                io.read.side_effect = [initial,after,after]
                handle_guide(io,initial,kind=det.kind)
                self.assertEqual([c.args[0] for c in io.tap.call_args_list],clicks)
        for bad in (page(True,"资格赛说明"),page(True,button="开始"),page(True,extra="领取"),
                    page(True,extra="购买"),page(True,extra="授权"),page(True,extra="账号登录")):
            io = Mock()
            io.read.side_effect = [page(),bad]
            with self.assertRaises(Halt):
                handle_guide(io,page(),kind=Kind.ALL_REWARDS_COMPLETED)
            self.assertEqual([c.args[0] for c in io.tap.call_args_list],[(170,660)])

    def test_duel_information_reminder_cannot_use_old_close_and_two_guides_get_one_click_each(self):
        import cv2
        import numpy as np
        from pathlib import Path
        from ma9_agent.gauntlet_guard import Sample
        from ma9_agent.gauntlet_controls import duel_welcome_close
        from ma9_agent.gauntlet_daily_fsm import run_gauntlet_daily_loop, GauntletDailyMode, GauntletDailyPolicy

        def page(checked=False, *, reminder=True, glyph=True, heading=None, extra=None):
            f = np.zeros((720,1280,3),np.uint8)
            if heading:
                parts = [(heading,[449,135,275,42]),("继续",[1100,640,100,40])]
                f[620:700,1060:1240] = (10,245,180)
            else:
                parts = [("信息",[596,108,77,45]),("欢迎来到对决模式",[448,191,373,45]),
                         ("未取得排名",[554,352,158,41])]
                tab = np.array([[1162,101],[1212,101],[1212,157],[1119,157],[1119,147]])
                cv2.fillConvexPoly(f,tab,(90,15,244))
                if glyph:
                    yy,xx = np.indices((25,26))
                    f[117:142,1169:1195][np.minimum(abs(xx-yy-.5),abs(xx+yy-24.5))<2] = 255
            if reminder:
                parts.append(("今日不再提示",[200,640,160,40]))
                f[638:682,148:192] = 170
                f[640:680,150:190] = 0
                f[650:670,205:300] = 255
                if checked:
                    f[655:665,163:177] = 255
            if extra:
                parts.append((extra,[570,450,99,36]))
            return Sample(f,[dict(text=t,confidence=.97,box=b)for t,b in parts],None,None)

        def run(samples, budget=None):
            with patch("ma9_agent.gauntlet_daily_fsm.DailyGuard") as guard:
                io = guard.return_value
                io.recheck_bo5.side_effect = lambda sample:sample
                io.read.side_effect = samples
                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
                policy = GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY,allow_start_race=True,
                                             max_steps=1 if budget else 2)
                summary = run_gauntlet_daily_loop(ctx,policy,evidence_dir=None,budget_root=budget)
                return summary,[c.args[0] for c in io.tap.call_args_list]

        guide,yes,plain = page(),page(True),page(reminder=False)
        self.assertIsNone(duel_welcome_close(guide))
        self.assertIsNotNone(duel_welcome_close(plain))
        club,chosen = page(heading="欢迎加入俱乐部"),page(True,heading="欢迎加入俱乐部")
        summary,clicks = run([guide,guide,yes,yes,club,club,chosen,plain])
        self.assertEqual([r["kind"] for r in summary.history],["gauntlet_welcome_guide","welcome_club"])
        self.assertEqual(clicks,[(170,660),(1182,129),(170,660),(1150,660)])
        summary,clicks = run([guide,guide,yes]+[yes]*4)
        self.assertEqual(summary.stop_reason,"guide_return_unverified")
        self.assertEqual(clicks,[(170,660),(1182,129)])
        summary,clicks = run([guide,guide,yes,plain])
        self.assertEqual(summary.stop_reason,"guide_return_unverified")
        self.assertEqual(clicks,[(170,660),(1182,129)])
        for bad in (page(glyph=False),page(extra="¥6"),page(extra="登录"),page(extra="确认购买"),
                    page(extra="取消"),page(extra="付款"),page(extra="蓝币")):
            summary,clicks = run([bad,bad])
            self.assertFalse(clicks,summary)
            self.assertNotEqual(summary.status,"stop_runtime_error")

        def words(*texts):
            return Sample(np.zeros_like(guide.frame),
                          [dict(text=t,box=[540,150,170,38],confidence=.99) for t in texts],None,None)
        first,lobby = words("每日挑战奖励","点击继续"),words("对决","挑战","防御")
        reward,checked = page(heading="全部奖励已领取"),page(True,heading="全部奖励已领取")
        with tempfile.TemporaryDirectory() as root:
            summary,clicks = run([first,reward,reward,checked,lobby],Path(root)/"config")
            self.assertEqual(summary.status,"max_steps")
            self.assertEqual(summary.history[0]["action"],"resume_daily_reward")
            self.assertEqual(clicks,[(170,660),(1150,660)])
            self.assertEqual(summary.claimed_chest_tiers,[])
            self.assertFalse(list(Path(root).rglob("*.done")))
            summary,clicks = run([first,guide],Path(root)/"config")
            self.assertEqual(summary.stop_reason,"unexpected_series_popup")
            self.assertFalse(clicks)

            from test_mp_entry import word
            title = [word("你的俱乐部达成了",638,93),word("该里程碑!",632,126)]
            flash = Sample(np.zeros_like(guide.frame),title,None,None)
            panel = flash.frame.copy()
            panel[556:644,293:614] = 250
            panel[556:644,668:988] = (76,245,197)
            modal = Sample(panel,[*title,word("稍后领取",452,598),word("前往领奖",826,598)],None,None)
            summary,clicks = run([first,flash,modal,modal,lobby],Path(root)/"config")
            self.assertEqual((summary.status,clicks),("max_steps",[(452,598)]))
            for rows in (modal.words[:-1],modal.words+[word("购买",789,411,.05)]):
                bad = Sample(panel,rows,None,None)
                summary,clicks = run([first,modal]+[bad]*8,Path(root)/"config")
                self.assertFalse(clicks)
                self.assertNotEqual(summary.status,"stop_runtime_error")

    def test_minor_grade_overlay_cannot_change_plaque(self):
        from ma9_agent.gauntlet_daily_fsm import card_profile
        words = [dict(text=str(n),box=[x-35,445,70,38],confidence=.94)
                 for n,x in zip((4521,4515,4259,4058,3897),(152,371,590,809,1028))]
        words.append(dict(text="3S",box=[842,447,46,32],confidence=.634))
        self.assertEqual(card_profile(words).ranks[3],4058)
        words[-1]["confidence"]=.94
        self.assertIsNone(card_profile(words))

    @patch("ma9_agent.gauntlet_budget.season_buffer",return_value=True)
    def test_season_blocks_ticket_even_with_balance(self, _):
        from ma9_agent.gauntlet_budget import game_day
        with tempfile.TemporaryDirectory() as root, self.assertRaises(Halt):
            Budget(root).daily_reserve(SimpleNamespace(blue=500,coins=2222),0,game_day())

    @patch("ma9_agent.gauntlet_budget.season_buffer",return_value=False)
    def test_daily_ticket_restart_and_quota(self, _):
        from ma9_agent.gauntlet_budget import game_day
        with tempfile.TemporaryDirectory() as root:
            for n in range(5):
                sample = SimpleNamespace(blue=500-40*n,coins=2222)
                b=Budget(root)
                self.assertEqual(b.daily_count(),n)
                with self.assertRaises(Halt):
                    b.daily_reserve(sample,n+1,game_day())
                p=b.daily_reserve(sample,0,game_day())
                with self.assertRaises(Halt):
                    Budget(root).daily_count()
                b.write(p.with_suffix(".verified"),dict(blue=sample.blue-40,coins=2222,tickets=1))
            self.assertEqual(Budget(root).daily_count(),5)
            with self.assertRaises(Halt):
                b.daily_reserve(sample,5,game_day())

    def test_ticket_quote_closed_vocabulary(self):
        from ma9_agent.gauntlet_tickets import ticket_quote
        import numpy as np
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[490:530, 810:990] = (10, 255, 190)
        frame[280:320, 490:530] = (255, 130, 0)
        def word(text, x, y):
            return dict(text=text, box=[x-32, y-12, 64, 24], confidence=.99)
        words = [word("购买擂台挑战票", 640, 150), word("数量5", 640, 220),
                 word("取消", 400, 510), word("确认购买", 900, 510), word("50蓝币", 600, 300)]
        sample = SimpleNamespace(words=words, frame=frame)
        self.assertEqual(ticket_quote(sample, 5), (50, (900, 510)))
        with self.assertRaises(Halt):
            ticket_quote(sample, 4)
        for extra in ("礼包", "充值", "￥6", "金币", "50蓝币", "确认购买"):
            with self.assertRaises(Halt):
                ticket_quote(SimpleNamespace(words=words+[word(extra, 440, 414)], frame=frame), 5)

    def test_countdown_does_not_grant_a_click(self):
        from ma9_agent.gauntlet_race_guard import RaceMonitor
        import numpy as np
        io = Mock()
        frame = np.zeros((720, 1280, 3), np.uint8)
        io.read.return_value = SimpleNamespace(words=[], frame=frame)
        from ma9_agent.gauntlet_guard import DailyGuard
        io.recheck_bo5.side_effect = lambda sample: DailyGuard.recheck_bo5(io, sample)
        with patch("ma9_agent.gauntlet_race_guard.require_clear") as clear:
            RaceMonitor(io, Mock()).inspect(frame, "race_hud_gap")
            clear.assert_called_once_with(io.read.return_value, allow_close_x=False)
        io.tap.assert_not_called()

    def test_challenge_emblem_is_not_a_price(self):
        from ma9_agent.gauntlet_guard import lineup_words
        layout = [dict(text=t) for t in ("挑战", "自动选车", "VS", "选择车辆")]
        badge = dict(text="￥", confidence=.20246, box=[137, 489, 41, 31])
        self.assertEqual(lineup_words(layout + [badge]), layout)
        for change in (dict(text="￥6"), dict(confidence=.8), dict(box=[830, 490, 40, 33])):
            rows = layout + [dict(badge, **change)]
            self.assertEqual(lineup_words(rows), rows)
        self.assertEqual(lineup_words([badge]), [badge])
        shifted = dict(badge, box=[477,489,41,31])
        self.assertEqual(lineup_words(layout + [shifted]), layout + [shifted])
        slot4 = layout + [dict(text="更换车辆", confidence=.99, box=[937,499,56,15])]
        self.assertEqual(lineup_words(slot4 + [shifted]), slot4)
        team = layout + [dict(text="车手", confidence=.98, box=[184,480,40,25])]
        tiny = dict(text="£",confidence=.1,box=[189,505,19,20])
        self.assertEqual(lineup_words(team+[tiny]),team)
        self.assertEqual(lineup_words(team+[dict(tiny,text="￥")]),team)
        priced = team+[dict(tiny,text="￥30")]
        self.assertEqual(lineup_words(priced),priced)
        for change in (dict(text="£3"),dict(confidence=.8),dict(box=[700,505,19,20])):
            rows = team+[dict(tiny,**change)]
            self.assertEqual(lineup_words(rows),rows)

    def test_low_class_plaques_count_grade_not_score(self):
        from ma9_agent.gauntlet_daily_fsm import card_profile
        rows = [dict(text=t, box=[110+219*i,451,84,26], confidence=.97)
                for i,t in enumerate(("899D","3,202C","2900C","4900S","4600S"))]
        self.assertTrue(card_profile(rows).confirmed_sandbagger)
        rows[0]["text"]="899"
        self.assertIsNone(card_profile(rows))
        rows[0]["text"]="1300B"
        self.assertFalse(card_profile(rows).confirmed_sandbagger)

    def test_opponent_score_plaques(self):
        from ma9_agent.gauntlet_daily_fsm import card_profile
        rows = [dict(text=t, box=[110 + 219*i, 451, 84, 26], confidence=.91)
                for i, t in enumerate(("4,604S", "4515A", "4.089S", "3957S", "3936S"))]
        rows.append(dict(text="1234", box=[110, 190, 62, 25], confidence=.95))
        self.assertEqual(card_profile(rows).total_rank, 21101)
        self.assertIsNone(card_profile(rows[1:]))

    def test_staggered_section_reads_require_adjacent_frames(self):
        from ma9_agent.duel_vehicle_runtime import _identity_gate
        state = {}
        def car(x):
            return dict(vehicle=dict(id=str(x)), card=[x,168,420,212], target=[x+185,273],
                        section_identity=dict(value="S", marker_box=[343,362,50,51]),
                        **{"class":"S"})
        for i, (positions, pending) in enumerate((((428,),1), ((428,866),1),
                                                ((428,866),0), ((428,),0), ((428,866),1))):
            _identity_gate([car(x) for x in positions], state, i)
            self.assertEqual(len(state["identity_pending"]), pending)

    def test_search_skips_only_unrelated_known_prefixes(self):
        from ma9_agent.duel_vehicle_runtime import GuardedDuelScan, _CardReadings, _search_cards
        ctx = GuardedDuelScan(None, None, None)
        car = dict(vehicle=dict(id="short"), card=[89,168,420,212])
        note = dict(reason="shared_title_prefix", candidate_ids=["short","long"], card=car["card"])
        cards = _CardReadings([car], [note])
        self.assertEqual(_search_cards(ctx, cards, "other"), [])
        for target in ("short", "long", None):
            self.assertIs(_search_cards(ctx, cards, target), cards)
        self.assertIs(_search_cards(None, cards, "other"), cards)
        note["candidate_ids"] = []
        self.assertIs(_search_cards(ctx, cards, "other"), cards)


    def test_gold_stars_require_repeated_shapes(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import garage_edge_words
        frame = np.zeros((720,1280,3),np.uint8)
        labels = [dict(text=t) for t in ("车辆选择","为赛道选择车辆","自动选择")]
        glyph = dict(text="$",confidence=.098,box=[229,405,19,11])
        for x in range(180,271,18):
            frame[406:417,x+2:x+9] = [30,220,250]
            frame[411,x:x+11] = [30,220,250]
        self.assertEqual(garage_edge_words(frame,labels+[glyph]),labels)
        for changes in (dict(confidence=.3),dict(text="$6"),dict(box=[230,430,19,11])):
            rows = labels+[dict(glyph,**changes)]
            self.assertEqual(garage_edge_words(frame,rows),rows)

    def test_clipped_garage_brand(self):
        import numpy as np
        from ma9_agent.gauntlet_guard import garage_edge_words
        frame = np.zeros((720,1280,3), np.uint8)
        labels = [dict(text=t) for t in ("车辆选择", "为赛道选择车辆", "自动选择")]
        glyph = dict(text="$", confidence=.657878, box=[1245,328,34,49])
        self.assertEqual(garage_edge_words(frame, labels+[glyph]), labels+[glyph])
        frame[335:349,1254:] = 175
        frame[370:378,1254:] = (146,85,0)
        self.assertEqual(garage_edge_words(frame, labels+[glyph]), labels)
        for change in (dict(text="$5"), dict(confidence=.98), dict(box=[820,328,34,49])):
            rows = labels+[dict(glyph, **change)]
            self.assertEqual(garage_edge_words(frame, rows), rows)

    def test_attack_receipt_keeps_player_on_right(self):
        from ma9_agent.gauntlet_bo5 import attack_receipt
        rows = [dict(text=t, box=b, confidence=.99) for t,b in (
            ("00:28.902",[737,213,172,35]), ("00:30.666",[366,213,175,35]),
            ("旷野飙车",[68,105,86,24]), ("河岸狂飙",[248,101,90,31]),
            ("SSC",[153,149,57,25]), ("SOLUS GT",[992,174,136,32]),
            ("MCLAREN",[1020,150,106,23]))]
        receipt = attack_receipt(rows)
        self.assertEqual(receipt["race_time"], "00:28.902")
        self.assertEqual(receipt["opponent_time"], "00:30.666")
        self.assertEqual(receipt["track"], "河岸狂飙")
        self.assertEqual(receipt["car_words"], rows[-2:])
        self.assertIsNone(attack_receipt(rows+[rows[0]])["race_time"])

    def test_known_rewards_and_single_ticket_cost(self):
        import numpy as np
        from ma9_agent.gauntlet_controls import challenge_ticket_target, reward_continue
        frame = np.zeros((720,1280,3), np.uint8)
        def row(t,x,y):
            return dict(text=t, confidence=.99, box=[x-25,y-12,50,24])
        words = [row("你获得了这些奖励",640,90),row("金币",241,230),
                 row("125,000",250,458),row("继续",1150,659)]
        sample = SimpleNamespace(frame=frame,words=words)
        self.assertEqual(reward_continue(sample),("继续",(1150,659)))
        words.append(row("购买",820,370))
        self.assertIsNone(reward_continue(sample))
        words[:] = [row("你获得了这些奖励",640,90),row("播台币",712,242),
                    row("600",640,475),row("继续",1150,659)]
        self.assertEqual(reward_continue(sample),("继续",(1150,659)))
        words.append(row("购买",820,370))
        self.assertIsNone(reward_continue(sample))
        words[:] = [row("你获得了这些奖励",640,90), row("进阶",320,355),
                    row("图纸",690,216), row("图纸",960,220), row("继续",1150,659)]
        self.assertEqual(reward_continue(sample),("继续",(1150,659)))
        words.append(row("购买",820,590))
        self.assertIsNone(reward_continue(sample))
        words[:] = [row("4/5",520,150)]
        for x in (252,655,1058):
            frame[507:563,x-147:x+147] = (0,135,245)
            words.append(row("挑战1",x,536))
        obs = SimpleNamespace(tickets_cur=4,tickets_max=5)
        self.assertEqual(challenge_ticket_target(sample,obs,(655,536)),(655,536))
        words[-1]["text"]="挑战2"
        with self.assertRaises(Halt):
            challenge_ticket_target(sample,obs,(655,536))
