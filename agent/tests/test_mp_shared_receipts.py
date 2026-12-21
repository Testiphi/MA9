"""Shared desktop / Android regressions for the upper series."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
import numpy as np

from ma9_agent import mp_event_rewards as rewards
from ma9_agent.mp_classic_screen import _disputed_milestone, _parse_comma_int
from ma9_agent.popup_model import CommonPopupKind, PopupActionKind
from ma9_agent.mp_card_screen import MPCardVisual, recheck_gold_card_rating
from ma9_agent.vehicle_screen import card_roi


def word(text, x, y, confidence=.99):
    return dict(text=text, confidence=confidence, box=[x-22, y-10, 44, 20])


def line(text, confidence=.99):
    return [dict(text=text, confidence=confidence)]


class ScoreTests(TestCase):
    def test_shield_direct_line_only_confirms_the_same_local_tier(self):
        from ma9_agent.mp_event_selection import _column_tier
        from ma9_agent.screen_evidence import Evidence
        from ma9_agent.gauntlet_guard import Halt
        for height in (720, 802):
            dy = (height-720)//2
            frame = np.zeros((height,1280,3), np.uint8)
            for col in (125, 134, 146, 155):
                frame[399+dy:416+dy, col:col+3] = 190
            rows = Evidence.for_frame([], frame)
            def proof(text, score=.99, evidence=rows):
                return _column_tier(evidence, 211, lambda rect: [word("小白",141,407+dy,.78)],
                                    frame=frame, read_line=lambda rect: line(text,score))
            self.assertEqual(proof("小白"), "小白")
            bad_detector = lambda rect: [word("小柏白",141,407+dy,.55)]
            for a,b,result in (("小白","小白","小白"), ("小白","菜鸟",None), ("小柏白","小白",None)):
                read = Mock(side_effect=[line(a),line(b)])
                trace = {}
                self.assertEqual(_column_tier(rows,211,bad_detector,frame=frame,
                                              read_line=read, proof=trace),result)
                if result:
                    self.assertEqual(trace["ink"], [["小白", .99], ["小白", .99]])
                    self.assertNotEqual(read.call_args_list[0].args,read.call_args_list[1].args)
            self.assertIsNone(proof("职业"))
            self.assertIsNone(proof("小白", .92))
            conflict = Evidence.for_frame([word("职业",141,407+dy,.1)],frame)
            self.assertIsNone(proof("小白",evidence=conflict))
            with self.assertRaises(Halt):
                proof("购买")
            frame[:] = 0
            self.assertIsNone(proof("小白"))

    def test_displaced_name_strips_only_reject_even_a_matching_ocr(self):
        from ma9_agent.mp_detail_match import event_title_proof, moving_nameplate
        for h in (720, 802):
            f = np.zeros((h,1280,3),np.uint8)
            brand, model = word("NISSAN",216,126), word("SKYLINE GT-R R34",288,151)
            rows = [brand,model]
            listing = SimpleNamespace(title="Nissan Skyline GT-R R34")
            def draw(x,y,width):
                f[y:y+21,x:x+width] = 255
                f[y+3:y+18,x+3:x+width-3:2] = 0
            draw(173,116,88)
            draw(173,141,228)
            self.assertFalse(moving_nameplate(f))
            self.assertEqual(event_title_proof(rows,listing,{},None,frame=f),"title")
            for patterns in ([(184,217)],[(173,94),(312,77)]):
                f[140:] = 0
                for left,width in patterns:
                    draw(left,141,width)
                self.assertTrue(moving_nameplate(f))
                self.assertIsNone(event_title_proof(rows,listing,{},None,frame=f))

    def test_exact_title_tall_recheck_requires_complete_ink_and_two_exact_rows(self):
        from ma9_agent.mp_detail_match import event_title_proof
        f = np.zeros((802,1280,3),np.uint8)
        a = word("NISSAN",214,131)
        b = word("SKYLINE GT-R R34",297,157)
        a["box"] = [174,120,80,22]
        b["box"] = [174,144,246,26]
        f[120:141,174:254:2] = 255
        f[144:170,174:420:2] = 255
        rows = [a, b, word("日",454,108,.05)]
        listing = SimpleNamespace(title="Nissan Skyline GT-R R34")
        def proof(local):
            return event_title_proof(rows,listing,{},lambda roi:local,frame=f)
        self.assertEqual(proof([a,b]), "title_rechecked")
        for bad in ([a], [a,b,word("SE",431,158)], [a,b,word("购买",640,455,.03)],
                    [a,dict(b, text="SKYLINE GT-R R32")]):
            self.assertIsNone(proof(bad))
        rows[-1] = word("SE",437,155,.05)
        self.assertIsNone(proof([a,b]))
        rows[-1] = word("购买",434,111,.01)
        self.assertIsNone(proof([a,b]))

    def test_mixed_or_broken_numbers_are_never_substrings(self):
        for bad in ("B43", "1,3O2", "1我的排名", "5OOO", "2,2", "3,000/4,000", "23."):
            self.assertIsNone(_parse_comma_int(bad, lo=0, hi=34000))
        self.assertEqual(_parse_comma_int("３４，０００", lo=0, hi=34000), 34000)

    def test_two_direct_reads_preserve_every_known_digit(self):
        for height in (720, 802):
            f = np.zeros((height, 1280, 3), np.uint8)
            row = dict(text="B43", box=[309, height-167, 76, 39])
            reader = Mock(side_effect=[line("843"), line("843")])
            self.assertEqual(_disputed_milestone(f, row, reader), 843)
            self.assertEqual([c.args[2] for c in reader.call_args_list], ["", "english_v4"])
            for a, b in (("843", "343"), ("343", "843"), ("844", "844"), ("43", "43")):
                self.assertIsNone(_disputed_milestone(f, row, Mock(side_effect=[line(a), line(b)])))
            self.assertIsNone(_disputed_milestone(f, row, Mock(return_value=line("843", .94))))

    def test_models_confirm_suffix_even_if_the_name_also_needs_a_reread(self):
        f = np.full((802, 1280, 3), 255, np.uint8)
        box = (65, 226, 471, 236)
        x,y,w,h = card_roi(box, 315, 149, 110, 14)
        f[y:y+h,x+5:x+w-5] = 0
        card = MPCardVisual(0, box, True, "HAS_OIL", 500, True, False, 5, 5, 922,
                            (155, 380), vehicle_title="ASTON MARTIN DBS 770 UItimate")
        source = [("ASTON MARTIN DBS 770 ULTIMATE", 3922, 5)]

        def check(title, catalog=source):
            reader = Mock(side_effect=[line("3,922"), line("3922"), line(title)])
            return recheck_gold_card_rating(f, card, catalog, reader)

        new = check("DBS 770 Ultimate")
        self.assertEqual(new.rating, 3922)
        self.assertEqual(new.vehicle_title, card.vehicle_title)
        self.assertIs(check("DBS 770 UItimate"), card)
        self.assertIs(check("DBS 770 Ultimate", source+[("DBS 770 ULTIMATE SE", 3922, 5)]), card)


class DynamicChoiceTests(TestCase):
    def test_tick_and_lit_control_must_be_for_the_same_car(self):
        from ma9_agent.mp_dynamic_reward import _selected
        f = np.zeros((720,1280,3),np.uint8)
        self.assertFalse(_selected(f,(590,410),(640,604),1))
        lime = (0,240,190)
        f[570:635,490:790] = lime
        self.assertIsNone(_selected(f,(590,410),(640,604),1))
        import cv2
        cv2.rectangle(f,(493,275),(690,527),lime,2)
        f[501:527,657:691] = lime
        self.assertIs(_selected(f,(590,410),(640,604),1),True)
        self.assertIsNone(_selected(f,(360,410),(640,604),1))

    def test_price_or_change_never_confirms_the_card(self):
        from ma9_agent import mp_dynamic_reward as dyn
        from ma9_agent.common_popups import classify_common_popup
        f = np.zeros((720,1280,3),np.uint8)
        rows = [word("动态奖励",120,111), word("从这组奖励中选一个",638,230), word("确认",640,604),
                word("PORSCHE",115,462), word("911CARRERA",130,485), word("X2",179,333)]
        det = classify_common_popup(rows,frame=f,allow_settlement=True)
        self.assertEqual(dyn._choice(f,rows,det,None).label,"911CARRERA")
        for text in ("£40","10元","价格","确认","交易价格:","刷新","领取","购买","蓝币"):
            bad = rows+[word(text,362,513,.07)]
            self.assertIsNone(dyn._choice(f,bad,det,None))
        with patch.object(dyn,"click",return_value=True) as click:
            def run(sequence):
                return dyn.confirm_dynamic(SimpleNamespace(),det,capture_fn=lambda ctx:f,
                                           ocr_fn=Mock(side_effect=sequence),sleep=lambda _:None)
            self.assertIsNotNone(run([rows, rows+[word("¥40",360,513)]]))
            click.assert_not_called()
            self.assertIsNotNone(run([rows,rows,rows+[word("购买",400,515)]]))
            self.assertEqual(click.call_count,1)
            self.assertEqual(click.call_args.args[1:],(130,410))


class PromotionTests(TestCase):
    def proof(self):
        return dict(result_confirmed=True, race_finished=True, entered=True, start_sent=True,
                    result_evidence=["result_screen", "settlement_ocr"], lobby=dict(league="黄金"),
                    player_league="黄金")

    def test_placement_preview_never_authorizes_its_fading_button(self):
        f = np.full((720, 1280, 3), 150, np.uint8)
        rows = [word("小白联赛", 327,68), word("赛季完",310,125), word("参与更多赛事竞技", 250,695),
                word("继续",1132,694)]
        popup = SimpleNamespace(kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                                reason="bottom_right_settlement_continue", target=(1132,694))
        lobby = dict(title="试驾挑战", unranked=True, rating=None, league="小白", milestone_score=0)
        row = dict(self.proof(), lobby=lobby, event_last_continue="showcase",
                   event_last_layout=[(27,"金币","38,888"),(37,"金币","288,888")])
        self.assertTrue(rewards.trial_placement_window(row))
        self.assertIs(rewards.trial_preview_wait(f, rows, popup), True)
        for extra in ("购买", "￥", "确定", "确认", "支付"):
            self.assertFalse(rewards.trial_preview_wait(f, rows+[word(extra, 510,550,.05)], popup))
        for change in (dict(unranked=False), dict(rating=1011), dict(title="无敌滑流"), dict(milestone_score=10)):
            self.assertFalse(rewards.trial_placement_window(dict(row, lobby=dict(lobby, **change))))
        for change in (dict(start_sent=False), dict(result_evidence=["settlement_ocr"]),
                       dict(purchase_guard=True), dict(event_last_layout=[])):
            self.assertFalse(rewards.trial_placement_window(dict(row, **change)))
        f[655:718,1023:] = 255
        self.assertFalse(rewards.trial_preview_wait(f, rows, popup))

    def test_one_token_then_one_distinct_coin_card_only(self):
        from ma9_agent.common_popups import classify_common_popup
        for height in (720, 802):
            dy = (height-720)//2
            f = np.full((height,1280,3),31,np.uint8)
            f[height-101:height-27,1040:1250] = 255
            rows = [word("恭喜!",627,48), word("你获得了这些奖励",639,90),
                    word("金币",715,241+dy), word("18,888",640,476+dy), word("继续",1153,height-62)]
            popup = classify_common_popup(rows,frame=f,allow_settlement=True)
            proof = dict(self.proof(), event_last_layout=((32,"蓝币","15"),), trial_token_closed=True,
                         event_last_continue="showcase", event_promotion=dict(league="小白",blue_tokens=15))
            with patch.object(rewards, "_receipt_marks", return_value=True):
                def target(labels=rows, **kw):
                    return rewards.trial_coin_target(
                        SimpleNamespace(), dict(proof, **kw), f, rows, popup,
                        capture_fn=lambda _:f.copy(), ocr_fn=lambda *_:labels, sleep=lambda _:None)
                self.assertEqual(target(), (popup.target, 18888))
                for key in ("trial_token_closed","result_confirmed","race_finished","entered","start_sent"):
                    self.assertIsNone(target(**{key:False}))
                self.assertIsNone(target(trial_coins=18888))
                self.assertIsNone(target(event_last_layout=[(32,"蓝币","16")]))
                self.assertIsNone(target(event_last_layout=[(32,"金币","15")]))
                self.assertIsNone(target([dict(w,text="8,888") if w["text"]=="18,888" else w for w in rows]))
                for extra in ("蓝币", "取消", "购买", "领取", "解锁", "价格", "￥30"):
                    self.assertIsNone(target(rows+[word(extra,700,590+dy,.03)]))

    def test_small_print_needs_an_exact_catalog_entry_and_each_card_mark(self):
        from pathlib import Path
        from ma9_agent.device_port import StoragePaths
        from ma9_agent.common_popups import classify_common_popup
        storage = StoragePaths.desktop(Path(__file__).resolve().parents[2])
        for height in (720, 802):
            dy = (height-720)//2
            f = np.full((height, 1280, 3), 30, np.uint8)
            f[height-101:height-27, 1040:1250] = 255
            rows = [word("恭喜!", 628,48), word("你获得了这些奖励",639,90), word("继续",1152,height-64),
                    word("3 ROADSTER",74,468+dy)]
            for x in (74,357,640):
                rows.extend([word("交易价格：",x,504+dy), word("20",x,528+dy)])
            for x in (357,640):
                rows.extend([word("稀有卡牌",x,192+dy), word("图纸",x+86,223+dy),
                             word("D",x-79,398+dy), word("x1",x+74,250+dy)])
            rows.extend([word("LAMBORGHINI",320,439+dy), word("COUNTACH 25TH ANNIVERSARY",357,477+dy),
                         word("Prago",569,440+dy,.85), word("R1",564,466+dy)])
            with patch.object(rewards, "_receipt_marks", return_value=True), patch(
                    "ma9_agent.currency_guard.red_trade_icon", return_value=62):
                def page(labels, maker="Praga", conf=.99):
                    popup = classify_common_popup(labels, frame=f, allow_settlement=True)
                    return rewards._classic_receipt_page(f, labels, popup, carousel=True, storage=storage,
                                                        read_brand=lambda *_: line(maker, conf))
                self.assertEqual([t[2] for t in page(rows)[1]],
                    ["3ROADSTER:20", "LAMBORGHINICOUNTACH25THANNIVERSARY:20", "PRAGAR1:20"])
                for i in range(9, len(rows)):
                    self.assertIsNone(page(rows[:i]+rows[i+1:]), i)
                self.assertIsNone(page(rows, "Other"))
                self.assertIsNone(page(rows, "Praga", .5))
                self.assertIsNone(page(rows, "购买"))
                self.assertIsNone(page(rows+[word("确认购买",799,412+dy,.02)]))
                self.assertIsNone(page(rows+[word("R2",563,466+dy)]))
                self.assertIsNone(page(rows[:-1]+[word("R2",564,466+dy)]))
                self.assertIsNone(page(rows[:-1]+[word("30",564,466+dy)]))

    def test_late_carousel_requires_earned_cards_and_three_stable_observations(self):
        for height in (720, 802):
            dy = (height - 720) // 2
            f = np.full((height, 1280, 3), 30, np.uint8)
            f[height-101:height-27,1040:1250] = 255
            rows = [word("恭喜!", 628,48), word("你获得了这些奖励",639,90), word("继续",1152,height-64)]
            for i in range(3):
                x = 74 + 283*i
                rows.extend([word("MODEL" + str(i),x,468+dy),
                             word("交易价格：",x,504+dy), word("50",x,528+dy)])
            from ma9_agent.common_popups import classify_common_popup
            popup = classify_common_popup(rows, frame=f, allow_settlement=True)
            proof = dict(self.proof(), multiplier_declined=True)
            with patch.object(rewards, "_receipt_marks", return_value=True), patch(
                    "ma9_agent.currency_guard.red_trade_icon", return_value=62) as icon:
                self.assertIsNone(rewards._classic_receipt_page(f, rows, popup))
                def target(labels=rows, last=f, **updates):
                    images = iter((f, last))
                    return rewards.classic_pack_target(
                        SimpleNamespace(), dict(proof, **updates), f, rows, popup,
                        capture_fn=lambda _:next(images), ocr_fn=lambda *_:labels, sleep=lambda _:None)
                self.assertEqual(target(), popup.target)
                self.assertIsNone(target(rows[:-1]))
                self.assertIsNone(target(rows[:-1]+[word("200",640,528+dy)]))
                for key in ("start_sent","entered","result_confirmed","race_finished","multiplier_declined"):
                    self.assertIsNone(target(**{key:False}))
                for key in ("milestone_pack_closed","promotion_observed","purchase_guard"):
                    self.assertIsNone(target(**{key:True}))
                for risk in ("升级", "领取", "商店", "确认", "抽取", "蓝币", "价格", "购买", "99元"):
                    self.assertIsNone(target(rows+[word(risk, 727, 540+dy, .05)]))
                self.assertIsNone(target(last=np.zeros_like(f)))
                icon.return_value = None
                self.assertIsNone(target())

    def test_dimmed_preview_is_bounded_and_cannot_supply_a_target(self):
        popup = SimpleNamespace(kind=CommonPopupKind.FORBIDDEN_PURCHASE, reason="unverified_spend")
        for height in (720, 802):
            f = np.full((height, 1280, 3), 40, np.uint8)
            y = 474+(height-720)//2
            rows = [word("白金联赛",328,68), word("白金包",423,y), word("黄金包",640,y),
                    word("奖励通行证箱",856,y), word("保持该联赛级别以在赛季结束时",202,height-25),
                    word("继续",1132,height-25)]

            def check(labels, **kw):
                return rewards.classic_promotion_transition(f, labels, popup, dict(self.proof(), **kw))

            self.assertIs(check(rows), True)
            self.assertFalse(check(rows, result_confirmed=False))
            self.assertFalse(check(rows, promotion_preview_reads=5))
            self.assertFalse(check(rows[:-1]))
            for danger in ("¥究", "99元", "购买", "是否", "蓝币", "领取", "充值"):
                self.assertFalse(check(rows+[word(danger,680,376,.05)]))
            f[:] = 190
            self.assertFalse(check(rows))

    def test_only_verified_cyan_part_cards_may_describe_upgrades(self):
        for height in (720, 802):
            f = np.zeros((height,1280,3), np.uint8)
            dy = (height-720)//2
            rows = [word("恭喜!",628,50), word("你获得了这些奖励",639,90), word("继续",1152,height-64)]
            popup = SimpleNamespace(kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                                    reason="settlement_congrats_free_rewards",
                                    action=PopupActionKind.CLICK_TARGET, target=(1152,height-64))
            for i, name in enumerate(("气推进", "操控性", "氮气推进")):
                x = 76+282*i
                rows.extend([word("特殊卡牌",x,192+dy),word("进口零件",x+65,226+dy),
                             word("x1",x+75,253+dy),word(name,x-(53 if i else 30),464+dy)])
                if i:
                    rows.append(word("升级",x-86,439+dy))
                f[390+dy:419+dy,x-20:x+20] = (210,125,3)
            f[height-101:height-27,1040:1250] = 255
            with patch.object(rewards, "_receipt_marks", return_value=True):
                def read(labels):
                    return rewards._classic_receipt_page(f, labels, popup)
                self.assertEqual(read(rows), (popup.target, "parts:气推进x1,操控性x1,氮气推进x1"))
                for risk in ("升级", "领取", "商店", "确认", "抽取", "蓝币", "价格", "购买", "99元"):
                    self.assertIsNone(read(rows+[word(risk, 727, 533, .05)]))
                self.assertIsNone(read(rows[:-1]+[word("升级", 850, 660)]))
                self.assertIsNone(read(rows[:5]+rows[6:]))
                f[390+dy:419+dy] = 0
                self.assertIsNone(read(rows))
