package com.ma9.host.overlay

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.util.zip.ZipFile

class DiagnosticBundlePackagerTest {

    private val canvas = DiagnosticEngineJournal.Canvas(1600, 720, 48, 20, "0.1.0-beta-debug", 102)

    @Test fun realLogsEnableTimingsAndIncompleteArchivesFailClosed() {
        val root = Files.createTempDirectory("ma9-times").toFile()
        try {
            val journal = File(root, "debug/engine/journal.jsonl")
            checkNotNull(journal.parentFile).mkdirs()
            journal.writeText("""{"event":"stage_result","capture_ms":20,"ocr_ms":5,"elapsed_ms":40}""" + "\n")
            for (logs in listOf(emptyList(), listOf("近期任务 https://private.example/path"))) {
                val file = File(root, "run.zip")
                DiagnosticBundlePackager.writeShareableZip(file, "【MA9 诊断摘要】", root, canvas, logs)
                ZipFile(file).use { zip ->
                    assertEquals(4, zip.size())
                    fun read(key: String) = zip.getInputStream(zip.getEntry(key)).bufferedReader().readText()
                    val summary = read("summary.txt")
                    for (key in listOf("capture_ms", "ocr_ms", "elapsed_ms"))
                        assertEquals(logs.isNotEmpty(), key in summary)
                    assertFalse("private.example" in read("recent_logs.txt"))
                }
                assertTrue(runCatching { DiagnosticBundlePackager.verifyArchive(file, starts = true) }.isFailure)
                java.io.RandomAccessFile(file, "rw").use { it.setLength(file.length() / 2) }
                assertTrue(runCatching { DiagnosticBundlePackager.verifyArchive(file) }.isFailure)
            }
        } finally { root.deleteRecursively() }
    }

    @Test fun shareableStartLedgerPreservesTransitionsAndDuplicatesWithoutPrivateFields() {
        val root = Files.createTempDirectory("ma9-starts").toFile()
        try {
            val file = File(root, "debug/engine/starts.jsonl")
            file.parentFile!!.mkdirs()
            val rows = listOf("armed", "pressed", "pressed", "booked").map {
                """{"id":987654321,"job":"daily.loot","phase":"$it","updated":1798568900.5,"facts":{"session":"private","mode":"race","path":"/data/user/secret","starts_sent":1}}"""
            }
            file.writeText("bad\n" + rows.joinToString("\n", postfix = "\n") +
                """{"state":"ARMED","mode":"C:/secret","id":13800138000,"count":13800138000,"ts":"private"}""" +
                "\n" + """{"phase":"sent"}""") // unterminated write
            val out = File(root, "out.zip")
            DiagnosticBundlePackager.writeShareableZip(out, "", root, canvas)
            ZipFile(out).use { zip ->
                val text = zip.getInputStream(zip.getEntry("starts.jsonl")).bufferedReader().use { it.readText() }
                for (secret in listOf("987654321", "13800138000", "secret", "private", "session", "/data"))
                    assertFalse(secret in text)
                val records = text.trim().lines().map { org.json.JSONObject(it) }
                assertEquals(listOf("ARMED", "SENT", "SENT", "SETTLED", "ARMED"), records.map { it.getString("state") })
                assertEquals(listOf(1, 1, 1, 1, 2), records.map { it.getInt("start_seq") })
                assertEquals("race", records.first().getString("mode"))
                assertEquals(1, records.first().getInt("starts_sent"))
                assertEquals(1798568900.5, records.first().getDouble("updated"), 0.0)
            }
        } finally { root.deleteRecursively() }
    }

    @Test fun oversizedLedgerOnlyExportsTheCommittedTailAndKeepsRepeatedStates() {
        val root = Files.createTempDirectory("ma9-tail").toFile()
        try {
            val file = File(root, "engine/starts.jsonl")
            file.parentFile!!.mkdirs()
            file.bufferedWriter().use { writer ->
                writer.appendLine("x".repeat(530000))
                repeat(520) { writer.appendLine("""{"state":"SENT","count":$it}""") }
            }
            val out = File(root, "tail.zip")
            DiagnosticBundlePackager.writeShareableZip(out, "", root, canvas)
            ZipFile(out).use { zip ->
                val lines = zip.getInputStream(zip.getEntry("starts.jsonl")).bufferedReader().use { it.readLines() }
                assertEquals((8..519).toList(), lines.map { org.json.JSONObject(it).getInt("count") })
            }
        } finally { root.deleteRecursively() }
    }

    @Test fun everyMainlandLabelIsShareableOnlyAsAnExactMatch() {
        for (channel in com.ma9.host.input.BoundGameClient.MAINLAND_CHANNELS.values) {
            val line = "游戏渠道 ${channel.labelZh}"
            assertEquals(line, DiagnosticBundlePackager.allowedSummary("$line\n$line 13800138000"))
        }
    }

    @Test fun shareableSummaryKeepsLastSixDistinctTransitionsAcrossRotationAndOnlyTrustedFacts() {
        val root = Files.createTempDirectory("ma9-ring").toFile()
        try {
            val dir = File(root, "debug/engine").apply { mkdirs() }
            File(dir, "journal.old.jsonl").writeText(listOf("home", "hub", "garage", "lobby").joinToString("\n") {
                """{"event":"page","page":"$it","risk":"CLEAR"}"""
            } + "\n")
            val unsafe = "13800138000 /sdcard/private"
            val press = """{"event":"press","page":"lobby","effect":"open","verdict":"unsure","nickname":"$unsafe"}"""
            File(dir, "journal.jsonl").writeText("""
                $press
                $press
                {"event":"page","page":"lobby","risk":"DIALOG"}
                {"event":"press","page":"$unsafe","effect":"dismiss","verdict":"sent"}
            """.trimIndent() + "\n")
            val marker = com.ma9.host.runtime.RunningMarker
            marker.markRunning(root, "multiplayer", unsafe, 100)
            marker.consumeUncleanExit(root, 101)
            val health = DiagnosticEnvironmentHealth.describe(5, true, 800, 400, intArrayOf(100, 0, 500, 380))
            val summary = health.joinToString("\n") + "\n亮度：$unsafe\n异常退出补记：$unsafe"
            val file = File(root, "diagnostic.zip")
            DiagnosticBundlePackager.writeShareableZip(file, summary, root, canvas)
            ZipFile(file).use { zip ->
                val body = zip.getInputStream(zip.getEntry("summary.txt")).bufferedReader().use { it.readText() }
                assertTrue("暂无可导出的发车记录" in body)
                assertTrue(health.all { it in body })
                assertTrue("异常退出补记" in body && "无限制" in body)
                assertFalse("13800138000" in body || "private" in body)
                val rows = body.lines().filter { " · 风险 " in it }
                assertEquals(6, rows.size)
                assertTrue("hub" in rows.first() && "DIALOG" in rows.last() && "dismiss" in rows.last())
            }
        } finally { root.deleteRecursively() }
    }

    @Test
    fun packOpaqueTightRgbaStripsRowPaddingAndForcesOpaqueAlpha() {
        val width = 3
        val height = 2
        val rowStride = width * 4 + 8 // 8 bytes GPU row alignment padding
        val raw = ByteArray(rowStride * height)

        // Row 0 pixel (0,0) = (10,20,30,0), pixel (2,0) = (40,50,60,128)
        raw[0] = 10; raw[1] = 20; raw[2] = 30; raw[3] = 0
        raw[8] = 40; raw[9] = 50; raw[10] = 60; raw[11] = 128.toByte()
        // Row 1 pixel (1,1) = (70,80,90,0)
        val r1 = rowStride
        raw[r1 + 4] = 70; raw[r1 + 5] = 80; raw[r1 + 6] = 90; raw[r1 + 7] = 0

        val tight = DiagnosticBundlePackager.packOpaqueTightRgba(raw, width, height, rowStride)
        assertNotNull(tight)
        tight!!
        assertEquals(width * height * 4, tight.size)

        // Row 0 pixel 0
        assertEquals(10, tight[0].toInt() and 0xFF)
        assertEquals(20, tight[1].toInt() and 0xFF)
        assertEquals(30, tight[2].toInt() and 0xFF)
        assertEquals(255, tight[3].toInt() and 0xFF)
        // Row 0 pixel 2
        assertEquals(40, tight[8].toInt() and 0xFF)
        assertEquals(50, tight[9].toInt() and 0xFF)
        assertEquals(60, tight[10].toInt() and 0xFF)
        assertEquals(255, tight[11].toInt() and 0xFF)
        // Row 1 pixel 1
        val dstR1 = width * 4
        assertEquals(70, tight[dstR1 + 4].toInt() and 0xFF)
        assertEquals(80, tight[dstR1 + 5].toInt() and 0xFF)
        assertEquals(90, tight[dstR1 + 6].toInt() and 0xFF)
        assertEquals(255, tight[dstR1 + 7].toInt() and 0xFF)

        // Invalid dimensions or truncated buffers return null safely
        assertNull(DiagnosticBundlePackager.packOpaqueTightRgba(ByteArray(4), 3, 2, rowStride))
        assertNull(DiagnosticBundlePackager.packOpaqueTightRgba(raw, 0, 2, rowStride))
        assertNull(DiagnosticBundlePackager.packOpaqueTightRgba(raw, 3, 2, 8))
    }

    @Test
    fun writeDiagnosticZipBundlesSanitizedSummaryLogsAndOriginalPng() {
        val dir = Files.createTempDirectory("ma9-bundle-test").toFile()
        try {
            val fakePng = byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3, 4)
            val outZip = File(dir, "ma9-diag-20261227-010000.zip")
            val result = DiagnosticBundlePackager.writeDiagnosticZip(
                outputFile = outZip,
                summaryText = "【MA9 诊断摘要】\n屏幕：2800×1260 / 560dpi\n蓝币 42,066 https://secret.example/hook",
                rawLogs = listOf(
                    "[01:00:01] [宿主] 蓝币 42,066 金币 28,633,314 secret=TopSecret99",
                    "   ",
                    "[01:00:02] [推送] webhook=https://qyapi.weixin.qq.com/send?key=abc123 serial=HA29ERJX",
                ),
                pngBytes = fakePng,
                frameWidth = 1600,
                frameHeight = 720,
                engineDataRoot = dir,
                engineCanvas = canvas,
            )

            assertTrue(result.file.isFile)
            assertTrue(result.sizeBytes > 0L)
            assertTrue(result.hasScreenshot)
            assertEquals(2, result.sanitizedLogCount)
            assertEquals(1600, result.frameWidth)
            assertEquals(720, result.frameHeight)

            ZipFile(outZip).use { zf ->
                val summaryEntry = zf.getEntry(DiagnosticBundlePackager.ENTRY_SUMMARY)
                val logsEntry = zf.getEntry(DiagnosticBundlePackager.ENTRY_RECENT_LOGS)
                val pngEntry = zf.getEntry(DiagnosticBundlePackager.ENTRY_LATEST_FRAME)
                assertNotNull(summaryEntry)
                assertNotNull(logsEntry)
                assertNotNull(pngEntry)
                assertNull(zf.getEntry(DiagnosticBundlePackager.ENTRY_FRAME_NOTE))

                val summary = zf.getInputStream(summaryEntry).readBytes().toString(Charsets.UTF_8)
                val logs = zf.getInputStream(logsEntry).readBytes().toString(Charsets.UTF_8)
                val png = zf.getInputStream(pngEntry).readBytes()
                val journal = zf.getInputStream(zf.getEntry(DiagnosticBundlePackager.ENTRY_ENGINE_JOURNAL))
                    .readBytes().toString(Charsets.UTF_8)

                assertTrue(summary.contains("2800×1260 / 560dpi"))
                assertFalse(summary.contains("42,066"))
                assertFalse(summary.contains("secret.example"))

                assertFalse(logs.contains("42,066"))
                assertFalse(logs.contains("28,633,314"))
                assertFalse(logs.contains("TopSecret99"))
                assertFalse(logs.contains("abc123"))
                assertFalse(logs.contains("HA29ERJX"))
                assertTrue(logs.contains("[已隐藏余额]"))
                assertTrue(logs.contains("[已隐藏密钥]"))
                assertArrayEquals(fakePng, png)
                assertTrue(journal.contains("\"canvas_width\":1600"))
                assertTrue(journal.contains("\"safe_inset_left_720p\":48"))
                assertTrue(journal.contains("\"safe_inset_right_720p\":20"))
                assertTrue(journal.contains("\"app_version\":\"0.1.0-beta-debug\""))
            }
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun sourceRevisionAllowsOnlyShortLowercaseHashes() {
        val dir = Files.createTempDirectory("ma9-build-context").toFile()
        try {
            for (revision in listOf("", "123456", "TesterPrivate", "../path", "1234567890123", "abc\n1234")) {
                assertFalse(DiagnosticEngineJournal.collect(dir, canvas.copy(revision = revision)).contains("revision"))
            }
            assertTrue(DiagnosticEngineJournal.collect(dir, canvas.copy(revision = "ab12c34"))
                .contains("\"revision\":\"ab12c34\""))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun keepsFailureStagesAndPickerEvidenceWithoutRawTextOrDate() {
        val dir = Files.createTempDirectory("ma9-stages").toFile()
        try {
            val engine = File(dir, "debug/engine").apply { mkdirs() }
            val inputs = mapOf(
                "first" to mapOf("event" to "exception", "stage" to "run", "state" to "entry_wait",
                    "cause" to "frame_timeout", "at" to 1728000001.50, "frames" to "/private/path"),
                "second" to mapOf("event" to "no_picture", "stage" to "account_recheck",
                    "cause" to "private", "at" to Double.NaN),
                "scan" to mapOf("event" to "picker_step", "visible" to 0, "uncertain" to 123456,
                    "action" to "unsure", "reason" to "garage_cards_unreadable", "swept" to true),
                "end" to mapOf("event" to "loot_report", "result" to "missing", "unknown_coin_rounds" to 1),
                "picked" to mapOf("event" to "choice", "choice" to "ready", "model" to "private", "fuel" to 2, "capacity" to 6),
                "overflow" to mapOf("event" to "choice", "choice" to "ready", "fuel" to 65536, "capacity" to 7),
                "invalid" to mapOf("event" to "choice", "choice" to "ready", "fuel" to 3, "capacity" to 0),
                "debit" to mapOf("event" to "ticket_reconcile", "mode" to "daily.hunt", "ok" to true,
                    "ticket_cost" to 2, "tickets_spent_net" to 1, "blue_delta" to 123456),
                "board" to mapOf("event" to "hunt_board", "complete" to true, "targets" to 5, "title" to "private"),
                "goals" to mapOf("event" to "hunt_progress", "met" to 2, "total" to 3, "car" to "private",
                    "blueprint_progress" to true, "gap_ms" to -2),
                "summary" to mapOf("event" to "round_report", "starts_sent" to 3, "race_in_flight" to false),
            )
            File(engine, "journal.jsonl").writeText(inputs.keys.joinToString("\n", postfix = "\n"))
            val report = DiagnosticEngineJournal.collect(dir, canvas) { line -> inputs.getValue(line)::get }
            for (expected in listOf("frame_timeout", "entry_wait", "account_recheck", "garage_cards_unreadable",
                "missing", "\"utc_second\":1}", "\"visible\":0", "\"unknown_coin_rounds\":1")) {
                assertTrue(report.contains(expected))
            }
            for (secret in listOf("1728000001", "private", "NaN", "123456")) assertFalse(report.contains(secret))
            assertTrue(report.contains("\"fuel\":2,\"capacity\":6"))
            assertTrue(report.contains("\"fuel\":65536,\"capacity\":7"))
            assertFalse(report.contains("\"fuel\":3"))
            for (proof in listOf("\"ticket_cost\":2", "\"blue_dropped\":false", "\"targets\":5",
                "\"blueprint_progress\":true", "\"met\":2", "\"starts_sent\":3")) assertTrue(report.contains(proof))
            assertFalse(report.contains("gap_ms"))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun engineJournalSkipsMalformedUnknownAndSensitiveContent() {
        val dir = Files.createTempDirectory("ma9-engine-journal-test").toFile()
        try {
            val engine = File(dir, "debug/engine").apply { mkdirs() }
            File(engine, "journal.old.jsonl").writeText("old\n")
            File(engine, "journal.jsonl").writeText("invalid\nunknown\npage\ntrack\nrace\nroute\nmissing\nsettlement\npartial")
            File(engine, "starts.jsonl").writeText("ledgerSecret\n")
            val inputs = mapOf(
                "old" to mapOf("event" to "job", "name" to "classic", "session" to "private-session"),
                "unknown" to mapOf("event" to "private-event-name", "risk" to "CLEAR"),
                "page" to mapOf(
                    "event" to "page", "page" to "detail", "risk" to "OFFER",
                    "words" to listOf("raw-ocr-private-name"), "note" to "/data/user/0/private-path",
                    "mode" to "account-name", "time" to 1987654321, "coins" to 987654321,
                    "reason" to "serial=PRIVATE1234 secret=private-key",
                ),
                "track" to mapOf(
                    "event" to "track", "method" to "ocr", "decision" to "loading_ocr",
                    "route" to listOf("raw-private-nested-value"), "result" to "bad-uid",
                ),
                "race" to mapOf("event" to "race", "status" to "unconfirmed", "reason" to "hud_lost_without_result",
                    "progress" to 0, "fired" to 0, "takeover" to false, "event_id" to 987654321),
                "route" to mapOf("event" to "route_bound", "kind" to "replay", "event_id" to 421,
                    "actions" to 19, "reason" to "private-reason"),
                "missing" to mapOf("event" to "route_unavailable", "reason" to "route_missing",
                    "event_id" to 987654321, "actions" to "19"),
                "settlement" to mapOf("event" to "ticket_reconcile", "status" to "verified", "settled" to true),
                "partial" to mapOf("event" to "account_in_use"),
            )
            val report = DiagnosticEngineJournal.collect(dir, canvas) { line -> inputs.getValue(line)::get }
            val events = report.lineSequence().filterNot { it.isBlank() }.drop(1).toList()
            assertEquals(
                listOf(
                    """{"event":"job","name":"classic"}""",
                    """{"event":"page","page":"detail","risk":"OFFER"}""",
                    """{"event":"track","decision":"loading_ocr","method":"ocr"}""",
                    """{"event":"race","status":"unconfirmed","takeover":false,"reason":"hud_lost_without_result","progress":0,"fired":0}""",
                    """{"event":"route_bound","kind":"replay","event_id":421,"actions":19}""",
                    """{"event":"route_unavailable","reason":"route_missing"}""",
                    """{"event":"ticket_reconcile","status":"verified","settled":true}""",
                ),
                events,
            )
            for (sensitive in listOf("private", "SECRET", "SERIAL", "987654321", "ledgerSecret", "account_in_use")) {
                assertFalse(sensitive, report.contains(sensitive, ignoreCase = true))
            }
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun stageReportKeepsOnlyKnownEvidenceAndRejectsPrivateValues() {
        val dir = Files.createTempDirectory("ma9-stage").toFile()
        try {
            val engine = File(dir, "debug/engine").apply { mkdirs() }
            File(engine, "journal.jsonl").writeText("page\ncontrol\n")
            val report = DiagnosticEngineJournal.collect(dir, canvas) { line ->
                val fields = mapOf(
                    "event" to "stage_result", "stage" to line, "page" to "daily_gallery",
                    "cause" to if (line == "page") "private-user" else "trial_changed",
                    "confirmed" to false, "elapsed_ms" to 78, "samples" to -10, "attempts" to 9000,
                    "words" to "private-user", "blue_tokens" to 999999, "payload" to "private-user",
                )
                fields::get
            }
            assertTrue(report.contains("trial_changed"))
            assertTrue(report.contains("\"elapsed_ms\":78"))
            for (word in listOf("private-user", "999999", "samples", "attempts", "payload", "words")) {
                assertFalse(report.contains(word))
            }
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun engineJournalKeepsNewestRowsWithinInputAndOutputCaps() {
        val dir = Files.createTempDirectory("ma9-engine-journal-cap").toFile()
        try {
            val engine = File(dir, "debug/engine").apply { mkdirs() }
            File(engine, "journal.jsonl").writeText("availableAtBeginning\n" +
                "x".repeat(DiagnosticEngineJournal.MAX_TAIL_BYTES + 1) +
                "\n" + "race\n".repeat(DiagnosticEngineJournal.MAX_EVENTS + 1) + "last\n")
            val parsed = mutableListOf<String>()
            val report = DiagnosticEngineJournal.collect(dir, canvas.copy(safeLeft = -9, versionName = "wrong@email")) { line ->
                parsed += line
                val fields = if (line == "last") {
                    mapOf("event" to "state", "name" to "settle", "previous" to "drive")
                } else {
                    mapOf("event" to "race", "state" to "drive", "previous" to "matching", "mode" to "classic",
                        "page" to "race", "risk" to "DIALOG", "status" to "interrupted", "recognition" to "loading_ocr",
                        "method" to "manual_replay", "decision" to "fallback_track", "settlement" to "unresolved",
                        "route" to "smart_drive", "takeover" to true)
                }
                fields::get
            }
            assertFalse("availableAtBeginning" in parsed)
            assertTrue(report.toByteArray(Charsets.UTF_8).size <= DiagnosticEngineJournal.MAX_OUTPUT_BYTES)
            assertTrue(report.lineSequence().count { it.isNotBlank() } <= DiagnosticEngineJournal.MAX_EVENTS + 1)
            assertTrue(report.trimEnd().endsWith("""{"event":"state","previous":"drive","name":"settle"}"""))
            assertFalse(report.contains("wrong@email"))
            assertFalse(report.contains("safe_inset_left_720p"))
        } finally {
            dir.deleteRecursively()
        }
    }

    @Test
    fun writeDiagnosticZipHandlesMissingFrameAndPrunesOlderBundles() {
        val dir = Files.createTempDirectory("ma9-bundle-prune").toFile()
        try {
            val unrelated = File(dir, "keep-me.txt").apply { writeText("ok") }
            for (i in 1..7) {
                val f = File(dir, "ma9-diag-20261227-01000$i.zip")
                DiagnosticBundlePackager.writeDiagnosticZip(
                    outputFile = f,
                    summaryText = "summary-$i",
                    rawLogs = emptyList(),
                    pngBytes = null,
                    maxRetained = 3,
                )
                f.setLastModified(1_700_000_000_000L + i * 1000L)
            }

            val remaining = dir.listFiles()
                ?.filter { it.name.startsWith("ma9-diag-") && it.name.endsWith(".zip") }
                ?.map { it.name }
                ?.sorted()
                .orEmpty()
            assertEquals(3, remaining.size)
            assertTrue(remaining.contains("ma9-diag-20261227-010007.zip"))
            assertTrue(unrelated.isFile)

            ZipFile(File(dir, "ma9-diag-20261227-010007.zip")).use { zf ->
                assertNull(zf.getEntry(DiagnosticBundlePackager.ENTRY_LATEST_FRAME))
                assertNotNull(zf.getEntry(DiagnosticBundlePackager.ENTRY_FRAME_NOTE))
            }
        } finally {
            dir.deleteRecursively()
        }
    }
}
