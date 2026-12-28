package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.text.InputType
import android.view.Gravity
import android.view.MotionEvent
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import com.ma9.host.BuildConfig
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.PythonBridge
import org.json.JSONObject

/**
 * Extracted `TOOLS` workspace builder so `OverlayConsoleTabs.kt` stays compact and shrink-only.
 */
internal class OverlayToolsHelper(
    private val context: Context,
    private val rawContext: Context,
    private val config: OverlayConfigStore,
    private val prefs: OverlayPrefs,
    private val actions: OverlayConsoleTabs.TabActions,
    private val onImportedRefresh: () -> Unit,
) {
    private var etWebhookUrl: EditText? = null
    private var etWebhookSecret: EditText? = null
    private var tvWebhookFeedback: TextView? = null
    private var etRouteShareCode: EditText? = null
    private var tvRouteShareStatus: TextView? = null
    private var tvRouteShareFeedback: TextView? = null
    private var latencySamplesHolder: LinearLayout? = null
    private var webhookLoaded = false
    private var experienceHolder: LinearLayout? = null

    @SuppressLint("ClickableViewAccessibility")
    fun build(): LinearLayout {
        val scroll = ScrollView(context).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT,
            )
        }
        val inner = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 2f),
                OverlayTheme.dp(context, 10f),
            )
        }

        // Card 1: Read-only probes
        val diagCard = makeCard()
        diagCard.addView(OverlayWidgets.makeSectionHeader(context, "画面自检与延迟测速"))
        val diagBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 4f, bottomDp = 8f)
        }
        diagBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "页面自检",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.CAMERA, heightDp = 34f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = { actions.onRunSingleTask("screen_probe", JSONObject()) },
            ).apply { layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 34f), 1f) },
        )
        diagBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "延迟校准",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.TIMER, heightDp = 34f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = { actions.onRunSingleTask("latency_probe", JSONObject().put("samples", config.latencySamples)) },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 34f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 8f)
                }
            },
        )
        diagCard.addView(diagBtns)
        diagCard.addView(
            OverlayWidgets.makeButton(
                context, label = "清除中断锁",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, heightDp = 34f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = { actions.onRunSingleTask("clear_interrupted", JSONObject()) },
            ),
        )
        diagCard.addView(TextView(context).apply {
            text = "请先结束比赛，停在稳定画面。只归档中断的上一局，不计收益，不点击游戏。"
            setTextColor(android.graphics.Color.parseColor(OverlayTheme.TEXT_SECONDARY))
            textSize = 11f
            layoutParams = OverlayWidgets.vMargin(context, topDp = 5f, bottomDp = 8f)
        })
        if (BuildConfig.DEBUG) {
            diagCard.addView(
                OverlayWidgets.makeButton(
                    context, label = "零发车预演",
                    bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.PLAY, heightDp = 34f,
                    strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                    onClick = {
                        actions.onRunSingleTask(
                            "engine_preview",
                            JSONObject().put("preview", true).put("hours", 0.25)
                                .put("conflict", config.accountConflictPolicy),
                        )
                    },
                ).apply { layoutParams = OverlayWidgets.vMargin(context, bottomDp = 6f) },
            )
        }
        val sampleRow = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        sampleRow.addView(TextView(context).apply {
            text = "测速帧数"
            textSize = 11f
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
        })
        val sHolder = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
        latencySamplesHolder = sHolder
        rebuildSamples()
        sampleRow.addView(sHolder)
        diagCard.addView(sampleRow)

        val bundleBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 8f)
        }
        bundleBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "复制诊断摘要",
                bgHex = OverlayTheme.ACCENT_SKY_SOFT, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.SHIELD, heightDp = 32f, hPadDp = 8f, textSizeSp = 11f,
                strokeHex = OverlayTheme.BORDER_ACTIVE, strokeDp = 1f,
                onClick = {
                    val summary = OverlayDiagnosticSummary.sanitizeDiagnosticText(actions.buildDiagnosticSummary())
                    val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("MA9诊断摘要", summary))
                    Toast.makeText(rawContext, "已复制脱敏诊断摘要", Toast.LENGTH_SHORT).show()
                },
            ).apply { layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f) },
        )
        bundleBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "导出诊断包 (.zip)",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.STATE_RUNNING_TEXT, icon = OverlayIcon.EXPORT, heightDp = 32f, hPadDp = 8f, textSizeSp = 11f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = {
                    Toast.makeText(rawContext, "正在本地打包脱敏诊断包...", Toast.LENGTH_SHORT).show()
                    actions.onExportDiagnosticBundle { _, msg ->
                        Toast.makeText(rawContext, msg, Toast.LENGTH_LONG).show()
                    }
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1.15f).apply {
                    marginStart = OverlayTheme.dp(context, 8f)
                }
            },
        )
        diagCard.addView(bundleBtns)
        diagCard.addView(
            OverlayWidgets.makeButton(
                context, label = "复制浓缩诊断码（MA9D1，可直接电脑粘贴发群）",
                bgHex = OverlayTheme.ACCENT_SKY_SOFT, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.EXPORT, heightDp = 32f, hPadDp = 8f, textSizeSp = 11f,
                strokeHex = OverlayTheme.BORDER_ACTIVE, strokeDp = 1f,
                onClick = {
                    val code = runCatching { actions.buildCompactDiagnosticCode() }.getOrDefault("")
                    if (code.startsWith(DiagnosticCodeCodec.PREFIX)) {
                        val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        cm.setPrimaryClip(ClipData.newPlainText("MA9浓缩诊断码", code))
                        Toast.makeText(
                            rawContext,
                            "已复制浓缩诊断码（MA9D1，共 ${code.length} 字，可直接粘贴发群）",
                            Toast.LENGTH_LONG,
                        ).show()
                    } else {
                        Toast.makeText(rawContext, "暂时无法生成浓缩诊断码，请稍后重试", Toast.LENGTH_SHORT).show()
                    }
                },
            ),
            OverlayWidgets.vMargin(context, topDp = 6f),
        )
        diagCard.addView(
            OverlayWidgets.makeNote(context, "普通诊断包不含截图。下方带图导出会附上最近一帧并遮挡顶栏，发送前请检查聊天和通知。"),
            OverlayWidgets.vMargin(context, topDp = 4f),
        )
        (rawContext as? MaskedDiagnosticExport)?.let { exporter ->
            diagCard.addView(
                OverlayWidgets.makeButton(
                    context, label = "导出带图诊断包（遮挡顶栏）",
                    bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.CAMERA, heightDp = 32f,
                    strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                    onClick = {
                        exporter.exportMaskedDiagnostic { msg ->
                            Toast.makeText(rawContext, msg, Toast.LENGTH_LONG).show()
                        }
                    },
                ), OverlayWidgets.vMargin(context, topDp = 6f),
            )
        }
        inner.addView(diagCard, OverlayWidgets.vMargin(context, bottomDp = 10f))
        val feedback = makeCard()
        feedback.addView(OverlayWidgets.makeSectionHeader(context, "匿名体验改进（预留）"))
        feedback.addView(OverlayWidgets.makeNote(context,
            "可匿名发送卡点诊断或赛道完赛表现，不含账号、余额和截图。服务未启用时自动跳过。"))
        experienceHolder = LinearLayout(context).also { feedback.addView(it) }
        inner.addView(feedback, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 2: Webhook push
        val pushCard = makeCard()
        pushCard.addView(OverlayWidgets.makeSectionHeader(context, "挂机消息推送"))
        val etUrl = makeEdit("HTTPS 推送地址（企微 / 飞书 / 钉钉 / Bark 等）", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        val etSec = makeEdit("可选加签密钥", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        val tvFb = OverlayWidgets.makeNote(context, "保存或切页后自动归还游戏焦点")
        val pushBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 6f)
        }
        pushBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "保存",
                bgHex = OverlayTheme.ACCENT_PRIMARY, pressedHex = OverlayTheme.ACCENT_PRIMARY_PRESSED,
                fgHex = "#FFFFFFFF", icon = OverlayIcon.CHECK, heightDp = 32f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    tvFb.text = "保存中..."
                    actions.onSaveWebhook(etUrl.text.toString().trim(), etSec.text.toString().trim()) { ok, msg ->
                        tvFb.post {
                            tvFb.text = msg
                            tvFb.setTextColor(OverlayTheme.color(if (ok) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_STOPPED_TEXT))
                        }
                    }
                },
            ).apply { layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f) },
        )
        pushBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "发测试",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.STATE_RUNNING_TEXT, icon = OverlayIcon.BELL, heightDp = 32f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    actions.onRunSingleTask("webhook_test", JSONObject().put("dry_run", false))
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 6f)
                }
            },
        )
        if (BuildConfig.DEBUG) {
            pushBtns.addView(
                OverlayWidgets.makeButton(
                    context, label = "本地模拟",
                    bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                    fgHex = OverlayTheme.ACCENT_SKY, heightDp = 32f, hPadDp = 8f, textSizeSp = 11f,
                    strokeHex = OverlayTheme.BORDER_SUBTLE, strokeDp = 1f,
                    onClick = {
                        actions.onSetImeFocusable(false)
                        actions.onRunSingleTask("webhook_test", JSONObject().put("local_simulation", true))
                    },
                ).apply {
                    layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, OverlayTheme.dp(context, 32f)).apply {
                        marginStart = OverlayTheme.dp(context, 6f)
                    }
                },
            )
        }
        pushCard.addView(etUrl, OverlayWidgets.vMargin(context, topDp = 4f))
        pushCard.addView(etSec, OverlayWidgets.vMargin(context, topDp = 6f))
        pushCard.addView(tvFb, OverlayWidgets.vMargin(context, topDp = 4f))
        pushCard.addView(pushBtns)
        etWebhookUrl = etUrl
        etWebhookSecret = etSec
        tvWebhookFeedback = tvFb
        inner.addView(pushCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 3: Route share code (MA9R1) import, copy and reset
        val routeCard = makeCard()
        routeCard.addView(OverlayWidgets.makeSectionHeader(context, "路线分享码（MA9R1）"))
        val tvRouteStatus = TextView(context).apply {
            text = "正在读取当前路线状态..."
            textSize = 11f
            setTextColor(OverlayTheme.color(OverlayTheme.ACCENT_SKY))
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_SUBTLE, 1f)
            setPadding(
                OverlayTheme.dp(context, 9f),
                OverlayTheme.dp(context, 6f),
                OverlayTheme.dp(context, 9f),
                OverlayTheme.dp(context, 6f),
            )
        }
        val etRoute = makeEdit("粘贴 MA9R1: 路线码，或直接点下方剪贴板导入", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE).apply {
            maxLines = 2
            minLines = 1
            gravity = Gravity.TOP or Gravity.START
        }
        val tvRouteFb = OverlayWidgets.makeNote(context, "可复制最近导入且仍在使用的赛道或战利品路线")
        val routeBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 6f)
        }
        routeBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "剪贴板导入路线码（MA9R1）",
                bgHex = OverlayTheme.ACCENT_PRIMARY, pressedHex = OverlayTheme.ACCENT_PRIMARY_PRESSED,
                fgHex = "#FFFFFFFF", icon = OverlayIcon.IMPORT, heightDp = 32f, hPadDp = 8f, textSizeSp = 11f,
                onClick = {
                    val runImport: (String) -> Unit = { clipText ->
                        actions.onSetImeFocusable(false)
                        val code = OverlayRouteShareUi.extractCodeInput(etRoute.text.toString(), clipText)
                        tvRouteFb.text = "正在校验并导入路线码..."
                        tvRouteFb.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                        actions.onImportRouteShareCode(code) { ok, msg, st ->
                            tvRouteFb.post {
                                tvRouteFb.text = msg
                                tvRouteFb.setTextColor(OverlayTheme.color(if (ok) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_STOPPED_TEXT))
                                if (st != null) renderRouteStatus(st)
                                if (ok) {
                                    etRoute.setText("")
                                    Toast.makeText(rawContext, msg, Toast.LENGTH_SHORT).show()
                                }
                            }
                        }
                    }
                    val boxText = etRoute.text.toString().trim()
                    if (boxText.isNotEmpty()) {
                        runImport("")
                    } else {
                        actions.onSetImeFocusable(true, null)
                        etRoute.postDelayed({
                            val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                            val clipText = runCatching {
                                cm.primaryClip?.getItemAt(0)?.coerceToText(rawContext)?.toString().orEmpty()
                            }.getOrDefault("")
                            runImport(clipText)
                        }, 140L)
                    }
                },
            ).apply { layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1.55f) },
        )
        routeBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "还原默认路线",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.TEXT_SECONDARY, icon = OverlayIcon.RESTART, heightDp = 32f, hPadDp = 8f, textSizeSp = 11f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    tvRouteFb.text = "正在还原内置默认路线..."
                    tvRouteFb.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
                    actions.onResetRouteShare { ok, msg, st ->
                        tvRouteFb.post {
                            tvRouteFb.text = msg
                            tvRouteFb.setTextColor(OverlayTheme.color(if (ok) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_STOPPED_TEXT))
                            if (st != null) renderRouteStatus(st)
                            if (ok) {
                                etRoute.setText("")
                                Toast.makeText(rawContext, msg, Toast.LENGTH_SHORT).show()
                            }
                        }
                    }
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 6f)
                }
            },
        )
        routeCard.addView(tvRouteStatus, OverlayWidgets.vMargin(context, topDp = 4f))
        routeCard.addView(etRoute, OverlayWidgets.vMargin(context, topDp = 6f))
        routeCard.addView(tvRouteFb, OverlayWidgets.vMargin(context, topDp = 4f))
        routeCard.addView(routeBtns)
        routeCard.addView(
            OverlayWidgets.makeButton(
                context, label = "复制当前路线码（MA9R1）",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.EXPORT, heightDp = 32f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = { copyActiveRoute(tvRouteFb) },
            ), OverlayWidgets.vMargin(context, topDp = 6f),
        )
        routeCard.addView(
            OverlayWidgets.makeButton(
                context, label = "导出最近一局录制路线码（MA9R1）",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.STATE_RUNNING_TEXT, icon = OverlayIcon.EXPORT, heightDp = 32f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = { exportRecordedRoute(tvRouteFb) },
            ), OverlayWidgets.vMargin(context, topDp = 6f),
        )
        etRouteShareCode = etRoute
        tvRouteShareStatus = tvRouteStatus
        tvRouteShareFeedback = tvRouteFb
        inner.addView(routeCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        val carListCard = makeCard()
        carListCard.addView(MpCarListPanel(context, rawContext, actions::onSetImeFocusable).build())
        inner.addView(carListCard, OverlayWidgets.vMargin(context, bottomDp = 10f))

        // Card 4: Config share codec
        val codecCard = makeCard()
        codecCard.addView(OverlayWidgets.makeSectionHeader(context, "方案导入与导出"))
        val etImp = makeEdit("粘贴配置码或直接点剪贴板导入", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE).apply {
            maxLines = 3
            minLines = 2
            gravity = Gravity.TOP or Gravity.START
        }
        val tvImpFb = OverlayWidgets.makeNote(context, "自动剔除推送地址与密钥")
        val codecBtns = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            layoutParams = OverlayWidgets.vMargin(context, topDp = 6f)
        }
        codecBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "导出到剪贴板",
                bgHex = OverlayTheme.BTN_SECONDARY, pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
                fgHex = OverlayTheme.ACCENT_SKY, icon = OverlayIcon.EXPORT, heightDp = 32f,
                strokeHex = OverlayTheme.BORDER_PILL, strokeDp = 1f,
                onClick = {
                    actions.onSetImeFocusable(false)
                    val json = OverlayConfigCodec.exportJson(config, prefs)
                    val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("MA9配置方案", json))
                    tvImpFb.text = "已复制到剪贴板"
                    tvImpFb.setTextColor(OverlayTheme.color(OverlayTheme.STATE_RUNNING_TEXT))
                    Toast.makeText(rawContext, "配置已复制", Toast.LENGTH_SHORT).show()
                },
            ).apply { layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f) },
        )
        codecBtns.addView(
            OverlayWidgets.makeButton(
                context, label = "从剪贴板导入",
                bgHex = OverlayTheme.ACCENT_PRIMARY, pressedHex = OverlayTheme.ACCENT_PRIMARY_PRESSED,
                fgHex = "#FFFFFFFF", icon = OverlayIcon.IMPORT, heightDp = 32f,
                onClick = {
                    val applyImport: (String) -> Unit = { source ->
                        actions.onSetImeFocusable(false)
                        val result = OverlayConfigCodec.importJson(source, config, prefs)
                        tvImpFb.text = result.summary
                        tvImpFb.setTextColor(OverlayTheme.color(if (result.ok) OverlayTheme.STATE_RUNNING_TEXT else OverlayTheme.STATE_STOPPED_TEXT))
                        if (result.ok) {
                            etImp.setText("")
                            rebuildSamples()
                            onImportedRefresh()
                            Toast.makeText(rawContext, result.summary, Toast.LENGTH_SHORT).show()
                        }
                    }
                    val boxText = etImp.text.toString().trim()
                    if (boxText.isNotEmpty()) {
                        applyImport(boxText)
                    } else {
                        actions.onSetImeFocusable(true, null)
                        etImp.postDelayed({
                            val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                            val clipText = runCatching {
                                cm.primaryClip?.getItemAt(0)?.coerceToText(rawContext)?.toString().orEmpty()
                            }.getOrDefault("")
                            applyImport(clipText)
                        }, 140L)
                    }
                },
            ).apply {
                layoutParams = LinearLayout.LayoutParams(0, OverlayTheme.dp(context, 32f), 1f).apply {
                    marginStart = OverlayTheme.dp(context, 8f)
                }
            },
        )
        codecCard.addView(etImp, OverlayWidgets.vMargin(context, topDp = 4f))
        codecCard.addView(tvImpFb, OverlayWidgets.vMargin(context, topDp = 4f))
        codecCard.addView(codecBtns)
        inner.addView(codecCard)

        scroll.addView(inner)
        return LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            addView(scroll)
        }
    }

    fun rebuildSamples() {
        val holder = latencySamplesHolder ?: return
        holder.safeRemoveAllViews()
        holder.addView(
            OverlayWidgets.makeSegmentedControl(
                context, listOf("12" to "12 帧", "20" to "20 帧"), config.latencySamples.toString(),
            ) { key ->
                config.latencySamples = key.toIntOrNull() ?: 12
                rebuildSamples()
            },
        )
    }

    private fun refreshExperience(request: String? = null) {
        val holder = experienceHolder ?: return
        val root = java.io.File(rawContext.filesDir, "ma9_data").absolutePath
        PythonBridge.experienceMode(config, root, request) { selected ->
            holder.post {
                if (holder !== experienceHolder) return@post
                if (selected == null) {
                    Toast.makeText(context, "暂时无法更新设置，请稍后再试", Toast.LENGTH_SHORT).show()
                    return@post
                }
                holder.safeRemoveAllViews()
                holder.addView(OverlayWidgets.makeSegmentedControl(
                    context, OverlayConfigStore.EXPERIENCE_MODES, selected,
                ) { refreshExperience(it) })
            }
        }
    }

    fun ensureWebhookLoaded() {
        refreshExperience()
        refreshRouteShareStatus()
        if (webhookLoaded) return
        actions.onLoadWebhook { cfg ->
            etWebhookUrl?.post {
                webhookLoaded = true
                if (cfg != null) {
                    etWebhookUrl?.setText(cfg.optString("url", ""))
                    etWebhookSecret?.setText(cfg.optString("secret", ""))
                    tvWebhookFeedback?.text = "已读取本地推送设置"
                }
            }
        }
    }

    private fun copyActiveRoute(feedback: TextView) {
        actions.onSetImeFocusable(false)
        feedback.text = "正在读取当前路线…"
        val bundle = java.io.File(rawContext.noBackupFilesDir, "ma9_bundle")
        val data = java.io.File(rawContext.filesDir, "ma9_data")
        PythonBridge.exportCurrentRouteShare(bundle.absolutePath, data.absolutePath) { result ->
            feedback.post {
                if (feedback !== tvRouteShareFeedback || !feedback.isAttachedToWindow) return@post
                val msg = if (result == null) "暂时无法读取路线，请稍后重试" else OverlayRouteShareUi.copyCurrent(
                    result.optBoolean("ok"), result.optString("code"), result.optString("title"),
                ) { code ->
                    val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("MA9 路线码", code))
                }
                feedback.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_SECONDARY))
                feedback.text = msg
            }
        }
    }

    private fun exportRecordedRoute(feedback: TextView) {
        actions.onSetImeFocusable(false)
        val recorder = com.ma9.host.service.Ma9ForegroundService.routeRecorder
        val (city, track) = recorder.currentTrack()
        val count = recorder.eventCount()
        if (city.isBlank() || track.isBlank() || count <= 0) {
            feedback.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            feedback.text = "暂无最近一局录制动作，请先完成一局实车比赛"
            return
        }
        val eventsJson = recorder.toEventsJson()
        feedback.text = "正在生成录制路线码（$city · $track，$count 步）…"
        feedback.setTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
        PythonBridge.encodeRecordedRouteShareAsync(city, track, eventsJson) { result ->
            feedback.post {
                if (feedback !== tvRouteShareFeedback || !feedback.isAttachedToWindow) return@post
                val ok = result?.optBoolean("ok", false) == true
                val code = result?.optString("code").orEmpty()
                if (ok && code.startsWith("MA9R1:")) {
                    val cm = rawContext.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                    cm.setPrimaryClip(ClipData.newPlainText("MA9 录制路线码", code))
                    val steps = result?.optInt("action_count", count) ?: count
                    val msg = "已复制录制路线码：$city · $track（${steps} 步，待实测确认）"
                    feedback.setTextColor(OverlayTheme.color(OverlayTheme.STATE_RUNNING_TEXT))
                    feedback.text = msg
                    Toast.makeText(rawContext, msg, Toast.LENGTH_SHORT).show()
                } else {
                    val msg = result?.optString("message_zh").orEmpty().ifBlank { "生成录制路线码失败，请稍后重试" }
                    feedback.setTextColor(OverlayTheme.color(OverlayTheme.STATE_STOPPED_TEXT))
                    feedback.text = msg
                }
            }
        }
    }

    fun refreshRouteShareStatus() {
        actions.onLoadRouteShareStatus { st ->
            tvRouteShareStatus?.post {
                if (st != null) {
                    renderRouteStatus(st)
                } else {
                    tvRouteShareStatus?.text = "当前使用内置默认路线（未覆写赛道 / 战利品）"
                }
            }
        }
    }

    private fun renderRouteStatus(st: JSONObject) {
        val text = OverlayRouteShareUi.formatStatusLine(
            active = st.optBoolean("active", false),
            valid = st.optBoolean("valid", true),
            strategyTracks = st.optInt("strategy_tracks", 0),
            lootRoutes = st.optInt("loot_routes", 0),
            fileCount = st.optInt("file_count", 0),
            packVersion = st.optString("pack_version", "builtin"),
            statusZh = st.optString("status_zh", ""),
        )
        val valid = st.optBoolean("valid", true)
        val hasRoutes = st.optInt("strategy_tracks", 0) > 0 || st.optInt("loot_routes", 0) > 0
        tvRouteShareStatus?.text = text
        tvRouteShareStatus?.setTextColor(
            OverlayTheme.color(
                when {
                    !valid -> OverlayTheme.STATE_STOPPED_TEXT
                    hasRoutes -> OverlayTheme.STATE_RUNNING_TEXT
                    else -> OverlayTheme.ACCENT_SKY
                },
            ),
        )
    }

    private fun makeCard(): LinearLayout = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        background = OverlayTheme.roundedBg(context, OverlayTheme.BG_CARD, 11f, OverlayTheme.BORDER_SUBTLE, 1f)
        val hp = OverlayTheme.dp(context, 11f)
        val vp = OverlayTheme.dp(context, 10f)
        setPadding(hp, vp, hp, vp)
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun makeEdit(hintStr: String, inputTypeFlags: Int): EditText =
        EditText(context).apply {
            hint = hintStr
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_DIM))
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            textSize = 11.5f
            inputType = inputTypeFlags
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_CARD, 1f)
            val hp = OverlayTheme.dp(context, 10f)
            val vp = OverlayTheme.dp(context, 8f)
            setPadding(hp, vp, hp, vp)
            setOnTouchListener { v, ev ->
                if (ev.action == MotionEvent.ACTION_UP) actions.onSetImeFocusable(true, targetInput = v)
                false
            }
        }
}
