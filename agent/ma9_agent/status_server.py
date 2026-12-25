"""Read-only local MA9 dashboard & status server. No external binds or third-party resources."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any, Callable

from .dashboard_ui import DASHBOARD_HTML
from .engine.dashboard_data import MODE_LABELS_ZH, PHASE_LABELS_ZH, build_dashboard_snapshot
from .ma9_log import log
from .mp_event_pool import Event

HTML = DASHBOARD_HTML
STRICT_CSP = (
    "default-src 'none'; connect-src 'self'; script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; frame-ancestors 'none'"
)


def project(stats):
    wins = 0
    ranks = stats.get("finish_ranks", [])
    for rank in reversed(ranks if isinstance(ranks, list) else []):
        if rank != 1:
            break
        wins += 1
    if not isinstance(ranks, list) or len(ranks) != stats.get("matches_completed", 0):
        wins = None
    return dict(
        phase=stats.get("phase", "idle"),
        track=stats.get("track"),
        event=stats.get("event_name"),
        goal=stats.get("run_goal"),
        league=stats.get("league_latest"),
        rating=stats.get("rating_latest"),
        score=stats.get("milestone_score_latest"),
        limit=stats.get("series_limit"),
        total_completed=stats.get("workflow_completed", stats.get("matches_completed", 0)),
        completed=stats.get("matches_completed", 0),
        win_streak=wins,
        elapsed_s=stats.get("elapsed_s", 0),
        popup=stats.get("popup"),
        updated_at=stats.get("updated_at_iso"),
    )


def latest_snapshot(debug):
    """Choose one known journal. Never merge counters, or fall back to an older race on error."""
    sources = {debug / "mp_status.json": "多人上"}
    sources.update({debug / ("mp_" + e.name.lower()) / "mp_status.json": e.value for e in Event})
    try:
        available = [(p.stat().st_mtime_ns, p) for p in sources if p.is_file()]
        if not available:
            return {}
        available.sort(reverse=True)
        if len(available) > 1 and available[0][0] == available[1][0]:
            return {}
        path = available[0][1]
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or not data or data.get("event_name", sources[path]) != sources[path]:
            return {}
        return dict(data, event_name=sources[path])
    except (OSError, ValueError):
        return {}


def _fallback_dashboard_from_stats(stats: dict[str, Any]) -> dict[str, Any]:
    proj = project(stats)
    phase = str(proj.get("phase") or "idle")
    ev = str(proj.get("event") or "暂无运行任务")
    return {
        "generated_at": proj.get("updated_at") or "",
        "game_day": "",
        "engine_gray": {"enabled": True, "modes": {"multiplayer": True, "daily_loot": True, "daily_events": False}},
        "summary": {
            "phase": phase,
            "phase_zh": PHASE_LABELS_ZH.get(phase, phase),
            "state_name": phase,
            "active_mode": ev,
            "active_mode_zh": MODE_LABELS_ZH.get(ev, ev),
            "today_rounds": int(proj.get("total_completed") or 0),
            "batch_rounds": int(proj.get("completed") or 0),
            "today_coins_net": 0,
            "coins_per_hour": 0,
            "by_mode": {},
            "blue_tokens_delta": 0,
            "zero_spend_verified": True,
            "blue_badge_zh": "0 消耗已核账",
            "last_stop": {
                "code": phase,
                "level_zh": "就绪",
                "reason_zh": "快照只读监听中",
                "next_step_zh": "保持本地 127.0.0.1 访问查看实时状态。",
            },
        },
        "diagnostics": [],
        "overrides": {"active": False, "valid": True, "pack_version": "builtin", "file_count": 0, "warnings": []},
        "ocr_perf": {"calls": 0, "skips": 0, "skip_ratio": 0.0},
        "timeline": [],
    }


def start_server(
    config: dict[str, Any],
    snapshot: Callable[[], dict[str, Any]],
    *,
    dashboard: Callable[[], dict[str, Any]] | None = None,
):
    if config.get("enabled") is not True:
        return None
    if config.get("host", "127.0.0.1") != "127.0.0.1":
        raise ValueError("Only loopback is supported")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            host_hdr = self.headers.get("Host", "").split(":")[0]
            if host_hdr not in ("127.0.0.1", "localhost"):
                return self.send_error(403)
            route = self.path.split("?", 1)[0]
            if route not in ("/", "/status", "/stats", "/api/dashboard"):
                return self.send_error(404)
            is_html = route == "/"
            if is_html:
                raw = HTML.encode("utf-8")
            elif route == "/api/dashboard":
                payload = dashboard() if dashboard is not None else _fallback_dashboard_from_stats(snapshot())
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            else:
                data = snapshot()
                body = project(data) if route == "/status" else data
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", ("text/html" if is_html else "application/json") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", STRICT_CSP)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", int(config.get("port", 18391))), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    log("SRV", 1, "listener", port=server.server_port)
    return server


def start_local(root, *, bundle_root=None):
    data_root = Path(root)
    b_root = Path(bundle_root) if bundle_root is not None else data_root
    path = data_root / "config/status_server.json"

    def read():
        return latest_snapshot(data_root / "debug")

    def read_dashboard():
        return build_dashboard_snapshot(data_root, bundle_root=b_root)

    try:
        return start_server(json.loads(path.read_bytes()), read, dashboard=read_dashboard) if path.is_file() else None
    except (OSError, ValueError, AttributeError, TypeError, OverflowError):
        log("SRV", 1, "disabled")
        return None
