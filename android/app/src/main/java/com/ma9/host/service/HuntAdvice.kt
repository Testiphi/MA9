package com.ma9.host.service

import android.app.AlertDialog
import android.content.Context
import android.provider.Settings
import android.view.WindowManager

/** Main-thread, informational only. Acknowledging never launches or resumes a task. */
internal class HuntAdvice(private val context: Context) {
    private var dialog: AlertDialog? = null
    private var closed = false

    companion object {
        private val separators = Regex("[\\p{Cc}\\p{Cf}\\p{Z}]+")

        fun message(value: Any?): String? {
            val text = (value as? String)?.replace(separators, " ")?.trim().orEmpty()
            if (text.isEmpty()) return null
            return if (text.codePointCount(0, text.length) <= 180) text
                else text.substring(0, text.offsetByCodePoints(0, 179)) + "…"
        }
    }

    fun show(value: Any?): Boolean {
        val text = message(value) ?: return false
        if (closed) return false
        return runCatching {
            if (!Settings.canDrawOverlays(context)) return false
            cancel()
            val candidate = AlertDialog.Builder(context, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("寻车已止损")
                .setMessage(text)
                .setPositiveButton("知道了", null)
                .create()
            candidate.setOnDismissListener { if (dialog === candidate) dialog = null }
            checkNotNull(candidate.window).setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            dialog = candidate
            candidate.show()
            true
        }.getOrElse {
            cancel()
            false
        }
    }

    fun cancel() {
        val previous = dialog
        dialog = null
        runCatching { previous?.dismiss() }
    }

    fun close() {
        closed = true
        cancel()
    }
}
