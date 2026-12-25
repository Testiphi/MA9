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
    def test_small_trade_values_need_original_ink_and_an_independent_amount(self):
        import cv2
        from pathlib import Path
        from ma9_agent import mp_dynamic_reward as dyn
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.device_port import StoragePaths

        storage = StoragePaths.desktop(Path(__file__).resolve().parents[2])
        f = np.zeros((720,1280,3),np.uint8)
        for x in range(130,1051,230):
            f[310:488,x-75:x+80]=(190,153,174)
            f[352:428,x-30:x+25]=(175,109,85)
        f[495:507,108:153] = (82,0,255)
        f[495:506,109:151]=cv2.imread(str(storage.image_root / "navigation/loop/dynamic_trade.png"))
        f[509:518,119:128] = (82,0,255)
        f[511:513,120:127] = 0
        f[513:516,122:125] = 0
        f[510:518,130:144]=249
        rows = [word("动态奖励",120,111),word("从这组奖励中选一个",638,230),word("确认",640,604),
                word("ARASH",334,462),word("AF10",322,484),word("X2",409,333),
                *[word("图纸",x+58,317) for x in range(130,1051,230)],
                word("交易价格：",130,501,.89),word("T40",131,514,.94)]
        def page(words=rows,image=f):
            pop=classify_common_popup(words,frame=image,allow_settlement=True)
            return dyn.read_panel(image,words,pop,storage)

        original = f.copy()
        result = page()
        self.assertEqual(result.cards[1].model, "AF10")
        self.assertEqual(result.cards[0].amount, 40)
        self.assertTrue(np.array_equal(f, original))
        for text in ("£40","¥40","40元","价格","确认","购买","兑换","重连","领取","蓝币"):
            self.assertIsNone(page(rows+[word(text,338,586,.05)]), text)
        # The amount comes from the whole page and its measured digit ink.
        # Never take the value from a second, independently cropped OCR box.
        for amount in ("4", "040", "T040", "F40", "T140", "140"):
            other = page(rows[:-1]+[word(amount, 131, 514)])
            self.assertTrue(other is None or other.cards[0].amount is None, amount)
        self.assertFalse(dyn._same_panel(result, page(rows[:-1]+[word("T41",131,514)])))
        self.assertIsNone(page(rows[:-1]+[word("£40",131,514,.5)]))
        self.assertIsNone(page(rows[:-1]+[word("T40",131,514,.84)]).cards[0].amount)
        glint = rows[:-1]+[word("£40",131,514,.73)]
        det = SimpleNamespace(reason="reward_spend_overlay")
        self.assertTrue(dyn.wait_panel_glint(f, glint, det, storage))
        self.assertFalse(dyn.wait_panel_glint(f, glint[:-1]+[word("£40",131,514,.85)], det, storage))
        for text in ("确认","价格","£40","¥10","购买","取消","是否","兑换","交易价格："):
            self.assertFalse(dyn.wait_panel_glint(f, glint+[word(text,635,474,.1)], det, storage), text)
        with patch.object(dyn, "click") as tap:
            failure = dyn.confirm_dynamic(SimpleNamespace(), SimpleNamespace(reason=dyn.CHOICE),
                                          capture_fn=lambda _: f, ocr_fn=lambda *_: glint,
                                          storage=storage, sleep=lambda _: None)
            self.assertEqual(failure, "reward_choice_unverified")
            tap.assert_not_called()
        missing = original.copy()
        missing[509:518,119:128] = 0
        self.assertIsNone(page(image=missing))
        self.assertFalse(dyn._steady_panel([f,f,missing], result))
        with patch.object(dyn,"is_forbidden_purchase_visual",return_value=True):
            self.assertIsNone(page())
            self.assertFalse(dyn._steady_panel([f,f,f], result))

    def test_single_blueprint_receipt_must_match_the_actual_confirmed_selection(self):
        from ma9_agent.screen_evidence import Evidence
        for h in (720,802):
            dy = (h-720)//2
            f = np.zeros((h,1280,3),np.uint8)
            words = [word("稀有卡牌",640,187+dy),word("图纸",722,242+dy),word("x2",711,268+dy,.88),
                     word("ARASH",573,457+dy),word("AF10",580,487+dy),word("4/48",655,563+dy)]
            def proof(labels=words,model="AF10",quantity=2):
                return rewards._dynamic_receipt(f,Evidence.for_frame(labels,f),dict(model=model,quantity=quantity))
            self.assertIsNone(proof())
            for color in ((14,210,133),(18,250,193)):
                f[553+dy:574+dy,570:744] = color
                self.assertTrue(proof().endswith("/ARASH/AF10/x2/4/48"))
                for mark in ("X", "×"):
                    self.assertEqual(proof(words[:2]+[dict(words[2],text=mark+"2")]+words[3:]),proof())
                self.assertIsNone(proof(words[:2]+[dict(words[2],confidence=.75)]+words[3:]))
                self.assertIsNone(proof(words+[word("x3",710,269+dy,.05)]))
                grouped = words[:-1]+[dict(words[-1],box=[529,546+dy,159,33])]
                self.assertEqual(proof(grouped),proof())
                for box in ([616,551+dy,89,24], [615,551+dy,93,27], [529,546+dy,211,33]):
                    aligned = words[:-1]+[dict(words[-1],text="40/52",box=box)]
                    self.assertTrue(proof(aligned).endswith("/40/52"))
                for box in ([627,505+dy,84,28], [533,546+dy,256,33], [702,551+dy,85,24]):
                    self.assertIsNone(proof(words[:-1]+[dict(words[-1],text="40/52",box=box)]))
            self.assertIsNone(proof(model="SAGARIS"))
            self.assertIsNone(proof(quantity=1))
            self.assertIsNone(proof(words+[word("交易价格",640,522+dy)]))
            for i in range(len(words)):
                self.assertIsNone(proof(words[:i]+words[i+1:]))
            for value in ("0/48","1/48","48/48","4/0","4元","4/48元"):
                self.assertIsNone(proof(words[:-1]+[dict(words[-1],text=value)]))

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
        # A two-pixel break at the corners can split an otherwise complete
        # outline. Closing may locate it, but must not invent a side or tick.
        f[270:540,450:735] = 0
        cv2.rectangle(f,(493,275),(690,527),lime,1)
        f[501:528,657:691] = lime
        f[276:278,490:701] = 0
        f[498:500,490:701] = 0
        self.assertIs(_selected(f,(590,410),(640,604),1),True)
        missing = f.copy()
        missing[501:526,657:690] = 0
        self.assertIsNone(_selected(missing,(590,410),(640,604),1))
        missing = f.copy()
        missing[304:479:3,690] = 0
        self.assertIsNone(_selected(missing,(590,410),(640,604),1))
        f[270:540,730:960] = f[270:540,490:720]
        self.assertIsNone(_selected(f,(590,410),(640,604),1))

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
        # Real selections require a complete measured row, not just a few
        # OCR words on an otherwise black frame.
        for x in range(130, 1051, 230):
            f[310:488,x-75:x+80] = (190, 153, 174)
            f[352:428,x-30:x+25] = (175, 109, 85)
            rows.append(word("图纸", x+58, 317))
        with patch.object(dyn,"click",return_value=True) as click:
            def run(sequence):
                return dyn.confirm_dynamic(SimpleNamespace(),det,capture_fn=lambda ctx:f,
                                           ocr_fn=Mock(side_effect=sequence),sleep=lambda _:None)
            self.assertIsNotNone(run([rows, rows+[word("¥40",360,513)]]))
            click.assert_not_called()
            self.assertIsNotNone(run([rows,rows,rows+[word("购买",400,515)]]))
            self.assertEqual(click.call_count,1)
            self.assertEqual(click.call_args.args[1:],(130,410))


def reveal_sample(height):
    f = np.full((height,1280,3), 32, np.uint8)
    y = height - 55
    for x in range(535, 750, 27):
        f[y-11:y+12,x:x+21:6] = 221
        f[y-8:y+10:6,x:x+21] = 222
    rows = [word("恭喜!",640,48), word("你获得了这些奖励",640,91),
            dict(text="点击任意位置跳过", confidence=.99, box=[529,y-14,222,28])]
    return f, rows


class EarnedRevealTests(TestCase):
    def test_loot_sends_one_skip_only_after_the_bound_race_reward(self):
        from pathlib import Path
        from ma9_agent.daily_loot import Loot
        root = Path(__file__).resolve().parents[2]
        prompt, earned = reveal_sample(720)
        result = "比赛结果你的用时00:23:030时间"
        reward = "比赛奖励你的用时00:23:030总金币单人奖励继续"
        for credited in (False, True):
            s = Loot(None, root, root)
            s.frame, s.text = np.zeros_like(prompt), result
            s.rows = [word("继续",1052,648)]
            s.record = Mock()
            s.tap = Mock()
            s.match = lambda name,*_: (1052,648) if s.text == reward and name in ("reward","go") else None
            s.hub = lambda: s.text == "hub"
            s.stable_hub_balance = Mock(return_value=(100,4400))
            steps = iter([reward]*int(credited)*2 + ["reveal"]*5 + ["hub"]*3)
            def advance(delay):
                from ma9_agent.settlement_watch import captured
                s.text = next(steps)
                captured()  # This fake replaces the entire read, including FrameReader.capture.
                if s.text == "reveal":
                    s.frame, s.rows = prompt, earned
                    s.text = "".join(w["text"] for w in earned)
                elif s.text == "hub":
                    s.frame, s.rows = np.zeros_like(prompt), []
            s.read = advance
            self.assertEqual(s.settle((100,200)), (100,4400))
            actions = [c.args[-1] for c in s.tap.call_args_list]
            self.assertEqual(actions, ["result"]+(["reward","skip reward animation"] if credited else []))
            if credited:
                s.tap.assert_called_with(640,665,"skip reward animation")

    def test_explicit_skip_needs_consecutive_prompt_but_allows_moving_art(self):
        from ma9_agent.reward_controls import EarnedReveal
        for height in (720,802):
            f, rows = reveal_sample(height)
            different = f.copy()
            different[265:467,230:980] = 180
            skip = EarnedReveal()
            self.assertIsNone(skip.observe(0, f, rows))
            self.assertIsNone(skip.observe(2, f, rows))
            self.assertEqual(skip.observe(3, different, rows), (640,height-55))
            self.assertTrue(skip.used)
            for i in (4,5,6):
                self.assertIsNone(skip.observe(i, different, rows))

    def test_uncertain_or_forbidden_frame_discards_a_pending_skip(self):
        from ma9_agent.reward_controls import EarnedReveal
        for h in (720,802):
            f, rows = reveal_sample(h)
            cases = [(f, rows+[word(extra, 668,386,.06)]) for extra in
                     ("领取","购买","确认","继续","99元","价格","$1","选择","名人堂","前往",
                      "挑选","兑换","观看广告","点击任意位置跳过","升级","￥","点券","取消")]
            cases += [(f, rows[:-1]), (f, rows[1:]), (f, rows[:-1]+[dict(rows[-1], confidence=.61)]),
                      (np.zeros_like(f),rows), (f,rows+[{"text":"价格"}]),
                      (f,rows[:-1]+[dict(rows[-1],box=[513,h-69,222,28])])]
            for frame, labels in cases:
                skip = EarnedReveal()
                self.assertIsNone(skip.observe(0, f, rows))
                self.assertIsNone(skip.observe(1, frame, labels), labels)
                self.assertIsNone(skip.observe(2, f, rows), labels)
                self.assertFalse(skip.used)


class PromotionTests(TestCase):
    def proof(self):
        return dict(result_confirmed=True, race_finished=True, entered=True, start_sent=True,
                    result_evidence=["result_screen", "settlement_ocr"], lobby=dict(league="黄金"),
                    player_league="黄金")

    def test_rated_finish_can_go_directly_from_ad_refusal_to_milestone(self):
        from ma9_agent.mp_event_rewards import classic_reward_ready
        row = dict(self.proof(), start_attempted=True, ad_declined=True, settled=False, returned=False,
                   lobby=dict(league="黄金", league_source="rating_threshold"),
                   race_summary=dict(status="finished_race", stop_reason="screen:result"),
                   settlement_rewards=dict(finish_rank=7, coins_earned=3120))
        self.assertTrue(classic_reward_ready(row))
        self.assertNotIn("multiplier_declined", row)
        for key in ("result_confirmed", "race_finished", "entered", "start_sent",
                    "start_attempted", "ad_declined", "result_evidence"):
            with self.subTest(missing=key):
                self.assertFalse(classic_reward_ready({k: v for k, v in row.items() if k != key}))
        for change in (dict(purchase_guard=True), dict(settled=True), dict(returned=True),
                       dict(lobby=dict(row["lobby"], title="试驾挑战")), dict(lobby={}),
                       dict(event_last_continue="skip_ad"), dict(result_evidence=["result_screen"]),
                       dict(race_summary=dict(row["race_summary"], stop_reason="loading")),
                       dict(settlement_rewards={"coins_earned": 3120}),
                       dict(settlement_rewards={"finish_rank": 7, "coins_earned": True})):
            with self.subTest(change=change):
                self.assertFalse(classic_reward_ready({**row, **change}))

    def test_next_cards_require_another_reveal_and_a_new_receipt_on_every_frame(self):
        from pathlib import Path
        from ma9_agent.common_popups import classify_common_popup
        from ma9_agent.device_port import StoragePaths
        from ma9_agent.mp_promotion_cards import PromotionPages
        from mp_promotion_fixtures import receipt
        f, rows, point = receipt(cards=True)
        popup = classify_common_popup(rows, frame=f, allow_settlement=True)
        previous = f.copy()
        previous[260:486,175:1010] = 135
        row = dict(self.proof(), multiplier_declined=True, league_preview_closed=True,
                   promotion_observed=True, promotion_claims=["铂金"], promotion_claimed=True,
                   promotion_receipts=["cards"], promotion_receipt="cards")
        pages = PromotionPages()
        pages.remember(previous)
        ctx = SimpleNamespace(storage=StoragePaths.desktop(Path(__file__).resolve().parents[2]))

        def target(last=f, labels=rows, **changes):
            capture = iter([f,last])
            ocr = iter([rows, labels])
            return rewards.classic_receipt_target(
                ctx, dict(row, **changes), f, rows, popup, pages=pages,
                capture_fn=lambda _: next(capture), ocr_fn=lambda *_: next(ocr), sleep=lambda _:None)

        self.assertIsNone(target())
        view, labels = reveal_sample(720)
        self.assertIsNone(pages.reveal.observe(2, view, labels))
        self.assertIsNone(target())
        self.assertTrue(pages.reveal.observe(3, view, labels))
        self.assertEqual(target(), point)
        self.assertIsNone(target(last=previous))
        for key in ("start_sent", "entered", "league_preview_closed", "result_confirmed",
                    "promotion_claimed", "promotion_observed", "multiplier_declined"):
            self.assertIsNone(target(**{key:False}), key)
        self.assertIsNone(target(purchase_guard=True))
        self.assertIsNone(target(promotion_receipts=["cards","cards"]))
        self.assertIsNone(target(labels=rows+[word("确认", 800,450,.02)]))
        pages.remember(f)
        self.assertFalse(pages.reveal.used)
        self.assertFalse(pages.distinct(f))
        self.assertFalse(pages.distinct(previous))
        pages.reveal.observe(4, view, labels)
        pages.reveal.observe(5, view, labels)
        self.assertIsNone(target(promotion_receipts=["cards","cards"]))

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

    def test_collectible_uses_the_foil_layout_and_verified_strip_not_the_face(self):
        from ma9_agent.common_popups import classify_common_popup
        rng = np.random.default_rng(462)
        for height in (720, 802):
            dy = (height-720)//2
            f = np.full((height,1280,3),30,np.uint8)
            f[height-101:height-27,1040:1250] = 255
            f[200+dy:510+dy,390:560] = rng.integers(0,256,(310,170,3),np.uint8)
            f[210+dy:487+dy,640:860] = rng.integers(0,256,(277,220,3),np.uint8)
            f[212+dy:232+dy,780:860] = 245
            f[492+dy:515+dy,709:796] = (90,28,246)
            rows = [word("恭喜!",628,48),word("你获得了这些奖励",639,90),word("继续",1152,height-64),
                    word("表情符号",824,224+dy),word("交易价格：",752,504+dy),word("250",756,528+dy)]
            def page(frame,labels):
                popup = classify_common_popup(labels,frame=frame,allow_settlement=True)
                return rewards._classic_receipt_page(frame,labels,popup,carousel=True)
            with patch.object(rewards,"_receipt_marks",return_value=True), patch(
                    "ma9_agent.currency_guard.red_trade_icon",return_value=734) as icon:
                self.assertEqual(page(f,rows)[1], ((752,504+dy,"表情符号:250"),))
                # Centered single-pack milestone emote showcase (x=637 instead of 752) shares the exact pair offset:
                fc = np.full((height,1280,3),30,np.uint8)
                fc[height-101:height-27,1040:1250] = 255
                fc[200+dy:510+dy,275:445] = rng.integers(0,256,(310,170,3),np.uint8)
                fc[210+dy:487+dy,525:745] = rng.integers(0,256,(277,220,3),np.uint8)
                fc[212+dy:232+dy,665:745] = 245
                fc[492+dy:515+dy,594:681] = (90,28,246)
                c_rows = [word("恭喜!",628,48),word("你获得了这些奖励",639,90),word("继续",1152,height-64),
                          word("表情符号",709,224+dy),word("交易价格：",637,504+dy),word("250",640,528+dy)]
                icon.return_value = 618
                self.assertEqual(page(fc,c_rows)[1], ((637,504+dy,"表情符号:250"),))
                icon.return_value = 734
                changed = f.copy()
                changed[252+dy:441+dy,660:855] = rng.integers(0,256,(189,195,3),np.uint8)
                self.assertEqual(page(changed,rows[:-1]+[word("95",756,528+dy)])[1][0][2],"表情符号:95")
                for i in range(len(rows)):
                    self.assertIsNone(page(f,rows[:i]+rows[i+1:]))
                for risk in ("确认","购买","商店","取消","广告","领取","继续","补油","£","交易价格：","蓝币",
                             "0.99","USD","CNY","PAY","SALE","30"):
                    self.assertIsNone(page(f,rows+[word(risk,514,497+dy,.09)]),risk)
                for top,end,left,right in ((210,510,390,560),(210,490,640,860),(492,515,709,796)):
                    changed = f.copy()
                    changed[top+dy:end+dy,left:right] = 0
                    self.assertIsNone(page(changed,rows))
                self.assertIsNone(page(f,rows[:-1]+[word("250",756,528+dy,.78)]))
                icon.return_value = None
                self.assertIsNone(page(f,rows))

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

    def test_late_part_without_trade_price_needs_a_complete_stable_identity(self):
        from ma9_agent.common_popups import classify_common_popup
        for height in (720, 802):
            dy = (height - 720) // 2
            f = np.full((height, 1280, 3), 30, np.uint8)
            f[height-101:height-27, 1040:1250] = 255
            rows = [word("恭喜!", 628, 48), word("你获得了这些奖励", 639, 90),
                    word("继续", 1152, height-64), word("史诗卡牌", 640, 192+dy),
                    word("进口零件", 704, 225+dy), word("x1", 712, 253+dy),
                    word("JAGUAR", 575, 435+dy), word("C-X75", 585, 464+dy)]
            popup = classify_common_popup(rows, frame=f, allow_settlement=True)
            proof = dict(self.proof(), multiplier_declined=True)

            def target(first=rows, second=None, read=None, last=f, **updates):
                images = iter((f, last))
                return rewards.classic_pack_target(
                    SimpleNamespace(), dict(proof, **updates), f, first, popup,
                    capture_fn=lambda _: next(images), ocr_fn=lambda *_: first if second is None else second,
                    sleep=lambda _: None, read_brand=read or (lambda *_: []))

            with patch.object(rewards, "_receipt_marks", return_value=True):
                self.assertEqual(target(), popup.target)
                for i in range(len(rows)):
                    self.assertIsNone(target(rows[:i]+rows[i+1:]), i)
                self.assertIsNone(target(second=rows[:-1]+[word("C-X76", 585, 464+dy)]))
                for risk in ("确认", "价格", "12元", "交易价格：", "蓝币", "领取"):
                    self.assertIsNone(target(rows+[word(risk, 635, 502+dy, .1)]), risk)
                self.assertIsNone(target(purchase_guard=True))
                self.assertIsNone(target(multiplier_declined=False))
                last = f.copy()
                with patch("ma9_agent.currency_guard.is_forbidden_purchase_visual",
                           side_effect=lambda image: image is last):
                    self.assertIsNone(target(last=last))

                weak = rows.copy()
                weak[5] = word("X1", 712, 253+dy, .67)
                self.assertIsNone(target(weak))
                read = Mock(side_effect=lambda _, roi: [dict(text="x1", confidence=.98, box=roi)])
                self.assertEqual(target(weak, read=read), popup.target)
                self.assertEqual(read.call_count, 4)
                self.assertNotEqual(read.call_args_list[0].args[1], read.call_args_list[1].args[1])
                for change in (dict(text="x2"), dict(text="￥1"), dict(confidence=.92),
                               dict(box=(0, 0, 41, 30))):
                    def changed(_, roi):
                        local = dict(text="x1", confidence=.99, box=roi)
                        if roi[2] < 41:
                            local.update(change)
                        return [local]
                    self.assertIsNone(target(weak, read=changed), change)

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

    def test_rising_pack_preview_has_no_authority_to_continue(self):
        row = dict(self.proof(), multiplier_declined=True, lobby=dict(league="黄金", league_source="rating_threshold"))
        for h in (720,802):
            image = np.full((h,1280,3),40,np.uint8)
            rows = [word("白金联赛",328,68), word("赛季完赛奖励",319,124),
                    word("白金包",423,474+(h-720)//2),
                    word("保持该联赛级别以在赛季结束时获得超凡奖励！",266,h-42),word("继续",1132,h-42)]
            popup = SimpleNamespace(kind=CommonPopupKind.SETTLEMENT_CONTINUE, action=PopupActionKind.CLICK_TARGET,
                                    reason="settlement_congrats_free_rewards", target=(1132,h-42))
            def wait(labels=rows, **kw):
                return rewards.classic_promotion_transition(image,labels,popup,dict(row,**kw))
            self.assertTrue(wait())
            self.assertFalse(wait(promotion_preview_reads=5))
            self.assertFalse(wait(league_preview_closed=True))
            self.assertFalse(wait(result_confirmed=False))
            self.assertFalse(wait([*rows[:2],word("白银包",423,474+(h-720)//2),*rows[3:]]))
            for text in ("充值","取消","确认","￥6","领取","0元","继续"):
                self.assertFalse(wait(rows+[word(text,400,400,.01)]))
            ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
            self.assertIsNone(rewards.league_preview_target(ctx,row,image,rows,popup,capture_fn=None,
                                                            ocr_fn=None,sleep=lambda _:None))

    def test_classic_preview_uses_the_earned_tier_and_stable_strip_not_pack_names(self):
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        row = dict(self.proof(), player_league="钻石", multiplier_declined=True,
                   lobby=dict(league="钻石", league_source="rating_threshold"))
        for h in (720, 802):
            y = (h - 720) // 2
            image = np.full((h, 1280, 3), 40, np.uint8)
            image[h-101:h-32, 1024:1241] = 255
            image[275+y:440+y, 357:924:6] = 210
            partial = image.copy()
            partial[275+y:440+y, 726:924] = 40
            det = SimpleNamespace(kind=CommonPopupKind.SETTLEMENT_CONTINUE, action=PopupActionKind.CLICK_TARGET,
                                  reason="settlement_congrats_free_rewards", target=(1132, h-66))
            head = [word("精英联赛", 328, 68), word("赛季完赛奖励", 319, 124), word("精英", 119, 92),
                    word("保持该联赛级别以在赛季结束时获得超凡奖励！", 266, h-67), word("继续", 1132, h-66)]

            def wait(labels=head, **kw):
                return rewards.classic_promotion_transition(partial, labels, det, dict(row, **kw))

            def verify(labels=head, second=image, last=image):
                images = iter((second.copy(), last.copy()))
                with patch("ma9_agent.common_popups.classify_common_popup", return_value=det):
                    return rewards.league_preview_target(
                        ctx, row, image, head, det, capture_fn=lambda _: next(images),
                        ocr_fn=lambda *_: labels, sleep=lambda _: None)

            self.assertTrue(wait())
            self.assertFalse(wait(promotion_preview_reads=5))
            self.assertFalse(rewards.classic_promotion_transition(image, head, det, row))
            self.assertIsNone(verify(second=partial))
            self.assertIsNone(verify(last=partial))
            for names in ([], ["大师包", "钻石包", "奖励通行证箱"], ["赛季图纸", "车贴"]):
                labels = head + [word(t, 423 + 216*i, 474+y) for i, t in enumerate(names)]
                self.assertEqual(verify(labels), det.target)
            for i in range(len(head)):
                self.assertIsNone(verify(head[:i]+head[i+1:]))
            for risk in ("价格", "购买", "确认", "取消", "¥6", "领取", "蓝币", "继续", "网络错误"):
                labels = head+[word(risk, 423, 474+y, .01)]
                self.assertFalse(wait(labels))
                self.assertIsNone(verify(labels))

    def test_league_welcome_is_read_only_even_if_it_looks_like_pager_dots(self):
        row = dict(self.proof(), multiplier_declined=True, lobby=dict(league="黄金", league_source="rating_threshold"))
        det = SimpleNamespace(kind=CommonPopupKind.SEASON_UPDATE_CAROUSEL)
        for height in (720, 802):
            f = np.full((height,1280,3), 40, np.uint8)
            dy = (height-720)//2
            rows = [word("白金",640,240+dy), word("联赛",640,332+dy), word("欢迎来到",640,531+dy)]
            def wait(labels, **kw):
                return rewards.league_intro_wait(f, labels, det, dict(row, **kw))
            self.assertIs(wait(rows), True)
            self.assertFalse(wait(rows[:-1]))
            self.assertFalse(wait(rows, league_intro_reads=5))
            self.assertFalse(wait(rows, result_confirmed=False))
            for danger in ("领取", "继续", "¥6", "确认", "是否"):
                self.assertFalse(wait(rows+[word(danger,640,603+dy,.05)]))

    def test_trial_pager_during_promotion_can_only_wait_then_stop(self):
        lobby = dict(league="小白", unranked=False, rating=1048, title="试驾挑战")
        row = dict(self.proof(), lobby=lobby, player_league="小白", event_last_continue="skip_ad")
        det = SimpleNamespace(kind=CommonPopupKind.SEASON_UPDATE_CAROUSEL)
        for h in (720, 802):
            f = np.full((h, 1280, 3), 40, np.uint8)
            dy = (h - 720) // 2
            labels = [word("菜鸟", 640, 230+dy), word("欢迎来到", 640, 513+dy),
                      word("菜鸟联赛", 640, 586+dy)]
            def state(rows, **kw):
                return rewards.league_carousel_state(f, rows, det, dict(row, **kw))
            self.assertEqual(state([]), "animating")
            self.assertEqual(state(labels[:-1]), "animating")
            self.assertEqual(state(labels), "welcome")
            self.assertEqual(state(labels, league_intro_reads=5), "blocked")
            self.assertEqual(state(labels, lobby=dict(lobby, rating=1056)), "blocked")
            self.assertIsNone(state(labels, race_finished=False))
            self.assertIsNone(state(labels, event_last_continue=None))
            for risk in ("继续", "领取", "购买", "¥5", "确认", "蓝币", "下一页", "前往"):
                self.assertEqual(state(labels + [word(risk, 1100, h-60, .02)]), "blocked")

    def test_moving_trial_preview_is_read_only_until_the_coin_cards_settle(self):
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        lobby = dict(league="菜鸟", unranked=False, rating=1143, title="试驾挑战")
        row = dict(self.proof(), lobby=lobby, player_league="菜鸟", event_last_continue="skip_ad")
        for h in (720, 802):
            dy = (h-720)//2
            f = np.full((h,1280,3),40,np.uint8)
            f[275+dy:440+dy,457:545:6] = 220
            f[h-50:,1024:1241] = 148
            labels = [word("职业",115,85), word("职业联赛",328,68), word("赛季完赛奖励",319,124),
                      word("保持该联赛级别以在赛季结束时获得超凡奖励！",262,h-13),
                      word("继续",1132,h-16), word("188,8",520,442+dy)]
            det = SimpleNamespace(kind=CommonPopupKind.SETTLEMENT_CONTINUE, action=PopupActionKind.CLICK_TARGET,
                                  reason="settlement_congrats_free_rewards",target=(1132,h-16))
            def wait(items=labels, **kw):
                return rewards.league_preview_transition(f,items,det,dict(row,**kw))
            self.assertTrue(wait())
            self.assertIsNone(rewards.league_preview_target(ctx,row,f,labels,det,capture_fn=None,
                                                           ocr_fn=None,sleep=None))
            for i in range(5):
                self.assertFalse(wait(labels[:i]+labels[i+1:]))
            for change in (dict(promotion_preview_reads=5),dict(result_confirmed=False),
                           dict(event_last_continue=None),dict(league_preview_closed=True),
                           dict(lobby=dict(lobby,unranked=True)),dict(lobby=dict(lobby,rating=1048)),
                           dict(player_league="职业"),dict(purchase_guard=True)):
                self.assertFalse(wait(**change))
            for danger in ("领取", "继续", "确认", "取消", "购买", "价格", "充值", "¥6", "蓝币"):
                self.assertFalse(wait(labels+[word(danger,425,335+dy,.01)]))

    def test_two_trial_finish_cards_require_a_locked_preview_and_matching_values(self):
        lobby = dict(league="小白", unranked=False, rating=1048, title="试驾挑战")
        row = dict(self.proof(), lobby=lobby, player_league="小白", event_last_continue="skip_ad")
        for h in (720, 802):
            f = np.full((h, 1280, 3), 40, np.uint8)
            dy = (h - 720) // 2
            f[h-101:h-32, 1024:1241] = 255
            f[241+dy:265+dy, 807:838] = (90, 25, 233)
            f[249+dy:257+dy, 815:832] = 255
            labels = [word("菜鸟", 115, 85), word("菜鸟联赛", 328, 68), word("赛季完赛奖励", 319, 124),
                      word("保持该联赛级别以在赛季结束时获得超凡奖励！", 266, h-67), word("继续", 1132, h-66)]
            for x, price in ((532, "88,888"), (748, "388,888")):
                f[297+dy:426+dy, x-61:x+61] = (239, 143, 30)
                f[329+dy:390+dy, x-32:x+32] = (20, 197, 242)
                labels += [word("金币", x+58, 276+dy), word(price, x, 442+dy)]
            popup = SimpleNamespace(kind=CommonPopupKind.SETTLEMENT_CONTINUE, action=PopupActionKind.CLICK_TARGET,
                                    reason="settlement_congrats_free_rewards", target=(1132, h-66))
            def target(first=labels, second=labels, last=f, **kw):
                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
                images = iter((f.copy(), last.copy()))
                with patch("ma9_agent.common_popups.classify_common_popup", return_value=popup):
                    return rewards.league_preview_target(
                        ctx, dict(row, **kw), f, first, popup, capture_fn=lambda _:next(images),
                        ocr_fn=lambda *_:second, sleep=lambda _:None)
            self.assertEqual(target(), popup.target)
            self.assertIsNone(target(first=labels[:-1]))
            self.assertIsNone(target(second=labels[:-1]+[word("388,889", 748, 442+dy)]))
            for risk in ("领取", "确认", "购买", "99元", "蓝币", "解锁", "消费", "¥1"):
                self.assertIsNone(target(second=labels+[word(risk, 809, 185+dy, .02)]))
            for override in (dict(title="周末对决"), dict(unranked=True), dict(rating=1056), dict(league="职业")):
                self.assertIsNone(target(lobby=dict(lobby, **override)))
            for key in ("event_promotion", "purchase_guard", "league_preview_closed"):
                self.assertIsNone(target(**{key:True}))
            self.assertIsNone(target(result_confirmed=False))
            self.assertIsNone(target(event_last_continue=None))
            no_lock = f.copy()
            no_lock[241+dy:265+dy, 807:838] = 35
            self.assertIsNone(target(last=no_lock))
            f[:] = no_lock
            self.assertIsNone(target())

    def test_lit_season_finish_preview_requires_exact_next_league_and_three_frames(self):
        row = dict(self.proof(), multiplier_declined=True, lobby=dict(league="黄金", league_source="rating_threshold"))
        for h in (720,802):
            f = np.full((h,1280,3),40,np.uint8)
            f[h-101:h-32,1024:1241] = 255
            y = 474+(h-720)//2
            labels = [word("白金联赛",328,68), word("赛季完赛奖励",319,124),
                      word("白金包",423,y), word("黄金包",640,y), word("奖励通行证箱",856,y),
                      word("保持该联赛级别以在赛季结束时获得超凡奖励！",266,h-67), word("继续",1132,h-66)]
            popup = SimpleNamespace(kind=CommonPopupKind.SETTLEMENT_CONTINUE, action=PopupActionKind.CLICK_TARGET,
                                    reason="settlement_congrats_free_rewards", target=(1132,h-66))
            def target(first=labels, second=labels, last=f, **kw):
                ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
                images = iter((f.copy(),last.copy()))
                with patch("ma9_agent.common_popups.classify_common_popup",return_value=popup):
                    return rewards.league_preview_target(
                        ctx,dict(row,**kw),f,first,popup,capture_fn=lambda _:next(images),
                        ocr_fn=lambda *_:second,sleep=lambda _:None)
            self.assertEqual(target(),popup.target)
            for i in range(len(labels)):
                self.assertIsNone(target(second=labels[:i]+labels[i+1:]))
            for danger in ("继续", "领取", "蓝币", "¥6", "价格", "购买", "广告", "确认", "是否"):
                self.assertIsNone(target(labels+[word(danger,500,322,.05)]))
            self.assertIsNone(target(labels+[word("60",1189,h-52,.05)]))
            self.assertIsNone(target(labels[:2]+[word("翡翠包",423,y)]+labels[3:]))
            self.assertIsNone(target(last=np.zeros_like(f)))
            for k in ("entered","result_confirmed","race_finished","start_sent","multiplier_declined"):
                self.assertIsNone(target(**{k:False}))
            for k in ("promotion_observed","league_preview_closed","purchase_guard","milestone_pack_closed"):
                self.assertIsNone(target(**{k:True}))
            f[h-101:h-32,1024:1241] = 192
            self.assertIsNone(target())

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
                speed = rows[:-2]+[word("最大速度",593,464+dy),rows[-1]]
                self.assertEqual(read(speed), (popup.target, "parts:气推进x1,操控性x1,最大速度x1"))
                for name in ("速度", "大速度", "最大速度升级", "最高售价", "最大速度99元"):
                    self.assertIsNone(read(rows[:-2]+[word(name,593,464+dy),rows[-1]]))
                self.assertIsNone(read(speed+[word("确认购买",704,548,.1)]))
                for risk in ("升级", "领取", "商店", "确认", "抽取", "蓝币", "价格", "购买", "99元"):
                    self.assertIsNone(read(rows+[word(risk, 727, 533, .05)]))
                self.assertIsNone(read(rows[:-1]+[word("升级", 850, 660)]))
                self.assertIsNone(read(rows[:5]+rows[6:]))
                f[390+dy:419+dy] = 0
                self.assertIsNone(read(rows))

    def test_mixed_rare_and_common_part_carousel_handles_split_stat_and_keeps_vetoes(self):
        for height in (720, 802):
            f = np.zeros((height, 1280, 3), np.uint8)
            dy = (height - 720) // 2
            rows = [word("恭喜!", 628, 50), word("你获得了这些奖励", 639, 90), word("继续", 1152, height - 64)]
            popup = SimpleNamespace(
                kind=CommonPopupKind.SETTLEMENT_CONTINUE,
                reason="settlement_congrats_free_rewards",
                action=PopupActionKind.CLICK_TARGET,
                target=(1152, height - 64),
            )
            # Card 0: cyan 特殊卡牌 clipped 1速; Card 1: purple 稀有卡牌 split 氮 + 气推进; Card 2: cyan 特殊卡牌 氮气推进
            specs = (
                (0, "特殊卡牌", (215, 125, 3), [dict(text="1速", confidence=.79, box=[0, 448 + dy, 33, 31])]),
                (1, "稀有卡牌", (216, 80, 167), [word("氮", 272, 465 + dy), word("气推进", 325, 464 + dy)]),
                (2, "特殊卡牌", (215, 125, 3), [word("氮气推进", 593, 464 + dy)]),
            )
            for i, rarity, bgr, stat_words in specs:
                x = 76 + 282 * i
                rows.extend([
                    word(rarity, x, 192 + dy),
                    word("进口零件", x + 65, 226 + dy, .89),
                    word("x1", x + 75, 253 + dy, .69),
                    *stat_words,
                ])
                if i:
                    rows.append(word("升级", x - 86, 439 + dy))
                f[390 + dy:419 + dy, x - 20:x + 20] = bgr
            f[height - 101:height - 27, 1040:1250] = 255
            with patch.object(rewards, "_receipt_marks", return_value=True):
                res = rewards._classic_receipt_page(f, rows, popup, carousel=True)
                self.assertEqual(res, (popup.target, "parts:1速x1,氮气推进x1,氮气推进x1"))
                for risk in ("升级", "确认购买", "蓝币", "99元"):
                    self.assertIsNone(rewards._classic_receipt_page(f, rows + [word(risk, 700, 520, .2)], popup, carousel=True))
                # Wrong background color on purple card must still fail.
                f[390 + dy:419 + dy, 358 - 20:358 + 20] = (215, 125, 3)
                self.assertIsNone(rewards._classic_receipt_page(f, rows, popup, carousel=True))

    def test_two_card_trial_import_part_pack_verified_on_720p_and_802p(self):
        from ma9_agent.screen_evidence import Evidence
        for height in (720, 802):
            f = np.zeros((height, 1280, 3), np.uint8)
            dy = (height - 720) // 2
            rows = [
                word("恭喜!", 628, 50), word("你获得了这些奖励", 639, 90),
                word("x2", 147, 406 + dy, .72), word("继续", 1152, height - 64),
            ]
            for x, stat in ((358, "加速"), (640, "氮气推进")):
                rows.extend([
                    word("特殊卡牌", x, 192 + dy),
                    word("进口零件", x + 65, 226 + dy),
                    word("x1", x + 75, 253 + dy, .70),
                    word("升级", x - 86, 439 + dy),
                    word(stat, x - 53, 464 + dy),
                ])
                f[390 + dy:419 + dy, x - 20:x + 20] = (215, 125, 3)
            self.assertEqual(rewards._part_receipt(f, Evidence.for_frame(rows, f), rows), "parts:加速x1,氮气推进x1")
            for risk in ("升级", "购买", "确认", "蓝币", "99元"):
                self.assertIsNone(rewards._part_receipt(f, Evidence.for_frame(rows + [word(risk, 700, 520, .2)], f), rows + [word(risk, 700, 520, .2)]))

    def test_single_part_beside_pack_requires_whole_card_and_no_other_control(self):
        from ma9_agent.common_popups import classify_common_popup
        for height in (720, 802):
            dy = (height - 720) // 2
            f = np.full((height, 1280, 3), 30, np.uint8)
            f[height-101:height-27, 1040:1250] = 255
            strip = f[390+dy:419+dy, 585:625]
            strip[:] = (216, 80, 167)
            rows = [word("恭喜!", 628, 50), word("你获得了这些奖励", 639, 90),
                    word("继续", 1152, height-64), word("稀有卡牌", 605, 192+dy),
                    word("进口零件", 669, 226+dy), word("x1", 678, 253+dy, .72),
                    word("S", 522, 408+dy), word("升级", 518, 439+dy),
                    word("氮", 518, 464+dy), word("气推进", 570, 464+dy)]
            popup = classify_common_popup(rows, frame=f, allow_settlement=True)
            def check(labels):
                return rewards._classic_receipt_page(f, labels, popup, carousel=True)
            self.assertIsNone(check(rows))
            with patch.object(rewards, "_receipt_marks", return_value=True):
                self.assertEqual(check(rows), (popup.target, "parts:稀有卡牌S:氮气推进x1"))
                for i in range(len(rows)):
                    self.assertIsNone(check(rows[:i]+rows[i+1:]), i)
                for text in ("xX1", "x2", "x11"):
                    self.assertIsNone(check(rows[:5]+[word(text, 678, 253+dy)]+rows[6:]))
                for risk in ("购买", "确认", "升级", "蓝币", "99元", "史诗卡牌", "领取", "价格", "折扣"):
                    self.assertIsNone(check(rows+[word(risk, 750, 505+dy, .10)]), risk)
                strip[:] = (215, 125, 3)
                self.assertIsNone(check(rows))

    def test_mixed_maxed_and_unmaxed_blueprint_carousel_verified_across_720p_and_802p(self):
        from ma9_agent.common_popups import classify_common_popup

        for height in (720, 802):
            dy = (height - 720) // 2
            f = np.full((height, 1280, 3), 30, np.uint8)
            f[height - 101:height - 27, 1040:1250] = 255
            rows = [
                word("恭喜!", 628, 48), word("你获得了这些奖励", 639, 90),
                word("继续", 1152, height - 64),
                # Card 0 (maxed, shifted left x=72) & Card 1 (maxed, x=354)
                word("稀有卡牌", 72, 192 + dy), word("图纸", 156, 224 + dy), word("x1", 148, 249 + dy),
                word("交易价格：", 72, 504 + dy), word("F20", 72, 528 + dy, .82),
                word("稀有卡牌", 354, 192 + dy), word("图纸", 438, 224 + dy), word("x1", 430, 249 + dy),
                word("交易价格：", 354, 504 + dy), word("20", 354, 528 + dy),
                # Card 2 (unmaxed blueprint, no 交易价格:)
                word("稀有卡牌", 638, 192 + dy), word("图纸", 722, 224 + dy), word("x1", 714, 249 + dy),
                word("7/35", 638, 504 + dy),
            ]
            popup = classify_common_popup(rows, frame=f, allow_settlement=True)
            with patch.object(rewards, "_receipt_marks", return_value=True), patch(
                "ma9_agent.currency_guard.red_trade_icon", side_effect=lambda _f, x, _y, _s: x - 12
            ):
                res = rewards._classic_receipt_page(f, rows, popup, carousel=True)
                self.assertEqual(res, (popup.target, ((72, 504 + dy, "20"), (354, 504 + dy, "20"))))
                for risk in ("确认购买", "购买", "取消", "蓝币", "99元", "价格"):
                    bad_rows = rows + [word(risk, 780, 420 + dy, .2)]
                    bad_pop = classify_common_popup(bad_rows, frame=f, allow_settlement=True)
                    self.assertIsNone(rewards._classic_receipt_page(f, bad_rows, bad_pop, carousel=True))
