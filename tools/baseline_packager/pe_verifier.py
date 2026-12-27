"""PE/AMD64 binary verification, SDK shadow isolation, and PyInstaller freezing."""
from __future__ import annotations

import ast
import importlib.util
import os
import shutil
import struct
import sys
import sysconfig
from pathlib import Path

from .constants import (
    AGENT_ENTRY,
    COHORT_PINS,
    COHORT_RECEIPT_SHA,
    ENGLISH_OCR_PINS,
    ROOT,
    SHARED_DATA_FILES,
    WITNESS_SHA,
    sha,
    write_json,
)

PYINSTALLER_HIDDEN_IMPORTS = (
    "ma9_agent.mea_map_layout",
    "ma9_agent.mea_strategy",
    "ma9_agent.td_hud_reader",
    "ma9_agent.td_race_adapter",
    "ma9_agent.td_route_retry",
    "ma9_agent.currency_guard",
    "ma9_agent.common_popups",
    "ma9_agent.gauntlet_daily_fsm",
    "ma9_agent.gauntlet_reconnect",
    "ma9_agent.gauntlet_runtime_hooks",
    "ma9_agent.track_recognizer",
    "ma9_agent.mp_runtime",
    "ma9_agent.basic_cycle",
    "ma9_agent.cycle_policy",
    "ma9_agent.pack_recovery",
    "ma9_agent.android_host",
    "ma9_agent.mp_stats",
    "ma9_agent.season_special",
    "ma9_agent.season_entry",
    "ma9_agent.viewport",
    "ma9_agent.device_port",
    "ma9_agent.vision_nodes",
    "ma9_agent.vision_rules",
    "ma9_agent.milestone_archive",
    "ma9_agent.nav_index",
    "ma9_agent.free_rewards",
    "ma9_agent.treasure_hunt",
    "ma9_agent.daily_condition_event",
    "ma9_agent.issue_report",
    "ma9_agent.engine.bridge",
)


def verify_pe(path: Path, expected: str) -> None:
    if path.is_symlink():
        raise ValueError(f"symlink binary: {path}")
    data = path.read_bytes()
    offset = struct.unpack_from("<I", data, 0x3C)[0]
    if (
        data[:2] != b"MZ"
        or data[offset : offset + 4] != b"PE\0\0"
        or struct.unpack_from("<H", data, offset + 4)[0] != 0x8664
    ):
        raise ValueError(f"not AMD64 PE: {path}")
    if sha(path) != expected:
        raise ValueError(f"pin mismatch: {path}")


def verify_delivered_cohort(root: Path) -> dict[str, list[str]]:
    by_name = {name.lower(): digest for name, digest in COHORT_PINS.values()}
    delivered: dict[str, list[str]] = {name: [] for name in by_name}
    for file in root.rglob("*"):
        if file.name.lower() in by_name:
            verify_pe(file, by_name[file.name.lower()])
            delivered[file.name.lower()].append(file.relative_to(root).as_posix())
    for name, paths in delivered.items():
        if not paths:
            raise ValueError(f"missing cohort DLL: {name}")
    return delivered


def create_sdk_shadow(source: Path, destination: Path, cohort_dir: Path) -> dict:
    if destination.exists():
        raise FileExistsError(f"refuse to overwrite SDK shadow: {destination}")
    if source.is_symlink() or any(file.is_symlink() for file in source.rglob("*")):
        raise ValueError("SDK binding symlink")
    shutil.copytree(source, destination / "maa", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    binary_dir = destination / "maa/bin"
    for name, digest in COHORT_PINS.values():
        shutil.copy2(cohort_dir / name, binary_dir / name)
        verify_pe(binary_dir / name, digest)
    copies = verify_delivered_cohort(destination)
    source_hashes = {
        file.relative_to(source).as_posix(): sha(file)
        for file in source.rglob("*.py")
        if "__pycache__" not in file.parts
    }
    for name, digest in source_hashes.items():
        if sha(destination / "maa" / name) != digest:
            raise ValueError(f"SDK binding copy mismatch: {name}")
    return {
        "installed_binding_source": str(source),
        "shadow": str(destination),
        "binding_source_sha256": source_hashes,
        "cohort_copies": copies,
    }


def select_sdk_shadow(destination: Path) -> str:
    if any(name == "maa" or name.startswith("maa.") for name in sys.modules):
        raise ValueError("SDK imported before shadow selection")
    sys.path.insert(0, str(destination))
    os.environ["PYTHONPATH"] = str(destination) + os.pathsep + str(ROOT / "agent")
    spec = importlib.util.find_spec("maa")
    expected = (destination / "maa/__init__.py").resolve()
    if spec is None or spec.origin is None or Path(spec.origin).resolve() != expected:
        raise ValueError("PyInstaller SDK binding is not the frozen shadow")
    return str(expected)


def verify_analysis_sdk_sources(toc: Path, destination: Path) -> dict[str, str]:
    data = ast.literal_eval(toc.read_text(encoding="utf-8"))
    origins: dict[str, str] = {}
    shadow_maa = (destination / "maa").resolve()

    def visit(value):
        if isinstance(value, (list, tuple)):
            if (
                len(value) == 3
                and isinstance(value[0], str)
                and (value[0] == "maa" or value[0].startswith("maa."))
                and value[2] in ("PYMODULE", "PYSOURCE")
            ):
                source = Path(value[1]).resolve()
                try:
                    source.relative_to(shadow_maa)
                except ValueError as exc:
                    raise ValueError(f"non-shadow SDK Analysis module: {value[0]}: {source}") from exc
                origins[value[0]] = str(source)
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            for item in value.values():
                visit(item)

    visit(data)
    if "maa" not in origins:
        raise ValueError("missing maa Analysis source evidence")
    return origins


def preflight(bundle: Path, work: Path) -> Path:
    for module in ("PyInstaller", "cv2", "jsonschema"):
        if importlib.util.find_spec(module) is None:
            raise ValueError("missing_build_dependency:" + module)
    source = Path(sysconfig.get_paths()["purelib"]) / "maa"
    if not (source / "__init__.py").is_file():
        raise ValueError("installed_sdk_bindings_missing")

    cohort_dir = bundle / "native-cohort"
    for name, digest in COHORT_PINS.values():
        verify_pe(cohort_dir / name, digest)
    verify_pe(cohort_dir / "host_witness_1600.dll", WITNESS_SHA)
    if sha(cohort_dir / "fullreceipt.json") != COHORT_RECEIPT_SHA:
        raise ValueError("cohort receipt SHA mismatch")

    skel = bundle / "mfa-skeleton"
    if not (skel / "MFAAvalonia.exe").is_file():
        raise ValueError(f"missing runtime skeleton: {skel}")
    for fname, digest in ENGLISH_OCR_PINS.items():
        if sha(skel / "resource/model/ocr/english_v4" / fname) != digest:
            raise ValueError(f"bundle english_v4 mismatch: {fname}")

    if not (ROOT / AGENT_ENTRY).is_file():
        raise ValueError(f"missing agent entry: {ROOT / AGENT_ENTRY}")
    for rel in SHARED_DATA_FILES:
        if not (ROOT / rel).is_file():
            raise ValueError(f"missing data file: {ROOT / rel}")
    if shutil.disk_usage(work.parent).free < 2 * 1024**3:
        raise ValueError("insufficient_build_disk")
    return source


def build_pyinstaller_args(shadow: Path, work: Path) -> list[str]:
    pyi_args = [
        "--noconfirm",
        "--clean",
        "--onedir",
        "--name",
        "ma9-agent",
        "--paths",
        str(shadow),
        "--paths",
        str(ROOT / "agent"),
        "--distpath",
        str(work / "dist"),
        "--workpath",
        str(work / "work"),
        "--specpath",
        str(work / "spec"),
    ]
    for hidden in PYINSTALLER_HIDDEN_IMPORTS:
        pyi_args.extend(["--hidden-import", hidden])
    for file in sorted((shadow / "maa").rglob("*")):
        if not file.is_file():
            continue
        relative = file.relative_to(shadow)
        if file.suffix == ".py":
            parts = list(relative.with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            pyi_args.extend(["--hidden-import", ".".join(parts)])
        elif file.suffix.lower() == ".dll":
            pyi_args.extend(["--add-binary", f"{file}{os.pathsep}{relative.parent.as_posix()}"])
        else:
            pyi_args.extend(["--add-data", f"{file}{os.pathsep}{relative.parent.as_posix()}"])
    pyi_args.append(str(ROOT / AGENT_ENTRY))
    return pyi_args


def freeze_agent_binary(source: Path, bundle: Path, work: Path) -> None:
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    for name in ("TMP", "TEMP", "TMPDIR", "PYINSTALLER_CONFIG_DIR"):
        directory = work / "tmp" / name.lower()
        directory.mkdir(parents=True, exist_ok=True)
        os.environ[name] = str(directory)

    shadow = work / "sdk-shadow"
    receipt = create_sdk_shadow(source, shadow, bundle / "native-cohort")
    receipt["analysis_binding_origin"] = select_sdk_shadow(shadow)
    write_json(work / "sdk-shadow-receipt.json", receipt)

    from PyInstaller.__main__ import run

    run(build_pyinstaller_args(shadow, work))
    receipt["analysis_module_origins"] = verify_analysis_sdk_sources(
        work / "work/ma9-agent/Analysis-00.toc", shadow
    )
    write_json(work / "sdk-shadow-receipt.json", receipt)
    verify_delivered_cohort(work / "dist/ma9-agent")
