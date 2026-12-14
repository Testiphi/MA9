"""Android launcher discovery. A package identifies a client, never a player."""
from __future__ import annotations

import re
import time

from .mp_control import stopping


# Package and launcher class must both match. Tap and Jiuyou use different
# application IDs and Java namespaces in the observed mainland builds.
CLIENTS = {
    "华为": ("com.aligames.kuang.kybc.huawei", ".MainActivity"),
    "九游": ("com.aligames.kuang.kybc.aligamet", "com.aligames.kuang.kybc.aligames.MainActivity"),
    "OPPO": ("com.aligames.kuang.kybc.nearme.gamecenter", ".MainActivity"),
    "TapTap": ("com.aligames.kuang.kybd", "com.aligames.kuang.kybc.tap.MainActivity"),
    "小米": ("com.aligames.kuang.kybc.mi", ".MainActivity"),
}
FOCUS = "dumpsys activity activities | grep -E 'topResumedActivity=|mResumedActivity[:=]' | head -n 1"
HOME = "cmd package resolve-activity --brief -a android.intent.action.MAIN -c android.intent.category.HOME"
LAUNCH = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"


def component(package, activity):
    return package + "/" + (package + activity if activity.startswith(".") else activity)


def _resolved(text):
    found = re.findall(r"(?m)^([\w.]+)/([\w.$]+)\s*$", text.strip())
    return component(*found[0]) if len(found) == 1 else None


def _foreground(text):
    match = re.search(r"\bu0 ([\w.]+)/([\w.$]+)\s", text)
    return component(*match.groups()) if match else None


def _bind_shell(controller):
    # The v5.13 wrapper exposes post_shell but omits both ctypes prototypes.
    # Match deps/include/MaaFramework/Instance/MaaController.h on 64-bit Windows.
    from maa.controller import Controller, Library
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


def wake(context, requested="自动", *, inspect_only=False):
    """Only launch from the Android home screen. Never switch apps or log in."""
    result = {"status": "unverified", "installed": [], "start_requested": False}

    def finish(status, message):
        return dict(result, status=status, message=message)

    def check():
        if stopping(context):
            raise InterruptedError

    def shell(command):
        check()
        job = context.tasker.controller.post_shell(command, timeout=3500)
        deadline = time.monotonic() + 5
        while not job.done:
            check()
            if time.monotonic() >= deadline:
                raise TimeoutError
            time.sleep(.04)
        check()
        if not job.succeeded:
            raise RuntimeError
        return job.get()

    try:
        check()
        if not inspect_only and requested != "自动" and requested not in CLIENTS:
            return finish("invalid", "请选择已支持的游戏渠道")
        _bind_shell(context.tasker.controller)
        packages = {s.strip()[8:] for s in shell("pm list packages com.aligames.kuang").splitlines()
                    if s.strip().startswith("package:")}
        installed = {}
        for name, (package, activity) in CLIENTS.items():
            if package in packages:
                expected = component(package, activity)
                if _resolved(shell(f"cmd package resolve-activity --brief {LAUNCH} -p {package}")) != expected:
                    return finish("launcher_changed", f"{name}端入口无法确认，请手动核对版本")
                installed[name] = expected
                result["installed"].append(name)
        def foreground():
            current = _foreground(shell(FOCUS))
            if ("华为" in installed and current and current.startswith("com.huawei.hwid/")):
                from .huawei_overlay import TASK_QUERY, huawei_task
                if huawei_task(shell(TASK_QUERY)):
                    result["huawei_overlay"] = True
                    return installed["华为"]
            return current

        current = foreground()
        active = next((k for k, v in installed.items() if v == current), None)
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
            return finish("choose_client", "检测到多个客户端，请选择游戏渠道")
        name = next(iter(installed)) if requested == "自动" else requested
        home = _resolved(shell(HOME))
        if not home or current != home or _foreground(shell(FOCUS)) != home:
            return finish("not_home", "请先回到安卓桌面，当前应用未被切换")
        result["start_requested"] = True
        output = shell(f"am start {LAUNCH} -n {installed[name]}")
        if "Error" in output or "Exception" in output:
            return finish("launch_error", "系统拒绝启动，请手动打开游戏")
        for _ in range(20):
            if foreground() == installed[name]:
                result["foreground"] = name
                return finish("launched", f"{name}端已启动，登录或更新请手动处理")
            for _ in range(5):
                check()
                time.sleep(.05)
        return finish("not_confirmed", "未确认游戏进入前台，请检查登录或更新提示")
    except InterruptedError:
        return finish("stopped", "已停止")
    except (RuntimeError, OSError, AttributeError, TypeError, ValueError):
        return finish("probe_failed", "无法核对安卓客户端，请检查 ADB 连接")
