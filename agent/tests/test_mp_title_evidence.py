"""Synthetic independent list/detail observations, no device access."""
from unittest import TestCase
from types import SimpleNamespace

from ma9_agent.mp_detail_match import (exact_make_reread, list_make_candidate, rolling_title,
                                      list_glyph_hint, model_glyph_evidence)
from ma9_agent.mp_event_rewards import reward_badge_wait
from test_mp_event_runtime import word


def plate(brand, model, score="4,277"):
    return [word(brand,220,120), word(model,255,147), word(score,924,138)]


def selection(title, card):
    return dict(card=dict(vehicle_title=card, rating=4277),initial_detail_title=title,
                performance=dict(model=title,rating=4277,reason=None))


class TitleEvidenceTests(TestCase):
    def test_short_model_needs_both_lines_the_card_and_a_matching_score(self):
        from test_mp_event_runtime import details
        from ma9_agent.mp_detail_match import _verify_detail
        f, original = details()
        base = [w for w in original if w["text"] not in ("ZENVO","AURORA AGIL","4,393")]
        sel = selection("APOLLO IE","APOLLO IE")
        sel["detail"] = dict(touchdrive_on=True,fuel_cur=4,fuel_max=4)
        for brand,model,score,ok in (("APOLLO","IE","4,277",True),("APOLLO","I","4,277",False),
                                      ("APOLLO","IE","4,276",False),("OTHER","IE","4,277",False)):
            _, proof = _verify_detail(f, base+plate(brand,model,score), sel)
            self.assertIs(proof["model_and_rating_match"],ok)
        sel["performance"]["model"] = "APOLLO IE SE"
        self.assertFalse(_verify_detail(f,base+plate("APOLLO","IE"),sel)[1]["model_and_rating_match"])

    def test_independent_english_model_line_needs_exact_unique_catalog_and_score(self):
        import numpy as np
        from ma9_agent.mp_detail_match import checked_list_title
        from ma9_agent.vehicle_screen import card_roi
        title="EXAMPLE Q77 ULTIMATE"
        catalog=[(title,4500,6)]
        sel=selection(title,"EXAMPLE Q77 UItimate")
        sel["performance"]["max_rank"]=4500
        for h,card_h in ((720,227),(802,236)):
            f=np.full((h,1280,3),255,np.uint8)
            box=(120,215,2*card_h,card_h)
            sel["card"].update(box=box,fully_visible=True)
            x,y,w,hh=card_roi(box,322,149,94,13)
            f[y:y+hh,x:x+w]=26
            def read(frame,roi):
                self.assertIs(frame,f)
                self.assertTrue(x-8<roi[0]<x and y-5<roi[1]<=y)
                return [word("Q77 Ultimate",0,0,.96)]
            self.assertEqual(checked_list_title(f,sel,catalog,read),title)
            for changed in (dict(fully_visible=False),dict(rating=3000),dict(vehicle_title="EXAMPLE Q78 UItimate")):
                self.assertIsNone(checked_list_title(f,dict(sel,card=dict(sel["card"],**changed)),catalog,read))
            self.assertIsNone(checked_list_title(f,sel,catalog+[(title+" SE",4700,6)],read))
            for text,confidence in (("Q77 UItimate",.99),("Q77 Ultimate",.89),("Q78 Ultimate",.99)):
                self.assertIsNone(checked_list_title(f,sel,catalog,lambda *_:[word(text,0,0,confidence)]))

    def test_repeated_full_title_can_rebuild_a_missed_initial_glyph_proof(self):
        from ma9_agent.mp_detail_match import repeated_model_proof
        title = "EXAMPLE Q77 ULTIMATE"
        catalog = [(title, 4500, 6)]
        sel = selection(title, "EXAMPLE Q77 UItimate")
        sel["card"]["fully_visible"] = True
        sel["performance"]["max_rank"] = 4500
        rows = plate("EXAMPLE", "Q77 Ultimate")
        def proof(sample, pending, *, cars=catalog, chosen=sel):
            detail = dict(rating=4277, model_and_rating_match=False)
            decision = repeated_model_proof(sample, chosen, cars, detail, previous=pending)
            self.assertEqual(detail["model_and_rating_match"],decision[0])
            return decision
        self.assertEqual(proof(rows, False), (False,True))
        self.assertEqual(proof(rows, True), (True,False))
        for sample in (plate("EXAMPLE","Q77 Ultimate","4,278"),plate("EXAMPLE","Q77 Ultimate SE"),
                       rows+[word("E88",104,185)],rows+[word("4,299",910,132,.05)],
                       [rows[0],dict(rows[1],confidence=.91),rows[2]]):
            self.assertEqual(proof(sample, True), (False,False))
        self.assertEqual(proof(rows,True,cars=catalog+[(title+" SE",4600,6)]), (False,False))
        self.assertEqual(proof(rows,True,chosen=dict(sel,card=dict(sel["card"],fully_visible=False))),
                         (False,False))

    def test_edge_make_needs_complete_unique_model_and_independent_rating(self):
        from ma9_agent.mp_detail_match import clipped_make_proof
        sel = selection("EXAMPLE Q72", "Z Q72")
        sel["card"]["fully_visible"] = False
        catalog = [("EXAMPLE Q72",4600,6),("EXAMPLE Q72 SPORT",4610,6)]
        rows = plate("EXAMPLE", "Q72")
        self.assertTrue(clipped_make_proof(rows,sel,catalog))
        for changed in (plate("OTHER","Q72"), plate("EXAMPLE","Q72 SPORT"),
                        plate("EXAMPLE","Q72","4,278"),[rows[0],dict(rows[1],confidence=.8),rows[2]]):
            self.assertFalse(clipped_make_proof(changed,sel,catalog))
        self.assertFalse(clipped_make_proof(rows,sel,catalog+[("OTHER Q72",4700,6)]))
        for change in (dict(fully_visible=True),dict(rating=None),dict(vehicle_title="Z Q7")):
            self.assertFalse(clipped_make_proof(rows,dict(sel,card=dict(sel["card"],**change)),catalog))

    def test_split_score_cannot_infer_digits_or_ignore_extra_numbers(self):
        from ma9_agent.mp_detail_match import split_score_read, Nameplate
        sel = selection("EXAMPLE Q72", "EXAMPLE Q72")
        a,b,c = [dict(text=t,box=box,confidence=.99) for t,box in (
            ("4.",[952,128,24,22]), (".2",[968,128,29,25]), ("277",[988,124,44,30]))]
        self.assertEqual(Nameplate.read(split_score_read([c,b,a],sel)).rating,4277)
        self.assertEqual(c["text"],"277")
        for rows in ([c], [a,c], [dict(a,text="3."),b,c], [a,dict(b,text=".3"),c],
                     [a,b,dict(c,text="277/4277")], [a,b,c,word("4277",920,138)],
                     [dict(a,confidence=.5),b,c], [a,dict(b,box=[968,112,29,25]),c]):
            self.assertIsNone(split_score_read(rows,sel))


    def test_detail_and_list_can_disagree_on_one_embedded_glyph(self):
        title = "HYUNDAI N VISION 74"
        catalog = [(title,4579,6)]
        for card, model in (("N VISION 74","N VISI0N 74"), ("HYUNDAI N VISI0N 74","N VISION 74")):
            sel = selection(title,card)
            sel["initial_detail_title"] = "HYUNDAI " + model
            rows = plate("HYUNDAI",model)
            self.assertTrue(model_glyph_evidence(rows,sel,catalog))
            for alternate in ("LEGO "+title,title+" SE","ANOTHER N VISI0N 74"):
                self.assertFalse(model_glyph_evidence(rows,sel,catalog+[(alternate,4600,6)]))
            for bad in (plate("HYUNDAI",model,"277"),plate("HYUNDAI",model,"4,278"),
                        plate("OTHER",model),plate("HYUNDAI",model+" SE"),
                        rows+[word("N VISION 75",101,184)],rows+[word("4,278",950,141)],
                        [rows[0],dict(rows[1],confidence=.6),rows[2]]):
                self.assertFalse(model_glyph_evidence(bad,sel,catalog))
            self.assertFalse(model_glyph_evidence(rows,dict(sel,initial_detail_title=""),catalog))

    def test_mixed_case_list_stem_requires_exact_full_detail_and_unique_rank(self):
        title = "EXAMPLE Q77 ULTIMATE"
        catalog = [(title, 4500, 6)]
        sel = selection(title, "EXAMPLE Q77 UItimate")
        sel["card"]["fully_visible"] = True
        sel["performance"]["max_rank"] = 4500
        rows = plate("EXAMPLE", "Q77 Ultimate")
        self.assertTrue(model_glyph_evidence(rows, sel, catalog))
        self.assertIsNone(list_glyph_hint(sel["card"]["vehicle_title"], catalog))
        for name in ("OTHER Q77 ULTIMATE", title+" SE", "EXAMPLE Q77 UITIMATE"):
            self.assertFalse(model_glyph_evidence(rows, sel, catalog+[(name,4500,6)]))
        for change in (dict(fully_visible=False), dict(rating=4276),
                       dict(vehicle_title="OTHER Q77 UItimate"), dict(vehicle_title="EXAMPLE Q77 UltimatI"),
                       dict(vehicle_title="EXAMPLE Q7I UItimate"), dict(vehicle_title="EXAMPLE Q77 Uitimate")):
            self.assertFalse(model_glyph_evidence(rows, dict(sel,card=dict(sel["card"],**change)), catalog))
        for bad in (plate("OTHER","Q77 Ultimate"), plate("EXAMPLE","Q77 ULTIMATE"),
                    plate("EXAMPLE","Q77 UItimate"), plate("EXAMPLE","Q77 Ultimate","4,279"),
                    [rows[0],dict(rows[1],confidence=.92),rows[2]], rows+[word("Q77 SE",100,185)]):
            self.assertFalse(model_glyph_evidence(bad, sel, catalog))
        self.assertFalse(model_glyph_evidence(rows, sel, [(title,4499,6)]))
        self.assertFalse(model_glyph_evidence(rows, dict(sel, initial_detail_title=""), catalog))

    def test_internal_zero_never_normalizes_numbers_or_ambiguous_variants(self):
        title = "EXAMPLE MOTORSPORT 100"
        catalog = [(title,4500,6)]
        self.assertEqual(list_glyph_hint("M0TORSPORT 100",catalog),title)
        self.assertIsNone(list_glyph_hint("M0TORSPORT 100",catalog+[(title+" SE",4700,6)]))
        for raw in ("M0T0RSPORT 100","MOTORSPORT 1O0","MOTORSPORT 10O","OTHER M0TORSPORT 100",
                    "M0TORSPORT","MOTORSPORT 100"):
            self.assertIsNone(list_glyph_hint(raw,catalog))
        # A real catalogue zero stays a zero, even if a label displays the letter.
        self.assertEqual(list_glyph_hint("MOTORSPORT 100",[("EXAMPLE M0TORSPORT 100",4500,6)]),
                         "EXAMPLE M0TORSPORT 100")

    def test_make_zero_only_on_card_with_exact_model_and_current_score(self):
        title = "MOTOR R90"
        sel = selection(title,"M0TOR R90")
        catalog = [(title,4600,6),("MOTOR R90 SE",4800,6)]
        rows = plate("MOTOR","R90")
        self.assertTrue(exact_make_reread(rows,sel,catalog))
        for card in ("M0T0R R90","MOTOR R9O","M0TOR R9O","M0TOR R90 SE","M0TOR"):
            self.assertFalse(list_make_candidate(card,title,catalog))
        for change in (plate("M0TOR","R90"),plate("MOTOR","R90 SE"),plate("MOTOR","R90","277"),
                       plate("MOTOR","R90","4,278"),rows+[word("4,270",930,145)],
                       [dict(rows[0],confidence=.6),*rows[1:]]):
            self.assertFalse(exact_make_reread(change,sel,catalog))
        self.assertFalse(exact_make_reread(rows,dict(sel,initial_detail_title="MOTOR R9O"),catalog))
        self.assertFalse(exact_make_reread(rows,sel,catalog+[("M0TOR R90",4600,6)]))

    def test_overlap_ignores_only_bad_edge_without_counting_it(self):
        title="W MOTORS LYKAN HYPERSPORT NEON EDITION"
        sel=selection(title,"MOTORS LYKAN HYPERSPORT NEON EDITION")
        catalog=[(title,4636,6),("W MOTORS LYKAN HYPERSPORT",4500,6)]
        cover=[]
        for part in ("LYKAN HYPERSPOR","YKAN HYPERSPORT","KAN HYPERSPORT N","HYPERSPORT NEON"):
            self.assertFalse(rolling_title(plate("W MOTORS",part),sel,catalog,cover))
        self.assertEqual(cover,["W MOTORS",0,19,4])
        self.assertFalse(rolling_title(plate("W MOTORS","RSPORT NEON EDITIC"),sel,catalog,cover))
        self.assertEqual(cover,["W MOTORS",0,19,4])
        self.assertTrue(rolling_title(plate("W MOTORS","T NEON EDITION"),sel,catalog,cover))
        wrap=plate("W MOTORS","NEDITION")+[word("LYKA",370,147)]
        self.assertTrue(rolling_title(wrap,sel,catalog,cover))
        self.assertFalse(rolling_title(wrap,sel,catalog,[]))
        for invalid in (plate("W MOTORS","T NEON EDITION","4,278"),plate("MOTORS","HYPERSPORT NEON"),
                        plate("W MOTORS","HYPERSPORT BLUE"),wrap[:-1]+[word("LYKB",370,147)]):
            trace=cover.copy()
            self.assertFalse(rolling_title(invalid,sel,catalog,trace))
            self.assertEqual(trace,[])
        for card in ("OTHER LYKAN HYPERSPORT NEON EDITION","MOTORS LYKAN HYPERSPORT"):
            self.assertFalse(rolling_title(wrap,selection(title,card),catalog,cover.copy()))
        self.assertFalse(rolling_title(wrap,sel,catalog+[("LEGO "+title,4500,6)],cover.copy()))

    def test_reward_crest_can_only_request_another_observation(self):
        popup=SimpleNamespace(reason="unverified_spend")
        rows=[word("比赛奖励",340,76),word("总金币",137,510),word("名人堂每日经验上限",1000,140),
              word("观看广告",1070,520),word("错失机会",1060,650)]
        crest=dict(text="£",confidence=.105,box=[970,72,39,39])
        self.assertTrue(reward_badge_wait(rows+[crest],popup))
        for cue in ("付费确认","购买","其他设备登录","点券","预算 ¥6","取消","充值","6元"):
            self.assertFalse(reward_badge_wait(rows+[crest,word(cue,670,366,.2)],popup))
        for change in ([dict(crest,confidence=.5)],[dict(crest,box=[930,600,39,39])],
                       [crest,word("60",1035,80)],[]):
            self.assertFalse(reward_badge_wait(rows+change,popup))
