"""Independently verify each route, rule and built-in resource layer before use."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import struct
import tempfile
from typing import Any, Iterator, Mapping

from ..ma9_log import log
from .. import ma9_pack

ALLOWED_PREFIXES: tuple[str, ...] = ("data/generated/", "data/sources/", "resource/image/")
ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".json", ".png", ".txt"})
FORBIDDEN_EXTENSIONS: frozenset[str] = frozenset({
    ".py", ".pyc", ".pyo", ".pyd", ".so", ".dex", ".dll", ".exe",
    ".bat", ".cmd", ".ps1", ".sh", ".jar", ".apk", ".npz", ".onnx",
})
FORBIDDEN_PATHS = frozenset({"data/generated/user_garage_catalog_overlay.json",
                             "data/generated/telemetry.json", "config/telemetry.json"})
HUNT_RULES = "data/sources/hunt_rules.json"
ROUTE_PATHS = frozenset({HUNT_RULES, "data/sources/daily_loot_rules.json", "data/generated/all_261_strategies_v2.json",
                         "data/generated/gauntlet_strategies_v2.json", "data/generated/multiplayer_strategies_v2.json"})
FORBIDDEN_JSON_KEYS: frozenset[str] = frozenset({
    "__class__", "python", "exec", "eval", "subprocess", "command_line", "shell_cmd",
})
VALID_LOOT_OPS: frozenset[str] = frozenset({"nitro", "hold", "tap_cut", "swipe_left", "swipe_right"})

MAX_RESOURCE_BYTES = 16 * 1024 * 1024
MAX_PACK_FILES = 512
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"\x00\x00\x00\x00IEND\xaeB`\x82"
_ZIP_MAGIC = b"PK\x03\x04"
_MA9P_MAGIC = b"MA9P"

def normalize_rel_path(rel_path: str | Path) -> str:
    """Normalize and validate a pure-data relative resource path against the strict allowlist."""
    raw = str(rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.endswith("/") or ":" in raw or "\x00" in raw:
        raise ValueError(f"illegal resource path: {rel_path!r}")
    parts = raw.split("/")
    if any(not p or p in (".", "..") for p in parts):
        raise ValueError(f"path traversal rejected: {rel_path!r}")
    norm = raw.removeprefix("assets/") if raw.startswith("assets/resource/image/") else raw
    ext = PurePosixPath(norm).suffix.lower()
    if ext in FORBIDDEN_EXTENSIONS or ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"forbidden resource extension in {norm!r}")
    if not any(norm.startswith(prefix) for prefix in ALLOWED_PREFIXES):
        raise ValueError(f"resource outside allowed prefixes: {norm!r}")
    if norm.casefold() in FORBIDDEN_PATHS or parts[-1].casefold() == "telemetry.json":
        raise ValueError(f"protected/personal resource forbidden: {norm!r}")
    return norm

def _validate_png_bytes(norm: str, data: bytes) -> None:
    if len(data) < 45 or not data.startswith(_PNG_SIG) or not data.endswith(_PNG_IEND):
        raise ValueError(f"invalid PNG signature or IEND trailer: {norm}")
    ihdr_len, ihdr_type = struct.unpack(">I4s", data[8:16])
    if ihdr_len != 13 or ihdr_type != b"IHDR":
        raise ValueError(f"missing PNG IHDR header: {norm}")
    width, height, bit_depth = struct.unpack(">IIB", data[16:25])
    if not (1 <= width <= 4096 and 1 <= height <= 4096 and bit_depth in (1, 2, 4, 8, 16)):
        raise ValueError(f"invalid PNG geometry ({width}x{height}@{bit_depth}): {norm}")

def _scan_forbidden_keys(obj: Any, depth: int = 0) -> None:
    if depth > 24:
        raise ValueError("JSON nesting too deep")
    if isinstance(obj, dict):
        bad = set(obj) & FORBIDDEN_JSON_KEYS
        if bad:
            raise ValueError(f"forbidden JSON keys: {sorted(bad)}")
        for val in obj.values():
            _scan_forbidden_keys(val, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _scan_forbidden_keys(item, depth + 1)

def _validate_loot_actions(actions: Any, key: str) -> None:
    if not isinstance(actions, list) or not actions:
        raise ValueError(f"empty loot route actions: {key}")
    for act in actions:
        if (not isinstance(act, dict) or act.get("op") not in VALID_LOOT_OPS
                or type(act.get("progress")) is not int or not (0 <= act["progress"] <= 100)
                or not isinstance(act.get("ms"), (int, float))):
            raise ValueError(f"invalid loot action in route {key}")

def _validate_loot_rules_schema(doc: Mapping[str, Any]) -> None:
    week, routes = doc.get("week"), doc.get("routes")
    if (doc.get("schema_version") != 1 or not isinstance(week, list) or len(week) != 7
            or not isinstance(routes, dict) or not routes):
        raise ValueError("invalid daily_loot_rules top-level schema")
    for item in week:
        if (not isinstance(item, list) or len(item) != 3
                or not isinstance(item[0], str) or not item[0]
                or not isinstance(item[1], str) or not item[1]
                or type(item[2]) is not int or item[2] <= 0):
            raise ValueError("invalid daily_loot_rules week entry")
    for key, route in routes.items():
        if not isinstance(route, dict) or type(route.get("event_id")) is not int:
            raise ValueError(f"invalid loot route entry: {key}")
        _validate_loot_actions(route.get("actions"), str(key))
        variants = route.get("variants")
        if variants is not None:
            if not isinstance(variants, dict):
                raise ValueError(f"invalid loot route variants: {key}")
            for v_key, v_spec in variants.items():
                if not isinstance(v_spec, dict):
                    raise ValueError(f"invalid loot variant {key}.{v_key}")
                _validate_loot_actions(v_spec.get("actions"), f"{key}.{v_key}")

def _validate_mp_reward_pools_schema(doc: Mapping[str, Any]) -> None:
    pools = doc.get("pools")
    if doc.get("schema_version") != 1 or not isinstance(pools, list) or not pools:
        raise ValueError("invalid mp_reward_pools top-level schema")
    for pool in pools:
        if (not isinstance(pool, dict)
                or not isinstance(pool.get("id"), str) or not pool["id"].strip()
                or pool.get("kind") not in ("blueprint", "decal")
                or not isinstance(pool.get("title"), str) or not pool["title"].strip()
                or not isinstance(pool.get("candidates"), list) or not pool["candidates"]):
            raise ValueError("invalid mp_reward_pools pool entry")
        for cand in pool["candidates"]:
            cid = cand.get("id") if isinstance(cand, dict) else None
            if not isinstance(cid, str) or not re.fullmatch(r"car_[0-9a-f]{16}", cid):
                raise ValueError(f"invalid mp_reward_pools candidate id: {cid!r}")

def _validate_json_bytes(norm: str, data: bytes) -> None:
    if norm.casefold() in {"data/sources/event_playbooks.json", "data/sources/vehicle_name_aliases.json"}:
        from .event_playbooks import parse_resource
        _scan_forbidden_keys(parse_resource(norm.casefold(), data))
        return
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"invalid UTF-8 JSON in {norm}: {type(exc).__name__}") from exc
    if norm == HUNT_RULES:
        if not isinstance(doc, (dict, list)):
            raise ValueError("hunt_rules must be a JSON object or list")
    elif not isinstance(doc, dict) or not doc:
        raise ValueError(f"JSON root must be a non-empty object: {norm}")
    _scan_forbidden_keys(doc)
    name = PurePosixPath(norm).name
    if "strategies" in name:
        tracks = doc.get("tracks")
        if (doc.get("schema_version") not in (1, 2) or not isinstance(tracks, dict) or not tracks
                or not all(isinstance(v, dict) for v in tracks.values())):
            raise ValueError(f"invalid strategy bundle schema: {norm}")
    elif name == "multiplayer_tracks.json":
        if doc.get("schema_version") != 1 or not isinstance(doc.get("tracks"), list) or not doc["tracks"]:
            raise ValueError("invalid multiplayer_tracks schema")
    elif name == "daily_loot_rules.json":
        _validate_loot_rules_schema(doc)
    elif name.casefold() == "event_semantics.json":
        from .semantic_catalog import validate_event_semantics_schema
        validate_event_semantics_schema(doc)
    elif name == "live_events.json":
        from .live_events import validate_live_events_schema
        validate_live_events_schema(doc)
    elif name == "mp_reward_pools.json":
        _validate_mp_reward_pools_schema(doc)
    elif name == "vehicle_catalog.json":
        if not isinstance(doc.get("vehicles"), list) or not doc["vehicles"]:
            raise ValueError("invalid vehicle_catalog schema")

def validate_resource_payload(rel_path: str, data: bytes) -> None:
    """Validate raw file bytes against size, format, and domain schema rules."""
    norm = normalize_rel_path(rel_path)
    if not isinstance(data, (bytes, bytearray)) or not (0 < len(data) <= MAX_RESOURCE_BYTES):
        raise ValueError(f"resource size out of bounds: {norm}")
    raw = bytes(data)
    ext = PurePosixPath(norm).suffix.lower()
    if ext == ".png":
        _validate_png_bytes(norm, raw)
    elif ext == ".json":
        _validate_json_bytes(norm, raw)
    elif ext == ".txt":
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"invalid UTF-8 text: {norm}") from exc
        if "\x00" in decoded:
            raise ValueError(f"NUL byte in text resource: {norm}")

def validate_manifest_dict(doc: Any) -> dict[str, dict[str, Any]]:
    """Validate ``overrides/manifest.json`` and return normalized ``files`` entries."""
    if not isinstance(doc, dict) or doc.get("schema_version") != 1:
        raise ValueError("manifest schema_version must be 1")
    version = doc.get("pack_version")
    if not isinstance(version, str) or not _SAFE_VERSION_RE.fullmatch(version):
        raise ValueError(f"invalid manifest pack_version: {version!r}")
    created = doc.get("created_at")
    if not isinstance(created, str) or not created.strip():
        raise ValueError("manifest created_at missing")
    for opt in ("min_app_version", "min_engine_version"):
        ov = doc.get(opt)
        if ov is not None and (not isinstance(ov, str) or not _SAFE_VERSION_RE.fullmatch(ov)):
            raise ValueError(f"invalid manifest {opt}: {ov!r}")
    files = doc.get("files")
    if not isinstance(files, dict) or not (0 < len(files) <= MAX_PACK_FILES):
        raise ValueError("manifest files must be a non-empty mapping within cap")
    normalized: dict[str, dict[str, Any]] = {}
    for rel, meta in files.items():
        norm = normalize_rel_path(rel)
        if norm in normalized or not isinstance(meta, dict):
            raise ValueError(f"duplicate or invalid manifest file entry: {rel!r}")
        digest, size = meta.get("sha256"), meta.get("size")
        if (not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest)
                or type(size) is not int or not (0 < size <= MAX_RESOURCE_BYTES)):
            raise ValueError(f"invalid sha256/size in manifest for {norm}")
        normalized[norm] = {"sha256": digest, "size": size}
    return normalized

def build_override_pack(files: Mapping[str, bytes | Path], out_path: str | Path, *, pack_version: str,
                        min_engine_version: str = "1", min_app_version: str | None = None,
                        compress: bool = True, created_at: str | None = None) -> dict[str, Any]:
    """Build a verified offline ``MA9P`` v1 pure-data override pack from ``{rel_path: bytes|Path}``."""
    if not isinstance(pack_version, str) or not _SAFE_VERSION_RE.fullmatch(pack_version):
        raise ValueError(f"invalid pack_version: {pack_version!r}")
    if not files or len(files) > MAX_PACK_FILES:
        raise ValueError("override pack requires 1..512 pure-data files")
    dest = Path(out_path).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    manifest_files: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp_src:
        stage = Path(tmp_src)
        for rel, payload in sorted(files.items()):
            norm = normalize_rel_path(rel)
            if norm in manifest_files:
                raise ValueError(f"duplicate resource path: {norm}")
            raw = Path(payload).read_bytes() if isinstance(payload, Path) else bytes(payload)
            validate_resource_payload(norm, raw)
            target = stage / norm
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            manifest_files[norm] = {"sha256": sha256(raw).hexdigest(), "size": len(raw)}
        manifest = {"schema_version": 1, "pack_version": pack_version,
                    "min_engine_version": str(min_engine_version or "1"),
                    "created_at": created_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "files": manifest_files}
        if min_app_version is not None:
            manifest["min_app_version"] = str(min_app_version)
        validate_manifest_dict(manifest)
        (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")
        ma9_pack.build_pack(stage, dest, compress=compress)
    return manifest

def extract_verified_pack_entries(pack_file: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Verify and extract manifest + pure-data payloads from a ZIP or ``MA9P`` v1 rule pack."""
    with pack_file.open("rb") as fh:
        head = fh.read(4)
    if head == _ZIP_MAGIC:
        from .resource_updater import extract_verified_zip_entries
        return extract_verified_zip_entries(pack_file)
    if head != _MA9P_MAGIC:
        raise ValueError("unsupported override pack header")
    ok, errors = ma9_pack.verify_pack(pack_file)
    if not ok:
        raise ValueError(f"MA9P pack integrity failed: {'; '.join(errors[:3])}")
    paths = ma9_pack.read_meta(pack_file).get("paths") or []
    if "manifest.json" not in paths:
        raise ValueError("override pack missing manifest.json")
    manifest = json.loads(ma9_pack.read_entry(pack_file, "manifest.json").decode("utf-8"))
    expected_files = validate_manifest_dict(manifest)
    payloads: dict[str, bytes] = {}
    for entry_name in paths:
        if entry_name == "manifest.json":
            continue
        try:
            raw = ma9_pack.read_entry(pack_file, entry_name)
        except IsADirectoryError:
            continue
        norm = normalize_rel_path(entry_name)
        if norm not in expected_files:
            raise ValueError(f"unlisted file in override pack: {entry_name}")
        spec = expected_files[norm]
        if len(raw) != spec["size"] or sha256(raw).hexdigest() != spec["sha256"]:
            raise ValueError(f"digest/size mismatch in pack for {norm}")
        validate_resource_payload(norm, raw)
        payloads[norm] = raw
    if payloads.keys() != expected_files.keys():
        raise ValueError(f"override pack missing declared files: {sorted(expected_files.keys() - payloads.keys())}")
    manifest["files"] = expected_files
    return manifest, payloads
_extract_verified_pack_entries = extract_verified_pack_entries

def _atomic_swap_directory(staging: Path, target: Path) -> None:
    backup = target.parent / f".overrides_backup_{os.getpid()}_{os.urandom(4).hex()}"
    had_old = target.exists()
    if had_old:
        os.replace(target, backup)
    try:
        os.replace(staging, target)
    except Exception:
        if had_old and backup.exists() and not target.exists():
            os.replace(backup, target)
        raise
    finally:
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)

def install_override_pack(pack_bytes_or_path: bytes | bytearray | memoryview | str | Path,
                          data_root: str | Path) -> dict[str, Any]:
    """Validate and atomically install a pure-data ``MA9P`` override pack into ``<data_root>/overrides``."""
    root = Path(data_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    temp_pack: Path | None = None
    staging = root / f".overrides_staging_{os.getpid()}_{os.urandom(4).hex()}"
    try:
        if isinstance(pack_bytes_or_path, (bytes, bytearray, memoryview)):
            raw_pack = bytes(pack_bytes_or_path)
            if not (0 < len(raw_pack) <= MAX_RESOURCE_BYTES * 4):
                raise ValueError("override pack byte size out of bounds")
            with tempfile.NamedTemporaryFile(dir=root, suffix=".ma9p.tmp", delete=False) as tf:
                tf.write(raw_pack)
                temp_pack = Path(tf.name)
            pack_path = temp_pack
        else:
            pack_path = Path(pack_bytes_or_path).resolve()
            if not pack_path.is_file() or pack_path.is_symlink():
                raise ValueError("override pack path does not exist or is a symlink")
        manifest, payloads = _extract_verified_pack_entries(pack_path)
        staging.mkdir(parents=True, exist_ok=False)
        for norm, content in payloads.items():
            dst = staging / norm
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)
        (staging / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", "utf-8")
        _atomic_swap_directory(staging, root / "overrides")
        log("PKG", 2, "override_installed", version=manifest["pack_version"], files=len(payloads))
        return override_status(root)
    except Exception as exc:
        log("PKG", 4, "override_rejected", error=type(exc).__name__, reason=str(exc)[:120])
        raise
    finally:
        if temp_pack is not None:
            temp_pack.unlink(missing_ok=True)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

def _inactive_status(valid: bool, warnings: list[str] | None = None) -> dict[str, Any]:
    return {"active": False, "valid": valid, "pack_version": "builtin",
            "created_at": None, "file_count": 0, "warnings": list(warnings or ())}

def override_status(data_root: str | Path, *, routes=False) -> dict[str, Any]:
    """Inspect ``<data_root>/overrides`` and return active rule-pack version, file count, and alerts."""
    overrides = Path(data_root).resolve() / ("route_overrides" if routes else "overrides")
    if not overrides.exists():
        return _inactive_status(True)
    warnings: list[str] = []
    if overrides.is_symlink() or not overrides.is_dir():
        return _inactive_status(False, ["overrides_dir_invalid_or_symlink"])
    manifest_path = overrides / "manifest.json"
    try:
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise ValueError("manifest_missing")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = validate_manifest_dict(manifest)
        if routes and not files.keys() <= ROUTE_PATHS:
            raise ValueError("not_route_data")
    except Exception as exc:
        return _inactive_status(False, [f"manifest_invalid:{exc}"])
    actual_files = [p for p in overrides.rglob("*") if p != manifest_path and (p.is_file() or p.is_symlink())]
    seen_norms: set[str] = set()
    valid_count = 0
    for disk_file in sorted(actual_files):
        rel = disk_file.relative_to(overrides).as_posix()
        if disk_file.is_symlink():
            warnings.append(f"symlink_rejected:{rel}")
            continue
        try:
            norm = normalize_rel_path(rel)
        except ValueError as exc:
            warnings.append(f"unlisted_or_forbidden:{rel}:{exc}")
            continue
        if norm not in files:
            warnings.append(f"unlisted_file:{norm}")
            continue
        seen_norms.add(norm)
        if disk_file.stat().st_size > MAX_RESOURCE_BYTES or not disk_file.resolve().is_relative_to(overrides):
            warnings.append(f"invalid_resource:{norm}")
            continue
        raw, spec = disk_file.read_bytes(), files[norm]
        if len(raw) != spec["size"] or sha256(raw).hexdigest() != spec["sha256"]:
            warnings.append(f"hash_mismatch:{norm}")
            continue
        try:
            validate_resource_payload(norm, raw)
            valid_count += 1
        except ValueError as exc:
            warnings.append(f"schema_invalid:{norm}:{exc}")
    warnings.extend(f"missing_file:{missing}" for missing in sorted(set(files) - seen_norms))
    ok = not warnings and valid_count == len(files)
    return {"active": ok, "valid": ok, "pack_version": manifest["pack_version"] if ok else "builtin",
            "declared_version": manifest["pack_version"], "created_at": manifest.get("created_at"),
            "min_app_version": manifest.get("min_app_version"), "file_count": valid_count if ok else 0,
            "warnings": warnings}

def _safe_resource_path(root: Path, path: Path) -> bool:
    try:
        return (path.is_relative_to(root) and ".." not in path.parts
                and not path.is_symlink() and path.resolve() == path)
    except (OSError, RuntimeError, ValueError):
        return False

def _relative_image_path(value: str | Path) -> PurePosixPath:
    path = PurePosixPath(str(value).replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or ":" in str(path) or "\x00" in str(path):
        raise ValueError(f"illegal image path: {value!r}")
    return path

@dataclass(frozen=True)
class ResourceImageDir:
    """Hashable merged image folder with per-file verification and fallback."""
    resolver: "ResourceResolver"
    prefix: str = "resource/image"
    pack_tag: str = "builtin"

    name = property(lambda self: PurePosixPath(self.prefix).name)
    stem = property(lambda self: PurePosixPath(self.prefix).stem)
    suffix = property(lambda self: PurePosixPath(self.prefix).suffix)
    parts = property(lambda self: PurePosixPath(self.prefix).parts)

    @property
    def parent(self) -> ResourceImageDir:
        return ResourceImageDir(self.resolver, PurePosixPath(self.prefix).parent.as_posix(), self.pack_tag)

    def _directories(self) -> Iterator[Path]:
        override = self.resolver.data_root / "overrides" / _relative_image_path(self.prefix)
        builtin = self.resolver.builtin_dir(self.prefix)
        for root, path in ((self.resolver.bundle_root, builtin), (self.resolver.data_root, override)):
            if _safe_resource_path(root, path) and path.is_dir():
                yield path

    def is_file(self) -> bool:
        try:
            return self.suffix.lower() in ALLOWED_EXTENSIONS and self.resolver.resolve_resource(self.prefix).is_file()
        except (OSError, ValueError):
            return False

    def is_dir(self) -> bool: return any(self._directories())
    def exists(self) -> bool: return self.is_dir() or self.is_file()
    def is_absolute(self) -> bool: return True
    def resolve(self) -> Path: return Path(self).resolve()
    def as_posix(self) -> str: return Path(self).as_posix()
    def __str__(self) -> str: return self.__fspath__()

    def __fspath__(self) -> str:
        path = self.resolver.builtin_dir(_relative_image_path(self.prefix).as_posix())
        if not _safe_resource_path(self.resolver.bundle_root, path):
            raise ValueError(f"unsafe image directory: {self.prefix!r}")
        return os.fspath(path)

    def joinpath(self, *other: str | Path) -> Path | ResourceImageDir:
        joined = _relative_image_path(self.prefix).joinpath(*map(_relative_image_path, other))
        child = ResourceImageDir(self.resolver, joined.as_posix(), self.pack_tag)
        if child.suffix.lower() in ALLOWED_EXTENSIONS:
            path = self.resolver.resolve_resource(child.prefix)
            if path.is_file() or not child.is_dir():
                return path
        return child
    __truediv__ = joinpath

    def iterdir(self): return self.glob("*")
    def rglob(self, pattern: str): return self.glob(f"**/{_relative_image_path(pattern)}")

    def glob(self, pattern: str) -> Iterator[Path | ResourceImageDir]:
        matches = self._glob(pattern)
        return iter(dict.fromkeys(matches)) if pattern.count("**") > 1 else matches

    def _glob(self, pattern: str):
        # Match one level at a time so intermediate links are never traversed.
        head, *rest = _relative_image_path(pattern).parts
        if head == "**" and self.is_dir():
            yield from self._glob("/".join(rest)) if rest else (self,)
        mask = "*" if head == "**" else head
        names = {p.name for d in self._directories() for p in d.glob(mask)
                 if (head != "**" and not rest) or p.is_dir()}
        for name in sorted(names):
            try:
                child = self / name
            except ValueError:
                continue
            if head == "**" or rest:
                if isinstance(child, ResourceImageDir) and child.is_dir():
                    yield from child._glob(pattern if head == "**" else "/".join(rest))
            elif child.exists():
                yield child

@dataclass(eq=True, frozen=True)
class ResourceResolver:
    """Fail-closed pure-data resource resolver between overrides and bundle_root."""
    bundle_root: Path
    data_root: Path
    _fallbacks: list[str] = field(default_factory=list, compare=False, hash=False, repr=False)

    def __init__(self, bundle_root: str | Path, data_root: str | Path | None = None):
        object.__setattr__(self, "bundle_root", Path(bundle_root).resolve())
        object.__setattr__(self, "data_root", Path(data_root).resolve() if data_root is not None else self.bundle_root)
        object.__setattr__(self, "_fallbacks", [])

    fallbacks = property(lambda self: tuple(self._fallbacks))

    def builtin_dir(self, rel_dir: str) -> Path:
        clean = rel_dir.replace("\\", "/").strip("/")
        direct, alt = self.bundle_root / clean, self.bundle_root / "assets" / clean
        image = clean == "resource/image" or clean.startswith("resource/image/")
        return alt if image and not direct.exists() and alt.exists() else direct

    def builtin_path(self, norm: str) -> Path:
        direct = self.bundle_root / norm
        if norm == "data/sources/event_semantics.json" and not direct.is_file():
            return self.bundle_root / "agent/ma9_agent" / norm
        if norm.startswith("resource/image/"):
            for path in (direct, self.bundle_root / "assets" / norm):
                if path.is_file() and _safe_resource_path(self.bundle_root, path):
                    return path
            if not _safe_resource_path(self.bundle_root, direct):
                raise ValueError(f"unsafe builtin image: {norm!r}")
        return direct

    def _note_fallback(self, norm: str, reason: str) -> Path:
        msg = f"{norm}:{reason}"
        if msg not in self._fallbacks:
            self._fallbacks.append(msg)
        log("PKG", 3, "override_fallback", path=norm, reason=reason[:96])
        return self.builtin_path(norm)

    def resolve_resource(self, rel_path: str | Path) -> Path:
        """Resolve a whitelisted data/image path, falling back to ``bundle_root`` on any anomaly."""
        norm = normalize_rel_path(rel_path)
        builtin = self.builtin_path(norm)
        if norm in ROUTE_PATHS:
            route = self._layer(norm, self.data_root / "route_overrides", builtin, routes=True)
            if route != builtin:
                return route
        return self._layer(norm, self.data_root / "overrides", builtin)

    def _layer(self, norm, overrides, builtin, *, routes=False):
        if not overrides.exists():
            return builtin
        if not _safe_resource_path(self.data_root, overrides) or not overrides.is_dir():
            return self._note_fallback(norm, "overrides_dir_invalid")
        manifest_path = overrides / "manifest.json"
        try:
            if manifest_path.is_symlink() or not manifest_path.is_file():
                return self._note_fallback(norm, "manifest_missing")
            files = validate_manifest_dict(json.loads(manifest_path.read_text(encoding="utf-8")))
            if routes and not files.keys() <= ROUTE_PATHS:
                raise ValueError("not_route_data")
        except Exception as exc:
            return self._note_fallback(norm, f"manifest_invalid:{type(exc).__name__}")
        if norm not in files:
            return builtin
        candidate = overrides / norm
        try:
            if candidate.is_symlink() or not candidate.is_file():
                return self._note_fallback(norm, "override_file_missing_or_symlink")
            if not _safe_resource_path(overrides, candidate):
                return self._note_fallback(norm, "override_path_escape")
            if candidate.stat().st_size > MAX_RESOURCE_BYTES:
                return self._note_fallback(norm, "resource_too_large")
            raw, spec = candidate.read_bytes(), files[norm]
            if len(raw) != spec["size"] or sha256(raw).hexdigest() != spec["sha256"]:
                return self._note_fallback(norm, "sha256_mismatch")
            validate_resource_payload(norm, raw)
            return candidate
        except Exception as exc:
            return self._note_fallback(norm, f"validation_failed:{type(exc).__name__}")

    def image_dir(self) -> Path | ResourceImageDir:
        """Return a template folder proxy when overrides exist, or plain builtin ``Path`` otherwise."""
        overrides = self.data_root / "overrides"
        if not overrides.exists():
            return self.builtin_dir("resource/image")
        manifest_path = overrides / "manifest.json"
        try:
            safe = _safe_resource_path(self.data_root, manifest_path) and manifest_path.is_file()
            tag = sha256(manifest_path.read_bytes()).hexdigest()[:12] if safe else "invalid"
        except OSError:
            tag = "invalid"
        return ResourceImageDir(self, "resource/image", tag)

def resolve_resource(rel_path: str | Path, *, bundle_root: str | Path,
                     data_root: str | Path | None = None) -> Path:
    return ResourceResolver(bundle_root, data_root).resolve_resource(rel_path)

__all__ = [
    "ALLOWED_EXTENSIONS", "ALLOWED_PREFIXES", "ResourceImageDir", "ResourceResolver",
    "build_override_pack", "extract_verified_pack_entries", "install_override_pack",
    "normalize_rel_path", "override_status", "resolve_resource", "validate_manifest_dict", "validate_resource_payload",
]
