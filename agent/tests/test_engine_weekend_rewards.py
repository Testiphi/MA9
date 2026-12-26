"""Unit & settlement integration tests for ``series.weekend`` reward cards and triple overlays."""
from __future__ import annotations

import tempfile
from pathlib import Path
import unittest

import numpy as np

from engine_kit import FIGURES, Rig, Screen, VirtualClock, car, spec
from ma9_agent.engine import ledger as L
from ma9_agent.engine.evidence import Car, Observation, PageCatalog, Risk
from ma9_agent.engine.gateway import Effect, Gateway, Observer
from ma9_agent.engine.ledger import StartLedger
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from ma9_agent.engine.mp_flow import Choice, Drive, Goal, MultiplayerJob, Selection
from ma9_agent.engine.mp_pages import multiplayer_pages
from ma9_agent.engine.page_pack import compose_page_packs
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER, PAGE_ROI_TABLE
from ma9_agent.engine.weekend_pages import (
    build_weekend_hub_claim_page_pack,
    build_weekend_rewards_page_pack,
    detect_weekend_hub_claim,
)
from ma9_agent.mp_event_pool import Event

ROOT = Path(__file__).resolve().parents[2]
CATALOG = PageCatalog(multiplayer_pages(ROOT))


def _row(text: str, x: int, y: int, w: int = 80, h: int = 26, conf: float = 0.99) -> dict:
    return {"text": text, "box": [x, y, w, h], "confidence": conf}


def _centered(text: str, cx: int, cy: int, w: int = 80, h: int = 26, conf: float = 0.99) -> dict:
    return {"text": text, "box": [cx - w // 2, cy - h // 2, w, h], "confidence": conf}


def _paint_gold(frame: np.ndarray, cx: int, cy: int, w: int = 220, h: int = 64) -> None:
    x0, y0 = max(0, cx - w // 2), max(0, cy - h // 2)
    frame[y0:min(frame.shape[0], y0 + h), x0:min(frame.shape[1], x0 + w)] = (0, 216, 252)


def _paint_white(frame: np.ndarray, cx: int, cy: int, w: int = 200, h: int = 60) -> None:
    x0, y0 = max(0, cx - w // 2), max(0, cy - h // 2)
    frame[y0:min(frame.shape[0], y0 + h), x0:min(frame.shape[1], x0 + w)] = (248, 248, 248)


class TripleOfferRecognitionTests(unittest.TestCase):
    """Real MuMu (1280x720) & Y700 (1280x802) triple-multiplier overlay tests."""

    def _mumu_triple_rows(self, *, bottom_label: str | None = "错失机会", ad_label: str = "观看广告") -> tuple[dict, ...]:
        rows = [
            _row("第3", 16, 34, 202, 140),
            _row("排名", 62, 194, 51, 31),
            _row("奖励", 62, 221, 39, 25),
            _row("总金币", 62, 469, 142, 56),
            _row("@5,600", 64, 532, 137, 37, 0.89),
            _row("你的用时", 244, 115, 110, 27),
            _row("比赛奖励", 285, 55, 157, 48),
            _row("01:26:132", 344, 115, 141, 27),
            _row("X3", 516, 488, 106, 69, 0.90),
            _row("金币！", 525, 258, 119, 43),
            _row("立刻获得三倍", 529, 217, 227, 41),
            _row("16,800", 697, 501, 153, 42),
            _row("名人堂每日经验上限", 954, 131, 100, 14),
            _row(ad_label, 1041, 506, 101, 30),
        ]
        if bottom_label is not None:
            rows.append(_row(bottom_label, 1001, 635, 103, 36))
        return tuple(rows)

    def test_fading_and_ready_triple_overlay_across_resolutions(self):
        frame_720 = np.full((720, 1280, 3), 24, np.uint8)
        # 1) Fade-in frame: stale '继续' still visible -> classified as triple_offer with 0 controls!
        fading = CATALOG.read(Observation(1, 0.0, frame_720, self._mumu_triple_rows(bottom_label="继续")))
        self.assertEqual(fading.page, "triple_offer", fading.note)
        self.assertTrue(fading.facts["fading"])
        self.assertEqual(fading.facts["offer_kind"], "triple")
        self.assertEqual(fading.facts["triple_coins"], 16800)
        self.assertEqual(dict(fading.read.controls), {})

        # 2) Fade-in frame with NO bottom button yet (real Y700 L18417) -> 0 controls!
        no_btn = CATALOG.read(Observation(2, 0.2, frame_720, self._mumu_triple_rows(bottom_label=None)))
        self.assertEqual((no_btn.page, dict(no_btn.read.controls)), ("triple_offer", {}))

        # 3) Fade-in FREE triple offer (no '广告' risk word!) MUST still never offer '继续'!
        free_fade = CATALOG.read(
            Observation(3, 0.4, frame_720, self._mumu_triple_rows(bottom_label="继续", ad_label="免费"))
        )
        self.assertEqual(free_fade.page, "triple_offer")
        self.assertTrue(free_fade.facts["ad_free"])
        self.assertEqual(dict(free_fade.read.controls), {})

        # 4) Ready frame with '错失机会' -> offers ONLY '错失机会', never '观看广告' or '免费'.
        ready = CATALOG.read(Observation(4, 0.6, frame_720, self._mumu_triple_rows(bottom_label="错失机会")))
        self.assertEqual((ready.page, ready.risk.level), ("triple_offer", Risk.NOUN))
        self.assertEqual(set(ready.read.controls), {"错失机会"})
        self.assertFalse(ready.facts["fading"])

        # 5) Ready FREE triple offer on Y700 16:10 (1280x802) -> Risk.CLEAR, '错失机会' only!
        frame_802 = np.full((802, 1280, 3), 24, np.uint8)
        y700_rows = (
            _row("第1", 26, 36, 192, 127),
            _row("比赛奖励", 281, 50, 163, 54),
            _row("总金币", 61, 536, 141, 56),
            _row("Q8,400", 65, 602, 135, 33, 0.90),
            _row("立刻获得三倍", 526, 218, 255, 46),
            _row("金币！", 525, 266, 115, 47),
            _row("X3》", 512, 559, 169, 78, 0.88),
            _row("Q25,200", 650, 574, 218, 50, 0.91),
            _row("免费", 1042, 584, 80, 28),
            _row("错失机会", 1002, 716, 104, 34),
        )
        y_seen = CATALOG.read(Observation(5, 0.8, frame_802, y700_rows))
        self.assertEqual((y_seen.page, y_seen.risk.level, y_seen.facts["triple_coins"]), ("triple_offer", Risk.CLEAR, 25200))
        self.assertEqual(set(y_seen.read.controls), {"错失机会"})

    def test_triple_offer_xp_crest_glint_waits_and_real_spend_blocks(self):
        frame = np.full((720, 1280, 3), 24, np.uint8)
        clean_rows = self._mumu_triple_rows(bottom_label="错失机会")
        glint_rows = (*clean_rows, _row("£", 974, 72, 28, 28, 0.16))
        seen_glint = CATALOG.read(Observation(1, 0.0, frame, glint_rows))
        self.assertEqual(seen_glint.page, "triple_offer")
        self.assertTrue(seen_glint.read.provisional)

        with tempfile.TemporaryDirectory() as td:
            clock, taps = VirtualClock(), []
            cur = [glint_rows]
            obs = Observer(lambda: (clock.sleep(0.05) or frame), lambda _im: list(cur[0]), CATALOG, clock, lambda: False)
            gw = Gateway(obs, lambda x, y: taps.append((x, y)) or True, StartLedger(Path(td) / "s.jsonl", clock.wall))
            gw.look()
            res_hold = gw.press("错失机会", Effect.DISMISS)
            self.assertFalse(res_hold.dispatched)
            self.assertEqual((res_hold.reason, taps), ("provisional", []))

            # Inject real spend words -> MUST block with 0 taps!
            for hazard in ("购买", "¥30", "确认", "点券"):
                cur[0] = (*clean_rows, _row(hazard, 600, 360, 64, 28, 0.96))
                gw.look()
                res_bad = gw.press("错失机会", Effect.DISMISS)
                self.assertFalse(res_bad.dispatched, hazard)
            self.assertEqual(taps, [])

            # Clean frame dispatches '错失机会' once!
            cur[0] = clean_rows
            gw.look()
            res_ok = gw.press("错失机会", Effect.DISMISS)
            self.assertTrue(res_ok.dispatched, res_ok)
            self.assertEqual(len(taps), 1)


class WeekendRewardCardTests(unittest.TestCase):
    """Post-race ranking/league/chest/milestone reward claim cards + Y700 promotion + hub claim."""

    def test_rank_and_league_placement_reward_cards_across_viewports(self):
        for width, height in ((1280, 720), (1280, 802), (1280, 852), (1600, 720)):
            dx, dy = width - 1280, height - 720
            for kind, title, sub in (
                ("rank_reward", "排名奖励", "排行榜名列前茅的奖励"),
                ("league_reward", "联赛奖励", "联赛最终排名的奖励"),
            ):
                with self.subTest(size=(width, height), kind=kind):
                    frame = np.full((height, width, 3), 36, np.uint8)
                    _paint_gold(frame, 1129 + dx, 652 + dy)
                    rows = (
                        _centered(title, 292, 54),
                        _centered(sub, 340, 155, 220),
                        _centered("评级分", 112, 634 + dy),
                        _centered("排名", 313, 634 + dy),
                        _centered("1,626", 118, 662 + dy),
                        _centered("3,589", 372, 663 + dy),
                        _centered("领取", 1129 + dx, 652 + dy),
                    )
                    seen = CATALOG.read(Observation(1, 0.0, frame, rows))
                    self.assertEqual((seen.page, seen.risk.level), ("weekend_reward_card", Risk.CLEAR), seen.note)
                    self.assertEqual((seen.facts["card_kind"], seen.facts["rating"], seen.facts["rank"]),
                                     (kind, 1626, 3589))
                    self.assertEqual(set(seen.read.controls), {"领取"})

                    # Missing gold CTA or injected hazard word must reject!
                    dark = np.full((height, width, 3), 36, np.uint8)
                    self.assertNotEqual(CATALOG.read(Observation(2, 0.2, dark, rows)).page, "weekend_reward_card")
                    for bad in ("购买", "确认", "¥6", "升级", "领取"):
                        bad_seen = CATALOG.read(Observation(3, 0.4, frame, (*rows, _centered(bad, 640, 360))))
                        self.assertNotEqual(bad_seen.page, "weekend_reward_card", bad)

    def test_promotion_chest_and_y700_tablet_promotion_blue_token_score(self):
        # 1) Promotion chest ('晋级奖励' + '晋级宝箱' + gold '领取') -> weekend_reward_card!
        frame = np.full((720, 1280, 3), 32, np.uint8)
        _paint_gold(frame, 1129, 652)
        chest_rows = (
            _centered("晋级奖励", 300, 48),
            _centered("精英联赛", 300, 90),
            _centered("在系列赛中晋级新联赛的奖励", 380, 155, 280),
            _centered("晋级宝箱", 640, 468, 120),
            _centered("领取", 1129, 652),
        )
        seen_chest = CATALOG.read(Observation(1, 0.0, frame, chest_rows))
        self.assertEqual((seen_chest.page, seen_chest.risk.level), ("weekend_reward_card", Risk.CLEAR))
        self.assertEqual((seen_chest.facts["card_kind"], seen_chest.facts["league"]), ("promotion_chest", "精英"))
        self.assertEqual(set(seen_chest.read.controls), {"领取"})

        # 2) Real Y700 16:10 (1280x802) '晋级奖励' where '蓝币' OCR confidence is 0.876 (< 0.90)!
        y700 = np.full((802, 1280, 3), 30, np.uint8)
        _paint_gold(y700, 1129, 733)
        y700[332:452, 588:688] = (178, 112, 22)  # Blue token card pixels
        y_rows = (
            _row("职业", 84, 67, 81, 42, 1.0),
            _row("晋级奖励", 238, 28, 160, 52, 0.991),
            _row("职业联赛", 242, 79, 156, 42, 0.999),
            _row("在系列赛中晋级新联赛的奖励", 244, 152, 345, 31, 0.998),
            _row("50", 625, 471, 28, 21, 0.994),
            _row("蓝币", 674, 309, 43, 19, 0.876),
            _row("领取", 1098, 714, 62, 38, 1.0),
        )
        seen_y = CATALOG.read(Observation(2, 0.2, y700, y_rows))
        self.assertEqual((seen_y.page, seen_y.risk.level), ("promotion", Risk.CLEAR), seen_y.note)
        self.assertEqual((seen_y.facts["league"], seen_y.facts["blue_award"]), ("职业", 50))
        self.assertEqual(set(seen_y.read.controls), {"领取"})

        # Without blue card pixels -> fallback refuses!
        no_blue = y700.copy()
        no_blue[332:452, 588:688] = 30
        self.assertNotEqual(CATALOG.read(Observation(3, 0.4, no_blue, y_rows)).page, "promotion")

    def test_weekend_milestone_card_with_blue_tokens_coins_and_passive_trade_conversion(self):
        # 1) Weekend milestone card with verified blue token card + gold '领取'
        frame = np.full((802, 1280, 3), 26, np.uint8)
        _paint_gold(frame, 1128, 732)
        frame[328:455, 592:686] = (180, 115, 24)
        rows = (
            _centered("周末对决", 260, 52),
            _centered("里程碑奖励", 280, 102, 160),
            _row("蓝币", 670, 305, 44, 20, 0.86),
            _row("75", 624, 472, 34, 24, 0.99),
            _centered("领取", 1128, 732),
        )
        seen = CATALOG.read(Observation(1, 0.0, frame, rows))
        self.assertEqual((seen.page, seen.risk.level), ("weekend_reward_card", Risk.CLEAR), seen.note)
        self.assertEqual((seen.facts["card_kind"], seen.facts["blue_award"]), ("weekend_milestone", 75))
        self.assertEqual(set(seen.read.controls), {"领取"})

        # 2) Passive '继续' weekend milestone card with overflow blueprint '交易价格：' + '£29'
        trade_frame = np.full((802, 1280, 3), 26, np.uint8)
        _paint_white(trade_frame, 1152, 738)
        trade_frame[570:596, 614:700] = (100, 28, 232)   # Pink pill
        trade_frame[598:618, 632:652] = (86, 20, 224)    # Red T badge
        trade_rows = (
            _centered("周末系列赛", 260, 52, 160),
            _centered("里程碑奖励", 280, 102, 160),
            _row("图纸", 720, 274, 46, 20),
            _row("交易价格：", 614, 569, 80, 26),
            _row("£29", 632, 594, 52, 24, 0.78),
            _centered("继续", 1152, 738),
        )
        seen_trade = CATALOG.read(Observation(2, 0.2, trade_frame, trade_rows))
        self.assertEqual((seen_trade.page, seen_trade.risk.level), ("weekend_reward_card", Risk.CLEAR), seen_trade.note)
        self.assertEqual(set(seen_trade.read.controls), {"继续"})

        # Real yen price on the same passive card -> rejected!
        bad_trade = (*trade_rows, _row("¥29", 400, 594, 52, 24, 0.95))
        self.assertNotEqual(CATALOG.read(Observation(3, 0.4, trade_frame, bad_trade)).page, "weekend_reward_card")

    def test_ended_weekend_hub_claim_detection_and_opt_in_page_pack(self):
        for width, height in ((1280, 720), (1280, 802), (1600, 720)):
            dx, dy = (width - 1280) // 2, (height - 720) // 2
            frame = np.full((height, width, 3), 24, np.uint8)
            _paint_gold(frame, 782 + dx, 527 + dy, 230, 42)
            rows = (
                _centered("多人", 790 + dx, 655 + 2 * dy),
                _centered("赛季", 360 + dx, 655 + 2 * dy),
                _centered("每日", 560 + dx, 655 + 2 * dy),
                _centered("俱乐部", 975 + dx, 655 + 2 * dy),
                _centered("单人", 1190 + dx, 655 + 2 * dy),
                _centered("经典系列赛", 211 + dx, 420 + dy, 140),
                _centered("世界系列赛", 211 + dx, 456 + dy, 120),
                _centered("05天03小时", 211 + dx, 92 + dy, 110),
                _centered("试驾挑战", 497 + dx, 420 + dy, 120),
                _centered("大师系列赛", 497 + dx, 456 + dy, 120),
                _centered("02天21小时", 497 + dx, 92 + dy, 110),
                _centered("周末对决", 785 + dx, 230 + dy, 110),
                _centered("赛事结束", 782 + dx, 91 + dy, 100),
                _centered("奖励已就绪", 782 + dx, 485 + dy, 110),
                _centered("领取", 782 + dx, 527 + dy, 64),
                _centered("对决", 1067 + dx, 415 + dy, 80),
            )
            obs = Observation(1, 0.0, frame, rows)
            hit = detect_weekend_hub_claim(obs)
            self.assertIsNotNone(hit, (width, height))
            self.assertEqual(hit["point"], (782 + dx, 527 + dy))

            # Default catalog keeps 'hub' safe (marks 周末对决 closed, no '领取' control, exposes read-only fact).
            seen_default = CATALOG.read(obs)
            self.assertEqual(seen_default.page, "hub")
            self.assertIn(Event.WEEKEND.value, seen_default.facts["closed"])
            self.assertNotIn("领取", seen_default.read.controls)
            self.assertTrue(seen_default.facts.get("weekend_claim_ready"))

            # Opt-in claim PagePack promotes to 'weekend_hub_claim' with '领取' control!
            claim_cat = compose_page_packs(
                *DEFAULT_REGISTRY.page_packs_for(("series.weekend",), root=ROOT),
                build_weekend_hub_claim_page_pack(),
            )
            seen_claim = claim_cat.read(obs)
            self.assertEqual((seen_claim.page, seen_claim.risk.level), ("weekend_hub_claim", Risk.CLEAR))
            self.assertEqual(seen_claim.read.controls["领取"].point, (782 + dx, 527 + dy))


class WeekendSettleFlowAndRoiTests(unittest.TestCase):
    """End-to-end ``series.weekend`` settlement flow + L1 ROI coverage verification."""

    def test_weekend_round_waits_on_fading_triple_then_declines_and_claims_reward_card(self):
        pages = DEFAULT_REGISTRY.catalog_for(("series.weekend",)).pages
        self.assertTrue({"triple_offer", "weekend_reward_card"}.issubset(pages))
        specs = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in pages.values()]

        state = {"page": "series", "wallet": (1200, 20000), "triple_ticks": 0}
        taps_log: list[tuple[str, str]] = []

        def current():
            b, c = state["wallet"]
            w = dict(blue_tokens=b, coins=c)
            p = state["page"]
            if p == "series":
                return Screen("series", dict(w, series=Event.WEEKEND.value, title="无敌滑流",
                                             league="周末对决", rating=1040, milestone=500), buttons=("返回",))
            if p == "detail":
                scr = car((b, c), "开始#发车", score=4009, fuel=5, tank=5)
                return Screen("detail", scr.facts, buttons=("开始#发车", "返回"))
            if p == "loading":
                return Screen("loading")
            if p == "standings":
                return Screen("standings", dict(finish_rank=2, race_time="01:12.400"), buttons=("继续",))
            if p == "rewards":
                return Screen("rewards", dict(finish_rank=2, coins_earned=5600), buttons=("继续",))
            if p == "triple_fade":
                state["triple_ticks"] += 1
                if state["triple_ticks"] >= 3:
                    state["page"] = "triple_ready"
                return Screen("triple_offer", dict(coins_earned=5600, fading=True), buttons=())
            if p == "triple_ready":
                return Screen("triple_offer", dict(coins_earned=5600, fading=False),
                              words=("广告",), buttons=("错失机会",))
            if p == "reward_card":
                return Screen("weekend_reward_card", dict(card_kind="weekend_milestone", blue_award=50),
                              buttons=("领取",))
            return Screen("series", dict(w, series=Event.WEEKEND.value, title="无敌滑流",
                                         league="周末对决", rating=1068, milestone=710), buttons=("返回",))

        rig = Rig(specs, current)
        self.addCleanup(rig.close)

        def on_tap(_x, _y):
            label = rig.taps[-1]
            taps_log.append((state["page"], label))
            if state["page"] == "detail":
                state["page"] = "loading"
            elif state["page"] == "standings":
                state["page"] = "rewards"
            elif state["page"] == "rewards":
                state["page"] = "triple_fade"
            elif state["page"] == "triple_ready":
                state["page"] = "reward_card"
            elif state["page"] == "reward_card":
                state["wallet"] = (1250, 25600)
                state["page"] = "done"
            return True

        rig.tap = on_tap

        class Port:
            def choose(self, _league: str) -> Selection:
                state["page"] = "detail"
                return Selection(Choice.READY, "selected_ready", 4009, car=Car(FIGURES, 4009, 5, 5))

            def drive(self, entered, *, joining: bool) -> Drive:
                entered()
                state["page"] = "standings"
                return Drive.FINISHED

        job = MultiplayerJob(
            rig.gateway, rig.clock, Port(), Goal(milestone=3000),
            name="series.weekend", series=Event.WEEKEND.value, journal=rig.journal,
        )
        outcome = job.run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "round"), rig.events[-8:])
        self.assertEqual(
            taps_log,
            [
                ("detail", "开始#发车"),
                ("standings", "继续"),
                ("rewards", "继续"),
                ("triple_ready", "错失机会"),
                ("reward_card", "领取"),
            ],
        )
        entry, = rig.ledger.entries.values()
        self.assertEqual((entry.phase, entry.facts["coins"]), (L.BOOKED, 5600))

    def test_l1_rois_cover_triple_banner_ad_cta_and_reward_cards_within_budget(self):
        self.assertTrue({"triple_offer", "weekend_reward_card"}.issubset(PAGE_ROI_TABLE))
        for shape in ((720, 1280, 3), (802, 1280, 3), (720, 1600, 3)):
            blank = np.zeros(shape, np.uint8)
            for hp in ("rewards", "offer"):
                self.assertLessEqual(DEFAULT_ROI_PROVIDER.pixel_ratio(hp, blank), 0.255, (shape, hp))
            t_rects = DEFAULT_ROI_PROVIDER.rois_for("triple_offer", blank)
            self.assertTrue(t_rects)
            # On 16:9 check real MuMu triple headline (529, 217, 227, 41) & ad CTA (1041, 506, 101, 30) are inside ROIs!
            if shape == (720, 1280, 3):
                for page in ("rewards", "offer", "triple_offer"):
                    rects = DEFAULT_ROI_PROVIDER.rois_for(page, blank)
                    for box in ((529, 217, 227, 41), (1041, 506, 101, 30), (1001, 635, 103, 36)):
                        x, y, w, h = box
                        self.assertTrue(
                            any(l <= x and t <= y and r >= x + w and b >= y + h for l, t, r, b in rects),
                            (page, box, rects),
                        )

    def test_weekend_series_titled_classic_series_on_hub_and_lobby(self):
        from ma9_agent.mp_event_screen import locate_entry, read_event_lobby

        # 1) Hub with World Series = 幽灵系列赛 and Weekend Series = 经典系列赛 / 周末系列赛 + 周末对决 badge
        hub_frame = np.full((720, 1280, 3), 24, np.uint8)
        hub_rows = (
            _centered("多人", 790, 655),
            _centered("赛季", 360, 655),
            _centered("每日", 560, 655),
            _centered("俱乐部", 975, 655),
            _centered("单人", 1190, 655),
            _centered("幽灵系列赛", 211, 420, 140),
            _centered("世界系列赛", 211, 456, 120),
            _centered("04天15小时", 211, 92, 110),
            _centered("试驾挑战", 497, 420, 120),
            _centered("大师系列赛", 497, 456, 120),
            _centered("04天15小时", 497, 92, 110),
            _centered("经典系列赛", 782, 420, 140),
            _centered("周末系列赛", 782, 456, 120),
            _centered("周末对决", 785, 230, 110),
            _centered("01天15小时", 782, 92, 110),
            _centered("对决", 1067, 415, 80),
        )
        entry = locate_entry(list(hub_rows), Event.WEEKEND, frame=hub_frame)
        self.assertIsNotNone(entry)
        self.assertEqual(entry.title, "经典系列赛")
        hub_seen = CATALOG.read(Observation(1, 0.0, hub_frame, hub_rows))
        self.assertEqual(hub_seen.page, "hub")
        self.assertIn(Event.WEEKEND.value, hub_seen.read.controls)

        # 2) Weekend lobby titled 经典系列赛 / 周末系列赛 matches series (NOT classic lobby!)
        lobby_frame = np.full((720, 1280, 3), 24, np.uint8)
        lobby_frame[569:573, 79:90] = 240
        lobby_frame[569:573, 93:104] = 240
        lobby_rows = (
            _row("结束倒计时:", 62, 96, 112, 22),
            _row("01天15小时", 180, 96, 112, 22),
            _row("经典系列赛", 56, 122, 210, 40),
            _row("周末系列赛", 56, 174, 160, 30),
            _row("我的评级分", 120, 300, 110, 24),
            _row("系列赛分数", 340, 596, 110, 22),
            _row("0", 315, 550, 28, 36),
            _row("排行榜", 150, 646, 80, 28),
            _row("里程碑", 390, 646, 80, 28),
            _row("奖励", 620, 646, 60, 28),
            _row("开始", 1085, 646, 60, 28),
        )
        ev_lobby = read_event_lobby(list(lobby_rows), lobby_frame, Event.WEEKEND)
        self.assertIsNotNone(ev_lobby)
        self.assertEqual((ev_lobby.event, ev_lobby.title, ev_lobby.milestone_score), (Event.WEEKEND, "经典系列赛", 0))
        ser_seen = CATALOG.read(Observation(2, 0.2, lobby_frame, lobby_rows))
        self.assertEqual(ser_seen.page, "series", ser_seen.note)
        self.assertEqual(ser_seen.facts["series"], Event.WEEKEND.value)


if __name__ == "__main__":
    unittest.main()
