#!/usr/bin/env python3
"""Pure-data rule pack (`.ma9p` ZIP + `latest.json`) publisher, verifier, and diff CLI.

Strictly enforces the ``ma9_agent.engine.resource_pack`` allowlist:
- Allowed prefixes: ``data/generated/``, ``data/sources/``, ``resource/image/``
- Allowed extensions: ``.json``, ``.png``, ``.txt`` ONLY
- Strictly rejects any executable/model/personal files (``.py``, ``.so``, ``.onnx``,
  ``.npz``, ``.dll``, ``.exe``, ``config/``, ``user_garage_catalog_overlay.json``, etc.)

Subcommands:
  build   Build a deterministic ``.ma9p`` (ZIP or MA9P v1) rule pack + ``latest.json``
          remote index manifest and immediately self-verify the result.
  verify  Fail-closed integrity, whitelist, schema, manifest, and optional sandbox
          installation check for a ``.ma9p`` rule pack.
  diff    Compare two rule packs, ``latest.json`` manifests, or workspace/override
          directories (with Strategy v2 & daily loot semantic deltas).
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile
import types
from typing import Any, Iterable, Mapping, Sequence
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = REPO_ROOT / "agent"


def _load_engine_modules():
    """Import ``resource_pack`` and ``resource_updater`` cleanly even in bare Python 3.10 without maa/cv2."""
    agent_str = str(AGENT_DIR)
    if agent_str not in sys.path:
        sys.path.insert(0, agent_str)
    try:
        from ma9_agent.engine import resource_pack as rp, resource_updater as ru
        return rp, ru
    except ModuleNotFoundError:
        pkg = types.ModuleType("ma9_agent")
        pkg.__path__ = [str(AGENT_DIR / "ma9_agent")]  # type: ignore[attr-defined]
        sys.modules["ma9_agent"] = pkg
        from ma9_agent.engine import resource_pack as rp, resource_updater as ru
        return rp, ru


resource_pack, resource_updater = _load_engine_modules()

DEFAULT_BASE_URL = "https://racepick.cn/ma9-rules"
DEFAULT_MIN_APP_VERSION = "0.1.0"
DEFAULT_MIN_ENGINE_VERSION = "1"
_ZIP_FIXED_DT = (2026, 1, 1, 0, 0, 0)
_GRADLE_VER_RE = re.compile(r'versionName\s*=\s*"([0-9]+(?:\.[0-9]+)*)')

# Curated pure-data rule files strictly within resource_pack.py whitelist.
DEFAULT_RULE_FILES: tuple[str, ...] = (
    "data/sources/daily_loot_rules.json",
    "data/sources/event_playbooks.json",
    "data/sources/live_events.json",
    "data/sources/event_semantics.json",
    "data/sources/event_profiles.json",
    "data/sources/mp_reward_pools.json",
    "data/sources/mp_car_selection_strategy.json",
    "data/sources/multiplayer_tracks.json",
    "data/sources/apk_legacy_track_aliases.json",
    "data/sources/mp_track_alias_evidence.json",
    "data/sources/multiplayer_loop_model.json",
    "data/sources/planner_names.json",
    "data/sources/vehicle_recognition.json",
    "data/sources/vehicle_name_aliases.json",
    "data/sources/vehicle_league_overrides.json",
    "data/sources/champion_overrides.json",
    "data/generated/all_261_strategies_v2.json",
    "data/generated/gauntlet_strategies_v2.json",
    "data/generated/multiplayer_strategies_v2.json",
    "data/generated/vehicle_catalog.json",
    "data/generated/champion_rotation.json",
    "data/generated/duel_auto_candidates.json",
    "data/generated/duel_mea_strategy.json",
)

# Defense-in-depth denylist for personal/local/report paths (in addition to resource_pack.py).
PERSONAL_OR_FORBIDDEN_PATTERNS: tuple[str, ...] = (
    "config/",
    "debug/",
    "captures/",
    "agent/",
    "android/",
    "tools/",
    "user_garage_catalog_overlay.json",
    "multiplayer_profile.json",
    "garage.json",
    "webhook",
    "starts.jsonl",
)


def detect_min_app_version(repo_root: str | Path = REPO_ROOT) -> str:
    """Detect base numeric ``versionName`` from ``android/app/build.gradle.kts`` or fallback."""
    gradle = Path(repo_root) / "android/app/build.gradle.kts"
    if gradle.is_file():
        try:
            match = _GRADLE_VER_RE.search(gradle.read_text(encoding="utf-8"))
            if match:
                return match.group(1)
        except OSError:
            pass
    return DEFAULT_MIN_APP_VERSION


def _assert_not_personal_or_forbidden(rel_path: str) -> None:
    low = str(rel_path or "").strip().replace("\\", "/").lower()
    for pat in PERSONAL_OR_FORBIDDEN_PATTERNS:
        if pat.endswith("/"):
            if low.startswith(pat) or f"/{pat}" in low:
                raise ValueError(f"forbidden/personal path rejected: {rel_path!r}")
        elif pat in PurePosixPath(low).name or low == pat:
            raise ValueError(f"forbidden/personal path rejected: {rel_path!r}")


def _resolve_source_file(repo_root: Path, rel_path: str) -> tuple[str, Path]:
    _assert_not_personal_or_forbidden(rel_path)
    norm = resource_pack.normalize_rel_path(rel_path)
    _assert_not_personal_or_forbidden(norm)
    root_resolved = repo_root.resolve()
    candidates = [root_resolved / norm]
    if norm in ("data/sources/event_semantics.json", "data/sources/event_profiles.json"):
        candidates.append(root_resolved / "agent/ma9_agent" / norm)
    if norm.startswith("resource/image/"):
        candidates.append(root_resolved / "assets" / norm)
    for cand in candidates:
        if cand.is_symlink():
            raise ValueError(f"symlink source rejected: {rel_path}")
        if cand.is_file():
            resolved = cand.resolve()
            if not resolved.is_relative_to(root_resolved):
                raise ValueError(f"source path escapes repo root: {rel_path}")
            return norm, resolved
    raise FileNotFoundError(f"pure-data rule file not found: {rel_path}")


def _validate_strategy_v2_if_applicable(norm: str, raw: bytes) -> None:
    """Run deep Strategy v2 schema validation when ``*_strategies_v2.json`` is included."""
    name = PurePosixPath(norm).name
    if not (name.endswith("_strategies_v2.json") and norm.startswith("data/generated/")):
        return
    try:
        from ma9_agent.race_strategy_schema import validate_strategy_bundle_v2
    except ImportError:
        return
    validate_strategy_bundle_v2(json.loads(raw.decode("utf-8")))


def collect_rule_payloads(
    repo_root: str | Path = REPO_ROOT,
    *,
    files: Sequence[str] | None = None,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    include_images: bool = False,
) -> dict[str, bytes]:
    """Collect and strictly validate pure-data payloads from ``repo_root``."""
    root = Path(repo_root).resolve()
    if files is not None:
        raw_list = list(files)
    else:
        resolver = resource_pack.ResourceResolver(root)
        raw_list = [rel for rel in DEFAULT_RULE_FILES if resolver.builtin_path(rel).is_file()
                    or (rel == "data/sources/event_profiles.json" and (root / "agent/ma9_agent" / rel).is_file())]
    raw_list.extend(include)
    if include_images:
        img_root = root / "assets/resource/image"
        if not img_root.is_dir():
            img_root = root / "resource/image"
        if img_root.is_dir():
            for png in sorted(img_root.rglob("*.png")):
                if png.is_symlink() or not png.is_file():
                    continue
                if png.stat().st_size < 45:
                    continue  # Skip 1-byte placeholder files such as empty.png.
                rel_img = "resource/image/" + png.relative_to(img_root).as_posix()
                raw_list.append(rel_img)

    excluded_norms: set[str] = set()
    for ex in exclude:
        excluded_norms.add(resource_pack.normalize_rel_path(ex))

    payloads: dict[str, bytes] = {}
    for rel in raw_list:
        norm, src_path = _resolve_source_file(root, rel)
        if norm in excluded_norms:
            continue
        if norm in payloads:
            continue
        with src_path.open("rb") as stream:
            raw = stream.read(resource_pack.MAX_RESOURCE_BYTES + 1)
        if len(raw) + sum(map(len, payloads.values())) > resource_updater.MAX_ZIP_TOTAL_UNCOMPRESSED:
            raise ValueError("rule payload total exceeds decompression limit")
        resource_pack.validate_resource_payload(norm, raw)
        _validate_strategy_v2_if_applicable(norm, raw)
        payloads[norm] = raw
    if not payloads:
        raise ValueError("rule pack cannot be empty")
    if len(payloads) > resource_pack.MAX_PACK_FILES:
        raise ValueError(f"too many files for rule pack: {len(payloads)} > {resource_pack.MAX_PACK_FILES}")
    return dict(sorted(payloads.items()))


def _write_deterministic_zip(
    out_path: Path,
    manifest: Mapping[str, Any],
    payloads: Mapping[str, bytes],
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.parent / f".{out_path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    manifest_bytes = (json.dumps(dict(manifest), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            entries: list[tuple[str, bytes]] = [("manifest.json", manifest_bytes)]
            entries.extend(sorted(payloads.items()))
            for arcname, raw in entries:
                zi = zipfile.ZipInfo(filename=arcname, date_time=_ZIP_FIXED_DT)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o644 << 16
                zf.writestr(zi, raw)
        os.replace(tmp_path, out_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def build_rule_pack(
    *,
    repo_root: str | Path = REPO_ROOT,
    out_dir: str | Path | None = None,
    pack_out: str | Path | None = None,
    manifest_out: str | Path | None = None,
    pack_version: str | None = None,
    min_app_version: str | None = None,
    min_engine_version: str = DEFAULT_MIN_ENGINE_VERSION,
    base_url: str = DEFAULT_BASE_URL,
    pack_url: str | None = None,
    files: Sequence[str] | None = None,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    include_images: bool = False,
    archive_format: str = "zip",
    created_at: str | None = None,
    notes: str | None = None,
) -> dict[str, Any]:
    """Build a verified pure-data ``.ma9p`` rule pack and companion ``latest.json`` manifest."""
    root = Path(repo_root).resolve()
    now_utc = datetime.now(timezone.utc)
    ver = pack_version or now_utc.strftime("%Y.%m.%d-r1")
    if not isinstance(ver, str) or not resource_pack._SAFE_VERSION_RE.fullmatch(ver):
        raise ValueError(f"invalid pack_version: {ver!r}")
    min_app = str(min_app_version or detect_min_app_version(root))
    if not resource_pack._SAFE_VERSION_RE.fullmatch(min_app):
        raise ValueError(f"invalid min_app_version: {min_app!r}")
    if not resource_pack._SAFE_VERSION_RE.fullmatch(str(min_engine_version)):
        raise ValueError(f"invalid min_engine_version: {min_engine_version!r}")
    if archive_format not in ("zip", "ma9p"):
        raise ValueError(f"unsupported archive format: {archive_format!r}")

    stamp = created_at or now_utc.isoformat(timespec="seconds")
    payloads = collect_rule_payloads(
        root,
        files=files,
        include=include,
        exclude=exclude,
        include_images=include_images,
    )
    manifest_files = {
        norm: {"sha256": sha256(raw).hexdigest(), "size": len(raw)}
        for norm, raw in sorted(payloads.items())
    }
    internal_manifest: dict[str, Any] = {
        "schema_version": 1,
        "pack_version": ver,
        "min_app_version": min_app,
        "min_engine_version": str(min_engine_version),
        "created_at": stamp,
        "files": manifest_files,
    }
    resource_pack.validate_manifest_dict(internal_manifest)

    target_dir = Path(out_dir).resolve() if out_dir is not None else (root / "dist/rule-pack")
    pack_path = Path(pack_out).resolve() if pack_out is not None else (target_dir / f"ma9-rules-{ver}.ma9p")
    latest_path = Path(manifest_out).resolve() if manifest_out is not None else (pack_path.parent / "latest.json")
    pack_path.parent.mkdir(parents=True, exist_ok=True)
    latest_path.parent.mkdir(parents=True, exist_ok=True)

    if archive_format == "zip":
        _write_deterministic_zip(pack_path, internal_manifest, payloads)
    else:
        resource_pack.build_override_pack(
            payloads,
            pack_path,
            pack_version=ver,
            min_engine_version=str(min_engine_version),
            min_app_version=min_app,
            compress=True,
            created_at=stamp,
        )

    pack_bytes = pack_path.read_bytes()
    pack_sha = sha256(pack_bytes).hexdigest()
    pack_size = len(pack_bytes)
    resolved_pack_url = (
        resource_updater.validate_https_rule_url(pack_url)
        if pack_url
        else resource_updater.validate_https_rule_url(f"{base_url.rstrip('/')}/{pack_path.name}")
    )

    remote_manifest: dict[str, Any] = {
        "schema_version": 1,
        "pack_version": ver,
        "pack_filename": pack_path.name,
        "pack_url": resolved_pack_url,
        "pack_sha256": pack_sha,
        "pack_size": pack_size,
        "min_app_version": min_app,
        "min_engine_version": str(min_engine_version),
        "created_at": stamp,
        "file_count": len(manifest_files),
        "files": manifest_files,
    }
    if notes:
        remote_manifest["notes"] = str(notes).strip()

    tmp_latest = latest_path.parent / f".latest.{os.getpid()}.{os.urandom(4).hex()}.tmp"
    try:
        tmp_latest.write_text(json.dumps(remote_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp_latest, latest_path)
    finally:
        tmp_latest.unlink(missing_ok=True)

    verification = verify_rule_pack(
        pack_path,
        manifest_path=latest_path,
        expected_sha256=pack_sha,
        sandbox_test=True,
    )
    if not verification["ok"]:
        raise RuntimeError(f"built rule pack failed self-verification: {verification['errors']}")

    return {
        "ok": True,
        "pack_path": str(pack_path),
        "manifest_path": str(latest_path),
        "archive_format": archive_format,
        "pack_version": ver,
        "min_app_version": min_app,
        "pack_sha256": pack_sha,
        "pack_size": pack_size,
        "file_count": len(manifest_files),
        "files": sorted(manifest_files),
    }


def verify_rule_pack(
    pack_path: str | Path,
    *,
    manifest_path: str | Path | None = None,
    expected_sha256: str | None = None,
    app_version: str | None = None,
    sandbox_test: bool = False,
) -> dict[str, Any]:
    """Fail-closed verification of a ``.ma9p`` rule pack and optional ``latest.json`` manifest."""
    errors: list[str] = []
    p = Path(pack_path)
    info: dict[str, Any] = {
        "ok": False,
        "pack_path": str(p),
        "archive_format": "unknown",
        "pack_version": None,
        "min_app_version": None,
        "pack_sha256": None,
        "pack_size": 0,
        "file_count": 0,
        "sandbox_verified": False,
        "errors": errors,
    }
    if p.is_symlink() or not p.is_file():
        errors.append("pack file missing or is a symlink")
        return info

    if p.stat().st_size > resource_updater.MAX_ARCHIVE_FETCH_BYTES:
        errors.append("archive exceeds size limit")
        return info
    raw_pack = p.read_bytes()
    info["pack_size"] = len(raw_pack)
    actual_sha = sha256(raw_pack).hexdigest()
    info["pack_sha256"] = actual_sha
    if raw_pack[:4] == b"PK\x03\x04":
        info["archive_format"] = "zip"
    elif raw_pack[:4] == b"MA9P":
        info["archive_format"] = "ma9p"

    if expected_sha256:
        exp = expected_sha256.strip().lower()
        if not resource_pack._SHA256_RE.fullmatch(exp):
            errors.append("invalid expected_sha256 format")
        elif actual_sha != exp:
            errors.append(f"pack_sha256 mismatch: expected={exp}, actual={actual_sha}")

    inner_manifest: dict[str, Any] | None = None
    payloads: dict[str, bytes] = {}
    try:
        inner_manifest, payloads = resource_pack.extract_verified_pack_entries(p)
        for norm, raw in payloads.items():
            _assert_not_personal_or_forbidden(norm)
            _validate_strategy_v2_if_applicable(norm, raw)
        info["pack_version"] = inner_manifest.get("pack_version")
        info["min_app_version"] = inner_manifest.get("min_app_version")
        info["file_count"] = len(payloads)
    except Exception as exc:
        errors.append(f"pack verification failed: {exc}")

    if app_version and inner_manifest is not None:
        min_app = inner_manifest.get("min_app_version")
        if min_app and resource_updater._version_lt(app_version, str(min_app)):
            errors.append(f"app_version {app_version} < min_app_version {min_app}")

    if manifest_path is not None:
        mp = Path(manifest_path)
        if mp.is_symlink() or not mp.is_file():
            errors.append("remote manifest file missing or is a symlink")
        else:
            try:
                remote = json.loads(mp.read_text(encoding="utf-8"))
                if not isinstance(remote, dict) or remote.get("schema_version") != 1:
                    raise ValueError("remote manifest schema_version must be 1")
                for req_key in ("pack_version", "pack_url", "pack_sha256", "pack_size", "min_app_version", "files"):
                    if req_key not in remote:
                        raise ValueError(f"remote manifest missing {req_key}")
                resource_updater.validate_https_rule_url(str(remote["pack_url"]))
                if remote["pack_sha256"] != actual_sha:
                    raise ValueError("remote manifest pack_sha256 mismatch")
                if remote["pack_size"] != len(raw_pack):
                    raise ValueError("remote manifest pack_size mismatch")
                remote_files = resource_pack.validate_manifest_dict({
                    "schema_version": 1,
                    "pack_version": remote["pack_version"],
                    "created_at": str(remote.get("created_at") or "1970-01-01T00:00:00+00:00"),
                    "min_app_version": remote["min_app_version"],
                    "files": remote["files"],
                })
                if inner_manifest is not None:
                    if remote["pack_version"] != inner_manifest.get("pack_version"):
                        raise ValueError("remote manifest pack_version differs from pack")
                    if remote_files != inner_manifest.get("files"):
                        raise ValueError("remote manifest files map differs from pack")
                    if (inner_manifest.get("min_app_version") is not None
                            and remote["min_app_version"] != inner_manifest.get("min_app_version")):
                        raise ValueError("remote manifest min_app_version differs from pack")
                if app_version and resource_updater._version_lt(app_version, str(remote["min_app_version"])):
                    raise ValueError(f"app_version {app_version} < manifest min_app_version {remote['min_app_version']}")
            except Exception as exc:
                errors.append(f"remote manifest check failed: {exc}")

    if sandbox_test and not errors:
        try:
            with tempfile.TemporaryDirectory() as tmp:
                st = resource_pack.install_override_pack(p, tmp)
                if not (st.get("active") and st.get("valid") and not st.get("warnings")):
                    errors.append(f"sandbox override_status invalid: {st}")
                elif st.get("file_count") != info["file_count"]:
                    errors.append("sandbox installed file_count mismatch")
                else:
                    resolver = resource_pack.ResourceResolver(REPO_ROOT, tmp)
                    overrides_dir = (Path(tmp) / "overrides").resolve()
                    for norm in sorted(payloads):
                        resolved = resolver.resolve_resource(norm).resolve()
                        if not resolved.is_relative_to(overrides_dir):
                            errors.append(f"sandbox override resolve fell back for {norm}")
                            break
                    else:
                        if "data/sources/event_semantics.json" in payloads:
                            from ma9_agent.engine.semantic_catalog import load_event_semantics, parse_event_semantics
                            expected = parse_event_semantics(json.loads(payloads["data/sources/event_semantics.json"]))
                            if load_event_semantics(REPO_ROOT, tmp) != expected:
                                errors.append("sandbox event semantics differ from payload")
                        if "data/sources/live_events.json" in payloads:
                            from ma9_agent.engine.live_events import load_live_events
                            loaded = load_live_events(REPO_ROOT, tmp)
                            expected_doc = json.loads(payloads["data/sources/live_events.json"].decode("utf-8"))
                            if len(loaded.events) != len(expected_doc.get("condition_events", ())):
                                errors.append("sandbox live_events override did not take effect")
                        if not errors:
                            info["sandbox_verified"] = True
        except Exception as exc:
            errors.append(f"sandbox install failed: {exc}")

    info["ok"] = not errors
    return info


def _load_snapshot_for_diff(target: str | Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    p = Path(target).resolve()
    if p.is_dir():
        overrides_manifest = p / "manifest.json"
        if overrides_manifest.is_file():
            doc = json.loads(overrides_manifest.read_text(encoding="utf-8"))
            files = resource_pack.validate_manifest_dict(doc)
            payloads = {rel: (p / rel).read_bytes() for rel in files if (p / rel).is_file()}
            return {"pack_version": doc.get("pack_version"), "min_app_version": doc.get("min_app_version"), "files": files}, payloads
        payloads = collect_rule_payloads(p)
        files = {rel: {"sha256": sha256(raw).hexdigest(), "size": len(raw)} for rel, raw in payloads.items()}
        return {"pack_version": f"workspace:{p.name}", "min_app_version": detect_min_app_version(p), "files": files}, payloads

    if not p.is_file():
        raise FileNotFoundError(f"diff target not found: {target}")
    with p.open("rb") as stream:
        head = stream.read(4)
    if head in (b"PK\x03\x04", b"MA9P"):
        manifest, payloads = resource_pack.extract_verified_pack_entries(p)
        return manifest, payloads
    doc = json.loads(p.read_text(encoding="utf-8"))
    files = resource_pack.validate_manifest_dict({
        "schema_version": 1,
        "pack_version": doc.get("pack_version", "unknown"),
        "created_at": str(doc.get("created_at") or "1970-01-01T00:00:00+00:00"),
        "min_app_version": doc.get("min_app_version"),
        "files": doc.get("files"),
    })
    return {
        "pack_version": doc.get("pack_version"),
        "min_app_version": doc.get("min_app_version"),
        "files": files,
    }, {}


def _semantic_json_delta(rel: str, old_raw: bytes | None, new_raw: bytes | None) -> dict[str, Any] | None:
    if old_raw is None or new_raw is None or not rel.endswith(".json"):
        return None
    name = PurePosixPath(rel).name
    try:
        old_doc = json.loads(old_raw.decode("utf-8"))
        new_doc = json.loads(new_raw.decode("utf-8"))
    except ValueError:
        return None
    if name.endswith("_strategies_v2.json") and isinstance(old_doc.get("tracks"), dict) and isinstance(new_doc.get("tracks"), dict):
        old_tracks = {f"{c}/{t}": e for c, tm in old_doc["tracks"].items() for t, e in tm.items()}
        new_tracks = {f"{c}/{t}": e for c, tm in new_doc["tracks"].items() for t, e in tm.items()}
        promoted, demoted, action_changed = [], [], []
        for k in sorted(set(old_tracks) & set(new_tracks)):
            os_st, ns_st = old_tracks[k].get("status"), new_tracks[k].get("status")
            if os_st != "verified_live" and ns_st == "verified_live":
                promoted.append(k)
            elif os_st == "verified_live" and ns_st != "verified_live":
                demoted.append(k)
            if old_tracks[k].get("actions") != new_tracks[k].get("actions"):
                action_changed.append(k)
        return {
            "kind": "strategy_v2",
            "added_tracks": sorted(set(new_tracks) - set(old_tracks)),
            "removed_tracks": sorted(set(old_tracks) - set(new_tracks)),
            "promoted_to_verified_live": promoted,
            "demoted_from_verified_live": demoted,
            "actions_modified": action_changed,
        }
    if name == "daily_loot_rules.json":
        old_routes = old_doc.get("routes") or {}
        new_routes = new_doc.get("routes") or {}
        return {
            "kind": "daily_loot_rules",
            "week_changed": old_doc.get("week") != new_doc.get("week"),
            "added_routes": sorted(set(new_routes) - set(old_routes)),
            "removed_routes": sorted(set(old_routes) - set(new_routes)),
            "modified_routes": sorted(k for k in (set(old_routes) & set(new_routes)) if old_routes[k] != new_routes[k]),
        }
    if name == "live_events.json":
        old_ev = {e["id"]: e for e in (old_doc.get("condition_events") or ()) if isinstance(e, dict) and "id" in e}
        new_ev = {e["id"]: e for e in (new_doc.get("condition_events") or ()) if isinstance(e, dict) and "id" in e}
        return {
            "kind": "live_events",
            "added_events": sorted(set(new_ev) - set(old_ev)),
            "removed_events": sorted(set(old_ev) - set(new_ev)),
            "modified_events": sorted(k for k in (set(old_ev) & set(new_ev)) if old_ev[k] != new_ev[k]),
            "keywords_changed": old_doc.get("condition_keywords") != new_doc.get("condition_keywords"),
            "excluded_changed": old_doc.get("excluded_title_tokens") != new_doc.get("excluded_title_tokens"),
        }
    return None


def diff_rule_packs(old_target: str | Path, new_target: str | Path) -> dict[str, Any]:
    """Compare two rule packs, ``latest.json`` manifests, or directories."""
    old_meta, old_payloads = _load_snapshot_for_diff(old_target)
    new_meta, new_payloads = _load_snapshot_for_diff(new_target)
    old_files = old_meta["files"]
    new_files = new_meta["files"]
    old_keys, new_keys = set(old_files), set(new_files)

    added = [
        {"path": k, "size": new_files[k]["size"], "sha256": new_files[k]["sha256"]}
        for k in sorted(new_keys - old_keys)
    ]
    removed = [
        {"path": k, "size": old_files[k]["size"], "sha256": old_files[k]["sha256"]}
        for k in sorted(old_keys - new_keys)
    ]
    modified: list[dict[str, Any]] = []
    unchanged: list[str] = []
    for k in sorted(old_keys & new_keys):
        if old_files[k]["sha256"] == new_files[k]["sha256"]:
            unchanged.append(k)
            continue
        item: dict[str, Any] = {
            "path": k,
            "old_size": old_files[k]["size"],
            "new_size": new_files[k]["size"],
            "size_delta": new_files[k]["size"] - old_files[k]["size"],
            "old_sha256": old_files[k]["sha256"],
            "new_sha256": new_files[k]["sha256"],
        }
        sem = _semantic_json_delta(k, old_payloads.get(k), new_payloads.get(k))
        if sem is not None:
            item["semantic"] = sem
        modified.append(item)

    return {
        "old_version": old_meta.get("pack_version"),
        "new_version": new_meta.get("pack_version"),
        "old_min_app_version": old_meta.get("min_app_version"),
        "new_min_app_version": new_meta.get("min_app_version"),
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged_count": len(unchanged),
        "has_changes": bool(added or removed or modified),
    }


def _print_result(data: Mapping[str, Any], *, as_json: bool, title: str) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    print(f"=== {title} ===")
    for key, val in data.items():
        if key == "files" and isinstance(val, list):
            print(f"  files ({len(val)}):")
            for f in val:
                print(f"    - {f}")
        elif key in ("added", "removed", "modified") and isinstance(val, list):
            print(f"  {key} ({len(val)}):")
            for item in val:
                if key == "modified":
                    delta = f"{item['size_delta']:+d} B"
                    print(f"    ~ {item['path']} ({delta}, {item['old_sha256'][:10]} -> {item['new_sha256'][:10]})")
                    if "semantic" in item:
                        print(f"      semantic: {json.dumps(item['semantic'], ensure_ascii=False)}")
                else:
                    sym = "+" if key == "added" else "-"
                    print(f"    {sym} {item['path']} ({item['size']} B, {item['sha256'][:10]})")
        else:
            print(f"  {key}: {val}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="build_rule_pack.py",
        description="Build, verify, and diff pure-data MA9 rule packs (.ma9p + latest.json).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Build a pure-data .ma9p rule pack and latest.json")
    p_build.add_argument("--version", dest="pack_version", help="Rule pack version tag (e.g. 2026.12.26-r1)")
    p_build.add_argument("--out-dir", type=Path, help="Output directory (default: <root>/dist/rule-pack)")
    p_build.add_argument("--pack-out", type=Path, help="Explicit output .ma9p file path")
    p_build.add_argument("--manifest-out", type=Path, help="Explicit output latest.json file path")
    p_build.add_argument("--min-app-version", help="Minimum compatible app version (default: auto-detect)")
    p_build.add_argument("--min-engine-version", default=DEFAULT_MIN_ENGINE_VERSION)
    p_build.add_argument("--base-url", default=DEFAULT_BASE_URL, help="HTTPS release base URL for pack_url")
    p_build.add_argument("--pack-url", help="Explicit HTTPS download URL for pack_url")
    p_build.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root directory")
    p_build.add_argument("--files", nargs="+", help="Explicit list of whitelisted relative paths to pack")
    p_build.add_argument("--include", nargs="*", default=[], help="Extra whitelisted relative paths to include")
    p_build.add_argument("--exclude", nargs="*", default=[], help="Relative paths to exclude from default set")
    p_build.add_argument("--include-images", action="store_true", help="Include valid resource/image/*.png templates")
    p_build.add_argument("--format", choices=("zip", "ma9p"), default="zip", help="Container format (default: zip)")
    p_build.add_argument("--created-at", help="Fixed ISO-8601 UTC timestamp for reproducible builds")
    p_build.add_argument("--notes", help="Optional release notes embedded in latest.json")
    p_build.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")

    p_verify = sub.add_parser("verify", help="Verify a .ma9p rule pack fail-closed")
    p_verify.add_argument("pack", type=Path, help="Path to .ma9p (or .zip) rule pack")
    p_verify.add_argument("--manifest", type=Path, help="Optional companion latest.json manifest to cross-check")
    p_verify.add_argument("--expected-sha256", help="Optional expected 64-hex SHA-256 of the whole archive")
    p_verify.add_argument("--app-version", help="Optional client app version to verify min_app_version compatibility")
    p_verify.add_argument("--sandbox-test", action="store_true", help="Also verify installation into a temp sandbox")
    p_verify.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")

    p_diff = sub.add_parser("diff", help="Diff two rule packs, manifests, or directories")
    p_diff.add_argument("old", type=Path, help="Baseline .ma9p, latest.json, or directory")
    p_diff.add_argument("new", type=Path, help="Candidate .ma9p, latest.json, or directory")
    p_diff.add_argument("--json", action="store_true", dest="as_json", help="Print JSON summary")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            res = build_rule_pack(
                repo_root=args.root,
                out_dir=args.out_dir,
                pack_out=args.pack_out,
                manifest_out=args.manifest_out,
                pack_version=args.pack_version,
                min_app_version=args.min_app_version,
                min_engine_version=args.min_engine_version,
                base_url=args.base_url,
                pack_url=args.pack_url,
                files=args.files,
                include=args.include,
                exclude=args.exclude,
                include_images=args.include_images,
                archive_format=args.format,
                created_at=args.created_at,
                notes=args.notes,
            )
            _print_result(res, as_json=args.as_json, title="MA9 Rule Pack Build OK")
            return 0
        if args.command == "verify":
            res = verify_rule_pack(
                args.pack,
                manifest_path=args.manifest,
                expected_sha256=args.expected_sha256,
                app_version=args.app_version,
                sandbox_test=args.sandbox_test,
            )
            _print_result(res, as_json=args.as_json, title="MA9 Rule Pack Verify" + (" OK" if res["ok"] else " FAILED"))
            return 0 if res["ok"] else 1
        if args.command == "diff":
            res = diff_rule_packs(args.old, args.new)
            _print_result(res, as_json=args.as_json, title="MA9 Rule Pack Diff")
            return 0
    except Exception as exc:
        if getattr(args, "as_json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
