"""No device. Exercise clipped detail reads and cumulative task income."""
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from ma9_agent.mp_detail_match import clipped_rating_retry
from ma9_agent.mp_stats import CoinRun, MPSessionStats
from ma9_agent.mp_workflows import BATCH_SIZE, run_batches


def score(text, confidence=.99):
    return dict(text=text, confidence=confidence, box=[980,125,47,30])


class ScoreRetryTest(TestCase):
    def setUp(self):
        self.frame = np.zeros((720,1280,3), np.uint8)
        detail = dict(fuel_cur=4, fuel_max=4, touchdrive_on=True)
        self.sel = dict(card=dict(rating=4709), performance=dict(rating=4709,max_rank=4709),
                        detail=detail)
        self.evidence = dict(detail,rating=709,title_match=True,play_button_text=None)

    def test_only_matching_dual_reads_may_request_fresh_frames(self):
        for full in (4709,3827,1592):
            short = full % 1000
            self.sel["card"]["rating"] = full
            self.sel["performance"].update(rating=full,max_rank=full)
            read = Mock(side_effect=[[score(f"{full:,}")],[score(str(full))]])
            self.assertTrue(clipped_rating_retry(self.frame,[score(str(short))],self.sel,
                                                 dict(self.evidence,rating=short),read))
            self.assertEqual(read.call_count,2)
            self.assertEqual([c.args[0].shape[0] for c in read.call_args_list],[94,141])

    def test_conflicts_are_terminal(self):
        words = [score("709")]
        for change in (dict(rating=708), dict(title_match=False), dict(fuel_cur=3),
                       dict(blocked_reason="refill"), dict(play_button_text="购买"),dict(touchdrive_on=False)):
            self.assertFalse(clipped_rating_retry(self.frame,words,self.sel,dict(self.evidence,**change),None))
        for extra in (score("4,709"),score("充值",.1)):
            self.assertFalse(clipped_rating_retry(self.frame,words+[extra],self.sel,self.evidence,None))
        for second in ([],[score("709")],[score("3,709")],[score("4,709",.7)],
                       [score("4,709/5,000")],[score("710/4,709")],[score("4,709"),score("709")]):
            read = Mock(side_effect=[[score("4,709")],second])
            self.assertFalse(clipped_rating_retry(self.frame,words,self.sel,self.evidence,read))


class CoinRunTest(TestCase):
    def test_includes_navigation_and_waits_without_adding_settlement_twice(self):
        scope = CoinRun(started=100,earned=2000)
        stats = MPSessionStats(coin_run=scope,coins_start=20000,coins_latest=21000,
                               coins_earned_settlement=1000,started_at=1000)
        with patch("ma9_agent.mp_stats.time.monotonic",return_value=400), \
             patch("ma9_agent.mp_stats.time.time",return_value=1050):
            snap = stats.to_dict()
            self.assertEqual(snap["coins_earned"],1000)
            self.assertEqual(snap["workflow_coins_earned"],3000)
            self.assertEqual(snap["coins_per_hour"],36000)
            self.assertIn("任务累计金币 +3,000 (36,000/h)",snap["summary_line"])
            self.assertIn("00:05:00",snap["summary_line"])
            self.assertEqual(snap["batch_coins_per_hour"],72000)
        with patch("ma9_agent.mp_stats.time.monotonic",return_value=700):
            self.assertEqual(stats.coins_per_hour,18000)

    def test_workflow_rollover_and_new_task(self):
        scope = CoinRun(started=10)
        context = Mock()
        context.tasker.stopping = False
        first = dict(status="completed",completed_rounds=BATCH_SIZE,stats=dict(coins_earned=30420))
        last = dict(status="rating_changed",completed_rounds=1,stats=dict(coins_earned=10920))
        with patch("ma9_agent.mp_runtime.run_mp_repeatable_loop",side_effect=[first,last]) as loop, \
             patch("ma9_agent.mp_workflows.complete_batch",return_value=True), \
             patch("ma9_agent.mp_runtime._emit_mp_gui_log"):
            run_batches(context,None,None,repeat=True,max_rounds=BATCH_SIZE,
                        allow_start_race=True,coin_run=scope)
        batches = [c.kwargs["coin_run"] for c in loop.call_args_list]
        self.assertEqual([(b.started,b.earned) for b in batches],[(10,0),(10,30420)])
        self.assertEqual(scope.earned,41340)
        self.assertEqual(CoinRun().earned,0)
