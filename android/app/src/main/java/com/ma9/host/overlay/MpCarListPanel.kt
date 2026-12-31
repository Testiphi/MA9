package com.ma9.host.overlay

import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.res.ColorStateList
import android.text.InputFilter
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.widget.doAfterTextChanged
import com.ma9.host.runtime.CarSlotRangeParser

internal class MpCarListPanel(
    private val context: Context,
    rawContext: Context,
    private val actions: OverlayConsoleTabs.TabActions,
    private val changed: () -> Unit = {},
) {
    private val config = com.ma9.host.runtime.OverlayConfigStore(rawContext)
    private val setImeFocusable = actions::onSetImeFocusable
    private val clipboard = rawContext.getSystemService(ClipboardManager::class.java)
    private val dataRoot = java.io.File(rawContext.filesDir, "ma9_data")
    private val store = MpCarListStore(rawContext)
    private val slotStore = MpLeagueSlotStore(rawContext)
    private lateinit var lists: MpCarLists
    private var league = ""
    private var ownedIds = emptySet<String>()
    private var onlyOwned = false
    private var page = 0
    private val ownership = column()
    private fun filter(value: Boolean) {
        config.selectOwnedFilter(value)
        onlyOwned = config.onlyOwned(ownedIds.size)
        page = 0
        renderSearch()
    }
    private var clipboardRequest = 0

    private val body = column()
    private val tabs = column()
    private val leagueSlotBox = column()
    private val suggestions = column()
    private val order = column()
    private val preview = column()
    private val status = note("")
    private lateinit var search: EditText

    fun build(expanded: Boolean = false): LinearLayout = column().apply {
        addView(OverlayWidgets.makeSectionHeader(context, "我的多人车单"))
        if (!expanded) addView(button("打开车单") { toggle(body) })
        addView(status)
        addView(body.apply { visibility = View.GONE })
        if (expanded) toggle(body)
    }

    private fun toggle(panel: View) {
        if (panel.visibility == View.VISIBLE) {
            panel.visibility = View.GONE
            preview.safeRemoveAllViews()
            clipboardRequest++
            setImeFocusable(false, null)
            return
        }
        runCatching {
            lists = store.load()
            if (!::search.isInitialized) buildBody()
            if (league.isEmpty()) league = store.catalog.leagueNames.first()
            ownedIds = store.ownedIds()
            panel.visibility = View.VISIBLE
            renderLeague()
            showStatus("车单修改后自动保存")
        }.onFailure { showStatus("车单暂不可用，请确认内置数据已准备好", error = true) }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun buildBody() {
        search = EditText(context).apply {
            isSingleLine = true
            textSize = 12f
            hint = "搜索中文昵称（电马/5N/风龙/杰弟）或英文车名"
            filters = arrayOf(InputFilter.LengthFilter(60))
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            setPadding(dp(8), dp(5), dp(8), dp(5))
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_SUBTLE, 1f)
            setOnTouchListener { view, event ->
                if (event.action == MotionEvent.ACTION_UP) setImeFocusable(true, view)
                false
            }
            doAfterTextChanged { page = 0; renderSearch() }
        }
        body.addView(tabs)
        body.addView(GarageScanBar(context, actions) {
            ownedIds = store.ownedIds()
            onlyOwned = config.onlyOwned(ownedIds.size)
            page = 0
            renderSearch()
        })
        body.addView(ownership)
        body.addView(leagueSlotBox, OverlayWidgets.vMargin(context, topDp = 6f))
        body.addView(search, OverlayWidgets.vMargin(context, topDp = 6f))
        body.addView(suggestions)
        body.addView(order)
        body.addView(buttonRow(
            button("从剪贴板预览") { showClipboardPreview() },
            button("预览分享") { showShareOptions() },
        ))
        body.addView(preview)
    }

    private fun renderLeague() {
        tabs.safeRemoveAllViews()
        for (chunk in store.catalog.leagueNames.chunked(3)) {
            val buttons = chunk.map { key ->
                button(if (key == "白金") "白金（铂金）" else key, selected = key == league) {
                    league = key
                    clipboardRequest++
                    setImeFocusable(false, null)
                    preview.safeRemoveAllViews()
                    renderLeague()
                }
            }
            tabs.addView(buttonRow(*buttons.toTypedArray()))
        }
        onlyOwned = config.onlyOwned(ownedIds.size)
        page = 0
        renderLeagueSlots()
        renderOrder()
        renderSearch()
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun renderLeagueSlots() {
        leagueSlotBox.safeRemoveAllViews()
        if (league.isEmpty()) return
        val currentSpec = slotStore.readLeagueSpec(league)
        val emptyHint = "留空=按本段优先车单"
        val previewTv = note(CarSlotRangeParser.parse(currentSpec, maxSlot = 200, emptyHint = emptyHint).summaryZh)
        val etSlots = EditText(context).apply {
            isSingleLine = true
            textSize = 11.5f
            hint = "本段顺位快捷输入（如 1-12，留空按车名）"
            filters = arrayOf(InputFilter.LengthFilter(120))
            setText(currentSpec)
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            setPadding(dp(8), dp(5), dp(8), dp(5))
            background = OverlayTheme.roundedBg(context, OverlayTheme.BG_WELL, 8f, OverlayTheme.BORDER_SUBTLE, 1f)
            setOnTouchListener { view, event ->
                if (event.action == MotionEvent.ACTION_UP) setImeFocusable(true, view)
                false
            }
            doAfterTextChanged { ed ->
                val parsed = CarSlotRangeParser.parse(ed?.toString().orEmpty(), maxSlot = 200, emptyHint = emptyHint)
                previewTv.text = parsed.summaryZh
            }
        }
        val row = line().apply {
            addView(etSlots, remainder())
            addView(
                button("保存顺位") {
                    setImeFocusable(false, null)
                    runCatching {
                        val saved = slotStore.saveLeagueSpec(league, etSlots.text.toString())
                        changed()
                        previewTv.text = saved.summaryZh
                        showStatus(
                            if (saved.slots.isEmpty()) "已清空「$league」顺位，恢复按车名选车"
                            else "已保存「$league」顺位（${saved.slots.size} 个）",
                        )
                    }.onFailure { showStatus("保存本段顺位失败，请稍后重试", error = true) }
                },
                OverlayWidgets.hMargin(context, startDp = 6f),
            )
        }
        leagueSlotBox.addView(note("本段顺位快捷输入（1-12 或 1-5,7）"))
        leagueSlotBox.addView(row)
        leagueSlotBox.addView(previewTv)
    }

    private fun renderOrder() {
        order.safeRemoveAllViews()
        val preferred = lists.preferred(league)
        order.addView(note("优先顺序 · ${preferred.size} 辆"))
        if (preferred.isEmpty()) order.addView(note("本段暂无优先车辆"))
        for ((index, name) in preferred.withIndex()) {
            val label = store.catalog.displayLabel(name, league)
            val row = line()
            val car = store.catalog.car(name, league)
            row.addThumb(car)
            val star = if (car?.id in ownedIds) "★ " else ""
            row.addView(note("${index + 1}. $star$label", strong = true), remainder())
            if (index > 0) {
                val up = button("↑") { save(lists.move(league, index, index - 1)) }
                up.contentDescription = "$label 上移"
                up.setOnLongClickListener {
                    save(lists.move(league, index, 0))
                    true
                }
                row.addView(up)
            }
            if (index < preferred.lastIndex) {
                val down = button("↓") { save(lists.move(league, index, index + 1)) }
                down.contentDescription = "$label 下移"
                row.addView(down)
            }
            row.addView(button("禁") { save(lists.disable(league, name, store.catalog)) }
                .apply { contentDescription = "禁用 $label" })
            order.addView(row)
        }
        val disabled = lists.excluded(league)
        if (disabled.isNotEmpty()) order.addView(note("禁用 · ${disabled.size} 辆"))
        for (name in disabled) {
            val label = store.catalog.displayLabel(name, league)
            order.addView(line().apply {
                addThumb(store.catalog.car(name, league))
                addView(note(label), remainder())
                addView(button("恢复") { save(lists.restore(league, name, store.catalog)) })
            })
        }
    }

    private fun renderSearch() {
        if (league.isEmpty()) return
        suggestions.safeRemoveAllViews()
        val query = search.text.toString().trim()
        val all = store.catalog.carsById.values
        val count = ownedIds.size
        ownership.safeRemoveAllViews()
        ownership.addView(buttonRow(
            button("★ 仅显示本号已有车辆 ($count)", onlyOwned) { if (count > 0) filter(true) },
            button("显示全部 ${all.size} 车", !onlyOwned) { filter(false) },
        ))
        if (count == 0) ownership.addView(note(com.ma9.host.runtime.VehicleCatalogRepository.NO_OWNED))
        val results = store.catalog.candidates(query, league, lists, if (onlyOwned) ownedIds else null)
        val last = results.lastIndex.coerceAtLeast(0) / 12
        page = page.coerceIn(0, last)
        if (last > 0) suggestions.addView(buttonRow(
            button("‹ 上一页") { if (page > 0) { page--; renderSearch() } },
            note("${page + 1} / ${last + 1}"),
            button("下一页 ›") { if (page < last) { page++; renderSearch() } },
        ))
        if (results.isEmpty()) suggestions.addView(note("没有可加入的匹配车辆"))
        for (car in results.drop(page * 12).take(12)) {
            val star = if (car.id in ownedIds) "★ " else ""
            suggestions.addView(line().apply {
                addThumb(car)
                addView(note("$star${store.catalog.displayCar(car)} · ${car.league}", strong = true), remainder())
                addView(button("加入") {
                    setImeFocusable(false, null)
                    save(lists.append(league, listOf(car.name), store.catalog))
                })
            })
        }
    }

    private fun save(next: MpCarLists) {
        runCatching {
            store.save(lists, next)
            lists = next
            changed()
            preview.safeRemoveAllViews()
            renderOrder()
            renderSearch()
            showStatus("车单已保存")
        }.onFailure { showStatus("车单未保存，请重新打开后再试", error = true) }
    }

    private fun showClipboardPreview() {
        preview.safeRemoveAllViews()
        setImeFocusable(true, null)
        val request = ++clipboardRequest
        preview.postDelayed({
            if (!preview.isShown || request != clipboardRequest) return@postDelayed
            val text = runCatching {
                clipboard?.primaryClip?.let { if (it.itemCount == 1) it.getItemAt(0).text else null }
                    ?.takeIf { it.length <= MAX_SHARE_SIZE }?.toString()?.trim().orEmpty()
            }.getOrDefault("")
            setImeFocusable(false, null)
            if (text.isEmpty()) {
                preview.addView(note("剪贴板没有可读取的车单文本"))
                return@postDelayed
            }
            runCatching {
                if (text.startsWith("RP1:")) showRacePickImport(text) else showMa9Import(store.readShare(text))
            }.onFailure {
                preview.safeRemoveAllViews()
                preview.addView(note("车单格式无法读取，请检查来源和版本"))
            }
        }, 150L)
    }

    private fun showMa9Import(imported: MpCarLists) {
        preview.safeRemoveAllViews()
        preview.addView(note("导入后替换九个段位的优先与禁用名单"))
        showLists(imported)
        preview.addView(buttonRow(
            button("取消") { preview.safeRemoveAllViews() },
            button("确认替换", selected = true) { save(imported) },
        ))
    }

    private fun showRacePickImport(text: String) {
        val received = store.racePick.import(text, store.catalog)
        val target = league
        val existing = (lists.preferred(target) + lists.excluded(target)).mapTo(hashSetOf()) {
            store.catalog.identity(it, target)
        }
        val available = received.cars.filterNot { it.id in existing }
        preview.safeRemoveAllViews()
        preview.addView(note("选中要加入「$target」优先名单的车辆"))
        if (received.unmapped > 0) preview.addView(note("${received.unmapped} 条昵称无法映射"))
        if (received.cars.size > available.size) preview.addView(note("已在名单或已禁用的车辆已略过"))
        if (available.isEmpty()) preview.addView(note("没有可加入的车辆"))
        val checked = linkedSetOf<String>()
        val confirm = button("加入所选", selected = true) { save(lists.append(target, checked.toList(), store.catalog)) }
        setEnabled(confirm, false)
        for (car in available) {
            preview.addView(CheckBox(context).apply {
                this.text = "${store.catalog.displayCar(car)} · ${car.league}"
                textSize = 12f
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
                buttonTintList = ColorStateList.valueOf(OverlayTheme.color(OverlayTheme.ACCENT_PRIMARY))
                setOnCheckedChangeListener { _, isChecked ->
                    if (isChecked) checked.add(car.name) else checked.remove(car.name)
                    setEnabled(confirm, checked.isNotEmpty())
                }
            })
        }
        preview.addView(buttonRow(button("取消") { preview.safeRemoveAllViews() }, confirm))
    }

    private fun showShareOptions() {
        clipboardRequest++
        setImeFocusable(false, null)
        preview.safeRemoveAllViews()
        preview.addView(buttonRow(
            button("MA9 全部段位") { showMa9Export() },
            button("RacePick 本段车名") { showRacePickExport() },
        ))
        preview.addView(button("取消") { preview.safeRemoveAllViews() })
    }

    private fun showMa9Export() {
        preview.safeRemoveAllViews()
        val (text, omitted) = store.share(lists)
        if (omitted > 0) preview.addView(note("$omitted 辆未收录的车辆未列入分享"))
        // Preview exactly what will be copied, after the public-catalog filter.
        showLists(store.readShare(text))
        copyControls("MA9 多人车单", text)
    }

    private fun showRacePickExport() {
        preview.safeRemoveAllViews()
        val result = store.racePick.export(lists.preferred(league), league, store.catalog)
        preview.addView(note("$league · ${result.count} 辆可映射，${result.unmapped} 辆无法映射"))
        if (result.count > 0) {
            preview.addView(note("只分享车名。RacePick 导入时可能填入默认星级，保存前请核对。"))
            preview.addView(note(result.text.removePrefix(MpRacePickNames.PREFIX), strong = true))
            copyControls("RacePick 车辆名单", result.text)
        } else {
            preview.addView(button("取消") { preview.safeRemoveAllViews() })
        }
    }

    private fun showLists(value: MpCarLists) {
        for (key in store.catalog.leagueNames) {
            val preferred = value.preferred(key)
            val disabled = value.excluded(key)
            preview.addView(note("$key · 优先 ${preferred.size} / 禁用 ${disabled.size}", strong = true))
            if (preferred.isNotEmpty()) {
                preview.addView(note(preferred.joinToString(" → ") { store.catalog.displayLabel(it, key) }))
            }
            if (disabled.isNotEmpty()) {
                preview.addView(note("禁用：${disabled.joinToString("、") { store.catalog.displayLabel(it, key) }}"))
            }
        }
    }

    private fun copyControls(label: String, text: String) {
        preview.addView(buttonRow(
            button("取消") { preview.safeRemoveAllViews() },
            button("确认复制", selected = true) {
                val copied = runCatching {
                    checkNotNull(clipboard).setPrimaryClip(ClipData.newPlainText(label, text))
                }.isSuccess
                if (copied) preview.safeRemoveAllViews()
                showStatus(if (copied) "已复制车单" else "暂时无法复制车单", error = !copied)
            },
        ))
    }

    private fun showStatus(text: String, error: Boolean = false) {
        status.text = text
        status.setTextColor(OverlayTheme.color(if (error) OverlayTheme.STATE_STOPPED_TEXT else OverlayTheme.TEXT_MUTED))
    }

    private fun LinearLayout.addThumb(car: MpCar?) {
        val thumb = android.widget.ImageView(context).apply {
            scaleType = android.widget.ImageView.ScaleType.CENTER_CROP
            background = OverlayTheme.roundedBg(context, OverlayTheme.BTN_SECONDARY, 4f)
            clipToOutline = true
        }
        addView(thumb, LinearLayout.LayoutParams(dp(48), dp(28)).apply { marginEnd = dp(4) })
        RewardThumbnailLoader.bindCarThumb(thumb, context, dataRoot, car?.id.orEmpty(), car?.grade ?: "?")
    }

    private fun button(label: String, selected: Boolean = false, click: () -> Unit): View =
        OverlayWidgets.makeButton(
            context, label,
            bgHex = if (selected) OverlayTheme.ACCENT_PRIMARY else OverlayTheme.BTN_SECONDARY,
            pressedHex = OverlayTheme.BTN_SECONDARY_PRESSED,
            fgHex = if (selected) "#FFFFFFFF" else OverlayTheme.TEXT_PRIMARY,
            heightDp = 36f, hPadDp = if (label.length == 1) 4f else 6f, textSizeSp = 11f,
            onClick = click,
        )

    private fun buttonRow(vararg buttons: View): LinearLayout = line().apply {
        buttons.forEach { view ->
            addView(view, LinearLayout.LayoutParams(0, dp(36), 1f).apply {
                marginEnd = dp(3)
                topMargin = dp(3)
            })
        }
    }

    private fun setEnabled(view: View, allowed: Boolean) {
        view.isEnabled = allowed
        view.alpha = if (allowed) 1f else 0.5f
    }

    private fun remainder() = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)

    private fun column() = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }

    private fun line() = LinearLayout(context).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
    }

    private fun note(value: String, strong: Boolean = false): TextView =
        OverlayWidgets.makeNote(context, value, if (strong) OverlayTheme.TEXT_PRIMARY else OverlayTheme.TEXT_MUTED)
            .apply { setPadding(dp(2), dp(3), dp(2), dp(3)) }

    private fun dp(value: Int): Int = OverlayTheme.dp(context, value.toFloat())

    companion object {
        // Trial has no leagues. Keep its ranked preferences and blacklist in the shared picker.
        fun priorityPanel(context: Context, mode: String, picker: VehiclePriorityPickerDialog): View {
            val title = when (mode) {
                "mp1" -> "多人上 · 分段优先车"
                "mp2_trial" -> "多人中 · 试驾车单"
                else -> error("Unknown multiplayer picker")
            }
            return LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                addView(OverlayWidgets.makeFieldLabel(context, title))
                addView(picker.build(), LinearLayout.LayoutParams(-1, 0, 1f))
            }
        }

        fun weekend(host: LinearLayout, config: com.ma9.host.runtime.OverlayConfigStore,
                    actions: OverlayConsoleTabs.TabActions, changed: () -> Unit) {
            addCarSlotSpecInput(host, "周末对决 · 选车顺位（留空自动）", config.mpWeekendCarSlotSpec,
                actions::onSetImeFocusable, {
                    config.mpWeekendCarSlotSpec = it
                    changed()
                })
        }

        private const val MAX_SHARE_SIZE = 128 * 1024
    }
}
