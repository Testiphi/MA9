"""Bind a source runner to one exact ADB target. Do not inherit another device's capture."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess


def load_desktop_resource(resource, bundle: Path) -> None:
    """Use the packaged OCR models in source runs. External packages stay self-contained."""
    from filecmp import cmp
    from runpy import run_path
    repo = Path(__file__).resolve().parents[1]
    bundle = Path(bundle).resolve()
    extra = None
    if bundle == repo / "assets/resource":
        models = bundle / "model/ocr"
        skeleton = repo / "deps/runtime-bundle/mfa-skeleton"
        verify = run_path(str(repo / "agent/ma9_agent/ocr_models.py"))["verified_ocr_models"]
        if (models / "english_v4").is_dir():
            verify(bundle.parent)
        elif (skeleton / "resource/model/ocr/english_v4").is_dir():
            verify(skeleton)
            extra = skeleton / "resource/model/ocr"
            # Maa mounts the complete directory. Never replace the primary
            # detector, vocabulary or recognizer with a different version.
            if not all(cmp(models / name, extra / name, shallow=False)
                       for name in ("det.onnx", "rec.onnx", "keys.txt")):
                raise ValueError("桌面源码与打包版的主 OCR 模型不一致")
    if not resource.post_bundle(bundle).wait().succeeded:
        raise RuntimeError("resource load failed")
    if extra and not resource.post_ocr_model(extra).wait().succeeded:
        raise RuntimeError("桌面英文识别模型加载失败")


def exact_device(devices, address: str):
    matches = [device for device in devices if device.address == address]
    if not address.strip() or len(matches) != 1:
        raise ValueError("需要唯一且完整匹配的 ADB 地址，请核对 --address 和 --adb")
    return matches[0]


def running_instance(info: dict, address: str) -> int:
    """Only a manager-reported endpoint can select a native framebuffer."""
    if not isinstance(info, dict):
        raise ValueError("模拟器实例列表无效")
    matches = []
    for key, row in info.items():
        if not isinstance(row, dict):
            continue
        host, port = row.get("adb_host_ip"), row.get("adb_port")
        if not isinstance(host, str) or not host or type(port) is not int or not 0 < port < 65536:
            continue
        if f"{host}:{port}" != address:
            continue
        index = str(row.get("index"))
        if (not index.isascii() or not index.isdecimal() or key != index
                or row.get("error_code") != 0 or row.get("is_android_started") is not True
                or row.get("is_process_started") is not True):
            raise ValueError("模拟器实例未就绪或编号不一致")
        matches.append(int(index))
    if len(matches) != 1:
        raise ValueError("原生截图需要管理器中唯一匹配的 ADB 地址，请使用实例显示的完整地址")
    return matches[0]


def native_capture(root: Path, address: str) -> dict:
    from maa.define import MaaAdbScreencapMethodEnum

    manager = root / "nx_main" / "MuMuManager.exe"
    try:
        result = subprocess.run([str(manager), "info", "-v", "all"], capture_output=True,
                                timeout=8, check=True)
        info = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise RuntimeError("无法核对模拟器实例，未绑定截图或输入") from exc
    index = running_instance(info, address)
    return {
        "screencap_methods": int(MaaAdbScreencapMethodEnum.EmulatorExtras),
        "config": {"extras": {"mumu": {"enable": True, "index": index, "path": root.as_posix()}}},
    }


def desktop_controller(adb, address: str):
    """Use explicit ADB without discovery, or discover a single exact target.

    A bundled nx_main ADB uses its own manager. Set MA9_MUMU_ROOT for a
    separate SDK ADB and use the instance's full endpoint, never an alias.
    """
    from maa.controller import AdbController

    if not address or address.strip() != address:
        raise ValueError("必须指定完整的 ADB 地址")
    if not adb:
        from maa.toolkit import Toolkit
        adb = exact_device(Toolkit.find_adb_devices(), address).adb_path
    root = os.environ.get("MA9_MUMU_ROOT")
    parent = Path(adb).resolve().parent
    options = {}
    if root or parent.name.casefold() == "nx_main":
        options = native_capture(Path(root).resolve() if root else parent.parent, address)
    return AdbController(adb_path=adb, address=address, **options)
