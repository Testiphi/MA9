package com.ma9.host.overlay

import android.content.Context
import android.graphics.Color
import android.graphics.Rect
import android.graphics.Typeface
import android.text.TextUtils
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.core.view.ancestors
import androidx.core.view.doOnPreDraw
import com.ma9.host.runtime.OverlayConfigStore
import com.ma9.host.runtime.OverlayConfigStore.RewardType
import org.json.JSONObject
import java.io.File

/**
 * UX-3 Grouped Milestone Reward Selector (A+B zero-jank thumbnail cards + collapsible full-catalog fallback).
 *
 * Groups candidates by real milestone pack pools from `mp_reward_pools.json` (hot-updatable via `.ma9p`)
 * so players choose directly from "which cars are actually inside each pack" instead of paging through
 * 260+ vehicles, while keeping a collapsible bottom "搜索全部车辆（兜底）" fallback for sudden rotations.
 */
internal class RewardSelector(
    private val context: Context,
    private val config: OverlayConfigStore,
    private val dataRoot: File? = null,
    private val changed: () -> Unit,
) {
    private data class Car(val id: String, val grade: String, val name: String)
    private val grades = "DCBASR".map { it.toString() }

    private val poolCatalog: RewardPoolRegistry.RewardPoolCatalog? by lazy {
        RewardPoolRegistry.load(context, dataRoot)
    }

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
                Car(
                    car.getString("id"),
                    car.getString("class"),
                    if (nickname.isBlank()) title else "$nickname · $title",
                )
            }.sortedBy { it.name.lowercase() }
        }.getOrDefault(emptyList())
    }

    private val carById: Map<String, Car> by lazy { cars.associateBy { it.id } }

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
            background = OverlayTheme.pressableBg(
                context,
                if (active) OverlayTheme.BG_CARD_SELECTED else OverlayTheme.BTN_SECONDARY,
                OverlayTheme.BTN_SECONDARY_PRESSED,
                8f,
                if (active) OverlayTheme.BORDER_ACTIVE else null,
                if (active) 1f else 0f,
            )
            setOnClickListener { action() }
        }

    /** Scroll inside the existing detail card. Never select or persist a choice here. */
    fun reveal(panel: LinearLayout) {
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

    private fun summaryFor(type: RewardType): String {
        val poolOrder = poolCatalog?.poolOrder().orEmpty()
        val ids = config.preferredRewardList(type, poolOrder)
        return when (ids.size) {
            0 -> "自动"
            1 -> carById[ids[0]]?.name?.substringBefore(" · ") ?: "已选 1 辆"
            else -> "已选 ${ids.size} 档"
        }
    }

    fun create(): LinearLayout {
        val host = LinearLayout(context).apply { orientation = LinearLayout.VERTICAL }
        var open: RewardType? = null
        var fallbackExpanded = false
        var grade = "S"
        var page = 0
        val pageSize = 5

        fun draw() {
            host.removeAllViews()
            val fields = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
            host.addView(fields)
            for (type in RewardType.values()) {
                val caption = summaryFor(type)
                val arrow = if (open == type) "▴" else "▾"
                val field = item("$arrow ${type.title}  $caption", open == type) {
                    open = if (open == type) null else type
                    fallbackExpanded = false
                    page = 0
                    draw()
                }
                fields.addView(field, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply {
                    if (type == RewardType.DECAL) marginStart = OverlayTheme.dp(context, 5f)
                })
            }

            val type = open
            if (type == null) {
                host.addView(
                    OverlayWidgets.makeNote(
                        context,
                        "仅多人上动态奖励。按各档位自选池分别点选心仪车，未命中取最左非红币，全红取最高。",
                    ),
                    OverlayWidgets.vMargin(context, topDp = 3f),
                )
                return
            }

            // Reset / Auto option for this reward kind
            val poolOrder = poolCatalog?.poolOrder().orEmpty()
            val allSelected = config.preferredRewardList(type, poolOrder)
            host.addView(
                item("全部恢复自动选择（清空${type.title}偏好）", allSelected.isEmpty()) {
                    config.clearAllRewardChoices(type)
                    draw()
                    changed()
                },
                OverlayWidgets.vMargin(context, topDp = 5f),
            )

            // Layer 1: Grouped candidate pools from hot-updatable mp_reward_pools.json
            val pools = poolCatalog?.pools?.filter { it.type == type }.orEmpty()
            for (pool in pools) {
                host.addView(buildPoolCard(pool, type) {
                    draw()
                    changed()
                }, OverlayWidgets.vMargin(context, topDp = 6f))
            }

            // Layer 2: Collapsible full-catalog fallback ("搜索全部车辆（兜底）")
            val fbHeader = item(
                "${if (fallbackExpanded) "▾" else "▸"} 搜索全部车辆（兜底 · 防官方临时改池）",
                fallbackExpanded,
            ) {
                fallbackExpanded = !fallbackExpanded
                draw()
            }
            host.addView(fbHeader, OverlayWidgets.vMargin(context, topDp = 6f))

            if (fallbackExpanded) {
                if (cars.isEmpty()) {
                    host.addView(OverlayWidgets.makeNote(context, "当前包的车辆目录不可用"))
                } else {
                    host.addView(
                        OverlayWidgets.makeSegmentedControl(context, grades.map { it to "$it 级" }, grade) {
                            grade = it
                            page = 0
                            draw()
                        },
                        OverlayWidgets.vMargin(context, topDp = 4f),
                    )
                    val filtered = cars.filter { it.grade == grade }
                    val pages = ((filtered.size + pageSize - 1) / pageSize).coerceAtLeast(1)
                    val nav = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
                    fun step(label: String, delta: Int) {
                        nav.addView(
                            item(label) {
                                page = (page + pages + delta) % pages
                                draw()
                            }.apply { gravity = Gravity.CENTER },
                            LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
                        )
                    }
                    if (pages > 6) step("−5 页", -5)
                    step("上一页", -1)
                    nav.addView(
                        OverlayWidgets.makeNote(context, "${page + 1}/$pages").apply { gravity = Gravity.CENTER },
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f),
                    )
                    step("下一页", 1)
                    if (pages > 6) step("+5 页", 5)
                    host.addView(nav, OverlayWidgets.vMargin(context, topDp = 4f))
                    val curFallback = config.preferredReward(type)
                    for (car in filtered.drop(page * pageSize).take(pageSize)) {
                        host.addView(
                            item(car.name, car.id == curFallback) {
                                config.setPreferredReward(type, if (car.id == curFallback) "" else car.id)
                                draw()
                                changed()
                            },
                            OverlayWidgets.vMargin(context, topDp = 3f),
                        )
                    }
                }
            }
            reveal(host)
        }
        draw()
        return host
    }

    private fun buildPoolCard(
        pool: RewardPoolRegistry.RewardPool,
        type: RewardType,
        onMutated: () -> Unit,
    ): LinearLayout {
        val selectedId = config.preferredPoolChoice(pool.id)
        val card = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            background = OverlayTheme.roundedBg(
                context,
                OverlayTheme.BG_WELL,
                9f,
                OverlayTheme.BORDER_SUBTLE,
                1f,
            )
            val p = OverlayTheme.dp(context, 7f)
            setPadding(p, p, p, p)
        }

        val head = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        head.addView(
            TextView(context).apply {
                text = pool.title
                textSize = 11.5f
                setTypeface(null, Typeface.BOLD)
                setTextColor(OverlayTheme.color(OverlayTheme.TEXT_PRIMARY))
                layoutParams = LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f)
            },
        )
        if (selectedId.isNotEmpty()) {
            head.addView(
                TextView(context).apply {
                    text = "恢复自动"
                    textSize = 10f
                    setTextColor(OverlayTheme.color(OverlayTheme.ACCENT_SKY))
                    setPadding(OverlayTheme.dp(context, 6f), OverlayTheme.dp(context, 2f), OverlayTheme.dp(context, 6f), OverlayTheme.dp(context, 2f))
                    setOnClickListener {
                        config.setPreferredPoolChoice(pool.id, type, "")
                        onMutated()
                    }
                },
            )
        }
        card.addView(head)
        if (pool.note.isNotEmpty()) {
            card.addView(OverlayWidgets.makeNote(context, pool.note))
        }

        // 2-column thumbnail candidate grid (zero-jank A+B RewardThumbnailLoader!)
        for (pair in pool.candidates.chunked(2)) {
            val row = LinearLayout(context).apply { orientation = LinearLayout.HORIZONTAL }
            for ((idx, cand) in pair.withIndex()) {
                val active = cand.id == selectedId
                val tile = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    background = OverlayTheme.pressableBg(
                        context,
                        if (active) OverlayTheme.BG_CARD_SELECTED else OverlayTheme.BG_CARD,
                        OverlayTheme.BG_CARD_ELEVATED,
                        8f,
                        if (active) OverlayTheme.BORDER_ACTIVE else OverlayTheme.BORDER_SUBTLE,
                        if (active) 1.2f else 1f,
                    )
                    val tp = OverlayTheme.dp(context, 5f)
                    setPadding(tp, tp, tp, tp)
                    setOnClickListener {
                        config.setPreferredPoolChoice(pool.id, type, if (active) "" else cand.id)
                        onMutated()
                    }
                }
                val thumb = ImageView(context).apply {
                    scaleType = ImageView.ScaleType.CENTER_CROP
                    layoutParams = LinearLayout.LayoutParams(
                        OverlayTheme.dp(context, 46f),
                        OverlayTheme.dp(context, 28f),
                    )
                }
                RewardThumbnailLoader.bind(
                    imageView = thumb,
                    context = context,
                    dataRoot = dataRoot,
                    carId = cand.id,
                    grade = cand.grade,
                    kind = type.key,
                )
                tile.addView(thumb)
                tile.addView(
                    TextView(context).apply {
                        text = if (active) "✓ ${cand.label}" else cand.label
                        textSize = 10.5f
                        setTypeface(null, if (active) Typeface.BOLD else Typeface.NORMAL)
                        setTextColor(OverlayTheme.color(if (active) OverlayTheme.ACCENT_SKY else OverlayTheme.TEXT_PRIMARY))
                        maxLines = 2
                        ellipsize = TextUtils.TruncateAt.END
                        layoutParams = LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply {
                            marginStart = OverlayTheme.dp(context, 5f)
                        }
                    },
                )
                row.addView(
                    tile,
                    LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply {
                        if (idx > 0) marginStart = OverlayTheme.dp(context, 5f)
                    },
                )
            }
            if (pair.size == 1) {
                row.addView(LinearLayout(context), LinearLayout.LayoutParams(0, 1, 1f).apply {
                    marginStart = OverlayTheme.dp(context, 5f)
                })
            }
            card.addView(row, OverlayWidgets.vMargin(context, topDp = 5f))
        }
        return card
    }
}
