"""Opponent-card rereads must never grant a tap on spend evidence."""
import unittest
from unittest.mock import Mock

from gauntlet_replay import profile, word
from ma9_agent.gauntlet_controls import _new_board, recheck_profile_art
from ma9_agent.gauntlet_daily_fsm import GauntletScreenState, card_profile, observe_gauntlet_screen
from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample, reject_risk


def observe(sample):
    return observe_gauntlet_screen(sample.words, frame=sample.frame)


def make_sample(*, blue=False, score="4500S", extra=()):
    frame, rows = profile().render(1)
    rows[1] = word(score, (110,451,84,26))
    rows.extend([word("用户ID", (453,184,82,31)), *extra])
    if blue:
        frame[515:530,820:841] = (205,60,45)
    return Sample(frame, rows, None, None)


class StaticProfileTest(unittest.TestCase):
    def test_clipboard_requires_two_new_frames_without_any_price_or_change(self):
        frame = make_sample().frame
        base = [word("自动选车"), word("挑战"), word("VS")]
        weak = [*base, word("£", (416, 5, 18, 20), .11)]
        context = Mock()
        context.tasker.stopping = False
        for pages, ok in (([weak, base, weak, base, base], True), ([weak, base, []], False),
                          ([weak, base, [*base, word("￥40")]], False), ([weak] * 9, False)):
            ocr = Mock(side_effect=pages)
            io = DailyGuard(context, lambda _: frame, ocr, lambda _:None, None)
            io.tap = Mock()
            if ok:
                self.assertEqual(io.read("lineup").words, base)
            else:
                with self.assertRaises(Halt):
                    io.read("lineup")
            self.assertEqual(ocr.call_count, len(pages))
            io.tap.assert_not_called()

    def test_needs_consecutive_clear_frames(self):
        initial, clean = make_sample(blue=True), make_sample()
        self.assertEqual(observe(initial).reason, "popup:forbidden_purchase")
        io = Mock()
        io.read.side_effect = [initial, clean, initial, clean, clean]
        sample, page = recheck_profile_art(io, initial, observe(initial), observe)
        self.assertIs(sample, clean)
        self.assertIs(page.screen, GauntletScreenState.OPPONENT_INFO_MODAL)
        self.assertEqual(io.read.call_count, 5)
        io.tap.assert_not_called()

    def test_persistent_blue_or_changed_profile_stops(self):
        initial = make_sample(blue=True)
        for fresh in (initial, make_sample(score="4500A"), make_sample(score="4501S"),
                      make_sample(extra=[word("购买", confidence=.2)])):
            io = Mock()
            io.read.return_value = fresh
            with self.assertRaises(Halt):
                recheck_profile_art(io, initial, observe(initial), observe)
            self.assertLessEqual(io.read.call_count, 8)
            io.tap.assert_not_called()

    def test_price_is_never_a_glint(self):
        sample = make_sample(blue=True, extra=[word("购买"), word("40", (740,520,40,30))])
        io = Mock()
        with self.assertRaises(Halt):
            fresh, page = recheck_profile_art(io, sample, observe(sample), observe)
            reject_risk(fresh, popup=page.popup)
        io.read.assert_not_called()
        io.tap.assert_not_called()

    def test_visible_balances_must_remain_the_same_during_static_review(self):
        from dataclasses import replace
        initial = make_sample(blue=True)
        clean = replace(make_sample(), blue=100, coins=800)
        for changed in (replace(clean, blue=99), replace(clean, coins=790), make_sample()):
            io = Mock()
            io.read.side_effect = [clean, changed]
            with self.assertRaisesRegex(Halt, "modal_close_changed"):
                recheck_profile_art(io, initial, observe(initial), observe)
            self.assertEqual(io.read.call_count, 2)
            io.tap.assert_not_called()

    def test_boxed_grade_needs_matching_score_and_letter_at_both_scales(self):
        sample = make_sample(extra=[word("X",(1149,132,33,32))])
        sample.words[4] = word("3,615",(757,444,101,39),.89)
        sample.words.append(word("同A",(842,447,44,33),.62))
        def crop(k,score="3,615",grade="A"):
            return [word(score,(1*k,2*k,69*k,32*k)),
                    word(grade,(82*k,2*k,29*k,33*k))]
        for second in (crop(4), crop(4,grade="B"), crop(4,score="3,616"),crop(4)+[word("支付")], []):
            io = Mock()
            io.ocr_fn.side_effect = [crop(3),second]
            rows = DailyGuard.profile_labels(io,sample.frame,sample.words)
            verified = [r for r in rows if r.get("source")=="two_scale_profile_grade"]
            self.assertEqual([r["text"] for r in verified],["A"] if second==crop(4) else [])
            self.assertEqual(sample.words[-1]["text"],"同A")
            io.tap.assert_not_called()
        io = Mock()
        rows = [*sample.words,word("购买",confidence=.05)]
        self.assertIs(DailyGuard.profile_labels(io,sample.frame,rows),rows)
        io.ocr_fn.assert_not_called()

    def test_merged_square_does_not_guess_a_grade_from_rank(self):
        sample = make_sample(extra=[word("X", (1149,132,33,32))])
        sample.words[1] = word("1,243□", (101,444,132,37), .852)

        def enlarged(k, grade="D", value="1,243", conf=.99):
            return [word(value, (8*k, 1*k, 65*k, 29*k)),
                    word(grade, (82*k, 2*k, 27*k, 29*k), conf)]

        for second in (enlarged(4), enlarged(4, grade="A"), enlarged(4, value="1,245"),
                       enlarged(4, conf=.87), enlarged(4, grade="□"), enlarged(4)+[word("￥")], []):
            io = Mock()
            io.ocr_fn.side_effect = [enlarged(3), second]
            rows = DailyGuard.profile_labels(io, sample.frame, sample.words)
            self.assertEqual(rows[1]["text"], "1,243D" if second == enlarged(4) else "1,243□")
            self.assertEqual(sample.words[1]["text"], "1,243□")
            io.tap.assert_not_called()

    def test_invalid_fifth_digit_and_faint_square_require_independent_glyphs(self):
        def plaque(k):
            return [word("1,976", (8*k, k, 65*k, 29*k)), word("D", (82*k, 2*k, 26*k, 28*k))]

        def glyph(k, label="D", conf=.99):
            return [word(label, (5*k, 3*k, 20*k, 26*k), conf)]

        for label, score in (("1,9760", .82), ("1,976□", .79), ("1,9760", .98),
                             ("1,9761", .82), ("19760", .82), ("1,976A", .82)):
            sample = make_sample(extra=[word("X", (1149,132,33,32))])
            sample.words[1] = word(label, (101,444,132,37), score)
            for last in (glyph(4), glyph(4, "A"), glyph(4, "D", .87), glyph(4)+[word("¥")], []):
                io = Mock()
                io.ocr_fn.side_effect = [plaque(3), glyph(3), plaque(4), last]
                rows = DailyGuard.profile_labels(io, sample.frame, sample.words)
                good = label in ("1,9760", "1,976□") and score < .9 and last == glyph(4)
                self.assertEqual(rows[1]["text"], "1,976D" if good else label)
                self.assertEqual(sample.words[1]["text"], label)
                io.tap.assert_not_called()

    def test_short_score_and_x_require_independent_reads(self):
        def plaque(factor, grade="D"):
            return [word("782", (5*factor,0,40*factor,30*factor)),
                    word(grade, (60*factor,0,24*factor,30*factor))]

        def close(factor):
            return [word("X", (20*factor,15*factor,35*factor,35*factor))]

        sample = make_sample()
        sample.words[2] = word("782", (318,443,114,38))
        for second in ("C", "D"):
            io = Mock()
            io.ocr_fn.side_effect = [plaque(2), plaque(4, second), close(3), close(4)]
            rows = DailyGuard.profile_labels(io, sample.frame, sample.words)
            card = card_profile(rows, sample.frame, rows)
            if second == "C":
                self.assertIsNone(card)
                self.assertFalse(any(r["text"] == "X" for r in rows))
            else:
                self.assertEqual((card.ranks[1], card.grades[1]), (782, "D"))
                self.assertEqual(rows[-1]["source"], "two_scale_profile_close")
            io.tap.assert_not_called()
        io = Mock()
        sample.words.append(word("￥", confidence=.1))
        self.assertIs(DailyGuard.profile_labels(io, sample.frame, sample.words), sample.words)
        io.ocr_fn.assert_not_called()

    def test_partial_gp_needs_both_badge_and_exact_digits(self):
        def parts(k, badge="GP", digits="4,200"):
            return [word(badge, (48*k,10*k,20*k,18*k)), word(digits, (69*k,10*k,54*k,18*k))]
        sample = make_sample(extra=[word("G4,200", (278,225,90,29)), word("X", (1149,132,33,32))])
        for second in (parts(4), parts(4, "G"), parts(4, digits="4,205"), parts(4)+[word("购买")]):
            io = Mock()
            io.ocr_fn.side_effect = [parts(3), second]
            rows = DailyGuard.profile_labels(io, sample.frame, sample.words)
            self.assertEqual(rows[-2]["text"], "GP4,200" if second == parts(4) else "G4,200")
            io.tap.assert_not_called()

    def test_refresh_at_price_cap_still_requires_two_changed_names(self):
        def label(text, k=1, confidence=.99):
            return word(text, (k*90,k*15,k*68,k*20), confidence)
        before = make_sample(extra=[word("one", (550,330,90,26)),
                                    word("two", (956,329,77,32), .89)])
        fresh = make_sample(extra=[word("three", (550,330,90,26)),
                                   word("four", (970,329,62,32))])
        self.assertFalse(_new_board(before, fresh))
        for second in ([label("two",4)], [label("five",4)], [label("two",4,.89)], []):
            io = Mock()
            io.ocr_fn.side_effect = [[label("two",3)], second]
            self.assertEqual(_new_board(before, fresh, io), second==[label("two",4)])
            io.tap.assert_not_called()
        io = Mock()
        io.ocr_fn.side_effect = [[label("two",3)], [label("two",4)]]
        fresh.words[-1]["text"] = "two"
        self.assertFalse(_new_board(before, fresh, io))

    def test_spaced_opponent_name_is_one_change_only_with_two_matching_reads(self):
        def parts(k):
            return [word("测试战队", (k*35,k*12,k*125,k*27)),
                    word("XX", (k*181,k*13,k*31,k*27))]
        def joined(text="测试战队XX", confidence=.99, left=35):
            return [word(text, (left*3,36,177*3,81), confidence)]
        original = make_sample(extra=[word("测试战队", (103,332,125,27)),
                                      word("XX", (249,333,31,27)),
                                      word("原名", (558,330,80,26))])
        fresh = make_sample(extra=[word("其他", (150,331,84,27)), word("新名", (558,330,80,26))])
        self.assertFalse(_new_board(original, fresh))
        for rows in (joined(), parts(3), joined("测试战队XY"), joined(confidence=.76),
                     joined(left=46), joined()+[word("确认")], joined("￥"), []):
            io = Mock()
            io.ocr_fn.side_effect = [parts(2), rows]
            self.assertEqual(_new_board(original, fresh, io), rows in (joined(), parts(3)))
            io.tap.assert_not_called()
        for idx, value in ((-1, "原名"), (-2, "测试战队XX")):
            io = Mock()
            io.ocr_fn.side_effect = [parts(2), joined()]
            changed = list(fresh.words)
            changed[idx] = dict(changed[idx], text=value)
            self.assertFalse(_new_board(original, Sample(fresh.frame, changed, None, None), io))

    def test_merged_ice_caption_needs_three_exact_pairs_and_no_known_conflict(self):
        source = word("冰水", (93,218,53,38), .937)
        sample = make_sample(extra=[source])
        slot = dict(reason="missing_map", opponent_time=46.63, observed=["冰水"], boxes=[source["box"]])
        layout = dict(layout="challenge",diagnostics={"cells":[(58,171)]*5},slots=[slot])
        def pair(k, small="破冰船", score=.995):
            return [word("冰火岛", (8*k,6*k,41*k,14*k)),word(small, (10*k,21*k,39*k,14*k),score)]
        for conflict,third in ((False,pair(2)), (True,pair(2)), (False,pair(2,"另一条赛道")),
                               (False,pair(2,score=.97)), (False,[])):
            catalog = {("冰火岛","破冰船")}
            if conflict:
                catalog.add(("冰水","山谷"))
            io = Mock()
            io.ocr_fn.side_effect = [pair(3),pair(4),third]
            replaced = []
            extra = DailyGuard.missing_map_rows(io,sample,layout,catalog=catalog,replaced=replaced)
            self.assertEqual(bool(extra), not conflict and third==pair(2))
            self.assertEqual(replaced, [source] if extra else [])
            io.tap.assert_not_called()

    def test_ranked_collapse_needs_original_line_and_two_exact_pairs(self):
        tracks = [("城市",str(i)) for i in range(4)] + [("樱花港","樱花城堡")]
        for fault in ("ok","blank","different","weak","movement","title","anchor","overlap"):
            item = word("陌生地图" if fault=="different" else "樱花城堡",(1161,238,48,13))
            observed = [] if fault=="blank" else [item]
            sample = make_sample(extra=observed)
            slot = dict(slot=5,reason="missing_map",observed=[r["text"] for r in observed],
                        boxes=[r["box"] for r in observed])
            diag = dict(page_title="挑战" if fault=="title" else "防御",
                        cells=[(1134,1248)]*5,
                        anchor={} if fault=="anchor" else dict(kind="horizontal_map_header"))
            layout = dict(layout="defense_cards",diagnostics=diag,slots=[slot])
            io,replaced = Mock(),[]
            io.ocr_fn.side_effect = [[word("樱花港",(29*k,6*k,44*k,14*k)),
                word("另一赛道" if fault=="movement" and k==4 else "樱花城堡",
                     (25*k,(9 if fault=="overlap" else 21)*k,51*k,13*k),
                     .8 if fault=="weak" else .98)] for k in (3,4)]
            extra = DailyGuard.missing_map_rows(io,sample,layout,ranked_tracks=tracks,replaced=replaced)
            self.assertEqual(bool(extra), fault in ("ok","blank"))
            self.assertEqual(replaced, observed if extra else [])
            io.tap.assert_not_called()

    def test_split_track_must_agree_with_original_boxes_and_two_zoom_reads(self):
        for conflict in ("ok","height","gap","new_names","weak","missing","order"):
            words = [word("狮城", (1056,222,33,20)), word("飞驰",(1073,238,25,14)),
                     word("海岸", (1046,238,27,14))]
            if conflict == "height":
                words[1]["box"][1] += 10
            if conflict == "gap":
                words[2]["box"][0] -= 10
            if conflict == "order":
                words[2]["text"],words[1]["text"] = words[1]["text"],words[2]["text"]
            sample = make_sample(extra=words)
            slot = dict(reason="cell_text_conflict",opponent_time=42.285,
                        observed=[w["text"] for w in words],boxes=[w["box"] for w in words])
            if conflict == "missing":
                slot["boxes"].pop()
            layout = dict(layout="challenge",diagnostics={"cells":[(1020,1134)]*5},slots=[slot])
            io = Mock()
            io.ocr_fn.side_effect = [[word("狮城",(35*k,4*k,33*k,13*k)),
                word("其他赛道" if k==4 and conflict=="new_names" else "海岸飞驰",
                     (27*k,20*k,52*k,14*k), .93 if k==4 and conflict=="weak" else .99)]
                for k in (3,4)]
            replaced = []
            extra = DailyGuard.missing_map_rows(io,sample,layout,catalog={("狮城","海岸飞驰")},
                                                replaced=replaced)
            self.assertEqual(bool(extra), conflict=="ok")
            self.assertEqual(len(replaced), 3 if extra else 0)
            io.tap.assert_not_called()
