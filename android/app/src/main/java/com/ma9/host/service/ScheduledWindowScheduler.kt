package com.ma9.host.service

import android.app.AlarmManager
import android.app.PendingIntent
import android.app.TimePickerDialog
import android.content.Context
import android.content.Intent
import android.os.Build
import android.view.WindowManager
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.QueueHotSync
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale

/** Single opt-in window. State belongs to the application, never to a worker or a projection token. */
internal class ScheduledWindowScheduler(private val context: Context) {
    enum class Mode(val hint: String) {
        OFF("定时运行已关闭"),
        EXACT("已设置精确闹钟，请将后台省电设为无限制"),
        APPROXIMATE("普通闹钟可能延后，请允许精确闹钟并将后台省电设为无限制"),
        FAILED("定时设置失败，请检查闹钟权限后重试"),
    }

    companion object {
        const val WAKE = "com.ma9.host.SCHEDULED_WINDOW"
        const val AT = "at"
        private const val QUEUE = "queue"
        private const val WINDOW_MS = 15 * 60_000L

        internal fun register(
            enabled: Boolean, exactAllowed: () -> Boolean, exact: () -> Unit, approximate: () -> Unit,
        ): Mode {
            if (!enabled) return Mode.OFF
            if (runCatching(exactAllowed).getOrDefault(false)) {
                try {
                    exact()
                    return Mode.EXACT
                } catch (_: SecurityException) {
                    // Special access may be revoked between checking and registration.
                }
            }
            approximate()
            return Mode.APPROXIMATE
        }

        internal fun inWindow(at: Long, now: Long) = at > 0 && now >= at && now - at < WINDOW_MS
        internal fun nextTime(now: Calendar, hour: Int, minute: Int): Long =
            (now.clone() as Calendar).apply {
                set(Calendar.HOUR_OF_DAY, hour)
                set(Calendar.MINUTE, minute)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
                if (!after(now)) add(Calendar.DAY_OF_MONTH, 1)
            }.timeInMillis

        internal fun plan(items: List<OverlayConfigStore.QueuedTask>): String? {
            if (items.isEmpty() || !items.all(QueueHotSync::isHotInsertAllowed)) return null
            return OverlayConfigStore.serializeQueue(items.map { it.copy(displayName = "") })
        }
    }

    private val prefs = context.getSharedPreferences("ma9_scheduled_window", Context.MODE_PRIVATE)
    private val alarms get() = context.getSystemService(AlarmManager::class.java)
    val scheduledAt get() = prefs.getLong(AT, 0L)
    private var picker: TimePickerDialog? = null

    private fun operation(at: Long) = PendingIntent.getBroadcast(
        context, 37, Intent(context, ScheduledWindowAlarmReceiver::class.java)
            .setAction(WAKE).putExtra(AT, at),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    fun cancel() {
        dismiss()
        val at = scheduledAt
        if (at == 0L) return
        prefs.edit().clear().commit()
        runCatching { alarms.cancel(operation(at)) }
    }

    // Receiver and configuration actions are serialized by the application main looper.
    fun consume(at: Long): String? {
        if (at <= 0 || scheduledAt != at) return null
        val queue = prefs.getString(QUEUE, null)
        return if (prefs.edit().clear().commit()) queue else null
    }

    private fun arm(at: Long, queue: String): Mode {
        cancel()
        if (!prefs.edit().putLong(AT, at).putString(QUEUE, queue).commit()) {
            cancel()
            return Mode.FAILED
        }
        return runCatching {
            val operation = operation(at)
            register(scheduledAt == at,
                { Build.VERSION.SDK_INT < 31 || alarms.canScheduleExactAlarms() },
                { alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, operation) },
                { alarms.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, operation) })
        }.getOrElse {
            cancel()
            Mode.FAILED
        }
    }

    fun dismiss() {
        picker?.dismiss()
        picker = null
    }

    fun configure(ready: () -> Boolean, report: (String) -> Unit) {
        if (scheduledAt != 0L) {
            cancel()
            return report(Mode.OFF.hint)
        }
        if (!ready() || picker != null) return
        fun selected() = plan(OverlayConfigStore(context).buildBusinessQueue())
        val queue = selected() ?: return report("请先勾选普通任务，定时运行不支持蓝币补票和需单独确认的任务")
        val suggested = Calendar.getInstance().apply { add(Calendar.MINUTE, 30) }
        runCatching {
            val dialog = TimePickerDialog(context, { _, hour, minute ->
                if (!ready() || queue != selected()) {
                    report("队列或运行状态已改变，请重新设置定时")
                } else {
                    val at = nextTime(Calendar.getInstance(), hour, minute)
                    val mode = arm(at, queue)
                    val time = SimpleDateFormat("MM-dd HH:mm", Locale.CHINA).format(Date(at))
                    report(if (mode == Mode.FAILED) mode.hint else "$time · ${mode.hint}")
                }
            }, suggested.get(Calendar.HOUR_OF_DAY), suggested.get(Calendar.MINUTE), true)
            dialog.setTitle("仅一次运行当前勾选队列 · 过时 15 分钟跳过")
            dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            dialog.setOnDismissListener { if (picker === dialog) picker = null }
            dialog.show()
            picker = dialog
        }.onFailure { report("无法打开定时设置，请检查悬浮窗权限") }
    }
}
