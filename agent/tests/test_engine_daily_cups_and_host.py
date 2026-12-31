"""Offline unit & integration tests for declarative ``daily.cups``, ``DailyEventHost``, and ``bridge.py``."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import cv2
import numpy as np

from engine_kit import FIGURES, Rig, Screen, VirtualClock, car, spec
from ma9_agent import daily_event_screen as screen
from ma9_agent.engine import ledger as L
from ma9_agent.engine.bridge import (
    DEFAULT_ENGINE_GRAY_CONFIG,
    ENGINE_GRAY_ENV,
    BridgeSummary,
    _build_mode_job,
    gray_engine_enabled,
    run_android_bridged_task,
    run_desktop_daily,
)
from ma9_agent.engine.campaign import Report
from ma9_agent.engine.car_picker import (
    CarCandidate,
    DailyEventCarPolicy,
    PickerResult,
    PickerStatus,
    PolicyAction,
    ScanSummary,
)
from ma9_agent.engine.daily_condition_parser import ConditionPlan
from ma9_agent.engine.daily_event_flow import (
    CUPS_EVENT_CHART,
    ConditionEventJob,
    CupsEventJob,
    HuntEventJob,
)
from ma9_agent.engine.daily_event_host import (
    DailyEventHost,
    TicketReconciliation,
    adapt_condition_strategy,
    adapt_hunt_strategy,
    build_bridged_daily_event_job,
    reconcile_ticket_round,
    resolve_daily_event_route,
)
from ma9_agent.engine.daily_event_pages import match_gallery_daily_entry
from ma9_agent.engine.evidence import Car, Observation, PageCatalog, Risk
from ma9_agent.engine.gateway import Gateway, Observer, Stopped
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive, Goal
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, PAGE_ROI_TABLE
from ma9_agent.engine.recovery import Fault

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "assets/resource/image/daily_events"


def _row(text: str, x: int, y: int, w: int = 72, h: int = 22, conf: float = 0.98) -> dict:
    return {"text": text, "box": [x, y, w, h], "confidence": conf}


def _row_c(text: str, cx: int, cy: int, w: int = 36, h: int = 20, conf: float = 0.96) -> dict:
    return {"text": text, "box": [cx - w // 2, cy - h // 2, w, h], "confidence": conf}


def _paste(frame: np.ndarray, name: str, x: int, y: int) -> None:
    ref = cv2.imdecode(np.fromfile(IMAGES / f"{name}.png", np.uint8), cv2.IMREAD_COLOR)
    frame[y:y + ref.shape[0], x:x + ref.shape[1]] = ref


def _paint_back_arrow(frame: np.ndarray) -> None:
    frame[:48, :58] = 255
    for px, py in ((32, 28), (42, 16), (42, 40)):
        frame[py:py + 4, px:px + 4] = 0


def _paint_wallet_icon(frame: np.ndarray) -> None:
    frame[18:43, 648:673] = (240, 128, 20)


def _cand(
    vid: str,
    *,
    title: str | None = None,
    score: int = 2200,
    fuel: int = 5,
    cap: int = 6,
    playable: bool = True,
    uncertain: bool = False,
    x: int = 280,
) -> CarCandidate:
    return CarCandidate(
        vehicle_id=vid, title=title or vid, score=score, max_score=score,
        fuel=fuel, capacity=cap, stars=4, max_stars=4,
        point=(x, 310), box=(x - 140, 195, 454, 227),
        playable=playable, uncertain=uncertain,
    )


def _cup_hub_frame(grade: str, goals: tuple[screen.Goal, ...], *, tickets: str = "8/10+", cost_tmpl: str = "cost_one"):
    # A dimmed hub is modal evidence. Paint the uncovered reward surface here.
    frame = np.full((720, 1280, 3), 120, np.uint8)
    _paint_back_arrow(frame)
    _paint_wallet_icon(frame)
    _paste(frame, "tickets", 1072, 95)
    if cost_tmpl:
        _paste(frame, cost_tmpl, 240, 174)
    rows = [
        _row("1,500+", 700, 18, 80, 24),
        _row("60,000+", 860, 18, 95, 24),
        _row(f"{grade}级杯", 64, 128, 96, 30),
        _row("单人奖励", 780, 191, 90, 24),
        _row("排名奖励", 1044, 191, 90, 24),
        _row(tickets, 1140, 100, 72, 26),
        _row("比赛", 1030, 644, 62, 34),
    ]
    for goal, cx in zip(goals, (224, 523, 822)):
        if not goal.pending:
            frame[269:580, cx - 135:cx + 134] = (29, 240, 193)
            _paste(frame, "earned_token", cx - 39, 341)
            _paste(frame, "earned_tick", cx - 42, 470)
            _paste(frame, "done_one" if goal.total == 1 else "done_two", cx - 33, 465)
            rows.extend([
                _row_c(f"{goal.tokens}蓝币", cx, 283, 74, 22),
                _row_c(str(goal.tokens), cx, 432, 42, 22),
                _row_c(f"{goal.done}/{goal.total}", cx, 484, 48, 22),
            ])
        else:
            _paste(frame, "token", cx - 49, 322)
            rows.extend([
                _row_c("蓝币", cx + 52, 280, 42, 20),
                _row_c(str(goal.tokens), cx, 432, 42, 22),
                _row_c(f":{goal.done}/{goal.total}", cx, 484, 48, 22),
            ])
        rows.extend([
            _row_c("使用该车辆赢得比赛：", cx, 529, 210, 20),
            _row_c(goal.car, cx, 556, 210, 20),
        ])
    return frame, tuple(rows)


class DailyCupsPagePackTests(unittest.TestCase):
    """Declarative page recognition tests for ``daily_cups_hub`` across D/C/B/A/S."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=ROOT)

    def test_all_five_cup_grades_recognize_goals_and_explain_verified_blue_tokens(self):
        rot0 = screen.ROTATIONS[0]
        for idx, grade in enumerate(screen.GRADES):
            track, c1, c2, c3 = rot0[idx]
            goals = (
                screen.Goal(c1, 0, 1, 155),
                screen.Goal(c2, 0, 2, 75),
                screen.Goal(c3, 1, 1, 60),
            )
            frame, rows = _cup_hub_frame(grade, goals, tickets="7/10+")
            seen = self.catalog.read(Observation(idx + 1, float(idx), frame, rows))
            with self.subTest(grade=grade):
                self.assertEqual((seen.page, seen.risk.level), ("daily_cups_hub", Risk.CLEAR), seen.note)
                self.assertEqual(seen.facts["grade"], grade)
                self.assertEqual(seen.facts["tickets"], 7)
                self.assertEqual(seen.facts["ticket_cost"], 1)
                self.assertEqual(seen.facts["goals"], goals)
                self.assertEqual(seen.facts["pending_cars"], (c1, c2))
                self.assertEqual(seen.facts["rotation_track"], track)
                self.assertIn("选车", seen.read.controls)
                self.assertFalse(seen.facts["ranking_tab"])

    def test_unverified_spend_or_forged_blue_token_never_clears_risk(self):
        goals = (
            screen.Goal("Glickenhaus 004C", 0, 1, 155),
            screen.Goal("Ginetta G60", 0, 2, 75),
            screen.Goal("KTM X-Bow GTX", 0, 2, 60),
        )
        frame, rows = _cup_hub_frame("D", goals)

        dimmed = frame.copy()
        dimmed[(frame == 120).all(axis=2)] = 24
        blocked = self.catalog.read(Observation(0, 0., dimmed, rows))
        self.assertEqual(blocked.page, "purchase")
        self.assertNotIn("选车", blocked.read.controls)

        # 1) Extra stray '蓝币' outside verified columns remains Risk.NOUN!
        stray = self.catalog.read(Observation(1, 0.0, frame, (*rows, _row("蓝币", 520, 620, 44, 22))))
        self.assertEqual(stray.page, "daily_cups_hub")
        self.assertGreaterEqual(stray.risk.level, Risk.NOUN)

        # 2) Any spend/refill copy ('购买' / '买票' / '¥6') triggers OFFER/DIALOG, and '补充票券' rejects hub!
        for threat in ("购买", "买票", "¥6"):
            bad = self.catalog.read(Observation(2, 0.2, frame, (*rows, _row(threat, 580, 340, 88, 28))))
            self.assertGreaterEqual(bad.risk.level, Risk.OFFER, threat)
        refill_ov = self.catalog.read(Observation(2, 0.25, frame, (*rows, _row("补充票券", 580, 340, 88, 28))))
        self.assertNotEqual(refill_ov.page, "daily_cups_hub")
        self.assertNotIn("选车", refill_ov.read.controls)

        # 3) Missing token icon template on frame -> '蓝币' cannot be explained -> Risk.NOUN!
        blank = np.full((720, 1280, 3), 120, np.uint8)
        _paint_back_arrow(blank)
        _paint_wallet_icon(blank)
        no_tmpl = self.catalog.read(Observation(3, 0.4, blank, rows))
        self.assertEqual(no_tmpl.page, "daily_cups_hub")
        self.assertGreaterEqual(no_tmpl.risk.level, Risk.NOUN)

    def test_ranking_tab_and_gallery_entry_and_cup_garage_coexistence(self):
        frame = np.full((720, 1280, 3), 120, np.uint8)
        _paint_back_arrow(frame)
        _paint_wallet_icon(frame)
        rank_rows = (
            _row("1,500+", 700, 18, 80, 24),
            _row("60,000+", 860, 18, 95, 24),
            _row("B级杯", 64, 128, 96, 30),
            _row("单人奖励", 780, 191, 90, 24),
            _row("排名奖励", 1044, 191, 90, 24),
            _row("排行榜", 120, 650, 96, 28),
            _row("金币", 710, 330, 56, 22),
            _row("20枚", 1020, 305, 52, 22),
            _row("蓝币", 1020, 330, 44, 22),
            _row("比赛", 1030, 644, 62, 34),
        )
        seen_rank = self.catalog.read(Observation(1, 0.0, frame, rank_rows))
        self.assertEqual((seen_rank.page, seen_rank.risk.level), ("daily_cups_hub", Risk.CLEAR))
        self.assertTrue(seen_rank.facts["ranking_tab"])
        self.assertIn("单人奖励", seen_rank.read.controls)
        self.assertNotIn("选车", seen_rank.read.controls)

        # Gallery matching for exact grade, 'cups' wildcard with exclude_grades, hunt_any, and rejecting '领取'.
        g_rows = (_row("C级杯", 80, 210, 90, 30), _row("精选奖励", 1120, 210, 96, 28), _row("进入", 340, 648, 64, 34))
        self.assertIsNotNone(match_gallery_daily_entry(Observation(2, 0.2, frame, g_rows), cup_grade="C"))
        self.assertIsNone(match_gallery_daily_entry(Observation(2, 0.2, frame, g_rows), cup_grade="D"))
        self.assertIsNotNone(match_gallery_daily_entry(Observation(2, 0.2, frame, g_rows), cup_grade="cups"))
        self.assertIsNone(
            match_gallery_daily_entry(Observation(2, 0.2, frame, g_rows), cup_grade="cups", exclude_grades=frozenset({"C"}))
        )
        g_claim = (_row("C级杯", 80, 210, 90, 30), _row("精选奖励", 1120, 210, 96, 28), _row("领取", 340, 648, 64, 34))
        self.assertIsNone(match_gallery_daily_entry(Observation(3, 0.4, frame, g_claim), cup_grade="C"))

        g_hunt = (_row("寻车赛事：Nissan Z GT4", 80, 210, 360, 30), _row("精选奖励", 1120, 210, 96, 28), _row("进入", 340, 648, 64, 34))
        self.assertIsNotNone(match_gallery_daily_entry(Observation(4, 0.6, frame, g_hunt), hunt_any=True))

        # Ticketed cup garage ('选择参与此赛事的车辆' + '8/10+') matches daily_event_garage; ROIs & nav valid.
        garage_rows = (_row("车辆选择", 80, 80, 120, 36), _row("选择参与此赛事的车辆。", 220, 120, 240, 24), _row("8/10+", 1120, 100, 72, 26))
        frame = np.full_like(frame, 24)
        _paint_back_arrow(frame)
        _paste(frame, "tickets", 1072, 95)
        seen_g = self.catalog.read(Observation(5, 0.8, frame, garage_rows))
        self.assertEqual(seen_g.page, "daily_event_garage")
        self.assertIn("daily_cups_hub", PAGE_ROI_TABLE)
        self.assertTrue(DEFAULT_ROI_PROVIDER.rois_for("daily_cups_hub", frame))
        self.assertEqual(DEFAULT_NAV_GRAPH.problems(DEFAULT_REGISTRY), [])


class DailyCupsChartAndTicketReconcileTests(unittest.TestCase):
    """End-to-end offline tests for ``CUPS_EVENT_CHART`` & ``CupsEventJob``."""

    def test_cups_plugin_and_chart_preview_live_win_and_zero_refill_guards(self):
        plugin = DEFAULT_REGISTRY.get("daily.cups")
        self.assertEqual(plugin.validate(ROOT), [])
        self.assertEqual(plugin.intent.cost_currency, "event_ticket")
        self.assertEqual(plugin.intent.cost_amount, 1)
        pages = DEFAULT_REGISTRY.catalog_for(("daily.cups",)).pages
        self.assertEqual(CUPS_EVENT_CHART.problems(pages), [])

        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()]
        g1 = screen.Goal("Glickenhaus 004C", 0, 1, 155)
        g2 = screen.Goal("Ginetta G60", 0, 2, 75)
        g3 = screen.Goal("KTM X-Bow GTX", 1, 1, 60)

        state = {
            "page": "cups_rank",
            "wallet": (1500, 40000),
            "tickets": 8,
            "ticket_cost": 1,
            "detail_price": 1,
            "goals": (g1, g2, g3),
            "post_ticket_override": None,
        }

        def current():
            b, c = state["wallet"]
            w = dict(blue_tokens=b, coins=c)
            p = state["page"]
            if p == "cups_rank":
                return Screen(
                    "daily_cups_hub",
                    dict(w, grade="D", ranking_tab=True, goals=(), tickets=state["tickets"], ticket_cost=1),
                    buttons=("单人奖励", "返回"),
                )
            if p == "cups_solo":
                return Screen(
                    "daily_cups_hub",
                    dict(w, grade="D", ranking_tab=False, goals=state["goals"],
                         pending_cars=tuple(g.car for g in state["goals"] if g.pending),
                         rotation_track="急速之争", tickets=state["tickets"], ticket_cost=state["ticket_cost"]),
                    buttons=("比赛#选车", "返回"),
                )
            if p == "daily_event_garage":
                return Screen("daily_event_garage", w, buttons=("返回",))
            if p == "detail":
                scr = car((b, c), "开始#票券发车", score=2540, fuel=5, tank=5)
                return Screen("detail", dict(scr.facts, price=state["detail_price"], tickets=state["tickets"]),
                              buttons=("开始#票券发车", "返回"))
            if p == "solo_result":
                return Screen("solo_result", dict(race_time="00:41.250"), buttons=("继续",))
            if p == "rewards":
                return Screen("rewards", dict(coins_earned=3500, race_time="00:41.250"), buttons=("继续",))
            return Screen("daily_cups_hub", w, buttons=("返回",))

        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(_x, _y):
            p = state["page"]
            if p == "cups_rank":
                state["page"] = "cups_solo"
            elif p == "cups_solo":
                state["page"] = "daily_event_garage"
            elif p == "detail":
                state["tickets"] = (
                    state["post_ticket_override"]
                    if state["post_ticket_override"] is not None
                    else state["tickets"] - 1
                )
                state["page"] = "racing"
            elif p == "solo_result":
                state["page"] = "rewards"
            elif p == "rewards":
                state["wallet"] = (state["wallet"][0] + 155, state["wallet"][1] + 3500)
                state["goals"] = (screen.Goal("Glickenhaus 004C", 1, 1, 155), g2, g3)
                state["page"] = "cups_solo"
            return True

        rig.tap = on_tap
        settled_events: list[dict] = []

        class Port:
            def seek_gallery(self) -> bool:
                return False

            def choose(self, _run, grade: str, pending_cars: tuple[str, ...]) -> PickerResult:
                self.last = (grade, pending_cars)
                state["page"] = "detail"
                cand = _cand("g004c", title="Glickenhaus 004C", score=2540, fuel=5, cap=5)
                return PickerResult(
                    PickerStatus.READY, "selected_ready", candidate=cand,
                    car=Car(FIGURES, 2540, 5, 5), facts={"vehicle_title": "Glickenhaus 004C"},
                )

            def drive(self, entered, *, joining: bool, grade: str, rotation_track: str | None) -> Drive:
                entered()
                state["page"] = "solo_result"
                return Drive.FINISHED

        port = Port()
        # 1) Preview: ranking tab -> switches to solo tab -> choose -> detail -> preview (0 ledger entries!).
        prev = CupsEventJob(rig.gateway, rig.clock, port, target_grade="D", preview=True, journal=rig.journal).run()
        self.assertEqual((prev.kind, prev.result, len(rig.ledger.entries)), ("finished", "preview", 0))
        self.assertEqual(port.last, ("D", ("Glickenhaus 004C", "Ginetta G60")))

        # 2) Live 1-ticket cup win: books 1 round (+3500 coins, +155 blue), tickets 8->7, cup_win=True!
        state["page"] = "cups_solo"
        live = CupsEventJob(
            rig.gateway, rig.clock, port, target_grade="D", preview=False,
            on_settled=lambda f: settled_events.append(dict(f)), journal=rig.journal,
        ).run()
        self.assertEqual((live.kind, live.result), ("finished", "round"), rig.events[-8:])
        self.assertEqual(rig.ledger.income(), {"daily.cups": (1, 3500)})
        self.assertEqual(len(settled_events), 1)
        self.assertTrue(settled_events[0]["cup_win"])
        self.assertTrue(settled_events[0]["ticket_reconciled"])
        self.assertEqual((settled_events[0]["tickets_before"], settled_events[0]["tickets_after"]), (8, 7))

        # 3) Zero tickets -> Finish('empty') immediately with 0 taps & 0 starts (NEVER refills!).
        state["tickets"] = 0
        taps_before = len(rig.taps)
        empty = CupsEventJob(rig.gateway, rig.clock, port, target_grade="D", preview=False).run()
        self.assertEqual((empty.kind, empty.result, empty.facts["reason"]), ("finished", "empty", "tickets_exhausted"))
        self.assertEqual(len(rig.taps), taps_before)

        # 4) Unexpected 2-ticket cost on cup hub -> Fail(Fault.SPENDING)!
        state["tickets"], state["ticket_cost"] = 8, 2
        bad_cost = CupsEventJob(rig.gateway, rig.clock, port, target_grade="D", preview=False).run()
        self.assertEqual((bad_cost.kind, bad_cost.fault, bad_cost.result), ("failed", Fault.SPENDING, "unexpected_cup_ticket_cost"))

        # 5) Unexpected 2-ticket price on cup detail -> Fail(Fault.SPENDING) with 0 new starts!
        state["ticket_cost"], state["detail_price"] = 1, 2
        starts_before = len(rig.ledger.entries)
        bad_det = CupsEventJob(rig.gateway, rig.clock, port, target_grade="D", preview=False).run()
        self.assertEqual((bad_det.kind, bad_det.fault, bad_det.result), ("failed", Fault.SPENDING, "unexpected_ticket_cost"))
        self.assertEqual(len(rig.ledger.entries), starts_before)

        # 6) All cup goals done -> Finish('goal') with 0 new starts!
        state["detail_price"] = 1
        state["page"] = "cups_solo"
        state["goals"] = (
            screen.Goal("Glickenhaus 004C", 1, 1, 155),
            screen.Goal("Ginetta G60", 2, 2, 75),
            g3,
        )
        goal_out = CupsEventJob(rig.gateway, rig.clock, port, target_grade="D", preview=False).run()
        self.assertEqual((goal_out.kind, goal_out.result), ("finished", "goal"))

        # The observed remaining tickets cannot override a verified launch and finish.
        state["goals"] = (g1, g2, g3)
        state["tickets"], state["post_ticket_override"] = 8, 5
        bad_t = CupsEventJob(rig.gateway, rig.clock, port, target_grade="D", preview=False).run()
        self.assertEqual((bad_t.kind, bad_t.result), ("finished", "round"))
        self.assertFalse(bad_t.facts["ticket_reconciled"])
        self.assertFalse(rig.ledger.in_flight)


class PureDailyEventPolicyAndReconcileTests(unittest.TestCase):
    """Pure unit tests for ``DailyEventCarPolicy``, strategy adapters, and ``reconcile_ticket_round``."""

    def test_daily_event_car_policy_for_cups_condition_and_hunt(self):
        c_goal = _cand("g004c", title="Glickenhaus 004C", score=2400, fuel=4)
        c_other = _cand("ds", title="DS Automobiles DS E-Tense", score=2900, fuel=6)
        c_dry = _cand("g60", title="Ginetta G60", score=2600, fuel=0, playable=False)

        # Cups: ignores higher-score non-goal car; picks pending goal car immediately.
        cup_pol = DailyEventCarPolicy(
            priority_cars=("Glickenhaus 004C", "Ginetta G60"),
            allow_any_fallback=False, prefer_highest_score=False, strict_priority_order=False,
        )
        s0 = ScanSummary(0, True, False, False, 0)
        self.assertEqual(cup_pol.decide((c_other,), s0)[0], PolicyAction.SCROLL_NEXT)
        self.assertEqual(cup_pol.decide((c_other, c_goal), s0)[:2], (PolicyAction.PICK, c_goal))

        # The completed survey takes precedence over an unreadable edge card.
        s_end_clean = ScanSummary(2, False, True, True, 0)
        s_end_dirty = ScanSummary(2, False, True, True, 1)
        self.assertEqual(cup_pol.decide((c_other, c_dry), s_end_clean)[0], PolicyAction.EMPTY)
        self.assertEqual(cup_pol.decide((c_other, c_dry), s_end_dirty)[0], PolicyAction.UNSURE)

        # Hunt: prefers highest-score fuelled car after full survey, rewinds when strongest was earlier.
        hunt_pol = DailyEventCarPolicy(allow_any_fallback=True, prefer_highest_score=True)
        self.assertEqual(hunt_pol.decide((c_goal,), s0)[0], PolicyAction.SCROLL_NEXT)
        s_surveyed = ScanSummary(2, False, True, True, 0, candidates_seen=(c_other, c_goal))
        self.assertEqual(hunt_pol.decide((c_goal,), s_surveyed)[0], PolicyAction.SCROLL_PREV)
        self.assertEqual(hunt_pol.decide((c_other,), s_surveyed)[:2], (PolicyAction.PICK, c_other))

    def test_reconcile_ticket_round_and_strategy_adapters(self):
        ok_cup = reconcile_ticket_round("daily.cups", {
            "before": (1000, 50000), "after": (1155, 53500),
            "tickets_before": 8, "tickets_after": 7, "ticket_cost": 1, "cup_win": True,
        })
        self.assertTrue(ok_cup.ok)
        self.assertEqual((ok_cup.tickets_spent_net, ok_cup.blue_delta, ok_cup.coins_delta, ok_cup.cup_win), (1, 155, 3500, True))

        # +1 natural 10-min ticket regen during race is allowed
        regen = reconcile_ticket_round("daily.hunt", {
            "before": (1000, 50000), "after": (1000, 54000),
            "tickets_before": 6, "tickets_after": 5, "ticket_cost": 2,
        })
        self.assertTrue(regen.ok)

        # Return counts can be noisy. Only the authorized price is mandatory.
        self.assertEqual(reconcile_ticket_round("daily.cups", {
            "before": (1000, 50000), "after": (950, 53500), "tickets_before": 8, "tickets_after": 7, "ticket_cost": 1,
        }).reason, "ticket_reconciled")
        self.assertEqual(reconcile_ticket_round("daily.cups", {
            "before": (1000, 50000), "after": (1000, 53500), "tickets_before": 8, "tickets_after": 6, "ticket_cost": 1,
        }).reason, "ticket_reading_changed")
        self.assertEqual(reconcile_ticket_round("daily.cups", {
            "before": (1000, 50000), "after": (1000, 53500), "tickets_before": 1, "tickets_after": 10, "ticket_cost": 1,
        }).reason, "ticket_reading_changed")
        self.assertEqual(reconcile_ticket_round("daily.cups", {
            "before": (1000, 50000), "after": (1000, 53500), "tickets_before": 8, "tickets_after": 6, "ticket_cost": 2,
        }).reason, "unexpected_ticket_cost")

        # Pure condition & hunt strategy adapters
        base_doc = {
            "schema_version": 2, "city": "西部牧场", "track": "曲直高速", "event_id": 33,
            "nitro_policy": {"auto_sw": False, "auto_perfect_blue": False},
            "actions": [
                {"id": "curve_drift_sw", "action": "hold_drift", "progress_gte": 51, "until_progress_gte": 62, "max_duration_ms": 4000},
                {"id": "late_drift_sw", "action": "hold_drift", "progress_gte": 77, "until_progress_gte": 88, "max_duration_ms": 4000},
            ],
        }
        plan_spin = ConditionPlan(False, (), frozenset({"perfect", "spin"}), True, 2, 0, {})
        adapted_cond = adapt_condition_strategy(base_doc, plan_spin)
        self.assertEqual(adapted_cond["nitro_policy"]["auto_perfect_blue"], True)
        self.assertTrue(any(a["action"] == "double_tap_360" for a in adapted_cond["actions"]))

        adapted_hunt = adapt_hunt_strategy(base_doc, screen.MACH, 3097)
        self.assertEqual([a["max_duration_ms"] for a in adapted_hunt["actions"]], [5800, 5800])


class DailyEventHostAndBridgeIntegrationTests(unittest.TestCase):
    """Offline tests for ``DailyEventHost`` (`seek_gallery`, `choose`, `drive`, `on_settled`) & ``bridge.py``."""

    def _make_stub_host(self, tmp: Path, gateway: Gateway, clock: VirtualClock):
        taps: list[tuple[int, int]] = []
        journal_rows: list[tuple[str, dict]] = []
        host = SimpleNamespace(
            context=SimpleNamespace(tasker=SimpleNamespace(stopping=False)),
            root=ROOT,
            data_root=tmp,
            folder=tmp / "debug/engine",
            gateway=gateway,
            observer=gateway.observer,
            ledger=gateway.ledger,
            clock=clock,
            shown=np.zeros((720, 1280, 3), np.uint8),
            tap=lambda x, y: taps.append((x, y)) or True,
            capture=lambda: np.zeros((720, 1280, 3), np.uint8),
            read=lambda _im: [],
            read_part=lambda _im, _roi: [],
            read_line=lambda _im, _roi: [],
            identify=lambda _im: SimpleNamespace(page=None, facts={}),
            journal=lambda ev, **kw: journal_rows.append((ev, kw)),
        )
        return host, taps, journal_rows

    def test_host_seek_gallery_enters_matching_cup_and_blocks_spend_and_refill(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            clock = VirtualClock()
            frame = np.full((720, 1280, 3), 24, np.uint8)
            _paint_back_arrow(frame)
            _paint_wallet_icon(frame)
            rows = [
                _row("1,500+", 700, 18, 80, 24),
                _row("60,000+", 860, 18, 95, 24),
                _row("每日赛事", 80, 76, 120, 28),
                _row("D级杯", 80, 210, 96, 30),
                _row("精选奖励", 1120, 210, 96, 28),
                _row("进入", 340, 648, 64, 34),
            ]
            cat = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=None)
            obs = Observer(lambda: (clock.sleep(0.05) or frame.copy()), lambda _im: list(rows), cat, clock, lambda: False)
            gw = Gateway(obs, lambda x, y: True, StartLedger(tmp / "s.jsonl", clock.wall))
            stub, taps, jlog = self._make_stub_host(tmp, gw, clock)

            # Refill is unconditionally rejected!
            with self.assertRaises(ValueError):
                DailyEventHost(stub, None, mode_key="daily.cups", event_arg="D", options={"refill": True})

            dh = DailyEventHost(stub, None, mode_key="daily.cups", event_arg="D")
            self.assertTrue(dh.seek_gallery())
            self.assertEqual(len(taps), 1)
            self.assertEqual(gw.tracker.streak, 0)  # foreign_input() called after tap!

            # Spend word on gallery -> seek_gallery refuses with 0 new taps!
            rows.append(_row("购买", 600, 360, 64, 28))
            self.assertFalse(dh.seek_gallery())
            self.assertEqual(dh.last_error_facts["phase"], "gallery_risk")
            self.assertEqual(len(taps), 1)

            # on_settled tracks drained cars, skipped lost cup cars, and reconciliation records!
            rec = dh.on_settled({
                "before": (1500, 40000), "after": (1500, 42000),
                "tickets_before": 8, "tickets_after": 7, "ticket_cost": 1, "cup_win": False,
                "detail": {"fuel": 1}, "selection": {"vehicle_title": "Ginetta G60"},
            })
            self.assertTrue(rec.ok)
            self.assertIn("Ginetta G60", dh.skipped_cup_cars)
            self.assertEqual(len(dh.reconciliations), 1)
            self.assertTrue(any(ev == "ticket_reconcile" for ev, _ in jlog))

    def test_host_drive_adapts_strategy_restores_overlay_and_handles_stop(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            clock = VirtualClock()
            cat = DEFAULT_REGISTRY.catalog_for(("daily.condition",), root=None)
            obs = Observer(lambda: np.zeros((720, 1280, 3), np.uint8), lambda _im: [], cat, clock, lambda: False)
            gw = Gateway(obs, lambda x, y: True, StartLedger(tmp / "s.jsonl", clock.wall))
            stub, _, _ = self._make_stub_host(tmp, gw, clock)
            dh = DailyEventHost(stub, None, mode_key="daily.condition")
            entered_calls: list[bool] = []

            fake_done = SimpleNamespace(status="finished_race", stop_reason="", accepted_progress=100)
            with mock.patch("ma9_agent.engine.daily_event_host.run_td_strategy_race", return_value=fake_done) as run_race, \
                 mock.patch.object(dh._overlay, "restore") as restore:
                res = dh.drive(lambda: entered_calls.append(True), joining=True, plan=None)
            self.assertEqual(res, Drive.FINISHED)
            restore.assert_called_once()
            self.assertTrue(run_race.call_args.kwargs["join_in_progress"])

            stop_done = SimpleNamespace(status="stopped", stop_reason="stop", accepted_progress=20)
            with mock.patch("ma9_agent.engine.daily_event_host.run_td_strategy_race", return_value=stop_done), \
                 mock.patch.object(dh._overlay, "restore") as restore2:
                with self.assertRaises(Stopped):
                    dh.drive(lambda: None, joining=True, plan=None)
            restore2.assert_called_once()

    def test_host_choose_runs_car_picker_for_cups_and_never_touches_start(self):
        from test_engine_pages import J50, shot

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            clock = VirtualClock()
            f_garage = np.full((720, 1280, 3), 28, np.uint8)
            _paint_back_arrow(f_garage)
            _paint_wallet_icon(f_garage)
            g_rows = [
                _row("车辆选择", 80, 80, 120, 36),
                _row("D级杯", 220, 80, 96, 30),
                _row("22,606+", 700, 18, 80, 24),
                _row("17,743,118+", 860, 18, 115, 24),
            ]
            j50_frame, j50_rows = shot(J50)
            state = {"phase": "garage"}

            cat = DEFAULT_REGISTRY.catalog_for(("daily.cups",), root=None)
            mp_cat = DEFAULT_REGISTRY.catalog_for(("classic",), root=ROOT)
            cat.pages["detail"] = mp_cat.pages["detail"]

            obs = Observer(
                lambda: (clock.sleep(0.1) or (f_garage.copy() if state["phase"] == "garage" else j50_frame.copy())),
                lambda _im: list(g_rows if state["phase"] == "garage" else j50_rows),
                cat, clock, lambda: False,
            )
            gw = Gateway(obs, lambda x, y: True, StartLedger(tmp / "c.jsonl", clock.wall))
            stub, taps, _ = self._make_stub_host(tmp, gw, clock)

            def tap_fn(x: int, y: int) -> bool:
                taps.append((x, y))
                state["phase"] = "detail"
                return True

            stub.tap = tap_fn
            dh = DailyEventHost(stub, None, mode_key="daily.cups", event_arg="D")
            target_cand = _cand("g004c", title="Glickenhaus 004C", score=3229, fuel=5, cap=5, x=320)
            other_cand = _cand("ds", title="DS Automobiles DS E-Tense", score=3500, fuel=6, cap=6, x=760)
            with mock.patch("ma9_agent.engine.daily_event_host.CardReader.read_visible", return_value=(other_cand, target_cand)), \
                 mock.patch("ma9_agent.engine.daily_event_host.GarageScrollDriver.at_origin", return_value=True):
                picked = dh.choose(None, "D", ("Glickenhaus 004C", "Ginetta G60"))
            self.assertEqual(picked.status, PickerStatus.READY, picked)
            self.assertEqual(taps, [(334, 333)])  # Opens ONLY the pending cup car card, NEVER Start!
            self.assertEqual(len(gw.ledger.entries), 0)
            self.assertEqual(picked.facts["vehicle_title"], "Glickenhaus 004C")

    def test_bridge_routes_all_daily_modes_natively_and_respects_explicit_disable(self):
        self.assertTrue(DEFAULT_ENGINE_GRAY_CONFIG["modes"]["daily_events"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(ENGINE_GRAY_ENV, None)
                self.assertTrue(gray_engine_enabled(root, mode="daily_events"))
                self.assertFalse(gray_engine_enabled(root, params={"use_state_engine": False}, mode="daily_events"))

            # 2) Route normalization covers cups / D-S / hunt / condition.
            self.assertEqual(resolve_daily_event_route("D"), ("daily.cups", "D级杯", "D"))
            self.assertEqual(resolve_daily_event_route("cups"), ("daily.cups", "杯赛蓝币", "cups"))
            self.assertEqual(resolve_daily_event_route("hunt"), ("daily.hunt", "寻车赛事", "hunt"))
            self.assertEqual(resolve_daily_event_route("condition"), ("daily.condition", "条件赛事", "condition"))
            self.assertEqual(resolve_daily_event_route("any", family="daily_condition"), ("daily.condition", "条件赛事", "condition"))

            # 3) _build_mode_job wires pure DailyEventHost + Cups/Hunt/Condition Jobs (never legacy DailyHost!).
            clock = VirtualClock()
            for mode_key, ev_arg, job_cls in (
                ("daily.cups", "D", CupsEventJob),
                ("daily.hunt", "hunt", HuntEventJob),
                ("daily.condition", "condition", ConditionEventJob),
            ):
                cat = DEFAULT_REGISTRY.catalog_for((mode_key,), root=None)
                obs = Observer(lambda: np.zeros((720, 1280, 3), np.uint8), lambda _im: [], cat, clock, lambda: False)
                gw = Gateway(obs, lambda x, y: True, StartLedger(root / f"{mode_key}.jsonl", clock.wall))
                stub, _, _ = self._make_stub_host(root, gw, clock)
                port, job, meta = _build_mode_job(
                    stub.context, stub, None, mode_key=mode_key, preview=True, goal=Goal(),
                    use_default_series_goal=False, protect_rating=False, strategy_override=None,
                    selection_options=None, daily_options={"event_keyword": "惊艳亮相"},
                    daily_event_arg=ev_arg, allow_weak=True, cycle=None,
                    require_post_lobby=False, on_loot_progress=None,
                )
                self.assertIsInstance(port, DailyEventHost)
                self.assertIsInstance(job, job_cls)
                self.assertEqual(meta["mode"], mode_key)

            # Refill rejected at build_bridged_daily_event_job & desktop/Android bridge entrypoints!
            with self.assertRaises(ValueError):
                build_bridged_daily_event_job(
                    stub, None, mode_key="daily.cups", daily_options={"refill": True},
                    daily_event_arg="D", preview=False,
                )

            # 4) Desktop & Android gray entrypoints forward mode/args and include ticket_reconciliations!
            ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
            rec = TicketReconciliation("daily.cups", True, "ticket_reconciled", 8, 7, 1, 1, 1500, 1655, 155, 40000, 43500, 3500, True)
            ok_sum = BridgeSummary(
                ok=True, status_code="completed", terminal="round_limit",
                booked_rounds=1, booked_coins=3500, starts_sent=1,
                report=Report("finished", "daily.cups: goal", {"daily.cups": 1}, {}),
                facts={"tickets_before": 8, "tickets_after": 7, "cup_win": True},
                loot_meta={"mode": "daily.cups", "reconciliations": [rec]},
            )
            with mock.patch("ma9_agent.engine.bridge.execute_bridged_job", return_value=ok_sum) as mocked_exec, \
                 mock.patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                self.assertTrue(run_desktop_daily(ctx, root, "daily_events", SimpleNamespace(event="C", mode="race", rounds=1)))
                self.assertEqual(mocked_exec.call_args.kwargs["mode_key"], "daily.cups")
                self.assertEqual(mocked_exec.call_args.kwargs["daily_event_arg"], "C")

                self.assertTrue(run_desktop_daily(ctx, root, "daily_condition", SimpleNamespace(mode="preview", rounds=0, event_keyword="惊艳亮相")))
                self.assertEqual(mocked_exec.call_args.kwargs["mode_key"], "daily.condition")

                session = SimpleNamespace(
                    context=ctx,
                    storage=SimpleNamespace(bundle_root=ROOT, data_root=root),
                    _emit_log=lambda _m: None,
                )
                result_cls = lambda *a: SimpleNamespace(ok=a[0], task_id=a[1], status=a[2], summary=a[3], stop_reason=a[4], elapsed=a[5], report=a[6])
                ares = run_android_bridged_task(session, "daily_events", {"event": "S", "mode": "race"}, 0.0, result_cls)
                self.assertTrue(ares.ok)
                self.assertEqual(ares.status, "completed")
                self.assertEqual(ares.report["ticket_reconciliations"][0]["tickets_spent_net"], 1)

                with self.assertRaises(ValueError):
                    run_android_bridged_task(session, "daily_events", {"event": "D", "mode": "race", "refill": True}, 0.0, result_cls)


if __name__ == "__main__":
    unittest.main()
