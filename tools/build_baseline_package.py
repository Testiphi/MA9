"""Build a clean, portable MA9 baseline package directly from the main repo.

This thin CLI entrypoint delegates option-tree generation, MFA interface/layout
assembly, PE/SDK cohort verification, player docs, and bundle staging to
``tools.baseline_packager`` while re-exporting every public constant and helper
for 100% backward compatibility.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

try:
    from tools import baseline_packager as _bp
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools import baseline_packager as _bp

from tools.baseline_packager import (
    AGENT_BIN_RE,
    AGENT_ENTRY,
    AVAILABLE_TICKETS_MODE,
    CATALOG,
    COHORT_PINS,
    COHORT_RECEIPT_SHA,
    DEFAULT_BUNDLE,
    DEFAULT_OUTPUT,
    DEFAULT_VERSION,
    DEFAULT_WORK,
    DEFENSE_OPTION,
    ENGINE_GRAY_CONFIG,
    ENGLISH_OCR_PINS,
    FRAMEWORK_VERSION,
    MANIFEST,
    MARKER,
    MP_UNIVERSAL_OPTIONS,
    REMOVED_TEST_TASKS,
    REQUIRED_RUNTIME_MARKERS,
    ROOT,
    ROTATING_SERIES,
    SHARED_DATA_FILES,
    TASKS,
    TASK_DISPLAY,
    TOP_FILES,
    TRIMMED_PIPELINES,
    USER_GARAGE_PIPELINE,
    WITNESS_SHA,
    _REWARD_FIELDS,
    _REWARD_HELP,
    _build_mp_universal_options,
    _client_resources,
    _daily_event_options,
    _milestone_preset,
    _mp_preset,
    _reward_options,
    _series_options,
    assemble,
    build_options,
    copy_agent_binaries,
    copy_pipelines,
    copy_tree,
    create_sdk_shadow,
    file_hashes,
    freeze_agent_binary,
    player_layout,
    preflight,
    probe_registered_actions,
    read_json,
    select_sdk_shadow,
    sha,
    validate_package,
    validate_schemas,
    verify_analysis_sdk_sources,
    verify_delivered_cohort,
    verify_pe,
    write_coverage_manifest,
    write_default_configs,
    write_interface,
    write_json,
    write_markers,
    write_player_docs,
)

# Retained verbatim in top-level source for static pipeline contract tests.
VERBATIM_PIPELINES = (
    "mp_universal.json",
    "race_screens.json",
    "multiplayer_navigation.json",
    "reverse_fallback.json",
    "vehicle_controls.json",
    "duel_navigation.json",
    "duel_defense.json",
    "duel_slot_navigation.json",
    "language_switch.json",
    "account_conflict.json",
)
if VERBATIM_PIPELINES != _bp.VERBATIM_PIPELINES:
    raise RuntimeError("VERBATIM_PIPELINES out of sync with tools.baseline_packager")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Build the clean MA9 baseline package from main repo.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--strategy-trial-1214", action="store_true", help="include dated A9RL trial profile")
    parser.add_argument("--pack", action="store_true", help="also produce a verified MA9P resource archive")
    parser.add_argument("--keep-work", action="store_true", help="keep PyInstaller staging dir after build")
    parser.add_argument("--version", default=DEFAULT_VERSION, help="Display version and manifest version")
    return parser


def _write_baseline_manifest(out: Path, version: str, summary: dict) -> dict:
    sources = sorted(
        set(
            [AGENT_ENTRY, "tools/build_baseline_package.py"]
            + [
                p.relative_to(ROOT).as_posix()
                for p in sorted((ROOT / "tools/baseline_packager").rglob("*.py"))
                if "__pycache__" not in p.parts
            ]
            + [
                p.relative_to(ROOT).as_posix()
                for p in sorted((ROOT / "agent/ma9_agent").rglob("*.py"))
                if "__pycache__" not in p.parts
            ]
            + ["agent/runtime_action.py"]
        )
    )
    manifest = {
        "schema_version": 1,
        "purpose": "clean_production_baseline_package",
        "version": version,
        "framework_version": FRAMEWORK_VERSION,
        "standalone_root_build": True,
        "package_marker": MARKER,
        "runtime_markers": list(REQUIRED_RUNTIME_MARKERS),
        "removed_test_tasks": REMOVED_TEST_TASKS,
        "portable": True,
        "personal_data_included": False,
        "absolute_path_pins": False,
        "installed_sdk_unchanged": True,
        **summary,
        "source_sha256": {name: sha(ROOT / name) for name in sources},
        "files": file_hashes(out),
    }
    write_json(out / MANIFEST, manifest)
    return manifest


def main(argv=None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    version = args.version
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?", version):
        parser.error("invalid package version")

    out = args.output.resolve()
    work = args.work.resolve()
    bundle = args.bundle.resolve()

    if out.exists():
        if not args.force:
            raise FileExistsError(f"refuse to overwrite without --force: {out}")
        shutil.rmtree(out)

    source = preflight(bundle, work)
    original_sdk = {
        file.relative_to(source).as_posix(): sha(file)
        for file in source.rglob("*.py")
        if "__pycache__" not in file.parts
    }

    freeze_agent_binary(source, bundle, work)

    out.mkdir(parents=True)
    assemble(out, bundle, work)
    copy_pipelines(out)
    write_interface(out, build_options(), version)
    write_coverage_manifest(out, version)
    write_markers(out)
    if args.strategy_trial_1214:
        sys.path.insert(0, str(ROOT / "agent"))
        from ma9_agent.gauntlet_trial import PROFILE, trial_profile

        write_json(out / "config" / PROFILE, trial_profile())
    summary = validate_package(out, work)

    current_sdk = {
        file.relative_to(source).as_posix(): sha(file)
        for file in source.rglob("*.py")
        if "__pycache__" not in file.parts
    }
    if current_sdk != original_sdk:
        raise ValueError("installed_sdk_changed")

    manifest = _write_baseline_manifest(out, version, summary)
    if args.pack:
        sys.path.insert(0, str(ROOT / "agent"))
        from ma9_agent.ma9_pack import build_pack, verify_pack

        archive = out.with_name(out.name + ".ma9p")
        build_pack(
            out, archive,
            cohort={name: digest for name, digest in COHORT_PINS.values()},
            ocr=ENGLISH_OCR_PINS,
        )
        ok, errors = verify_pack(archive)
        if not ok:
            raise ValueError(f"pack check failed: {errors[:3]}")

    if not args.keep_work:
        shutil.rmtree(work)

    total_bytes = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(
        json.dumps(
            {
                "package": str(out),
                "manifest": str(out / MANIFEST),
                "total_files": len(manifest["files"]),
                "total_mb": round(total_bytes / 1024 / 1024, 2),
                **summary,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
