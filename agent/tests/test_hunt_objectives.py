"""Offline Car Hunt strips. Generated artwork is deliberately independent of the active season."""
from pathlib import Path
import unittest
from unittest.mock import Mock

import cv2
import numpy as np

from ma9_agent import daily_event_screen as screen
from ma9_agent.engine.hunt_objectives import read_hunt_objectives, read_hunt_title
from ma9_agent.viewport import capture_canvas


VEHICLES = screen.catalog(Path(__file__).resolve().parents[2])
TITLE = "Nissan Z GT4"


def word(text, x, y, width=90, height=20, confidence=.98):
    return dict(text=text, confidence=confidence, box=[x - width // 2, y - height // 2, width, height])


class Strip:
    def __init__(self, w=1280, h=800, inset=0):
        self.frame, self.layout = capture_canvas(np.full((h, w, 3), (27, 7, 12), np.uint8), safe_inset_left=inset)
        self.h, self.w = self.frame.shape[:2]
        self.width, self.height, self.y = round(.388 * h), round(.455 * h), round(.358 * h)
        self.margin = round(self.width * .265)
        self.x = inset + self.margin
        self.rows = [word("寻车赛事：" + TITLE, inset + 275, round(h * .195), 420, 40),
                     word("补允：", w - 410, round(h * .149), 60),
                     word("单人奖励", w - 190, round(h * .275))]

    def add(self, label, reward="图纸", counter="0/8", tone="blue", gap=.06):
        w, h, x, y = self.width, self.height, self.x, self.y
        self.x += w + round(gap * w)
        cx, cy = x + w // 2, y + round(.697 * h)
        blue, green, red = (166, 98, 4), (27, 240, 185), (82, 2, 245)
        base = green if tone == "complete" else (51, 25, 8)
        stroke = red if tone == "red" else green if tone == "complete" else (138, 75, 39)
        cv2.rectangle(self.frame, (x, y), (x + w, y + h), base, -1)
        cv2.rectangle(self.frame, (x, y), (x + w, y + h), stroke, 2)
        if tone == "complete":
            cv2.rectangle(self.frame, (cx - w // 8, cy - h // 16), (cx + w // 8, cy + h // 16), (42, 21, 8), -1)
            cv2.line(self.frame, (cx - w // 10, cy + 3), (cx - w // 17, cy - 5), green, 3)
        elif tone:
            fill = {"blue": blue, "green": green, "red": red}[tone]
            cv2.rectangle(self.frame, (cx - w // 8, cy - h // 16), (cx + w // 8, cy + h // 16), fill, -1)
            cv2.line(self.frame, (cx - round(w * .4), cy), (cx + round(w * .4), cy), fill, 2)
        if reward:
            self.rows.append(word(reward, cx, y + round(.09 * h)))
        if counter:
            self.rows.append(word(counter, cx, cy, 56))
        for i, line in enumerate(label.split("|")):
            if line:
                self.rows.append(word(line, cx, y + round((.85 + .06 * i) * h), round(.9 * w)))
        return cx, cy

    def read(self, **options):
        return read_hunt_objectives(self.frame, self.rows, VEHICLES, **options)


class HuntObjectiveTests(unittest.TestCase):
    @staticmethod
    def fraction_reader(*values):
        results = iter(values)

        def read(frame, roi):
            text = next(results)
            if not text:
                return []
            return [dict(text=text, box=list(roi), confidence=.998)]

        return Mock(side_effect=read)

    def test_blueprint_progress_requires_the_printed_fraction_through_completion(self):
        for done in range(9):
            with self.subTest(done=done):
                strip = Strip()
                text = f"{done}/8"
                tone = "blue" if done == 0 else "complete" if done == 8 else "green"
                raw = ("0" if tone == "green" else "V" if done == 8 else "") + text
                strip.add("使用DODGE VIPER ACR打破34秒纪录", counter=raw, tone=tone)
                if tone == "green":
                    strip.rows[-2]["confidence"] = .79
                line = self.fraction_reader(text, text)
                card = strip.read(read_line=line).cards[0]
                self.assertEqual((card.done, card.total, card.met), (done, 8, done == 8))
                if tone == "green":
                    boxes = {call.args[1] for call in line.call_args_list}
                    self.assertEqual(len(boxes), 2)
                    for x, y, w, h in boxes:
                        self.assertGreater(x, card.box[0] + .45 * card.box[2])
                        self.assertLess(x + w, card.box[0] + .61 * card.box[2])
                else:
                    line.assert_not_called()

    def test_green_repeat_arrow_is_not_a_digit_or_an_earned_pack(self):
        for width, height, inset in ((1280, 720, 0), (1600, 720, 78), (1280, 800, 0), (1280, 960, 0)):
            with self.subTest(width=width, height=height):
                s = Strip(width, height, inset)
                s.add("使用FERRARI ROMA打破00:31.750纪录", counter="53/8", tone="green")
                s.add("打破比赛用时纪录：35秒", "寻车赛事包", None, "green")
                reader = self.fraction_reader("3/8", "3/8")
                progress, pack = s.read(read_line=reader).cards
                self.assertEqual((progress.done, progress.total, progress.met), (3, 8, False))
                self.assertEqual((pack.done, pack.total, pack.met), (None, None, True))
                self.assertEqual(reader.call_count, 2)

    def test_green_unreadable_or_contradictory_counts_are_not_inferred(self):
        for raw, first, second in (
            ("01/8", "0/7", "0/7"), ("01/8", "1/8", "1/7"), ("01/8", "2/8", "2/8"),
            ("0/7", "1/8", "1/8"), ("1/7", "1/8", "1/8"), ("01/8", "01/8", "01/8"),
            ("1/8", "8/8", "8/8"), ("8/8", "8/8", "8/8"), ("9/8", "9/8", "9/8"),
            ("21/50", "1/50", "1/50"), ("1/8", "", "1/8"), ("1/8", "1/8", "费用1/8"),
        ):
            with self.subTest(raw=raw, readings=(first, second)):
                strip = Strip()
                strip.add("使用FERRARI ROMA打破00:31.750纪录", counter=raw, tone="green")
                card = strip.read(read_line=self.fraction_reader(first, second)).cards[0]
                self.assertEqual((card.done, card.total, card.met), (None, None, None))
        strip = Strip()
        strip.add("完成比赛", counter="01/8", tone="green")
        self.assertIsNone(strip.read().cards[0].done)

    def test_multiple_vehicles_two_line_thresholds_and_independent_progress(self):
        s = Strip()
        s.add("使用FERRARI R0MA打破00:31.750|纪录", counter=":0/8")
        s.add("使用VENCER SARTHE打破|00:32.750纪录", counter="3/8")
        s.add("使用D0DGE VIPER ACR打破34秒纪|录", counter="50/8")
        s.add("打破比赛用时纪录：", "寻车赛事包", None)
        view = s.read(expected_title="NissanZGT4")
        self.assertEqual((view.title, view.left_edge, view.right_edge), (TITLE, True, False))
        self.assertEqual([(c.car, c.target_ms, c.done, c.total) for c in view.cards], [
            ("Ferrari Roma", None, 0, 8), ("Vencer Sarthe", None, 3, 8), ("Dodge Viper ACR", None, 0, 8)])
        self.assertTrue(all(c.kind == "car" and c.reward == "blueprint" for c in view.cards))
        self.assertTrue(all(c.met is False and not c.locked for c in view.cards))
        self.assertEqual([c.cx for c in view.cards], sorted(c.cx for c in view.cards))
        self.assertTrue(all(c.box[0] < c.cx < c.box[0] + c.box[2] for c in view.cards))

    def test_repeated_packs_count_separately_and_green_does_not_imply_exhaustion(self):
        for w, h, inset in ((1280, 720, 0), (1600, 720, 72), (1280, 800, 0), (1280, 882, 0), (1280, 960, 0)):
            with self.subTest(viewport=(w, h, inset)):
                s = Strip(w, h, inset)
                s.add("打破比赛用时纪录：42秒", "寻车赛事包+", None)
                s.add("打破比赛用时纪录：42秒", "寻车赛事包+", None, "green")
                view = s.read()
                self.assertEqual([(c.reward, c.target_ms, c.met) for c in view.cards],
                                 [("pack", None, False), ("pack", None, True)])
                self.assertTrue(all(c.done is None and c.total is None for c in view.cards))

    def test_fragment_at_left_and_spin_suffix_reported_twice_by_overlapping_tiles(self):
        s = Strip()
        s.x = round(-.89 * s.width)
        s.add("打破比赛用时纪录：34秒", "寻车赛事包", None)
        cx, _ = s.add("累计旋转360度：4", "寻车赛事包", None, "green")
        s.rows.append(word("4", cx + 68, s.y + round(.85 * s.height), 16, 14))
        s.add("漂移米数：150", "寻车赛事包", None)
        view = s.read()
        self.assertFalse(view.left_edge)
        self.assertFalse(view.right_edge)
        self.assertEqual([(c.kind, c.amount, c.met) for c in view.cards], [("general", None, True), ("general", None, False)])

    def test_complete_blueprint_and_locked_key_remain_distinct(self):
        s = Strip()
        s.x = s.w - s.margin - 2 * s.width - round(.24 * s.width)
        s.add("完成比赛", counter="V1/1", tone="complete", gap=.24)
        s.add("使用NISSAN Z GT4打破31秒纪录", "车钥匙", "0/1", "red")
        view = s.read()
        self.assertTrue(view.right_edge)
        self.assertFalse(view.left_edge)
        goal, key = view.cards
        self.assertEqual((goal.kind, goal.reward, goal.done, goal.total, goal.met), ("general", "blueprint", 1, 1, True))
        self.assertEqual((key.car, key.target_ms, key.reward, key.locked), (TITLE, None, "key", True))

    def test_finite_progress_needs_the_matching_badge_and_unique_count(self):
        for count, tone, extra in (("1/1", "blue", None), ("0/1", "complete", None), ("0/8", "blue", "4/8"),
                                   ("?/8", "blue", None), ("0/8", None, None), ("3/0", "blue", None)):
            with self.subTest(count=count, tone=tone, extra=extra):
                s = Strip()
                cx, cy = s.add("完成比赛", counter=count, tone=tone)
                if extra:
                    s.rows.append(word(extra, cx, cy))
                c = s.read().cards[0]
                self.assertEqual((c.done, c.total, c.met), (None, None, None))

    def test_missing_or_wrong_header_and_foreign_modal_are_rejected(self):
        s = Strip()
        s.add("完成比赛")
        self.assertEqual(read_hunt_title(s.frame, s.rows, VEHICLES), TITLE)
        self.assertIsNone(s.read(expected_title="Lamborghini Miura Concept"))
        s.rows.append(word("补充票券", 500, 370))
        self.assertIsNone(s.read())
        s.rows.pop()
        s.rows[0] = word("巅峰赛事：Nissan Z GT4", 275, 156)
        self.assertIsNone(s.read())
        self.assertIsNone(read_hunt_objectives(None, [], VEHICLES))

    def test_pass_locked_hunt_is_readable_but_not_a_permission_to_enter(self):
        s = Strip()
        s.add("使用P0RSCHE 911 Targa 4S打破|37秒纪录")
        s.add("使用P0RSCHE 718 CAYMAN打破|41秒纪录")
        s.rows.append(word("购买赛季通行证", 1100, 742))
        view = s.read()
        self.assertTrue(view.pass_locked)
        self.assertEqual([c.car for c in view.cards], ["Porsche 911 Targa 4S", "Porsche 718 Cayman"])

    def test_pack_badge_does_not_prove_finite_progress_or_a_time_target(self):
        for caption in ("使用PORSCHE打破40秒纪录", "使用FERRARI ROMA打破00:31.7", "打破比赛用时纪录：", "购买包"):
            with self.subTest(caption=caption):
                s = Strip()
                s.add(caption, "寻车赛事包", None, "green")
                c = s.read().cards[0]
                self.assertEqual((c.reward, c.met, c.tone), ("pack", True, "green"))
                self.assertEqual((c.done, c.total, c.target_ms), (None, None, None))
                self.assertEqual(c.car, "Ferrari Roma" if "FERRARI ROMA" in caption else None)

    def test_recover_clipped_caption_by_rereading_only_the_current_card(self):
        s = Strip()
        cx, cy = s.add("使用FERRARI ROMA打破", counter=None)
        read_part = Mock(return_value=[word("使用FERRARI ROMA打破00:31.750纪录", cx, cy + 60)])
        read_line = Mock(return_value=[word("2/8", cx, cy, 50)])
        c = s.read(read_line=read_line, read_part=read_part).cards[0]
        self.assertEqual((c.target_ms, c.done, c.total), (None, 2, 8))
        read_part.assert_not_called()
        self.assertEqual(c.car, "Ferrari Roma")
        self.assertEqual(read_line.call_count, 1)
        x, y, w, h = read_line.call_args.args[1]
        self.assertLessEqual(w, c.box[2])
        self.assertLess(h, c.box[3] / 3)

    def test_geometry_rejects_a_missing_middle_column_and_a_blank_strip(self):
        s = Strip()
        self.assertIsNone(s.read())
        s.add("完成整场比赛", gap=.8)
        s.add("完成比赛")
        self.assertIsNone(s.read())
