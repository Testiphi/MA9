package com.ma9.host.runtime

import org.json.JSONArray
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
        val titlesChanged: Boolean = false,
    )

    private val lock = Any()
    private val completedKeys = LinkedHashSet<String>()
    private val pending = ArrayDeque<OverlayConfigStore.QueuedTask>()
    private var active: OverlayConfigStore.QueuedTask? = null
    private var activeIndex: Int = 0

    init {
        for (item in initialItems) {
            pending.addLast(item.snapshot())
        }
    }

    companion object {
        fun taskKey(item: OverlayConfigStore.QueuedTask): String = item.taskInstanceId

        fun isHotInsertAllowed(item: OverlayConfigStore.QueuedTask): Boolean {
            if (item.taskId in setOf("gauntlet", "route_test", "clear_interrupted", "engine_preview", "webhook_test")) {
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

        // Ignore only top-level presentation settings. Unknown task options and every
        // field inside ticket_refill must still participate in the approval check.
        private val presentationKeys = setOf(
            "overlay_panel_alpha", "panel_alpha", "overlay_alpha", "overlay_opacity", "overlay_enabled",
            "info_mode", "dock_mode", "run_collapse_mode", "overlay_ui_dock_mode",
            "overlay_ui_run_collapse_mode", "overlay_ui_theme_mode", "overlay_ui_log_filter",
        )

        // Object key order is immaterial, but array order (e.g. car_order) is significant.
        private fun valueSignature(value: Any): Any = when (value) {
            is JSONObject -> value.keys().asSequence().associateWith { valueSignature(value.get(it)) }
            is JSONArray -> List(value.length()) { valueSignature(value.get(it)) }
            else -> value
        }

        private fun signature(item: OverlayConfigStore.QueuedTask) = Triple(
            taskKey(item), item.taskId,
            item.params.keys().asSequence().filterNot { it in presentationKeys }
                .associateWith { valueSignature(item.params.get(it)) },
        )
    }

    fun takeNext(): Pair<Int, OverlayConfigStore.QueuedTask>? = synchronized(lock) {
        active?.let { completedKeys.add(taskKey(it)) }
        val next = if (pending.isEmpty()) null else pending.removeFirst()
        active = next
        if (next == null) {
            null
        } else {
            activeIndex += 1
            activeIndex to next.snapshot()
        }
    }

    fun totalCount(): Int = synchronized(lock) {
        completedKeys.size + (if (active != null) 1 else 0) + pending.size
    }

    fun snapshotForReplay(): List<OverlayConfigStore.QueuedTask> = synchronized(lock) {
        val out = mutableListOf<OverlayConfigStore.QueuedTask>()
        active?.let { out.add(it.snapshot()) }
        for (item in pending) out.add(item.snapshot())
        out
    }

    fun currentDisplayName(): String = synchronized(lock) {
        (active ?: pending.firstOrNull())?.displayName.orEmpty()
    }

    fun syncFromCheckedQueue(checked: List<OverlayConfigStore.QueuedTask>): SyncResult = synchronized(lock) {
        if (!hotSyncEnabled) {
            return SyncResult(stopCurrent = false, changed = false, remainingCount = pending.size)
        }
        // First slot is reserved while the worker prepares capture, before takeNext().
        val current = active ?: pending.firstOrNull() ?: return SyncResult(false, false, 0)
        val currentKey = taskKey(current)
        val match = checked.firstOrNull { taskKey(it) == currentKey }
        if (match == null) {
            pending.clear()
            return SyncResult(stopCurrent = true, changed = true, remainingCount = 0)
        }
        val renamed = if (current.displayName == match.displayName) current else current.copy(displayName = match.displayName)
        val filtered = mutableListOf<OverlayConfigStore.QueuedTask>()
        if (active == null) filtered.add(renamed) else active = renamed
        val seen = HashSet<String>(completedKeys).apply { add(currentKey) }
        val existing = pending.associateBy(::taskKey)
        var skippedPaid = 0
        for (candidate in checked) {
            val key = taskKey(candidate)
            if (key in seen) continue
            if (!isHotInsertAllowed(candidate)) {
                // Reordering or renaming an already admitted restricted item must neither
                // drop it nor confer its approval on a changed payload.
                val prior = existing[key]
                if (prior != null && signature(prior) == signature(candidate)) {
                    seen.add(key)
                    filtered.add(prior.copy(displayName = candidate.displayName))
                    continue
                }
                skippedPaid += 1
                continue
            }
            seen.add(key)
            filtered.add(candidate.snapshot())
        }
        val changed = filtered.map(::signature) != pending.map(::signature)
        val titlesChanged = renamed !== current || pending.zip(filtered).any { (old, new) ->
            old.taskInstanceId == new.taskInstanceId && old.displayName != new.displayName
        }
        if (changed || titlesChanged) {
            pending.clear()
            for (item in filtered) pending.addLast(item)
        }
        SyncResult(false, changed, pending.size - (if (active == null) 1 else 0), skippedPaid, titlesChanged)
    }
}
