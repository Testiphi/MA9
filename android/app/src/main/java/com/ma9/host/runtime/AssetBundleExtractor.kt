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

    fun ensurePrepared(): SandboxDirs {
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
        val stampFile = File(bundleRoot, ".bundle_version")
        val expectedStamp = "${BuildConfig.VERSION_NAME}-${BuildConfig.VERSION_CODE}-$manifestHash"
        val alreadyReady = stampFile.isFile &&
            stampFile.readText().trim() == expectedStamp &&
            File(ocrModelDir, "det.onnx").isFile &&
            File(ocrModelDir, "rec.onnx").isFile &&
            File(ocrModelDir, "keys.txt").isFile &&
            File(ocrModelDir, "english_v4/rec.onnx").isFile &&
            File(ocrModelDir, "english_v4/keys.txt").isFile &&
            File(bundleRoot, "assets/resource/vision_rules.json").isFile

        if (!alreadyReady) {
            if (bundleRoot.exists()) {
                bundleRoot.deleteRecursively()
            }
            bundleRoot.mkdirs()
            copyAssetTree(context.assets, "ma9_bundle", bundleRoot)
            stampFile.writeText(expectedStamp)
        }

        return SandboxDirs(
            bundleRoot = bundleRoot,
            dataRoot = dataRoot,
            ocrModelDir = ocrModelDir,
        )
    }

    private fun copyAssetTree(assets: AssetManager, assetPath: String, destDir: File) {
        val children = assets.list(assetPath) ?: return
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
