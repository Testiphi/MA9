from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from ma9_agent.gauntlet_controls import season_claim_target
from ma9_agent.gauntlet_guard import Sample, Halt
from ma9_agent.gauntlet_trial import WINDOWS, trial_strategy, fingerprint


class SeasonTests(unittest.TestCase):
    def test_rank(self):
        rows = [dict(text=t, confidence=.99, box=[x,y,30,20]) for t,x,y in [
            ("马上领取你的奖励!",205,145),("评级分",90,627),("排名",296,624),
            ("擂台币",437,254),("蓝币",690,254),("擂台币",1066,254),("领取",1100,635)]]
        frame = np.zeros((720,1280,3), np.uint8)
        page = Sample(frame,rows,None,None)
        self.assertIsNone(season_claim_target(page))
        frame[610:695,1010:1250] = [0,210,255]
        self.assertEqual(season_claim_target(page),(1115,645))
        rows.append(dict(text="点券",box=[300,300,40,30],confidence=.2))
        with self.assertRaises(Halt):
            season_claim_target(page)

    def test_isolated_trials(self):
        tracks = json.loads((Path(__file__).resolve().parents[2] /
                            "data/generated/gauntlet_strategies_v2.json").read_bytes())["tracks"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root/"config").mkdir()
            cfg = root/"config/arena-trial-1214.json"
            for key,(event,base,start,end) in WINDOWS.items():
                doc = next(d for c in tracks.values() for d in c.values() if d.get("event_id")==event)
                cfg.write_text(json.dumps(dict(day=date.today().isoformat(),enabled=True,windows={str(event):key})))
                cand = trial_strategy(root,doc,{})
                if fingerprint(doc) != base:
                    self.assertIs(cand, doc)  # Never transplant a stale trial onto a new route.
                    continue
                self.assertEqual(cand["status"], "scouted")
                self.assertEqual([a["id"] for a in cand["actions"] if a not in doc["actions"]],[key])
                stale = dict(doc, notes=["stale"])
                self.assertIs(trial_strategy(root,stale,{}),stale)
                cfg.unlink()
                self.assertIs(trial_strategy(root,doc,{}),doc)

    def test_mp_candidate_isolated_and_model_bound(self):
        tracks = json.loads((Path(__file__).resolve().parents[2] /
                             "data/generated/all_261_strategies_v2.json").read_bytes())["tracks"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root/"config").mkdir()
            cfg = root/"config/mp-trial-1214.json"
            for event, key, model in [(388,"final_straight_blue","PEUGEOT 9X8"),
                                      (8,"final_blue","MCLAREN SPEEDTAIL"),
                                      (25,"yellow_bottle_right","ANY")]:
                doc = next(d for c in tracks.values() for d in c.values() if d.get("event_id")==event)
                cfg.write_text(json.dumps(dict(day=date.today().isoformat(),enabled=True,windows={str(event):key})))
                self.assertIs(trial_strategy(root,doc,{}),doc)
                if event != 25:
                    self.assertIs(trial_strategy(root,doc,{},multiplayer_model="OTHER"),doc)
                evidence = {}
                trial = trial_strategy(root,doc,evidence,multiplayer_model=model)
                from ma9_agent.gauntlet_trial import NITRO
                if fingerprint(doc) != (NITRO | WINDOWS)[key][1]:
                    self.assertIs(trial, doc)
                    self.assertEqual(evidence, {})
                    continue
                self.assertEqual(evidence["trial"],key)
                self.assertEqual(trial["status"],"scouted")
                self.assertEqual([a["id"] for a in trial["actions"] if a not in doc["actions"]],[key])
                self.assertEqual(doc["status"],"verified_live")

    def test_tail_skips_clipped_score(self):
        from unittest.mock import patch
        from ma9_agent import duel_weak_tail as tail
        frame = np.zeros((720,1280,3), np.uint8)
        def page(*ratings):
            return frame,[dict(vehicle=dict(id=str(n)),performance=[n,None],
                               **{"class":"D"}) for n in ratings], True, []
        with patch.multiple(tail, stopping=lambda c:False, _frame=lambda c:frame,
                            _wait_selection_frame=lambda c:frame, _click=lambda *args:True,
                            _selection_title=lambda *args:True, _swipe_page=lambda *args:True,
                            wait_or_stop=lambda *args:None), patch.object(
                tail,"_stable_sample_visible",side_effect=[page(1381,1476,1516,1546),
                                                            page(827,1738)]):
            result = tail.tail(None,[])
        self.assertEqual([c["performance"][0] for c in result["vehicles"]],
                         [1738,1546,1516,1476,1381])

    def test_qualification_receipt(self):
        from ma9_agent.gauntlet_bo5 import qualification_receipt
        words = [dict(text=t,confidence=.95,box=[x,y,40,18]) for t,x,y in [
            ("摩登城市",70,105),("飞艇竞速",265,105),("00:50.235",445,220),
            ("MITSUBISHI",700,150),("LANCER EVOLUTION",575,177)]]
        r = qualification_receipt(words)
        self.assertEqual((r["city"],r["track"],r["race_time"]),("摩登城市","飞艇竞速","00:50.235"))
        self.assertEqual(len(r["car_words"]),2)
        self.assertIsNone(qualification_receipt(words+words)["race_time"])

    def test_td_and_sakura(self):
        from ma9_agent.gauntlet_controls import qualification_td
        from ma9_agent.duel_map_screen import _score
        self.assertEqual(_score("櫻花港","樱花港"),1)
        frame = np.zeros((720,1280,3),np.uint8)
        rows = [dict(text=t,confidence=1,box=[x,y,25,20]) for t,x,y in [
            ("TOUCHDRIVE",840,623),("开",861,659),("关",929,657)]]
        page = Sample(frame,rows,None,None)
        with self.assertRaises(Halt):
            qualification_td(page)
        frame[657:684,914:968] = [0,255,195]
        self.assertIs(qualification_td(page),False)
        frame[:]=0
        frame[657:684,844:898] = [0,255,195]
        self.assertIs(qualification_td(page),True)

    def test_scroll_and_promotion(self):
        from dataclasses import replace
        from ma9_agent.gauntlet_daily_fsm import OpponentProfile
        from ma9_agent.gauntlet_controls import reward_continue, same_opponent_cards
        a = OpponentProfile(-1,(2559,2402,1976,1971,1662),10570,2114,False,grades=tuple("DDDDD"))
        self.assertTrue(same_opponent_cards(a,replace(a,mea_checked=4,mea_misses=4)))
        self.assertFalse(same_opponent_cards(a,replace(a,grades=tuple("DDDDS"))))
        self.assertFalse(same_opponent_cards(a,replace(a,ranks=a.ranks[::-1])))
        page = Sample(np.zeros((720,1280,3),np.uint8),[
            dict(text=t,confidence=.99,box=[x,y,40,23]) for t,x,y in [
                ("你已晋升到小白联赛",526,144),("恭喜!",568,86),("小白",589,309),("点击继续",584,656)]],None,None)
        self.assertEqual(reward_continue(page)[0],"点击继续")
        page.words.append(dict(text="点券",confidence=.5,box=[100,200,50,22]))
        self.assertIsNone(reward_continue(page))

    def test_separate_brands(self):
        from ma9_agent.gauntlet_guard import reject_risk
        rows = [dict(text=t,box=[221,y,50,20],confidence=.98) for t,y in [
            ("挑战获胜",154),("LOTUS",309),("DS AUTOMOBILES",371)]]
        page = Sample(np.zeros((720,1280,3),np.uint8),rows,None,None)
        reject_risk(page)
        for text in ("CNY", "USD", "RMB", "FENYR SUPER SPORT CNY EDITION"):
            reject_risk(page, words=rows+[dict(text=text)])
        for text in ("$", "￥", "¥", "£", "€", "6元", "点券", "充值"):
            with self.assertRaises(Halt):
                reject_risk(page, words=rows+[dict(text=text)])
        rows[-1]["box"][1] = 309
        reject_risk(page)  # LOTUS and DS must not combine into a price
        with self.assertRaises(Halt):
            reject_risk(page, words=rows + [dict(text="购买")])

    def test_unknown_grade_needs_two_references(self):
        from ma9_agent.gauntlet_daily_fsm import card_profile
        rows = [dict(text=t,confidence=.9,box=[100+i*219,444,130,37])
                for i,t in enumerate(["2,632□","2,213D","2,122D","4,843S","4,709S"])]
        frame = np.zeros((720,1280,3),np.uint8)
        for x in (198,417):
            frame[451:465,x+3:x+28]=255
        self.assertFalse(card_profile(rows,frame).confirmed_sandbagger)
        frame[451:465,639:664]=255
        self.assertTrue(card_profile(rows,frame).confirmed_sandbagger)
        rows[1]["text"]="2,213S"
        self.assertEqual(card_profile(rows,frame).grades[0],"")

    def test_score_cap_needs_complete_local_fraction(self):
        from ma9_agent.duel_vehicle_runtime import _trusted_card_pair
        rows = [dict(text="4,333/4,347",confidence=.999)]
        self.assertEqual(_trusted_card_pair(rows), (4333,4347))
        self.assertIsNone(_trusted_card_pair(rows + [dict(text="42",confidence=.1)]))
        for text in ("4,347","333/4,347","4,347/4,333","4,333/4,34"):
            self.assertIsNone(_trusted_card_pair([dict(text=text,confidence=.999)]))

    def test_short_plaque_missing_grade_requires_two_matching_low_classes(self):
        from ma9_agent.gauntlet_daily_fsm import card_profile
        rows = [dict(text=t,confidence=.91,box=[100+i*219,444,110,37])
                for i,t in enumerate(["599□","1,243D","1,178D","1,907□","2,016D"])]
        frame = np.zeros((720,1280,3),np.uint8)
        for x in (178,417,636,855,1074):
            frame[451:465,x+3:x+28]=255
        self.assertEqual(card_profile(rows,frame).grades, ("D",)*5)
        rows[1]["text"]="1,243S"
        self.assertIsNone(card_profile(rows,frame))

    def test_static_page_only_permits_reads(self):
        from ma9_agent import duel_vehicle_runtime as dv
        from unittest.mock import patch
        frame = np.random.default_rng(3).integers(0,255,(720,1280,3),dtype=np.uint8)
        card = {"vehicle":{"id":"other"},"card":[100,170,420,212],
                "class":"B","target":[240,260],"performance":[4108,None]}
        moved = frame.copy()
        moved[180:270,160:280]=0
        self.assertFalse(dv._static_card_rows(frame,moved,[card]))
        with (patch.object(dv,"_frame",return_value=frame),
              patch.object(dv,"_selection_title",return_value=True),
              patch.object(dv,"_visible") as visible, patch.object(dv,"wait_or_stop")):
            visible.side_effect=[([],[]),([card],[]),([],[]),([],[])]
            for expected in (True,False):
                diff=[]
                self.assertEqual(dv._unchanged_page(None,[],[card],"target",reference=frame,
                                                     differences=diff,rolling_retries=1),expected)
                self.assertTrue(diff)

    def test_scrolling_detail_must_be_unique_and_agree_with_zoom(self):
        from ma9_agent import duel_vehicle_runtime as dv
        from unittest.mock import patch
        frame = np.zeros((720,1280,3),np.uint8)
        catalog = [dict(id="a",title="Aston Martin Valhalla Concept Car")]
        rows = [dict(text="ASTON MARTIN",box=[173,109,157,23],confidence=.976),
                dict(text="VALHALLA CONCEP",box=[172,133,234,27],confidence=.948)]
        def read():
            return dv._detail_fragment(None,frame,rows,catalog,"a")
        with patch.object(dv,"_ocr") as zoom:
            zoom.return_value=[dict(rows[1],confidence=.99)]
            self.assertEqual(read()["id"],"a")
            catalog.append(dict(id="b",title="Aston Martin Valhalla Concept Special"))
            self.assertIsNone(read())
            catalog.pop()
            zoom.return_value=[dict(rows[1],confidence=.99,text="VALHALLA CONCEPT")]
            self.assertIsNone(read())
            zoom.return_value=[dict(rows[1],confidence=.94)]
            self.assertIsNone(read())

    def test_half_visible_continue_does_not_offer_a_chest(self):
        from ma9_agent.gauntlet_daily_fsm import observe_gauntlet_screen
        from ma9_agent.gauntlet_controls import reward_continue
        rows = [dict(text=t,confidence=.98,box=[x,y,100,30]) for t,x,y in
                [("每日挑战奖励",540,160),("15/22",213,370),("点",590,660)]]
        frame = np.zeros((720,1280,3),np.uint8)
        self.assertEqual(observe_gauntlet_screen(rows,frame=frame).reason,"daily_rewards_display")
        self.assertIsNone(reward_continue(Sample(frame,rows,None,None)))
        rows[-1]["text"]="点击继续"
        self.assertEqual(reward_continue(Sample(frame,rows,None,None))[0],"点击继续")

    def test_professional_pack_requires_both_passive_trade_labels(self):
        from ma9_agent.gauntlet_controls import reward_continue
        rows = [dict(text=t,confidence=.98,box=[x,y,45,20]) for t,x,y in [
            ("职业",10,330),("你获得了这些奖励",530,76),("继续",1120,640),
            ("图纸",425,213),("图纸",696,211),("史诗卡牌",310,176),("史诗卡牌",594,178),
            ("交易价格：",316,492),("交易价格：",593,488)]]
        frame = np.zeros((720,1280,3),np.uint8)
        def read(items):
            return reward_continue(Sample(frame,items,None,None))
        self.assertEqual(read(rows)[0],"继续")
        self.assertIsNone(read(rows[:-1]))
        self.assertIsNone(read(rows+[dict(text="兑换",confidence=.9,box=[610,400,80,30])]))

    def test_career_pack_with_one_duplicate_needs_other_card_progress(self):
        from ma9_agent.gauntlet_controls import reward_continue
        frame = np.zeros((720,1280,3),np.uint8)
        def tag(text,x,y,confidence=.99):
            return dict(text=text,box=[x-25,y-10,50,20],confidence=confidence)
        rows = [tag("职业",70,360), tag("你获得了这些奖励",640,90), tag("继续",1150,660),
                tag("图纸",438,221), tag("图纸",724,223), tag("史诗卡牌",358,192),
                tag("史诗卡牌",640,192), tag("交易价格：",358,502)]
        def read(extra):
            return reward_continue(Sample(frame,rows+extra,None,None))
        progress = tag("45/48",650,516)
        self.assertEqual(read([progress]), ("继续",(1150,660)))
        # Either card can be the duplicate. A pair of incomplete cars has no trade label.
        for right in (progress,tag("交易价格：",640,502)):
            other = rows[:-1]+[tag("1/20",358,516),right]
            self.assertEqual(reward_continue(Sample(frame,other,None,None)), ("继续",(1150,660)))
            for unsafe in (tag("确认",640,400),tag("出售",650,340),tag("1/20",358,516)):
                self.assertIsNone(reward_continue(Sample(frame,other+[unsafe],None,None)))
        for bad in ([],[tag("45/48",358,516)], [tag("48/45",650,516)], [tag("45/48",650,516,.3)],
                    [tag("45/48",650,410)], [progress,progress], [progress,tag("兑换",800,360)],
                    [progress,tag("领取",960,641)]):
            self.assertIsNone(read(bad))

    def test_completed_reward_survives_lobby_without_counter(self):
        from unittest.mock import patch
        from ma9_agent.gauntlet_daily_fsm import GauntletDailyPolicy, run_gauntlet_daily_loop
        def row(t,x,y):
            return dict(text=t,box=[x,y,60,22],confidence=.99)
        reward = [row("每日挑战奖励",560,155),row("23/22",210,376),row("点击继续",600,660)]
        lobby = [row("对决",290,130),row("防御",790,660),row("挑战",1090,660),row("0/5",830,110)]
        policy = GauntletDailyPolicy(mode="sandbag_daily",allow_start_race=True,daily_blue_tickets=True)
        frame = np.zeros((720,1280,3),np.uint8)
        for pages, expected, taps in [([reward]*3, "daily_gloves_target_reached:23/22",1),
                                      ([], "zero_tickets_progress_unverified",0)]:
            queue = iter(pages)
            with (TemporaryDirectory() as folder, patch("ma9_agent.gauntlet_guard.click",return_value=True) as click,
                  patch("ma9_agent.gauntlet_guard.stopping",return_value=False),
                  patch("ma9_agent.gauntlet_guard.cancellable_sleep",return_value=lambda x:None),
                  patch("ma9_agent.gauntlet_budget.season_buffer",return_value=False)):
                result = run_gauntlet_daily_loop(None,policy,budget_root=Path(folder),evidence_dir=None,
                    capture_fn=lambda _:frame,ocr_fn=lambda *args:next(queue,lobby))
                self.assertEqual(result.stop_reason,expected)
                self.assertEqual(click.call_count,taps)

    def test_purchase_progress_must_be_visible_unique_and_below_goal(self):
        from ma9_agent.gauntlet_tickets import ticket_progress
        def read(*labels):
            rows = [dict(text=t,confidence=.99,box=[130,650,70,24]) for t in labels]
            return ticket_progress(Sample(None,rows,None,None))
        self.assertEqual(read("21/22"),21)
        for labels in [(),("22/22",),("23/22",),("1/22","23/22"),("I/22",)]:
            with self.assertRaises(Halt):
                read(*labels)
