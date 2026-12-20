package com.ma9.host.input

/**
 * Unified input injection contract for Android standalone host:
 *   - Phase 1 (active): AccessibilityInputBackend (supportsMultitouch = false, tap + swipe)
 *   - Phase 2 (reserved): ShizukuInputBackend (supportsMultitouch = true, 3-slot TouchDrive)
 */
interface InputBackend {
    val name: String
    val supportsMultitouch: Boolean

    fun isReady(): Boolean
    fun tap(x: Int, y: Int, contact: Int = 0): Boolean
    fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int = 0): Boolean

    fun touchDown(x: Int, y: Int, contact: Int = 0): Boolean = false
    fun touchMove(x: Int, y: Int, contact: Int = 0): Boolean = false
    fun touchUp(contact: Int = 0): Boolean = false
    fun releaseAll() {}
}
