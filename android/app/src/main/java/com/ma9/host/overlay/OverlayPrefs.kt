package com.ma9.host.overlay

import android.content.Context
import android.content.SharedPreferences
import com.ma9.host.Ma9Application
import com.ma9.host.runtime.OverlayConfigStore

/**
 * Overlay-exclusive persisted UI & mobile hangup protection preferences.
 * The task builder owns the shared account policy and its first-run default.
 */
internal class OverlayPrefs internal constructor(
    private val prefs: SharedPreferences,
) {
    constructor(context: Context) : this(
        context.applicationContext.getSharedPreferences(Ma9Application.PREFS_NAME, Context.MODE_PRIVATE),
    )

    companion object {
        const val DOCK_PILL = "pill"
        const val DOCK_BALL = "ball"

        const val THEME_LIGHT = "light"
        const val THEME_DARK = "dark"
        const val THEME_SYSTEM = "system"

        const val LOG_FILTER_ALL = "all"
        const val LOG_FILTER_KEY = "key"
        const val LOG_FILTER_ALERT = "alert"

        const val CONFLICT_STOP = "stop"
        const val CONFLICT_IMMEDIATE = "immediate"
        const val CONFLICT_30M = "30m"
        const val CONFLICT_60M = "60m"
        val VALID_CONFLICT_POLICIES = OverlayConfigStore.VALID_CONFLICT_POLICIES

        private const val KEY_RUN_COLLAPSE_MODE = "overlay_ui_run_collapse_mode"
        private const val KEY_DOCK_MODE = "overlay_ui_dock_mode"
        private const val KEY_DIM_ON_RUN = "overlay_ui_dim_screen_on_run"
        private const val KEY_LOW_BATTERY_PCT = "overlay_ui_low_battery_stop_pct"
        private const val KEY_AUTO_RESET_STATS = "overlay_ui_auto_reset_daily_stats"
        private const val KEY_SHOW_ROADMAP = "overlay_ui_show_locked_roadmap"
        private const val KEY_SHOW_EXPERIMENTAL = "overlay_ui_show_experimental_tasks"
        private const val KEY_THEME_MODE = "overlay_ui_theme_mode"
        private const val KEY_LOG_FILTER = "overlay_ui_log_filter"

        private const val KEY_CUSTOM_PILL_LAND = "overlay_ui_custom_pill_land"
        private const val KEY_PILL_X_LAND = "overlay_ui_pill_x_land"
        private const val KEY_PILL_Y_LAND = "overlay_ui_pill_y_land"
        private const val KEY_CUSTOM_PILL_PORT = "overlay_ui_custom_pill_port"
        private const val KEY_PILL_X_PORT = "overlay_ui_pill_x_port"
        private const val KEY_PILL_Y_PORT = "overlay_ui_pill_y_port"

        private const val KEY_BALL_SIDE_RIGHT = "overlay_ui_ball_side_right"
        private const val KEY_LEGACY_BALL_Y_RATIO = "overlay_ui_ball_y_ratio"
        private const val KEY_CUSTOM_BALL_Y_RATIO = "overlay_ui_custom_ball_y_ratio"
    }

    private val taskConfig = OverlayConfigStore(prefs)

    var dockMode: String
        get() = prefs.getString(KEY_DOCK_MODE, DOCK_PILL) ?: DOCK_PILL
        set(value) {
            val clean = if (value == DOCK_BALL) DOCK_BALL else DOCK_PILL
            prefs.edit().putString(KEY_DOCK_MODE, clean).apply()
        }

    var runCollapseMode: String
        get() = if (prefs.getString(KEY_RUN_COLLAPSE_MODE, DOCK_BALL) == DOCK_BALL) DOCK_BALL else DOCK_PILL
        set(value) {
            prefs.edit().putString(KEY_RUN_COLLAPSE_MODE, if (value == DOCK_BALL) DOCK_BALL else DOCK_PILL).apply()
        }

    var dimScreenOnRun: Boolean
        get() = prefs.getBoolean(KEY_DIM_ON_RUN, false)
        set(value) = prefs.edit().putBoolean(KEY_DIM_ON_RUN, value).apply()

    /** 0 = disabled, otherwise 20 / 30 / 40 (%). */
    var lowBatteryStopPct: Int
        get() = prefs.getInt(KEY_LOW_BATTERY_PCT, 0)
        set(value) {
            val clean = if (value in setOf(0, 20, 30, 40)) value else 0
            prefs.edit().putInt(KEY_LOW_BATTERY_PCT, clean).apply()
        }

    /** "stop" (不顶) | "immediate" (立刻) | "30m" (30分钟) | "60m" (60分钟). */
    var accountConflictPolicy: String
        get() = taskConfig.accountConflictPolicy
        set(value) { taskConfig.accountConflictPolicy = value }

    var autoResetDailyStats: Boolean
        get() = prefs.getBoolean(KEY_AUTO_RESET_STATS, true)
        set(value) = prefs.edit().putBoolean(KEY_AUTO_RESET_STATS, value).apply()

    var showLockedRoadmap: Boolean
        get() = prefs.getBoolean(KEY_SHOW_ROADMAP, false)
        set(value) = prefs.edit().putBoolean(KEY_SHOW_ROADMAP, value).apply()

    var showExperimentalTasks: Boolean
        get() = prefs.getBoolean(KEY_SHOW_EXPERIMENTAL, false)
        set(value) = prefs.edit().putBoolean(KEY_SHOW_EXPERIMENTAL, value).apply()

    var themeMode: String
        get() = prefs.getString(KEY_THEME_MODE, THEME_SYSTEM) ?: THEME_SYSTEM
        set(value) {
            val clean = when (value) {
                THEME_LIGHT, THEME_DARK -> value
                else -> THEME_SYSTEM
            }
            prefs.edit().putString(KEY_THEME_MODE, clean).apply()
        }

    var logFilter: String
        get() = prefs.getString(KEY_LOG_FILTER, LOG_FILTER_ALL) ?: LOG_FILTER_ALL
        set(value) {
            val clean = when (value) {
                LOG_FILTER_KEY, LOG_FILTER_ALERT -> value
                else -> LOG_FILTER_ALL
            }
            prefs.edit().putString(KEY_LOG_FILTER, clean).apply()
        }

    val ballOnRightEdge: Boolean
        get() = prefs.getBoolean(KEY_BALL_SIDE_RIGHT, true)

    val ballYRatio: Float?
        get() {
            val portraitRatio = OverlayDisplayGeometry.PORTRAIT_BALL_Y_RATIO
            val ratio = if (prefs.contains(KEY_CUSTOM_BALL_Y_RATIO)) {
                prefs.getFloat(KEY_CUSTOM_BALL_Y_RATIO, portraitRatio)
            } else {
                OverlayDisplayGeometry.legacySavedBallYRatio(
                    ballOnRightEdge,
                    prefs.getFloat(KEY_LEGACY_BALL_Y_RATIO, portraitRatio),
                )
            }
            return ratio?.coerceIn(0.10f, 0.84f)
        }

    fun saveBallPosition(onRightEdge: Boolean, yRatio: Float) {
        prefs.edit()
            .putBoolean(KEY_BALL_SIDE_RIGHT, onRightEdge)
            .putFloat(KEY_CUSTOM_BALL_Y_RATIO, yRatio.coerceIn(0.10f, 0.84f))
            .apply()
    }

    fun getSavedPillPosition(isLandscape: Boolean): Pair<Int, Int>? {
        val hasKey = if (isLandscape) KEY_CUSTOM_PILL_LAND else KEY_CUSTOM_PILL_PORT
        if (!prefs.getBoolean(hasKey, false)) return null
        val xKey = if (isLandscape) KEY_PILL_X_LAND else KEY_PILL_X_PORT
        val yKey = if (isLandscape) KEY_PILL_Y_LAND else KEY_PILL_Y_PORT
        return prefs.getInt(xKey, 0) to prefs.getInt(yKey, 0)
    }

    fun savePillPosition(isLandscape: Boolean, x: Int, y: Int) {
        val hasKey = if (isLandscape) KEY_CUSTOM_PILL_LAND else KEY_CUSTOM_PILL_PORT
        val xKey = if (isLandscape) KEY_PILL_X_LAND else KEY_PILL_X_PORT
        val yKey = if (isLandscape) KEY_PILL_Y_LAND else KEY_PILL_Y_PORT
        prefs.edit()
            .putBoolean(hasKey, true)
            .putInt(xKey, x)
            .putInt(yKey, y)
            .apply()
    }

    fun resetDockPositions() {
        prefs.edit()
            .remove(KEY_CUSTOM_PILL_LAND)
            .remove(KEY_PILL_X_LAND)
            .remove(KEY_PILL_Y_LAND)
            .remove(KEY_CUSTOM_PILL_PORT)
            .remove(KEY_PILL_X_PORT)
            .remove(KEY_PILL_Y_PORT)
            .remove(KEY_BALL_SIDE_RIGHT)
            .remove(KEY_LEGACY_BALL_Y_RATIO)
            .remove(KEY_CUSTOM_BALL_Y_RATIO)
            .apply()
    }
}
