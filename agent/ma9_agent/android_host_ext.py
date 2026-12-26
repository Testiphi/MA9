"""Android Chaquopy helper endpoints for local dashboard WebView, rule hot-update, and 8-channel binding.

Kept separate from ``android_host.py`` so every module stays crisp, well under line caps,
and 100% ``maa``-free for Android Python 3.10 runtime.
"""
from __future__ import annotations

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


def import_local_rule_pack_json(data_root: str | Path, pack_path: str) -> str:
    try:
        st = import_local_override_pack(Path(pack_path), data_root, source_tag="local")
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


def pull_online_rule_pack_json(data_root: str | Path, url: str = "") -> str:
    res = pull_online_override_pack(data_root, url=url or None)
    return json.dumps(res, ensure_ascii=False)


def reset_rule_pack_json(data_root: str | Path) -> str:
    st = reset_override_pack(data_root)
    return json.dumps(
        {"ok": True, "message_zh": "已恢复内置默认规则", "status": st},
        ensure_ascii=False,
    )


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


def bind_bridge_runtime_hooks(
    session: Any,
    bridge_obj: Any,
    task_id: str,
    pilot_task_ids: Sequence[str],
) -> None:
    """Attach optional Chaquopy bridge game-port and input-channel readiness hooks to ``session.context``."""
    ctx = session.context
    if callable(getattr(bridge_obj, "isInputReady", None)):
        ctx.input_ready_fn = lambda: bool(bridge_obj.isInputReady())
    if callable(getattr(bridge_obj, "getSuspendedMillis", None)):
        ctx.suspended_seconds_fn = lambda: max(0.0, float(bridge_obj.getSuspendedMillis()) / 1000.0)
    if (
        task_id in pilot_task_ids
        and all(
            callable(getattr(bridge_obj, name, None))
            for name in ("inspectCurrentGame", "closeCurrentGame", "reopenSameGame")
        )
    ):
        ctx.daily_game_port = SimpleNamespace(
            inspect=lambda: str(bridge_obj.inspectCurrentGame()),
            close=lambda: bool(bridge_obj.closeCurrentGame()),
            reopen=lambda: bool(bridge_obj.reopenSameGame()),
        )
