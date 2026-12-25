"""Stage clean, privacy-safe MA9 Python kernel & OCR/image assets into the Android project.

Strictly excludes ``config/``, ``debug/``, ``output/``, ``captures/``, ``__pycache__/``,
and all test suites so personal garage data or tokens can never leak into an APK.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil
from typing import Any

REQUIRED_OCR_FILES: tuple[str, ...] = ("det.onnx", "rec.onnx", "keys.txt")
PHASE1_DATA_FILES: tuple[str, ...] = ("generated/vehicle_catalog.json",)
# Strict allowlist of public game strategy/catalog/HUD assets for Phase-2 racing APKs.
# Each entry is ``(source_rel_under_data, staged_ascii_rel_under_data)`` so aapt2 on Windows
# never sees non-ASCII filenames (explicitly excludes user_garage_catalog_overlay.json).
PHASE2_DATA_FILES: tuple[tuple[str, str], ...] = (
    ("generated/vehicle_catalog.json", "generated/vehicle_catalog.json"),
    ("generated/td_progress_digits.npz", "generated/td_progress_digits.npz"),
    ("generated/all_261_strategies_v2.json", "generated/all_261_strategies_v2.json"),
    ("generated/gauntlet_strategies_v2.json", "generated/gauntlet_strategies_v2.json"),
    ("generated/multiplayer_strategies_v2.json", "generated/multiplayer_strategies_v2.json"),
    ("generated/multiplayer_rotation.json", "generated/multiplayer_rotation.json"),
    ("generated/multiplayer_loop_manifest.json", "generated/multiplayer_loop_manifest.json"),
    ("generated/champion_rotation.json", "generated/champion_rotation.json"),
    ("generated/gold_rotation_manifest.json", "generated/gold_rotation_manifest.json"),
    ("generated/duel_auto_candidates.json", "generated/duel_auto_candidates.json"),
    ("generated/duel_mea_strategy.json", "generated/duel_mea_strategy.json"),
    ("sources/国服_a9mmgj_top.csv", "sources/cn_max_rank_catalog.csv"),
    ("sources/mp_car_selection_strategy.json", "sources/mp_car_selection_strategy.json"),
    ("sources/multiplayer_tracks.json", "sources/multiplayer_tracks.json"),
    ("sources/planner_names.json", "sources/planner_names.json"),
    ("sources/vehicle_recognition.json", "sources/vehicle_recognition.json"),
    ("sources/daily_loot_rules.json", "sources/daily_loot_rules.json"),
)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _copy_file(src: Path, dst: Path) -> int:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return src.stat().st_size


def _stage_english_keys(src: Path, dst: Path, digest: str, *, from_submodule: bool) -> int:
    """Reproduce the desktop vocabulary bytes from either Git checkout style."""
    data = src.read_bytes()
    # The pinned desktop file uses CRLF. Only the submodule can arrive as LF.
    # Preserve every token (including a literal space) and reject mixed endings.
    if from_submodule and b"\r" not in data:
        data = data.replace(b"\n", b"\r\n")
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("desktop English OCR asset mismatch: keys.txt")
    dst.parent.mkdir(parents=True, exist_ok=True)
    return dst.write_bytes(data)


def stage_android_bundle(
    repo_root: Path,
    android_app_main: Path,
    *,
    full_data: bool = False,
) -> dict[str, Any]:
    """Copy clean Python kernel + read-only bundle assets into ``android/app/src/main``."""
    repo = Path(repo_root).resolve()
    main_dir = Path(android_app_main).resolve()

    py_src = repo / "agent/ma9_agent"
    ocr_src = repo / "assets/resource/model/ocr"
    img_src = repo / "assets/resource/image"
    data_src = repo / "data"

    if not py_src.is_dir():
        raise FileNotFoundError(f"missing Python kernel directory: {py_src}")
    for fname in REQUIRED_OCR_FILES:
        if not (ocr_src / fname).is_file():
            raise FileNotFoundError(f"missing OCR model asset: {ocr_src / fname}")

    py_dst = main_dir / "python/ma9_agent"
    bundle_dst = main_dir / "assets/ma9_bundle"

    if py_dst.exists():
        shutil.rmtree(py_dst)
    if bundle_dst.exists():
        shutil.rmtree(bundle_dst)

    py_count = 0
    py_bytes = 0
    for src_file in sorted(py_src.rglob("*.py")):
        if "__pycache__" in src_file.parts:
            continue
        rel = src_file.relative_to(py_src)
        py_bytes += _copy_file(src_file, py_dst / rel)
        py_count += 1

    data_count = 0
    data_bytes = 0
    data_pairs = PHASE2_DATA_FILES if full_data else tuple((r, r) for r in PHASE1_DATA_FILES)
    for src_rel, dst_rel in data_pairs:
        src_file = data_src / src_rel
        if not src_file.is_file():
            raise FileNotFoundError(f"missing required data file: {src_file}")
        data_bytes += _copy_file(src_file, bundle_dst / "data" / dst_rel)
        data_count += 1

    img_count = 0
    img_bytes = 0
    if img_src.is_dir():
        for src_file in sorted(img_src.rglob("*")):
            if not src_file.is_file() or src_file.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                continue
            rel = src_file.relative_to(img_src)
            img_bytes += _copy_file(src_file, bundle_dst / "assets/resource/image" / rel)
            img_count += 1

    ocr_hashes: dict[str, str] = {}
    ocr_bytes = 0
    for fname in REQUIRED_OCR_FILES:
        src_file = ocr_src / fname
        ocr_bytes += _copy_file(src_file, bundle_dst / "ocr" / fname)
        ocr_hashes[fname] = _sha256(src_file)

    # The desktop garage reader shares the primary detector. Stage only its
    # different recognition head and vocabulary, with the desktop model pins.
    models = runpy.run_path(str(py_src / "ocr_models.py"))
    english = repo / "deps/runtime-bundle/mfa-skeleton/resource/model/ocr/english_v4"
    # Only use MaaCommonAssets when the portable English model is absent.
    portable = english.exists()
    for fname, digest in models["ENGLISH_OCR_PINS"].items():
        src = english / fname
        if not portable:
            src = (ocr_src if fname == "det.onnx" else repo / "assets/MaaCommonAssets/OCR/ppocr_v4/en_us") / fname
        dst = bundle_dst / "ocr/english_v4" / fname
        if fname == "keys.txt":
            ocr_bytes += _stage_english_keys(src, dst, digest, from_submodule=not portable)
            continue
        if _sha256(src) != digest:
            raise ValueError(f"desktop English OCR asset mismatch: {fname}")
        if fname == "det.onnx":
            if ocr_hashes[fname] != digest:
                raise ValueError("English OCR detector does not match primary detector")
            continue
        ocr_bytes += _copy_file(src, dst)
    named_models = models["verified_ocr_models"](bundle_dst)

    stage_vision = runpy.run_path(str(py_src / "vision_rules.py"))["stage_rules"]
    vision = stage_vision(repo / "assets/resource", bundle_dst / "assets/resource")
    stage_notices = runpy.run_path(str(repo / "tools/package_notices.py"))["stage"]
    notices, notice_bytes = stage_notices(repo, bundle_dst)
    manifest = {
        "notice_sha256": notices,
        "notice_bytes": notice_bytes,
        "schema_version": 1,
        "vision": vision,
        "stage": "mvp_phase1_non_racing" if not full_data else "phase2_full_data",
        "personal_data_included": False,
        "python_modules": py_count,
        "python_bytes": py_bytes,
        "data_files": data_count,
        "data_bytes": data_bytes,
        "image_files": img_count,
        "image_bytes": img_bytes,
        "ocr_bytes": ocr_bytes,
        "ocr_sha256": ocr_hashes,
        "named_ocr_sha256": named_models,
        "total_bytes": py_bytes + data_bytes + img_bytes + ocr_bytes + vision["bytes"] + notice_bytes,
    }
    (bundle_dst / "bundle_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage clean MA9 assets for the standalone Android APK.")
    parser.add_argument(
        "--repo-root",
        default=str(Path(__file__).resolve().parents[1]),
        help="MA9 repository root path.",
    )
    parser.add_argument(
        "--android-main",
        default=None,
        help="Target android/app/src/main directory (defaults to <repo-root>/android/app/src/main).",
    )
    parser.add_argument(
        "--full-data",
        action="store_true",
        help="Include all data/generated/*.json (for Phase 2 racing strategies).",
    )
    args = parser.parse_args(argv)
    repo = Path(args.repo_root).resolve()
    target = Path(args.android_main).resolve() if args.android_main else (repo / "android/app/src/main")
    manifest = stage_android_bundle(repo, target, full_data=args.full_data)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
