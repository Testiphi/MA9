package com.ma9.host.runtime

import android.content.Context
import android.content.res.AssetManager
import com.ma9.host.BuildConfig
import java.io.File
import java.io.FileOutputStream

/**
 * Separates read-only APK assets (extracted into noBackupFilesDir/ma9_bundle)
 * from writable runtime state (filesDir/ma9_data/{config,debug,output,logs}),
 * matching ma9_agent.device_port.StoragePaths.android(bundle_root, data_root).
 */
class AssetBundleExtractor(private val context: Context) {

    data class SandboxDirs(
        val bundleRoot: File,
        val dataRoot: File,
        val ocrModelDir: File,
    )

    companion object {
        private val prepareLock = Any()
        private val requiredFiles = listOf(
            "ocr/det.onnx", "ocr/rec.onnx", "ocr/keys.txt", "ocr/english_v4/rec.onnx",
            "ocr/english_v4/keys.txt", "assets/resource/vision_rules.json",
        )

        private fun complete(root: File) = requiredFiles.all { File(root, it).isFile && File(root, it).length() > 0 }

        internal fun publish(root: File, stamp: String, extract: (File) -> Unit) = synchronized(prepareLock) {
            val staging = File(root.parentFile, "ma9_bundle.pending")
            val backup = File(root.parentFile, "ma9_bundle.previous")
            // Recover a process death between the two same-filesystem renames.
            if (!root.exists() && backup.exists()) check(backup.renameTo(root))
            val marker = File(root, ".bundle_version")
            if (marker.isFile && marker.readText().trim() == stamp && complete(root)) {
                if (backup.exists()) backup.deleteRecursively()
                return@synchronized
            }
            check(!staging.exists() || staging.deleteRecursively())
            check(staging.mkdir())
            try {
                extract(staging)
                check(complete(staging)) { "资源包不完整" }
                File(staging, ".bundle_version").writeText(stamp)
                check(!backup.exists() || backup.deleteRecursively())
                if (root.exists()) check(root.renameTo(backup))
                if (!staging.renameTo(root)) {
                    if (backup.exists()) check(backup.renameTo(root))
                    error("无法更新资源包")
                }
                backup.deleteRecursively()
            } finally {
                if (staging.exists()) staging.deleteRecursively()
            }
        }
    }

    // Only publish under noBackupFilesDir. ma9_data/state belongs to the account across upgrades.
    fun ensurePrepared(): SandboxDirs = synchronized(prepareLock) {
        val bundleRoot = File(context.noBackupFilesDir, "ma9_bundle")
        val dataRoot = File(context.filesDir, "ma9_data")
        val ocrModelDir = File(bundleRoot, "ocr")

        listOf("config", "debug", "output", "logs").forEach { sub ->
            File(dataRoot, sub).mkdirs()
        }

        val manifestBytes = runCatching {
            context.assets.open("ma9_bundle/bundle_manifest.json").use { it.readBytes() }
        }.getOrNull()
        val manifestHash = if (manifestBytes != null) {
            java.security.MessageDigest.getInstance("SHA-256")
                .digest(manifestBytes)
                .take(8)
                .joinToString("") { "%02x".format(it) }
        } else {
            "nomf"
        }
        val expectedStamp = "${BuildConfig.VERSION_NAME}-${BuildConfig.VERSION_CODE}-$manifestHash"
        publish(bundleRoot, expectedStamp) { staging ->
            copyAssetTree(context.assets, "ma9_bundle", staging)
        }

        SandboxDirs(
            bundleRoot = bundleRoot,
            dataRoot = dataRoot,
            ocrModelDir = ocrModelDir,
        )
    }

    private fun copyAssetTree(assets: AssetManager, assetPath: String, destDir: File) {
        val children = assets.list(assetPath) ?: error("无法读取资源目录")
        if (children.isEmpty()) {
            destDir.parentFile?.mkdirs()
            assets.open(assetPath).use { input ->
                FileOutputStream(destDir).use { output ->
                    input.copyTo(output, bufferSize = 32 * 1024)
                }
            }
            return
        }
        destDir.mkdirs()
        for (name in children) {
            val childAsset = "$assetPath/$name"
            val childDest = File(destDir, name)
            copyAssetTree(assets, childAsset, childDest)
        }
    }
}
