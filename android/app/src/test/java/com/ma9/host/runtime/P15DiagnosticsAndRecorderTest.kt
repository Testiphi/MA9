package com.ma9.host.runtime

import com.ma9.host.capture.ScreenCaptureManager
import com.ma9.host.overlay.DiagnosticBundlePackager
import com.ma9.host.overlay.DiagnosticEngineJournal
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.util.zip.ZipFile

class P15DiagnosticsAndRecorderTest {
    @Test fun uncleanExitSurvivesMarkerConsumptionAndNormalRunsWithoutFreeText() {
        val root = Files.createTempDirectory("ma9-recovery").toFile()
        try {
            val yesterday = java.time.LocalDate.now().minusDays(1).atStartOfDay(java.time.ZoneId.systemDefault())
            RunningMarker.markRunning(root, "multiplayer", "13800138000 /sdcard/private", 12345,
                yesterday.toInstant().toEpochMilli())
            assertNull(RunningMarker.previousExitSummary(root))
            assertNotNull(RunningMarker.consumeUncleanExit(root, 789))
            RunningMarker.markRunning(root, "daily_loot", "test", 789)
            RunningMarker.clear(root)
            val note = RunningMarker.previousExitSummary(root)!!
            assertTrue("昨天" in note && "多人比赛" in note && "无限制" in note)
            val saved = File(root, "debug/last_unclean_exit.json")
            for (unsafe in listOf("13800138000", "private", "12345")) assertFalse(unsafe in saved.readText() + note)
            saved.writeText("""{"task":"imei=123456789012345 /sdcard/private"}""")
            assertFalse("private" in RunningMarker.previousExitSummary(root)!!)
            saved.writeText("{")
            assertNull(RunningMarker.previousExitSummary(root))
        } finally { root.deleteRecursively() }
    }

    @Test
    fun runningMarkerDetectsOsReclaimAcrossPidsAndClearsOnNormalExit() {
        val root = Files.createTempDirectory("ma9-marker").toFile()
        try {
            assertNull(RunningMarker.consumeUncleanExit(root, currentPid = 2001))
            assertTrue(RunningMarker.markRunning(root, "daily_loot", "车辆战利品（实车）", pid = 1001, nowMs = 1700000000000L))
            assertTrue(RunningMarker.markerFile(root).isFile)

            // Same live PID is NOT an unclean exit and leaves marker intact.
            assertNull(RunningMarker.consumeUncleanExit(root, currentPid = 1001))
            assertTrue(RunningMarker.markerFile(root).isFile)

            // Different PID means previous process was killed by OS -> returns plain Chinese notice and consumes file.
            val notice = RunningMarker.consumeUncleanExit(root, currentPid = 2002)
            assertNotNull(notice)
            assertEquals("daily_loot", notice!!.taskId)
            assertTrue("系统后台回收" in notice.messageZh)
            assertTrue("电池" in notice.messageZh && "加锁" in notice.messageZh)
            assertFalse(RunningMarker.markerFile(root).exists())

            // Service destroyed by OS MUST NOT clear running.marker; user stops DO clear it.
            assertFalse(RunningMarker.shouldClearOnExit("service_destroyed"))
            assertTrue(RunningMarker.shouldClearOnExit("service_shutdown"))
            assertTrue(RunningMarker.shouldClearOnExit("overlay_stop_button"))
            assertTrue(RunningMarker.shouldClearOnExit(null))

            // Same-PID reclaim when idle (after service_destroyed) IS detected when allowSamePidWhenIdle=true.
            assertTrue(RunningMarker.markRunning(root, "daily_loot", "车辆战利品（实车）", pid = 2002))
            val samePidNotice = RunningMarker.consumeUncleanExit(root, currentPid = 2002, allowSamePidWhenIdle = true)
            assertNotNull(samePidNotice)
            assertFalse(RunningMarker.markerFile(root).exists())

            // Clean mark + clear leaves no unclean-exit notice for next process.
            assertTrue(RunningMarker.markRunning(root, "daily_loot", "车辆战利品（实车）", pid = 2002))
            assertTrue(RunningMarker.clear(root))
            assertNull(RunningMarker.consumeUncleanExit(root, currentPid = 3003))
        } finally {
            root.deleteRecursively()
        }
    }

    @Test
    fun firstAnomalyFreezerFreezesOnlyFirstAnomalySanitizedAndPreservesNormal4EntryZip() {
        val root = Files.createTempDirectory("ma9-first-anomaly").toFile()
        try {
            File(root, "debug/engine").mkdirs()
            File(root, "debug/engine/journal.jsonl").writeText(
                """{"event":"route_bound","kind":"strategy","actions":12,"event_id":2,"session":"secret-s1"}""" + "\n"
            )
            val canvas = DiagnosticEngineJournal.Canvas(1280, 720, 0, 0, "0.2.0-beta", 108, "10df446")
            val w = 32
            val h = 16
            val rgba = ByteArray(w * h * 4) { 0x80.toByte() }
            val frame = ScreenCaptureManager.RgbaFrame(w, h, w * 4, rgba, timestampNs = 1L)

            val freezer = FirstAnomalyFreezer()
            freezer.beginRun()
            assertTrue(
                freezer.freezeOnce(
                    dataRoot = root,
                    taskId = "daily_loot",
                    status = "safety_stopped",
                    reasonCode = "gallery_risk",
                    summaryText = "首条异常 https://evil.example/tok?a=1 余额异常",
                    canvas = canvas,
                    rgbaFrame = frame,
                    nowEpochSec = 1700000123L,
                )
            )
            // Second anomaly in the same run MUST NOT overwrite the frozen first anomaly!
            assertFalse(
                freezer.freezeOnce(
                    dataRoot = root,
                    taskId = "daily_loot",
                    status = "exception",
                    reasonCode = "second_error",
                    summaryText = "二次异常",
                    canvas = canvas,
                    rgbaFrame = frame,
                )
            )

            val frozen = FirstAnomalyFreezer.readFrozen(root)
            assertNotNull(frozen)
            val meta = JSONObject(frozen!!.metaJson)
            assertEquals("gallery_risk", meta.getString("reason_code"))
            assertFalse("https://" in frozen.metaJson)
            assertFalse("secret-s1" in frozen.journalText)
            assertTrue(meta.getBoolean("has_masked_frame"))
            assertNotNull(frozen.maskedPngBytes)

            // Normal shareable ZIP MUST keep exact 4 entries (zero breaking change to accept_v021.py).
            val normalZip = File(root, "normal.zip")
            DiagnosticBundlePackager.writeShareableZip(
                normalZip,
                "【MA9 诊断摘要】\n版本 0.2.0-beta (108) · Android API 32\n游戏渠道 华为",
                root,
                canvas,
            )
            ZipFile(normalZip).use { zf ->
                assertEquals(
                    setOf("summary.txt", "recent_logs.txt", "frame_note.txt", "engine_journal.jsonl"),
                    zf.entries().asSequence().map { it.name }.toSet(),
                )
            }

            // Explicit masked-frame diagnostic export includes the frozen first-anomaly evidence.
            val maskedZip = File(root, "masked.zip")
            DiagnosticBundlePackager.writeMaskedFrameZip(
                maskedZip,
                "【MA9 诊断摘要】\n版本 0.2.0-beta (108) · Android API 32\n游戏渠道 华为",
                root,
                canvas,
                frame,
            )
            ZipFile(maskedZip).use { zf ->
                val names = zf.entries().asSequence().map { it.name }.toSet()
                assertTrue(FirstAnomalyFreezer.FILE_META in names)
                assertTrue(FirstAnomalyFreezer.FILE_JOURNAL in names)
                assertTrue(FirstAnomalyFreezer.FILE_FRAME in names)
            }

            // Starting a new clean run with dataRoot wipes prior run's frozen anomaly on disk.
            freezer.beginRun(root)
            assertFalse(freezer.isFrozenForRun())
            assertNull(FirstAnomalyFreezer.readFrozen(root))
        } finally {
            root.deleteRecursively()
        }
    }

    @Test
    fun lightweightRouteRecorderClampsMonotonicDedupAndRejectsUnknownActions() {
        var now = 1000L
        val rec = LightweightRouteRecorder(clockMs = { now })
        assertFalse(rec.record(5, "nitro_yellow"))
        rec.start("大桥海湾", "喧闹铁路")
        assertTrue(rec.isRecording())
        assertTrue(rec.record(5, "nitro_yellow"))
        now += 50L
        assertFalse(rec.record(5, "nitro_yellow")) // jitter dedup < 120ms
        now += 500L
        assertFalse(rec.record(10, "shell_exec")) // rejected non-whitelisted action
        assertTrue(rec.record(20, "swipe_right"))
        now += 1000L
        assertTrue(rec.record(15, "hold_drift", durationMs = 700L)) // clamped monotonic to 20
        val steps = rec.stop()
        assertFalse(rec.isRecording())
        assertEquals(3, steps.size)
        assertEquals(listOf(5, 20, 20), steps.map { it.progress })
        val arr = JSONArray(rec.toEventsJson())
        assertEquals(3, arr.length())
        assertEquals(700L, arr.getJSONObject(2).getLong("duration_ms"))
    }
}
