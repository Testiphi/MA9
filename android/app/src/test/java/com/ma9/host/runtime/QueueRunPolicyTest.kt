package com.ma9.host.runtime

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueRunPolicyTest {
    private fun proof(n: Int, session: String = "a") = JSONObject()
        .put("session", session).put("terminal", "round_limit")
        .put("starts_sent", n).put("rounds_settled", n).put("race_in_flight", false)

    @Test fun inspectionNeverDispatchesSavedLiveLimits() {
        val cfg = OverlayConfigStore(OverlayConfigStorePolicyTest.InMemorySharedPreferences())
        cfg.dailyLootRounds = 999
        cfg.lootBudgetMinutes = 33
        cfg.dailyLootMode = "inspect"
        val inspect = cfg.buildParamsFor("daily_loot")
        assertEquals(1, inspect.getInt("rounds"))
        assertEquals(0, inspect.getInt("budget_minutes"))
        cfg.dailyLootMode = "race"
        assertEquals(999, cfg.buildParamsFor("daily_loot").getInt("rounds"))
        assertEquals(33, cfg.buildParamsFor("daily_loot").getInt("budget_minutes"))
    }

    @Test fun lootKeepsRequestedRoundsUnlessPaced() {
        val cfg = OverlayConfigStore(OverlayConfigStorePolicyTest.InMemorySharedPreferences())
        cfg.dailyLootMode = "race"
        cfg.dailyLootRounds = 999
        cfg.lootBudgetMinutes = 17
        assertEquals(17, cfg.buildParamsFor("daily_loot").getInt("budget_minutes"))
        cfg.lootBudgetMinutes = 0
        for (rounds in listOf(21, 50, 999)) {
            cfg.dailyLootRounds = rounds
            val task = OverlayConfigStore.QueuedTask("daily_loot", cfg.buildParamsFor("daily_loot"))
            val batches = RaceBatches(task, 0)
            assertFalse(batches.split)
            assertEquals(rounds, batches.next().params.getInt("rounds"))
            assertFalse(batches.more(proof(rounds)))
            assertEquals(rounds, batches.completed)
            val paced = RaceBatches(task, 1)
            assertEquals(1, paced.next().params.getInt("rounds"))
            assertFalse(RaceBatches(task, 1).more(proof(0)))
            assertFalse(RaceBatches(task, 1).more(proof(1).put("race_in_flight", true)))
            repeat(rounds - 1) { assertTrue(paced.more(proof(1, "batch$it"))) }
            assertFalse(paced.more(proof(1)))
            assertEquals(rounds, paced.completed)
        }
        val ledger = LootRunLedger(9999) { _, _, _ -> }
        assertTrue(ledger.confirmed("test", 9999, 5000, 0))
        assertFalse(ledger.confirmed("test", 10000, 5000, 0))
    }

    @Test fun customRoundsReachBatchAndSettlement() {
        val params = JSONObject().put("mode", "race").put("rounds", -1).put("custom_rounds", 1500)
        val task = OverlayConfigStore.QueuedTask("daily_events", params)
        val batches = RaceBatches(task, 0)
        assertEquals(1500, batches.next().params.getInt("custom_rounds"))
        assertFalse(batches.more(proof(1500)))
        assertEquals(1500, batches.completed)
        val ledger = LootRunLedger(1500) { _, _, _ -> }
        assertTrue(ledger.confirmed("test", 1500, 5000, 0))
        assertFalse(ledger.confirmed("test", 1501, 5000, 0))
        assertFalse(LootRunLedger(10000) { _, _, _ -> }.confirmed("test", 1, 5000, 0))
    }

    @Test fun pacingKeepsOnePaidAllowanceAcrossBatches() {
        val cfg = OverlayConfigStore(OverlayConfigStorePolicyTest.InMemorySharedPreferences())
        val id = "daily_events"
        cfg.selectRaceEvent(id, "C")
        cfg.selectRaceMode(id, "race", true)
        cfg.selectTicketRefill(id, "C", 2)
        cfg.selectRaceRounds(id, 7)
        val task = OverlayConfigStore.QueuedTask(id, cfg.buildParamsFor(id))
        val plan = RaceBatches(task, 15)
        repeat(2) {
            val p = plan.next().params
            assertEquals(1, p.getInt("rounds"))
            assertFalse(p.has("custom_rounds"))
            assertEquals(2 - it, TicketRefillPolicy.request(id, p)!!.limit)
            assertTrue(plan.more(proof(1, "batch$it").put("ticket_refill", JSONObject().put("paid_used", 1))))
        }
        assertFalse(TicketRefillPolicy.request(id, plan.next().params)!!.paid)
        assertEquals(2, TicketRefillPolicy.request(id, task.params)!!.limit)
    }

    @Test fun deadlineAndGauntletBatchBoundaries() {
        val p = JSONObject().put("mode", "race").put("event", "ranked").put("rounds", 7)
        val task = OverlayConfigStore.QueuedTask("gauntlet", p)
        val batches = RaceBatches(task, 0)
        assertEquals("5", batches.next().params.getString("run_limit"))
        assertTrue(batches.more(JSONObject().put("session", "rank").put("completed_challenges", 5)
            .put("phase", "stop_daily_done")))
        assertEquals(2, batches.next().params.getInt("rounds"))
        var clock = 0L
        p.put("budget_minutes", 3)
        val timed = RaceBatches(task, 0) { clock }
        assertEquals(1, timed.next().params.getInt("rounds"))
        clock = 180000L
        assertTrue(timed.expired())
        assertFalse(timed.more(JSONObject().put("session", "r").put("completed_challenges", 1)
            .put("phase", "stop_daily_done")))
    }

    @Test fun staleCaptureWinsOverStackAndGenericStopReason() {
        val hint = "屏幕画面暂停后未及时刷新，请直接点击重新开始继续运行"
        val stack = "[MA9] 安全停机：capture_stale\n at com.ma9.host.PythonBridge.run(Unknown Source:63)"
        assertEquals(hint, QueueRunPolicy.displaySummary(stack))
        assertEquals(hint, QueueRunPolicy.stopHint("capture_stale"))
        assertEquals(hint, QueueRunPolicy.stopHint("failed", stack, true))
        assertEquals(hint, QueueRunPolicy.stopHint("fault", cause = "capture_stale"))
    }

    @Test fun technicalFailuresNeverReachStatusOrStopSummary() {
        assertEquals("任务已完成", QueueRunPolicy.displaySummary("completed"))
        assertEquals("已跳过此项任务", QueueRunPolicy.displaySummary("skipped"))
        val safe = QueueRunPolicy.stopHint("fault")
        for (trace in listOf("Traceback (most recent call last)", "File /data/user/a.py:27",
            "java.lang.IllegalStateException", "at Q0.p.run(Unknown Source:47)", "失败\n    raise ValueError()")) {
            assertEquals(safe, QueueRunPolicy.displaySummary("任务异常：$trace"))
            assertEquals(safe, QueueRunPolicy.stopHint("failed", "任务异常：$trace"))
        }
    }

    @Test fun chineseReportsKeepCarAndTrackIdentifiers() {
        val summary = "多人上已完成 7 局，车辆 car_ktm_xbow\n赛道 san_francisco_02"
        assertEquals(summary, QueueRunPolicy.displaySummary(summary))
        assertEquals(summary, QueueRunPolicy.stopHint("finished", summary))
        assertEquals("fallback", QueueRunPolicy.displaySummary("status_unknown", "fallback"))
        assertEquals("fallback", QueueRunPolicy.displaySummary("$summary：IllegalStateException", "fallback"))
    }

    @Test fun verifiedRacesAndSkipsRestoreReplayAcrossTheQueue() {
        val policy = QueueRunPolicy()
        for (task in listOf("multiplayer", "daily_events", "season_events", "gauntlet", "daily_loot")) {
            for (status in listOf("completed", "skipped")) {
                policy.begin(task, "race")
                assertFalse(policy.canReplay)
                assertTrue(policy.accept(task, task, true, status, 0, false, if (status == "completed") 3 else 0))
                assertTrue(policy.canReplay)
            }
        }
        policy.begin("daily_events", "race")
        assertFalse(policy.accept("daily_events", "daily_events", false, "completed", 0, false, 1))
        assertFalse(policy.canReplay)
    }

    @Test fun onlyPaidRefillsAndTimedDefenseRequireFreshConfirmation() {
        val free = TicketRefillPolicy.Request("daily_events", "hunt", 0)
        assertTrue(QueueRunPolicy.canReuseRequests(emptyList(), null))
        assertTrue(QueueRunPolicy.canReuseRequests(listOf(free), null))
        for (n in listOf(1, 99, -1)) assertFalse(QueueRunPolicy.canReuseRequests(listOf(free, free.copy(limit = n)), null))
        val prepare = GauntletDefensePolicy.Request(GauntletDefensePolicy.PREPARE)
        val hold = GauntletDefensePolicy.Request(GauntletDefensePolicy.HOLD, "23:44:00")
        assertTrue(QueueRunPolicy.canReuseRequests(emptyList(), prepare))
        assertFalse(QueueRunPolicy.canReuseRequests(emptyList(), hold))
    }
    @Test fun skipJoinRemovesOnlyTrailingFullStopsFromSubtaskSummary() {
        assertEquals("已核对。燃油不足，跳过本车", QueueRunPolicy.displaySummary("已核对。燃油不足。，跳过本车"))
        assertEquals("未开放，跳过", QueueRunPolicy.displaySummary("未开放。 ，跳过"))
        assertEquals("已完成。", QueueRunPolicy.displaySummary("已完成。"))
        assertEquals("已跳过，继续", QueueRunPolicy.displaySummary("已跳过，继续"))
    }

    @Test fun stopHintsIdentifyTheNextSafeStepWithoutChangingReplayPolicy() {
        val policy = QueueRunPolicy()
        policy.begin("multiplayer", "race")
        assertTrue("弹窗" in QueueRunPolicy.stopHint("unknown_page"))
        assertTrue("弹窗" in QueueRunPolicy.stopHint("safety_stopped", cause = "unknown_page"))
        assertTrue("无障碍" in QueueRunPolicy.stopHint("input_channel_disconnected", accessibility = true))
        assertTrue("省电" in QueueRunPolicy.stopHint("accessibility_interrupted"))
        assertTrue("触控" in QueueRunPolicy.stopHint("input_channel_timeout"))
        assertTrue("选择" in QueueRunPolicy.stopHint("channel_not_selected"))
        assertTrue("横屏" in QueueRunPolicy.stopHint("not_landscape"))
        assertTrue("核对" in QueueRunPolicy.stopHint("completed", "已完成", unverified = true))
        assertTrue("核对" in QueueRunPolicy.stopHint("fault", "任务返回信息不完整或状态异常"))
        assertEquals("燃油不足，请稍后再试", QueueRunPolicy.stopHint("exhausted", "燃油不足，请稍后再试"))
        assertFalse(policy.canReplay)
    }

    private var now = 120L
    private val window = QueueRunPolicy.ConflictWindow { now }

    private fun effective(queue: QueueRunPolicy, key: String = "immediate"): String {
        val params = JSONObject().put("account_conflict_policy", key).put("max_conflict_reconnects", 5)
        queue.configureConflict(params)
        assertEquals(1, params.getInt("max_conflict_reconnects"))
        return params.getString("account_conflict_policy")
    }

    @Test fun oneImmediateAttemptServesTheQueueAndReopeningDoesNotResetTenMinutes() {
        val queue = QueueRunPolicy(window)
        assertEquals("immediate", effective(queue))
        queue.begin("free_rewards", "claim")
        assertTrue(queue.accept("free_rewards", "free_rewards", true, "completed", 1, false, 0))
        assertEquals("stop", effective(queue))
        now += 599_999
        assertEquals("stop", effective(QueueRunPolicy(window)))
        now += 1
        assertEquals("stop", effective(queue))
        assertEquals("immediate", effective(QueueRunPolicy(window)))
        assertFalse(queue.accept("daily_events", "daily_events", true, "completed", 1, false, 1))
    }

    @Test fun secondDetectionInOneTaskEndsTheQueueWithoutAnotherInput() {
        val queue = QueueRunPolicy(window)
        assertEquals("immediate", effective(queue))
        assertFalse(queue.accept("daily_events", "daily_events", true, "completed", 2, false, 1))
        assertEquals("stop", effective(QueueRunPolicy(window)))
    }

    @Test fun ordinaryNavigationFailureDoesNotSpendAnAccountAttempt() {
        val queue = QueueRunPolicy(window)
        effective(queue)
        assertFalse(queue.accept("daily_events", "daily_events", false, "safety_stopped", 0, false, 0))
        assertFalse(queue.reconnectUsed)
        assertEquals("immediate", effective(QueueRunPolicy(window)))
        assertEquals("30m", effective(QueueRunPolicy(window), "30m"))
        assertEquals("stop", effective(QueueRunPolicy(window), "stop"))
    }

    @Test fun serverErrorRetryLeavesConflictWindowIntactUntilTrueConflict() {
        val queue = QueueRunPolicy(window)
        assertEquals("immediate", effective(queue))
        assertTrue(queue.accept("multiplayer", "multiplayer", true, "skipped", 0, false, 0))
        assertFalse(queue.reconnectUsed)
        assertEquals("immediate", effective(QueueRunPolicy(window)))
        // Real conflict then blocks queue re-entry within 10 minutes
        assertTrue(queue.accept("multiplayer", "multiplayer", true, "completed", 1, false, 1))
        assertTrue(queue.reconnectUsed)
        assertEquals("stop", effective(QueueRunPolicy(window)))
    }
}
