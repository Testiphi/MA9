package com.ma9.host.overlay
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.view.WindowManager
import android.view.View
import android.view.MotionEvent
import com.ma9.host.Ma9Application
import android.widget.*
import com.ma9.host.runtime.PythonBridge
import com.ma9.host.service.Ma9ForegroundService
import org.json.JSONObject

/**
 * Shared inline and dialog workbench. Route mutations always reload the authoritative list.
 */
internal object OverlayRouteShareUi {
    private val TOKEN_REGEX = Regex("""MA9R1:[A-Za-z0-9_-]+""")

    fun extractCodeInput(boxText: String, clipText: String): String {
        val raw = boxText.trim().ifEmpty { clipText.trim() }
        if (raw.startsWith("MA9R1:")) return raw.takeWhile { !it.isWhitespace() }
        val token = TOKEN_REGEX.find(raw)?.value
        return token ?: raw
    }

    // The companion reads enabled before delta. Never echo the listing's old value.
    internal fun toggleSelection(item: JSONObject): JSONObject = JSONObject()
        .put("track_key", item.getString("track_key"))
        .put("enabled", !item.optBoolean("enabled", true))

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
        val dialog = AlertDialog.Builder(context).setTitle(if (recorded == null) "路线管理" else "本局录制完成")
            .setNegativeButton("关闭", null).create()
        if (context !is Activity) dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
        dialog.setOnDismissListener { onClose() }
        val body = workspace(context, recorded = recorded, close = dialog::dismiss)
        dialog.setView(ScrollView(context).apply { addView(body) })
        if (runCatching { dialog.show() }.isFailure) {
            Toast.makeText(context, "无法显示路线面板，请检查悬浮窗权限", Toast.LENGTH_LONG).show()
        }
    }

    internal fun workspace(
        context: Context, actions: OverlayConsoleTabs.TabActions? = null,
        recorded: JSONObject? = null, close: () -> Unit = {},
    ): LinearLayout = Workbench(context, actions, recorded, close).build()

    private class Workbench(
        val context: Context, val actions: OverlayConsoleTabs.TabActions?,
        val recorded: JSONObject?, val close: () -> Unit,
    ) {
        val pad = OverlayTheme.dp(context, 10f)
        val clipboard = context.getSystemService(ClipboardManager::class.java)
        fun column() = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        val body = column().apply {
            setPadding(pad, pad, pad, pad)
            setBackgroundColor(OverlayTheme.color(OverlayTheme.BG_CONSOLE))
        }
        val maps = column()
        val manual = column().apply { visibility = View.GONE }
        val recent = column().apply {
            background = OverlayTheme.roundedBg(context, OverlayTheme.ACCENT_SKY_SOFT, 10f, OverlayTheme.BORDER_ACTIVE, 1f)
            setPadding(pad, pad, pad, pad)
        }
        val box = EditText(context).apply {
            hint = "MA9R1: 路线码"
            maxLines = 3
            textSize = 13f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            setOnTouchListener { v, event ->
                if (event.action == MotionEvent.ACTION_UP) actions?.onSetImeFocusable(true, v)
                false
            }
        }
        var busy = false

        fun feedback(text: String) = Toast.makeText(context, text, Toast.LENGTH_LONG).show()

        fun copy(result: JSONObject) = copyCurrent(
            result.optBoolean("ok"), result.optString("code"), result.optString("title"),
        ) { clipboard.setPrimaryClip(ClipData.newPlainText("MA9 路线码", it)) }

        fun button(label: String, primary: Boolean = false, click: () -> Unit) = OverlayWidgets.makeButton(
            context, label, if (primary) OverlayTheme.ACCENT_PRIMARY else OverlayTheme.BTN_SECONDARY,
            if (primary) OverlayTheme.ACCENT_PRIMARY_PRESSED else OverlayTheme.BTN_SECONDARY_PRESSED,
            if (primary) "#FFFFFFFF" else OverlayTheme.ACCENT_SKY, heightDp = if (primary) 42f else 34f,
            hPadDp = 4f, textSizeSp = if (primary) 13f else 11.5f, onClick = click,
        )

        fun LinearLayout.add(view: View) = addView(view, OverlayWidgets.vMargin(context, topDp = 5f))

        fun request(op: String, row: JSONObject = JSONObject(), delta: Int = 0, recording: JSONObject? = null) {
            if (busy) {
                feedback("正在处理上一项，请稍候")
                return
            }
            busy = true
            PythonBridge.routes(context.applicationContext, op, row, delta) { result ->
                android.os.Handler(android.os.Looper.getMainLooper()).post {
                    busy = false
                    val ok = result.optBoolean("ok")
                    val copied = if (ok && op == "import") {
                        Ma9ForegroundService.markRouteApplied(row.getString("code"))
                        recording?.let(::copy)
                    } else null
                    if (!body.isAttachedToWindow) return@post
                    if (!ok) {
                        feedback(result.optString("message_zh", "操作失败，请刷新路线列表"))
                    } else when (op) {
                        "export_route_override" -> feedback(copy(result))
                        "list_route_overrides" -> renderMaps(result)
                        else -> {
                            if (op == "import") {
                                box.setText("")
                                manual.visibility = View.GONE
                                if (Ma9ForegroundService.pendingRoute == null) recent.visibility = View.GONE
                                val map = result.optJSONObject("imported") ?: result
                                val title = mapTitle(map).ifBlank { recording?.optString("title").orEmpty() }
                                feedback("已应用 $title" + (copied?.let { "\n$it" } ?: ""))
                                if (recorded != null) {
                                    close()
                                    return@post
                                }
                            } else feedback(result.optString("message_zh", "已更新该图路线"))
                            request("list_route_overrides")
                        }
                    }
                }
            }
        }

        fun mapTitle(item: JSONObject) = listOf("city", "track").mapNotNull { item.opt(it) as? String }
            .filter { it.isNotBlank() }.joinToString(" · ")

        fun renderMaps(result: JSONObject) {
            val list = result.optJSONArray("routes") ?: result.optJSONArray("items") ?: result.optJSONArray("overrides")
            maps.removeAllViews()
            if (list == null || list.length() == 0) {
                maps.add(OverlayWidgets.makeNote(context, "暂无自定义路线，当前使用内置跑法。"))
                return
            }
            for (i in 0 until list.length()) {
                val item = list.optJSONObject(i) ?: continue
                val enabled = item.optBoolean("enabled", true)
                val variant = (item.opt("variant_key") as? String)?.takeIf { it.isNotBlank() }
                val title = mapTitle(item) + (variant?.let { " · $it" } ?: "")
                val row = maps.inlineRow()
                row.addView(OverlayWidgets.makeNote(context, title, OverlayTheme.TEXT_PRIMARY).apply {
                    textSize = 13f
                }, LinearLayout.LayoutParams(0, -2, 1f))
                row.addView(Switch(context).apply {
                    text = if (enabled) "已启用" else "已停用"
                    contentDescription = "$title · $text"
                    setTextColor(OverlayTheme.color(if (enabled) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.TEXT_MUTED))
                    isChecked = enabled
                    // Keep the last confirmed state until Python reports the updated list.
                    setOnClickListener {
                        isChecked = enabled
                        if (item.optString("track_key").isBlank()) feedback("请更新应用后再切换路线")
                        else request("toggle", toggleSelection(item), if (enabled) 0 else 1)
                    }
                })
                val controls = maps.inlineRow()
                fun action(label: String, op: String, shift: Int = 0) {
                    controls.addView(button(label) { request(op, item, shift) },
                        LinearLayout.LayoutParams(0, -2, 1f))
                }
                action("−1%", "nudge_route_override_progress", -1)
                action("+1%", "nudge_route_override_progress", 1)
                action("复制码", "export_route_override")
                controls.addView(button("删除") {
                    val confirm = AlertDialog.Builder(context).setTitle("删除「$title」的自定义路线？")
                        .setMessage("删除后将使用内置跑法。临时切换可直接停用。")
                        .setNegativeButton("取消", null)
                        .setPositiveButton("删除") { _, _ -> request("remove_route_override", item) }.create()
                    if (context !is Activity) confirm.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
                    confirm.show()
                }, LinearLayout.LayoutParams(0, -2, 1f))
                maps.add(OverlayWidgets.makeDivider(context, horizontal = true))
            }
        }

        // Android restricts clipboard reads to focused windows. The overlay normally
        // runs without input focus, and WindowManager applies that change asynchronously.
        fun paste(attempt: Int = 0) {
            if (!body.isShown) return
            if (actions != null && !body.hasWindowFocus() && attempt < 12) {
                if (attempt == 0) actions.onSetImeFocusable(true)
                body.postOnAnimation { paste(attempt + 1) }
                return
            }
            val text = runCatching { clipboard.primaryClip?.getItemAt(0)?.text?.toString() }.getOrNull()
            applyCode(extractCodeInput("", text.orEmpty()))
        }

        fun applyCode(code: String, recording: JSONObject? = null) {
            actions?.onSetImeFocusable(false)
            if (!TOKEN_REGEX.matches(code) || code.length > 24576) {
                manual.visibility = View.VISIBLE
                feedback("未读到有效的 MA9R1 路线码，请手动粘贴")
            } else request("import", JSONObject().put("code", code), recording = recording)
        }

        fun build(): LinearLayout {
            val pending = recorded ?: Ma9ForegroundService.pendingRoute
            if (pending != null) {
                recent.add(OverlayWidgets.makeSectionHeader(context, "刚录完：${pending.optString("title")}"))
                recent.add(button(if (recorded == null) "立即应用到本图并复制" else "立即应用本图并复制分享码", true) {
                    applyCode(pending.optString("code"), pending)
                })
                recent.add(button("仅复制分享码") { feedback(copy(pending)) })
                body.add(recent)
            }
            if (recorded != null) return body

            body.add(OverlayWidgets.makeSectionHeader(context, "第 1 步 · 实操录制本局"))
            val shell = Ma9Application.shizukuBackend.remoteUid() in setOf(0, 2000)
            body.add(button("● 一键开录本局跑法", true) {
                if (Ma9Application.shizukuBackend.remoteUid() !in setOf(0, 2000)) feedback(NEED_SHELL)
                else if (actions != null) {
                    actions.onSetImeFocusable(false)
                    actions.onRunSingleTask("human_record", JSONObject())
                } else if (context is Activity && FloatingOverlayController.recordFromActivity()) {
                    close()
                    context.moveTaskToBack(true)
                } else feedback("请先开启悬浮窗和画面采集，并让游戏停在发车前")
            })
            body.add(OverlayWidgets.makeNote(context,
                "① 进任意比赛，尽量在加载前点开录\n② 手动跑完本局并冲线\n③ 自动生成路线码，确认后应用或分享"))
            body.add(OverlayWidgets.makeNote(context, if (shell) "Shizuku 已连接" else NEED_SHELL,
                if (shell) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_PAUSED_TEXT))

            body.add(OverlayWidgets.makeSectionHeader(context, "第 2 步 · 一键导入他人路线码"))
            body.add(button("📋 从剪贴板一键粘贴导入 MA9R1", true) { paste() })
            body.add(button("手动粘贴路线码 ▾") {
                manual.visibility = if (manual.visibility == View.GONE) View.VISIBLE else View.GONE
                if (manual.visibility == View.GONE) actions?.onSetImeFocusable(false)
            })
            manual.add(box)
            manual.add(button("导入并应用") { applyCode(extractCodeInput(box.text.toString(), "")) })
            body.add(manual)
            body.add(OverlayWidgets.makeSectionHeader(context, "第 3 步 · 已保存的自定义地图路线"))
            body.add(OverlayWidgets.makeNote(context, "停用可保留存档并切回内置跑法。−1% 提前，+1% 延后。"))
            body.add(maps)
            body.post { request("list_route_overrides") }
            return body
        }
    }
}
