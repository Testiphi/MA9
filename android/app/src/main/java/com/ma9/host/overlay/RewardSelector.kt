package com.ma9.host.overlay

import android.content.Context
import android.graphics.Color
import android.graphics.Rect
import android.text.TextUtils
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.core.view.ancestors
import androidx.core.view.doOnPreDraw
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.OverlayConfigStore.RewardType
import org.json.JSONObject

/** Inline dropdowns stay in the overlay window and never require keyboard focus. */
internal class RewardSelector(
    private val context: Context,
    private val config: OverlayConfigStore,
    private val changed: () -> Unit,
) {
    private data class Car(val id: String, val grade: String, val name: String)
    private val grades = "DCBASR".map { it.toString() }
    private val cars: List<Car> by lazy {
        runCatching {
            fun data(path: String) = context.assets.open("ma9_bundle/data/$path")
                .bufferedReader(Charsets.UTF_8).use { JSONObject(it.readText()) }
            val names = data("sources/planner_names.json")
            val list = data("generated/vehicle_catalog.json").getJSONArray("vehicles")
            List(list.length()) { index ->
                val car = list.getJSONObject(index)
                val title = car.getString("title")
                val nickname = names.optJSONArray(title)?.optString(0).orEmpty()
                Car(car.getString("id"), car.getString("class"),
                    if (nickname.isBlank()) title else "$nickname · $title")
            }.sortedBy { it.name.lowercase() }
        }.getOrDefault(emptyList())
    }

    private fun item(text: String, active: Boolean = false, action: () -> Unit) =
        TextView(context).apply {
            textSize = 11.5f
            this.text = text
            gravity = Gravity.CENTER_VERTICAL
            maxLines = 2
            ellipsize = TextUtils.TruncateAt.END
            minimumHeight = OverlayTheme.dp(context, 32f)
            setTextColor(Color.parseColor(if (active) OverlayTheme.ACCENT_SKY else OverlayTheme.TEXT_PRIMARY))
            val pad = OverlayTheme.dp(context, 9f)
            setPadding(pad, 0, pad, 0)
            background = OverlayTheme.pressableBg(context, OverlayTheme.BTN_SECONDARY,
                OverlayTheme.BTN_SECONDARY_PRESSED, 8f, null, 0f)
            setOnClickListener { action() }
        }

    /** Scroll inside the existing detail card. Never select or persist a choice here. */
    fun reveal(panel: LinearLayout) {
        // Expanding or paging replaces rows. Wait for their new measured height and
        // keep the last row above the detail drawer's clipped bottom padding.
        panel.doOnPreDraw {
            if (!panel.isAttachedToWindow || panel.width <= 0 || panel.height <= 0) return@doOnPreDraw
            val rect = Rect(0, 0, panel.width, panel.height)
            val drawer = panel.ancestors.filterIsInstance<ScrollView>().firstOrNull()
            if (drawer != null && drawer.clipToPadding) {
                rect.top -= drawer.paddingTop
                rect.bottom = minOf(rect.bottom + drawer.paddingBottom, rect.top + drawer.height)
            }
            panel.requestRectangleOnScreen(rect, true)
        }
        panel.invalidate()
    }

    fun create(): LinearLayout {
        val host = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        var open: RewardType? = null
        var grade = "C"
        var page = 0
        val pageSize = 5
        fun draw() {
            host.removeAllViews()
            val fields = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
            host.addView(fields)
            for (type in RewardType.values()) {
                val id = config.preferredReward(type)
                val chosen = cars.find { it.id == id }
                val caption = chosen?.name ?: if (id.isBlank()) "自动" else "请重选"
                val arrow = if (open == type) "▴" else "▾"
                val field = item("$arrow ${type.title}  $caption", open == type) {
                    open = if (open == type) null else type
                    grade = chosen?.grade ?: "C"
                    page = cars.filter { it.grade == grade }.indexOf(chosen).coerceAtLeast(0) / pageSize
                    draw()
                }
                fields.addView(field, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply {
                    if (type == RewardType.DECAL) marginStart = OverlayTheme.dp(context, 5f)
                })
            }
            val type = open
            if (type == null) {
                host.addView(OverlayWidgets.makeNote(context,
                    "仅多人上动态奖励。未命中取最左非红币，全红取最高，同额取最左。"))
                return
            }
            fun select(id: String) {
                config.setPreferredReward(type, id)
                open = null
                draw()
                changed()
            }
            host.addView(item("自动选择", config.preferredReward(type).isEmpty()) { select("") })
            if (cars.isEmpty()) {
                host.addView(OverlayWidgets.makeNote(context, "当前包的车辆目录不可用"))
                return
            }
            host.addView(OverlayWidgets.makeSegmentedControl(context, grades.map { it to "$it 级" }, grade) {
                grade = it
                page = 0
                draw()
            }, OverlayWidgets.vMargin(context, topDp = 4f))
            val pool = cars.filter { it.grade == grade }
            val pages = ((pool.size + pageSize - 1) / pageSize).coerceAtLeast(1)
            val nav = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
            fun step(label: String, delta: Int) {
                nav.addView(item(label) {
                    page = (page + pages + delta) % pages
                    draw()
                }.apply { gravity = Gravity.CENTER }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            }
            if (pages > 6) step("−5 页", -5)
            step("上一页", -1)
            nav.addView(OverlayWidgets.makeNote(context, "${page + 1}/$pages").apply { gravity = Gravity.CENTER },
                LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f))
            step("下一页", 1)
            if (pages > 6) step("+5 页", 5)
            host.addView(nav, OverlayWidgets.vMargin(context, topDp = 4f))
            for (car in pool.drop(page*pageSize).take(pageSize)) {
                host.addView(item(car.name, car.id == config.preferredReward(type)) { select(car.id) },
                    OverlayWidgets.vMargin(context, topDp = 3f))
            }
            reveal(host)
        }
        draw()
        return host
    }
}
