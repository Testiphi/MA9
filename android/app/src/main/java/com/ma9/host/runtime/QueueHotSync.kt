package com.ma9.host.runtime

import org.json.JSONObject

/**
 * Thread-safe live queue hot-sync coordinator for checked overlay queues.
 *
 * Rules:
 * - Updates ONLY subsequent pending tasks (never mutates the currently executing task).
 * - Triggers a stop ONLY when the currently executing task is removed from the checked queue.
 * - Never hot-inserts unconfirmed paid blue-token ticket refills or single-shot restricted tasks.
 */
internal class QueueHotSync(
    initialItems: List<OverlayConfigStore.QueuedTask>,
    val hotSyncEnabled: Boolean,
) {
    data class SyncResult(
        val stopCurrent: Boolean,
        val changed: Boolean,
        val remainingCount: Int,
        val skippedPaid: Int = 0,
    )

    private val lock = Any()
    private val completedKeys = LinkedHashSet<String>()
    private val pending = ArrayDeque<OverlayConfigStore.QueuedTask>()
    private var active: OverlayConfigStore.QueuedTask? = null
    private var activeIndex: Int = 0

    init {
        for (item in initialItems) {
            pending.addLast(copyTask(item))
        }
    }

    companion object {
        fun taskKey(item: OverlayConfigStore.QueuedTask): String = when (item.taskId) {
            "multiplayer", "daily_events", "season_events", "gauntlet" ->
                "${item.taskId}:${item.params.optString("event")}"
            else -> item.taskId
        }

        fun isHotInsertAllowed(item: OverlayConfigStore.QueuedTask): Boolean {
            if (item.taskId in setOf("gauntlet", "clear_interrupted", "engine_preview", "webhook_test")) {
                return false
            }
            if (item.params.opt("event") == "rank_rewards" || item.params.opt("mode") == "settle") {
                return false
            }
            val refill = item.params.optJSONObject("ticket_refill")
            if (refill != null && refill.optString("mode") == "blue") {
                return false
            }
            return true
        }

        private fun copyTask(item: OverlayConfigStore.QueuedTask): OverlayConfigStore.QueuedTask =
            OverlayConfigStore.QueuedTask(item.taskId, JSONObject(item.params.toString()))

        private fun signature(items: List<OverlayConfigStore.QueuedTask>): List<Pair<String, String>> =
            items.map { taskKey(it) to it.params.toString() }
    }

    fun takeNext(): Pair<Int, OverlayConfigStore.QueuedTask>? = synchronized(lock) {
        active?.let { completedKeys.add(taskKey(it)) }
        val next = if (pending.isEmpty()) null else pending.removeFirst()
        active = next
        if (next == null) {
            null
        } else {
            activeIndex += 1
            activeIndex to copyTask(next)
        }
    }

    fun totalCount(): Int = synchronized(lock) {
        completedKeys.size + (if (active != null) 1 else 0) + pending.size
    }

    fun snapshotForReplay(): List<OverlayConfigStore.QueuedTask> = synchronized(lock) {
        val out = mutableListOf<OverlayConfigStore.QueuedTask>()
        active?.let { out.add(copyTask(it)) }
        for (item in pending) out.add(copyTask(item))
        out
    }

    fun syncFromCheckedQueue(checked: List<OverlayConfigStore.QueuedTask>): SyncResult = synchronized(lock) {
        if (!hotSyncEnabled) {
            return SyncResult(stopCurrent = false, changed = false, remainingCount = pending.size)
        }
        val current = active ?: return SyncResult(stopCurrent = false, changed = false, remainingCount = pending.size)
        val currentKey = taskKey(current)
        val checkedKeys = checked.map { taskKey(it) }.toSet()
        if (currentKey !in checkedKeys) {
            pending.clear()
            return SyncResult(stopCurrent = true, changed = true, remainingCount = 0)
        }
        val filtered = mutableListOf<OverlayConfigStore.QueuedTask>()
        val seen = HashSet<String>(completedKeys).apply { add(currentKey) }
        var skippedPaid = 0
        for (candidate in checked) {
            val key = taskKey(candidate)
            if (key in seen) continue
            if (!isHotInsertAllowed(candidate)) {
                skippedPaid += 1
                continue
            }
            seen.add(key)
            filtered.add(copyTask(candidate))
        }
        val changed = signature(filtered) != signature(pending.toList())
        if (changed) {
            pending.clear()
            for (item in filtered) pending.addLast(item)
        }
        SyncResult(stopCurrent = false, changed = changed, remainingCount = pending.size, skippedPaid = skippedPaid)
    }
}
