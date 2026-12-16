"""Synthetic daily-ranking claim screens. No private screen, vehicle or settlement data."""
from dataclasses import replace
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from test_daily_events import IMAGES, paste, row
from ma9_agent import daily_event_claims as claims
from ma9_agent.daily_events import run


def rank_screen(claimed=False, reverse=False, empty=False):
    f = np.zeros((720, 1280, 3), dtype="uint8")
    f[:60] = 130
    paste(f, "ranking", 1023, 184)
    paste(f, "tickets", 1076, 90)
    f[363:507, 88:210] = (8, 175, 139) if claimed else (80, 0, 250)
    w = [row("A级杯", 123, 144), row("排名奖励", 1092, 201), row("3/10+", 1162, 102),
         row("排行榜", 180, 661), row("名次", 374, 645), row("时间", 466, 645),
         row("顶尖排名", 683, 645), row("1,555", 385, 672), row("00:39.765", 537, 672)]
    if not claimed:
        paste(f, "rank_claim", 1024, 634)
        w.append(row("领取", 1093, 663))
    tx, cx = (1027, 697) if reverse else (697, 1027)
    w += [row("150枚", tx+10, 424), row("蓝币", tx, 447)]
    if not empty:
        w += [row("132,000", cx+22, 424), row("金币", cx, 447)]
    return f, w


class TestDailyClaims(unittest.TestCase):
    def setUp(self):
        self.payout = claims.Award("A级杯", "1,555", "00:39.765", 150, 132000, (500, 600), 3)

    def read(self, f, w, claimed=False):
        with patch.object(claims, "_back_arrow", return_value=True), patch(
                "ma9_agent.daily_events.read_balances", return_value=self.payout.balance):
            return claims.ranking(f, w, IMAGES, claimed=claimed)

    def test_timer_or_grey_enter_is_not_a_claim(self):
        f = np.zeros((720, 1280, 3), dtype="uint8")
        f[650:691, 224:415] = (0, 216, 255)
        w = [row("领取", 320, 670)]
        self.assertEqual(claims.claim_tiles(f, w), [(False, 320, 572)])
        f[701:706, 220:422] = (18, 250, 194)
        self.assertEqual(claims.claim_tiles(f, w), [(True, 320, 670)])
        self.assertFalse(claims.claim_tiles(f, w+[row("06小时15分", 158, 152)]))
        f[480:511, 239:355] = (45, 4, 232)
        self.assertFalse(claims.claim_tiles(f, w))
        f[480:511] = 0
        f[650:691] = (200, 200, 200)
        self.assertFalse(claims.claim_tiles(f, w))
        self.assertFalse(claims.claim_tiles(f, [row("进入", 320, 670)]))

    def test_highlighted_rank_both_token_positions(self):
        for reverse in (False, True):
            f, w = rank_screen(reverse=reverse)
            self.assertEqual(self.read(f, w), self.payout)
            self.assertIsNone(self.read(f, w, True))
            f[243:343, 88:210] = (80, 0, 250)
            self.assertIsNone(self.read(f, w))
        f, w = rank_screen(claimed=True)
        self.assertEqual(self.read(f, w, True), self.payout)
        self.assertIsNone(self.read(f, w))

    def test_missing_coin_caption_only_accepted_for_empty_column(self):
        f, w = rank_screen(empty=True)
        self.assertEqual(self.read(f, w), replace(self.payout, coins=0))
        f[408:444, 978:1002] = 200
        self.assertIsNone(self.read(f, w))
        f[408:444, 978:1002] = 0
        self.assertIsNone(self.read(f, w+[row("000", 996, 422, .42)]))

    def test_stale_caption_unknown_charge_and_changed_button_stop(self):
        f, w = rank_screen()
        for line in (row("蓝币", 616, 588), row("确认", 800, 400, .12), row("充值", 122, 160, .03),
                     row("购买", 1150, 665), row("网络异常", 400, 381), row("50", 1089, 665)):
            self.assertIsNone(self.read(f, w+[line]))
        self.assertIsNone(self.read(f, [r for r in w if r["text"] != "顶尖排名"]))
        f[620:699, 970:1210] = 0
        self.assertIsNone(self.read(f, w))

    def test_payout_is_tied_to_same_rank_time_and_both_balances(self):
        after = replace(self.payout, balance=(650, 132600))
        self.assertTrue(claims.verify(self.payout, after))
        self.assertTrue(claims.verify(self.payout, replace(after, tickets=4)))
        for altered in (dict(tickets=2), dict(tickets=5), dict(tokens=99), dict(place="234"),
                        dict(title="D级杯"), dict(time="00:50.007"), dict(balance=(650, 600)),
                        dict(balance=(600, 132600))):
            self.assertFalse(claims.verify(self.payout, replace(after, **altered)))

    def test_prize_must_match_highlighted_amount_and_art(self):
        f = np.zeros((720, 1280, 3), dtype="uint8")
        w = [row("恭喜！", 597, 45), row("你获得了这些奖励", 624, 90), row("蓝币", 334, 243),
             row("金币", 734, 243), row("150", 258, 474), row("132,000", 660, 474),
             row("继续", 1152, 658)]
        s = NS(frame=f, rows=w, text="恭喜！你获得了这些奖励蓝币金币继续", directory=IMAGES,
               match=Mock(return_value=True), button=Mock(return_value=(1152, 658)))
        self.assertIsNone(claims.prize(s, self.payout))
        paste(f, "award_token", 190, 304)
        self.assertEqual(claims.prize(s, self.payout), (1152, 658))
        self.assertIsNone(claims.prize(s, replace(self.payout, tokens=151)))
        self.assertIsNone(claims.prize(s, replace(self.payout, coins=0)))
        w.append(row("购买", 402, 623, .07))
        self.assertIsNone(claims.prize(s, self.payout))

    def test_old_claim_is_an_independent_no_start_no_refill_mode(self):
        from ma9_agent.daily_event_options import daily_event_options
        ctx = NS(get_node_data=Mock(return_value={"attach": {"refill": True}}))
        opts = daily_event_options(ctx, json.dumps(dict(kind="claim", rounds=0)))
        self.assertEqual((opts.mode, opts.rounds, opts.refill, opts.event), ("claim", 0, False, "cups"))
        ctx.get_node_data.assert_not_called()
        for changes in ({"rounds": 1}, {"refill": True}, {"event": "hunt"}, {"event": "D"}):
            with self.assertRaises(RuntimeError):
                run(None, None, None, NS(**{**vars(opts), **changes}))
        for raw in ('{"kind":"claim","rounds":1}', '{"kind":"claim","rounds":false}',
                    '{"kind":"claim","rounds":0,"refill":true}'):
            with self.assertRaises(ValueError):
                daily_event_options(ctx, raw)

    def test_pause_advice_distinguishes_a_prize_from_an_unreadable_goal(self):
        from ma9_agent.player_workflow import _stop_advice
        self.assertIn("不要重复", _stop_advice("旧排名奖励与到账不一致，未继续"))
        self.assertIn("单人奖励", _stop_advice("B级杯 · 第 3 栏 Diablo 的胜场未确认（空） · 帧 100"))
        self.assertIn("保留", _stop_advice("上次活动票扣款待核对，未重复购买"))

    def test_claim_one_aborts_after_wrong_wallet_without_second_claim(self):
        s = NS(args=NS(mode="claim"), racing=False, refill=NS(enabled=False), frame=None, rows=[],
               directory=None, tap=Mock(), read=Mock(), record=Mock(), note=Mock())
        with patch.object(claims, "ranking", return_value=self.payout), \
             patch.object(claims, "prize", return_value=(1153, 661)), \
             patch.object(claims, "stable_rank", return_value=self.payout), \
             self.assertRaisesRegex(RuntimeError, "到账不一致"):
            claims.claim_one(s, self.payout)
        self.assertEqual([c.args[0] for c in s.tap.call_args_list], [1092, 1153])

    def test_repeated_claim_scans_both_edges_without_a_tap(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        session = NS(args=NS(mode="claim"), racing=False, refill=NS(enabled=False),
                     frame=frame, rows=[row("进入", 330, 670)], text="进入",
                     directory=IMAGES, check=Mock(), read=Mock(), tap=Mock(),
                     home_to_gallery=Mock(), safe=Mock(), gallery=Mock(return_value=True),
                     button=Mock(return_value=None), swipe=Mock(), note=Mock())
        with patch("ma9_agent.daily_events.read_balances", return_value=(100, 200)):
            for _ in range(2):
                session.swipe.reset_mock()
                self.assertTrue(claims.collect(session))
                directions = [q.args[0][0] < q.args[1][0] for q in session.swipe.call_args_list]
                self.assertEqual(directions, [True, True, False, False])
                self.assertIn("0 份", session.note.call_args.args[0])
        session.tap.assert_not_called()

    def test_old_reward_starts_in_separate_non_racing_context(self):
        from ma9_agent.daily_events import DailyEvents, Hub
        from pathlib import Path
        import tempfile
        from test_daily_events import CUP, ROOT
        with tempfile.TemporaryDirectory() as path:
            args = NS(event="D", mode="race", rounds=5, refill=True, claim_old=True)
            session = DailyEvents(NS(tasker=NS(stopping=False)), ROOT, Path(path), args)
            session.read = Mock()
            session.resume_refill = Mock()
            session.recover_result = Mock()
            session.navigate = Mock()
            session.record = Mock()
            session.stable_hub = Mock(return_value=Hub("D", 1, 3, (550, 700), CUP))
            session.play_event = Mock(return_value=True)
            with patch("ma9_agent.daily_events.run", return_value=True) as old, \
                    patch("ma9_agent.drive_recovery.DriveSession"):
                self.assertTrue(session.play())
                old.assert_called_once()
                nested = old.call_args.args[-1]
                self.assertEqual((nested.mode, nested.event, nested.rounds, nested.refill),
                                 ("claim", "cups", 0, False))
                self.assertEqual(session.base.balance, (550, 700))
                self.assertEqual(session.remaining, 5)
                self.assertEqual(session.record.call_args.kwargs["strategy_file_sha256"], session.track_digest)
                session.play_event.assert_called_once()

    def test_claim_before_cups_does_not_enable_any_race_or_refill(self):
        from ma9_agent.daily_event_options import daily_event_options
        data = {"每日杯赛_旧奖励": {"attach": {"claim_old": True}}}
        ctx = NS(get_node_data=data.get)
        opts = daily_event_options(ctx, '{"kind":"cup","rounds":0}')
        self.assertFalse(opts.claim_old)
        self.assertFalse(opts.refill)
        opts = daily_event_options(ctx, '{"kind":"cup","rounds":1}')
        self.assertTrue(opts.claim_old)
        self.assertFalse(opts.refill)
        self.assertEqual(opts.rounds, 1)
        self.assertFalse(daily_event_options(ctx, '{"kind":"hunt","rounds":1}').claim_old)
        data["每日杯赛_旧奖励"]["attach"]["claim_old"] = "true"
        with self.assertRaises(ValueError):
            daily_event_options(ctx, '{"kind":"cup","rounds":1}')
        for mode in ("inspect", "preview", "find"):
            with self.assertRaises(RuntimeError):
                run(None, None, None, NS(event="cups", mode=mode, rounds=0, claim_old=True))


if __name__ == "__main__":
    unittest.main()
