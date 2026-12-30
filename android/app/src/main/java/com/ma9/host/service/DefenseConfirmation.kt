package com.ma9.host.service

import android.app.AlertDialog
import androidx.core.text.buildSpannedString
import androidx.core.text.color
import com.ma9.host.overlay.colorHex
import android.app.KeyguardManager
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.view.MotionEvent
import android.view.WindowManager
import com.ma9.host.overlay.OverlayTheme
import com.ma9.host.runtime.GauntletDefensePolicy
import java.time.Instant
import java.time.OffsetDateTime

/** Grants one manual Sunday submission only during the foreground service's immediate callback. */
internal class DefenseConfirmation(private val context: Context) {
    private val gate = GauntletDefensePolicy.ConfirmationGate()
    private val handler = Handler(Looper.getMainLooper())
    private val expiry = Runnable { cancel() }
    private var dialog: AlertDialog? = null
    val showing: Boolean get() = dialog != null

    fun consume(request: GauntletDefensePolicy.Request): Boolean =
        Looper.myLooper() == Looper.getMainLooper() && gate.consume(request)

    fun cancel() {
        handler.removeCallbacks(expiry)
        gate.cancel()
        val current = dialog
        dialog = null
        current?.dismiss()
    }

    private fun ready(): Boolean =
        Settings.canDrawOverlays(context) &&
            context.getSystemService(PowerManager::class.java)?.isInteractive == true &&
            context.getSystemService(KeyguardManager::class.java)?.isKeyguardLocked == false

    fun ask(request: GauntletDefensePolicy.Request, approved: (OffsetDateTime) -> Unit): Boolean {
        val now = Instant.now()
        if (!request.hold || showing || Looper.myLooper() != Looper.getMainLooper() ||
            request.issue(now) != null || !ready()) return false
        val due = request.due(now) ?: return false
        val deadline = SystemClock.elapsedRealtime() + 60_000L
        val theme = if (OverlayTheme.isLight) android.R.style.Theme_DeviceDefault_Light_Dialog_Alert
            else android.R.style.Theme_DeviceDefault_Dialog_Alert
        return runCatching {
            val candidate = AlertDialog.Builder(context, theme)
                .setTitle("允许本次卡擂台进组？")
                .setMessage(buildSpannedString {
                    val risk = GauntletDefensePolicy.risk(requireNotNull(request.lead))
                    color(OverlayTheme.color(risk.colorHex())) { append(risk.message) }
                    append("\n\n请核对当前游戏账号和五场防守成绩。已有完整成绩会直接使用，未跑时先完成五场。\n\n" +
                        "本周日 ${due.monthValue} 月 ${due.dayOfMonth} 日，赛事剩余 ${request.lead} 秒时点「完成资格赛」。" +
                        "未读到赛事倒计时则用北京时间 ${request.holdClock}。服务器报错时会关闭提示并重试，进组后不能撤回。\n\n" +
                        "等待期间请保持游戏和本次任务在前台，不要切换账号。中断或错过时间后不会自动补交。")
                })
                .setNegativeButton("取消", null)
                .setPositiveButton("允许本次进组") { selected, _ ->
                    val currentDialog = dialog ?: return@setPositiveButton
                    if (selected !== currentDialog) return@setPositiveButton
                    val focused = currentDialog.window?.decorView?.hasWindowFocus() == true
                    cancel()
                    val current = Instant.now()
                    if (focused && SystemClock.elapsedRealtime() < deadline && ready() &&
                        request.issue(current) == null && request.due(current) == due) gate.confirm(request) { approved(due) }
                }
                .create()
            candidate.setOnDismissListener { if (dialog === candidate) cancel() }
            checkNotNull(candidate.window).setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            dialog = candidate
            candidate.show()
            candidate.getButton(AlertDialog.BUTTON_POSITIVE).apply {
                filterTouchesWhenObscured = true
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    setOnTouchListener { _, event ->
                        event.flags and MotionEvent.FLAG_WINDOW_IS_PARTIALLY_OBSCURED != 0
                    }
                }
            }
            handler.postDelayed(expiry, 60_000L)
            true
        }.getOrElse {
            cancel()
            false
        }
    }
}
