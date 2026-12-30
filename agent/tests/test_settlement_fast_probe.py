"""Settlement probes retain the live controls and guards with Android's floating overlay."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock

from engine_kit import Rig
from engine_sim import Game, Rates, SPECS
from popup_fixtures import paint_close
from test_engine_pages import shot
from test_loot_fast_path import HUB, SETTLE, RoundReplay, hub, reader, solo, triple
from test_maa_roi_engine import _expand_capture
from ma9_agent.engine.chart import Chart, Engine, Finish, State
from ma9_agent.engine.daily_event_flow import CONDITION_EVENT_CHART, CUPS_EVENT_CHART, HUNT_EVENT_CHART
from ma9_agent.engine.gateway import Effect, Gateway
from ma9_agent.engine.loot_flow import LOOT_CHART
from ma9_agent.engine.mp_flow import MULTIPLAYER
from ma9_agent.viewport import bind_capture, layout_of_frame


class FastSettlementTests(TestCase):
    def test_league_confirmation_never_hits_purchase_arriving_during_ocr(self):
        class RankTransition(Game):
            def _navigate(self, page, label):
                self._go((1.5, "lobby"))
                self.overlays.append("league_change")

            def _arrive(self, page):
                self.page = page
                self.overlays.append("purchase")

        # With a 310 ms OCR pass the second rank capture predates the paid prompt
        # by 130 ms and the old dispatch would land 180 ms after it appeared.
        base = MULTIPLAYER.states["settle"]
        state = State("settle", on=dict(offer=base.on["offer"], lobby=lambda run, now: Finish("back")),
                      effects=frozenset({Effect.DISMISS}), frames=base.frames, poll=base.poll,
                      single_frame_transition=base.single_frame_transition)
        chart = Chart("rank", "settle", {"settle": state},
                      {k: MULTIPLAYER.interrupts[k] for k in ("league_change", "purchase")})
        for reading in (.31, .05):
            with self.subTest(reading=reading):
                rig = Rig(SPECS)
                self.addCleanup(rig.close)
                rig.reading, rig.glimpse = reading, .06
                rig.open()
                game = RankTransition(rig.clock, rates=Rates.none())
                game.page = "offer"
                rig.screen = game.screen
                rig.tap = lambda x, y: game.tap(rig.taps[-1])
                before = game.blue
                result = Engine(chart, rig.gateway, rig.clock).run("classic")
                self.assertEqual((result.kind, result.result), ("finished", "back"))
                self.assertEqual((game.violations, game.blue), ([], before))
                self.assertEqual(rig.taps, ["错失机会", "X", "确定"])

    def test_floating_ball_misses_probe_regions_and_journal_reports_roi(self):
        for page, data, pages in (
            ("standings", shot("结算_成绩"), MULTIPLAYER.states["settle"].probe_pages),
            ("solo_result", solo(), SETTLE.probe_pages),
            ("rewards", shot("结算_奖励"), SETTLE.next_probes["solo_result"]),
            ("triple_offer", triple(), SETTLE.next_probes["rewards"]),
            ("offer", shot("结算_跳过广告"), SETTLE.next_probes["rewards"]),
            ("loot_hub", hub(), HUB.probe_pages),
        ):
            for size in ((720, 1280), (802, 1280), (720, 1600)):
                with self.subTest(page=page, size=size):
                    frame, rows = _expand_capture(*data, size)
                    bind_capture(frame, layout=layout_of_frame(frame), overlay=(30, 260, 110, 330))
                    obs, full = reader(frame, rows, pages)
                    log = []
                    gate = Gateway(obs, self.fail, None, diagnostics=True,
                                   journal=lambda event, **kw: log.append(kw))
                    seen = gate.look()
                    self.assertEqual(seen.page, page)
                    self.assertEqual([entry["method"] for entry in log if entry.get("stage") == "page"], ["roi_ocr"])
                    self.assertEqual((obs.full_ocr_calls, obs.roi_ocr_calls), (0, 1))
                    full.assert_not_called()
                    if page == "rewards":
                        self.assertEqual(seen.facts["coins_earned"], 2520)
                    if page.endswith("offer"):
                        self.assertEqual(set(seen.read.controls), {"错失机会"})

    def test_partial_overlay_is_masked_and_covered_exit_cannot_be_pressed(self):
        source, rows = shot("结算_奖励")
        for cover in ((1010, 615, 1150, 688), (102, 85, 220, 145), (610, 8, 642, 42),
                      (509, 323, 621, 399), (1114, 209, 1160, 267)):
            with self.subTest(cover=cover):
                frame = bind_capture(source.copy(), layout=layout_of_frame(source), overlay=cover)
                obs, full = reader(frame, rows, ("rewards",))
                gate = Gateway(obs, self.fail, None)
                gate.look()
                self.assertEqual((obs.full_ocr_calls, obs.roi_ocr_calls), (0, 1))
                full.assert_not_called()
                if cover[0] == 1010:
                    self.assertFalse(gate.press("继续", Effect.CONTINUE).dispatched)
        frame, rows = triple()
        frame = frame.copy()
        paint_close(frame, 1140, 245, size=48)
        bind_capture(frame, layout=layout_of_frame(frame), overlay=(30, 260, 110, 330))
        obs, full = reader(frame, rows, ("triple_offer",))
        obs.look()
        self.assertEqual(obs.roi_ocr_calls, 0)
        full.assert_called_once_with(frame)

    def test_partial_result_or_missing_decline_never_authorizes_a_probe_click(self):
        for data, label, page, effect in ((triple(), "错失机会", "triple_offer", Effect.DISMISS),
                                          (solo(), "继续", "solo_result", Effect.CONTINUE)):
            frame, rows = data
            obs, full = reader(frame, tuple(r for r in rows if label not in r["text"]), (page,))
            tap = Mock()
            gate = Gateway(obs, tap, None)
            gate.look()
            full.assert_called_once()
            self.assertFalse(gate.press(label, effect).dispatched)
            tap.assert_not_called()

    def test_only_recognized_non_launch_transitions_can_use_one_frame(self):
        for chart in (LOOT_CHART, MULTIPLAYER, CONDITION_EVENT_CHART, CUPS_EVENT_CHART, HUNT_EVENT_CHART):
            with self.subTest(chart=chart.name):
                self.assertEqual(chart.problems(), [])
                for name in ("settle", "entry_wait", "hub", "lobby"):
                    if name in chart.states:
                        self.assertEqual((chart.states[name].frames, chart.states[name].poll), (1, .20))
                for name in ("launch", "reconcile", "approach", "refill_check"):
                    if name in chart.states:
                        bad = replace(chart.states[name], frames=1, single_frame_transition=False)
                        self.assertTrue(replace(chart, states={**chart.states, name: bad}).problems())
                bad = replace(chart.states["settle"], effects=frozenset({Effect.START_RACE}))
                problems = replace(chart, states={**chart.states, "settle": bad}).problems()
                self.assertTrue(any("one frame" in p for p in problems))

    def test_settlement_uses_one_fresh_frame_per_page_and_one_booking(self):
        rig = Rig([])
        self.addCleanup(rig.close)
        replay = RoundReplay(rig)
        for stage in ("solo", "rewards", "ad", "returned"):
            image, rows = replay.frames[stage]
            frame = bind_capture(image.copy(), layout=layout_of_frame(image), overlay=(30, 260, 110, 330))
            replay.frames[stage] = frame, rows
        outcome = replay.job.run()
        self.assertEqual((outcome.kind, outcome.result), ("finished", "round"))
        self.assertEqual([stage for stage, *_ in replay.taps], ["hub", "garage", "detail", "solo", "rewards", "ad"])
        self.assertEqual([(s, mode) for s, mode, _ in replay.reads if s in ("solo", "rewards", "ad", "returned")],
                         [(s, "roi") for s in ("solo", "rewards", "ad", "returned")])
        self.assertFalse(outcome.facts["coins_known"])
        self.assertIsNone(outcome.facts["coins"])
        self.assertEqual(rig.ledger.income()["daily.loot"][0], 1)
