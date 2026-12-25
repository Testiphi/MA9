package com.ma9.host.ui

import android.app.AlertDialog
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import com.ma9.host.input.BoundGameClient
import com.ma9.host.runtime.PythonBridge
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream

/**
 * Helper for non-root 8-channel (9-package) mainland game detection & dual-channel pure-data rule updates.
 */
internal object HostChannelAndRulesHelper {

    private const val MAX_IMPORT_BYTES = 32L * 1024L * 1024L

    fun detectInstalledMainlandPackages(context: Context): List<String> {
        val pm = context.packageManager
        val found = mutableListOf<String>()
        for (pkg in BoundGameClient.MAINLAND_CHANNELS.keys) {
            val installed = runCatching {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    pm.getPackageInfo(pkg, PackageManager.PackageInfoFlags.of(0L))
                } else {
                    @Suppress("DEPRECATION")
                    pm.getPackageInfo(pkg, 0)
                }
                true
            }.getOrDefault(false)
            if (installed) found.add(pkg)
        }
        return found
    }

    fun syncChannels(context: Context, dataRootPath: String): JSONObject {
        val installed = detectInstalledMainlandPackages(context)
        return PythonBridge.syncDetectedChannels(dataRootPath, installed)
    }

    fun formatChannelSummary(syncDoc: JSONObject): String {
        val arr = syncDoc.optJSONArray("installed")
        val count = arr?.length() ?: 0
        if (count == 0) return "游戏渠道：未检测到国服客户端"
        val selPkg = syncDoc.optString("selected_package", "")
        val selLabel = BoundGameClient.MAINLAND_CHANNELS[selPkg]?.labelZh
            ?: syncDoc.optString("selected_channel", "自动")
        return if (count == 1) {
            val onlyObj = arr?.optJSONObject(0)
            val ch = onlyObj?.optString("channel", selLabel) ?: selLabel
            "游戏渠道：已识别 ${ch}端"
        } else {
            "游戏渠道：已识别 $count 个（当前：$selLabel · 点此切换）"
        }
    }

    fun showChannelPicker(
        context: Context,
        syncDoc: JSONObject,
        onSelectPackage: (String) -> Unit,
    ) {
        val arr = syncDoc.optJSONArray("installed") ?: return
        if (arr.length() == 0) return
        val labels = mutableListOf("自动（按当前前台游戏识别）")
        val pkgs = mutableListOf("")
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val ch = item.optString("channel")
            val pkg = item.optString("package")
            labels.add("$ch（$pkg）")
            pkgs.add(pkg)
        }
        val currentPkg = syncDoc.optString("selected_package", "")
        val checkedIdx = pkgs.indexOf(currentPkg).coerceAtLeast(0)
        AlertDialog.Builder(context)
            .setTitle("选择目标游戏渠道")
            .setSingleChoiceItems(labels.toTypedArray(), checkedIdx) { dialog, which ->
                dialog.dismiss()
                onSelectPackage(pkgs[which])
            }
            .setNegativeButton("取消", null)
            .show()
    }

    fun importRulePackFromUri(context: Context, dataRootPath: String, uri: Uri): JSONObject {
        val tempFile = File(context.cacheDir, "incoming_rule_pack_${System.currentTimeMillis()}.tmp")
        try {
            val input = context.contentResolver.openInputStream(uri)
                ?: return JSONObject().put("ok", false).put("message_zh", "无法读取所选文件")
            input.use { ins ->
                FileOutputStream(tempFile).use { outs ->
                    val buf = ByteArray(16 * 1024)
                    var total = 0L
                    while (true) {
                        val read = ins.read(buf)
                        if (read < 0) break
                        total += read
                        if (total > MAX_IMPORT_BYTES) {
                            return JSONObject().put("ok", false).put("message_zh", "规则包超出大小上限")
                        }
                        outs.write(buf, 0, read)
                    }
                }
            }
            return PythonBridge.importLocalRulePack(dataRootPath, tempFile.absolutePath)
        } finally {
            runCatching { tempFile.delete() }
        }
    }
}
