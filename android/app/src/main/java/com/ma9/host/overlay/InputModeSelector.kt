package com.ma9.host.overlay

import android.content.Context
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import com.ma9.host.Ma9Application
import com.ma9.host.input.InputMode

/** Same choice and persisted value on the launcher and floating settings. */
internal class InputModeSelector(context: Context, private val changed: () -> Unit) : LinearLayout(context) {
    private var displayed: Pair<InputMode, Boolean>? = null

    init {
        orientation = VERTICAL
        refresh()
    }

    fun refresh() {
        val current = Ma9Application.inputRouter.mode
        val key = current to OverlayTheme.isLight
        if (displayed == key) return
        displayed = key
        safeRemoveAllViews()
        addView(OverlayWidgets.makeSegmentedControl(context, InputMode.entries.map { it.key to it.title }, current.key) {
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
            text = current.hint
            textSize = 12f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
        }, OverlayWidgets.vMargin(context, topDp = 3f, bottomDp = 4f))
    }
}
