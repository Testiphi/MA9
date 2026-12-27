package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Typeface
import android.text.TextUtils
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import com.ma9.host.service.Ma9ForegroundService
import com.ma9.host.runtime.HostRunState
import com.ma9.host.runtime.InputChannelSuspendController

// Any engine detail can become live game OCR input. Keep the collapsed view on fixed labels.
internal fun compactStatusText(
    state: HostRunState,
    inputConnected: Boolean,
    queueIndex: Int,
    queueTotal: Int,
    checkedCount: Int,
): String {
    val progress = if (queueTotal > 1 && queueIndex > 0) " $queueIndex/$queueTotal" else ""
    return when (state) {
        HostRunState.IDLE -> if (checkedCount > 0) "待命 · 已选${checkedCount}项" else "待命"
        HostRunState.RUNNING -> "运行中$progress"
        HostRunState.PAUSED -> "已暂停$progress"
        HostRunState.WAITING_INPUT -> if (inputConnected) {
            InputChannelSuspendController.CAPSULE_READY_ZH
        } else {
            InputChannelSuspendController.CAPSULE_PROMPT_ZH
        }
        HostRunState.STOPPING -> "停止中"
        HostRunState.STOPPED -> "已停止"
    }
}

/**
 * The two collapsed floating overlay representations:
 *   1. [CompactPillView]: Scoreboard/currency-safe compact pill with strict max width,
 *      vector icons, fixed status labels, and 1-tap minimize-to-ball.
 *   2. [DockBallView]: Minimal 40dp edge-snapping circular orb with semantic status ring.
 */
internal class CompactPillView(
    private val context: Context,
    private val onExpandConsole: () -> Unit,
    private val onMinimizeToBall: () -> Unit,
    private val onPrimaryAction: () -> Unit,
    private val onStopAction: () -> Unit,
    dragListener: View.OnTouchListener,
) {
    val root: LinearLayout

    private val statusDot: View
    private val statusText: TextView
    private val primaryBtn: LinearLayout
    private val primaryIcon: ImageView
    private val stopBtn: LinearLayout

    init {
        val bar = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = OverlayTheme.roundedBg(
                context,
                OverlayTheme.BG_PILL,
                17f,
                OverlayTheme.BORDER_PILL,
                1f,
            )
            setPadding(
                OverlayTheme.dp(context, 5f),
                OverlayTheme.dp(context, 3.5f),
                OverlayTheme.dp(context, 6f),
                OverlayTheme.dp(context, 3.5f),
            )
        }

        // Brand / expand console button
        val btnMenu = OverlayWidgets.makeButton(
            context = context,
            label = "MA9",
            bgHex = OverlayTheme.ACCENT_PRIMARY,
            pressedHex = OverlayTheme.ACCENT_PRIMARY_PRESSED,
            fgHex = "#FFFFFFFF",
            icon = OverlayIcon.MENU,
            heightDp = 25f,
            hPadDp = 7.5f,
            radiusDp = 12.5f,
            textSizeSp = 11f,
            onClick = onExpandConsole,
        )

        // Minimize-to-dock-ball button
        val btnToBall = OverlayWidgets.makeIconButton(
            context = context,
            icon = OverlayIcon.TO_BALL,
            tintHex = OverlayTheme.TEXT_MUTED,
            bgHex = OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            sizeDp = 25f,
            iconSizeDp = 13f,
            radiusDp = 12.5f,
            onClick = onMinimizeToBall,
        )

        // Draggable status capsule
        val statusSlot = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(
                OverlayTheme.dp(context, 5f),
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 4f),
                OverlayTheme.dp(context, 2f),
            )
            setOnTouchListener(dragListener)
        }

        statusDot = View(context).apply {
            val sz = OverlayTheme.dp(context, 7f)
            layoutParams = LinearLayout.LayoutParams(sz, sz).apply {
                marginEnd = OverlayTheme.dp(context, 5f)
            }
            background = OverlayTheme.circleBg(context, OverlayTheme.STATE_IDLE)
        }

        statusText = TextView(context).apply {
            text = "待命"
            textSize = 10.5f
            setTypeface(null, Typeface.BOLD)
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            maxLines = 1
            ellipsize = TextUtils.TruncateAt.END
            // Strict upper width bound prevents pill from ever encroaching into right-side HUD / tickets
            maxWidth = OverlayTheme.dp(context, 108f)
        }
        statusSlot.addView(statusDot)
        statusSlot.addView(statusText)

        // Primary compact icon button (Run / Pause / Resume / Restart)
        primaryIcon = OverlayWidgets.makeIconView(context, OverlayIcon.PLAY, "#FFFFFFFF", sizeDp = 13f)
        primaryBtn = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            isClickable = true
            val sz = OverlayTheme.dp(context, 25f)
            layoutParams = LinearLayout.LayoutParams(sz, sz)
            background = OverlayTheme.pressableBg(
                context,
                OverlayTheme.STATE_RUNNING,
                "#FF059669",
                12.5f,
            )
            addView(primaryIcon)
            setOnClickListener { onPrimaryAction() }
        }

        // Stop icon button (visible only while RUNNING / PAUSED / STOPPING)
        stopBtn = OverlayWidgets.makeIconButton(
            context = context,
            icon = OverlayIcon.STOP,
            tintHex = "#FFFFFFFF",
            bgHex = OverlayTheme.STATE_STOPPED,
            pressedHex = OverlayTheme.STATE_STOPPED_PRESSED,
            sizeDp = 25f,
            iconSizeDp = 11.5f,
            radiusDp = 12.5f,
            onClick = onStopAction,
        ).apply {
            visibility = View.GONE
        }

        bar.addView(btnMenu)
        bar.addView(btnToBall, OverlayWidgets.hMargin(context, startDp = 4f))
        bar.addView(statusSlot)
        bar.addView(primaryBtn, OverlayWidgets.hMargin(context, startDp = 3f))
        bar.addView(stopBtn, OverlayWidgets.hMargin(context, startDp = 4f))
        root = bar
    }

    fun render(
        state: HostRunState,
        canRestart: Boolean,
        queueIndex: Int,
        queueTotal: Int,
        checkedCount: Int,
    ) {
        val dotHex = when (state) {
            HostRunState.IDLE -> OverlayTheme.STATE_IDLE
            HostRunState.RUNNING -> OverlayTheme.STATE_RUNNING
            HostRunState.PAUSED, HostRunState.WAITING_INPUT -> OverlayTheme.STATE_PAUSED
            HostRunState.STOPPING -> "#FFFB923C"
            HostRunState.STOPPED -> OverlayTheme.STATE_STOPPED
        }
        statusDot.background = OverlayTheme.circleBg(context, dotHex)
        statusText.maxWidth = OverlayTheme.dp(
            context,
            if (state == HostRunState.WAITING_INPUT) 220f else 108f,
        )
        val inputConnected = state == HostRunState.WAITING_INPUT && Ma9ForegroundService.inputReadyForTask()
        statusText.text = if (state == HostRunState.WAITING_INPUT && !inputConnected && Ma9ForegroundService.needsMultitouch())
            InputChannelSuspendController.MULTITOUCH_PROMPT_ZH
        else compactStatusText(state, inputConnected, queueIndex, queueTotal, checkedCount)

        when (state) {
            HostRunState.IDLE, HostRunState.STOPPED -> {
                primaryBtn.visibility = View.VISIBLE
                primaryBtn.isEnabled = true
                val showRestart = state == HostRunState.STOPPED && canRestart
                primaryBtn.contentDescription = if (showRestart) "重开" else "开始"
                primaryBtn.background = OverlayTheme.pressableBg(
                    context,
                    if (showRestart) OverlayTheme.ACCENT_PRIMARY else OverlayTheme.STATE_RUNNING,
                    if (showRestart) OverlayTheme.ACCENT_PRIMARY_PRESSED else "#FF059669",
                    12.5f,
                )
                primaryIcon.setImageDrawable(
                    VectorGlyphDrawable(
                        context,
                        if (showRestart) OverlayIcon.RESTART else OverlayIcon.PLAY,
                        "#FFFFFFFF",
                        sizeDp = 13f,
                    ),
                )
                stopBtn.visibility = View.GONE
            }

            HostRunState.RUNNING -> {
                primaryBtn.visibility = View.VISIBLE
                primaryBtn.isEnabled = true
                primaryBtn.contentDescription = "暂停"
                primaryBtn.background = OverlayTheme.pressableBg(
                    context,
                    OverlayTheme.STATE_PAUSED,
                    "#FFD97706",
                    12.5f,
                )
                primaryIcon.setImageDrawable(
                    VectorGlyphDrawable(context, OverlayIcon.PAUSE, "#FFFFFFFF", sizeDp = 12.5f),
                )
                stopBtn.visibility = View.VISIBLE
                stopBtn.isEnabled = true
                stopBtn.alpha = 1f
            }

            HostRunState.PAUSED -> {
                primaryBtn.visibility = View.VISIBLE
                primaryBtn.isEnabled = true
                primaryBtn.contentDescription = "继续"
                primaryBtn.background = OverlayTheme.pressableBg(
                    context,
                    OverlayTheme.STATE_RUNNING,
                    "#FF059669",
                    12.5f,
                )
                primaryIcon.setImageDrawable(
                    VectorGlyphDrawable(context, OverlayIcon.PLAY, "#FFFFFFFF", sizeDp = 13f),
                )
                stopBtn.visibility = View.VISIBLE
                stopBtn.isEnabled = true
                stopBtn.alpha = 1f
            }

            HostRunState.WAITING_INPUT -> {
                primaryBtn.visibility = View.VISIBLE
                primaryBtn.isEnabled = true
                primaryBtn.contentDescription = if (inputConnected) "继续" else "配置触控"
                primaryBtn.background = OverlayTheme.pressableBg(
                    context, OverlayTheme.STATE_PAUSED_SOFT, OverlayTheme.STATE_PAUSED, 12.5f,
                )
                primaryIcon.setImageDrawable(VectorGlyphDrawable(
                    context,
                    if (inputConnected) OverlayIcon.PLAY else OverlayIcon.SETTINGS,
                    OverlayTheme.STATE_PAUSED_TEXT,
                    sizeDp = 13f,
                ))
                stopBtn.visibility = View.VISIBLE
                stopBtn.isEnabled = true
                stopBtn.alpha = 1f
            }

            HostRunState.STOPPING -> {
                primaryBtn.visibility = View.GONE
                stopBtn.visibility = View.VISIBLE
                stopBtn.isEnabled = false
                stopBtn.alpha = 0.45f
            }
        }
    }
}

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

    @SuppressLint("ClickableViewAccessibility")
    constructor(context: Context, dragAndTapListener: View.OnTouchListener, unused: Boolean = false) : this(
        context,
        dragAndTapListener,
    )

    init {
        val sizePx = OverlayTheme.dp(context, 40f)
        root = FrameLayout(context).apply {
            layoutParams = FrameLayout.LayoutParams(sizePx, sizePx)
            setOnTouchListener(touchListener)
        }
        orbView = FrameLayout(context).apply {
            layoutParams = FrameLayout.LayoutParams(sizePx, sizePx)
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
            val d = OverlayTheme.dp(context, 8f)
            layoutParams = FrameLayout.LayoutParams(d, d, Gravity.TOP or Gravity.END).apply {
                topMargin = OverlayTheme.dp(context, 2f)
                marginEnd = OverlayTheme.dp(context, 2f)
            }
            background = OverlayTheme.circleBg(context, OverlayTheme.STATE_IDLE, OverlayTheme.BG_BALL, 1f)
        }
        orbView.addView(labelView)
        root.addView(orbView)
        root.addView(subDot)
    }

    fun render(state: HostRunState, queueIndex: Int, queueTotal: Int) {
        val ringHex = when (state) {
            HostRunState.IDLE -> OverlayTheme.BORDER_PILL
            HostRunState.RUNNING -> OverlayTheme.STATE_RUNNING
            HostRunState.PAUSED, HostRunState.WAITING_INPUT -> OverlayTheme.STATE_PAUSED
            HostRunState.STOPPING -> "#FFFB923C"
            HostRunState.STOPPED -> OverlayTheme.STATE_STOPPED
        }
        val dotHex = when (state) {
            HostRunState.IDLE -> OverlayTheme.STATE_IDLE
            HostRunState.RUNNING -> OverlayTheme.STATE_RUNNING
            HostRunState.PAUSED, HostRunState.WAITING_INPUT -> OverlayTheme.STATE_PAUSED
            HostRunState.STOPPING -> "#FFFB923C"
            HostRunState.STOPPED -> OverlayTheme.STATE_STOPPED
        }
        orbView.background = OverlayTheme.circleBg(context, OverlayTheme.BG_BALL, ringHex, strokeDp = 2f)
        subDot.background = OverlayTheme.circleBg(context, dotHex, OverlayTheme.BG_BALL, 1.2f)
        labelView.text = when {
            state == HostRunState.RUNNING && queueTotal > 1 && queueIndex > 0 -> "$queueIndex/$queueTotal"
            state == HostRunState.PAUSED -> "暂停"
            state == HostRunState.WAITING_INPUT -> if (Ma9ForegroundService.inputReadyForTask()) "待续" else "断连"
            else -> "M9"
        }
        labelView.textSize = if (labelView.text.length >= 3) 10f else 11.5f
    }
}
