"""Gauntlet spending, cancellation and receipt regressions. Synthetic frames only."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gauntlet_replay import DailyReplay, Scene, confirm, inspect_three, lobby, opponents, profile, word
from ma9_agent.gauntlet_daily_fsm import GauntletDailyMode, GauntletDailyPolicy

PAID = (1075, 141)
CONFIRM = (636, 528)
OLD_CLOSE = (1089, 223)


def paid_flow():
    return inspect_three() + [opponents(), confirm(), confirm(),
                              opponents(coins=8975000), lobby(coins=8975000)]


def chest(text, *, pos=271, count=1, challenge=False, extra=(), **kwargs):
    rows = [word(text, (pos-24, 644, 48, 18)), *extra]
    return (opponents if challenge else lobby)(gloves=count, tickets=0, rows=rows, **kwargs)


def claim_flow(*, challenge=False):
    pos = 439 if challenge else 271
    return [chest(text, challenge=challenge, pos=pos)
            for text in ("可领取", "可领取", "已领取", "已领取", "已领取")]


class DailyGuardTest(unittest.TestCase):
    def test_challenge_history_requires_tabs_arrow_and_lobby_receipt(self):
        def paint(frame):
            frame[:48, :58] = 255
            for x,y in ((32,28), (42,16), (42,40)):
                frame[y:y+4, x:x+4] = 0
        rows = [word("挑战日志"), word("我的挑战", (332,169,104,30)),
                word("被对手挑战", (869,168,128,31)), word("GP")]
        log = Scene(rows, paint=paint)
        for second in (Scene(rows), Scene(rows[1:], paint=paint), opponents(),
                       Scene(rows+[word("购买", confidence=.2)], paint=paint)):
            ui = DailyReplay([log, second])
            self.assertEqual(ui.run().status, "stop_safety_blocked")
            self.assertFalse(ui.clicks)
        ui = DailyReplay([log, log, lobby()])
        self.assertEqual(ui.run().status, "stop_no_tickets")
        self.assertEqual(ui.clicks, [(38, 30)])
        ui = DailyReplay([log, log, log])
        self.assertEqual(ui.run().stop_reason, "history_return_unverified")
        self.assertEqual(ui.clicks, [(38, 30)])

    def assert_trigger(self, ui, result, folder):
        self.assertFalse(ui.leaks)
        self.assertNotIn(OLD_CLOSE, ui.clicks)
        case = Path(folder) / result.guard["case"]
        self.assertEqual(json.loads((case / "report.json").read_bytes()), result.guard)
        data = np.frombuffer((case / "frame.png").read_bytes(), np.uint8)
        np.testing.assert_array_equal(cv2.imdecode(data, 1), ui.current)
        json.dumps(result.to_dict())

    def test_direct_refresh_never_taps_confirmation_after_debit(self):
        after = opponents("刷新 50,000 金币", coins=8975000)
        for receipt, ok in ((after, True), (opponents(coins=8975000), False)):
            ui = DailyReplay(inspect_three() + [opponents(), receipt, after, lobby(coins=8975000)])
            result = ui.run()
            self.assertEqual(ui.clicks[6:], [PAID])
            self.assertEqual(result.coin_refreshes_used, int(ok))
            self.assertEqual(result.status, "stop_no_tickets" if ok else "stop_safety_blocked")

    def test_new_board_with_unreadable_coin_counter_only_waits_for_receipt(self):
        def board(tag, balance):
            return opponents(coins=balance, rows=[word(tag+str(i), (x-60,330,120,26))
                                                  for i,x in enumerate((192,597,1001))])
        old = board("old", 9000000)
        new = board("new", 8975000)
        for fresh, ok in ((new, True), (old, False), (confirm(), False), (confirm(token=True), False),
                          (board("new", 8950000), False), (board("new", None), False)):
            ui = DailyReplay(inspect_three(old) + [old, board("new", None), fresh, new,
                                                   lobby(coins=8975000)])
            result = ui.run()
            self.assertEqual(result.coin_refreshes_used, int(ok))
            self.assertEqual(ui.clicks[6:], [PAID])
            self.assertEqual(result.status, "stop_no_tickets" if ok else "stop_safety_blocked")

    def test_shared_ticket_slash_is_only_a_constraint_on_two_fresh_reads(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from ma9_agent.gauntlet_guard import DailyGuard
        frame = np.zeros((720,1280,3), np.uint8)
        rows = [word("挑战1") for _ in range(3)] + [word("3/22", (160,645,62,23))]
        first, second = word("5/", (497,139,36,25)), word("/5", (523,139,33,25), .88)
        for left, right, expected in (("5/5","5/5",True), ("4/5","4/5",False), ("5/5","4/5",False)):
            ocr = Mock(side_effect=[rows+[second, first], [word(left)], [word(right)]])
            io = DailyGuard(SimpleNamespace(tasker=SimpleNamespace(stopping=False)),None,ocr,None,None)
            seen = io.read("observe",frame=frame)
            reads = [r["text"] for r in seen.words if r.get("source") == "two_scale_ticket"]
            self.assertEqual(reads, ["5/5"] if expected else [])
            if not expected:
                self.assertIn(first,seen.words)
                self.assertIn(second,seen.words)
        for bad in (dict(first,confidence=.7), dict(first,text="6/"), dict(first,box=[477,139,36,25])):
            ocr = Mock(return_value=rows+[bad,second])
            io = DailyGuard(SimpleNamespace(tasker=SimpleNamespace(stopping=False)),None,ocr,None,None)
            self.assertIn(bad, io.read("observe",frame=frame).words)
            ocr.assert_called_once()

    def test_weak_opponent_clock_requires_matching_zoomed_seconds(self):
        from unittest.mock import Mock
        from ma9_agent.gauntlet_guard import DailyGuard
        frame = np.zeros((720,1280,3), np.uint8)
        clock = word("00:35.416",(310,365,72,14),.921)
        rows = [word(t) for t in ("00:47.443","00:31.293","00:26.189","01:14.269")]+[clock]
        high = [word("00:36.416")]
        io = Mock()
        io.ocr_fn.side_effect = [high, high]
        after = DailyGuard.opponent_clocks(io,frame,rows)
        self.assertEqual(after[-1]["text"], "00:36.416")
        self.assertEqual(after[-1]["original_text"], clock["text"])
        self.assertEqual(after[:-1],rows[:-1])
        for bad in ([],high+high,[word("00:37.416")],[word("00:36.417")],
                    [word("00:36.416", confidence=.96)],[word("01:36.416")]):
            io.ocr_fn.side_effect = [high,bad]
            self.assertIs(DailyGuard.opponent_clocks(io,frame,rows), rows)
        io.ocr_fn.reset_mock()
        for other in (rows[1:],rows[:-1]+[dict(clock,confidence=.99)],rows[:-1]+[dict(clock,box=[310,265,72,14])]):
            self.assertIs(DailyGuard.opponent_clocks(io,frame,other),other)
        io.ocr_fn.assert_not_called()

    def test_coin_separator_recheck_cannot_change_digits_or_quotes(self):
        from unittest.mock import Mock
        from ma9_agent.gauntlet_guard import DailyGuard
        rows = [word("选择对手"), word("立即刷新"), word("200000", (1070,130,110,22))]
        rows += [word("挑战1") for _ in range(3)]
        rows += [word("14.345,678+", (861,18,128,19))]
        frame = np.zeros((720,1280,3), np.uint8)
        io = Mock()
        high = [word("14,345,678+")]
        for bad in ([], [word("14,345,678+", confidence=.8)], [word("14,545,678+")],
                    high+high, [word("14.345,678+")]):
            io.ocr_fn.side_effect = [high, bad]
            self.assertIs(DailyGuard.opponent_coin_balance(io, frame, rows), rows)
        io.ocr_fn.side_effect = [high, high]
        after = DailyGuard.opponent_coin_balance(io, frame, rows)
        self.assertEqual(after[:-1], rows[:-1])
        self.assertEqual(after[-1]["text"], "14,345,678+")
        io.ocr_fn.side_effect = [[word("345,678+")], [word("345,678+")]]
        shorter = rows[:-1]+[dict(rows[-1],text="345.678+")]
        self.assertEqual(DailyGuard.opponent_coin_balance(io,frame,shorter)[-1]["text"], "345,678+")
        io.ocr_fn.reset_mock()
        for other in (rows+[word("确认支付")], rows+[rows[-1]], rows[:-1],
                      rows[:-1]+[word("14.345,678+", (1070,130,110,22))]):
            self.assertIs(DailyGuard.opponent_coin_balance(io,frame,other), other)
        io.ocr_fn.assert_not_called()

    def test_paid_refresh_confirmed_only_after_verified_debit(self):
        ui = DailyReplay(paid_flow())
        result = ui.run()
        self.assertEqual(result.status, "stop_no_tickets", result.to_dict())
        self.assertEqual(ui.clicks[-2:], [PAID, CONFIRM])
        self.assertEqual(len(ui.clicks), 8)  # Three profiles and their verified X buttons
        self.assertEqual(result.coin_refreshes_used, 1)
        self.assertFalse(result.blue_token_refresh_blocked)
        self.assertEqual(result.history[6]["receipt"], "refresh_verified")
        self.assertEqual(result.blue_tokens_baseline, 32919)
        self.assertEqual(result.blue_tokens_latest, 32919)
        self.assertEqual(result.blue_token_readings, ui.captures)
        self.assertIsNone(result.guard)

    def test_free_refresh_never_inherits_a_confirmation(self):
        free = opponents("免费刷新")
        for after, ok in [(opponents(), True), (confirm(), False), (free, False),
                          (confirm(token=True), False), (opponents(coins=8900000), False)]:
            with self.subTest(ok=ok):
                ui = DailyReplay(inspect_three(free) + [free, after, lobby()])
                result = ui.run()
                self.assertEqual(result.status, "stop_no_tickets" if ok else "stop_safety_blocked")
                self.assertEqual(ui.clicks[6:], [PAID])
                self.assertEqual(result.coin_refreshes_used, 0)

    def test_blue_in_either_confirmation_stops_on_trigger_frame_without_close(self):
        for n in (11, 12):
            for modal in (confirm(token=True), confirm("使用 50 蓝币刷新对手"), confirm("消费 50 点券")):
                with self.subTest(n=n), TemporaryDirectory() as folder:
                    seq = paid_flow()
                    seq[n] = modal
                    ui = DailyReplay(seq)
                    result = ui.run(evidence_dir=folder)
                    self.assertEqual(result.status, "stop_safety_blocked")
                    self.assertTrue(result.blue_token_refresh_blocked)
                    self.assertEqual(ui.captures, n + 1)
                    self.assertEqual(ui.clicks[6:], [PAID])
                    self.assertEqual(result.coin_refreshes_used, 0)
                    self.assert_trigger(ui, result, folder)

    def test_coin_confirmation_requires_unambiguous_price_and_stable_live_control(self):
        for modal in [confirm("是否消耗 25,000 金币购买礼包"), confirm("确认刷新"),
                      confirm("刷新 25000"), confirm("消耗 30,000 金币刷新对手"),
                      confirm("消耗 250,000 金币刷新对手"), confirm("免费刷新"),
                      confirm(label="购买"), confirm(label="取消"), confirm(x=682), confirm(lit=False),
                      confirm(blue=None), confirm(icon=False), confirm(coins=8999999),
                      confirm(extra=[word("确认", (606, 519, 80, 25))]),
                      confirm(extra=[word("支付", confidence=.27)]),
                      confirm(extra=[word("网络连接失败")]), Scene([]), opponents()]:
            with self.subTest(rows=modal.rows):
                seq = paid_flow()
                seq[12] = modal
                ui = DailyReplay(seq)
                result = ui.run()
                self.assertIn(result.status, ("stop_safety_blocked", "stop_handoff_critical"))
                self.assertEqual(ui.captures, 13)
                self.assertEqual(ui.clicks[6:], [PAID])
                self.assertEqual(result.coin_refreshes_used, 0)

    def test_button_cannot_open_if_readings_change_or_baseline_missing(self):
        def blue(frame):
            frame[126:156, 1010:1050] = (235, 124, 18)
        for index, scene in [
            (9, opponents("刷新 50")), (9, opponents("刷新 0000+")),
            (9, opponents("刷新 25,000")), (9, opponents(blue=None)),
            (9, opponents(coins=20000)), (9, opponents(icon=False)),
            (10, opponents("刷新 35,000 金币")), (10, opponents(paint=blue)),
            (10, opponents(tickets=0)), (10, opponents(gloves=1)),
            (10, opponents("免费刷新")), (10, opponents(blue=None)),
            (10, opponents(rows=[word("确认支付", confidence=.15)])),
        ]:
            with self.subTest(index=index, rows=scene.rows):
                seq = paid_flow()
                seq[index] = scene
                ui = DailyReplay(seq)
                result = ui.run()
                self.assertEqual(result.status, "stop_safety_blocked")
                self.assertEqual(ui.captures, index + 1)
                self.assertEqual(len(ui.clicks), 6)
                self.assertEqual(result.coin_refreshes_used, 0)

    def test_policy_budget_is_only_committed_after_return(self):
        for kw in [dict(allow_coin_refresh=False), dict(allow_coin_refresh="false"),
                   dict(max_coin_refresh_cost=24000), dict(daily_coin_refresh_limit=0)]:
            with self.subTest(kw=kw):
                policy = GauntletDailyPolicy(mode=GauntletDailyMode.SANDBAG_DAILY, **kw)
                ui = DailyReplay(paid_flow())
                result = ui.run(policy=policy)
                self.assertEqual(result.status, "stop_dry_run_ready")
                self.assertEqual(len(ui.clicks), 6)
                self.assertEqual(result.coin_refreshes_used, 0)
        for after in [opponents(), lobby(), opponents(coins=8900000), opponents(blue=None),
                      confirm(), Scene([word("确认")])]:
            with self.subTest(rows=after.rows):
                seq = paid_flow()
                seq[13] = after
                ui = DailyReplay(seq)
                result = ui.run()
                self.assertEqual(result.status, "stop_safety_blocked")
                self.assertEqual(ui.captures, 14)
                self.assertEqual(ui.clicks[-1], CONFIRM)
                self.assertEqual(result.coin_refreshes_used, 0)
                self.assertNotIn("receipt", result.history[6])

    def test_blue_drop_preempts_all_further_work_including_receipt(self):
        for index in (1, 9, 10, 11, 12, 13, 14):
            with self.subTest(index=index), TemporaryDirectory() as folder:
                seq = paid_flow()
                seq[index].blue = 32918
                ui = DailyReplay(seq)
                result = ui.run(evidence_dir=folder)
                self.assertEqual(result.stop_reason, "blue_tokens_decreased")
                self.assertEqual(result.guard["blue_tokens_decrease"], [32919, 32918])
                self.assertEqual(result.blue_tokens_latest, 32918)
                self.assertEqual(ui.captures, index + 1)
                self.assertEqual(result.coin_refreshes_used, int(index > 13))
                self.assertEqual(ui.clicks.count(CONFIRM), int(index > 12))
                self.assert_trigger(ui, result, folder)
        ui = DailyReplay([Scene([]), Scene([], blue=33000), lobby(blue=32999)])
        self.assertEqual(ui.run().stop_reason, "blue_tokens_decreased")
        self.assertFalse(ui.clicks)

    def test_chests_require_two_same_tier_receipts_on_the_original_page(self):
        for challenge in (True, False):
            ui = DailyReplay(claim_flow(challenge=challenge))
            result = ui.run()
            self.assertEqual(result.status, "stop_no_tickets")
            self.assertEqual(result.claimed_chest_tiers, [1])
            self.assertEqual(ui.clicks, [(439 if challenge else 271, 653)])
            self.assertEqual(result.history[0]["receipt"], "claim_verified")
        ui = DailyReplay([chest("已领")] * 3)
        result = ui.run()
        self.assertEqual(result.claimed_chest_tiers, [1])
        self.assertFalse(ui.clicks)
        self.assertEqual(result.history[0]["receipt"], "already_claimed")

    def test_no_chest_claim_on_changed_state_or_generic_reward(self):
        for index, scene in [
            (0, chest("")), (0, chest("购买")), (1, chest("已领取")), (1, chest("领取", count=5)),
            (2, chest("领取")), (2, chest("已领取", pos=360)), (2, chest("已领取", challenge=True)),
            (2, Scene([word("恭喜获得奖励")])), (2, chest("已领取", blue=30000)),
            (3, chest("已领取", extra=[word("购买门票")])), (3, chest("领取")),
        ]:
            with self.subTest(index=index), TemporaryDirectory() as folder:
                seq = claim_flow()
                seq[index] = scene
                ui = DailyReplay(seq)
                result = ui.run(evidence_dir=folder)
                self.assertEqual(result.status, "stop_safety_blocked")
                self.assertEqual(result.claimed_chest_tiers, [])
                self.assertEqual(ui.captures, index + 1)
                self.assertEqual(len(ui.clicks), int(index >= 2))
                self.assert_trigger(ui, result, folder)

    def test_controller_failure_stops_before_next_sample(self):
        for seq, index in [(paid_flow(), 1), (paid_flow(), 2), (paid_flow(), 7), (paid_flow(), 8),
                           (claim_flow(), 1)]:
            ui = DailyReplay(seq)
            ui.fail_at = index
            result = ui.run()
            self.assertEqual(result.status, "stop_click_failed")
            self.assertEqual(len(ui.clicks), index)
            self.assertFalse(result.claimed_chest_tiers)
            self.assertEqual(result.coin_refreshes_used, 0)
            self.assertEqual(ui.events[-1], "click")

    def test_stop_at_every_controller_boundary_including_waits(self):
        for scenes in (paid_flow(), claim_flow(), [Scene([]), lobby()]):
            normal = DailyReplay(scenes)
            self.assertEqual(normal.run().status, "stop_no_tickets")
            for index in range(1, len(normal.events) + 1):
                with self.subTest(cutoff=index):
                    ui = DailyReplay(scenes)
                    ui.stop_at = index
                    result = ui.run()
                    self.assertEqual(result.status, "stopped")
                    self.assertEqual(ui.events, normal.events[:index])
                    self.assertFalse(ui.leaks)
                    self.assertIsNone(result.guard)

    def test_opponent_close_requires_same_visible_cross_and_safe_return(self):
        for index, bad in [(1, opponents()), (1, Scene(profile().rows)), (2, profile(1120)),
                           (3, profile()), (3, Scene([word("确认消耗蓝币")]))]:
            seq = paid_flow()
            seq[index] = bad
            ui = DailyReplay(seq)
            result = ui.run()
            self.assertEqual(result.status, "stop_safety_blocked")
            self.assertEqual(len(ui.clicks), 1 if index < 3 else 2)
            self.assertEqual(ui.captures, index + 1)

    def test_evidence_failure_does_not_erase_protection_reason(self):
        with TemporaryDirectory() as folder:
            existing = Path(folder) / "existing"
            existing.write_bytes(b"keep")
            ui = DailyReplay([Scene([word("确认购买")])])
            result = ui.run(evidence_dir=existing)
            self.assertEqual(result.status, "stop_safety_blocked")
            self.assertIn("write_error", result.guard)
            self.assertEqual(existing.read_bytes(), b"keep")
            self.assertFalse(ui.clicks)

    def test_observe_only_never_dismisses_a_popup(self):
        for rows in ([word("确认购买"), word("取消")], [word("网络连接失败")],
                     [word("操作提示"), word("确定")]):
            ui = DailyReplay([Scene(rows)] * 4)
            ui.run(policy=GauntletDailyPolicy())
            self.assertEqual(ui.clicks, [])
        ui = DailyReplay([opponents()])
        self.assertEqual(ui.run(policy=GauntletDailyPolicy(mode="observe_only")).status,
                         "stop_dry_run_ready")
        self.assertEqual(ui.clicks, [])

    def test_conflicting_balance_and_untrusted_capture_never_authorize_input(self):
        for scene, reason in [(opponents(rows=[word("31,200+", (701, 16, 87, 25))]),
                               "blue_tokens_conflicting"), (opponents(rows=[word("充值", confidence=.3)]),
                               "spend_or_refill_prompt")]:
            ui = DailyReplay([scene])
            self.assertEqual(ui.run().stop_reason, reason)
            self.assertFalse(ui.clicks)
        ui = DailyReplay([Scene([])])
        ui.capture = lambda _ctx: np.zeros((900, 1600, 3), np.uint8)
        self.assertEqual(ui.run().stop_reason, "invalid_frame")
        self.assertFalse(ui.events)
