"""Offline regression for interrupted driving, old receipts and scrolling plates."""
from unittest import TestCase
from unittest.mock import patch

import test_td_race_adapter as td
import test_mp_entry as ui
from ma9_agent.mp_detail_match import rolling_title, clipped_pair
from ma9_agent.navigation import recover_navigation
from ma9_agent.td_race_adapter import run_td_strategy_race


class Recovery(TestCase):
    def test_mp_artwork_currency_never_authorizes_an_input(self):
        from test_mp_slot_handoff import grid
        from ma9_agent.navigation import navigation_template
        for case in ("stable", "repeat", "persist", "price", "different_wallet", "moving", "off_card"):
            with self.subTest(case=case):
                ctrl = ui._FakeController()
                context = ui._FakeContext(ctrl)
                frame, rows = grid(owned=False)
                frame[7:53,1227:1274] = navigation_template(ui.ROOT)
                index = 0
                before_input = []
                def capture(_):
                    nonlocal index
                    index += 1
                    if ctrl.actions:
                        return ui.hub()[0]
                    before_input.append(index)
                    image = frame.copy()
                    if index > 1 and case == "moving":
                        image[270:352,211:453] = 0
                    if index > 1 and case == "different_wallet":
                        image[28:43,702:719] = 0
                    return image
                def ocr(*_):
                    if ctrl.actions:
                        return ui.hub()[1]
                    words = list(rows)
                    if index == 1 or case == "persist" or case == "repeat" and index == 4:
                        x = 444 if case == "off_card" else 545
                        words.append(dict(text="£",box=[x-12,452,24,25],confidence=.11))
                    if index == 4 and case == "price":
                        words.append(ui.word("确认购买",540,490,.02))
                    return words
                trace = {}
                with patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                    ok = recover_navigation(context, ui.ROOT, "classic", startup="stop", menu_only=True,
                                            capture=capture, ocr=ocr, sleep=lambda _:None, report=trace)
                self.assertEqual(ok,case in ("stable","repeat"),trace)
                self.assertEqual(ctrl.actions,[("click",1250,30)] if ok else [])
                if ok:
                    # The final verification capture belongs to the same navigation step.
                    self.assertGreaterEqual(len(before_input), 7 if case == "repeat" else 4)
                    self.assertFalse(any(s.get("action") for s in trace["steps"] if s.get("retry")))

    def test_season_token_caption_resets_three_clean_looks_and_never_grants_input(self):
        from ma9_agent.mp_event_pool import Event
        from ma9_agent.navigation import navigation_template
        for case in ("steady", "last_risk", "purchase", "different_page", "persist"):
            ctrl = ui._FakeController()
            context = ui._FakeContext(ctrl)
            f = ui.blank()
            f[7:53,1227:1274] = navigation_template(ui.ROOT)
            step = [0]
            def capture(_):
                step[0] += 1
                return ui.hub()[0] if ctrl.actions else f.copy()
            def ocr(*_):
                if ctrl.actions:
                    return ui.hub()[1]
                rows = [ui.word("单人奖励", 1110, 190)]
                if step[0] == 1 or case == "persist" or (step[0] == 4 and case == "last_risk"):
                    rows.append(ui.word("蓝币", 855, 274))
                if step[0] == 4 and case == "purchase":
                    rows.append(ui.word("确认购买", 642, 310, .01))
                return rows
            def reference(root, frame, rows, prior):
                if any("确认" in row["text"] for row in rows):
                    return None
                return (810, 364, 9 if case == "different_page" and step[0] > 1 else 10)
            trace = {}
            with patch("ma9_agent.season_special.return_reward_reference", side_effect=reference), \
                 patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
                ok = recover_navigation(context, ui.ROOT, Event.TRIAL, startup="stop", menu_only=True,
                                        capture=capture, ocr=ocr, sleep=lambda _: None, report=trace)
            self.assertEqual(ok, case in ("steady", "last_risk"), case)
            self.assertEqual(ctrl.actions, [("click", 1250, 30)] if ok else [], case)
            if case == "last_risk":
                self.assertGreaterEqual(step[0], 9)
            if case == "persist":
                self.assertEqual(trace["reason"], "popup:unverified_price_persisted")

    def test_season_pack_only_main_and_only_real_x_with_complete_drop_table(self):
        import numpy as np
        from popup_fixtures import paint_close
        from ma9_agent.gauntlet_guard import Halt
        from ma9_agent.navigation import route
        from ma9_agent.popup_vision import find_modal_pink_close_x

        for w, h in ((1280, 720), (1280, 802), (1280, 960), (1600, 720)):
            dx, dy = (w-1280)//2, (h-720)//2
            def panel(x=1176, glyph=True):
                frame = np.zeros((h, w, 3), np.uint8)
                paint_close(frame, x+dx, 172+dy, glyph=glyph)
                return frame
            f = panel()
            rows = [ui.word(t, x+dx, y+dy) for t, x, y in (
                ("特殊赛事包", 158, 169), ("此包内可能包含的物品", 175, 210), ("掉落几率", 1066, 238))]
            point = find_modal_pink_close_x(f)
            self.assertIsNotNone(point)
            self.assertEqual(route(f, rows, "main", None), ("season_pack_close", point))
            def blocked(frame, words, goal="main"):
                try:
                    result = route(frame, words, goal, None)
                except Halt:
                    return
                self.assertIn(result, (None, ("animation", None)))
            for i in range(3):
                blocked(f, rows[:i]+rows[i+1:])
                blocked(f, rows+[rows[i]])
                blocked(f, rows[:i]+[dict(rows[i], confidence=.89)]+rows[i+1:])
                blocked(f, rows[:i]+[ui.word(rows[i]["text"], 605, 366)]+rows[i+1:])
            blocked(panel(1080), rows)
            blocked(panel(glyph=False), rows)
            blocked(f, rows, "daily")
            for text in ("确认购买", "￥18", "价格", "领取", "取消", "免费", "是否", "支付", "蓝币"):
                blocked(f, rows+[ui.word(text, 63, 641, .01)])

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
