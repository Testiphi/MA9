package com.ma9.host.runtime

import com.ma9.host.overlay.MpCar
import com.ma9.host.overlay.MpCarCatalog
import com.ma9.host.overlay.MpCarLists
import com.ma9.host.runtime.OverlayConfigStore.QueuedTask
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import com.ma9.host.service.MaintenanceWait
import java.time.Instant
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class V0312WaveTest {
    @get:Rule val temp = TemporaryFolder()
    private val prefs = InMemorySharedPreferences()
    private val config get() = OverlayConfigStore(prefs, temp.root)
    private fun at(time: String) = Instant.parse("2026-12-31T${time}:00+08:00").toEpochMilli()

    @Test fun manualClickBypassesOnlyThisEveningAndRealNoticeWinsAcrossQueues() {
        var now = at("15:29")
        fun worker(click: Long?) = MaintenanceWait(config, { now }).apply { beginQueue(click) }
        val background = worker(now)
        now = at("15:30")
        assertTrue(background.due(false))
        assertFalse(background.due(true))
        assertTrue(worker(at("15:29")).due(false))
        assertFalse(worker(now).due(false))
        assertEquals(at("21:30"), config.manualBypassUntil)
        assertTrue(worker(null).due(false))
        val second = worker(now)
        assertFalse(second.await(false, { fail(it) }) { error("unexpected probe") })
        now = at("16:00")
        val signal = temp.root.resolve("ma9_data/state/maintenance_signal.json")
        signal.parentFile!!.mkdirs()
        signal.writeText(JSONObject().put("schema_version", 1).put("active", true)
            .put("detected_at", Instant.ofEpochMilli(now).toString()).toString())
        assertTrue(second.due(false))
        assertEquals(0L, config.manualBypassUntil)
        now += 60_000L
        assertTrue(worker(now).due(false))
        assertEquals(0L, config.manualBypassUntil)
        now = at("21:30")
        assertFalse(worker(now).due(false))
    }

    private fun race(id: String, rounds: Int, order: String = "old") =
        QueuedTask("daily_loot", JSONObject().put("mode", "race").put("rounds", rounds)
            .put("car_order", order), id)

    private fun receipt(n: Int) = JSONObject().put("session", "race-$n").put("terminal", "round_limit")
        .put("rounds_settled", 1).put("starts_sent", 1).put("race_in_flight", false)

    @Test fun hundredRoundEditsRollbackAndHandoffsCountEachReceiptOnce() {
        val done = race("done", 1)
        val a = race("a", 1)
        val b = race("b", 1)
        val c = race("c", 1)
        val queue = QueueHotSync(listOf(done, a, b), true)
        assertEquals("done", queue.takeNext()!!.second.taskInstanceId)
        val batches = RaceBatches(queue.takeNext()!!.second, 0, singleRound = true)
        var version = -1L
        repeat(100) { n ->
            val current = batches.next()
            assertTrue(current.ruleVersion > version)
            version = current.ruleVersion
            assertEquals(1, current.params.getInt("rounds"))
            val frozen = current.params.toString()
            val next = race("a", if (n == 99) 100 else n + 2, "order-$n")
            queue.syncFromCheckedQueue(listOf(b, done, a, c))
            queue.syncFromCheckedQueue(if (n % 2 == 0) listOf(next, c, b, done) else listOf(next, b, done))
            next.params.put("rounds", 9999)
            assertEquals(frozen, current.params.toString())
            assertEquals(n < 99, batches.more(receipt(n)) { queue.applyBoundary(batches) })
            assertFalse(queue.handoffIfReordered(batches))
            if (n < 99) assertEquals("order-$n", batches.next().params.getString("car_order"))
        }
        assertEquals(100, batches.completed)
        assertEquals("b", queue.takeNext()!!.second.taskInstanceId)
        assertNull(queue.takeNext())
        assertEquals(3, queue.completedCount())
    }

    @Test fun reorderedRetryKeepsSettledCountAcrossRemoveAndUndo() {
        val a = race("a", 5)
        val b = race("b", 1)
        val q = QueueHotSync(listOf(a, b), true)
        val rounds = RaceBatches(q.takeNext()!!.second, 0, singleRound = true)
        q.syncFromCheckedQueue(listOf(b, a))
        assertTrue(rounds.more(receipt(1)))
        assertTrue(q.handoffIfReordered(rounds))
        assertEquals("b", q.takeNext()!!.second.taskInstanceId)
        q.syncFromCheckedQueue(listOf(b))
        q.syncFromCheckedQueue(listOf(b, race("a", 2)))
        assertEquals(1, q.takeNext()!!.second.params.getInt("rounds"))
        assertNull(q.takeNext())
    }

    @Test fun channelBucketsMatchPythonAndOnlyCandidatesChangeWithFilter() {
        val dir = temp.root
        val state = dir.resolve("ma9_data/state").apply { mkdirs() }
        val choice = dir.resolve("ma9_data/config/game_channel.json")
        choice.parentFile!!.mkdirs()
        val huawei = "com.aligames.kuang.kybc.huawei"
        fun select(pkg: String) = choice.writeText(JSONObject().put("selected_package", pkg).toString())
        fun memo(id: String) = JSONObject().put("owned_vehicles", JSONObject().put(id, JSONObject())).toString()
        state.resolve("account_memo.json").writeText(memo("old"))
        select(huawei)
        assertTrue(AccountMemoBridge.profile(dir)!!.getJSONObject("owned_vehicles").has("old"))
        val bucket = AccountMemoBridge.bucket(dir, huawei)
        assertEquals("account_memo.83aa36a442b55d25470805308f8655be94ca6d6aaf3d89ac294b15c4e212234b.json", bucket.name)
        bucket.writeText(memo("car5"))
        AccountMemoBridge.bucket(dir, "com.test.other").writeText(memo("car6"))
        val cars = List(36) { MpCar("car$it", "Model $it", "青铜", emptyList()) }
        val catalog = MpCarCatalog(listOf("青铜"), cars, emptyMap(), emptyMap())
        val lists = MpCarLists(mapOf("青铜" to listOf("Model 2", "Model 1")), mapOf("青铜" to listOf("Model 3")))
        fun ids() = VehicleCatalogRepository.ownedIds(dir, cars.associate { it.id to it.name })
        assertFalse(config.onlyOwned(0))
        assertTrue(config.onlyOwned(ids().size))
        assertEquals(listOf(cars[5]), catalog.candidates("", "青铜", lists, ids()))
        config.selectOwnedFilter(false)
        assertEquals(33, catalog.candidates("", "青铜", lists, null).size)
        assertFalse(config.onlyOwned(1))
        select("com.test.other")
        assertTrue(config.onlyOwned(1))
        assertEquals(setOf("car6"), ids())
        select(huawei)
        assertFalse(config.onlyOwned(1))
        assertEquals(listOf("Model 2", "Model 1"), lists.preferred("青铜"))
        assertEquals(listOf("Model 3"), lists.excluded("青铜"))
        assertFalse(QueueHotSync.isHotInsertAllowed(QueuedTask("garage_scan", JSONObject())))
    }

    @Test fun removingLiveSlotRetainsItsReceiptAndHandsOffOnlyAtTheBoundary() {
        val a = race("a", 5)
        val b = race("b", 1)
        val q = QueueHotSync(listOf(a, b), true)
        val rounds = RaceBatches(q.takeNext()!!.second, 0, singleRound = true)
        val inFlight = rounds.next()
        assertFalse(q.syncFromCheckedQueue(listOf(b), finishInFlight = true).stopCurrent)
        assertEquals("a", inFlight.taskInstanceId)
        rounds.more(receipt(1)) { assertFalse(q.applyBoundary(rounds)) }
        assertEquals(1, rounds.completed)
        assertEquals("b", q.takeNext()!!.second.taskInstanceId)
        q.syncFromCheckedQueue(listOf(a, b), finishInFlight = true)
        assertNull(q.takeNext())
    }

    @Test fun scannedBucketBecomesVisibleWithoutRestarting() {
        val dir = temp.root
        val bucket = AccountMemoBridge.bindChannel(dir, "com.test.nine")
        assertEquals("account_memo.20d41bf2c3155796e48a2c2fd98bbcbfb861673243592c1a9f6f379f652cd62f.json", bucket.name)
        val catalog = mapOf("a" to "Model A", "b" to "Model B")
        assertTrue(VehicleCatalogRepository.ownedIds(dir, catalog).isEmpty())
        bucket.writeText("""{"schema_version":1,"owned_vehicles":{"a":{"id":"a","source":"garage_scan"}},
            "garage_anchor":{"scan_meta":{"scanned_count":1,"whole_inventory_complete":false}}}""")
        val ids = VehicleCatalogRepository.ownedIds(dir, catalog)
        assertEquals(setOf("a"), ids)
        assertTrue(config.onlyOwned(ids.size))
        assertEquals(1, AccountMemoBridge.scanMeta(AccountMemoBridge.profile(dir))!!.getInt("scanned_count"))
        AccountMemoBridge.bindChannel(dir, "com.test.other")
        assertTrue(VehicleCatalogRepository.ownedIds(dir, catalog).isEmpty())
    }

    @Test fun legacyMigrationKeepsTheOriginalAndCannotPopulateTwoChannels() {
        val dir = temp.root
        val legacy = dir.resolve("ma9_data/state/account_memo.json")
        legacy.parentFile!!.mkdirs()
        val text = JSONObject().put("owned_vehicles", JSONObject().put("first", true)).toString()
        legacy.writeText(text)
        val first = AccountMemoBridge.bindChannel(dir, "com.test.first")
        assertEquals(text, first.readText())
        val backup = AccountMemoBridge.snapshot(dir)!!
        val second = AccountMemoBridge.bindChannel(dir, "com.test.second")
        assertFalse(second.exists())
        assertNull(AccountMemoBridge.profile(dir))
        assertThrows(IllegalArgumentException::class.java) {
            AccountMemoBridge.restore(dir, JSONObject().put("account_memo", backup), config)
        }
        assertEquals(text, legacy.readText())
        assertEquals(text, first.readText())
    }

    @Test fun criticalIntersectionsUseCaptureCoordinatesAndHalfOpenBounds() {
        val rect = intArrayOf(100, 240, 200, 300)
        assertFalse(PythonBridge.obstructs(rect, 2000, 1000))
        assertTrue(PythonBridge.obstructs(intArrayOf(100, 239, 200, 300), 2000, 1000))
        assertFalse(PythonBridge.obstructs(rect, 2000, 1000, intArrayOf(200, 270, 250, 310)))
        assertTrue(PythonBridge.obstructs(rect, 2000, 1000, intArrayOf(199, 270, 250, 310)))
    }
}
