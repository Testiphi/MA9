"""No local captures or live input needed to exercise carousel decisions."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

import numpy as np

from ma9_agent.basic_cycle import new_cycle
from ma9_agent.mp_car_policy import build_dynamic_reward_picker
from ma9_agent.mp_dynamic_reward import _trade_number
from ma9_agent.mp_event_rewards import _dynamic_receipt, _progress_track
from ma9_agent.mp_reward_options import CatalogPicker, checked_choices, interface_choices
from ma9_agent.mp_reward_strip import (Card, Carousel, Strip, choose, measure_strip,
                                       overlap, quantity_proof, reward_kind)
from ma9_agent.screen_evidence import Evidence


ROOT = Path(__file__).resolve().parents[2]


def window(first, left, amounts, *, kinds=None):
    xs = tuple(left + round(230.4*i) for i in range(len(amounts)))
    strip = Strip(xs, 360, 1., 1280)
    cards = []
    for j, amount in enumerate(amounts):
        index = first + j
        art = np.random.default_rng(index).integers(0, 256, (36, 48, 3), dtype=np.uint8)
        kind = kinds[j] if kinds else "blueprint"
        cards.append(Card(xs[j], "CAR" + str(index), 2, amount is not None, amount, art, "MAKE", kind))
    return tuple(cards), strip


def word(label, x, y, score=.99):
    return dict(text=label, confidence=score, box=[x-8, y-4, 16, 8])


class RewardWindows(TestCase):
    def test_incomplete_edges_do_not_enter_the_pool(self):
        for height in (720, 802):
            f = np.zeros((height, 1280, 3), np.uint8)
            cy = height//2
            for x in range(130, 1290, 230):
                f[cy-50:cy+129, x-75:x+80] = (150, 155, 210)
            strip = measure_strip(f)
            self.assertEqual(strip.centers, (130, 360, 590, 820, 1050))
            self.assertTrue(strip.left)
            self.assertFalse(strip.right)
            self.assertEqual(strip.cy, cy)
            f[:, 510:675] = 0
            self.assertIsNone(measure_strip(f))

    def test_explicit_priority_off_screen_and_default_fallback(self):
        front = window(0, 130, [40, None, 80, None, 40])
        middle = window(2, 180, [80, None, 40, 80, None])
        end = window(4, 224, [40, 80, None, None, 20])
        book = Carousel()
        self.assertEqual(book.update(*front, None), 1)
        priority = build_dynamic_reward_picker("by_car_name", preferred_cars=["CAR7", "CAR3"])
        book = Carousel()
        self.assertEqual(book.update(*front, priority), "right")
        self.assertEqual(book.update(*middle, priority), "right")
        self.assertEqual(book.update(*end, priority), 3)
        self.assertEqual((book.target, len(book.cards)), (7, 9))
        book = Carousel()
        absent = build_dynamic_reward_picker("by_car_name", preferred_cars="CAR23")
        for page, action in ((front, "right"), (middle, "right"), (end, "left"),
                             (middle, "left"), (front, 1)):
            self.assertEqual(book.update(*page, absent), action)
        # On return, inertia sometimes skips the middle page entirely.
        for corrupt in (False, True):
            book = Carousel()
            for page in (front, middle, end):
                book.update(*page, absent)
            returned = list(front[0])
            if corrupt:
                returned[3] = replace(returned[3], art=end[0][4].art)
            self.assertEqual(book.update(returned, front[1], absent), "ambiguous" if corrupt else 1)

    def test_best_verified_trade_in_the_entire_row_ties_go_left(self):
        first = window(0, 130, [40, 120, 20, 80, 80])
        last = window(2, 224, [20, 80, 80, 120, 40])
        book = Carousel()
        self.assertEqual(book.update(*first, None), "right")
        self.assertEqual(book.update(*last, None), "left")
        self.assertEqual(book.update(*first, None), 1)
        for tail, answer in (([20, 80, 80, 400, 40], 3), ([20, 80, 80, None, 500], 3)):
            book = Carousel()
            self.assertEqual(book.update(*first, None), "right")
            self.assertEqual(book.update(*window(2, 224, tail), None), answer)
        unknown = [*first[0]]
        unknown[0] = replace(unknown[0], amount=None)
        self.assertIsNone(choose(unknown, None, True))
        self.assertIsNone(choose(first[0], None, False))
        self.assertIsNone(choose([], None, True))

    def test_no_movement_wrong_direction_missing_overlap_and_mixed_marks(self):
        a, left = window(0, 130, [40]*5)
        b, mid = window(2, 175, [40]*5)
        book = Carousel()
        self.assertEqual(book.update(a, left, None), "right")
        self.assertEqual(book.update(a, left, None), "ambiguous")
        self.assertEqual(Carousel().update(b, mid, None), "ambiguous")
        self.assertIsNone(overlap(a, b, -1))
        self.assertIsNone(overlap(a, window(4, 160, [40]*5)[0], 1))
        for change in (dict(red=False), dict(amount=80), dict(kind="decal"),
                       dict(quantity=3), dict(art=np.zeros_like(a[0].art))):
            changed = (replace(b[0], **change), *b[1:])
            self.assertIsNone(overlap(a, changed, 1))
        flat = replace(a[0], art=np.zeros_like(a[0].art))
        self.assertFalse(flat.same_art(flat))

    def test_conflicting_digits_and_lost_icon_cannot_supply_a_maximum(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[510:517, 128:142] = 255
        def read(*words):
            return _trade_number(f, Evidence.for_frame(words, f), 130, 501, 1.)
        self.assertEqual(read(word("T40", 130, 513)), 40)
        for text in ("140", "F40", "£40", "4", "T040", "T4O", "40元", "T0", "-40"):
            self.assertIsNone(read(word(text, 130, 513)), text)
        self.assertIsNone(read(word("40", 130, 513, .82)))
        self.assertIsNone(read(word("40", 130, 513), word("80", 131, 514)))
        f[:] = 0
        self.assertIsNone(read(word("T40", 130, 513)))


class RewardPreferences(TestCase):
    def test_catalog_selection_is_by_stable_id_and_respects_kind(self):
        catalog = json.loads((ROOT/"data/generated/vehicle_catalog.json").read_bytes())
        ids = {v["title"]: v["id"] for v in catalog["vehicles"]}
        choices = {"blueprint": ids["Porsche 911 GT3 R Rennsport"], "decal": ids["McLaren GT"]}
        picker = CatalogPicker(ROOT, choices)
        self.assertEqual(picker.rank("911GT3RRENNSPORT", ""), 0)
        self.assertGreater(picker.rank("911GT3RRENNSPORT", "OTHER"), 0)
        self.assertEqual(picker.rank("GT", "McLaren", "decal"), 0)
        for args in (("GT", "McLaren"), ("GT", "", "decal"), ("GT3", "McLaren", "decal"),
                     ("911GT3RRENNSPORT", "PORSCHE", "decal"), ("911GT3", "PORSCHE")):
            self.assertGreater(picker.rank(*args), 0)
        cards, _ = window(0, 130, [None, None, None, None, None])
        decal = replace(cards[-1], kind="decal", model="GT", maker="McLaren")
        self.assertEqual(choose([*cards[:-1], decal], picker, False), 4)
        self.assertEqual(choose([*cards[:-1], replace(decal, red=True, amount=200)], picker, True), 0)
        with self.assertRaises(ValueError):
            CatalogPicker(ROOT, {"decal": "car_0000000000000000"})

    def test_each_catalog_title_round_trips_only_to_its_own_vehicle(self):
        catalog = json.loads((ROOT/"data/generated/vehicle_catalog.json").read_bytes())
        vehicles = catalog["vehicles"]
        for car in vehicles:
            picker = CatalogPicker(ROOT, {"blueprint": car["id"]})
            self.assertEqual(picker.rank(car["title"]), 0, car["title"])
            self.assertEqual(picker.rank(car["title"], kind="decal"), 1)
        self.assertEqual(len(set(picker.titles.values())), len(vehicles))
        self.assertNotIn("", picker.titles.values())

    def test_short_or_localised_label_requires_catalog_make_through_receipt(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        storage = SimpleNamespace(bundle_root=ROOT)
        cards, strip = window(0, 130, [None]*5)
        for maker, model in (("神秘组织", "拦路虎"), ("APOLLO", "N")):
            def read(brand, name):
                words = [word(brand,90,460), word(name,130,482), word("x1",179,332)]
                return quantity_proof(f,130,strip,Evidence.for_frame(words,f),storage,kind="decal")
            self.assertEqual(read(maker, model), (model,1,maker))
            self.assertFalse(read("OTHER",model)[0])
            self.assertFalse(read(maker,"车贴")[0])
            card = replace(cards[0], maker=maker, model=model)
            self.assertFalse(card.same_label(replace(card,maker="OTHER")))
            observed = [word("稀有卡牌",640,187), word("车贴",722,242), word("x1",712,268),
                        word(maker,573,457), word(model,580,487)]
            rows = Evidence.for_frame(observed,f)
            proof = dict(maker=maker,model=model,quantity=1,kind="decal")
            self.assertTrue(_dynamic_receipt(f,rows,proof))
            self.assertIsNone(_dynamic_receipt(f,rows,dict(proof,maker="OTHER")))
            self.assertIsNone(_dynamic_receipt(f,rows,dict(proof,maker=None)))

    def test_only_live_classic_receives_preferences_on_both_hosts(self):
        ids = {"blueprint": "car_74f3f22ec1316ed4", "decal": "car_d711970ead8502df"}
        context = SimpleNamespace(get_node_data=lambda name: {
            "attach": {"car": ids[{"多人_配置_优先图纸": "blueprint", "多人_配置_优先车贴": "decal"}[name]]}})
        self.assertEqual(interface_choices(context), ids)
        for value in (ids, json.dumps(ids)):
            for kind, blocked in (("regular", ()), ("check", ()), ("regular", ("classic",)),
                                  ("regular", ("classic", "trial"))):
                with TemporaryDirectory() as temp:
                    cycle = new_cycle(temp, kind, "30m", reward_choices=value)
                    for key in blocked:
                        cycle.blocked[key] = "test"
                    params = json.loads(cycle.take_json())["params"]
                    if kind == "regular" and not blocked:
                        self.assertEqual(params["reward_choices"], ids)
                    else:
                        self.assertNotIn("reward_choices", params)
        self.assertEqual(checked_choices({"decal": ""}), {})
        for bad in ({"decal": True}, {"blueprint": ["car"]}, {"fuel": 1}, [], {"decal": "../id"}):
            with self.assertRaises(ValueError):
                checked_choices(bad)

    def test_labels_are_not_interchangeable_or_inferred_from_a_car_name(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        strip = window(0, 130, [None]*5)[1]
        for labels, kind in (([], None), (["图纸"], "blueprint"), (["车贴"], "decal"),
                             (["车贴", "图纸"], None), (["未知"], None)):
            evidence = Evidence.for_frame([word(s, 188, 317) for s in labels], f)
            self.assertEqual(reward_kind(f, 130, strip, evidence, None), kind)
            self.assertEqual(quantity_proof(f, 130, strip, evidence, None, kind=kind)[1], 0)
        labels = [word("稀有卡牌", 640, 187), word("车贴", 722, 242), word("x1", 712, 268),
                  word("PORSCHE", 573, 457), word("911GT3", 580, 487)]
        rows = Evidence.for_frame(labels, f)
        picked = dict(kind="decal", model="911GT3", quantity=1)
        self.assertTrue(_dynamic_receipt(f, rows, picked))
        for changed in (dict(kind="blueprint"), dict(model="911"), dict(quantity=2), dict(trade_amount=40)):
            self.assertIsNone(_dynamic_receipt(f, rows, dict(picked, **changed)))
        for token in ("图纸", "交易价格:", "特殊卡牌"):
            extra = Evidence.for_frame([*labels, word(token, 650, 480)], f)
            self.assertIsNone(_dynamic_receipt(f, extra, picked))

    def test_near_full_progress_needs_earned_blue_and_green_remainder(self):
        bar = np.zeros((21, 174, 3), np.uint8)
        bar[:, 140:] = (13, 203, 124)
        self.assertFalse(_progress_track(bar, .8))
        bar[:, :140] = (254, 205, 49)
        self.assertTrue(_progress_track(bar, .8))
        bar[:, 140:] = (254, 205, 49)
        self.assertFalse(_progress_track(bar, .8))
