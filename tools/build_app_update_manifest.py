"""Generate the MA9 app-update manifest from an already signed local release APK."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

BASE_URL = "https://racepick.cn/ma9-rules"
PACKAGE_NAME = "com.ma9.host"
MAX_APK_BYTES = 250 * 1024 * 1024
APK_FILENAME = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]*[.]apk")
VERSION_NAME = re.compile(r"[0-9][0-9A-Za-z.+_-]{0,39}")


def build_manifest(apk: Path, aapt2: Path, apksigner: Path) -> dict:
    apk = apk.resolve(strict=True)
    if not apk.is_file() or not APK_FILENAME.fullmatch(apk.name):
        raise ValueError("APK must be a file with a URL-safe .apk filename")
    length = apk.stat().st_size
    if not 0 < length <= MAX_APK_BYTES:
        raise ValueError("APK size is outside the app update limit")

    subprocess.run([str(apksigner), "verify", str(apk)], check=True)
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
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path, help="Already signed release APK")
    parser.add_argument("--aapt2", type=Path, required=True, help="Android SDK build-tools aapt2 executable")
    parser.add_argument("--apksigner", type=Path, required=True, help="Android SDK build-tools apksigner executable")
    parser.add_argument("--output", type=Path, required=True, help="Local output app_latest.json")
    args = parser.parse_args()
    if args.output.name != "app_latest.json":
        parser.error("output filename must be app_latest.json")
    try:
        manifest = build_manifest(args.apk, args.aapt2.resolve(strict=True), args.apksigner.resolve(strict=True))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
