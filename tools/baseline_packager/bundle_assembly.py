"""Bundle file staging, pipeline projection, coverage manifest, and package validation."""
from __future__ import annotations

import hashlib
import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

from .constants import (
    AGENT_BIN_RE,
    CATALOG,
    COHORT_PINS,
    DEFAULT_VERSION,
    ENGLISH_OCR_PINS,
    MARKER,
    REQUIRED_RUNTIME_MARKERS,
    ROOT,
    SHARED_DATA_FILES,
    TOP_FILES,
    TRIMMED_PIPELINES,
    USER_GARAGE_PIPELINE,
    VERBATIM_PIPELINES,
    WITNESS_SHA,
    read_json,
    sha,
    write_json,
)
from .pe_verifier import verify_delivered_cohort, verify_pe
from .player_docs import write_default_configs, write_player_docs


def copy_tree(source: Path, destination: Path, *, extensions=None, exclude_names=()) -> None:
    excluded = {name.lower() for name in exclude_names}
    skip_dirs = {"plugins", "witness", "config", "debug", "logs", "usercaptures", "output", "tests"}
    for file in source.rglob("*"):
        if skip_dirs.intersection(part.lower() for part in file.relative_to(source).parts):
            continue
        if file.is_symlink():
            raise ValueError(f"symlink source: {file}")
        if file.name.lower() in excluded:
            continue
        if file.is_file() and (extensions is None or file.suffix.lower() in extensions):
            target = destination / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)


def copy_agent_binaries(source: Path, target: Path) -> None:
    for file in source.rglob("*"):
        if file.is_file() and AGENT_BIN_RE.fullmatch(file.relative_to(source).as_posix()):
            if file.is_symlink():
                raise ValueError(f"symlink source: {file}")
            dst = target / file.relative_to(source)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, dst)


def copy_pipelines(out: Path) -> None:
    src_dir = ROOT / "assets/resource/pipeline"
    dst_dir = out / "resource/pipeline"
    dst_dir.mkdir(parents=True, exist_ok=True)
    for name in VERBATIM_PIPELINES:
        shutil.copy2(src_dir / name, dst_dir / name)
    for name, kept_nodes in TRIMMED_PIPELINES.items():
        data = read_json(src_dir / name)
        write_json(dst_dir / name, {key: data[key] for key in kept_nodes})
    write_json(dst_dir / "user_garage.json", USER_GARAGE_PIPELINE)
    # Same observation-only projection as Android. Leave the MFA task graph trimmed.
    stage_vision = runpy.run_path(str(ROOT / "agent/ma9_agent/vision_rules.py"))["stage_rules"]
    stage_vision(ROOT / "assets/resource", out / "resource")


def write_coverage_manifest(out: Path, version: str = DEFAULT_VERSION) -> None:
    sources: dict[str, str] = {}
    compiled: dict[str, str] = {}
    driver = hashlib.sha256()
    for name in (
        "race_controller", "td_race_adapter", "mp_control", "td_hud_reader",
        "training_hud", "training_tape", "td_route_retry",
    ):
        driver.update((ROOT / "agent/ma9_agent" / (name + ".py")).read_bytes())
    for path in sorted((ROOT / "agent/ma9_agent").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        digest = sha(path)
        sources[path.relative_to(ROOT).as_posix()] = digest
        parts = path.relative_to(ROOT / "agent/ma9_agent").with_suffix("").parts
        name = ".".join(("ma9_agent", *parts)).removesuffix(".__init__")
        compiled[name] = digest
    for path in sorted((ROOT / "agent").glob("*.py")):
        if path.name == "engine_main.py":
            continue  # Separate bypass launcher, never the desktop baseline package entry.
        digest = sha(path)
        sources[path.relative_to(ROOT).as_posix()] = digest
        if path.name != "__init__.py":
            compiled[path.stem] = digest
    write_json(
        out / "global_garage_coverage_manifest.json",
        {
            "schema_version": 1,
            "version": version,
            "entry": "用户车库_自动扫描识别并导出",
            "action": "ma9_user_garage_scan",
            "marker": ".ma9-global-garage-coverage-root",
            "starts_race": False,
            "purpose": "baseline_package_runtime_screen_source_manifest",
            "driver_sha256_16": driver.hexdigest()[:16],
            "source_sha256": sources,
            "compiled_source_modules": compiled,
        },
    )


def write_markers(out: Path) -> None:
    (out / MARKER).write_text("ma9-baseline-0.1.0\n", encoding="utf-8")
    for name in REQUIRED_RUNTIME_MARKERS:
        (out / name).write_text("runtime root marker\n", encoding="utf-8")


def assemble(out: Path, bundle: Path, work: Path) -> None:
    cohort_dir = bundle / "native-cohort"
    skel = bundle / "mfa-skeleton"
    pin_names = [name for name, _ in COHORT_PINS.values()]

    for name in TOP_FILES:
        shutil.copy2(skel / name, out / name)
    runpy.run_path(str(ROOT / "tools/package_notices.py"))["stage"](ROOT, out)
    copy_tree(
        skel / "libs", out / "libs",
        extensions={".dll", ".json", ".pak", ".dat", ".bin"},
        exclude_names=pin_names,
    )
    copy_agent_binaries(skel / "libs/MaaAgentBinary", out / "libs/MaaAgentBinary")
    copy_tree(
        skel / "runtimes/win-x64/native", out / "runtimes/win-x64/native",
        extensions={".dll"},
        exclude_names=pin_names,
    )
    native = out / "runtimes/win-x64/native"
    for name in pin_names:
        shutil.copy2(cohort_dir / name, native / name)
    (native / "plugins").mkdir(parents=True, exist_ok=True)
    shutil.copy2(cohort_dir / "host_witness_1600.dll", native / "plugins/host_witness.dll")

    shutil.copytree(skel / "resource/model", out / "resource/model")
    shutil.copytree(ROOT / "assets/resource/image", out / "resource/image")

    for rel in SHARED_DATA_FILES:
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, dst)

    write_player_docs(out)
    write_default_configs(out, skel)
    (out / "output").mkdir(parents=True, exist_ok=True)
    # The packaged agent processes frames from Maa. Video decoding is an offline tool only.
    shutil.copytree(
        work / "dist/ma9-agent", out / "agent/ma9-agent",
        ignore=shutil.ignore_patterns("opencv_videoio_ffmpeg*_64.dll"),
    )


def probe_registered_actions(out: Path, work: Path) -> set[str]:
    script = work / "probe_baseline_actions.py"
    script.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "repo = Path(sys.argv[1])\n"
        "package = Path(sys.argv[2])\n"
        "sys.path.insert(0, str(repo / 'agent'))\n"
        "import ma9_baseline_main  # noqa: F401\n"
        "from maa.agent.agent_server import AgentServer\n"
        "print('ACTIONS ' + json.dumps(sorted(AgentServer._custom_action_holder.keys())))\n"
        "from ma9_agent.runtime_config import RuntimeConfig\n"
        "cfg = RuntimeConfig.load(package)\n"
        "print('CONFIG ' + json.dumps(cfg.summary(), ensure_ascii=False))\n"
        "manifest = json.loads((package / 'global_garage_coverage_manifest.json').read_text(encoding='utf-8'))\n"
        "assert manifest['compiled_source_modules']['ma9_agent.global_garage_screen'] == manifest['source_sha256']['agent/ma9_agent/global_garage_screen.py']\n"
        "from ma9_agent import mea_map_layout, mea_strategy\n"
        "planner = mea_strategy.MEAStrategyPlanner.from_file(package / 'data/generated/duel_mea_strategy.json')\n"
        "assert len(planner.doc['cars']) >= 354 and len(planner.doc['tracks']) == 83\n"
        "print('RUNTIME ok')\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", str(script), str(ROOT), str(out)],
        capture_output=True, text=True, encoding="utf-8",
    )
    if result.returncode != 0:
        raise ValueError(f"baseline action probe failed: {result.stderr[-1200:]}")
    if "RUNTIME ok" not in result.stdout:
        raise ValueError(f"runtime data check failed: {result.stdout[-800:]}")
    for line in result.stdout.splitlines():
        if line.startswith("ACTIONS "):
            return set(json.loads(line[len("ACTIONS "):]))
    raise ValueError("baseline action probe returned no actions")


def validate_schemas(out: Path) -> None:
    from jsonschema import validators
    from referencing import Registry, Resource

    registry = Registry()
    for path in (ROOT / "deps/tools").glob("*.schema.json"):
        registry = registry.with_resource(path.as_uri(), Resource.from_contents(read_json(path)))
    interface_schema = ROOT / "deps/tools/interface.schema.json"
    schema = read_json(interface_schema)
    schema["$id"] = interface_schema.as_uri()
    validators.validator_for(schema)(schema, registry=registry).validate(read_json(out / "interface.json"))
    pipeline_schema = ROOT / "deps/tools/pipeline.schema.json"
    p_schema = read_json(pipeline_schema)
    p_schema["$id"] = pipeline_schema.as_uri()
    p_validator = validators.validator_for(p_schema)(p_schema, registry=registry)
    for name in ("mp_universal.json", "duel_runtime.json", "runtime_agent.json", "user_garage.json"):
        p_validator.validate(read_json(out / "resource/pipeline" / name))


def _collect_and_check_pipeline_graph(out: Path) -> tuple[list[Path], dict[str, tuple[str, dict]], set[str]]:
    pipeline_dir = out / "resource/pipeline"
    nodes: dict[str, tuple[str, dict]] = {}
    referenced_actions: set[str] = set()
    pipeline_files = sorted(pipeline_dir.glob("*.json"))
    for path in pipeline_files:
        for name, node in read_json(path).items():
            if name in nodes:
                raise ValueError(f"duplicate pipeline entry: {name} ({path.name})")
            nodes[name] = (path.name, node)
            if isinstance(node, dict) and node.get("custom_action"):
                referenced_actions.add(node["custom_action"])

    for name in read_json(ROOT / "assets/resource/pipeline/race_screens.json"):
        if name not in nodes:
            raise ValueError(f"missing race recognition node: {name}")

    dangling: list[tuple[str, str, str]] = []
    for name, (fname, node) in nodes.items():
        if not isinstance(node, dict):
            continue
        for key in ("next", "interrupt", "on_error"):
            val = node.get(key)
            targets = [val] if isinstance(val, str) else (val if isinstance(val, list) else [])
            for item in targets:
                target = item if isinstance(item, str) else (item.get("name") if isinstance(item, dict) else None)
                if target and target not in nodes:
                    dangling.append((fname, name, target))
    if dangling:
        raise ValueError(f"dangling pipeline references ({len(dangling)}): {dangling[:5]}")
    return pipeline_files, nodes, referenced_actions


def _check_interface_references(out: Path, nodes: dict[str, tuple[str, dict]]) -> dict:
    interface = read_json(out / "interface.json")
    for task in interface["task"]:
        if task["entry"] not in nodes:
            raise ValueError(f"interface entry absent from pipelines: {task['entry']}")
        for opt in task.get("option", []):
            if opt not in interface["option"]:
                raise ValueError(f"missing option referenced by task: {opt}")
    for opt_name, opt_def in interface["option"].items():
        for case in opt_def.get("cases", []):
            for sub_opt in case.get("option", []):
                if sub_opt not in interface["option"]:
                    raise ValueError(f"missing nested option {sub_opt} referenced by {opt_name}")
            for target_node in (case.get("pipeline_override") or {}).keys():
                if target_node not in nodes:
                    raise ValueError(f"option {opt_name} overrides absent node: {target_node}")
        for target_node in (opt_def.get("pipeline_override") or {}).keys():
            if target_node not in nodes:
                raise ValueError(f"option {opt_name} overrides absent node: {target_node}")
    return interface


def _check_package_files_and_hygiene(out: Path, pipeline_files: list[Path]) -> None:
    required_files = (
        "agent/ma9-agent/ma9-agent.exe",
        "global_garage_coverage_manifest.json",
        "ma9-selection.exe",
        "MFAAvalonia.exe",
        CATALOG,
        "data/multiplayer_profile.json",
        "data/generated/champion_rotation.json",
        "data/generated/duel_auto_candidates.json",
        "data/generated/duel_mea_strategy.json",
        "data/generated/td_progress_digits.npz",
        "data/sources/mp_car_selection_strategy.json",
        "data/sources/multiplayer_tracks.json",
        MARKER,
        *REQUIRED_RUNTIME_MARKERS,
        "resource/model/ocr/det.onnx",
        "resource/model/ocr/rec.onnx",
        "resource/model/ocr/keys.txt",
    )
    for relative in required_files:
        if not (out / relative).is_file():
            raise ValueError(f"missing package file: {relative}")

    eng_dir = out / "resource/model/ocr/english_v4"
    for fname, digest in ENGLISH_OCR_PINS.items():
        if not (eng_dir / fname).is_file() or sha(eng_dir / fname) != digest:
            raise ValueError(f"english_v4 OCR model mismatch: {fname}")

    for name, digest in COHORT_PINS.values():
        verify_pe(out / "runtimes/win-x64/native" / name, digest)
        verify_pe(out / "agent/ma9-agent/_internal/maa/bin" / name, digest)
    verify_pe(out / "runtimes/win-x64/native/plugins/host_witness.dll", WITNESS_SHA)
    verify_delivered_cohort(out)

    for rel in (
        "debug", "logs", "detail-evidence-request.json", "arena-validation-request.json",
        "data/personal", "data/evidence-inputs", "config/garage.json",
    ):
        if (out / rel).exists():
            raise ValueError(f"forbidden artifact leaked into baseline: {rel}")
    if any((out / "output").iterdir()):
        raise ValueError("output directory must start empty in clean baseline")

    for check_path in [out / "interface.json", *(out / "config").glob("*.json"), *pipeline_files]:
        text = check_path.read_text(encoding="utf-8")
        if "account_key" in text and "default" not in text and check_path.name == "interface.json":
            raise ValueError(f"personal account key leaked into {check_path.name}")
        if "E:\\" in text or "E:/" in text or "C:\\Users\\" in text:
            raise ValueError(f"absolute Windows path leaked into {check_path.name}")


def validate_package(out: Path, work: Path) -> dict:
    runpy.run_path(str(ROOT / "tools/package_notices.py"))["verify"](ROOT, portable=out)
    validate_schemas(out)
    pipeline_files, nodes, referenced_actions = _collect_and_check_pipeline_graph(out)
    interface = _check_interface_references(out, nodes)
    registered = probe_registered_actions(out, work)
    missing_actions = referenced_actions - registered
    if missing_actions:
        raise ValueError(f"custom actions not registered: {sorted(missing_actions)}")
    _check_package_files_and_hygiene(out, pipeline_files)
    return {
        "tasks": len(interface["task"]),
        "options": len(interface["option"]),
        "pipeline_files": len(pipeline_files),
        "pipeline_entries": len(nodes),
        "referenced_custom_actions": sorted(referenced_actions),
        "registered_custom_actions": len(registered),
    }
