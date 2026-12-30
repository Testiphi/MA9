"""Android Chaquopy endpoints for the dashboard, rule updates, recording and channel binding."""
from __future__ import annotations

from collections import OrderedDict
from itertools import count
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any, Sequence

from .engine.dashboard_data import build_dashboard_snapshot
from .engine.resource_updater import (
    import_local_override_pack,
    pull_online_override_pack,
    reset_override_pack,
    rule_pack_panel_status,
    save_rule_update_url,
)
from .engine import route_share as routes
from .engine.route_share import (KIND_DAILY_LOOT, KIND_STRATEGY_V2, export_current_route_share,
                                 reset_route_overrides, route_override_status)
from .resource_pack import import_route_share, refresh_route_overrides
from .game_client import CHANNEL_BY_PACKAGE, CLIENTS
from .status_server import latest_snapshot, start_server
from .webhook_notifier import (
    DEFAULT_EVENTS,
    WEBHOOK_CONFIG_REL,
    WebhookConfig,
    detect_provider,
    format_hangup_digest,
    send_hangup_notification,
)

GAME_CHANNEL_CONFIG_REL = "config/game_channel.json"

_SERVER_LOCK = threading.Lock()
_ACTIVE_SERVER: Any = None
_ACTIVE_PORT: int = 0
_ACTIVE_ROOTS: tuple[str, str] | None = None


def _read_channel_cfg(data_root: Path) -> dict[str, Any]:
    path = data_root / GAME_CHANNEL_CONFIG_REL
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_channel_cfg(data_root: Path, doc: dict[str, Any]) -> None:
    path = data_root / GAME_CHANNEL_CONFIG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".game_channel_{os.getpid()}.tmp"
    try:
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def ensure_local_dashboard_server_json(
    bundle_root: str | Path,
    data_root: str | Path,
    port: int = 18391,
) -> str:
    """Start (or reuse) the read-only loopback dashboard server for Android LocalDashboardWebView."""
    global _ACTIVE_SERVER, _ACTIVE_PORT, _ACTIVE_ROOTS
    b_root = Path(bundle_root).resolve()
    d_root = Path(data_root).resolve()
    d_root.mkdir(parents=True, exist_ok=True)
    key = (str(b_root), str(d_root))

    with _SERVER_LOCK:
        if _ACTIVE_SERVER is not None and _ACTIVE_ROOTS == key and _ACTIVE_PORT > 0:
            return json.dumps(
                {"ok": True, "port": _ACTIVE_PORT, "url": f"http://127.0.0.1:{_ACTIVE_PORT}/"},
                ensure_ascii=False,
            )
        if _ACTIVE_SERVER is not None:
            try:
                _ACTIVE_SERVER.shutdown()
                _ACTIVE_SERVER.server_close()
            except Exception:
                pass
            _ACTIVE_SERVER = None
            _ACTIVE_PORT = 0

        def snap_fn() -> dict[str, Any]:
            return latest_snapshot(d_root / "debug")

        def dash_fn() -> dict[str, Any]:
            return build_dashboard_snapshot(d_root, bundle_root=b_root)

        srv = None
        for candidate_port in (int(port), 0):
            try:
                srv = start_server(
                    {"enabled": True, "host": "127.0.0.1", "port": candidate_port},
                    snap_fn,
                    dashboard=dash_fn,
                )
                if srv is not None:
                    break
            except OSError:
                srv = None
        if srv is None:
            return json.dumps({"ok": False, "port": 0, "url": ""}, ensure_ascii=False)
        _ACTIVE_SERVER = srv
        _ACTIVE_PORT = int(srv.server_port)
        _ACTIVE_ROOTS = key
        return json.dumps(
            {"ok": True, "port": _ACTIVE_PORT, "url": f"http://127.0.0.1:{_ACTIVE_PORT}/"},
            ensure_ascii=False,
        )


def sync_detected_channels_json(data_root: str | Path, installed_packages_json: str) -> str:
    """Filter installed package names against the 8-channel (9-package) mainland whitelist and persist."""
    root = Path(data_root).resolve()
    raw_list = json.loads(installed_packages_json) if installed_packages_json else []
    pkg_set = {str(p).strip() for p in raw_list if isinstance(p, str)}
    installed: list[dict[str, str]] = []
    for channel_name, (pkg, _) in CLIENTS.items():
        if pkg in pkg_set:
            installed.append({"channel": channel_name, "package": pkg})

    cfg = _read_channel_cfg(root)
    prev_pkg = str(cfg.get("selected_package") or "")
    valid_pkgs = {item["package"] for item in installed}
    if prev_pkg in valid_pkgs:
        sel_pkg = prev_pkg
    elif len(installed) == 1:
        sel_pkg = installed[0]["package"]
    else:
        sel_pkg = ""
    sel_channel = CHANNEL_BY_PACKAGE.get(sel_pkg, "自动" if installed else "")
    out = {
        "installed": installed,
        "selected_package": sel_pkg,
        "selected_channel": sel_channel,
    }
    _write_channel_cfg(root, out)
    return json.dumps(out, ensure_ascii=False)


def select_target_channel_json(data_root: str | Path, selected_package: str) -> str:
    """Persist user's manual channel package selection when multiple mainland clients coexist."""
    root = Path(data_root).resolve()
    pkg = str(selected_package or "").strip()
    if pkg and pkg not in CHANNEL_BY_PACKAGE:
        return json.dumps({"ok": False, "message_zh": "不支持的渠道包"}, ensure_ascii=False)
    cfg = _read_channel_cfg(root)
    cfg["selected_package"] = pkg
    cfg["selected_channel"] = CHANNEL_BY_PACKAGE.get(pkg, "自动")
    _write_channel_cfg(root, cfg)
    return json.dumps({"ok": True, **cfg}, ensure_ascii=False)


def get_rule_pack_panel_json(data_root: str | Path) -> str:
    return json.dumps(rule_pack_panel_status(data_root), ensure_ascii=False)


def save_rule_mirror_url_json(data_root: str | Path, url: str) -> str:
    try:
        st = save_rule_update_url(data_root, url)
        return json.dumps({"ok": True, "message_zh": "已保存更新源", "status": st}, ensure_ascii=False)
    except ValueError as exc:
        return json.dumps(
            {"ok": False, "message_zh": str(exc), "status": rule_pack_panel_status(data_root)},
            ensure_ascii=False,
        )


def import_local_rule_pack_json(
    data_root: str | Path, pack_path: str, app_version: str | None = None
) -> str:
    try:
        st = import_local_override_pack(Path(pack_path), data_root, source_tag="local", app_version=app_version)
        return json.dumps(
            {
                "ok": True,
                "message_zh": f"已导入规则包 {st['pack_version']}（{st['file_count']} 项）",
                "status": st,
            },
            ensure_ascii=False,
        )
    except Exception as exc:
        msg = str(exc) if isinstance(exc, ValueError) else "规则包校验未通过，已保持原规则"
        return json.dumps(
            {"ok": False, "message_zh": msg[:48], "status": rule_pack_panel_status(data_root)},
            ensure_ascii=False,
        )


def pull_online_rule_pack_json(
    data_root: str | Path, url: str = "", app_version: str | None = None,
    bundle_root: str | Path | None = None,
) -> str:
    res = pull_online_override_pack(data_root, url=url or None, bundle_root=bundle_root, app_version=app_version)
    return json.dumps(res, ensure_ascii=False)


def reset_rule_pack_json(data_root: str | Path) -> str:
    st = reset_override_pack(data_root)
    return json.dumps(
        {"ok": True, "message_zh": "已恢复内置默认规则", "status": st},
        ensure_ascii=False,
    )


def _summarize_route_share_status(data_root: Path) -> dict[str, Any]:
    st = route_override_status(data_root)
    ov = st["override"]
    routes = st["imported_routes"]
    active = bool(ov.get("active"))
    valid = bool(ov.get("valid", True))
    file_count = int(ov.get("file_count") or 0)
    pack_version = str(ov.get("pack_version") or "builtin")
    strategy_tracks = sum(1 for r in routes if r.get("kind") == KIND_STRATEGY_V2)
    loot_routes = sum(1 for r in routes if r.get("kind") == KIND_DAILY_LOOT)
    recent_tracks = [
        f"{r.get('city', '')} · {r.get('track', '')}".strip(" ·")
        for r in routes[-3:]
        if r.get("city") or r.get("track")
    ]
    if not valid:
        status_zh = "路线文件校验异常，已按规则包和内置路线顺序回退"
    elif strategy_tracks > 0 or loot_routes > 0:
        parts: list[str] = []
        if strategy_tracks > 0:
            parts.append(f"覆写赛道 {strategy_tracks} 条")
        if loot_routes > 0:
            parts.append(f"战利品路线 {loot_routes} 条")
        status_zh = "已生效：" + " · ".join(parts)
    elif active:
        status_zh = f"已启用导入路线（{pack_version}，{file_count} 项）"
    elif rule_pack_panel_status(data_root).get("active"):
        status_zh = "当前使用外置规则包，暂无单独导入路线"
    else:
        status_zh = "当前使用内置默认路线（未覆写赛道 / 战利品）"
    return {
        "active": active,
        "valid": valid,
        "pack_version": pack_version,
        "file_count": file_count,
        "strategy_tracks": strategy_tracks,
        "loot_routes": loot_routes,
        "total_routes": len(routes),
        "recent_tracks": recent_tracks,
        "status_zh": status_zh,
    }


def _friendly_route_error_zh(exc: Exception) -> str:
    low = str(exc or "").lower()
    if "empty" in low or "prefix" in low:
        return "未识别到有效路线码，请确认以 MA9R1: 开头"
    if "exceeds" in low or "max length" in low:
        return "路线码内容超长，已拒绝导入"
    if any(k in low for k in ("checksum", "corrupted", "base64", "trailing", "framing", "header", "size")):
        return "路线码不完整或已损坏，请重新完整复制"
    if "variant" in low:
        return "该战利品分支缺少基础路线，无法单独导入"
    if "existing overrides invalid" in low:
        return "当前外置规则状态异常，请先点「还原默认路线」"
    return "路线码校验未通过，已保持原路线不变"


def get_route_share_status_json(data_root: str | Path) -> str:
    root = Path(data_root).resolve()
    return json.dumps({"ok": True, **_summarize_route_share_status(root)}, ensure_ascii=False)


def import_route_share_code_json(
    bundle_root: str | Path,
    data_root: str | Path,
    code: str,
) -> str:
    b_root = Path(bundle_root).resolve()
    d_root = Path(data_root).resolve()
    raw = str(code or "").strip()
    if not raw:
        return json.dumps(
            {
                "ok": False,
                "message_zh": "剪贴板为空，请先复制 MA9R1: 开头的路线码",
                "status": _summarize_route_share_status(d_root),
            },
            ensure_ascii=False,
        )
    try:
        res = import_route_share(raw, b_root, d_root)
        kind_label = "战利品路线" if res.get("kind") == KIND_DAILY_LOOT else "赛道策略"
        track_label = f"{res.get('city', '')} · {res.get('track', '')}".strip(" ·")
        msg = f"已导入{kind_label}：{track_label}（{int(res.get('action_count') or 0)} 步）"
        return json.dumps(
            {
                "ok": True,
                "message_zh": msg,
                "imported": {
                    "kind": res.get("kind"),
                    "city": res.get("city"),
                    "track": res.get("track"),
                    "action_count": res.get("action_count"),
                },
                "status": _summarize_route_share_status(d_root),
            },
            ensure_ascii=False,
        )
    except Exception as exc:
        return json.dumps(
            {
                "ok": False,
                "message_zh": _friendly_route_error_zh(exc),
                "status": _summarize_route_share_status(d_root),
            },
            ensure_ascii=False,
        )


def export_current_route_share_json(bundle_root: str | Path, data_root: str | Path) -> str:
    """Return just the code and a short display name to the foreground copy action."""
    try:
        result = export_current_route_share(bundle_root, data_root)
        return json.dumps(dict(ok=True, code=result["code"], title=result["track"]), ensure_ascii=False)
    except Exception:
        return json.dumps(dict(ok=False, message_zh="暂无可复制的路线，请先导入有效路线码"), ensure_ascii=False)


def _route_json(fn, *args):
    try:
        result = fn(*args)
        if isinstance(result, list):
            result = dict(ok=True, routes=result, count=len(result))
        elif isinstance(result, str):
            result = dict(ok=True, code=result, share_code=result)
        return json.dumps(result, ensure_ascii=False)
    except Exception as exc:
        return json.dumps(dict(ok=False, message_zh=_friendly_route_error_zh(exc)), ensure_ascii=False)


def list_route_overrides_json(data_root):
    return _route_json(routes.list_route_overrides, data_root)


def export_route_override_json(data_root, track_key):
    return _route_json(routes.export_route_override, data_root, track_key)


def remove_route_override_json(bundle_root, data_root, track_key):
    return _route_json(routes.remove_route_override, bundle_root, data_root, track_key)


def nudge_route_override_progress_json(bundle_root, data_root, track_key, delta):
    return _route_json(routes.nudge_route_override_progress, bundle_root, data_root, track_key, delta)


def start_human_route_companion(bundle_root, data_root, city="", track="", on_progress=None, read_lines=None):
    from .engine.human_route_companion import HumanRouteCompanion
    return HumanRouteCompanion(bundle_root, data_root, city=city, track=track,
                               on_progress=on_progress, read_lines=read_lines)


# The legacy JVM recorder only echoes (progress, action, duration_ms). For an instantaneous
# tap its unused duration slot carries a process-local reference, bounded to the JVM limit.
_TAP_IDS = count()
_TAP_LOCK = threading.Lock()
_TAPS = OrderedDict()


def _legacy_tap(track, progress, target):
    with _TAP_LOCK:
        key = 1 + next(_TAP_IDS) % 15_000
        _TAPS[key] = (track, progress, target)
        if len(_TAPS) > 400:  # Two full recordings, including an asynchronous export.
            _TAPS.popitem(last=False)
        return key


def _restore_taps(track, events):
    with _TAP_LOCK:
        for row in events:
            if (not isinstance(row, dict) or row.get("action") != "tap" or "target" in row
                    or row.get("source", "algo_recorded") != "algo_recorded"):
                continue
            key = row.get("duration_ms")
            tap = _TAPS.get(key) if type(key) is int else None
            if tap and tap[:2] == (track, row.get("progress")):
                row.update(target=tap[2], duration_ms=0)


def encode_recorded_route_share_json(
    city: str,
    track: str,
    events_json: str,
    kind: str = "strategy_v2",
    event_id: int = 0,
    title: str = "",
    notes: str = "",
    car_tag: str = "", lap_time_ms: int = 0, display_name: str = "",
    bundle_root=None, data_root=None, apply_override: bool = False,
) -> str:
    """Convert lightweight in-app recorded action events JSON into a verified ``MA9R1:`` share code."""
    from .engine.route_recorder import record_to_daily_loot_share, record_to_strategy_v2_share

    try:
        events = json.loads(str(events_json or "[]"))
        if not isinstance(events, list):
            raise ValueError("events_json must be a JSON array")
        _restore_taps((city, track), events)
        meta = dict(title=title, car_tag=car_tag, lap_time_ms=lap_time_ms, display_name=display_name)
        if kind == KIND_DAILY_LOOT:
            res = record_to_daily_loot_share(city, track, int(event_id), events, **meta)
        elif kind == KIND_STRATEGY_V2:
            res = record_to_strategy_v2_share(city, track, events, notes=notes, **meta)
        else:
            raise ValueError("unknown route kind")
        res["message_zh"] = f"已生成路线码（{res['action_count']} 步），可复制或导入使用"
        if apply_override is True:
            if not bundle_root or not data_root:
                raise ValueError("missing resource roots")
            res["applied"] = import_route_share(res["code"], bundle_root, data_root)["ok"]
            res["message_zh"] = "已生成路线码并应用到本地"
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        return json.dumps(
            {"ok": False, "message_zh": f"路线录制转换失败：{type(exc).__name__}"},
            ensure_ascii=False,
        )


def reset_route_share_json(data_root: str | Path) -> str:
    d_root = Path(data_root).resolve()
    reset_route_overrides(d_root)
    return json.dumps(
        {
            "ok": True,
            "message_zh": "已清除单独导入的路线",
            "status": _summarize_route_share_status(d_root),
        },
        ensure_ascii=False,
    )


def experience_mode(data_root: str | Path, requested: str = "") -> str:
    """Read or atomically change the local consent file. The UI never supplies a URL."""
    from .engine.telemetry_channel import configure, settings
    return (configure(data_root, requested) if requested else settings(data_root))["mode"]


def get_webhook_config_json(data_root: str | Path) -> str:
    cfg = WebhookConfig.load(Path(data_root))
    return json.dumps(
        {
            "enabled": cfg.enabled,
            "provider": cfg.provider,
            "url": cfg.url,
            "secret": cfg.secret,
            "interval_minutes": cfg.interval_minutes,
            "events": list(cfg.events),
        },
        ensure_ascii=False,
    )


def save_webhook_config_json(data_root: str | Path, payload_json: str) -> str:
    raw = json.loads(payload_json) if isinstance(payload_json, str) else dict(payload_json)
    url = str(raw.get("url", "")).strip()
    provider = str(raw.get("provider", "auto")).strip() or "auto"
    secret = str(raw.get("secret", "")).strip()
    enabled = bool(raw.get("enabled", bool(url)))
    try:
        interval = max(0, min(720, int(raw.get("interval_minutes", 60))))
    except (TypeError, ValueError):
        interval = 60
    events = raw.get("events")
    if not isinstance(events, list) or not events:
        events = list(DEFAULT_EVENTS)
    doc = {
        "enabled": enabled,
        "provider": provider,
        "url": url,
        "secret": secret,
        "interval_minutes": interval,
        "events": [str(e) for e in events],
    }
    target = Path(data_root) / WEBHOOK_CONFIG_REL
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    detected = detect_provider(url, provider) if url else provider
    return json.dumps({"ok": True, "provider": detected, "enabled": enabled}, ensure_ascii=False)


def notify_safety_stop_json(data_root: str | Path, reason: str, task_label: str = "") -> str:
    root = Path(data_root)
    cfg = WebhookConfig.load(root)
    if not cfg.enabled or not cfg.url:
        return json.dumps({"ok": False, "sent": False, "reason": "disabled"}, ensure_ascii=False)
    is_low_bat = str(reason or "").startswith("低电量保护")
    headline = "MA9 低电量自动安全停机" if is_low_bat else "MA9 安全停机提醒"
    extra = f"当前任务：{task_label}\n停机原因：{reason}".strip()
    digest = format_hangup_digest(root, headline=headline) + "\n" + extra
    ok, status = send_hangup_notification(
        root,
        headline,
        digest,
        event_kind="safety_stop",
        config=cfg,
        force=True,
    )
    return json.dumps({"ok": ok, "sent": ok, "reason": status}, ensure_ascii=False)


def cycle_rating_result(result):
    """A zero-start guard can retire a series. Never convert an unsettled start or a different veto."""
    report = getattr(result, "report", None) or {}
    if (result.status != "safety_stopped" or getattr(result, "task_id", None) != "multiplayer"
            or report.get("event") not in ("classic", "trial") or report.get("mode") != "race"
            or report.get("race_in_flight") is not False or report.get("starts_sent") != 0
            or any(report.get(k) for k in ("suspected_start", "start_attempted", "start_sent", "rounds_settled"))
            or (report.get("stats") or {}).get("start_operations", 0) != 0):
        return result
    if (result.stop_reason in ("rating_loss", "rating_guard", "guarded")
            or report.get("terminal") == "guarded" and result.stop_reason == "stopped_target_reached"):
        from dataclasses import replace
        return replace(result, ok=True, status="skipped", summary="已触发保分保护，本次跳过该系列赛",
                       report=dict(report, phase="rating_guard"))
    return result


def bind_bridge_runtime_hooks(
    session: Any,
    bridge_obj: Any,
    task_id: str,
    pilot_task_ids: Sequence[str],
) -> None:
    """Attach optional foreground inspection and input readiness hooks to the Android context."""
    if getattr(session, "storage", None) is not None:
        refresh_route_overrides(session.storage.bundle_root, session.storage.data_root)
    ctx = session.context
    if callable(getattr(bridge_obj, "isInputReady", None)):
        ctx.input_ready_fn = lambda: bool(bridge_obj.isInputReady())
    if callable(getattr(bridge_obj, "getSuspendedMillis", None)):
        ctx.suspended_seconds_fn = lambda: max(0.0, float(bridge_obj.getSuspendedMillis()) / 1000.0)
    notify = getattr(bridge_obj, "onRaceInFlight", None)
    recorder = getattr(bridge_obj, "onRaceStart", None)
    race_track = None
    if callable(notify):
        active = False

        def race_state(value):
            nonlocal active
            if active != value:
                try:
                    notify(value)
                    active = value
                except Exception:
                    pass  # A missing overlay must never interrupt the driver or its receipt.

        ctx.race_in_flight = race_state
    if callable(recorder) or callable(notify):
        def start(city, track):
            nonlocal race_track
            race_track = (str(city), str(track))
            if callable(notify):
                race_state(True)
            if callable(recorder):
                recorder(str(city), str(track))

        ctx.race_recorder_start = start
    if callable(getattr(bridge_obj, "onRaceAction", None)):
        def record_action(progress, action, duration_ms=0, target=None):
            if not action:
                return
            args = int(progress), str(action), int(duration_ms)
            if action != "tap":
                bridge_obj.onRaceAction(*args)
            elif target is not None:
                try:
                    bridge_obj.onRaceAction(*args, *target)
                except TypeError:
                    if race_track:
                        key = _legacy_tap(race_track, args[0], tuple(target))
                        bridge_obj.onRaceAction(args[0], "tap", key)

        ctx.race_recorder_action = record_action
    if task_id in pilot_task_ids and callable(getattr(bridge_obj, "inspectCurrentGame", None)):
        ctx.daily_game_port = SimpleNamespace(inspect=lambda: str(bridge_obj.inspectCurrentGame()))


def get_stats_history_json(data_root: str | Path) -> str:
    from .stats_history import get_stats_summary_json
    return get_stats_summary_json(data_root)
