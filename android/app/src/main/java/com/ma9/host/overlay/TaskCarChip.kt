package com.ma9.host.overlay

import com.ma9.host.runtime.CarPriorityOverrides
import com.ma9.host.runtime.CarSlotRangeParser
import com.ma9.host.runtime.OverlayConfigStore

internal object TaskCarChip {
    fun mode(id: String, category: String? = null): String? = when (OverlayConfigStore.storageId(id)) {
        "daily_loot" -> "loot"
        "daily_credits" -> "credits"
        "daily_cups" -> "cups"
        "daily_hunt" -> "hunt"
        "daily_condition", "season_events" -> "condition"
        "mp_classic" -> "mp1"
        "mp_trial" -> "mp2_trial"
        "mp_weekend", "season_rampage" -> "slots"
        else -> when (category) {
            "hunt", "hunt_rank" -> "hunt"
            "condition", "special" -> "condition"
            else -> null
        }
    }

    fun label(
        mode: String, priorities: CarPriorityOverrides, spec: String, classicCustom: Boolean, season: Boolean = false,
    ): String {
        val groups = if (mode == "slots") emptyList() else priorities.group(mode).values
        val count = groups.sumOf { it.ordered.size }
        val blocked = groups.sumOf { it.blocked.size }
        val slots = CarSlotRangeParser.parse(spec, maxSlot = if (season) 200 else 500).slots.size
        return "🚗 " + when {
            slots > 0 -> "自定义顺位 $slots 辆"
            count > 0 -> "优先 $count 辆 · 设车"
            blocked > 0 -> "排除 $blocked 辆 · 设车"
            classicCustom -> "自定义段位车单 · 修改"
            else -> "默认选车 · 点此设车"
        }
    }
}
