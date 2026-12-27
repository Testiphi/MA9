package com.ma9.host.overlay

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.util.zip.ZipFile

class ShareableDiagnosticsTest {
    @Test fun onlyApprovedFieldsLeaveTheAppAndRepeatedHoldsDoNotBuryTheRoute() {
        val root = Files.createTempDirectory("ma9-safe-diagnostic").toFile()
        try {
            File(root, "debug/engine").mkdirs()
            val injected = """{"before":[112233,998877],"session":"private-session","nickname":"nickSecret"}"""
            val lines = listOf(
                """{"event":"route_bound","kind":"strategy","track":"nickSecret","actions":10,"event_id":8}""",
                """{"event":"race","fired":10,"progress":99,"input_failures":0,"touch_counts":{"route_swipe_right":2,"nickname":"nickSecret"}}""",
            ) + List(100) { """{"event":"hold","page":"receipt","reason":"nickSecret"}""" } + listOf(
                """{"event":"loot_booked","settlement":"booked","zero_ticket":true,"blue_delta":0,"after":[112233,998877]}""",
                """{"event":"loot_progress","session":"private-session","rounds_settled":1,"coins_earned":4200}""",
                """{"event":"uncredited","reason":"balance_unreadable"}""",
                injected,
            )
            File(root, "debug/engine/journal.jsonl").writeText(lines.joinToString("\n", postfix = "\n"))
            val output = File(root, "local.zip")
            val result = DiagnosticBundlePackager.writeShareableZip(output,
                "【MA9 诊断摘要】\n版本 0.2.0-beta (103) · Android API 32\n游戏渠道 华为\n$injected\n输入通道 nickSecret",
                root, DiagnosticEngineJournal.Canvas(1600, 720, 78, 0, "0.2.0-beta", 103))
            assertFalse(result.hasScreenshot)
            ZipFile(output).use { archive ->
                assertEquals(setOf("summary.txt", "recent_logs.txt", "frame_note.txt", "engine_journal.jsonl"),
                    archive.entries().asSequence().map { it.name }.toSet())
                val body = archive.entries().asSequence().joinToString("\n") {
                    archive.getInputStream(it).bufferedReader().use { reader -> reader.readText() }
                }
                for (unsafe in listOf("before", "after", "112233", "998877", "private-session", "nickSecret", "nickname"))
                    assertFalse(unsafe, unsafe in body)
                for (word in listOf("0.2.0-beta", "游戏渠道 华为", "route_bound", "route_swipe_right", "loot_booked",
                    "balance_unreadable", "rounds_settled", "coins_earned", "input_failures")) assertTrue(word, word in body)
            }
        } finally {
            root.deleteRecursively()
        }
    }
}
