package com.ma9.host.overlay
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.view.WindowManager
import android.widget.*
import com.ma9.host.runtime.PythonBridge
import com.ma9.host.service.Ma9ForegroundService
import org.json.JSONObject

/**
 * Pure JVM helper for MA9R1 clipboard extraction and plain-Chinese status copy (zero jargon).
 */
internal object OverlayRouteShareUi {
    private val TOKEN_REGEX = Regex("""MA9R1:[A-Za-z0-9_-]+""")

    fun extractCodeInput(boxText: String, clipText: String): String {
        val raw = boxText.trim().ifEmpty { clipText.trim() }
        if (raw.isEmpty() || raw.startsWith("MA9R1:")) return raw
        val token = TOKEN_REGEX.find(raw)?.value
        return token ?: raw
    }

    fun copyCurrent(ok: Boolean, code: String, title: String, write: (String) -> Unit): String {
        if (!ok || code.length > 24_576 || !TOKEN_REGEX.matches(code)) return "暂无可复制的路线，请先导入有效路线码"
        return runCatching {
            write(code)
            if (title.isBlank()) "已复制路线码" else "已复制「$title」路线码"
        }.getOrDefault("复制失败，请稍后重试")
    }

    fun formatStatusLine(
        active: Boolean,
        valid: Boolean,
        strategyTracks: Int,
        lootRoutes: Int,
        fileCount: Int,
        packVersion: String,
        statusZh: String = "",
    ): String {
        if (statusZh.isNotBlank()) return statusZh
        if (!valid) return "路线文件校验异常，已回退内置默认路线"
        if (strategyTracks > 0 || lootRoutes > 0) {
            val parts = buildList {
                if (strategyTracks > 0) add("覆写赛道 $strategyTracks 条")
                if (lootRoutes > 0) add("战利品路线 $lootRoutes 条")
            }
            return "已生效：${parts.joinToString(" · ")}"
        }
        if (active) {
            val ver = packVersion.ifBlank { "自定义" }
            return "已启用外置规则包（$ver，$fileCount 项），暂无单独导入路线"
        }
        return "当前使用内置默认路线（未覆写赛道 / 战利品）"
    }
    const val NEED_SHELL = "实操录制需连接 Shizuku（粘贴使用他人 MA9R1 路线码无需 Shizuku）"

    fun show(context: Context, recorded: JSONObject? = null, onClose: () -> Unit = {}) {
        val body = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            val pad = OverlayTheme.dp(context, 16f)
            setPadding(pad, 0, pad, pad)
        }
        val dialog = AlertDialog.Builder(context).setTitle(if (recorded == null) "路线码管理" else "本局录制完成")
            .setView(ScrollView(context).apply { addView(body) }).setNegativeButton("关闭", null).create()
        if (context !is Activity) dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
        dialog.setOnDismissListener { onClose() }
        val clipboard = context.getSystemService(ClipboardManager::class.java)
        val feedback = TextView(context)
        val box = EditText(context).apply { hint = "MA9R1: 路线码"; maxLines = 3 }
        val maps = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        fun copy(result: JSONObject) {
            feedback.text = copyCurrent(result.optBoolean("ok"), result.optString("code"), result.optString("title")) {
                clipboard.setPrimaryClip(ClipData.newPlainText("MA9 路线码", it))
            }
        }
        fun button(label: String, click: () -> Unit) = Button(context).apply {
            text = label
            textSize = 13f
            setOnClickListener { click() }
        }
        var busy = false
        fun request(op: String, row: JSONObject = JSONObject(), delta: Int = 0) {
            if (busy) return
            busy = true
            PythonBridge.routes(context.applicationContext, op, row, delta) { result ->
                body.post {
                    busy = false
                    if (!dialog.isShowing) return@post
                    if (!result.optBoolean("ok")) {
                        feedback.text = result.optString("message_zh", "暂时无法操作，请检查路线码或更新应用")
                    } else if (op == "export_route_override") copy(result)
                    else if (op != "list_route_overrides") {
                        feedback.text = result.optString("message_zh", "已更新该图路线")
                        if (op == "import") box.setText("")
                        request("list_route_overrides")
                    } else {
                        val list = result.optJSONArray("routes") ?: result.optJSONArray("items")
                            ?: result.optJSONArray("overrides")
                        maps.removeAllViews()
                        maps.addView(TextView(context).apply { text = "已覆盖地图（${list?.length() ?: 0}）" })
                        for (i in 0 until (list?.length() ?: 0)) {
                            val item = list?.optJSONObject(i) ?: continue
                            val kind = if (item.optString("kind") == "daily_loot") "战利品" else "赛道"
                            val title = "$kind · " + listOf("city", "track", "variant_key").mapNotNull { item.opt(it) as? String }.joinToString(" · ")
                            maps.addView(TextView(context).apply { text = title; textSize = 15f })
                            val controls = LinearLayout(context)
                            fun add(label: String, action: String, shift: Int = 0) {
                                controls.addView(button(label) { request(action, item, shift) }.apply {
                                    setPadding(0, 0, 0, 0)
                                }, LinearLayout.LayoutParams(0, -2, 1f))
                            }
                            add("复制", "export_route_override")
                            add("-1%", "nudge_route_override_progress", -1)
                            add("+1%", "nudge_route_override_progress", 1)
                            add("恢复默认", "remove_route_override")
                            maps.addView(controls)
                        }
                    }
                }
            }
        }
        fun applyCode(code: String) {
            if (!TOKEN_REGEX.matches(code) || code.length > 24576) feedback.text = "请先粘贴有效的 MA9R1 路线码"
            else request("import", JSONObject().put("code", code))
        }
        if (recorded != null) {
            body.addView(TextView(context).apply { text = recorded.optString("title") })
            body.addView(button("复制 MA9R1 路线码") { copy(recorded) })
            body.addView(button("立即覆盖本机该图策略") { applyCode(recorded.optString("code")) })
        } else {
            body.addView(box)
            body.addView(button("粘贴剪贴板路线码") {
                val clip = runCatching { clipboard.primaryClip?.getItemAt(0)?.text?.toString() }.getOrNull()
                box.setText(extractCodeInput("", clip.orEmpty()))
                if (box.text.isBlank()) feedback.text = "未读到路线码，请长按输入框粘贴"
            })
            body.addView(button("导入并应用") { applyCode(extractCodeInput(box.text.toString(), "")) })
        }
        body.addView(feedback)
        body.addView(maps)
        if (runCatching { dialog.show() }.isFailure) {
            Toast.makeText(context, "无法显示路线面板，请检查悬浮窗权限", Toast.LENGTH_LONG).show()
            return
        }
        if (recorded == null) request("list_route_overrides")
    }
}
