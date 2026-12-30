"""Dual-channel pure-data rule-pack updater (HTTPS pull + offline `.ma9p`/`.ma9pack`/`.zip` import).

Strictly enforces Step 3 & Step 4 hot-update security invariants:
1. Only pure data files allowed by ``resource_pack`` (``.json``, ``.png``, ``.txt`` under
   ``data/generated/``, ``data/sources/``, ``resource/image/``); zero executable code.
2. Online channel enforces ``https://`` only, ``_NoRedirect``, non-private host checks,
   ``ETag`` conditional requests, strict payload byte caps, and SHA-256 verification.
3. Any network, digest, archive, or schema failure is fail-closed and leaves existing
   ``<data_root>/overrides`` (or builtin ``bundle_root``) 100% intact.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile
import zlib

from ..ma9_log import log
from .resource_pack import (
    MAX_PACK_FILES,
    MAX_RESOURCE_BYTES,
    ResourceResolver,
    _SAFE_VERSION_RE,
    _SHA256_RE,
    extract_verified_pack_entries,
    install_override_pack,
    normalize_rel_path,
    override_status,
    validate_manifest_dict,
    validate_resource_payload,
)

RULE_UPDATE_CONFIG_REL = "config/rule_update.json"
DEFAULT_RULE_MANIFEST_URL = "https://racepick.cn/ma9-rules/latest.json"
BACKUP_RULE_MANIFEST_URL = "https://raw.githubusercontent.com/Testiphi/MA9/main/rules/latest.json"
MAX_MANIFEST_FETCH_BYTES = 256 * 1024
MAX_ARCHIVE_FETCH_BYTES = 32 * 1024 * 1024
MAX_ZIP_TOTAL_UNCOMPRESSED = 48 * 1024 * 1024

_ZIP_MAGIC = b"PK\x03\x04"
_ZIP_EOCD_SIG = b"PK\x05\x06"
_MA9P_MAGIC = b"MA9P"
_VER_NUM_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)")


def _version_lt(current: str, minimum: str) -> bool:
    """Return True if leading numeric tuple of ``current`` is strictly lower than ``minimum``."""
    m_cur = _VER_NUM_RE.match(str(current or "").strip())
    m_min = _VER_NUM_RE.match(str(minimum or "").strip())
    if not m_cur or not m_min:
        return False
    cur = tuple(int(x) for x in m_cur.group(1).split("."))
    req = tuple(int(x) for x in m_min.group(1).split("."))
    width = max(len(cur), len(req))
    return cur + (0,) * (width - len(cur)) < req + (0,) * (width - len(req))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise HTTPError(req.full_url, code, "redirect rejected", headers, fp)


def _read_settings_raw(data_root: Path) -> dict[str, Any]:
    path = data_root / RULE_UPDATE_CONFIG_REL
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_settings_raw(data_root: Path, doc: Mapping[str, Any]) -> None:
    path = data_root / RULE_UPDATE_CONFIG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".rule_update_{os.getpid()}_{os.urandom(4).hex()}.tmp"
    try:
        tmp.write_text(json.dumps(dict(doc), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def validate_https_rule_url(url: str) -> str:
    """Validate an HTTPS rule-pack endpoint, rejecting redirects, credentials, and private IPs."""
    clean = str(url or "").strip()
    parsed = urlsplit(clean)
    host = (parsed.hostname or "").strip().lower()
    if (not clean or parsed.scheme != "https" or not host
            or parsed.username is not None or parsed.password is not None
            or parsed.fragment or "\\" in clean or "\x00" in clean):
        raise ValueError("仅支持合法的 https:// 规则包直链")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise ValueError("禁止连接本机或内网域名")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None and (
        addr.is_private or addr.is_loopback or addr.is_link_local
        or addr.is_multicast or addr.is_reserved or addr.is_unspecified
    ):
        raise ValueError("禁止连接内网或保留 IP 地址")
    return clean


def save_rule_update_url(data_root: str | Path, url: str) -> dict[str, Any]:
    """Save or clear the custom HTTPS mirror URL in ``config/rule_update.json``."""
    root = Path(data_root).resolve()
    clean = str(url or "").strip()
    if clean:
        clean = validate_https_rule_url(clean)
    cfg = _read_settings_raw(root)
    if cfg.get("mirror_url", "") != clean:
        cfg["mirror_url"] = clean
        cfg.pop("etag", None)
        cfg.pop("etag_url", None)
        _write_settings_raw(root, cfg)
    return rule_pack_panel_status(root)


def rule_pack_panel_status(data_root: str | Path) -> dict[str, Any]:
    """Return UI-ready rule-pack status (version, update time, active count, mirror URL)."""
    root = Path(data_root).resolve()
    ov = override_status(root)
    cfg = _read_settings_raw(root)
    mirror_url = str(cfg.get("mirror_url") or "")
    updated_at = str(cfg.get("updated_at") or ov.get("created_at") or "")
    if updated_at and "T" in updated_at:
        updated_at = updated_at.replace("T", " ")[:19]
    active = bool(ov.get("active"))
    valid = bool(ov.get("valid", True))
    ver = str(ov.get("pack_version") or "builtin")
    label_zh = (
        "内置默认规则"
        if (ver == "builtin" and valid)
        else (f"规则包 {ver}" if active else "异常已回退内置")
    )
    return {
        "active": active,
        "valid": valid,
        "pack_version": ver,
        "label_zh": label_zh,
        "file_count": int(ov.get("file_count") or 0),
        "updated_at": updated_at,
        "last_source": str(cfg.get("last_source") or ("builtin" if not active else "local")),
        "mirror_url": mirror_url,
        "effective_url": mirror_url or DEFAULT_RULE_MANIFEST_URL,
        "warnings": list(ov.get("warnings") or ()),
    }


def _strip_zip_common_wrapper(names: list[str]) -> str:
    if "manifest.json" in names:
        return ""
    roots = {n.split("/", 1)[0] for n in names if "/" in n}
    if len(roots) == 1:
        top = next(iter(roots))
        if top and top not in (".", "..") and f"{top}/manifest.json" in names:
            return top + "/"
    raise ValueError("规则包缺少 manifest.json")


def _collect_safe_zip_infos(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    if zf.comment:
        raise ValueError("拒绝携带 ZIP 注释的规则包")
    file_infos: list[zipfile.ZipInfo] = []
    for info in zf.infolist():
        if info.filename.startswith(("/", "\\")):
            raise ValueError("ZIP 绝对路径非法")
        if info.flag_bits & 0x1:
            raise ValueError("拒绝加密的 ZIP 规则包")
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            raise ValueError("拒绝包含符号链接的规则包")
        rel = info.filename.replace("\\", "/").strip("/")
        if not rel or ":" in rel or "\x00" in rel or any(not p or p in (".", "..") for p in rel.split("/")):
            raise ValueError(f"ZIP 包含非法路径: {info.filename}")
        if not info.is_dir():
            file_infos.append(info)
    if not (1 <= len(file_infos) <= MAX_PACK_FILES + 1):
        raise ValueError("ZIP 规则包文件数量非法")
    total_uncompressed, by_name = 0, {}
    for info in file_infos:
        if not (0 < info.file_size <= MAX_RESOURCE_BYTES):
            raise ValueError(f"规则文件大小非法: {info.filename}")
        total_uncompressed += info.file_size
        if total_uncompressed > MAX_ZIP_TOTAL_UNCOMPRESSED:
            raise ValueError("ZIP 解压总大小超出安全上限")
        rel = info.filename.replace("\\", "/").strip("/")
        if rel in by_name:
            raise ValueError(f"ZIP 包含重复路径: {rel}")
        by_name[rel] = info
    return by_name


MAX_ZIP_RATIO = 200


def _read_zip_member(zf, info, total):
    """Bound actual decompressed bytes, including the manifest, before appending each block."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or info.compress_size <= 0:
        raise ValueError("ZIP 压缩格式或压缩长度非法")
    data = bytearray()
    with zf.open(info) as stream:
        while chunk := stream.read(64 * 1024):
            size = len(data) + len(chunk)
            total += len(chunk)
            if size > MAX_RESOURCE_BYTES or total > MAX_ZIP_TOTAL_UNCOMPRESSED:
                raise ValueError("ZIP 解压数据超出安全上限")
            if size > MAX_ZIP_RATIO * info.compress_size:
                raise ValueError("ZIP 膨胀比超出安全上限")
            data.extend(chunk)
    if len(data) != info.file_size:
        raise ValueError("ZIP 解压大小与声明不符")
    return bytes(data), total


def extract_verified_zip_entries(zip_source: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Verify a pure-data ZIP ``.ma9p``/``.zip`` archive fail-closed and return ``(manifest, payloads)``."""
    raw_size = zip_source.stat().st_size
    if not (22 <= raw_size <= MAX_ARCHIVE_FETCH_BYTES):
        raise ValueError("ZIP 规则包体积超出上限")
    with zip_source.open("rb") as fh:
        fh.seek(raw_size - 22)
        tail = fh.read(22)
    if tail[:4] != _ZIP_EOCD_SIG or tail[-2:] != b"\x00\x00":
        raise ValueError("ZIP 尾部或 EOCD 校验失败")
    try:
        with zipfile.ZipFile(zip_source, "r") as zf:
            by_name = _collect_safe_zip_infos(zf)
            prefix = _strip_zip_common_wrapper(list(by_name))
            raw, total = _read_zip_member(zf, by_name[prefix + "manifest.json"], 0)
            manifest = json.loads(raw.decode("utf-8"))
            expected_files = validate_manifest_dict(manifest)
            payloads: dict[str, bytes] = {}
            for full_rel, info in by_name.items():
                if full_rel == prefix + "manifest.json":
                    continue
                if prefix and not full_rel.startswith(prefix):
                    raise ValueError(f"ZIP 存在目录外文件: {full_rel}")
                sub_rel = full_rel[len(prefix):]
                norm = normalize_rel_path(sub_rel)
                if norm not in expected_files:
                    raise ValueError(f"ZIP 含未登记文件: {sub_rel}")
                if norm in payloads:
                    raise ValueError("ZIP 规范化路径重复")
                raw, total = _read_zip_member(zf, info, total)
                spec = expected_files[norm]
                if len(raw) != spec["size"] or sha256(raw).hexdigest() != spec["sha256"]:
                    raise ValueError(f"规则文件哈希校验失败: {norm}")
                validate_resource_payload(norm, raw)
                payloads[norm] = raw
    except (zipfile.BadZipFile, zlib.error, EOFError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"ZIP 规则包损坏或格式非法: {type(exc).__name__}") from exc
    if set(payloads) != set(expected_files):
        raise ValueError("ZIP 缺少清单声明的规则文件")
    manifest["files"] = expected_files
    return manifest, payloads


def _record_update_meta(root: Path, *, source: str, etag: str | None = None, etag_url: str | None = None) -> None:
    cfg = _read_settings_raw(root)
    cfg["last_source"] = source
    cfg["updated_at"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    if etag and etag_url:
        cfg["etag"] = etag
        cfg["etag_url"] = etag_url
    else:
        cfg.pop("etag", None)
        cfg.pop("etag_url", None)
    _write_settings_raw(root, cfg)


def import_local_override_pack(
    pack_bytes_or_path: bytes | bytearray | memoryview | str | Path,
    data_root: str | Path,
    *,
    source_tag: str = "local",
    expected_sha256: str | None = None,
    app_version: str | None = None,
) -> dict[str, Any]:
    """Import a local ``.ma9p`` / ``.ma9pack`` / ``.zip`` pure-data rule pack atomically."""
    root = Path(data_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp_dir:
        stage = Path(tmp_dir)
        if isinstance(pack_bytes_or_path, (bytes, bytearray, memoryview)):
            raw = bytes(pack_bytes_or_path)
            if not (4 <= len(raw) <= MAX_ARCHIVE_FETCH_BYTES):
                raise ValueError("规则包大小超出允许范围")
            if expected_sha256:
                exp = expected_sha256.strip().lower()
                if not _SHA256_RE.fullmatch(exp) or sha256(raw).hexdigest() != exp:
                    raise ValueError("规则包 SHA-256 校验不匹配")
            src_path = stage / ("incoming.zip" if raw[:4] == _ZIP_MAGIC else "incoming.ma9p")
            src_path.write_bytes(raw)
        else:
            src_path = Path(pack_bytes_or_path).resolve()
            if not src_path.is_file() or src_path.is_symlink():
                raise ValueError("未找到规则包文件")
            if src_path.stat().st_size > MAX_ARCHIVE_FETCH_BYTES:
                raise ValueError("规则包体积超出上限")
            if expected_sha256:
                exp = expected_sha256.strip().lower()
                if not _SHA256_RE.fullmatch(exp) or sha256(src_path.read_bytes()).hexdigest() != exp:
                    raise ValueError("规则包 SHA-256 校验不匹配")

        if app_version:
            manifest, _ = extract_verified_pack_entries(src_path)
            min_app = manifest.get("min_app_version")
            if min_app and _version_lt(app_version, str(min_app)):
                raise ValueError(f"当前应用版本过低，需 >= {min_app}")
        install_override_pack(src_path, root)

    _record_update_meta(root, source=source_tag)
    return rule_pack_panel_status(root)


def reset_override_pack(data_root: str | Path) -> dict[str, Any]:
    """Atomically remove external rule overrides and restore builtin default assets."""
    root = Path(data_root).resolve()
    overrides = root / "overrides"
    if overrides.exists() or overrides.is_symlink():
        trash = root / f".overrides_reset_{os.getpid()}_{os.urandom(4).hex()}"
        try:
            os.replace(overrides, trash)
        finally:
            if trash.exists():
                shutil.rmtree(trash, ignore_errors=True)
    cfg = _read_settings_raw(root)
    cfg.pop("etag", None)
    cfg.pop("etag_url", None)
    cfg["last_source"] = "builtin"
    cfg["updated_at"] = ""
    if root.is_dir():
        _write_settings_raw(root, cfg)
    log("PKG", 2, "override_reset")
    return rule_pack_panel_status(root)


def _default_https_fetch(
    url: str,
    *,
    etag: str | None = None,
    max_bytes: int = MAX_ARCHIVE_FETCH_BYTES,
    timeout: float = 8.0,
) -> tuple[int, str | None, bytes]:
    clean = validate_https_rule_url(url)
    headers = {"User-Agent": "MA9-RuleUpdater/1.0", "Accept": "application/json, application/octet-stream"}
    if etag:
        headers["If-None-Match"] = etag
    req = Request(clean, headers=headers)
    try:
        with build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
            body = resp.read(max_bytes + 1)
            if resp.status != 200 or not (0 < len(body) <= max_bytes):
                raise ValueError("远程规则响应大小或状态异常")
            return 200, resp.headers.get("ETag"), body
    except HTTPError as exc:
        if exc.code == 304:
            return 304, etag, b""
        raise


def _matches_builtin_rules(bundle_root: Path, files: Mapping[str, dict[str, Any]]) -> bool:
    """Compare validated manifest entries with the files bundled by the application."""
    resolver = ResourceResolver(bundle_root)
    try:
        for norm, spec in files.items():
            path = resolver.builtin_path(norm).resolve()
            if not path.is_relative_to(resolver.bundle_root) or not path.is_file():
                return False
            if not 0 < path.stat().st_size <= MAX_RESOURCE_BYTES:
                return False
            with path.open("rb") as fh:
                raw = fh.read(MAX_RESOURCE_BYTES + 1)
            validate_resource_payload(norm, raw)
            if len(raw) == spec["size"] and sha256(raw).hexdigest() == spec["sha256"]:
                continue
            # Git checkouts on Windows can differ only in JSON line endings.
            # This comparison can only skip an install. Archive checks always use the exact bytes.
            if path.suffix != ".json":
                return False
            alt = raw.replace(b"\r\n", b"\n") if b"\r\n" in raw else raw.replace(b"\n", b"\r\n")
            if len(alt) != spec["size"] or sha256(alt).hexdigest() != spec["sha256"]:
                return False
    except (OSError, RuntimeError, ValueError):
        return False
    return True


def _older_pack(incoming, active):
    """Compare like-for-like numeric or date releases. Do not guess the order of custom tags."""
    def key(value):
        match = re.fullmatch(r"[vV]?(\d+(?:\.\d+)*)(?:-r(\d+))?", str(value or ""))
        if not match:
            return None
        parts = tuple(int(x) for x in match[1].split("."))
        return (parts[0] >= 1000, parts + (0,)*max(0, 3-len(parts)), int(match[2] or 0))
    new, old = key(incoming), key(active)
    return bool(new and old and new[0] == old[0] and new < old)


def _builtin_current_result(root: Path) -> dict[str, Any]:
    return {
        "ok": True,
        "updated": False,
        "message_zh": "当前内置规则已是最新",
        "status": rule_pack_panel_status(root),
    }


def _install_from_remote_manifest(
    doc: Mapping[str, Any],
    root: Path,
    *,
    fetcher: Callable[..., tuple[int, str | None, bytes]],
    timeout: float,
    etag: str | None,
    manifest_url: str,
    bundle_root: Path | None = None,
    app_version: str | None = None,
) -> dict[str, Any]:
    if doc.get("schema_version") != 1:
        raise ValueError("在线规则清单版本不受支持")
    ver = doc.get("pack_version")
    pack_url = doc.get("pack_url")
    digest = doc.get("pack_sha256")
    size = doc.get("pack_size")
    min_app = doc.get("min_app_version")
    if (not isinstance(ver, str) or not _SAFE_VERSION_RE.fullmatch(ver)
            or not isinstance(pack_url, str)
            or not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest)
            or type(size) is not int or not (4 <= size <= MAX_ARCHIVE_FETCH_BYTES)
            or (min_app is not None and (not isinstance(min_app, str) or not _SAFE_VERSION_RE.fullmatch(min_app)))):
        raise ValueError("在线规则清单字段校验未通过")
    validate_https_rule_url(pack_url)
    if app_version and min_app and _version_lt(app_version, min_app):
        raise ValueError(f"当前应用版本过低，需 >= {min_app}")
    expected_remote_files: dict[str, dict[str, Any]] | None = None
    if "files" in doc:
        expected_remote_files = validate_manifest_dict({
            "schema_version": 1, "pack_version": ver,
            "created_at": str(doc.get("created_at") or "1970-01-01T00:00:00+00:00"),
            "min_app_version": min_app, "files": doc["files"],
        })
        if bundle_root is not None and _matches_builtin_rules(bundle_root, expected_remote_files):
            return _builtin_current_result(root)
    cur = override_status(root)
    if cur.get("active") and cur.get("valid") and _older_pack(ver, cur.get("pack_version")):
        return {"ok": True, "updated": False, "message_zh": "本地规则版本更高，已保留",
                "status": rule_pack_panel_status(root)}
    if cur.get("active") and cur.get("valid") and cur.get("pack_version") == ver:
        _record_update_meta(root, source="online", etag=etag, etag_url=manifest_url)
        return {
            "ok": True,
            "updated": False,
            "message_zh": f"当前已是最新规则包（{ver}）",
            "status": rule_pack_panel_status(root),
        }
    st_code, _, pack_bytes = fetcher(pack_url, etag=None, max_bytes=size, timeout=timeout)
    if st_code != 200 or len(pack_bytes) != size or sha256(pack_bytes).hexdigest() != digest:
        raise ValueError("规则包下载摘要不匹配，已拒绝安装")
    with tempfile.TemporaryDirectory(dir=root) as tmp_dir:
        tmp_pack = Path(tmp_dir) / "remote.ma9p"
        tmp_pack.write_bytes(pack_bytes)
        inner_manifest, _ = extract_verified_pack_entries(tmp_pack)
        if inner_manifest.get("pack_version") != ver:
            raise ValueError("规则包版本号与远端清单不一致")
        if expected_remote_files is not None and inner_manifest.get("files") != expected_remote_files:
            raise ValueError("规则包文件清单与远端索引不一致")
        inner_min = inner_manifest.get("min_app_version")
        if app_version and inner_min and _version_lt(app_version, str(inner_min)):
            raise ValueError(f"当前应用版本过低，需 >= {inner_min}")
        if (bundle_root is not None and expected_remote_files is None
                and _matches_builtin_rules(bundle_root, inner_manifest["files"])):
            return _builtin_current_result(root)
        install_override_pack(tmp_pack, root)
    _record_update_meta(root, source="online", etag=etag, etag_url=manifest_url)
    panel = rule_pack_panel_status(root)
    return {
        "ok": True,
        "updated": True,
        "message_zh": f"已更新到规则包 {panel['pack_version']}（{panel['file_count']} 项）",
        "status": panel,
    }


def pull_online_override_pack(
    data_root: str | Path,
    url: str | None = None,
    *,
    expected_sha256: str | None = None,
    bundle_root: str | Path | None = None,
    app_version: str | None = None,
    fetch_fn: Callable[..., tuple[int, str | None, bytes]] | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Pull and verify a pure-data rule pack over HTTPS; fail silently without breaking local state."""
    root = Path(data_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    cfg = _read_settings_raw(root)
    custom = str(url or "").strip() or str(cfg.get("mirror_url") or "").strip()
    sources = (custom,) if custom else (DEFAULT_RULE_MANIFEST_URL, BACKUP_RULE_MANIFEST_URL)
    fetcher = fetch_fn or _default_https_fetch

    def pull(target_url):
        clean_url = validate_https_rule_url(target_url)
        cur = override_status(root)
        cached_etag = (
            str(cfg.get("etag"))
            if (cfg.get("etag") and cfg.get("etag_url") == clean_url and cur.get("active") and cur.get("valid"))
            else None
        )
        code, new_etag, body = fetcher(
            clean_url, etag=cached_etag, max_bytes=MAX_ARCHIVE_FETCH_BYTES if custom else MAX_MANIFEST_FETCH_BYTES,
            timeout=timeout
        )
        if code == 304 and cached_etag:
            return {
                "ok": True,
                "updated": False,
                "message_zh": f"规则已是最新（{cur.get('pack_version', 'builtin')}）",
                "status": rule_pack_panel_status(root),
            }
        if code != 200:
            raise ValueError(f"规则源响应异常 HTTP {code}")
        if custom and body[:4] in (_MA9P_MAGIC, _ZIP_MAGIC):
            panel = import_local_override_pack(
                body,
                root,
                source_tag="online",
                expected_sha256=expected_sha256,
                app_version=app_version,
            )
            _record_update_meta(root, source="online", etag=new_etag, etag_url=clean_url)
            return {
                "ok": True,
                "updated": True,
                "message_zh": f"已更新到规则包 {panel['pack_version']}（{panel['file_count']} 项）",
                "status": rule_pack_panel_status(root),
            }
        if len(body) > MAX_MANIFEST_FETCH_BYTES:
            raise ValueError("规则清单体积超限")
        manifest_doc = json.loads(body.decode("utf-8"))
        if not isinstance(manifest_doc, Mapping):
            raise ValueError("规则清单格式无效")
        return _install_from_remote_manifest(manifest_doc, root, fetcher=fetcher, timeout=timeout,
                                             etag=new_etag, manifest_url=clean_url, app_version=app_version,
                                             bundle_root=Path(bundle_root) if bundle_root is not None else None)

    for source in sources:
        try:
            return pull(source)
        except (OSError, URLError, HTTPException, ValueError, KeyError, zipfile.BadZipFile) as exc:
            log("PKG", 2, "online_update_skipped", error=type(exc).__name__, reason=str(exc)[:100])
            reason = str(exc) if isinstance(exc, ValueError) else "网络暂不可达，继续使用本地规则"
    return {"ok": False, "updated": False, "message_zh": reason[:48], "status": rule_pack_panel_status(root)}


__all__ = [
    "DEFAULT_RULE_MANIFEST_URL",
    "BACKUP_RULE_MANIFEST_URL",
    "RULE_UPDATE_CONFIG_REL",
    "extract_verified_zip_entries",
    "import_local_override_pack",
    "pull_online_override_pack",
    "reset_override_pack",
    "rule_pack_panel_status",
    "save_rule_update_url",
    "validate_https_rule_url",
]
