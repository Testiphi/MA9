package com.ma9.host.service

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import com.ma9.host.ui.MainActivity

class ScheduledWindowAlarmReceiver : BroadcastReceiver() {
    companion object {
        internal const val CONFIGURE = "com.ma9.host.CONFIGURE_WINDOW"
        internal var host: Ma9ForegroundService? = null
    }

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == CONFIGURE) {
            host?.configureWindow()
            return
        }
        if (intent.action != ScheduledWindowScheduler.WAKE) return
        val at = intent.getLongExtra(ScheduledWindowScheduler.AT, 0L)
        val plan = ScheduledWindowScheduler(context).consume(at) ?: return
        val open = ScheduledWindowScheduler.inWindow(at, System.currentTimeMillis())
        val live = host
        if (live != null) {
            live.openWindow(plan, open)
            return
        }

        // A cold process has no projection grant. Never start a capture service from a broadcast.
        val message = if (open) "请打开 MA9 重新授权录屏并手动开始" else "已错过定时窗口，本次未运行"
        val manager = context.getSystemService(NotificationManager::class.java)
        val channel = "ma9_window_reminder"
        val reopen = PendingIntent.getActivity(context, 38, Intent(context, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE)
        runCatching {
            manager.createNotificationChannel(NotificationChannel(channel, "定时提醒", NotificationManager.IMPORTANCE_DEFAULT))
            manager.notify(9038, NotificationCompat.Builder(context, channel)
                .setSmallIcon(android.R.drawable.ic_lock_idle_alarm)
                .setContentTitle("MA9 定时运行").setContentText(message)
                .setContentIntent(reopen).setAutoCancel(true).build())
        }
    }
}
