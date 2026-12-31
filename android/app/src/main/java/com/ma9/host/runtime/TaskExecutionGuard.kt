package com.ma9.host.runtime

import android.content.SharedPreferences
import org.json.JSONArray
import org.json.JSONObject

/**
 * One engine binding per queue instance. Split batches may re-enter the same implementation
 * sequentially. Pending starts require matching settlement or verified engine reentry.
 * This marker is an interlock, never a substitute for the engine-owned StartLedger.
 */
internal class TaskExecutionGuard(private val storage: SharedPreferences) {
    private val bindings = mutableMapOf<String, Boolean>()
    private val dispatcher = Any()

    private fun owner(channel: String, id: String, params: JSONObject) = JSONArray()
        .put(channel).put(id).put(params.optString("event")).put(params.optBoolean("use_state_engine")).toString()

    // Only the host can request this check. A task named clear_interrupted has no special privileges.
    fun recoverInterrupted(channel: String, onlyIfPending: Boolean, probe: (String) -> JSONObject): JSONObject? {
        val task = if (onlyIfPending) "verify_interrupted_at_menu" else "clear_interrupted"
        val pending = synchronized(lock) {
            check(active == null) { "任务仍在运行，不能清除中断锁" }
            val saved = storage.getString(PENDING, null)
            if (saved == null && onlyIfPending) return null
            check(saved == null || JSONArray(saved).opt(0) == channel) { "请切回上局游戏渠道核对中断记录" }
            recoveryCandidate = null
            active = task
            saved
        }
        try {
            val result = probe(task)
            val report = result.optJSONObject("report")
            check(result.opt("task_id") == task && result.opt("ok") == true &&
                result.opt("status") == "completed" && report?.opt("archived") is Boolean &&
                (!onlyIfPending || report.opt("menu_verified") == true) &&
                report.opt("starts_sent") == 0 && QueueResultProof.safeWithoutSpend(result)
            ) { "上局未核验，请回到游戏主页再启动，或在工具页清除中断锁" }
            synchronized(lock) {
                check(storage.getString(PENDING, null) == pending)
                if (pending != null) check(storage.edit().remove(PENDING).commit())
            }
            return result
        } finally {
            synchronized(lock) { active = null }
        }
    }

    fun execute(channel: String, id: String, params: JSONObject, run: () -> JSONObject): JSONObject {
        val key = owner(channel, id, params)
        synchronized(lock) {
            check(active == null && id.isNotBlank()) { "任务实例正在运行，不能重复启动" }
            val pending = storage.getString(PENDING, null)
            check(pending == null || pending == key && params.opt("mode") == "settle") {
                "上局发车未结清，禁止切换任务或清空账本，请先核对原赛事"
            }
            val stateEngine = params.optBoolean("use_state_engine")
            check(bindings.getOrPut(id) { stateEngine } == stateEngine) { "同一任务不能切换执行引擎" }
            recoveryCandidate = null
            active = key
        }
        try {
            val result = run()
            if (QueueResultProof.pendingLedger(result)) {
                check(storage.edit().putString(PENDING, key).commit())
            } else if (params.opt("mode") == "settle") {
                synchronized(lock) { recoveryCandidate = dispatcher to key }
            }
            return result
        } finally {
            synchronized(lock) { active = null }
        }
    }

    fun verifiedSettlement(channel: String, id: String, params: JSONObject) = synchronized(lock) {
        val key = owner(channel, id, params)
        if (params.opt("mode") == "settle" && recoveryCandidate == (dispatcher to key) &&
            storage.getString(PENDING, null) == key) {
            check(active == null && storage.edit().remove(PENDING).commit())
            recoveryCandidate = null
        }
    }

    private companion object {
        const val PENDING = "pending_start_owner"
        // A replacement foreground service must not race a still-unwinding worker.
        val lock = Any()
        var active: String? = null
        // A newer dispatch, even from a replacement service, invalidates an outstanding acknowledgement.
        var recoveryCandidate: Pair<Any, String>? = null
    }
}
