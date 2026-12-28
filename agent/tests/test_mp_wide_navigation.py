"""Checks at the boundary between multiplayer recognition and navigation."""
from types import SimpleNamespace
from unittest import TestCase

import numpy as np

from ma9_agent.engine.chart import Press, Wait
from ma9_agent.engine.evidence import Control, Observation, PageRead, Sighting
from ma9_agent.engine.gateway import Effect
from ma9_agent.engine.mp_pages import series
from ma9_agent.engine.nav import make_navigate_state
from ma9_agent.engine.page_rois import DEFAULT_ROI_PROVIDER
from ma9_agent.mp_event_pool import Event
from ma9_agent.viewport import ViewportLayout, bind_capture


def word(label, x, y, width=72):
    return dict(text=label, confidence=.98, box=[x-width//2, y-12, width, 24])


class WideNavigationTests(TestCase):
    def test_series_keeps_whole_boxes_on_second_read(self):
        frame = np.zeros((720, 1560, 3), dtype=np.uint8)
        layout = ViewportLayout.from_frame(frame, safe_inset_left=60, safe_inset_right=35)
        bind_capture(frame, layout=layout)
        regions = DEFAULT_ROI_PROVIDER.rois_for("series", frame)
        for event in Event:
            with self.subTest(event=event):
                trial = event is Event.TRIAL
                rows = [word("结束倒计时", 178, 124, 120), word("04天13小时", 345, 124, 145),
                        word("试驾挑战！" if trial else "周末对决", 230, 166, 150),
                        word("大师系列赛" if trial else "周末系列赛", 232, 252, 165),
                        word("系列赛分数", 468, 632, 142), word("排行榜", 120, 690),
                        word("里程碑", 495, 690), word("奖励", 900, 690), word("开始", 1200, 690)]
                if trial:
                    rows.append(word("从这个联赛", 260, 394, 126))
                for row in rows:
                    x, y, w, h = row["box"]
                    self.assertTrue(any(l <= x and t <= y and r >= x+w and b >= y+h
                                        for l, t, r, b in regions), row)
                page = series(Observation(1, .1, frame, tuple(rows)))
                self.assertIsNotNone(page)
                self.assertEqual(page.facts["series"], event.value)
                rows.append(word("另一个标题", 280, 197))
                self.assertIsNone(series(Observation(2, .2, frame, tuple(rows))))

    def test_sparse_frame_does_not_back_out_of_opening_series(self):
        state = make_navigate_state("approach", ("lobby", "series"), on_target=Wait("arrived"))
        run = SimpleNamespace(streak=1, inputs=1, watched=1.6, last_input_at=0.,
                              clock=SimpleNamespace(monotonic=lambda: 2.2))
        back = {"返回": Control("返回", (110, 30))}

        def step(node):
            read = PageRead(facts={"subpage": node}, controls=back)
            return state.on["menu"](run, Sighting(Observation(run.streak, 1.8 + .35*(run.streak-1)), "menu", read))

        self.assertEqual(step("menu.subpage"), Wait("confirm_generic_menu"))
        self.assertEqual(step("shop.packs"), Press("返回", Effect.BACK))
        run.streak = 2
        self.assertEqual(step("menu.subpage"), Wait("confirm_generic_menu"))
        run.streak = 3
        self.assertEqual(step("menu.subpage"), Wait("confirm_generic_menu"))
        run.streak = 4
        self.assertEqual(step("menu.subpage"), Press("返回", Effect.BACK))
