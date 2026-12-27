"""Generate or verify app_latest.json beside an already signed local MA9 APK.

Use --baseline-apk to check that the candidate replaces an earlier release
with the same current signing certificates and a strictly larger version code.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

BASE_URL = "https://racepick.cn/ma9-rules"
PACKAGE_NAME = "com.ma9.host"
MAX_APK_BYTES = 250 * 1024 * 1024
APK_FILENAME = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]*[.]apk")
VERSION_NAME = re.compile(r"[0-9][0-9A-Za-z.+_-]{0,39}")
SIGNER_DIGEST = re.compile(
    r"^Signer #[0-9]+ certificate SHA-256 digest: ([0-9A-Fa-f]{64})$", re.MULTILINE,
)


def _inspect_apk(apk: Path, aapt2: Path, apksigner: Path, *, compare_signers: bool) -> tuple[dict, set[str]]:
    apk = apk.resolve(strict=True)
    if not apk.is_file() or not APK_FILENAME.fullmatch(apk.name):
        raise ValueError("APK must be a file with a URL-safe .apk filename")
    length = apk.stat().st_size
    if not 0 < length <= MAX_APK_BYTES:
        raise ValueError("APK size is outside the app update limit")

    verify = [str(apksigner), "verify"]
    signers = set()
    if compare_signers:
        verified = subprocess.run(
            [*verify, "--print-certs", str(apk)], check=True, capture_output=True, text=True, encoding="utf-8",
        )
        signers = {fingerprint.lower() for fingerprint in SIGNER_DIGEST.findall(verified.stdout)}
        if not signers:
            raise ValueError("Could not read current APK signing certificates")
    else:
        subprocess.run([*verify, str(apk)], check=True)
    result = subprocess.run(
        [str(aapt2), "dump", "badging", str(apk)],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    package_line = next((line for line in result.stdout.splitlines() if line.startswith("package: ")), "")
    attributes = dict(re.findall(r"([a-zA-Z]+)='([^']*)'", package_line))
    if attributes.get("name") != PACKAGE_NAME:
        raise ValueError(f"APK package must be {PACKAGE_NAME}")
    name = attributes.get("versionName", "")
    if not VERSION_NAME.fullmatch(name):
        raise ValueError("APK version name is invalid")
    low = attributes.get("versionCode", "")
    major = attributes.get("versionCodeMajor", "0")
    if not low.isascii() or not low.isdecimal() or not major.isascii() or not major.isdecimal():
        raise ValueError("APK version code is invalid")
    low, major = int(low), int(major)
    code = (major << 32) | low
    if not (0 <= low < 2**32 and 0 < code < 2**63):
        raise ValueError("APK version code is outside the app update limit")

    digest = hashlib.sha256()
    with apk.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "schema_version": 1,
        "package_name": PACKAGE_NAME,
        "version_code": code,
        "version_name": name,
        "apk_url": f"{BASE_URL}/{apk.name}",
        "apk_bytes": length,
        "sha256": digest.hexdigest(),
    }, signers


def build_manifest(apk: Path, aapt2: Path, apksigner: Path, *, baseline_apk: Path | None = None) -> dict:
    candidate, signers = _inspect_apk(apk, aapt2, apksigner, compare_signers=baseline_apk is not None)
    if baseline_apk is not None:
        baseline, old_signers = _inspect_apk(baseline_apk, aapt2, apksigner, compare_signers=True)
        if candidate["version_code"] <= baseline["version_code"]:
            raise ValueError("Candidate APK must have a strictly larger Android version code")
        if signers != old_signers:
            raise ValueError("Candidate APK signing certificates differ from the baseline APK")
    return candidate


def verify_manifest(path: Path, expected: dict) -> None:
    if not 0 < path.stat().st_size <= 16 * 1024:
        raise ValueError("Manifest size is outside the Android client limit")
    current = json.loads(path.read_text(encoding="utf-8"))
    if type(current) is not dict or any(type(current.get(key)) is not type(value) for key, value in expected.items()):
        raise ValueError("Manifest is missing required fields or has incorrect field types")
    if current != expected:
        mismatched = sorted(key for key in current.keys() | expected.keys() if current.get(key) != expected.get(key))
        raise ValueError("Manifest differs from the verified APK: " + ", ".join(mismatched))


def _write_manifest(path: Path, manifest: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=".app_latest-", delete=False) as file:
            temporary = Path(file.name)
            file.write(json.dumps(manifest, indent=2) + "\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path, help="Already signed release APK")
    parser.add_argument("--aapt2", type=Path, required=True, help="Android SDK build-tools aapt2 executable")
    parser.add_argument("--apksigner", type=Path, required=True, help="Android SDK build-tools apksigner executable")
    parser.add_argument("--baseline-apk", type=Path, help="Earlier signed APK to verify version and signer continuity")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="Write a local app_latest.json")
    mode.add_argument("--verify", type=Path, help="Check an existing local app_latest.json")
    args = parser.parse_args()
    local_manifest = args.output or args.verify
    if local_manifest.name != "app_latest.json":
        parser.error("manifest filename must be app_latest.json")
    try:
        manifest = build_manifest(
            args.apk, args.aapt2.resolve(strict=True), args.apksigner.resolve(strict=True),
            baseline_apk=args.baseline_apk,
        )
        if args.verify:
            verify_manifest(local_manifest, manifest)
        else:
            _write_manifest(local_manifest, manifest)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
