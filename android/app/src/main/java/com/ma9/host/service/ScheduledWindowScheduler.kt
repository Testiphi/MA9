package com.ma9.host.service

import android.app.AlarmManager
import android.app.PendingIntent
import android.app.AlertDialog
import com.ma9.host.runtime.MaintenanceSchedulePolicy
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
        const val DEFENSE = -1
        fun clock(slot: Int): Calendar = if (slot == DEFENSE)
            Calendar.getInstance(java.util.TimeZone.getTimeZone("GMT+08:00")) else Calendar.getInstance()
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
        internal fun nextTime(now: Calendar, hour: Int, minute: Int, weekdays: Int = 0): Long =
            (now.clone() as Calendar).apply {
                require(hour in 0..23 && minute in 0..59)
                set(Calendar.HOUR_OF_DAY, hour)
                set(Calendar.MINUTE, minute)
                set(Calendar.SECOND, 0)
                set(Calendar.MILLISECOND, 0)
                require(weekdays in 0..127)
                if (!after(now)) add(Calendar.DAY_OF_MONTH, 1)
                while (weekdays != 0 && weekdays and (1 shl (get(Calendar.DAY_OF_WEEK) - 1)) == 0)
                    add(Calendar.DAY_OF_MONTH, 1)
            }.timeInMillis

        internal fun plan(items: List<OverlayConfigStore.QueuedTask>): String? {
            if (items.isEmpty() || !items.all(QueueHotSync::isHotInsertAllowed)) return null
            // Persist only the approval fingerprint. Rebuild the detached tasks in memory at wake.
            val ordered = OverlayConfigStore.serializeQueue(items.map { it.copy(displayName = "") })
            val digest = java.security.MessageDigest.getInstance("SHA-256").digest(ordered.toByteArray())
            return java.util.Base64.getEncoder().encodeToString(digest)
        }
    }

    private val prefs = context.getSharedPreferences("ma9_scheduled_window", Context.MODE_PRIVATE)
    private val alarms get() = context.getSystemService(AlarmManager::class.java)
    private val store by lazy { OverlayConfigStore(context) }
    val scheduledAt get() = if (store.scheduledStartEnabled) prefs.getLong(AT, 0L) else 0L
    private var picker: android.app.Dialog? = null

    private fun operation(at: Long) = PendingIntent.getBroadcast(
        context, 37, Intent(context, ScheduledWindowAlarmReceiver::class.java)
            .setAction(WAKE).putExtra(AT, at),
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
    )

    fun cancel() {
        dismiss()
        store.scheduledStartEnabled = false
        val at = prefs.getLong(AT, 0L)
        if (at == 0L) return
        prefs.edit().clear().commit()
        runCatching { alarms.cancel(operation(at)) }
    }

    // Receiver and configuration actions are serialized by the application main looper.
    data class Trigger(val plan: String, val slot: Int)

    fun consume(at: Long): Trigger? {
        if (at <= 0 || scheduledAt != at) return null
        val queue = prefs.getString(QUEUE, null)
        val slot = prefs.getInt("slot", 0)
        val weekdays = prefs.getInt("days", 0)
        val hour = prefs.getInt("hour", 0)
        val minute = prefs.getInt("minute", 0)
        if (!prefs.edit().clear().commit() || queue == null) return null
        store.scheduledStartEnabled = false
        if (weekdays in 1..127) {
            val now = clock(slot).apply { timeInMillis = maxOf(at, timeInMillis) }
            val next = nextTime(now, hour, minute, weekdays)
            if (arm(next, queue, slot, weekdays, hour, minute) == Mode.FAILED)
                android.widget.Toast.makeText(context, Mode.FAILED.hint, android.widget.Toast.LENGTH_LONG).show()
        }
        return Trigger(queue, slot)
    }

    private fun arm(at: Long, queue: String, slot: Int, days: Int, hour: Int, minute: Int): Mode {
        cancel()
        if (!prefs.edit().putLong(AT, at).putString(QUEUE, queue).putInt("slot", slot)
                .putInt("days", days).putInt("hour", hour).putInt("minute", minute).commit()) {
            cancel()
            return Mode.FAILED
        }
        store.scheduledStartEnabled = true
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
        if (!ready()) return report("请先启动画面采集，并在空闲时设置定时")
        if (picker != null) return
        val choices = listOf(0) + (1..4).filter { store.namedPreset(it) != null } + DEFENSE
        val labels = choices.map { when (it) {
            0 -> "当前勾选队列"
            DEFENSE -> "每周日 23:15（北京）提前跑防守 · 进组另确认"
            else -> "预设 $it · " + store.namedPreset(it)?.name
        } }
        fun show(dialog: android.app.Dialog) {
            dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            dialog.setOnDismissListener { if (picker === dialog) picker = null }
            runCatching { dialog.show(); picker = dialog }.onFailure { report("无法显示定时设置") }
        }
        runCatching {
            show(android.app.AlertDialog.Builder(context).setTitle("定时运行 · 选择队列")
                .setItems(labels.toTypedArray()) { _, position ->
                    val slot = choices[position]
                    if (slot == DEFENSE) {
                        if (ready()) schedule(slot, 1, 23, 15, "prepare", report)
                    } else {
                        var days = 0
                        show(android.app.AlertDialog.Builder(context).setTitle("重复日期 · 不勾选仅运行一次")
                            .setMultiChoiceItems(arrayOf("周日", "周一", "周二", "周三", "周四", "周五", "周六"),
                                BooleanArray(7)) { _, day, checked ->
                                val bit = 1 shl day
                                days = if (checked) days or bit else days and bit.inv()
                            }.setPositiveButton("选择时间") { _, _ -> pickTime(slot, days, ready, report) }
                            .setNegativeButton("取消", null).create())
                    }
                }.setNegativeButton("取消", null).create())
        }.onFailure { report("无法显示定时设置") }
    }

    private fun schedule(slot: Int, days: Int, hour: Int, minute: Int, queue: String, report: (String) -> Unit) {
        val now = clock(slot)
        val at = nextTime(now, hour, minute, days)
        val mode = arm(at, queue, slot, days, hour, minute)
        if (mode == Mode.EXACT || mode == Mode.APPROXIMATE)
            store.scheduledStartTime = String.format(Locale.ROOT, "%02d:%02d", hour, minute)
        val time = SimpleDateFormat("MM-dd HH:mm", Locale.CHINA).apply { timeZone = now.timeZone }.format(Date(at))
        val repeat = if (days == 0) "仅一次" else if (slot == DEFENSE) "每周日 · 北京时间" else "按周重复"
        report(if (mode == Mode.FAILED) mode.hint else "$repeat · $time · ${mode.hint}")
    }

    private fun pickTime(slot: Int, days: Int, ready: () -> Boolean, report: (String) -> Unit) {
        fun selected() = OverlayConfigStore(context).let { plan(if (slot == 0) it.buildBusinessQueue() else it.shadowQueue(slot)) }
        val queue = selected() ?: return report("请先勾选普通任务，定时运行不支持蓝币补票和需单独确认的任务")
        runCatching {
            val input = android.widget.EditText(context).apply {
                setSingleLine()
                hint = "HH:mm"
                setText(store.scheduledStartTime)
                selectAll()
            }
            val dialog = AlertDialog.Builder(context).setTitle("定时启动 · 设备本地时间")
                .setMessage("输入 HH:mm，例如 08:15、12:40、21:10。过时 15 分钟跳过。")
                .setView(input).setPositiveButton("开启定时", null).setNegativeButton("取消", null).create()
            dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            dialog.setOnDismissListener { if (picker === dialog) picker = null }
            dialog.show()
            picker = dialog
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                val time = input.text.toString()
                if (!MaintenanceSchedulePolicy.validTime(time)) {
                    input.error = "请输入 00:00 至 23:59"
                    return@setOnClickListener
                }
                dialog.dismiss()
                if (!ready() || queue != selected()) return@setOnClickListener report("队列或运行状态已改变，请重新设置定时")
                schedule(slot, days, time.take(2).toInt(), time.takeLast(2).toInt(), queue, report)
            }
        }.onFailure { report("无法打开定时设置，请检查悬浮窗权限") }
    }
}
