"""Offline unit tests for MA9's ported MEA map layout parser and attack snapshot bridge."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent import duel_attack_session as attack_session
from ma9_agent import mea_map_layout as ml
from ma9_agent.mea_strategy import MEAStrategyPlanner, load_mea_strategy


STRATEGY_PATH = ROOT / "data/generated/duel_mea_strategy.json"
PAIRS = [
    ("沙漠高速", "桥间争霸"),
    ("古老斗技场", "偏僻小道"),
    ("冰火岛", "地心探险"),
    ("明珠港口", "双环岛"),
    ("雄鹰之城", "前往码头"),
]


def _centered(text: str, cx: float, y: float, w: float = 64.0, h: float = 20.0, score: float = 0.99) -> dict:
    return {"text": text, "score": score, "box": [cx - w / 2.0, y, w, h]}


def _qualifier_720p(expanded: int = 3, pairs=PAIRS) -> list[dict]:
    centers = {
        1: [259, 849, 963, 1077, 1191],
        2: [120, 373, 963, 1077, 1191],
        3: [120, 234, 487, 1077, 1191],
        4: [120, 234, 348, 601, 1191],
        5: [120, 234, 348, 462, 715],
    }[expanded]
    words = [{"text": "资格赛", "score": 0.99, "box": [62, 86, 110, 52]}]
    for i, ((big, small), cx) in enumerate(zip(pairs, centers), 1):
        words.append(_centered(big, cx, 216 if i == expanded else 221, 116 if i == expanded else 64, 36 if i == expanded else 20))
        words.append(_centered(small, cx, 245 if i == expanded else 237, 68 if i == expanded else 54, 24 if i == expanded else 18))
    return words


def _challenge_720p(
    expanded: int = 4,
    pairs=PAIRS,
    times: dict[int, str] | None = None,
    outcomes: dict[int, str] | None = None,
) -> list[dict]:
    width, height = 1280, 720
    left, right, pitch = 0.045 * width, 0.975 * width, 0.089 * width
    wide = right - left - 4 * pitch
    edges = [left]
    for i in range(1, 6):
        edges.append(edges[-1] + (wide if i == expanded else pitch))
    cells = list(zip(edges[:-1], edges[1:]))
    words = [{"text": "挑战", "score": 0.99, "box": [0.045 * width, 0.09 * height, 0.07 * width, 0.05 * height]}]
    for i, (big, small) in enumerate(pairs, 1):
        l, r = cells[i - 1]
        cx = (l + r) / 2.0
        if i == expanded:
            words.append(_centered(f"{big} {small}", cx, 0.26 * height, 0.14 * width, 0.026 * height))
            words.append(_centered("4,837", l + 0.11 * (r - l), 0.385 * height, 0.06 * width, 0.024 * height))
            words.append(_centered("S", l + 0.18 * (r - l), 0.385 * height, 0.025 * width, 0.024 * height))
            if times and i in times:
                words.append(_centered(times[i], l + 0.30 * (r - l), 0.385 * height, 0.10 * width, 0.024 * height))
        else:
            words.append(_centered(big, cx, 0.34 * height, 0.06 * width, 0.024 * height))
            words.append(_centered(small, cx, 0.365 * height, 0.055 * width, 0.02 * height))
            if times and i in times:
                words.append(_centered(times[i], cx, 0.52 * height, 0.055 * width, 0.018 * height))
            if outcomes and i in outcomes:
                words.append(_centered(outcomes[i], l + 0.035 * width, 0.258 * height, 0.045 * width, 0.022 * height))
    return words


class MEAMapLayoutTest(unittest.TestCase):
    def test_numeric_car_suffix_cannot_replace_profile_rating(self):
        for scale in (1, 1.5):
            def row(text, x, y):
                return dict(text=text, cx=x*scale, cy=y*scale, box=[x*scale, y*scale, 40, 20],
                            confidence=.99)

            def attach(rows):
                result = {"slots": [{}]}
                ml._attach_opponent_preview_cars(result, rows, [(312*scale, 531*scale)],
                                                 1280*scale, 720*scale)
                return result["slots"][0]

            name = [row("FORD", 350, 408), row("1400", 348, 432)]
            ranks = [row("3,097", 367, 463), row("D", 431, 462)]
            for data in (name+ranks, ranks+name):
                slot = attach(data)
                self.assertEqual(slot["opponent_rank"], 3097)
                self.assertEqual(slot["opponent_class"], "D")
                self.assertIn("1400", slot["opponent_car_raw"])
            self.assertNotIn("opponent_rank", attach(name))
            self.assertNotIn("opponent_rank", attach(name+ranks+[row("3,098", 365, 463)]))

    @classmethod
    def setUpClass(cls) -> None:
        cls.strategy = load_mea_strategy(STRATEGY_PATH)
        cls.planner = MEAStrategyPlanner(cls.strategy)

    def test_normalize_ma9_ocr_rows_handles_score_and_drops_invalid(self) -> None:
        raw = [
            {"text": "资格赛", "score": 0.97, "box": [60, 80, 100, 30]},
            {"text": "  ", "score": 0.99, "box": [10, 10, 20, 20]},
            {"text": "bad_box", "score": 0.99, "box": [10, 10, 0, 20]},
            {"text": "clamped", "confidence": 1.5, "box": [10, 20, 30, 40]},
        ]
        norm = ml.normalize_ma9_ocr_rows(raw)
        self.assertEqual(len(norm), 2)
        self.assertEqual(norm[0]["confidence"], 0.97)
        self.assertEqual(norm[1]["confidence"], 1.0)

    def test_qualifier_all_five_expanded_slots(self) -> None:
        for slot in range(1, 6):
            with self.subTest(expanded=slot):
                parsed = ml.parse_ma9_gauntlet_screen((1280, 720), _qualifier_720p(slot), self.strategy)
                self.assertEqual(parsed["layout"], "qualifier")
                self.assertEqual(parsed["status"], "complete")
                snap = ml.extract_attack_snapshot(parsed)
                self.assertTrue(snap["complete"])
                self.assertEqual(snap["tracks"], PAIRS)
                self.assertEqual(snap["slot_outcomes"], ["pending"] * 5)

    def test_sakura_header_still_requires_track_name(self):
        pairs = [("樱花港", "明治冲击"), ("樱花港", "樱花城堡")]
        self.assertEqual(ml._inline("櫻花港 明治冲击", pairs), ml._inline("樱花港 明治冲击", pairs))
        self.assertEqual(ml._inline("櫻花港 明治冲击", pairs)["big"], "樱花港")
        self.assertEqual(ml._inline("櫻花港 櫻花城堡", pairs), ml._inline("樱花港 樱花城堡", pairs))
        self.assertEqual(ml._inline("櫻花港 櫻花城堡", pairs)["small"], "樱花城堡")
        self.assertIsNone(ml._inline("櫻花港", pairs))

    def test_challenge_end_to_end_ocr_to_bo5_plan_and_attack_session(self) -> None:
        times = {1: "00:22.100", 2: "00:19.200", 3: "00:22.500", 4: "00:27.500", 5: "00:32.800"}
        outcomes = {1: "获胜", 2: "失败", 3: "获胜"}
        parsed = ml.parse_ma9_gauntlet_screen(
            (1280, 720), _challenge_720p(expanded=4, times=times, outcomes=outcomes), self.strategy
        )
        self.assertEqual(parsed["layout"], "challenge")
        self.assertEqual(parsed["status"], "complete")

        snap = ml.extract_attack_snapshot(parsed)
        self.assertEqual(snap["tracks"], PAIRS)
        self.assertEqual(snap["opponent_times"], [22.1, 19.2, 22.5, 27.5, 32.8])
        self.assertEqual(snap["slot_outcomes"], ["win", "loss", "win", "pending", "pending"])

        # 1) Feed into MA9's duel_attack_session
        decision = attack_session.decide_attack_action(snap["attack_session_slots"])
        self.assertEqual(decision["next_action"], "continue_race")
        self.assertEqual(decision["wins"], 2)
        self.assertEqual(decision["losses"], 1)
        self.assertEqual(decision["unplayed_slots"], [4, 5])

        # 2) Feed directly into ported MEA BO5 Matchup planner
        owned = {"r兔", "f5r", "肥龙", "杰哥", "21c", "c2", "9x8", "杰皇", "恶魔", "塞纳", "英灵殿"}
        bo5 = self.planner.plan_bo5_matchup(
            snap["tracks"], "五区", owned, snap["opponent_times"],
            slot_outcomes=snap["slot_outcomes"],
            round_used_cars=["c2", "9x8", "r兔"],
            slot_used_cars=["c2", "9x8", "r兔", None, None],
            tier="高手",
        )
        self.assertFalse(bo5["early_win_ready"])
        self.assertEqual(bo5["need_wins"], 1)
        self.assertTrue(bo5["plans"][0]["reaches_win_target"])
        self.assertIn(bo5["plans"][0]["recommended_next_slot"], (4, 5))

    def test_extract_attack_snapshot_early_win_confirmation(self) -> None:
        synthetic_parsed = {
            "layout": "challenge",
            "status": "complete",
            "slots": [
                {"slot": 1, "state": "matched", "big": "沙漠高速", "small": "桥间争霸", "opponent_time": 22.1, "match_outcome": "win"},
                {"slot": 2, "state": "matched", "big": "古老斗技场", "small": "偏僻小道", "opponent_time": 19.2, "match_outcome": "loss"},
                {"slot": 3, "state": "matched", "big": "冰火岛", "small": "地心探险", "opponent_time": 22.5, "match_outcome": "win"},
                {"slot": 4, "state": "matched", "big": "明珠港口", "small": "双环岛", "opponent_time": 27.5, "match_outcome": "win"},
                {"slot": 5, "state": "matched", "big": "雄鹰之城", "small": "前往码头", "opponent_time": 32.8, "match_outcome": "pending"},
            ],
        }
        snap = ml.extract_attack_snapshot(synthetic_parsed)
        decision = attack_session.decide_attack_action(
            snap["attack_session_slots"], confirmation="win"
        )
        self.assertEqual(decision["next_action"], "confirm_finish")
        self.assertTrue(decision["early_finish_allowed"])


if __name__ == "__main__":
    unittest.main()
