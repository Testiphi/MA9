"""Android launcher discovery. A package identifies a client, never a player."""
from __future__ import annotations

import re
import time

from .mp_control import stopping


# Package and launcher class must both match. Tap, Jiuyou, Tencent, 4399 and
# Bilibili use distinct application IDs or splash launchers in mainland builds;
# international packages (GloftA9HM / GloftA9SS / GloftAKAS) are intentionally excluded.
CLIENTS = {
    "华为": ("com.aligames.kuang.kybc.huawei", ".MainActivity"),
    "九游": ("com.aligames.kuang.kybc.aligamet", "com.aligames.kuang.kybc.aligames.MainActivity"),
    "OPPO": ("com.aligames.kuang.kybc.nearme.gamecenter", ".MainActivity"),
    "TapTap": ("com.aligames.kuang.kybd", "com.aligames.kuang.kybc.tap.MainActivity"),
    "小米": ("com.aligames.kuang.kybc.mi", ".MainActivity"),
    "Vivo": ("com.aligames.kuang.kybc.vivo", ".MainActivity"),
    "九游官包": ("com.aligames.kuang.kybc.aligames", ".MainActivity"),
    "应用宝": ("com.tencent.tmgp.aligames.kybc", ".MainActivity"),
    "4399": ("com.aligames.kuang.kybc.m4399", ".CustomSplashActivity"),
    "TapTap官包": ("com.aligames.kuang.kybc.tap", ".MainActivity"),
    "B服官包": ("com.aligames.kuang.kybc.bilibili", ".MainActivity"),
    "B服共存": ("com.aligames.kuang.kybc.bilibilj", "com.aligames.kuang.kybc.bilibili.MainActivity"),
}
FOREGROUND_ACTIVITIES = {
    "com.aligames.kuang.kybc.m4399": (".CustomSplashActivity", ".MainActivity"),
}
CHANNEL_BY_PACKAGE = {pkg: name for name, (pkg, _) in CLIENTS.items()}
# The host port inspects its own foreground game across all 12 verified mainland packages.
_HOST_GAMES = dict(CHANNEL_BY_PACKAGE)
FOCUS = "dumpsys activity activities | grep -E 'topResumedActivity=|mResumedActivity[:=]' | head -n 1"
HOME = "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"
LAUNCH = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
_SAFE_WAKE_HOSTS = ("com.ma9.host/", "com.ma9.host.debug/")


def _is_safe_wake_surface(current, home):
    return bool(current and (current == home or current.startswith(_SAFE_WAKE_HOSTS)))


def component(package, activity):
    return package + "/" + (package + activity if activity.startswith(".") else activity)


def foreground_components(package, activity):
    acts = FOREGROUND_ACTIVITIES.get(package, (activity,))
    return frozenset(component(package, act) for act in acts)


def _resolved(text):
    found = re.findall(r"(?m)^([\w.]+)/([\w.$]+)\s*$", text.strip())
    return component(*found[0]) if len(found) == 1 else None


def _foreground(text):
    match = re.search(r"\bu0 ([\w.]+)/([\w.$]+)\s", text)
    return component(*match.groups()) if match else None


def _bind_shell(controller):
    # The v5.13 wrapper exposes post_shell but omits both ctypes prototypes.
    # Match deps/include/MaaFramework/Instance/MaaController.h on 64-bit Windows.
    try:
        from maa.controller import Controller, Library
    except ImportError:
        return
    if not isinstance(controller, Controller):
        return
    import ctypes
    from maa.define import MaaControllerHandle, MaaCtrlId, MaaStringBufferHandle, MaaBool
    lib = Library.framework()
    if not lib.MaaControllerPostShell.argtypes:
        lib.MaaControllerPostShell.restype = MaaCtrlId
        lib.MaaControllerPostShell.argtypes = [MaaControllerHandle, ctypes.c_char_p, ctypes.c_int64]
    if not lib.MaaControllerGetShellOutput.argtypes:
        lib.MaaControllerGetShellOutput.restype = MaaBool
        lib.MaaControllerGetShellOutput.argtypes = [MaaControllerHandle, MaaStringBufferHandle]


def selected_channel(context, requested):
    """An explicit resource selects the client. The default preserves the saved task choice."""
    get_node = getattr(context, "get_node_data", None)
    if not callable(get_node) or requested == "仅检测":
        return requested
    node = get_node("国服_资源渠道")
    if not node:
        return requested
    fields = node.get("attach") if isinstance(node, dict) else None
    channel = fields.get("channel") if isinstance(fields, dict) else None
    if channel == "自动":
        return requested
    if not isinstance(channel, str) or channel not in CLIENTS:
        raise ValueError("资源中的游戏渠道无效，请重新选择资源")
    return channel


def _wait_job(job, check):
    deadline = time.monotonic() + 5
    while not job.done:
        check()
        if time.monotonic() >= deadline:
            raise TimeoutError
        time.sleep(.04)
    check()
    if not job.succeeded:
        raise RuntimeError
    return job


def _shell(context, command, check):
    check()
    job = context.tasker.controller.post_shell(command, timeout=3500)
    return _wait_job(job, check).get()


_COEXIST_CHANNEL_FALLBACKS = (
    ("九游", "九游官包"),
    ("TapTap", "TapTap官包"),
    ("B服官包", "B服共存"),
    ("B服共存", "B服官包"),
)


def _discover_installed_clients(shell):
    """Return ``(installed, allowed_fg, bad_channel_name)`` across registered mainland packages."""
    known_pkgs = {pkg for pkg, _ in CLIENTS.values()}
    packages = {
        s.strip()[8:]
        for s in shell("pm list packages aligames").splitlines()
        if s.strip().startswith("package:")
    } & known_pkgs
    installed = {}
    allowed_fg = {}
    for name, (package, activity) in CLIENTS.items():
        if package in packages:
            expected = component(package, activity)
            if _resolved(shell(f"cmd package resolve-activity --brief {LAUNCH} -p {package}")) != expected:
                return installed, allowed_fg, name
            installed[name] = expected
            allowed_fg[name] = foreground_components(package, activity)
    return installed, allowed_fg, None


def _resolve_coexist_channel(requested, installed):
    for primary, alt in _COEXIST_CHANNEL_FALLBACKS:
        if requested == primary and primary not in installed and alt in installed:
            return alt
    return requested


def wake(context, requested="自动", *, inspect_only=False, checkpoint=None):
    """Only launch from the Android home screen. Never switch apps or log in."""
    result = {"status": "unverified", "installed": [], "start_requested": False}

    def finish(status, message):
        return dict(result, status=status, message=message)

    def check():
        if stopping(context):
            raise InterruptedError
        if checkpoint:
            checkpoint()

    def shell(command):
        return _shell(context, command, check)

    try:
        check()
        port = getattr(context, "daily_game_port", None)
        if port is not None and inspect_only:
            name = _HOST_GAMES.get(port.inspect())
            check()
            if not name:
                return finish("unverified", "未核实同服前台")
            result.update(foreground=name, installed=[name], huawei_overlay=False)
            return finish("inspected", "已核对当前游戏")
        if not inspect_only and requested != "自动" and requested not in CLIENTS:
            return finish("invalid", "请选择已支持的游戏渠道")
        _bind_shell(context.tasker.controller)
        installed, allowed_fg, bad_name = _discover_installed_clients(shell)
        result["installed"].extend(installed.keys())
        if bad_name is not None:
            return finish("launcher_changed", f"{bad_name}端入口无法确认，请手动核对版本")
        requested = _resolve_coexist_channel(requested, installed)

        def foreground():
            current = _foreground(shell(FOCUS))
            if "华为" in installed and current and current.startswith("com.huawei.hwid/"):
                from .huawei_overlay import TASK_QUERY, huawei_task
                if huawei_task(shell(TASK_QUERY)):
                    result["huawei_overlay"] = True
                    return installed["华为"]
            return current

        current = foreground()
        active = next((k for k, comps in allowed_fg.items() if current in comps), None)
        result["foreground"] = active
        if inspect_only:
            return finish("inspected", "已核对客户端，未启动游戏")
        if not installed or (requested != "自动" and requested not in installed):
            return finish("missing", "未检测到指定客户端，请检查安装情况")
        if active:
            if requested not in ("自动", active):
                return finish("different_client", f"{active}端正在运行，请先手动切换")
            return finish("already_open", f"{active}端已在前台，保留当前页面")
        if requested == "自动" and len(installed) != 1:
            return finish("choose_client", f"检测到多个游戏包（{'、'.join(installed)}），请在顶部「资源」选择渠道后重试。")
        name = next(iter(installed)) if requested == "自动" else requested
        home = _resolved(shell(HOME))
        if not home or not _is_safe_wake_surface(current, home) or not _is_safe_wake_surface(_foreground(shell(FOCUS)), home):
            return finish("not_home", "请先回到安卓桌面，当前应用未被切换")
        result["start_requested"] = True
        output = shell(f"am start {LAUNCH} -n {installed[name]}")
        if "Error" in output or "Exception" in output:
            return finish("launch_error", "系统拒绝启动，请手动打开游戏")
        for _ in range(20):
            if foreground() in allowed_fg[name]:
                result["foreground"] = name
                return finish("launched", f"{name}端已启动，登录或更新请手动处理")
            for _ in range(5):
                check()
                time.sleep(.05)
        return finish("not_confirmed", "未确认游戏进入前台，请检查登录或更新提示")
    except InterruptedError:
        return finish("stopped", "已停止")
    except (RuntimeError, OSError, AttributeError, TypeError, ValueError, ImportError):
        return finish("probe_failed", "无法核对安卓客户端，请检查 ADB 连接")


def restart_current(context, *, confirm, checkpoint):
    """One caller-authorized restart. No switching clients or opening another app."""
    def check():
        if stopping(context):
            raise InterruptedError
        checkpoint()

    try:
        check()
        port = getattr(context, "daily_game_port", None)
        if port is not None:
            # No shell fallback, permission request or generic launch on Android.
            # The service binds package, user, caller, installation and launcher
            # and consumes the close/open pair once, including failed requests.
            from .mp_control import wait_or_stop
            package = port.inspect()
            name = _HOST_GAMES.get(package)
            if not name or selected_channel(context, "自动") not in ("自动", name):
                return None
            check()
            if confirm() is not True:
                return None
            check()
            if port.close() is not True:
                return None
            wait_or_stop(context, 2.)
            check()
            if port.reopen() is not True:
                return None
            for _ in range(12):
                wait_or_stop(context, .5)
                check()
                current = port.inspect()
                if current:
                    return name if current == package else None
            return None
        info = wake(context, inspect_only=True, checkpoint=check)
        name = info.get("foreground")
        if (info["status"] != "inspected" or info.get("huawei_overlay")
                or name not in CLIENTS or name not in info["installed"]
                or selected_channel(context, "自动") not in ("自动", name)):
            return None
        package, activity = CLIENTS[name]
        expected = component(package, activity)
        allowed = foreground_components(package, activity)
        home = _resolved(_shell(context, HOME, check))
        if not home or home in allowed or confirm() is not True:
            return None
        if _foreground(_shell(context, FOCUS, check)) not in allowed:
            return None
        check()
        _wait_job(context.tasker.controller.post_stop_app(package), check)
        for _ in range(12):
            current = _foreground(_shell(context, FOCUS, check))
            if _is_safe_wake_surface(current, home):
                # wake re-resolves the exact launcher and checks home/own-host twice.
                launched = wake(context, name, checkpoint=check)
                if launched["status"] == "launched" and launched.get("foreground") == name:
                    return name
                return None
            if current and current not in allowed:
                return None
            for _ in range(4):
                check()
                time.sleep(.05)
    except (OSError, AttributeError, TypeError, ValueError, RuntimeError, ImportError):
        # Preserve a task/local Stop even if it interrupted a controller job.
        checkpoint()
    return None
