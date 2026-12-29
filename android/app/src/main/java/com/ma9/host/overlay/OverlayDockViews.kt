package com.ma9.host.overlay

import android.content.Context
import android.graphics.Typeface
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.TextView
import com.ma9.host.runtime.HostRunState
import com.ma9.host.service.Ma9ForegroundService

/**
 * Minimal 40dp edge-snapping dock ball that stays translucent & unobtrusive during active play or hangup.
 */
internal class DockBallView(
    private val context: Context,
    touchListener: View.OnTouchListener,
) {
    val root: FrameLayout
    private val orbView: FrameLayout
    private val labelView: TextView
    private val subDot: View
    private var lastBallDpi = 0

    init {
        root = FrameLayout(context).apply {
            setOnTouchListener(touchListener)
        }
        orbView = FrameLayout(context).apply {
            background = OverlayTheme.circleBg(
                context,
                OverlayTheme.BG_BALL,
                OverlayTheme.STATE_IDLE,
                strokeDp = 2f,
            )
        }
        labelView = TextView(context).apply {
            text = "M9"
            textSize = 11.5f
            setTypeface(null, Typeface.BOLD)
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            gravity = Gravity.CENTER
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            )
        }
        subDot = View(context).apply {
            background = OverlayTheme.circleBg(context, OverlayTheme.STATE_IDLE, OverlayTheme.BG_BALL, 1f)
        }
        orbView.addView(labelView)
        root.addView(orbView)
        root.addView(subDot)
    }

    fun resize(display: OverlayDisplayGeometry.DisplayBounds, sizePx: Int) {
        if (lastBallDpi == display.densityDpi) return
        lastBallDpi = display.densityDpi
        root.layoutParams = FrameLayout.LayoutParams(sizePx, sizePx)
        val dot = display.dp(8f)
        subDot.layoutParams = FrameLayout.LayoutParams(dot, dot, Gravity.TOP or Gravity.END).apply {
            topMargin = display.dp(2f)
            marginEnd = topMargin
        }
        updateLabelSize()
    }

    private fun updateLabelSize() {
        labelView.textSize = if (labelView.text.length >= 3) 10f else 11.5f
    }

    fun render(state: HostRunState, queueIndex: Int, queueTotal: Int) {
        val ringHex = when (state) {
            HostRunState.IDLE -> OverlayTheme.STATE_IDLE
            HostRunState.RUNNING -> OverlayTheme.STATE_RUNNING
            HostRunState.PAUSED, HostRunState.WAITING_INPUT -> OverlayTheme.STATE_PAUSED
            HostRunState.STOPPING -> "#FFFB923C"
            HostRunState.STOPPED -> OverlayTheme.STATE_STOPPED
        }
        orbView.background = OverlayTheme.circleBg(context, OverlayTheme.BG_BALL, ringHex, strokeDp = 2f)
        subDot.background = OverlayTheme.circleBg(context, ringHex, OverlayTheme.BG_BALL, 1.2f)
        labelView.text = when {
            state == HostRunState.RUNNING && queueTotal > 1 && queueIndex > 0 -> "$queueIndex/$queueTotal"
            state == HostRunState.PAUSED -> "暂停"
            state == HostRunState.WAITING_INPUT -> if (Ma9ForegroundService.inputReadyForTask()) "待续" else "断连"
            else -> "M9"
        }
        updateLabelSize()
    }
}
