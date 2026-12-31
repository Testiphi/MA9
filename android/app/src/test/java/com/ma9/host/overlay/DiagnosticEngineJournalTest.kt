package com.ma9.host.overlay

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class DiagnosticEngineJournalTest {
    @get:Rule val temp = TemporaryFolder()

    private fun export(rows: List<JSONObject>): List<JSONObject> {
        val file = temp.newFile("debug/engine/journal.jsonl")
        file.writeText(rows.joinToString("\n", postfix = "\n"))
        val text = DiagnosticEngineJournal.collect(temp.root, DiagnosticEngineJournal.Canvas(1280, 720, 0, 0, "0.2.5-beta", 112))
        assertFalse(text.contains("private"))
        return text.trim().lines().drop(1).map { JSONObject(it) }
    }

    @Test fun safeMenuPagesSurviveAndDynamicNamesAreDropped() {
        temp.newFolder("debug", "engine")
        val pages = listOf("lobby", "mp_garage", "loot_garage", "daily_gallery", "credits_detail",
            "garage_hub", "notice", "maintenance")
        val rows = export((pages + "private").map { JSONObject().put("event", "page").put("page", it) })
        assertEquals(pages, rows.mapNotNull { it.opt("page") })
    }

    @Test fun holdAndVetoKeepOnlyKnownInputReasonsAndStripDynamicDetails() {
        temp.newFolder("debug", "engine")
        val reasons = listOf("unstable", "no_control", "gap", "no_page", "start_permit", "spending_label",
            "start_label", "hazard_page", "label_not_allowed", "spending_dialog", "risk_purchase_panel",
            "risk_unsafe_control", "risk_veto", "not_seen")
        val cases = reasons.map { it to it } + listOf(
            "risk:unconfirmed_menu" to "risk:unconfirmed_menu", "risk:unsafe_control" to "risk:unsafe_control",
            "risk:unsafe_control:private" to "risk_veto",
            "no_control:private:menu" to "no_control", "risk:private" to "risk_veto",
            "unstable:private" to null, "risk_private" to null, "private" to null,
        )
        // Alternate event kinds so consecutive rejected holds are not deduplicated.
        val rows = cases.flatMap { (raw, _) ->
            listOf("hold", "veto").map { JSONObject().put("event", it).put("reason", raw) }
        } + JSONObject().put("event", "press").put("reason", "unstable")
        val projected = export(rows)
        assertEquals(rows.size, projected.size)
        for ((index, row) in projected.withIndex()) {
            assertEquals(rows[index].getString("event"), row.getString("event"))
            assertEquals(cases.getOrNull(index / 2)?.second, row.opt("reason"))
        }
    }

    @Test fun pickerProjectionKeepsOnlyKnownReasonsPagesAndBoundedIntegers() {
        temp.newFolder("debug", "engine")
        val reasons = listOf("garage_cards_unreadable", "no_car_with_fuel", "uncertain_cards_seen",
            "scan_not_at_end", "max_swipes_exceeded", "selected_ready", "fuel_skip_budget",
            "fuel_return_unconfirmed", "detail_back_failed", "garage_unexpected_page",
            "swipe_opened_detail_recovered", "d_grade_bound_reached", "short_list_origin",
            "car_not_ready", "score_below_threshold", "touchdrive_switch_failed")
        val keys = listOf("visible", "ready_count", "no_fuel_count", "locked_count", "higher_league_count",
            "uncertain", "swipes", "rewinds", "ready_cards", "no_fuel", "locked", "higher_league")
        val rows = listOf("choice", "picker_step").flatMap { kind ->
            reasons.map { reason ->
                JSONObject().put("event", kind).put("choice", "unsure")
                    .put("reason", reason + if (reason == "garage_unexpected_page") ":menu" else ":private")
                    .apply { keys.forEachIndexed { i, key -> put(key, if (i == 1) 1000 else i) } }
            }
        }
        val rejected = JSONObject().put("event", "choice").put("reason", "private:menu")
            .put("unexpected_page", "private").put("locked", -1).put("visible", 1001)
            .put("ready_count", 0.5).put("rewinds", "7")
        val projected = export(rows + rejected)
        assertEquals(rows.size + 1, projected.size)
        for ((i, original) in rows.withIndex()) {
            val row = projected[i]
            assertEquals(original.getString("reason").substringBefore(':'), row.getString("reason"))
            if (row.getString("reason") == "garage_unexpected_page") assertEquals("menu", row.getString("unexpected_page"))
            else assertFalse(row.has("unexpected_page"))
            for (key in keys) assertEquals(original.get(key), row.get(key))
        }
        assertEquals(1, projected.last().length())
    }

    @Test fun galleryEntriesAndFailureCodesStayEnumerated() {
        temp.newFolder("debug", "engine")
        val states = listOf("enter_ready", "claim_ready", "no_green_button", "button_occluded_by_overlay",
            "button_risk_vetoed", "claim_not_matched", "title_without_action", "micro_swipe_recovery")
        val codes = listOf("detail_back_failed", "garage_unexpected_page", "gallery_search_unconfirmed",
            "season_tab_unconfirmed", "season_event_ended", "stop_unranked",
            "swipe_opened_detail_recovered", "d_grade_bound_reached")
        val rows = listOf("daily_gallery", "gallery_blocked", "stage_result", "page").flatMap { event ->
            states.mapIndexed { i, state ->
                JSONObject().put("event", event).put("entry_state", state).put("cause", codes[i])
                    .put("status", codes[i]).put("reason", codes[i]).put("raw", "private")
            }
        }
        val projected = export(rows)
        assertEquals(rows.size, projected.size)
        for ((i, item) in projected.withIndex()) {
            for (key in listOf("event", "status", "cause", "entry_state")) assertEquals(rows[i].get(key), item.get(key))
            if (item.getString("event") == "gallery_blocked") assertEquals(item.get("cause"), item.get("reason"))
        }
    }
}
