package com.ma9.host.overlay

import android.content.Context
import android.view.Gravity
import android.widget.LinearLayout
import com.ma9.host.runtime.AccountMemoBridge
import com.ma9.host.runtime.VehicleCatalogRepository
import com.ma9.host.service.Ma9ForegroundService as Service
import org.json.JSONObject

/** All three entries use the same worker, stop guard and channel-specific inventory. */
internal class GarageScanBar(
    context: Context,
    actions: OverlayConsoleTabs.TabActions,
    private val refreshCandidates: () -> Unit = {},
) : LinearLayout(context) {
    private val label = OverlayWidgets.makeNote(context, "读取车库…")
    private val scan = OverlayWidgets.makeButton(context, "🔍 扫描本号车库建档",
        OverlayTheme.ACCENT_PRIMARY, OverlayTheme.ACCENT_PRIMARY_PRESSED, "#FFFFFFFF",
        hPadDp = 6f, textSizeSp = 11f) {
        actions.onSetImeFocusable(false)
        actions.onRunSingleTask("garage_scan", JSONObject())
    }
    private val stop = OverlayWidgets.makeButton(context, "■ 停止",
        OverlayTheme.STATE_STOPPED, OverlayTheme.STATE_STOPPED_PRESSED, "#FFFFFFFF",
        onClick = actions::onStopScan)
    private var scanning = false
    private var generation = 0
    private val listener: (Service.StatusSnapshot) -> Unit = { snapshot ->
        post {
            if (isAttachedToWindow && snapshot === Service.currentSnapshot) update(snapshot)
        }
    }

    init {
        gravity = Gravity.CENTER_VERTICAL
        addView(label, LayoutParams(0, -2, 1f))
        addView(scan)
        addView(stop)
        stop.visibility = GONE
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        Service.addStatusListener(listener)
    }

    override fun onDetachedFromWindow() {
        Service.removeStatusListener(listener)
        generation++
        super.onDetachedFromWindow()
    }

    override fun onVisibilityAggregated(isVisible: Boolean) {
        super.onVisibilityAggregated(isVisible)
        if (isVisible) update(Service.currentSnapshot, true)
    }

    private fun update(snapshot: Service.StatusSnapshot, opened: Boolean = false) {
        val running = Service.isTaskRunning
        val wasScanning = scanning
        scanning = running && snapshot.activeTaskId == "garage_scan"
        scan.visibility = if (scanning) GONE else VISIBLE
        stop.visibility = if (scanning) VISIBLE else GONE
        scan.isEnabled = !running
        scan.alpha = if (running) .5f else 1f
        if (scanning) {
            generation++
            if (snapshot.detail.startsWith("扫描建档中")) label.text = snapshot.detail
            else if (!wasScanning) label.text = "扫描建档中… 已建档 0 辆"
        } else if (opened || wasScanning) {
            val ticket = ++generation
            Thread {
                val profile = AccountMemoBridge.profile(context.filesDir)
                val cars = profile?.optJSONObject("owned_vehicles")
                val count = cars?.keys()?.asSequence()?.count { VehicleCatalogRepository.isOwned(cars.opt(it)) } ?: 0
                val partial = AccountMemoBridge.scanMeta(profile)?.opt("whole_inventory_complete") == false
                post {
                    if (ticket == generation && isAttachedToWindow) {
                        label.text = "已建档 $count 辆" + if (partial) "（未扫全）" else ""
                        refreshCandidates()
                    }
                }
            }.start()
        }
    }
}
