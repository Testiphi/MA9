"""Opt-in scalar defaults only. No command, endpoint, account or purchase options."""
from __future__ import annotations
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import build_opener, Request

from .ma9_log import log
from .mp_stats import atomic_json, _NoRedirect

ALLOWED_KEYS = frozenset(("race.timeout_sec", "race.max_retry", "selection.strategy_weight", "popup.dismiss_attempts"))


@dataclass(frozen=True)
class RemoteConfigState:
    etag: str | None
    fetched_at: float
    patch: dict


def filter_patch(remote):
    if not isinstance(remote, dict):
        return {}, 1
    limits = {"race.timeout_sec": (30, 600), "race.max_retry": (0, 10),
              "selection.strategy_weight": (0, 1), "popup.dismiss_attempts": (1, 8)}
    accepted, dropped = {}, 0
    for section, values in remote.items():
        if not isinstance(values, dict):
            if section not in ALLOWED_KEYS:
                dropped += 1
                continue
            section, leaf = section.split(".")
            values = {leaf: values}
        for name, value in values.items():
            key = f"{section}.{name}"
            if (key not in ALLOWED_KEYS or type(value) not in (int, float)
                    or not limits[key][0] <= value <= limits[key][1]
                    or (key in ("race.max_retry", "popup.dismiss_attempts") and type(value) is not int)):
                dropped += 1
                continue
            accepted.setdefault(section, {})[name] = value
    return accepted, dropped


def resolve_patch(local, remote):
    result = deepcopy(local)
    accepted, _ = filter_patch(remote)
    for section, leaves in accepted.items():
        if not isinstance(result.setdefault(section, {}), dict):
            continue
        for key, value in leaves.items():
            prior = result[section].get(key, value)
            if type(prior) is type(value) or (type(prior) is float and type(value) is int):
                result[section][key] = value
    return result


def fetch_patch(url, *, etag=None, timeout=3.0):
    parsed = urlsplit(url)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.scheme != "https" or parsed.fragment or chr(92) in url):
        raise ValueError("invalid HTTPS endpoint")
    req = Request(url, headers={"If-None-Match": etag} if etag else {})
    try:
        with build_opener(_NoRedirect).open(req, timeout=timeout) as response:
            body = response.read(65537)
            if response.status != 200 or len(body) > 65536:
                raise ValueError("invalid response")
            return 200, response.headers.get("ETag"), json.loads(body)
    except HTTPError as exc:
        if exc.code == 304:
            return 304, etag, None
        raise


def load_patch(root, *, now=time.time, fetch=None, dry_run=False):
    folder = Path(root) / "config"
    settings = folder / "remote_config.json"
    if not settings.is_file():
        return {}
    try:
        cfg = json.loads(settings.read_bytes())
        if cfg.get("enabled") is not True or not cfg.get("url"):
            return {}
        url = cfg["url"]
        digest = hashlib.sha256(url.encode()).hexdigest()
        cache = folder / "remote_patch.json"
        timestamp = now()
        ttl = max(60, min(86400, int(cfg.get("ttl", 3600))))
        state = None
        if cache.is_file():
            old = json.loads(cache.read_bytes())
            if old.get("source") == digest and isinstance(old.get("patch"), dict):
                state = RemoteConfigState(old.get("etag"), old["fetched_at"], old["patch"])
        if state and 0 <= timestamp-state.fetched_at < ttl:
            raw = state.patch
        else:
            status, tag, raw = (fetch or fetch_patch)(url, etag=state.etag if state else None)
            if status == 304 and state:
                raw, tag = state.patch, state.etag
            elif status != 200 or not isinstance(raw, dict):
                raise ValueError("invalid remote configuration")
            state = RemoteConfigState(tag, timestamp, raw)
        clean, dropped = filter_patch(raw)
        if dropped:
            log("CFG", 2, "ignored", count=dropped)
        if not dry_run and state.fetched_at == timestamp:
            atomic_json(cache, dict(source=digest, etag=state.etag, fetched_at=timestamp, patch=clean))
        return clean
    except Exception as exc:
        log("CFG", 1, "local_fallback", error=type(exc).__name__)
        return {}


def task_defaults(root, params, stopping):
    """Explicit GUI parameters always win. Never wait on the network after Stop."""
    if not (Path(root) / "config/remote_config.json").exists():
        return params
    patch = {}
    job = threading.Thread(target=lambda: patch.update(load_patch(root)), daemon=True)
    job.start()
    deadline = time.monotonic() + 3.2
    while job.is_alive():
        if stopping() or time.monotonic() >= deadline:
            return params
        job.join(0.05)
    result = dict(params)
    for key, dest in (("timeout_sec", "max_race_duration_s"), ("max_retry", "max_consecutive_errors")):
        if key in patch.get("race", {}):
            result.setdefault(dest, patch["race"][key])
    if "dismiss_attempts" in patch.get("popup", {}):
        result.setdefault("dismiss_attempts", patch["popup"]["dismiss_attempts"])
    return result


if __name__ == "__main__":
    import argparse
    cli = argparse.ArgumentParser()
    cli.add_argument("--root", type=Path, required=True)
    cli.add_argument("--dry-run", action="store_true")
    args = cli.parse_args()
    print(json.dumps(load_patch(args.root, dry_run=args.dry_run), ensure_ascii=False))
