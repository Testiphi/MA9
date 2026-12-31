package com.ma9.host.service

import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.MaintenanceSchedulePolicy as Policy
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.MaintenanceSignal
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Park the one existing worker. No alarm, detached retry, or second queue. */
internal class MaintenanceWait(
    private val store: OverlayConfigStore,
    private val clock: () -> Long = System::currentTimeMillis,
    private val wait: (CountDownLatch, Long) -> Unit = { latch, ms -> latch.await(ms, TimeUnit.MILLISECONDS) },
) {
    @Volatile private var signal: CountDownLatch? = null
    @Volatile var status = ""
        private set
    val sleeping get() = status.isNotEmpty()
    @Volatile private var bufferUntil = 0L
    private val notices = store.filesDir?.let { MaintenanceSignal(it, clock()) }
    @Volatile private var actual = false
    @Volatile private var manualUntil = 0L
    @Volatile private var manualRequested = false
    val manualRunOverrideForEpoch get() = clock() < manualUntil
    val canStartManually get() = sleeping && !actual && Policy.delayMs(clock()) > 0
    private var estimate: String? = null
    private var releasedUntil = 0L
    private var failures = 0
    private var retryAt = 0L

    private fun grant(until: Long) {
        manualUntil = until
        store.manualBypassUntil = until
    }

    // Use the click time, not completion of asynchronous channel / permission checks.
    fun beginQueue(manualStartAt: Long?) {
        val now = clock()
        notices?.currentNotice(now)?.let { notice(it.estimate); return }
        if (readNotice(true) || actual || Policy.delayMs(now) == 0L) return
        val cap = Policy.cutoff(now)
        if (manualStartAt != null && manualStartAt <= now && Policy.delayMs(manualStartAt) > 0 &&
            Policy.cutoff(manualStartAt) == cap) {
            if (store.manualBypassUntil == cap) manualUntil = cap else grant(cap)
        }
    }

    fun wake() = signal?.countDown()

    fun raceFinished() { bufferUntil = Policy.finishBufferUntil(clock()) }

    // Allow the current settlement to finish, but keep the next queue dispatch behind 15:30.
    fun beforeDispatch(notify: (String) -> Unit) {
        val until = bufferUntil
        if (clock() >= until || actual) return
        notify("[周四维护] 本局已结束，不再发车，等待 15:30 停机")
        while (!EmergencyStopBus.isStopping()) {
            val left = until - clock()
            if (left <= 0 || readNotice()) break
            val latch = CountDownLatch(1)
            signal = latch
            wait(latch, minOf(left, 1000L))
            signal = null
        }
    }

    // A user click only wakes the worker. The worker checks for a new notice before releasing input.
    fun startManually(): Boolean {
        if (!canStartManually) return false
        manualRequested = true
        wake()
        return true
    }

    fun notice(hhmm: String? = null) {
        val now = clock()
        if (hhmm != null && Policy.validTime(hhmm) && hhmm > estimate.orEmpty()) estimate = hhmm
        // An extension starts a new high-frequency window, even during a 10-minute backoff.
        if (announcedProbe(now) > now) {
            failures = 0
            retryAt = 0L
        } else if (!actual && !sleeping && now >= Policy.firstProbe(now, store.maintenanceTargetOpenHhmm)) {
            // A live task seeing a late notice already counts as a failed attempt.
            backOff(now)
        }
        actual = true
        manualRequested = false
        grant(0L)
        releasedUntil = 0L
    }

    private fun announcedProbe(now: Long) = estimate?.let { Policy.firstProbe(now, it) } ?: 0L

    private fun backOff(now: Long) {
        retryAt = now + Policy.interval(++failures, store.maintenancePollMinutes) * 60_000L
    }

    private fun readNotice(force: Boolean = false): Boolean {
        val fresh = notices?.poll(clock(), force) ?: return false
        notice(fresh.estimate)
        return true
    }

    // A fresh signal terminates the Python invocation, without stopping the host queue.
    fun interruptTask(): Boolean = actual || readNotice()

    fun taskNotice(result: JSONObject): Boolean {
        readNotice(true)
        if (Policy.serverMaintenance(result)) {
            notice(result.opt("estimated_open_hhmm") as? String
                ?: result.optJSONObject("report")?.opt("estimated_open_hhmm") as? String)
        }
        return actual
    }

    fun preventiveDue(): Boolean {
        val now = clock()
        return now >= releasedUntil && now >= manualUntil && Policy.delayMs(now) > 0
    }

    fun due(racing: Boolean) = !racing && (interruptTask() || preventiveDue())

    // Called only after the queue verifies a connection failure with zero starts and no spend.
    fun connectionLost(): Boolean {
        val now = clock()
        if (manualRunOverrideForEpoch || Policy.delayMs(now) == 0L) return false
        if (releasedUntil > now) {
            releasedUntil = 0
            backOff(now)
        }
        return true
    }

    fun await(racing: Boolean, notify: (String) -> Unit, probe: (Long) -> Boolean): Boolean {
        if (!due(racing) || EmergencyStopBus.isStopping()) return false
        val start = clock()
        val cap = Policy.cutoff(start)
        fun show(value: String) {
            if (status != value) {
                status = value
                notify(value)
            }
        }
        try {
            while (!EmergencyStopBus.isStopping()) {
                val now = clock()
                if (now >= cap) {
                    EmergencyStopBus.triggerStop("维护已到 21:30，停止尝试")
                    return false
                }
                readNotice(manualRequested)
                if (manualRequested && !actual && !EmergencyStopBus.isPaused() && !EmergencyStopBus.isWaitingForInput()) {
                    manualRequested = false
                    grant(cap)
                    return true
                }
                val confirmed = store.maintenanceReconnectConfirmed
                val announced = announcedProbe(now)
                val target = maxOf(Policy.firstProbe(now, store.maintenanceTargetOpenHhmm), announced)
                val next = maxOf(target, retryAt)
                val prefix = if (actual) "[维护停机]" else "[周四维护]"
                if (confirmed && now >= next && !EmergencyStopBus.isPaused() && !EmergencyStopBus.isWaitingForInput()) {
                    show("$prefix 正在尝试进服 · 第 ${failures + 1} 次")
                    if (!store.maintenanceReconnectConfirmed || EmergencyStopBus.isStopping()) continue
                    val home = probe(minOf(cap, now + 45_000L))
                    val ready = !readNotice(true) && home
                    if (!store.maintenanceReconnectConfirmed || EmergencyStopBus.isPaused() ||
                        EmergencyStopBus.isWaitingForInput() || EmergencyStopBus.isStopping()) continue
                    if (ready && clock() < cap) {
                        notices?.clear()
                        estimate = null
                        actual = false
                        failures = 0
                        retryAt = 0
                        releasedUntil = cap
                        return true
                    }
                    if (announcedProbe(now) <= now) backOff(now)
                    continue
                }
                val message = when {
                    !confirmed && actual -> "已识别到游戏停服维护公告 · 点击确认后将在开服时间后自动轮询进服"
                    !confirmed -> "15:30 已主动停机 · 等待确认"
                    next >= cap -> "下次尝试超出时限，21:30 结束"
                    now >= next -> "已暂停，等待恢复"
                    announced > now && announced == next -> "已识别维护公告（预计 $estimate 开服）· 将于 ${Policy.clock(next)} 自动尝试进服"
                    else -> "下次尝试进服 ${Policy.clock(next)}（北京时间）"
                }
                show("$prefix $message")
                val latch = CountDownLatch(1)
                signal = latch
                wait(latch, minOf(2000L, cap - now, if (confirmed && next > now) next - now else Long.MAX_VALUE))
            }
            return false
        } finally {
            status = ""
            manualRequested = false
            signal = null
        }
    }
}
