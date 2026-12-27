"""Offline unit & Chart integration tests for declarative PS Dragon Condition Events & Daily Car Hunt."""
from __future__ import annotations

from pathlib import Path
import unittest

import numpy as np

from engine_kit import FIGURES, Rig, Screen, car, spec
from ma9_agent import daily_event_screen as screen
from ma9_agent.engine import ledger as L
from ma9_agent.engine.bridge import DEFAULT_ENGINE_GRAY_CONFIG
from ma9_agent.engine.car_picker import CarCandidate, PickerResult, PickerStatus
from ma9_agent.engine.daily_condition_parser import (
    CarTimedStopLoss,
    ConditionCard,
    apply_perfect_nitro_policy,
    is_excluded_condition_title,
    parse_daily_condition_cards,
    parse_daily_counter,
    plan_condition_round,
    read_header_text,
    record_condition_adaptation,
)
from ma9_agent.engine.daily_event_flow import (
    CONDITION_EVENT_CHART,
    HUNT_EVENT_CHART,
    ConditionEventJob,
    HuntEventJob,
)
from ma9_agent.engine.daily_event_pages import (
    build_daily_events_page_pack,
    match_gallery_daily_entry,
)
from ma9_agent.engine.evidence import Car, Observation, Risk
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, PAGE_ROI_TABLE

ROOT = Path(__file__).resolve().parents[2]
IMG_DIR = ROOT / "assets/resource/image/daily_events"


def _row(text: str, x: int, y: int, w: int = 80, h: int = 22, conf: float = 0.98) -> dict:
    return {"text": text, "box": [x, y, w, h], "confidence": conf}


def _paint_pill(frame: np.ndarray, cx: int, cy: int, color: str) -> None:
    bgr = (168, 98, 8) if color == "blue" else (85, 8, 244)
    frame[cy - 20:cy + 20, cx - 35:cx + 35] = bgr


def _paint_back_arrow(frame: np.ndarray) -> None:
    frame[:48, :58] = 255
    for px, py in ((32, 28), (42, 16), (42, 40)):
        frame[py:py + 4, px:px + 4] = 0


def _paint_wallet_icon(frame: np.ndarray) -> None:
    frame[18:43, 648:673] = (240, 128, 20)


class PsDragonConditionParserTests(unittest.TestCase):
    """Dual-condition card parsing rules adapted from ``1583cd8`` inside ``engine/``."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.vehicles = screen.catalog(ROOT)

    def test_long_ps_dragon_headers_survive_x980_and_vertical_jitter(self):
        for suffix in ("试驾赛事", "惊艳亮相"):
            rows = [
                _row("LEGO TECHNIC BUGATTI CHIRON PUR SPORT:", 54, 134, 680, 28, 0.95),
                _row(suffix, 745, 132, 160, 28, 0.99),  # Right segment sits 2px higher!
                _row("10/10+", 1120, 100, 90, 26, 0.99),  # Ticket zone must remain excluded
            ]
            hdr = read_header_text(rows, (35, 112, 980, 178), 0.78)
            self.assertEqual(hdr, f"LEGOTECHNICBUGATTICHIRONPURSPORT:{suffix}")
            self.assertFalse(is_excluded_condition_title(hdr))

        self.assertTrue(is_excluded_condition_title("寻车赛事:NissanZGT4"))
        self.assertTrue(is_excluded_condition_title("每日车辆战利品"))
        self.assertTrue(is_excluded_condition_title("D级杯"))
        self.assertTrue(is_excluded_condition_title("限时充值奖励"))

    def test_repeat_arrow_counter_prefixes_and_dual_cards_parsing(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        _paint_pill(frame, 260, 480, "blue")
        _paint_pill(frame, 620, 480, "red")
        _paint_pill(frame, 960, 480, "blue")

        # Valid repeat-arrow prefixes 2/3/5/6 on verified blue/red pills
        for raw, expected in (("20/10", (0, 10)), ("30/10", (0, 10)), ("50/1", (0, 1)), ("60/1", (0, 1)), ("23/10", (3, 10))):
            self.assertEqual(parse_daily_counter(raw, frame, IMG_DIR, 260, (456, 513), counter_y=480), expected, raw)

        # Invalid prefixes, overflow, unverified pill chroma, or spend text MUST reject!
        for bad in ("90/10", "25/4", "¥20/10", "购买20/10"):
            self.assertIsNone(parse_daily_counter(bad, frame, IMG_DIR, 260, (456, 513), counter_y=480), bad)
        blank = np.zeros((720, 1280, 3), np.uint8)
        self.assertIsNone(parse_daily_counter("20/10", blank, IMG_DIR, 260, (456, 513), counter_y=480))

        # Full dual-condition card hub parse (unlocked car_timed + red locked car_timed + general perfect nitro)
        rows = [
            _row("20/10", 232, 468, 56, 24),
            _row("使用LEGO Technic", 150, 518, 220, 22),
            _row("Bugatti Chiron Pur Sport", 140, 546, 240, 22),
            _row("打破01:18纪录", 170, 576, 180, 22),
            _row("60/1", 594, 468, 52, 24),
            _row("使用Ferrari J50", 530, 518, 180, 22),
            _row("打破01:10纪录", 530, 548, 180, 22),
            _row("0/3", 936, 468, 48, 24),
            _row("完美氮气：3", 900, 524, 120, 24),
            # Clipped right-edge fragment must be ignored cleanly
            _row("0/5", 1255, 468, 24, 24),
            _row("使用NIS", 1220, 524, 56, 24),
        ]
        cards = parse_daily_condition_cards(rows, frame, self.vehicles, IMG_DIR)
        by_kind = {(c.kind, c.locked): c for c in cards}
        self.assertIn(("car_timed", False), by_kind)
        self.assertIn(("car_timed", True), by_kind)
        self.assertIn(("perfect", False), by_kind)
        self.assertEqual(len(cards), 3)

        unlocked_ps = by_kind[("car_timed", False)]
        self.assertEqual((unlocked_ps.done, unlocked_ps.total, unlocked_ps.clock), (0, 10, "01:18"))
        self.assertIn("Bugatti", unlocked_ps.car or "")
        self.assertTrue(by_kind[("car_timed", True)].locked)

        # Perfect nitro policy & stop-loss adaptation
        variant: dict = {"actions": [{"progress_gte": 10, "action": "tap_nitro"}]}
        self.assertTrue(apply_perfect_nitro_policy(variant, {"perfect"}))
        self.assertEqual(variant["nitro_policy"], {"auto_sw": False, "auto_perfect_blue": True, "blue_suppress_ranges": []})
        self.assertFalse(apply_perfect_nitro_policy(dict(variant), {"perfect", "shockwave"}))

        stop_loss = CarTimedStopLoss(max_misses=2)
        speed_only: set[str] = set()
        # Miss #1 with stunts -> switches car to speed-only, does NOT count pure-speed stop-loss
        sw1, st1 = record_condition_adaptation(
            unlocked_ps.car,
            had_stunts=True,
            actual_ms=80_000,
            target_ms=78_000,
            before_cards=cards,
            after_cards=cards,
            speed_only_cars=speed_only,
            stop_loss=stop_loss,
        )
        self.assertEqual((sw1, st1), (True, False))
        self.assertIn(unlocked_ps.car, speed_only)
        # Pure-speed misses #1 and #2 -> triggers stop-loss on #2 and removes car from priority_cars!
        _, st2 = record_condition_adaptation(
            unlocked_ps.car, had_stunts=False, actual_ms=79_000, target_ms=78_000,
            before_cards=cards, after_cards=cards, speed_only_cars=speed_only, stop_loss=stop_loss,
        )
        _, st3 = record_condition_adaptation(
            unlocked_ps.car, had_stunts=False, actual_ms=79_500, target_ms=78_000,
            before_cards=cards, after_cards=cards, speed_only_cars=speed_only, stop_loss=stop_loss,
        )
        self.assertEqual((st2, st3), (False, True))
        self.assertTrue(stop_loss.is_blocked(unlocked_ps.car))
        plan = plan_condition_round(cards, stop_loss=stop_loss, speed_only_cars=speed_only)
        self.assertNotIn(unlocked_ps.car, plan.priority_cars)


class DeclarativeDailyPagePackTests(unittest.TestCase):
    """PagePack recognition for ``condition_event_hub``, ``daily_hunt_hub``, and ``daily_event_garage``."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = DEFAULT_REGISTRY.catalog_for(("daily.condition", "daily.hunt_native"), root=ROOT)

    def test_condition_event_hub_and_gallery_entry_recognition(self):
        frame = np.full((720, 1280, 3), 24, np.uint8)
        _paint_back_arrow(frame)
        _paint_wallet_icon(frame)
        _paint_pill(frame, 260, 480, "blue")
        rows = (
            _row("1,200+", 700, 18, 80, 24),
            _row("50,000+", 860, 18, 95, 24),
            _row("LEGO TECHNIC BUGATTI CHIRON PUR SPORT:", 54, 134, 680, 28, 0.95),
            _row("惊艳亮相", 745, 132, 160, 28, 0.99),
            _row("单人奖励", 1044, 191, 74, 24, 0.99),
            _row("10/10+", 1120, 100, 90, 26, 0.99),
            _row("20/10", 232, 468, 56, 24),
            _row("完成比赛", 210, 524, 100, 24),
            _row("比赛1", 1062, 644, 72, 36),
        )
        seen = self.catalog.read(Observation(1, 0.0, frame, rows))
        self.assertEqual((seen.page, seen.risk.level), ("condition_event_hub", Risk.CLEAR), seen.note)
        self.assertEqual(seen.facts["title"], "LEGOTECHNICBUGATTICHIRONPURSPORT:惊艳亮相")
        self.assertEqual((seen.facts["tickets"], seen.facts["ticket_cost"], seen.facts["pending_unlocked"]), (None, None, 1))
        self.assertIn("选车", seen.read.controls)

        # Gallery matching helper selects the long PS Dragon title up to x=980.
        g_rows = (
            _row("LEGO TECHNIC BUGATTI CHIRON PUR SPORT:", 60, 210, 700, 30, 0.96),
            _row("惊艳亮相", 772, 208, 140, 30, 0.99),
            _row("精选奖励", 1120, 210, 100, 28, 0.99),
            _row("进入", 340, 648, 64, 34, 0.99),
        )
        ctrl = match_gallery_daily_entry(Observation(2, 0.2, frame, g_rows), keyword="惊艳亮相")
        self.assertIsNotNone(ctrl)
        self.assertEqual(ctrl.label, "进入")

    def test_daily_hunt_hub_recognizes_nissan_z_gt4_and_blocks_pass_purchase(self):
        frame = np.full((720, 1280, 3), 24, np.uint8)
        _paint_back_arrow(frame)
        _paint_wallet_icon(frame)
        for cx in (157, 456, 756):
            frame[467:509, cx - 48:cx + 48] = (150, 95, 20)  # Blue uncompleted strip

        base_rows = (
            _row("1,200+", 700, 18, 80, 24),
            _row("50,000+", 860, 18, 95, 24),
            _row("寻车赛事：Nissan Z GT4", 54, 124, 370, 37, 0.95),
            _row("单人奖励", 1044, 191, 74, 24, 0.99),
            _row("10/10+", 1120, 100, 90, 26, 0.99),
            _row("寻车赛事包+", 110, 275, 95, 24, 0.98),
            _row("打破比赛用时纪录：42秒", 68, 534, 178, 17, 0.99),
            _row("寻车赛事包+", 408, 275, 95, 24, 0.98),
            _row("打破比赛用时纪录：43秒", 366, 534, 180, 17, 0.99),
            _row("寻车赛事包+", 708, 275, 95, 24, 0.98),
            _row("打破比赛用时纪录：44秒", 666, 534, 180, 17, 0.99),
        )

        # 1) Pass-locked Nissan Z GT4 ('购买赛季通行证') -> pass_locked=True, NO '选车', Risk.OFFER preserved!
        locked = self.catalog.read(
            Observation(1, 0.0, frame, (*base_rows, _row("购买赛季通行证", 1033, 651, 155, 30, 0.999)))
        )
        self.assertEqual(locked.page, "daily_hunt_hub", locked.note)
        self.assertTrue(locked.facts["pass_locked"])
        self.assertEqual(locked.facts["car_title"], "Nissan Z GT4")
        self.assertEqual(locked.facts["pending_count"], 3)
        self.assertNotIn("选车", locked.read.controls)
        self.assertGreaterEqual(locked.risk.level, Risk.OFFER)

        # 2) Unlocked Nissan Z GT4 ('比赛2') -> ready=True, '选车' offered, tickets=10, cost=2, Risk.CLEAR!
        unlocked = self.catalog.read(
            Observation(2, 0.2, frame, (*base_rows, _row("比赛2", 1062, 644, 72, 36, 0.99)))
        )
        self.assertEqual((unlocked.page, unlocked.risk.level), ("daily_hunt_hub", Risk.CLEAR), unlocked.note)
        self.assertFalse(unlocked.facts["pass_locked"])
        self.assertEqual((unlocked.facts["tickets"], unlocked.facts["ticket_cost"]), (None, None))
        self.assertIn("选车", unlocked.read.controls)

    def test_daily_event_garage_coexists_with_loot_garage_and_rois_registered(self):
        frame = np.full((720, 1280, 3), 28, np.uint8)
        _paint_back_arrow(frame)
        rows = (
            _row("车辆选择", 80, 80, 120, 36),
            _row("寻车赛事", 220, 80, 110, 32),
        )
        seen = self.catalog.read(Observation(1, 0.0, frame, rows))
        self.assertEqual(seen.page, "daily_event_garage", seen.note)
        self.assertTrue({"condition_event_hub", "daily_hunt_hub", "daily_event_garage"}.issubset(PAGE_ROI_TABLE))
        for p in ("condition_event_hub", "daily_hunt_hub", "daily_event_garage"):
            self.assertTrue(DEFAULT_ROI_PROVIDER.rois_for(p, frame), p)

    def test_detail_page_isolates_free_start_and_verified_ticket_start_on_real_capture(self):
        from test_daily_events import paste, row as word
        from test_engine_pages import J50, shot

        base_frame, base_rows = shot(J50)
        free_seen = self.catalog.read(Observation(1, 0.0, base_frame, tuple(base_rows)))
        self.assertEqual(free_seen.page, "detail")
        self.assertIn("发车", free_seen.read.controls)
        self.assertNotIn("票券发车", free_seen.read.controls)

        def ticket_frame(price: int, printed: str, left: str):
            frame = base_frame.copy()
            frame[146:214, 985:1212] = (60, 30, 20)
            paste(frame, "start_" + ("one", "two")[price - 1], 1047, 622)
            paste(frame, "detail_tickets", 1030, 160)
            rows = [
                dict(r, text=printed) if r["text"] == "开始" else r
                for r in base_rows
                if not (985 < r["box"][0] < 1212 and 140 < r["box"][1] < 214)
            ]
            return frame, tuple([*rows, word(left, 1130, 180)])

        # Verified 1-ticket & 2-ticket starts emit ONLY '票券发车' (never free '发车').
        for price, printed, left, expect_ticket_ctrl in (
            (1, "开始今1", "8/10+", True),
            (2, "开始今2", "8/10+", True),
            (2, "开始今2", "1/10+", True),   # the visible price, not the optional inventory
            (1, "开始今1", "0/10", True),
            (2, "开始今2", "?", True),
            (1, "开始今2", "8/10+", False),   # printed digit != template price
        ):
            seen = self.catalog.read(Observation(2, 0.2, *ticket_frame(price, printed, left)))
            self.assertEqual(seen.page, "detail", (price, printed, left))
            self.assertNotIn("发车", seen.read.controls, (price, printed, left))
            self.assertEqual("票券发车" in seen.read.controls, expect_ticket_ctrl, (price, printed, left))
        for mark in ("¥6", "9", "蓝币", "充值", "支付", "3元"):
            f, rows = ticket_frame(2, "开始今2", "?")
            page = self.catalog.read(Observation(3, .4, f, (*rows, word(mark, 1218, 636))))
            self.assertNotIn("票券发车", page.read.controls if page.read else {}, mark)
        f, rows = ticket_frame(2, "开始今2", "?")
        f[642:666, 985:1009] = (245, 160, 8)
        seen = self.catalog.read(Observation(4, .6, f, rows))
        self.assertNotIn("票券发车", seen.read.controls if seen.read else {})

    def test_an_involuntary_refill_prompt_exposes_only_the_close_cross(self):
        from test_event_ticket_panel import panel

        for size in ((1280, 720, 0), (1600, 720, 78), (1280, 800, 0)):
            frame, rows, _ = panel(*size)
            seen = self.catalog.read(Observation(3, .4, frame, tuple(rows)))
            self.assertEqual(seen.page, "purchase")
            self.assertEqual(seen.facts["reason"], "event_tickets_empty")
            self.assertEqual(set(seen.read.controls), {"X"})
            x, y = seen.read.controls["X"].point
            frame[y-31:y+31, x-31:x+31] = 14
            covered = self.catalog.read(Observation(4, .6, frame, tuple(rows)))
            self.assertFalse(covered.read.controls if covered.read else {})


class DeclarativeDailyChartsIntegrationTests(unittest.TestCase):
    """End-to-end offline tests for ``CONDITION_EVENT_CHART`` & ``HUNT_EVENT_CHART``."""

    def test_plugins_registered_valid_and_engine_gray_enabled_by_default(self):
        self.assertTrue(DEFAULT_ENGINE_GRAY_CONFIG["modes"]["daily_events"])
        for key in ("daily.condition", "daily.hunt_native"):
            plugin = DEFAULT_REGISTRY.get(key)
            self.assertEqual(plugin.validate(ROOT), [], key)
            self.assertEqual(plugin.intent.cost_currency, "event_ticket")
        pages = DEFAULT_REGISTRY.catalog_for(("daily.condition", "daily.hunt_native")).pages
        self.assertEqual(CONDITION_EVENT_CHART.problems(pages), [])
        self.assertEqual(HUNT_EVENT_CHART.problems(pages), [])

    def test_condition_event_chart_preview_live_round_and_stop_guards(self):
        pages = DEFAULT_REGISTRY.catalog_for(("daily.condition",)).pages
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()]
        ps_car = "LEGO Technic Bugatti Chiron Pur Sport"
        card_before = ConditionCard(f"使用{ps_car}打破01:18纪录", 0, 10, "car_timed", False, ps_car, "01:18")
        card_locked = ConditionCard("使用Ferrari J50打破01:10纪录", 0, 1, "car_timed", True, "Ferrari J50", "01:10")
        card_perfect = ConditionCard("完美氮气:3", 0, 3, "perfect", False, None, None)

        state = {
            "page": "condition_event_hub",
            "wallet": (1500, 40000),
            "tickets": 10,
            "cards": (card_before, card_locked, card_perfect),
            "triple_ticks": 0,
        }

        def current():
            b, c = state["wallet"]
            w = dict(blue_tokens=b, coins=c)
            p = state["page"]
            if p == "no_tickets":
                return Screen("purchase", dict(reason="event_tickets_empty"), buttons=("X",))
            if p == "condition_event_hub":
                return Screen(
                    "condition_event_hub",
                    dict(w, title="LEGOTECHNICBUGATTICHIRONPURSPORT:惊艳亮相",
                         cards=state["cards"], tickets=state["tickets"], ticket_cost=1, pass_locked=False),
                    buttons=("比赛#选车", "返回"),
                )
            if p == "daily_event_garage":
                return Screen("daily_event_garage", w, buttons=("返回",))
            if p == "detail":
                scr = car((b, c), "开始#票券发车", score=4020, fuel=5, tank=5)
                facts = dict(scr.facts, price=1, tickets=state["tickets"])
                return Screen("detail", facts, buttons=("开始#票券发车", "返回"))
            if p == "solo_result":
                return Screen("solo_result", dict(race_time="01:19.200"), buttons=("继续",))
            if p == "rewards":
                return Screen("rewards", dict(coins_earned=3500, race_time="01:19.200"), buttons=("继续",))
            if p == "triple_fade":
                state["triple_ticks"] += 1
                if state["triple_ticks"] >= 3:
                    state["page"] = "triple_ready"
                return Screen("triple_offer", dict(coins_earned=3500, fading=True), buttons=())
            if p == "triple_ready":
                return Screen("triple_offer", dict(coins_earned=3500, fading=False), words=("广告",), buttons=("错失机会",))
            return Screen("condition_event_hub", w, buttons=("返回",))

        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(_x, _y):
            p = state["page"]
            if p == "condition_event_hub":
                state["page"] = "daily_event_garage"
            elif p == "detail":
                if state["tickets"] == 0:
                    state["page"] = "no_tickets"
                else:
                    state["tickets"] = None
                    state["page"] = "racing"
            elif p == "no_tickets":
                state["page"] = "condition_event_hub"
            elif p == "solo_result":
                state["page"] = "rewards"
            elif p == "rewards":
                state["page"] = "triple_fade"
            elif p == "triple_ready":
                state["wallet"] = (1500, 43500)
                state["page"] = "condition_event_hub"
            return True

        rig.tap = on_tap
        seen_plans = []

        class Port:
            def seek_gallery(self) -> bool:
                return False

            def choose(self, _run, plan) -> PickerResult:
                seen_plans.append(plan)
                state["page"] = "detail"
                cand = CarCandidate(ps_car, ps_car, 4020, 4020, 5, 5, 5, 5, (300, 300), (100, 200, 400, 200), True, False)
                return PickerResult(
                    PickerStatus.READY, "selected_ready", candidate=cand,
                    car=Car(FIGURES, 4020, 5, 5), facts={"vehicle_title": ps_car},
                )

            def drive(self, entered, *, joining: bool, plan) -> Drive:
                if state["page"] == "no_tickets":
                    from ma9_agent.engine.race_loading import TicketPrompt
                    raise TicketPrompt
                entered()
                state["page"] = "solo_result"
                return Drive.FINISHED

        # 1) Preview stops at detail with 0 ledger entries
        prev = ConditionEventJob(rig.gateway, rig.clock, Port(), preview=True, journal=rig.journal).run()
        self.assertEqual((prev.kind, prev.result, len(rig.ledger.entries)), ("finished", "preview", 0))
        self.assertEqual(seen_plans[0].priority_cars, (ps_car,))
        self.assertIn("perfect", seen_plans[0].stunt_targets)

        # 2) Live round books 1 round (+3500 coins), misses 01:18 with stunts -> switches car to speed_only_cars!
        state["page"] = "condition_event_hub"
        speed_only: set[str] = set()
        stop_loss = CarTimedStopLoss(max_misses=2)
        live = ConditionEventJob(
            rig.gateway, rig.clock, Port(), preview=False,
            stop_loss=stop_loss, speed_only_cars=speed_only, journal=rig.journal,
        ).run()
        self.assertEqual((live.kind, live.result), ("finished", "round"), rig.events[-8:])
        self.assertEqual(rig.ledger.income(), {"daily.condition": (1, 3500)})
        self.assertIn(ps_car, speed_only)

        # 3) A missing meter cannot suppress a valid start or the next result.
        self.assertIsNone(state["tickets"])
        next_round = ConditionEventJob(rig.gateway, rig.clock, Port(), journal=rig.journal).run()
        self.assertEqual((next_round.kind, next_round.result), ("finished", "round"))
        # Only the game's explicit refusal closes an attempted start as rejected.
        state["tickets"] = 0
        empty = ConditionEventJob(rig.gateway, rig.clock, Port(), preview=False, journal=rig.journal).run()
        self.assertEqual((empty.kind, empty.result, empty.facts["reason"]), ("finished", "empty", "insufficient_tickets"))
        self.assertEqual(state["page"], "condition_event_hub")
        self.assertFalse(rig.ledger.in_flight)
        self.assertEqual(rig.ledger.income()["daily.condition"][0], 2)

        # 4) All unlocked cards complete (only red locked card pending) -> Finish('goal') with 0 starts!
        state["tickets"] = 10
        state["cards"] = (ConditionCard("完成比赛", 10, 10, "finish", False), card_locked)
        goal = ConditionEventJob(rig.gateway, rig.clock, Port(), preview=False, journal=rig.journal).run()
        self.assertEqual((goal.kind, goal.result, goal.facts["pending_locked"]), ("finished", "goal", 1))

    def test_hunt_event_chart_pass_locked_zero_taps_and_unlocked_live_round(self):
        pages = DEFAULT_REGISTRY.catalog_for(("daily.hunt_native",)).pages
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()]

        state = {
            "page": "daily_hunt_hub",
            "wallet": (2000, 50000),
            "tickets": 10,
            "pass_locked": True,
            "pending_count": 3,
        }

        def current():
            b, c = state["wallet"]
            w = dict(blue_tokens=b, coins=c)
            p = state["page"]
            if p == "daily_hunt_hub":
                btns = ("返回",) if state["pass_locked"] else ("比赛#选车", "返回")
                words = ("购买",) if state["pass_locked"] else ()
                return Screen(
                    "daily_hunt_hub",
                    dict(w, car_title="Nissan Z GT4", pending_count=state["pending_count"],
                         tickets=state["tickets"], ticket_cost=2, pass_locked=state["pass_locked"]),
                    buttons=btns, words=words,
                )
            if p == "daily_event_garage":
                return Screen("daily_event_garage", w, buttons=("返回",))
            if p == "detail":
                scr = car((b, c), "开始#票券发车", score=3178, fuel=6, tank=6)
                return Screen("detail", dict(scr.facts, price=2, tickets=state["tickets"]),
                              buttons=("开始#票券发车", "返回"))
            if p == "solo_result":
                return Screen("solo_result", dict(race_time="00:40.200"), buttons=("继续",))
            if p == "rewards":
                return Screen("rewards", dict(coins_earned=4200, race_time="00:40.200"), buttons=("继续",))
            return Screen("daily_hunt_hub", w, buttons=("返回",))

        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(_x, _y):
            p = state["page"]
            if p == "daily_hunt_hub":
                state["page"] = "daily_event_garage"
            elif p == "detail":
                state["tickets"] -= 2
                state["page"] = "racing"
            elif p == "solo_result":
                state["page"] = "rewards"
            elif p == "rewards":
                state["wallet"] = (2000, 54200)
                state["page"] = "daily_hunt_hub"
            return True

        rig.tap = on_tap

        class Port:
            def seek_gallery(self) -> bool:
                return False

            def choose(self, _run, car_title) -> PickerResult:
                state["page"] = "detail"
                cand = CarCandidate("zgt4", car_title or "Nissan Z GT4", 3178, 3178, 6, 6, 4, 4,
                                    (300, 300), (100, 200, 400, 200), True, False)
                return PickerResult(PickerStatus.READY, "selected_ready", candidate=cand,
                                    car=Car(FIGURES, 3178, 6, 6), facts={"vehicle_title": "Nissan Z GT4"})

            def drive(self, entered, *, joining: bool, car_title) -> Drive:
                entered()
                state["page"] = "solo_result"
                return Drive.FINISHED

        # 1) Pass-locked Nissan Z GT4 finishes 'closed' with 0 taps & 0 starts!
        locked_out = HuntEventJob(rig.gateway, rig.clock, Port(), target_car="Nissan Z GT4", journal=rig.journal).run()
        self.assertEqual((locked_out.kind, locked_out.result, locked_out.facts["reason"]),
                         ("finished", "closed", "pass_required"))
        self.assertEqual((rig.taps, len(rig.ledger.entries)), ([], 0))

        # 2) Unlocked Nissan Z GT4 completes a full live ticketed round & books income!
        state["pass_locked"] = False
        live_out = HuntEventJob(rig.gateway, rig.clock, Port(), target_car="Nissan Z GT4", journal=rig.journal).run()
        self.assertEqual((live_out.kind, live_out.result), ("finished", "round"), rig.events[-8:])
        self.assertEqual(rig.ledger.income(), {"daily.hunt_native": (1, 4200)})

        # 3) Completed packs (pending_count=0) -> Finish('goal') with 0 new starts!
        state["pending_count"] = 0
        goal_out = HuntEventJob(rig.gateway, rig.clock, Port(), target_car="Nissan Z GT4", journal=rig.journal).run()
        self.assertEqual((goal_out.kind, goal_out.result), ("finished", "goal"))


if __name__ == "__main__":
    unittest.main()
