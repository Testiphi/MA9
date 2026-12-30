package com.ma9.host.capture

import android.content.Context
import android.graphics.Point
import android.hardware.display.DisplayManager
import android.os.Build
import android.util.DisplayMetrics
import android.view.Display
import android.view.DisplayCutout
import android.view.Surface
import android.view.WindowManager

/**
 * Shared live reader for `Display.DEFAULT_DISPLAY` physical dimensions, rotation, DPI, and cutout.
 *
 * Used by both [ScreenCaptureManager] and floating overlay UI controllers so non-UI `Service`
 * contexts on Android 12-16 OEM ROMs never rely on stale `context.resources.displayMetrics`.
 */
internal class PrimaryDisplayReader(private val context: Context) {

    private val displayManager = context.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
    private val windowManager = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager

    private var defaultDisplayWindowManager: WindowManager? = null

    fun resolvePrimaryDisplay(): Display? =
        displayManager.getDisplay(Display.DEFAULT_DISPLAY)
            ?: @Suppress("DEPRECATION") runCatching { windowManager.defaultDisplay }.getOrNull()

    @Synchronized
    fun resetCachedWindowManager() {
        defaultDisplayWindowManager = null
    }

    @Synchronized
    private fun resolveWindowManagerForDisplay(display: Display?): WindowManager {
        defaultDisplayWindowManager?.let { return it }
        val resolved = if (display != null) {
            when {
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> runCatching {
                    context.createWindowContext(
                        display,
                        WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                        null,
                    ).getSystemService(WindowManager::class.java)
                }.getOrNull()
                Build.VERSION.SDK_INT >= Build.VERSION_CODES.R -> runCatching {
                    context.createDisplayContext(display)
                        .createWindowContext(WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY, null)
                        .getSystemService(WindowManager::class.java)
                }.getOrNull()
                else -> null
            }
        } else {
            null
        } ?: windowManager
        defaultDisplayWindowManager = resolved
        return resolved
    }

    fun readSnapshot(): DisplayGeometryResolver.RawDisplaySnapshot {
        val display = resolvePrimaryDisplay()
        val liveRotation = display?.rotation ?: Surface.ROTATION_0
        val mode = display?.mode
        val modeW = mode?.physicalWidth ?: 0
        val modeH = mode?.physicalHeight ?: 0

        val realSize = Point()
        val realMetrics = DisplayMetrics()
        if (display != null) {
            @Suppress("DEPRECATION")
            runCatching { display.getRealSize(realSize) }
            @Suppress("DEPRECATION")
            runCatching { display.getRealMetrics(realMetrics) }
        }
        val dpi = if (realMetrics.densityDpi > 0) {
            realMetrics.densityDpi
        } else {
            context.resources.displayMetrics.densityDpi
        }

        var maxBoundsW = 0
        var maxBoundsH = 0
        var metricsCutout: DisplayCutout? = null
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            runCatching {
                val maxMetrics = resolveWindowManagerForDisplay(display).maximumWindowMetrics
                maxBoundsW = maxMetrics.bounds.width()
                maxBoundsH = maxMetrics.bounds.height()
                metricsCutout = maxMetrics.windowInsets.displayCutout
            }
        }

        val liveCutout: DisplayCutout? = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            runCatching { display?.cutout }.getOrNull() ?: metricsCutout
        } else {
            metricsCutout
        }
        val rawCutout = liveCutout?.let {
            DisplayGeometryResolver.RawCutoutInsets(
                left = it.safeInsetLeft,
                top = it.safeInsetTop,
                right = it.safeInsetRight,
                bottom = it.safeInsetBottom,
            )
        }

        return DisplayGeometryResolver.RawDisplaySnapshot(
            rotation = liveRotation,
            modeWidth = modeW,
            modeHeight = modeH,
            realWidth = realSize.x,
            realHeight = realSize.y,
            maxBoundsWidth = maxBoundsW,
            maxBoundsHeight = maxBoundsH,
            densityDpi = dpi,
            cutout = rawCutout,
        )
    }

    fun readResolvedGeometry(): DisplayGeometryResolver.ResolvedDisplayGeometry =
        DisplayGeometryResolver.resolve(readSnapshot())

    fun readResolvedGeometryOrFallback(): DisplayGeometryResolver.ResolvedDisplayGeometry =
        runCatching { readResolvedGeometry() }.getOrElse {
            val dm = context.resources.displayMetrics
            val w = dm.widthPixels.coerceAtLeast(1)
            val h = dm.heightPixels.coerceAtLeast(1)
            val dpi = dm.densityDpi.coerceAtLeast(160)
            DisplayGeometryResolver.resolve(
                DisplayGeometryResolver.RawDisplaySnapshot(
                    rotation = Surface.ROTATION_0,
                    realWidth = w,
                    realHeight = h,
                    densityDpi = dpi,
                ),
            )
        }
}
