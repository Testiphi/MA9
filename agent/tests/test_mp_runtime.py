"""Offline unit tests for all-9-league Multiplayer status reading and smart car selection."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
import tempfile
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ma9_agent.models import League
from ma9_agent.runtime_config import RuntimeConfig
from ma9_agent.mp_runtime import (
    MP_DETAIL_PLAY_BTN_ROI_720P,
    MP_DETAIL_TD_OFF_ROI_720P,
    MP_DETAIL_TD_ON_ROI_720P,
    MP_OWNED_TOGGLE_ROI_720P,
    MPCardVisual,
    filter_cards_left_of_divider,
    find_league_dividers,
    infer_league_from_rating,
    is_blueprint_modal_open,
    is_owned_filter_enabled_visual,
    parse_league_from_text,
    read_mp_detail_status,
    read_mp_lobby_status,
    scan_mp_viewport,
    select_mp_car_smart,
)
from ma9_agent.vehicle_screen import LEAGUE_CENTERS


ROOT = Path(__file__).resolve().parents[2]
CAPTURES = ROOT / "captures"


def _read_img(path: Path) -> np.ndarray:
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)


def _make_detail_frame(*, play_lit: bool = True, td_on: bool = True) -> np.ndarray:
    frame = np.full((720, 1280, 3), (40, 20, 15), dtype=np.uint8)
    frame[:48, :58] = 245
    for y in range(16, 44):
        x = 33 + abs(y - 29)
        frame[y, x-2:x+2] = 20
    for x in (181, 205, 228, 252, 275):
        frame[92:101, x-4:x+5] = (45, 200, 250)
    if play_lit:
        x, y, w, h = MP_DETAIL_PLAY_BTN_ROI_720P
        frame[y : y + h, x : x + w] = (18, 250, 195)  # lime green BGR
    if td_on:
        x, y, w, h = MP_DETAIL_TD_ON_ROI_720P
        frame[y : y + h, x : x + w] = (18, 250, 195)
    else:
        x, y, w, h = MP_DETAIL_TD_OFF_ROI_720P
        frame[y : y + h, x : x + w] = (18, 250, 195)
    return frame


def _make_list_frame(league: League, *, owned_on: bool = True, with_card: bool = True, has_oil: bool = True) -> np.ndarray:
    frame = np.full((720, 1280, 3), (45, 20, 10), dtype=np.uint8)
    # Selected league pink underline at y=132
    lx = LEAGUE_CENTERS[int(league)]
    frame[130:135, lx - 15 : lx + 16] = (100, 18, 251)
    # Owned toggle tile
    ox, oy, ow, oh = MP_OWNED_TOGGLE_ROI_720P
    frame[oy : oy + oh, ox : ox + ow] = (45, 20, 10) if owned_on else (245, 245, 245)
    if with_card:
        # One full card at (410, 195, 454, 227)
        x, y, w, h = 410, 195, 454, 227
        frame[y : y + h, x : x + w] = (32, 171, 233)  # gold-maxed card BGR
        if has_oil:
            frame[y + 185 : y + 215, x + 10 : x + 85] = (18, 250, 195)
        else:
            frame[y + 185 : y + 215, x + 10 : x + 85] = (60, 40, 180)
    return frame


class _FakeJob:
    succeeded = True

    def wait(self) -> "_FakeJob":
        return self


class _FakeController:
    def __init__(self, on_action=None) -> None:
        self.actions: list[tuple] = []
        self._on_action = on_action

    def post_click(self, x: int, y: int) -> _FakeJob:
        self.actions.append(("click", x, y))
        if self._on_action:
            self._on_action("click", x, y)
        return _FakeJob()

    def post_swipe(self, x1: int, y1: int, x2: int, y2: int, dur: int) -> _FakeJob:
        self.actions.append(("swipe", x1, y1, x2, y2, dur))
        if self._on_action:
            self._on_action("swipe", x1, y1, x2, y2)
        return _FakeJob()


class _FakeContext:
    def __init__(self, controller: _FakeController) -> None:
        self.tasker = type("Tasker", (), {"controller": controller})()


class IsolatedMPTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.outputs = dict(stats_path=base / "stats.json", race_tape_path=base / "tapes.jsonl",
                            unmatched_log_path=base / "unmatched.jsonl", upload_race_tape_enabled=False)
        network = patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("offline test"))
        self.network = network.start()
        self.addCleanup(network.stop)
        self.addCleanup(self.network.assert_not_called)


class MPRuntimeTest(IsolatedMPTest):
    def test_all_nine_leagues_text_and_rating_parsers(self) -> None:
        cases = (
            ("青铜联赛", League.BRONZE),
            ("SILVER", League.SILVER),
            ("黄金", League.GOLD),
            ("铂金", League.PLATINUM),
            ("翡翠", League.EMERALD),
            ("EMERALD", League.EMERALD),
            ("钻石", League.DIAMOND),
            ("精英", League.ELITE),
            ("宗师", League.MASTER),
            ("GRANDMASTER", League.MASTER),
            ("传奇", League.LEGEND),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_league_from_text(text), expected)

        self.assertEqual(infer_league_from_rating(1504), League.EMERALD)
        self.assertEqual(infer_league_from_rating(1350), League.PLATINUM)
        self.assertEqual(infer_league_from_rating(2450), League.LEGEND)
        self.assertIsNone(infer_league_from_rating(100))

    def test_upper_rotating_title_needs_world_series(self):
        for title in ("幽灵滑流", "幽灵系列赛", "无敌系列赛", "经典"):
            for subtitle in ("世界系列赛", "周末系列赛", "大师系列赛"):
                rows = [dict(text=t, confidence=.99, box=[70, y, 160, 30])
                        for t, y in ((title, 120), (subtitle, 165), ("排行榜", 630), ("里程碑", 635))]
                self.assertEqual(read_mp_lobby_status(rows).on_intro_screen, subtitle == "世界系列赛")

    def test_read_mp_lobby_status_emerald(self) -> None:
        ocr = [
            {"text": "经典系列赛", "confidence": 0.99, "box": [70, 120, 200, 40]},
            {"text": "翡翠", "confidence": 0.95, "box": [72, 305, 45, 25]},
            {"text": "1,504", "confidence": 0.99, "box": [125, 290, 95, 38]},
            {"text": "我的评级分", "confidence": 0.99, "box": [125, 330, 110, 22]},
            {"text": "13,222", "confidence": 0.99, "box": [80, 555, 110, 35]},
            {"text": "247", "confidence": 0.99, "box": [315, 555, 70, 35]},
            {"text": "排行榜", "confidence": 0.99, "box": [140, 635, 90, 30]},
            {"text": "里程碑", "confidence": 0.99, "box": [370, 635, 90, 30]},
            {"text": "奖励", "confidence": 0.99, "box": [600, 635, 80, 30]},
        ]
        st = read_mp_lobby_status(ocr)
        self.assertTrue(st.on_intro_screen)
        self.assertEqual(st.league, League.EMERALD)
        self.assertEqual(st.rating, 1504)
        self.assertEqual(st.rank_position, 13222)
        self.assertEqual(st.milestone_score, 247)

    def test_read_mp_detail_status_playable_td_and_star_up_guard(self) -> None:
        # 1. Playable with TD ON and 4/4 fuel
        d1 = read_mp_detail_status(
            _make_detail_frame(play_lit=True, td_on=True),
            [
                {"text": "4/4", "confidence": 0.99, "box": [510, 650, 60, 28]},
                {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
            ],
        )
        self.assertTrue(d1.playable)
        self.assertTrue(d1.touchdrive_on)
        self.assertEqual((d1.fuel_cur, d1.fuel_max), (4, 4))
        self.assertFalse(d1.blocked_by_star_up_or_unlock)

        # 2. Star-Up / Unlock button MUST be blocked even when green button is lit!
        d2 = read_mp_detail_status(
            _make_detail_frame(play_lit=True, td_on=True),
            [
                {"text": "4/4", "confidence": 0.99, "box": [510, 650, 60, 28]},
                {"text": "升星", "confidence": 0.99, "box": [1080, 640, 60, 30]},
            ],
        )
        self.assertFalse(d2.playable)
        self.assertTrue(d2.blocked_by_star_up_or_unlock)

        # 3. 0/4 fuel is not playable
        d3 = read_mp_detail_status(
            _make_detail_frame(play_lit=True, td_on=False),
            [
                {"text": "0/4", "confidence": 0.99, "box": [510, 650, 60, 28]},
                {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
            ],
        )
        self.assertFalse(d3.playable)
        self.assertFalse(d3.touchdrive_on)

        # 4. A fading PLAY label cannot override the blue-token pixel veto
        mid_fade = _make_detail_frame(play_lit=False, td_on=True)
        mid_fade[622:678, 1000:1210] = (230, 120, 20)  # vivid blue garage behind fading button
        d4 = read_mp_detail_status(
            mid_fade,
            [
                {"text": "3/4", "confidence": 0.99, "box": [510, 650, 60, 28]},
                {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
            ],
        )
        self.assertEqual(d4.blocked_reason, "currency_guard:blue_token_on_play_button")
        self.assertFalse(d4.playable)  # waits for lime button to finish lighting up

        # 5. Non-PLAY price / dense blue-token button MUST still be hard-blocked
        d5_price = read_mp_detail_status(
            _make_detail_frame(play_lit=False, td_on=True),
            [
                {"text": "0/4", "confidence": 0.99, "box": [510, 650, 60, 28]},
                {"text": "10", "confidence": 0.99, "box": [1080, 640, 60, 30]},
            ],
        )
        self.assertTrue(d5_price.blocked_by_star_up_or_unlock)
        self.assertEqual(d5_price.blocked_reason, "currency_guard:price_on_play_button")

        d5_blue = read_mp_detail_status(mid_fade, [])
        self.assertTrue(d5_blue.blocked_by_star_up_or_unlock)
        self.assertEqual(d5_blue.blocked_reason, "currency_guard:blue_token_on_play_button")

    def test_viewport_scanner_owned_toggle_and_divider_filter(self) -> None:
        f_on = _make_list_frame(League.EMERALD, owned_on=True, with_card=True, has_oil=True)
        self.assertTrue(is_owned_filter_enabled_visual(f_on, bgr=True))
        f_off = _make_list_frame(League.EMERALD, owned_on=False, with_card=True, has_oil=False)
        self.assertFalse(is_owned_filter_enabled_visual(f_off, bgr=True))

        vp = scan_mp_viewport(
            f_on,
            ocr_words=[{"text": "4,375", "confidence": 0.98, "box": [430, 235, 80, 25]}],
            bgr=True,
        )
        self.assertEqual(vp["selected_league"], "翡翠")
        self.assertEqual(len(vp["cards"]), 1)
        c = vp["cards"][0]
        self.assertEqual(c.fuel_status, "HAS_OIL")
        self.assertTrue(c.gold_max)
        self.assertEqual(c.rating, 4375)

        # Divider filtering excludes cards to the right of a league divider
        c_left = MPCardVisual(0, (100, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6, 4375, (235, 320))
        c_right = MPCardVisual(0, (700, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6, 4500, (835, 320))
        kept = filter_cards_left_of_divider([c_left, c_right], [600])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].rating, 4375)

    def test_smart_selector_skips_star_up_enables_td_and_never_starts_race(self) -> None:
        state = {"screen": "list", "td_on": False, "clicks": 0}

        def on_action(kind, *args):
            if kind == "click":
                x, y = args
                if y == 106:  # league tab click
                    state["screen"] = "list"
                elif (x, y) == (854, 668):  # TD ON toggle
                    state["td_on"] = True
                elif (x, y) == (40, 30):  # back to list
                    state["screen"] = "list"
                elif y >= 195:  # tapped a car card
                    state["clicks"] += 1
                    state["screen"] = "detail"
            elif kind == "swipe":
                state["screen"] = "list"

        ctrl = _FakeController(on_action=on_action)
        ctx = _FakeContext(ctrl)

        def fake_cap(_ctx):
            if state["screen"] == "detail":
                return _make_detail_frame(play_lit=True, td_on=state["td_on"])
            frame = _make_list_frame(League.EMERALD, owned_on=True, with_card=True, has_oil=True)
            frame[431:658, 410:864] = frame[195:422, 410:864]
            return frame

        def fake_ocr(_ctx, _frame, _roi):
            if state["screen"] == "detail":
                # First opened car is blocked by Star-Up; second is playable!
                btn = "升星" if state["clicks"] == 1 else "开始"
                return [
                    {"text": "4/4", "confidence": 0.99, "box": [510, 650, 60, 28]},
                    {"text": btn, "confidence": 0.99, "box": [1080, 640, 60, 30]},
                ]
            return [{"text": score, "confidence": 0.98, "box": [430, y, 80, 25]}
                    for score, y in (("4,375", 235), ("4,370", 471))]

        res = select_mp_car_smart(
            ctx,
            League.EMERALD,
            ensure_owned_filter=True,
            auto_enable_td=True,
            max_pages_per_league=3,
            capture_fn=fake_cap,
            ocr_fn=fake_ocr,
            sleep=lambda _s: None,
        )
        self.assertEqual(res["status"], "selected_ready")
        self.assertFalse(res["starts_race"])
        self.assertEqual(res["star_up_skips"], 1)
        self.assertTrue(res["detail"]["touchdrive_on"])
        # Confirm Start Race button was NEVER clicked
        self.assertFalse(any(a[0] == "click" and a[1] >= 980 and a[2] >= 615 for a in ctrl.actions))

    def test_real_detail_captures_td_and_fuel(self) -> None:
        td_on_img = CAPTURES / "多人游戏_车辆详情_Ferrari J50_可开始_TouchDrive开.png"
        td_off_img = CAPTURES / "多人游戏_车辆详情_Ferrari J50_可开始_TouchDrive关.png"
        if td_on_img.is_file():
            d = read_mp_detail_status(_read_img(td_on_img), bgr=True)
            self.assertTrue(d.play_button_lit)
            self.assertTrue(d.touchdrive_on)
        if td_off_img.is_file():
            d = read_mp_detail_status(_read_img(td_off_img), bgr=True)
            self.assertTrue(d.play_button_lit)
            self.assertFalse(d.touchdrive_on)

    def test_blueprint_modal_detector(self) -> None:
        # Synthetic blueprint modal: no league underline + pink top-right close X
        modal = np.full((720, 1280, 3), (50, 25, 10), dtype=np.uint8)
        modal[50:115, 1145:1210] = (90, 20, 235)  # pink triangle BGR
        modal[70:95, 1170:1185] = (255, 255, 255)  # white X strokes
        self.assertTrue(is_blueprint_modal_open(modal, bgr=True))
        # Real car list with league underline is never misclassified as blueprint modal
        self.assertFalse(is_blueprint_modal_open(_make_list_frame(League.EMERALD), bgr=True))

    def test_runtime_config_named_strategy_shortcuts_and_mp_loop_dry_run(self) -> None:
        from ma9_agent.engine.evidence import Car, PageCatalog
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
        from ma9_agent.engine.mp_pages import multiplayer_pages

        cfg = RuntimeConfig.load(ROOT)
        self.assertEqual(cfg.load_race_strategies("gauntlet").total_tracks, 83)
        self.assertEqual(cfg.load_race_strategies("multiplayer").total_tracks, 178)
        cat_all = cfg.load_race_strategies("all_261")
        self.assertEqual(cat_all.total_tracks, 261)

        # State-engine preview reads Emerald lobby -> opens garage -> chooses car -> verifies detail -> stops with 0 starts
        state = {"screen": "intro"}
        t = [0.0]

        class Clock:
            def monotonic(self): return t[0]
            def wall(self): return 1000.0 + t[0]
            def sleep(self, dt): t[0] += dt

        clock = Clock()
        taps: list[tuple[int, int]] = []

        def on_tap(x: int, y: int) -> bool:
            taps.append((x, y))
            if state["screen"] == "intro" and x >= 972 and y >= 608:
                state["screen"] = "list"
            return True

        intro_img = np.zeros((720, 1280, 3), dtype=np.uint8)
        intro_img[18:43, 648:673] = (240, 128, 20)
        detail_img = _make_detail_frame(play_lit=True, td_on=True)
        detail_img[18:43, 648:673] = (240, 128, 20)
        list_img = _make_list_frame(League.EMERALD, owned_on=True, with_card=True, has_oil=True)

        def fake_cap():
            clock.sleep(0.02)
            if state["screen"] == "detail":
                return detail_img
            if state["screen"] == "list":
                return list_img
            return intro_img

        def fake_ocr(_frame):
            clock.sleep(0.18)
            if state["screen"] == "intro":
                return [
                    {"text": "31,199+", "confidence": 0.99, "box": [700, 18, 95, 32]},
                    {"text": "8,732,980+", "confidence": 0.99, "box": [860, 18, 130, 32]},
                    {"text": "翡翠", "confidence": 0.96, "box": [72, 305, 45, 25]},
                    {"text": "1,504", "confidence": 0.99, "box": [125, 290, 95, 38]},
                    {"text": "247", "confidence": 0.99, "box": [315, 555, 70, 35]},
                    {"text": "排行榜", "confidence": 0.99, "box": [140, 635, 90, 30]},
                    {"text": "经典系列赛", "box": [70, 120, 200, 40], "confidence": 0.99},
                    {"text": "里程碑", "confidence": 0.99, "box": [370, 635, 90, 30]},
                    {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
                ]
            if state["screen"] == "detail":
                return [
                    {"text": "31,199+", "confidence": 0.99, "box": [700, 18, 95, 32]},
                    {"text": "8,732,980+", "confidence": 0.99, "box": [860, 18, 130, 32]},
                    {"text": "LEGO TECHNIC", "confidence": 0.99, "box": [173, 109, 150, 22]},
                    {"text": "BUGATTI CHIRON", "confidence": 0.99, "box": [173, 133, 180, 26]},
                    {"text": "4,432", "confidence": 0.99, "box": [950, 120, 80, 24]},
                    {"text": "4/4", "confidence": 0.99, "box": [510, 650, 60, 28]},
                    {"text": "TOUCHDRIVE", "confidence": 0.99, "box": [860, 626, 95, 22]},
                    {"text": "开始", "confidence": 0.99, "box": [1080, 640, 60, 30]},
                ]
            return [dict(text="车辆选择", box=[80, 72, 130, 32], confidence=.99)]

        class Port:
            def choose(self, league: str) -> Selection:
                self_outer.assertEqual(league, "翡翠")
                state["screen"] = "detail"
                return Selection(Choice.READY, "selected_ready", 4432,
                                 facts={"league": "翡翠"},
                                 car=Car(("LEGO TECHNIC BUGATTI CHIRON",), 4432, 4, 4))

            def drive(self, entered, *, joining: bool) -> Drive:
                raise AssertionError("preview must never drive")

        self_outer = self
        cat = PageCatalog(multiplayer_pages(ROOT))
        obs = Observer(fake_cap, fake_ocr, cat, clock, lambda: False)
        ledger = StartLedger(self.outputs["stats_path"].parent / "starts.jsonl", clock.wall)
        gw = Gateway(obs, on_tap, ledger)
        outcome = MultiplayerJob(gw, clock, Port(), Goal(), preview=True).run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "preview"))
        self.assertEqual(len(ledger.entries), 0)
        self.assertEqual(outcome.facts["lobby"]["league"], "翡翠")
        self.assertEqual(outcome.facts["car_score"], 4432)

    def test_custom_priority_strategy_full_star_fallback_and_session_stats(self) -> None:
        from ma9_agent.mp_runtime import load_mp_car_selection_strategy, match_priority_car_index
        from ma9_agent.mp_stats import (
            MPSessionStats,
            RaceTapeRecord,
            parse_settlement_rewards,
            parse_top_bar_currencies,
            upload_race_tape,
        )

        strat = load_mp_car_selection_strategy(ROOT)
        self.assertEqual(strat["fallback_mode"], "rating_reverse")
        emerald = strat["leagues"]["翡翠"]
        aliases = strat["name_aliases"]
        # Priority matching with accents, typos, and Lego isolation
        self.assertEqual(match_priority_car_index("LOTUS E-R9", emerald, aliases=aliases), 0)
        self.assertEqual(match_priority_car_index("LAMBORGHINI REVUELTO", emerald, aliases=aliases), 1)
        self.assertEqual(match_priority_car_index("MCMURTRY SPÉIRLING", emerald, aliases=aliases), 2)
        self.assertEqual(match_priority_car_index("LEGO TECHNIC LAMBORGHINI REVUELTO", emerald, aliases=aliases), 4)
        self.assertEqual(
            match_priority_car_index("PAGANI ZONDA CHINQUE", emerald, aliases=aliases),
            8,
        )

        # Sorting: Priority car > current rating regardless of stars
        c_prio = MPCardVisual(0, (100, 195, 450, 227), True, "HAS_OIL", 1000, False, False, 5, 6, 4050, (230, 320), priority_index=1)
        c_full = MPCardVisual(0, (700, 195, 450, 227), True, "HAS_OIL", 1000, True, False, 6, 6, 4432, (830, 320), priority_index=None)
        c_part = MPCardVisual(0, (700, 432, 450, 227), True, "HAS_OIL", 1000, False, False, 4, 6, 4500, (830, 557), priority_index=None)
        ordered = sorted([c_part, c_full, c_prio], key=lambda c: c.rank_sort_key(), reverse=True)
        self.assertEqual(ordered, [c_prio, c_part, c_full])

        # Currency + settlement stats + opt-in race tape upload (disabled by default)
        cur = parse_top_bar_currencies([
            {"text": "31,199+", "box": [700, 18, 95, 32]},
            {"text": "8,732,980+", "box": [860, 18, 130, 32]},
        ])
        self.assertEqual(cur, {"blue_tokens": 31199, "coins": 8732980})
        rew = parse_settlement_rewards([
            {"text": "第4", "box": [50, 55, 80, 40]},
            {"text": "你的用时 01:21:899", "box": [240, 110, 220, 28]},
            {"text": "总金币", "box": [62, 467, 140, 45]},
            {"text": "2,760", "box": [90, 535, 110, 38]},
        ])
        self.assertEqual(rew, {"coins_earned": 2760, "finish_rank": 4, "race_time": "01:21:899"})

        stats = MPSessionStats(started_at=1000.0)
        stats.observe_currencies(coins=8723320, blue_tokens=31199)
        stats.observe_currencies(coins=8732980, blue_tokens=31227)
        stats.observe_lobby(league="白金", rating=1423, milestone_score=1000, rank_position=14500)
        stats.observe_lobby(league="翡翠", rating=1451, milestone_score=1320, rank_position=14100)
        stats.matches_started = 2
        stats.record_match_result(
            completed=True,
            car_label="REVUELTO",
            used_priority_car=True,
            track_key="樱花港/工业革命",
            strategy_matched=True,
            fired_actions=24,
            settlement_coins=2760,
            finish_rank=1,
            selection_elapsed_s=4.5,
            race_elapsed_s=81.9,
            cycle_elapsed_s=155.0,
        )
        stats.record_match_result(
            completed=True,
            car_label="AUTENTICA",
            used_priority_car=False,
            track_key="摩登城市/上城区",
            strategy_matched=False,
            settlement_coins=6160,
            finish_rank=3,
            selection_elapsed_s=9.5,
            race_elapsed_s=105.1,
            cycle_elapsed_s=175.0,
        )
        stats.record_popups_dismissed(3)
        d_stats = stats.to_dict()
        self.assertEqual(stats.coins_earned_best, 9660)
        self.assertEqual(stats.blue_tokens_spent, 0)
        self.assertEqual(stats.blue_tokens_gained, 28)
        self.assertEqual(stats.rating_delta, 28)
        self.assertEqual((d_stats["league_start"], d_stats["league_latest"]), ("白金", "翡翠"))
        self.assertEqual((d_stats["rating_min"], d_stats["rating_max"]), (1423, 1451))
        self.assertEqual(d_stats["milestone_score_earned"], 320)
        self.assertEqual(d_stats["rank_position_delta"], 400)
        self.assertEqual(d_stats["win_rate"], 0.5)
        self.assertEqual(d_stats["podium_rate"], 1.0)
        self.assertEqual(d_stats["avg_finish_rank"], 2.0)
        self.assertEqual(d_stats["rank_histogram"], {"1": 1, "3": 1})
        self.assertEqual((d_stats["priority_car_hits"], d_stats["fallback_car_hits"]), (1, 1))
        self.assertEqual(d_stats["strategy_match_rate"], 0.5)
        self.assertEqual(d_stats["total_strategy_actions_fired"], 24)
        self.assertEqual(d_stats["avg_selection_s"], 7.0)
        self.assertEqual(d_stats["current_clean_streak"], 2)
        self.assertEqual(d_stats["popups_dismissed"], 3)
        self.assertIn("翡翠 1,451 (+28)", d_stats["summary_line"])
        self.assertIn("系列赛分 1,320 (+320)", d_stats["summary_line"])

        tape = RaceTapeRecord(1, "2026-12-12T03:00:00", "classic_mp", "翡翠", 4375, 6, True, "樱花港", "工业革命", True, "scouted", 99, 12, 0, 81.9, 4, "01:21:899", {"nitro_tap": 3}, "finished_race")
        self.assertEqual(upload_race_tape(None, tape), {"uploaded": False, "reason": "disabled", "count": 0})

    def test_world_series_intro_wipe_is_not_a_league_underline(self) -> None:
        from ma9_agent.mp_runtime import mp_car_list_league
        from ma9_agent.vehicle_screen import selected_league as raw_league
        for height in (720, 802):
            image = np.full((height,1280,3), (17,10,10), dtype=np.uint8)
            image[120:345,4:570] = (78,0,255)
            image[57:176,1040:1122] = (78,0,255)
            self.assertIsNotNone(raw_league(image))
            self.assertIsNone(mp_car_list_league(image))
            self.assertIsNone(mp_car_list_league(image[:,:,::-1], bgr=False))
            image[:] = (17,10,10)
            image[130:135,545:576] = (78,0,255)
            self.assertIsNotNone(mp_car_list_league(image))

    def test_mp_car_list_league_rejects_post_race_confetti_false_positive(self) -> None:
        from ma9_agent.mp_runtime import mp_car_list_league

        # Simulate bright 3D post-race result screen with stray pink confetti at Diamond tab (x=837, y=132)
        # AND bottom-right neon-lime "继续" button -> MUST return None!
        img = np.full((720, 1280, 3), (180, 175, 170), dtype=np.uint8)
        img[130:136, 825:850] = (90, 20, 240)  # stray pink confetti pixel under Diamond tab
        img[615:690, 980:1240] = (40, 240, 195)  # neon-lime 继续 button
        self.assertIsNone(mp_car_list_league(img, bgr=True))
        # Valid dark-navy Car List still returns League.EMERALD cleanly
        self.assertEqual(mp_car_list_league(_make_list_frame(League.EMERALD), bgr=True), League.EMERALD)

    def test_universal_mp_options_stop_rules_and_param_resolver(self) -> None:
        from ma9_agent.mp_runtime import (
            build_dynamic_reward_picker,
            build_effective_car_strategy,
            check_mp_stop_condition,
            parse_custom_priority_cars,
        )
        import runtime_action

        # 1. Custom car parsing & strategy modes
        self.assertEqual(
            parse_custom_priority_cars("E-R9, REVUELTO，SPEIRLING\nE-R9; PANTHER"),
            ["E-R9", "REVUELTO", "SPEIRLING", "PANTHER"],
        )
        base = {"leagues": {"翡翠": ["PANTHER", "SABRE"]}, "zero_swipe_fast_reuse": True, "allow_lower_league_fallback": True}
        fs = build_effective_car_strategy(base, car_selection_mode="full_star_reverse", zero_swipe_fast_reuse=False)
        self.assertEqual(fs["leagues"], {})
        self.assertFalse(fs["zero_swipe_fast_reuse"])
        ci = build_effective_car_strategy(
            base,
            car_selection_mode="custom_inline",
            custom_priority_cars="REVUELTO, PANTHER",
            allow_lower_league_fallback=False,
        )
        self.assertEqual(ci["leagues"]["翡翠"][:3], ["REVUELTO", "PANTHER", "SABRE"])
        self.assertFalse(ci["allow_lower_league_fallback"])

        # 2. Dynamic reward pickers
        self.assertIsNone(build_dynamic_reward_picker("avoid_red_trade"))
        cands = [
            {"index": 0, "has_red_trade_badge": True, "texts": ["DS E-Tense Performance", "交易价格:"]},
            {"index": 1, "has_red_trade_badge": True, "texts": ["MERCEDES-BENZ", "CLK-GTR", "交易价格:"]},
            {"index": 2, "has_red_trade_badge": True, "texts": ["MASERATI", "MC12", "交易价格:"]},
            {"index": 3, "has_red_trade_badge": False, "texts": ["TOYOTA", "GR SUPRA 2023"]},
            {"index": 4, "has_red_trade_badge": True, "texts": ["Praga", "BOHEMA", "交易价格:"]},
        ]
        self.assertEqual(build_dynamic_reward_picker("leftmost")(cands), 0)
        self.assertEqual(build_dynamic_reward_picker("fixed_slot", 4)(cands), 3)
        self.assertEqual(build_dynamic_reward_picker("fixed_slot", 99)(cands), 4)
        self.assertEqual(build_dynamic_reward_picker("by_car_name", preferred_cars="MC12, GR SUPRA 2023")(cands), 3)
        # A maxed favourite cannot displace an unconverted blueprint.
        self.assertIsNone(build_dynamic_reward_picker("by_car_name", preferred_cars="BOHEMA, CLK-GTR")(cands))
        self.assertIsNone(build_dynamic_reward_picker("by_car_name", preferred_cars="UNKNOWN CAR")(cands))

        # 3. Auto-stop conditions
        self.assertEqual(check_mp_stop_condition(stop_rule="none", league="传奇", rating=2600), (False, None))
        hit_lg, _ = check_mp_stop_condition(stop_rule="target_league", league="钻石", target_league="翡翠")
        self.assertTrue(hit_lg)
        miss_lg, _ = check_mp_stop_condition(stop_rule="target_league", league="白金", target_league="翡翠")
        self.assertFalse(miss_lg)
        hit_rt, _ = check_mp_stop_condition(stop_rule="target_rating", rating=1920, target_rating=1900)
        self.assertTrue(hit_rt)
        hit_ms, _ = check_mp_stop_condition(stop_rule="target_milestone", milestone_score=30500, target_milestone=30000)
        self.assertTrue(hit_ms)
        hit_rk, _ = check_mp_stop_condition(stop_rule="target_rank", rank_position=420, target_rank=500)
        self.assertTrue(hit_rk)
        hit_or, _ = check_mp_stop_condition(
            stop_rule="league_or_rank", league="翡翠", rank_position=420, target_league="传奇", target_rank=500
        )
        self.assertTrue(hit_or)
        miss_and, _ = check_mp_stop_condition(
            stop_rule="league_and_rank", league="翡翠", rank_position=420, target_league="传奇", target_rank=500
        )
        self.assertFalse(miss_and)
        hit_and, _ = check_mp_stop_condition(
            stop_rule="league_and_rank", league="传奇", rank_position=420, target_league="传奇", target_rank=500
        )
        self.assertTrue(hit_and)

        # 4. Multi-node attach param resolver preserves all independent options cleanly
        node_map = {
            "多人_配置_运行模式": {"attach": {"allow_start_race": True}},
            "多人_配置_运行局数": {"attach": {"max_rounds": 10}},
            "多人_配置_自定义局数": {"attach": {"max_rounds": 25}},
            "多人_配置_达标停止": {"attach": {"stop_rule": "target_rating"}},
            "多人_配置_目标评级分": {"attach": {"stop_target_rating": 2100}},
            "多人_配置_选车方案": {"attach": {"car_selection_mode": "custom_inline"}},
            "多人_配置_自定义车单": {"attach": {"custom_priority_cars": "E-R9, REVUELTO"}},
            "多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "fixed_slot"}},
            "多人_配置_动态奖励卡位": {"attach": {"dynamic_reward_slot": 3}},
        }
        fake_ctx = type("Ctx", (), {"get_node_data": staticmethod(lambda name: node_map.get(name))})()
        resolved = runtime_action.resolve_mp_loop_params(fake_ctx, '{"max_rounds": 1, "allow_start_race": false}')
        self.assertTrue(resolved["allow_start_race"])
        self.assertEqual(resolved["max_rounds"], 25)
        self.assertEqual(resolved["stop_rule"], "target_rating")
        self.assertEqual(resolved["stop_target_rating"], 2100)
        self.assertEqual(resolved["car_selection_mode"], "custom_inline")
        self.assertEqual(resolved["custom_priority_cars"], "E-R9, REVUELTO")
        self.assertEqual(resolved["dynamic_reward_mode"], "fixed_slot")
        self.assertEqual(resolved["dynamic_reward_slot"], 3)

        # 5. State-engine Goal respects target auto-stop on Intro before tapping Start
        from ma9_agent.engine.bridge import classic_goal_from_params
        from ma9_agent.engine.evidence import PageCatalog
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.mp_flow import MultiplayerJob
        from ma9_agent.engine.mp_pages import multiplayer_pages

        t = [0.0]

        class Clock:
            def monotonic(self): return t[0]
            def wall(self): return 1000.0 + t[0]
            def sleep(self, dt): t[0] += dt

        clock = Clock()
        taps: list[tuple[int, int]] = []
        intro_ocr = [
            {"text": "31,199+", "confidence": 0.99, "box": [700, 18, 95, 32]},
            {"text": "8,732,980+", "confidence": 0.99, "box": [860, 18, 130, 32]},
            {"text": "翡翠", "confidence": 0.96, "box": [72, 305, 45, 25]},
            {"text": "1,520", "confidence": 0.99, "box": [125, 290, 95, 38]},
            {"text": "12,300", "confidence": 0.99, "box": [80, 555, 110, 35]},
            {"text": "8,500", "confidence": 0.99, "box": [315, 555, 95, 35]},
            {"text": "排行榜", "confidence": 0.99, "box": [140, 635, 90, 30]},
            {"text": "经典系列赛", "box": [70, 120, 200, 40], "confidence": 0.99},
            {"text": "里程碑", "confidence": 0.99, "box": [370, 635, 90, 30]},
        ]
        cat = PageCatalog(multiplayer_pages(ROOT))
        obs = Observer(lambda: (clock.sleep(0.02) or np.zeros((720, 1280, 3), dtype=np.uint8)),
                       lambda _im: (clock.sleep(0.18) or list(intro_ocr)), cat, clock, lambda: False)
        ledger = StartLedger(self.outputs["stats_path"].parent / "goal_starts.jsonl", clock.wall)
        gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, ledger)
        goal = classic_goal_from_params({"allow_start_race": True, "stop_rule": "target_rating", "stop_target_rating": 1500})

        class NullPort:
            def choose(self, _lg): raise AssertionError("must stop before selection")
            def drive(self, *_a, **_k): raise AssertionError("must stop before race")

        out = MultiplayerJob(gw, clock, NullPort(), goal, protect=False).run()
        self.assertEqual((out.kind, out.result), ("finished", "goal"))
        self.assertEqual(out.facts["rating"], 1520)
        self.assertEqual(taps, [])
        self.assertEqual(len(ledger.entries), 0)

    def test_race_tape_v2_compact_packet_and_gzip_ratio(self) -> None:
        import gzip
        import json
        from ma9_agent.mp_stats import (
            RaceTapeRecord,
            build_race_tape_upload_payload,
            parse_race_time_ms,
        )
        from ma9_agent.td_race_adapter import compute_strategy_fingerprint

        self.assertEqual(parse_race_time_ms("01:21:899"), 81899)
        self.assertEqual(parse_race_time_ms("00:36.433"), 36433)
        self.assertIsNone(parse_race_time_ms("invalid"))

        fp = compute_strategy_fingerprint({
            "city": "樱花港",
            "track": "工业革命",
            "status": "scouted",
            "actions": [{"p": 10, "action": "nitro", "level": "sw"}],
        })
        self.assertIsNotNone(fp)
        self.assertEqual(len(fp), 12)

        splits = [[i * 1600, i * 2, (i * 13) % 100, "S" if i % 5 == 0 else "P"] for i in range(1, 50)]
        events = [[i * 2200, min(98, i * 3), "N2" if i % 2 == 0 else "D+", 85, "S", f"act#{i}:sw"] for i in range(1, 35)]
        rec = RaceTapeRecord(
            schema_version=2,
            timestamp="2026-12-12T09:30:00",
            mode="classic_mp",
            league="翡翠",
            car_rating=4375,
            car_stars=6,
            car_gold_max=True,
            city="樱花港",
            track="工业革命",
            strategy_matched=True,
            strategy_status="scouted",
            accepted_progress=99,
            fired_actions=24,
            missed_actions=0,
            race_elapsed_s=81.9,
            finish_rank=1,
            race_time="01:21:899",
            touch_counts={"nitro_double_tap": 12, "drift_down": 6, "route_tap": 0},
            status="finished_race",
            car_name="LAMBORGHINI REVUELTO",
            car_stars_total=6,
            car_priority_index=1,
            lobby_rating=1451,
            track_match_method="alias",
            strategy_sha256_12=fp,
            planned_actions=24,
            ticks=1250,
            hud_liveness_hits=1200,
            stop_reason="screen:result",
            progress_splits=splits,
            control_events=events,
        )
        pkt = rec.to_compact_packet()
        self.assertEqual(pkt["schema"], "ma9-race-tape-v2")
        self.assertEqual(pkt["v"], 2)
        self.assertEqual(pkt["car"]["name"], "LAMBORGHINI REVUELTO")
        self.assertEqual(pkt["car"]["rank"], 4375)
        self.assertEqual(pkt["strategy"]["sha12"], fp)
        self.assertEqual(pkt["result"]["time_ms"], 81899)
        self.assertNotIn("route_tap", pkt["result"]["touches"])  # zero counts omitted
        self.assertEqual(len(pkt["splits"]), 49)
        self.assertEqual(len(pkt["events"]), 34)

        wire, raw_len, cnt = build_race_tape_upload_payload([rec], compress=True)
        self.assertEqual(cnt, 1)
        self.assertLess(len(wire), raw_len)
        self.assertLess(len(wire), 1500)  # < 1.5 KB gzipped even with 49 splits + 34 events!
        decoded = json.loads(gzip.decompress(wire).decode("utf-8"))
        self.assertEqual(decoded["schema"], "ma9-race-tape-batch-v2")
        self.assertEqual(decoded["tapes"][0]["id"], pkt["id"])


class TestMPNavOwnedFilterAndStopGuards(IsolatedMPTest):
    """Regression tests for owned-filter async reset, Car-List/Home entry, and instant stop."""

    def test_owned_filter_async_reset_to_bronze_never_clicks_stale_bronze_car(self) -> None:
        from ma9_agent.mp_runtime import MP_OWNED_TOGGLE_TAP_720P

        plat_unowned = _make_list_frame(League.PLATINUM, owned_on=False, with_card=True, has_oil=True)
        bronze_owned = _make_list_frame(League.BRONZE, owned_on=True, with_card=True, has_oil=True)
        bronze_owned[220:320, 440:640] = (120, 90, 40)  # Distinct grid fingerprint vs Platinum
        plat_owned = _make_list_frame(League.PLATINUM, owned_on=True, with_card=True, has_oil=True)
        plat_owned[220:320, 440:640] = (40, 140, 210)
        for listing in (plat_unowned, plat_owned, bronze_owned):
            listing[:50] = 235
            listing[18:43, 648:673] = (240, 128, 20)
        detail = _make_detail_frame(play_lit=True, td_on=True)

        state = {"screen": "plat_unowned", "toggled_ticks": 0, "tapped_bronze": False}

        def on_action(kind, *args):
            if kind == "click":
                x, y = args
                if (x, y) == MP_OWNED_TOGGLE_TAP_720P:
                    state["screen"] = "toggling"
                    state["toggled_ticks"] = 0
                elif y == 106:  # League tab click (anchoring back to Platinum/Emerald)
                    state["screen"] = "plat_owned"
                elif 410 <= x <= 864 and 195 <= y <= 422:
                    if state["screen"] == "bronze_owned":
                        state["tapped_bronze"] = True
                    elif state["screen"] == "plat_owned":
                        state["screen"] = "detail"
            elif kind == "swipe":
                if state["screen"] == "plat_owned":
                    state["screen"] = "plat_owned"

        def capture_fn(_ctx):
            if state["screen"] == "toggling":
                state["toggled_ticks"] += 1
                # Simulate async 2-tick lag before the game finishes filtering and jumps to Bronze!
                if state["toggled_ticks"] >= 2:
                    state["screen"] = "bronze_owned"
                    return bronze_owned
                return plat_unowned
            return {
                "plat_unowned": plat_unowned,
                "bronze_owned": bronze_owned,
                "plat_owned": plat_owned,
                "detail": detail,
            }[state["screen"]]

        def ocr_fn(_ctx, img, roi):
            if img is detail:
                return [
                    {"text": "开始", "box": [1070, 635, 90, 35], "confidence": 0.99},
                    {"text": "5/5", "box": [540, 645, 70, 30], "confidence": 0.99},
                ]
            title = "CHEVROLET CAMARO LT" if img is bronze_owned else "VANDA ELECTRICS DENDROBIUM"
            return [{"text": title, "box": [690, 300, 150, 30], "confidence": 0.99},
                    {"text": "车辆选择", "box": [90, 74, 142, 35], "confidence": 0.99},
                    {"text": "123+", "box": [700, 10, 62, 28], "confidence": 0.99},
                    {"text": "1,800+", "box": [880, 10, 90, 28], "confidence": 0.99}]

        ctx = _FakeContext(_FakeController(on_action=on_action))
        res = select_mp_car_smart(
            ctx,
            League.PLATINUM,
            ensure_owned_filter=True,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=lambda _: None,
        )
        self.assertEqual(res["status"], "selected_ready")
        self.assertEqual(res["league"], "白金")
        self.assertFalse(state["tapped_bronze"], "Must NEVER tap Bronze Camaro LT after owned-filter async reset")

    def test_stale_frame_guard_aborts_tap_when_viewport_shifts_mid_ocr(self) -> None:
        plat_frame = _make_list_frame(League.PLATINUM, owned_on=True, with_card=True, has_oil=True)
        bronze_frame = _make_list_frame(League.BRONZE, owned_on=True, with_card=True, has_oil=True)
        bronze_frame[220:320, 440:640] = (180, 60, 40)

        state = {"shifted": False, "card_taps": 0}

        def on_action(kind, *args):
            if kind == "click":
                x, y = args
                if 410 <= x <= 864 and 195 <= y <= 422:
                    state["card_taps"] += 1

        def capture_fn(_ctx):
            return bronze_frame if state["shifted"] else plat_frame

        def ocr_fn(_ctx, img, roi):
            # Simulate the game asynchronously jumping to Bronze WHILE OCR is running!
            state["shifted"] = True
            return [{"text": "INVENCIBLE", "box": [690, 300, 150, 30], "confidence": 0.99}]

        ctx = _FakeContext(_FakeController(on_action=on_action))
        res = select_mp_car_smart(
            ctx,
            League.PLATINUM,
            ensure_owned_filter=False,
            selection_strategy={"allow_lower_league_fallback": False},
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
            sleep=lambda _: None,
        )
        self.assertEqual(state["card_taps"], 0, "Stale-frame guard must abort tap when viewport shifts during OCR")
        self.assertEqual(res["status"], "no_playable_car_found")

    def test_start_directly_on_car_list_backs_to_intro_and_reads_real_league(self) -> None:
        from ma9_agent.engine.evidence import Car, PageCatalog
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
        from ma9_agent.engine.mp_pages import multiplayer_pages

        bronze_list = _make_list_frame(League.BRONZE, owned_on=True, with_card=True, has_oil=True)
        bronze_list[:48, :58] = 255
        for x, y in ((32, 28), (42, 16), (42, 40)):
            bronze_list[y:y + 4, x:x + 4] = 0
        intro_frame = np.full((720, 1280, 3), (30, 30, 30), dtype=np.uint8)
        intro_frame[18:43, 648:673] = (240, 128, 20)
        detail = _make_detail_frame(play_lit=True, td_on=True)
        detail[18:43, 648:673] = (240, 128, 20)

        state = {"screen": "bronze_list", "back_tapped": False, "chosen_league": None}
        t = [0.0]

        class Clock:
            def monotonic(self): return t[0]
            def wall(self): return 1000.0 + t[0]
            def sleep(self, dt): t[0] += dt

        clock = Clock()

        def on_tap(x: int, y: int) -> bool:
            if state["screen"] == "bronze_list" and x <= 65 and y <= 55:
                state["back_tapped"] = True
                state["screen"] = "intro"
            elif state["screen"] == "intro" and x >= 972 and y >= 608:
                state["screen"] = "emerald_list"
            return True

        emerald_list = _make_list_frame(League.EMERALD, owned_on=True, with_card=True, has_oil=True)

        def capture():
            clock.sleep(0.02)
            return {
                "bronze_list": bronze_list,
                "intro": intro_frame,
                "emerald_list": emerald_list,
                "detail": detail,
            }[state["screen"]]

        def ocr(img):
            clock.sleep(0.18)
            if img is intro_frame:
                return [
                    {"text": "500+", "box": [700, 18, 70, 28], "confidence": 0.99},
                    {"text": "10,000+", "box": [860, 18, 95, 28], "confidence": 0.99},
                    {"text": "翡翠", "box": [780, 150, 90, 40], "confidence": 0.99},
                    {"text": "1,512", "box": [110, 305, 80, 30], "confidence": 0.99},
                    {"text": "100", "box": [315, 555, 65, 30], "confidence": 0.99},
                    {"text": "排行榜", "box": [150, 640, 80, 30], "confidence": 0.99},
                    {"text": "经典系列赛", "box": [70, 120, 200, 40], "confidence": 0.99},
                    {"text": "里程碑", "box": [380, 640, 80, 30], "confidence": 0.99},
                    {"text": "开始", "box": [1070, 635, 90, 35], "confidence": 0.99},
                ]
            if img is detail:
                return [
                    {"text": "500+", "box": [700, 18, 70, 28], "confidence": 0.99},
                    {"text": "10,000+", "box": [860, 18, 95, 28], "confidence": 0.99},
                    {"text": "VANDA ELECTRICS", "box": [173, 109, 170, 22], "confidence": 0.99},
                    {"text": "DENDROBIUM", "box": [173, 133, 150, 26], "confidence": 0.99},
                    {"text": "4,124", "box": [950, 120, 80, 24], "confidence": 0.99},
                    {"text": "开始", "box": [1070, 635, 90, 35], "confidence": 0.99},
                    {"text": "4/4", "box": [540, 645, 70, 30], "confidence": 0.99},
                    {"text": "TOUCHDRIVE", "box": [860, 626, 95, 22], "confidence": 0.99},
                ]
            return [dict(text="车辆选择", box=[80, 72, 130, 32], confidence=.99),
                    {"text": "VANDA ELECTRICS DENDROBIUM", "box": [690, 300, 150, 30], "confidence": 0.99}]

        class Port:
            def choose(self, league: str) -> Selection:
                state["chosen_league"] = league
                state["screen"] = "detail"
                return Selection(Choice.READY, "selected_ready", 4124, facts={"league": league},
                                 car=Car(("VANDA ELECTRICS DENDROBIUM",), 4124, 4, 4))

            def drive(self, *_a, **_k) -> Drive:
                raise AssertionError("preview must not drive")

        cat = PageCatalog(multiplayer_pages(ROOT))
        obs = Observer(capture, ocr, cat, clock, lambda: False)
        ledger = StartLedger(self.outputs["stats_path"].parent / "car_list_back.jsonl", clock.wall)
        out = MultiplayerJob(Gateway(obs, on_tap, ledger), clock, Port(), Goal(), preview=True).run()
        self.assertTrue(state["back_tapped"], "Starting on Car List in approach must back to Intro first")
        self.assertEqual((out.kind, out.result), ("finished", "preview"))
        self.assertEqual(state["chosen_league"], "翡翠")

    def test_start_from_home_and_4card_hub_stops_at_intro_before_car_list(self) -> None:
        from ma9_agent.engine.evidence import Car, PageCatalog
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
        from ma9_agent.engine.mp_pages import multiplayer_pages

        home_frame = np.full((720, 1280, 3), (15, 15, 25), dtype=np.uint8)
        hub_frame = np.full((720, 1280, 3), (20, 25, 35), dtype=np.uint8)
        intro_frame = np.full((720, 1280, 3), (30, 30, 30), dtype=np.uint8)
        plat_list = _make_list_frame(League.PLATINUM, owned_on=True, with_card=True, has_oil=True)
        detail = _make_detail_frame(play_lit=True, td_on=True)
        for frm in (home_frame, hub_frame, intro_frame, detail):
            frm[18:43, 648:673] = (240, 128, 20)

        state = {"screen": "home", "visited_intro": False}
        t = [0.0]

        class Clock:
            def monotonic(self): return t[0]
            def wall(self): return 1000.0 + t[0]
            def sleep(self, dt): t[0] += dt

        clock = Clock()

        def on_tap(x: int, y: int) -> bool:
            if state["screen"] == "home" and y >= 610:
                state["screen"] = "hub"
            elif state["screen"] == "hub" and x <= 560:
                state["screen"] = "intro"
                state["visited_intro"] = True
            elif state["screen"] == "intro" and x >= 972 and y >= 608:
                state["screen"] = "plat_list"
            return True

        def capture():
            clock.sleep(0.02)
            return {
                "home": home_frame, "hub": hub_frame, "intro": intro_frame,
                "plat_list": plat_list, "detail": detail,
            }[state["screen"]]

        def ocr(img):
            clock.sleep(0.18)
            if img is home_frame:
                return [
                    {"text": "500+", "box": [700, 18, 70, 28], "confidence": 0.99},
                    {"text": "10,000+", "box": [860, 18, 95, 28], "confidence": 0.99},
                    {"text": "通行证", "box": [110, 650, 90, 35], "confidence": 0.99},
                    {"text": "每日", "box": [450, 650, 80, 35], "confidence": 0.99},
                    {"text": "多人", "box": [730, 650, 80, 35], "confidence": 0.99},
                    {"text": "俱乐部", "box": [950, 650, 90, 35], "confidence": 0.99},
                ]
            if img is hub_frame:
                return [
                    {"text": "500+", "box": [700, 18, 70, 28], "confidence": 0.99},
                    {"text": "10,000+", "box": [860, 18, 95, 28], "confidence": 0.99},
                    {"text": "通行证", "box": [110, 650, 90, 35], "confidence": 0.99},
                    {"text": "每日", "box": [450, 650, 80, 35], "confidence": 0.99},
                    {"text": "多人", "box": [730, 650, 80, 35], "confidence": 0.99},
                    {"text": "俱乐部", "box": [950, 650, 90, 35], "confidence": 0.99},
                    {"text": "05天12小时", "box": [160, 75, 100, 28], "confidence": 0.99},
                    {"text": "经典系列赛", "box": [140, 410, 140, 35], "confidence": 0.99},
                    {"text": "世界系列赛", "box": [150, 445, 120, 30], "confidence": 0.99},
                    {"text": "试驾挑战", "box": [450, 410, 120, 35], "confidence": 0.99},
                    {"text": "无敌滑流", "box": [730, 410, 120, 35], "confidence": 0.99},
                    {"text": "对决", "box": [1030, 410, 90, 35], "confidence": 0.99},
                ]
            if img is plat_list:
                return [dict(text="车辆选择", box=[80, 72, 130, 32], confidence=.99)]
            if img is intro_frame:
                return [
                    {"text": "500+", "box": [700, 18, 70, 28], "confidence": 0.99},
                    {"text": "10,000+", "box": [860, 18, 95, 28], "confidence": 0.99},
                    {"text": "白金", "box": [780, 150, 90, 40], "confidence": 0.99},
                    {"text": "1,414", "box": [110, 305, 80, 30], "confidence": 0.99},
                    {"text": "200", "box": [315, 555, 65, 30], "confidence": 0.99},
                    {"text": "排行榜", "box": [150, 640, 80, 30], "confidence": 0.99},
                    {"text": "经典系列赛", "box": [70, 120, 200, 40], "confidence": 0.99},
                    {"text": "里程碑", "box": [380, 640, 80, 30], "confidence": 0.99},
                    {"text": "开始", "box": [1070, 635, 90, 35], "confidence": 0.99},
                ]
            return [
                {"text": "500+", "box": [700, 18, 70, 28], "confidence": 0.99},
                {"text": "10,000+", "box": [860, 18, 95, 28], "confidence": 0.99},
                {"text": "LAMBORGHINI", "box": [173, 109, 150, 22], "confidence": 0.99},
                {"text": "HURACAN EVO SPYDER", "box": [173, 133, 210, 26], "confidence": 0.99},
                {"text": "4,108", "box": [950, 120, 80, 24], "confidence": 0.99},
                {"text": "开始", "box": [1070, 635, 90, 35], "confidence": 0.99},
                {"text": "5/5", "box": [540, 645, 70, 30], "confidence": 0.99},
                {"text": "TOUCHDRIVE", "box": [860, 626, 95, 22], "confidence": 0.99},
            ]

        class Port:
            def choose(self, league: str) -> Selection:
                state["screen"] = "detail"
                return Selection(Choice.READY, "selected_ready", 4108, facts={"league": league},
                                 car=Car(("LAMBORGHINI HURACAN EVO SPYDER",), 4108, 5, 5))

            def drive(self, *_a, **_k) -> Drive:
                raise AssertionError("preview must not drive")

        cat = PageCatalog(multiplayer_pages(ROOT))
        obs = Observer(capture, ocr, cat, clock, lambda: False)
        ledger = StartLedger(self.outputs["stats_path"].parent / "home_hub_intro.jsonl", clock.wall)
        out = MultiplayerJob(Gateway(obs, on_tap, ledger), clock, Port(), Goal(), preview=True).run()
        self.assertTrue(state["visited_intro"])
        self.assertEqual((out.kind, out.result), ("finished", "preview"))
        self.assertEqual(out.facts["lobby"]["league"], "白金")
        self.assertEqual(out.facts["lobby"]["rating"], 1414)

    def test_instant_stop_aborts_track_recognize_popups_and_blocks_race_start(self) -> None:
        from ma9_agent.common_popups import dismiss_common_popups
        from ma9_agent.engine.evidence import Car, PageCatalog
        from ma9_agent.engine.gateway import Gateway, Observer
        from ma9_agent.engine.ledger import StartLedger
        from ma9_agent.engine.mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
        from ma9_agent.engine.mp_pages import multiplayer_pages
        from ma9_agent.track_recognizer import TrackRecognizer, recognize_mp_track_before_race

        # 1. Track recognition aborts on tick 0 when tasker.stopping is True
        ctx_stop = _FakeContext(_FakeController())
        ctx_stop.tasker.stopping = True
        catalog = RuntimeConfig.load(ROOT).load_race_strategies("all_261")
        rec = recognize_mp_track_before_race(
            ctx_stop,
            TrackRecognizer(catalog),
            timeout_s=55.0,
            capture_fn=lambda _c: np.zeros((720, 1280, 3), dtype=np.uint8),
            ocr_fn=lambda _c, _f, _r: [],
            sleep=lambda _: None,
        )
        self.assertEqual(rec.method, "stopped")

        # 2. dismiss_common_popups aborts immediately when tasker.stopping is True
        pop = dismiss_common_popups(
            ctx_stop,
            max_rounds=5,
            capture_fn=lambda _c: np.zeros((720, 1280, 3), dtype=np.uint8),
            ocr_fn=lambda _c, _f, _r: [],
            sleep=lambda _: None,
        )
        self.assertEqual(pop.stop_reason, "tasker_stopping")

        # 3. Stopping right as car selection finishes must NEVER click Start Race
        intro_frame = np.full((720, 1280, 3), (30, 30, 30), dtype=np.uint8)
        intro_frame[18:43, 648:673] = (240, 128, 20)
        detail = _make_detail_frame(play_lit=True, td_on=True)
        detail[18:43, 648:673] = (240, 128, 20)
        state = {"screen": "intro", "stopping": False, "started_race": False}
        t = [0.0]

        class Clock:
            def monotonic(self): return t[0]
            def wall(self): return 1000.0 + t[0]
            def sleep(self, dt): t[0] += dt

        clock = Clock()

        def on_tap(x: int, y: int) -> bool:
            if state["screen"] == "intro":
                state["screen"] = "list"
            elif state["screen"] == "detail" and x >= 972 and y >= 608:
                state["started_race"] = True
            return True

        plat_list = _make_list_frame(League.PLATINUM, owned_on=True, with_card=True, has_oil=True)

        def capture():
            clock.sleep(0.02)
            return {"intro": intro_frame, "list": plat_list, "detail": detail}[state["screen"]]

        def ocr(img):
            clock.sleep(0.18)
            if img is intro_frame:
                return [
                    {"text": "500+", "box": [700, 18, 70, 28], "confidence": 0.99},
                    {"text": "10,000+", "box": [860, 18, 95, 28], "confidence": 0.99},
                    {"text": "白金", "box": [780, 150, 90, 40], "confidence": 0.99},
                    {"text": "1,414", "box": [110, 305, 80, 30], "confidence": 0.99},
                    {"text": "200", "box": [315, 555, 65, 30], "confidence": 0.99},
                    {"text": "排行榜", "box": [150, 640, 80, 30], "confidence": 0.99},
                    {"text": "经典系列赛", "box": [70, 120, 200, 40], "confidence": 0.99},
                    {"text": "里程碑", "box": [380, 640, 80, 30], "confidence": 0.99},
                    {"text": "开始", "box": [1070, 635, 90, 35], "confidence": 0.99},
                ]
            state["stopping"] = True
            return [
                {"text": "开始", "box": [1070, 635, 90, 35], "confidence": 0.99},
                {"text": "5/5", "box": [540, 645, 70, 30], "confidence": 0.99},
                {"text": "TOUCHDRIVE", "box": [860, 626, 95, 22], "confidence": 0.99},
            ]

        class Port:
            def choose(self, league: str) -> Selection:
                state["screen"] = "detail"
                return Selection(Choice.READY, "selected_ready", 4108, facts={"league": league},
                                 car=Car(("VANDA",), 4108, 5, 5))

            def drive(self, *_a, **_k) -> Drive:
                raise AssertionError("stopped before race")

        cat = PageCatalog(multiplayer_pages(ROOT))
        obs = Observer(capture, ocr, cat, clock, lambda: state["stopping"], parts=lambda im, _p, _s: ocr(im))
        ledger = StartLedger(self.outputs["stats_path"].parent / "stop_guard.jsonl", clock.wall)
        out = MultiplayerJob(Gateway(obs, on_tap, ledger), clock, Port(), Goal(), preview=False).run()
        self.assertEqual((out.kind, out.result), ("stopped", "stopped"))
        self.assertFalse(state["started_race"], "Must NEVER tap Start Race after Stop was clicked")
        self.assertFalse(ledger.in_flight)


if __name__ == "__main__":
    unittest.main()
