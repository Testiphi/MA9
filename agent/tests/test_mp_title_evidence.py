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
    def test_small_card_needs_two_precise_reads_and_the_complete_plate(self):
        import numpy as np
        from ma9_agent.mp_detail_match import miniature_model
        title = "ASTON MARTIN VALHALLA CONCEPT CAR"
        sel = selection(title, title)
        sel["card"].update(fully_visible=True)
        sel["performance"].update(max_rank=4515)
        catalog = [(title,4515,6)]
        for h in (720,802):
            frame = np.zeros((h,1280,3),np.uint8)
            dy = round((h-720)/6)
            words = [word("ASTON MARTIN",221,120+dy),word("VALHALLA CONCE",270,148+dy),
                     word("4,277/4,515",920,140+dy)]
            def proof(wide="LMELLA CONCEPT CAE", wide_score=.82, inner="ALLA CONCEPT CAR",
                      narrow="ALLA CONCEPT CAR", score=.91, ranks=catalog):
                def line(roi):
                    text, confidence = {156:("VALHALLA CONCE",.98),88:(wide,wide_score),
                                        94:(inner,.91),93:(narrow,score)}[roi[0]]
                    return [dict(text=text, confidence=confidence, box=roi)]
                return miniature_model(frame, words, sel, ranks, line)
            self.assertEqual(proof(),title)
            for bad in (dict(wide="LMELLA CONCERT CAE"),dict(wide="购买"),dict(wide_score=.90),
                        dict(score=.899),dict(narrow="ALLA CONCEPT CAT"),dict(inner="ALLA CONCEPT CAT"),
                        dict(ranks=catalog+[("OTHER ALLA CONCEPT CAR",4515,6)])):
                self.assertIsNone(proof(**bad),bad)

    def test_low_confidence_marquee_edge_never_contributes_letters(self):
        import numpy as np
        title = "ASTON MARTIN VALHALLA CONCEPT CAR"
        sel = selection(title, title)
        catalog = [(title, 4515, 6)]
        for height in (720, 802):
            frame = np.zeros((height, 1280, 3), np.uint8)
            dy = round((height-720)/6)
            def observe(trace, text, score=.97, make="ASTON MARTIN", rating="4,277", ranks=catalog):
                words = [word(make, 220, 120+dy), dict(word(text, 265, 147+dy), confidence=score),
                         word(rating, 924, 138+dy)]
                return rolling_title(words, sel, ranks, trace, frame=frame)

            cover = []
            self.assertFalse(observe(cover, "VALHALLA CONCEPT"))
            original = cover.copy()
            self.assertTrue(original)
            for text in ("LHALLA CONCEPT CI", "HALLA CONCEPT CAF",
                         "LHALLA CONCEPT CA", "ALLA CONCEPT CAR"):
                self.assertFalse(observe(cover, text, .86))
                self.assertEqual(cover, original)
                empty = []
                self.assertFalse(observe(empty, text, .86))
                self.assertEqual(empty, [])
            for kw in (dict(score=.849), dict(rating="4,278"), dict(make="OTHER"),
                       dict(ranks=catalog+[("OTHER ALLA CONCEPT CAR", 4512, 6)])):
                trace = original.copy()
                self.assertFalse(observe(trace, "ALLA CONCEPT CAR", **dict({"score": .86}, **kw)))
                self.assertFalse(trace)
            for kw in (dict(score=.84), dict(rating="4,278"), dict(make="OTHER"),
                       dict(ranks=catalog+[("OTHER HALLA CONCEPT CAF", 4512, 6)])):
                trace = original.copy()
                self.assertFalse(observe(trace, "HALLA CONCEPT CAF", **dict({"score": .86}, **kw)))
                self.assertFalse(trace)
            self.assertTrue(observe(cover, "ALLA CONCEPT CAR"))
            self.assertTrue(observe(cover, "LA CONCEPT CAR"))
            self.assertFalse(observe(cover, "LA CONCEPT CAR", .86))
            self.assertFalse(cover)

    def test_marquee_and_miniature_must_cover_one_exact_list_model_and_both_scores(self):
        import numpy as np
        from ma9_agent.mp_detail_match import miniature_model
        title = "TOYOTA GR SUPER SPORT CONCEPT"
        sel = selection(title, title)
        sel["card"].update(rating=4040, fully_visible=True)
        sel["performance"].update(rating=4040, max_rank=4076)
        catalog = [(title, 4076, 5)]
        for height in (720, 802):
            frame = np.zeros((height, 1280, 3), np.uint8)
            dy = (height-720+3)//6
            labels = [word("TOYOTA", 216, 120+dy),
                      dict(word("GR SUPER SPORT C", 290, 147+dy), confidence=.897),
                      word("4,040/4,076", 939, 140+dy)]

            def read(rows=labels, data=sel, ranks=catalog, head="GR SUPER SPORT C", tail="SUPER SPORT CONCEPT",
                     score=.91, shift=0):
                def line(roi):
                    x, y, w, h = roi
                    if x == 156:
                        return [dict(text=head, confidence=.97, box=roi)]
                    return [dict(text=tail, confidence=score, box=(x+shift, y, w, h))]
                return miniature_model(frame, rows, data, ranks, line)

            self.assertEqual(read(), title)
            for fault in (dict(head="GR SUPER SPORT CO"), dict(tail="SUPER SPORT CONCEPI"),
                          dict(tail="SPORT CONCEPT"), dict(tail="购买"), dict(score=.89), dict(shift=2),
                          dict(ranks=catalog+[("OTHER SUPER SPORT CONCEPT", 4050, 5)]),
                          dict(data=dict(sel, card=dict(sel["card"], fully_visible=False)))):
                self.assertIsNone(read(**fault), fault)
            for fault in (labels[:-1]+[word("4,040/4,077", 929, 145+dy)],
                          labels+[word("4,039", 920, 135+dy)],
                          labels+[word("OTHER", 100, 184+dy)],
                          [word("OTHER", 220, 120+dy)]+labels[1:]):
                self.assertIsNone(read(fault))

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

    def test_marquee_suffix_cannot_impersonate_a_complete_model(self):
        from test_mp_event_runtime import details
        from ma9_agent.mp_detail_match import _verify_detail
        f, original = details()
        base = [w for w in original if w["text"] not in ("ZENVO","AURORA AGIL","4,393")]
        title = "ASTON MARTIN VALHALLA CONCEPT CAR"
        sel = selection(title,title)
        sel["detail"] = dict(touchdrive_on=True,fuel_cur=4,fuel_max=4)
        for text, ok in (("CONCEPT CAR",False),("VALHALLA CONCEPT CAR",True)):
            _, detail = _verify_detail(f,base+plate("ASTON MARTIN",text),sel)
            self.assertIs(detail["model_and_rating_match"],ok)
        for raw in ("MARTIN VALHALLA CONCEPT CAR", "VALHALLA CONCEPT CAR", "CONCEPT CAR"):
            sel["card"]["vehicle_title"] = raw
            for noise in ([], [word("Ω",401,147,.46)]):
                _, detail = _verify_detail(f,base+plate("ASTON MARTIN","CONCEPT CAR")+noise,sel)
                self.assertFalse(detail["model_and_rating_match"])
        sel["card"]["vehicle_title"] = "MARTIN VALHALLA CONCEPT CAR"
        _, detail = _verify_detail(f,base+plate("ASTON MARTIN","VALHALLA CONCEPT CAR"),sel)
        self.assertTrue(detail["model_and_rating_match"])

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

    def test_exact_list_and_two_printed_detail_names_resolve_only_an_embedded_zero(self):
        import numpy as np
        from ma9_agent.mp_detail_match import repeated_model_proof
        title = "HYUNDAI N VISION 74"
        catalog = [(title,4579,6)]
        sel = selection(title, title)
        sel["card"]["fully_visible"] = True
        sel["performance"]["max_rank"] = 4579
        sel["initial_detail_title"] = "HYUNDAI N VISI0N 74"
        rows = plate("HYUNDAI", "N VISI0N 74", "4,277/4,315") + [word("N VISI0N 74",112,183)]
        frame = np.zeros((720,1280,3), np.uint8)

        def proof(sample, selected=sel, cars=catalog, initial=True):
            evidence = dict(rating=4277, model_and_rating_match=False)
            ok, pending = repeated_model_proof(sample, dict(selected, _model_seed=initial),
                                               cars, evidence, frame=frame)
            return ok and evidence["model_and_rating_match"], pending

        self.assertEqual(proof(rows, initial=False), (False,True))
        self.assertEqual(proof(rows), (True,False))
        for i, change in ((0,dict(text="ANOTHER")), (1,dict(text="N VISI0N 75")),
                          (2,dict(text="4,277/4,580")), (2,dict(text="4,278/4,315")),
                          (2,dict(confidence=.9)), (3,dict(confidence=.89)),
                          (3,dict(text="N VISI0N 75"))):
            other = list(rows)
            other[i] = dict(rows[i], **change)
            self.assertFalse(proof(other)[0])
        self.assertFalse(proof(rows[:-1])[0])
        self.assertFalse(proof(rows, cars=catalog+[(title+" SE",4600,6)])[0])
        for change in (dict(fully_visible=False), dict(vehicle_title="N VISION 74"), dict(rating=4200)):
            self.assertFalse(proof(rows, dict(sel, card=dict(sel["card"], **change)))[0])
        self.assertFalse(proof(rows, dict(sel, car_slot=1))[0])
        self.assertFalse(proof(rows, dict(sel, performance=dict(sel["performance"],rank_fallback=True)))[0])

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

    def test_moving_edges_hold_only_the_last_exact_interval(self):
        import numpy as np
        title = "W MOTORS LYKAN HYPERSPORT NEON EDITION"
        sel = selection(title, title)
        catalog = [(title, 4636, 6), ("W MOTORS LYKAN HYPERSPORT", 4500, 6)]
        for height in (720, 802):
            frame = np.zeros((height, 1280, 3), np.uint8)
            scale = height/720
            dy = round((height-720)/6)
            def observe(trace, text, head=None, *, rank="4,277", ranks=catalog, left=172, score=.98):
                rows = [word("W MOTORS", 220, 120+dy), word(rank, 924, 138+dy)]
                def line(s, x, end, confidence):
                    rows.append(dict(text=s, box=[round(x*scale), 136+dy, round((end-x)*scale), 22],
                                     confidence=confidence))
                line(text, left, 284 if head else 393, .97)
                if head:
                    line(head, 390 if len(head) == 1 else 336, 410, score)
                return rolling_title(rows, sel, ranks, trace, frame=frame)

            cover = []
            for part in ("LYKAN HYPERSPOR", "HYPERSPORT NEON", "PERSPORT NEON ED"):
                self.assertFalse(observe(cover, part))
            saved = cover.copy()
            self.assertEqual(saved[1:3], [0, 21])
            for part in ("DRT NEON EDITION", "FNEON EDITION", "EYPERSPORT NEONI"):
                self.assertFalse(observe(cover, part))
                self.assertEqual(cover, saved)
            self.assertTrue(observe(cover, "PORT NEON EDITION"))
            saved = cover.copy()
            for tail, head, score in (("NEON EDITION", "Ω", .46), ("NEON EDITION", "-", .8),
                                      ("DN EDITION", "LYK", .98),
                                      ("ION", "LYKAN HYI", .95), ("DN", "LYKAN HYPI", .94)):
                self.assertFalse(observe(cover, tail, head, score=score))
                self.assertEqual(cover, saved)
                empty = []
                self.assertFalse(observe(empty, tail, head, score=score))
                self.assertEqual(empty, [])
            self.assertTrue(observe(cover, "EDITION", "LYKAN"))
            self.assertTrue(observe(cover, "LYKAN HYPERSPOR"))
            for bad in (dict(text="DRT NEON EDITION", rank="4,278"),
                        dict(text="DRT NEON EDITION", ranks=catalog+[("OTHER DRT NEON EDITION",4300,6)]),
                        dict(text="DRT NEON EDITION", left=210), dict(text="RT NEON EDITXON"),
                        dict(text="DN EDITION", head="LYK", left=193),
                        dict(text="N EDITION", head="LZKAN"), dict(text="NEON EDIIION", head="L", score=.4),
                        dict(text="N EDITION", head="LYKAN HYPERSPORT NEON EDITION")):
                trace = saved.copy()
                self.assertFalse(observe(trace, **bad), bad)
                self.assertEqual(trace, [], bad)

    def test_reward_crest_can_only_request_another_observation(self):
        popup=SimpleNamespace(reason="unverified_spend")
        rows=[word("比赛奖励",340,76),word("总金币",137,510),word("名人堂每日经验上限",1000,140),
              word("观看广告",1070,520),word("错失机会",1060,650)]
        crest=dict(text="£",confidence=.105,box=[970,72,39,39])
        self.assertTrue(reward_badge_wait(rows+[crest],popup))
        # During fade-out the XP caption and the countdown can become a single
        # line. A wider symbol still has to fit entirely inside the badge slot.
        joined = [*rows[:2], word("名人堂每日经验上限刷新时间剩余：",964,138), *rows[3:]]
        wide = dict(text="￥",confidence=.201,box=[965,68,47,47])
        self.assertTrue(reward_badge_wait(joined+[wide],popup))
        for bad in (dict(wide,box=[949,68,47,47]), dict(wide,box=[965,68,47,26]),
                    dict(wide,box=[972,69,51,50]), dict(wide,confidence=.25)):
            self.assertFalse(reward_badge_wait(joined+[bad],popup))
        for cue in ("1", "充值", "确认", "其他设备登录", "广告", "购买", "兑换", "¥", "£40"):
            self.assertFalse(reward_badge_wait(joined+[wide,word(cue,1039,88,.01)],popup), cue)
        for cue in ("付费确认","购买","其他设备登录","点券","预算 ¥6","取消","充值","6元","登录","授权","重试","协议"):
            self.assertFalse(reward_badge_wait(rows+[crest,word(cue,670,366,.2)],popup))
        for change in ([dict(crest,confidence=.5)],[dict(crest,box=[930,600,39,39])],
                       [crest,word("60",1035,80)],[]):
            self.assertFalse(reward_badge_wait(rows+change,popup))

    def test_scrolling_pair_and_rolling_title_prove_model_and_rating_match(self):
        from ma9_agent.mp_detail_match import resolve_detail
        title = "LAMBORGHINI REVENTON ROADSTER"
        sel = selection(title, title)
        sel["card"]["rating"] = 3911
        sel["performance"]["rating"] = 3911
        catalog = [(title, 3983, 5)]
        cover = []
        head = plate("LAMBORGHINI", "REVENTÓN ROADST", "3,911")
        tail = plate("LAMBORGHINI", "VENTÓN ROADSTER", "3,911")
        self.assertFalse(rolling_title(head, sel, catalog, cover))
        self.assertEqual(cover, ["LAMBORGHINI", 0, 14, 1])
        self.assertTrue(rolling_title(tail, sel, catalog, cover))
        self.assertEqual(cover, ["LAMBORGHINI", 0, 16, 2])
        # resolve_detail via _scroll_pair must also stamp model_and_rating_match=True.
        ev1 = dict(title_match=False, model_and_rating_match=False, rating=3911,
                   play_button_text="开始", blocked_reason=None, touchdrive_on=True)
        d1 = resolve_detail("vehicle_changed", ev1, head, sel, catalog, None, 0)
        self.assertEqual(d1.wait, "identity_retry")
        self.assertIsNotNone(d1.fragment)
        ev2 = dict(ev1)
        d2 = resolve_detail("vehicle_changed", ev2, tail, sel, catalog, d1.fragment, 1)
        self.assertIsNone(d2.failure)
        self.assertTrue(ev2["title_match"])
        self.assertTrue(ev2["model_and_rating_match"])
        self.assertEqual(len(ev2["scrolling_pair"]), 2)
        # Wrapped marquee frames with 1-char entering/exiting edge sliver preserve and complete coverage.
        cover2 = []
        self.assertFalse(rolling_title(plate("LAMBORGHINI", "ENTON ROADSTER", "3,911"), sel, catalog, cover2))
        self.assertEqual(cover2, ["LAMBORGHINI", 3, 16, 1])
        wrap_tail = plate("LAMBORGHINI", "N ROADSTER", "3,911") + [word("R", 385, 147)]
        self.assertFalse(rolling_title(wrap_tail, sel, catalog, cover2))
        self.assertEqual(cover2, ["LAMBORGHINI", 3, 16, 1])
        wrap_head = plate("LAMBORGHINI", "R", "3,911") + [word("REVENTON R", 327, 147)]
        self.assertTrue(rolling_title(wrap_head, sel, catalog, cover2))
        self.assertEqual(cover2, ["LAMBORGHINI", 0, 16, 2])
        # resolve_detail respects caller's limit (e.g., rotation limit=12) past index=7.
        d7 = resolve_detail("vehicle_changed", dict(ev1), head, sel, catalog, None, 7, limit=12)
        self.assertEqual(d7.wait, "identity_retry")
        d11 = resolve_detail("vehicle_changed", dict(ev1), head, sel, catalog, None, 11, limit=12)
        self.assertIsNone(d11.wait)
        self.assertEqual(d11.failure, "vehicle_changed")

