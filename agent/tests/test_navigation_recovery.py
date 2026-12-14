"""Offline regression for interrupted driving, old receipts and scrolling plates."""
from unittest import TestCase
from unittest.mock import patch

import test_td_race_adapter as td
import test_mp_entry as ui
from ma9_agent.mp_detail_match import rolling_title, clipped_pair
from ma9_agent.navigation import recover_navigation
from ma9_agent.td_race_adapter import run_td_strategy_race


class Recovery(TestCase):
    def drive(self, frames, callback, **kwargs):
        ctrl = td.FakeController(frames)
        ctx = td.FakeContext(ctrl)
        clock = td.FakeClock(step_s=.5)
        summary = run_td_strategy_race(
            ctx, td.TDRaceAdapterLoopTest()._sample_strategy(), tick_interval_s=0,
            verify_settlement=True, on_hud_gap=callback, monotonic=clock.monotonic,
            sleep=clock.sleep, **kwargs)
        return summary, ctrl.events

    def test_opening_hits_countdown_delayed_entry_and_short_finish(self):
        blank = td._render_progress_frame(None)
        hint = blank.copy()
        hint[53, [51,71]] = 255
        frames = [hint]*3 + [blank]*24 + [td._render_progress_frame(0)]*2
        times = []
        summary, inputs = self.drive(frames+[td._render_progress_frame(7)]*2+[blank]*8,
            lambda _: "receipt:time:00:10.666" if times else None, on_enter=lambda: times.append(True))
        self.assertEqual(times, [True])
        self.assertEqual(summary.accepted_progress, 7)
        self.assertGreater(summary.lifecycle["confirmed_s"], 12)
        self.assertEqual(summary.status, "finished_race")
        self.assertEqual(summary.lifecycle["max_streak"], 3)
        summary, inputs = self.drive(frames+[blank], lambda _: None, start_timeout_s=18)
        self.assertEqual((summary.status, inputs), ("start_timeout", []))
        self.assertFalse(summary.lifecycle["result_confirmed"])

    def test_provisional_result_hands_back_without_replaying_actions(self):
        blank = td._render_progress_frame(None)
        frames = [td._render_progress_frame(2), blank]+[td._render_progress_frame(7)]*2+[blank]*9
        summary, _ = self.drive(frames, lambda _: "receipt:time:short")
        self.assertEqual(summary.lifecycle["recoveries"], 1)
        self.assertEqual(summary.fired_actions, 1)
        self.assertEqual(summary.accepted_progress, 7)
        self.assertEqual(summary.status, "finished_race")

    def test_no_result_on_long_gap_or_conflict(self):
        for outcome, reason in ((None,"hud_lost_without_result"), ("account_conflict","account_conflict"),
                                ("stopped_popup_guard","stopped_popup_guard")):
            summary, _ = self.drive([td._render_progress_frame(3), td._render_progress_frame(None)],
                                    lambda _: outcome)
            self.assertEqual(summary.stop_reason, reason)
            self.assertFalse(summary.lifecycle["result_confirmed"])

    def test_ad_refusal_never_video_or_payment(self):
        f = ui.blank()
        f[610:690,880:1220] = 255
        rows = [ui.word("比赛奖励",350,70),ui.word("错失机会",1055,652),
                ui.word("观看广告",700,320),ui.word("免费",1030,530),ui.word("总金币",110,490)]
        replay = ui.EntryTests().replay
        ok, actions = replay([(f,rows),ui.reward(),ui.hub()], "classic")
        self.assertTrue(ok)
        self.assertEqual(actions,[("click",1055,652),("click",1052,651)])
        for danger in ("确认购买","支付","点券"):
            self.assertEqual(replay([(f,rows+[ui.word(danger,530,380)])],"classic"),(False,[]))

    def test_rating_offer_waits_for_label_and_expanded_button(self):
        from ma9_agent.navigation import route
        image = ui.blank()
        image[610:690,880:1038] = 255
        rows = [ui.word("比赛奖励",350,70),ui.word("观看广告",1042,530),
                ui.word("总金币",120,490),ui.word("我的评级分",610,450)]
        self.assertEqual(route(image,rows+[ui.word("错",1019,650)],"classic",None),("animation",None))
        rows.append(ui.word("错失机会",1052,650))
        self.assertIsNone(route(image,rows,"classic",None))
        image[610:690,880:1220] = 255
        self.assertEqual(route(image,rows,"classic",None),("skip_ad",(1052,650)))

    def test_animation_cycle_and_stop(self):
        ctx = ui._FakeContext(ui._FakeController())
        trace = {}
        moves = iter([("animation",None),("home",(1250,30)),("home",(1250,30)),("home",(1250,30)),
                      ("tab",(780,650)),("tab",(780,650)),("tab",(780,650)),("home",(1250,30))])
        with patch("ma9_agent.navigation.route", side_effect=moves), patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            self.assertFalse(recover_navigation(ctx,ui.ROOT,"all",capture=lambda _:ui.blank(),
                             ocr=lambda *_:[],sleep=lambda _:None,report=trace))
        self.assertEqual(trace["actions"],2)
        self.assertIn("循环",trace["reason"])

    def test_exact_join_across_variant_and_clipped_score(self):
        model = "LYKAN HYPERSPORT NEON EDITION"
        title = "W MOTORS "+model
        sel = dict(card=dict(vehicle_title=model,rating=4277),performance=dict(model=title,rating=4277))
        catalog = [(title,4636,6),("W MOTORS LYKAN HYPERSPORT",4200,6)]
        cover = []
        for text in ("LYKAN HYPERSPORT","KAN HYPERSPORT N","HYPERSPORT NEON","RSPORT NEON EDITI","T NEON EDITION"):
            rows = [ui.word("W MOTORS",210,120),ui.word(text,300,149),ui.word("4,277/4,383",920,141)]
            self.assertEqual(rolling_title(rows,sel,catalog,cover),text=="T NEON EDITION")
        rows[1]["confidence"] = .5
        self.assertFalse(rolling_title(rows,sel,catalog,cover))
        sel = dict(card=dict(rating=4709),performance=dict(rating=4709),detail=dict(fuel_cur=4,fuel_max=4))
        proof = dict(rating=709,touchdrive_on=True,fuel_cur=4,fuel_max=4)
        self.assertTrue(clipped_pair(sel,proof))
        self.assertFalse(clipped_pair(sel,dict(proof,rating=708)))
