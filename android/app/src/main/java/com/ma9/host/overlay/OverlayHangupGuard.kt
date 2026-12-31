package com.ma9.host.overlay

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Handler
import android.os.Looper
import android.view.WindowManager
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.HostRunState

/**
 * Mobile-native hangup protection owned by the overlay layer:
 *   1. Low-battery auto safe-stop (discharging only; never triggers while plugged into power).
 *   2. Zero-permission physical backlight dimming via WindowManager.LayoutParams.screenBrightness
 *      while running & collapsed (does NOT darken MediaProjection GPU capture frames).
 */
internal class OverlayHangupGuard(
    private val context: Context,
    private val prefs: OverlayPrefs,
    private val onLowBatteryTriggered: (levelPct: Int, thresholdPct: Int) -> Unit,
) {
    data class BatterySnapshot(
        val levelPct: Int,
        val isCharging: Boolean,
    )

    companion object {
        private const val CHECK_INTERVAL_MS = 25_000L
        private const val DIM_BRIGHTNESS = 0.01f
    }

    private val handler = Handler(Looper.getMainLooper())
    private var monitoring = false
    private var triggeredForCurrentRun = false

    private val pollRunnable = object : Runnable {
        override fun run() {
            if (!monitoring) return
            checkBatteryOnce()
            handler.postDelayed(this, CHECK_INTERVAL_MS)
        }
    }

    fun readBatteryStatus(): BatterySnapshot {
        val intent = runCatching {
            context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        }.getOrNull() ?: return BatterySnapshot(-1, false)
        val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, 100).coerceAtLeast(1)
        val plugged = intent.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0)
        val pct = if (level >= 0) ((level * 100) / scale).coerceIn(0, 100) else -1
        return BatterySnapshot(levelPct = pct, isCharging = plugged != 0)
    }

    fun onRunStateChanged(state: HostRunState) {
        val active = state == HostRunState.RUNNING ||
            state == HostRunState.PAUSED ||
            state == HostRunState.WAITING_MAINTENANCE || state == HostRunState.WAITING_INPUT
        if (active) {
            if (!monitoring) {
                monitoring = true
                triggeredForCurrentRun = false
                handler.removeCallbacks(pollRunnable)
                checkBatteryOnce()
                handler.postDelayed(pollRunnable, CHECK_INTERVAL_MS)
            }
        } else {
            stopMonitoring()
        }
    }

    fun stopMonitoring() {
        monitoring = false
        triggeredForCurrentRun = false
        handler.removeCallbacks(pollRunnable)
    }

    fun checkBatteryOnce() {
        val threshold = prefs.lowBatteryStopPct
        if (threshold <= 0 || triggeredForCurrentRun) return
        val state = EmergencyStopBus.currentState()
        if (state != HostRunState.RUNNING &&
            state != HostRunState.PAUSED &&
            state != HostRunState.WAITING_INPUT
        ) return

        val snap = readBatteryStatus()
        if (snap.levelPct in 1..threshold && !snap.isCharging) {
            triggeredForCurrentRun = true
            EmergencyStopBus.triggerStop("低电量保护(${snap.levelPct}%)")
            onLowBatteryTriggered(snap.levelPct, threshold)
        }
    }

    fun desiredWindowBrightness(state: HostRunState, isExpanded: Boolean): Float {
        return if (prefs.dimScreenOnRun && state == HostRunState.RUNNING && !isExpanded) {
            DIM_BRIGHTNESS
        } else {
            WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE
        }
    }
}
