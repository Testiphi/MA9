package com.ma9.host.runtime

import java.io.File
import java.io.FileOutputStream
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import org.json.JSONObject

internal object AccountMemoBridge {
    private fun memo(dir: File) = dir.resolve("ma9_data/state/account_memo.json")
    private fun priorities(dir: File) = dir.resolve("ma9_data/state/car_priority_overrides.json")

    private fun validate(obj: JSONObject): JSONObject {
        require(!obj.has("schema_version") || obj.opt("schema_version") == 1)
        for (key in listOf("owned_vehicles", "event_memo", "mp_league_has_90pct", "pass_profile", "garage_anchor")) {
            require(!obj.has(key) || obj.opt(key) is JSONObject)
        }
        return obj
    }

    private fun read(dir: File): JSONObject? {
        val file = memo(dir)
        return if (file.exists()) validate(JSONObject(file.readText())) else null
    }

    @Synchronized
    fun snapshot(filesDir: File): JSONObject? = runCatching { read(filesDir) }.getOrNull()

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
        val obj = read(filesDir) ?: return
        clearPass(obj)
        atomicWrite(memo(filesDir), obj.toString())
    }

    @Synchronized
    fun refreshNegativeMemos(filesDir: File): Int {
        val obj = read(filesDir) ?: return 0
        obj.put("event_memo", JSONObject()).put("mp_league_has_90pct", JSONObject())
        clearPass(obj)
        atomicWrite(memo(filesDir), obj.toString())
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
            if (root.optJSONObject("overlay")?.opt("allow_pass_free_refill") == true) clearPass(account)
        }
        val changed = json != null && json != config.carPriorityOverridesJson
        if (filesDir != null) {
            val target = priorities(filesDir)
            val previous = if (json != null && account != null && target.exists()) target.readText() else null
            if (json != null) atomicWrite(target, json)
            try {
                if (account != null) atomicWrite(memo(filesDir), account.toString())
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
