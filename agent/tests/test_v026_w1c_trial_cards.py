"""Trial score evidence and independent Classic garage toolbar controls."""
from itertools import product
from pathlib import Path
import unittest

import numpy as np

from ma9_agent import mp_slot_screen
from ma9_agent.engine.car_picker import TrialCardReader
from ma9_agent.models import League
from ma9_agent.mp_classic_screen import league_tab_point
from ma9_agent.vehicle_screen import card_roi


ROOT = Path(__file__).resolve().parents[2]
NAVY = (45, 22, 12)


def word(text, x, y, confidence=.99):
    return {"text": text, "box": [x, y, 42, 18], "confidence": confidence}


class TrialScoreTests(unittest.TestCase):
    def setUp(self):
        self.reader = TrialCardReader(ROOT, player_league="精英")
        self.entry = next(c for c in self.reader.catalog.values() if c["maximum"] == 4821)
        self.reader.catalog = {self.entry["id"]: self.entry}
        self.frame = np.full((720, 1280, 3), NAVY, np.uint8)
        self.frame[195:422, 213:667] = (55, 165, 215)
        self.frame[385:409, 225:293] = (30, 230, 165)

    def read(self, score="", *, regulated=True, badge="最高", badge_at=(610, 394),
             badge_conf=.99, local=(), fuel="4/4", maximum=4821):
        self.entry["maximum"] = maximum
        rows = [word("小白", 122, 396), word(self.entry["title"], 540, 330)]
        if regulated:
            rows.append(word("规定车辆", 276, 199))
        if badge:
            rows.append(word(badge, *badge_at, badge_conf))
        if score:
            rows.append(word(score, 240, 236, .62))
        if fuel:
            rows.append(word(fuel, 242, 388))
        calls = []

        def read_line(roi):
            text = local[len(calls)]
            calls.append(roi)
            return [word(text, *roi[:2])] if text else []

        card, = self.reader.read_visible(self.frame, rows, read_line=read_line if local else None)
        crops = [card_roi(card.box, 24, 34, 69, 31), card_roi(card.box, 22, 33, 73, 33)]
        self.assertEqual(calls, crops[:len(local)])
        return card

    def test_missing_and_matching_suffixes_require_both_badges(self):
        for score, badge, limit in (("", "最高", 4821), ("21", "最高", 4821), ("963", "MAX", 4963)):
            with self.subTest(score=score):
                card = self.read(score, badge=badge, maximum=limit)
                self.assertEqual((card.score, card.max_score, card.fuel, card.capacity), (limit, limit, 4, 4))
                self.assertEqual((card.playable, card.uncertain, card.reason), (True, False, "ready"))

    def test_local_score_read_and_partial_retry(self):
        self.assertEqual(self.read("21", badge="", local=("4,821",)).score, 4821)
        self.assertEqual(self.read("21", badge="", local=("21", "4,821")).score, 4821)
        self.assertEqual(self.read("21", local=("821", "21")).score, 4821)
        self.assertEqual(self.read("", local=("", "")).score, 4821)
        self.assertEqual(self.read("4,701", regulated=False).score, 4701)

    def test_score_conflicts_retain_verified_fuel(self):
        for score, kwargs in (
            ("21", dict(regulated=False)), ("21", dict(badge="")), ("21", dict(badge="MAXIMUM")),
            ("21", dict(badge_at=(250, 300))), ("21", dict(badge_conf=.2)),
            ("21", dict(maximum=None)), ("21", dict(maximum="4821")), ("", dict(maximum=821)),
            ("1", {}), ("22", {}), ("921", {}), ("4,820", {}), ("4,822", {}),
            ("21", dict(local=("4,820",))), ("21", dict(local=("991", ""))),
            ("21", dict(local=("21", "4,820"))), ("4,820", dict(local=("4,821",))),
            ("8,821", dict(local=("4,821",))),
        ):
            with self.subTest(score=score, **kwargs):
                card = self.read(score, **kwargs)
                self.assertEqual((card.playable, card.uncertain, card.reason), (False, True, "score_conflict"))
                self.assertEqual((card.fuel, card.capacity), (4, 4))

    def test_max_badge_does_not_supply_fuel(self):
        card = self.read("21", fuel="")
        self.assertEqual((card.score, card.fuel, card.capacity), (4821, None, None))
        self.assertEqual((card.playable, card.uncertain, card.reason), (False, True, "fuel_unverified"))


class ClassicToolbarTests(unittest.TestCase):
    def test_league_is_independent_of_owned_and_filter_styles(self):
        for width, height in ((1280, 720), (1280, 802), (1570, 720), (1600, 720)):
            frame = np.full((height, width, 3), NAVY, np.uint8)
            for tier in League:
                x, y = league_tab_point(frame, tier)
                frame[y-12:y+12, x-9:x+9] = (120, 145, 210)
            for owned, filtered in product((False, True), repeat=2):
                with self.subTest(size=(width, height), owned=owned, filtered=filtered):
                    for right, active in ((175, owned), (117, filtered)):
                        left = width - right
                        tile = frame[83:131, left:left+49]
                        tile[:] = 248
                        if active:
                            tile[2:-2, 2:-2] = NAVY
                        tile[20:28, 13:36] = 248 if active else NAVY
                    self.assertIsNone(mp_slot_screen.selected_league(frame))
                    self.assertEqual(mp_slot_screen.owned_filter_active(frame), owned)
                    for tier in League:
                        x, y = league_tab_point(frame, tier)
                        bar = frame[y+24:y+30, x-16:x+16]
                        bar[:] = (95, 0, 248)
                        self.assertEqual(mp_slot_screen.selected_league(frame), tier)
                        view = mp_slot_screen.scan_classic_viewport(frame)
                        self.assertEqual(view["selected_league_enum"], tier)
                        bar[:] = NAVY
