package com.ma9.host.runtime

import org.json.JSONObject

/** An event preference is not a blanket permission for another task, queue or launch. */
internal object TicketRefillPolicy {
    data class Request(
        val task: String, val event: String, val limit: Int, val slot: String = task,
        val cupGrades: List<String> = emptyList(),
    ) {
        val paid: Boolean get() = limit != 0
        val display: String get() {
            val name = (if (cupGrades.isNotEmpty()) OverlayConfigStore.cupLabel(cupGrades)
                else OverlayConfigStore.RACE_OPTIONS.getValue(task).events.getValue(event)) +
                if (slot.startsWith("live:")) " · ${slot.removePrefix("live:")}" else ""
            return when (limit) {
                0 -> "$name · 仅免费补满"
                -1 -> "$name · 蓝币补满不限次，不设总额上限"
                else -> "$name · 最多 $limit 次，最多 ${limit * 50} 蓝币"
            }
        }
    }

    fun request(task: String, params: JSONObject): Request? {
        require(OverlayConfigStore.validHuntRank(task, params)) { "寻车排名只允许 1 局" }
        if (!params.has("ticket_refill")) return null
        val grant = params.optJSONObject("ticket_refill") ?: error("补票设置无效")
        val event = params.opt("event") as? String ?: error("赛事未指定")
        val limit = grant.opt("limit") as? Int ?: error("补票次数无效")
        require(OverlayConfigStore.supportsTicketRefill(task, event) && params.opt("mode") == "race" &&
            grant.length() == 3 && grant.opt("event") == event && !params.has("refill") &&
            (params.opt("rounds") as? Int) in setOf(-1, 1, 5) && limit in -1..99 &&
            grant.opt("mode") == if (limit == 0) "free" else "blue") { "补票设置与本次赛事不符" }
        val slot = (params.opt("live_card_id") as? String)?.let { "live:$it" }
            ?: if (task == "season_events" && event == "rampage") "season_rampage" else task
        return Request(task, event, limit, slot, OverlayConfigStore.cupSubset(params))
    }

    fun requests(
        items: List<OverlayConfigStore.QueuedTask>,
        fromTaskPicker: Boolean,
        selected: (String, String) -> Int?,
    ): List<Request> = requests(items, fromTaskPicker, false, selected)

    fun requests(
        items: List<OverlayConfigStore.QueuedTask>,
        fromTaskPicker: Boolean,
        replay: Boolean,
        selected: (String, String) -> Int?,
    ): List<Request> {
        val ranks = items.filter { it.params.opt("event") == "hunt_rank" }
        require(ranks.distinctBy { it.params.optString("live_card_id") }.size == ranks.size) { "寻车排名不能重复入队" }
        val values = items.mapNotNull { request(it.taskId, it.params) }
        require(values.isEmpty() || if (replay) values.none { it.paid } else fromTaskPicker) {
            "请在悬浮窗的对应赛事中设置补票"
        }
        require(values.map { it.slot to it.event }.distinct().size == values.size) { "同一赛事不能重复授权" }
        require(values.all { selected(it.slot, it.event) == it.limit }) { "赛事或额度已变化，请重新选择" }
        return values
    }

    /** Subtract only verified receipts from the current pass's original grant. */
    fun applyRemaining(params: JSONObject, paidUsed: Long) {
        val grant = params.optJSONObject("ticket_refill") ?: return
        val limit = grant.getInt("limit")
        if (limit == -1) return
        require(paidUsed in 0L..limit.toLong())
        val left = limit - paidUsed.toInt()
        grant.put("limit", left).put("mode", if (left == 0) "free" else "blue")
    }

    fun resultMatches(task: String, params: JSONObject, report: JSONObject?): Boolean {
        val grant = runCatching { request(task, params) }.getOrElse { return false }
        if (grant == null) return report?.has("ticket_refill") != true
        val record = report?.optJSONObject("ticket_refill") ?: return false
        val paid = record.opt("paid_used") as? Int ?: return false
        val free = record.opt("free_used") as? Int ?: return false
        val debit = record.opt("blue_spent") as? Int ?: return false
        return record.opt("event") == grant.event && record.opt("limit") == grant.limit &&
            record.opt("mode") == (if (grant.paid) "blue" else "free") &&
            record.opt("pending") == false && paid >= 0 && free >= 0 && debit >= 0 &&
            (grant.limit == -1 || paid <= grant.limit) && debit.toLong() <= 50L * paid
    }
}
