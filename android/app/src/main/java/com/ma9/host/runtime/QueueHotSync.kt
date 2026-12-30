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

    // Keep the admitted payload separate from its declining rounds and refill allowance.
    private data class Slot(val source: OverlayConfigStore.QueuedTask, val retry: RaceBatches.Retry? = null) {
        val key get() = taskKey(source)
        val item get() = (retry?.item ?: source).copy(displayName = source.displayName)
        fun rename(title: String) = copy(source = source.copy(displayName = title))
    }

    sealed interface Step {
        data class Run(val index: Int, val task: OverlayConfigStore.QueuedTask, val priorDeadline: Long?) : Step
        data class Wait(val task: OverlayConfigStore.QueuedTask, val readyAtMs: Long, val count: Int) : Step
    }

    private val lock = Object()
    private val completedKeys = LinkedHashSet<String>()
    private var order = initialItems.map(::taskKey)
    private val pending = ArrayDeque(initialItems.map { Slot(it.snapshot()) })
    private val deferredFuel = linkedMapOf<String, Slot>()
    private var active: Slot? = null
    private var started = false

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

    fun deferFuel(batches: RaceBatches, nowMs: Long = System.currentTimeMillis()): Boolean = synchronized(lock) {
        val slot = checkNotNull(active)
        val retry = batches.retry(slot.retry?.emptyStreak ?: 0, nowMs) ?: return false
        check(taskKey(retry.item) == slot.key)
        deferredFuel[slot.key] = slot.copy(retry = retry)
        active = null
        true
    }

    fun poll(nowMs: Long = System.currentTimeMillis(), uptime: Long = System.nanoTime() / 1_000_000L): Step? =
        synchronized(lock) {
            active?.let { completedKeys.add(it.key) }
            active = null
            started = true
            if (pending.isEmpty()) {
                // Take a single snapshot of due slots. A second dry pass goes behind all of them.
                for (key in order) {
                    val slot = deferredFuel[key] ?: continue
                    val retry = checkNotNull(slot.retry)
                    if (uptime >= retry.deadline) completedKeys.add(key)
                    else if (nowMs >= retry.nextFuelReadyAtMs) pending.addLast(slot)
                    else continue
                    deferredFuel.remove(key)
                }
            }
            val next = pending.removeFirstOrNull()
            if (next == null) {
                val first = deferredFuel.values.minByOrNull { it.retry!!.nextFuelReadyAtMs } ?: return null
                return Step.Wait(first.item.snapshot(), first.retry!!.nextFuelReadyAtMs, deferredFuel.size)
            }
            active = next
            val index = completedKeys.size + 1 + order.takeWhile { it != next.key }.count { it in deferredFuel }
            Step.Run(index, next.item.snapshot(), next.retry?.deadline)
        }

    fun takeNext(): Pair<Int, OverlayConfigStore.QueuedTask>? =
        (poll() as? Step.Run)?.let { it.index to it.task }

    fun wake() = synchronized(lock) { lock.notifyAll() }

    fun awaitFuel(readyAtMs: Long) = synchronized(lock) {
        val remaining = readyAtMs - System.currentTimeMillis()
        if (remaining > 0 && pending.isEmpty() && deferredFuel.isNotEmpty() &&
            EmergencyStopBus.currentState() == HostRunState.RUNNING) lock.wait(minOf(remaining, 1000L))
    }

    fun completedCount(): Int = synchronized(lock) { completedKeys.size }

    fun totalCount(): Int = synchronized(lock) {
        completedKeys.size + (if (active != null) 1 else 0) + pending.size + deferredFuel.size
    }

    fun snapshotForReplay(): List<OverlayConfigStore.QueuedTask> = synchronized(lock) {
        (listOfNotNull(active) + pending + deferredFuel.values).map { it.item.snapshot() }
    }

    fun currentDisplayName(): String = synchronized(lock) {
        (active ?: pending.firstOrNull() ?: deferredFuel.values.minByOrNull { it.retry!!.nextFuelReadyAtMs })
            ?.source?.displayName.orEmpty()
    }

    fun syncFromCheckedQueue(checked: List<OverlayConfigStore.QueuedTask>): SyncResult = synchronized(lock) {
        if (!hotSyncEnabled) return SyncResult(false, false, pending.size + deferredFuel.size)
        // Only reserve the first slot during startup. Nothing is running during a fuel wait.
        val current = active ?: pending.firstOrNull()?.takeUnless { started }
        val filtered = mutableListOf<Slot>()
        val waiting = linkedMapOf<String, Slot>()
        val seen = HashSet(completedKeys)
        var titlesChanged = false
        if (current != null) {
            val match = checked.firstOrNull { taskKey(it) == current.key }
            if (match == null) {
                pending.clear()
                deferredFuel.clear()
                return SyncResult(true, true, 0)
            }
            seen.add(current.key)
            titlesChanged = current.source.displayName != match.displayName
            val renamed = current.rename(match.displayName)
            if (active == null) filtered.add(renamed) else active = renamed
        }
        val existing = pending.associateBy { it.key } + deferredFuel
        var skippedPaid = 0
        for (candidate in checked) {
            val key = taskKey(candidate)
            if (key in seen) continue
            val prior = existing[key]
            if (prior != null && signature(prior.source) == signature(candidate)) {
                if (prior.source.displayName != candidate.displayName) titlesChanged = true
                val kept = prior.rename(candidate.displayName)
                if (key in deferredFuel) waiting[key] = kept else filtered.add(kept)
            } else if (isHotInsertAllowed(candidate)) {
                filtered.add(Slot(candidate.snapshot()))
            } else {
                skippedPaid++
                continue
            }
            seen.add(key)
        }
        val changed = filtered.map { signature(it.item) } != pending.map { signature(it.item) } ||
            waiting.keys.toList() != deferredFuel.keys.toList()
        order = checked.map(::taskKey).distinct().filter { it in seen }
        if (changed || titlesChanged) {
            pending.clear()
            pending.addAll(filtered)
            deferredFuel.clear()
            deferredFuel.putAll(waiting)
            lock.notifyAll()
        }
        SyncResult(false, changed, pending.size + deferredFuel.size - (if (!started && current != null) 1 else 0),
            skippedPaid, titlesChanged)
    }
}
