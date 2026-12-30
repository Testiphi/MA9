package com.ma9.host.service

import com.ma9.host.runtime.OverlayConfigStore.QueuedTask
import com.ma9.host.service.ScheduledWindowScheduler.Mode
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.io.File
import java.util.Calendar
import javax.xml.parsers.DocumentBuilderFactory

class ScheduledWindowSchedulerTest {
    @Test fun disabledNeverTouchesAlarmManager() {
        assertEquals(Mode.OFF, ScheduledWindowScheduler.register(false, { error("permission") }, { fail() }, { fail() }))
    }

    @Test fun exactAccessAndPermissionRaceSelectOnlyOneWorkingAlarm() {
        val calls = mutableListOf<String>()
        fun arm(grant: Boolean, revoked: Boolean = false) = ScheduledWindowScheduler.register(true, { grant }, {
            if (revoked) throw SecurityException()
            calls.add("exact")
        }, { calls.add("approximate") })
        assertEquals(Mode.EXACT, arm(true))
        assertEquals(Mode.APPROXIMATE, arm(false))
        assertEquals(Mode.APPROXIMATE, arm(true, true))
        assertEquals(listOf("exact", "approximate", "approximate"), calls)
        assertTrue(Mode.APPROXIMATE.hint.contains("省电"))
        assertTrue(Mode.APPROXIMATE.hint.contains("精确闹钟"))
    }

    @Test fun nextOccurrenceRollsOverAndLateAlarmsExpire() {
        val now = Calendar.getInstance().apply { set(2026, Calendar.DECEMBER, 31, 23, 59, 30) }
        val at = ScheduledWindowScheduler.nextTime(now, 0, 1)
        assertEquals(90_000L, at - now.timeInMillis + now.get(Calendar.MILLISECOND))
        assertFalse(ScheduledWindowScheduler.inWindow(0, 0))
        assertFalse(ScheduledWindowScheduler.inWindow(at, at - 1))
        assertTrue(ScheduledWindowScheduler.inWindow(at, at))
        assertTrue(ScheduledWindowScheduler.inWindow(at, at + 899_999))
        assertFalse(ScheduledWindowScheduler.inWindow(at, at + 900_000))
    }

    @Test fun scheduleBindsToApprovedSettingsButIgnoresTitleChanges() {
        fun plan(vararg tasks: QueuedTask) = ScheduledWindowScheduler.plan(tasks.toList())
        val a = QueuedTask("daily_loot", JSONObject().put("rounds", 1))
        val b = QueuedTask("free_rewards", JSONObject())
        assertNotNull(plan(a))
        assertEquals(plan(a), plan(a.copy(displayName = "战利品")))
        assertNotEquals(plan(a), plan(a.copy(params = JSONObject().put("rounds", 2))))
        assertNotEquals(plan(a, b), plan(b, a))
        assertNull(plan())
        assertNull(plan(QueuedTask("gauntlet", JSONObject())))
        assertNull(plan(a.copy(params = JSONObject().put("ticket_refill", JSONObject().put("mode", "blue")))))
    }

    @Test fun receiverIsExplicitOnlyAndNeverExported() {
        val manifest = listOf(".", "app", "android/app").map { File(it, "src/main/AndroidManifest.xml") }
            .first { it.isFile }
        val dom = DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
            .newDocumentBuilder().parse(manifest)
        val namespace = "http://schemas.android.com/apk/res/android"
        val receivers = dom.getElementsByTagName("receiver")
        val receiver = (0 until receivers.length).map { receivers.item(it) as org.w3c.dom.Element }
            .single { it.getAttributeNS(namespace, "name") == ".service.ScheduledWindowAlarmReceiver" }
        assertEquals("false", receiver.getAttributeNS(namespace, "exported"))
        assertEquals(0, receiver.getElementsByTagName("intent-filter").length)
        val permissions = dom.getElementsByTagName("uses-permission")
        val names = (0 until permissions.length).map {
            (permissions.item(it) as org.w3c.dom.Element).getAttributeNS(namespace, "name")
        }
        assertTrue("android.permission.SCHEDULE_EXACT_ALARM" in names)
        assertFalse("android.permission.KILL_BACKGROUND_PROCESSES" in names)
    }
}
