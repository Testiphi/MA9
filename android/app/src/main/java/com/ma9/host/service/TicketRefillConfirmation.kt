package com.ma9.host.service

import android.app.AlertDialog
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.WindowManager
import com.ma9.host.runtime.TicketRefillPolicy

/** One explicit confirmation per paid invocation, with no authorization in stored JSON. */
internal class TicketRefillConfirmation(private val context: Context) {
    private var dialog: AlertDialog? = null
    private val handler = Handler(Looper.getMainLooper())
    private val timeout = Runnable { cancel() }
    val showing: Boolean get() = dialog != null

    fun cancel() {
        handler.removeCallbacks(timeout)
        val current = dialog
        dialog = null
        current?.dismiss()
    }

    fun ask(items: List<TicketRefillPolicy.Request>, approved: () -> Unit): Boolean {
        if (showing || !Settings.canDrawOverlays(context)) return false
        val summary = items.joinToString("\n") { it.display }
        return runCatching {
            val candidate = AlertDialog.Builder(context, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("允许本次任务使用蓝币补票？")
                .setMessage("$summary\n\n缺票时优先用左侧免费补满，用完后每次最多花 50 蓝币。仅开启至尊通行证权益时可补免广告免费单票，不看广告。")
                .setNegativeButton("取消", null)
                .setPositiveButton("允许并开始") { selected, _ ->
                    if (selected === dialog) {
                        cancel()
                        approved()
                    }
                }
                .create()
            candidate.setOnDismissListener { if (dialog === candidate) cancel() }
            checkNotNull(candidate.window).setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            dialog = candidate
            candidate.show()
            candidate.getButton(AlertDialog.BUTTON_POSITIVE).filterTouchesWhenObscured = true
            handler.postDelayed(timeout, 60_000)
            true
        }.getOrElse {
            cancel()
            false
        }
    }
}
