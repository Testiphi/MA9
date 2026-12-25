"""Synthetic unit tests for PS Dragon dual condition cards and Nissan Z GT4 Pass Hunt."""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT), str(ROOT / "agent")):
    if p not in sys.path:
        sys.path.insert(0, p)

from ma9_agent import daily_event_screen as screen
from ma9_agent.daily_condition_event import (
    DailyConditionEventSession,
    daily_stunt_plan,
    is_excluded_daily_title,
    parse_daily_condition_cards,
)
from ma9_agent.daily_condition_helpers import (
    CarTimedStopLoss,
    apply_perfect_nitro_policy,
    parse_daily_counter,
    read_header_text,
    record_post_race_adaptation,
)
from ma9_agent.daily_events import DailyEvents, HuntResources, guard_reason
from ma9_agent.engine.host import DailyHost
from ma9_agent.race_strategy_schema import validate_track_strategy_v2
from tools import run_engine

IMG_DIR = ROOT / "assets/resource/image/daily_events"


def _row(text: str, x: int, y: int, w: int = 80, h: int = 20, conf: float = 0.97) -> dict:
    return {"text": text, "box": [x, y, w, h], "confidence": conf}


def _paint_pill(frame: np.ndarray, cx: int, cy: int, color: str) -> None:
    bgr = (168, 98, 8) if color == "blue" else (85, 8, 244)
    frame[cy - 20 : cy + 20, cx - 35 : cx + 35] = bgr


class PsDragonAndHuntTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.vehicles = screen.catalog(ROOT)
        lib = json.loads((ROOT / "data/generated/all_261_strategies_v2.json").read_text(encoding="utf-8"))
        cls.flat_tracks = [
            t for city in lib["tracks"].values() for t in city.values() if isinstance(t, dict)
        ]

    # ---- 1. Long header right bound (980) & left-to-right row clustering ----

    def test_long_ps_dragon_headers_survive_right_bound_980_and_vertical_jitter(self) -> None:
        for suffix in ("试驾赛事", "惊艳亮相"):
            # Right segment extends beyond legacy 760/810 bound and sits 1 px higher in cy.
            rows = [
                _row("LEGO TECHNIC BUGATTI CHIRON PUR SPORT:", 54, 134, 680, 28, 0.95),
                _row(suffix, 745, 132, 160, 28, 0.99),
                _row("10/10+", 1120, 100, 90, 26, 0.99),  # Ticket zone must remain excluded
            ]
            s = object.__new__(DailyConditionEventSession)
            s.frame = np.zeros((720, 1280, 3), np.uint8)
            s.rows = rows
            s.text = "".join(r["text"] for r in rows)
            s.event_title_zh = None
            s.target_keyword = None
            s.base_state_dir = Path(tempfile.gettempdir()) / "ma9_test_dc_header"
            s.record = Mock()
            s._car_detail_open = Mock(return_value=False)
            s._in_car_list = Mock(return_value=False)
            self.assertTrue(s.featured_header())
            self.assertEqual(s.event_title_zh, f"LEGOTECHNICBUGATTICHIRONPURSPORT:{suffix}")

        # Gallery list header up to x=960 is captured cleanly in left-to-right order.
        gallery_rows = [
            _row("LEGO TECHNIC BUGATTI CHIRON PUR SPORT:", 60, 210, 700, 30, 0.96),
            _row("惊艳亮相", 772, 208, 140, 30, 0.99),
            _row("精选奖励", 1120, 210, 100, 28, 0.99),
        ]
        self.assertEqual(
            read_header_text(gallery_rows, (50, 185, 980, 268), 0.78),
            "LEGOTECHNICBUGATTICHIRONPURSPORT:惊艳亮相",
        )
        self.assertTrue(is_excluded_daily_title("寻车赛事:NissanZGT4"))

        # _recheck_star_panel also preserves long headers extending past x=760.
        star_frame = np.zeros((720, 1280, 3), np.uint8)
        sx = 283
        star_frame[244:269, sx - 15 : sx + 15] = 255
        pts = np.array([(0, -7), (2, -3), (7, -2), (4, 2), (5, 7), (0, 5), (-5, 7), (-4, 2), (-7, -2), (-2, -3)])
        for sy in (293, 314, 335):
            cv2.fillPoly(star_frame, [pts + (sx, sy)], (0, 220, 240))
        long_title = "LEGOTECHNICBUGATTICHIRONPURSPORT:惊艳亮相"
        mark = {"text": "￥", "box": [sx - 14, 299, 28, 29], "confidence": 0.50}
        rs = object.__new__(DailyConditionEventSession)
        rs.frame, rs.ctx, rs.vehicles, rs.directory = star_frame, None, (), IMG_DIR
        rs.rows = [mark]
        rs.n, rs.record = 1, Mock()
        rs._filter_verified_blue_reward_rows = lambda r: r
        rs.reader = Mock()
        rs.reader.read.return_value = [
            {"text": "LEGO TECHNIC BUGATTI CHIRON PUR SPORT:", "box": [54 + 32, 134 + 32, 680, 28], "confidence": 0.95},
            {"text": "惊艳亮相", "box": [745 + 32, 132 + 32, 160, 28], "confidence": 0.99},
        ]
        from ma9_agent import daily_condition_event as dc
        with patch.object(dc, "read_balances", return_value=(10, 100)), \
                patch.object(screen, "tickets", return_value=10), \
                patch.object(screen, "ticket_cost", return_value=2), \
                patch.object(dc, "parse_daily_condition_cards", return_value=({"完成比赛": [0, 30]}, {})):
            self.assertTrue(rs._recheck_star_panel(mark, (sx, 3, (10, 100), long_title)))

    # ---- 2. 3-line LEGO captions bottom bound (618), repeat-arrow counters & star lock ----

    def test_three_line_lego_cards_bottom_bound_618_repeat_arrow_and_pink_lock(self) -> None:
        for height in (720, 802):
            dy = (height - 720) // 2
            frame = np.zeros((height, 1280, 3), np.uint8)
            _paint_pill(frame, 220, 487 + dy, "blue")
            _paint_pill(frame, 520, 487 + dy, "blue")
            _paint_pill(frame, 880, 487 + dy, "red")

            rows = [
                # Card 1: 3-line LEGO Chiron Pur Sport with 3rd line '录' near y=602 (previously clipped at 592!)
                _row("0/5", 190, 475 + dy, 60, 24),
                _row("使用LEGO TECHNIC Bugatti", 110, 535 + dy, 210, 18),
                _row("Chiron Pur Sport打破01:10.750纪", 92, 565 + dy, 256, 18),
                _row("录", 210, 594 + dy, 20, 18),  # cy = 603 + dy (> 592 + dy, < 618 + dy)
                # Card 2: repeat-arrow '20/10' + 3-line LEGO Corvette Stingray with '纪录' near y=600
                _row("20/10", 488, 475 + dy, 64, 24, 0.85),
                _row("使用LEGO TECHNIC CHEVROLET", 398, 535 + dy, 244, 18),
                _row("CORVETTE STINGRAY打破01:10秒", 394, 565 + dy, 252, 18),
                _row("纪录", 502, 595 + dy, 36, 18),
                # Card 3: red star-locked standard Bugatti Chiron Pur Sport (must NOT match LEGO variant)
                _row("0/10", 844, 475 + dy, 72, 24),
                _row("使用BUGATTI CHIRON PUR", 765, 535 + dy, 228, 20),
                _row("SP0RT打破01:05.500纪录", 768, 565 + dy, 222, 20),
                # Bottom '比赛' button below 618 must never pollute card captions
                _row("比赛", 1040, 645 + dy, 80, 30),
            ]
            goals, meta = parse_daily_condition_cards(rows, frame, self.vehicles, IMG_DIR)
            k_lego_ps = "使用LEGO Technic Bugatti Chiron Pur Sport打破01:10.750纪录"
            k_lego_cs = "使用LEGO Technic Chevrolet Corvette Stingray打破01:10纪录"
            k_std_ps = "使用Bugatti Chiron Pur Sport打破01:05.500纪录"
            self.assertEqual(goals, {k_lego_ps: [0, 5], k_lego_cs: [0, 10], k_std_ps: [0, 10]})
            self.assertFalse(meta[k_lego_ps]["locked"])
            self.assertEqual(meta[k_lego_ps]["car"], "LEGO Technic Bugatti Chiron Pur Sport")
            self.assertFalse(meta[k_lego_cs]["locked"])
            self.assertEqual(meta[k_lego_cs]["car"], "LEGO Technic Chevrolet Corvette Stingray")
            self.assertTrue(meta[k_std_ps]["locked"])
            self.assertEqual(meta[k_std_ps]["car"], "Bugatti Chiron Pur Sport")

    def test_parse_daily_counter_accepts_repeat_arrow_and_rejects_spend_or_non_pill(self) -> None:
        frame = np.zeros((720, 1280, 3), np.uint8)
        _paint_pill(frame, 400, 486, "blue")
        self.assertEqual(parse_daily_counter("20/10", frame, IMG_DIR, 400, (456, 513), counter_y=486), (0, 10))
        self.assertEqual(parse_daily_counter("60/1", frame, IMG_DIR, 400, (456, 513), counter_y=486), (0, 1))
        self.assertEqual(parse_daily_counter("21/10", frame, IMG_DIR, 400, (456, 513), counter_y=486), (1, 10))
        # Non-pill region (dark pixels) rejects prefix stripping
        self.assertIsNone(parse_daily_counter("20/10", frame, IMG_DIR, 900, (456, 513), counter_y=486))
        # Spend keywords, invalid prefixes, and impossible remainders are strictly rejected
        for bad in ("¥20/10", "$20/10", "购买20/10", "20/10元", "90/10", "215/10", "20/0"):
            self.assertIsNone(parse_daily_counter(bad, frame, IMG_DIR, 400, (456, 513), counter_y=486), bad)

    # ---- 3. Perfect nitro strategy policy ----

    def test_perfect_nitro_policy_enables_auto_perfect_blue_without_spins_or_heavy_drifts(self) -> None:
        sample = next(t for t in self.flat_tracks if t.get("nitro_policy", {}).get("blue_suppress_ranges"))
        custom = json.loads(json.dumps(sample))
        custom["nitro_policy"]["auto_perfect_blue"] = False

        for preserve_speed in (True, False):
            variant = daily_stunt_plan(custom, {"perfect"}, [], preserve_speed=preserve_speed)
            validate_track_strategy_v2(variant)
            self.assertTrue(variant["nitro_policy"]["auto_perfect_blue"])
            self.assertEqual(variant["nitro_policy"]["blue_suppress_ranges"], [])
            # Actions remain untouched: no injected double_tap_360 or extra heavy hold_drift!
            self.assertEqual(variant["actions"], custom["actions"])

        # Shockwave retains priority when both shockwave and perfect are requested.
        sw_both = daily_stunt_plan(custom, {"perfect", "shockwave"}, [], preserve_speed=True)
        self.assertTrue(sw_both["nitro_policy"]["auto_sw"])
        self.assertFalse(sw_both["nitro_policy"]["auto_perfect_blue"])
        self.assertFalse(apply_perfect_nitro_policy({"nitro_policy": {}}, {"perfect", "shockwave"}))

        # Validate across all 261 tracks for schema safety.
        for track in self.flat_tracks:
            out = daily_stunt_plan(track, {"perfect"}, [], preserve_speed=True)
            validate_track_strategy_v2(out)
            self.assertTrue(out["nitro_policy"]["auto_perfect_blue"])
            self.assertEqual(out["actions"], track["actions"])

        # Speed-only stop-loss disables perfect target overrides for that car.
        sess = object.__new__(DailyConditionEventSession)
        sess.goal_meta = {
            "完美氮气:5": {"locked": False, "car": None, "clock": None, "kind": "perfect"},
            "使用LEGO Technic Lamborghini Revuelto打破01:10纪录": {
                "locked": False, "car": "LEGO Technic Lamborghini Revuelto", "clock": "01:10", "kind": "car_timed",
            },
        }
        sess.current_goals = {
            "完美氮气:5": [0, 20],
            "使用LEGO Technic Lamborghini Revuelto打破01:10纪录": [0, 10],
        }
        sess.speed_only_cars = set()
        self.assertEqual(
            sess._compute_active_targets("LEGO Technic Lamborghini Revuelto"),
            ({"perfect"}, True, 70_000),
        )
        sess.speed_only_cars.add("LEGO Technic Lamborghini Revuelto")
        self.assertEqual(
            sess._compute_active_targets("LEGO Technic Lamborghini Revuelto"),
            (set(), True, 70_000),
        )

    # ---- 4. Per-car pure-speed timed stop-loss ----

    def test_car_timed_stop_loss_evicts_stalled_car_after_two_pure_speed_misses(self) -> None:
        rev = "LEGO Technic Lamborghini Revuelto"
        valk = "LEGO Technic Aston Martin Valkyrie"
        k_gen = "完成比赛"
        k_rev = f"使用{rev}打破01:10纪录"
        k_valk = f"使用{valk}打破01:10.500纪录"
        goals = {k_gen: [0, 30], k_rev: [0, 10], k_valk: [0, 10]}
        meta = {
            k_gen: {"locked": False, "car": None, "clock": None, "kind": "finish"},
            k_rev: {"locked": False, "car": rev, "clock": "01:10", "kind": "car_timed"},
            k_valk: {"locked": False, "car": valk, "clock": "01:10.500", "kind": "car_timed"},
        }

        sess = object.__new__(DailyConditionEventSession)
        sess.goal_meta = meta
        sess.exhausted_cars = set()
        sess.speed_only_cars = set()
        sess.car_stop_loss = CarTimedStopLoss(max_misses=2)
        sess.record = Mock()
        sess.assigned = rev
        sess.race_time = "01:12.400"

        # Race 1 (stunt mode): misses clock -> switches to speed_only_cars, NOT pure-speed stop-loss yet.
        record_post_race_adaptation(
            sess, had_stunts=True, actual_ms=72_400, post_target_ms=70_000,
            before_goals=goals, gained=[k_gen], before_meta=meta,
        )
        self.assertIn(rev, sess.speed_only_cars)
        self.assertEqual(sess.car_stop_loss.misses_of(rev), 0)
        self.assertFalse(sess.car_stop_loss.is_blocked(rev))

        # Race 2 (pure speed #1): general 完成比赛 +1, own car_timed did NOT advance -> misses = 1.
        record_post_race_adaptation(
            sess, had_stunts=False, actual_ms=71_100, post_target_ms=70_000,
            before_goals=goals, gained=[k_gen], before_meta=meta,
        )
        self.assertEqual(sess.car_stop_loss.misses_of(rev), 1)
        self.assertFalse(sess.car_stop_loss.is_blocked(rev))
        self.assertEqual(sess.wanted_vehicle_Pool(goals), ([rev, valk], True))

        # Race 3 (pure speed #2): still only 完成比赛 +1 -> stop-loss triggers, rev evicted from prio pool!
        record_post_race_adaptation(
            sess, had_stunts=False, actual_ms=71_050, post_target_ms=70_000,
            before_goals=goals, gained=[k_gen], before_meta=meta,
        )
        self.assertTrue(sess.car_stop_loss.is_blocked(rev))
        self.assertEqual(sess.wanted_vehicle_Pool(goals), ([valk], True))
        # Not added to exhausted_cars so general fallback remains available after all prio cars finish.
        self.assertNotIn(rev, sess.exhausted_cars)

        # Progress on own car_timed resets a 1-miss streak cleanly.
        tracker = CarTimedStopLoss(max_misses=2)
        self.assertFalse(tracker.observe_race(valk, pure_speed=True, before_goals=goals, gained=[k_gen], goal_meta=meta))
        self.assertEqual(tracker.misses_of(valk), 1)
        self.assertFalse(tracker.observe_race(valk, pure_speed=True, before_goals=goals, gained=[k_gen, k_valk], goal_meta=meta))
        self.assertEqual(tracker.misses_of(valk), 0)
        self.assertFalse(tracker.is_blocked(valk))

        with self.assertRaises(ValueError):
            CarTimedStopLoss(0)

    # ---- 5. Pass Car Hunt (Nissan Z GT4): strict 10-ticket cap, --hunt-car, zero-spend guard ----

    def test_hunt_resources_enforces_strict_10_ticket_cap_and_delta_guards(self) -> None:
        # Ticket cap is always 10 regardless of pass ownership; full-10 meter blocks immediate recovery.
        hr = HuntResources()
        hr.observe_tickets(10, now=100)
        self.assertEqual(hr.next_possible, 700)
        with self.assertRaisesRegex(RuntimeError, "回升过快"):
            hr.observe_tickets(9, used=2, now=190)
        hr.observe_tickets(8, used=2, now=200)
        hr.observe_tickets(9, now=700)
        with self.assertRaisesRegex(RuntimeError, "回升过快"):
            hr.observe_tickets(10, now=800)
        hr.reset_tickets()
        for invalid in (-1, 11, 15, True, "10"):
            with self.assertRaisesRegex(RuntimeError, "寻车活动票数无效"):
                hr.observe_tickets(invalid, now=900)

    def test_nissan_z_gt4_pass_hunt_hub_recognizes_packs_and_blocks_pass_purchase(self) -> None:
        frame = np.zeros((720, 1280, 3), np.uint8)
        for cx in (157, 456, 756):
            frame[467:509, cx - 48 : cx + 48] = (150, 95, 20)  # Blue uncompleted strip
        rows = [
            _row("寻车赛事：Nissan Z GT4", 54, 124, 370, 37, 0.95),
            _row("单人奖励", 1044, 191, 74, 24, 0.99),
            _row("寻车赛事包+", 110, 275, 95, 24, 0.98),
            _row("打破比赛用时纪录：42秒", 68, 534, 178, 17, 0.99),
            _row("寻车赛事包+", 408, 275, 95, 24, 0.98),
            _row("打破比赛用时纪录：43秒", 366, 534, 180, 17, 0.99),
            _row("寻车赛事包+", 708, 275, 95, 24, 0.98),
            _row("打破比赛用时纪录：44秒", 666, 534, 180, 17, 0.99),
            _row("购买赛季通行证", 1033, 651, 155, 30, 0.999),
        ]
        title = screen.event_title(rows, self.vehicles, gallery=False, frame=frame)
        self.assertEqual(title, "Nissan Z GT4")
        self.assertEqual(
            screen.hunt_badges(frame, rows),
            {
                "打破比赛用时纪录:42秒": False,
                "打破比赛用时纪录:43秒": False,
                "打破比赛用时纪录:44秒": False,
            },
        )
        # Zero-spend guard MUST block '购买赛季通行证' and no '比赛' button exists.
        self.assertEqual(guard_reason(frame, rows), "购买")
        self.assertIsNone(screen.solo_hub_button(frame, rows, "".join(r["text"] for r in rows), title))

    def test_run_engine_hunt_car_option_forwards_to_daily_host_only(self) -> None:
        parsed_plain = run_engine.parse(["--address", "127.0.0.1:16384", "--daily", "hunt"])
        self.assertNotIn("hunt_car", run_engine.options(parsed_plain))

        parsed = run_engine.parse([
            "--address", "127.0.0.1:16384", "--daily", "cups", "hunt", "--hunt-car", "Nissan Z GT4",
        ])
        opts = run_engine.options(parsed)
        self.assertEqual(opts["hunt_car"], "Nissan Z GT4")

        # Negative CLI validation
        for bad_argv in (
            ["--address", "127.0.0.1:16384", "--daily", "cups", "--hunt-car", "Nissan Z GT4"],
            ["--address", "127.0.0.1:16384", "--daily", "hunt", "--hunt-car", "   "],
        ):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run_engine.parse(bad_argv)

        # Verify attach_hunt_car & run_engine_campaign forward DailyHost(options=...) to daily.hunt only
        fake_host = SimpleNamespace(folder=ROOT / "debug/engine")
        cups_job = SimpleNamespace(name="daily.cups", port=DailyHost(fake_host, "cups", preview=False))
        hunt_job = SimpleNamespace(name="daily.hunt", port=DailyHost(fake_host, "hunt", preview=False))
        fake_campaign = SimpleNamespace(plans=[SimpleNamespace(job=cups_job), SimpleNamespace(job=hunt_job)])
        captured = {}

        from ma9_agent.engine import host as engine_host

        def fake_run_campaign(context, root, clean_opts, *, log=None, folder=None):
            captured["clean_opts"] = dict(clean_opts)
            built = engine_host.build_campaign()
            captured["campaign"] = built
            return SimpleNamespace(status="finished", reason="ok", rounds=0)

        with patch.object(engine_host, "build_campaign", return_value=fake_campaign), \
                patch.object(engine_host, "run_campaign", side_effect=fake_run_campaign):
            report = run_engine.run_engine_campaign(None, ROOT, opts)
        self.assertEqual(report.status, "finished")
        self.assertNotIn("hunt_car", captured["clean_opts"])
        self.assertEqual(cups_job.port.options, {})
        self.assertEqual(hunt_job.port.options["car"], "Nissan Z GT4")
        self.assertEqual(hunt_job.port.options["hunt_car"], "Nissan Z GT4")
        self.assertFalse(hunt_job.port.options["available_only"])

        # Confirm the resulting DailyHost options construct a valid zero-refill DailyEvents session.
        args = SimpleNamespace(**{
            **dict(event="hunt", mode="race", rounds=1, refill=False, evidence=False, available_only=True),
            **hunt_job.port.options,
        })
        with tempfile.TemporaryDirectory() as td:
            sess = DailyEvents(None, ROOT, Path(td), args)
        self.assertEqual(sess.hunt_car, "Nissan Z GT4")
        self.assertFalse(sess.available_only)
        self.assertFalse(sess.refill.enabled)

        # Negative runtime validation
        with self.assertRaises(ValueError):
            run_engine.run_engine_campaign(None, ROOT, dict(daily=["cups"], hunt_car="Nissan Z GT4"))


if __name__ == "__main__":
    unittest.main()
