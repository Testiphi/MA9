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
