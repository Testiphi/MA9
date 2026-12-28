package com.ma9.host.runtime

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class QueueRunPolicyTest {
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
