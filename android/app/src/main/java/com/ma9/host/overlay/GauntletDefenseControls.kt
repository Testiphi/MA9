package com.ma9.host.overlay

import android.graphics.Rect
import android.graphics.Typeface
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.Toast
import com.ma9.host.runtime.GauntletDefensePolicy
import java.time.Instant

/** Manual buttons only. No task preference, queue entry, persisted time or background alarm. */
internal fun addGauntletDefenseControls(host: LinearLayout, actions: OverlayConsoleTabs.TabActions) {
    val context = host.context
    val picker = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        isSaveEnabled = false
        visibility = View.GONE
    }
    fun send(request: GauntletDefensePolicy.Request) {
        if (!host.isAttachedToWindow) return
        request.issue(Instant.now())?.let {
            Toast.makeText(context, it, Toast.LENGTH_SHORT).show()
            return
        }
        actions.onSetImeFocusable(false)
        picker.visibility = View.GONE
        actions.onRunSingleTask("gauntlet", request.params())
    }
    fun button(label: String, click: () -> Unit) = OverlayWidgets.makeButton(
        context = context, label = label,
        bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
        fgHex = OverlayTheme.ACCENT_SKY, heightDp = 34f, hPadDp = 4f, textSizeSp = 11.5f, onClick = click,
    ).apply {
        isSaveEnabled = false
        filterTouchesWhenObscured = true
        contentDescription = label
    }
    fun weight(gap: Boolean) = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
        if (gap) marginStart = OverlayTheme.dp(context, 4f)
    }

    host.addView(OverlayWidgets.makeFieldLabel(context, "周末防守 · 单独启动"))
    host.addView(OverlayWidgets.makeNote(context, "提前跑防守会打五场并停在成绩页。已有完整成绩会保留，已进组会跳过。"))
    val line = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
    host.addView(line, OverlayWidgets.vMargin(context, topDp = 4f))
    line.addView(button("提前跑防守") {
        send(GauntletDefensePolicy.Request(GauntletDefensePolicy.PREPARE))
    }, weight(false))

    var second = GauntletDefensePolicy.DEFAULT_SECOND
    val time = OverlayWidgets.makeNote(context, "", OverlayTheme.TEXT_PRIMARY).apply {
        isSaveEnabled = false
        textSize = 16f
        gravity = Gravity.CENTER
        typeface = Typeface.DEFAULT_BOLD
        accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
    }
    fun showTime() {
        time.text = "剩余 ${120 - second} 秒 · 备用时间 " + GauntletDefensePolicy.clockAt(second)
    }
    line.addView(button("卡擂台") {
        if (picker.visibility == View.VISIBLE) {
            picker.visibility = View.GONE
        } else {
            second = GauntletDefensePolicy.DEFAULT_SECOND
            showTime()
            picker.visibility = View.VISIBLE
            picker.post { picker.requestRectangleOnScreen(Rect(0, 0, picker.width, picker.height)) }
        }
    }, weight(true))
    host.addView(picker, OverlayWidgets.vMargin(context, topDp = 4f))
    picker.addView(OverlayWidgets.makeNote(context, "按擂台赛事倒计时进组。读不到时使用周日北京时间。"))
    val presets = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
    for ((i, lead) in GauntletDefensePolicy.leadSeconds.withIndex()) {
        presets.addView(button("提前 ${lead} 秒") {
            second = 120 - lead
            showTime()
        }, weight(i > 0))
    }
    picker.addView(presets)
    picker.addView(time)
    val steps = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
    for ((i, delta) in listOf(-10, -1, 1, 10).withIndex()) {
        val label = if (delta > 0) "+${delta}秒" else "−${-delta}秒"
        steps.addView(button(label) {
            second = (second + delta).coerceIn(0, 119)
            showTime()
        }, weight(i > 0))
    }
    picker.addView(steps)
    picker.addView(OverlayWidgets.makeNote(
        context, "保持游戏在前台。服务器忙时会关提示并重试，不会点重新开始。", OverlayTheme.STATE_PAUSED_TEXT,
    ))
    picker.addView(button("选定时间，查看进组风险") {
        send(GauntletDefensePolicy.Request(GauntletDefensePolicy.HOLD, GauntletDefensePolicy.clockAt(second)))
    }, OverlayWidgets.vMargin(context, topDp = 4f))
}
