package com.ma9.host.overlay

import android.content.Context
import org.json.JSONObject
import java.io.File
import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneOffset

internal object LiveEventsRegistry {
    private const val SOURCE = "data/sources/live_events.json"
    private val beijing = ZoneOffset.ofHours(8)

    data class Card(
        val id: String, val category: String, val title: String, val subtitle: String,
        val eventKey: String, val keyword: String, val priorityCars: List<String>,
        val rounds: Int, val stage: Int, val stopOnFiniteDone: Boolean,
        val start: Instant?, val end: Instant?, val openWeekdays: Set<Int>,
    ) {
        val slotId get() = "live:$id"
        val runtimeTaskId get() = when (category) {
            "special" -> "season_events"
            "treasure" -> "treasure_hunt"
            else -> "daily_events"
        }

        fun active(now: Instant) = (start == null || now >= start) && (end == null || now < end)
        fun open(now: Instant) = active(now) &&
            (openWeekdays.isEmpty() || now.atOffset(beijing).dayOfWeek.value in openWeekdays)
    }

    private fun JSONObject.string(key: String) = (opt(key) as? String)?.trim().orEmpty()

    private fun JSONObject.time(key: String): Instant? {
        if (isNull(key)) return null
        val value = getString(key).trim().replace(' ', 'T').ifEmpty { return null }
        return runCatching { OffsetDateTime.parse(value).toInstant() }.getOrElse {
            LocalDateTime.parse(value).toInstant(beijing)
        }
    }

    private fun parse(raw: String): List<Card>? {
        val array = JSONObject(raw).optJSONArray("seasonal_cards") ?: return null
        val cards = mutableListOf<Card>()
        for (i in 0 until array.length()) {
            val obj = array.optJSONObject(i) ?: continue
            if (obj.opt("enabled") != true) continue
            val id = obj.string("id")
            val title = obj.string("title")
            val category = obj.string("category")
            if (id.isEmpty() || title.isEmpty() || cards.any { it.id == id }) continue
            val event = when (category) {
                "hunt", "hunt_rank" -> obj.string("event_key").ifEmpty { category }
                "condition", "special", "treasure" -> category
                else -> continue
            }
            val cars = obj.optJSONArray("priority_cars")
            val priorities = cars?.let { list -> List(list.length()) { list.optString(it).trim() } }
                .orEmpty().filter { it.isNotEmpty() }
            val weekdays = obj.optJSONArray("open_weekdays")?.let { days ->
                List(days.length()) { days.optInt(it) }.toSet()
            }.orEmpty()
            if (weekdays.any { it !in 1..7 }) continue
            val card = runCatching {
                Card(id, category, title, obj.string("subtitle"), event, obj.string("keyword"), priorities,
                    obj.optInt("default_rounds", 1).takeIf { it == -1 || it in 1..999 } ?: 1,
                    obj.optInt("stage").takeIf { it in 1..30 } ?: 0, obj.optBoolean("stop_on_finite_done", true),
                    obj.time("start_at"), obj.time("end_at"), weekdays)
            }.getOrNull() ?: continue
            cards.add(card)
        }
        return cards
    }

    // A valid empty array explicitly withdraws all cards. Only unreadable/missing catalogs fall back.
    internal fun read(root: File, asset: () -> String): List<Card> {
        val file = File(root, "overrides/$SOURCE")
        if (file.isFile) runCatching { parse(file.readText()) }.getOrNull()?.let { return it }
        return runCatching { parse(asset()) }.getOrNull().orEmpty()
    }

    @Volatile private var cached: List<Card>? = null

    @Synchronized
    fun load(context: Context, refresh: Boolean = false): List<Card> {
        if (!refresh) cached?.let { return it }
        return read(File(context.filesDir, "ma9_data")) {
            context.assets.open("ma9_bundle/$SOURCE").bufferedReader().use { it.readText() }
        }.also { cached = it }
    }
}
