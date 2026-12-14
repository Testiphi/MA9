"""Developer-only RP-01 publication. All paths are fixed relative to MA9."""
import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path

CSV = "data/sources/国服_a9mmgj_top.csv"
OVERRIDES = "data/sources/vehicle_league_overrides.json"
CATALOG = "data/generated/vehicle_catalog.json"
STRATEGY = "data/generated/duel_mea_strategy.json"
AUTO = "data/generated/duel_auto_candidates.json"
OUTPUTS = (CSV, CATALOG, STRATEGY, AUTO)
LOCAL = (*OUTPUTS, OVERRIDES)
STORE = "build/rp01-backups"


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def encode(doc):
    return (json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()


def hashes(blobs):
    return {k: digest(v) for k,v in blobs.items()}


def inside(root, name):
    path = root / name
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"redirected path: {path}")
    return path


def snapshot(root):
    return {k: inside(root,k).read_bytes() for k in LOCAL}


def replace(path, blob):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def restore(root, identifier, *, recover=False):
    if not re.fullmatch("[0-9a-f]{32}", identifier):
        raise ValueError("invalid backup ID")
    store = inside(root, STORE)
    backup = inside(store, identifier)
    journal = inside(store, "pending")
    if recover:
        if journal.read_text("ascii") != identifier:
            raise ValueError("different pending transaction")
    elif journal.exists():
        raise ValueError("pending transaction; use --recover after stopping writer")
    meta = json.loads(inside(backup, "manifest.json").read_bytes())
    if meta["id"] != identifier:
        raise ValueError("wrong backup")
    old = {k:inside(backup,Path(k).name).read_bytes() for k in LOCAL}
    if hashes(old) != meta["before"]:
        raise ValueError("backup checksum mismatch")
    current = hashes(snapshot(root))
    for k in LOCAL:
        if current[k] != meta["after"][k] and not (recover and current[k] == meta["before"][k]):
            raise ValueError(f"rollback would overwrite later edits: {k}")
    if not recover:
        with journal.open("x",encoding="ascii") as f:
            f.write(identifier)
    for k in OUTPUTS:
        if current[k] != meta["before"][k]:
            if digest(inside(root,k).read_bytes()) != current[k]:
                raise ValueError(f"concurrent modification: {k}")
            replace(inside(root,k), old[k])
    if hashes(snapshot(root)) != meta["before"]:
        raise ValueError("restore verification failed")
    replace(backup/"state", b"restored")
    journal.unlink()
    return {"status":"restored","id":identifier,"sha256":meta["before"]}


def publish(root, source, skip_csv, expected, prepare):
    # Re-run the entire conversion, including local baselines and policy, before writing.
    report, output = prepare(root, source, skip_csv)
    if expected != report["approval_sha256"]:
        raise ValueError("review digest changed; repeat --dry-run")
    old = snapshot(root)
    if hashes(old) != report["before"]:
        raise ValueError("local files changed")
    store = inside(root, STORE)
    store.mkdir(parents=True, exist_ok=True)
    journal = inside(store, "pending")
    if journal.exists():
        raise ValueError("unfinished transaction: " + journal.read_text("ascii"))
    identifier = uuid.uuid4().hex
    backup = inside(store, identifier)
    backup.mkdir()
    for k,blob in old.items():
        replace(backup/Path(k).name, blob)
    replace(backup/"manifest.json", encode(dict(report,id=identifier)))
    if any((backup/Path(k).name).read_bytes() != blob for k,blob in old.items()):
        raise ValueError("backup verification failed")
    with journal.open("x",encoding="ascii") as f:
        f.write(identifier)
        f.flush()
        os.fsync(f.fileno())
    try:
        fresh, _ = prepare(root, source, skip_csv)
        if fresh["approval_sha256"] != expected:
            raise ValueError("input changed during staging")
    except BaseException:
        journal.unlink()
        raise
    try:
        for k in OUTPUTS:
            if old[k] != output[k]:
                if inside(root,k).read_bytes() != old[k]:
                    raise ValueError(f"concurrent modification: {k}")
                replace(inside(root,k), output[k])
        if hashes(snapshot(root)) != report["after"]:
            raise ValueError("publication verification failed")
        replace(backup/"state", b"applied")
    except BaseException:
        restore(root, identifier, recover=True)
        raise
    journal.unlink()
    return {"status":"applied","id":identifier,"sha256":report["after"]}
