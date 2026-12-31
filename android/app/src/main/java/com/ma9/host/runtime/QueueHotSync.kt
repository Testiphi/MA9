package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject

/**
 * Thread-safe live queue hot-sync coordinator for checked overlay queues.
 *
 * Rules:
 * - Stage edits separately. Only apply them after a verified round or before a new dispatch.
 * - Service queues finish a removed in-flight round before handing off to the remaining slots.
 * - Never hot-inserts unconfirmed paid blue-token ticket refills or single-shot restricted tasks.
 */
internal class QueueHotSync(
    initialItems: List<OverlayConfigStore.QueuedTask>,
    val hotSyncEnabled: Boolean,
    startedAtMs: Long = System.currentTimeMillis(),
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
        data class Run(val index: Int, val task: OverlayConfigStore.QueuedTask, val priorDeadline: Long?,
                       val sinkUntil: Long? = null, val fuelReturn: Boolean = false) : Step
        data class Wait(val task: OverlayConfigStore.QueuedTask, val readyAtMs: Long, val count: Int) : Step
    }

    private val lock = Object()
    private val completedKeys = LinkedHashSet<String>()
    private var order = initialItems.map(::taskKey)
    private val pending = ArrayDeque(initialItems.map { Slot(it.snapshot()) })
    private val deferredFuel = linkedMapOf<String, Slot>()
    private var active: Slot? = null
    private var started = false
    private var revision = initialItems.maxOfOrNull { it.ruleVersion } ?: 0L
    private var retiring = false
    private var staged: OverlayConfigStore.QueuedTask? = null
    private var moveBehind = emptySet<String>()
    private val parked = mutableMapOf<String, Slot>()

    private fun Slot.carry(next: RaceBatches.Retry) =
        copy(retry = next.copy(settled = next.settled + (retry?.settled ?: 0)))

    fun applyBoundary(batches: RaceBatches): Boolean = synchronized(lock) {
        val slot = active ?: return false
        if (retiring) return false
        val next = staged ?: return true
        staged = null
        active = slot.copy(source = next)
        batches.reconfigure(next, slot.retry?.settled ?: 0)
    }

    fun handoffIfReordered(batches: RaceBatches): Boolean = synchronized(lock) {
        val slot = active ?: return false
        if (retiring || moveBehind.isEmpty()) return false
        val index = pending.indexOfLast { it.key in moveBehind }
        moveBehind = emptySet()
        if (index < 0) return false
        pending.add(index + 1, slot.carry(batches.remaining()))
        active = null
        true
    }
    private var gameDay = MaintenanceSchedulePolicy.epochDayAt08Shanghai(startedAtMs)
    private val completedDaily = linkedMapOf<String, Slot>()

    fun dailyDue(nowMs: Long): Boolean = synchronized(lock) {
        MaintenanceSchedulePolicy.epochDayAt08Shanghai(nowMs) > gameDay &&
            (completedDaily.isNotEmpty() || pending.any { MaintenanceSchedulePolicy.daily(it.source) })
    }

    private fun refreshDaily(nowMs: Long, enabled: Boolean) {
        val day = MaintenanceSchedulePolicy.epochDayAt08Shanghai(nowMs)
        if (day <= gameDay) return
        gameDay = day
        if (!enabled) return
        val waiting = pending.filter { MaintenanceSchedulePolicy.daily(it.source) }.associateBy { it.key }
        pending.removeAll { it.key in waiting }
        val reset = order.mapNotNull { key ->
            waiting[key]?.let { return@mapNotNull it }
            val slot = completedDaily[key] ?: return@mapNotNull null
            // Only replay the first win, even when yesterday's loot request was unlimited.
            if (slot.source.taskId != "daily_loot") slot else Slot(slot.source.snapshot().also {
                it.params.put("rounds", 1).remove("custom_rounds")
            })
        }
        completedKeys.removeAll(completedDaily.keys)
        completedDaily.clear()
        pending.addAll(0, reset)
    }

    fun yieldActive(batches: RaceBatches, uptime: Long = System.nanoTime() / 1_000_000L) = synchronized(lock) {
        val slot = checkNotNull(active)
        // Ready vehicles must not starve behind a continuously requeued task.
        takeDue(System.currentTimeMillis(), uptime)
        pending.addLast(slot.carry(batches.remaining()))
        active = null
    }

    fun sinkStillIdle(readySec: Long, nowMs: Long): Boolean = synchronized(lock) {
        pending.isEmpty() && nowMs / 1000 < readySec &&
            deferredFuel.values.minOfOrNull { it.retry!!.nextFuelReadyAtMs / 1000 } == readySec
    }

    companion object {
        fun taskKey(item: OverlayConfigStore.QueuedTask): String = item.taskInstanceId

        fun isHotInsertAllowed(item: OverlayConfigStore.QueuedTask): Boolean {
            if (item.taskId in setOf("garage_scan", "gauntlet", "route_test", "clear_interrupted", "engine_preview", "webhook_test")) {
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
        if (retiring) return false
        val retry = batches.retry(slot.retry?.emptyStreak ?: 0, nowMs) ?: return false
        check(taskKey(retry.item) == slot.key)
        deferredFuel[slot.key] = slot.carry(retry)
        active = null
        true
    }

    private fun takeDue(nowMs: Long, uptime: Long) {
        for (key in order) {
            val slot = deferredFuel[key] ?: continue
            val retry = checkNotNull(slot.retry)
            if (uptime >= retry.deadline) completedKeys.add(key)
            else if (nowMs >= retry.nextFuelReadyAtMs) pending.addLast(slot)
            else continue
            deferredFuel.remove(key)
        }
    }

    fun poll(nowMs: Long = System.currentTimeMillis(), uptime: Long = System.nanoTime() / 1_000_000L,
             dailyReset: Boolean = false): Step? =
        synchronized(lock) {
            active?.let {
                completedKeys.add(it.key)
                if (!retiring && MaintenanceSchedulePolicy.daily(it.source)) completedDaily[it.key] = it.copy(retry = null)
            }
            active = null
            retiring = false
            staged = null
            moveBehind = emptySet()
            started = true
            refreshDaily(nowMs, dailyReset)
            if (pending.isEmpty()) takeDue(nowMs, uptime)
            val next = pending.removeFirstOrNull()
            if (next == null) {
                val first = deferredFuel.values.minByOrNull { it.retry!!.nextFuelReadyAtMs } ?: return null
                return Step.Wait(first.item.snapshot(), first.retry!!.nextFuelReadyAtMs, deferredFuel.size)
            }
            active = next
            val index = completedKeys.size + 1 + order.takeWhile { it != next.key }.count { it in deferredFuel }
            Step.Run(index, next.item.snapshot(), next.retry?.deadline, fuelReturn = (next.retry?.nextFuelReadyAtMs ?: 0) > 0)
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

    fun syncFromCheckedQueue(
        checked: List<OverlayConfigStore.QueuedTask>, finishInFlight: Boolean = false,
    ): SyncResult = synchronized(lock) {
        if (!hotSyncEnabled) return SyncResult(false, false, pending.size + deferredFuel.size)
        // Only reserve the first slot during startup. Nothing is running during a fuel wait.
        val current = active ?: pending.firstOrNull()?.takeUnless { started }
        val filtered = mutableListOf<Slot>()
        val waiting = linkedMapOf<String, Slot>()
        val seen = HashSet(completedKeys)
        var titlesChanged = false
        var edited = false
        if (current != null) {
            val match = checked.firstOrNull { taskKey(it) == current.key }
            if (match == null && !finishInFlight) {
                pending.clear()
                deferredFuel.clear()
                return SyncResult(true, true, 0)
            }
            edited = retiring != (match == null)
            retiring = match == null && active != null
            if (match != null) {
                seen.add(current.key)
                titlesChanged = current.source.displayName != match.displayName
                val prior = staged ?: current.source
                var renamed = current.rename(match.displayName)
                if (prior.taskId == match.taskId && prior.params.opt("mode") == "race" &&
                    match.params.opt("mode") == "race" && prior.params.opt("event") == match.params.opt("event") &&
                    isHotInsertAllowed(current.source) && isHotInsertAllowed(match) && signature(prior) != signature(match)) {
                    val next = match.snapshot().copy(ruleVersion = ++revision)
                    if (active == null) renamed = Slot(next) else staged = next
                    edited = true
                }
                staged = staged?.copy(displayName = match.displayName)
                if (active == null) filtered.add(renamed) else active = renamed
            }
        }
        // A removed or changed daily must never be resurrected with its old options.
        val checkedByKey = checked.associateBy(::taskKey)
        for (key in completedDaily.keys.toList()) {
            val candidate = checkedByKey[key]
            if (candidate != null && MaintenanceSchedulePolicy.daily(candidate) && isHotInsertAllowed(candidate))
                completedDaily[key] = Slot(candidate.snapshot())
            else completedDaily.remove(key)
        }
        val existing = parked + pending.associateBy { it.key } + deferredFuel
        for ((key, slot) in existing) if (slot.retry != null && key !in checkedByKey) parked[key] = slot
        var skippedPaid = 0
        for (candidate in checked) {
            val key = taskKey(candidate)
            if (key in seen) continue
            val prior = existing[key]
            if (prior != null && signature(prior.source) == signature(candidate)) {
                if (prior.source.displayName != candidate.displayName) titlesChanged = true
                val kept = prior.rename(candidate.displayName)
                if ((prior.retry?.nextFuelReadyAtMs ?: 0) > 0 && (key in deferredFuel || key in parked))
                    waiting[key] = kept else filtered.add(kept)
            } else if (isHotInsertAllowed(candidate)) {
                val fresh = candidate.snapshot().copy(ruleVersion = ++revision)
                val retry = prior?.retry
                if (retry == null || fresh.params.opt("mode") != "race") filtered.add(Slot(fresh))
                else {
                    val batches = RaceBatches(fresh, 0, retry.deadline, singleRound = true)
                    if (!batches.reconfigure(fresh, retry.settled)) {
                        parked[key] = prior
                        continue
                    }
                    val adjusted = Slot(fresh, retry.copy(item = batches.remaining().item))
                    if (key in deferredFuel || key in parked && retry.nextFuelReadyAtMs > 0)
                        waiting[key] = adjusted else filtered.add(adjusted)
                }
            } else {
                skippedPaid++
                continue
            }
            parked.remove(key)
            seen.add(key)
        }
        val nextOrder = checked.map(::taskKey).distinct().filter { it in seen }
        if (active != null && nextOrder != order) {
            moveBehind = nextOrder.takeWhile { it != current?.key }.toSet()
        }
        val changed = edited || (active != null && nextOrder != order && moveBehind.isNotEmpty()) ||
            filtered.map { signature(it.item) } != pending.map { signature(it.item) } ||
            waiting.mapValues { signature(it.value.item) } != deferredFuel.mapValues { signature(it.value.item) } ||
            waiting.keys.toList() != deferredFuel.keys.toList()
        order = nextOrder
        if (changed || titlesChanged) {
            pending.clear()
            pending.addAll(filtered)
            deferredFuel.clear()
            deferredFuel.putAll(waiting)
            lock.notifyAll()
        }
        SyncResult(false, changed, pending.size + deferredFuel.size - (if (!started && pending.isNotEmpty()) 1 else 0),
            skippedPaid, titlesChanged)
    }
}
