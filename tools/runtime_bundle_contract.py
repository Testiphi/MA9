"""Manifest schema, repo AST pin cross-checks, and read-only bundle verification."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "deps/runtime_bundle_manifest.json"
DEFAULT_BUNDLE_DIR = REPO_ROOT / "deps/runtime-bundle"
DEFAULT_TOKEN_ENV = "MA9_RUNTIME_BUNDLE_TOKEN"

SCHEMA_VERSION = 1
BUNDLE_NAME = "ma9-win-x64-runtime-bundle"
ALLOWED_TOP_DIRS = frozenset({"native-cohort", "mfa-skeleton"})
IGNORED_LEGACY_EXTRAS = frozenset({"bundle_manifest.json"})
BASELINE_PIN_SOURCES: tuple[str, ...] = (
    "tools/baseline_packager/constants.py",
    "tools/build_baseline_package.py",
)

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

_EXACT_PURPOSES: dict[str, str] = {
    "native-cohort/MaaFramework.dll": "Pinned MaaFramework v5.13.0+ma9-focus-atomic core engine DLL (win-x64)",
    "native-cohort/MaaAdbControlUnit.dll": "Pinned MaaFramework ADB controller unit native DLL (win-x64)",
    "native-cohort/MaaUtils.dll": "Pinned MaaFramework shared utilities native DLL (win-x64)",
    "native-cohort/MaaAgentClient.dll": "Pinned MaaFramework IPC Agent client native DLL (win-x64)",
    "native-cohort/MaaAgentServer.dll": "Pinned MaaFramework IPC Agent server native DLL (win-x64)",
    "native-cohort/MaaToolkit.dll": "Pinned MaaFramework toolkit native DLL (win-x64)",
    "native-cohort/host_witness_1600.dll": "Pinned MA9 host frame-witness plugin DLL (1600x900/1920x1080 support, staged as plugins/host_witness.dll)",
    "native-cohort/host_witness.dll": "Legacy 1280px MA9 host frame-witness plugin DLL retained alongside host_witness_1600.dll",
    "native-cohort/fullreceipt.json": "MaaFramework v5.13.0+ma9-focus-atomic build provenance and static PE audit receipt",
    "mfa-skeleton/MFAAvalonia.exe": "MFAAvalonia desktop GUI launcher executable (win-x64)",
    "mfa-skeleton/MFAAvalonia.dll": "MFAAvalonia desktop GUI primary managed entry assembly",
    "mfa-skeleton/MFAAvalonia.deps.json": ".NET dependency graph manifest for MFAAvalonia",
    "mfa-skeleton/MFAAvalonia.runtimeconfig.json": ".NET runtime configuration for MFAAvalonia",
    "mfa-skeleton/libloader.dll": "MFAAvalonia native library loader bootstrap DLL (win-x64)",
    "mfa-skeleton/appsettings.json": "MFAAvalonia default application settings template",
    "mfa-skeleton/ma9-selection.exe": "Standalone MA9 vehicle selection strategy GUI editor executable (win-x64)",
    "mfa-skeleton/LICENSE": "MFAAvalonia upstream open-source license file",
    "mfa-skeleton/NOTICE": "MFAAvalonia upstream third-party attribution notice",
    "mfa-skeleton/config/config.json": "MFAAvalonia baseline UI card layout and client configuration template",
    "mfa-skeleton/config/maa_option.json": "MaaFramework runtime option defaults for MFAAvalonia",
    "mfa-skeleton/resource/model/ocr/det.onnx": "Primary PP-OCRv5 text detection ONNX model shared by zh_cn and english_v4",
    "mfa-skeleton/resource/model/ocr/rec.onnx": "Primary PP-OCRv5 Chinese/multilingual text recognition ONNX model",
    "mfa-skeleton/resource/model/ocr/keys.txt": "Primary PP-OCRv5 character vocabulary dictionary",
    "mfa-skeleton/resource/model/ocr/english_v4/det.onnx": "Pinned PP-OCRv4 English vehicle/HUD text detection ONNX model",
    "mfa-skeleton/resource/model/ocr/english_v4/rec.onnx": "Pinned PP-OCRv4 English vehicle/HUD text recognition ONNX model",
    "mfa-skeleton/resource/model/ocr/english_v4/keys.txt": "Pinned PP-OCRv4 English character vocabulary dictionary (CRLF normalized)",
    "mfa-skeleton/runtimes/win-x64/native/DirectML.dll": "DirectML GPU-accelerated inference runtime DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/fastdeploy_ppocr_maa.dll": "MaaFramework FastDeploy PP-OCR inference wrapper DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/onnxruntime_maa.dll": "MaaFramework ONNX Runtime inference engine DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/opencv_world4_maa.dll": "MaaFramework OpenCV 4 computer vision runtime DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/MaaCustomControlUnit.dll": "MaaFramework custom controller unit native DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/MaaGamepadControlUnit.dll": "MaaFramework virtual gamepad controller unit native DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/MaaRecordControlUnit.dll": "MaaFramework session recording controller unit native DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/MaaReplayControlUnit.dll": "MaaFramework session replay controller unit native DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/MaaWin32ControlUnit.dll": "MaaFramework Win32 window controller unit native DLL (win-x64)",
    "mfa-skeleton/runtimes/win-x64/native/ViGEmClient.dll": "ViGEm virtual gamepad bus client native DLL (win-x64)",
    "mfa-skeleton/libs/MFAAvalonia.Core.dll": "MFAAvalonia core task queue and controller orchestration assembly",
    "mfa-skeleton/libs/MaaFramework.Binding.dll": "MaaFramework .NET managed C# binding assembly",
    "mfa-skeleton/libs/MaaFramework.Binding.Native.dll": "MaaFramework .NET native interop binding assembly",
    "mfa-skeleton/libs/MaaAgentBinary/LICENSE": "MaaAgentBinary Android touch/screencap helper license",
    "mfa-skeleton/libs/MaaAgentBinary/README.md": "MaaAgentBinary Android device helper documentation",
    "mfa-skeleton/libs/MaaAgentBinary/maatouch/universal/maatouch": "MaaAgentBinary universal Android maatouch input helper binary",
}

_NATIVE_LIB_NAMES = frozenset({
    "av_libglesv2.dll", "libHarfBuzzSharp.dll", "libonigwrap.dll",
    "libSkiaSharp.dll", "miniaudio.dll", "uiohook.dll",
})


def describe_bundle_file(rel_path: str) -> str:
    """Return a concise, accurate purpose string for a runtime-bundle relative path."""
    if rel_path in _EXACT_PURPOSES:
        return _EXACT_PURPOSES[rel_path]
    p = PurePosixPath(rel_path)
    parts = p.parts
    if len(parts) >= 5 and parts[:3] == ("mfa-skeleton", "libs", "locales"):
        return f"MFAAvalonia localized satellite resource assembly ({parts[3]}: {p.name})"
    if len(parts) >= 5 and parts[:4] == ("mfa-skeleton", "libs", "MaaAgentBinary", "minitouch"):
        return f"MaaAgentBinary Android minitouch touch-injection helper ({parts[4]})"
    if len(parts) >= 5 and parts[:4] == ("mfa-skeleton", "libs", "MaaAgentBinary", "minicap"):
        return f"MaaAgentBinary Android minicap screen-capture helper ({parts[4]}: {p.name})"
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
        raise ValueError(f"runtime bundle path must reside under {sorted(ALLOWED_TOP_DIRS)}, got: {norm!r}")
    return norm


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect_top_level_literals(py_path: Path, wanted: set[str], out: dict[str, Any]) -> None:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    for node in tree.body:
        name: str | None = None
        val_node: ast.AST | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name, val_node = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            name, val_node = node.target.id, node.value
        if name in wanted and name not in out and val_node is not None:
            try:
                out[name] = ast.literal_eval(val_node)
            except (ValueError, TypeError, SyntaxError):
                pass


def _extract_repo_pins(repo_root: Path) -> dict[str, Any]:
    """Parse hardcoded runtime-bundle pins from split or monolithic baseline builder + OCR module."""
    candidate_paths = [repo_root / rel for rel in BASELINE_PIN_SOURCES]
    existing_sources = [p for p in candidate_paths if p.is_file()]
    if not existing_sources:
        raise FileNotFoundError(
            f"missing baseline pin source for contract check (checked {[str(p) for p in candidate_paths]})"
        )
    ocr_py = repo_root / "agent/ma9_agent/ocr_models.py"
    if not ocr_py.is_file():
        raise FileNotFoundError(f"missing OCR pin module for contract pin check: {ocr_py}")

    wanted_baseline = {"FRAMEWORK_VERSION", "COHORT_PINS", "WITNESS_SHA", "COHORT_RECEIPT_SHA", "TOP_FILES"}
    baseline_literals: dict[str, Any] = {}
    for src_py in existing_sources:
        _collect_top_level_literals(src_py, wanted_baseline, baseline_literals)

    missing_consts = wanted_baseline - set(baseline_literals)
    if missing_consts:
        scanned = ", ".join(p.as_posix() for p in existing_sources)
        raise ValueError(f"could not parse pin constants {sorted(missing_consts)} from [{scanned}]")

    ocr_literals: dict[str, Any] = {}
    _collect_top_level_literals(ocr_py, {"ENGLISH_OCR_PINS"}, ocr_literals)
    english_ocr_pins = ocr_literals.get("ENGLISH_OCR_PINS")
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
        normalized[norm] = {"size": size, "sha256": digest, "purpose": purpose.strip()}
        total_bytes += size

    if "file_count" in doc and doc["file_count"] != len(normalized):
        raise ValueError(f"manifest file_count ({doc['file_count']}) != actual entries ({len(normalized)})")
    if "total_bytes" in doc and doc["total_bytes"] != total_bytes:
        raise ValueError(f"manifest total_bytes ({doc['total_bytes']}) != sum of entry sizes ({total_bytes})")

    if repo_root is not None:
        pins = _extract_repo_pins(Path(repo_root))
        fw = doc.get("framework_version")
        if fw is not None and fw != pins["framework_version"]:
            raise ValueError(f"manifest framework_version ({fw!r}) != repo ({pins['framework_version']!r})")
        for role, (dll_name, exp_sha) in pins["cohort_pins"].items():
            key = f"native-cohort/{dll_name}"
            if key not in normalized:
                raise ValueError(f"manifest missing pinned cohort DLL {key!r} ({role})")
            if normalized[key]["sha256"] != exp_sha:
                raise ValueError(f"manifest sha256 mismatch for {key!r}: expected {exp_sha}")
        for key, label, exp_sha in (
            ("native-cohort/host_witness_1600.dll", "WITNESS_SHA", pins["witness_sha"]),
            ("native-cohort/fullreceipt.json", "COHORT_RECEIPT_SHA", pins["cohort_receipt_sha"]),
        ):
            if key not in normalized:
                raise ValueError(f"manifest missing required cohort artifact {key!r}")
            if normalized[key]["sha256"] != exp_sha:
                raise ValueError(f"manifest sha256 mismatch for {key!r} vs {label}: expected {exp_sha}")
        for top_name in pins["top_files"]:
            if f"mfa-skeleton/{top_name}" not in normalized:
                raise ValueError(f"manifest missing required skeleton top file 'mfa-skeleton/{top_name}'")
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
                raise ValueError(f"manifest sha256 mismatch for {ocr_key!r} vs ENGLISH_OCR_PINS: expected {exp_sha}")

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
            "Ensure 'deps/runtime_bundle_manifest.json' is checked out from Git."
        )
    doc = json.loads(mp.read_text(encoding="utf-8"))
    return dict(doc), validate_manifest_dict(doc, repo_root=repo_root)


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
        files[norm] = {"size": size, "sha256": compute_sha256(item), "purpose": describe_bundle_file(norm)}
        total_bytes += size

    fw_ver = _extract_repo_pins(repo_root)["framework_version"] if repo_root is not None else "v5.13.0+ma9-focus-atomic"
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
        lines.append(f"Local runtime bundle directory '{bundle_dir}' does not exist or is empty.")
    if missing:
        lines.append(f"Missing {len(missing)} required runtime bundle file(s):")
        for it in missing[:10]:
            lines.append(f"  - {it['path']} ({it['expected_size']} B, sha256={it['expected_sha256'][:16]}...) [{it['purpose']}]")
        if len(missing) > 10:
            lines.append(f"  ... and {len(missing) - 10} more missing file(s).")
    if size_mismatches:
        lines.append(f"Size mismatch in {len(size_mismatches)} file(s):")
        for it in size_mismatches[:10]:
            lines.append(f"  - {it['path']}: expected {it['expected_size']} B, got {it['actual_size']} B [{it['purpose']}]")
    if sha256_mismatches:
        lines.append(f"SHA-256 mismatch in {len(sha256_mismatches)} file(s):")
        for it in sha256_mismatches[:10]:
            lines.append(f"  - {it['path']}: expected {it['expected_sha256']}, got {it['actual_sha256']} [{it['purpose']}]")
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
        f"  2. Or restore the exact pinned binaries into '{bundle_dir}' matching '{manifest_path}' and re-run:\n"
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
    """Read-only verification of ``bundle_dir`` against ``manifest_path``."""
    mp, bdir = Path(manifest_path), Path(bundle_dir)
    doc, entries = load_and_validate_manifest(mp, repo_root=repo_root)
    missing: list[dict[str, Any]] = []
    size_mismatches: list[dict[str, Any]] = []
    sha256_mismatches: list[dict[str, Any]] = []
    symlinks: list[str] = []
    extra_files: list[str] = []
    verified_count = verified_bytes = 0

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
            elif not target.is_file():
                missing.append({"path": rel_path, "expected_size": meta["size"], "expected_sha256": meta["sha256"], "purpose": meta["purpose"]})
            elif (actual_size := target.stat().st_size) != meta["size"]:
                size_mismatches.append({"path": rel_path, "expected_size": meta["size"], "actual_size": actual_size, "expected_sha256": meta["sha256"], "purpose": meta["purpose"]})
            elif (actual_sha := compute_sha256(target)) != meta["sha256"]:
                sha256_mismatches.append({"path": rel_path, "size": actual_size, "expected_sha256": meta["sha256"], "actual_sha256": actual_sha, "purpose": meta["purpose"]})
            else:
                verified_count += 1
                verified_bytes += actual_size

        for disk_item in sorted(bdir.rglob("*")):
            rel_posix = disk_item.relative_to(bdir).as_posix()
            if disk_item.is_symlink():
                if rel_posix not in symlinks:
                    symlinks.append(rel_posix)
            elif disk_item.is_file() and rel_posix not in entries:
                if rel_posix not in IGNORED_LEGACY_EXTRAS or strict_extra:
                    extra_files.append(rel_posix)

    ok = not (bundle_missing or missing or size_mismatches or sha256_mismatches or symlinks or (strict_extra and extra_files))
    remediation = [] if ok else _build_remediation_message(
        bdir, mp, bundle_missing=bundle_missing, missing=missing, size_mismatches=size_mismatches,
        sha256_mismatches=sha256_mismatches, symlinks=symlinks, extra_files=extra_files, strict_extra=strict_extra,
    )
    return {
        "ok": ok, "mode": "check", "manifest_path": str(mp), "bundle_dir": str(bdir),
        "framework_version": doc.get("framework_version"), "expected_files": len(entries),
        "verified_files": verified_count, "verified_bytes": verified_bytes, "bundle_missing": bundle_missing,
        "missing": missing, "size_mismatches": size_mismatches, "sha256_mismatches": sha256_mismatches,
        "symlinks": symlinks, "extra_files": extra_files, "remediation": remediation,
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
        "ok": True, "mode": "check-contract", "manifest_path": str(mp),
        "bundle_name": doc.get("bundle_name", BUNDLE_NAME),
        "framework_version": doc.get("framework_version"),
        "file_count": len(entries),
        "total_bytes": sum(m["size"] for m in entries.values()),
        "repo_pins_verified": repo_root is not None,
    }
