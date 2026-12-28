package com.ma9.host.input

import java.util.concurrent.SynchronousQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit

/** Binder may ignore interrupts. Bound both wait time and stranded workers, never queue late inputs. */
internal object BinderDeadline {
    private val workers = ThreadPoolExecutor(
        0, 6, 30L, TimeUnit.SECONDS, SynchronousQueue(),
        java.util.concurrent.ThreadFactory { job -> Thread(job, "ma9-touch-ipc").apply { isDaemon = true } },
    )

    fun <T> call(timeoutMs: Long, action: () -> T): T {
        val result = workers.submit<T> { action() }
        try {
            return result.get(timeoutMs, TimeUnit.MILLISECONDS)
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
            throw e
        } finally {
            if (!result.isDone) result.cancel(true)
        }
    }

    fun cleanup(action: () -> Unit) {
        runCatching { workers.execute { runCatching(action) } }
    }
}
