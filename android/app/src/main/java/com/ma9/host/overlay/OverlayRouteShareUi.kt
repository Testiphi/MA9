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
import com.ma9.host.runtime.CustomEventTapeManager
import com.ma9.host.runtime.OverlayConfigStore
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

    fun finishTape(context: Context, id: String, result: JSONObject, steps: List<CustomEventTapeManager.Step>) {
        val store = OverlayConfigStore(context)
        val title = store.displayTitleFor(if (id.startsWith("live_")) "live:" + id.removePrefix("live_") else id)
        val dialog = AlertDialog.Builder(context).setTitle("录制完成 · $title")
            .setMessage("${result.optString("title")} · ${steps.size} 步 / ${result.optLong("duration_ms") / 1000} 秒\n保存后仅在本机为该赛事启用循环，替换之前的录制。")
            .setNegativeButton("放弃", null)
            .setPositiveButton("⏹ 完成保存") { _, _ ->
                val message = runCatching {
                    CustomEventTapeManager(context.filesDir).save(id, steps, store)
                    "已保存并绑定至「$title」，已启用本地录制循环"
                }.getOrDefault("未能保存，请检查本机存储空间")
                Toast.makeText(context, message, Toast.LENGTH_LONG).show()
            }.create()
        dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
        runCatching { dialog.show() }.onFailure {
            Toast.makeText(context, "无法显示保存窗口，请检查悬浮窗权限", Toast.LENGTH_LONG).show()
        }
    }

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
        var routes = emptyList<JSONObject>()
        var editing: AlertDialog? = null

        fun show(dialog: AlertDialog) {
            if (context !is Activity) dialog.window?.setType(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY)
            dialog.show()
        }

        fun test(row: JSONObject) {
            val key = row.optString("track_key")
            if (busy || key.isBlank()) return feedback("请等待路线加载完成")
            val params = JSONObject().put("track_key", key)
            if (actions != null) {
                actions.onSetImeFocusable(false)
                actions.onRunSingleTask("route_test", params)
            } else if (context is Activity && FloatingOverlayController.runRouteFromActivity(params)) {
                close()
                context.moveTaskToBack(true)
            } else feedback("请先启动画面采集与悬浮窗")
        }

        fun edit(result: JSONObject) {
            val steps = result.optJSONArray("actions") ?: return feedback("未读到路线动作")
            val valid = result.optJSONArray("valid_actions") ?: return feedback("当前版本未提供动作列表")
            val choices = List(valid.length()) { valid.getString(it) }
            val labels = mapOf("hold_drift" to "漂移", "nitro_cut" to "刹车断气", "nitro_yellow" to "单喷",
                "nitro_blue" to "蓝喷", "double_tap_360" to "双点360", "nitro_sw" to "紫喷",
                "swipe_left" to "左选路", "swipe_right" to "右选路", "nitro_orange" to "橙喷",
                "nitro_pair" to "双喷", "tap" to "点按")
            val rows = MutableList(steps.length()) { steps.getJSONObject(it) }
            val list = column()
            val panel = column().apply {
                setPadding(pad, pad, pad, pad)
                setBackgroundColor(OverlayTheme.color(OverlayTheme.BG_CONSOLE))
            }
            val dialog = AlertDialog.Builder(context).setTitle(result.optString("track") + " · 编辑动作")
                .setView(panel).setNegativeButton("取消", null).create()
            editing = dialog
            dialog.setOnDismissListener { if (editing === dialog) editing = null }
            panel.addView(ScrollView(context).apply { addView(list) }, LinearLayout.LayoutParams(-1, 0, 1f))
            fun render() {
                rows.sortBy { it.optDouble("progress") }
                list.removeAllViews()
                fun modify(old: JSONObject?) {
                    // A tap requires a target. Keep its original coordinates but never invent one.
                    val keys = choices.filter { it != "tap" || old?.has("target") == true }
                    if (keys.isEmpty()) return feedback("没有可编辑动作")
                    val fields = column().apply { setPadding(pad, pad, pad, pad) }
                    val type = Spinner(context).apply {
                        adapter = ArrayAdapter(context, android.R.layout.simple_spinner_dropdown_item, keys.map { labels[it] ?: it })
                        setSelection(keys.indexOf(old?.optString("action") ?: "hold_drift").coerceAtLeast(0))
                    }
                    fields.addView(type)
                    fun number(label: String, value: String, decimal: Boolean): EditText {
                        fields.addView(TextView(context).apply { text = label })
                        return EditText(context).apply {
                            inputType = android.text.InputType.TYPE_CLASS_NUMBER or
                                (if (decimal) android.text.InputType.TYPE_NUMBER_FLAG_DECIMAL else 0)
                            setText(value)
                            selectAll()
                            fields.addView(this)
                        }
                    }
                    val progress = number("触发进度（0 ~ 100%）", old?.optString("progress") ?: "0", true)
                    val duration = number("持续时间（毫秒）", old?.optString("duration_ms") ?: "300", false)
                    val form = AlertDialog.Builder(context).setTitle(if (old == null) "新增一步" else "修改动作")
                        .setView(ScrollView(context).apply { addView(fields) }).setNegativeButton("取消", null)
                        .setPositiveButton("确定", null).create()
                    show(form)
                    form.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
                        val p = progress.text.toString().toDoubleOrNull()
                        val ms = duration.text.toString().toIntOrNull()
                        when {
                            p == null || p !in 0.0..100.0 -> progress.error = "请输入 0 到 100"
                            ms == null || ms !in 0..8000 -> duration.error = "请输入 0 到 8000"
                            else -> {
                                val step = old ?: JSONObject().also { rows.add(it) }
                                val action = keys[type.selectedItemPosition]
                                step.put("action", action).put("progress", p).put("duration_ms", ms)
                                step.put("lane", when (action) { "swipe_left" -> -1; "swipe_right" -> 1; else -> JSONObject.NULL })
                                form.dismiss()
                                render()
                            }
                        }
                    }
                }
                for (step in rows) {
                    val line = list.inlineRow()
                    val key = step.optString("action")
                    val text = "${step.optString("progress")}%   ${labels[key] ?: key}   ${step.optInt("duration_ms")} ms"
                    line.addView(button(text) { modify(step) }, LinearLayout.LayoutParams(0, -2, 1f))
                    line.addView(button("删除") { rows.remove(step); render() })
                }
                list.add(button("＋ 新增一步") { modify(null) })
            }
            render()
            panel.add(button("保存微调", true) {
                if (rows.isEmpty()) return@button feedback("请至少保留一步动作")
                val selection = JSONObject().put("track_key", result.getString("track_key"))
                    .put("actions", org.json.JSONArray(rows.map { JSONObject(it.toString()) }))
                if (result.has("sha256")) selection.put("sha256", result.get("sha256"))
                request("save_actions", selection, saved = { dialog.dismiss() })
            })
            show(dialog)
            dialog.window?.setLayout((context.resources.displayMetrics.widthPixels * .9f).toInt(),
                (context.resources.displayMetrics.heightPixels * .9f).toInt())
        }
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

        fun request(op: String, row: JSONObject = JSONObject(), delta: Int = 0, recording: JSONObject? = null, saved: () -> Unit = {}) {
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
                        "inspect_actions" -> edit(result)
                        "save_actions" -> {
                            saved()
                            feedback("路线与分享码已更新 · ${result.optInt("step_count")} 步，清理 ${result.optInt("cleaned_dropped")} 步")
                            request("list_route_overrides")
                        }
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
            routes = if (list == null) emptyList() else List(list.length()) { list.optJSONObject(it) }.filterNotNull()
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
                val tools = maps.inlineRow()
                tools.addView(button("编辑动作") {
                    request("inspect_actions", JSONObject().put("track_key", item.optString("track_key")))
                }, LinearLayout.LayoutParams(0, -2, 1f))
                tools.addView(button("▶ 局内直测", true) { test(item) }, LinearLayout.LayoutParams(0, -2, 1f))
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

            body.add(button("▶ 局内直测 · 练习赛原位直测（零门票）", true) {
                if (routes.isEmpty()) feedback("请先导入或录制路线")
                else show(AlertDialog.Builder(context).setTitle("选择直测路线")
                    .setItems(routes.map(::mapTitle).toTypedArray()) { _, index -> test(routes[index]) }
                    .setNegativeButton("取消", null).create())
            })
            body.add(OverlayWidgets.makeNote(context, "手动开任意练习赛/生涯进图后点击，不走导航零耗票原位测试本路线"))
            body.add(OverlayWidgets.makeSectionHeader(context, "第 1 步 · 实操录制本局"))
            val shell = Ma9Application.shizukuBackend.remoteUid() in setOf(0, 2000)
            body.add(button("● 一键开录本局跑法", true) {
                val missing = com.ma9.host.runtime.RecordingSession.missing(Ma9ForegroundService.isProjectionReady,
                    com.ma9.host.input.Ma9AccessibilityService.isConnected(), Ma9Application.shizukuBackend.remoteUid() in setOf(0, 2000))
                if (missing != null) feedback(missing)
                else if (actions != null) {
                    actions.onSetImeFocusable(false)
                    actions.onRunSingleTask("human_record", JSONObject())
                } else if (context is Activity && FloatingOverlayController.recordFromActivity()) {
                    close()
                    context.moveTaskToBack(true)
                } else feedback("请先开启悬浮窗和画面采集，并让游戏停在发车前")
            })
            body.add(OverlayWidgets.makeNote(context,
                "① 在游戏菜单开启录制，再手动进局\n② 冲线或点悬浮球旁的状态条完成录制\n③ 自动生成路线码，确认后应用或分享"))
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
            body.addOnAttachStateChangeListener(object : View.OnAttachStateChangeListener {
                override fun onViewAttachedToWindow(view: View) = Unit
                override fun onViewDetachedFromWindow(view: View) { editing?.dismiss() }
            })
            body.post { request("list_route_overrides") }
            return body
        }
    }
}
