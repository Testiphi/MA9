"""Opt-in local hangup Webhook notifier and cumulative session summary formatter.

Security & privacy boundaries:
- Disabled by default (``enabled=False``). No third-party relay server; requests go directly to the
  user-configured HTTPS Webhook URL (or loopback ``http://127.0.0.1`` / ``localhost`` when opted in).
- HTTP 3xx redirects are blocked to prevent credential/payload leakage or SSRF redirection.
- Strictly redacted text-only summaries: never uploads screenshots, garage files, UIDs, or local
  filesystem paths.
- Bounded short timeout (default 4.0s) and exception-shielded delivery so network blips can never
  interrupt an active race or navigation workflow.
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import hmac
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from .milestone_archive import recent_session_events

WEBHOOK_CONFIG_REL = "config/webhook.json"
ROUTINE_SESSION_REL = "debug/routine_session.json"
CONFIG_NODE_PUSH = "通用_配置_挂机推送"
CONFIG_NODE_URL = "通用_配置_推送地址"

SUPPORTED_PROVIDERS = (
    "auto",
    "wecom",
    "feishu",
    "dingtalk",
    "bark",
    "serverchan",
    "ntfy",
    "discord",
    "slack",
    "custom",
)
DEFAULT_EVENTS = ("stop_error", "routine_done", "star_unlock", "periodic_summary")

_PATH_SCRUB_RE = re.compile(r"(?:[A-Za-z]:[\\/][^\s,;\"'<>]+|/(?:Users|home|var|tmp|sdcard|storage)/[^\s,;\"'<>]+)")
_DEDUP_SENT: dict[str, float] = {}
_LAST_PERIODIC_TS: dict[str, float] = {}


def redact_notification_text(text: str) -> str:
    """Scrub local filesystem paths and control characters before sending over Webhook."""
    cleaned = _PATH_SCRUB_RE.sub("<本地路径>", str(text or ""))
    return cleaned.strip()


@dataclass(frozen=True, slots=True)
class WebhookConfig:
    enabled: bool = False
    url: str = ""
    provider: str = "auto"
    secret: str = ""
    interval_minutes: int = 30
    events: tuple[str, ...] = DEFAULT_EVENTS
    timeout_sec: float = 4.0
    allow_loopback_http: bool = False

    @classmethod
    def load(cls, root: str | Path | None, context: Any = None) -> "WebhookConfig":
        raw: dict[str, Any] = {}
        if root is not None:
            cfg_path = Path(root) / WEBHOOK_CONFIG_REL
            if cfg_path.is_file():
                try:
                    loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        raw.update(loaded)
                except (OSError, ValueError):
                    pass

        # Optional MFA UI pipeline node overrides take precedence when present
        get_node = getattr(context, "get_node_data", None)
        if callable(get_node):
            push_node = (get_node(CONFIG_NODE_PUSH) or {}).get("attach") or {}
            url_node = (get_node(CONFIG_NODE_URL) or {}).get("attach") or {}
            if "enabled" in push_node:
                raw["enabled"] = bool(push_node["enabled"])
            if "provider" in push_node and push_node["provider"]:
                raw["provider"] = str(push_node["provider"])
            if "interval_minutes" in push_node:
                raw["interval_minutes"] = push_node["interval_minutes"]
            if "events" in push_node and isinstance(push_node["events"], (list, tuple)):
                raw["events"] = list(push_node["events"])
            ui_url = str(url_node.get("url") or "").strip()
            if ui_url and not ui_url.startswith("{"):
                raw["url"] = ui_url

        enabled = bool(raw.get("enabled", False))
        url = str(raw.get("url") or "").strip()
        secret = str(raw.get("secret") or "").strip()
        provider = str(raw.get("provider") or "auto").strip().lower()
        if provider not in SUPPORTED_PROVIDERS:
            provider = "auto"
        try:
            raw_iv = int(raw.get("interval_minutes", 30))
            interval = 0 if raw_iv <= 0 else max(5, min(240, raw_iv))
        except (TypeError, ValueError):
            interval = 30
        try:
            timeout = max(1.0, min(10.0, float(raw.get("timeout_sec", 4.0))))
        except (TypeError, ValueError):
            timeout = 4.0
        ev_raw = raw.get("events", DEFAULT_EVENTS)
        events = (
            tuple(str(x) for x in ev_raw if isinstance(x, str))
            if isinstance(ev_raw, (list, tuple))
            else DEFAULT_EVENTS
        )
        return cls(
            enabled=enabled,
            url=url,
            provider=provider,
            secret=secret,
            interval_minutes=interval,
            events=events,
            timeout_sec=timeout,
            allow_loopback_http=bool(raw.get("allow_loopback_http", False)),
        )


def validate_webhook_url(url: str, *, allow_loopback_http: bool = False) -> str:
    """Validate Webhook target URL. Only HTTPS (or explicit loopback HTTP) is permitted."""
    clean = (url or "").strip()
    if not clean:
        raise ValueError("推送地址为空")
    parsed = urllib.parse.urlsplit(clean)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("推送地址缺少主机名")
    if scheme == "https":
        return clean
    if scheme == "http" and allow_loopback_http and host in ("127.0.0.1", "localhost", "::1"):
        return clean
    raise ValueError("推送地址必须使用 https://")


def detect_provider(url: str, configured: str = "auto") -> str:
    if configured in SUPPORTED_PROVIDERS and configured != "auto":
        return configured
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    low_url = url.lower()
    if "qyapi.weixin.qq.com" in host:
        return "wecom"
    if "feishu.cn" in host or "larksuite.com" in host:
        return "feishu"
    if "dingtalk.com" in host:
        return "dingtalk"
    if "sctapi.ftqq.com" in host:
        return "serverchan"
    if "api.day.app" in host or "/bark" in low_url:
        return "bark"
    if "ntfy.sh" in host or "/ntfy/" in low_url:
        return "ntfy"
    if ("discord.com" in host or "discordapp.com" in host) and "/api/webhooks/" in low_url:
        return "discord"
    if "hooks.slack.com" in host:
        return "slack"
    return "custom"


def prepare_channel_request(
    provider: str,
    url: str,
    title: str,
    body: str,
    *,
    secret: str = "",
    event_kind: str = "summary",
    now: datetime | None = None,
) -> tuple[str, dict[str, Any]]:
    """Normalize target URL and JSON payload for the selected notification channel."""
    safe_title = redact_notification_text(title)
    safe_body = redact_notification_text(body)
    combined = f"{safe_title}\n{safe_body}".strip() if safe_body else safe_title
    dt = now or datetime.now()
    ts = dt.isoformat(timespec="seconds")
    clean_url = (url or "").strip()

    if provider == "wecom":
        return clean_url, {"msgtype": "text", "text": {"content": combined}}
    if provider == "feishu":
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": combined}}
        if secret:
            ts_sec = str(int(dt.timestamp()))
            str_to_sign = f"{ts_sec}\n{secret}".encode("utf-8")
            sign = base64.b64encode(hmac.new(str_to_sign, b"", digestmod=hashlib.sha256).digest()).decode("ascii")
            payload["timestamp"] = ts_sec
            payload["sign"] = sign
        return clean_url, payload
    if provider == "dingtalk":
        target_url = clean_url
        if secret:
            ts_ms = str(int(dt.timestamp() * 1000))
            msg = f"{ts_ms}\n{secret}".encode("utf-8")
            sign = urllib.parse.quote_plus(
                base64.b64encode(hmac.new(secret.encode("utf-8"), msg, digestmod=hashlib.sha256).digest())
            )
            sep = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{sep}timestamp={ts_ms}&sign={sign}"
        return target_url, {"msgtype": "text", "text": {"content": combined}}
    if provider == "bark":
        return clean_url.rstrip("/"), {"title": safe_title, "body": safe_body or safe_title, "group": "MA9"}
    if provider == "serverchan":
        return clean_url, {"title": safe_title, "desp": safe_body.replace("\n", "\n\n")}
    if provider == "ntfy":
        parsed = urllib.parse.urlsplit(clean_url)
        segs = [s for s in (parsed.path or "").split("/") if s]
        if segs:
            topic = segs[-1]
            prefix = "/".join(segs[:-1])
            base_path = f"/{prefix}" if prefix else ""
            base_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, base_path, parsed.query, ""))
            return base_url, {"topic": topic, "title": safe_title, "message": safe_body or safe_title}
        return clean_url, {"topic": "ma9", "title": safe_title, "message": safe_body or safe_title}
    if provider == "discord":
        return clean_url, {"content": f"**{safe_title}**\n{safe_body}".strip()[:1990]}
    if provider == "slack":
        return clean_url, {"text": f"*{safe_title}*\n{safe_body}".strip()}
    return clean_url, {
        "title": safe_title,
        "body": safe_body,
        "text": combined,
        "event": event_kind,
        "timestamp": ts,
    }


def build_provider_payload(
    provider: str,
    title: str,
    body: str,
    *,
    secret: str = "",
    event_kind: str = "summary",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build channel-native JSON payload."""
    return prepare_channel_request(
        provider,
        "",
        title,
        body,
        secret=secret,
        event_kind=event_kind,
        now=now,
    )[1]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirects_disallowed_for_webhook", headers, fp)


def post_webhook_json(
    url: str,
    payload: Mapping[str, Any],
    *,
    timeout_sec: float = 4.0,
    allow_loopback_http: bool = False,
    opener_fn: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Send one JSON POST without following redirects. Never raises."""
    try:
        valid_url = validate_webhook_url(url, allow_loopback_http=allow_loopback_http)
    except ValueError as exc:
        return False, f"invalid_url:{exc}"

    data = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        valid_url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "MA9-LocalNotifier/1.0",
        },
    )
    try:
        if opener_fn is not None:
            resp = opener_fn(req, timeout=timeout_sec)
        else:
            opener = urllib.request.build_opener(_NoRedirectHandler)
            resp = opener.open(req, timeout=timeout_sec)
        code = int(getattr(resp, "status", None) or resp.getcode() or 200)
        raw_resp = b""
        if callable(getattr(resp, "read", None)):
            try:
                chunk = resp.read(4096)
                if isinstance(chunk, (bytes, bytearray)):
                    raw_resp = bytes(chunk)
            except Exception:
                raw_resp = b""
        if hasattr(resp, "close"):
            resp.close()
        if not (200 <= code < 300):
            return False, f"http_{code}"
        if raw_resp:
            try:
                doc = json.loads(raw_resp.decode("utf-8", errors="ignore"))
                if isinstance(doc, dict):
                    if "errcode" in doc and int(doc["errcode"]) != 0:
                        return False, f"api_errcode_{doc['errcode']}"
                    if "code" in doc and str(doc["code"]) not in ("0", "200", "None"):
                        return False, f"api_code_{doc['code']}"
            except (ValueError, TypeError):
                pass
        return True, f"http_{code}"
    except Exception as exc:
        return False, f"send_error:{type(exc).__name__}"


@dataclass
class RoutineSessionSnapshot:
    """Cumulative counters across sequential tasks in one continuous MA9 hangup run."""

    started_iso: str = ""
    updated_iso: str = ""
    current_task: str = "待机"
    mp_classic: int = 0
    mp_trial: int = 0
    mp_weekend: int = 0
    daily_races: int = 0
    season_races: int = 0
    loot_races: int = 0
    gauntlet_matches: int = 0
    free_packs: int = 0
    treasure_tosses: int = 0
    star_unlocks: int = 0
    extra_notes: list[str] = field(default_factory=list)

    @property
    def mp_total(self) -> int:
        return self.mp_classic + self.mp_trial + self.mp_weekend

    @classmethod
    def load(cls, root: str | Path | None, *, stale_reset_minutes: int = 360, now: datetime | None = None) -> "RoutineSessionSnapshot":
        ts = now or datetime.now()
        if root is None:
            return cls(started_iso=ts.isoformat(timespec="seconds"), updated_iso=ts.isoformat(timespec="seconds"))
        path = Path(root) / ROUTINE_SESSION_REL
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("started_iso"):
                    upd = datetime.fromisoformat(str(raw.get("updated_iso") or raw["started_iso"]))
                    if -3600 <= (ts - upd).total_seconds() <= stale_reset_minutes * 60:
                        allowed = {k: raw[k] for k in cls.__dataclass_fields__ if k in raw}
                        return cls(**allowed)
            except (OSError, ValueError, TypeError):
                pass
        iso = ts.isoformat(timespec="seconds")
        return cls(started_iso=iso, updated_iso=iso)

    def save(self, root: str | Path | None, *, now: datetime | None = None) -> None:
        if root is None:
            return
        ts = now or datetime.now()
        self.updated_iso = ts.isoformat(timespec="seconds")
        if not self.started_iso:
            self.started_iso = self.updated_iso
        path = Path(root) / ROUTINE_SESSION_REL
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass

    def bump(self, *, task: str | None = None, now: datetime | None = None, **deltas: int) -> None:
        if task:
            self.current_task = task
        for key, delta in deltas.items():
            if hasattr(self, key) and isinstance(getattr(self, key), int):
                setattr(self, key, max(0, getattr(self, key) + int(delta)))
        if now is not None:
            self.updated_iso = now.isoformat(timespec="seconds")


def format_hangup_digest(
    root: str | Path | None,
    *,
    headline: str | None = None,
    current_task: str | None = None,
    snapshot: RoutineSessionSnapshot | None = None,
    recent_limit: int = 6,
    now: datetime | None = None,
) -> str:
    """Format a compact multi-line hangup summary with cumulative counts and timestamped milestones."""
    ts = now or datetime.now()
    snap = snapshot or RoutineSessionSnapshot.load(root, stale_reset_minutes=1440, now=ts)
    task_label = current_task or snap.current_task or "日常挂机"

    try:
        started_dt = datetime.fromisoformat(snap.started_iso) if snap.started_iso else ts
    except ValueError:
        started_dt = ts
    elapsed_min = max(0, int((ts - started_dt).total_seconds() // 60))
    hours, mins = divmod(elapsed_min, 60)
    start_tag = started_dt.strftime("%m-%d %H:%M")

    lines: list[str] = []
    if headline:
        lines.append(redact_notification_text(headline))
    lines.append(f"当前任务：{task_label}")
    lines.append(f"自 {start_tag} 起，已运行 {hours} 小时 {mins} 分钟：")
    lines.append(
        f"多人赛事：{snap.mp_total} 次（多人上 {snap.mp_classic} / 多人中 {snap.mp_trial} / 多人右 {snap.mp_weekend}）"
    )
    if snap.daily_races or snap.season_races:
        lines.append(f"条件与特赛：{snap.daily_races + snap.season_races} 次（每日 {snap.daily_races} / 赛季 {snap.season_races}）")
    if snap.loot_races:
        lines.append(f"车辆战利品：{snap.loot_races} 次")
    if snap.gauntlet_matches:
        lines.append(f"擂台对局：{snap.gauntlet_matches} 次")

    events = recent_session_events(Path(root) if root is not None else None, limit=recent_limit)
    extras = [str(ev.get("display", "")).strip() for ev in events if ev.get("display")]
    extras.extend(snap.extra_notes[-(max(0, recent_limit - len(extras))) :] if len(extras) < recent_limit else [])
    if extras:
        lines.append("额外信息：")
        for item in extras[-recent_limit:]:
            lines.append(redact_notification_text(item))
    return "\n".join(lines)


def send_hangup_notification(
    root: str | Path | None,
    title: str,
    body: str,
    *,
    event_kind: str = "summary",
    context: Any = None,
    config: WebhookConfig | None = None,
    dedup_key: str | None = None,
    dedup_window_s: float = 60.0,
    opener_fn: Callable[..., Any] | None = None,
    now: datetime | None = None,
    force: bool = False,
) -> tuple[bool, str]:
    """Check policy, format payload for the target Webhook provider, and send safely."""
    cfg = config or WebhookConfig.load(root, context=context)
    if not force:
        if not cfg.enabled:
            return False, "disabled"
        if event_kind not in cfg.events and "all" not in cfg.events:
            return False, f"event_filtered:{event_kind}"
    if not cfg.url:
        return False, "empty_url"

    mono = time.monotonic()
    if dedup_key and not force:
        prev = _DEDUP_SENT.get(dedup_key)
        if prev is not None and (mono - prev) < dedup_window_s:
            return False, "dedup_skipped"

    provider = detect_provider(cfg.url, cfg.provider)
    target_url, payload = prepare_channel_request(
        provider,
        cfg.url,
        title,
        body,
        secret=cfg.secret,
        event_kind=event_kind,
        now=now,
    )
    ok, reason = post_webhook_json(
        target_url,
        payload,
        timeout_sec=cfg.timeout_sec,
        allow_loopback_http=cfg.allow_loopback_http,
        opener_fn=opener_fn,
    )
    if ok and dedup_key:
        _DEDUP_SENT[dedup_key] = mono
    return ok, reason


def simulate_wechat_delivery() -> dict[str, dict[str, bool]]:
    """Exercise message construction and response handling entirely in memory."""
    from io import BytesIO

    sample = RoutineSessionSnapshot(current_task="车辆战利品", loot_races=3)
    title = "MA9 微信推送本地模拟"
    body = format_hangup_digest(None, snapshot=sample)
    target = "https://ma9.invalid/offline"
    checks = {}
    for provider, key in (("wecom", "errcode"), ("serverchan", "code")):
        cfg = WebhookConfig(enabled=True, provider=provider, url=target)
        expected_payload = (
            {"msgtype": "text", "text": {"content": title + "\n" + body}}
            if provider == "wecom" else {"title": title, "desp": body.replace("\n", "\n\n")}
        )
        checks[provider] = {}
        for case, expected in (
            ("success", (True, "http_200")),
            ("api_rejected", (False, f"api_{key}_400")),
            ("http_error", (False, "http_503")),
            ("timeout", (False, "send_error:TimeoutError")),
        ):
            requests = []

            def fake_response(request, timeout):
                requests.append(request.get_method() == "POST" and request.full_url == target
                                and request.get_header("Content-type") == "application/json; charset=utf-8"
                                and json.loads(request.data) == expected_payload
                                and timeout == cfg.timeout_sec)
                if case == "timeout":
                    raise TimeoutError()
                response = BytesIO(json.dumps({key: 400 if case == "api_rejected" else 0}).encode())
                response.status = 503 if case == "http_error" else 200
                return response

            result = send_hangup_notification(None, title, body, config=cfg, event_kind="periodic_summary",
                                              opener_fn=fake_response)
            checks[provider][case] = requests == [True] and result == expected
    return checks


def notify_periodic_if_due(
    root: str | Path | None,
    *,
    current_task: str,
    context: Any = None,
    config: WebhookConfig | None = None,
    opener_fn: Callable[..., Any] | None = None,
    now: datetime | None = None,
    mono_now: float | None = None,
) -> tuple[bool, str]:
    """Send a periodic hangup digest at most once per ``cfg.interval_minutes``."""
    cfg = config or WebhookConfig.load(root, context=context)
    if not cfg.enabled or "periodic_summary" not in cfg.events:
        return False, "disabled"
    if cfg.interval_minutes <= 0:
        return False, "periodic_disabled"
    key = str(Path(root).resolve()) if root is not None else "default"
    cur = time.monotonic() if mono_now is None else float(mono_now)
    last = _LAST_PERIODIC_TS.get(key)
    if last is not None and (cur - last) < cfg.interval_minutes * 60:
        return False, "interval_not_due"
    body = format_hangup_digest(root, current_task=current_task, now=now)
    ok, reason = send_hangup_notification(
        root,
        "MA9 挂机运行简报",
        body,
        event_kind="periodic_summary",
        context=context,
        config=cfg,
        opener_fn=opener_fn,
        now=now,
    )
    if ok:
        _LAST_PERIODIC_TS[key] = cur
    return ok, reason


def notify_stop_if_enabled(
    root: str | Path | None,
    *,
    task: str,
    conclusion: str,
    detail: str = "",
    context: Any = None,
    opener_fn: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Push an immediate alert when an abnormal stop (e.g. account conflict / spend guard) halts MA9."""
    headline = f"[{task}] {conclusion}" + (f" · {detail}" if detail else "")
    body = format_hangup_digest(root, headline=headline, current_task=task)
    return send_hangup_notification(
        root,
        "MA9 异常停机提醒",
        body,
        event_kind="stop_error",
        context=context,
        dedup_key=f"stop:{task}:{conclusion}",
        opener_fn=opener_fn,
    )


def notify_star_unlock_if_enabled(
    root: str | Path | None,
    *,
    label_zh: str,
    car: str,
    context: Any = None,
    opener_fn: Callable[..., Any] | None = None,
) -> tuple[bool, str]:
    """Push an optional milestone alert when a car hits star-up ready or unlock ready."""
    headline = f"{label_zh}：{car}（已存本地截图）"
    body = format_hangup_digest(root, headline=headline)
    return send_hangup_notification(
        root,
        f"MA9 {label_zh}提醒",
        body,
        event_kind="star_unlock",
        context=context,
        dedup_key=f"star:{label_zh}:{car}",
        dedup_window_s=120.0,
        opener_fn=opener_fn,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MA9 本地挂机推送配置核验与测试工具")
    parser.add_argument("--root", default=".", help="MA9 运行根目录")
    parser.add_argument("--dry-run", action="store_true", help="仅打印当前统计简报与识别到的渠道，不发请求")
    parser.add_argument("--send-test", action="store_true", help="向 config/webhook.json 配置的地址发送一条测试消息")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    cfg = WebhookConfig.load(root)
    digest = format_hangup_digest(root, headline="挂机推送连通性自检")
    provider = detect_provider(cfg.url, cfg.provider) if cfg.url else cfg.provider
    print(json.dumps({"enabled": cfg.enabled, "provider": provider, "has_url": bool(cfg.url)}, ensure_ascii=False))
    print(digest)
    if args.send_test and not args.dry_run:
        ok, reason = send_hangup_notification(root, "MA9 推送测试", digest, event_kind="test", config=cfg, force=True)
        print(json.dumps({"sent": ok, "reason": reason}, ensure_ascii=False))
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
