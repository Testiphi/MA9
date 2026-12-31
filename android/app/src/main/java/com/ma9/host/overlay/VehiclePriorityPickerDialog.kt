package com.ma9.host.overlay

import android.content.Context
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.EditorInfo
import android.widget.BaseAdapter
import android.widget.EditText
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.TextView
import android.widget.Toast
import androidx.core.widget.doAfterTextChanged
import com.ma9.host.runtime.CarPriorityOverrides
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.VehicleCatalogRepository
import org.json.JSONObject

/** Embedded in the tasks tab. Never request a second window/token from the service. */
internal class VehiclePriorityPickerDialog(
    private val context: Context,
    private val config: OverlayConfigStore,
    private val actions: OverlayConsoleTabs.TabActions,
    private val mode: String,
    private var catalog: VehicleCatalogRepository,
    private val close: () -> Unit,
    private val onSaved: () -> Unit = {},
) {
    private var settings = CarPriorityOverrides.decode(JSONObject(config.carPriorityOverridesJson))
    private val groups get() = settings.group(mode)
    private var scope = if (mode == "cups") config.dailyCupGrades.first() else groups.keys.first()
    private var grade = scope.takeIf { mode == "cups" }
    private fun ownedCount() = catalog.ownedCount(null, null)
    private var owned = config.onlyOwned(ownedCount())
    private val hint = OverlayWidgets.makeNote(context, VehicleCatalogRepository.NO_OWNED)
    private var blacklist = false
    private val selection get() = groups.getValue(scope)
    private val selected get() = if (blacklist) selection.blocked else selection.ordered
    private val byId = catalog.vehicles.associateBy { it.car.id }
    private val search = EditText(context)
    private val scopes = row()
    private val filters = row()
    private val order = row()
    private val fuel = row()
    private val list = ListView(context)
    private val adapter = Results()

    private fun row() = LinearLayout(context).apply { gravity = Gravity.CENTER_VERTICAL }
    private fun strip(row: LinearLayout) = HorizontalScrollView(context).apply {
        isHorizontalScrollBarEnabled = false
        addView(row)
    }

    private fun chip(label: String, active: Boolean = false, click: () -> Unit) =
        OverlayWidgets.makeButton(context, label,
            if (active) OverlayTheme.ACCENT_PRIMARY else OverlayTheme.BTN_SECONDARY,
            OverlayTheme.ACCENT_PRIMARY_PRESSED, if (active) "#FFFFFFFF" else OverlayTheme.TEXT_PRIMARY,
            heightDp = 30f, hPadDp = 9f, radiusDp = 15f, textSizeSp = 11f, onClick = click).apply {
            isSelected = active
            layoutParams = OverlayWidgets.hMargin(context, startDp = 3f)
        }

    fun build(): View {
        val panel = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        search.apply {
            hint = "搜外号、简拼或英文车名"
            textSize = 12f
            setSingleLine()
            setHintTextColor(OverlayTheme.color(OverlayTheme.TEXT_MUTED))
            setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
            imeOptions = EditorInfo.IME_ACTION_DONE or EditorInfo.IME_FLAG_NO_EXTRACT_UI
            isFocusable = false
            setOnTouchListener { view, event ->
                if (event.action == MotionEvent.ACTION_UP) {
                    isFocusableInTouchMode = true
                    actions.onSetImeFocusable(true, view)
                }
                false
            }
            setOnEditorActionListener { _, _, _ -> releaseInput(); true }
            doAfterTextChanged { results(reset = true) }
        }
        panel.addView(row().apply {
            addView(search, LinearLayout.LayoutParams(0, -2, 1f))
            addView(chip("清空本模式") {
                save { selected.clear() }
            })
            addView(chip("完成", true) { close() })
        })
        panel.addView(strip(order))
        val header = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            if (mode in setOf("cups", "mp1", "mp2_trial")) addView(strip(scopes))
            addView(GarageScanBar(context, actions) {
                catalog = VehicleCatalogRepository.load(context)
                owned = config.onlyOwned(ownedCount())
                render(true)
            })
            addView(strip(filters))
            addView(hint)
        }
        list.addHeaderView(header, null, false)
        list.adapter = adapter
        list.setOnItemClickListener { _, _, position, _ ->
            val vehicle = adapter.items.getOrNull(position - list.headerViewsCount) ?: return@setOnItemClickListener
            save { selection.toggle(vehicle.car, blacklist) }
        }
        panel.addView(list, LinearLayout.LayoutParams(-1, 0, 1f))
        panel.addView(strip(fuel))
        render(true)
        return panel
    }

    fun releaseInput() {
        search.clearFocus()
        search.isFocusableInTouchMode = false
        search.isFocusable = false
        actions.onSetImeFocusable(false)
    }

    private fun save(change: () -> Unit) {
        releaseInput()
        change()
        try {
            config.carPriorityOverridesJson = settings.json().toString()
        } catch (e: Exception) {
            settings = CarPriorityOverrides.decode(JSONObject(config.carPriorityOverridesJson))
            Toast.makeText(context, "保存失败，已恢复之前的选车", Toast.LENGTH_SHORT).show()
            return render(false)
        }
        onSaved()
        render(false)
    }

    private fun render(reset: Boolean) {
        scopes.removeAllViews()
        if (mode == "mp2_trial") {
            listOf("优先试驾车", "拉黑不选车").forEachIndexed { index, name ->
                scopes.addView(chip(name, blacklist == (index == 1)) {
                    blacklist = index == 1
                    render(true)
                })
            }
        } else if (groups.size > 1) {
            for ((key, group) in groups) {
                val label = CarPriorityOverrides.leagues[key] ?: "$key 杯"
                val suffix = if (group.ordered.isEmpty()) "" else " · ${group.ordered.size}"
                scopes.addView(chip(label + suffix, key == scope) {
                    scope = key
                    if (mode == "cups") grade = key
                    owned = config.onlyOwned(ownedCount())
                    render(true)
                })
            }
        }
        filters.removeAllViews()
        val count = ownedCount()
        hint.visibility = if (count == 0) View.VISIBLE else View.GONE
        filters.addView(chip("★ 仅显示本号已有车辆 ($count)", owned) {
            if (count > 0) {
                config.selectOwnedFilter(true)
                owned = true
                render(true)
            }
        })
        filters.addView(chip("显示全部 ${catalog.vehicles.size} 车", !owned && grade == null) {
            grade = null
            config.selectOwnedFilter(false)
            owned = false
            render(true)
        })
        for (key in OverlayConfigStore.CUP_GRADES) {
            filters.addView(chip(key, grade == key) {
                grade = key
                owned = config.onlyOwned(ownedCount())
                render(true)
            })
        }
        order.removeAllViews()
        if (selected.isEmpty()) order.addView(OverlayWidgets.makeNote(context,
            if (blacklist) "暂无拉黑车辆" else "智能选车（推荐）"))
        selected.forEachIndexed { index, car ->
            val name = byId[car.id]?.alias.orEmpty().ifBlank { car.title }
            order.addView(chip("${number(index)}$name ×", true) { save { selected.remove(car) } })
        }
        fuel.removeAllViews()
        fuel.addView(OverlayWidgets.makeNote(context, "指定车全空油时"))
        fuel.addView(chip("顺延智能选车(默认)", !selection.waitForFuel) { save { selection.waitForFuel = false } })
        fuel.addView(chip("仅等指定车回油", selection.waitForFuel) { save { selection.waitForFuel = true } })
        results(reset)
    }

    private fun results(reset: Boolean) {
        adapter.items = catalog.search(search.text.toString(), grade, owned).filter { !owned || it.owned }
        adapter.notifyDataSetChanged()
        if (reset) list.setSelection(0)
    }

    private inner class Results : BaseAdapter() {
        var items = emptyList<VehicleCatalogRepository.Vehicle>()
        override fun getCount() = items.size.coerceAtLeast(1)
        override fun getItem(position: Int) = items.getOrNull(position)
        override fun getItemId(position: Int) = position.toLong()
        override fun getView(position: Int, convertView: View?, parent: ViewGroup): View {
            val label = convertView as? TextView ?: OverlayWidgets.makeNote(context, "").apply {
                minHeight = OverlayTheme.dp(context, 36f)
                gravity = Gravity.CENTER_VERTICAL
                textSize = 12f
            }
            val v = getItem(position)
            label.setTextColor(OverlayTheme.color(if (v?.owned == true) OverlayTheme.STATE_PAUSED_TEXT else OverlayTheme.TEXT_PRIMARY))
            label.text = if (v == null) "没有匹配车辆，试试「全部」或其他关键词" else buildString {
                val at = selection.ordered.indexOfFirst { it.id == v.car.id }
                if (at >= 0) append(number(at))
                if (selection.blocked.any { it.id == v.car.id }) append("已拉黑 · ")
                append("${v.grade} · ${v.league}  ${v.car.title}")
                if (v.alias.isNotBlank()) append("  ${v.alias}")
                if (v.owned) append("  ${v.badge}")
            }
            return label
        }
    }

    companion object {
        private fun number(index: Int) = if (index < 20) ('①' + index).toString() else "${index + 1}."

        fun summary(mode: String, data: CarPriorityOverrides): String {
            val groups = data.group(mode)
            val cars = groups.values.flatMap { it.ordered }
            val blocked = groups.values.sumOf { it.blocked.size }
            if (cars.isEmpty() && blocked == 0) return "🚗 自定义优先选车 ▾"
            val preview = groups.flatMap { (scope, entry) ->
                entry.ordered.take(2).mapIndexed { index, car ->
                    val prefix = if (index == 0) CarPriorityOverrides.leagues[scope] ?: scope else ""
                    prefix + number(index) + VehicleCatalogRepository.shortName(car)
                }
            }.take(2).joinToString(" ")
            return (if (cars.isEmpty()) "" else "优先 $preview (${cars.size})") +
                (if (blocked > 0) " 拉黑 $blocked" else "") + " ▾"
        }
    }
}
