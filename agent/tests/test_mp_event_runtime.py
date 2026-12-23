"""Rotating series safety and shared lifecycle, with no device and no account data."""
from dataclasses import replace
import json
from unittest.mock import patch

import numpy as np
import cv2

from test_mp_runtime import (IsolatedMPTest, ROOT, _FakeContext, _FakeController,
                             _make_detail_frame, _make_list_frame)
from ma9_agent.gauntlet_guard import DailyGuard, Halt, Sample
from ma9_agent.models import League
from ma9_agent.mp_runtime import _interruption, check_mp_stop_condition
from ma9_agent.mp_loading import loading_grid_colour_only as _loading_grid_colour_only, passive_match_wait
from ma9_agent.mp_event_runtime import EventSession, Event, _merge_view
from ma9_agent.mp_event_rewards import first_league_reward, settlement_button, verify_receipt
from ma9_agent.mp_stats import save_guard_frame
from ma9_agent.mp_event_screen import locate_entry, read_event_lobby, LIMITS, SERIES, loading_paint
from ma9_agent.mp_event_selection import Listing, current_score, detail_car, survey_page
from ma9_agent.mp_workflows import BATCH_SIZE, run_batches
from ma9_agent.runtime_config import RuntimeConfig
from ma9_agent.track_recognizer import TrackRecognizer


def word(t, x, y, confidence=.99):
    return dict(text=t, box=[x-10, y-5, 20, 10], confidence=confidence)


def screen(frame, *items):
    frame[18:43, 648:673] = (240, 128, 20)
    return frame, [word("1,234+", 730, 25), word("22,345+", 910, 25), *[word(*i) for i in items]]


def intro(event, score=0, ranked=False):
    f = np.zeros((720, 1280, 3), np.uint8)
    f[630:675, 70:750] = 255
    f[625:675, 1000:1220] = (18, 250, 195)
    if not ranked:
        f[572:575, 81:91] = f[572:575, 95:105] = 255
    frame, rows = screen(f, ("试驾挑战" if event is Event.TRIAL else "无敌滑流", 150, 145),
                         (SERIES[event], 151, 187), ("结束倒计时", 120, 100), ("01天05小时", 245, 100),
                         ("排行榜", 170, 656), ("里程碑", 420, 656), ("奖励", 650, 656), ("开始", 1110, 650),
                         ("系列赛分数", 371, 604), ("1我的排名", 120, 604))
    if score is not None:
        rows.append(word(str(score), 342, 570))
    if ranked:
        rows += [word("1,240", 135, 570), word("1,030", 175, 301)]
    elif event is Event.TRIAL:
        rows += [word("从这个联赛", 160, 301), word("开始", 132, 325)]
    return frame, rows


def details():
    return screen(_make_detail_frame(), ("ZENVO", 207, 120), ("AURORA AGIL", 259, 145),
                  ("免费试驾", 213, 526), ("4,393", 985, 141), ("A", 1061, 138), ("4/4", 541, 666),
                  ("TOUCHDRIVE", 890, 626), ("开始", 1110, 650))


def selection(event):
    f = _make_list_frame(League.BRONZE)
    if event is Event.TRIAL:
        for x in range(784, 1006, 55):
            f[90:115, x-8:x+8] = 190
    f[130:135, 538:580] = 0
    frame, rows = screen(f, ("车辆选择", 161, 100), ("规定车辆", 548, 210),
                         ("4,393", 479, 245), ("ZENVO", 745, 326), ("AURORA AGIL", 768, 350),
                         ("4/4", 450, 395))
    if event is Event.WEEKEND:
        rows.append(word("周末对决", 141, 406))
    else:
        rows.insert(2, word("小白", 341, 405))
    return frame, rows


class EventRuntimeTests(IsolatedMPTest):
    def _isolated_batches(self, context, root, catalog, **kwargs):
        # Preserve the desktop controller and real assets. Batch notification data is writable.
        data = self.outputs["stats_path"].parent
        with patch("ma9_agent.mp_workflows.session_roots", return_value=(root, data)):
            return run_batches(context, root, catalog, **kwargs)

    def test_marquee_requires_a_fresh_complete_name_and_live_controls(self):
        f, words = details()
        partial = [dict(w, text="RORA AGIL") if w["text"] == "AURORA AGIL" else w for w in words]
        ctx = _FakeContext(_FakeController())
        card = self._survey(Event.TRIAL, *selection(Event.TRIAL))[0][1]

        def session(samples):
            series = EventSession(Event.TRIAL, ROOT)
            series.listing, series.car, series.detail_stars = card, None, []
            series.guard = DailyGuard(ctx, lambda _: f.copy(), lambda *_: words, lambda _: None, None)
            series._read = lambda _: Sample(f.copy(), next(samples), 1234, 22345)
            return series

        series = session(iter([partial]*6+[words]))
        result, _, last = series.verify()
        self.assertEqual(result["rating"], 4393)
        self.assertEqual(last, words)
        self.assertEqual([item["detail"]["plate"] for item in series.observations], ["scroll"]*6+["full"])
        with self.assertRaisesRegex(Halt, "event_detail_unverified"):
            session(iter([partial]*12)).verify()
        with self.assertRaisesRegex(Halt, "event_car_unavailable"):
            session(iter([partial]*5 + [words+[word("加油", 1110, 650, .03)]])).verify()
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_shared_detail_guard_rejects_weak_confirmation_and_store_on_both_layouts(self):
        from ma9_agent.mp_classic_screen import read_mp_detail_status
        frame, words = details()
        for h in (720, 802):
            image = np.zeros((h,1280,3), np.uint8)
            image[:360], image[-360:] = frame[:360], frame[360:]
            controls = [dict(r, box=[x, y+(h-720 if y>=360 else 0), w, height])
                        for r in words for x,y,w,height in [r["box"]]]
            self.assertTrue(read_mp_detail_status(image, controls, require_verified_fuel=True).playable)
            for label in (["确认消费"], ["价格"], ["是否"], ["确","定"], ["cancel"], ["兑换"],
                          ["传奇商店","限时商品包","货币"], ["￥"], ["消费"]):
                rows = controls + [word(t, 55+i*26, 315, .02) for i,t in enumerate(label)]
                with self.subTest(height=h, label=label):
                    status = read_mp_detail_status(image, rows, require_verified_fuel=True)
                    self.assertFalse(status.playable)
                    self.assertEqual(status.blocked_reason, "spend_prompt")

    def test_single_score_crop_uses_all_strokes_without_retries_or_dropping_numerator(self):
        from ma9_agent.mp_event_selection import _score_line

        box = (843, 125, 192, 33)
        for height, dx, dy in ((720, 0, 0), (802, 8, 13)):
            frame = np.zeros((height, 1280, 3), np.uint8)
            for x in (952, 979, 998, 1017):
                frame[130+dy:153+dy,x+dx:x+dx+13] = (20, 139, 223)
            frame[148+dy:156+dy,972+dx:975+dx] = (12, 162, 240)
            self.assertEqual(_score_line(frame, box), (946+dx, 125+dy, 89, 33))
            for start, stop in ((860, 872), (941, 943)):
                other = frame.copy()
                other[133+dy:151+dy, start:stop] = 112
                self.assertEqual(_score_line(other, box), box)
            fraction = frame.copy()
            fraction[130+dy:153+dy, 941:947] = 245
            self.assertEqual(_score_line(fraction, box), box)
            frame[130+dy:153+dy, 952+dx:966+dx] = 0
            self.assertEqual(_score_line(frame, box), box)

    def test_trial_split_score_only_postpones_moving_title_with_independent_read(self):
        from ma9_agent.mp_detail_match import event_title_phase
        frame, words = details()
        listing = self._survey(Event.TRIAL, *selection(Event.TRIAL))[0][1]
        split = [w for w in words if w["text"] != "4,393"] + [word("4", 960, 136), word("39", 991, 140)]
        self.assertIsNone(event_title_phase(split, listing, frame))
        self.assertEqual(event_title_phase(split, listing, frame, reviewed_score=4393), "full")
        self.assertIsNone(event_title_phase(split, listing, frame, reviewed_score=4394))
        for extra in (word("4,394", 948, 142), word("购买", 408, 424, .01), word("¥9", 812, 625, .02)):
            self.assertIsNone(event_title_phase(split+[extra], listing, frame, reviewed_score=4393))
        moved = frame.copy()
        moved[133:154,181:312] = 255 - moved[133:154,181:312]
        for pulse in (False, True):
            changed = moved.copy()
            if pulse:
                changed[615:690,980:1240] = (219, 253, 238)
            series = EventSession(Event.TRIAL, ROOT, number_fn=lambda *_:"4,393")
            series.listing, series.detail_stars = listing, []
            ctx = _FakeContext(_FakeController())
            images = iter((frame, frame, changed, frame, frame))
            series.guard = DailyGuard(ctx, lambda _:next(images).copy(), lambda *_:split, lambda _:None, None)
            series.verify()
            series.before_start()
            self.assertEqual([x["at"] for x in series.observations],
                             ["event_detail","event_start_verify","event_start_motion","event_start_verify"])
            self.assertEqual(series.observations[2]["detail"]["plate"], "full")
            self.assertEqual(ctx.tasker.controller.actions, [])

    def test_trial_start_discards_moving_pair_and_requires_a_new_guarded_pair(self):
        frame, words = details()
        listing = self._survey(Event.TRIAL, *selection(Event.TRIAL))[0][1]
        rolling = frame.copy()
        rolling[133:154,181:312] = 255 - rolling[133:154,181:312]
        partial = [dict(w, text="RORA AGIL") if w["text"] == "AURORA AGIL" else w for w in words]
        unchanged = (frame, words)
        motion = (rolling, partial)

        def session(pairs):
            series = EventSession(Event.TRIAL, ROOT)
            series.listing, series.detail_stars = listing, []
            ctx = _FakeContext(_FakeController())
            captures = iter([unchanged, *pairs])
            seen = []
            def capture(_):
                image, labels = next(captures)
                seen.append(labels)
                return image.copy()
            series.guard = DailyGuard(ctx, capture, lambda *_: seen[-1], lambda _: None, None)
            series.verify()
            self.addCleanup(self.assertEqual, ctx.tasker.controller.actions, [])
            return series, seen

        pulse = rolling.copy()
        pulse[615:690,980:1240] = (219, 253, 238)
        for shifted in (motion, (rolling, words), (pulse, partial), (pulse, words)):
            series, seen = session([unchanged, shifted, unchanged, unchanged])
            series.before_start()
            self.assertEqual(len(seen), 5)
            self.assertEqual([x["at"] for x in series.observations],
                             ["event_detail","event_start_verify","event_start_motion","event_start_verify"])
        series, seen = session([unchanged, motion]*4)
        with self.assertRaisesRegex(Halt, "event_start_unstable"):
            series.before_start()
        self.assertEqual(len(seen), 9)

        other = [dict(w, text="OTHER MODEL") if w["text"] == "AURORA AGIL" else w for w in words]
        changed_wallet = rolling.copy()
        changed_wallet[20:44,681:805] = 255
        changed_fuel = rolling.copy()
        changed_fuel[646:679,490:590] = 255
        grey = rolling.copy()
        grey[615:690,980:1240] = 80
        for case, moved, labels in [("model", rolling, other), ("dark", grey, partial),
                                    ("pulse_model", pulse, other),
                                    ("pulse_price", pulse, partial+[word("￥6", 1050, 651, .15)]),
                                    ("pulse_refill", pulse, partial+[word("加油", 1110, 650, .03)]),
                                    ("prompt", rolling, partial+[word("确认消费", 981, 410)]),
                                    ("refill", rolling, partial+[word("加油", 1110, 650, .03)]),
                                    ("balance", changed_wallet, partial), ("fuel", changed_fuel, partial)]:
            with self.subTest(case=case):
                series, seen = session([unchanged, (moved, labels)])
                with self.assertRaises(Halt):
                    series.before_start()
                self.assertEqual(len(seen), 3)

    def _survey(self, event, frame, words, read_number=None):
        series = EventSession(event, ROOT)
        intro_frame, intro_rows = intro(event)
        lobby = read_event_lobby(intro_rows, intro_frame, event)
        return survey_page(Sample(frame, words, 1234, 22345), lobby, series.catalog,
                           read_number or (lambda _: self.fail("unexpected numeric retry")), lambda: None)

    def test_unlock_and_star_up_are_excluded_even_when_ocr_misses_the_ribbon(self):
        f, words = selection(Event.WEEKEND)
        for label in ("解锁", "升 星", "升级", "需钥匙", "锁定", "未拥有", "已可解锁"):
            seen = self._survey(Event.WEEKEND, f, words+[word(label, 509, 208, .02)])
            self.assertEqual((seen[0][0]["reason"], seen[0][1]), ("locked_or_upgrade", None))
        for colour, blocked in (((18, 251, 195), True), ((5, 187, 243), True),
                                ((16, 127, 255), False), ((22, 160, 229), False)):
            f[198:220, 418:601] = colour
            info, card = self._survey(Event.WEEKEND, f, words)[0]
            self.assertEqual(info["reason"], "locked_or_upgrade" if blocked else None)
            self.assertEqual(card is None, blocked)

    def test_dark_fuel_icon_never_selects_and_needs_two_exact_zero_reads_for_empty(self):
        frame, words = selection(Event.TRIAL)
        frame[384:409, 420:493] = 0
        for full, confidence, narrow, expected in (
                ("0/4", .99, "0/4", (0, 4)), ("0/4", .99, "0/5", None), ("0/4", .6, "0/4", None),
                ("0/4", .99, "1/4", None), ("4/4", .99, "4/4", None), ("", .99, "0/4", None)):
            row = words[:-1] + [word(full, 453, 396, confidence)]
            info, car = self._survey(Event.TRIAL, frame, row, lambda _: narrow)[0]
            self.assertIsNone(car)
            self.assertEqual(info["reason"], "no_fuel_indicator")
            self.assertEqual(info["fuel"], expected)

    def test_zero_and_conflicting_fuel_cannot_be_replaced_by_numeric_retry(self):
        f, words = selection(Event.TRIAL)
        for extra, reason in (([word("0/4", 453, 396, .04)], "fuel_unverified"),
                              ([words[-1], word("0/4", 452, 393)], "conflicting_fuel"),
                              ([words[-1], word("3/5", 454, 390)], "conflicting_fuel"),
                              ([words[-1], word("4,388", 501, 245)], "conflicting_score")):
            info, card = self._survey(Event.TRIAL, f, words[:-1]+extra)[0]
            self.assertEqual((info["reason"], card), (reason, None))
        weak = words[:-1]+[word("3/4", 453, 396, .3)]
        info, card = self._survey(Event.TRIAL, f, weak, lambda _: "4/4")[0]
        self.assertEqual((info["reason"], card), ("conflicting_fuel", None))
        _, card = self._survey(Event.TRIAL, f, words[:-1], lambda _: "4/4")[0]
        self.assertEqual(card.fuel, 4)
        detail, rows = details()
        with self.assertRaisesRegex(Halt, "event_fuel_conflict"):
            detail_car(Sample(detail, rows+[word("0/4", 542, 663, .15)], None, None), card, lambda _: "4/4")

    def test_blank_shield_needs_an_independent_complete_card_with_matching_fuel_and_rank(self):
        f, words = selection(Event.TRIAL)
        series = EventSession(Event.TRIAL, ROOT)
        frame, rows = intro(Event.TRIAL)
        lobby = read_event_lobby(rows, frame, Event.TRIAL)
        clean = [w for w in words if w["text"] != "小白"]
        def scan(extra):
            return survey_page(Sample(f, clean+extra, 1234, 22345), lobby, series.catalog,
                               lambda _: None, lambda: None, reread=lambda _: [])
        absent, good = scan([]), scan([word("小白", 341, 405)])
        self.assertEqual((absent[0][0]["reason"], absent[0][1]), ("league_unverified", None))
        self.assertIs(absent[0][0]["shield_missing"], True)
        pool, excluded, states = {}, set(), {}
        _merge_view(pool, excluded, absent, states)
        self.assertFalse(pool)
        _merge_view(pool, excluded, good, states)
        self.assertEqual(list(pool.values()), [good[0][1]])
        _merge_view(pool, excluded, absent, states)
        self.assertFalse(pool)
        with self.assertRaisesRegex(Halt, "event_listing_changed"):
            _merge_view(pool, excluded, [(dict(good[0][0], fuel=(2,4)), good[0][1])], states)
        weak = scan([word("职业", 341, 405, .12)])
        self.assertEqual(weak[0][0]["reason"], "league_unverified")
        _merge_view(pool, excluded, weak, states)
        _merge_view(pool, excluded, good, states)
        self.assertFalse(pool)

    def test_overlap_veto_applies_in_both_directions_for_the_current_survey(self):
        f, words = selection(Event.WEEKEND)
        good = self._survey(Event.WEEKEND, f, words)
        for reason in ("locked_or_upgrade", "conflicting_fuel", "conflicting_score", "higher_league",
                       "no_fuel_indicator", "fuel_unverified", "league_unverified"):
            bad = [({**good[0][0], "reason": reason}, None)]
            for sequence in ((good, bad), (bad, good), (good, bad, good)):
                pool, excluded = {}, set()
                for seen in sequence:
                    _merge_view(pool, excluded, seen)
                self.assertEqual(pool, {})
                self.assertEqual(excluded, {good[0][1].vehicle_id})

    def test_local_change_after_card_read_never_enters_detail(self):
        event = Event.TRIAL
        f, words = selection(event)
        sample = Sample(f, words, 1234, 22345)
        seen = self._survey(event, f, words)
        ctx = _FakeContext(_FakeController())
        series = EventSession(event, ROOT)
        for ys, xs, colour in ((slice(198, 220), slice(418, 601), (18, 251, 195)),
                               (slice(385, 410), slice(420, 486), (0, 0, 0)),
                               (slice(305, 340), slice(520, 600), (0, 0, 0))):
            change = f.copy()
            change[ys, xs] = colour
            series.guard = DailyGuard(ctx, lambda _: change, None, lambda _: None, None)
            with patch.object(series, "_page", return_value=(sample, seen)):
                with self.assertRaisesRegex(Halt, "event_view_changed"):
                    series._inspect(seen[0][1], sample)
            self.assertIs(series.guard.frame, change)
            self.assertEqual(ctx.tasker.controller.actions, [])

    def test_split_loss_can_only_resample_once(self):
        ctx = _FakeContext(_FakeController())
        series = EventSession(Event.TRIAL, ROOT)
        f = np.zeros((720, 1280, 3), np.uint8)
        f[620:680, 942:1172] = (16, 225, 186)
        point = 1052, 651
        rows = [word("你的用时", 300, 630), word("你的排名", 90, 580), word("继续", *point),
                word("评级分：1,106", 250, 580)]
        split = rows + [word("5¥2", 344, 580, .69)]
        series.guard = DailyGuard(ctx, lambda _: f.copy(), lambda *_: split, lambda _: None, None)
        row = dict(result_confirmed=True, lobby=dict(rating=1108))
        self.assertFalse(series.ready_to_continue(row, f, rows, point))
        self.assertTrue(row["event_standings_resampled"])
        with self.assertRaisesRegex(Halt, "event_settlement_changed"):
            series.ready_to_continue(row, f, rows, point)
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_settlement_disabled_repeated_or_fading_button_is_not_an_action(self):
        ctx = _FakeContext(_FakeController())
        series = EventSession(Event.WEEKEND, ROOT)
        f = np.zeros((720, 1280, 3), np.uint8)
        point = 1052, 651
        rows = [word("比赛奖励", 200, 55), word("继续", *point)]
        self.assertIsNone(settlement_button(f, rows, point))
        f[620:680, 942:1172] = (16, 225, 186)
        row = {}
        fresh = f.copy()
        fresh_rows = rows
        series.guard = DailyGuard(ctx, lambda _: fresh.copy(), lambda *_: fresh_rows, lambda _: None, None)
        self.assertTrue(series.ready_to_continue(row, f, rows, point))
        self.assertFalse(series.ready_to_continue(row, f, rows, point))
        self.assertIsNone(settlement_button(f, rows+[word("观看广告", 1072, 550)], point))
        with self.assertRaises(Halt):
            settlement_button(f, rows+[word("购买", 701, 430, .3)], point)
        skip = [rows[0], word("错失机会", *point), word("观看广告", 1072, 550)]
        f[620:680, 942:1172] = 254
        fresh_rows = skip
        self.assertFalse(series.ready_to_continue(row, f, skip, point))
        fresh[:] = f
        self.assertTrue(series.ready_to_continue(row, f, skip, point))
        self.assertFalse(series.ready_to_continue(row, f, skip, point))
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_earned_trade_caption_needs_real_red_t_and_an_unchanged_third_frame(self):
        from ma9_agent import mp_event_rewards as rewards
        series = EventSession(Event.TRIAL, ROOT)
        ctx = _FakeContext(_FakeController())
        for height in (720, 802):
            f = np.zeros((height, 1280, 3), np.uint8)
            dy = (height-720)//2
            point = 1152, height-62
            peak = (188, 233, 255)
            f[:40, :75] = f[100:127, 610:700] = f[-104:-25, 1040:1250] = peak
            rows = [word("恭喜!", 628, 48), word("你获得了这些奖励", 639, 90), word("继续", *point),
                    word("稀有卡牌", 640, 192+dy), word("图纸", 724, 224+dy), word("x1", 716, 249+dy),
                    word("交易价格：", 640, 504+dy), word("20", 640, 528+dy)]
            f[521+dy:536+dy, 620:635] = (83, 0, 255)
            f[523+dy:526+dy, 623:633] = 0
            f[526+dy:534+dy, 627:629] = 0
            proof = dict(start_sent=True, entered=True, race_finished=True, result_confirmed=True,
                         result_evidence=["result_screen", "settlement_ocr"])
            def check(row, labels=rows, last=f):
                frames = iter((f.copy(), last.copy()))
                series.guard = DailyGuard(ctx, lambda _:next(frames), lambda *_:labels, lambda _:None, None)
                return series.ready_to_continue(row, f, labels, point)
            with patch.object(rewards, "_receipt_marks", return_value=True):
                with self.assertRaisesRegex(Halt, "event_settlement_risk"):
                    settlement_button(f, rows, point)
                row = dict(proof)
                self.assertTrue(check(row))
                self.assertFalse(check(row))
                for flag in ("start_sent", "entered", "race_finished", "result_confirmed"):
                    with self.assertRaises(Halt):
                        check(dict(proof, **{flag:False}))
                for danger in ("确认", "价格", "购买", "¥20", "点券", "蓝币", "补油"):
                    with self.assertRaises(Halt):
                        check(dict(proof), rows+[word(danger, 777, 410, .03)])
                missing = f.copy()
                missing[521+dy:536+dy, 620:635] = 0
                with self.assertRaisesRegex(Halt, "event_settlement_changed"):
                    check(dict(proof), last=missing)
                f[:] = missing
                with self.assertRaises(Halt):
                    check(dict(proof))
                self.assertEqual(ctx.tasker.controller.actions, [])

    def test_standings_replay_replaces_wallet_but_not_result_or_button(self):
        ctx = _FakeContext(_FakeController())
        series = EventSession(Event.WEEKEND, ROOT)
        f = np.zeros((720, 1280, 3), np.uint8)
        fresh = f.copy()
        fresh[19:45, 494:994] = 255
        series.guard = DailyGuard(ctx, lambda _: fresh.copy(), None, lambda _: None, None)
        boxes = [(631, 972, 160, 40)]
        series._unchanged(f, boxes, settlement="standings")
        with self.assertRaisesRegex(Halt, "event_screen_changed"):
            series._unchanged(f, boxes)
        for y, x in [(61, 580), (615, 75), (635, 478), (631, 972)]:
            fresh[:] = f
            fresh[y:y+25, x:x+100] = 255
            with self.assertRaisesRegex(Halt, "event_screen_changed"):
                series._unchanged(f, boxes, settlement="standings")
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_guard_reason_creates_real_png_on_windows(self):
        f, _ = details()
        base = self.outputs["stats_path"].parent
        path = base / save_guard_frame(base, 1, "popup:forbidden_purchase", f)
        self.assertNotIn(":", path.name)
        self.assertTrue(path.is_file() and path.stat().st_size > 0)
        np.testing.assert_array_equal(cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1), f)

    def test_first_tier_crest_noise_discards_both_reads_and_cannot_change_amount(self):
        from ma9_agent.viewport import action_layout
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[626:681, 1034:1232] = (0, 201, 255)
        rows = [word(*i) for i in (("小白",110,80),("晋级奖励",310,48),("小白联赛",310,90),
                ("在系列赛中晋级新联赛的奖励",381,155),("蓝币",695,270),("15",640,440),("领取",1120,652))]
        weak = rows+[word("第",110,55,.24)]
        other = [dict(item, text="25") if item["text"]=="15" else item for item in rows]
        ctx = _FakeContext(_FakeController())
        series = EventSession(Event.TRIAL, ROOT)
        def verify(samples):
            pages = iter(samples)
            series.guard = DailyGuard(ctx, lambda _:frame.copy(), lambda *_:next(pages), lambda _:None,None)
            return series._promotion_pair(Sample(frame, rows, None, None), action_layout(frame), prior=-1)

        award, last = verify([weak,rows,rows])
        self.assertEqual((award.amount, last.words), (15,rows))
        for labels in (other, weak+[word("购买",640,400,.01)], rows+[word("¥5",104,57,.02)]):
            with self.assertRaises(Halt):
                verify([weak, labels, labels])
        with self.assertRaises(Halt):
            verify([weak]*5)
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_first_promotion_requires_one_free_card_and_an_exact_receipt(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[626:681, 1034:1232] = (0, 201, 255)
        rows = [word(*r) for r in (("小白", 110, 80), ("晋级奖励", 310, 48), ("小白联赛", 310, 90),
                ("在系列赛中晋级新联赛的奖励", 381, 155), ("蓝币", 695, 270), ("15", 640, 440), ("领取", 1120, 652))]
        get = lambda w: Sample(f, w, None, None)
        self.assertEqual(first_league_reward(get(rows)), (1120, 652))
        for t in ("消耗", "购买", "点券", "蓝币", "确认", "解锁", "补票", "￥1"):
            self.assertIsNone(first_league_reward(get(rows+[word(t, 1100, 614, .1)])))
        with self.assertRaises(Halt):
            verify_receipt(get(rows))
        verify_receipt(get([word(*r) for r in (("你获得了这些奖励", 640, 85), ("蓝币", 710, 240),
                                               ("15", 640, 480), ("继续", 1150, 660))]))
        f[:] = 0
        self.assertIsNone(first_league_reward(get(rows)))

    def test_ranked_intro_needs_distinct_positions_rating_and_points(self):
        f, rows = intro(Event.TRIAL, 40, True)
        for rating, league in (("1,004", "小白"), ("1,051", "菜鸟"), ("1,150", "职业"),
                               ("1,450", "精英"), ("1,756", "大师")):
            lobby = read_event_lobby(rows[:-1]+[word(rating, 175, 301)], f, Event.TRIAL)
            self.assertEqual((lobby.rank_position, lobby.milestone_score, lobby.league), (1240, 40, league))
        self.assertIsNone(read_event_lobby(rows[:-1], f, Event.TRIAL))
        self.assertIsNone(read_event_lobby(rows+[word("1,120", 170, 300)], f, Event.TRIAL))

    def test_shared_mechanic_checkbox(self):
        from ma9_agent.common_popups import classify_common_popup, confirm_popup
        from ma9_agent.mp_interruptions import MatchProbe, Probe
        for label in ("开始", "确定", "继续", "确认"):
            for case in ("empty", "checked", "unchanged", "risk", "stop"):
                frame = np.zeros((720, 1280, 3), np.uint8)
                frame[609:681, 1067:1244] = (10, 245, 180)
                cv2.rectangle(frame, (86, 625), (128, 667), (160, 160, 160), 2)
                frame[639:650, 145:220] = 255
                def mark():
                    cv2.line(frame, (99, 639), (115, 654), (220, 255, 160), 5)
                if case == "checked":
                    mark()
                words = [word("不再提示", 159, 646), word(label, 1157, 647)]
                self.assertIs(MatchProbe().inspect(frame, 0, tutorial=True), Probe.TUTORIAL)
                det = classify_common_popup(words, frame=frame, inspect_loading_overlay=True)
                def tap(_, x, y):
                    if x < 200 and case != "unchanged":
                        mark()
                        if case == "risk":
                            words.append(word("购买", 500, 430))
                        if case == "stop":
                            ctx.tasker.stopping = True
                ctx = _FakeContext(_FakeController(tap))
                failure = confirm_popup(ctx, det, capture_fn=lambda _: frame.copy(),
                                        ocr_fn=lambda *_: words, sleep=lambda _: None)
                actions = ctx.tasker.controller.actions
                ok = case in ("empty", "checked")
                self.assertEqual(failure is None, ok, (label, case, failure))
                self.assertEqual(len(actions), 2 if case == "empty" else 1)
                if ok:
                    self.assertEqual(actions[-1], ("click", 1157, 647))

    def test_loading_paint_cannot_be_a_close_glyph(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[184:233, 860:912] = (40, 40, 237)
        words = [word("VS", 663, 349), word("1圈", 155, 147), word("4,393", 1124, 250)]
        def matches(rows, score):
            return loading_paint(f, rows, (887, 207), score, (123, 135, 224, 161))
        self.assertTrue(matches(words, 4393))
        self.assertFalse(matches(words, 4009))
        self.assertFalse(matches(words[1:], 4393))
        f[205:209, 885:889] = 250
        self.assertFalse(matches(words, 4393))

    def test_loading_wait_requires_all_grid_anchors_and_no_spend_words(self):
        src = ROOT / "captures/多人游戏_赛道加载_神山垭口_坠落.png"
        f = cv2.imdecode(np.frombuffer(src.read_bytes(), np.uint8), 1)
        f[536:559, 738:798] = (235, 111, 35)
        f[184:233, 860:912] = (45, 53, 213)
        rows = [dict(text="3,997", confidence=.99, box=[x, 488, 64, 24]) for x in (74, 380, 684)]
        rows += [word("VS", 663, 349), word("1圈", 155, 147), word("4,393", 1124, 250),
                 word("正在载入比赛……", 1067, 665)]
        d = replace(_interruption(f, rows), reason="forbidden_purchase_close_x", target=(887, 207))
        self.assertFalse(_loading_grid_colour_only(f, rows, d))
        def allowed(words):
            return _loading_grid_colour_only(f, words, d, event_car_score=4393)
        self.assertTrue(allowed(rows))
        for i in range(len(rows)):
            self.assertFalse(allowed(rows[:i] + rows[i+1:]))
        for cue in ("购买", "充值", "确认", "点券", "取消", "蓝币", "¥6", "PAY"):
            self.assertFalse(allowed(rows+[word(cue, 683, 510, .02)]))

    def test_match_cancel_needs_search_evidence_and_no_other_overlay(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        rows = [word("正在搜索玩家", 650, 600), word("取消", 650, 650)]
        det = _interruption(f, rows)
        def wait(words):
            return passive_match_wait(f, words, det, None, {})
        self.assertEqual(wait(rows), "searching_players")
        self.assertIsNone(wait(rows[1:]))
        for cue in ("购买", "广告", "确认", "点券", "登录", "连接错误"):
            self.assertIsNone(wait(rows + [word(cue, 650, 520, .05)]))

    def test_wrapped_track_wait_is_specific_to_verified_event_grid(self):
        f = np.zeros((720, 1280, 3), np.uint8)
        f[36:68, 123:240] = 255
        f[72:153, 123:235] = 255
        f[155:182, 123:190] = (84, 0, 255)
        f[202:242, 841:881] = (45, 53, 213)
        f[536:559, 738:798] = (235, 111, 35)
        rows = [word("1圈", 155, 169), word("VS", 663, 349),
                word("4,009", 1141, 252, .83), word("正在载入比赛……", 1098, 671, .87)]
        rows.extend(dict(text="3,366", confidence=.99, box=[x, 488, 64, 24])
                    for x in (74, 380, 682))
        det = replace(_interruption(f, rows), reason="forbidden_purchase_close_x", target=(861, 222))

        def allows(words=rows, score=4009, popup=det):
            return _loading_grid_colour_only(f, words, popup, event_car_score=score)

        self.assertTrue(allows())
        weak = rows.copy()
        weak[2] = word("4009", 1141, 252, .59)
        self.assertFalse(allows(weak))
        def observed(tokens, score=4009):
            return passive_match_wait(f, tokens, det, lambda _: score, {})
        self.assertEqual(observed(weak), "loading_grid_wait")
        self.assertIsNone(observed(weak, 4008))
        self.assertIsNone(observed(weak, None))
        self.assertIsNone(observed(weak + [word("4008", 1120, 250, .02)]))
        self.assertIsNone(observed(weak + [word("购买", 650, 510, .01)]))
        self.assertIsNone(observed(weak[:2] + weak[3:]))
        mark = dict(text="1", confidence=.06, box=[726, 566, 15, 12])
        self.assertIsNone(observed(rows + [mark]))
        previous = f.copy()
        for x in (55, 359, 663):
            f[568:576, x+40:x+50] = (175, 180, 60)
        self.assertIsNone(observed(rows + [mark]))
        for y, count in ((500, 4), (618, 3)):
            for x in (55, 359, 663, 967)[:count]:
                f[[y-13, y+12], x:x+82] = 255
        self.assertEqual(observed(rows + [mark]), "loading_grid_wait")
        self.assertEqual(observed(rows + [dict(text="8", confidence=.16, box=[724, 563, 17, 20])]),
                         "loading_grid_wait")
        for change in (dict(text="50"), dict(confidence=.8), dict(box=[820, 541, 15, 12])):
            self.assertIsNone(observed(rows + [{**mark, **change}]))
        self.assertIsNone(observed(rows + [mark, word("支付", 800, 500, .01)]))
        self.assertIsNone(observed(rows + [mark, word("1", 850, 550, .01)]))
        self.assertIsNone(observed(rows + [mark], None))
        f[605, 663:745] = 0
        self.assertIsNone(observed(rows + [mark]))
        f[:] = previous
        for i in range(len(rows)):
            self.assertFalse(allows(rows[:i] + rows[i+1:]))
        for cue in ("广告", "支付", "点券", "确认", "连接失败", "其他设备登录", "服务器错误", "重试", "¥6"):
            self.assertFalse(allows(rows + [word(cue, 650, 510, .01)]))
        self.assertFalse(allows(rows + [word("购", 640, 500, .01), word("买", 660, 500, .01)]))
        self.assertFalse(allows(rows + [word("50", 850, 550, .01)]))
        self.assertFalse(allows([word("1圈", 155, 147)] + rows[1:]))
        self.assertFalse(allows(rows[:-1] + [rows[-2]]))
        self.assertFalse(allows(rows + [word("4,008", 1120, 250)]))
        self.assertFalse(allows(score=None))
        self.assertFalse(allows(score=4008))
        self.assertFalse(allows(popup=replace(det, reason="forbidden_purchase_no_safe_dismiss")))
        for key in ("visual_hit", "has_currency_symbol", "right_looks_like_price", "matched_keywords"):
            verdict = replace(det.currency_verdict, evidence={**det.currency_verdict.evidence, key: True})
            self.assertFalse(allows(popup=replace(det, currency_verdict=verdict)))
        f[222, 861] = 255
        self.assertFalse(allows())
        f[222, 861] = (45, 53, 213)
        f[155:182, 123:190] = 0
        self.assertFalse(allows())

    def test_weekend_reentry_requires_verified_head_before_selection(self):
        ctx = _FakeContext(_FakeController())
        series = EventSession(Event.WEEKEND, ROOT)
        f, rows = screen(_make_list_frame(League.BRONZE), ("车辆选择", 161, 100))
        middle = Sample(f, rows, 1234, 22345)
        head = Sample(f.copy(), rows+[word("周末对决", 145, 400)], 1234, 22345)
        head.frame[205:420, 305:690] = 201
        with patch.object(series, "_list_sample", side_effect=[middle, head, head]), patch.object(series, "_slide") as move:
            row = {}
            self.assertIs(series._head(row), head)
            move.assert_called_once_with(middle, -1, rewind=True)
            self.assertEqual(row["event_rewind"], 1)
        with patch.object(series, "_list_sample", return_value=middle), patch.object(series, "_slide") as move:
            with self.assertRaisesRegex(Halt, "event_head_unverified"):
                series._head({})
            self.assertEqual(move.call_count, 1)
        series.guard = DailyGuard(ctx, lambda _: f, lambda *_: rows, lambda _: None, None)
        ctx.tasker.stopping = True
        with self.assertRaisesRegex(Halt, "tasker_stopping"):
            series._head({})
        self.assertEqual(ctx.tasker.controller.actions, [])

    def test_four_cards_with_misaligned_badge(self):
        rows = [word(*r) for r in [("多人", 700, 658), ("经典系列赛", 210, 420), ("对决", 1065, 413),
            ("试驾挑战", 497, 416), ("大师系列赛", 497, 450), ("04天05小时", 497, 90),
            ("无敌滑流", 780, 416), ("周末对决", 786, 226), ("周末系列赛", 782, 450), ("01天05小时", 783, 90)]]
        self.assertEqual(locate_entry(rows, Event.WEEKEND).point, (780, 416))
        ranked = rows + [word("19332", 497, 381), word("9387", 781, 379)]
        self.assertEqual(locate_entry(ranked, Event.TRIAL).point, (497, 416))
        self.assertEqual(locate_entry(ranked, Event.WEEKEND).point, (780, 416))
        self.assertEqual(locate_entry(rows[:6], Event.TRIAL).point, (497, 416))
        for bad in (rows[:6], rows[:-1], rows + [word("未开放", 788, 170)], rows + [rows[7]],
                    [*rows[:7], word("周末对决", 497, 223), *rows[8:]]):
            self.assertIsNone(locate_entry(bad, Event.WEEKEND))

    def test_first_run_and_three_distinct_limits(self):
        for event, limit in [(Event.TRIAL, 6000), (Event.WEEKEND, 3000)]:
            f, rows = intro(event, None)
            self.assertEqual(LIMITS[event], limit)
            self.assertIsNone(read_event_lobby(rows, f, event).milestone_score)
            f[559:588, 315:333] = 255
            f[562:584, 320:329] = 0
            lobby = read_event_lobby(rows, f, event)
            self.assertEqual((lobby.milestone_score, lobby.rank_position, lobby.unranked), (0, None, True))
            self.assertIsNone(read_event_lobby(rows+[word("513", 343, 571)], f, event))
            self.assertIsNone(read_event_lobby(rows, f, Event.WEEKEND if event is Event.TRIAL else Event.TRIAL))
        for points, league, end, legend in [(33999, League.DIAMOND, False, False),
                                            (34000, League.DIAMOND, True, True),
                                            (10, League.LEGEND, False, True)]:
            for rule, expect in (("series_full", end), ("series_full_or_legend", legend)):
                self.assertEqual(check_mp_stop_condition(stop_rule=rule, league=league,
                                                         milestone_score=points)[0], expect)

    def test_positive_start_only(self):
        f, rows = details()
        car = Listing("agil", "Zenvo Aurora Agil", "A", 4393, 4393, 4, 4, (100, 195, 454, 227), True)
        def verify(words, candidate=car):
            return detail_car(Sample(f, words, None, None), candidate, lambda _: None)
        self.assertEqual(verify(rows).fuel, 4)
        for label in ("解锁车辆", "升星", "购买", "职业", "补充燃油", "花费", "开始 25"):
            with self.subTest(label=label):
                try:
                    self.assertIsNone(verify(rows[:-1]+[word(label, 1111, 650)]))
                except Halt:
                    pass
        self.assertIsNone(verify(rows[:-1]))
        self.assertIsNone(verify(rows, replace(car, title="Zenvo Aurora Tur")))
        self.assertIsNone(current_score("521"))
        self.assertEqual(current_score("4,005/4,073"), 4005)

    def replay(self, event, *, initial=0, final=60, cap=True, interrupt=None, live=True, scores=None,
               reveal_frames=0, empty_once=False, cycle_preview=False, placement=None, transition_reads=32,
               return_page=None):
        rewards = list(placement or ())
        fading = 0
        state = {"page": "intro", "reads": 0}
        boards = {"intro": intro(event, initial, initial > 0), "detail": details(),
                  "result": return_page or intro(event, final, True)}
        boards["list"] = selection(event)
        if empty_once:
            f, words = boards["list"]
            f[:48, :58] = 255
            for x, y in ((32, 28), (42, 16), (42, 40)):
                f[y:y+4, x:x+4] = 0
            for w in words:
                if w["text"] == "4/4":
                    w["text"] = "0/4"

        def tap(_, x, y):
            current = state["page"]
            if current == "result" and rewards:
                self.assertIsNot(rewards[0], placement[2])
                rewards.pop(0)
                return
            if empty_once and current == "list" and (x, y) == (40, 30):
                state["page"] = "intro"
                boards["list"] = selection(event)
                return
            self.assertEqual((x, y), (554, 320) if current == "list" else (1110, 650))
            state["page"] = {"intro":"list", "result":"list", "list":"detail", "detail":"sent"}[current]
        ctx = _FakeContext(_FakeController(tap))
        if cycle_preview:
            from types import SimpleNamespace
            from ma9_agent.device_port import StoragePaths
            ctx.storage = StoragePaths.android(ROOT, self.outputs["stats_path"].parent)
            ctx.basic_cycle = SimpleNamespace(preview=True, protected=False)
        def capture(_):
            nonlocal fading
            if state["page"] == "result" and rewards:
                if rewards[0] is placement[2]:
                    fading += 1
                    if fading > transition_reads:
                        rewards.pop(0)
                return rewards[0][0]
            return boards[state["page"]][0]

        def ocr(_, frame, roi):
            nonlocal reveal_frames
            page = state["page"]
            if page == "result" and rewards:
                return rewards[0][1]
            if page == "result" and reveal_frames and roi[2] == 1280:
                reveal_frames -= 1
                return [word("你获得了这些奖励", 640, 90), word("点击任意位置跳过", 640, 660)]
            if page == "detail" and roi[2] == 1280:
                state["reads"] += 1
                if state["reads"] == 3 and interrupt:
                    if interrupt == "stop":
                        ctx.tasker.stopping = True
                    else:
                        return boards[page][1]+[word(interrupt, 1110, 650)]
            return boards[page][1]
        def run(*args):
            self.assertEqual(state["page"], "sent")
            if scores is not None:
                boards["result"] = intro(event, next(scores), True)
            state["page"] = "result"
            return dict(race_started=True, accepted_progress=100, status="finished_race", stop_reason="screen:result")
        def digits(_, frame, roi):
            if state["page"] == "list" and empty_once is True and roi[2:] == (45, 35):
                return next(w["text"] for w in boards["list"][1] if "/" in w["text"])
            return None
        series = EventSession(event, ROOT, stop_at_limit=cap, number_fn=digits)
        cat = RuntimeConfig.load(ROOT).load_race_strategies("all_261")
        rec = TrackRecognizer(cat).recognize_from_lines(["沙漠高速", "长路漫漫"])
        with patch("ma9_agent.mp_runtime.recognize_mp_track_before_race", return_value=rec), \
                patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            out = self._isolated_batches(ctx, ROOT, cat, **self.outputs, series=series, allow_start_race=live, idle_recovery=empty_once,
                repeat=scores is not None, max_rounds=BATCH_SIZE if scores is not None else 1,
                capture_fn=capture, ocr_fn=ocr, race_runner_fn=run,
                emit_gui_log=False, sleep=lambda _: None)
        self.assertNotEqual(out["status"], "runtime_error", out["rounds"][-1])
        return out, ctx.tasker.controller.actions

    def test_first_rating_ignores_late_faded_season_then_collects_token_and_coin_once(self):
        def cards(words, level=255):
            f = np.zeros((720,1280,3),np.uint8)
            f[615:703,1020:1250] = level
            return f, [word(*args) for args in words]

        congrats = [("恭喜!",627,48), ("你获得了这些奖励",639,90), ("继续",1153,658)]
        pages = [
            cards([("比赛奖励",250,64),("总金币",130,570),("5,600",235,578),
                   ("继续",1110,650)], (18,250,195)),
            cards(congrats+[("金币",601,244),("38,888",533,472),("金币",815,244),("288,888",747,472)]),
            cards([("小白联赛",327,68),("赛季完",310,125),("参与更多赛事竞技",250,695),("继续",1132,694)],150),
            cards([("小白",110,80),("晋级奖励",310,48),("小白联赛",310,90),
                   ("在系列赛中晋级新联赛的奖励",381,155),("蓝币",695,270),("15",640,440),("领取",1120,652)],
                  (0,201,255)),
            cards(congrats+[("蓝币",710,240),("15",640,476)]),
            cards(congrats+[("金币",715,241),("18,888",640,476)]),
        ]
        footer = pages[2][0]
        footer[666:,1016:] = 150
        with patch("ma9_agent.mp_event_rewards._receipt_marks",return_value=True):
            out, taps = self.replay(Event.TRIAL, final=64, placement=pages)
        row = out["rounds"][-1]
        self.assertEqual(out["status"], "completed", (taps, row.get("popup_outcome"), row.get("event_guard")))
        self.assertGreater(row["settlement_observations"],30)
        self.assertEqual(row["trial_coins"],18888)
        self.assertTrue(row["post_rating_verified"])
        self.assertEqual(row["event_promotion"],dict(league="小白",blue_tokens=15))
        self.assertEqual(taps[3:],[("click",1110,650), ("click",1153,658), ("click",1120,652),
                                   ("click",1153,658), ("click",1153,658)])
        denied = pages[:2]+[(footer,pages[2][1]+[word("购买",620,250,.05)])]+pages[3:]
        failed, clicks = self.replay(Event.TRIAL, final=64, placement=denied)
        self.assertNotEqual(failed["status"],"completed")
        self.assertEqual(len(clicks),5)

    def test_verified_ranked_preview_can_end_at_the_input_limit_and_requires_matching_balances(self):
        def page(labels, color=255):
            f = np.full((720, 1280, 3), 40, np.uint8)
            f[615:703,1020:1250] = color
            return f, [word(*args) for args in labels]

        preview, labels = page([("菜鸟", 115, 85), ("菜鸟联赛", 328, 68), ("赛季完赛奖励", 319, 124),
                                ("保持该联赛级别以在赛季结束时获得超凡奖励！", 266, 653), ("继续", 1132, 654)])
        preview[241:265, 807:838] = (90, 25, 233)
        preview[249:257, 815:832] = 255
        for x, price in ((532, "88,888"), (748, "388,888")):
            preview[297:426, x-61:x+61] = (239, 143, 30)
            preview[329:390, x-32:x+32] = (20, 197, 242)
            labels += [word("金币", x+58, 276), word(price, x, 442)]
        receipt = [("恭喜!", 627, 48), ("你获得了这些奖励", 639, 90), ("继续", 1153, 658)]
        claim = page([("菜鸟",110,80),("晋级奖励",310,48),("菜鸟联赛",310,90),
                      ("在系列赛中晋级新联赛的奖励",381,155),("蓝币",695,270),
                      ("25",640,440),("领取",1120,652)], (0,201,255))
        pages = [page([("比赛奖励",250,64),("总金币",130,570),("5,600",235,578),
                       ("继续",1110,650)], (18,250,195)),
                 page([("比赛奖励",250,64),("观看广告",1072,550),("错失机会",1110,650)]),
                 page([],40), (preview, labels), claim,
                 page(receipt+[("蓝币",710,240),("25",640,476)]),
                 page(receipt+[("金币",715,241),("18,888",640,476)])]
        def replay(items=pages, coins="46,833+", fade=25):
            hub = intro(Event.TRIAL, 162, True)
            for w in hub[1]:
                w["text"] = {"1,030":"1,057", "1,234+":"1,259+", "22,345+":coins}.get(w["text"], w["text"])
            with patch("ma9_agent.mp_event_rewards._receipt_marks", return_value=True):
                out, actions = self.replay(Event.TRIAL, initial=90, final=162, placement=items,
                                           transition_reads=fade, return_page=hub)
            return out["status"], out["rounds"][-1], actions[3:]

        def checked(fade, observation, allow_skip):
            original = EventSession._await_promotion_receipt
            def capture(session, row, *args, **kw):
                self.assertEqual(row["settlement_observations"], observation)
                self.assertIs(kw.get("allow_skip"), allow_skip)
                return original(session, row, *args, **kw)
            with patch.object(EventSession, "_await_promotion_receipt", autospec=True, side_effect=capture) as receipt:
                result = replay(fade=fade)
            receipt.assert_called_once()
            return result

        early, _, normal = checked(25, 30, True)
        status, row, actions = checked(26, 31, False)
        self.assertEqual(early, "completed")
        self.assertEqual(normal, actions)
        self.assertEqual(status, "completed", (actions, row.get("popup_outcome"), row.get("event_guard")))
        self.assertGreater(row["settlement_observations"], 30)
        self.assertTrue(row["trial_promotion_verified"])
        self.assertTrue(row["post_rating_verified"])
        self.assertEqual(row["trial_coins"], 18888)
        self.assertEqual(actions, [("click",1110,650), ("click",1110,650), ("click",1132,654),
                                   ("click",1120,652), ("click",1153,658), ("click",1153,658)])
        status, failed, taps = replay(coins="46,832+")
        self.assertNotEqual(status, "completed")
        self.assertFalse(failed.get("trial_promotion_verified"))
        self.assertEqual(taps, actions)
        for bad in (pages[1], pages[3], (claim[0],claim[1]+[word("确认",615,385,.01)])):
            status, failed, taps = replay(items=pages[:4]+[bad]+pages[5:])
            self.assertNotEqual(status, "completed")
            self.assertEqual(taps, actions[:3])
        status, failed, taps = replay(fade=33)
        self.assertNotEqual(status, "completed")
        self.assertEqual(taps, actions[:2])

    def test_cycle_preview_runs_last_identity_gate_without_start(self):
        out, actions = self.replay(Event.TRIAL, initial=100, live=False, cycle_preview=True)
        self.assertEqual(out["status"], "dry_run_ready")
        row = out["rounds"][-1]
        self.assertTrue(row["preview_final_verified"])
        self.assertEqual(row["detail_check"], row["final_detail"])
        self.assertFalse(row["start_attempted"])
        self.assertEqual(out["stats"]["start_operations"], 0)
        self.assertEqual(len(actions), 2)

    def test_motion_sampler_only_returns_a_guarded_frame(self):
        series = EventSession(Event.TRIAL, ROOT)
        ctx = _FakeContext(_FakeController())
        f, rows = details()
        for x,y,w in [(174,109,100), (174,133,196)]:
            f[y:y+21,x:x+w] = 254
            f[y+2:y+19,x+2:x+w-2:2] = 0
        rolling = f.copy()
        rolling[133:154,174:190] = 0
        flash = f.copy()
        flash[615:693,978:1241] = (215,245,250)
        frames = iter([rolling,flash,f,f.copy()])
        seen = []
        def ocr(_,frame,roi):
            seen.append(frame)
            return rows
        series.guard = DailyGuard(ctx, lambda _: next(frames), ocr, lambda _: None, None)
        sample, n = series._stable_detail_sample("event_detail")
        self.assertEqual(n,4)
        self.assertEqual(len(seen),1)
        self.assertTrue(np.array_equal(sample.frame,f))
        self.assertFalse(ctx.tasker.controller.actions)
        # A full marquee may need more than 26 samples before it settles.
        frames = iter([rolling] * 36 + [flash, f, f.copy()])
        sample, n = series._stable_detail_sample("event_start_verify")
        self.assertEqual(n, 39)
        self.assertEqual(len(seen), 2)
        self.assertTrue(np.array_equal(sample.frame, f))
        self.assertFalse(ctx.tasker.controller.actions)

    def test_empty_icon_or_single_zero_without_numeric_confirmation_never_retries(self):
        for event in (Event.TRIAL, Event.WEEKEND):
            out, _ = self.replay(event, initial=100, scores=iter([]), empty_once="no-number")
            self.assertEqual(out["status"], "event_no_available_car")
            self.assertFalse(out["rounds"][0].get("list_rechecked"))
            self.assertEqual(out["stats"]["start_operations"], 0)

    def test_wait_for_event_fuel_then_recheck_and_start_once(self):
        for event in (Event.TRIAL, Event.WEEKEND):
            with self.subTest(event=event):
                out, _ = self.replay(event, initial=100, scores=iter([LIMITS[event]]), empty_once=True)
                self.assertEqual(out["status"], "stopped_target_reached", str(out["rounds"][-1])[:500])
                self.assertTrue(out["rounds"][0]["list_rechecked"])
                self.assertEqual(out["stats"]["start_operations"], 1)

    def test_full_before_first_start_reports_wallet_not_incomplete_sampling(self):
        out, actions = self.replay(Event.WEEKEND, initial=3000)
        self.assertIn("未发车，蓝币余额 1,234", out["stats"]["summary_line"])
        self.assertNotIn("采样不全", out["stats"]["summary_line"])
        self.assertEqual(out["status"], "stopped_target_reached")
        self.assertEqual(out["stats"]["blue_tokens_latest"], 1234)
        self.assertFalse(actions)

    def test_first_unranked_race_through_batch_boundary_and_milestone(self):
        goal = LIMITS[Event.TRIAL]
        scores = iter([100 * i for i in range(1, BATCH_SIZE+1)] + [goal + 15])
        out, actions = self.replay(Event.TRIAL, scores=scores)
        self.assertEqual((out["status"], out["workflow_completed"], out["completed_rounds"]),
                         ("stopped_target_reached", BATCH_SIZE + 1, 1))
        self.assertEqual(len(actions), 3 * (BATCH_SIZE + 1))
        row = out["rounds"][-1]
        self.assertFalse(row["lobby"]["unranked"])
        self.assertEqual(row["post_lobby"]["milestone_score"], goal + 15)
        status = json.loads(self.outputs["stats_path"].with_name("mp_status.json").read_bytes())
        self.assertEqual((status["event_name"], status["series_limit"], status["workflow_completed"],
                          status["phase"], status["milestone_score_latest"]),
                         ("试驾挑战", goal, 21, "stopped_target_reached", goal + 15))

    def test_weekend_continuous_ignores_cap_but_never_score_regression(self):
        goal = LIMITS[Event.WEEKEND]
        out, actions = self.replay(Event.WEEKEND, scores=iter([goal, goal+100, 0]), cap=False)
        self.assertEqual(out["status"], "event_score_regressed")
        self.assertEqual((len(actions), out["workflow_completed"]), (9, 2))

    def test_stops_before_input_and_after_confirmed_return(self):
        for event in Event:
            out, taps = self.replay(event, initial=LIMITS[event])
            self.assertEqual((out["status"], taps), ("stopped_target_reached", []))
            out, taps = self.replay(event, final=LIMITS[event])
            self.assertEqual((out["status"], out["completed_rounds"], len(taps)), ("stopped_target_reached", 1, 3))
            out, taps = self.replay(event, initial=LIMITS[event], final=LIMITS[event], cap=False)
            self.assertEqual((out["status"], out["completed_rounds"]), ("completed", 1))

    def test_verified_reveal_skip_preserves_the_opening_window_for_a_late_receipt(self):
        from test_mp_shared_receipts import reveal_sample

        def page(labels, color=255):
            f = np.full((720, 1280, 3), 30, np.uint8)
            f[615:703, 1020:1250] = color
            return f, [word(*args) for args in labels]

        receipt = page([("恭喜!", 628, 50), ("你获得了这些奖励", 639, 90), ("继续", 1153, 658),
                        ("稀有卡牌", 605, 192), ("进口零件", 669, 226), ("x1", 678, 253),
                        ("S", 522, 408), ("升级", 518, 439), ("氮气推进", 558, 464)])
        receipt[0][390:419, 585:625] = (216, 80, 167)
        pages = [page([("比赛奖励", 250, 64), ("总金币", 130, 570), ("继续", 1110, 650)], (18, 250, 195)),
                 page([("比赛奖励", 250, 64), ("观看广告", 1072, 550), ("错失机会", 1110, 650)]),
                 page([], 30), reveal_sample(720), receipt]
        with patch("ma9_agent.mp_event_rewards._receipt_marks", return_value=True):
            series = EventSession(Event.TRIAL, ROOT)
            proof = dict(start_sent=True, entered=True, race_finished=True, result_confirmed=True,
                         result_evidence=["result_screen", "settlement_ocr"])
            control = _FakeController()
            for extra in ("确认购买", "99元", "升级"):
                third = receipt[1]+[word(extra, 682, 513, .1)]
                reads = iter([receipt[1], third])
                series.guard = DailyGuard(_FakeContext(control), lambda _: receipt[0].copy(),
                                          lambda *_: next(reads), lambda _: None, None)
                with self.assertRaisesRegex(Halt, "event_settlement_changed"):
                    series.ready_to_continue(proof, *receipt, (1153, 658))
                self.assertNotIn("event_last_continue", proof)
            self.assertFalse(control.actions)
            out, taps = self.replay(Event.TRIAL, initial=100, final=199, placement=pages, transition_reads=25)
            row = out["rounds"][-1]
            self.assertEqual(out["status"], "completed", row.get("guard_detail"))
            self.assertEqual(row["animation_skips"], 1)
            self.assertTrue(row["series_reward_opening"])
            self.assertGreater(row["settlement_observations"], 30)
            self.assertEqual(taps[3:], [("click", 1110, 650), ("click", 1110, 650),
                                       ("click", 640, 665), ("click", 1153, 658)])
            unsafe = receipt[0], receipt[1]+[word("确认购买", 610, 523, .1)]
            out, denied = self.replay(Event.TRIAL, initial=100, final=199,
                                      placement=pages[:-1]+[unsafe], transition_reads=25)
            self.assertNotEqual(out["status"], "completed")
            self.assertEqual(denied, taps[:-1])

    def test_long_reward_reveal_is_passive_and_bounded(self):
        out, taps = self.replay(Event.TRIAL, reveal_frames=39)
        self.assertEqual((out["status"], len(taps)), ("completed", 3))
        self.assertTrue(out["rounds"][0]["series_reward_opening"])
        trace = out["rounds"][0]["settlement_trace"]
        self.assertGreater(trace["waits"]["opening"], 0)
        self.assertEqual(trace["stage"], "wallet")
        self.assertNotIn("guard_detail", out["rounds"][0])
        out, taps = self.replay(Event.TRIAL, reveal_frames=100)
        self.assertEqual((out["status"], len(taps)), ("settlement_timeout", 3))
        self.assertLessEqual(out["rounds"][0]["settlement_observations"], 56)
        row = out["rounds"][0]
        detail = row["guard_detail"]
        self.assertTrue(detail["result_confirmed"])
        self.assertEqual(detail["cause"], "settlement_timeout")
        self.assertEqual(detail["receipt"], row["settlement_trace"])
        self.assertEqual(detail["receipt"]["polls"], row["settlement_observations"])
        self.assertEqual(detail["receipt"]["last_wait"], "opening")

    def test_login_over_a_finished_race_is_not_a_retry_or_runtime_error(self):
        from ma9_agent.account_conflict import AccountConflictInterruption
        from ma9_agent.settlement_watch import SettlementWindow

        with patch.object(SettlementWindow, "inspect_page", side_effect=AccountConflictInterruption("account_conflict")):
            out, taps = self.replay(Event.TRIAL)
        self.assertEqual((out["status"], len(taps)), ("account_conflict", 3))
        row, = out["rounds"]
        self.assertTrue(row["start_sent"])
        self.assertFalse(row["settled"])
        self.assertFalse(row["returned"])
        self.assertEqual(row["guard_detail"]["cause"], "account_conflict")
        self.assertEqual(row["settlement_trace"]["input_attempts"], 0)

    def test_interrupt_before_start_and_dry_run(self):
        for interrupt in ("stop", "解锁车辆", "门票", "购买", "升星"):
            out, taps = self.replay(Event.TRIAL, interrupt=interrupt)
            self.assertEqual(len(taps), 2, out["rounds"][-1])
            self.assertFalse(out["starts_race"])
            if interrupt == "stop":
                self.assertEqual(out["status"], "stopped")
        out, taps = self.replay(Event.TRIAL, live=False)
        self.assertEqual((out["status"], len(taps)), ("dry_run_ready", 2))

    def test_classic_list_and_intro_back_only_after_two_confirmed_reads(self):
        from ma9_agent.mp_workflows import MilestoneNavigation
        boards = [screen(_make_list_frame(League.BRONZE), ("车辆选择", 160, 110)),
                  screen(np.zeros((720, 1280, 3), np.uint8), ("经典系列赛", 150, 120),
                         ("排行榜", 170, 656), ("里程碑", 420, 656), ("青铜", 100, 310), ("123", 350, 570))]
        for frame, _ in boards:
            frame[:48, :58] = 255
            for x, y in ((32, 28), (42, 16), (42, 40)):
                frame[y:y+4, x:x+4] = 0
        for blue in (1234, 1235):
            ctrl = _FakeController()
            nav = MilestoneNavigation(_FakeContext(ctrl), ROOT)
            nav.guard.capture_fn = lambda _: boards[len(ctrl.actions)][0]
            nav.guard.ocr_fn = lambda *_: boards[len(ctrl.actions)][1]
            nav.guard._sleep = lambda _: None
            item = dict(full=False, score=123, blue=blue)
            if blue == 1234:
                nav.leave(None, item)
                self.assertEqual(ctrl.actions, [("click", 40, 30)] * 2)
            else:
                with self.assertRaises(Halt):
                    nav.leave(None, item)
                self.assertFalse(ctrl.actions)

    def test_back_to_back_weekend_trial_starts(self):
        from ma9_agent import mp_workflows as flow
        from ma9_agent import mp_runtime as runtime

        hub = screen(np.zeros((720, 1280, 3), np.uint8),
                     ("多人", 700, 658), ("经典系列赛", 210, 420), ("对决", 1065, 413),
                     ("试驾挑战", 497, 416), ("大师系列赛", 497, 450), ("01天05小时", 497, 90),
                     ("无敌滑流", 780, 416), ("周末对决", 786, 226), ("周末系列赛", 782, 450),
                     ("01天05小时", 783, 90))
        boards = {"hub": hub}
        page = "hub"
        current = None
        steps = []
        def tap(_, x, y):
            nonlocal page, current
            if page == "hub":
                current = {(780, 416): Event.WEEKEND, (497, 416): Event.TRIAL}[x, y]
                boards.update(intro=intro(current, LIMITS[current]-50, True),
                              list=selection(current), detail=details(),
                              result=intro(current, LIMITS[current], True))
                frame = boards["result"][0]
                frame[:48, :58] = 255
                for a, b in ((32, 28), (42, 16), (42, 40)):
                    frame[b:b+4, a:a+4] = 0
                page = "intro"
            else:
                target, page = {"intro": ((1110, 650), "list"), "list": ((554, 320), "detail"),
                                "detail": ((1110, 650), "sent"), "result": ((40, 30), "hub")}[page]
                self.assertEqual((x, y), target)
            steps.append((current, page))

        ctx = _FakeContext(_FakeController(tap))
        def race(*args):
            nonlocal page
            self.assertEqual(page, "sent")
            page = "result"
            return dict(race_started=True, accepted_progress=100, status="finished_race",
                        stop_reason="screen:result")

        def batches(context, root, catalog, **kw):
            if "series" not in kw:
                self.assertEqual(page, "hub")
                return dict(status="stopped_target_reached", completed_rounds=0, rounds=[{}],
                            stats=dict(start_operations=0, matches_completed=0,
                                       milestone_score_latest=34000, blue_tokens_latest=1234))
            kw["series"].number_fn = lambda *_: None
            out = self._isolated_batches(context, root, catalog, **(self.outputs | kw),
                              capture_fn=runtime.frame_of, ocr_fn=runtime.ocr_roi,
                              race_runner_fn=race, emit_gui_log=False, sleep=lambda _: None)
            self.assertEqual(out["status"], "stopped_target_reached")
            self.assertEqual(out["stats"]["start_operations"], 1)
            self.assertTrue(out["rounds"][-1]["returned"])
            return out

        cat = RuntimeConfig.load(ROOT).load_race_strategies("all_261")
        rec = TrackRecognizer(cat).recognize_from_lines(["沙漠高速", "长路漫漫"])
        with patch.object(runtime, "frame_of", lambda _: boards[page][0]), \
                patch.object(runtime, "ocr_roi", lambda *_: boards[page][1]), \
                patch.object(runtime, "recognize_mp_track_before_race", return_value=rec), \
                patch.object(runtime, "_emit_mp_gui_log"), patch.object(flow, "run_batches", batches), \
                patch("ma9_agent.mp_stats.atomic_json"), patch.object(DailyGuard, "wait", lambda *_: None):
            report = flow.run_all_milestones(ctx, ROOT)
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual([i["completed"] for i in report["events"]], [1, 1, 0])
        self.assertEqual(steps, [(e, p) for e in (Event.WEEKEND, Event.TRIAL)
                                 for p in ("intro", "list", "detail", "sent", "hub")])
