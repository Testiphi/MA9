"""Daily Loot reward prompts through the real catalog, chart, Gateway and ledger."""
import unittest

import numpy as np

from engine_kit import Rig, Screen, spec
from test_loot_fast_path import CATALOG, RoundReplay, word
from ma9_agent.engine.common_pages import reveal
from ma9_agent.engine.evidence import Observation
from ma9_agent.engine.loot_flow import LootJob
from ma9_agent.viewport import bind_capture, layout_of_frame


def prompt(text, width=1280):
    frame = np.full((720, width, 3), 24, np.uint8)
    return frame, (word(text, width // 2 - 112, 649, 224),)


class RevealReplay(RoundReplay):
    def __init__(self, rig):
        super().__init__(rig)
        self.stage = "opening"
        self.frames.update(opening=prompt("点击任意位置继续"), earned=prompt("点按任意位置继续", 1600))

    def capture(self):
        if self.stage in ("opening", "earned"):
            self.rig.clock.sleep(.90)
        return super().capture()

    def tap(self, x, y):
        before = self.stage
        sent = super().tap(x, y)
        self.stage = {"opening": "hub", "ad": "earned", "earned": "returned"}.get(before, self.stage)
        return sent


class RevealTests(unittest.TestCase):
    def test_resume_then_after_race_use_measured_footers_and_book_once(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        replay = RevealReplay(rig)
        result = replay.job.run()
        self.assertEqual((result.kind, result.result), ("finished", "round"), rig.events)
        self.assertEqual([(stage, x, y) for stage, _, x, y in replay.taps if stage in ("opening", "earned")],
                         [("opening", 640, 662), ("earned", 800, 662)])
        self.assertEqual([entry.phase for entry in rig.ledger.entries.values()], ["booked"])

    def test_duplicate_prompts_risk_wrong_region_and_overlay_never_offer_a_tap(self):
        frame, (row,) = prompt("点按任意位置继续", 1600)
        for label in ("购买", "¥6", "广告", "确认", "解锁", "选择", "网络异常", "价格", "点击任意位置跳过"):
            seen = reveal(Observation(1, 0., frame, (row, word(label))))
            self.assertFalse(seen.controls, label)
        for altered in (dict(row, confidence=.3), dict(row, box=[600, 250, 224, 26])):
            self.assertFalse(reveal(Observation(1, 0., frame, (altered,))).controls)
        covered = bind_capture(frame, layout=layout_of_frame(frame), overlay=(720, 630, 850, 700))
        self.assertFalse(reveal(Observation(1, 0., covered, (row,))).controls)

    def test_stuck_footer_allows_one_retry_and_no_unverified_tap(self):
        pages = [spec(p.name, modal=p.modal, hazard=p.hazard) for p in CATALOG.pages.values()]
        for words, button, expected in (((), "点击任意位置继续", 2), (("购买",), "点击任意位置继续", 0),
                                        ((), "继续", 0)):
            rig = Rig(pages, lambda: Screen("reveal", buttons=(button + "#跳过",), words=words))
            self.addCleanup(rig.close)
            rig.tap = lambda x, y: False
            result = LootJob(rig.gateway, rig.clock, object(), preview=True, journal=rig.journal).run()
            self.assertEqual(len(rig.taps), expected, rig.events)
            if expected:
                self.assertEqual(result.result, "loot_reveal_no_progress")
            self.assertFalse(rig.ledger.entries)
