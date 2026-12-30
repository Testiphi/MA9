"""A shared back arrow cannot identify the page below it."""
from unittest import TestCase

from engine_kit import VirtualClock
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.gateway import Effect, Gateway, Observer, Verdict
from ma9_agent.engine.mode_plugin import DEFAULT_REGISTRY
from test_loot_degraded_gallery import ROOT, _fixture, _row


class MenuEvidenceTests(TestCase):
    def setUp(self):
        self.catalog = DEFAULT_REGISTRY.catalog_for(["daily.loot"], root=ROOT)
        self.frame, self.meter, _ = _fixture((1600, 720, 80), "empty")
        self.frame[:54, self.frame.shape[1]//5:-100] = 80  # Keep above the independent system dimming threshold.

    def look(self, rows):
        observer = Observer(lambda: self.frame, lambda _: rows, self.catalog, VirtualClock(), lambda: False)
        self.gate = Gateway(observer, self.fail, None)
        return self.gate.look()

    def test_rotating_titles_block_premature_back(self):
        for name in ("新年挑战赛", "试驾挑战特殊多人赛", "特殊多人赛", "试驾挑战", "大师系列赛"):
            with self.subTest(name=name):
                seen = self.look([_row(660, 405, 175, 36, name)])
                self.assertEqual(seen.page, "menu")
                for control in ("返回", "主页"):
                    result = self.gate.review(control, Effect.BACK)
                    self.assertEqual((result.verdict, result.reason), (Verdict.HOLD, "risk:unconfirmed_menu"))

    def test_dim_carousel_needs_rules_meter_and_repeated_footers(self):
        rules = _row(145, 285, 550, 32, "活动奖励：指定车辆图纸")
        rows = [*self.meter, rules]
        self.assertEqual(self.look(rows).page, "menu")
        h, width = self.frame.shape[:2]
        for i in range(3):
            x = width//2 + round((i-.5)*.26*h)
            self.frame[round(.91*h):round(.95*h), x:x+round(.23*h)] = (10, 205, 250)
        self.assertEqual(self.catalog.read(Observation(1, 0., self.frame, tuple(rows))).page, "menu")
        self.assertEqual(self.look(self.meter).page, "menu")
        self.assertEqual(self.look([rules]).page, "menu")
        seen = self.look(rows)
        self.assertEqual(seen.page, "daily_gallery")
        self.assertFalse(seen.read.controls)
        for warning in ("确认购买", "50蓝币", "￥68", "购买门票", "单人奖励", "车辆选择"):
            self.assertNotEqual(self.look([*rows, dict(rules, text=warning)]).page, "daily_gallery", warning)
