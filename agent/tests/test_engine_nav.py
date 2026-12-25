"""Unit and integration tests for ``ma9_agent.engine.nav`` and Step 1 engine defect fixes."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from engine_kit import FIGURES, Rig, Screen, VirtualClock, car, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.common_pages import _home, home, menu
from ma9_agent.engine.daily_flow import DailyJob, Played
from ma9_agent.engine.evidence import Car, Observation, PageCatalog
from ma9_agent.engine.gateway import Effect, Gateway, Observer
from ma9_agent.engine.host import DailyHost
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import ActionIntent, DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
from ma9_agent.engine.mp_pages import CLASSIC, multiplayer_pages
from ma9_agent.engine.nav import (
    DEFAULT_NAV_GRAPH,
    PAGE_NAV_CONTROLS,
    EdgeKind,
    NavEdge,
    NavGraph,
    build_nav_page_pack,
    run_navigate_to,
)
from ma9_agent.engine.page_pack import compose_page_packs
from ma9_agent.engine.recovery import Fault
from test_engine_pages import shot

ROOT = Path(__file__).resolve().parents[2]


def _make_fake_host(rig: Rig) -> SimpleNamespace:
    return SimpleNamespace(
        context=SimpleNamespace(tasker=SimpleNamespace(stopping=False, controller=None)),
        root=ROOT,
        data_root=ROOT,
        folder=rig.folder,
        clock=rig.clock,
        gateway=rig.gateway,
        observer=rig.gateway.observer,
        stopping=lambda: rig.stop,
        journal=rig.journal,
    )


class DeclarativeNavTests(unittest.TestCase):
    def test_three_edge_kinds_and_dynamic_home_icon_vs_back_stack_routing(self):
        # 1. car.detail has no Home icon -> always steps back 1 level to car.list via BACK_STACK,
        #    then car.list jumps home in 1 HOME_ICON hop when template-verified Home icon is present.
        from_detail = DEFAULT_NAV_GRAPH.plan_route("car.detail", "home.*", available_controls={"返回"})
        self.assertIsNotNone(from_detail)
        self.assertEqual(
            [(e.src, e.dst, e.kind, e.control) for e in from_detail],
            [
                ("car.detail", "car.list", EdgeKind.BACK_STACK, "返回"),
                ("car.list", "mp.hub", EdgeKind.HOME_ICON, "主页"),
            ],
        )

        # 2. On car.list: with Home icon present -> 1-hop HOME_ICON; without Home icon -> strict BACK_STACK.
        fast = DEFAULT_NAV_GRAPH.plan_route("car.list", "home.*", available_controls={"主页", "返回"})
        self.assertEqual(len(fast), 1)
        self.assertEqual((fast[0].kind, fast[0].control, fast[0].effect), (EdgeKind.HOME_ICON, "主页", Effect.BACK))

        stacked = DEFAULT_NAV_GRAPH.plan_route("car.list", "home.*", available_controls={"返回"})
        self.assertIsNotNone(stacked)
        self.assertEqual(
            [(e.src, e.dst, e.kind, e.control) for e in stacked],
            [
                ("car.list", "mp.classic_lobby", EdgeKind.BACK_STACK, "返回"),
                ("mp.classic_lobby", "mp.hub", EdgeKind.BACK_STACK, "返回"),
            ],
        )

        # 3. Direct tab switching and MP mode entry routing from any Home tab.
        to_trial = DEFAULT_NAV_GRAPH.plan_route("home.season", "mp.trial_lobby", available_controls={"多人"})
        self.assertEqual(
            [(e.src, e.dst, e.kind, e.control) for e in to_trial],
            [
                ("home.season", "mp.hub", EdgeKind.DIRECT, "多人"),
                ("mp.hub", "mp.trial_lobby", EdgeKind.DIRECT, "试驾挑战"),
            ],
        )

    def test_mp_hub_exposes_bottom_tabs_and_navigates_directly_to_home_daily(self):
        cat = PageCatalog(multiplayer_pages(ROOT))
        hub_frame, hub_rows = shot("主页选中_无奖励")
        seen_hub = cat.read(Observation(1, 0.0, hub_frame, hub_rows))
        self.assertEqual(seen_hub.page, "hub")
        self.assertTrue({"通行证", "赛季", "每日", "俱乐部", "单人"} <= set(seen_hub.read.controls))
        self.assertNotIn("多人", seen_hub.read.controls)

        route = DEFAULT_NAV_GRAPH.plan_route("mp.hub", "home.daily", available_controls=seen_hub.read.controls)
        self.assertEqual(
            [(e.src, e.dst, e.kind, e.control) for e in route],
            [("mp.hub", "home.daily", EdgeKind.DIRECT, "每日")],
        )

        # Build a real Home·Daily screen matching the same wallet (22606, 17743118) with white-highlighted 每日 tab.
        daily_frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        daily_frame[:70] = hub_frame[:70]
        daily_frame[630:685, 475:595] = (245, 245, 245)
        daily_rows = tuple(r for r in hub_rows if r["box"][1] < 80 or r["box"][1] >= 600)
        seen_daily = cat.read(Observation(2, 0.4, daily_frame, daily_rows))
        self.assertEqual((seen_daily.page, seen_daily.facts.get("active_tab")), ("home", "home.daily"))

        temp = Rig([])
        self.addCleanup(temp.close)
        clock = VirtualClock()
        state = {"screen": "hub"}
        tapped: list[str] = []

        def capture():
            clock.sleep(0.2)
            return (hub_frame if state["screen"] == "hub" else daily_frame).copy()

        def recognize(_frame):
            return list(hub_rows if state["screen"] == "hub" else daily_rows)

        def on_tap(x, y):
            ctrl = seen_hub.read.controls["每日"]
            lx, ty, w, h = ctrl.box
            self.assertTrue(lx <= x <= lx + w and ty <= y <= ty + h, (x, y, ctrl.box))
            tapped.append("每日")
            state["screen"] = "daily"
            return True

        ledger = StartLedger(temp.folder / "starts.jsonl", clock.wall)
        observer = Observer(capture, recognize, cat, clock, lambda: False)
        gateway = Gateway(observer, on_tap, ledger)
        host = SimpleNamespace(gateway=gateway, clock=clock, journal=lambda *_a, **_kw: None)
        out = run_navigate_to(host, "home.daily", job="nav.hub_to_daily")
        self.assertEqual((out.kind, out.result), ("finished", "arrived"))
        self.assertEqual(out.facts["nav_node"], "home.daily")
        self.assertEqual(out.facts["balance"], (22606, 17743118))
        self.assertEqual(tapped, ["每日"])

    def test_no_phantom_edges_and_missing_controls_wait_instead_of_subpage_or_tab_detour(self):
        for edge in DEFAULT_NAV_GRAPH.edges:
            src_page = DEFAULT_NAV_GRAPH.nodes[edge.src].page
            self.assertIn(edge.control, PAGE_NAV_CONTROLS[src_page], edge)

        # Missing '返回' on Classic lobby must NOT dive into '选车 -> garage -> 主页'.
        self.assertIsNone(DEFAULT_NAV_GRAPH.plan_route("mp.classic_lobby", "home.*", available_controls={"选车"}))
        # Missing '每日' on MP hub must NOT detour via '试驾挑战 -> series -> 主页' or sibling tab '赛季 -> 每日'.
        self.assertIsNone(
            DEFAULT_NAV_GRAPH.plan_route(
                "mp.hub",
                "home.daily",
                available_controls={"经典系列赛", "试驾挑战", "赛季"},
            )
        )
        # 'home.multiplayer' target is satisfied directly by 'mp.hub' (zero bounce).
        self.assertEqual(DEFAULT_NAV_GRAPH.plan_route("mp.hub", "home.multiplayer"), ())

    def test_navigator_oscillation_and_no_progress_circuit_breakers(self):
        wallet = dict(blue_tokens=800, coins=50000)
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in multiplayer_pages()]

        # 1a. Planner-level immunity: even if a custom graph claims series --主页--> home.daily,
        #     plan_route refuses DIRECT (试驾挑战) followed by HOME_ICON (主页) with 0 taps sent.
        bad_edges = [
            *(e for e in DEFAULT_NAV_GRAPH.edges if not (e.src == "mp.trial_lobby" and e.control == "主页")),
            NavEdge("mp.trial_lobby", "home.daily", EdgeKind.HOME_ICON, "主页", Effect.BACK, cost=0.8),
        ]
        detour_graph = NavGraph(DEFAULT_NAV_GRAPH.nodes.values(), bad_edges)
        self.assertIsNone(
            detour_graph.plan_route("mp.hub", "home.daily", available_controls={"试驾挑战"})
        )

        # 1b. Runtime oscillation breaker: when a valid monotonic route (home.season -> mp.hub -> mp.classic_lobby)
        #     is bounced back by the client (A -> B -> A), _NavTracker aborts in 2 taps instead of 16 inputs.
        osc_state = {"page": "season"}
        osc_screens = {
            "season": Screen("home", dict(wallet, active_tab="home.season"), buttons=("多人",)),
            "hub": Screen("hub", dict(wallet, closed=()), buttons=("经典系列赛", "每日")),
        }
        rig_osc = Rig(specs, lambda: osc_screens[osc_state["page"]])
        self.addCleanup(rig_osc.close)

        def osc_tap(x, y):
            label = rig_osc.taps[-1]
            if osc_state["page"] == "season" and label == "多人":
                osc_state["page"] = "hub"
            elif osc_state["page"] == "hub" and label == "经典系列赛":
                osc_state["page"] = "season"
            return True

        rig_osc.tap = osc_tap
        out_osc = run_navigate_to(_make_fake_host(rig_osc), "mp.classic_lobby", job="nav.osc")
        self.assertEqual(
            (out_osc.kind, out_osc.fault, out_osc.result),
            ("failed", Fault.STUCK, "nav_oscillation:home.season->多人"),
        )
        self.assertEqual(rig_osc.taps, ["多人", "经典系列赛"])

        # 2. Same-node resilience + stall breaker: 1 swallowed tap retries cleanly, 3 dead taps trip nav_no_progress.
        swallow_state = {"page": "hub", "attempts": 0}
        stall_screens = {
            "hub": Screen("hub", dict(wallet, closed=()), buttons=("每日",)),
            "daily": Screen("home", dict(wallet, active_tab="home.daily"), buttons=("多人",)),
        }
        rig_retry = Rig(specs, lambda: stall_screens[swallow_state["page"]])
        self.addCleanup(rig_retry.close)

        def retry_tap(x, y):
            swallow_state["attempts"] += 1
            if swallow_state["attempts"] >= 2:
                swallow_state["page"] = "daily"
            return True

        rig_retry.tap = retry_tap
        out_retry = run_navigate_to(_make_fake_host(rig_retry), "home.daily", job="nav.retry_ok")
        self.assertEqual((out_retry.kind, out_retry.result), ("finished", "arrived"))
        self.assertEqual(rig_retry.taps, ["每日", "每日"])

        rig_dead = Rig(specs, lambda: stall_screens["hub"])
        self.addCleanup(rig_dead.close)
        out_dead = run_navigate_to(_make_fake_host(rig_dead), "home.daily", job="nav.dead_ctrl")
        self.assertEqual(
            (out_dead.kind, out_dead.fault, out_dead.result),
            ("failed", Fault.STUCK, "nav_no_progress:mp.hub->每日"),
        )
        self.assertEqual(rig_dead.taps, ["每日", "每日", "每日"])

    def test_home_icon_template_and_nav_page_pack_composition(self):
        icon = cv2.imdecode(
            np.frombuffer((ROOT / "assets/resource/image/navigation/home.png").read_bytes(), dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        frame[7:53, 1227:1274] = icon
        obs = Observation(1, 0.0, frame, ({"text": "车辆战利品", "confidence": 0.99, "box": [120, 90, 140, 30]},))
        ctrls = _home(obs, ROOT)
        self.assertIn("主页", ctrls)
        self.assertEqual(ctrls["主页"].point, (1250, 30))

        menu_read = menu(obs, ROOT)
        self.assertIsNotNone(menu_read)
        self.assertEqual(menu_read.facts["nav_node"], "daily.event_hub")
        self.assertIn("主页", menu_read.controls)

        nav_cat = compose_page_packs(*DEFAULT_REGISTRY.page_packs_for(root=ROOT), build_nav_page_pack(ROOT))
        seen = nav_cat.read(obs)
        self.assertEqual(seen.page, "daily_event")
        self.assertIn("主页", seen.read.controls)

    def test_defect1_home_non_mp_tab_with_series_poster_still_exposes_mp_tab(self):
        frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        frame[18:43, 648:673] = (240, 128, 20)
        frame[630:685, 265:385] = (245, 245, 245)
        rows = (
            {"text": "500+", "confidence": 0.99, "box": [700, 18, 70, 28]},
            {"text": "10,000+", "confidence": 0.99, "box": [860, 18, 95, 28]},
            {"text": "特殊系列赛海报", "confidence": 0.99, "box": [420, 260, 220, 36]},
            {"text": "通行证", "confidence": 0.99, "box": [80, 650, 80, 32]},
            {"text": "赛季", "confidence": 0.99, "box": [290, 650, 70, 32]},
            {"text": "每日", "confidence": 0.99, "box": [490, 650, 70, 32]},
            {"text": "多人", "confidence": 0.99, "box": [710, 650, 70, 32]},
            {"text": "俱乐部", "confidence": 0.99, "box": [910, 650, 80, 32]},
        )
        read_season = home(Observation(1, 0.0, frame, rows))
        self.assertIsNotNone(read_season)
        self.assertEqual(read_season.facts["active_tab"], "home.season")
        self.assertIn("多人", read_season.controls)
        self.assertIn("每日", read_season.controls)

        mp_frame = np.full((720, 1280, 3), 24, dtype=np.uint8)
        mp_frame[630:685, 690:810] = (245, 245, 245)
        mp_rows = (
            *rows,
            {"text": "世界系列赛", "confidence": 0.99, "box": [160, 440, 130, 30]},
        )
        read_mp_cards = home(Observation(2, 0.0, mp_frame, mp_rows))
        self.assertIsNotNone(read_mp_cards)
        self.assertEqual(read_mp_cards.facts["active_tab"], "home.multiplayer")
        self.assertNotIn("多人", read_mp_cards.controls)

    def test_defect2_mp_lobby_handles_slide_in_menu_and_direct_detail_without_relocate_loop(self):
        wallet = dict(blue_tokens=800, coins=50000)
        lobby_scr = Screen(
            "lobby",
            dict(wallet, series=CLASSIC, league="钻石", rating=1820, milestone=12000),
            buttons=("开始#选车", "返回"),
        )
        menu_scr = Screen("menu", dict(wallet, subpage="menu.subpage"), buttons=("返回",))
        garage_scr = Screen("garage", dict(wallet, league="钻石"), buttons=("返回",))
        detail_scr = car((800, 50000), "开始#发车", score=4461, fuel=4, tank=4)
        detail_scr = Screen("detail", detail_scr.facts, buttons=("开始#发车", "返回"))

        for post_tap_mode in ("slide_in_menu", "direct_detail"):
            with self.subTest(post_tap_mode=post_tap_mode):
                state = {"phase": "lobby", "menu_reads": 0}

                def current():
                    p = state["phase"]
                    if p == "lobby":
                        return lobby_scr
                    if p == "menu_slide":
                        state["menu_reads"] += 1
                        if state["menu_reads"] >= 5:
                            state["phase"] = "garage"
                            return garage_scr
                        return menu_scr
                    if p == "detail_first":
                        return detail_scr
                    if p == "garage":
                        return garage_scr
                    return detail_scr

                specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in multiplayer_pages()]
                rig = Rig(specs, current)
                self.addCleanup(rig.close)

                def on_tap(x, y):
                    label = rig.taps[-1]
                    if state["phase"] == "lobby" and label == "开始#选车":
                        state["phase"] = "menu_slide" if post_tap_mode == "slide_in_menu" else "detail_first"
                    elif state["phase"] == "detail_first" and label == "返回":
                        state["phase"] = "garage"
                    return True

                rig.tap = on_tap

                class Port:
                    def choose(self, league: str) -> Selection:
                        state["phase"] = "detail_ready"
                        return Selection(Choice.READY, "selected_ready", 4461, facts={"league": league},
                                         car=Car(FIGURES, 4461, 4, 4))

                    def drive(self, *_a, **_kw) -> Drive:
                        raise AssertionError("preview must not drive")

                out = MultiplayerJob(rig.gateway, rig.clock, Port(), Goal(), preview=True, journal=rig.journal).run()
                self.assertEqual((out.kind, out.result), ("finished", "preview"), rig.events[-8:])
                relocations = [f for e, f in rig.events if e == "relocated"]
                self.assertEqual(relocations, [])

    def test_defect3_action_intent_validate_facts_enforced_in_engine_start(self):
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in multiplayer_pages()]

        # 1. Free mode (daily.loot -> ActionIntent(cost_currency=None)) vetoes unexpected ticket price with Fault.SPENDING!
        ticketed_car = car((600, 20000), "开始", price=2, tickets=6)
        rig_free = Rig(specs, lambda: ticketed_car)
        self.addCleanup(rig_free.close)

        class TicketAttemptPort:
            def play(self, hooks) -> Played:
                hooks.balance((600, 20000))
                hooks.launch(lambda: True, at=(640, 312), before=(600, 20000), price=2, tickets=6,
                             car=Car.of(ticketed_car.facts), shown=ticketed_car)
                return Played("round", facts={"coins_earned": 1000}, after=(600, 21000))

        out_free = DailyJob("daily.loot", rig_free.gateway, rig_free.clock, TicketAttemptPort(),
                            journal=rig_free.journal).run()
        self.assertEqual((out_free.kind, out_free.fault, out_free.result),
                         ("failed", Fault.SPENDING, "unexpected_ticket_cost"))
        self.assertEqual(len(rig_free.ledger.entries), 0)
        self.assertEqual(rig_free.taps, [])

        # 2. Positive pass-through: ticketed mode (daily.cups -> ActionIntent(cost_currency="event_ticket"))
        #    permits verified positive integer ticket debit (price=2) and books the settled round.
        rig_allowed = Rig(specs, lambda: ticketed_car)
        self.addCleanup(rig_allowed.close)
        allowed_taps: list[str] = []

        class TicketAllowedPort:
            def play(self, hooks) -> Played:
                hooks.balance((600, 20000))
                hooks.launch(
                    lambda: allowed_taps.append("ticket_start") or True,
                    at=(640, 312),
                    before=(600, 20000),
                    price=2,
                    tickets=6,
                    car=Car.of(ticketed_car.facts),
                    shown=ticketed_car,
                )
                return Played("round", facts={"coins_earned": 1000}, after=(600, 21000))

        out_allowed = DailyJob(
            "daily.cups",
            rig_allowed.gateway,
            rig_allowed.clock,
            TicketAllowedPort(),
            intent=ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=3),
            journal=rig_allowed.journal,
        ).run()
        self.assertEqual((out_allowed.kind, out_allowed.result), ("finished", "round"), rig_allowed.events[-6:])
        self.assertEqual(allowed_taps, ["ticket_start"])
        self.assertEqual(len(rig_allowed.ledger.entries), 1)
        booked_entry, = rig_allowed.ledger.entries.values()
        self.assertEqual((booked_entry.phase, booked_entry.facts["coins"]), (L.BOOKED, 1000))

        # 3. Corrupt/negative ticket price (-1) or exact-debit mismatch (duel_ticket=1 vs price=2) is vetoed before ledger reservation.
        class CorruptPricePort:
            def play(self, hooks) -> Played:
                hooks.balance((600, 20000))
                hooks.launch(lambda: True, at=(640, 312), before=(600, 20000), price=-1, tickets=6,
                             car=Car.of(ticketed_car.facts), shown=ticketed_car)
                return Played("round")

        rig_corrupt = Rig(specs, lambda: ticketed_car)
        self.addCleanup(rig_corrupt.close)
        out_corrupt = DailyJob(
            "daily.cups",
            rig_corrupt.gateway,
            rig_corrupt.clock,
            CorruptPricePort(),
            intent=ActionIntent("ticket_debit", cost_currency="event_ticket", cost_amount=1),
        ).run()
        self.assertEqual((out_corrupt.kind, out_corrupt.fault, out_corrupt.result),
                         ("failed", Fault.SPENDING, "unexpected_debit_amount"))
        self.assertEqual(len(rig_corrupt.ledger.entries), 0)

        out_duel_mismatch = DailyJob(
            "daily.cups",
            rig_corrupt.gateway,
            rig_corrupt.clock,
            TicketAttemptPort(),
            intent=ActionIntent("ticket_debit", cost_currency="duel_ticket", cost_amount=1),
        ).run()
        self.assertEqual((out_duel_mismatch.kind, out_duel_mismatch.fault, out_duel_mismatch.result),
                         ("failed", Fault.SPENDING, "unexpected_debit_amount"))
        self.assertEqual(len(rig_corrupt.ledger.entries), 0)

    def test_daily_host_leave_old_page_navigates_via_gateway_overlays_and_purse(self):
        wallet = dict(blue_tokens=900, coins=45000)
        state = {"page": "detail", "popup": True}
        screens = {
            "detail": Screen("detail", dict(wallet, fuel=3, tank=5, touchdrive=True, score=3200,
                                            figures=("350.0", "80.0", "70.0", "60.0"), playable=True, pulse=False),
                             buttons=("返回",)),
            "garage": Screen("garage", dict(wallet, league="钻石"), buttons=("返回", "主页")),
            "purchase": Screen("purchase", wallet, buttons=("X", "确定"), words=("购买", "确定", "¥30")),
            "home": Screen("home", dict(wallet, active_tab="home.multiplayer"), buttons=("多人", "每日")),
        }

        def current():
            if state["popup"]:
                return screens["purchase"]
            return screens[state["page"]]

        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in multiplayer_pages()]
        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(x, y):
            label = rig.taps[-1]
            if state["popup"] and label == "X":
                state["popup"] = False
            elif state["page"] == "detail" and label == "返回":
                state["page"] = "garage"
            elif state["page"] == "garage" and label == "主页":
                state["page"] = "home"
            return True

        rig.tap = on_tap
        fake_host = _make_fake_host(rig)
        port = DailyHost(fake_host, "cups")
        port._stale = True
        port._leave_old_page()
        self.assertEqual(state["page"], "home")
        self.assertEqual(rig.taps, ["X", "返回", "主页"])
        self.assertFalse(port._stale)

        # Direct run_navigate_to also halts immediately if wallet falls during navigation!
        state["page"] = "garage"
        screens["home"] = Screen("home", dict(blue_tokens=890, coins=45000, active_tab="home.multiplayer"),
                                 buttons=("多人",))
        dropped = run_navigate_to(fake_host, "home.*", job="daily.nav.drop")
        self.assertEqual((dropped.kind, dropped.fault), ("failed", Fault.WALLET))


if __name__ == "__main__":
    unittest.main()
