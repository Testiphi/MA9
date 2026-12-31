"""Compare a locally built, trusted Chaquopy APK to desktop resources and source.

Use the APK interpreter for mobile checks or the desktop build environment with --pair.
Only reads local archives. It does not execute code from the APK or start a host.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from importlib.util import MAGIC_NUMBER
from io import BytesIO
import json
import marshal
from pathlib import Path
import runpy
from types import CodeType
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = "assets/ma9_bundle/"
RESOURCE = BUNDLE + "assets/resource/"


def verify_modules(archive, source):
    expected = {f"ma9_agent/{path.relative_to(source).with_suffix('.pyc').as_posix()}": path
                for path in sorted(source.rglob("*.py")) if "__pycache__" not in path.parts}
    present = [key for key in archive.namelist() if key.startswith("ma9_agent/") and key.endswith(".pyc")]
    if set(present) != expected.keys() or len(present) != len(expected):
        raise ValueError("APK Python 模块增减或重复 " + str(sorted(set(present) ^ expected.keys())))
    for key, path in expected.items():
        raw = archive.read(key)
        if raw[:4] != MAGIC_NUMBER:
            raise RuntimeError("请使用与 Chaquopy 相同的小版本 Python 复核字节码")
        # Compare the code objects (including nested functions), ignoring the
        # pyc timestamp and source path. Never import or exec packaged code.
        compiled = marshal.loads(raw[16:])
        if not isinstance(compiled, CodeType) or compiled != compile(
                path.read_bytes(), compiled.co_filename, "exec", dont_inherit=True, optimize=0):
            raise ValueError(f"APK Python 代码与源码不一致 {path.name}")
    return len(expected)


def check_desktop(portable, *, root=ROOT):
    """Use the desktop build interpreter to check the real PyInstaller PYZ."""
    from PyInstaller.archive.readers import CArchiveReader

    exe = portable / "agent/ma9-agent/ma9-agent.exe"
    reader = CArchiveReader(str(exe)).open_embedded_archive("PYZ.pyz")
    # Host, standalone diagnostics, package and editor entrypoints only.
    external = {"android_host", "global_garage_mfa_probe", "ma9_pack", "selection_editor"}
    count = 0
    engine = root / "agent/ma9_agent/engine"  # Packaged on the desktop only once an entry imports it.
    for path in [p for p in sorted((root / "agent/ma9_agent").rglob("*.py")) if "__pycache__" not in p.parts] + [root / "agent/runtime_action.py"]:
        key = ".".join(path.relative_to(root / "agent").with_suffix("").parts).removesuffix(".__init__")
        if key not in reader.toc and (path.stem in external or engine in path.parents):
            continue
        compiled = reader.extract(key)
        if not isinstance(compiled, CodeType) or compiled != compile(
                path.read_bytes(), compiled.co_filename, "exec", dont_inherit=True, optimize=0):
            raise ValueError(f"MFA 执行文件与源码不一致 {path.name}")
        count += 1
    return dict(desktop=portable.name, compiled_modules=count, passed=True)


def verify_racing_data(package, metadata, root, portable=None):
    """Check the public racing allowlist including Android filename aliases."""
    pairs = runpy.run_path(str(ROOT/"tools/prepare_android_bundle.py"))["phase2_data_files"](root / "data")
    prefix = BUNDLE + "data/"
    names = [p.filename for p in package.infolist() if not p.is_dir() and p.filename.startswith(prefix)]
    if (metadata.get("stage") != "phase2_full_data" or metadata.get("data_files") != len(pairs)
            or sorted(names) != sorted(prefix+dest for _, dest in pairs)):
        raise ValueError("竞赛数据清单不完整或含额外文件，请使用 -FullData 构包")
    digests, size, compared = {}, 0, 0
    for src, dest in pairs:
        data = package.read(prefix+dest)
        if not data or data != (root/"data"/src).read_bytes():
            raise ValueError(f"APK 竞赛数据与源码不同 {dest}")
        if portable and (portable/"data"/src).is_file():
            if data != (portable/"data"/src).read_bytes():
                raise ValueError(f"双端竞赛数据不同 {dest}")
            compared += 1
        size += len(data)
        digests[dest] = sha256(data).hexdigest()
    if size != metadata.get("data_bytes"):
        raise ValueError("竞赛数据字节数不符")
    return dict(stage=metadata["stage"], data_files=len(pairs), data_bytes=size,
                shared_files=compared, sha256=digests)


def check(apk, portable=None, *, root=ROOT):
    source = root / "agent/ma9_agent"
    rules = runpy.run_path(str(source / "vision_rules.py"))
    expected = rules["compile_rules"](root / "assets/resource")
    skeleton = root / "deps/runtime-bundle/mfa-skeleton/resource"
    with ZipFile(apk) as package:
        if len(set(package.namelist())) != len(package.namelist()):
            raise ValueError("APK 中有重复路径")
        metadata = json.loads(package.read(BUNDLE + "bundle_manifest.json"))
        if metadata.get("personal_data_included") is not False:
            raise ValueError("缺少纯净资源标识")
        racing = verify_racing_data(package, metadata, root, portable) if portable else None
        verify_notices = runpy.run_path(str(root / "tools/package_notices.py"))["verify"]
        notices = verify_notices(root, portable, package, metadata)
        with ZipFile(BytesIO(package.read("assets/chaquopy/app.imy"))) as modules:
            count = verify_modules(modules, source)
        raw_rules = package.read(RESOURCE + rules["FILENAME"])
        digest = sha256(raw_rules).hexdigest()
        if json.loads(raw_rules) != expected or metadata["vision"]["sha256"] != digest:
            raise ValueError("APK 规则与桌面识别定义不一致")
        if portable:
            manifest = json.loads((portable / "baseline_manifest.json").read_bytes())
            if raw_rules != (portable / "resource" / rules["FILENAME"]).read_bytes():
                raise ValueError("两端实际打包规则不同")
            for path in (*(p for p in sorted(source.rglob("*.py")) if "__pycache__" not in p.parts), root / "agent/runtime_action.py"):
                key = path.relative_to(root).as_posix()
                if manifest["source_sha256"].get(key) != sha256(path.read_bytes()).hexdigest():
                    raise ValueError(f"桌面打包清单过期 {key}")
        images = root / "assets/resource/image"
        local = {p.relative_to(images).as_posix() for p in images.rglob("*")
                 if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")}
        prefix = RESOURCE + "image/"
        mobile = {}
        for item in package.infolist():
            if item.is_dir() or not item.filename.startswith(prefix):
                continue
            key = item.filename[len(prefix):]
            # AAPT stores UTF-8 asset names even when ZIP bit 11 is unset.
            # Python 3.10 decodes the unflagged bytes as CP437 by default.
            if not item.flag_bits & 0x800:
                key = key.encode("cp437").decode("utf8")
            if key in mobile:
                raise ValueError(f"重复图像 {key}")
            mobile[key] = item
        if local != mobile.keys():
            raise ValueError(f"APK 图像增减 {sorted(local ^ mobile.keys())}")
        for key in sorted(local):
            data = package.read(mobile[key])
            if data != (images / key).read_bytes() or (
                    portable and data != (portable / "resource/image" / key).read_bytes()):
                raise ValueError(f"双端图像内容不一致 {key}")
        models = ("det.onnx", "rec.onnx", "keys.txt")
        for key in models:
            data = package.read(BUNDLE + "ocr/" + key)
            for resource in (root / "assets/resource", skeleton, *((portable / "resource",) if portable else ())):
                if data != (resource / "model/ocr" / key).read_bytes():
                    raise ValueError(f"OCR 模型或字典不同 {key}")
            if metadata["ocr_sha256"][key] != sha256(data).hexdigest():
                raise ValueError(f"OCR 打包摘要错误 {key}")
        named = metadata.get("named_ocr_sha256", {})
        pins = runpy.run_path(str(source / "ocr_models.py"))["ENGLISH_OCR_PINS"]
        if named != {"english_v4": pins}:
            raise ValueError("英文车型模型清单不一致")
        for name, expected_hash in pins.items():
            key = name if name == "det.onnx" else "english_v4/" + name
            data = package.read(BUNDLE + "ocr/" + key)
            if sha256(data).hexdigest() != expected_hash:
                raise ValueError("英文车型 OCR 文件摘要不一致")
            for resource in (skeleton, *((portable / "resource",) if portable else ())):
                if data != (resource / "model/ocr/english_v4" / name).read_bytes():
                    raise ValueError(f"英文车型模型或字典不同 {name}")
        if count != metadata["python_modules"] or len(local) != metadata["image_files"]:
            raise ValueError("打包清单计数不一致")
        return dict(apk=apk.name, desktop=portable.name if portable else "source", racing_data=racing,
                    python_modules=count, images=len(local), ocr_assets=len(models), named_ocr_models=list(named),
                    nodes=len(expected["nodes"]), templates=len(expected["images"]),
                    vision_sha256=digest, notice_sha256=notices, passed=True)


def replay_packed(apk, portable, cases):
    """Read only known model files from the APK. Never import bytecode from a bundle."""
    import tempfile
    if __package__:
        from .replay_cycle_vision import compare, engines
    else:
        from replay_cycle_vision import compare, engines
    samples = cases.read_bytes()
    with tempfile.TemporaryDirectory() as folder:
        models = Path(folder)
        (models/"english_v4").mkdir()
        with ZipFile(apk) as package:
            for key in ("det.onnx", "rec.onnx", "keys.txt", "english_v4/rec.onnx", "english_v4/keys.txt"):
                (models/key).write_bytes(package.read(BUNDLE+"ocr/"+key))
        readers = engines(portable.resolve()/"resource", models)
        result = compare(json.loads(samples), readers)
    return dict(result, cases_sha256=sha256(samples).hexdigest())


def check_pair(apk, portable, *, android_python=None, cases=None):
    """Run in the PC build environment. Inspect mobile pyc in the matching interpreter."""
    import subprocess
    command = [str(android_python)] if android_python else ["py","-3.10"]
    check_path = Path(__file__).resolve()
    agent = portable/"agent/ma9-agent/ma9-agent.exe"
    def artifact_hashes():
        return {k:sha256(path.read_bytes()).hexdigest() for k,path in (("apk_sha256",apk),("agent_sha256",agent))}
    initial = artifact_hashes()
    proc = subprocess.run([*command, "-E", "-X", "utf8", "-B", str(check_path), str(apk.resolve()),
                           "--portable", str(portable.resolve())], check=True, stdout=subprocess.PIPE)
    mobile = json.loads(proc.stdout)
    if mobile.get("passed") is not True or mobile.get("desktop") != portable.name or mobile.get("apk") != apk.name:
        raise ValueError("缺少对应 APK 与桌面包的核验结果")
    desktop = check_desktop(portable)
    if desktop.get("passed") is not True or desktop.get("desktop") != portable.name:
        raise ValueError("缺少桌面可执行程序的核验结果")
    result = dict(mobile=mobile, desktop=desktop, **initial)
    if cases is not None:
        result["replay"] = replay_packed(apk, portable, cases)
    if artifact_hashes() != initial:
        raise ValueError("核验期间构建包发生变动")
    result["passed"] = cases is None or result["replay"]["passed"] is True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path, nargs="?")
    parser.add_argument("--portable", type=Path)
    parser.add_argument("--pair", action="store_true", help="在桌面构建环境同时核对 APK、MFA 可执行文件和源码")
    parser.add_argument("--android-python", type=Path, help="指定与 APK 一致的 Python，默认使用 py -3.10")
    parser.add_argument("--cycle-cases", type=Path, help="用 APK 内模型和桌面包并排回放固定样本")
    parser.add_argument("--report", type=Path, help="保存核验结果，不覆盖同名文件")
    args = parser.parse_args()
    if args.report and args.report.exists():
        parser.error("请指定未使用的报告文件名")
    if args.pair:
        if not args.apk or not args.portable:
            parser.error("双端核验需要 apk 和 --portable")
        result = check_pair(args.apk, args.portable, android_python=args.android_python, cases=args.cycle_cases)
    else:
        if args.cycle_cases or args.android_python:
            parser.error("双端回放或指定移动解释器需要 --pair")
        if not (args.apk or args.portable):
            parser.error("请指定 apk 或 --portable")
        result = check(args.apk, args.portable) if args.apk else check_desktop(args.portable)
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        with args.report.open("x",encoding="utf8") as fp:
            fp.write(output+"\n")
    print(output)
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
