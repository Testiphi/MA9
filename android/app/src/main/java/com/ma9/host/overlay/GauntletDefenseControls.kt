package com.ma9.host.overlay

import com.ma9.host.runtime.OverlayConfigStore
import android.graphics.Typeface
import android.view.View
import android.widget.LinearLayout
import android.widget.Toast
import com.ma9.host.runtime.GauntletDefensePolicy
import java.time.Instant

internal fun GauntletDefensePolicy.Risk.colorHex() = when (this) {
    GauntletDefensePolicy.Risk.LATE -> OverlayTheme.STATE_STOPPED_TEXT
    GauntletDefensePolicy.Risk.EARLY -> OverlayTheme.STATE_PAUSED_TEXT
    GauntletDefensePolicy.Risk.RECOMMENDED -> OverlayTheme.STATE_RUNNING_TEXT
}

internal fun addSandbagControl(host: LinearLayout, config: OverlayConfigStore, changed: () -> Unit) {
    host.addView(OverlayWidgets.makeSwitchRow(host.context,
        title = "🧪 下防打擂台（实验性 · 3胜保底控分）",
        subtitle = "实验性功能：开启后按控分互刷策略每日拿满 3 胜保底奖励即收手、不主动冲高排名，配合弱防方便组内互刷擂台币；首次启用建议观察 1 轮对局表现。",
        checked = config.gauntletSandbagExperimental,
    ) {
        config.gauntletSandbagExperimental = it
        changed()
    })
}

internal fun addGauntletDefenseControls(
    host: LinearLayout, config: OverlayConfigStore, actions: OverlayConsoleTabs.TabActions,
) {
    val context = host.context
    val picker = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        background = OverlayTheme.roundedBg(context, OverlayTheme.ACCENT_SKY_SOFT, 10f, OverlayTheme.BORDER_ACTIVE, 1f)
        val pad = OverlayTheme.dp(context, 10f)
        setPadding(pad, pad, pad, pad)
    }
    host.addView(picker, OverlayWidgets.vMargin(context, bottomDp = 8f))
    fun send(request: GauntletDefensePolicy.Request) {
        if (!host.isAttachedToWindow) return
        request.issue(Instant.now())?.let {
            Toast.makeText(context, it, Toast.LENGTH_SHORT).show()
            return
        }
        actions.onSetImeFocusable(false)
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

    picker.addView(OverlayWidgets.makeFieldLabel(context, "⏱ 卡擂台晚进场（周日截止前卡新组）"))
    picker.addView(OverlayWidgets.makeNote(context,
        "在周日资格赛截止（北京时间 23:45）前按设定提前秒数自动点击完成进组。请提前停在擂台资格赛最后一局待提交页。"))
    val time = OverlayWidgets.makeNote(context, "", OverlayTheme.TEXT_PRIMARY)
    val warning = OverlayWidgets.makeNote(context, "").apply {
        typeface = Typeface.DEFAULT_BOLD
        accessibilityLiveRegion = View.ACCESSIBILITY_LIVE_REGION_POLITE
    }
    var lead: Int? = config.gauntletLeadSeconds
    val confirm = button("卡擂台 · 确认进组时间") {
        lead?.let { send(GauntletDefensePolicy.Request(GauntletDefensePolicy.HOLD, GauntletDefensePolicy.clockForLead(it))) }
    }
    fun update(raw: String) {
        val seconds = raw.toIntOrNull()?.takeIf { it in GauntletDefensePolicy.validLeads }
        lead = seconds
        confirm.isEnabled = seconds != null
        confirm.alpha = if (seconds == null) 0.5f else 1f
        val risk = seconds?.let(GauntletDefensePolicy::risk)
        warning.text = risk?.message ?: "请输入 5～600 秒"
        warning.setTextColor(OverlayTheme.color(risk?.colorHex() ?: OverlayTheme.STATE_STOPPED_TEXT))
        time.text = if (seconds == null) "" else "优先按赛事倒计时，备用北京时间 " + GauntletDefensePolicy.clockForLead(seconds)
        if (seconds != null) config.gauntletLeadSeconds = seconds
    }
    val row = picker.inlineRow()
    row.addView(OverlayWidgets.makeNote(context, "提前量（秒）"))
    val input = row.field("5～600", lead.toString(), actions, update = ::update)
    val presets = picker.inlineRow()
    for ((i, seconds) in GauntletDefensePolicy.leadSeconds.withIndex()) {
        presets.addView(button(if (seconds == 75) "75秒(推荐)" else "${seconds}秒") {
            input.setText(seconds.toString())
            input.setSelection(input.length())
        }, weight(i > 0))
    }
    update(input.text.toString())
    picker.addView(time)
    picker.addView(warning)
    picker.addView(confirm, OverlayWidgets.vMargin(context, topDp = 5f))
    host.addView(OverlayWidgets.makeNote(context, "提前跑防守会打五场并停在成绩页。已有完整成绩会保留，已进组会跳过。"))
    host.addView(button("提前跑防守") {
        send(GauntletDefensePolicy.Request(GauntletDefensePolicy.PREPARE))
    }, OverlayWidgets.vMargin(context, topDp = 4f))
}
