package com.ma9.host.runtime

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueRunPolicyTest {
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
