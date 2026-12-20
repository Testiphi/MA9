from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

import cv2
import numpy as np

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(_ROOT / "agent"))

from ma9_agent import daily_event_screen as screen
from ma9_agent.daily_events import Hub, Ready
from ma9_agent.n74 import conditions, progress_percent, special_targets, stage_cards
from ma9_agent.daily_event_tickets import Refill
from ma9_agent.popup_recognition import classify_common_popup
from ma9_agent.season_entry import (
    find_sidebar_card,
    is_mp_weekend_showdown,
    match_catalog_car,
    observe_hero,
)
from ma9_agent.season_special import (
    CARD_STRIP_SWIPE_Y,
    SpecialEventSession,
    WeekendRampageSession,
    detail_ticket_cost,
    detail_tickets,
    dynamic_consistent_goals,
    linear_recovery_target,
    required_conditions,
    season_conditions,
    season_start_status,
    stage_card_padlocked,
    unlimited_free_trial_fuel,
    zero_ticket_cost,
)

ROOT = Path(__file__).resolve().parents[2]
DAILY_DIR = ROOT / "assets/resource/image/daily_events"
LIVE_DIR = ROOT / "debug/live-20261219"


def _row(x: int, y: int, w: int, h: int, text: str, conf: float = 0.96) -> dict:
    return {"box": [x, y, w, h], "text": text, "confidence": conf}


def _load_live(stem: str):
    png = LIVE_DIR / f"{stem}.png"
    js = LIVE_DIR / f"{stem}.json"
    if not (png.is_file() and js.is_file()):
        return None, None
    img = cv2.imread(str(png))
    rows = json.loads(js.read_text(encoding="utf-8"))
    return img, rows


class SeasonSpecialUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vehicles = screen.catalog(ROOT)

    def test_catalog_matching_handles_ocr_noise_and_star_prefix(self) -> None:
        self.assertEqual(
            match_catalog_car("★MAZDARX-7SPIRITR", self.vehicles),
            "Mazda RX-7 Spirit R",
        )
        self.assertEqual(
            match_catalog_car("NISSANSKYUINEGT-RR34", self.vehicles),
            "Nissan Skyline GT-R R34",
        )
        self.assertIsNone(
            match_catalog_car(
                "MAZDARX-7SPIRITR",
                self.vehicles,
                target_car="Nissan Skyline GT-R R34",
            )
        )

    def test_hero_and_sidebar_cross_aspect(self):
        from ma9_agent.n74_entry import season_label
        for width, height in ((1280,720), (1280,802), (1280,960), (1600,720)):
            frame = np.full((height,width,3), 120, np.uint8)
            dx, dy = width-1280, height-720
            name = "Nissan Skyline GT-R R34"
            frame[510+dy:551+dy,1017+dx:1181+dx] = (0, 245, 186)
            rows = [_row(465, 92, 300, 42, name), _row(460, 165, 150, 29, "特殊赛事"),
                    _row(1066+dx, 507+dy, 70, 43, "进入"),
                    _row(310+dx//2, 646+dy, 100, 40, "赛季赛事"),
                    _row(71, 470+dy, 300, 28, name), _row(80, 522+dy, 110, 35, "特殊赛事")]
            self.assertTrue(season_label(rows, frame=frame))
            hero = observe_hero(rows, frame, self.vehicles, kind="special_event")
            self.assertIsNotNone(hero)
            self.assertEqual(hero.cta_point, (1100+dx,532+dy))
            self.assertIsNone(observe_hero(rows, frame, self.vehicles, kind="weekend_rampage"))
            self.assertEqual(find_sidebar_card(rows, self.vehicles, kind="special_event", frame=frame),
                             (name, (212, 556+dy)))
            frame[:] = 0
            self.assertIsNone(observe_hero(rows, frame, self.vehicles, kind="special_event"))

    def test_open_season_event_waits_through_glint_on_season_tab_label(self) -> None:
        from ma9_agent.season_entry import open_season_event

        glint_rows = [
            _row(341, 672, 53, 28, "赛手", 0.85),
            _row(549, 663, 69, 39, "赛事", 0.99),
            _row(561, 640, 53, 33, "每日", 0.99),
            _row(761, 663, 67, 38, "游戏", 0.99),
            _row(773, 640, 48, 29, "多人", 0.99),
        ]
        reads = []

        class StubSession:
            root = ROOT
            images = ROOT / "assets/resource/image"
            vehicles = self.vehicles
            frame = np.zeros((720, 1280, 3), dtype=np.uint8)
            rows = glint_rows + [_row(700, 17, 100, 24, "39,032+"), _row(860, 17, 130, 24, "21,676,808+")]
            featured_car = "Nissan Skyline GT-R R34"

            def read(self, delay=0):
                reads.append(delay)

        stub = StubSession()
        entered = open_season_event(
            stub,
            kind="special_event",
            inside_predicate=lambda: len(reads) >= 1,
        )
        self.assertEqual(entered, "Nissan Skyline GT-R R34")
        self.assertEqual(len(reads), 1)

    def test_weekend_rampage_explicitly_distinguished_from_mp_weekend_showdown(self) -> None:
        mp_showdown_rows = [
            _row(880, 210, 140, 32, "周末对决"),
            _row(120, 180, 140, 28, "系列赛分数"),
            _row(480, 180, 120, 28, "我的排名"),
            _row(730, 650, 100, 32, "多人游戏"),
        ]
        self.assertTrue(is_mp_weekend_showdown(mp_showdown_rows))

        rampage_rows = [
            _row(480, 110, 260, 36, "MAZDA RX-7 SPIRIT R"),
            _row(480, 175, 110, 30, "周末爆冲"),
            _row(315, 655, 100, 32, "赛季赛事"),
        ]
        self.assertFalse(is_mp_weekend_showdown(rampage_rows))

        s = object.__new__(WeekendRampageSession)
        s.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        s.rows = mp_showdown_rows
        s.text = "".join(r["text"] for r in mp_showdown_rows)
        s.vehicles = self.vehicles
        s.featured_car = "Mazda RX-7 Spirit R"
        s.target_car = None
        self.assertFalse(s.condition_page())

    def test_dynamic_consistent_goals_supports_short_and_no_percent_strips(self) -> None:
        r34_s1 = {
            "完成比赛": [0, 6],
            "腾空时间:00:02.888": [0, 6],
            "打破比赛用时纪录:01:18": [0, 6],
            "打破比赛用时纪录:01:17": [0, 6],
        }
        self.assertTrue(dynamic_consistent_goals(r34_s1, None))
        after_one = {
            "完成比赛": [1, 6],
            "腾空时间:00:02.888": [1, 6],
            "打破比赛用时纪录:01:18": [1, 6],
            "打破比赛用时纪录:01:17": [1, 6],
        }
        pct = progress_percent(after_one)
        self.assertEqual(pct, 17)  # ceil(4 / 24 * 100) == 17
        self.assertTrue(dynamic_consistent_goals(after_one, pct, prior=r34_s1))
        self.assertFalse(dynamic_consistent_goals(after_one, pct + 1, prior=r34_s1))
        # Reject impossible +2 jump on a single race rescan
        jumped = dict(after_one, 完成比赛=[2, 6])
        self.assertFalse(dynamic_consistent_goals(jumped, progress_percent(jumped), prior=r34_s1))

    def test_skippable_card_layout_parses_shifted_counters_and_keeps_swipe_clear_of_skip_buttons(
        self,
    ) -> None:
        self.assertLessEqual(CARD_STRIP_SWIPE_Y, 360)
        stage2_rows = [
            _row(264, 416, 65, 28, "0/4"),
            _row(265, 479, 65, 19, "完成比赛"),
            _row(254, 542, 87, 23, "跳过20"),
            _row(558, 416, 67, 28, "0/4"),
            _row(548, 477, 94, 23, "完美氮气：3"),
            _row(552, 542, 86, 24, "跳过20"),
            _row(857, 416, 65, 28, ":0/4"),
            _row(777, 480, 227, 17, "打破比赛用时纪录：01：34.500"),
            _row(848, 542, 86, 23, "跳过 20"),
        ]
        self.assertEqual(
            season_conditions(stage2_rows),
            {
                "完成比赛": [0, 4],
                "完美氮气:3": [0, 4],
                "打破比赛用时纪录:01:34.500": [0, 4],
            },
        )

    def test_linear_recovery_target_prioritizes_multi_goal_proven_stages(self) -> None:
        history = {
            "1": {
                "goals": {
                    "完成比赛": [2, 6],
                    "腾空时间:00:02.888": [2, 6],
                    "打破比赛用时纪录:01:18": [2, 6],
                },
                "last_race": {"gained": ["完成比赛", "腾空时间:00:02.888"]},
            },
            "2": {
                "goals": {"赢得比赛": [0, 4]},
                "reason": "连续无进展",
                "last_race": {"gained": []},
            },
        }
        self.assertEqual(linear_recovery_target(3, history, set()), 1)
        self.assertEqual(linear_recovery_target(3, history, {1}), 2)
        self.assertIsNone(linear_recovery_target(3, history, {1, 2}))

    def test_play_one_respects_existing_tickets_without_refill_and_allows_zero_cost(self) -> None:
        # 1. Paid stage (2 tickets) with only 1 ticket and refill=False -> backs out, zero spend.
        s = object.__new__(WeekendRampageSession)
        s.racing = True
        s.remaining = 2
        s.level = 1
        s.percent = None
        s.current_goals = {"赢得比赛": [0, 15]}
        s.required_stars = {}
        s.car_stars = None
        s.assigned = "Mazda RX-7 Spirit R"
        s.base = Hub("WR-1", 2, 1, (39032, 21556872), ())
        s.refill = SimpleNamespace(enabled=False, spent=False)
        s.no_tickets = False
        s.opened_from_car_list = False
        s.inspect_car = lambda: True
        backed_out = []
        s.back = lambda: backed_out.append(True)
        s.snapshot = lambda: s.base

        self.assertFalse(s.play_one())
        self.assertTrue(s.no_tickets)
        self.assertEqual(backed_out, [True])
        self.assertEqual(s.skip_reason, "余票不足，未授权或本次补票额度已用尽")

        # 2. Zero-cost stage (0 tickets) with 0 tickets -> allowed to drive without refill!
        se = object.__new__(SpecialEventSession)
        se.racing = True
        se.remaining = 1
        se.args = SimpleNamespace(rounds=1)
        se.level = 1
        se.percent = None
        se.current_goals = {"完成比赛": [0, 6]}
        se.required_stars = {}
        se.car_stars = None
        se.assigned = "Nissan Skyline GT-R R34"
        se.unlimited_fuel = True
        se.base = Hub("SE-1", 0, 0, (39032, 21556872), ())
        se.ready = Ready("Nissan Skyline GT-R R34", 4622, 6, 6, 0)
        se.after = Hub("SE-1", 0, 0, (39032, 21556872), ())
        se.refill = SimpleNamespace(enabled=False, spent=False)
        se.no_tickets = False
        se.inspect_car = lambda: True
        se.drive = lambda _: True
        se.settle = lambda _: setattr(se, "after", Hub("SE-1", 0, 0, (39032, 21556872), ()))
        se.without_hall = lambda b: b
        se.hunt_resources = MagicMock()
        se.controls = SimpleNamespace(settled=lambda _: None, io=SimpleNamespace(drive_blocked=False))
        se.bound_map = {"track": "樱花港"}
        se.map_misses = 0
        se.map_conflict = False
        se.record = lambda *a, **k: None
        se.note = lambda *a, **k: None

        self.assertTrue(se.play_one())
        self.assertFalse(se.no_tickets)

    def test_checkpoint_isolated_by_featured_car_slug(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "special_event"
            run_log = base / "1001"
            run_log.mkdir(parents=True)
            s = object.__new__(SpecialEventSession)
            s.base_state_dir = base
            s.log = run_log
            s.vehicles = self.vehicles
            s.featured_car = None
            s.target_car = None
            s.record = lambda *a, **k: None
            s._bind_featured_car("Nissan Skyline GT-R R34")
            self.assertEqual(s.state, base / "nissanskylinegtrr34" / "resume.json")

            # Write state for another car and verify load_saved_state rejects cross-season bleed.
            s.state.write_text(
                json.dumps({"featured_car": "Hyundai N Vision 74", "resume": 5}),
                encoding="utf-8",
            )
            self.assertEqual(s.load_saved_state(), {})

    def test_disqualified_settlement_returns_cleanly_to_hub(self) -> None:
        from ma9_agent.daily_loot import Loot

        l = object.__new__(Loot)
        l.receipt_frames = 5
        l.rows = [
            _row(252, 105, 57, 36, "你已"),
            _row(216, 138, 214, 65, "失去资格"),
            _row(1016, 630, 58, 35, "继续"),
        ]
        l.text = "你已失去资格继续"
        l.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        taps = []
        l.recheck_receipt = lambda: None
        l.hall_reward = lambda: False

        def do_tap(x, y, why):
            taps.append((x, y, why))

        def do_read():
            l.rows = []
            l.text = "条件页"

        l.tap = do_tap
        l.read_settlement = do_read
        l.hub = lambda: l.text == "条件页"
        l.stable_hub_balance = lambda before: (39032, 21676808)

        self.assertEqual(l.settle((39032, 21676808)), (39032, 21676808))
        self.assertEqual(len(taps), 1)
        self.assertEqual(taps[0][2], "result")


class SeasonLiveEvidenceReplayTests(unittest.TestCase):
    """Offline replay against real 2026-12-19 live screenshots & RapidOCR captures."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.vehicles = screen.catalog(ROOT)

    def test_live_season_entry_and_popup_non_interference(self) -> None:
        img06, rows06 = _load_live("06_season_tab")
        if img06 is None:
            self.skipTest("debug/live-20261219 captures not present")

        # 06_season_tab: RX-7 Weekend Rampage is active hero AND visible sidebar card
        hero_rx7 = observe_hero(rows06, img06, self.vehicles, kind="weekend_rampage")
        self.assertIsNotNone(hero_rx7)
        self.assertEqual(hero_rx7.car, "Mazda RX-7 Spirit R")
        self.assertEqual(hero_rx7.subtitle, "周末爆冲")
        self.assertIsNone(observe_hero(rows06, img06, self.vehicles, kind="special_event"))

        # 07_season_scroll_1: R34 Special Event discovered dynamically after scrolling sidebar
        img07, rows07 = _load_live("07_season_scroll_1")
        card_r34 = find_sidebar_card(rows07, self.vehicles, kind="special_event")
        self.assertIsNotNone(card_r34)
        self.assertEqual(card_r34[0], "Nissan Skyline GT-R R34")

        # 12_r34_hero: R34 hero banner active AND must NOT trigger false pink_close_x popup!
        img12, rows12 = _load_live("12_r34_hero")
        hero_r34 = observe_hero(rows12, img12, self.vehicles, kind="special_event")
        self.assertIsNotNone(hero_r34)
        self.assertEqual(hero_r34.car, "Nissan Skyline GT-R R34")
        self.assertIsNone(classify_common_popup(rows12, frame=img12))

        # 08_daily_2: My Club home tab must NOT trigger false club_milestone_claim_later popup!
        img08, rows08 = _load_live("08_daily_2")
        if img08 is not None:
            self.assertIsNone(classify_common_popup(rows08, frame=img08))

        # 09_daily_gallery_0: 0-ticket loot card recognized cleanly next to recharge promo
        img09, rows09 = _load_live("09_daily_gallery_0")
        if img09 is not None:
            self.assertTrue(list(screen.loot_tiles(img09, rows09, DAILY_DIR)))

    def test_live_r34_special_event_overview_conditions_and_zero_ticket_car(self) -> None:
        img_ov, rows_ov = _load_live("13_r34_inside_0")
        if img_ov is None:
            self.skipTest("debug/live-20261219 captures not present")

        s = object.__new__(SpecialEventSession)
        s.root = ROOT
        s.directory = DAILY_DIR
        s.vehicles = self.vehicles
        s.featured_car = None
        s.target_car = None
        s.expected_total = None
        s.base_state_dir = ROOT / "debug/special_event"
        s.hunt = True
        s.args = SimpleNamespace(evidence=False)
        s.refill = Refill(ROOT, False)
        s.record = lambda *a, **k: None
        s.save = lambda *a, **k: None

        # Overview verification
        s.frame, s.rows = img_ov, rows_ov
        s.text = "".join(r["text"].replace(" ", "") for r in rows_ov)
        self.assertTrue(s.is_overview())
        self.assertEqual(s.overview(), [0, 366])
        self.assertEqual(s.featured_car, "Nissan Skyline GT-R R34")

        cards = stage_cards(rows_ov)
        self.assertEqual(cards, {1: 312, 2: 668, 3: 1025})
        self.assertFalse(stage_card_padlocked(img_ov, cards[1]))
        self.assertIsNone(required_conditions(rows_ov, cards[1], max_total=366))
        self.assertTrue(stage_card_padlocked(img_ov, cards[2]))
        self.assertEqual(required_conditions(rows_ov, cards[2], max_total=366), 12)
        self.assertTrue(stage_card_padlocked(img_ov, cards[3]))
        self.assertEqual(required_conditions(rows_ov, cards[3], max_total=366), 25)

        # Stage 1 condition page (including 18 blue token card safety check!)
        img_c0, rows_c0 = _load_live("14_r34_stage1_inside")
        img_c1, rows_c1 = _load_live("14b_r34_s1_cards_1")
        s.level = 1
        s.settling = False
        for img_c, rows_c in ((img_c0, rows_c0), (img_c1, rows_c1)):
            s.frame, s.rows = img_c, rows_c
            s.text = "".join(r["text"].replace(" ", "") for r in rows_c)
            self.assertTrue(s.condition_page())
            self.assertEqual(s.check_page(), (39032, 21556872))
        conds = conditions(rows_c1, img_c1, DAILY_DIR)
        self.assertEqual(
            conds,
            {
                "完成比赛": [0, 6],
                "腾空时间:00:02.888": [0, 6],
                "打破比赛用时纪录:01:18": [0, 6],
                "打破比赛用时纪录:01:17": [0, 6],
            },
        )

        # Stage 1 0-ticket unlimited-fuel free-trial car detail
        img_car, rows_car = _load_live("14b_r34_s1_car")
        self.assertTrue(zero_ticket_cost(img_car, rows_car, DAILY_DIR))
        self.assertEqual(detail_ticket_cost(img_car, rows_car, DAILY_DIR), 0)
        self.assertTrue(unlimited_free_trial_fuel(img_car, rows_car))
        self.assertEqual(detail_tickets(img_car, rows_car, DAILY_DIR), 10)

        s.frame, s.rows = img_car, rows_car
        s.text = "".join(r["text"].replace(" ", "") for r in rows_car)
        s.n = 1
        s.plate_proof = screen.ScrollingTitle()
        s.base = Hub("SE-1", 0, 10, (39032, 21556872), ())
        s._star_samples = []
        ready = s.observe_detail("Nissan Skyline GT-R R34")
        self.assertEqual(ready, Ready("Nissan Skyline GT-R R34", 4622, 6, 6, 10))
        self.assertEqual(s._last_detail_meta, (0, True))

    def test_ticket_digits_follow_the_start_prefix_scale(self):
        from ma9_agent.viewport import template_scales
        img, _ = _load_live("14b_r34_s1_car")
        if img is None:
            self.skipTest("debug/live-20261219 captures not present")
        tiles = [img[622:675,1047:1173], screen._template(DAILY_DIR, "start_one"),
                 screen._template(DAILY_DIR, "start_two")]
        for width, height in ((1280,720), (1280,802), (1280,853), (1280,960), (1600,720)):
            x, y = width-250, height-107
            for scale in template_scales(height, rounded=True):
                for price, tile in enumerate(tiles):
                    with self.subTest(size=(width,height), scale=scale, price=price):
                        canvas = np.full((height, width, 3), 50, np.uint8)
                        patch = cv2.resize(tile, (round(126*scale), round(53*scale)))
                        h, w = patch.shape[:2]
                        canvas[y:y+h,x:x+w] = patch
                        rows = [_row(x, y, 94, 45, "开始今")]
                        self.assertEqual(detail_ticket_cost(canvas, rows, DAILY_DIR), price)
                        self.assertEqual(zero_ticket_cost(canvas, rows, DAILY_DIR), price == 0)
                        self.assertFalse(zero_ticket_cost(canvas, [_row(x, y, 94, 45, "开始今2")], DAILY_DIR))
                        canvas[y:y+h, x+round(96*scale):x+w] = 0
                        self.assertIsNone(detail_ticket_cost(canvas, rows, DAILY_DIR))

    def test_live_rx7_weekend_rampage_conditions_and_two_ticket_car(self) -> None:
        img_p0, rows_p0 = _load_live("11_rx7_start")
        img_p1, rows_p1 = _load_live("11_rx7_cards_1")
        img_car, rows_car = _load_live("11_rx7_car_0")
        if img_p0 is None:
            self.skipTest("debug/live-20261219 captures not present")

        w = object.__new__(WeekendRampageSession)
        w.root = ROOT
        w.directory = DAILY_DIR
        w.vehicles = self.vehicles
        w.featured_car = None
        w.target_car = None
        w.base_state_dir = ROOT / "debug/weekend_rampage"
        w.hunt = True
        w.level = 1
        w.settling = False
        w.args = SimpleNamespace(evidence=False)
        w.refill = Refill(ROOT, False)
        w.record = lambda *a, **k: None
        w.save = lambda *a, **k: None

        merged_goals: dict[str, list[int]] = {}
        for img_p, rows_p in ((img_p0, rows_p0), (img_p1, rows_p1)):
            w.frame, w.rows = img_p, rows_p
            w.text = "".join(r["text"].replace(" ", "") for r in rows_p)
            self.assertTrue(w.condition_page())
            self.assertEqual(w.stage(), 1)
            self.assertEqual(w.check_page(), (39032, 21556872))
            merged_goals.update(conditions(rows_p, img_p, DAILY_DIR))

        self.assertEqual(w.featured_car, "Mazda RX-7 Spirit R")
        self.assertEqual(len(merged_goals), 7)
        self.assertEqual(sum(b for _, b in merged_goals.values()), 60)
        self.assertEqual(special_targets(merged_goals, progress_percent(merged_goals)), set())

        # Once timed & win goals finish, drift target activates for 漂移米数:600
        drift_left = {
            k: ([b, b] if "漂移" not in k else [2, b]) for k, (_, b) in merged_goals.items()
        }
        self.assertEqual(special_targets(drift_left, progress_percent(drift_left)), {"drift"})

        # Car detail: 2-ticket cost, 6/6 real fuel tank (NOT unlimited!)
        self.assertFalse(zero_ticket_cost(img_car, rows_car, DAILY_DIR))
        self.assertEqual(detail_ticket_cost(img_car, rows_car, DAILY_DIR), 2)
        self.assertFalse(unlimited_free_trial_fuel(img_car, rows_car))
        parsed = season_start_status(img_car, rows_car, DAILY_DIR)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0], 2)
        self.assertFalse(parsed[2])

        w.frame, w.rows = img_car, rows_car
        w.text = "".join(r["text"].replace(" ", "") for r in rows_car)
        w.n = 1
        w.plate_proof = screen.ScrollingTitle()
        w.base = Hub("WR-1", 2, 10, (39032, 21556872), ())
        w._star_samples = []
        ready = w.observe_detail("Mazda RX-7 Spirit R")
        self.assertEqual(ready, Ready("Mazda RX-7 Spirit R", 2689, 6, 6, 10))
        self.assertEqual(w._last_detail_meta, (2, False))


if __name__ == "__main__":
    unittest.main()
