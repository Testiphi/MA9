package com.ma9.host.input

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.PackageManager
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.Process
import com.ma9.host.BuildConfig
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.GameLifecyclePort
import rikka.shizuku.Shizuku
import rikka.sui.Sui
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Phase 2 active multi-touch input backend powered by Shizuku UserService.
 *
 * Keeps Shizuku's official binder lifecycle untouched (never wipes Shizuku static binder
 * via onBinderReceived(null, null)), surfaces exact permission/bind diagnostics, and
 * auto-binds ShizukuTouchUserService immediately upon grant or foreground resume.
 */
class ShizukuInputBackend(context: Context) : InputBackend, GameLifecyclePort {

    companion object {
        const val REQUEST_CODE_SHIZUKU = 4109
        const val SHIZUKU_MANAGER_PACKAGE = "moe.shizuku.privileged.api"
    }

    private val appContext = context.applicationContext
    private val mainHandler = Handler(Looper.getMainLooper())
    override val name: String = "shizuku_multitouch"
    override val supportsMultitouch: Boolean = true

    @Volatile
    private var service: ITouchInjectorService? = null

    @Volatile
    private var remoteUidValue: Int = -1

    @Volatile
    private var binderAttached: Boolean = false

    @Volatile
    private var grantedByCallback: Boolean = false

    @Volatile
    private var lastCallbackCode: Int? = null

    @Volatile
    private var lastCallbackResult: Int? = null

    @Volatile
    private var lastCheckResult: Int? = null

    @Volatile
    private var lastCheckError: String = ""

    @Volatile
    private var lastBindError: String = ""

    private val binding = AtomicBoolean(false)
    @Volatile private var enabled = false
    private val listenersRegistered = AtomicBoolean(false)
    private val statusListeners = CopyOnWriteArrayList<() -> Unit>()
    private val diagListeners = CopyOnWriteArrayList<(String) -> Unit>()

    private val userServiceArgs: Shizuku.UserServiceArgs by lazy {
        Shizuku.UserServiceArgs(
            ComponentName(appContext.packageName, ShizukuTouchUserService::class.java.name)
        )
            .daemon(false)
            .processNameSuffix("touch_injector")
            .debuggable(BuildConfig.DEBUG)
            .version(BuildConfig.VERSION_CODE * 100 + 3) // Rebind when touch service behavior changes.
    }

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            binding.set(false)
            if (!enabled) return
            if (binder != null && binder.pingBinder()) {
                val svc = ITouchInjectorService.Stub.asInterface(binder)
                val alive = runCatching { svc.ping() }
                    .onFailure { lastBindError = "ping异常:${it.javaClass.simpleName}:${it.message}" }
                    .getOrDefault(false)
                if (alive) {
                    service = svc
                    remoteUidValue = runCatching { svc.uid }.getOrDefault(-1)
                    grantedByCallback = true
                    lastBindError = ""
                    lastCheckError = ""
                    emitDiag("[Shizuku] 多指 UserService 已连接（uid=$remoteUidValue）")
                } else {
                    service = null
                    remoteUidValue = -1
                    if (lastBindError.isEmpty()) {
                        lastBindError = "InputManager反射初始化失败(ping=false)"
                    }
                    emitDiag("[Shizuku] UserService 连接但 ping=false（$lastBindError）")
                }
            } else {
                service = null
                remoteUidValue = -1
                lastBindError = "binder为空或已断开"
                emitDiag("[Shizuku] UserService 回调 binder 无效")
            }
            notifyStatusChanged()
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            binding.set(false)
            service = null
            remoteUidValue = -1
            emitDiag("[Shizuku] 多指 UserService 已断开")
            notifyStatusChanged()
        }
    }

    private val binderReceivedListener = Shizuku.OnBinderReceivedListener {
        if (!enabled) return@OnBinderReceivedListener
        binderAttached = true
        val srvCount = Ma9ShizukuProvider.liveCandidateCount()
        emitDiag("[Shizuku] 收到服务端 Binder（${diagnosticSummary()}）")
        if (srvCount > 1) {
            emitDiag("[Shizuku] 检测到系统同时存在 $srvCount 个 shizuku_server 实例，已启用多 Binder 自动择优")
        }
        if (hasPermission()) {
            ensureBound(force = true)
        }
        notifyStatusChanged()
    }

    private val binderDeadListener = Shizuku.OnBinderDeadListener {
        if (!enabled) return@OnBinderDeadListener
        binding.set(false)
        service = null
        remoteUidValue = -1
        val rec = Ma9ShizukuProvider.reconcileActiveBinder(appContext.packageName)
        if (rec.switched && runCatching { Shizuku.pingBinder() }.getOrDefault(false)) {
            binderAttached = true
            grantedByCallback = rec.granted
            emitDiag("[Shizuku] 原服务端已退出，已自动切换至存活 shizuku_server（${diagnosticSummary()}）")
            if (hasPermission()) {
                ensureBound(force = true)
            }
            notifyStatusChanged()
            return@OnBinderDeadListener
        }
        binderAttached = false
        grantedByCallback = false
        emitDiag("[Shizuku] 服务端 Binder 已断开")
        notifyStatusChanged()
    }

    private val permissionResultListener = Shizuku.OnRequestPermissionResultListener { reqCode, grantResult ->
        if (!enabled) return@OnRequestPermissionResultListener
        lastCallbackCode = reqCode
        lastCallbackResult = grantResult
        val granted = reqCode == REQUEST_CODE_SHIZUKU && grantResult == PackageManager.PERMISSION_GRANTED
        if (granted) {
            val rec = Ma9ShizukuProvider.reconcileActiveBinder(appContext.packageName)
            if (rec.switched) {
                emitDiag("[Shizuku] 多实例环境已自动切换至授权通过的 Binder（srv=${rec.candidateCount}）")
            }
            grantedByCallback = true
            lastCheckError = ""
            lastBindError = ""
            emitDiag("[Shizuku] 收到授权成功回调（grantResult=0），正在绑定多指服务...")
            ensureBound(force = true)
            mainHandler.postDelayed({
                if (!isReady() && isBinderAlive()) {
                    ensureBound(force = true)
                }
                notifyStatusChanged()
            }, 450L)
        } else {
            grantedByCallback = false
            emitDiag("[Shizuku] 收到授权回调 req=$reqCode result=$grantResult（${diagnosticSummary()}）")
        }
        notifyStatusChanged()
    }

    fun setEnabled(value: Boolean) {
        if (enabled == value) {
            // Auto and Shizuku-only share the binding, but have different readiness requirements.
            if (value) notifyStatusChanged()
            return
        }
        enabled = value
        if (value) {
            registerLifecycleListeners()
            refreshOnForeground()
        } else {
            if (listenersRegistered.getAndSet(false)) {
                runCatching { Shizuku.removeBinderReceivedListener(binderReceivedListener) }
                runCatching { Shizuku.removeBinderDeadListener(binderDeadListener) }
                runCatching { Shizuku.removeRequestPermissionResultListener(permissionResultListener) }
            }
            unbind()
        }
    }

    private fun registerLifecycleListeners() {
        if (!listenersRegistered.compareAndSet(false, true)) return
        runCatching {
            Shizuku.addBinderReceivedListenerSticky(binderReceivedListener)
            Shizuku.addBinderDeadListener(binderDeadListener)
            Shizuku.addRequestPermissionResultListener(permissionResultListener)
        }.onFailure { err ->
            lastCheckError = "注册监听失败:${err.javaClass.simpleName}:${err.message}"
        }
    }

    fun addStatusListener(listener: () -> Unit) {
        statusListeners.addIfAbsent(listener)
    }

    fun removeStatusListener(listener: () -> Unit) {
        statusListeners.remove(listener)
    }

    fun addDiagListener(listener: (String) -> Unit) {
        diagListeners.addIfAbsent(listener)
    }

    fun removeDiagListener(listener: (String) -> Unit) {
        diagListeners.remove(listener)
    }

    private fun emitDiag(msg: String) {
        for (listener in diagListeners) {
            runCatching { listener(msg) }
        }
    }

    private fun notifyStatusChanged() {
        for (listener in statusListeners) {
            runCatching { listener() }
        }
    }

    fun isBinderAlive(): Boolean {
        if (!enabled) return false
        if (runCatching { Shizuku.pingBinder() }.getOrDefault(false)) return true
        if (Ma9ShizukuProvider.liveCandidateCount() > 0) {
            Ma9ShizukuProvider.reconcileActiveBinder(appContext.packageName)
            return runCatching { Shizuku.pingBinder() }.getOrDefault(false)
        }
        return false
    }

    fun isPreV11(): Boolean = enabled && runCatching { Shizuku.isPreV11() }.getOrDefault(false)

    fun serverApiVersion(): Int = runCatching {
        if (isBinderAlive()) Shizuku.getVersion() else -1
    }.getOrDefault(-1)

    fun serverUid(): Int = runCatching {
        if (isBinderAlive()) Shizuku.getUid() else -1
    }.getOrDefault(-1)

    fun shouldShowRationale(): Boolean = runCatching {
        if (isBinderAlive() && !isPreV11()) Shizuku.shouldShowRequestPermissionRationale() else false
    }.getOrDefault(false)

    fun hasPermission(): Boolean {
        if (!isBinderAlive()) {
            grantedByCallback = false
            return false
        }
        if (isReady()) {
            grantedByCallback = true
            return true
        }
        val rec = Ma9ShizukuProvider.reconcileActiveBinder(appContext.packageName)
        if (rec.switched) {
            emitDiag("[Shizuku] 检测到多实例环境（srv=${rec.candidateCount}），已切换至已授权服务端 Binder")
        }
        if (rec.granted) {
            lastCheckResult = PackageManager.PERMISSION_GRANTED
            lastCheckError = ""
            lastBindError = ""
            grantedByCallback = true
            return true
        }
        val pre = isPreV11()
        if (pre) {
            val granted = appContext.checkSelfPermission("moe.shizuku.manager.permission.API_V23") ==
                PackageManager.PERMISSION_GRANTED
            lastCheckResult = if (granted) 0 else -1
            return granted || grantedByCallback
        }
        if (rec.candidateCount > 1) {
            // Multiple shizuku_server instances exist and none reported remote permission yet;
            // do not trust cached static flags across split-brain servers.
            lastCheckResult = PackageManager.PERMISSION_DENIED
            grantedByCallback = false
            return false
        }
        val res = runCatching { Shizuku.checkSelfPermission() }
            .onSuccess {
                lastCheckResult = it
                lastCheckError = ""
            }
            .onFailure { err ->
                lastCheckResult = null
                lastCheckError = "${err.javaClass.simpleName}:${err.message}"
            }
            .getOrNull()
        if (res == PackageManager.PERMISSION_GRANTED) {
            grantedByCallback = true
            lastBindError = ""
            return true
        }
        return grantedByCallback
    }

    fun requestPermission(): Boolean {
        if (!enabled) return false
        if (!isBinderAlive()) {
            emitDiag("[Shizuku] 无法请求授权：未检测到运行中的 Shizuku Binder")
            return false
        }
        if (hasPermission()) {
            ensureBound(force = true)
            return true
        }
        lastBindError = ""
        emitDiag("[Shizuku] 正在发起授权弹窗（${diagnosticSummary()}）")
        return runCatching {
            if (isPreV11()) {
                lastCheckError = "Shizuku服务端版本过旧(preV11)"
                emitDiag("[Shizuku] 服务端为 preV11 旧版，请在 Shizuku 管理器中手动授权")
                return false
            }
            Shizuku.requestPermission(REQUEST_CODE_SHIZUKU)
            if (Ma9ShizukuProvider.liveCandidateCount() > 1) {
                for (delayMs in longArrayOf(900L, 2200L)) {
                    mainHandler.postDelayed({
                        if (!isReady() && isBinderAlive()) {
                            refreshOnForeground()
                        }
                    }, delayMs)
                }
            }
            true
        }.onFailure { err ->
            lastCheckError = "requestPermission:${err.javaClass.simpleName}:${err.message}"
            emitDiag("[Shizuku] 发起授权异常：$lastCheckError")
        }.getOrDefault(false)
    }

    fun openShizukuManagerApp(): Boolean {
        val intent = appContext.packageManager.getLaunchIntentForPackage(SHIZUKU_MANAGER_PACKAGE)?.apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        } ?: return false
        return runCatching {
            appContext.startActivity(intent)
            true
        }.getOrDefault(false)
    }

    fun ensureBound(force: Boolean = false): Boolean {
        if (!enabled) return false
        if (isReady()) return true
        Ma9ShizukuProvider.reconcileActiveBinder(appContext.packageName)
        if (!force && !hasPermission()) return false
        if (!binding.compareAndSet(false, true)) return false
        return runCatching {
            Shizuku.bindUserService(userServiceArgs, connection)
            true
        }.onFailure { err ->
            binding.set(false)
            lastBindError = "bind:${err.javaClass.simpleName}:${err.message}"
            emitDiag("[Shizuku] 绑定 UserService 失败：$lastBindError")
            notifyStatusChanged()
        }.getOrDefault(false)
    }

    fun refreshOnForeground() {
        if (!enabled) return
        if (!isBinderAlive()) {
            notifyStatusChanged()
            return
        }
        if (hasPermission() && !isReady()) {
            ensureBound(force = true)
        }
        notifyStatusChanged()
    }

    fun unbind() {
        releaseAll()
        binding.set(false)
        val hadSvc = service != null
        service = null
        remoteUidValue = -1
        if (hadSvc) {
            runCatching { Shizuku.unbindUserService(userServiceArgs, connection, true) }
        }
        notifyStatusChanged()
    }

    fun remoteUid(): Int = remoteUidValue

    fun diagnosticSummary(): String {
        if (!enabled) return ""
        val alive = isBinderAlive()
        val srv = Ma9ShizukuProvider.liveCandidateCount()
        val ver = serverApiVersion()
        val uid = serverUid()
        val pre = isPreV11()
        val sui = runCatching { Sui.isSui() }.getOrDefault(false)
        val chk = lastCheckResult?.toString() ?: "?"
        val cb = lastCallbackResult?.toString() ?: "无"
        val rat = shouldShowRationale()
        val myUid = Process.myUid()
        val api23 = appContext.checkSelfPermission("moe.shizuku.manager.permission.API_V23")
        val err = listOf(lastCheckError, lastBindError).filter { it.isNotBlank() }.joinToString(";")
        return buildString {
            append("binder=$alive srv=$srv attach=$binderAttached ver=$ver uid=$uid myUid=$myUid api23=$api23 preV11=$pre sui=$sui check=$chk cb=$cb rat=$rat")
            if (err.isNotBlank()) append(" err=$err")
        }
    }

    fun statusLabel(): String = when {
        !enabled -> "已选无障碍模式"
        isReady() -> {
            val role = when (remoteUidValue) {
                0 -> "root"
                2000 -> "shell"
                else -> "uid=$remoteUidValue"
            }
            "已就绪（多指 $role）"
        }
        hasPermission() -> {
            if (lastBindError.isNotBlank()) "已授权（绑定异常：$lastBindError）"
            else "已授权（正在绑定...）"
        }
        isBinderAlive() -> {
            val srv = Ma9ShizukuProvider.liveCandidateCount()
            val multiNote = if (srv > 1) "，${srv}服务端" else ""
            when {
                lastCheckError.isNotBlank() -> "已运行（检测异常：$lastCheckError）"
                lastCallbackResult == PackageManager.PERMISSION_DENIED -> "已运行（回调返回拒绝，请去 Shizuku 手动开）"
                shouldShowRationale() -> "已运行（已被拒，请去 Shizuku 手动开）"
                else -> "已运行（待授权$multiNote）"
            }
        }
        else -> "未启动"
    }

    override fun isReady(): Boolean {
        if (!enabled) return false
        val svc = service ?: return false
        val ok = runCatching { svc.asBinder().pingBinder() && svc.ping() }.getOrDefault(false)
        if (!ok) {
            service = null
            remoteUidValue = -1
        }
        return ok
    }

    private fun <T> withGameService(denied: T, action: (ITouchInjectorService) -> T): T {
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L || remoteUidValue != 2000 || !isReady()) return denied
        return runCatching {
            if (Shizuku.checkSelfPermission() != PackageManager.PERMISSION_GRANTED ||
                Shizuku.getUid() != 2000 || !EmergencyStopBus.inputStillCurrent(epoch)) denied
            else service?.let(action) ?: denied
        }.getOrDefault(denied)
    }

    override fun inspectCurrentGame() = withGameService("") { it.inspectCurrentGame().orEmpty() }

    override fun tap(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.captureEpoch() < 0L) return false
        val svc = service ?: return false
        return runCatching { svc.tap(x, y, contact) }.getOrDefault(false)
    }

    override fun swipe(
        x1: Int,
        y1: Int,
        x2: Int,
        y2: Int,
        durationMs: Int,
        contact: Int,
    ): Boolean {
        if (EmergencyStopBus.captureEpoch() < 0L) return false
        val svc = service ?: return false
        return runCatching { svc.swipe(x1, y1, x2, y2, durationMs, contact) }.getOrDefault(false)
    }

    override fun touchDown(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.captureEpoch() < 0L) return false
        val svc = service ?: return false
        return runCatching { svc.touchDown(x, y, contact) }.getOrDefault(false)
    }

    override fun touchMove(x: Int, y: Int, contact: Int): Boolean {
        if (EmergencyStopBus.captureEpoch() < 0L) return false
        val svc = service ?: return false
        return runCatching { svc.touchMove(x, y, contact) }.getOrDefault(false)
    }

    override fun touchUp(contact: Int): Boolean {
        val svc = service ?: return false
        return runCatching { svc.touchUp(contact) }.getOrDefault(false)
    }

    override fun releaseAll() {
        val svc = service ?: return
        runCatching { svc.releaseAll() }
    }
}
