package com.ma9.host.ui

import android.app.AlertDialog
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import com.ma9.host.input.BoundGameClient
import com.ma9.host.runtime.PythonBridge
import com.ma9.host.runtime.QueueRunPolicy
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream

/**
 * Targeted mainland game detection and rule updates.
 */
internal object HostChannelAndRulesHelper {

    private const val MAX_IMPORT_BYTES = 32L * 1024L * 1024L

    fun detectInstalledMainlandPackages(context: Context): List<String> {
        val pm = context.packageManager
        runCatching { BoundGameClient.discover(pm) }
        val found = mutableListOf<String>()
        for ((pkg, spec) in BoundGameClient.channels) {
            val installed = runCatching {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    pm.getPackageInfo(pkg, PackageManager.PackageInfoFlags.of(0L))
                } else {
                    @Suppress("DEPRECATION")
                    pm.getPackageInfo(pkg, 0)
                }
                true
            }.getOrDefault(false)
            if (installed || runCatching {
                val component = spec.launcherComponent
                @Suppress("DEPRECATION")
                val info = pm.getActivityInfo(requireNotNull(android.content.ComponentName.unflattenFromString(component)), 0)
                info.enabled && info.exported && info.applicationInfo.enabled
            }.getOrDefault(false)) found.add(pkg)
        }
        return found
    }

    // The Python channel list is static. Keep the same on-disk schema for host-only choices too.
    fun syncChannels(context: Context, dataRootPath: String) =
        saveChannels(File(dataRootPath), detectInstalledMainlandPackages(context))

    @Synchronized
    fun saveChannels(root: File, installed: List<String>, selected: String? = null): JSONObject {
        val doc = channelDoc(root, installed)
        val choice = selected ?: doc.optString("selected_package").ifEmpty { installed.singleOrNull().orEmpty() }
        require(choice.isEmpty() || choice == BoundGameClient.MANUAL || choice in installed && BoundGameClient.known(choice))
        val label = if (choice == BoundGameClient.MANUAL) BoundGameClient.MANUAL_LABEL
            else BoundGameClient.channels[choice]?.labelZh ?: "自动"
        doc.put("selected_package", choice).put("selected_channel", label)
        val file = File(root, "config/game_channel.json")
        file.parentFile?.mkdirs()
        val tmp = File.createTempFile("channel", ".tmp", file.parentFile)
        try {
            tmp.writeText(doc.toString())
            check(tmp.renameTo(file))
        } finally {
            tmp.delete()
        }
        return doc
    }

    fun channelDoc(root: File, installed: Collection<String>): JSONObject {
        val selected = runCatching {
            JSONObject(File(root, "config/game_channel.json").readText()).optString("selected_package").trim()
        }.getOrDefault("")
        val rows = JSONArray()
        for (spec in BoundGameClient.channels.values) {
            if (spec.pkg in installed) rows.put(JSONObject().put("package", spec.pkg).put("channel", spec.labelZh))
        }
        return JSONObject().put("installed", rows).put("selected_package",
            selected.takeIf { it == BoundGameClient.MANUAL || it in installed && BoundGameClient.known(it) }.orEmpty())
    }

    fun needsChoice(doc: JSONObject): Boolean {
        val rows = doc.optJSONArray("installed") ?: return false
        val packages = (0 until rows.length()).mapNotNull { rows.optJSONObject(it)?.optString("package") }
            .filter { BoundGameClient.known(it) }.toSet()
        return doc.optString("selected_package") != BoundGameClient.MANUAL && packages.size >= 2 && doc.optString("selected_package") !in packages
    }

    fun formatChannelSummary(syncDoc: JSONObject): String {
        val arr = syncDoc.optJSONArray("installed")
        val count = arr?.length() ?: 0
        if (syncDoc.optString("selected_package") == BoundGameClient.MANUAL)
            return "游戏渠道：${BoundGameClient.MANUAL_LABEL}"
        if (count == 0) return "游戏渠道：未检测到国服客户端，点此选择框架分身 / 手动前台"
        if (needsChoice(syncDoc)) return QueueRunPolicy.MULTIPLE_CHANNELS
        val selPkg = syncDoc.optString("selected_package", "")
        val selLabel = BoundGameClient.channels[selPkg]?.labelZh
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
        val arr = syncDoc.optJSONArray("installed") ?: JSONArray()
        val labels = mutableListOf<String>()
        val pkgs = mutableListOf<String>()
        if (arr.length() <= 1) {
            labels.add("自动识别")
            pkgs.add("")
        }
        for (i in 0 until arr.length()) {
            val item = arr.optJSONObject(i) ?: continue
            val pkg = item.optString("package")
            val ch = BoundGameClient.channels[pkg]?.labelZh ?: continue
            labels.add("$ch（$pkg）")
            pkgs.add(pkg)
        }
        labels.add(BoundGameClient.MANUAL_LABEL)
        pkgs.add(BoundGameClient.MANUAL)
        val currentPkg = syncDoc.optString("selected_package", "")
        val checkedIdx = pkgs.indexOf(currentPkg)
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
