"""Single-purpose, cancellable inventory scan on the existing Android input port."""
from ma9_agent.android_host import AndroidHostSession, AndroidTaskResult
from ma9_credits import create_session


def run_scan(bundle, data, channel_package, bridge):
    from ma9_agent.engine.garage_scan import run_android_garage_scan

    task = "garage_scan"
    host = create_session(AndroidHostSession, bundle, data, task, bridge)
    count, complete = 0, False

    def progress(confirmed_count, total_hint, complete_flag):
        nonlocal count, complete
        count = max(0, int(confirmed_count))
        complete = complete_flag is True
        bridge.onGarageProgress(count)

    try:
        if bridge.waitIfPausedOrStopping():
            return AndroidTaskResult(False, task, "stopped", "已停止扫描").to_json()
        if host._probe_live_account_conflict():
            return AndroidTaskResult(False, task, "safety_stopped", "检测到账号冲突").to_json()
        result = run_android_garage_scan(
            host, channel_package=channel_package, max_seconds=110.0,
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
        return AndroidTaskResult(ok, task, status, summary, report={
            "scanned_count": count, "whole_inventory_complete": complete,
        }).to_json()
    finally:
        host.port.interrupt_contacts()
        bridge.setOverlayStealth(False)
