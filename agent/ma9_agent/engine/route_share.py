"""Pure-data MA9 route share code codec (`MA9R1:<base64url>`) and safe override manager.

Implements offline, deterministic, tamper-evident route sharing for MA9 Strategy v2 track
action tables and Daily Loot route tables:
1. Wire codec (`MA9R1:<base64url>`) with binary version header, zip-bomb safe zlib framing,
   full 256-bit SHA-256 verification, and strict pure-data schema checks.
2. Safe export/import into ``<data_root>/route_overrides/`` preserving existing valid overrides,
   compatible with ``ResourceResolver`` priority loading and one-click reset, while never
   modifying builtin read-only resources under ``bundle_root``.
"""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import struct
from typing import Any, Mapping
import zlib

from ..ma9_log import log
from .resource_pack import (
    ResourceResolver,
    VALID_LOOT_OPS,
    _atomic_swap_directory,
    normalize_rel_path,
    override_status,
    validate_manifest_dict,
    validate_resource_payload,
)
from .resource_updater import rule_pack_panel_status
from .route_share_schema import (
    DecodedRouteShare,
    FORBIDDEN_EXEC_KEYS,
    KIND_DAILY_LOOT,
    KIND_STRATEGY_V2,
    MAX_ACTIONS,
    MAX_PAYLOAD_BYTES,
    MAX_SHARE_CODE_CHARS,
    MAX_WIRE_BYTES,
    PROTOCOL_VERSION,
    SHARE_FORMAT,
    SHARE_PREFIX,
    VALID_STRATEGY_V2_ACTIONS,
    build_loot_share_payload,
    build_strategy_share_payload,
    no_duplicate_keys,
    reject_json_constant,
    validate_route_share_payload,
)

WIRE_MAGIC = b"MA9R"
CODEC_ZLIB = 1
_WIRE_HEADER = struct.Struct(">4sBBI32s")
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")

LOOT_RULES_REL = "data/sources/daily_loot_rules.json"
STRATEGY_BUNDLE_RELS: dict[str, str] = {
    "all": "data/generated/all_261_strategies_v2.json",
    "gauntlet": "data/generated/gauntlet_strategies_v2.json",
    "multiplayer": "data/generated/multiplayer_strategies_v2.json",
}
ROUTE_SHARE_STATE_REL = "config/route_share_state.json"
STRATEGY_V2_BUNDLE_FORMAT = "ma9_td_gauntlet_strategy_bundle_v2"


def encode_share_code(payload: Mapping[str, Any]) -> str:
    """Validate and deterministically encode a canonical route payload to ``MA9R1:<base64url>``."""
    clean = validate_route_share_payload(dict(payload))
    raw_bytes = json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(raw_bytes) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"route payload exceeds {MAX_PAYLOAD_BYTES} bytes ({len(raw_bytes)})")
    digest = sha256(raw_bytes).digest()
    compressed = zlib.compress(raw_bytes, level=9)
    wire = _WIRE_HEADER.pack(WIRE_MAGIC, PROTOCOL_VERSION, CODEC_ZLIB, len(raw_bytes), digest) + compressed
    if len(wire) > MAX_WIRE_BYTES:
        raise ValueError(f"compressed route wire exceeds {MAX_WIRE_BYTES} bytes ({len(wire)})")
    b64 = base64.urlsafe_b64encode(wire).decode("ascii").rstrip("=")
    code = SHARE_PREFIX + b64
    if len(code) > MAX_SHARE_CODE_CHARS:
        raise ValueError(f"share code exceeds {MAX_SHARE_CODE_CHARS} chars")
    return code


def decode_share_code(code: str) -> DecodedRouteShare:
    """Strictly verify and decode an ``MA9R1:<base64url>`` share code fail-closed."""
    if not isinstance(code, str):
        raise ValueError("share code must be a string")
    text = code.strip()
    if not text or len(text) > MAX_SHARE_CODE_CHARS:
        raise ValueError("share code empty or exceeds max length")
    if not text.startswith(SHARE_PREFIX):
        raise ValueError(f"invalid share code prefix (expected {SHARE_PREFIX})")
    body = text[len(SHARE_PREFIX):]
    if not body or len(body) % 4 == 1 or not _B64URL_RE.fullmatch(body):
        raise ValueError("invalid base64url characters or length")
    wire = base64.urlsafe_b64decode(body + "=" * ((-len(body)) % 4))
    if base64.urlsafe_b64encode(wire).decode("ascii").rstrip("=") != body:
        raise ValueError("non-canonical base64url trailing bits rejected")
    if not (_WIRE_HEADER.size < len(wire) <= MAX_WIRE_BYTES):
        raise ValueError("share code wire size out of bounds")
    magic, version, codec, raw_len, expected_digest = _WIRE_HEADER.unpack_from(wire, 0)
    if magic != WIRE_MAGIC or version != PROTOCOL_VERSION or codec != CODEC_ZLIB:
        raise ValueError(f"unsupported wire header (magic={magic!r}, v={version}, codec={codec})")
    if not (2 <= raw_len <= MAX_PAYLOAD_BYTES):
        raise ValueError(f"declared payload length out of bounds: {raw_len}")
    dobj = zlib.decompressobj()
    try:
        raw_bytes = dobj.decompress(wire[_WIRE_HEADER.size:], MAX_PAYLOAD_BYTES + 1)
    except zlib.error as exc:
        raise ValueError("corrupted compressed route stream") from exc
    if not dobj.eof or dobj.unused_data or dobj.unconsumed_tail or len(raw_bytes) != raw_len:
        raise ValueError("decompressed payload length or stream framing mismatch")
    actual_digest = sha256(raw_bytes).digest()
    if not hmac.compare_digest(actual_digest, expected_digest):
        raise ValueError("SHA-256 checksum mismatch")
    try:
        parsed = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=no_duplicate_keys,
            parse_constant=reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid UTF-8 JSON payload: {type(exc).__name__}") from exc
    clean = validate_route_share_payload(parsed)
    kind = clean["kind"]
    route_id = clean["loot"]["route_id"] if kind == KIND_DAILY_LOOT else None
    variant_key = clean["loot"].get("variant_key") if kind == KIND_DAILY_LOOT else None
    actions = clean["strategy"]["actions"] if kind == KIND_STRATEGY_V2 else clean["loot"]["actions"]
    return DecodedRouteShare(
        version=clean["version"], kind=kind, city=clean["city"], track=clean["track"],
        event_id=clean.get("event_id"), sha256=actual_digest.hex(), payload=clean,
        action_count=len(actions), wire_bytes=len(wire), raw_bytes=len(raw_bytes),
        route_id=route_id, variant_key=variant_key,
    )


def verify_share_code(code: str) -> dict[str, Any]:
    """Non-raising integrity and schema verification for an ``MA9R1:<base64url>`` code."""
    try:
        decoded = decode_share_code(code)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **decoded.summary_dict()}


def _read_json_file(path: Path) -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(f"resource file missing or symlink: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def export_route_share(
    bundle_root: str | Path,
    *,
    kind: str = KIND_STRATEGY_V2,
    data_root: str | Path | None = None,
    event_id: int | None = None,
    city: str | None = None,
    track: str | None = None,
    variant_key: str | None = None,
    strategy_source: str = "all",
    title: str | None = None,
    author: str | None = None,
    summary: str | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """Export a Strategy v2 or Daily Loot route (respecting active overrides) to ``MA9R1:...``."""
    resolver = ResourceResolver(bundle_root, data_root)
    if kind == KIND_DAILY_LOOT:
        src_path = resolver.resolve_resource(LOOT_RULES_REL)
        routes = _read_json_file(src_path).get("routes") or {}
        found = routes.get(str(event_id)) if event_id is not None else None
        if found is None and city and track:
            found = next((r for r in routes.values() if r.get("city") == city and r.get("track") == track), None)
        if not isinstance(found, Mapping):
            raise ValueError(f"daily loot route not found (event_id={event_id!r}, city={city!r}, track={track!r})")
        payload = build_loot_share_payload(
            found, variant_key=variant_key, title=title, author=author, summary=summary, created_at=created_at
        )
    elif kind == KIND_STRATEGY_V2:
        rel = STRATEGY_BUNDLE_RELS.get(strategy_source)
        if not rel:
            raise ValueError(f"unsupported strategy_source: {strategy_source!r}")
        src_path = resolver.resolve_resource(rel)
        tracks = _read_json_file(src_path).get("tracks") or {}
        found = (tracks.get(city) or {}).get(track) if (city and track) else None
        if found is None and event_id is not None:
            for cmap in tracks.values():
                for td in cmap.values():
                    if td.get("event_id") == event_id:
                        found = td
                        break
                if found is not None:
                    break
        if not isinstance(found, Mapping):
            raise ValueError(f"strategy_v2 track not found (event_id={event_id!r}, city={city!r}, track={track!r})")
        payload = build_strategy_share_payload(
            found, title=title, author=author, summary=summary, created_at=created_at
        )
    else:
        raise ValueError(f"unsupported route share kind: {kind!r}")
    code = encode_share_code(payload)
    decoded = decode_share_code(code)
    return {"ok": True, "code": code, "source_path": str(src_path), **decoded.summary_dict()}


def _merge_loot_rules(base_doc: Mapping[str, Any], decoded: DecodedRouteShare) -> bytes:
    doc = deepcopy(dict(base_doc))
    routes = doc.setdefault("routes", {})
    key = str(decoded.event_id)
    loot = deepcopy(decoded.payload["loot"])
    v_key = loot.pop("variant_key", None)
    if v_key is not None:
        if key not in routes or not isinstance(routes[key], dict):
            raise ValueError(f"cannot import loot variant {v_key!r} without existing base route event_id={key}")
        routes[key].setdefault("variants", {})[v_key] = loot
    else:
        existing_variants = routes.get(key, {}).get("variants") if isinstance(routes.get(key), dict) else None
        entry: dict[str, Any] = {
            "event_id": decoded.event_id, "city": decoded.city, "track": decoded.track,
            "route_id": loot["route_id"],
            "reason_prefix": loot.get("reason_prefix", f"loot{decoded.event_id}"),
            "independent_drift": loot.get("independent_drift", False),
            "ktm_only": loot.get("ktm_only", False),
            "allow_ds_unrated_verified": loot.get("allow_ds_unrated_verified", False),
            "requires_loading_ocr": loot.get("requires_loading_ocr", False),
            "actions": loot["actions"],
        }
        if isinstance(existing_variants, dict) and existing_variants:
            entry["variants"] = deepcopy(existing_variants)
        routes[key] = entry
    raw = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    validate_resource_payload(LOOT_RULES_REL, raw)
    return raw


def _merge_strategy_bundle(base_doc: Mapping[str, Any], decoded: DecodedRouteShare, rel_path: str) -> bytes:
    doc = deepcopy(dict(base_doc))
    tracks = doc.setdefault("tracks", {})
    for existing_city, city_map in tracks.items():
        if existing_city != decoded.city and isinstance(city_map, dict) and decoded.track in city_map:
            raise ValueError(f"track leaf {decoded.track!r} already belongs to city {existing_city!r}")
    existing = (tracks.get(decoded.city) or {}).get(decoded.track)
    strat = deepcopy(decoded.payload["strategy"])
    merged: dict[str, Any] = {
        "schema_version": 2,
        "city": decoded.city,
        "track": decoded.track,
        "aliases": strat.get("aliases", list(existing.get("aliases", [])) if isinstance(existing, dict) else []),
        "status": strat.get("status", existing.get("status", "verified_live") if isinstance(existing, dict) else "verified_live"),
        "nitro_policy": strat["nitro_policy"],
        "actions": strat["actions"],
    }
    if decoded.event_id is not None:
        merged["event_id"] = decoded.event_id
    elif isinstance(existing, dict) and existing.get("event_id") is not None:
        merged["event_id"] = existing["event_id"]
    for opt in ("en_route_name", "city_asset", "duration_bucket", "race_length_m", "has_special_route", "special_route_note", "notes"):
        if opt in strat:
            merged[opt] = strat[opt]
        elif isinstance(existing, dict) and opt in existing:
            merged[opt] = deepcopy(existing[opt])
    if isinstance(existing, dict) and "benchmarks" in existing:
        merged["benchmarks"] = deepcopy(existing["benchmarks"])
    tracks.setdefault(decoded.city, {})[decoded.track] = merged
    status_counts: dict[str, int] = {}
    total = 0
    for cmap in tracks.values():
        for td in cmap.values():
            total += 1
            st = str(td.get("status", "draft_3d_prior"))
            status_counts[st] = status_counts.get(st, 0) + 1
    doc["schema_version"] = 2
    doc.setdefault("format", STRATEGY_V2_BUNDLE_FORMAT)
    doc["total_tracks"] = total
    doc["status_counts"] = status_counts
    aliases = doc.setdefault("aliases", {})
    if "aliases" in strat:
        for stale in [k for k, v in aliases.items() if v == [decoded.city, decoded.track]]:
            del aliases[stale]
    for alt in merged.get("aliases", []):
        aliases[f"{decoded.city}/{alt}"] = [decoded.city, decoded.track]
    raw = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    validate_resource_payload(rel_path, raw)
    return raw


def _load_existing_overrides(data_root: Path) -> dict[str, bytes]:
    ov_dir = data_root / "route_overrides"
    if not ov_dir.exists() and not ov_dir.is_symlink():
        return {}
    st = override_status(data_root, routes=True)
    if not st["valid"]:
        raise ValueError(f"existing overrides invalid ({'; '.join(st['warnings'][:2])}); reset before importing")
    manifest = json.loads((ov_dir / "manifest.json").read_text(encoding="utf-8"))
    files = validate_manifest_dict(manifest)
    return {norm: (ov_dir / norm).read_bytes() for norm in sorted(files)}


def _commit_override_files(data_root: Path, files_map: Mapping[str, bytes], pack_version: str) -> dict[str, Any]:
    manifest_files: dict[str, dict[str, Any]] = {}
    staging = data_root / f".overrides_route_{os.getpid()}_{os.urandom(4).hex()}"
    try:
        staging.mkdir(parents=True, exist_ok=False)
        for rel, raw in sorted(files_map.items()):
            norm = normalize_rel_path(rel)
            validate_resource_payload(norm, raw)
            dst = staging / norm
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
            manifest_files[norm] = {"sha256": sha256(raw).hexdigest(), "size": len(raw)}
        manifest = {
            "schema_version": 1,
            "pack_version": pack_version,
            "min_engine_version": "1",
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "files": manifest_files,
        }
        validate_manifest_dict(manifest)
        (staging / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        _atomic_swap_directory(staging, data_root / "route_overrides")
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return override_status(data_root, routes=True)


def _record_route_state(data_root: Path, decoded: DecodedRouteShare, targets: list[str], pack_version: str) -> None:
    state_path = data_root / ROUTE_SHARE_STATE_REL
    state_path.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    if state_path.is_file() and not state_path.is_symlink():
        try:
            old = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("routes"), list):
                entries = [r for r in old["routes"] if isinstance(r, dict)]
        except (OSError, ValueError):
            entries = []
    key_tuple = (decoded.kind, decoded.event_id, decoded.city, decoded.track, decoded.variant_key)
    entries = [
        r for r in entries
        if (r.get("kind"), r.get("event_id"), r.get("city"), r.get("track"), r.get("variant_key")) != key_tuple
    ]
    entries.append({
        **decoded.summary_dict(),
        "targets": targets,
        "pack_version": pack_version,
        "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    doc = {"schema_version": 1, "pack_version": pack_version, "routes": entries[-64:]}
    tmp = state_path.parent / f".route_share_{os.getpid()}_{os.urandom(4).hex()}.tmp"
    try:
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, state_path)
    finally:
        tmp.unlink(missing_ok=True)


def _select_strategy_targets(
    resolver: ResourceResolver,
    existing: Mapping[str, bytes],
    decoded: DecodedRouteShare,
    target_bundle: str,
) -> list[str]:
    if target_bundle != "auto":
        if target_bundle not in STRATEGY_BUNDLE_RELS:
            raise ValueError(f"unsupported target_bundle: {target_bundle!r}")
        return [STRATEGY_BUNDLE_RELS[target_bundle]]
    targets = [STRATEGY_BUNDLE_RELS["all"]]
    for name in ("gauntlet", "multiplayer"):
        rel = STRATEGY_BUNDLE_RELS[name]
        raw = existing.get(rel)
        if raw is None and (path := resolver.resolve_resource(rel)).is_file():
            raw = path.read_bytes()
        if raw is None:
            continue
        tracks = json.loads(raw.decode("utf-8")).get("tracks") or {}
        if decoded.track in (tracks.get(decoded.city) or {}):
            targets.append(rel)
    return targets


def import_route_share(
    code: str,
    bundle_root: str | Path,
    data_root: str | Path,
    *,
    target_bundle: str = "auto",
) -> dict[str, Any]:
    """Verify a share code and atomically write pure-data overrides under ``data_root/route_overrides/``."""
    b_root = Path(bundle_root).resolve()
    d_root = Path(data_root).resolve()
    d_root.mkdir(parents=True, exist_ok=True)
    try:
        decoded = decode_share_code(code)
        files_map = _load_existing_overrides(d_root)
        resolver = ResourceResolver(b_root, d_root)
        written_targets: list[str] = []
        if decoded.kind == KIND_DAILY_LOOT:
            base = (
                json.loads(files_map[LOOT_RULES_REL].decode("utf-8"))
                if LOOT_RULES_REL in files_map
                else _read_json_file(resolver.resolve_resource(LOOT_RULES_REL))
            )
            files_map[LOOT_RULES_REL] = _merge_loot_rules(base, decoded)
            written_targets.append(LOOT_RULES_REL)
        else:
            for rel in _select_strategy_targets(resolver, files_map, decoded, target_bundle):
                if rel in files_map:
                    base = json.loads(files_map[rel].decode("utf-8"))
                elif (path := resolver.resolve_resource(rel)).is_file():
                    base = _read_json_file(path)
                else:
                    base = {
                        "schema_version": 2, "format": STRATEGY_V2_BUNDLE_FORMAT,
                        "total_tracks": 0, "status_counts": {}, "aliases": {}, "tracks": {},
                    }
                files_map[rel] = _merge_strategy_bundle(base, decoded, rel)
                written_targets.append(rel)
        pack_ver = f"route-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{decoded.sha256[:8]}"
        status = _commit_override_files(d_root, files_map, pack_ver)
        _record_route_state(d_root, decoded, written_targets, pack_ver)
        log("PKG", 10, "route_share_imported", kind=decoded.kind, actions=decoded.action_count, version=pack_ver)
        return {"ok": True, "targets": written_targets, "override": status, **decoded.summary_dict()}
    except Exception as exc:
        log("PKG", 11, "route_share_rejected", error=type(exc).__name__, reason=str(exc)[:120])
        raise


def reset_route_overrides(data_root: str | Path) -> dict[str, Any]:
    """One-click atomic removal of ``data_root/route_overrides/`` and route-share state, restoring builtin defaults."""
    d_root = Path(data_root).resolve()
    layer = d_root / "route_overrides"
    if layer.is_symlink():
        layer.unlink()
    elif layer.exists():
        trash = d_root / f".routes_reset_{os.urandom(8).hex()}"
        os.replace(layer, trash)
        shutil.rmtree(trash)
    panel = rule_pack_panel_status(d_root)
    state_path = d_root / ROUTE_SHARE_STATE_REL
    if state_path.exists() or state_path.is_symlink():
        state_path.unlink(missing_ok=True)
    log("PKG", 12, "route_share_reset")
    return {"ok": True, "override": override_status(d_root, routes=True), "panel": panel}


def route_override_status(data_root: str | Path) -> dict[str, Any]:
    """Return combined ``override_status`` and recorded imported route-share metadata."""
    d_root = Path(data_root).resolve()
    ov = override_status(d_root, routes=True)
    routes: list[dict[str, Any]] = []
    state_path = d_root / ROUTE_SHARE_STATE_REL
    if ov["active"] and ov["valid"] and state_path.is_file() and not state_path.is_symlink():
        try:
            doc = json.loads(state_path.read_text(encoding="utf-8"))
            if (isinstance(doc, dict) and doc.get("schema_version") == 1
                    and doc.get("pack_version") == ov["pack_version"]
                    and isinstance(doc.get("routes"), list) and all(isinstance(r, dict) for r in doc["routes"])):
                routes = doc["routes"]
        except (OSError, ValueError):
            routes = []
    return {"override": ov, "imported_routes": routes, "count": len(routes)}


def export_current_route_share(bundle_root: str | Path, data_root: str | Path) -> dict[str, Any]:
    """Rebuild the most recent active import from its verified resource, never from clipboard history."""
    root = Path(data_root).resolve()
    state = route_override_status(root)
    if not state["imported_routes"]:
        raise ValueError("no active route import")
    entry = state["imported_routes"][-1]
    targets = entry.get("targets")
    if (entry.get("pack_version") != state["override"]["pack_version"] or not isinstance(targets, list)
            or not targets or not entry.get("city") or not entry.get("track")):
        raise ValueError("route state changed")
    kind, rel = entry.get("kind"), targets[0]
    source = next((key for key, path in STRATEGY_BUNDLE_RELS.items() if path == rel), None)
    if not ((kind == KIND_DAILY_LOOT and rel == LOOT_RULES_REL) or (kind == KIND_STRATEGY_V2 and source)):
        raise ValueError("invalid active route target")
    exported = export_route_share(
        bundle_root, data_root=root, kind=kind, event_id=entry.get("event_id"), city=entry["city"],
        track=entry["track"], variant_key=entry.get("variant_key"), strategy_source=source or "all",
    )
    # A reset or an intervening rule update must not silently export a built-in route.
    identity = ("kind", "city", "track", "route_id", "variant_key", "action_count")
    if (Path(exported["source_path"]) != root / "route_overrides" / rel
            or any(entry.get(k) != exported.get(k) for k in identity)
            or entry.get("event_id") is not None and exported.get("event_id") != entry["event_id"]
            or route_override_status(root) != state):
        raise ValueError("route state changed")
    return exported


__all__ = [
    "CODEC_ZLIB", "DecodedRouteShare", "FORBIDDEN_EXEC_KEYS", "KIND_DAILY_LOOT",
    "KIND_STRATEGY_V2", "LOOT_RULES_REL", "MAX_ACTIONS", "MAX_PAYLOAD_BYTES",
    "MAX_SHARE_CODE_CHARS", "MAX_WIRE_BYTES", "PROTOCOL_VERSION", "ROUTE_SHARE_STATE_REL",
    "SHARE_FORMAT", "SHARE_PREFIX", "STRATEGY_BUNDLE_RELS", "VALID_LOOT_OPS",
    "VALID_STRATEGY_V2_ACTIONS", "WIRE_MAGIC", "build_loot_share_payload",
    "build_strategy_share_payload", "decode_share_code", "encode_share_code",
    "export_current_route_share", "export_route_share", "import_route_share", "reset_route_overrides",
    "route_override_status", "validate_route_share_payload", "verify_share_code",
]
