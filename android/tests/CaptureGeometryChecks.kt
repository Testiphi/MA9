package com.ma9.host.capture

/** Dependency-free checks for frame ownership and display math on a desktop JVM. */
fun main() {
    val sizes = listOf(
        listOf(3040, 1904, 1280, 802, 1280),
        listOf(2160, 1440, 1280, 854, 1280),
        listOf(2048, 1536, 1280, 960, 1280),
        listOf(1920, 1080, 1280, 720, 1280),
        listOf(1922, 1094, 1280, 730, 1280),
        listOf(2400, 1080, 1600, 720, 1600),
        listOf(2520, 1080, 1680, 720, 1680),
        listOf(1152, 720, 1152, 720, 1280),
        listOf(960, 540, 960, 540, 1280),
        listOf(1440, 648, 1440, 648, 1600),
    )
    for ((w, h, cw, ch, canvas) in sizes) {
        check(CaptureGeometry.surfaceSize(w, h) == cw to ch) { "surface $w x $h" }
        check(CaptureGeometry.canvasWidth(cw, ch) == canvas)
        check(CaptureGeometry.edgeInset(w / 10, w, cw, ch) == canvas / 10)
        check(CaptureGeometry.toDisplay(0, cw, w) == 0)
        check(CaptureGeometry.toDisplay(cw, cw, w) == w - 1)
        check(CaptureGeometry.toDisplay(cw / 2, cw, w) == w / 2)
        check(CaptureGeometry.toDisplay(ch / 2, ch, h) == h / 2)
    }
    check(CaptureGeometry.toDisplay(1060, 1280, 3040) == 2518)
    check(CaptureGeometry.toDisplay(732, 802, 1904) == 1738)
    val old = Any()
    val current = Any()
    val gate = FrameGate<Int>()
    repeat(1000) { i ->
        val first = gate.request(old)
        check(gate.await(first, 0) == null)
        val next = gate.request(current)
        check(gate.waiting(old) == null)
        check(gate.waiting(current) === next)
        check(!gate.complete(first, i))
        check(gate.complete(next, i + 1))
        check(!gate.complete(next, i + 2))
        check(gate.await(next, 0) == i + 1)
        val pending = gate.request(current)
        gate.cancel()
        check(gate.await(pending, 0) == null)
        check(!gate.complete(pending, -1))
    }
    check(FRAME_TIMEOUT_MS == 1500L)
    check(PAGE_FRAME_TIMEOUT_MS > 2300L)
    val transition = gate.request(current)
    val producer = kotlin.concurrent.thread {
        Thread.sleep(2300)
        check(gate.complete(transition, 123))
    }
    check(gate.await(transition, PAGE_FRAME_TIMEOUT_MS) == 123)
    producer.join()
    val stopped = gate.request(current)
    check(gate.await(stopped, PAGE_FRAME_TIMEOUT_MS) { true } == null)
    check(!gate.complete(stopped, 124))
    val waiting = gate.request(current)
    val future = java.util.concurrent.FutureTask<Int?> { gate.await(waiting, PAGE_FRAME_TIMEOUT_MS) }
    kotlin.concurrent.thread { future.run() }
    gate.cancel()
    check(future.get(1, java.util.concurrent.TimeUnit.SECONDS) == null)
    check(!gate.complete(waiting, 125))
    println("OK display geometry, 1000 ownership cycles, delayed fresh page, stop before/during wait")
}
