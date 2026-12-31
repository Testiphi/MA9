package com.ma9.host.runtime

import org.json.JSONArray
import org.json.JSONObject

internal class CarPriorityOverrides {
    class Selection {
        val ordered = mutableListOf<CarRef>()
        val blocked = mutableListOf<CarRef>()
        var waitForFuel = false

        fun toggle(car: CarRef, blacklist: Boolean) {
            val target = if (blacklist) blocked else ordered
            if (!target.removeAll { it.id == car.id }) {
                (if (blacklist) ordered else blocked).removeAll { it.id == car.id }
                target.add(car)
            }
        }

        fun encode(trial: Boolean): JSONObject = JSONObject().apply {
            fun write(prefix: String, cars: List<CarRef>) {
                put("${prefix}_ids", JSONArray(cars.map { it.id }))
                put("${prefix}_titles", JSONArray(cars.map { it.title }))
            }
            write(if (trial) "preferred" else "ordered", ordered)
            if (trial) write("blacklisted", blocked)
            put("empty_fuel_behavior", if (waitForFuel) "wait_selected" else "fallback_auto")
        }

        fun read(obj: JSONObject, trial: Boolean) {
            val seen = mutableSetOf<String>()
            fun list(prefix: String): List<CarRef> {
                val ids = obj.getJSONArray("${prefix}_ids")
                val titles = obj.getJSONArray("${prefix}_titles")
                require(ids.length() == titles.length())
                return List(ids.length()) { i ->
                    val id = ids.get(i) as String
                    val title = titles.get(i) as String
                    require(id.startsWith("car_") && seen.add(id) && title.isNotBlank())
                    CarRef(id, title)
                }
            }
            ordered.addAll(list(if (trial) "preferred" else "ordered"))
            if (trial) blocked.addAll(list("blacklisted"))
            waitForFuel = when (obj.getString("empty_fuel_behavior")) {
                "wait_selected" -> true
                "fallback_auto" -> false
                else -> error("空油行为无效")
            }
        }
    }

    private val entries = modes.mapValues { (_, groups) -> groups.associateWith { Selection() } }
    fun group(mode: String) = entries.getValue(mode)

    fun json() = JSONObject().apply {
        for ((mode, groups) in entries) {
            if (groups.size == 1) put(mode, groups.getValue("").encode(mode == "mp2_trial"))
            else put(mode, JSONObject().apply {
                for ((key, selection) in groups) put(key, selection.encode(false))
            })
        }
    }

    companion object {
        val leagues = linkedMapOf("bronze" to "青铜", "silver" to "白银", "gold" to "黄金", "platinum" to "白金", "legend" to "传奇")
        private val modes = mapOf(
            "loot" to listOf(""), "credits" to listOf(""), "cups" to OverlayConfigStore.CUP_GRADES,
            "hunt" to listOf(""), "condition" to listOf(""), "mp1" to leagues.keys.toList(),
            "mp2_trial" to listOf(""),
        )
        fun decode(obj: JSONObject) = CarPriorityOverrides().apply {
            for ((mode, groups) in entries) {
                val node = obj.getJSONObject(mode)
                for ((key, selection) in groups) {
                    selection.read(if (key.isEmpty()) node else node.getJSONObject(key), mode == "mp2_trial")
                }
            }
        }
    }
}
