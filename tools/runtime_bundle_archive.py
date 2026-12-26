"""Safe archive download, Zip/Tar Slip & bomb guards, and atomic bundle staging."""
from __future__ import annotations

import os
from pathlib import Path
import tarfile
import tempfile
from typing import Any, BinaryIO, Callable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from tools.runtime_bundle_contract import (
    ALLOWED_TOP_DIRS,
    DEFAULT_BUNDLE_DIR,
    DEFAULT_MANIFEST,
    DEFAULT_TOKEN_ENV,
    IGNORED_LEGACY_EXTRAS,
    REPO_ROOT,
    _DRIVE_RE,
    _SHA256_RE,
    check_runtime_bundle,
    compute_sha256,
    load_and_validate_manifest,
    normalize_bundle_rel_path,
)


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
    allowed = ALLOWED_TOP_DIRS | IGNORED_LEGACY_EXTRAS
    first_tops = {p.split("/", 1)[0] for p in member_paths}
    if first_tops <= allowed:
        return ""
    if len(first_tops) == 1:
        wrapper = next(iter(first_tops))
        stripped = [p[len(wrapper) + 1 :] for p in member_paths if "/" in p]
        if len(stripped) == len(member_paths) and {s.split("/", 1)[0] for s in stripped} <= allowed:
            return wrapper + "/"
    raise ValueError(
        f"Archive layout invalid: expected top-level {sorted(ALLOWED_TOP_DIRS)} "
        f"(or a single wrapper directory around them), found top-level entries: {sorted(first_tops)[:5]}"
    )


def _copy_stream_limited(src_fh: BinaryIO, dst_path: Path, *, running_total: int, max_total_bytes: int) -> int:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with dst_path.open("wb") as dst_fh:
        while chunk := src_fh.read(131072):
            running_total += len(chunk)
            if running_total > max_total_bytes:
                raise ValueError(f"archive exceeds safety size limit ({max_total_bytes} bytes); possible decompression bomb")
            dst_fh.write(chunk)
    return running_total


def _extract_archive_safely(archive_path: Path, staging_dir: Path, *, max_total_bytes: int) -> list[str]:
    """Safely extract a ``.zip`` or ``.tar*`` archive into ``staging_dir`` with Zip/Tar Slip & bomb guards."""
    head = archive_path.read_bytes()[:8]
    extracted_rels: list[str] = []
    total_written = 0
    staging_resolved = staging_dir.resolve()

    if head[:4] == b"PK\x03\x04" or zipfile.is_zipfile(archive_path):
        with zipfile.ZipFile(archive_path, "r") as zf:
            file_items: list[tuple[zipfile.ZipInfo, str]] = []
            for zi in zf.infolist():
                if ((zi.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError(f"symlink entry in ZIP archive rejected: {zi.filename!r}")
                clean_rel = _sanitize_archive_member_path(zi.filename)
                if clean_rel is not None and not zi.is_dir() and not zi.filename.endswith("/"):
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
                if not dst.is_relative_to(staging_resolved):
                    raise ValueError(f"archive entry escaped staging root: {rel!r}")
                with zf.open(zi, "r") as src_fh:
                    total_written = _copy_stream_limited(src_fh, dst, running_total=total_written, max_total_bytes=max_total_bytes)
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
        tar_items: list[tuple[tarfile.TarInfo, str]] = []
        for ti in tf.getmembers():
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
            if not dst.is_relative_to(staging_resolved):
                raise ValueError(f"TAR entry escaped staging root: {rel!r}")
            src_fh = tf.extractfile(ti)
            if src_fh is None:
                raise ValueError(f"failed reading TAR entry: {ti.name!r}")
            with src_fh:
                total_written = _copy_stream_limited(src_fh, dst, running_total=total_written, max_total_bytes=max_total_bytes)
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
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return _copy_stream_limited(resp, dest_file, running_total=0, max_total_bytes=max_download_bytes)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code} ({exc.reason}) while downloading runtime bundle from {url}. "
            f"Check URL or {DEFAULT_TOKEN_ENV} authentication token."
        ) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network/URL error while downloading runtime bundle from {url}: {exc.reason}") from exc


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
    mp, bdir = Path(manifest_path), Path(bundle_dir)
    if bdir.is_symlink():
        raise ValueError(f"refusing to write into symlink bundle_dir: {bdir}")

    doc, entries = load_and_validate_manifest(mp, repo_root=repo_root)
    validated_url = validate_fetch_url(url, allow_http=allow_http)
    exp_arc_sha = None
    if archive_sha256 is not None:
        exp_arc_sha = archive_sha256.strip().lower()
        if not _SHA256_RE.fullmatch(exp_arc_sha):
            raise ValueError(f"invalid --archive-sha256 format (expected 64 hex chars): {archive_sha256!r}")

    max_bytes = max(sum(m["size"] for m in entries.values()) * 3, 64 * 1024 * 1024)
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
        downloaded_bytes = dl(validated_url, archive_file, headers=headers, timeout=timeout, max_download_bytes=max_bytes)
        actual_arc_sha = compute_sha256(archive_file)
        if exp_arc_sha is not None and actual_arc_sha != exp_arc_sha:
            raise ValueError(f"Archive SHA-256 mismatch for {validated_url}: expected {exp_arc_sha}, got {actual_arc_sha}")

        extracted_rels = _extract_archive_safely(archive_file, staging_bundle, max_total_bytes=max_bytes)
        unexpected = sorted(set(extracted_rels) - set(entries))
        if unexpected:
            raise ValueError(
                f"Archive contains {len(unexpected)} unlisted/unexpected file(s) not in manifest (fail-closed): {unexpected[:5]}"
            )

        staged_check = check_runtime_bundle(manifest_path=mp, bundle_dir=staging_bundle, repo_root=repo_root, strict_extra=True)
        if not staged_check["ok"]:
            raise ValueError("Fetched archive failed manifest SHA-256/size verification:\n" + "\n".join(staged_check["remediation"]))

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

    final_check = check_runtime_bundle(manifest_path=mp, bundle_dir=bdir, repo_root=repo_root, strict_extra=False)
    if not final_check["ok"]:
        raise RuntimeError("Post-install runtime bundle verification failed unexpectedly")
    return {
        "ok": True, "mode": "fetch-url", "manifest_path": str(mp), "bundle_dir": str(bdir),
        "framework_version": doc.get("framework_version"), "archive_sha256": actual_arc_sha,
        "downloaded_bytes": downloaded_bytes, "verified_files": final_check["verified_files"],
        "verified_bytes": final_check["verified_bytes"],
    }
