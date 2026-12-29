package com.ma9.host.overlay

import android.content.Context
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.ma9.host.Ma9Application
import com.ma9.host.input.InputMode
import com.ma9.host.ui.OnboardingGuideHelper

/** Same choice and persisted value on the launcher and floating settings. */
internal class InputModeSelector(context: Context, private val changed: () -> Unit) : LinearLayout(context) {
    private var displayed: Triple<InputMode, Boolean, Boolean>? = null

    init {
        orientation = VERTICAL
        refresh()
    }

    fun refresh() {
        val current = Ma9Application.inputRouter.mode
        val autoMulti = current == InputMode.AUTO && !Ma9Application.inputRouter.isDegradedToAccessibility &&
            Ma9Application.shizukuBackend.remoteUid() >= 0 && Ma9Application.shizukuBackend.allowStartup(current)
        val key = Triple(current, OverlayTheme.isLight, autoMulti)
        if (displayed == key) return
        displayed = key
        safeRemoveAllViews()
        val options = InputMode.entries.map {
            it.key to if (current == InputMode.AUTO && it == InputMode.SHIZUKU) "多指模式" else it.title
        }
        addView(OverlayWidgets.makeSegmentedControl(context, options, current.key) {
            val next = InputMode.parse(it)
            if (next == Ma9Application.inputRouter.mode) return@makeSegmentedControl
            if (!Ma9Application.chooseInput(context.applicationContext, next)) {
                Toast.makeText(context, "请在本次任务结束后切换触控模式", Toast.LENGTH_SHORT).show()
                return@makeSegmentedControl
            }
            refresh()
            changed()
        })
        addView(TextView(context).apply {
            text = if (autoMulti) "① 多指触控已连接，无需再开无障碍。" else OnboardingGuideHelper.inputHint(current)
            textSize = 12f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
        }, OverlayWidgets.vMargin(context, topDp = 3f, bottomDp = 4f))
    }
}
