"""MA9P v1. Offsets are relative to payload. Metadata is always plain UTF-8."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
from io import BytesIO
from hashlib import sha256
import json
import mmap
import os
from pathlib import Path, PurePosixPath
from struct import Struct
import tempfile
from zlib import crc32, error as ZlibError

MAX_ENTRY_BYTES = 32 * 1024 * 1024
HEADER = Struct("<4sHHII16s")
ENTRY = Struct("<IIQQ16s")


@dataclass(frozen=True)
class PackEntry:
    name_hash: int
    flags: int
    offset: int
    size: int
    sha256: bytes


def _key(name):
    return int.from_bytes(sha256(name.encode()).digest()[:4], "little") or 1


def build_pack(src_dir, out_path, *, compress=False, cohort=None, ocr=None, now=None):
    root, dest = Path(src_dir).resolve(), Path(out_path).resolve()
    if not root.is_dir() or dest.is_relative_to(root):
        raise ValueError("pack must be outside the source directory")
    manifest = root / "baseline_manifest.json"
    base = json.loads(manifest.read_bytes()) if manifest.exists() else {}
    sources = []
    for path in root.rglob("*"):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("unexpected link")
        name = path.relative_to(root).as_posix()
        sources.append((_key(name), name, path))
    sources.sort()
    count = 1 + len(sources)
    meta = dict(version=base.get("version", "1"), framework=base.get("framework_version", "unknown"),
                built_at=(now or datetime.now(timezone.utc)).isoformat(), entries=count,
                cohort=cohort or {}, ocr=ocr or {}, paths=[name for _, name, _ in sources])
    data = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".tmp", delete=False)
    temp = Path(tmp.name)
    try:
        with tmp as stream:
            start = HEADER.size + count * ENTRY.size
            stream.seek(start)
            stream.write(data)
            table = bytearray(ENTRY.pack(0, 2, 0, len(data), sha256(data).digest()[:16]))
            for key, name, path in sources:
                offset = stream.tell() - start
                directory = path.is_dir()
                digest = sha256()
                if not directory:
                    with path.open("rb") as src:
                        sink = gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) if compress else stream
                        try:
                            for block in iter(lambda: src.read(1024 * 1024), b""):
                                digest.update(block)
                                sink.write(block)
                        finally:
                            if compress:
                                sink.close()
                    expected = base.get("files", {}).get(name)
                    if expected and expected != digest.hexdigest():
                        raise ValueError("source changed: " + name)
                table.extend(ENTRY.pack(key, int(directory), offset, stream.tell()-start-offset, digest.digest()[:16]))
            stream.seek(0)
            stream.write(HEADER.pack(b"MA9P", 1, int(compress), count, crc32(table), bytes(16)))
            stream.write(table)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)
    return meta


@contextmanager
def _open(path):
    with Path(path).open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        if len(mm) < HEADER.size:
            raise ValueError("short header")
        magic, version, flags, n, crc, reserved = HEADER.unpack_from(mm)
        start = HEADER.size + ENTRY.size*n
        if (magic != b"MA9P" or version != 1 or flags > 1 or reserved != bytes(16)
                or not n or n > 1000000 or start > len(mm)):
            raise ValueError("invalid header")
        table = mm[HEADER.size:start]
        if crc32(table) != crc:
            raise ValueError("table CRC mismatch")
        head = PackEntry(*ENTRY.unpack_from(table))
        if (head.name_hash, head.flags, head.offset) != (0, 2, 0) or head.size > MAX_ENTRY_BYTES:
            raise ValueError("invalid meta entry")
        data = mm[start:start+head.size]
        if len(data) != head.size or sha256(data).digest()[:16] != head.sha256:
            raise ValueError("meta.json digest mismatch")
        meta = json.loads(data)
        if (not isinstance(meta, dict) or meta.get("entries") != n or not isinstance(meta.get("paths"), list)
                or len(meta["paths"]) != n-1):
            raise ValueError("bad meta index")
        yield mm, start, flags, table, meta


def read_meta(pack_path):
    with _open(pack_path) as info:
        return info[-1]


def list_entries(pack_path):
    with _open(pack_path) as info:
        return [PackEntry(*row) for row in ENTRY.iter_unpack(info[3])]


def _read(mm, start, flags, entry):
    pos = start + entry.offset
    if entry.flags not in (0, 1) or pos + entry.size > len(mm) or (entry.flags and entry.size):
        raise ValueError("invalid bounds")
    data = mm[pos:pos+entry.size]
    if flags and not entry.flags:
        with gzip.GzipFile(fileobj=BytesIO(data), mode="rb") as stream:
            data = stream.read(MAX_ENTRY_BYTES + 1)
        if len(data) > MAX_ENTRY_BYTES:
            raise ValueError("decompressed MA9P entry exceeds size limit")
    if sha256(data).digest()[:16] != entry.sha256:
        raise ValueError("digest mismatch")
    return data


def read_entry(pack_path, rel_path):
    name = PurePosixPath(str(rel_path).replace(chr(92), "/")).as_posix()
    key = _key(name)
    with _open(pack_path) as (mm, start, flags, table, meta):
        lo, hi = 1, meta["entries"]
        while lo < hi:
            mid = (lo + hi) // 2
            if ENTRY.unpack_from(table, mid*ENTRY.size)[0] < key:
                lo = mid + 1
            else:
                hi = mid
        for i in range(lo, meta["entries"]):
            entry = PackEntry(*ENTRY.unpack_from(table, i*ENTRY.size))
            if entry.name_hash != key:
                break
            if meta["paths"][i-1] == name:
                if entry.flags == 1:
                    raise IsADirectoryError(name)
                return _read(mm, start, flags, entry)
    raise FileNotFoundError(name)


def verify_pack(pack_path):
    errors = []
    try:
        with _open(pack_path) as (mm, start, flags, table, meta):
            prev, offset = 0, ENTRY.unpack_from(table)[3]
            seen = set()
            for i, name in enumerate(meta["paths"], 1):
                entry = PackEntry(*ENTRY.unpack_from(table, i*ENTRY.size))
                if (not isinstance(name, str) or name in seen or entry.name_hash != _key(name)
                        or entry.name_hash < prev or entry.offset != offset):
                    raise ValueError(f"invalid index at {i}")
                prev, offset = entry.name_hash, offset + entry.size
                seen.add(name)
                try:
                    _read(mm, start, flags, entry)
                except (ValueError, OSError, EOFError, ZlibError) as exc:
                    errors.append(f"{name}: {exc}")
            if start+offset != len(mm):
                errors.append("payload size mismatch")
    except (OSError, ValueError) as exc:
        errors.append(str(exc))
    return not errors, errors
