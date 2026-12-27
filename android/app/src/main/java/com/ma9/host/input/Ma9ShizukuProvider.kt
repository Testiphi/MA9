package com.ma9.host.input

import android.os.Build
import android.os.Bundle
import android.os.IBinder
import android.util.Log
import moe.shizuku.api.BinderContainer
import moe.shizuku.server.IShizukuService
import rikka.shizuku.Shizuku
import rikka.shizuku.ShizukuProvider
import rikka.sui.Sui

/**
 * Hardened subclass of [rikka.shizuku.ShizukuProvider] that defends against multi-daemon
 * `shizuku_server` split-brain (e.g. when two `shizuku_server` processes run concurrently
 * and push distinct `IBinder` instances via `sendBinder`).
 *
 * Stock `ShizukuProvider` drops every subsequent `sendBinder` call once `Shizuku.pingBinder()`
 * is true. If Shizuku Manager (`moe.shizuku.privileged.api`) is attached to the second server,
 * permission confirmation fails on the second server with `no client for uid ... was found`
 * while the client stays stuck on the first ungranted server (`check=-1`).
 *
 * Safety invariants:
 * - Never calls `Shizuku.onBinderReceived(null, null)`.
 * - Preserves stock single-server behavior with zero extra IPC when only one binder exists.
 * - Attaches to additional live candidate binders when the current binder is ungranted so every
 *   running `shizuku_server` registers our `IShizukuApplication` client record, and switches
 *   active `Shizuku` binder to whichever live server actually holds `checkSelfPermission() == true`.
 */
class Ma9ShizukuProvider : ShizukuProvider() {

    data class ReconcileResult(
        val switched: Boolean,
        val granted: Boolean,
        val candidateCount: Int,
    )

    companion object {
        private const val TAG = "Ma9ShizukuProvider"
        private const val EXTRA_BINDER_KEY = "moe.shizuku.privileged.api.intent.extra.BINDER"

        private val lock = Any()
        private val candidateBinders = ArrayList<IBinder>(2)
        private val attachedBinders = ArrayList<IBinder>(2)

        fun liveCandidateCount(): Int = synchronized(lock) {
            pruneDeadLocked()
            val active = runCatching { Shizuku.getBinder() }.getOrNull()
            if (active != null && active.pingBinder() && !containsRef(candidateBinders, active)) {
                candidateBinders.add(active)
            }
            candidateBinders.size
        }

        fun isRemoteBinderGranted(binder: IBinder?): Boolean {
            if (binder == null || !binder.pingBinder()) return false
            return runCatching {
                IShizukuService.Stub.asInterface(binder)?.checkSelfPermission() == true
            }.getOrDefault(false)
        }

        fun checkActiveRemotePermission(): Boolean {
            val active = runCatching { Shizuku.getBinder() }.getOrNull()
            return isRemoteBinderGranted(active)
        }

        /**
         * Ensures the currently active Shizuku binder points to a live, granted `shizuku_server`
         * whenever multiple candidate binders exist (or fails over to a surviving candidate if
         * the active binder died). Never passes a null or dead binder to `Shizuku.onBinderReceived`.
         */
        fun reconcileActiveBinder(packageName: String): ReconcileResult = synchronized(lock) {
            if (runCatching { Sui.isSui() }.getOrDefault(false)) {
                val granted = runCatching { Shizuku.checkSelfPermission() == 0 }.getOrDefault(false)
                return ReconcileResult(switched = false, granted = granted, candidateCount = 1)
            }

            pruneDeadLocked()
            val current = runCatching { Shizuku.getBinder() }.getOrNull()
            val currentAlive = current != null && current.pingBinder()
            if (currentAlive && current != null) {
                if (!containsRef(candidateBinders, current)) {
                    candidateBinders.add(current)
                }
                if (!containsRef(attachedBinders, current)) {
                    attachedBinders.add(current)
                }
                if (isRemoteBinderGranted(current)) {
                    return ReconcileResult(
                        switched = false,
                        granted = true,
                        candidateCount = candidateBinders.size,
                    )
                }
            }

            var switched = false
            val snapshot = candidateBinders.toList()
            for (candidate in snapshot) {
                if (!candidate.pingBinder()) continue
                if (!containsRef(attachedBinders, candidate) && packageName.isNotBlank()) {
                    if (switchToBinderLocked(candidate, packageName)) {
                        switched = true
                    }
                }
                if (isRemoteBinderGranted(candidate)) {
                    val activeNow = runCatching { Shizuku.getBinder() }.getOrNull()
                    if (activeNow !== candidate && packageName.isNotBlank()) {
                        if (switchToBinderLocked(candidate, packageName)) {
                            switched = true
                        }
                    }
                    return ReconcileResult(
                        switched = switched,
                        granted = true,
                        candidateCount = candidateBinders.size,
                    )
                }
            }

            // Failover to any live candidate if the active binder died
            val activeAfter = runCatching { Shizuku.getBinder() }.getOrNull()
            if ((activeAfter == null || !activeAfter.pingBinder()) && packageName.isNotBlank()) {
                val survivor = candidateBinders.firstOrNull { it.pingBinder() }
                if (survivor != null && switchToBinderLocked(survivor, packageName)) {
                    switched = true
                }
            }

            val finalGranted = checkActiveRemotePermission()
            return ReconcileResult(
                switched = switched,
                granted = finalGranted,
                candidateCount = candidateBinders.size,
            )
        }

        internal fun onIncomingSendBinderLocked(
            packageName: String,
            incoming: IBinder,
        ) {
            if (!incoming.pingBinder()) return
            pruneDeadLocked()
            val current = runCatching { Shizuku.getBinder() }.getOrNull()
            if (current != null && current.pingBinder()) {
                if (!containsRef(candidateBinders, current)) {
                    candidateBinders.add(current)
                }
                if (!containsRef(attachedBinders, current)) {
                    attachedBinders.add(current)
                }
            }
            if (!containsRef(candidateBinders, incoming)) {
                candidateBinders.add(incoming)
            }
            if (current === incoming) {
                if (!containsRef(attachedBinders, incoming)) {
                    attachedBinders.add(incoming)
                }
                return
            }

            // A distinct shizuku_server pushed its binder while another binder was already active!
            Log.w(
                TAG,
                "Detected multiple live shizuku_server binders (count=${candidateBinders.size})",
            )
            val currentGranted = isRemoteBinderGranted(current)
            if (!currentGranted && packageName.isNotBlank()) {
                // Attach to the new candidate so our client record exists on both servers;
                // if the new candidate is already granted, Shizuku stays bound to it.
                switchToBinderLocked(incoming, packageName)
            }
        }

        private fun switchToBinderLocked(target: IBinder, packageName: String): Boolean {
            if (!target.pingBinder() || packageName.isBlank()) return false
            return runCatching {
                Shizuku.onBinderReceived(target, packageName)
                if (!containsRef(attachedBinders, target)) {
                    attachedBinders.add(target)
                }
                true
            }.onFailure { err ->
                Log.w(TAG, "Failed switching Shizuku binder: ${err.message}")
            }.getOrDefault(false)
        }

        private fun pruneDeadLocked() {
            candidateBinders.removeAll { !it.pingBinder() }
            attachedBinders.removeAll { !it.pingBinder() }
        }

        private fun containsRef(list: List<IBinder>, target: IBinder): Boolean {
            for (item in list) {
                if (item === target) return true
            }
            return false
        }

        internal fun extractBinder(extras: Bundle?): IBinder? {
            if (extras == null) return null
            return runCatching {
                extras.classLoader = BinderContainer::class.java.classLoader
                val container = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    extras.getParcelable(EXTRA_BINDER_KEY, BinderContainer::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    extras.getParcelable(EXTRA_BINDER_KEY) as? BinderContainer
                }
                container?.binder
            }.getOrNull()
        }
    }

    override fun call(method: String, arg: String?, extras: Bundle?): Bundle? {
        if (method == METHOD_SEND_BINDER && extras != null) {
            return synchronized(lock) {
                val incoming = extractBinder(extras)
                if (context?.let { com.ma9.host.Ma9Application.savedInputMode(it) } == InputMode.ACCESSIBILITY) {
                    // Remember an unsolicited handle for an explicit mode change. No attach, ping or permission check.
                    if (incoming != null && !containsRef(candidateBinders, incoming)) {
                        if (candidateBinders.size >= 2) candidateBinders.removeAt(0)
                        candidateBinders.add(incoming)
                    }
                    return@synchronized Bundle()
                }
                val result = super.call(method, arg, extras)
                if (incoming != null) {
                    val pkg = context?.packageName.orEmpty()
                    onIncomingSendBinderLocked(pkg, incoming)
                }
                result
            }
        }
        return super.call(method, arg, extras)
    }
}
