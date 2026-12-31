package com.ma9.host.overlay

import org.json.JSONObject
import java.io.File
import java.io.RandomAccessFile

/** Projects the recent local engine journal into a bounded list of known diagnostic facts. */
internal object DiagnosticEngineJournal {
    // Keep the ten-round acceptance run, including stage changes and race receipts.
    // The raw input stays local. The export still consists solely of projected fields.
    const val MAX_EVENTS = 960
    const val MAX_OUTPUT_BYTES = 144 * 1024
    internal const val MAX_TAIL_BYTES = 256 * 1024
    private const val MAX_LINE_CHARS = 4096

    data class Canvas(
        val width: Int,
        val height: Int,
        val safeLeft: Int,
        val safeRight: Int,
        val versionName: String,
        val versionCode: Int,
        val revision: String = "",
    )

    private val eventNames = setOf(
        "job", "job_end", "state", "page", "relocated", "press", "veto", "hold", "gap", "stage_result",
        "not_sent", "track", "race", "route_bound", "route_quality", "route_unavailable", "ticket_reconcile", "end", "uncredited", "guarded",
        "recover", "frozen", "exhausted", "account_in_use", "no_picture", "board_unreadable",
        "input_suspended", "input_resumed", "input_suspend_timeout", "campaign_end", "client_restart",
        "dispatch", "loot_start_check", "loot_return_wallet", "loot_progress", "loot_booked", "loot_report",
        "gallery_swipe", "gallery_blocked", "gallery_ticket_review", "gallery_intro_review", "exception", "picker_step", "choice",
        "round_report", "hunt_board", "hunt_progress", "fuel_fast_forward", "loot_car_mismatch",
        "condition_card", "condition_gallery", "daily_gallery",
    )
    private val states = setOf(
        "approach", "gallery_seek", "hub", "lobby", "choose", "launch", "matching", "drive",
        "settle", "reconcile", "refused", "ready", "play", "collect", "recover", "inspect",
        "observe", "return", "done", "entry_wait", "hunt_scan", "condition_scan", "tickets_empty",
    )
    private val modes = setOf(
        "classic", "weekend", "trial", "daily_loot", "daily_events", "season_events",
        "daily.cups", "daily.hunt", "daily.condition", "loot", "free_rewards",
        "multiplayer", "gauntlet", "preview", "race", "daily.loot", "daily.hunt_native",
        "series.trial", "series.weekend",
    )
    private val failureCodes = setOf(
        "detail_back_failed", "garage_unexpected_page", "gallery_search_unconfirmed", "season_tab_unconfirmed",
        "season_event_ended", "stop_unranked", "swipe_opened_detail_recovered", "d_grade_bound_reached",
    )
    private val inputReasons = setOf(
        "unstable", "no_control", "gap", "no_page", "start_permit", "spending_label", "start_label",
        "hazard_page", "label_not_allowed", "spending_dialog", "risk_purchase_panel", "risk_unsafe_control",
        "risk_veto", "not_seen",
    )
    private val pickerReasons = setOf(
        "garage_cards_unreadable", "no_car_with_fuel", "uncertain_cards_seen", "scan_not_at_end",
        "max_swipes_exceeded", "selected_ready", "fuel_skip_budget", "fuel_return_unconfirmed",
        "detail_back_failed", "garage_unexpected_page", "swipe_opened_detail_recovered", "d_grade_bound_reached",
        "short_list_origin", "car_not_ready", "score_below_threshold", "touchdrive_switch_failed",
    )
    private val pickerCounters = listOf(
        "visible", "ready_count", "no_fuel_count", "locked_count", "higher_league_count", "uncertain",
        "swipes", "rewinds", "ready_cards", "no_fuel", "locked", "higher_league",
    )
    private val entryStates = setOf(
        "enter_ready", "claim_ready", "no_green_button", "button_occluded_by_overlay", "button_risk_vetoed",
        "claim_not_matched", "title_without_action", "micro_swipe_recovery",
    )
    private val statuses = failureCodes + setOf(
        "completed", "finished", "finished_race", "verified", "booked", "uncredited",
        "unresolved", "pending", "failed", "stopped", "skipped", "fault", "lost",
        "timed_out", "timeout", "start_timeout", "max_duration", "unconfirmed", "interrupt", "interrupted", "partial", "safe_stop",
        "safety_stopped", "detected", "done", "success", "refused", "rejected",
        "exhausted", "empty", "limit", "transient", "unavailable", "uncertain", "unknown",
        "round", "round_limit", "goal", "halted", "preview", "missing", "closed", "withheld", "cycle_withheld",
        "loot_hub_unreadable", "loot_entry_unconfirmed", "gallery_risk", "gallery_uncertain",
        "gallery_input_unconfirmed", "screen_frozen", "screen_unreadable", "run_deadline",
        "loot_detail_unconfirmed", "start_not_ready", "daily_event_unavailable", "refueled", "skip",
        "loot_ticket_not_free", "loot_selection_unconfirmed", "loot_car_mismatch", "car_not_ready",
        "chosen_car_not_identified", "another_car",
    )
    private val methods = setOf(
        "ocr", "loading_ocr", "loading_ocr_weekly", "roi_ocr", "full_ocr", "template", "visual",
        "loading", "candidates", "exact", "cached", "strategy", "smart_drive", "scheduled_weekday",
        "manual_replay", "replay", "generic_td", "fallback", "known_track", "fallback_track",
    )
    private val knownValues = mapOf(
        "state" to states,
        "previous" to states,
        "page" to setOf(
            "home", "menu", "hub", "lobby", "series", "garage", "detail", "loading", "matching",
            "race", "standings", "solo_result", "result", "rewards", "offer", "reveal", "unknown",
            "daily_gallery", "daily_event_garage", "daily_cups_hub", "daily_hunt_hub", "condition_event_hub",
            "loot_garage", "loot_hub", "account_conflict", "connection_error", "server_error", "pause",
            "receipt", "triple_offer", "mp_garage", "credits_detail", "garage_hub", "notice", "maintenance",
        ),
        "risk" to setOf("CLEAR", "GLYPH", "ASK", "NOUN", "OFFER", "DIALOG"),
        "job" to modes,
        "mode" to modes,
        "name" to (states + modes),
        "status" to statuses,
        "kind" to statuses,
        "result" to statuses,
        "settlement" to statuses,
        "effect" to setOf("open", "back", "dismiss", "receive", "claim", "start_race", "select", "continue"),
        "fault" to setOf("client", "input", "spending", "transient", "network", "server", "conflict", "storage",
            "lost", "stuck", "refused", "session", "wallet", "start_unknown", "host", "bug"),
        "stage" to setOf("run", "account_recheck", "start_recheck", "capture", "viewport", "page",
            "control", "business", "input", "transition"),
        "cause" to failureCodes + setOf("frame_timeout", "projection_unavailable", "geometry_changed", "capture_busy",
            "ocr_unavailable", "capture_unbound", "unclassified", "trial_context", "trial_surface",
            "timer_anchors", "trial_rows", "trial_copy", "trial_geometry", "trial_heading", "trial_alignment",
            "trial_reread", "trial_changed", "trial_no_body", "wallet_unreadable", "map_conflict",
            "map_missing", "map_single", "early_hud", "canvas_changed", "no_change", "unknown_page",
            "ambiguous_page", "risk_blocked", "no_control", "car_conflict", "fuel_unreadable", "ticket_uncertain",
            "capture_stride", "capture_format", "capture_size", "capture_blank", "capture_stale", "capture_buffer",
            "suspended", "manual_stop", "pending_start", "return_verified", "result_pending", "result_unverified"),
        "choice" to setOf("ready", "unsure", "empty"),
        "field" to setOf("figures", "score", "tank", "fuel"),
        "risk_band" to setOf("header", "description", "tile_timer", "tile_body", "multiple", "unlocated"),
        "action" to setOf("pick", "scroll_next", "scroll_prev", "empty", "unsure", "enter", "preview"),
        "target" to setOf("ps_trial", "ps_debut", "condition"),
        "style" to setOf("stunt", "speed"),
        "decision" to methods,
        "method" to methods,
        "recognition" to methods,
        "ocr_mode" to methods,
        "route" to methods,
        "source" to setOf("result", "balance", "visual", "ocr"),
        "verdict" to setOf("sent", "unsure", "hold", "veto"),
        "control" to setOf("选车", "发车", "错失机会", "继续", "返回", "战利品卡片", "战利品入口", "自动领取",
            "关闭引导", "探索赛事", "票券发车", "赛事入口", "卡片预览", "预览赛事卡"),
    )
    private val knownFlags = setOf("settled", "verified", "delivered", "done", "takeover",
        "zero_ticket", "race_in_flight", "rechecked", "reused", "playable", "ready", "blue_read", "coins_read",
        "sent", "timer_check", "swept", "confirmed", "figures_read", "fuel_read", "td_on")
    private val raceReasons = setOf(
        "screen:result", "screen:standings", "screen:pause", "screen:rewards", "screen:rank_change",
        "screen:connection_error", "screen:server_error", "screen:account_conflict", "screen:offer",
        "max_duration_exceeded", "tasker_stopping", "race_hud_not_detected", "huawei_overlay",
        "hud_not_restored", "result_before_entry", "hud_lost_without_result", "hud_absent_after_race",
        "server_connection_unknown", "input_channel_disconnected", "account_conflict",
    )
    private val routeReasons = setOf(
        "route_missing", "track_unrecognized", "joining", "no_progress", "no_actions",
        "input_unconfirmed", "route_mismatch", "route_incomplete",
    )
    private val receiptReasons = setOf("another_session", "delivery_unconfirmed", "no_result", "no_income",
        "balance_unreadable", "balance_disagrees", "reward_input_unconfirmed", "duplicate", "no_open_start",
        "user_session_reentered")
    private val versionPattern = Regex("""v?\d{1,4}(\.\d{1,4}){1,4}(-(alpha|beta|rc)([.-]\d{1,4})?)?(-debug)?""")

    private fun project(field: (String) -> Any?): String? {
        val kind = field("event") as? String ?: return null
        if (kind !in eventNames) return null
        val fields = mutableListOf("\"event\":\"$kind\"")
        for ((key, vocabulary) in knownValues) {
            if (kind == "route_bound" && key == "kind") continue
            val value = field(key) as? String ?: continue
            if (value in vocabulary) fields += "\"$key\":\"$value\""
        }
        for (key in knownFlags) {
            val value = field(key) as? Boolean ?: continue
            fields += "\"$key\":$value"
        }
        if (kind in setOf("job", "loot_report", "round_report", "exception", "no_picture", "gallery_blocked", "campaign_end")) {
            // Match a tester’s reported time without exporting the date, session or full timestamp.
            val at = (field("at") as? Number)?.toDouble()
            if (at != null && at.isFinite() && at in 1_500_000_000.0..4_102_444_800.0) {
                fields += "\"utc_second\":${at.toLong() % 86400}"
            }
        }
        if (kind in setOf("daily_gallery", "gallery_blocked", "stage_result", "page")) {
            val entry = field("entry_state") as? String
            if (entry in entryStates) fields += "\"entry_state\":\"$entry\""
        }
        val picker = kind == "choice" || kind == "picker_step"
        val pages = knownValues.getValue("page")
        val explicitPage = (field("unexpected_page") as? String)?.takeIf { it in pages }
        val pickerReason = if (picker) field("reason") as? String else null
        val inferredPage = pickerReason?.takeIf { it.substringBefore(':') in pickerReasons }
            ?.substringAfter(':', "")?.takeIf { it in pages }
        (explicitPage ?: inferredPage)?.let { fields += "\"unexpected_page\":\"$it\"" }
        if (picker) {
            for (key in pickerCounters) addCounter(fields, key, field(key), 0..1000)
        }
        if (kind == "exhausted") {
            for (key in listOf("polls", "inputs", "held")) addCounter(fields, key, field(key), 0..2000)
        }
        if (kind == "stage_result") {
            for (key in listOf("capture_ms", "ocr_ms", "elapsed_ms")) addCounter(fields, key, field(key), 0..300_000)
            for (key in listOf("canvas_width", "canvas_height", "content_left", "content_right",
                "safe_left", "safe_right", "attempts", "samples")) addCounter(fields, key, field(key), 0..8192)
        }
        if (kind == "choice" && field("choice") == "ready") {
            val fuel = field("fuel") as? Int
            val capacity = field("capacity") as? Int
            if (capacity != null && capacity > 0 && fuel != null && fuel > 0) {
                fields += "\"fuel\":$fuel"
                fields += "\"capacity\":$capacity"
            }
        }
        if (kind == "hold" || kind == "veto") {
            val raw = field("reason") as? String
            val reason = when {
                raw in inputReasons -> raw
                raw?.startsWith("no_control:") == true -> "no_control"
                raw in setOf("risk:unconfirmed_menu", "risk:unsafe_control", "risk:purchase_panel",
                    "risk:spending_dialog", "risk:hazard_page", "risk:label_not_allowed") -> raw
                raw?.startsWith("risk:") == true -> "risk_veto"
                else -> null
            }
            if (reason != null) fields += "\"reason\":\"$reason\""
        }
        if (kind in setOf("race", "route_unavailable", "route_quality", "uncredited", "choice", "picker_step", "client_restart", "gallery_blocked")) {
            val raw = field("reason") as? String
            val reason = if (picker) raw?.substringBefore(':') else raw
            val choices = when (kind) {
                "race" -> raceReasons
                "uncredited" -> receiptReasons
                "choice", "picker_step" -> pickerReasons
                "client_restart" -> setOf("input_disconnected", "restart_unavailable")
                "gallery_blocked" -> failureCodes + setOf("gallery_risk", "gallery_uncertain")
                else -> routeReasons
            }
            if (reason != null && reason in choices) fields += "\"reason\":\"$reason\""
        }
        if (kind == "race") {
            addCounter(fields, "progress", field("progress"), 0..100)
            addCounter(fields, "fired", field("fired"), 0..25_000)
            for (key in listOf("planned", "missed", "input_failures")) addCounter(fields, key, field(key), 0..25_000)
            val counts = field("touch_counts") as? JSONObject
            for (key in listOf("route_swipe_left", "route_swipe_right", "route_swipe_failed", "drift_down",
                "drift_up", "release_failed", "nitro_tap", "nitro_double_tap")) {
                addCounter(fields, key, counts?.opt(key), 0..25_000)
            }
        }
        if (kind == "loot_return_wallet" || kind == "loot_start_check") {
            addCounter(fields, "samples", field("samples"), 0..1000)
            for (key in listOf("capture_ms", "ocr_ms", "watched_ms")) addCounter(fields, key, field(key), 0..300_000)
        }
        if (kind == "round_report") {
            for (key in listOf("rounds_settled", "starts_sent")) addCounter(fields, key, field(key), 0..10_000)
        }
        if (kind in setOf("ticket_reconcile", "hunt_board", "hunt_progress")) {
            val flags = when (kind) {
                "ticket_reconcile" -> listOf("ok", "cup_win")
                "hunt_board" -> listOf("complete")
                else -> listOf("blueprint_progress", "top")
            }
            for (key in flags) (field(key) as? Boolean)?.let { fields += "\"$key\":$it" }
            if (kind == "ticket_reconcile") {
                addCounter(fields, "ticket_cost", field("ticket_cost"), 1..2)
                addCounter(fields, "tickets_spent_net", field("tickets_spent_net"), 0..2)
                val delta = field("blue_delta")
                if (delta is Int || delta is Long) fields += "\"blue_dropped\":${(delta as Number).toLong() < 0}"
            } else {
                val names = if (kind == "hunt_board") listOf("priority", "targets") else listOf("met", "total")
                for (key in names) addCounter(fields, key, field(key), 0..100)
                if (kind == "hunt_progress") addCounter(fields, "gap_ms", field("gap_ms"), 0..300_000)
            }
        }
        if (kind == "loot_progress" || kind == "loot_report") {
            addCounter(fields, "unknown_coin_rounds", field("unknown_coin_rounds"), 0..10_000)
            for (key in listOf("rounds_settled", "starts_sent")) addCounter(fields, key, field(key), 0..10_000)
            for (key in listOf("coins_earned", "coins_per_hour")) addCounter(fields, key, field(key), 0..10_000_000)
        }
        if (kind == "loot_booked") {
            for (key in listOf("blue_delta", "passive_blue")) addCounter(fields, key, field(key), 0..10_000)
            addCounter(fields, "race_coins", field("race_coins"), 0..20_000)
            for (key in listOf("passive_coins", "coin_delta")) addCounter(fields, key, field(key), 0..5_000_000)
        }
        if (kind == "route_bound") {
            val routeKind = field("kind") as? String
            if (routeKind in setOf("replay", "strategy", "smart_drive")) fields += "\"kind\":\"$routeKind\""
            addCounter(fields, "event_id", field("event_id"), 1..1_000_000_000)
            addCounter(fields, "actions", field("actions"), 0..25_000)
        }
        return fields.joinToString(",", "{", "}")
    }

    private fun addCounter(fields: MutableList<String>, key: String, raw: Any?, range: IntRange) {
        val value = when (raw) {
            is Int -> raw.toLong()
            is Long -> raw
            else -> return
        }
        if (value >= range.first && value <= range.last) fields += "\"$key\":$value"
    }

    private fun canvasLine(canvas: Canvas): String {
        val fields = mutableListOf("\"event\":\"bundle_context\"", "\"schema_version\":1")
        if (canvas.width in 1..8192 && canvas.height in 1..8192) {
            fields += "\"canvas_width\":${canvas.width}"
            fields += "\"canvas_height\":${canvas.height}"
            if (canvas.safeLeft in 0 until canvas.width && canvas.safeRight in 0 until (canvas.width - canvas.safeLeft)) {
                fields += "\"safe_inset_left_720p\":${canvas.safeLeft}"
                fields += "\"safe_inset_right_720p\":${canvas.safeRight}"
            }
        }
        if (versionPattern.matches(canvas.versionName)) fields += "\"app_version\":\"${canvas.versionName}\""
        if (canvas.versionCode in 1..10_000_000) fields += "\"app_version_code\":${canvas.versionCode}"
        if (canvas.revision.matches(Regex("[0-9a-f]{7,12}"))) fields += "\"revision\":\"${canvas.revision}\""
        return fields.joinToString(",", "{", "}")
    }

    fun collect(
        dataRoot: File,
        canvas: Canvas,
        decode: (String) -> ((String) -> Any?) = ::decodeJson,
    ): String {
        val current = File(dataRoot, "debug/engine/journal.jsonl")
        val rotated = File(dataRoot, "debug/engine/journal.old.jsonl")
        val recent = readProjected(dataRoot, current, decode)
        val previous = if (recent.size < MAX_EVENTS) readProjected(dataRoot, rotated, decode) else emptyList()
        val header = canvasLine(canvas)
        var bytes = header.toByteArray(Charsets.UTF_8).size + 1
        val retained = mutableListOf<String>()
        for (line in (previous + recent).asReversed().take(MAX_EVENTS)) {
            val additional = line.toByteArray(Charsets.UTF_8).size + 1
            if (bytes + additional > MAX_OUTPUT_BYTES) break
            retained += line
            bytes += additional
        }
        return (listOf(header) + retained.asReversed()).joinToString("\n", postfix = "\n")
    }

    private fun readProjected(dataRoot: File, file: File, decode: (String) -> ((String) -> Any?)): List<String> =
        runCatching {
            val expected = File(dataRoot.canonicalFile, "debug/engine/${file.name}")
            if (file.canonicalFile != expected || !file.isFile) return@runCatching emptyList()
            readTail(file).lineSequence()
                .filter { it.isNotBlank() && it.length <= MAX_LINE_CHARS }
                .mapNotNull { line -> runCatching { project(decode(line)) }.getOrNull() }
                .fold(mutableListOf<String>()) { rows, line ->
                    val repeated = line.startsWith("{\"event\":\"hold\"") || line.startsWith("{\"event\":\"page\"")
                    if (!repeated || rows.lastOrNull() != line) rows.add(line)
                    rows
                }.takeLast(MAX_EVENTS)
        }.getOrDefault(emptyList())

    private fun readTail(file: File): String = RandomAccessFile(file, "r").use { input ->
        val end = input.length()
        val start = (end - MAX_TAIL_BYTES).coerceAtLeast(0L)
        input.seek(start)
        val bytes = ByteArray((end - start).toInt())
        input.readFully(bytes)
        val preceding = if (start > 0) bytes.indexOf(10.toByte()) + 1 else 0
        val lastNewline = bytes.lastIndexOf(10.toByte())
        if (lastNewline < preceding || (start > 0 && preceding == 0)) "" else {
            bytes.decodeToString(preceding, lastNewline + 1)
        }
    }

    private fun decodeJson(line: String): (String) -> Any? {
        val value = JSONObject(line)
        return { key -> value.opt(key) }
    }
}
