package com.ma9.host.service

import android.os.Handler
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.MaintenanceSchedulePolicy
import com.ma9.host.runtime.OverlayConfigStore
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** Only the queue worker can enter or resume. Timers and notification actions just wake it. */
internal class MaintenanceWait(
    private val store: OverlayConfigStore,
    private val nowMs: () -> Long,
    private val schedule: (Runnable, Long) -> Unit,
    private val cancel: (Runnable) -> Unit,
) {
    constructor(handler: Handler, store: OverlayConfigStore) : this(store, System::currentTimeMillis,
        { timer, delay -> handler.postDelayed(timer, delay) }, { timer -> handler.removeCallbacks(timer) })

    @Volatile private var signal: CountDownLatch? = null
    @Volatile private var overrideUntil = 0L
    @Volatile private var windowEnd = 0L
    val sleeping get() = signal != null
    val forced get() = nowMs() < overrideUntil

    fun wake() = signal?.countDown()

    fun force() {
        if (sleeping) {
            overrideUntil = windowEnd
            wake()
        }
    }

    fun cancelOverride() { overrideUntil = 0 }

    fun await(racing: Boolean, entered: () -> Unit): Boolean {
        val now = nowMs()
        val delay = MaintenanceSchedulePolicy.delayMs(now, store.maintenanceGuardEnabled, racing)
        if (delay == 0L || forced || EmergencyStopBus.isStopping()) return false
        windowEnd = now + delay
        val latch = CountDownLatch(1)
        val timer = Runnable { latch.countDown() }
        signal = latch
        try {
            schedule(timer, delay)
            entered()
            // Recheck wall time even if the Handler's uptime clock was suspended.
            while (!EmergencyStopBus.isStopping() && store.maintenanceGuardEnabled && !forced) {
                val left = MaintenanceSchedulePolicy.delayMs(nowMs())
                if (left == 0L) break
                if (latch.await(minOf(left, 5000L), TimeUnit.MILLISECONDS)) {
                    if (forced || EmergencyStopBus.isStopping()) break
                    // Wall clock moved back while the original uptime timer was pending.
                    Thread.sleep(minOf(left, 1000L))
                }
            }
        } finally {
            cancel(timer)
            signal = null
        }
        return !EmergencyStopBus.waitIfPausedOrStopping()
    }
}
