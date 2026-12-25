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
    check(queue("engine_preview", "preview").accept("engine_preview", "engine_preview", true, "completed", 0, null, null))
    check(!queue("engine_preview", "preview").accept("engine_preview", "engine_preview", true, "safety_stopped", 0, null, null))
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
    val credits = mutableListOf<List<Int>>()
    fun ledger(n: Int = -1) = LootRunLedger(n) { rounds, coins, rate ->
        credits.add(listOf(rounds, coins, rate))
    }
    val run = ledger()
    check(run.observe("first", 1, 4200, 100800))
    check(run.observe("first", 1, 4200, 100800))
    check(run.observe("first", 3, 9600, 45000))
    check(run.observe("first", 3, 9600, 45000))
    check(credits == listOf(listOf(1,4200,100800), listOf(2,5400,45000)))
    // A daily reset clears the UI total, while the worker retains its cursor.
    credits.clear()
    check(run.observe("first", 4, 12800, 41000))
    check(credits == listOf(listOf(1,3200,41000)))
    check(!run.observe("other", 5, 12800, 41000))
    check(!run.observe("first", 5, 12800, 41000))
    credits.clear()
    val longRun = ledger()
    repeat(800) {
        val n = it + 1
        repeat(3) { check(longRun.observe("same", n, 4200*n, 1680000)) }
    }
    check(credits.size == 800 && credits.sumOf { it[1] } == 3360000)
    check(!longRun.observe("same", 799, 4200*799, 1680000))
    credits.clear()
    check(ledger(1).observe("empty", 0, 0, 0))
    check(!ledger(1).observe("empty", 2, 4200, 1))
    check(!ledger(1).observe("empty", 1, 20001, 1))
    check(!ledger().observe(null, 1, 1, 1))
    check(!ledger().observe("", 1, 1, 1))
    for (bad in listOf(null, true, "1", -1, 0.5)) {
        check(!ledger().observe("first", bad, 10, 1))
        check(!ledger().observe("first", 1, bad, 1))
        check(!ledger().observe("first", 1, 10, bad))
    }
    check(credits.isEmpty())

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
