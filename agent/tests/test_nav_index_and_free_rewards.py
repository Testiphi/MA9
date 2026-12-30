"""Offline unit tests for NavGraph/NavExplorer, FreeRewardsSession, milestone_archive, and HUD resilience."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(_ROOT / "agent"))

from ma9_agent.device_port import CallableDevicePort
from ma9_agent.free_rewards import FreeRewardsSession
from ma9_agent.milestone_archive import (
    ARCHIVE_SUBDIR,
    archive_star_or_unlock,
    detect_star_or_unlock_banner,
    recent_session_events,
    record_session_event,
)
from ma9_agent.nav_index import (
    CANONICAL_NODES,
    NavExplorer,
    NavGraph,
    NavIndexStore,
    identify_screen,
    is_gold_yellow_button,
)
from ma9_agent.navigation import navigation_template, route
from ma9_agent.td_hud_reader import TDProgressReader, is_race_hud_alive, read_nitro_bar

ROOT = Path(__file__).resolve().parents[2]
LIVE_DIR = ROOT / "debug/live-20261219"


def _row(x: int, y: int, w: int, h: int, text: str, conf: float = 0.96) -> dict:
    return {"box": [x, y, w, h], "text": text, "confidence": conf}


def _load_capture(stem: str):
    png = LIVE_DIR / f"{stem}.png"
    js = LIVE_DIR / f"{stem}.json"
    if not (png.is_file() and js.is_file()):
        return None, None
    return cv2.imread(str(png)), json.loads(js.read_text(encoding="utf-8"))


class NavIndexAndFreeRewardsTests(unittest.TestCase):
    def test_nav_graph_shortest_paths_and_modal_escapes(self) -> None:
        graph = NavGraph()
        # 1. From deep special stage -> shop.packs uses Home icon + top bar shortcut
        path1 = graph.plan_route("season.special_stage", "shop.packs")
        self.assertIsNotNone(path1)
        self.assertEqual([e.edge_id for e in path1], ["escape:home_icon", "top_bar:shop.packs"])

        # 2. From missions modal -> home.club closes modal pink X then switches tab
        path2 = graph.plan_route("missions.daily_goals", "home.club")
        self.assertIsNotNone(path2)
        self.assertEqual([e.edge_id for e in path2], ["escape:close_modal", "switch_tab:home.club"])

        # 3. Direct top-bar jump from home.season -> missions.daily_goals
        path3 = graph.plan_route("home.season", "missions.daily_goals")
        self.assertIsNotNone(path3)
        self.assertEqual([e.edge_id for e in path3], ["top_bar:missions.daily_goals"])
        self.assertGreaterEqual(len(CANONICAL_NODES), 24)

    def test_gold_yellow_button_separates_free_from_paid_lime_and_ad_white(self) -> None:
        img = np.zeros((100, 300, 3), dtype=np.uint8)
        img[:, 0:100] = (14, 177, 203)    # Gold-yellow FREE button (BGR)
        img[:, 100:200] = (25, 210, 160)  # Paid lime-green button (BGR)
        img[:, 200:300] = (215, 210, 205) # Ad white button (BGR)

        self.assertTrue(is_gold_yellow_button(img, (10, 10, 90, 90)))
        self.assertFalse(is_gold_yellow_button(img, (110, 10, 190, 90)))
        self.assertFalse(is_gold_yellow_button(img, (210, 10, 290, 90)))

    def test_live_captures_classify_screens_and_extract_only_free_claims(self) -> None:
        # 1. Shop 卡牌包: 2 gold-yellow 免费 buttons, ignores C 50,000 lime-green pack, detects yellow [!] badges
        img_shop, rows_shop = _load_capture("explore_03_club_tab")
        if img_shop is not None:
            obs = identify_screen(img_shop, rows_shop, root=ROOT)
            self.assertEqual(obs.node_id, "shop.packs")
            self.assertTrue(obs.has_top_bar)
            self.assertEqual(obs.balances, (39060, 22062648))
            free_btns = obs.discovered["free_buttons"]
            self.assertEqual(len(free_btns), 2)
            self.assertTrue(all(b["center"][0] < 900 for b in free_btns))  # C 50,000 at x=1067 excluded!
            by_tab = {t["title"]: t["yellow_badge"] for t in obs.discovered["shop_tabs"]}
            self.assertTrue(by_tab.get("卡牌包"))
            self.assertTrue(by_tab.get("狂飙寻宝"))
            self.assertTrue(by_tab.get("特殊赛事"))
            self.assertFalse(by_tab.get("新手专属", True))
            self.assertFalse(by_tab.get("限时钜惠", True))
            self.assertFalse(by_tab.get("热销", True))

        # 2. Shop 特殊赛事 免费福利: 1 gold-yellow 免费 button, ignores white 观看广告
        img_se, rows_se = _load_capture("explore_06_shop_se_free")
        if img_se is not None:
            obs = identify_screen(img_se, rows_se, root=ROOT)
            self.assertEqual(obs.node_id, "shop.packs")
            free_btns = obs.discovered["free_buttons"]
            self.assertEqual(len(free_btns), 1)
            self.assertLess(free_btns[0]["center"][1], 420)  # 观看广告 at y=565 excluded!

        # 3. My Club: club_joined=True + milestone yellow 领取 detected
        img_club, rows_club = _load_capture("explore_10_my_club")
        if img_club is not None:
            obs = identify_screen(img_club, rows_club, root=ROOT)
            self.assertEqual(obs.node_id, "home.club")
            self.assertTrue(obs.discovered["club_joined"])
            self.assertIsNotNone(obs.discovered["club_milestone_point"])

        # 4. Legend Pass: bottom-right 全部领取 detected, ignores left 获取 and mid 购买级别
        img_pass, rows_pass = _load_capture("explore_27_pass_inside")
        if img_pass is not None:
            obs = identify_screen(img_pass, rows_pass, root=ROOT)
            self.assertEqual(obs.node_id, "pass.rewards")
            pt = obs.discovered["claim_all_point"]
            self.assertIsNotNone(pt)
            self.assertGreaterEqual(pt[0], 1050)
            self.assertGreaterEqual(pt[1], 640)

        # 5. Daily Goals: 1 completed yellow 领取 row detected, ignores 3 前往 & 3 观看广告
        img_dg, rows_dg = _load_capture("explore_36_after_missions_close")
        if img_dg is not None:
            obs = identify_screen(img_dg, rows_dg, root=ROOT)
            self.assertEqual(obs.node_id, "missions.daily_goals")
            claims = obs.discovered["claimable_missions"]
            self.assertEqual(len(claims), 1)
            self.assertAlmostEqual(claims[0]["center"][1], 459, delta=15)

        # 6. Shop two-step card pack preview modal ("此包内可能包含的物品" + "免费")
        img_mod, rows_mod = _load_capture("shop_pack_modal_probe")
        if img_mod is not None:
            obs = identify_screen(img_mod, rows_mod, root=ROOT)
            self.assertEqual(obs.node_id, "shop.pack_detail")
            mfree = obs.discovered["modal_free_point"]
            self.assertIsNotNone(mfree)
            self.assertAlmostEqual(mfree[0], 624, delta=12)
            self.assertAlmostEqual(mfree[1], 646, delta=12)

    def test_settle_leaves_a_stable_shop_without_waiting_for_missing_balances(self):
        from unittest.mock import Mock
        from ma9_agent.free_rewards import settle_rewards
        from ma9_agent.nav_index import ScreenObservation
        obs = ScreenObservation("shop.packs", balances=None)
        explorer = Mock(port=object())
        explorer.stop_check.return_value = False
        explorer.observe.return_value = (np.full((720, 1280, 3), 65, np.uint8), [], obs)
        self.assertIs(settle_rewards(explorer, "shop.packs", source="shop", archive=None), obs)
        self.assertEqual(explorer.observe.call_count, 4)
        explorer.tap_canvas.assert_not_called()

    def test_shop_badge_does_not_authorize_unmarked_categories(self):
        from unittest.mock import Mock
        from ma9_agent.nav_index import ScreenObservation

        for landing in ("特殊赛事", "多人游戏", "狂飙寻宝", "卡牌包"):
            tabs = [dict(title=t, active=t == landing, yellow_badge=False)
                    for t in FreeRewardsSession.DEFAULT_SHOP_TABS]
            obs = ScreenObservation("shop.packs", badges={"shop_free_pack": True},
                                    discovered=dict(active_tab=landing, shop_tabs=tabs))
            exp = Mock()
            exp.observe.return_value = None, [], obs
            session = FreeRewardsSession(exp, shop_tabs=(landing,))
            session._claim_visible_shop_free_on_tab = Mock()
            session.process_shop_free_packs()
            self.assertEqual(session._claim_visible_shop_free_on_tab.call_count, int(landing == "卡牌包"))
            exp.tap_canvas.assert_not_called()
            exp.port.swipe.assert_not_called()

    def test_paused_ocr_discards_pixels_and_retries_only_twice(self):
        from unittest.mock import Mock
        from test_nav_geometry import image

        with TemporaryDirectory() as tmp:
            port = Mock(action_epoch=0)
            port.stopping.return_value = False
            port.capture.side_effect = [image() + i for i in range(6)]
            stale = RuntimeError("java.lang.IllegalStateException: capture_stale")
            port.ocr.side_effect = [stale, stale, [], stale, stale, stale]
            exp = NavExplorer(port, Path(tmp), bundle_root=ROOT)
            frame, rows, _ = exp.observe()
            self.assertEqual((int(frame[0, 0, 0]), rows), (37, []))
            self.assertEqual(port.sleep.call_count, 2)
            with self.assertRaisesRegex(RuntimeError, "新画面"):
                exp.observe()
            self.assertEqual(port.capture.call_count, 6)
            self.assertIsNone(exp._last_obs_cache)
            port.tap.assert_not_called()

    def test_nav_explorer_displays_current_balance_without_a_high_water_mark(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/generated").mkdir(parents=True)
            (root / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            frames_balances = [(42094, 22062648), (48094, 22062648), (42094, 2206264), (42094, 22062648)]
            idx = 0

            def cap():
                canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
                canvas[645:705, 680:820] = 235
                canvas[12:46, 642:680] = (230, 140, 20)  # Blue token icon chroma
                return canvas

            def ocr(_img):
                nonlocal idx
                b, c = frames_balances[min(idx, len(frames_balances) - 1)]
                idx += 1
                return [
                    _row(90, 650, 80, 32, "通行证"),
                    _row(300, 650, 80, 32, "赛季赛事"),
                    _row(510, 650, 80, 32, "每日赛事"),
                    _row(720, 650, 80, 32, "多人游戏"),
                    _row(700, 17, 100, 24, f"{b:,}+"),
                    _row(860, 17, 130, 24, f"{c:,}+"),
                ]

            port = CallableDevicePort(capture_fn=cap, ocr_fn=lambda img, _roi: ocr(img), sleep_fn=lambda _: None)
            explorer = NavExplorer(port, root)
            for expected in frames_balances:
                observation = explorer.observe()[2]
                self.assertEqual(explorer.floor_balances, expected)
                self.assertEqual(observation.balances, expected)

            store = NavIndexStore(root)
            store.record_transition("home.multiplayer", "switch_tab:home.club", "home.club", 1200)
            saved = store.save()
            self.assertTrue(saved.is_file())

    def test_unjoined_club_auto_skips_without_clicking_search(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/generated").mkdir(parents=True)
            (root / "data/generated/vehicle_catalog.json").write_text('{"vehicles":[]}', encoding="utf-8")

            taps = []

            def cap():
                canvas = np.zeros((720, 1280, 3), dtype=np.uint8)
                canvas[645:705, 900:1020] = 235  # home.club active
                return canvas

            def ocr(_img):
                return [
                    _row(90, 650, 80, 32, "通行证"),
                    _row(300, 650, 80, 32, "赛季赛事"),
                    _row(510, 650, 80, 32, "每日赛事"),
                    _row(930, 650, 80, 32, "俱乐部"),
                    _row(500, 320, 180, 40, "搜索俱乐部"),
                    _row(700, 17, 100, 24, "39,060+"),
                    _row(860, 17, 130, 24, "22,062,648+"),
                ]

            port = CallableDevicePort(
                capture_fn=cap,
                ocr_fn=lambda img, _roi: ocr(img),
                tap_fn=lambda x, y: (taps.append((x, y)) or True),
                sleep_fn=lambda _: None,
            )
            explorer = NavExplorer(port, root)
            session = FreeRewardsSession(explorer, mode="claim", targets=("club",))
            rep = session.run()
            self.assertIs(rep.club_joined, False)
            self.assertEqual(rep.club_milestones_claimed, 0)
            self.assertEqual(taps, [])

    def test_milestone_archive_saves_deduplicated_star_or_unlock_screenshot(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            frame = np.full((720, 1280, 3), 40, dtype=np.uint8)
            rows = [
                _row(430, 180, 120, 36, "升星就绪!"),
                _row(550, 110, 260, 32, "你有足够的图纸来提升车库了!"),
                _row(780, 505, 180, 34, "Mazda RX-7 Spirit R"),
                _row(400, 630, 90, 32, "稍后查看"),
            ]
            obs = detect_star_or_unlock_banner(frame, rows)
            self.assertIsNotNone(obs)
            self.assertEqual(obs.kind, "star_up_ready")

            p1 = archive_star_or_unlock(root, frame, rows, source="test", now_monotonic=100.0)
            self.assertIsNotNone(p1)
            self.assertTrue(p1.is_file())
            self.assertTrue((root / ARCHIVE_SUBDIR / "records.jsonl").is_file())
            # Deduplicated within 30s window
            self.assertIsNone(archive_star_or_unlock(root, frame, rows, source="test", now_monotonic=110.0))
            # Allowed after 30s window
            self.assertIsNotNone(archive_star_or_unlock(root, frame, rows, source="test", now_monotonic=135.0))

            record_session_event(root, "free_pack", "领取免费包")
            events = recent_session_events(root)
            self.assertGreaterEqual(len(events), 2)
            self.assertTrue(any("领取免费包" in e["display"] for e in events))

    def test_floating_ball_occluding_mp_tab_still_recognizes_home_main_and_daily(self) -> None:
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        # 多人游戏 at x=750 is occluded by a floating ball, but 4 other Home tabs are visible!
        words = [
            _row(95, 655, 90, 32, "传奇通行证"),
            _row(310, 655, 90, 32, "赛季赛事"),
            _row(520, 655, 90, 32, "每日赛事"),
            _row(940, 655, 90, 32, "我的俱乐部"),
            _row(1140, 655, 90, 32, "单人模式"),
        ]
        tpl = navigation_template(ROOT)
        self.assertEqual(route(frame, words, "main", tpl), ("ready", "main_tabs"))
        self.assertEqual(route(frame, words, "daily", tpl), ("ready", "daily_tab"))

    def test_ultrawide_hud_liveness_nitro_and_top_row_progress_fallback(self) -> None:
        # 1. 20:9 ultrawide frame (1600x720): pause icon left-anchored at (51..71, 53),
        #    pink speed badge right-anchored at x + (1600-1280) = x + 320,
        #    nitro bar center-anchored at x + 160!
        uw = np.zeros((720, 1600, 3), dtype=np.uint8)
        uw[53, 51] = (255, 255, 255)
        uw[53, 71] = (255, 255, 255)
        uw[53, 60] = (30, 30, 30)
        for x720, y720 in ((1071, 98), (1071, 127), (1255, 98), (1255, 127)):
            uw[y720, x720 + 320] = (100, 40, 220)  # BGR pink
        # Fill center-anchored nitro bar (x = 438+160 .. 842+160 = 598..1002, y = 38..52) with yellow
        uw[38:52, 598:900] = (15, 220, 245)

        hud = is_race_hud_alive(uw, bgr=True)
        self.assertTrue(hud.alive)
        self.assertTrue(hud.pause_hit)
        self.assertEqual(hud.pink_hits, 4)

        nitro = read_nitro_bar(uw, bgr=True)
        self.assertGreater(nitro.nitro_fill, 0.55)

        # 2. Single-player no-rank top-row progress fallback (y=22..54 instead of y=54..86)
        reader = TDProgressReader()
        with np.load(ROOT / "data/generated/td_progress_digits.npz") as tpl:
            dig4 = tpl["digits"][4]
            dig2 = tpl["digits"][2]
            pct = tpl["pct"]
            y_lo = int(tpl["y_slice"][0])
        solo = np.zeros((720, 1280, 3), dtype=np.uint8)
        # Stamp "42%" into ALT_Y0 (y=22..54) while leaving primary y=54..86 empty!
        x_pct = 50
        h_t, w_p = pct.shape
        w_d = dig4.shape[1]
        y_base = reader.ALT_Y0 + y_lo
        for ch in range(3):
            solo[y_base : y_base + h_t, reader.ROI_X0 + x_pct : reader.ROI_X0 + x_pct + w_p, ch] = np.clip(pct * 255, 0, 255)
            solo[y_base : y_base + h_t, reader.ROI_X0 + x_pct - 16 : reader.ROI_X0 + x_pct - 16 + w_d, ch] = np.clip(dig2 * 255, 0, 255)
            solo[y_base : y_base + h_t, reader.ROI_X0 + x_pct - 32 : reader.ROI_X0 + x_pct - 32 + w_d, ch] = np.clip(dig4 * 255, 0, 255)
        res = reader.read_raw(solo, bgr=True)
        self.assertEqual(res.raw_progress, 42)

    def test_shop_packs_routes_via_home_icon_and_supports_20_9_free_claim_and_safe_exit(self) -> None:
        import tempfile
        import cv2
        from ma9_agent.device_port import CallableDevicePort
        from ma9_agent.nav_index import NavExplorer, ScreenObservation, control_allowed
        from ma9_agent.reward_controls import free_pack

        # 1. shop.packs must exit via escape:home_icon even when obs.has_top_bar is True
        graph = NavGraph()
        path_str = graph.plan_route("shop.packs", "missions.daily_goals")
        self.assertIsNotNone(path_str)
        self.assertEqual([e.edge_id for e in path_str], ["escape:home_icon", "top_bar:missions.daily_goals"])

        obs_shop = ScreenObservation("shop.packs", has_top_bar=True, has_home_icon=True, has_back_arrow=True)
        path_obs = graph.plan_route(obs_shop, "missions.daily_goals")
        self.assertIsNotNone(path_obs)
        self.assertEqual([e.edge_id for e in path_obs], ["escape:home_icon", "top_bar:missions.daily_goals"])

        # 2. 20:9 (1600x720, vivo V2507A) shop frame with 1.25x Home icon & wide 228px paid tile below Home
        f = np.full((720, 1600, 3), 26, dtype=np.uint8)
        f[8:48, 75:1460] = 195  # Bright top bar (not dimmed)
        # Paste 1.25x Home house icon at (1480, 8, 59, 58) -> center (1509, 37)
        tpl = navigation_template(ROOT)
        self.assertIsNotNone(tpl)
        scaled_home = cv2.resize(tpl, (round(47 * 1.25), round(46 * 1.25)), interpolation=cv2.INTER_LINEAR)
        f[8 : 8 + scaled_home.shape[0], 1480 : 1480 + scaled_home.shape[1]] = scaled_home
        # Active left shop tab 狂飙寻宝 gold bar + gold free pack button at (760, 360)
        f[238:262, 68:180] = (14, 190, 220)
        fx, fy = 760, 360
        f[fy - 23 : fy + 23, fx - 105 : fx + 105] = (15, 180, 215)
        # Wide 20:9 paid lime-green button at (1380, 580) with OCR width=228px (> 180px) directly below Home
        px, py = 1380, 580
        f[py - 25 : py + 25, px - 120 : px + 120] = (18, 235, 176)

        rows = [
            _row(60, 88, 120, 24, "限时商品包"),
            _row(60, 163, 90, 24, "卡牌包"),
            _row(60, 238, 110, 24, "狂飙寻宝"),
            _row(60, 338, 70, 24, "货币"),
            _row(fx - 36, fy - 14, 72, 28, "免费"),
            _row(px - 114, py - 16, 228, 32, "购买商品包¥68"),
        ]
        obs = identify_screen(f, rows, root=ROOT)
        self.assertEqual(obs.node_id, "shop.packs")
        self.assertTrue(obs.has_home_icon)

        # Free pack claim succeeds on 20:9 even with 228px paid tile, while paid tile itself stays strictly blocked
        picked = free_pack(f, rows, obs, "狂飙寻宝", ("卡牌包", "狂飙寻宝", "特殊赛事", "多人游戏"))
        self.assertIsNotNone(picked)
        self.assertEqual(picked.point, (fx, fy))
        side = f.copy()
        side[fy-25:fy+25, px-120:px+120] = (18, 235, 176)
        same_row = rows[:-1] + [_row(px-114, fy-16, 228, 32, "购买商品包¥68"),
                               _row(334, 180, 110, 28, "兑换"), _row(435, 100, 90, 24, "广告")]
        self.assertEqual(free_pack(side, same_row, obs, "狂飙寻宝", ("狂飙寻宝",)).point, (fx, fy))
        self.assertFalse(control_allowed(side, same_row, (px, fy), shop_grid=True))
        self.assertFalse(control_allowed(side, same_row+[_row(fx, fy, 33, 16, "兑换")], (fx, fy), shop_grid=True))
        self.assertFalse(control_allowed(f, rows, (px, py), shop_grid=True))
        self.assertFalse(control_allowed(f, rows, (px, py - 210), shop_grid=True))
        self.assertFalse(control_allowed(f, rows, (fx, fy)))  # Without shop_grid=True, money still vetoes

        # Verified top-bar Home / Back exits succeed on 20:9 shop.packs
        self.assertTrue(control_allowed(f, rows, (1509, 37), shop_exit=True))
        self.assertTrue(control_allowed(f, rows, (96, 34), shop_exit=True))
        # Strict safety vetoes on shop_exit: y > 58, nearby spend (<180px), confirmation modal, non-shop page
        self.assertFalse(control_allowed(f, rows, (1509, 90), shop_exit=True))
        self.assertFalse(control_allowed(f, rows + [_row(1260, 174, 228, 32, "购买商品包¥68")], (1509, 37), shop_exit=True))
        self.assertFalse(control_allowed(f, rows + [_row(740, 480, 90, 32, "确认")], (1509, 37), shop_exit=True))
        self.assertFalse(control_allowed(f, rows + [_row(1460, 20, 80, 28, "购买")], (1509, 37), shop_exit=True))

        # End-to-end NavExplorer.execute_edge taps the real 20:9 Home icon and transitions cleanly
        home_frame = np.full((720, 1600, 3), 26, dtype=np.uint8)
        home_rows = [
            _row(95, 655, 90, 32, "传奇通行证"),
            _row(310, 655, 90, 32, "赛季赛事"),
            _row(520, 655, 90, 32, "每日赛事"),
            _row(750, 655, 90, 32, "多人游戏"),
            _row(940, 655, 90, 32, "我的俱乐部"),
            _row(1140, 655, 90, 32, "单人模式"),
        ]
        stream = iter([(f, rows), (f, rows), (home_frame, home_rows), (home_frame, home_rows)])
        cur = {"item": (home_frame, home_rows)}
        taps: list[tuple[int, int]] = []

        def cap():
            cur["item"] = next(stream, (home_frame, home_rows))
            return cur["item"][0]

        with tempfile.TemporaryDirectory() as td:
            port = CallableDevicePort(
                capture_fn=cap,
                ocr_fn=lambda *_: cur["item"][1],
                tap_fn=lambda x, y, *_: taps.append((x, y)) or True,
                map_inputs_to_raw=True,
                sleep_fn=lambda _: None,
            )
            exp = NavExplorer(port, Path(td), bundle_root=ROOT)
            home_edge = next(e for e in exp.graph.edges if e.edge_id == "escape:home_icon")
            after = exp.execute_edge(home_edge)
            self.assertEqual(len(taps), 1)
            self.assertLessEqual(abs(taps[0][0] - 1509), 4)
            self.assertLessEqual(abs(taps[0][1] - 37), 4)
            self.assertTrue(after.node_id.startswith("home."))


if __name__ == "__main__":
    unittest.main()
