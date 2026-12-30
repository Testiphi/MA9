"""Compare, build with images and sandbox-check an MA9 rule pack. No network without --deploy."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile

if __package__:
    from . import build_rule_pack as rules
else:
    import build_rule_pack as rules

DEFAULT_KEY = Path("~/.ssh/racepick_deploy_ed25519")
_NAME = re.compile(r"ma9-rules-[A-Za-z0-9][A-Za-z0-9._+-]{0,63}\.ma9p")


def _sha(path):
    return sha256(path.read_bytes()).hexdigest()


def _verify(pack, latest, expected=None, *, sandbox=False):
    check = rules.verify_rule_pack(pack, manifest_path=latest, expected_sha256=expected, sandbox_test=sandbox)
    if not check["ok"] or sandbox and not check["sandbox_verified"]:
        raise ValueError(f"rule verification failed: {check['errors']}")
    return check


def _local_baseline(path):
    if not path:
        return None
    if path.is_dir() and (path / "latest.json").is_file():
        path = path / "latest.json"
    if path.suffix == ".json":
        doc = json.loads(path.read_bytes())
        name = doc.get("pack_filename", "")
        if not _NAME.fullmatch(name):
            raise ValueError("invalid pack_filename in baseline")
        sibling = path.parent / name
        if sibling.is_file():
            _verify(sibling, path)
            return sibling
    return path


def _snapshot(root, folder, version):
    # Diff and archive the same bytes even if an editor saves a rule halfway through.
    payloads = rules.collect_rule_payloads(root, include_images=True)
    files = {}
    for name, data in payloads.items():
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        files[name] = {"sha256": sha256(data).hexdigest(), "size": len(data)}
    doc = dict(schema_version=1, pack_version=version, created_at=datetime.now(timezone.utc).isoformat(),
               min_app_version=rules.detect_min_app_version(root), files=files)
    rules.resource_pack.validate_manifest_dict(doc)
    (folder / "manifest.json").write_text(json.dumps(doc), encoding="utf-8")
    return doc


# Only names already restricted to single shell tokens reach these commands.
# Both uploads are private to this attempt. The manifest is the sole commit point.
_COMMIT = """set -eu
cd "$1"
stage="$2"
name="$3"
exec 9>.ma9-publish.lock
flock -x 9
current=absent
if [ -f latest.json ]; then current=$(sha256sum latest.json); current=${current%% *}; fi
[ "$current" = "$6" ] || { echo 'live manifest changed' >&2; exit 10; }
printf '%s  %s\\n' "$4" "$stage/$name" "$5" "$stage/.latest.json.tmp" | sha256sum -c -
chmod 644 "$stage/$name" "$stage/.latest.json.tmp"
if [ -e "$name" ]; then
    printf '%s  %s\\n' "$4" "$name" | sha256sum -c -
else
    ln "$stage/$name" "$name"
fi
mv -f "$stage/.latest.json.tmp" latest.json
"""


class Remote:
    def __init__(self, dest, key):
        host, sep, directory = dest.partition(":")
        if (not sep or not re.fullmatch(r"(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9][a-zA-Z0-9.-]*", host)
                or not re.fullmatch(r"/(?:[\w.-]+/)*[\w.-]+/?", directory, re.ASCII)
                or set(directory.split("/")) & {".", ".."}):
            raise ValueError("expected [user@]host:/absolute/directory")
        self.host, self.directory = host, directory.rstrip("/")
        self.options = ["-oBatchMode=yes", "-oIdentitiesOnly=yes", "-oStrictHostKeyChecking=yes",
                        "-oConnectTimeout=10", "-i", str(Path(key).expanduser())]
        self.baseline_hash = "absent"

    def _ssh(self, script, *args):
        proc = subprocess.run(["ssh", *self.options, self.host, "sh", "-s", "--", self.directory, *args],
                              input=script.encode(), stdout=subprocess.PIPE, check=True, timeout=90)
        return proc.stdout

    def _scp(self, src, dst):
        subprocess.run(["scp", *self.options, str(src), str(dst)], check=True, timeout=180)

    def baseline(self, folder):
        raw = self._ssh('set -eu\ncd "$1"\nif [ -f latest.json ]; then cat latest.json; fi\n')
        if not raw:
            return None
        doc = json.loads(raw)
        name = doc.get("pack_filename", "")
        if not _NAME.fullmatch(name):
            raise ValueError("invalid live pack name")
        self.baseline_hash = sha256(raw).hexdigest()
        latest = folder / "latest.json"
        latest.write_bytes(raw)
        pack = folder / name
        self._scp(f"{self.host}:{self.directory}/{name}", pack)
        _verify(pack, latest)
        return pack

    def publish(self, pack, latest, pack_hash, manifest_hash):
        if (not _NAME.fullmatch(pack.name) or _sha(pack) != pack_hash or _sha(latest) != manifest_hash):
            raise ValueError("verified artifacts changed before upload")
        stage = ".ma9-staging-" + secrets.token_hex(12)
        prefix = f"{self.host}:{self.directory}/{stage}"
        self._ssh('set -eu\ncd "$1"\nmkdir -m 700 "$2"\n', stage)
        try:
            self._scp(pack, f"{prefix}/{pack.name}")
            self._scp(latest, f"{prefix}/.latest.json.tmp")
            self._ssh(_COMMIT, stage, pack.name, pack_hash, manifest_hash, self.baseline_hash)
        finally:
            try:
                self._ssh('set -eu\ncd "$1/$2"\nrm -f -- "$3" .latest.json.tmp\ncd ..\nrmdir "$2"\n',
                          stage, pack.name)
            except (OSError, subprocess.SubprocessError):
                print(f"check leftover staging directory {stage}", file=sys.stderr)


def publish(*, root=rules.REPO_ROOT, version=None, baseline=None, out_dir=None, deploy=False,
            destination=None, key=DEFAULT_KEY, base_url=rules.DEFAULT_BASE_URL, notes=None):
    """A dry run uses local files only. Deployment always compares the current server snapshot."""
    root = Path(root).resolve()
    version = version or datetime.now(timezone.utc).strftime("%Y.%m.%d-r%H%M%S")
    if not rules.resource_pack._SAFE_VERSION_RE.fullmatch(version):
        raise ValueError("invalid version")
    out = Path(out_dir or root / "dist/rule-releases").resolve()
    destination = destination or os.environ.get("MA9_RULE_PACK_REMOTE", "").strip()
    if deploy and not destination:
        raise ValueError("--deploy requires --destination or MA9_RULE_PACK_REMOTE ([user@]host:/absolute/directory)")
    peer = Remote(destination, key) if deploy else None
    with tempfile.TemporaryDirectory(prefix="ma9-rules-") as tmp:
        work = Path(tmp)
        snapshot = _snapshot(root, work / "snapshot", version)
        if peer:
            old = peer.baseline(work)
            if baseline is not None:
                supplied = _local_baseline(Path(baseline))
                if not old or not supplied.is_file() or _sha(old) != _sha(supplied):
                    raise ValueError("local baseline does not match the active remote archive")
        else:
            hints = (root / "dist" / name / "latest.json" for name in ("ma9-rules-deploy", "rule-pack"))
            old = _local_baseline(Path(baseline) if baseline else next((p for p in hints if p.is_file()), None))
        if old:
            diff = rules.diff_rule_packs(old, work / "snapshot")
        else:
            diff = dict(old_version=None, new_version=version, has_changes=True, unchanged_count=0,
                        added=[dict(path=k, **v) for k, v in snapshot["files"].items()], removed=[], modified=[])
        if peer and old and diff["has_changes"] and (version == diff["old_version"]
                or rules.resource_updater._older_pack(version, diff["old_version"])):
            raise ValueError("choose a newer, unused version")
        out.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix=f"{version}-", dir=out))
        built = rules.build_rule_pack(repo_root=work / "snapshot", pack_version=version, out_dir=output,
                                      include_images=True, base_url=base_url, notes=notes,
                                      min_app_version=snapshot["min_app_version"], created_at=snapshot["created_at"])
        pack, latest = Path(built["pack_path"]), Path(built["manifest_path"])
        manifest_hash = _sha(latest)
        verified = _verify(pack, latest, built["pack_sha256"], sandbox=True)
        if json.loads(latest.read_bytes())["files"] != snapshot["files"]:
            raise ValueError("built pack does not match reviewed diff")
        result = dict(mode="deploy" if peer else "dry-run", published=False, diff=diff,
                      pack=str(pack), manifest=str(latest), sha256=built["pack_sha256"],
                      sandbox_verified=verified["sandbox_verified"], file_count=built["file_count"])
        (output / "diff.json").write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
        if peer and diff["has_changes"]:
            peer.publish(pack, latest, built["pack_sha256"], manifest_hash)
            result["published"] = True
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="local only (default)")
    mode.add_argument("--deploy", action="store_true", help="compare live rules and deploy over SSH")
    parser.add_argument("--root", type=Path, default=rules.REPO_ROOT)
    parser.add_argument("--version")
    parser.add_argument("--baseline", type=Path, help="local .ma9p, latest.json or directory")
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--destination", help="SSH target (defaults to MA9_RULE_PACK_REMOTE)")
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY)
    parser.add_argument("--base-url", default=rules.DEFAULT_BASE_URL)
    parser.add_argument("--notes")
    parser.add_argument("--json", action="store_true")
    opts = vars(parser.parse_args(argv))
    as_json = opts.pop("json")
    opts.pop("dry_run")
    try:
        report = publish(**opts)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"rule release failed: {exc}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        diff = report["diff"]
        print(report["mode"], diff["old_version"] or "no local baseline", "->", diff["new_version"])
        print("added", len(diff["added"]), "modified", len(diff["modified"]), "removed", len(diff["removed"]))
        for item in diff["modified"]:
            print(item["path"], json.dumps(item.get("semantic", {}), ensure_ascii=False))
        print("sandbox OK", report["sha256"], report["pack"])
        print("published" if report["published"] else "no remote changes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
