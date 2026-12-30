package com.ma9.host.input

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.content.pm.LauncherApps
import android.content.pm.PackageManager
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.os.Process
import com.ma9.host.BuildConfig
import com.ma9.host.runtime.EmergencyStopBus
import com.ma9.host.runtime.GameLifecyclePort
import com.ma9.host.runtime.HostRunState
import moe.shizuku.server.IShizukuService
import rikka.shizuku.Shizuku
import rikka.sui.Sui
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.SynchronousQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

internal fun privilegedUid(uid: Int) = uid == 2000 || uid == 0

/** The deadline and the Binder reply compete for one decision. A live input or a
 * replacement session invalidates both before they can tear down a newer connection. */
internal class IdleSessionProbe(
    private val current: () -> Boolean,
    private val rebind: () -> Unit,
) {
    private val finished = AtomicBoolean()

    fun start(uid: Int, dispatch: (() -> Unit) -> Unit, post: (Long, () -> Unit) -> Unit, ping: () -> Boolean) {
        if (!privilegedUid(uid) || !current()) return
        fun finish(ok: Boolean) {
            if (finished.compareAndSet(false, true) && !ok && current()) rebind()
        }
        try {
            dispatch {
                if (!finished.get() && current()) {
                    val ok = runCatching(ping).getOrDefault(false)
                    post(0) { finish(ok) }
                }
            }
        } catch (_: java.util.concurrent.RejectedExecutionException) {
            return // A saturated executor is not evidence against this Binder.
        }
        post(450L) { finish(false) }
    }
}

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
        private const val STELLAR_MANAGER_PACKAGE = "roro.stellar.manager"

        internal fun leftTarget(target: String, window: String?, holding: Boolean): Boolean = when {
            window == null -> false
            BoundGameClient.session(target) != null -> window != target
            window.isEmpty() -> !holding
            window == BoundGameClient.WINDOW_BLOCKED -> true
            else -> target.isNotEmpty() && window != target
        }

        internal fun allowStartup(mode: InputMode, authorized: () -> Boolean): Boolean = when (mode) {
            InputMode.ACCESSIBILITY -> false
            InputMode.SHIZUKU -> true
            InputMode.AUTO -> runCatching(authorized).getOrDefault(false)
        }

        internal fun openManager(vararg routes: (String) -> Boolean): Boolean =
            listOf(SHIZUKU_MANAGER_PACKAGE, STELLAR_MANAGER_PACKAGE).any { pkg ->
                routes.any { route -> runCatching { route(pkg) }.getOrDefault(false) }
            }

        // ZUI can deny the host's resolveActivity even for a visible installed package.
        internal fun launcherCommand(pkg: String): Array<String>? {
            val entry = BoundGameClient.MAINLAND_CHANNELS[pkg] ?: return null
            return arrayOf("/system/bin/am", "start", "--user", "0", "-a", Intent.ACTION_MAIN,
                "-c", Intent.CATEGORY_LAUNCHER, "-f", "0x10200000", "-n", entry.launcherComponent)
        }

        internal fun <T : Any> awaitBinding(
            current: () -> T?, bind: () -> Boolean, wait: () -> Unit = { Thread.sleep(40) },
        ): T? {
            current()?.let { return it }
            if (!bind()) return current()
            repeat(40) {
                current()?.let { return it }
                wait()
            }
            return current()
        }

        // A null focus during rotation is a valid reply, not an unavailable transaction.
        internal fun <T> preferService(remote: (() -> T)?, legacy: () -> T): T {
            if (remote == null) return legacy()
            return try { remote() } catch (e: SecurityException) {
                throw e
            } catch (_: Exception) { legacy() }
        }

        internal const val SHADE_WINDOW = "<system-shade>"
        private val shadeName = Regex("NotificationShade|NotificationPanel|ControlCenter|QuickSettings|StatusBar", RegexOption.IGNORE_CASE)
        private val focusFields = """\S+\s+u(\d+)\s+([\w.]+)/([\w.$]+)[\s}]"""
        private val focusedApp = Regex("""^\s*mFocusedApp=ActivityRecord\{""" + focusFields)
        private val currentWindow = Regex("""^\s*mCurrentFocus=Window\{""" + focusFields)

        // Scope all focus evidence (including SystemUI and task mode) to one display.
        private fun focusDisplay(lines: Sequence<String>): List<String> {
            val displays = linkedMapOf<String?, MutableList<String>>()
            var display: String? = null
            for (line in lines) {
                if (BoundGameClient.isDisplayHeader(line)) {
                    display = BoundGameClient.displayId(line)
                } else if ("mFocusedApp=" in line || "mCurrentFocus=" in line) {
                    // Inline display IDs also scope subsequent untagged current-window and task rows.
                    BoundGameClient.displayId(line)?.let { display = it }
                }
                displays.getOrPut(display) { mutableListOf() }.add(line)
            }
            return displays["0"] ?: displays.values.firstOrNull { group -> group.any(focusedApp::containsMatchIn) }
                ?: displays.values.firstOrNull { group -> group.any { "mCurrentFocus=" in it } }.orEmpty()
        }

        // Keep normal startup restricted to games. Only explicit session probes can return a container.
        internal fun focusedGame(lines: Sequence<String>, session: Boolean = false): String? {
            val snapshot = focusDisplay(lines)
            val fields = snapshot.filter { "mFocusedApp=" in it || "mCurrentFocus=" in it }
            // SystemUI's panel often has no package/activity pair. Never accept the game behind it.
            if (fields.any { it.trimStart().startsWith("mCurrentFocus=Window{") &&
                    (shadeName.containsMatchIn(it) || "com.android.systemui/" in it) }) return SHADE_WINDOW
            val pattern = if (fields.any { "mFocusedApp=" in it }) focusedApp else currentWindow
            val records = fields.mapNotNull { field -> pattern.find(field)?.let { field to it.groupValues.drop(1) } }
            val parts = records.firstOrNull()?.second ?: return null
            // Repeated dumps are harmless. Conflicting identities on one display remain ambiguous.
            if (records.any { (_, other) -> other != parts }) return null
            val (user, pkg, activity) = parts
            val userId = user.toIntOrNull() ?: return null
            if ((session || BoundGameClient.known(pkg)) &&
                records.any { (line, _) -> BoundGameClient.unsafeWindow(snapshot, line, pkg) }) return BoundGameClient.WINDOW_BLOCKED
            val game = BoundGameClient.windowGame(pkg, activity)
            for (field in fields) {
                val (currentUser, owner, cls) = currentWindow.find(field)?.destructured ?: continue
                if (currentUser != user) return ""
                if (owner == pkg) {
                    if (BoundGameClient.known(pkg) && BoundGameClient.windowGame(pkg, cls).isEmpty()) return ""
                    continue
                }
                if (session && BoundGameClient.gameBanner(owner)) continue
                // A companion can preserve an independently identified Huawei game, never establish one.
                val identity = BoundGameClient.windowIdentity(owner, cls)
                if (game != BoundGameClient.HUAWEI_GAME || BoundGameClient.gameForWindow(identity, game) != game)
                    return ""
            }
            if (session) return if (BoundGameClient.manualCandidate(pkg, BuildConfig.APPLICATION_ID, null))
                BoundGameClient.SessionTarget(userId, pkg).key else ""
            return if (game.isEmpty() || userId == 0) game else BoundGameClient.SessionTarget(userId, game).key
        }
    }

    private val appContext = context.applicationContext
    private val mainHandler = Handler(Looper.getMainLooper())
    override val name: String = "shizuku_multitouch"
    override val supportsMultitouch: Boolean = true

    private class Session(val remote: ITouchInjectorService, val uid: Int) {
        val holds = java.util.concurrent.ConcurrentHashMap.newKeySet<Int>()
        @Volatile var probeMs: Long? = null
        @Volatile var lastUse = android.os.SystemClock.elapsedRealtime()
    }
    internal val lastProbeMs get() = session.get()?.probeMs
    private val session = java.util.concurrent.atomic.AtomicReference<Session?>()
    private val remoteUidValue get() = session.get()?.uid ?: -1
    internal var onDisconnected: () -> Unit = {}

    // Separate bounded pool: an uninterruptible idle ping must not occupy an injection worker.
    private val idleWorkers = ThreadPoolExecutor(0, 2, 15, TimeUnit.SECONDS, SynchronousQueue<Runnable>())
    private val idlePing = object : Runnable {
        override fun run() {
            val bound = session.get() ?: return
            if (!enabled) return
            mainHandler.postDelayed(this, 30_000L)
            val stamp = bound.lastUse
            fun idle() = enabled && session.get() === bound && bound.lastUse == stamp &&
                android.os.SystemClock.elapsedRealtime() - stamp >= 30_000L &&
                EmergencyStopBus.currentState() != HostRunState.RUNNING
            IdleSessionProbe(::idle) {
                if (clearSession(bound)) {
                    binding.set(false)
                    scheduleRecheck()
                    notifyStatusChanged()
                }
            }.start(bound.uid, { job -> idleWorkers.execute { job() } },
                { delay, job -> mainHandler.postDelayed({ job() }, delay) }) {
                bound.remote.asBinder().pingBinder() && bound.remote.ping()
            }
        }
    }

    private fun clearSession(expected: Session? = session.get()): Boolean {
        if (expected == null || !session.compareAndSet(expected, null)) return false
        onDisconnected()
        BinderDeadline.cleanup { expected.remote.releaseAll() }
        return true
    }

    private val recheck = Runnable {
        if (enabled && session.get() == null) {
            runCatching { Shizuku.unbindUserService(userServiceArgs, connection, true) }
            binding.set(false)
            refreshOnForeground()
        }
    }

    private fun scheduleRecheck() {
        mainHandler.removeCallbacks(recheck)
        mainHandler.postDelayed(recheck, 800L)
    }

    private fun <T> ipc(
        bound: Session, fallback: T, timeoutMs: Long = 450L, action: (ITouchInjectorService) -> T,
    ): T {
        bound.lastUse = android.os.SystemClock.elapsedRealtime()
        return try {
            BinderDeadline.call(timeoutMs) {
                if (session.get() !== bound) return@call fallback
                val result = action(bound.remote)
                if (session.get() === bound) result else {
                    // An abandoned Binder transaction can finish after releaseAll.
                    runCatching { bound.remote.releaseAll() }
                    fallback
                }
            }
        } catch (failure: Exception) {
            if (clearSession(bound)) {
                lastBindError = (failure.cause ?: failure).javaClass.simpleName
                binding.set(false)
                mainHandler.post {
                    emitDiag("[Shizuku] 触控调用中断（$lastBindError），正在重新检查连接")
                    notifyStatusChanged()
                    scheduleRecheck()
                }
            }
            fallback
        }
    }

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
            .version(BuildConfig.VERSION_CODE * 100 + 5) // Refresh the remote window checks.
    }

    private val connection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName?, binder: IBinder?) {
            binding.set(false)
            if (!enabled) return
            clearSession()
            val bound = runCatching {
                BinderDeadline.call(500L) {
                    check(binder != null && binder.pingBinder())
                    val svc = ITouchInjectorService.Stub.asInterface(binder)
                    val uid = svc.uid
                    check(privilegedUid(uid) && privilegedUid(Shizuku.getUid()) && svc.ping())
                    svc.releaseAll()
                    Session(svc, uid)
                }
            }.onFailure { lastBindError = "ping:" + (it.cause ?: it).javaClass.simpleName }.getOrNull()
            if (bound != null && enabled) {
                session.set(bound)
                mainHandler.removeCallbacks(idlePing)
                mainHandler.postDelayed(idlePing, 30_000L)
                grantedByCallback = true
                lastBindError = ""
                lastCheckError = ""
                emitDiag("[Shizuku] 多指 UserService 已连接（uid=$remoteUidValue）")
            } else {
                emitDiag("[Shizuku] UserService 未就绪（$lastBindError）")
                scheduleRecheck()
            }
            notifyStatusChanged()
        }

        override fun onServiceDisconnected(name: ComponentName?) {
            binding.set(false)
            clearSession()
            scheduleRecheck()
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
        clearSession()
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
        scheduleRecheck()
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

    fun openShizukuManagerApp(context: Context = appContext): Boolean {
        fun start(intent: Intent?): Boolean {
            if (intent == null) return false
            context.startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            return true
        }
        return openManager(
            { pkg -> start(context.packageManager.getLaunchIntentForPackage(pkg)) },
            // Some OEMs filter PackageManager queries but still allow a package-scoped launch.
            { pkg -> start(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER).setPackage(pkg)) },
            { pkg ->
                val user = Process.myUserHandle()
                val launcher = context.getSystemService(LauncherApps::class.java) ?: return@openManager false
                val entry = launcher.getActivityList(pkg, user).firstOrNull { it.componentName.packageName == pkg }
                    ?: return@openManager false
                launcher.startMainActivity(entry.componentName, user, null, null)
                true
            },
        )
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
        mainHandler.removeCallbacks(idlePing)
        releaseAll()
        binding.set(false)
        mainHandler.removeCallbacks(recheck)
        val hadSvc = session.get() != null
        clearSession()
        if (hadSvc) {
            runCatching { Shizuku.unbindUserService(userServiceArgs, connection, true) }
        }
        notifyStatusChanged()
    }

    fun remoteUid(): Int = remoteUidValue

    internal fun humanInput(): com.ma9.host.runtime.LightweightRouteRecorder.HumanInput? {
        val lease = session.get()?.takeIf { enabled && privilegedUid(it.uid) } ?: return null
        return object : com.ma9.host.runtime.LightweightRouteRecorder.HumanInput {
            private fun current() = session.get() === lease && enabled && EmergencyStopBus.captureEpoch() >= 0
            override fun open() = startupCall(3000) {
                current() && privilegedUid(Shizuku.getUid()) &&
                    Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED && lease.remote.startHumanSampling()
            } == true
            override fun drain() = if (current()) startupCall(1200) { lease.remote.drainHumanSamples() } else null
            override fun close() = checkNotNull(startupCall(1200) { lease.remote.stopHumanSampling() })
        }
    }

    // Don't reconcile binders, wait for a service or touch the input session just to decide a retry.
    internal fun allowStartup(mode: InputMode): Boolean = enabled && allowStartup(mode) {
        Shizuku.pingBinder() && Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED &&
            privilegedUid(Shizuku.getUid())
    }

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
        val bound = session.get() ?: return false
        if (!privilegedUid(bound.uid)) return false
        return ipc(bound, false, 250L) {
            val start = System.nanoTime()
            check(it.asBinder().pingBinder() && it.ping())
            bound.probeMs = (System.nanoTime() - start) / 1_000_000L
            true
        }
    }

    // Slow Binder transactions must never consume a touch worker or enter ipc()/clearSession().
    private val startupWorkers = ThreadPoolExecutor(0, 2, 15, TimeUnit.SECONDS, SynchronousQueue<Runnable>())

    private fun <T> startupCall(timeoutMs: Long, action: () -> T): T? = runCatching {
        val task = startupWorkers.submit<T> { action() }
        try { task.get(timeoutMs, TimeUnit.MILLISECONDS) } finally { task.cancel(true) }
    }.onFailure {
        if (it is InterruptedException) Thread.currentThread().interrupt()
        emitDiag("[启动] UserService：${(it.cause ?: it).javaClass.simpleName}")
    }.getOrNull()

    // Called off the main thread so ServiceConnection can deliver the binding.
    internal fun awaitStartupBinding(mode: InputMode): Boolean = allowStartup(mode) && bindForStartup()

    private fun bindForStartup(): Boolean = session.get() != null || startupCall(2000) {
        awaitBinding(session::get, { binding.get() || ensureBound() || binding.get() }) != null
    } == true

    private fun <T : Any> startup(
        mode: InputMode,
        remote: (ITouchInjectorService) -> T?, legacy: (IShizukuService) -> T?,
    ): T? {
        val epoch = EmergencyStopBus.captureEpoch()
        if (!enabled || epoch < 0) return null
        if (!allowStartup(mode)) return null
        bindForStartup()
        val bound = session.get()
        fun current() = enabled && !Thread.currentThread().isInterrupted && session.get() === bound &&
            EmergencyStopBus.inputStillCurrent(epoch)
        return startupCall(2600) {
            if (!current() || Shizuku.checkSelfPermission() != PackageManager.PERMISSION_GRANTED) return@startupCall null
            if (!privilegedUid(Shizuku.getUid()) || (bound != null && !privilegedUid(bound.uid))) return@startupCall null
            preferService(if (bound == null) null else {
                { if (current()) remote(bound.remote) else null }
            }) {
                if (!current()) return@preferService null
                val server = IShizukuService.Stub.asInterface(Shizuku.getBinder()) ?: return@preferService null
                if (privilegedUid(server.uid) && server.checkSelfPermission() && current()) legacy(server) else null
            }
        }?.takeIf { current() }
    }

    internal fun launchGame(pkg: String, mode: InputMode): Boolean {
        val args = launcherCommand(pkg) ?: return false
        return startup(mode, { it.launchGame(pkg) }) { server ->
            val process = server.newProcess(args, null, null) ?: return@startup false
            if (process.waitForTimeout(1500L, "MILLISECONDS")) process.exitValue() == 0
            else {
                process.destroy()
                true // Dispatch is uncertain. Only a subsequent foreground observation admits capture.
            }
        } == true
    }

    internal fun startupWindow(mode: InputMode, scoped: Boolean = false): String? =
        startup(mode, { if (scoped) it.sessionWindow() else it.startupWindow() }) { server ->
            val args = arrayOf("/system/bin/dumpsys", "-t", "1", "window", "displays")
            val process = server.newProcess(args, null, null) ?: return@startup null
            try {
                val window = ParcelFileDescriptor.AutoCloseInputStream(process.inputStream)
                    .bufferedReader().useLines { focusedGame(it, scoped) }
                if (process.waitFor() == 0) window else null
            } finally {
                runCatching { process.destroy() }
            }
        }

    // startupWindow is independent of the touch lock, unlike inspectCurrentGame.
    internal fun targetLost(target: String, epoch: Long, onShade: () -> Unit): Boolean {
        val bound = session.get() ?: return false
        val holding = bound.holds.isNotEmpty()
        val window = recoveryWindow(epoch, target)
        if (window == SHADE_WINDOW && session.get() === bound && EmergencyStopBus.inputStillCurrent(epoch)) {
            onShade()
            return false
        }
        return session.get() === bound && leftTarget(target, window, holding || bound.holds.isNotEmpty())
    }

    /** Fixed non-touch fallback for a live authorized shell. Never bind or request permission here. */
    internal fun collapseShade(current: () -> Boolean): Boolean {
        val bound = session.get() ?: return false
        return startupCall(1000) {
            val server = IShizukuService.Stub.asInterface(Shizuku.getBinder()) ?: return@startupCall false
            if (!enabled || !privilegedUid(bound.uid) || !privilegedUid(server.uid) || !server.checkSelfPermission() ||
                Shizuku.checkSelfPermission() != PackageManager.PERMISSION_GRANTED || session.get() !== bound ||
                !EmergencyStopBus.isWaitingForInput() || !current()) return@startupCall false
            val process = server.newProcess(arrayOf("/system/bin/cmd", "statusbar", "collapse"), null, null)
                ?: return@startupCall false
            try {
                process.waitForTimeout(600L, "MILLISECONDS") && process.exitValue() == 0
            } finally {
                runCatching { process.destroy() }
            }
        } == true
    }

    internal fun recoveryWindow(epoch: Long? = null, target: String? = null): String? {
        val bound = session.get() ?: return null
        fun current() = enabled && session.get() === bound &&
            (if (epoch == null) EmergencyStopBus.isWaitingForInput() else EmergencyStopBus.inputStillCurrent(epoch))
        return startupCall(2100) {
            if (current() && privilegedUid(bound.uid) && privilegedUid(Shizuku.getUid()) &&
                Shizuku.checkSelfPermission() == PackageManager.PERMISSION_GRANTED) {
                if (BoundGameClient.session(target) != null) bound.remote.sessionWindow() else bound.remote.startupWindow()
            }
            else null
        }?.takeIf { current() }
    }

    override fun inspectCurrentGame(boundGame: String): String {
        val bound = session.get() ?: return ""
        val epoch = EmergencyStopBus.captureEpoch()
        if (epoch < 0L || !privilegedUid(bound.uid) || !enabled) return ""
        if (BoundGameClient.session(boundGame) != null) {
            return BoundGameClient.gameForWindow(recoveryWindow(epoch, boundGame).orEmpty(), boundGame)
        }
        // A read timeout is not a failed gesture. Keep the stricter runtime check independent.
        return runCatching {
            BinderDeadline.call(1800L) {
                if (Shizuku.checkSelfPermission() != PackageManager.PERMISSION_GRANTED ||
                    !privilegedUid(Shizuku.getUid()) || !EmergencyStopBus.inputStillCurrent(epoch)) return@call ""
                val window = bound.remote.inspectCurrentGame().orEmpty()
                if (enabled && session.get() === bound && EmergencyStopBus.inputStillCurrent(epoch))
                    BoundGameClient.gameForWindow(window, boundGame) else ""
            }
        }.getOrDefault("")
    }

    private fun send(timeoutMs: Long = 450L, epoch: Long = EmergencyStopBus.captureEpoch(),
                     action: (ITouchInjectorService) -> Boolean): Boolean {
        val bound = session.get() ?: return false
        if (!enabled || epoch < 0L) return false
        return ipc(bound, false, timeoutMs) { EmergencyStopBus.inputStillCurrent(epoch) && action(it) }
    }

    private val display = com.ma9.host.capture.PrimaryDisplayReader(appContext)

    override fun tap(x: Int, y: Int, contact: Int): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        val screen = display.readResolvedGeometryOrFallback()
        if (x !in 0 until screen.displayWidth || y !in 0 until screen.displayHeight) return false
        val safeY = SwipeGeometry.tapY(screen.displayHeight, y)
        return send(epoch = epoch) { it.tap(x, safeY, contact) }
    }

    override fun swipe(x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Int, contact: Int): Boolean {
        val epoch = EmergencyStopBus.captureEpoch()
        if (SwipeGeometry.pullsShade(display.readResolvedGeometryOrFallback().displayHeight, y1, y2)) return false
        return send(durationMs.coerceIn(30, 3000) + 550L, epoch) { it.swipe(x1, y1, x2, y2, durationMs, contact) }
    }

    override fun touchDown(x: Int, y: Int, contact: Int): Boolean {
        val bound = session.get() ?: return false
        bound.holds.add(contact)
        return send { it === bound.remote && it.touchDown(x, y, contact) }.also { if (!it) bound.holds.remove(contact) }
    }

    override fun touchMove(x: Int, y: Int, contact: Int) = send { it.touchMove(x, y, contact) }

    override fun touchUp(contact: Int): Boolean {
        val bound = session.get() ?: return false
        return ipc(bound, false) { it.touchUp(contact) }.also { bound.holds.remove(contact) }
    }

    override fun releaseAll() {
        val bound = session.get() ?: return
        ipc(bound, Unit) { it.releaseAll() }
        bound.holds.clear()
    }
}
