package com.ma9.host.runtime

import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import org.json.JSONObject

internal object AccountMemoBridge {
    private fun memo(dir: File) = dir.resolve("ma9_data/state/account_memo.json")
    private fun priorities(dir: File) = dir.resolve("ma9_data/state/car_priority_overrides.json")

    fun channel(filesDir: File): String = runCatching {
        val config = filesDir.resolve("ma9_data/config/game_channel.json")
        val choice = if (config.isFile) JSONObject(config.readText()).optString("selected_package") else ""
        choice.takeIf { it.contains('.') } ?: filesDir.resolve("ma9_data/state/last_game_package")
            .takeIf { it.isFile }?.readText().orEmpty()
    }.getOrDefault("")

    // Match AccountMemoStore's json.dumps([channel_package, account_anchor]) for package names.
    internal fun bucket(filesDir: File, channelPackage: String): File {
        val key = "[\"$channelPackage\", \"\"]".toByteArray()
        val digest = java.security.MessageDigest.getInstance("SHA-256").digest(key)
        val suffix = java.math.BigInteger(1, digest).toString(16).padStart(64, '0')
        return memo(filesDir).resolveSibling("account_memo.$suffix.json")
    }

    // Keep v1 in place. Only its first bound channel may inherit an unqualified legacy profile.
    @Synchronized
    internal fun bindChannel(filesDir: File, channelPackage: String): File {
        val target = bucket(filesDir, channelPackage)
        val last = filesDir.resolve("ma9_data/state/last_game_package")
        val legacy = memo(filesDir)
        if (!last.exists() && !target.exists() && legacy.isFile) {
            val root = runCatching { read(legacy) }.getOrNull()
            if (root != null && root.optString("channel_package") in setOf("", channelPackage) &&
                !root.has("channels") && !root.has("by_channel")) atomicWrite(target, root.toString())
        }
        if (!last.isFile || last.readText() != channelPackage) atomicWrite(last, channelPackage)
        return target
    }

    private fun activeMemo(filesDir: File): File {
        val pkg = channel(filesDir)
        if (pkg.isEmpty()) return memo(filesDir)
        val scoped = bucket(filesDir, pkg)
        return if (scoped.exists() || filesDir.resolve("ma9_data/state/last_game_package").exists()) scoped
            else memo(filesDir)
    }

    fun profile(filesDir: File, channelPackage: String = channel(filesDir)): JSONObject? = runCatching {
        if (channelPackage.isNotEmpty()) {
            val path = bucket(filesDir, channelPackage)
            if (path.exists()) return validate(JSONObject(path.readText()))
        }
        val root = read(memo(filesDir)) ?: return null
        val channels = root.optJSONObject("channels") ?: root.optJSONObject("by_channel")
        if (channels != null) return channels.optJSONObject(channelPackage)
        val owner = root.optString("channel_package")
        val bound = filesDir.resolve("ma9_data/state/last_game_package").exists()
        root.takeIf { owner == channelPackage || owner.isBlank() && !bound }
    }.getOrNull()

    fun scanMeta(profile: JSONObject?) = profile?.optJSONObject("garage_anchor")?.optJSONObject("scan_meta")
        ?: profile?.optJSONObject("scan_meta")

    private fun validate(obj: JSONObject): JSONObject {
        require(!obj.has("schema_version") || obj.opt("schema_version") == 1)
        for (key in listOf("owned_vehicles", "event_memo", "mp_league_has_90pct", "pass_profile", "garage_anchor")) {
            require(!obj.has(key) || obj.opt(key) is JSONObject)
        }
        return obj
    }

    private fun read(file: File): JSONObject? {
        return if (file.exists()) validate(JSONObject(file.readText())) else null
    }

    @Synchronized
    fun snapshot(filesDir: File): JSONObject? {
        val pkg = channel(filesDir)
        val data = profile(filesDir, pkg) ?: return null
        if (pkg.isNotEmpty()) data.put("channel_package", pkg)
        return data
    }

    internal fun atomicWrite(file: File, json: String) {
        val parent = requireNotNull(file.parentFile)
        check(parent.isDirectory || parent.mkdirs())
        val tmp = File.createTempFile(file.name, ".tmp", parent)
        try {
            FileOutputStream(tmp).use {
                it.write(json.toByteArray())
                it.fd.sync()
            }
            // Windows JVM renameTo cannot replace an existing destination. Never unlink it first.
            if (!tmp.renameTo(file)) {
                Files.move(tmp.toPath(), file.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
            }
        } finally {
            tmp.delete()
        }
    }

    private fun clearPass(obj: JSONObject) {
        val events = obj.optJSONObject("event_memo")
        events?.keys()?.asSequence()?.toList()?.forEach { key ->
            if (events.optJSONObject(key)?.optString("status") == "pass_locked" || events.opt(key) == "pass_locked")
                events.remove(key)
        }
        if (obj.optJSONObject("pass_profile")?.optString("status") == "inactive_today")
            obj.getJSONObject("pass_profile").put("status", "unknown")
        obj.remove("inactive_today")
        obj.remove("pass_locked")
    }

    @Synchronized
    fun onPassToggleEnabled(filesDir: File) {
        val target = activeMemo(filesDir)
        val obj = read(target) ?: return
        clearPass(obj)
        atomicWrite(target, obj.toString())
    }

    @Synchronized
    fun refreshNegativeMemos(filesDir: File): Int {
        val target = activeMemo(filesDir)
        val obj = read(target) ?: return 0
        obj.put("event_memo", JSONObject()).put("mp_league_has_90pct", JSONObject())
        clearPass(obj)
        atomicWrite(target, obj.toString())
        return obj.optJSONObject("owned_vehicles")?.length() ?: 0
    }

    // Read preferences inside the same lock as picker saves, including queued task restarts.
    @Synchronized
    fun publish(filesDir: File, latest: () -> String): JSONObject {
        val json = latest()
        val options = JSONObject(json)
        atomicWrite(priorities(filesDir), json)
        return options
    }

    @Synchronized
    fun restore(filesDir: File?, root: JSONObject, config: OverlayConfigStore): Boolean {
        val json = if (root.has("car_priority_overrides"))
            CarPriorityOverrides.decode(root.getJSONObject("car_priority_overrides")).json().toString() else null
        val account = if (root.has("account_memo")) validate(root.getJSONObject("account_memo")) else null
        if (account != null) {
            require(account.optJSONObject("owned_vehicles") != null)
            val owner = account.optString("channel_package")
            if (filesDir != null && owner.isNotEmpty()) require(owner == channel(filesDir))
            if (root.optJSONObject("overlay")?.opt("allow_pass_free_refill") == true) clearPass(account)
        }
        val changed = json != null && json != config.carPriorityOverridesJson
        if (filesDir != null) {
            val target = priorities(filesDir)
            val previous = if (json != null && account != null && target.exists()) target.readText() else null
            if (json != null) atomicWrite(target, json)
            try {
                if (account != null) atomicWrite(activeMemo(filesDir), account.toString())
            } catch (e: Exception) {
                if (json != null) {
                    if (previous != null) atomicWrite(target, previous) else check(target.delete())
                }
                throw e
            }
        }
        if (changed) config.persistPriority(requireNotNull(json))
        return changed || account != null && filesDir != null
    }
}
