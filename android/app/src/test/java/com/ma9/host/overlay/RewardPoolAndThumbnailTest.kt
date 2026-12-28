package com.ma9.host.overlay

import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.OverlayConfigStore.RewardType
import com.ma9.host.runtime.OverlayConfigStorePolicyTest.InMemorySharedPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

class RewardPoolAndThumbnailTest {
    @Test
    fun parsesHotUpdatableRewardPoolsAndResolvesOverridePrecedence() {
        val tmp = Files.createTempDirectory("ma9-ux3-pools").toFile()
        try {
            assertNull(RewardPoolRegistry.resolveOverrideFile(tmp))
            val ruleOverride = File(tmp, "rule_overrides/data/sources/mp_reward_pools.json")
            ruleOverride.parentFile!!.mkdirs()
            val sampleJson = """
                {
                  "schema_version": 1,
                  "season_label": "测试赛季",
                  "pools": [
                    {
                      "id": "bp_mid",
                      "kind": "blueprint",
                      "title": "中段图纸自选包",
                      "candidates": [
                        {"id": "car_32a110aa2c73b696", "grade": "B", "label": "风籁"},
                        {"id": "bad_id", "grade": "B", "label": "无效"}
                      ]
                    },
                    {
                      "id": "decal_s",
                      "kind": "decal",
                      "title": "当期车贴",
                      "candidates": [
                        {"id": "car_d711970ead8502df", "grade": "B", "label": "迈凯伦GT"}
                      ]
                    }
                  ]
                }
            """.trimIndent()
            ruleOverride.writeText(sampleJson, Charsets.UTF_8)
            assertEquals(ruleOverride, RewardPoolRegistry.resolveOverrideFile(tmp))

            val ma9pOverride = File(tmp, "overrides/data/sources/mp_reward_pools.json")
            ma9pOverride.parentFile!!.mkdirs()
            ma9pOverride.writeText(sampleJson, Charsets.UTF_8)
            assertEquals(ma9pOverride, RewardPoolRegistry.resolveOverrideFile(tmp))

            val parsed = RewardPoolRegistry.parsePoolsJson(sampleJson)
            assertNotNull(parsed)
            assertEquals(2, parsed!!.pools.size)
            assertEquals(1, parsed.pools[0].candidates.size)
            assertEquals("car_32a110aa2c73b696", parsed.pools[0].candidates[0].id)
        } finally {
            tmp.deleteRecursively()
        }
    }

    @Test
    fun multiPoolRewardChoicesEmitSingleStringOrOrderedPriorityArray() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        val carA = "car_32a110aa2c73b696"
        val carB = "car_f6f480da8fa60c6a"
        val decalA = "car_d711970ead8502df"

        // Single pool selected -> single string (100% legacy compatible)
        store.setPreferredPoolChoice("bp_tier_mid", RewardType.BLUEPRINT, carA)
        val single = store.rewardChoices(listOf("bp_tier_mid", "bp_tier_top"))
        assertEquals(carA, single.getString("blueprint"))

        // Second pool selected -> ordered JSONArray matching pool order!
        store.setPreferredPoolChoice("bp_tier_top", RewardType.BLUEPRINT, carB)
        store.setPreferredPoolChoice("decal_season", RewardType.DECAL, decalA)
        val multi = store.rewardChoices(listOf("bp_tier_mid", "bp_tier_top", "decal_season"))
        val bpArr = multi.getJSONArray("blueprint")
        assertEquals(2, bpArr.length())
        assertEquals(carA, bpArr.getString(0))
        assertEquals(carB, bpArr.getString(1))
        assertEquals(decalA, multi.getString("decal"))

        // Clear all blueprint choices leaves decal intact
        store.clearAllRewardChoices(RewardType.BLUEPRINT)
        val cleared = store.rewardChoices()
        assertFalse(cleared.has("blueprint"))
        assertEquals(decalA, cleared.getString("decal"))
    }

    @Test
    fun perPoolMultiPriorityToggleOrderingClearAnd96CapWorkCleanly() {
        val store = OverlayConfigStore(InMemorySharedPreferences())
        val c1 = "car_2d01b07aa756240e"
        val c2 = "car_64f7bfa3b924ffa8"
        val c3 = "car_322998669997b09d"

        // Tapping multiple candidates inside one tier builds an ordered priority queue
        store.togglePreferredPoolChoice("bp_legend", RewardType.BLUEPRINT, c1)
        store.togglePreferredPoolChoice("bp_legend", RewardType.BLUEPRINT, c2)
        store.togglePreferredPoolChoice("bp_legend", RewardType.BLUEPRINT, c3)
        assertEquals(listOf(c1, c2, c3), store.preferredPoolChoices("bp_legend"))
        assertEquals(c1, store.preferredPoolChoice("bp_legend"))

        // Tapping c2 again removes it while preserving relative order c1 -> c3
        store.togglePreferredPoolChoice("bp_legend", RewardType.BLUEPRINT, c2)
        assertEquals(listOf(c1, c3), store.preferredPoolChoices("bp_legend"))

        val emitted = store.rewardChoices(listOf("bp_legend")).getJSONArray("blueprint")
        assertEquals(2, emitted.length())
        assertEquals(c1, emitted.getString(0))
        assertEquals(c3, emitted.getString(1))

        // Priority badges render circled digits 1..10 cleanly
        assertEquals("①", RewardSelector.priorityBadge(1))
        assertEquals("⑩", RewardSelector.priorityBadge(10))
        assertEquals("#11", RewardSelector.priorityBadge(11))

        // Per-pool clear resets only that tier
        store.clearPoolChoices("bp_legend")
        assertTrue(store.preferredPoolChoices("bp_legend").isEmpty())

        // Capacity cap aligns with Python MAX_REWARD_CHOICES = 96
        assertEquals(96, OverlayConfigStore.MAX_REWARD_CHOICES)
        val ninetySeven = (1..97).map { i -> "car_%016x".format(i) }
        store.setPreferredPoolChoices("bp_bronze", RewardType.BLUEPRINT, ninetySeven)
        assertEquals(96, store.preferredPoolChoices("bp_bronze").size)
    }

    @Test
    fun thumbnailLoaderEnforcesRunningBlockMagicAndLayerBOverridePrecedence() {
        assertFalse(RewardThumbnailLoader.shouldAllowBackgroundWork(isTaskRunning = true))
        assertTrue(RewardThumbnailLoader.shouldAllowBackgroundWork(isTaskRunning = false))

        val fakeWebp = "RIFF\u0020\u0000\u0000\u0000WEBPVP8 01234567".toByteArray(Charsets.ISO_8859_1)
        val fakePng = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0, 0, 0, 13, 73, 72, 68, 82)
        assertTrue(RewardThumbnailLoader.isValidWebpOrPng(fakeWebp))
        assertTrue(RewardThumbnailLoader.isValidWebpOrPng(fakePng))
        assertFalse(RewardThumbnailLoader.isValidWebpOrPng("NOT_AN_IMAGE_PAYLOAD".toByteArray()))

        val tmp = Files.createTempDirectory("ma9-ux3-thumbs").toFile()
        try {
            val cid = "car_f6f480da8fa60c6a"
            assertNull(RewardThumbnailLoader.resolveDiskOverrideFile(tmp, cid, "blueprint"))

            val cached = File(tmp, "reward_thumbs/${cid}_blueprint.webp")
            cached.parentFile!!.mkdirs()
            cached.writeBytes(fakeWebp)
            assertEquals(cached, RewardThumbnailLoader.resolveDiskOverrideFile(tmp, cid, "blueprint"))

            val overridePng = File(tmp, "overrides/resource/image/ui/rewards/${cid}_blueprint.png")
            overridePng.parentFile!!.mkdirs()
            overridePng.writeBytes(fakePng)
            assertEquals(overridePng, RewardThumbnailLoader.resolveDiskOverrideFile(tmp, cid, "blueprint"))

            val ruleOverrideWebp = File(tmp, "rule_overrides/ui/rewards/${cid}_blueprint.webp")
            ruleOverrideWebp.parentFile!!.mkdirs()
            ruleOverrideWebp.writeBytes(fakeWebp)
            assertEquals(ruleOverrideWebp, RewardThumbnailLoader.resolveDiskOverrideFile(tmp, cid, "blueprint"))
        } finally {
            tmp.deleteRecursively()
        }
    }
}
