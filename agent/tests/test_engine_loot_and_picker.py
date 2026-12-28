"""Unit and integration tests for Step 2: ``engine/car_picker/``, ``loot_pages``, and ``LOOT_CHART``."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from engine_kit import FIGURES, Rig, Screen, VirtualClock, car, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.car_picker import (
    CarCandidate,
    CarPicker,
    CardReader,
    GarageScrollDriver,
    LootCarPolicy,
    PickerResult,
    PickerStatus,
    PolicyAction,
    ScanSummary,
    ViewportMemory,
)
from ma9_agent.engine.chart import Run
from ma9_agent.engine.evidence import Car, Observation, PageCatalog
from ma9_agent.engine.gateway import Effect, Gateway, Observer
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.loot_flow import LOOT_CHART, LootJob
from ma9_agent.engine.loot_pages import build_daily_loot_page_pack
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Drive
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.nav import DEFAULT_NAV_GRAPH, EdgeKind
from ma9_agent.engine.page_pack import compose_page_packs
from ma9_agent.engine.recovery import Fault, FaultError
from test_engine_pages import J50, shot

ROOT = Path(__file__).resolve().parents[2]


def _cand(
    vid: str | None,
    *,
    title: str | None = None,
    fuel: int | None = 6,
    cap: int | None = 6,
    stars: int | None = 4,
    max_stars: int | None = 4,
    score: int | None = 2153,
    playable: bool = True,
    uncertain: bool = False,
    slot: int | None = None,
    x: int = 220,
) -> CarCandidate:
    return CarCandidate(
        vehicle_id=vid,
        title=title or vid,
        score=score,
        max_score=score,
        fuel=fuel,
        capacity=cap,
        stars=stars,
        max_stars=max_stars,
        point=(x, 310),
        box=(x - 140, 195, 454, 227),
        playable=playable,
        uncertain=uncertain,
        slot=slot,
    )


class PureLootCarPolicyTests(unittest.TestCase):
    """100% pure function policy tests (zero cv2 / OCR / image dependencies)."""

    def test_priority_order_seeks_higher_priority_then_rewinds_to_fuelled_fallback(self):
        policy = LootCarPolicy()
        leaf = _cand("leaf", stars=3, max_stars=3, score=1318)
        ktm_dry = _cand("ktm", fuel=0, stars=4, max_stars=4, playable=False)
        ktm_ready = _cand("ktm", fuel=4, stars=4, max_stars=4, playable=True)

        # Swipe 0 at left edge: Leaf is visible and fuelled, but KTM (#1) has not been seen yet -> SCROLL_NEXT.
        s0 = ScanSummary(0, at_left_edge=True, at_right_edge=False, swept_to_end=False,
                         uncertain_count=0, seen_ids=("leaf",), fuelled_seen_ids=("leaf",))
        act0, target0, _ = policy.decide((leaf,), s0)
        self.assertEqual((act0, target0), (PolicyAction.SCROLL_NEXT, None))

        # Swipe 1: KTM (#1) is visible and fuelled -> PICK immediately without sweeping further!
        s1 = ScanSummary(1, at_left_edge=False, at_right_edge=False, swept_to_end=False,
                         uncertain_count=0, seen_ids=("leaf", "ktm"), fuelled_seen_ids=("leaf", "ktm"))
        act1, target1, reason1 = policy.decide((ktm_ready,), s1)
        self.assertEqual((act1, target1, reason1), (PolicyAction.PICK, ktm_ready, "priority:ktm"))

        # Swipe 2: KTM (#1) is visible with 0 fuel, while Leaf (#2) was seen fuelled on swipe 0 -> SCROLL_PREV!
        s2 = ScanSummary(2, at_left_edge=False, at_right_edge=True, swept_to_end=True,
                         uncertain_count=0, seen_ids=("leaf", "ktm"), fuelled_seen_ids=("leaf",))
        act2, target2, reason2 = policy.decide((ktm_dry,), s2)
        self.assertEqual((act2, target2, reason2), (PolicyAction.SCROLL_PREV, None, "rewind:leaf"))

        # After rewinding back to Leaf with KTM known dry -> PICK Leaf immediately!
        s3 = ScanSummary(3, at_left_edge=True, at_right_edge=False, swept_to_end=False,
                         uncertain_count=0, seen_ids=("leaf", "ktm"), fuelled_seen_ids=("leaf",))
        act3, target3, reason3 = policy.decide((leaf,), s3)
        self.assertEqual((act3, target3, reason3), (PolicyAction.PICK, leaf, "priority:leaf"))

    def test_full_star_requirement_drained_rotation_and_slot_order(self):
        policy = LootCarPolicy(drained_ids=frozenset({"ktm"}))
        ktm_under_star = _cand("ktm", stars=3, max_stars=4)
        self.assertTrue(policy.is_eligible(ktm_under_star))
        self.assertFalse(policy.preferred(ktm_under_star))
        zl1_two_star = _cand("zl1", stars=2, max_stars=3)
        self.assertTrue(policy.is_eligible(zl1_two_star))
        self.assertFalse(policy.preferred(zl1_two_star))

        # Drained KTM moves behind Leaf/ZL1/DS so Leaf is picked immediately on swipe 0!
        leaf = _cand("leaf", stars=3, max_stars=3)
        s0 = ScanSummary(0, True, False, False, 0, seen_ids=("leaf",), fuelled_seen_ids=("leaf",))
        act, target, reason = policy.decide((leaf,), s0)
        self.assertEqual((act, target, reason), (PolicyAction.PICK, leaf, "priority:leaf"))
        # Once a fresh scan proves natural recovery, the earlier empty tank is no longer decisive.
        restored = _cand("ktm", fuel=1)
        self.assertEqual(policy.decide((leaf, restored), s0)[1], restored)

        # Explicit slot_order picks the first eligible requested slot.
        slot_policy = LootCarPolicy(slot_order=(3, 1))
        c1 = _cand("ds", stars=3, max_stars=3, slot=1)
        c3 = _cand("zl1", stars=2, max_stars=3, slot=3)
        act_s, target_s, _ = slot_policy.decide((c1, c3), s0)
        self.assertEqual((act_s, target_s), (PolicyAction.PICK, c1))

    def test_new_players_can_use_fuelled_cars_and_upgrades_only_affect_order(self):
        policy = LootCarPolicy()
        for key in ("ktm", "leaf", "ds", "zl1", "lancer"):
            car = replace(_cand(key, score=1801), max_score=2000)
            self.assertTrue(policy.is_eligible(car))
            self.assertTrue(policy.preferred(car))
            for changes in (dict(score=1800), dict(score=311), dict(score=None), dict(max_score=None),
                            dict(stars=1), dict(max_stars=None), dict(stars=None)):
                starter = replace(car, **changes)
                self.assertTrue(policy.is_eligible(starter))
                self.assertFalse(policy.preferred(starter))
                end = ScanSummary(1, True, True, True, 0, seen_ids=(key,), candidates_seen=(starter,))
                self.assertEqual(policy.decide((starter,), end)[:2], (PolicyAction.PICK, starter))
                self.assertTrue(policy.matches_recheck(starter, starter))
                self.assertIsNotNone(policy.detail_facts(starter, Car(None, starter.score, 6, 6)))
            for changes in (dict(fuel=0), dict(fuel=None), dict(playable=False), dict(uncertain=True)):
                bad = replace(car, **changes)
                self.assertFalse(policy.is_eligible(bad))
                self.assertFalse(policy.matches_recheck(car, bad))
            self.assertIsNone(policy.detail_facts(car, SimpleNamespace(score=1800)))

    def test_low_rank_leaf_and_ktm_yield_to_ds_then_zl1_then_first_eligible_across_pages(self):
        policy = LootCarPolicy()
        memory = ViewportMemory()
        first = _cand("lancer", score=1381)
        ktm = replace(_cand("ktm", score=1401), max_score=1738)
        leaf = replace(_cand("leaf", score=311), max_score=2101)
        ds, zl1 = _cand("ds", score=1976), _cand("zl1", score=1971)

        def read(swipes, cards, left=False):
            pending = memory.observe(swipes, cards, is_eligible=policy.is_eligible)
            scan = ScanSummary(swipes, left, False, False, pending, tuple(memory.resolved),
                               tuple(memory.fuelled), candidates_seen=memory.resolved_candidates())
            return policy.decide(cards, scan)

        self.assertEqual(read(0, (first, ktm), True)[0], PolicyAction.SCROLL_NEXT)
        self.assertEqual(read(1, (zl1, ds))[0], PolicyAction.SCROLL_NEXT)
        self.assertEqual(read(2, (zl1, ds, leaf))[1], ds)
        dry = replace(ds, fuel=0)
        self.assertEqual(read(2, (zl1, dry, leaf))[1], zl1)
        self.assertEqual(read(2, (replace(zl1, fuel=0), dry, leaf, _cand("later")))[0], PolicyAction.SCROLL_PREV)
        self.assertEqual(read(3, (first, ktm), True)[1], first)

    def test_fuel_rotation_rechecks_each_round_without_predicting_refill_times(self):
        policy = LootCarPolicy(drained_ids=frozenset({"ktm", "leaf"}))
        keys = ("ktm", "leaf", "ds", "zl1", "lancer")
        for fuel, expected in (((0, 0, 1, 2, 3), "ds"), ((0, 0, 0, 2, 3), "zl1"),
                               ((0, 0, 0, 0, 3), "lancer"), ((0, 1, 1, 2, 3), "leaf"),
                               ((1, 1, 1, 2, 3), "ktm"), ((0, 0, 0, 0, 0), None)):
            cards = tuple(_cand(k, fuel=n, playable=n > 0) for k, n in zip(keys, fuel))
            summary = ScanSummary(0, True, True, True, 0, keys, candidates_seen=cards)
            action, picked, _ = policy.decide(cards, summary)
            self.assertEqual(picked and picked.vehicle_id, expected)
            self.assertEqual(action, PolicyAction.PICK if expected else PolicyAction.EMPTY)
        car = _cand("ds", fuel=2)
        self.assertFalse(policy.matches_recheck(car, replace(car, fuel=1)))
        self.assertTrue(policy.matches_recheck(car, replace(car, fuel=3)))
        self.assertIsNotNone(policy.detail_facts(car, Car(None, car.score, 6, 1)))
        self.assertIsNotNone(policy.detail_facts(car, Car(None, None, 7, 2)))
        self.assertIsNone(policy.detail_facts(car, Car(None, car.score, 7, 0)))
        self.assertIsNotNone(policy.detail_facts(car, Car(None, car.score, 6, 3)))

    def test_complete_scan_skips_irrelevant_uncertain_cards(self):
        policy = LootCarPolicy()
        dry_all = (
            _cand("ktm", fuel=0, playable=False),
            _cand("leaf", fuel=0, stars=3, max_stars=3, playable=False),
            _cand("zl1", fuel=0, playable=False),
            _cand("ds", fuel=0, playable=False),
        )
        # 1. Swept to end with 0 uncertain -> EMPTY.
        clean_end = ScanSummary(3, False, True, swept_to_end=True, uncertain_count=0,
                                seen_ids=("ktm", "leaf", "zl1", "ds"))
        self.assertEqual(policy.decide(dry_all, clean_end)[0], PolicyAction.EMPTY)

        # 2. Swept to end with even 1 uncertain card -> UNSURE (never EMPTY!).
        dirty_end = ScanSummary(3, False, True, swept_to_end=True, uncertain_count=1,
                                seen_ids=("ktm", "leaf", "zl1", "ds"))
        self.assertEqual(policy.decide(dry_all, dirty_end)[0], PolicyAction.EMPTY)

        # 3. Not swept to end (hit max_swipes early) with 0 uncertain -> UNSURE (never EMPTY!).
        unended = ScanSummary(8, False, False, swept_to_end=False, uncertain_count=0,
                              seen_ids=("ktm", "leaf", "zl1", "ds"), max_swipes=8)
        self.assertEqual(policy.decide(dry_all, unended)[0], PolicyAction.UNSURE)


class ScrollDriverAndPickerSafetyTests(unittest.TestCase):
    def test_scroll_driver_vetoes_spend_risk_and_isolates_gateway_and_purse_on_swipe(self):
        wallet = dict(blue_tokens=1000, coins=50000)
        f_left = np.full((720, 1280, 3), 30, dtype=np.uint8)
        f_right = np.full((720, 1280, 3), 30, dtype=np.uint8)
        f_right[220:420, 200:700] = 180  # Distinct card pixels after scroll

        state = {"frame": f_left, "rows": [{"text": "车辆选择", "confidence": 0.99, "box": [80, 80, 120, 36]},
                                           {"text": "1,000+", "confidence": 0.99, "box": [700, 18, 70, 28]},
                                           {"text": "50,000+", "confidence": 0.99, "box": [860, 18, 95, 28]}]}
        cat = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=None)
        temp = Rig([])
        self.addCleanup(temp.close)
        clock = VirtualClock()
        f_left[18:43, 648:673] = (240, 128, 20)
        f_right[18:43, 648:673] = (240, 128, 20)
        # Paint back arrow in top-left (40, 30) so _back(obs) recognizes loot_garage.
        for img in (f_left, f_right):
            img[:48, :58] = 255
            for px, py in ((32, 28), (42, 16), (42, 40)):
                img[py:py + 4, px:px + 4] = 0

        swipes: list[tuple[tuple[int, int], tuple[int, int]]] = []
        observer = Observer(lambda: (clock.sleep(0.1) or state["frame"].copy()),
                            lambda _im: list(state["rows"]), cat, clock, lambda: False)
        ledger = StartLedger(temp.folder / "s.jsonl", clock.wall)
        gateway = Gateway(observer, lambda x, y: True, ledger)

        # Seed 2 frames of Purse vote before swipe; swipe must call foreign_input() -> Purse.interrupt()!
        for _ in range(2):
            seen = gateway.look()
            gateway.purse.read(seen.facts)

        def on_swipe(p1, p2, _dur):
            swipes.append((p1, p2))
            state["frame"] = f_right
            return True

        driver = GarageScrollDriver(gateway, clock, on_swipe, garage_pages=frozenset({"loot_garage"}),
                                    origin_detector=lambda im: im is f_left or int(im[260, 300, 0]) == 30)
        settled_before = driver.wait_settled_garage()
        ocr_before_step = observer.ocr_calls
        moved, at_left, at_right = driver.step("next", before=settled_before)
        self.assertEqual((moved, at_left, at_right), (True, False, False))
        self.assertEqual(len(swipes), 1)
        # Pixel-first glance() settles animation with 0 extra OCR, then runs exactly 1 full OCR!
        self.assertEqual(observer.ocr_calls - ocr_before_step, 1)
        # Because foreign_input() interrupted Purse, pre-swipe reads were discarded:
        # only wait_settled_garage()'s 1 post-swipe verified OCR frame is in the vote (< 3),
        # and 2 more post-swipe frames are required before Purse returns a steady balance!
        self.assertEqual(gateway.purse._vote.count, 1)
        self.assertEqual(gateway.tracker.streak, 1)
        second_after = gateway.look(force_ocr=True)
        self.assertIsNone(gateway.purse.read(second_after.facts))
        third_after = gateway.look(force_ocr=True)
        self.assertEqual(gateway.purse.read(third_after.facts), (1000, 50000))

        # Inject a purchase confirmation on the garage -> step() must veto with Fault.SPENDING and 0 new swipes!
        state["rows"].append({"text": "确认购买", "confidence": 0.96, "box": [600, 360, 60, 28]})
        with self.assertRaises(FaultError) as ctx:
            driver.step("next")
        self.assertEqual(ctx.exception.fault, Fault.SPENDING)
        self.assertEqual(len(swipes), 1)

    def test_car_picker_opens_card_switches_td_on_and_never_touches_start(self):
        f_garage = np.full((720, 1280, 3), 30, dtype=np.uint8)
        f_garage[:48, :58] = 255
        for px, py in ((32, 28), (42, 16), (42, 40)):
            f_garage[py:py + 4, px:px + 4] = 0
        f_garage[18:43, 648:673] = (240, 128, 20)
        g_rows = [
            {"text": "车辆选择", "confidence": 0.99, "box": [80, 80, 120, 36]},
            {"text": "22,606+", "confidence": 0.99, "box": [700, 18, 80, 28]},
            {"text": "17,743,118+", "confidence": 0.99, "box": [860, 18, 115, 28]},
        ]
        j50_on_frame, j50_on_rows = shot(J50)
        j50_off_frame, j50_off_rows = shot("车辆详情_Ferrari J50_可开始_TouchDrive关")

        state = {"phase": "garage", "td_switches": 0}
        taps: list[tuple[int, int]] = []
        cat = compose_page_packs(*DEFAULT_REGISTRY.page_packs_for(("daily.loot",), root=None))
        # Replace detail with ROOT-backed detail so J50 capture reads cleanly.
        mp_cat = PageCatalog(multiplayer_pages(ROOT))
        cat.pages["detail"] = mp_cat.pages["detail"]

        temp = Rig([])
        self.addCleanup(temp.close)
        clock = VirtualClock()

        def capture():
            clock.sleep(0.15)
            if state["phase"] == "garage":
                return f_garage.copy()
            if state["phase"] == "detail_off":
                return j50_off_frame.copy()
            return j50_on_frame.copy()

        def recognize(_im):
            if state["phase"] == "garage":
                return list(g_rows)
            if state["phase"] == "detail_off":
                return list(j50_off_rows)
            return list(j50_on_rows)

        observer = Observer(capture, recognize, cat, clock, lambda: False)
        ledger = StartLedger(temp.folder / "s.jsonl", clock.wall)
        gateway = Gateway(observer, lambda x, y: True, ledger)

        class FakeReader:
            def read_visible(self, *_a, **_kw):
                return (_cand("ktm", title="KTM X-Bow GTX", fuel=5, cap=5, stars=4, max_stars=4, score=3229, x=320),)

        def tap_card(x, y):
            taps.append((x, y))
            state["phase"] = "detail_off"
            return True

        def switch_td():
            state["td_switches"] += 1
            state["phase"] = "detail_on"
            return True

        scroller = GarageScrollDriver(
            gateway, clock, lambda *_a: True,
            garage_pages=frozenset({"loot_garage"}),
            origin_detector=lambda _im: True,
        )
        picker = CarPicker(
            gateway, clock, FakeReader(), scroller, LootCarPolicy(),
            tap_fn=tap_card, switch_td_on=switch_td,
        )
        res = picker.pick()
        self.assertEqual(res.status, PickerStatus.READY, res)
        self.assertEqual(taps, [(320, 310)])  # Only the card body tap, NEVER Start (1110, 650)!
        self.assertEqual(state["td_switches"], 1)
        self.assertEqual(len(ledger.entries), 0)
        self.assertIsNotNone(res.car)
        self.assertEqual(res.car.score, 3229)


class LootNavAndFlowIntegrationTests(unittest.TestCase):
    def test_nav_graph_reaches_loot_nodes_and_returns_via_home_icon_or_back_stack(self):
        self.assertEqual(DEFAULT_NAV_GRAPH.problems(DEFAULT_REGISTRY), [])

        # Forward route from mp.hub -> daily.loot_hub -> loot.garage
        to_loot = DEFAULT_NAV_GRAPH.plan_route("mp.hub", "loot.garage", available_controls={"每日"})
        self.assertEqual(
            [(e.src, e.dst, e.kind, e.control) for e in to_loot],
            [
                ("mp.hub", "home.daily", EdgeKind.DIRECT, "每日"),
                ("home.daily", "daily.gallery", EdgeKind.DIRECT, "探索赛事"),
                ("daily.gallery", "daily.loot_hub", EdgeKind.DIRECT, "战利品入口"),
                ("daily.loot_hub", "loot.garage", EdgeKind.DIRECT, "选车"),
            ],
        )

        # Return from loot.garage: 1-hop HOME_ICON when 主页 present; when 主页 absent on current screen,
        # steps back 1 level via strict parent-child BACK_STACK at every layer.
        fast = DEFAULT_NAV_GRAPH.plan_route("loot.garage", "home.*", available_controls={"主页", "返回"})
        self.assertEqual([(e.src, e.dst, e.kind, e.control) for e in fast],
                         [("loot.garage", "mp.hub", EdgeKind.HOME_ICON, "主页")])

        step1 = DEFAULT_NAV_GRAPH.plan_route("loot.garage", "home.*", available_controls={"返回"})[0]
        step2 = DEFAULT_NAV_GRAPH.plan_route("daily.loot_hub", "home.*", available_controls={"返回"})[0]
        step3 = DEFAULT_NAV_GRAPH.plan_route("daily.gallery", "home.*", available_controls={"返回"})[0]
        self.assertEqual(
            [(e.src, e.dst, e.kind, e.control) for e in (step1, step2, step3)],
            [
                ("loot.garage", "daily.loot_hub", EdgeKind.BACK_STACK, "返回"),
                ("daily.loot_hub", "daily.gallery", EdgeKind.BACK_STACK, "返回"),
                ("daily.gallery", "home.daily", EdgeKind.BACK_STACK, "返回"),
            ],
        )

    def test_detail_start_zero_badge_normalizes_start0_label_into_free_start(self):
        j50_frame, j50_rows = shot(J50)
        frame = j50_frame.copy()
        zero_badge = cv2.imdecode(
            np.frombuffer((ROOT / "assets/resource/image/daily_loot/start_zero.png").read_bytes(), dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
        zh, zw = zero_badge.shape[:2]
        frame[649 - zh // 2:649 - zh // 2 + zh, 1140 - zw // 2:1140 - zw // 2 + zw] = zero_badge
        rows_start0 = tuple(
            dict(r, text="开始0") if r["text"].strip() == "开始" else r
            for r in j50_rows
        )
        cat = DEFAULT_REGISTRY.catalog_for(("daily.loot",), root=ROOT)
        seen = cat.read(Observation(1, 0.0, frame, rows_start0))
        self.assertEqual(seen.page, "detail")
        self.assertIn("发车", seen.read.controls)
        self.assertEqual(seen.read.controls["发车"].label, "开始")
        self.assertIsNone(seen.facts["price"])
        self.assertIs(seen.facts["zero_ticket_verified"], True)

        # A crop may find a genuine free button but cut off the leading digits of the stats.
        # Never repair this observation with data from a different frame.
        from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
        partial = [r for r in rows_start0 if "加速" not in r["text"]]
        reader = Observer(lambda: frame.copy(), lambda f: rows_start0, cat, VirtualClock(), lambda: False,
                          batch_roi=lambda f, rects: partial, roi_provider=DEFAULT_ROI_PROVIDER)
        reader.hint_page("detail")
        clipped = reader.look()
        self.assertEqual(reader.last_roi_mode, "full")
        self.assertEqual(clipped.obs.seq, 1)
        self.assertEqual(clipped.facts["figures"], seen.facts["figures"])
        self.assertEqual((reader.roi_ocr_calls, reader.full_ocr_calls), (1, 1))
        for seq in (2, 3, 4):
            fresh = reader.look()
            self.assertEqual((fresh.obs.seq, reader.last_roi_mode), (seq, "full"))
            self.assertIn("发车", fresh.read.controls)
        reader.invalidate_cache()
        reader.hint_page("detail")
        self.assertIn("发车", reader.look().read.controls)
        self.assertEqual(reader.last_roi_mode, "full")
        self.assertEqual(reader.roi_ocr_calls, 2)

        # Split OCR boxes ('开始今' + separate '0' inside start_zero badge) normalize cleanly,
        # while any non-zero digit ('5') on the button remains blocked!
        split_rows = tuple(
            dict(r, text="开始今") if r["text"].strip() == "开始" else r
            for r in j50_rows
        ) + ({"text": "0", "confidence": 0.92, "box": [1142, 635, 18, 26]},)
        seen_split = cat.read(Observation(2, 0.2, frame, split_rows))
        self.assertEqual(seen_split.page, "detail")
        self.assertIn("发车", seen_split.read.controls)
        self.assertIs(seen_split.facts["zero_ticket_verified"], True)

        priced_rows = tuple(
            dict(r, text="开始") if r["text"].strip() == "开始" else r
            for r in j50_rows
        ) + ({"text": "5", "confidence": 0.92, "box": [1142, 635, 18, 26]},)
        seen_priced = cat.read(Observation(3, 0.4, frame, priced_rows))
        self.assertNotIn("发车", seen_priced.read.controls)
        self.assertIs(seen_priced.facts["zero_ticket_verified"], False)

    def test_loot_chart_preview_and_multi_round_live_bookkeeping_with_fuel_rotation(self):
        loot_pages = DEFAULT_REGISTRY.catalog_for(("daily.loot",)).pages
        self.assertEqual(LOOT_CHART.problems(loot_pages), [])
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in loot_pages.values()]

        state = {"page": "home_pass", "wallet": (800, 10000), "round": 0}
        drained: set[str] = set()
        picked_cars: list[str] = []

        def current():
            b, c = state["wallet"]
            w = dict(blue_tokens=b, coins=c)
            p = state["page"]
            if p == "home_pass":
                return Screen("home", dict(w, active_tab="home.pass"), buttons=("每日", "多人"))
            if p == "home_daily":
                return Screen("home", dict(w, active_tab="home.daily"), buttons=("探索赛事", "多人"))
            if p == "gallery_tile":
                return Screen("daily_gallery", dict(w, nav_node="daily.gallery"), buttons=("每日车辆战利品#战利品卡片", "返回"))
            if p == "gallery_selected":
                return Screen("daily_gallery", dict(w, nav_node="daily.gallery"), buttons=("进入#战利品入口", "返回"))
            if p == "loot_hub":
                return Screen("loot_hub", dict(w, nav_node="daily.loot_hub"), buttons=("比赛#选车", "返回", "主页"))
            if p == "loot_garage":
                return Screen("loot_garage", dict(w, nav_node="loot.garage"), buttons=("返回", "主页"))
            if p == "detail":
                fuel_now = 1 if "ktm" not in drained else 6
                score_now = 2153 if "ktm" not in drained else 1318
                scr = car((b, c), "开始#发车", score=score_now, fuel=fuel_now, tank=6, zero_ticket_verified=True)
                return Screen("detail", scr.facts, buttons=("开始#发车", "返回"))
            if p == "solo_result":
                return Screen("solo_result", dict(race_time=f"00:3{state['round']}.500"), buttons=("继续",))
            if p == "rewards":
                return Screen("rewards", dict(coins_earned=2800, race_time=f"00:3{state['round']}.500"), buttons=("继续",))
            return Screen("loot_hub", dict(w, nav_node="daily.loot_hub"), buttons=("比赛#选车", "返回"))

        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(x, y):
            label = rig.taps[-1]
            p = state["page"]
            if p == "home_pass" and label == "每日":
                state["page"] = "home_daily"
            elif p == "home_daily" and label == "探索赛事":
                state["page"] = "gallery_tile"
            elif p == "gallery_tile" and label == "每日车辆战利品#战利品卡片":
                state["page"] = "gallery_selected"
            elif p == "gallery_selected" and label == "进入#战利品入口":
                state["page"] = "loot_hub"
            elif p == "loot_hub" and label == "比赛#选车":
                state["page"] = "loot_garage"
            elif p == "detail" and label == "开始#发车":
                state["round"] += 1
                state["page"] = "racing"
            elif p == "solo_result" and label == "继续":
                state["page"] = "rewards"
            elif p == "rewards" and label == "继续":
                state["wallet"] = (state["wallet"][0], state["wallet"][1] + 2800)
                state["page"] = "loot_hub"
            return True

        rig.tap = on_tap

        class Port:
            def seek_gallery(self) -> bool:
                return False

            def choose(self, run: Run) -> PickerResult:
                chosen_id = "leaf" if "ktm" in drained else "ktm"
                picked_cars.append(chosen_id)
                fuel_now = 1 if chosen_id == "ktm" else 6
                score_now = 2153 if chosen_id == "ktm" else 1318
                state["page"] = "detail"
                cand = _cand(chosen_id, fuel=fuel_now, cap=6, score=score_now)
                return PickerResult(
                    PickerStatus.READY,
                    "selected_ready",
                    candidate=cand,
                    car=Car(FIGURES, score_now, 6, fuel_now),
                    facts={"vehicle_id": chosen_id, "vehicle_title": chosen_id, "score": score_now},
                )

            def drive(self, entered, *, joining: bool) -> Drive:
                entered()
                state["page"] = "solo_result"
                return Drive.FINISHED

            def on_settled(self, out_facts):
                if (out_facts.get("detail") or {}).get("fuel") == 1:
                    sel = out_facts.get("selection") or {}
                    drained.add(str(sel.get("vehicle_id")))

        # 1. Zero-spend preview traverses home.pass -> home.daily -> gallery -> loot_hub -> loot_garage -> detail
        #    and stops before Start with 0 ledger entries!
        preview_out = LootJob(rig.gateway, rig.clock, Port(), preview=True, journal=rig.journal).run()
        self.assertEqual((preview_out.kind, preview_out.result), ("finished", "preview"), rig.events[-6:])
        self.assertEqual(len(rig.ledger.entries), 0)
        self.assertEqual(picked_cars, ["ktm"])

        # 2. Two consecutive live rounds: round 1 books KTM (1/6 fuel -> drained), round 2 rotates to Leaf and books!
        state["page"] = "loot_hub"
        live1 = LootJob(rig.gateway, rig.clock, Port(), preview=False, journal=rig.journal).run()
        self.assertEqual((live1.kind, live1.result), ("finished", "round"), rig.events[-8:])
        self.assertIn("ktm", drained)

        live2 = LootJob(rig.gateway, rig.clock, Port(), preview=False, journal=rig.journal).run()
        self.assertEqual((live2.kind, live2.result), ("finished", "round"), rig.events[-8:])
        self.assertEqual(picked_cars, ["ktm", "ktm", "leaf"])
        self.assertEqual(rig.ledger.income(), {"daily.loot": (2, 5600)})
        self.assertEqual([e.phase for e in rig.ledger.entries.values()], [L.BOOKED, L.BOOKED])

    def test_fallback_under_star_ktm_does_not_trigger_infinite_rewind(self):
        from ma9_agent.engine.car_picker.card_reader import _count_card_stars
        from ma9_agent.engine.car_picker.scroll_driver import ViewportMemory, is_loot_left_origin
        from ma9_agent.vehicle_screen import detect_cards

        policy = LootCarPolicy()
        mem = ViewportMemory()
        ktm_under = _cand("ktm", title="KTM X-Bow GTX", fuel=9, cap=9, stars=2, max_stars=3, score=1520)
        camaro = _cand("car_camaro", title="Chevrolet Camaro LT", fuel=9, cap=9, stars=3, max_stars=3, score=1546)
        self.assertTrue(policy.is_eligible(ktm_under))
        self.assertFalse(policy.preferred(ktm_under))
        mem.observe(1, (camaro, ktm_under), is_eligible=policy.is_eligible)
        self.assertIn("ktm", mem.fuelled)

        # A fuelled starter KTM remains a fallback while the preferred survey continues.
        summary = ScanSummary(
            swipes=1,
            at_left_edge=False,
            at_right_edge=False,
            swept_to_end=False,
            uncertain_count=0,
            seen_ids=tuple(mem.resolved),
            fuelled_seen_ids=("ktm",),
        )
        action, _, reason = policy.decide((camaro, ktm_under), summary)
        self.assertEqual((action, reason), (PolicyAction.SCROLL_NEXT, "seeking_priority"))

        # Left-edge boundary strictly forbids SCROLL_PREV rewind even when a higher-priority car is in fuelled_seen_ids.
        at_left_summary = ScanSummary(
            swipes=2,
            at_left_edge=True,
            at_right_edge=False,
            swept_to_end=False,
            uncertain_count=0,
            seen_ids=("ktm", "leaf"),
            fuelled_seen_ids=("ktm",),
        )
        act_left, _, reason_left = policy.decide((camaro,), at_left_summary)
        self.assertNotEqual(act_left, PolicyAction.SCROLL_PREV, reason_left)

        # Gold maxed card (1280x802 16:10 geometry, h=242) with white-gold specular stars (B=195, G=242, R=255)
        # reads 3/3 stars accurately and does NOT hallucinate a 4th star on gold background!
        tablet = np.full((802, 1280, 3), (54, 26, 4), dtype=np.uint8)
        for bx, by in ((84, 226), (577, 226), (84, 478), (577, 478)):
            tablet[by:by + 242, bx:bx + 483] = (20, 152, 226)
            tablet[by:by + 2, bx:bx + 483] = (240, 248, 252)
            tablet[by + 240:by + 242, bx:bx + 483] = (240, 248, 252)
            tablet[by:by + 242, bx:bx + 3] = (245, 248, 252)
        self.assertTrue(is_loot_left_origin(tablet))
        boxes_16_10 = detect_cards(tablet)
        self.assertEqual(len(boxes_16_10), 4, boxes_16_10)

        gold_box = boxes_16_10[0]
        gx, gy, _, gh = gold_box
        gsc = gh / 227.0
        for idx in range(3):
            cx = round(gx + (17 + 19 * idx) * gsc)
            cy = round(gy + 18 * gsc)
            tablet[cy - 4:cy + 5, cx - 4:cx + 5] = (195, 242, 255)  # White-gold highlight (B > 158)
        self.assertEqual(_count_card_stars(tablet, gold_box, 3), 3)
        self.assertEqual(_count_card_stars(tablet, gold_box, 4), 3)
        # Unlit 3rd star -> returns 2, not 3.
        cx2 = round(gx + (17 + 19 * 2) * gsc)
        cy2 = round(gy + 18 * gsc)
        tablet[cy2 - 5:cy2 + 6, cx2 - 5:cx2 + 6] = (20, 152, 226)
        self.assertEqual(_count_card_stars(tablet, gold_box, 3), 2)


if __name__ == "__main__":
    unittest.main()
