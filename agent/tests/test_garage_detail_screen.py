"""Local historical pixels verify the deep-scan gates, never account ownership."""
import unittest

import numpy as np

from ma9_agent import garage_detail_screen as screen
from ma9_agent.garage_stars import observe_stars
from ma9_agent.user_garage_processing import effective_catalog
from ma9_agent.vehicle_screen import normalize
from test_garage_recorded_labels import ROOT, saved_frame
from test_garage_star_covers import _SCAN, _READY, _TIMER, card


def word(text, box=(60, 244, 150, 26), confidence=.99):
    return dict(text=text, box=list(box), confidence=confidence)


def header():
    return [word("10,000+", (690, 17, 90, 26)), word("20,000+", (860, 17, 118, 26))]


def panel():
    return header() + [word("性能分 最大速度 加速 操控性 氮气"), word("D", (1038, 112, 51, 40))]


def saved(name, digest):
    return normalize(saved_frame("build/g31/reward-inspect/" + name + ".png", digest))


class RecordedScreenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lot = saved("g5", "8a24a362fb53e045995f8a209117aca309909411328e79fc827d8a81b40459e0")
        cls.car = saved("porsche", "aeee3d9e8c1f8786b5500fc2f919c9cd5e25a62f1bb5206aa22c873f8609768f")
        cls.car2 = saved("porsche2", "7a619f54970eba9892f7541f01464208df07c943a94dfbc737fc2ad188795d6a")
        cls.catalog = effective_catalog(ROOT)[0]["vehicles"]
        cls.box = [549, 225, 400, 198]
        cls.target = dict(vehicle_id="car_dbe1a32232c5662e", title="Porsche 911 Carrera RS 3.8",
                          score=[1516, 1516], grade="D", cap=4, cover="countdown")

    def test_distinct_title_views_with_art_and_rank(self):
        slots = screen.slots(self.lot)
        self.assertIn(self.box, slots)
        self.assertTrue(screen.neighbor(self.lot, self.lot, self.box, slots, slots))
        def read(image, roi):
            if roi[0] == 830:
                return [word("1,516/1,516")]
            return [word("PORSCHE", (174, 109, 100, 22)),
                    word("911 CARRERA RS 3." if image is self.car else "11 CARRERA RS 3.8",
                         (174, 134, 212, 24))]
        def detail(f, target, rows):
            return screen.read_detail(f, rows, target, self.lot, self.box, slots, read)
        a, b = [detail(f, self.target, panel()) for f in (self.car, self.car2)]
        self.assertEqual(a["stars"], [2, 4])
        self.assertEqual(a["stars"], b["stars"])
        self.assertTrue(screen.same_title(a["name"], b["name"], self.target, self.catalog))
        self.assertFalse(screen.same_title(a["name"], a["name"], self.target, self.catalog))
        self.assertFalse(screen.same_title(a["name"], b["name"], self.target,
            self.catalog+[dict(id="duplicate", title=self.target["title"])]))
        self.assertIsNone(detail(self.car, dict(self.target, score=[1516, 1716]), panel()))
        self.assertIsNone(detail(self.car, dict(self.target, grade="C"), panel()))
        self.assertIsNone(detail(self.car, self.target, panel()+[word("1,516/1,716", (842, 118, 159, 28))]))
        blank = self.car.copy()
        blank[90:191, 75:157] = 0
        self.assertIsNone(detail(blank, self.target, panel()))
        broken = self.car.copy()
        broken[89:105, 198:211] = 0
        self.assertIsNone(detail(broken, self.target, panel())["stars"])

    def test_unrelated_modes_even_when_text_does_not_mention_race(self):
        garage = saved("praga", "9ccb2e47fee0d759d0f597b43c71865ff4c501ce17439f01f05bc354d1fe5f39")
        self.assertTrue(screen.detail_layout(garage, panel()))
        mp = normalize(saved_frame("captures/*Praga R1*可开始*开.png",
                                    "eb60f838111cb2320afae79a47a17c18b0e8e5395d8d5b2679751fc19df7c64c"))
        event = normalize(saved_frame("build/event-live-20261213-01/wk_car21a.png",
                                      "029f29d61f5922b37e09ca7efd840249309a4be5f0af3450c301b635e4ff00d3"))
        for other in (mp, event, self.lot, np.zeros_like(self.car), self.car[:500]):
            self.assertFalse(screen.detail_layout(other, panel()))
        for cue in ("规定车辆", "选择", "TOUCHDRIVE", "开始"):
            self.assertFalse(screen.detail_layout(garage, panel()+[word(cue)]))

    def test_wallet_popup_weak_text_and_banner_position(self):
        self.assertEqual(screen.guard_wallet(self.car, panel()), (10000, 20000))
        for cue in ("购 买", "充值", "取消", "解锁车辆", "升星就绪！ 车库", "补油", "网络错误", "不再提示"):
            self.assertIsNone(screen.guard_wallet(self.car, panel()+[word(cue, confidence=.09)]), cue)
        self.assertIsNone(screen.guard_wallet(self.car, panel()[1:]))
        self.assertIsNone(screen.guard_wallet(self.car, panel()+[word("22,222+", (860, 17, 118, 26))]))
        image = saved_frame(_SCAN+_READY[0], _READY[1])
        sample = card(629, 441, "upgrade_ready")
        rows = header()+[word("车库等级 仓库"), word("升星就绪！", (676, 442, 76, 22))]
        self.assertIsNone(screen.guard_wallet(image, rows))
        self.assertEqual(screen.guard_wallet(image, rows, [sample]), (10000, 20000))
        self.assertIsNone(screen.guard_wallet(image, rows+[word("升星就绪！")], [sample]))
        self.assertIsNone(screen.guard_wallet(image, rows+[word("购买", confidence=.01)], [sample]))
        self.assertIsNone(screen.guard_wallet(image, rows, [card(629, 441)]))

    def test_only_an_explicit_cover_and_same_slot_can_be_visited(self):
        original = saved_frame(_SCAN+_TIMER[0], _TIMER[1])
        boxes = screen.slots(original)
        found = list(screen.candidates(original, boxes, []))
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][:2], [751, 441])
        self.assertFalse(list(screen.candidates(original, boxes, [screen.artwork(original, found[0])])))
        self.assertEqual(observe_stars(original, card(751, 441)), (None, "countdown"))
        self.assertIsNone(screen.matched_slot(original, np.roll(original, 14, axis=1), found[0], boxes))
        self.assertIsNone(screen.neighbor(original, original, found[0], found, found))
        for altered in ({"owned": "unknown"}, {"fuel": None}, {"conflicts": ["conflict"]},
                        {"geometry_uncertain": True}, {"stars": [4, 4]}):
            bad = dict(card(751, 441), fuel=6)
            bad.update(altered)
            self.assertIsNone(screen.list_target(original, [bad], bad["card"], self.catalog, {}))

    def test_clipped_neighbour_caption_cannot_authorize_a_visit_or_clear_a_price(self):
        image = saved_frame(_SCAN+"16/*/frame-003.png",
                            "66788bad044279624e313b520b5811a3c4fe2a09745cfcb3ae471b7452311e8d")
        bottom = dict(card=[944, 441, 336, 199], clipped={"right": True}, geometry_uncertain=True)
        top = dict(bottom, card=[944, 225, 336, 198])
        rows = header()+[word("车库等级 仓库"), word("升星就绪！", (990, 442, 76, 22))]
        self.assertNotIn(bottom["card"], screen.slots(image))
        self.assertEqual(observe_stars(image, bottom), (None, None))
        self.assertEqual(screen.guard_wallet(image, rows, [top, bottom]), (10000, 20000))
        self.assertIsNone(screen.guard_wallet(image, rows, [bottom]))
        self.assertIsNone(screen.guard_wallet(image, rows+[word("05元")], [top, bottom]))
        damaged = image.copy()
        damaged[441:469, 944:1144] = 0
        self.assertIsNone(screen.guard_wallet(damaged, rows, [top, bottom]))

    def test_known_return_transition_does_not_grant_a_swipe(self):
        before = saved("g9", "83618c25b84ad6ece41e42265afd471071236cd5bbd36545a6626f1b23c2f301")
        after = saved("g10", "7c8e1c6ba323e5806c352195a849cc3a170af04059df30d9b133177f597be2c2")
        target = [443, 225, 399, 198]
        self.assertIn(target, screen.slots(after))
        self.assertIsNone(screen.matched_slot(before, after, target, screen.slots(after)))
