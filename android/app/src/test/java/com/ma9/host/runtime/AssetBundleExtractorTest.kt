package com.ma9.host.runtime

import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

class AssetBundleExtractorTest {
    @get:Rule val folder = TemporaryFolder()

    private fun fill(dir: File) {
        for (name in listOf("ocr/det.onnx", "ocr/rec.onnx", "ocr/keys.txt", "ocr/english_v4/rec.onnx",
            "ocr/english_v4/keys.txt", "assets/resource/vision_rules.json")) {
            File(dir, name).apply { parentFile!!.mkdirs(); writeText("complete") }
        }
    }

    @Test fun concurrentPreparationsPublishOnceAndIncompleteUpgradePreservesPreviousBundle() {
        val root = File(folder.root, "ma9_bundle")
        val memo = folder.root.resolve("ma9_data/state/account_memo.json")
        memo.parentFile!!.mkdirs()
        memo.writeText("preserve")
        val calls = AtomicInteger()
        val pool = Executors.newFixedThreadPool(4)
        try {
            val workers = List(8) {
                pool.submit {
                    AssetBundleExtractor.publish(root, "a") { calls.incrementAndGet(); fill(it) }
                    assertEquals("complete", File(root, "ocr/keys.txt").readText())
                }
            }
            workers.forEach { it.get() }
            assertEquals(1, calls.get())
            assertThrows(IllegalStateException::class.java) {
                AssetBundleExtractor.publish(root, "b") { File(it, "partial").writeText("partial") }
            }
            assertEquals("a", File(root, ".bundle_version").readText())
            assertTrue(root.renameTo(File(folder.root, "ma9_bundle.previous")))
            AssetBundleExtractor.publish(root, "a") { fail("recover without re-extraction") }
            AssetBundleExtractor.publish(root, "b", ::fill)
            assertEquals("b", File(root, ".bundle_version").readText())
            assertEquals("preserve", memo.readText())
        } finally {
            pool.shutdownNow()
        }
    }
}
