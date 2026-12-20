package com.ma9.host.runtime

import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** Uses only the JVM. Runs without an APK, instrumentation, network or a connected device. */
fun main() {
    fun queue(task: String, mode: String) = QueueRunPolicy().also { it.begin(task, mode) }
    for (bad in listOf(null, false, "true", 1)) {
        check(!queue("free_rewards", "claim").accept("free_rewards", "free_rewards", bad, "completed", 0, null, null))
    }
    val harvest = queue("free_rewards", "claim")
    check(!harvest.accept("free_rewards", "free_rewards", true, "nav_stalled", 0, null, null))
    check(!harvest.accept("free_rewards", "treasure_hunt", true, "completed", 0, null, null))
    check(harvest.accept("free_rewards", "free_rewards", true, "completed", 1, null, null))
    check(harvest.reconnectUsed)
    harvest.begin("treasure_hunt", "run")
    check(harvest.accept("treasure_hunt", "treasure_hunt", true, "daily_target_completed", 0, null, null))
    check(!harvest.accept("treasure_hunt", "treasure_hunt", true, "toss_button_unsafe", 0, null, null))
    check(harvest.reconnectUsed)
    harvest.begin("daily_loot", "race")
    check(!harvest.canReplay)
    for (bad in listOf(null, -1, true, "3", 0)) {
        check(!harvest.accept("daily_loot", "daily_loot", true, "completed", 0, false, bad))
    }
    check(!harvest.accept("daily_loot", "daily_loot", true, "completed", 0, true, 1))
    check(!harvest.accept("daily_loot", "daily_loot", true, "completed", 0, null, 1))
    check(harvest.accept("daily_loot", "daily_loot", true, "completed", 0, false, 800))
    check(harvest.canReplay)
    check(queue("daily_loot", "race").accept("daily_loot", "daily_loot", true, "skipped", 0, false, 0))
    for (task in listOf("daily_events", "season_events", "multiplayer", "gauntlet")) {
        check(queue(task, "preview").canReplay)
        val paid = queue(task, "race")
        check(!paid.canReplay)
        check(paid.accept(task, task, true, "completed", 0, null, null))
        paid.begin("daily_loot", "race")
        check(paid.accept("daily_loot", "daily_loot", true, "completed", 0, false, 1))
        check(!paid.canReplay)
    }
    with(EmergencyStopBus) {
        repeat(100) { index ->
            resetForNewRun()
            val epoch = captureEpoch()
            check(inputAllowedSince(epoch))
            check(pause())
            val entered = CountDownLatch(1)
            val done = CountDownLatch(1)
            val worker = thread(isDaemon = true) {
                entered.countDown()
                check(!inputAllowedSince(epoch))
                done.countDown()
            }
            check(entered.await(2, TimeUnit.SECONDS))
            if (index % 2 == 0) {
                check(resume())
                check(inputAllowedSince(captureEpoch()))
            } else {
                triggerStop("low_battery")
                check(!inputAllowedSince(captureEpoch()))
                check(!resume())
            }
            check(done.await(2, TimeUnit.SECONDS))
            worker.join()
            markStopped()
            check(currentState() == HostRunState.STOPPED)
        }
    }
    println("OK queue validation, replay guard, reconnect cap, 100 pause/resume/stop cycles")
}
