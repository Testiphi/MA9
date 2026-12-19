"""Read-only overview and ordinary five-car setup use different geometry."""
from copy import deepcopy
import unittest

from ma9_agent.duel_map_screen import read_defense_overview, read_five_tracks


def row(text, x, y, score=.97):
    return dict(text=text, confidence=score, box=[x, y, 70, 20])


class DefenseOverviewTests(unittest.TestCase):
    def setUp(self):
        self.pairs = [("摩登城市", "飞艇竞速"), ("雄鹰之城", "前往码头"), ("极昼之地", "凌云狂飙"),
                      ("古老斗技场", "跌宕之路"), ("樱花港", "樱花城堡")]
        self.ref = dict(tracks=[dict(big=a, small=b) for a, b in self.pairs])
        self.page = [row("防御", 73, 90), row("提升你的主场时间", 788, 652)]
        self.region = []
        for i, ((city, track), x) in enumerate(zip(self.pairs, (151, 385, 618, 852, 1086))):
            self.region.extend([row(city, x, (197, 200, 200, 198, 198)[i]),
                                row(track, x+3, 218), row(f"00:4{i}.123", x, 232)])
            self.page.extend([row(city, x-2, 195), row(track, x+1, 217), row(f"00:4{i},123", x, 231)])

    def test_overview_needs_independent_readings_in_each_timed_column(self):
        self.region[7]["text"] = "凌云狂"
        self.page[9]["text"] = "凌云狂飘"
        self.region[10]["text"] = "铁宕之路"
        self.assertFalse(read_five_tracks(self.region, self.ref)["complete"])
        before = deepcopy(self.page), deepcopy(self.region)
        result = read_defense_overview(self.page, self.region, self.ref)
        self.assertEqual(before, (self.page, self.region))
        self.assertTrue(result["complete"])
        self.assertEqual([(t["big"], t["small"]) for t in result["tracks"]], self.pairs)
        self.assertEqual([t["slot"] for t in result["tracks"]], [1, 2, 3, 4, 5])
        self.assertFalse(read_five_tracks(self.region, self.ref)["complete"])

    def test_overview_never_fills_missing_cells_or_guesses_on_ambiguity(self):
        for rows in (self.page, self.region):
            for i in range(len(rows)):
                with self.subTest(missing=i):
                    partial = rows[:i] + rows[i+1:]
                    args = (partial, self.region) if rows is self.page else (self.page, partial)
                    self.assertIsNone(read_defense_overview(*args, self.ref))
        for i, delta in [(0, dict(confidence=.89)), (1, dict(confidence=.69)),
                         (5, dict(text="00:40.123")), (7, dict(text="樱花城堡")),
                         (9, dict(box=[852, 180, 87, 25]))]:
            region = deepcopy(self.region)
            region[i].update(delta)
            self.assertIsNone(read_defense_overview(self.page, region, self.ref))
        self.assertIsNone(read_defense_overview(self.page, self.region + [row("十字路口", 854, 219)], self.ref))
        self.ref["tracks"].append(dict(big="樱花港", small="樱花城镇"))
        self.assertIsNone(read_defense_overview(self.page, self.region, self.ref))
