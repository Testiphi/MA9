package com.ma9.host.runtime

import com.ma9.host.overlay.OverlayConfigCodec
import com.ma9.host.overlay.OverlayPrefs
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import java.io.File
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class V0311AccountMemoAndVehiclePickerTest {
    @get:Rule val temp = TemporaryFolder()
    private val dir get() = temp.root
    private val state get() = dir.resolve("ma9_data/state").apply { mkdirs() }
    private val memo get() = state.resolve("account_memo.json")
    private val priorities get() = state.resolve("car_priority_overrides.json")
    private val prefs = InMemorySharedPreferences()
    private val store get() = OverlayConfigStore(prefs, dir)
    private val car = CarRef("car_e6c2db9365a25154", "BMW Z4 LCI E89")
    private val other = CarRef("car_15d0d2281f757188", "Chevrolet Camaro LT")

    private fun account() = JSONObject().put("schema_version", 1)
        .put("owned_vehicles", JSONObject().put(car.id, JSONObject().put("stars", 3).put("rank", 1381)))
        .put("event_memo", JSONObject()
            .put("hunt::a", JSONObject().put("status", "pass_locked"))
            .put("hunt::b", JSONObject().put("status", "garage_ineligible")))
        .put("pass_profile", JSONObject().put("status", "inactive_today"))
        .put("mp_league_has_90pct", JSONObject().put("bronze", JSONObject().put("has_90pct", false)))

    @Test fun realCatalogAliasesAndOwnedFirst() {
        val root = File("../../data")
        val source = root.resolve("generated/vehicle_catalog.json").readText()
        val planner = JSONObject(root.resolve("sources/planner_names.json").readText())
        val extra = JSONObject().put(car.id, JSONObject().put("search_tokens", JSONArray().put("可选车名")))
        val cars = VehicleCatalogRepository.parse(source, planner, extra)
        // The baseline contains 354 rows, including R. Never truncate to an older 261-row release.
        assertEquals(JSONObject(source).getJSONArray("vehicles").length(), cars.size)
        assertTrue(cars.size >= 261)
        assertEquals(cars.size, cars.map { it.car.id }.distinct().size)
        memo.writeText(account().toString())
        val repo = VehicleCatalogRepository.withMemo(cars, dir)
        assertEquals(car, repo.search("").first().car)
        assertEquals("★ 已拥有 · 3 星 · 1381 分", repo.search("", "D", true).single().badge)
        assertEquals(cars.count { it.grade == "S" }, repo.search("", "S", true).size)
        assertTrue(repo.search("PS龙").any { it.car.title == "Bugatti Chiron Pur Sport" })
        assertEquals(car, repo.search("可选车名").single().car)
        for (key in listOf("中东狼", "zdl", "中东龙")) {
            assertTrue(repo.search(key).any { it.car.title == "Ajlani Drakuma" })
        }
        assertTrue(repo.search("nws").any { it.car.title == "Aston Martin Valkyrie" })
        assertTrue(repo.search("火神").any { it.car.title == "Aston Martin Vulcan" })
        assertTrue(repo.search("x bow").any { it.car.title == "KTM X-Bow GTX" })
        val fallback = VehicleCatalogRepository.withMemo(VehicleCatalogRepository.parse(source), dir)
        for ((queries, title) in mapOf(
            "PS龙 psl" to "Peugeot Onyx", "莲花 lh" to "Lotus Elise Sprint 220",
            "电驴 dl" to "DS Automobiles DS E-Tense", "KTM ktm" to "KTM X-Bow GTX",
            "五菱 wl 科尔维特 考维特 kwt" to "Chevrolet Corvette Grand Sport",
            "大黄蜂 dhf" to "Chevrolet Camaro LT", "飓风 小牛 jf xn" to "Lamborghini Huracan EVO Spyder",
            "肥龙 凯龙 fl" to "Bugatti Chiron", "风神 bc" to "Pagani Huayra BC",
            "战神 gtr" to "Nissan GT-R Nismo", "大众电R idr" to "Volkswagen Electric R",
            "杰斯科 宝石哥 jsk" to "Koenigsegg Jesko", "宝马 bm" to car.title,
        )) for (q in queries.split(' ')) assertTrue(q, fallback.search(q).any { it.car.title == title })
        assertEquals(3, fallback.search("psl").count { it.car.title.startsWith("Peugeot ") })
        assertTrue(fallback.search("lh").any { it.car.title.contains("Lotus Evora") })
    }

    private fun configured() = CarPriorityOverrides().apply {
        for (mode in listOf("loot", "credits", "cups", "hunt", "condition", "mp1", "mp2_trial")) {
            for (entry in group(mode).values) {
                entry.toggle(car, false)
                entry.toggle(other, false)
                entry.waitForFuel = true
            }
        }
        group("mp2_trial").getValue("").toggle(other, true)
    }

    @Test fun fullContractAndAtomicTaskRefresh() {
        val data = configured().json()
        val defaults = JSONObject(store.carPriorityOverridesJson)
        assertEquals("fallback_auto", defaults.getJSONObject("credits").getString("empty_fuel_behavior"))
        assertEquals(7, data.length())
        for (mode in listOf("loot", "credits", "cups", "hunt", "condition", "mp1", "mp2_trial")) {
            val part = data.getJSONObject(mode)
            val keys = when (mode) {
                "cups" -> listOf("D", "C", "B", "A", "S")
                "mp1" -> listOf("bronze", "silver", "gold", "platinum", "legend")
                else -> listOf("")
            }
            for (key in keys) {
                val obj = if (key == "") part else part.getJSONObject(key)
                assertEquals("wait_selected", obj.getString("empty_fuel_behavior"))
                if (mode == "mp2_trial") {
                    assertEquals(1, obj.getJSONArray("preferred_ids").length())
                    assertEquals(car.id, obj.getJSONArray("preferred_ids").getString(0))
                    assertEquals(other.title, obj.getJSONArray("blacklisted_titles").getString(0))
                } else {
                    assertEquals(other.id, obj.getJSONArray("ordered_ids").getString(1))
                    assertEquals(car.title, obj.getJSONArray("ordered_titles").getString(0))
                }
            }
        }
        store.carPriorityOverridesJson = data.toString()
        assertEquals(data.toString(), store.carPriorityOverridesJson)
        assertEquals(data.toString(), priorities.readText())
        priorities.writeText("{}")
        val latest = AccountMemoBridge.publish(dir) { store.carPriorityOverridesJson }
        for (task in listOf("daily_events", "daily_loot", "season_events", "multiplayer", "basic_cycle")) {
            val params = JSONObject().put("mode", "race")
            val options = PythonBridge.priorityOptions(task, params, latest)
            assertEquals(priorities.readText(), options.getJSONObject("car_priority_overrides").toString())
            assertFalse(params.has("car_priority_overrides"))
        }
        val claim = JSONObject().put("mode", "claim").put("event", "rank_rewards")
        assertSame(claim, PythonBridge.priorityOptions("daily_events", claim, latest))
    }

    @Test fun creditsRetainsPrioritiesWithGlobalPassAndBrowseSettings() {
        val config = store
        config.passFreePerksEnabled = true
        config.detailArrow = true
        val params = config.buildParamsFor("daily_credits")
        val options = PythonBridge.priorityOptions("daily_events", params, configured().json())
        assertEquals("credits", options.getString("event"))
        assertEquals(1, options.getInt("rounds"))
        assertFalse(options.has("ticket_refill"))
        assertFalse(options.has("allow_pass_free_refill"))
        assertFalse(options.has("car_browse_mode"))
        assertTrue(params.has("allow_pass_free_refill"))
        assertEquals(car.id, options.getJSONObject("car_priority_overrides").getJSONObject("credits")
            .getJSONArray("ordered_ids").getString(0))
    }

    @Test fun passAndRefreshKeepGarage() {
        memo.writeText(account().toString())
        AccountMemoBridge.onPassToggleEnabled(dir)
        val after = JSONObject(memo.readText())
        assertFalse(after.getJSONObject("event_memo").has("hunt::a"))
        assertTrue(after.getJSONObject("event_memo").has("hunt::b"))
        assertEquals("unknown", after.getJSONObject("pass_profile").getString("status"))
        assertTrue(after.getJSONObject("mp_league_has_90pct").has("bronze"))
        memo.writeText(account().toString())
        assertEquals(1, AccountMemoBridge.refreshNegativeMemos(dir))
        val refreshed = JSONObject(memo.readText())
        assertEquals("unknown", refreshed.getJSONObject("pass_profile").getString("status"))
        assertTrue(refreshed.getJSONObject("owned_vehicles").has(car.id))
        assertEquals(0, refreshed.getJSONObject("event_memo").length())
        assertEquals(0, refreshed.getJSONObject("mp_league_has_90pct").length())
        assertFalse(state.listFiles()!!.any { it.extension == "tmp" })
    }

    @Test fun backupRoundTripLegacyAndInvalidSnapshots() {
        val ui = OverlayPrefs(prefs)
        fun restore(obj: JSONObject) = OverlayConfigCodec.importJson(obj.toString(), store, ui).ok
        memo.writeText(account().toString())
        store.carPriorityOverridesJson = configured().json().toString()
        val backup = JSONObject(OverlayConfigCodec.exportJson(store, ui))
        memo.delete()
        store.carPriorityOverridesJson = CarPriorityOverrides().json().toString()
        assertTrue(restore(backup))
        val saved = priorities.readText()
        val garage = memo.readText()
        assertEquals(configured().json().toString(), saved)
        assertEquals(account().toString(), garage)
        assertTrue(restore(JSONObject().put("schema", backup.get("schema"))))
        val invalid = backup.put("car_priority_overrides", CarPriorityOverrides().json())
        invalid.put("account_memo", JSONObject().put("owned_vehicles", JSONArray()))
        assertFalse(restore(invalid))
        assertEquals(saved, priorities.readText())
        assertEquals(garage, memo.readText())
        invalid.put("account_memo", account())
        invalid.getJSONObject("car_priority_overrides").getJSONObject("loot").getJSONArray("ordered_ids").put(car.id)
        assertFalse(restore(invalid))
        assertEquals(saved, store.carPriorityOverridesJson)
        assertEquals(garage, memo.readText())
    }

    @Test fun preserveUnreadableMemoAndRollbackOnFailedPublish() {
        assertEquals(0, AccountMemoBridge.refreshNegativeMemos(dir))
        memo.writeText("{broken")
        assertNull(AccountMemoBridge.snapshot(dir))
        assertTrue(runCatching { AccountMemoBridge.refreshNegativeMemos(dir) }.isFailure)
        assertEquals("{broken", memo.readText())
        assertTrue(memo.delete() && memo.mkdir())
        store.carPriorityOverridesJson = configured().json().toString()
        val prior = priorities.readText()
        val backup = JSONObject().put("account_memo", account()).put("car_priority_overrides", CarPriorityOverrides().json())
        assertTrue(runCatching { AccountMemoBridge.restore(dir, backup, store) }.isFailure)
        assertEquals(prior, priorities.readText())
        assertEquals(prior, store.carPriorityOverridesJson)
        assertFalse(state.listFiles()!!.any { it.extension == "tmp" })
    }
}
