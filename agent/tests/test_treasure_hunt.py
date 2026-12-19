"""Offline replay & state-machine unit tests for Treasure Hunt (狂飙寻宝) daily automation."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))

from ma9_agent.device_port import CallableDevicePort
from ma9_agent.free_rewards import FreeRewardsSession
from ma9_agent.nav_index import NavExplorer, NavGraph, identify_screen
from ma9_agent.treasure_hunt import TreasureHuntSession

PROBE_DIR = ROOT / "debug/live-20261219/treasure_holiday_probe"


def _load_probe(stem: str):
    png = PROBE_DIR / f"{stem}.png"
    js = PROBE_DIR / f"{stem}.json"
    if not (png.is_file() and js.is_file()):
        return None, None
    return cv2.imread(str(png)), json.loads(js.read_text(encoding="utf-8"))


def _row(x: int, y: int, w: int, h: int, text: str, conf: float = 0.99) -> dict:
    return {"box": [x, y, w, h], "text": text, "confidence": conf}


class TreasureHuntTests(unittest.TestCase):
    def test_live_treasure_captures_classify_missions_and_board(self) -> None:
        # 1. Missions -> 狂飙寻宝 before toss (8/8 claimable, 投币 0/3, ignores 3x 前往 & 3x 跳过50)
        img_m0, rows_m0 = _load_probe("02_missions_treasure_tab")
        if img_m0 is not None:
            obs = identify_screen(img_m0, rows_m0, root=ROOT)
            self.assertEqual(obs.node_id, "missions.treasure")
            self.assertEqual(obs.discovered["toss_progress"], [0, 3])
            self.assertIsNotNone(obs.discovered["go_event_point"])
            claims = obs.discovered["claimable_missions"]
            self.assertEqual(len(claims), 1)
            self.assertAlmostEqual(claims[0]["center"][1], 354, delta=15)

        # 2. Missions -> 狂飙寻宝 after 1 toss (投币 1/3, 0 claimable)
        img_m1, rows_m1 = _load_probe("63_missions_after_1toss")
        if img_m1 is not None:
            obs = identify_screen(img_m1, rows_m1, root=ROOT)
            self.assertEqual(obs.node_id, "missions.treasure")
            self.assertEqual(obs.discovered["toss_progress"], [1, 3])
            self.assertEqual(obs.discovered["claimable_missions"], [])

        # 3. Treasure Hunt board (准备就绪, 随机币=6, 自选币=0, 0/48圈, 随机1 button, ignores 获取)
        img_b, rows_b = _load_probe("05_treasure_inside_0")
        if img_b is not None:
            obs = identify_screen(img_b, rows_b, root=ROOT)
            self.assertEqual(obs.node_id, "season.treasure_hunt")
            self.assertTrue(obs.discovered["ready"])
            self.assertEqual(obs.discovered["random_coins"], 6)
            self.assertEqual(obs.discovered["select_coins"], 0)
            self.assertEqual(obs.discovered["lap_progress"], "0/48")
            tpt = obs.discovered["random_toss_point"]
            self.assertIsNotNone(tpt)
            self.assertLess(tpt[0], 1110)  # 获取 at x=1201 strictly excluded
            self.assertTrue(obs.discovered["tasks_yellow_badge"])

    def test_nav_graph_routes_between_home_treasure_missions_and_board(self) -> None:
        g = NavGraph()
        p1 = g.plan_route("home.daily", "missions.treasure")
        self.assertIsNotNone(p1)
        self.assertEqual([e.edge_id for e in p1], ["top_bar:missions.daily_goals", "missions_tab:treasure"])

        p2 = g.plan_route("missions.treasure", "season.treasure_hunt")
        self.assertIsNotNone(p2)
        self.assertEqual([e.edge_id for e in p2], ["enter:season.treasure_hunt"])

        p3 = g.plan_route("season.treasure_hunt", "missions.treasure")
        self.assertIsNotNone(p3)
        self.assertEqual([e.edge_id for e in p3], ["open:missions.treasure_from_board"])

    def test_treasure_session_resumes_from_1_of_3_tosses_two_coins_and_claims_reward(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/generated").mkdir(parents=True)
            (root / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            state = {"screen": "home", "toss_done": 1, "random_coins": 6, "post_claimed": False, "settling": 0}
            taps: list[tuple[int, int]] = []

            def make_top_bar_canvas(dimmed: bool = False) -> np.ndarray:
                c = np.zeros((720, 1280, 3), dtype=np.uint8)
                if not dimmed:
                    c[12:46, 642:680] = (230, 140, 20)
                    c[12:46, 700:790] = 255
                else:
                    c[95:125, 1190:1220] = (90, 35, 225)  # Pink close X
                return c

            def cap() -> np.ndarray:
                sc = state["screen"]
                if sc == "home":
                    c = make_top_bar_canvas(False)
                    c[645:705, 480:590] = 235
                    return c
                if sc == "missions":
                    c = make_top_bar_canvas(True)
                    if state["toss_done"] >= 3 and not state["post_claimed"]:
                        # Paint gold-yellow completed 投币 3/3 row at y=585..655
                        c[585:655, 430:1180] = (15, 180, 210)
                    return c
                if sc == "board":
                    c = make_top_bar_canvas(False)
                    c[18:44, 1240:1266] = 240
                    return c
                # reward reveal
                return np.zeros((720, 1280, 3), dtype=np.uint8) + 30

            def ocr(_img, _roi):
                sc = state["screen"]
                if sc == "home":
                    return [
                        _row(90, 650, 80, 32, "通行证"),
                        _row(300, 650, 80, 32, "赛季赛事"),
                        _row(510, 650, 80, 32, "每日赛事"),
                        _row(720, 650, 80, 32, "多人游戏"),
                        _row(700, 17, 100, 24, "39,075+"),
                        _row(860, 17, 130, 24, "22,110,312+"),
                    ]
                if sc == "missions":
                    rows = [
                        _row(122, 97, 43, 27, "成就"),
                        _row(277, 100, 68, 21, "每日目标"),
                        _row(445, 100, 65, 20, "赛季任务"),
                        _row(613, 100, 68, 21, "狂飙寻宝"),
                        _row(73, 183, 256, 38, "狂飙寻宝赛任务"),
                        _row(448, 178, 105, 32, "连环目标"),
                        _row(181, 632, 145, 28, "立即前往赛事"),
                        _row(445, 596, 49, 32, "投币"),
                        _row(445, 644, 48, 31, f"{state['toss_done']}/3"),
                    ]
                    if state["toss_done"] >= 3 and not state["post_claimed"]:
                        rows.append(_row(1104, 616, 56, 32, "领取"))
                    else:
                        rows.extend([_row(928, 622, 49, 30, "前往"), _row(1057, 616, 108, 37, "跳过50")])
                    return rows
                if sc == "board":
                    return [
                        _row(32, 22, 12, 16, "<"),
                        _row(700, 17, 100, 24, "39,075+"),
                        _row(860, 17, 130, 24, "22,110,312+"),
                        _row(236, 194, 77, 24, "0/48圈"),
                        _row(281, 415, 221, 36, "获得特殊奖励还需"),
                        _row(1052, 263, 16, 22, str(state["random_coins"])),
                        _row(1222, 260, 23, 24, "0"),
                        _row(1004, 373, 234, 61, "准备就绪"),
                        _row(1006, 513, 74, 23, "随机日1"),
                        _row(1176, 514, 50, 20, "获取白"),
                        _row(1093, 591, 57, 37, "任务"),
                    ]
                return [
                    _row(520, 100, 240, 36, "你获得了这些奖励"),
                    _row(1080, 640, 110, 42, "继续"),
                ]

            def on_tap(x: int, y: int) -> bool:
                taps.append((x, y))
                sc = state["screen"]
                if sc == "home" and 390 <= x <= 470 and y <= 55:
                    state["screen"] = "missions"
                elif sc == "missions":
                    if 180 <= x <= 330 and 615 <= y <= 675:
                        state["screen"] = "board"
                    elif x >= 1080 and 590 <= y <= 665 and state["toss_done"] >= 3:
                        state["post_claimed"] = True
                        state["random_coins"] += 1
                        state["screen"] = "reveal_missions"
                    elif x >= 1150 and y <= 185:
                        state["screen"] = "board"
                elif sc == "board":
                    if 980 <= x <= 1100 and 495 <= y <= 560:
                        state["random_coins"] -= 1
                        state["toss_done"] += 1
                        state["screen"] = "reveal_board"
                    elif 1070 <= x <= 1180 and 580 <= y <= 645:
                        state["screen"] = "missions"
                    elif x >= 1220 and y <= 60:
                        state["screen"] = "home"
                elif sc == "reveal_board" and x >= 1050 and y >= 610:
                    state["screen"] = "board"
                elif sc == "reveal_missions" and x >= 1050 and y >= 610:
                    state["screen"] = "missions"
                return True

            port = CallableDevicePort(capture_fn=cap, ocr_fn=ocr, tap_fn=on_tap, sleep_fn=lambda _: None)
            exp = NavExplorer(port, root)
            sess = TreasureHuntSession(exp, mode="run", daily_toss_target=3, claim_shop_free=False)
            rep = sess.run()

            self.assertEqual(rep.status, "ok")
            self.assertEqual(rep.initial_toss_progress, [1, 3])
            self.assertEqual(rep.tosses_performed, 2)
            self.assertEqual(rep.final_toss_progress, [3, 3])
            self.assertEqual(len(rep.missions_claimed), 1)
            # Never tapped 获取 (x~1201, y~524) or 跳过50 when unclaimable
            self.assertFalse(any(1160 <= x <= 1250 and 495 <= y <= 560 for x, y in taps))

            # Re-running on same day with 3/3 already done performs 0 tosses
            sess2 = TreasureHuntSession(exp, mode="run", daily_toss_target=3, claim_shop_free=False)
            rep2 = sess2.run()
            self.assertEqual(rep2.status, "daily_target_completed")
            self.assertEqual(rep2.tosses_performed, 0)

    def test_shop_free_rewards_excludes_syndicate_tab_by_default(self) -> None:
        self.assertNotIn("车手联会", FreeRewardsSession.DEFAULT_SHOP_TABS)
        self.assertNotIn("车联", FreeRewardsSession.DEFAULT_SHOP_TABS)
        self.assertEqual(
            set(FreeRewardsSession.DEFAULT_SHOP_TABS),
            {"卡牌包", "狂飙寻宝", "特殊赛事", "多人游戏"},
        )


if __name__ == "__main__":
    unittest.main()
