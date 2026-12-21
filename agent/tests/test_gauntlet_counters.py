"""Both runtimes must retain weak vetoes even during a local line reread."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent.gauntlet_bo5 import result_problem
from ma9_agent.gauntlet_counters import glove_field, review_ticket_parts
from ma9_agent.gauntlet_daily_fsm import GauntletScreenState, observe_gauntlet_screen
from ma9_agent.gauntlet_progress import live_progress, recover_counter
from ma9_agent.ocr_regions import verified_lines
from ma9_agent.viewport import template_scales


def word(text, box, score=.99):
    return dict(text=text, box=list(box), confidence=score)


def reader(values):
    values = iter(values)

    def read(context, frame, roi, *, only_rec):
        if not only_rec:
            raise AssertionError("expected a direct line read")
        value = next(values)
        return value if isinstance(value, list) else [word(value, roi)]

    return SimpleNamespace(context=None, check=Mock(), ocr_fn=Mock(side_effect=read))


def glove(height=720, width=1280, scale=1.0):
    frame = np.zeros((height, width, 3), np.uint8)
    orange = (5, 132, 245)

    def box(x, y, w, h):
        return (round(width/2+(x-640)*scale), round(height/2+(y-360)*scale),
                round(w*scale), round(h*scale))

    for x, y, w, h in (box(168, 363, 46, 50), box(224, 378, 7, 19), box(240, 378, 7, 19),
                       box(255, 378, 9, 19), box(268, 378, 12, 19), box(285, 378, 12, 19)):
        frame[y:y+h, x:x+w] = orange
    x, y, w, h = box(173, 368, 35, 39)
    frame[y:y+h, x:x+w] = 0
    return frame, [word("1", box(222, 377, 18, 18)), word("1/22", box(231, 373, 71, 31))]


def ticket(height=720, width=1280, offset=0):
    frame = np.zeros((height, width, 3), np.uint8)
    dx = (width-1280)//2 + offset
    cv2.fillConvexPoly(frame, np.int32([(458+dx, 156), (471+dx, 136), (483+dx, 144),
                                       (470+dx, 164)]), (10, 135, 250))
    frame[139:162, 516+dx:530+dx] = (90, 8, 245)
    cv2.line(frame, (544+dx, 139), (536+dx, 161), (248, 248, 248), 2)
    frame[138:162, 550+dx:565+dx] = 250
    return frame, [word("5/", (513+dx, 137, 38, 26), .93), word("75", (542+dx, 138, 26, 26), .69)]


class FieldChecks(TestCase):
    def test_exact_box_confidence_and_two_distinct_crops(self):
        a, b = (110, 70, 85, 35), (108, 68, 89, 39)
        read = lambda roi: [word("６/１０", roi)]
        self.assertEqual(verified_lines(read, (a, b)), ("6/10", "6/10"))
        for fields in ((), (a,), (a, a)):
            self.assertIsNone(verified_lines(read, fields))
        for bad in ([], [word("6/10", a)], [word("6/10", b, .96)], [word("6/10", b, float("nan"))],
                    [word("6/10", b), word("7", b, .01)]):
            self.assertIsNone(verified_lines(lambda roi: read(a) if roi == a else bad, (a, b)))

    def test_suffix_confidence_never_proves_a_complete_count(self):
        frame, rows = glove()
        self.assertIsNone(live_progress(rows, frame=frame, reward=True))
        self.assertIsNone(live_progress(rows[1:], frame=frame, reward=True))
        covered = frame.copy()
        covered[360:415, 165:217] = 0
        self.assertIsNone(live_progress(rows, frame=covered, reward=True))
        for label, prefix, tail in (("11/22", "1", "1/22"), ("11/22", "1", "11/22"),
                                    ("10/22", "1", "0/22"), ("23/22", "2", "3/22")):
            io = reader([label, label])
            fragments = [dict(rows[0], text=prefix), dict(rows[1], text=tail)]
            original = word("手", (153, 349, 77, 77), .37)
            result = recover_counter(io, frame, fragments+[original], reward=True)
            self.assertEqual(live_progress(result, frame=frame, reward=True), (int(label[:2]), 22))
            self.assertIn(original, result)
            self.assertEqual(io.check.call_count, 4)
            self.assertEqual(result[-1]["original_text"], [prefix, tail])

    def test_disagreement_and_spend_still_veto(self):
        frame, rows = glove()
        for extra in (word("10/22", (230, 373, 70, 29), .03), word("8", (234, 372, 14, 31), .01),
                      word("￥", (600, 400, 18, 19), .01), word("确认", (1020, 410, 50, 32), .03)):
            evidence = rows+[extra]
            io = reader([])
            self.assertIs(recover_counter(io, frame, evidence, reward=True), evidence)
            io.ocr_fn.assert_not_called()
        for values in (("11/22", "10/22"), ("10/22", "10/22"), ("1/22", "1/22")):
            self.assertIs(recover_counter(reader(values), frame, rows, reward=True), rows)
        for changed in (dict(rows[0], confidence=.89), dict(rows[0], box=[231, 377, 18, 18])):
            evidence = [changed, rows[1]]
            self.assertIs(recover_counter(reader([]), frame, evidence, reward=True), evidence)

    def test_expanded_layout_localizes_the_same_field(self):
        for height, width in ((720, 1280), (720, 1600), (802, 1280), (854, 1280), (960, 1280)):
            for scale in template_scales(height):
                with self.subTest(height=height, width=width, scale=scale):
                    frame, rows = glove(height, width, scale)
                    field = glove_field(frame, reward=True)
                    self.assertIsNotNone(field)
                    self.assertEqual(len(field[1]), 5)
                    result = recover_counter(reader(["11/22"]*2), frame, rows, reward=True)
                    self.assertEqual(live_progress(result, frame=frame, reward=True), (11, 22))

    def test_slash_must_be_a_unique_physical_stroke(self):
        for height, width, offset in ((720, 1280, 0), (720, 1600, -19), (802, 1280, 0), (960, 1280, -19)):
            frame, parts = ticket(height, width, offset)
            io = reader(["5/5", "5/5", "5"])
            checked = review_ticket_parts(io, frame, parts, parts)
            self.assertEqual([r["text"] for r in checked], ["5/5"])
            self.assertEqual(io.check.call_count, 6)
            self.assertTrue(all(call.args[1] is frame for call in io.ocr_fn.call_args_list))
        frame, parts = ticket()
        parts = [word("/", (528, 141, 20, 16), .30), word("/5", (541, 137, 25, 25), .89)]
        result = review_ticket_parts(reader(["1/5", "1/5", "1"]), frame, parts, parts)
        self.assertEqual([r["text"] for r in result], ["1/5"])

    def test_conflicting_missing_and_paid_tickets_are_never_repaired(self):
        frame, parts = ticket()
        for values in (("4/5", "4/5", "4"), ("5/5", "4/5", "5"), ("5/5", "5/5", "4"),
                       ("0/5", "0/5", "0"), ("5/5", "5/5", "0")):
            self.assertIs(review_ticket_parts(reader(values), frame, parts, parts), parts)
        for extra in ("确认", "取消", "购买", "价格", "网络中断", "支付", "￥", "兑换", "充值", "买票"):
            rows = parts+[word(extra, (12, 8, 96, 36), .01)]
            self.assertIs(review_ticket_parts(reader([]), frame, rows, parts), rows)
        for bad in ("0/", "4/5", "5/5", "5/4", "5/￥", "15/"):
            rows = [dict(parts[0], text=bad), parts[1]]
            self.assertIs(review_ticket_parts(reader([]), frame, rows, rows), rows)
        for x, end in ((458, 485), (516, 531), (533, 547), (550, 567)):
            image = frame.copy()
            image[130:168, x:end] = 0
            self.assertIs(review_ticket_parts(reader([]), image, parts, parts), parts)

    def test_history_columns_cannot_manufacture_a_bo5_title(self):
        frame = np.zeros((802, 1280, 3), np.uint8)
        rows = [word("挑战日志", (80, 95, 128, 43)), word("我的挑战", (332, 169, 104, 30)),
                word("被对手挑战", (869, 168, 128, 31)), word("失败", (113, 223, 89, 36), .79)]
        self.assertIsNone(result_problem(rows, frame=frame))
        self.assertEqual(observe_gauntlet_screen(rows, frame=frame).screen, GauntletScreenState.REVENGE_LOG)
        self.assertEqual(result_problem(rows[1:], frame=frame), "bo5_result_weak_title")
        self.assertEqual(result_problem(rows+[word("挑战失败", (75, 60, 98, 32), .40)], frame=frame),
                         "bo5_result_weak_title")
        self.assertEqual(result_problem(rows+[word("比赛中断", (75, 60, 98, 32))], frame=frame),
                         "bo5_result_incomplete")

    def test_modal_does_not_inherit_background_counters(self):
        rows = [word("对手信息", (570, 132, 145, 36)), word("5/5", (512, 136, 56, 30)),
                word("11/22", (160, 642, 72, 35))]
        obs = observe_gauntlet_screen(rows)
        self.assertEqual(obs.screen, GauntletScreenState.OPPONENT_INFO_MODAL)
        self.assertIsNone(obs.tickets_cur)
        self.assertIsNone(obs.gloves_cur)


def panel(width=1280, height=720):
    frame = np.full((height, width, 3), 32, np.uint8)
    dx, dy = (width-1280)//2, (height-720)//2
    rows = [word("对手信息", (570+dx, 135+dy, 134, 32))]
    for i, label in enumerate(("2,288D", "电1,976", "2,210D", "1,971D", "2,255D")):
        x, y = 105+219*i+dx, 448+dy
        frame[y:y+32, x:x+88] = 240
        frame[y+2:y+30, x+18:x+86] = 35
        frame[y:y+32, x+93:x+125] = 245
        frame[y+7:y+25, x+100:x+117] = 30
        rows.append(word(label, (x-4, y-3, 134 if i != 1 else 100, 39)))
    rows.append(word("D", (411+dx, 446+dy, 42, 36)))
    return frame, rows


class PlaqueChecks(TestCase):
    values = ["2,288", "1,976", "2,210", "1,971", "2,255"]

    def test_five_aligned_boxes_and_no_replacement_of_negative_evidence(self):
        from ma9_agent.gauntlet_guard import Sample
        from ma9_agent.gauntlet_daily_fsm import observe_daily_sample
        for w, h in ((1280, 720), (1600, 720), (1280, 802), (1280, 960)):
            frame, rows = panel(w, h)
            with self.subTest(size=(w, h)):
                io = reader([v for v in self.values for _ in range(2)])
                self.assertIsNone(observe_gauntlet_screen(rows, frame=frame).opponent_profile)
                obs = observe_daily_sample(io, Sample(frame, rows, None, None), None)
                self.assertEqual(obs.opponent_profile.ranks, (2288, 1976, 2210, 1971, 2255))
                self.assertEqual(obs.opponent_profile.grades, ("D",)*5)
                self.assertEqual(rows[2]["text"], "电1,976")
                self.assertEqual(io.ocr_fn.call_count, 10)
                rows[2]["text"] = "1,976"
                clean = reader([])
                self.assertEqual(observe_daily_sample(clean, Sample(frame, rows, None, None), None)
                                 .opponent_profile.ranks, obs.opponent_profile.ranks)
                clean.ocr_fn.assert_not_called()

    def test_missing_square_rival_price_and_different_read_are_unknown(self):
        from ma9_agent.gauntlet_guard import Sample
        from ma9_agent.gauntlet_plaques import review_scores
        frame, rows = panel()
        for evidence in (rows+[word("￥", (300, 98, 28, 28), .01)],
                         rows+[word("3,976", (325, 445, 90, 34), .11)],
                         rows+[word("B", (413, 446, 36, 36), .01)]):
            self.assertIsNone(review_scores(reader([v for v in self.values for _ in range(2)]),
                                            Sample(frame, evidence, None, None)))
        sample = Sample(frame, rows, None, None)
        self.assertIsNone(review_scores(reader(["2,288", "2,289"]), sample))
        frame[448:480, 198:230] = 0
        self.assertIsNone(review_scores(reader([]), sample))

    def test_short_score_must_not_supplant_a_plausible_four_digit_number(self):
        from ma9_agent.gauntlet_plaques import _evidence
        rect = (105, 448, 69, 32)
        grade = (178, 448, 31, 32)
        self.assertIsNone(_evidence([word("3889", (103, 443, 113, 40))], rect, grade, "889"))
        self.assertIsNone(_evidence([word("889D", (103, 443, 113, 40)),
                                     word("889B", (103, 443, 113, 40), .1)], rect, grade, "889"))
