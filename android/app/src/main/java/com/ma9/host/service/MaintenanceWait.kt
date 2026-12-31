package com.ma9.host.service

import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.MaintenanceSchedulePolicy as Policy
import com.ma9.host.runtime.OverlayConfigStore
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
    private var releasedUntil = 0L
    private var failures = 0
    private var retryAt = 0L

    fun wake() = signal?.countDown()

    fun raceFinished() { bufferUntil = Policy.finishBufferUntil(clock()) }

    // Allow the current settlement to finish, but keep the next queue dispatch behind 15:30.
    fun beforeDispatch(notify: (String) -> Unit) {
        val until = bufferUntil
        if (clock() >= until) return
        notify("[周四维护] 本局已结束，不再发车，等待 15:30 停机")
        while (!EmergencyStopBus.isStopping()) {
            val left = until - clock()
            if (left <= 0) break
            val latch = CountDownLatch(1)
            signal = latch
            wait(latch, minOf(left, 1000L))
            signal = null
        }
    }

    fun due(racing: Boolean): Boolean {
        val now = clock()
        return !racing && now >= releasedUntil && Policy.delayMs(now) > 0
    }

    // Called only after the queue verifies a connection failure with zero starts and no spend.
    fun connectionLost(): Boolean {
        val now = clock()
        if (Policy.delayMs(now) == 0L) return false
        if (releasedUntil > now) {
            releasedUntil = 0
            retryAt = now + Policy.interval(++failures, store.maintenancePollMinutes) * 60_000L
        }
        return true
    }

    fun await(racing: Boolean, notify: (String) -> Unit, probe: (Long) -> Boolean): Boolean {
        if (!due(racing) || EmergencyStopBus.isStopping()) return false
        val start = clock()
        val cap = start + Policy.delayMs(start)
        fun show(value: String) {
            if (status != value) {
                status = value
                notify(value)
            }
        }
        try {
            while (!EmergencyStopBus.isStopping()) {
                val now = clock()
                if (now >= cap || Policy.delayMs(now) == 0L) {
                    EmergencyStopBus.triggerStop("周四维护已到 21:30，停止尝试")
                    return false
                }
                val confirmed = store.maintenanceReconnectConfirmed
                val next = maxOf(Policy.firstProbe(now, store.maintenanceReconnectTime), retryAt)
                if (confirmed && now >= next && !EmergencyStopBus.isPaused() && !EmergencyStopBus.isWaitingForInput()) {
                    show("[周四维护] 正在尝试进服 · 第 ${failures + 1} 次")
                    if (!store.maintenanceReconnectConfirmed || EmergencyStopBus.isStopping()) continue
                    val ready = probe(minOf(cap, now + 45_000L))
                    if (!store.maintenanceReconnectConfirmed || EmergencyStopBus.isPaused() ||
                        EmergencyStopBus.isWaitingForInput() || EmergencyStopBus.isStopping()) continue
                    if (ready && clock() < cap) {
                        failures = 0
                        retryAt = 0
                        releasedUntil = cap
                        return true
                    }
                    retryAt = now + Policy.interval(++failures, store.maintenancePollMinutes) * 60_000L
                    continue
                }
                val message = when {
                    !confirmed -> "15:30 已主动停机 · 等待确认"
                    next >= cap -> "下次尝试超出时限，21:30 结束"
                    now >= next -> "已暂停，等待恢复"
                    else -> "下次尝试进服 ${Policy.clock(next)}（北京时间）"
                }
                show("[周四维护] $message")
                val latch = CountDownLatch(1)
                signal = latch
                wait(latch, minOf(2000L, cap - now, if (confirmed && next > now) next - now else Long.MAX_VALUE))
            }
            return false
        } finally {
            status = ""
            signal = null
        }
    }
}
