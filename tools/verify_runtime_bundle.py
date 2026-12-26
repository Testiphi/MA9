#!/usr/bin/env python3
"""Contract verifier and archive fetcher for ``deps/runtime-bundle``.

Eliminates implicit black-box binary assumptions by validating local or fetched
runtime bundles against the tracked lockfile ``deps/runtime_bundle_manifest.json``
(which records ONLY relative POSIX paths, byte sizes, SHA-256 digests, and purpose
descriptions — never binary payloads or machine-local paths) and cross-checking
against ``tools/build_baseline_package.py`` and ``agent/ma9_agent/ocr_models.py``.

Modes:
  --check           Read-only integrity check of local ``deps/runtime-bundle``
                    against ``deps/runtime_bundle_manifest.json`` + repo pins.
  --check-contract  Validate ``deps/runtime_bundle_manifest.json`` schema and
                    cross-check all pinned SHA-256 digests against repo sources
                    (for cloud CI runners without local binary bundles).
  --fetch-url URL   Download a self-hosted/private ``.zip`` or ``.tar*`` archive,
                    safely extract into an isolated staging directory, verify
                    every manifest file's byte size and SHA-256 fail-closed, and
                    atomically populate ``deps/runtime-bundle``.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tarfile
import tempfile
from typing import Any, Callable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "deps/runtime_bundle_manifest.json"
DEFAULT_BUNDLE_DIR = REPO_ROOT / "deps/runtime-bundle"
DEFAULT_TOKEN_ENV = "MA9_RUNTIME_BUNDLE_TOKEN"

SCHEMA_VERSION = 1
BUNDLE_NAME = "ma9-win-x64-runtime-bundle"
ALLOWED_TOP_DIRS = frozenset({"native-cohort", "mfa-skeleton"})
IGNORED_LEGACY_EXTRAS = frozenset({"bundle_manifest.json"})

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "user_garage_catalog_overlay.json",
    "garage.json",
    "webhook",
    "player-stop.json",
    "e:\\",
    "e:/",
    "c:\\users\\",
    "c:/users/",
)

# Exact purpose catalog for runtime-bundle files so every locked artifact is self-documenting.
_EXACT_PURPOSES: dict[str, str] = {
    "native-cohort/MaaFramework.dll": (
        "Pinned MaaFramework v5.13.0+ma9-focus-atomic core engine DLL (win-x64)"
    ),
    "native-cohort/MaaAdbControlUnit.dll": (
        "Pinned MaaFramework ADB controller unit native DLL (win-x64)"
    ),
    "native-cohort/MaaUtils.dll": (
        "Pinned MaaFramework shared utilities native DLL (win-x64)"
    ),
    "native-cohort/MaaAgentClient.dll": (
        "Pinned MaaFramework IPC Agent client native DLL (win-x64)"
    ),
    "native-cohort/MaaAgentServer.dll": (
        "Pinned MaaFramework IPC Agent server native DLL (win-x64)"
    ),
    "native-cohort/MaaToolkit.dll": (
        "Pinned MaaFramework toolkit native DLL (win-x64)"
    ),
    "native-cohort/host_witness_1600.dll": (
        "Pinned MA9 host frame-witness plugin DLL (1600x900/1920x1080 support, staged as plugins/host_witness.dll)"
    ),
    "native-cohort/host_witness.dll": (
        "Legacy 1280px MA9 host frame-witness plugin DLL retained alongside host_witness_1600.dll"
    ),
    "native-cohort/fullreceipt.json": (
        "MaaFramework v5.13.0+ma9-focus-atomic build provenance and static PE audit receipt"
    ),
    "mfa-skeleton/MFAAvalonia.exe": (
        "MFAAvalonia desktop GUI launcher executable (win-x64)"
    ),
    "mfa-skeleton/MFAAvalonia.dll": (
        "MFAAvalonia desktop GUI primary managed entry assembly"
    ),
    "mfa-skeleton/MFAAvalonia.deps.json": (
        ".NET dependency graph manifest for MFAAvalonia"
    ),
    "mfa-skeleton/MFAAvalonia.runtimeconfig.json": (
        ".NET runtime configuration for MFAAvalonia"
    ),
    "mfa-skeleton/libloader.dll": (
        "MFAAvalonia native library loader bootstrap DLL (win-x64)"
    ),
    "mfa-skeleton/appsettings.json": (
        "MFAAvalonia default application settings template"
    ),
    "mfa-skeleton/ma9-selection.exe": (
        "Standalone MA9 vehicle selection strategy GUI editor executable (win-x64)"
    ),
    "mfa-skeleton/LICENSE": (
        "MFAAvalonia upstream open-source license file"
    ),
    "mfa-skeleton/NOTICE": (
        "MFAAvalonia upstream third-party attribution notice"
    ),
    "mfa-skeleton/config/config.json": (
        "MFAAvalonia baseline UI card layout and client configuration template"
    ),
    "mfa-skeleton/config/maa_option.json": (
        "MaaFramework runtime option defaults for MFAAvalonia"
    ),
    "mfa-skeleton/resource/model/ocr/det.onnx": (
        "Primary PP-OCRv5 text detection ONNX model shared by zh_cn and english_v4"
    ),
    "mfa-skeleton/resource/model/ocr/rec.onnx": (
        "Primary PP-OCRv5 Chinese/multilingual text recognition ONNX model"
    ),
    "mfa-skeleton/resource/model/ocr/keys.txt": (
        "Primary PP-OCRv5 character vocabulary dictionary"
    ),
    "mfa-skeleton/resource/model/ocr/english_v4/det.onnx": (
        "Pinned PP-OCRv4 English vehicle/HUD text detection ONNX model"
    ),
    "mfa-skeleton/resource/model/ocr/english_v4/rec.onnx": (
        "Pinned PP-OCRv4 English vehicle/HUD text recognition ONNX model"
    ),
    "mfa-skeleton/resource/model/ocr/english_v4/keys.txt": (
        "Pinned PP-OCRv4 English character vocabulary dictionary (CRLF normalized)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/DirectML.dll": (
        "DirectML GPU-accelerated inference runtime DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/fastdeploy_ppocr_maa.dll": (
        "MaaFramework FastDeploy PP-OCR inference wrapper DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/onnxruntime_maa.dll": (
        "MaaFramework ONNX Runtime inference engine DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/opencv_world4_maa.dll": (
        "MaaFramework OpenCV 4 computer vision runtime DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/MaaCustomControlUnit.dll": (
        "MaaFramework custom controller unit native DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/MaaGamepadControlUnit.dll": (
        "MaaFramework virtual gamepad controller unit native DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/MaaRecordControlUnit.dll": (
        "MaaFramework session recording controller unit native DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/MaaReplayControlUnit.dll": (
        "MaaFramework session replay controller unit native DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/MaaWin32ControlUnit.dll": (
        "MaaFramework Win32 window controller unit native DLL (win-x64)"
    ),
    "mfa-skeleton/runtimes/win-x64/native/ViGEmClient.dll": (
        "ViGEm virtual gamepad bus client native DLL (win-x64)"
    ),
    "mfa-skeleton/libs/MFAAvalonia.Core.dll": (
        "MFAAvalonia core task queue and controller orchestration assembly"
    ),
    "mfa-skeleton/libs/MaaFramework.Binding.dll": (
        "MaaFramework .NET managed C# binding assembly"
    ),
    "mfa-skeleton/libs/MaaFramework.Binding.Native.dll": (
        "MaaFramework .NET native interop binding assembly"
    ),
    "mfa-skeleton/libs/MaaAgentBinary/LICENSE": (
        "MaaAgentBinary Android touch/screencap helper license"
    ),
    "mfa-skeleton/libs/MaaAgentBinary/README.md": (
        "MaaAgentBinary Android device helper documentation"
    ),
    "mfa-skeleton/libs/MaaAgentBinary/maatouch/universal/maatouch": (
        "MaaAgentBinary universal Android maatouch input helper binary"
    ),
}

_NATIVE_LIB_NAMES = frozenset({
    "av_libglesv2.dll",
    "libHarfBuzzSharp.dll",
    "libonigwrap.dll",
    "libSkiaSharp.dll",
    "miniaudio.dll",
    "uiohook.dll",
})


def describe_bundle_file(rel_path: str) -> str:
    """Return a concise, accurate purpose string for a runtime-bundle relative path."""
    if rel_path in _EXACT_PURPOSES:
        return _EXACT_PURPOSES[rel_path]
    p = PurePosixPath(rel_path)
    parts = p.parts
    if len(parts) >= 5 and parts[:3] == ("mfa-skeleton", "libs", "locales"):
        locale = parts[3]
        return f"MFAAvalonia localized satellite resource assembly ({locale}: {p.name})"
    if len(parts) >= 5 and parts[:4] == ("mfa-skeleton", "libs", "MaaAgentBinary", "minitouch"):
        abi = parts[4]
        return f"MaaAgentBinary Android minitouch touch-injection helper ({abi})"
    if len(parts) >= 5 and parts[:4] == ("mfa-skeleton", "libs", "MaaAgentBinary", "minicap"):
        abi = parts[4]
        return f"MaaAgentBinary Android minicap screen-capture helper ({abi}: {p.name})"
    if len(parts) == 3 and parts[:2] == ("mfa-skeleton", "libs"):
        if p.name in _NATIVE_LIB_NAMES:
            return f"MFAAvalonia native graphics/audio/input support library ({p.name})"
        if p.name.startswith(("Avalonia", "Fluent", "SukiUI", "Svg.", "Markdown.Avalonia", "Color")):
            return f"MFAAvalonia Avalonia UI & rendering dependency assembly ({p.name})"
        return f"MFAAvalonia managed .NET runtime dependency assembly ({p.name})"
    if parts and parts[0] == "native-cohort":
        return f"Pinned MaaFramework native cohort artifact ({p.name})"
    return f"MFAAvalonia runtime skeleton artifact ({rel_path})"


def normalize_bundle_rel_path(rel_path: str) -> str:
    """Validate and normalize a relative POSIX path inside ``deps/runtime-bundle``."""
    if not isinstance(rel_path, str) or not rel_path.strip() or "\x00" in rel_path:
        raise ValueError(f"invalid empty or NUL path: {rel_path!r}")
    raw = rel_path.strip().replace("\\", "/")
    if raw.startswith("/") or _DRIVE_RE.match(raw):
        raise ValueError(f"absolute or drive path rejected: {rel_path!r}")
    segments = [seg for seg in raw.split("/") if seg != ""]
    if not segments or any(seg in (".", "..") for seg in segments):
        raise ValueError(f"traversal or dot path segment rejected: {rel_path!r}")
    norm = "/".join(segments)
    low = norm.lower()
    for bad in _FORBIDDEN_SUBSTRINGS:
        if bad in low:
            raise ValueError(f"forbidden/personal path rejected: {rel_path!r}")
    if segments[0] not in ALLOWED_TOP_DIRS:
        raise ValueError(
            f"runtime bundle path must reside under {sorted(ALLOWED_TOP_DIRS)}, got: {norm!r}"
        )
    return norm


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_repo_pins(repo_root: Path) -> dict[str, Any]:
    """Parse hardcoded runtime-bundle pins from repo sources using stdlib AST only."""
    baseline_py = repo_root / "tools/build_baseline_package.py"
    ocr_py = repo_root / "agent/ma9_agent/ocr_models.py"
    if not baseline_py.is_file():
        raise FileNotFoundError(f"missing baseline builder for contract pin check: {baseline_py}")
    if not ocr_py.is_file():
        raise FileNotFoundError(f"missing OCR pin module for contract pin check: {ocr_py}")

    baseline_literals: dict[str, Any] = {}
    wanted_baseline = {
        "FRAMEWORK_VERSION",
        "COHORT_PINS",
        "WITNESS_SHA",
        "COHORT_RECEIPT_SHA",
        "TOP_FILES",
    }
    tree = ast.parse(baseline_py.read_text(encoding="utf-8"), filename=str(baseline_py))
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in wanted_baseline:
                baseline_literals[name] = ast.literal_eval(node.value)

    missing_consts = wanted_baseline - set(baseline_literals)
    if missing_consts:
        raise ValueError(f"could not parse pin constants from {baseline_py.name}: {sorted(missing_consts)}")

    ocr_tree = ast.parse(ocr_py.read_text(encoding="utf-8"), filename=str(ocr_py))
    english_ocr_pins: dict[str, str] | None = None
    for node in ocr_tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "ENGLISH_OCR_PINS":
                english_ocr_pins = ast.literal_eval(node.value)
                break
    if not isinstance(english_ocr_pins, dict) or not english_ocr_pins:
        raise ValueError(f"could not parse ENGLISH_OCR_PINS from {ocr_py.name}")

    return {
        "framework_version": baseline_literals["FRAMEWORK_VERSION"],
        "cohort_pins": baseline_literals["COHORT_PINS"],
        "witness_sha": baseline_literals["WITNESS_SHA"],
        "cohort_receipt_sha": baseline_literals["COHORT_RECEIPT_SHA"],
        "top_files": tuple(baseline_literals["TOP_FILES"]),
        "english_ocr_pins": english_ocr_pins,
    }


def validate_manifest_dict(
    doc: Mapping[str, Any],
    *,
    repo_root: Path | None = REPO_ROOT,
) -> dict[str, dict[str, Any]]:
    """Fail-closed validation of ``deps/runtime_bundle_manifest.json`` and optional repo pins."""
    if not isinstance(doc, Mapping):
        raise ValueError("manifest root must be a JSON object")
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"manifest schema_version must be {SCHEMA_VERSION}, got {doc.get('schema_version')!r}")

    raw_text = json.dumps(dict(doc), ensure_ascii=False).lower()
    for leaked in ("e:\\", "e:/", "c:\\users\\", "c:/users/"):
        if leaked in raw_text:
            raise ValueError(f"machine-local path leaked into manifest: {leaked}")

    files = doc.get("files")
    if not isinstance(files, Mapping) or not files:
        raise ValueError("manifest 'files' must be a non-empty object mapping relative paths to metadata")

    normalized: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for rel_key, meta in files.items():
        norm = normalize_bundle_rel_path(rel_key)
        if norm != rel_key:
            raise ValueError(f"manifest key {rel_key!r} is not normalized (expected {norm!r})")
        if norm in normalized:
            raise ValueError(f"duplicate normalized path in manifest: {norm!r}")
        if not isinstance(meta, Mapping):
            raise ValueError(f"manifest entry for {norm!r} must be an object")
        extra_keys = set(meta.keys()) - {"size", "sha256", "purpose"}
        if extra_keys:
            raise ValueError(f"manifest entry {norm!r} has unexpected keys: {sorted(extra_keys)}")

        size = meta.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError(f"manifest entry {norm!r} has invalid byte size: {size!r}")
        digest = meta.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise ValueError(f"manifest entry {norm!r} has invalid sha256: {digest!r}")
        purpose = meta.get("purpose")
        if not isinstance(purpose, str) or not purpose.strip():
            raise ValueError(f"manifest entry {norm!r} must define a non-empty purpose string")

        normalized[norm] = {
            "size": size,
            "sha256": digest,
            "purpose": purpose.strip(),
        }
        total_bytes += size

    if "file_count" in doc and doc["file_count"] != len(normalized):
        raise ValueError(
            f"manifest file_count ({doc['file_count']}) != actual entries ({len(normalized)})"
        )
    if "total_bytes" in doc and doc["total_bytes"] != total_bytes:
        raise ValueError(
            f"manifest total_bytes ({doc['total_bytes']}) != sum of entry sizes ({total_bytes})"
        )

    if repo_root is not None:
        pins = _extract_repo_pins(Path(repo_root))
        fw = doc.get("framework_version")
        if fw is not None and fw != pins["framework_version"]:
            raise ValueError(
                f"manifest framework_version ({fw!r}) != build_baseline_package ({pins['framework_version']!r})"
            )
        for role, (dll_name, exp_sha) in pins["cohort_pins"].items():
            key = f"native-cohort/{dll_name}"
            if key not in normalized:
                raise ValueError(f"manifest missing pinned cohort DLL {key!r} ({role})")
            if normalized[key]["sha256"] != exp_sha:
                raise ValueError(
                    f"manifest sha256 mismatch for {key!r}: manifest={normalized[key]['sha256']}, "
                    f"build_baseline_package={exp_sha}"
                )

        witness_key = "native-cohort/host_witness_1600.dll"
        if witness_key not in normalized:
            raise ValueError(f"manifest missing required witness binary {witness_key!r}")
        if normalized[witness_key]["sha256"] != pins["witness_sha"]:
            raise ValueError(
                f"manifest sha256 mismatch for {witness_key!r}: "
                f"manifest={normalized[witness_key]['sha256']}, WITNESS_SHA={pins['witness_sha']}"
            )

        receipt_key = "native-cohort/fullreceipt.json"
        if receipt_key not in normalized:
            raise ValueError(f"manifest missing required cohort receipt {receipt_key!r}")
        if normalized[receipt_key]["sha256"] != pins["cohort_receipt_sha"]:
            raise ValueError(
                f"manifest sha256 mismatch for {receipt_key!r}: "
                f"manifest={normalized[receipt_key]['sha256']}, COHORT_RECEIPT_SHA={pins['cohort_receipt_sha']}"
            )

        for top_name in pins["top_files"]:
            top_key = f"mfa-skeleton/{top_name}"
            if top_key not in normalized:
                raise ValueError(f"manifest missing required skeleton top file {top_key!r}")

        for req_rel in (
            "mfa-skeleton/config/config.json",
            "mfa-skeleton/config/maa_option.json",
            "mfa-skeleton/resource/model/ocr/det.onnx",
            "mfa-skeleton/resource/model/ocr/rec.onnx",
            "mfa-skeleton/resource/model/ocr/keys.txt",
        ):
            if req_rel not in normalized:
                raise ValueError(f"manifest missing required skeleton asset {req_rel!r}")

        for fname, exp_sha in pins["english_ocr_pins"].items():
            ocr_key = f"mfa-skeleton/resource/model/ocr/english_v4/{fname}"
            if ocr_key not in normalized:
                raise ValueError(f"manifest missing pinned english_v4 OCR asset {ocr_key!r}")
            if normalized[ocr_key]["sha256"] != exp_sha:
                raise ValueError(
                    f"manifest sha256 mismatch for {ocr_key!r}: "
                    f"manifest={normalized[ocr_key]['sha256']}, ENGLISH_OCR_PINS={exp_sha}"
                )

    return dict(sorted(normalized.items()))


def load_and_validate_manifest(
    manifest_path: str | Path = DEFAULT_MANIFEST,
    *,
    repo_root: Path | None = REPO_ROOT,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    mp = Path(manifest_path)
    if mp.is_symlink() or not mp.is_file():
        raise FileNotFoundError(
            f"Runtime bundle manifest not found (or is a symlink): {mp}. "
            f"Ensure 'deps/runtime_bundle_manifest.json' is checked out from Git."
        )
    doc = json.loads(mp.read_text(encoding="utf-8"))
    entries = validate_manifest_dict(doc, repo_root=repo_root)
    return dict(doc), entries


def build_manifest_from_bundle_dir(
    bundle_dir: str | Path = DEFAULT_BUNDLE_DIR,
    *,
    repo_root: Path | None = REPO_ROOT,
) -> dict[str, Any]:
    """Scan a real ``deps/runtime-bundle`` directory read-only and build a validated manifest dict."""
    bdir = Path(bundle_dir)
    if bdir.is_symlink() or not bdir.is_dir():
        raise FileNotFoundError(f"runtime bundle directory not found or is a symlink: {bdir}")

    files: dict[str, dict[str, Any]] = {}
    total_bytes = 0
    for item in sorted(bdir.rglob("*")):
        rel_posix = item.relative_to(bdir).as_posix()
        if rel_posix in IGNORED_LEGACY_EXTRAS:
            continue
        if item.is_symlink():
            raise ValueError(f"symlink inside runtime bundle rejected: {rel_posix}")
        if not item.is_file():
            continue
        norm = normalize_bundle_rel_path(rel_posix)
        size = item.stat().st_size
        digest = compute_sha256(item)
        files[norm] = {
            "size": size,
            "sha256": digest,
            "purpose": describe_bundle_file(norm),
        }
        total_bytes += size

    fw_ver = "v5.13.0+ma9-focus-atomic"
    if repo_root is not None:
        fw_ver = _extract_repo_pins(repo_root)["framework_version"]

    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "bundle_name": BUNDLE_NAME,
        "default_bundle_dir": "deps/runtime-bundle",
        "description": (
            "Contract lockfile for deps/runtime-bundle (pinned MaaFramework v5.13.0+ma9-focus-atomic "
            "native cohort, host_witness_1600 plugin, MFAAvalonia skeleton, PP-OCRv5 + english_v4 "
            "models, and ma9-selection GUI). Binaries are never committed to Git."
        ),
        "framework_version": fw_ver,
        "file_count": len(files),
        "total_bytes": total_bytes,
        "files": dict(sorted(files.items())),
    }
    validate_manifest_dict(doc, repo_root=repo_root)
    return doc


def _build_remediation_message(
    bundle_dir: Path,
    manifest_path: Path,
    *,
    bundle_missing: bool,
    missing: Sequence[Mapping[str, Any]],
    size_mismatches: Sequence[Mapping[str, Any]],
    sha256_mismatches: Sequence[Mapping[str, Any]],
    symlinks: Sequence[str],
    extra_files: Sequence[str],
    strict_extra: bool,
) -> list[str]:
    lines: list[str] = []
    if bundle_missing:
        lines.append(
            f"Local runtime bundle directory '{bundle_dir}' does not exist or is empty."
        )
    if missing:
        lines.append(f"Missing {len(missing)} required runtime bundle file(s):")
        for item in missing[:10]:
            lines.append(
                f"  - {item['path']} ({item['expected_size']} B, sha256={item['expected_sha256'][:16]}...) "
                f"[{item['purpose']}]"
            )
        if len(missing) > 10:
            lines.append(f"  ... and {len(missing) - 10} more missing file(s).")
    if size_mismatches:
        lines.append(f"Size mismatch in {len(size_mismatches)} file(s):")
        for item in size_mismatches[:10]:
            lines.append(
                f"  - {item['path']}: expected {item['expected_size']} B, got {item['actual_size']} B "
                f"[{item['purpose']}]"
            )
    if sha256_mismatches:
        lines.append(f"SHA-256 mismatch in {len(sha256_mismatches)} file(s):")
        for item in sha256_mismatches[:10]:
            lines.append(
                f"  - {item['path']}: expected {item['expected_sha256']}, got {item['actual_sha256']} "
                f"[{item['purpose']}]"
            )
    if symlinks:
        lines.append(f"Forbidden symlink(s) detected ({len(symlinks)}): {', '.join(symlinks[:10])}")
    if strict_extra and extra_files:
        lines.append(f"Unlisted extra file(s) under --strict-extra ({len(extra_files)}): {', '.join(extra_files[:10])}")

    lines.append(
        "How to fix:\n"
        f"  1. Pull and verify from your private/self-hosted archive:\n"
        f"     python tools/verify_runtime_bundle.py --manifest \"{manifest_path}\" "
        f"--bundle-dir \"{bundle_dir}\" --fetch-url <HTTPS_ARCHIVE_URL>\n"
        f"     (Set env {DEFAULT_TOKEN_ENV}=<token> if the archive requires Bearer auth.)\n"
        f"  2. Or restore the exact pinned binaries into '{bundle_dir}' matching '{manifest_path}' "
        f"and re-run:\n"
        f"     python tools/verify_runtime_bundle.py --check --bundle-dir \"{bundle_dir}\""
    )
    return lines


def check_runtime_bundle(
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST,
    bundle_dir: str | Path = DEFAULT_BUNDLE_DIR,
    repo_root: Path | None = REPO_ROOT,
    strict_extra: bool = False,
) -> dict[str, Any]:
    """Read-only verification of ``bundle_dir`` against ``manifest_path`` (never writes to ``bundle_dir``)."""
    mp = Path(manifest_path)
    bdir = Path(bundle_dir)
    doc, entries = load_and_validate_manifest(mp, repo_root=repo_root)

    missing: list[dict[str, Any]] = []
    size_mismatches: list[dict[str, Any]] = []
    sha256_mismatches: list[dict[str, Any]] = []
    symlinks: list[str] = []
    extra_files: list[str] = []
    verified_count = 0
    verified_bytes = 0

    if bdir.is_symlink():
        symlinks.append(".")
        bundle_missing = False
    elif not bdir.is_dir():
        bundle_missing = True
    else:
        bundle_missing = False
        for rel_path, meta in entries.items():
            target = bdir / rel_path
            if target.is_symlink():
                symlinks.append(rel_path)
                continue
            if not target.is_file():
                missing.append({
                    "path": rel_path,
                    "expected_size": meta["size"],
                    "expected_sha256": meta["sha256"],
                    "purpose": meta["purpose"],
                })
                continue
            actual_size = target.stat().st_size
            if actual_size != meta["size"]:
                size_mismatches.append({
                    "path": rel_path,
                    "expected_size": meta["size"],
                    "actual_size": actual_size,
                    "expected_sha256": meta["sha256"],
                    "purpose": meta["purpose"],
                })
                continue
            actual_sha = compute_sha256(target)
            if actual_sha != meta["sha256"]:
                sha256_mismatches.append({
                    "path": rel_path,
                    "size": actual_size,
                    "expected_sha256": meta["sha256"],
                    "actual_sha256": actual_sha,
                    "purpose": meta["purpose"],
                })
                continue
            verified_count += 1
            verified_bytes += actual_size

        for disk_item in sorted(bdir.rglob("*")):
            rel_posix = disk_item.relative_to(bdir).as_posix()
            if disk_item.is_symlink():
                if rel_posix not in symlinks:
                    symlinks.append(rel_posix)
                continue
            if not disk_item.is_file():
                continue
            if rel_posix in entries:
                continue
            if rel_posix in IGNORED_LEGACY_EXTRAS and not strict_extra:
                continue
            extra_files.append(rel_posix)

    ok = (
        not bundle_missing
        and not missing
        and not size_mismatches
        and not sha256_mismatches
        and not symlinks
        and not (strict_extra and extra_files)
    )
    remediation = (
        []
        if ok
        else _build_remediation_message(
            bdir,
            mp,
            bundle_missing=bundle_missing,
            missing=missing,
            size_mismatches=size_mismatches,
            sha256_mismatches=sha256_mismatches,
            symlinks=symlinks,
            extra_files=extra_files,
            strict_extra=strict_extra,
        )
    )
    return {
        "ok": ok,
        "mode": "check",
        "manifest_path": str(mp),
        "bundle_dir": str(bdir),
        "framework_version": doc.get("framework_version"),
        "expected_files": len(entries),
        "verified_files": verified_count,
        "verified_bytes": verified_bytes,
        "bundle_missing": bundle_missing,
        "missing": missing,
        "size_mismatches": size_mismatches,
        "sha256_mismatches": sha256_mismatches,
        "symlinks": symlinks,
        "extra_files": extra_files,
        "remediation": remediation,
    }


def check_manifest_contract(
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST,
    repo_root: Path | None = REPO_ROOT,
) -> dict[str, Any]:
    """Validate ``deps/runtime_bundle_manifest.json`` schema & cross-pins without needing binary files."""
    mp = Path(manifest_path)
    doc, entries = load_and_validate_manifest(mp, repo_root=repo_root)
    return {
        "ok": True,
        "mode": "check-contract",
        "manifest_path": str(mp),
        "bundle_name": doc.get("bundle_name", BUNDLE_NAME),
        "framework_version": doc.get("framework_version"),
        "file_count": len(entries),
        "total_bytes": sum(m["size"] for m in entries.values()),
        "repo_pins_verified": repo_root is not None,
    }


def validate_fetch_url(url: str, *, allow_http: bool = False) -> str:
    """Validate archive download URL fail-closed (HTTPS or file://; HTTP only with --allow-http)."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("fetch URL must be a non-empty string")
    cleaned = url.strip()
    parsed = urllib.parse.urlparse(cleaned)
    scheme = parsed.scheme.lower()
    if scheme == "https":
        if not parsed.netloc:
            raise ValueError(f"HTTPS URL missing host: {cleaned!r}")
        return cleaned
    if scheme == "http":
        if not allow_http:
            raise ValueError(
                f"Plaintext HTTP URL rejected by default ({cleaned!r}); use HTTPS or pass --allow-http "
                "explicitly for trusted internal/LAN artifact servers."
            )
        if not parsed.netloc:
            raise ValueError(f"HTTP URL missing host: {cleaned!r}")
        return cleaned
    if scheme == "file":
        return cleaned
    raise ValueError(f"Unsupported URL scheme {scheme!r} in {cleaned!r} (expected https:// or file://)")


def _sanitize_archive_member_path(raw_name: str) -> str | None:
    if not isinstance(raw_name, str) or "\x00" in raw_name:
        raise ValueError(f"invalid archive entry name: {raw_name!r}")
    norm = raw_name.strip().replace("\\", "/")
    if not norm or norm == ".":
        return None
    if norm.startswith("/") or _DRIVE_RE.match(norm):
        raise ValueError(f"archive entry uses absolute/drive path (Zip/Tar Slip rejected): {raw_name!r}")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts:
        return None
    if any(p == ".." for p in parts):
        raise ValueError(f"archive entry contains '..' traversal (Zip/Tar Slip rejected): {raw_name!r}")
    return "/".join(parts)


def _strip_optional_single_wrapper(member_paths: Sequence[str]) -> str:
    """Detect if all archive files live inside a single wrapper folder (e.g. ``runtime-bundle/...``)."""
    if not member_paths:
        raise ValueError("archive contains zero regular files")
    first_tops = {p.split("/", 1)[0] for p in member_paths}
    if first_tops <= ALLOWED_TOP_DIRS | IGNORED_LEGACY_EXTRAS:
        return ""
    if len(first_tops) == 1:
        wrapper = next(iter(first_tops))
        stripped = [p[len(wrapper) + 1 :] for p in member_paths if "/" in p]
        if len(stripped) == len(member_paths):
            second_tops = {s.split("/", 1)[0] for s in stripped}
            if second_tops <= ALLOWED_TOP_DIRS | IGNORED_LEGACY_EXTRAS:
                return wrapper + "/"
    raise ValueError(
        f"Archive layout invalid: expected top-level {sorted(ALLOWED_TOP_DIRS)} "
        f"(or a single wrapper directory around them), found top-level entries: {sorted(first_tops)[:5]}"
    )


def _extract_archive_safely(
    archive_path: Path,
    staging_dir: Path,
    *,
    max_total_bytes: int,
) -> list[str]:
    """Safely extract a ``.zip`` or ``.tar*`` archive into ``staging_dir`` with Zip/Tar Slip & bomb guards."""
    head = archive_path.read_bytes()[:8]
    extracted_rels: list[str] = []
    total_written = 0

    if head[:4] == b"PK\x03\x04" or zipfile.is_zipfile(archive_path):
        with zipfile.ZipFile(archive_path, "r") as zf:
            infos = zf.infolist()
            file_items: list[tuple[zipfile.ZipInfo, str]] = []
            for zi in infos:
                unix_mode = (zi.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    raise ValueError(f"symlink entry in ZIP archive rejected: {zi.filename!r}")
                clean_rel = _sanitize_archive_member_path(zi.filename)
                if clean_rel is None or zi.is_dir() or zi.filename.endswith("/"):
                    continue
                file_items.append((zi, clean_rel))

            prefix = _strip_optional_single_wrapper([rel for _, rel in file_items])
            seen: set[str] = set()
            for zi, clean_rel in file_items:
                rel = clean_rel[len(prefix) :] if prefix else clean_rel
                if rel in seen:
                    raise ValueError(f"duplicate archive entry rejected: {rel!r}")
                seen.add(rel)
                if rel in IGNORED_LEGACY_EXTRAS:
                    continue
                norm = normalize_bundle_rel_path(rel)
                dst = (staging_dir / norm).resolve()
                if not dst.is_relative_to(staging_dir.resolve()):
                    raise ValueError(f"archive entry escaped staging root: {rel!r}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(zi, "r") as src_fh, dst.open("wb") as dst_fh:
                    while True:
                        chunk = src_fh.read(131072)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > max_total_bytes:
                            raise ValueError(
                                f"archive exceeds safety size limit ({max_total_bytes} bytes); possible zip bomb"
                            )
                        dst_fh.write(chunk)
                extracted_rels.append(norm)
        return sorted(extracted_rels)

    try:
        tf_ctx = tarfile.open(archive_path, "r:*")
    except tarfile.TarError as exc:
        raise ValueError(
            f"Unsupported or corrupted archive format for '{archive_path.name}' "
            "(expected .zip, .tar, .tar.gz, .tgz, .tar.xz, or .tar.bz2)"
        ) from exc

    with tf_ctx as tf:
        members = tf.getmembers()
        tar_items: list[tuple[tarfile.TarInfo, str]] = []
        for ti in members:
            if ti.issym() or ti.islnk():
                raise ValueError(f"symlink/hardlink entry in TAR archive rejected: {ti.name!r}")
            if ti.isdev() or ti.isfifo():
                raise ValueError(f"device/FIFO entry in TAR archive rejected: {ti.name!r}")
            clean_rel = _sanitize_archive_member_path(ti.name)
            if clean_rel is None or ti.isdir():
                continue
            if not ti.isfile():
                raise ValueError(f"unsupported non-regular TAR member rejected: {ti.name!r}")
            tar_items.append((ti, clean_rel))

        prefix = _strip_optional_single_wrapper([rel for _, rel in tar_items])
        seen_tar: set[str] = set()
        for ti, clean_rel in tar_items:
            rel = clean_rel[len(prefix) :] if prefix else clean_rel
            if rel in seen_tar:
                raise ValueError(f"duplicate TAR archive entry rejected: {rel!r}")
            seen_tar.add(rel)
            if rel in IGNORED_LEGACY_EXTRAS:
                continue
            norm = normalize_bundle_rel_path(rel)
            dst = (staging_dir / norm).resolve()
            if not dst.is_relative_to(staging_dir.resolve()):
                raise ValueError(f"TAR entry escaped staging root: {rel!r}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            src_fh = tf.extractfile(ti)
            if src_fh is None:
                raise ValueError(f"failed reading TAR entry: {ti.name!r}")
            with src_fh, dst.open("wb") as dst_fh:
                while True:
                    chunk = src_fh.read(131072)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_total_bytes:
                        raise ValueError(
                            f"archive exceeds safety size limit ({max_total_bytes} bytes); possible decompression bomb"
                        )
                    dst_fh.write(chunk)
            extracted_rels.append(norm)
    return sorted(extracted_rels)


def _default_download_to_file(
    url: str,
    dest_file: Path,
    *,
    headers: Mapping[str, str],
    timeout: float,
    max_download_bytes: int,
) -> int:
    req = urllib.request.Request(url, headers=dict(headers), method="GET")
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, dest_file.open("wb") as out_fh:
            while True:
                chunk = resp.read(131072)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_download_bytes:
                    raise ValueError(
                        f"download from {url!r} exceeded max allowed archive size ({max_download_bytes} bytes)"
                    )
                out_fh.write(chunk)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code} ({exc.reason}) while downloading runtime bundle from {url}. "
            f"Check URL or {DEFAULT_TOKEN_ENV} authentication token."
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Network/URL error while downloading runtime bundle from {url}: {exc.reason}"
        ) from exc
    return total


def fetch_and_verify_runtime_bundle(
    url: str,
    *,
    manifest_path: str | Path = DEFAULT_MANIFEST,
    bundle_dir: str | Path = DEFAULT_BUNDLE_DIR,
    repo_root: Path | None = REPO_ROOT,
    archive_sha256: str | None = None,
    token_env: str = DEFAULT_TOKEN_ENV,
    allow_http: bool = False,
    timeout: float = 120.0,
    download_fn: Callable[..., int] | None = None,
) -> dict[str, Any]:
    """Download, extract, verify every file's SHA-256, and atomically populate ``bundle_dir``."""
    mp = Path(manifest_path)
    bdir = Path(bundle_dir)
    if bdir.is_symlink():
        raise ValueError(f"refusing to write into symlink bundle_dir: {bdir}")

    doc, entries = load_and_validate_manifest(mp, repo_root=repo_root)
    validated_url = validate_fetch_url(url, allow_http=allow_http)
    if archive_sha256 is not None:
        exp_arc_sha = archive_sha256.strip().lower()
        if not _SHA256_RE.fullmatch(exp_arc_sha):
            raise ValueError(f"invalid --archive-sha256 format (expected 64 hex chars): {archive_sha256!r}")
    else:
        exp_arc_sha = None

    expected_total_bytes = sum(m["size"] for m in entries.values())
    # Generous cap (3x uncompressed size or at least 64 MiB) to stop zip bombs without rejecting valid archives.
    max_bytes = max(expected_total_bytes * 3, 64 * 1024 * 1024)

    headers: dict[str, str] = {"User-Agent": "MA9-verify-runtime-bundle/1.0"}
    token = os.environ.get(token_env, "").strip() if token_env else ""
    if token and not validated_url.lower().startswith("file:"):
        headers["Authorization"] = f"Bearer {token}"

    bdir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".runtime-bundle-stage-", dir=str(bdir.parent)) as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        archive_file = tmp_root / "archive.pkg"
        staging_bundle = tmp_root / "bundle"
        staging_bundle.mkdir(parents=True, exist_ok=True)

        dl = download_fn or _default_download_to_file
        downloaded_bytes = dl(
            validated_url,
            archive_file,
            headers=headers,
            timeout=timeout,
            max_download_bytes=max_bytes,
        )
        actual_arc_sha = compute_sha256(archive_file)
        if exp_arc_sha is not None and actual_arc_sha != exp_arc_sha:
            raise ValueError(
                f"Archive SHA-256 mismatch for {validated_url}: expected {exp_arc_sha}, got {actual_arc_sha}"
            )

        extracted_rels = _extract_archive_safely(
            archive_file,
            staging_bundle,
            max_total_bytes=max_bytes,
        )
        unexpected = sorted(set(extracted_rels) - set(entries))
        if unexpected:
            raise ValueError(
                f"Archive contains {len(unexpected)} unlisted/unexpected file(s) not in manifest "
                f"(fail-closed): {unexpected[:5]}"
            )

        staged_check = check_runtime_bundle(
            manifest_path=mp,
            bundle_dir=staging_bundle,
            repo_root=repo_root,
            strict_extra=True,
        )
        if not staged_check["ok"]:
            detail = "\n".join(staged_check["remediation"])
            raise ValueError(f"Fetched archive failed manifest SHA-256/size verification:\n{detail}")

        backup_dir = tmp_root / "previous_bundle_backup"
        replaced_existing = False
        try:
            if bdir.exists():
                os.replace(bdir, backup_dir)
                replaced_existing = True
            os.replace(staging_bundle, bdir)
        except Exception:
            if replaced_existing and backup_dir.exists() and not bdir.exists():
                os.replace(backup_dir, bdir)
            raise

    final_check = check_runtime_bundle(
        manifest_path=mp,
        bundle_dir=bdir,
        repo_root=repo_root,
        strict_extra=False,
    )
    if not final_check["ok"]:
        raise RuntimeError("Post-install runtime bundle verification failed unexpectedly")

    return {
        "ok": True,
        "mode": "fetch-url",
        "manifest_path": str(mp),
        "bundle_dir": str(bdir),
        "framework_version": doc.get("framework_version"),
        "archive_sha256": actual_arc_sha,
        "downloaded_bytes": downloaded_bytes,
        "verified_files": final_check["verified_files"],
        "verified_bytes": final_check["verified_bytes"],
    }


def _print_report(report: Mapping[str, Any], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    mode = report.get("mode", "check")
    if report.get("ok"):
        if mode == "check-contract":
            print(
                f"[OK] Runtime bundle manifest contract valid: {report['file_count']} files "
                f"({report['total_bytes']:,} bytes, framework={report.get('framework_version')})"
            )
        elif mode == "fetch-url":
            print(
                f"[OK] Fetched and verified runtime bundle into '{report['bundle_dir']}': "
                f"{report['verified_files']} files ({report['verified_bytes']:,} bytes, "
                f"archive_sha256={report['archive_sha256'][:16]}...)"
            )
        else:
            print(
                f"[OK] Runtime bundle verified at '{report['bundle_dir']}': "
                f"{report['verified_files']}/{report['expected_files']} files "
                f"({report['verified_bytes']:,} bytes)"
            )
        return

    print(f"[ERROR] Runtime bundle verification FAILED for '{report.get('bundle_dir')}':", file=sys.stderr)
    for line in report.get("remediation", ()):
        print(line, file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify_runtime_bundle.py",
        description="Verify or fetch+verify deps/runtime-bundle against deps/runtime_bundle_manifest.json.",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--check",
        action="store_true",
        help="Verify local deps/runtime-bundle integrity read-only against the tracked manifest (default mode).",
    )
    mode_group.add_argument(
        "--check-contract",
        action="store_true",
        help="Verify manifest schema and cross-check SHA-256 pins against repo sources without requiring binaries.",
    )
    mode_group.add_argument(
        "--fetch-url",
        metavar="URL",
        help="Fetch a self-hosted/private .zip or .tar* runtime bundle archive, verify all SHA-256 hashes, and extract.",
    )

    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help=f"Path to runtime_bundle_manifest.json (default: {DEFAULT_MANIFEST})",
    )
    parser.add_argument(
        "--bundle-dir",
        type=Path,
        default=DEFAULT_BUNDLE_DIR,
        help=f"Path to runtime-bundle directory (default: {DEFAULT_BUNDLE_DIR})",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root used to cross-check hardcoded build_baseline_package & OCR pins.",
    )
    parser.add_argument(
        "--no-repo-pins",
        action="store_true",
        help="Skip cross-checking against repo Python source pins (for standalone/custom manifests).",
    )
    parser.add_argument(
        "--strict-extra",
        action="store_true",
        help="Fail --check if unlisted extra files exist in --bundle-dir.",
    )
    parser.add_argument(
        "--archive-sha256",
        help="Optional expected 64-hex SHA-256 of the outer archive downloaded by --fetch-url.",
    )
    parser.add_argument(
        "--token-env",
        default=DEFAULT_TOKEN_ENV,
        help=f"Env var name holding optional Bearer token for private --fetch-url downloads (default: {DEFAULT_TOKEN_ENV}).",
    )
    parser.add_argument(
        "--allow-http",
        action="store_true",
        help="Explicitly allow plaintext http:// URLs for trusted LAN/self-hosted artifact servers.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Download timeout in seconds for --fetch-url (default: 120).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit structured JSON summary to stdout.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = None if args.no_repo_pins else args.repo_root.resolve()
    try:
        if args.check_contract:
            res = check_manifest_contract(manifest_path=args.manifest, repo_root=repo_root)
            _print_report(res, as_json=args.as_json)
            return 0
        if args.fetch_url:
            res = fetch_and_verify_runtime_bundle(
                args.fetch_url,
                manifest_path=args.manifest,
                bundle_dir=args.bundle_dir,
                repo_root=repo_root,
                archive_sha256=args.archive_sha256,
                token_env=args.token_env,
                allow_http=args.allow_http,
                timeout=args.timeout,
            )
            _print_report(res, as_json=args.as_json)
            return 0

        res = check_runtime_bundle(
            manifest_path=args.manifest,
            bundle_dir=args.bundle_dir,
            repo_root=repo_root,
            strict_extra=args.strict_extra,
        )
        _print_report(res, as_json=args.as_json)
        return 0 if res["ok"] else 1
    except Exception as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
