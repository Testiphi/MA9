package com.ma9.host.capture

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference

// Some page transitions stop producing buffers. This changes only the deadline
// for the same request, never the number of samples or the driving budget.
internal const val FRAME_TIMEOUT_MS = 1500L
internal const val PAGE_FRAME_TIMEOUT_MS = 3500L

/** One waiter per capture. A late callback must never complete a newer request. */
internal class FrameGate<T : Any> {
    class Request<T : Any>(val owner: Any) {
        val ready = CountDownLatch(1)
        var value: T? = null
        @Volatile var dropped: String? = null
    }

    private val pending = AtomicReference<Request<T>?>(null)

    fun request(owner: Any): Request<T> {
        val next = Request<T>(owner)
        check(pending.compareAndSet(null, next)) { "另一个录屏请求尚未完成" }
        return next
    }

    fun waiting(owner: Any): Request<T>? = pending.get()?.takeIf { it.owner === owner }

    fun complete(request: Request<T>, value: T): Boolean {
        if (!pending.compareAndSet(request, null)) return false
        request.value = value
        request.ready.countDown()
        return true
    }

    fun await(request: Request<T>, timeoutMs: Long, stopping: () -> Boolean = { false }): T? {
        try {
            // Cover a stop delivered just before the request was registered.
            if (stopping()) return null
            return if (request.ready.await(timeoutMs, TimeUnit.MILLISECONDS)) request.value else null
        } finally {
            pending.compareAndSet(request, null)
        }
    }

    fun cancel() {
        pending.getAndSet(null)?.ready?.countDown()
    }
}
