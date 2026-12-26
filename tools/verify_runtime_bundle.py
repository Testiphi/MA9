#!/usr/bin/env python3
"""Thin CLI and public API facade for ``deps/runtime-bundle`` contract verification."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.runtime_bundle_archive import (  # noqa: E402
    fetch_and_verify_runtime_bundle,
    validate_fetch_url,
)
from tools.runtime_bundle_contract import (  # noqa: E402
    ALLOWED_TOP_DIRS,
    BASELINE_PIN_SOURCES,
    BUNDLE_NAME,
    DEFAULT_BUNDLE_DIR,
    DEFAULT_MANIFEST,
    DEFAULT_TOKEN_ENV,
    IGNORED_LEGACY_EXTRAS,
    SCHEMA_VERSION,
    _extract_repo_pins,
    build_manifest_from_bundle_dir,
    check_manifest_contract,
    check_runtime_bundle,
    compute_sha256,
    describe_bundle_file,
    load_and_validate_manifest,
    normalize_bundle_rel_path,
    validate_manifest_dict,
)

__all__ = [
    "ALLOWED_TOP_DIRS",
    "BASELINE_PIN_SOURCES",
    "BUNDLE_NAME",
    "DEFAULT_BUNDLE_DIR",
    "DEFAULT_MANIFEST",
    "DEFAULT_TOKEN_ENV",
    "IGNORED_LEGACY_EXTRAS",
    "REPO_ROOT",
    "SCHEMA_VERSION",
    "_extract_repo_pins",
    "build_manifest_from_bundle_dir",
    "check_manifest_contract",
    "check_runtime_bundle",
    "compute_sha256",
    "describe_bundle_file",
    "fetch_and_verify_runtime_bundle",
    "load_and_validate_manifest",
    "main",
    "normalize_bundle_rel_path",
    "validate_fetch_url",
    "validate_manifest_dict",
]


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
                f"{report['verified_files']}/{report['expected_files']} files ({report['verified_bytes']:,} bytes)"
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
    mode_group.add_argument("--check", action="store_true", help="Verify local deps/runtime-bundle read-only (default).")
    mode_group.add_argument("--check-contract", action="store_true", help="Verify manifest schema & repo SHA-256 pins.")
    mode_group.add_argument("--fetch-url", metavar="URL", help="Fetch, SHA-256 verify, and extract a runtime bundle archive.")

    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="Path to runtime_bundle_manifest.json.")
    parser.add_argument("--bundle-dir", type=Path, default=DEFAULT_BUNDLE_DIR, help="Path to runtime-bundle directory.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Repository root for pin cross-checks.")
    parser.add_argument("--no-repo-pins", action="store_true", help="Skip cross-checking against repo Python source pins.")
    parser.add_argument("--strict-extra", action="store_true", help="Fail --check if unlisted extra files exist.")
    parser.add_argument("--archive-sha256", help="Optional expected 64-hex SHA-256 of the outer archive.")
    parser.add_argument("--token-env", default=DEFAULT_TOKEN_ENV, help=f"Env var holding Bearer token (default: {DEFAULT_TOKEN_ENV}).")
    parser.add_argument("--allow-http", action="store_true", help="Allow plaintext http:// URLs for LAN/internal mirrors.")
    parser.add_argument("--timeout", type=float, default=120.0, help="Download timeout in seconds (default: 120).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit structured JSON summary to stdout.")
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
