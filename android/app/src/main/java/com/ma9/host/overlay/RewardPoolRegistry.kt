package com.ma9.host.overlay

import android.content.Context
import com.ma9.host.runtime.OverlayConfigStore.RewardType
import org.json.JSONObject
import java.io.File

/**
 * Hot-updatable loader for `data/sources/mp_reward_pools.json`.
 *
 * Resolution priority:
 *   1. `<dataRoot>/overrides/data/sources/mp_reward_pools.json` (`.ma9p` rule pack override)
 *   2. `<dataRoot>/rule_overrides/data/sources/mp_reward_pools.json`
 *   3. Built-in APK asset `ma9_bundle/data/sources/mp_reward_pools.json`
 */
internal object RewardPoolRegistry {
    private val CAR_ID_RE = Regex("car_[0-9a-f]{16}")

    data class PoolCandidate(
        val id: String,
        val grade: String,
        val label: String,
    )

    data class RewardPool(
        val id: String,
        val type: RewardType,
        val title: String,
        val note: String,
        val candidates: List<PoolCandidate>,
    )

    data class RewardPoolCatalog(
        val seasonLabel: String,
        val updatedAt: String,
        val pools: List<RewardPool>,
    ) {
        fun poolOrder(): List<String> = pools.map { it.id }
    }

    fun resolveOverrideFile(dataRoot: File?): File? {
        if (dataRoot == null) return null
        val candidates = listOf(
            File(dataRoot, "overrides/data/sources/mp_reward_pools.json"),
            File(dataRoot, "rule_overrides/data/sources/mp_reward_pools.json"),
        )
        return candidates.firstOrNull { it.isFile && it.length() in 2L..(512L * 1024L) }
    }

    fun parsePoolsJson(raw: String): RewardPoolCatalog? {
        val doc = runCatching { JSONObject(raw) }.getOrNull() ?: return null
        if (doc.optInt("schema_version", 0) != 1) return null
        val arr = doc.optJSONArray("pools") ?: return null
        val pools = mutableListOf<RewardPool>()
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            val pid = obj.optString("id", "").trim()
            val kindRaw = obj.optString("kind", "").trim()
            val type = when (kindRaw) {
                "blueprint" -> RewardType.BLUEPRINT
                "decal" -> RewardType.DECAL
                else -> continue
            }
            val title = obj.optString("title", "").trim()
            val note = obj.optString("note", "").trim()
            val cArr = obj.optJSONArray("candidates") ?: continue
            if (pid.isEmpty() || title.isEmpty()) continue
            val cands = mutableListOf<PoolCandidate>()
            val seen = HashSet<String>()
            for (j in 0 until cArr.length()) {
                val c = cArr.optJSONObject(j) ?: continue
                val cid = c.optString("id", "").trim()
                if (!CAR_ID_RE.matches(cid) || !seen.add(cid)) continue
                val grade = c.optString("grade", "B").trim().uppercase().take(1).ifEmpty { "B" }
                val label = c.optString("label", "").trim().ifEmpty { cid }
                cands.add(PoolCandidate(cid, grade, label))
            }
            if (cands.isNotEmpty()) {
                pools.add(RewardPool(pid, type, title, note, cands))
            }
        }
        if (pools.isEmpty()) return null
        return RewardPoolCatalog(
            seasonLabel = doc.optString("season_label", "经典多人里程碑自选池").trim(),
            updatedAt = doc.optString("updated_at", "").trim(),
            pools = pools,
        )
    }

    fun load(context: Context, dataRoot: File?): RewardPoolCatalog? {
        resolveOverrideFile(dataRoot)?.let { overrideFile ->
            runCatching { overrideFile.readText(Charsets.UTF_8) }
                .getOrNull()
                ?.let { parsePoolsJson(it) }
                ?.let { return it }
        }
        val builtIn = runCatching {
            context.assets.open("ma9_bundle/data/sources/mp_reward_pools.json")
                .bufferedReader(Charsets.UTF_8)
                .use { it.readText() }
        }.getOrNull() ?: return null
        return parsePoolsJson(builtIn)
    }
}
