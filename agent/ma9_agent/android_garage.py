"""One bound Android channel per inventory scan."""


def scan_task(host, options, result_cls):
    from .engine.garage_scan import run_android_garage_scan

    task = "garage_scan"
    bridge = host.garage_bridge
    channel_package = options.get("channel_package")
    if (not isinstance(channel_package, str) or "." not in channel_package
            or channel_package != options.get("target_package")
            or options.keys() - {"channel_package", "target_package"}):
        raise ValueError("车库扫描渠道未确认")
    host.context.channel_package = channel_package
    count, complete = 0, False

    def progress(confirmed_count, total_hint, complete_flag):
        nonlocal count, complete
        count = max(0, int(confirmed_count))
        complete = complete_flag is True
        bridge.onGarageProgress(count)

    try:
        if bridge.waitIfPausedOrStopping():
            return result_cls(False, task, "stopped", "已停止扫描")
        bridge.setOverlayStealth(True)
        if host._probe_live_account_conflict():
            return result_cls(False, task, "safety_stopped", "检测到账号冲突")
        result = run_android_garage_scan(
            host, channel_package=channel_package, max_seconds=240.0,
            on_progress=progress, should_stop=bridge.isStopping,
        )
        stopped = bool(bridge.isStopping())
        report = result if isinstance(result, dict) else {}
        count = int(report.get("scanned_count", count))
        complete = report.get("whole_inventory_complete", complete) is True and not stopped
        summary = f"已建档 {count} 辆" + ("" if complete else "（未扫全）")
        if report.get("filter_restore_pending"):
            summary += "，请手动恢复车库筛选"
        ok = not stopped and report.get("status") in {"complete", "partial", "timeout"}
        status = "stopped" if stopped else "completed" if ok else "safety_stopped"
        return result_cls(ok, task, status, summary, report={
            **report, "scanned_count": count, "whole_inventory_complete": complete,
        })
    finally:
        bridge.setOverlayStealth(False)
