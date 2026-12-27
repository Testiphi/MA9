"""Generate or verify app_latest.json for an already signed local MA9 APK.

For a download page or group, set --page-url or --group-number. For in-app
downloads, set --apk-url to the actual published HTTPS link. Use any combination
or fill a copy of tools/app_update_distribution.template.json and pass it with
--distribution. The tool works offline and checks the local APK.
Use --baseline-apk to verify version and signing certificate continuity.
"""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import urlsplit

PACKAGE_NAME = "com.ma9.host"
MAX_APK_BYTES = 250 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024
DISTRIBUTION_FIELDS = ("page_url", "group_number", "apk_url")
GROUP_NUMBER = re.compile(r"[1-9][0-9]{4,14}")
HOST_LABEL = re.compile(r"[0-9A-Za-z](?:[0-9A-Za-z-]{0,61}[0-9A-Za-z])?")
VERSION_NAME = re.compile(r"[0-9][0-9A-Za-z.+_-]{0,39}")
SIGNER_DIGEST = re.compile(
    r"^Signer #[0-9]+ certificate SHA-256 digest: ([0-9A-Fa-f]{64})$", re.MULTILINE,
)


def _inspect_apk(apk: Path, aapt2: Path, apksigner: Path, *, compare_signers: bool) -> tuple[dict, set[str]]:
    apk = apk.resolve(strict=True)
    if not apk.is_file() or apk.suffix.lower() != ".apk":
        raise ValueError("APK must be an .apk file")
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
        "apk_bytes": length,
        "sha256": digest.hexdigest(),
    }, signers


def _valid_https_url(value: str, *, allow_fragment: bool) -> bool:
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in '<>"{}|\\^' for c in value):
        return False
    if re.search(r"%(?![0-9A-Fa-f]{2})", value) or (not allow_fragment and "#" in value):
        return False
    try:
        url = urlsplit(value)
        if url.scheme != "https" or not url.hostname or "@" in url.netloc or url.port == 0:
            return False
        if "[" in url.path or "]" in url.path:
            return False
        if "[" in url.netloc:
            if not re.fullmatch(r"\[[^\]]+\](?::[0-9]*)?", url.netloc):
                return False
            ipaddress.IPv6Address(url.hostname)
            return True
        labels = url.hostname.removesuffix(".").split(".")
        if len(labels) > 1 and labels[-1].isdigit():
            ipaddress.IPv4Address(url.hostname)
            return True
        return all(HOST_LABEL.fullmatch(label) for label in labels)
    except ValueError:
        return False


def _validate_distribution(values: dict) -> dict:
    if type(values) is not dict or values.keys() - set(DISTRIBUTION_FIELDS):
        raise ValueError("Distribution fields must be page_url, group_number, and apk_url")
    selected = {key: value for key, value in values.items() if value is not None}
    if not selected:
        raise ValueError("Set a published page_url, group_number, or published apk_url")
    for key, value in selected.items():
        if type(value) is not str:
            raise ValueError(f"{key} must be a string")
        if key == "group_number":
            if not GROUP_NUMBER.fullmatch(value):
                raise ValueError("group_number must contain 5–15 digits and start with a nonzero digit")
        elif not _valid_https_url(value, allow_fragment=key == "page_url"):
            raise ValueError(f"{key} must be a valid HTTPS URL")
    return selected


def build_manifest(
    apk: Path,
    aapt2: Path,
    apksigner: Path,
    *,
    baseline_apk: Path | None = None,
    page_url: str | None = None,
    group_number: str | None = None,
    apk_url: str | None = None,
) -> dict:
    distribution = _validate_distribution({
        "page_url": page_url,
        "group_number": group_number,
        "apk_url": apk_url,
    })
    candidate, signers = _inspect_apk(apk, aapt2, apksigner, compare_signers=baseline_apk is not None)
    if baseline_apk is not None:
        baseline, old_signers = _inspect_apk(baseline_apk, aapt2, apksigner, compare_signers=True)
        if candidate["version_code"] <= baseline["version_code"]:
            raise ValueError("Candidate APK must have a strictly larger Android version code")
        if signers != old_signers:
            raise ValueError("Candidate APK signing certificates differ from the baseline APK")
    return {**candidate, **distribution}


def _unique_json_keys(items: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"Manifest contains a duplicate field: {key}")
        result[key] = value
    return result


def _read_json(path: Path) -> dict:
    with path.open("rb") as file:
        data = file.read(MAX_MANIFEST_BYTES + 1)
    if not 0 < len(data) <= MAX_MANIFEST_BYTES:
        raise ValueError("Manifest size is outside the Android client limit")
    result = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_json_keys)
    if type(result) is not dict:
        raise ValueError("Manifest must be a JSON object")
    return result


def verify_manifest(path: Path, expected: dict) -> None:
    current = _read_json(path)
    if any(type(current.get(key)) is not type(value) for key, value in expected.items()):
        raise ValueError("Manifest is missing required fields or has incorrect field types")
    if current != expected:
        mismatched = sorted(key for key in current.keys() | expected.keys() if current.get(key) != expected.get(key))
        raise ValueError("Manifest differs from the verified APK or distribution: " + ", ".join(mismatched))


def _write_manifest(path: Path, manifest: dict) -> None:
    data = json.dumps(manifest, indent=2) + "\n"
    if len(data.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise ValueError("Manifest size is outside the Android client limit")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                                         prefix=".app_latest-", delete=False) as file:
            temporary = Path(file.name)
            file.write(data)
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
    parser.add_argument("--page-url", help="Published HTTPS download page")
    parser.add_argument("--group-number", help="Group number for users to copy")
    parser.add_argument("--apk-url", help="Published HTTPS URL for an in-app download")
    parser.add_argument("--distribution", type=Path, help="Filled distribution template with release destinations")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="Write a local app_latest.json")
    mode.add_argument("--verify", type=Path, help="Check an existing local app_latest.json")
    args = parser.parse_args()
    local_manifest = args.output or args.verify
    if local_manifest.name != "app_latest.json":
        parser.error("manifest filename must be app_latest.json")
    distribution = {key: getattr(args, key) for key in DISTRIBUTION_FIELDS if getattr(args, key) is not None}
    if args.distribution and distribution:
        parser.error("use --distribution or individual destination options")
    try:
        if args.distribution:
            distribution = _validate_distribution(_read_json(args.distribution))
        elif args.verify and not distribution:
            current = _read_json(args.verify)
            distribution = {key: current[key] for key in DISTRIBUTION_FIELDS if key in current}
        manifest = build_manifest(
            args.apk, args.aapt2.resolve(strict=True), args.apksigner.resolve(strict=True),
            baseline_apk=args.baseline_apk, **distribution,
        )
        if args.verify:
            verify_manifest(local_manifest, manifest)
        else:
            _write_manifest(local_manifest, manifest)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
