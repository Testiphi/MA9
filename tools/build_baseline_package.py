"""Build a clean, portable MA9 baseline package directly from the main repo.

This builder is 100% self-contained: it depends ONLY on the main repository
source tree and ``deps/runtime-bundle/`` (containing the pinned native
MaaFramework DLL cohort, ``host_witness.dll``, MFAAvalonia skeleton, OCR
models including ``english_v4``, and ``ma9-selection.exe``). It has ZERO
references to ``MA9-evidence/`` or ``MA9-worktrees/``.

Output (default: ``dist/MA9-baseline``):
- Production tasks, grouped options and working presets from the tables below
- Only the selected runtime pipelines and their required resources
- Zero personal garage caches, zero hardcoded account labels, zero path pins
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.util
import json
import os
import re
import runpy
import shutil
import struct
import subprocess
import sys
import sysconfig
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BUNDLE = ROOT / "deps/runtime-bundle"
DEFAULT_OUTPUT = ROOT / "dist/MA9-baseline"
DEFAULT_WORK = ROOT / "build/baseline-work"

AGENT_ENTRY = "agent/ma9_baseline_main.py"
MANIFEST = "baseline_manifest.json"
CATALOG = "data/generated/vehicle_catalog.json"

MARKER = ".ma9-root"
REQUIRED_RUNTIME_MARKERS = (
    ".ma9-portable-root",
    ".ma9-global-garage-coverage-root",
    ".ma9-global-garage-prepare-root",
)

FRAMEWORK_VERSION = "v5.13.0+ma9-focus-atomic"
DEFAULT_VERSION = "v0.5.76-gui"
COHORT_PINS = {
    "framework": ("MaaFramework.dll", "600c5383aeb7e9e42a1aa13a3fa6f79bfeace786a515daa9461725538cfa42a8"),
    "adb_control_unit": ("MaaAdbControlUnit.dll", "9cfd07c645d09c43067298e0372814dbca4b1410432cab6e140ab5d5cbc2a158"),
    "utils": ("MaaUtils.dll", "a6aa9889cdf384d6fb33d562d2e3cc5c2330cbb89eeb800586933c49ab88771f"),
    "agent_client": ("MaaAgentClient.dll", "ef4276599f1972080f958308200b5cc541c1f6cc5932baba3013912b83c4d307"),
    "agent_server": ("MaaAgentServer.dll", "bb942283569cbc1e2b5c0fafac1125b3fdf1c9cc3a7ae698c1dd8cb88d381936"),
    "toolkit": ("MaaToolkit.dll", "b753db4bf408571a9ece741f6bb9cf31351aa36a29d590d88c1cc6316be443cd"),
}
WITNESS_SHA = "8f114c29585d4966ead4e3f74cb155779dc77007d0f52c64bf8e76c00e103b90"
COHORT_RECEIPT_SHA = "64fc6a1a3418dfd61b28a29d38f1bf58eb434db4c89416bf966be276f176dbbc"
ENGLISH_OCR_PINS = runpy.run_path(str(ROOT / "agent/ma9_agent/ocr_models.py"))["ENGLISH_OCR_PINS"]
TOP_FILES = (
    "MFAAvalonia.exe",
    "MFAAvalonia.dll",
    "MFAAvalonia.deps.json",
    "MFAAvalonia.runtimeconfig.json",
    "libloader.dll",
    "appsettings.json",
    "ma9-selection.exe",
)
AGENT_BIN_RE = re.compile(
    r"(?:LICENSE|README\.md|maatouch/universal/maatouch"
    r"|minitouch/(?:arm64-v8a|armeabi|armeabi-v7a|x86|x86_64)/minitouch"
    r"|minicap/(?:arm64-v8a|armeabi-v7a|x86|x86_64)/(?:bin/minicap(?:-nopie)?|lib/android-[0-9]+/minicap(?:-nopie|\.so)?))"
)

DEFENSE_OPTION = "对决防守车辆等级"
ROTATING_SERIES = {"试驾挑战": 6000, "周末对决": 3000}

MP_UNIVERSAL_OPTIONS: list[str] = [
    "多人_运行模式", "多人_选车方案", "多人_高级设置",
]

# Preserve task names and case IDs for saved client configurations.
TASK_DISPLAY = {
    "赛季_N74入口": ("赛季赛事", "N74称霸"),
    "赛季_特殊赛事入口": ("赛季赛事", "特殊赛事"),
    "赛季_周末爆冲入口": ("赛季赛事", "周末爆冲"),
    "赛季_狂飙寻宝入口": ("赛季赛事", "狂飙寻宝"),
    "每日条件_入口": ("每日赛事", "条件赛事"),
    "通用_免费福利入口": ("工具", "免费福利"),
    "通用_日常收尾入口": ("推荐", "日常收尾"),
    "通用_推送测试入口": ("工具", "推送测试"),
    "每日寻车_入口": ("每日赛事", "寻车赛事"),
    "每日杯赛_入口": ("每日赛事", "杯赛蓝币"),
    "每日车辆战利品_入口": ("每日赛事", "车辆战利品"),
    "对决_日常入口": ("擂台", "擂台日常"),
    "国服_开始唤醒": ("启动", "开始唤醒"),
    "多人_通用循环入口": ("多人", "多人上"),
    "多人_全部刷满入口": ("多人", "全部刷满"),
    "多人_三项轮转入口": ("推荐", "三项轮转"),
    **{f"多人_{name}入口": ("多人", "多人中" if name == "试驾挑战" else "多人右") for name in ROTATING_SERIES},
    "多人运行时_状态只读诊断": ("多人", "段位与车辆"),
    "多人运行时_数据自检": ("诊断", "环境检查"),
    "对决_防守自动规划入口": ("擂台", "防守预览"),
    "对决_防守自动配置入口": ("擂台", "五车防守"),
    "用户车库_自动扫描识别并导出": ("车库", "扫描并导出"),
    "用户车库_处理保存扫描并导出": ("车库", "继续识别"),
    "用户车库_累计已导出车库": ("车库", "合并车库"),
    "语言切换_入口": ("工具", "切换到简中"),
    "通用弹窗_入口": ("工具", "处理弹窗"),
    "通用_账号被顶_立即重进": ("工具", "立即顶回"),
}


TASKS: list[tuple[str, str, bool, list[str] | None, str]] = [
    (
        "经典多人模式（全 9 段位自动循环）",
        "多人_通用循环入口",
        True,
        MP_UNIVERSAL_OPTIONS,
        (
            "预演停在车辆详情。实机会耗油，影响评级。多人上刷满目标 34000 分，可选到传奇即停。"
        ),
    ),
    *[(name, f"多人_{name}入口", False, [f"{name}_运行方式", f"{name}_选车"],
       f"自动尝试从结算或其他页面返回{name}，首局无需排名。实机会耗油，刷满目标 {limit} 分。持续运行不按分数停。")
      for name, limit in ROTATING_SERIES.items()],
    ("多人里程碑全部刷满", "多人_全部刷满入口", False, ["刷满之后"],
     "自动尝试返回多人主页。周末开放时先刷 3000 分，再刷试驾 6000 分、多人上 34000 分。"
     "实机会耗油并影响评级。满分跳过，缺油先换项，都无车再等自然回油。不购买、不补油。"),
    ("三项轮转", "多人_三项轮转入口", False, ["三项轮转模式", "三项轮转顶号", "三项轮转范围"],
     "全三项按多人上 1 → 多人中 1 → 0 票战利品 2 轮转。跳过多人上后，十局和两小时优先刷多人中里程碑。默认预演，不发车。"),
    (
        "多人状态只读诊断（段位/选车/详情）",
        "多人运行时_状态只读诊断",
        False,
        None,
        "只读识别当前多人首页段位/评级分/里程碑/排名、选车列表有油车或详情页可开赛状态，不操作游戏。",
    ),
    (
        "多人运行时数据自检（Agent）",
        "多人运行时_数据自检",
        False,
        None,
        "只读校验运行时数据、261 图策略包目录与 Agent 连通性，不操作游戏。",
    ),
    ("每日杯赛蓝币", "每日杯赛_入口", False, ["杯赛模式"], "按单人奖励选车。"),
    ("N74称霸", "赛季_N74入口", False, ["特赛模式"], "按条件推进称霸巅峰赛。"),
    ("特殊赛事", "赛季_特殊赛事入口", False, ["特殊赛事模式", "特殊赛事目标", "特殊赛事阶段"], "按条件推进当期特殊赛事。"),
    ("周末爆冲", "赛季_周末爆冲入口", False, ["周末爆冲模式"], "按条件刷当期周末爆冲。"),
    ("每日条件赛事", "每日条件_入口", False, ["条件赛事模式"], "按条件刷每日限时活动。"),
    ("狂飙寻宝", "赛季_狂飙寻宝入口", False, ["狂飙寻宝模式"], "领任务币并补满每日 3 次投币。"),
    ("免费福利", "通用_免费福利入口", False, ["免费福利模式", "挂机推送"], "只领免费项，跳过付费与广告。"),
    ("日常收尾", "通用_日常收尾入口", False, ["日常收尾内容", "挂机推送"], "补满每日 3 次寻宝投币并收齐免费奖励。"),
    ("推送测试", "通用_推送测试入口", False, ["挂机推送"], "发送一条测试消息，检查推送地址可用性。"),
    ("每日寻车", "每日寻车_入口", False, ["寻车模式"], "按活动车型刷寻车包。"),
    ("每日车辆战利品", "每日车辆战利品_入口", False, ["战利品模式"],
     "从游戏主页或赛事详情开始。每局加载时自动识别赛道。优先满星 KTM、满星 LEAF NISMO RC，其次 ZL1、DS。缺油换车，不补油。只耗油、零票、跳过广告，自动记录本地磁带。"),
    ("擂台：资格赛与进攻", "对决_日常入口", False,
     ["擂台运行", "提交资格赛", "定时下防", "下防小时", "下防分钟", "金币换对手", "本轮购票", "顶号处理"],
     "从多人主页或对决页开始，默认实战。进攻会用票和燃油，优先挑战至少三辆 C 或 D 车的 +5 对手。"),
    (
        "擂台：五车弱防生成方案（预演，不选车）",
        "对决_防守自动规划入口",
        False,
        [DEFENSE_OPTION],
        "读取当前五图并检查可用车。可在个人车单中指定同级优先车，其余按低性能分补齐。预演不分配车辆。",
    ),
    (
        "擂台：五车弱防配置五车（不开始比赛）",
        "对决_防守自动配置入口",
        False,
        [DEFENSE_OPTION],
        "优先使用个人车单中启用的同级车辆，空位按当前性能分从低到高补齐。停在五车页，不开赛。",
    ),
    (
        "车库：自动扫描并识别导出",
        "用户车库_自动扫描识别并导出",
        False,
        ["用户车库扫描账号", "用户车库扫描方式"],
        "扫描已拥有车辆，正常到尾后导出个人车库和本地车单编辑器。",
    ),
    (
        "车库：处理已保存扫描并导出",
        "用户车库_处理保存扫描并导出",
        False,
        ["用户车库处理方式"],
        "离线处理已保存的扫描原图并导出车库文件；部分保存图不认证到尾。",
    ),
    (
        "车库：累计已导出车库",
        "用户车库_累计已导出车库",
        False,
        ["用户车库累计来源"],
        "只累计同账号已导出的可靠正项，不重新扫描。",
    ),
    (
        "确保简体中文（英文自动切换）",
        "语言切换_入口",
        False,
        None,
        "界面语言确认与自动切换为简体中文。",
    ),
    (
        "通用弹窗（广告关闭/连接重试/返回主页）",
        "通用弹窗_入口",
        False,
        None,
        "检查弹窗，重试连接并返回主页。遇到消费、顶号或进行中的比赛时停止。",
    ),
    (
        "账号被顶：立即顶回并重进擂台",
        "通用_账号被顶_立即重进",
        False,
        None,
        "立即重进会让手机掉线。需要留时间给手机时，请在擂台日常设置顶号处理。",
    ),
    ("开始唤醒", "国服_开始唤醒", False, ["游戏渠道"],
     "从安卓桌面打开游戏。多端共存时请指定渠道。不会切换账号、登录或开赛。"),
]

REMOVED_TEST_TASKS = [
    "多人赛道横幅识别测试（只读）",
    "擂台：核验当前首页赛区（隔离会话）",
    "擂台：当前五图第 3 槽选杰皇（仅选车，未实机）",
    "补证①读取当前首页赛区（只读）",
    "补证②绑定当前五图与第 2 槽（只读）",
    "补证③定位 21C 并补证（不提交选车）",
    "车库：连续覆盖探索（最多 96 段）",
    "车库：原图连续取证（最多 300 滑）",
    "识别当前选车或详情状态（只读）",
    "识别列表可见车辆（只读）",
    "个人策略：仅选车验证（离线，未实机）",
]

# The six generated league loops and their 3/20-race dispatcher belong
# only to assets/interface.json. Loading them into every GUI task makes
# direct OCR pay the cost of a 92k-node graph on each invocation.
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

TRIMMED_PIPELINES = {
    "duel_runtime.json": ("对决_配置_定时下防", "对决_配置_下防小时", "对决_配置_下防分钟", "对决_配置_擂台运行",
                          "对决_配置_提交资格赛", "对决_配置_金币换对手", "对决_配置_本轮购票", "对决_配置_顶号处理",
                          "对决_配置_选车依据", "对决_配置_车库账号", "对决_配置_进组时间",
                          "对决_日常入口", "对决_防守自动规划入口", "对决_防守自动配置入口"),
    "runtime_agent.json": ("多人运行时_数据自检", "多人运行时_车辆详情通用"),
}

USER_GARAGE_PIPELINE = {
    "用户车库_扫描方式": {
        "recognition": "DirectHit", "action": "DoNothing", "attach": {"deep_scan": False},
    },
    "用户车库_自动扫描识别并导出": {
        "recognition": "DirectHit",
        "action": "Custom",
        "custom_action": "ma9_user_garage_scan",
        "custom_action_param": {"account_label": ""},
    },
    "用户车库_处理保存扫描并导出": {
        "recognition": "DirectHit",
        "action": "Custom",
        "custom_action": "ma9_user_garage_export",
        "custom_action_param": {
            "account_label": "",
            "mode": "partial_saved_prefix",
            "selection": "latest",
            "source_mode": "current_package",
            "confirmed_end": False,
        },
    },
    "用户车库_累计已导出车库": {
        "recognition": "DirectHit",
        "action": "Custom",
        "custom_action": "ma9_user_garage_accumulate",
        "custom_action_param": {
            "account_label": "",
            "source_mode": "current_package",
            "selection": "latest",
        },
    },
}

SHARED_DATA_FILES = (
    "tools/mp_car_planner.html",
    "data/sources/planner_names.json",
    "data/sources/国服_a9mmgj_top.csv",
    "data/multiplayer_profile.json",
    "data/generated/vehicle_catalog.json",
    "data/generated/champion_rotation.json",
    "data/generated/duel_auto_candidates.json",
    "data/generated/duel_mea_strategy.json",
    "data/generated/gauntlet_strategies_v2.json",
    "data/generated/multiplayer_strategies_v2.json",
    "data/generated/all_261_strategies_v2.json",
    "data/generated/td_progress_digits.npz",
    "data/sources/mp_car_selection_strategy.json",
    "data/sources/multiplayer_tracks.json",
    "data/sources/daily_loot_rules.json",
)


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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
                    source.relative_to((destination / "maa").resolve())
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


_REWARD_FIELDS = ("多人_优先图纸","多人_优先车贴")
_REWARD_HELP = ("从左选第一张不折红币的卡，整排均折红币时取最高值。"
                "可按级别和昵称指定车型。找不到车或车型已折红币时沿用默认选择。")


def _reward_options() -> dict:
    """Use the same public catalogue and player nicknames as the overlay."""
    vehicles = read_json(ROOT / CATALOG)["vehicles"]
    names = read_json(ROOT / "data/sources/planner_names.json")
    options = {}
    for field in _REWARD_FIELDS:
        label = field.removeprefix("多人_")
        node = "多人_配置_"+label
        auto = {"name":"自动", "pipeline_override":{node:{"attach":{"car":""}}}}
        groups = [auto]
        for grade in "DCBASR":
            key = field+"_"+grade
            cases = [auto]
            for car in sorted((c for c in vehicles if c["class"]==grade), key=lambda c:c["title"].casefold()):
                title = car["title"]
                aliases = names.get(title) or []
                caption = f"{aliases[0]} · {title}" if aliases else title
                cases.append({"name":car["id"],"label":caption,
                              "pipeline_override":{node:{"attach":{"car":car["id"]}}}})
            if len(cases)>1:
                groups.append({"name":grade+" 级","option":[key]})
                options[key] = {"type":"select", "label":grade+" 级"+label[-2:]+"车型",
                                "default_case":"自动", "cases":cases}
        options[field] = {"type":"select","label":label,"description":_REWARD_HELP,
                          "default_case":"自动","cases":groups}
    return options


def _build_mp_universal_options() -> dict:
    """Build MAA + reference style universal Multiplayer options using isolated config nodes."""
    leagues = ("青铜", "白银", "黄金", "白金", "翡翠", "钻石", "精英", "宗师", "传奇")

    def change_case(title, policy, description, branch="换车方式"):
        return {"name": title, "description": description,
                "pipeline_override": {"多人_配置_" + branch: {"attach": {"fuel_policy": policy}}}}

    smart = "智能省时（推荐）"
    restart = "每局从头重选"
    follow = "跟随「我的车单」设置"
    quick_tip = "挂机推荐。同屏有合适的车时，优先接着开上一辆，减少翻页。跨页查找仍按车单顺序。"
    restart_tip = "每局重新按选车方案挑车，可能连续选中同一辆。"

    def _switch_opt(
        label: str,
        description: str | None,
        node_name: str,
        key: str,
        *,
        default_yes: bool = True,
    ) -> dict:
        return {
            "type": "switch",
            "label": label,
            **({"description": description} if description else {}),
            "default_case": "Yes" if default_yes else "No",
            "cases": [
                {
                    "name": "Yes",
                    "label": "开启",
                    "pipeline_override": {node_name: {"attach": {key: True}}},
                },
                {
                    "name": "No",
                    "label": "关闭",
                    "pipeline_override": {node_name: {"attach": {key: False}}},
                },
            ],
        }

    return {
        **_reward_options(),
        "多人_运行模式": {
            "type": "select",
            "label": "多人上 · 运行",
            "default_case": "实机自动开赛",
            "cases": [
                {
                    "name": "实机自动开赛",
                    "option": ["多人_循环方式", "多人_达标停止", "多人_赛道策略", "多人_动态奖励"],
                    "pipeline_override": {"多人_配置_运行模式": {"attach": {"allow_start_race": True, "mp_form_version": 2}}},
                },
                {
                    "name": "仅选车预演",
                    "description": "自动选车并确认 TouchDrive，停在车辆详情页，不点击开始比赛。",
                    "pipeline_override": {"多人_配置_运行模式": {"attach": {"allow_start_race": False, "mp_form_version": 2}}},
                },
            ],
        },
        "多人_循环方式": {
            "type": "select",
            "label": "运行上限",
            "description": "挂机容错缺车时依次等 5、15、30 分钟复查。费用提示或赛果不明时仍会停止。",
            "default_case": "持续运行",
            "cases": [
                {
                    "name": "持续运行（挂机容错）",
                    "pipeline_override": {"多人_配置_运行局数": {"attach": {
                        "max_rounds": 20, "repeat_batches": True, "idle_recovery": True,
                        "use_custom_rounds": False}}},
                },
                {
                    "name": "持续运行",
                    "pipeline_override": {"多人_配置_运行局数": {"attach": {
                        "max_rounds": 20, "repeat_batches": True, "idle_recovery": False,
                        "use_custom_rounds": False}}},
                },
                {
                    "name": "自定义局数",
                    "option": ["多人_自定义局数"],
                    "pipeline_override": {"多人_配置_运行局数": {"attach": {
                        "max_rounds": 1, "repeat_batches": False, "idle_recovery": False,
                        "use_custom_rounds": True}}},
                },
            ],
        },
        "多人_自定义局数": {
            "type": "input",
            "label": "自定义局数",
            "description": "可填 1 至 9999。",
            "inputs": [
                {
                    "name": "max_rounds",
                    "label": "目标局数",
                    "default": "15",
                    "pipeline_type": "int",
                    "verify": r"^[1-9]\d{0,3}$",
                    "pattern_msg": "请输入 1~9999 的正整数局数",
                }
            ],
            "pipeline_override": {
                "多人_配置_自定义局数": {"attach": {"max_rounds": "{max_rounds}"}}
            },
        },
        "多人_达标停止": {
            "type": "select",
            "label": "达标停止",
            "description": "开赛前和结算后都检查。选择「持续运行」和「不设分数目标」可一直刷。",
            "default_case": "刷满即停（34000 分）",
            "cases": [
                {
                    "name": "仅按局数",
                    "label": "不设分数目标",
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "none"}}},
                },
                {
                    "name": "目标段位",
                    "option": ["多人_目标段位"],
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_league"}}},
                },
                {
                    "name": "目标评级分",
                    "option": ["多人_目标评级分"],
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_rating"}}},
                },
                {
                    "name": "目标里程碑分",
                    "option": ["多人_目标里程碑"],
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_milestone"}}},
                },
                {
                    "name": "目标排名(≤)",
                    "option": ["多人_目标排名"],
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "target_rank"}}},
                },
                {
                    "name": "段位或排名",
                    "option": ["多人_目标段位", "多人_目标排名"],
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "league_or_rank"}}},
                },
                {
                    "name": "段位且排名",
                    "option": ["多人_目标段位", "多人_目标排名"],
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "league_and_rank"}}},
                },
                {
                    "name": "刷满即停（34000 分）",
                    "label": "34000 分停",
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "series_full"}}},
                },
                {
                    "name": "刷满或上传奇即停",
                    "label": "满分或传奇",
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "series_full_or_legend"}}},
                },
                {
                    "name": "满分且达到目标段位",
                    "option": ["多人_目标段位"],
                    "pipeline_override": {"多人_配置_达标停止": {"attach": {"stop_rule": "series_full_and_league"}}},
                },
            ],
        },
        "多人_目标段位": {
            "type": "select",
            "label": "目标停止段位",
            "default_case": "传奇",
            "cases": [
                {
                    "name": lg,
                    "pipeline_override": {"多人_配置_目标段位": {"attach": {"stop_target_league": lg}}},
                }
                for lg in leagues
            ],
        },
        "多人_目标评级分": {
            "type": "input",
            "label": "目标评级分",
            "description": "达到目标评级分时停止。",
            "inputs": [
                {
                    "name": "stop_target_rating",
                    "label": "评级分下限",
                    "default": "1900",
                    "pipeline_type": "int",
                    "verify": r"^[1-9]\d{2,3}$",
                    "pattern_msg": "请输入 100~9999 的评级分整数",
                }
            ],
            "pipeline_override": {
                "多人_配置_目标评级分": {"attach": {"stop_target_rating": "{stop_target_rating}"}}
            },
        },
        "多人_目标里程碑": {
            "type": "input",
            "label": "目标系列赛里程碑分",
            "inputs": [
                {
                    "name": "stop_target_milestone",
                    "label": "里程碑分下限",
                    "default": "30000",
                    "pipeline_type": "int",
                    "verify": r"^[1-9]\d{1,5}$",
                    "pattern_msg": "请输入 10~999999 的里程碑整数",
                }
            ],
            "pipeline_override": {
                "多人_配置_目标里程碑": {"attach": {"stop_target_milestone": "{stop_target_milestone}"}}
            },
        },
        "多人_目标排名": {
            "type": "input",
            "label": "目标排行榜名次",
            "description": "例如填 500，进入前 500 名即停。",
            "inputs": [
                {
                    "name": "stop_target_rank",
                    "label": "排行榜名次上限",
                    "default": "500",
                    "pipeline_type": "int",
                    "verify": r"^[1-9]\d{0,5}$",
                    "pattern_msg": "请输入 1~999999 的正整数排名",
                }
            ],
            "pipeline_override": {
                "多人_配置_目标排名": {"attach": {"stop_target_rank": "{stop_target_rank}"}}
            },
        },
        "多人_换车方式": {
            "type": "select", "label": "换车方式", "default_case": smart,
            "cases": [
                change_case(smart, "smart", quick_tip),
                change_case("跑空再换（按车单）", "drain",
                            "按车单顺序，尽量用完一辆再换下一辆。每车两格油时，A → A → B → B → C → C。"),
                change_case("每局轮换（按车单）", "rotate",
                            "每跑完一局就换下一辆。每车两格油时，A → B → C → A → B → C。"),
                {**change_case("更多方式（进阶）", "advanced", "可跟随网页车单设置，也可每局从头重选。"),
                 "option": ["多人_进阶换车方式"]},
            ],
        },
        "多人_进阶换车方式": {
            "type": "select", "label": "进阶换车方式", "default_case": follow,
            "cases": [
                change_case(follow, "inherit", "使用「我的车单」网页保存的换车方式。未设置时每局从头重选。", "进阶换车方式"),
                change_case(restart, "auto", restart_tip, "进阶换车方式"),
            ],
        },
        "多人_倒序换车方式": {
            "type": "select", "label": "换车方式", "default_case": smart,
            "description": "性能分倒序不使用车单。",
            "cases": [
                change_case(smart, "smart", "挂机推荐。优先接着开当前页仍有油的上一辆车，减少翻页。", "倒序换车方式"),
                change_case(restart, "auto", restart_tip, "倒序换车方式"),
            ],
        },
        "多人_选车方案": {
            "type": "select",
            "label": "选车方案",
            "description": "默认使用内置车单。自定义请打开 MA9-我的车单.html，点「读取 MA9」，编辑后点「写入 MA9」。",
            "default_case": "智能优先选车",
            "cases": [
                {
                    "name": "智能优先选车",
                    "option": ["多人_换车方式"],
                    "pipeline_override": {
                        "多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "smart_priority"}}
                    },
                },
                {
                    "name": "性能分倒序",
                    "option": ["多人_倒序换车方式"],
                    "pipeline_override": {
                        "多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "rating_reverse"}}
                    },
                },
                {
                    "name": "跨页按车单查找",
                    "option": ["多人_换车方式"],
                    "description": "按车单顺序搜索同段最多 8 页，重新定位后复核。跳过性能分不足和无油的车辆，不使用车单外车辆。找不到时按跨段设置处理。",
                    "pipeline_override": {
                        "多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "ordered_list"}}
                    },
                },
                {
                    "name": "自定义优先车",
                    "option": ["多人_自定义车单", "多人_换车方式"],
                    "pipeline_override": {
                        "多人_配置_选车方案": {"attach": {"change_form": True, "car_selection_mode": "custom_inline"}}
                    },
                },
            ],
        },
        "多人_自定义车单": {
            "type": "input",
            "label": "自定义优先车单",
            "description": "英文车名关键词用逗号隔开，无油时用内置车单和性能分倒序。",
            "inputs": [
                {
                    "name": "custom_priority_cars",
                    "label": "优先车型（逗号分隔）",
                    "default": "",
                    "pipeline_type": "string",
                    "verify": r"^\S(?:.*\S)?$",
                    "pattern_msg": "请填写至少一个车型关键词（如 REVUELTO, PANTHER）",
                }
            ],
            "pipeline_override": {
                "多人_配置_自定义车单": {
                    "attach": {"custom_priority_cars": "{custom_priority_cars}"}
                }
            },
        },
        "多人_赛道策略": {
            "type": "select",
            "label": "赛道跑法策略",
            "default_case": "261 图全量策略",
            "cases": [
                {
                    "name": "261 图全量策略",
                    "pipeline_override": {
                        "多人_配置_赛道策略": {
                            "attach": {
                                "use_track_strategy": True,
                                "strategy_source": "all_261",
                                "allowed_statuses": ["scouted", "verified_live"],
                            }
                        }
                    },
                },
                {
                    "name": "仅实机认证策略",
                    "pipeline_override": {
                        "多人_配置_赛道策略": {
                            "attach": {
                                "use_track_strategy": True,
                                "strategy_source": "all_261",
                                "allowed_statuses": ["verified_live"],
                            }
                        }
                    },
                },
                {
                    "name": "纯视觉氮气兜底", "label": "仅通用智能驾驶",
                    "pipeline_override": {
                        "多人_配置_赛道策略": {
                            "attach": {"use_track_strategy": False, "strategy_source": "all_261",
                                       "allowed_statuses": ["scouted", "verified_live"]}
                        }
                    },
                },
            ],
        },
        "多人_动态奖励": {
            "type": "select",
            "label": "动态奖励选卡",
            "description": _REWARD_HELP,
            "default_case": "避红币最左卡",
            "cases": [
                {
                    "name": "避红币最左卡", "label": "非红币最左 · 全红取最高",
                    "pipeline_override": {
                        "多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "avoid_red_trade"}}
                    },
                },
                {
                    "name": "按车型名优先",
                    "option": ["多人_动态奖励车名"],
                    "pipeline_override": {
                        "多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "by_car_name"}}
                    },
                },
                {
                    "name": "固定最左侧",
                    "pipeline_override": {
                        "多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "leftmost"}}
                    },
                },
                {
                    "name": "指定卡位(1~5)",
                    "option": ["多人_动态奖励卡位"],
                    "pipeline_override": {
                        "多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "fixed_slot"}}
                    },
                },
                {
                    "name": "按车辆昵称", "option": list(_REWARD_FIELDS),
                    "pipeline_override": {"多人_配置_动态奖励": {"attach": {"dynamic_reward_mode": "catalog"}}},
                },
            ],
        },
        "多人_动态奖励车名": {
            "type": "input",
            "label": "优先领奖车型名",
            "description": "英文车名关键词用逗号隔开，按顺序匹配。"+_REWARD_HELP,
            "inputs": [
                {
                    "name": "dynamic_reward_cars",
                    "label": "目标车型（逗号分隔）",
                    "default": "",
                    "pipeline_type": "string",
                    "verify": r"^\S(?:.*\S)?$",
                    "pattern_msg": "请填写至少一个车型关键词（如 GR SUPRA 2023, MC12）",
                }
            ],
            "pipeline_override": {
                "多人_配置_动态奖励车名": {
                    "attach": {"dynamic_reward_cars": "{dynamic_reward_cars}"}
                }
            },
        },
        "多人_动态奖励卡位": {
            "type": "select",
            "label": "指定动态奖励卡位",
            "description": "卡位不足时选最右边一张。",
            "default_case": "第 1 张（最左）",
            "cases": [
                {
                    "name": f"第 {idx} 张" + ("（最左）" if idx == 1 else ("（最右）" if idx == 5 else "")),
                    "pipeline_override": {
                        "多人_配置_动态奖励卡位": {"attach": {"dynamic_reward_slot": idx}}
                    },
                }
                for idx in range(1, 6)
            ],
        },
        "多人_高级设置": {
            "type": "switch",
            "label": "展开高级设置",
            "default_case": "No",
            "cases": [
                {"name": "No", "label": "收起（使用推荐默认值）",
                 "pipeline_override": {"多人_配置_高级设置": {"attach": {"advanced_enabled": False}}}},
                {
                    "name": "Yes",
                    "label": "展开高级选项",
                    "pipeline_override": {"多人_配置_高级设置": {"attach": {"advanced_enabled": True}}},
                    "option": [
                        "多人_段位锁定",
                        "多人_同屏快选",
                        "多人_低段位兜底",
                        "多人_低分兜底",
                        "多人_仅拥有筛选",
                        "多人_自动TD",
                        "多人_空中防误触",
                        "多人_视觉智能兜底",
                        "多人_异常自愈上限",
                        "多人_跑图磁带",
                    ],
                },
            ],
        },
        "多人_段位锁定": {
            "type": "select",
            "label": "段位识别方式",
            "description": "默认自动识别，需要固定刷低段位时再锁定。",
            "default_case": "自动识别(全9段)",
            "cases": [
                {
                    "name": "自动识别(全9段)",
                    "pipeline_override": {"多人_配置_段位锁定": {"attach": {"player_league": ""}}},
                },
                *[
                    {
                        "name": f"锁定：{lg}",
                        "pipeline_override": {"多人_配置_段位锁定": {"attach": {"player_league": lg}}},
                    }
                    for lg in leagues
                ],
            ],
        },
        "多人_同屏快选": _switch_opt(
            "同屏 0 滑快速复用",
            "优先在当前屏幕按车单和性能分选车。",
            "多人_配置_同屏快选",
            "zero_swipe_fast_reuse",
            default_yes=True,
        ),
        "多人_低分兜底": _switch_opt(
            "缺车时放宽性能分",
            "没有性能分超过满改分 90% 的可用车时放宽要求，跨页指定车单除外。",
            "多人_配置_低分兜底", "allow_rank_fallback"),
        "多人_低段位兜底": _switch_opt(
            "允许跨低段位兜底选车",
            "当前段位无油时，继续向低段位选车。",
            "多人_配置_低段位兜底",
            "allow_lower_league_fallback",
            default_yes=True,
        ),
        "多人_仅拥有筛选": _switch_opt(
            "自动开启「仅拥有」筛选",
            None,
            "多人_配置_仅拥有筛选",
            "ensure_owned_filter",
            default_yes=True,
        ),
        "多人_自动TD": _switch_opt(
            "自动驾驶",
            None,
            "多人_配置_自动TD",
            "auto_enable_td",
            default_yes=True,
        ),
        "多人_空中防误触": _switch_opt(
            "空中/跳跃防误触守卫",
            None,
            "多人_配置_空中防误触",
            "enable_aerial_guard",
            default_yes=True,
        ),
        "多人_视觉智能兜底": _switch_opt(
            "通用智能驾驶",
            "没有赛道策略时，按弯道和氮气条控制喷氮与漂移。",
            "多人_配置_视觉智能兜底",
            "smart_drive_fallback",
            default_yes=True,
        ),
        "多人_异常自愈上限": {
            "type": "select",
            "label": "异常重试上限",
            "description": "账号冲突或蓝币消费弹窗不重试。",
            "default_case": "3 次（推荐）",
            "cases": [
                {
                    "name": "3 次（推荐）",
                    "pipeline_override": {"多人_配置_异常自愈上限": {"attach": {"max_consecutive_errors": 3}}},
                },
                {
                    "name": "0 次（遇错即停）",
                    "pipeline_override": {"多人_配置_异常自愈上限": {"attach": {"max_consecutive_errors": 0}}},
                },
                {
                    "name": "1 次",
                    "pipeline_override": {"多人_配置_异常自愈上限": {"attach": {"max_consecutive_errors": 1}}},
                },
                {
                    "name": "5 次",
                    "pipeline_override": {"多人_配置_异常自愈上限": {"attach": {"max_consecutive_errors": 5}}},
                },
                {
                    "name": "10 次（长挂容错）",
                    "pipeline_override": {"多人_配置_异常自愈上限": {"attach": {"max_consecutive_errors": 10}}},
                },
            ],
        },
        "多人_跑图磁带": {
            "type": "select",
            "label": "跑图磁带(v2)",
            "description": (
                "默认只保存在本机。记录车辆性能、识别到的赛道、用时、进度和控制动作。"
            ),
            "default_case": "仅本地记录",
            "cases": [
                {
                    "name": "仅本地记录",
                    "pipeline_override": {
                        "多人_配置_跑图磁带": {
                            "attach": {
                                "record_race_tape": True,
                                "upload_race_tape_enabled": False,
                            }
                        }
                    },
                },
                {
                    "name": "关闭记录",
                    "pipeline_override": {
                        "多人_配置_跑图磁带": {
                            "attach": {
                                "record_race_tape": False,
                                "upload_race_tape_enabled": False,
                            }
                        }
                    },
                },
                {
                    "name": "本地+HTTPS上传",
                    "option": ["多人_磁带上传地址"],
                    "pipeline_override": {
                        "多人_配置_跑图磁带": {
                            "attach": {
                                "record_race_tape": True,
                                "upload_race_tape_enabled": True,
                            }
                        }
                    },
                },
            ],
        },
        "多人_磁带上传地址": {
            "type": "input",
            "label": "自定义上传接口（HTTPS）",
            "description": "使用 HTTPS，HTTP 仅限本机。后台队列最多 8 条，上传失败不影响本地记录。",
            "inputs": [
                {
                    "name": "upload_race_tape_url",
                    "label": "上传接口 URL",
                    "default": "",
                    "pipeline_type": "string",
                    "verify": r"^https://\S+$",
                    "pattern_msg": "请填写合法的 https:// 接口地址",
                }
            ],
            "pipeline_override": {
                "多人_配置_磁带上传地址": {
                    "attach": {"upload_race_tape_url": "{upload_race_tape_url}"}
                }
            },
        },
    }


def _series_options(name: str, limit: int) -> dict:
    modes = [("仅选车预演", "preview"),
             (f"刷满即停（{limit} 分）", "milestone"), ("持续运行", "continuous"),
             ("持续运行（挂机容错）", "idle"), (f"刷满即停（挂机容错，{limit} 分）", "idle_limit")]
    return {
        f"{name}_运行方式": {
            "type": "select", "label": f"{name} · 运行", "default_case": modes[1][0],
            "description": "挂机容错缺车时依次等 5、15、30 分钟复查。",
            "cases": [{"name": label, **({"label": f"{limit} 分即停（容错）"} if mode == "idle_limit" else {}), "pipeline_override": {
                f"{name}_配置_运行": {"attach": {"mode": mode}}}} for label, mode in modes],
        },
        f"{name}_选车": {
            "type": "select", "label": "没有推荐车时", "default_case": "改选可用车中性能最高的",
            "description": "优先选性能分超过满改 90% 的车。只用有油且可开赛的车辆，不解锁、不升星。",
            "cases": [{"name": label, "label": "选可用车中分最高的" if weak else label, "pipeline_override": {
                f"{name}_配置_选车": {"attach": {"allow_weak": weak}}}}
                      for label, weak in (("停止并提示", False), ("改选可用车中性能最高的", True))],
        },
    }


AVAILABLE_TICKETS_MODE = "用现有票实战（不补票）"


def _daily_event_options() -> dict:
    """Show only options relevant to the selected task. No entry requires typing by default."""
    options = {}

    def setting(node, **fields):
        return {"pipeline_override": {"每日" + node: {"attach": fields}}}

    for title, kind, counts in (("杯赛", "cup", (1, 5, 10, 25)), ("寻车", "hunt", (1, 3, 5, 10))):
        cup = kind == "cup"
        scope = "杯赛级别" if cup else "寻车目标"
        race_options = [scope, title+"场数"]
        if cup:
            race_options.extend(["杯赛补试", "杯赛旧奖励"])
        race_options.append(title+"补票")

        def mode(name, value, children, action=kind):
            return {"name": name, **({"option": children} if children else {}),
                    "pipeline_override": {f"每日{title}_入口": {
                        "custom_action_param": {"kind": action, "rounds": value}}}}

        modes = [mode("预演（不发车）", 0, [scope]), mode("实战", "configured", race_options)]
        if cup:
            modes.append(mode("只领已结束的每日排名奖励", 0, [], "claim"))
        # Append only. MFA may have saved an earlier selection by index.
        modes.append(mode(AVAILABLE_TICKETS_MODE, "available", []))
        options[title+"模式"] = {
            "type": "select", "label": title+" · 运行方式", "default_case": modes[0]["name"],
            "description": ("用现有票时含补试最多 25 场。选「实战」可另设场数和补票。"
                            if cup else "用现有票时最多跑 10 场。选「实战」可另设场数和补票。"),
            "cases": modes}
        cap = counts[-1]
        options[title+"场数"] = {
            "type": "select", "label": "场数上限", "default_case": "1 场",
            "description": ("所有级别和补试共用。"
                            if cup else "活动换车或余油不足时停止。"),
            "cases": [{"name": f"{n} 场", **setting(title+"_局数", rounds=n)} for n in counts] +
                     [{"name": "自定义场数", "option": [title+"自定义场数"],
                       **setting(title+"_局数", rounds="custom")}]}
        options[title+"自定义场数"] = {
            "type": "input", "label": "自定义场数",
            "inputs": [{"name": "rounds", "label": f"最多场数（1 至 {cap}）", "default": "1",
                        "pipeline_type": "int", "verify": r"^([1-9]|1[0-9]|2[0-5])$" if cup else r"^([1-9]|10)$",
                        "pattern_msg": f"请输入 1 至 {cap} 的整数"}],
            **setting(title+"_自定义局数", rounds="{rounds}")}
        options[title+"补票"] = {
            "type": "select", "label": "活动票不足时", "default_case": "不足即停",
            "description": "每张 5 蓝币，最多补满一次，不买油。",
            "cases": [{"name": label, **setting(title+"_补票", refill=enabled)}
                      for label, enabled in (("不足即停", False), ("缺票时补满一次（最多 50 蓝币）", True))]}
    hunt_supply = options["寻车补票"]
    hunt_supply["label"] = "票或油不足时"
    hunt_supply["description"] = (
        "等待会延后后续任务。补票每张 5 蓝币，最多补满一次，不买油。")
    for case in hunt_supply["cases"]:
        case["pipeline_override"]["每日寻车_补票"]["attach"]["wait_recovery"] = False
    hunt_supply["cases"].append({"name": "等自然恢复再查（最多 60 分钟）",
                                 **setting("寻车_补票", refill=False, wait_recovery=True)})

    options["杯赛级别"] = {
        "type": "select", "label": "赛事范围", "default_case": "按 D、C、B、A、S 顺序",
        "description": "预演找到第一辆可用车就停。",
        "cases": [{"name": f"{grade} 级杯" if grade != "cups" else "按 D、C、B、A、S 顺序",
                   **setting("杯赛_范围", grade=grade)} for grade in ("cups", *"DCBAS")]}
    options["杯赛补试"] = {
        "type": "select", "label": "未获胜时", "default_case": "惜败或赢过，再试一次",
        "description": "本期该车赢过或距第一名不超过 1.5 秒时，先跑完本级其他车，再用余票补试。每车最多补试一次。",
        "cases": [{"name": label, **setting("杯赛_补试", retry_close=value)}
                  for label, value in (("惜败或赢过，再试一次", True), ("本轮跳过该车", False))]}
    options["杯赛旧奖励"] = {
        "type": "select", "label": "已结束的每日排名奖励", "default_case": "保留",
        "description": "先领已结束的每日排名奖励，再跑本期赛事。",
        "cases": [{"name": label, **setting("杯赛_旧奖励", claim_old=enabled)}
                  for label, enabled in (("保留", False), ("实战前先领", True))]}
    options["寻车目标"] = {
        "type": "select", "label": "目标车辆", "default_case": "自动识别当期车型",
        "description": "指定车型后，活动换车就停。",
        "cases": [{"name": "自动识别当期车型", **setting("寻车_目标", pin=False)},
                  {"name": "只跑指定车型", "option": ["寻车指定车型"], **setting("寻车_目标", pin=True)}]}
    options["寻车指定车型"] = {
        "type": "input", "label": "指定车型",
        "inputs": [{"name": "model", "label": "完整英文车名（含品牌）", "default": "",
                    "pipeline_type": "string", "verify": r"^\S.{1,94}\S$",
                    "pattern_msg": "请填写完整车名，例如 Nissan GTR-50 Italdesign"}],
        **setting("寻车_指定车型", model="{model}")}
    return options


def build_options() -> dict:
    account_input = {
        "name": "account_label",
        "label": "账号标签",
        "default": "",
        "pipeline_type": "string",
        "verify": r"^\S(?:.*\S)?$",
        "pattern_msg": "请填写账号标签",
    }
    source_root_input = {
        "name": "source_root",
        "label": "来源包目录（MA9 目录）",
        "default": "",
        "pipeline_type": "string",
        "verify": r"^\S(?:.*\S)?$",
        "pattern_msg": "请选择原扫描所属 MA9 包目录",
    }
    scan_id_input = {
        "name": "scan_id",
        "label": "扫描编号（32位小写十六进制）",
        "default": "",
        "pipeline_type": "string",
        "verify": r"^[0-9a-f]{32}$",
        "pattern_msg": "请填写日志中的32位扫描编号，不能填序号1",
    }

    options: dict = _build_mp_universal_options()
    options["刷满之后"] = {
        "type": "select", "label": "刷满之后", "default_case": "结束任务",
        "cases": [{"name": "结束任务", "pipeline_override": {
                       "多人_全部刷满入口": {"custom_action_param": {"mode": "all_milestones"}}}},
                  {"name": "循环车辆战利品", "pipeline_override": {
                       "多人_全部刷满入口": {"custom_action_param": {"mode": "all_then_loot"}}}}]}
    options.update(_daily_event_options())
    options["特赛模式"] = {
        "type":"select", "label":"特赛 · 票券预算", "default_case":"预演（不发车）",
        "description":"最多跑 120 场。缺票且有油时才按预算补票，不买油。",
        "cases": [
            {"name": title, **({"label": label} if label else {}),
             "pipeline_override": {"赛季_N74入口": {"custom_action_param": {"plan": key}}}}
            for key, title, label in (
                ("preview", "预演（不发车）", None),
                ("available", "自动推进 · 现有票", None),
                ("wait", "现有票 · 可等自然回油（累计 60 分钟）", "现有票 · 等回油最多 60 分钟"),
                ("once", "自动推进 · 最多补满1次（≤50蓝币）", "最多补满 1 次（≤50 蓝币）"),
                ("five", "自动推进 · 最多补满5次（≤250蓝币）", "最多补满 5 次（≤250 蓝币）"),
            )
        ],
    }
    options["特殊赛事模式"] = {
        "type": "select", "label": "特殊赛事 · 票券预算", "default_case": "预演（不发车）",
        "description": "最多跑 120 场。缺票且有油时才按预算补票，不买油。",
        "cases": [
            {"name": title, **({"label": label} if label else {}),
             "pipeline_override": {"赛季_特殊赛事入口": {"custom_action_param": {"kind": "special", "plan": key}}}}
            for key, title, label in (
                ("preview", "预演（不发车）", None),
                ("available", "自动推进 · 现有票", None),
                ("wait", "现有票 · 可等自然回油（累计 60 分钟）", "现有票 · 等回油最多 60 分钟"),
                ("once", "自动推进 · 最多补满1次（≤50蓝币）", "最多补满 1 次（≤50 蓝币）"),
                ("five", "自动推进 · 最多补满5次（≤250蓝币）", "最多补满 5 次（≤250 蓝币）"),
            )
        ],
    }
    options["特殊赛事目标"] = {
        "type": "select", "label": "目标车辆", "default_case": "自动识别当期车型",
        "description": "指定车型后，活动换车就停。",
        "cases": [
            {"name": "自动识别当期车型", "pipeline_override": {"赛季_特殊赛事_目标": {"attach": {"pin": False}}}},
            {"name": "只跑指定车型", "option": ["特殊赛事指定车型"],
             "pipeline_override": {"赛季_特殊赛事_目标": {"attach": {"pin": True}}}},
        ],
    }
    options["特殊赛事指定车型"] = {
        "type": "input", "label": "指定车型",
        "inputs": [{"name": "model", "label": "完整英文车名（含品牌）", "default": "",
                    "pipeline_type": "string", "verify": r"^\S.{1,94}\S$",
                    "pattern_msg": "请填写完整车名，例如 Nissan Skyline GT-R R34"}],
        "pipeline_override": {"赛季_特殊赛事_指定车型": {"attach": {"model": "{model}"}}},
    }
    options["特殊赛事阶段"] = {
        "type": "select", "label": "阶段范围", "default_case": "自动推进（默认）",
        "description": "默认按已解锁阶段推进和回补，跳过未开放阶段。",
        "cases": [
            {"name": "自动推进（默认）", "pipeline_override": {"赛季_特殊赛事_阶段": {"attach": {"pin_stage": False}}}},
            {"name": "只跑指定阶段", "option": ["特殊赛事指定阶段"],
             "pipeline_override": {"赛季_特殊赛事_阶段": {"attach": {"pin_stage": True}}}},
        ],
    }
    options["特殊赛事指定阶段"] = {
        "type": "input", "label": "指定阶段",
        "inputs": [{"name": "stage", "label": "阶段序号（1 至 25）", "default": "1",
                    "pipeline_type": "int", "verify": r"^([1-9]|1[0-9]|2[0-5])$",
                    "pattern_msg": "请输入 1 至 25 的整数"}],
        "pipeline_override": {"赛季_特殊赛事_指定阶段": {"attach": {"stage": "{stage}"}}},
    }
    options["周末爆冲模式"] = {
        "type": "select", "label": "爆冲 · 运行方式", "default_case": "预演（不发车）",
        "description": "用现有票时最多跑 15 场。选「实战」可另设场数和补票。",
        "cases": [
            {"name": "预演（不发车）", "option": ["周末爆冲目标"],
             "pipeline_override": {"赛季_周末爆冲入口": {"custom_action_param": {"kind": "rampage", "rounds": 0}}}},
            {"name": "实战", "option": ["周末爆冲目标", "周末爆冲场数", "周末爆冲补票"],
             "pipeline_override": {"赛季_周末爆冲入口": {"custom_action_param": {"kind": "rampage", "rounds": "configured"}}}},
            {"name": AVAILABLE_TICKETS_MODE,
             "pipeline_override": {"赛季_周末爆冲入口": {"custom_action_param": {"kind": "rampage", "rounds": "available"}}}},
        ],
    }
    options["周末爆冲目标"] = {
        "type": "select", "label": "目标车辆", "default_case": "自动识别当期车型",
        "description": "指定车型后，活动换车就停。",
        "cases": [
            {"name": "自动识别当期车型", "pipeline_override": {"赛季_周末爆冲_目标": {"attach": {"pin": False}}}},
            {"name": "只跑指定车型", "option": ["周末爆冲指定车型"],
             "pipeline_override": {"赛季_周末爆冲_目标": {"attach": {"pin": True}}}},
        ],
    }
    options["周末爆冲指定车型"] = {
        "type": "input", "label": "指定车型",
        "inputs": [{"name": "model", "label": "完整英文车名（含品牌）", "default": "",
                    "pipeline_type": "string", "verify": r"^\S.{1,94}\S$",
                    "pattern_msg": "请填写完整车名，例如 Mazda RX-7 Spirit R"}],
        "pipeline_override": {"赛季_周末爆冲_指定车型": {"attach": {"model": "{model}"}}},
    }
    options["周末爆冲场数"] = {
        "type": "select", "label": "场数上限", "default_case": "1 场",
        "description": "活动换车或余油不足时停止。",
        "cases": [
            {"name": f"{n} 场", "pipeline_override": {"赛季_周末爆冲_局数": {"attach": {"rounds": n}}}}
            for n in (1, 3, 5, 15, 30)
        ] + [
            {"name": "自定义场数", "option": ["周末爆冲自定义场数"],
             "pipeline_override": {"赛季_周末爆冲_局数": {"attach": {"rounds": "custom"}}}}
        ],
    }
    options["周末爆冲自定义场数"] = {
        "type": "input", "label": "自定义场数",
        "inputs": [{"name": "rounds", "label": "最多场数（1 至 30）", "default": "1",
                    "pipeline_type": "int", "verify": r"^([1-9]|[12][0-9]|30)$",
                    "pattern_msg": "请输入 1 至 30 的整数"}],
        "pipeline_override": {"赛季_周末爆冲_自定义局数": {"attach": {"rounds": "{rounds}"}}},
    }
    options["周末爆冲补票"] = {
        "type": "select", "label": "活动票不足时", "default_case": "不足即停",
        "description": "每张 5 蓝币，最多补满一次，不买油。",
        "cases": [
            {"name": label, "pipeline_override": {"赛季_周末爆冲_补票": {"attach": {"refill": enabled}}}}
            for label, enabled in (("不足即停", False), ("缺票时补满一次（最多 50 蓝币）", True))
        ],
    }
    options["条件赛事模式"] = {
        "type": "select", "label": "条件赛 · 运行方式", "default_case": "预演（不发车）",
        "description": "自动跳过充值、杯赛、寻车和纯排行榜活动。",
        "cases": [
            {"name": "预演（不发车）", "option": ["条件赛事目标"],
             "pipeline_override": {"每日条件_入口": {"custom_action_param": {"rounds": 0}}}},
            {"name": "实战", "option": ["条件赛事目标", "条件赛事场数", "条件赛事补票"],
             "pipeline_override": {"每日条件_入口": {"custom_action_param": {"rounds": "configured"}}}},
            {"name": AVAILABLE_TICKETS_MODE,
             "pipeline_override": {"每日条件_入口": {"custom_action_param": {"rounds": "available"}}}},
        ],
    }
    options["条件赛事目标"] = {
        "type": "select", "label": "目标活动", "default_case": "自动识别当期活动",
        "description": "默认按列表顺序刷可推进的条件奖励活动。",
        "cases": [
            {"name": "自动识别当期活动", "pipeline_override": {"每日条件_目标": {"attach": {"pin": False}}}},
            {"name": "只跑指定活动", "option": ["条件赛事关键词"],
             "pipeline_override": {"每日条件_目标": {"attach": {"pin": True}}}},
        ],
    }
    options["条件赛事关键词"] = {
        "type": "input", "label": "活动名称",
        "inputs": [{"name": "keyword", "label": "活动标题关键词", "default": "",
                    "pipeline_type": "string", "verify": r"^\S.{0,30}\S$",
                    "pattern_msg": "请填写活动名称关键词，例如 冬至庆典"}],
        "pipeline_override": {"每日条件_关键词": {"attach": {"keyword": "{keyword}"}}},
    }
    options["条件赛事场数"] = {
        "type": "select", "label": "场数上限", "default_case": "5 场",
        "description": "已解锁条件完成或可用车缺油时停止。",
        "cases": [
            {"name": f"{n} 场", "pipeline_override": {"每日条件_局数": {"attach": {"rounds": n}}}}
            for n in (1, 5, 10, 20, 60)
        ],
    }
    options["条件赛事补票"] = {
        "type": "select", "label": "活动票不足时", "default_case": "不足即停",
        "description": "每张 5 蓝币，最多补满一次，不买油。",
        "cases": [
            {"name": label, "pipeline_override": {"每日条件_补票": {"attach": {"refill": enabled}}}}
            for label, enabled in (("不足即停", False), ("缺票时补满一次（最多 50 蓝币）", True))
        ],
    }
    options["狂飙寻宝模式"] = {
        "type": "select", "label": "寻宝 · 运行方式", "default_case": "每日投满 3 币",
        "description": "只用现有普通随机币，不点跳过与获取。",
        "cases": [
            {"name": "每日投满 3 币",
             "pipeline_override": {"赛季_狂飙寻宝入口": {"custom_action_param": {"mode": "run"}}}},
            {"name": "只读巡检，不投币",
             "pipeline_override": {"赛季_狂飙寻宝入口": {"custom_action_param": {"mode": "inspect"}}}},
        ],
    }
    options["免费福利模式"] = {
        "type": "select", "label": "福利 · 运行方式", "default_case": "自动领取免费项",
        "description": "不含车手联会，无俱乐部自动跳过，升星自动截图。",
        "cases": [
            {"name": "自动领取免费项",
             "pipeline_override": {"通用_免费福利入口": {"custom_action_param": {"mode": "claim"}}}},
            {"name": "只读巡检，不领取",
             "pipeline_override": {"通用_免费福利入口": {"custom_action_param": {"mode": "inspect"}}}},
        ],
    }
    options["日常收尾内容"] = {
        "type": "select", "label": "收尾内容", "default_case": "寻宝投币 + 免费福利",
        "cases": [
            {"name": "寻宝投币 + 免费福利",
             "pipeline_override": {"日常_配置_串联": {"attach": {"run_treasure": True, "run_free_rewards": True, "send_digest": True}}}},
            {"name": "仅免费福利",
             "pipeline_override": {"日常_配置_串联": {"attach": {"run_treasure": False, "run_free_rewards": True, "send_digest": True}}}},
            {"name": "仅寻宝投币",
             "pipeline_override": {"日常_配置_串联": {"attach": {"run_treasure": True, "run_free_rewards": False, "send_digest": True}}}},
        ],
    }
    options["挂机推送"] = {
        "type": "select", "label": "挂机推送", "default_case": "关闭",
        "description": "通过本机 Webhook 发送运行简报与异常提醒，默认关闭。",
        "cases": [
            {"name": "关闭", "pipeline_override": {"通用_配置_挂机推送": {"attach": {"enabled": False}}}},
            {"name": "开启", "option": ["推送地址", "简报间隔"],
             "pipeline_override": {"通用_配置_挂机推送": {"attach": {"enabled": True}}}},
        ],
    }
    options["推送地址"] = {
        "type": "input", "label": "推送地址",
        "inputs": [{"name": "webhook_url", "label": "Webhook 地址（HTTPS）", "default": "",
                    "pipeline_type": "string", "verify": r"^https://\S+$",
                    "pattern_msg": "请填写 https:// 开头的 Webhook 地址"}],
        "pipeline_override": {"通用_配置_推送地址": {"attach": {"url": "{webhook_url}"}}},
    }
    options["简报间隔"] = {
        "type": "select", "label": "简报间隔", "default_case": "每 30 分钟",
        "cases": [
            {"name": label, "pipeline_override": {"通用_配置_挂机推送": {"attach": {"interval_minutes": mins}}}}
            for label, mins in (("每 30 分钟", 30), ("每 60 分钟", 60), ("仅收尾与异常时", 0))
        ],
    }
    options["战利品模式"] = {
        "type": "select", "label": "运行方式", "default_case": "持续运行",
        "cases": [{"name": label, "pipeline_override": {
            "每日车辆战利品_入口": {"custom_action_param": {"rounds": n}}}}
                  for label, n in (("预演（不发车）", 0), ("持续运行", -1), ("10 局", 10))]}
    options["三项轮转模式"] = {
        "type": "select",
        "label": "轮转方式",
        "default_case": "预演（不发车）",
        "description": "全三项默认顺序为多人上 1 → 多人中 1 → 0 票战利品 2。预演只核对，不发车。满 10 局按结算总数停机，不预留第 11 局。",
        "cases": [
            {
                "name": label,
                **({"option": list(_REWARD_FIELDS)} if kind != "check" else {}),
                "pipeline_override": {
                    "三项轮转_配置_模式": {"attach": {"kind": kind, "target_races": target_races}}
                },
            }
            for label, kind, target_races in (
                ("预演（不发车）", "check", None),
                ("常规一轮", "once", None),
                ("满 10 局停", "regular", 10),
                ("常规 2 小时", "regular", None),
                ("常规 8 小时", "night", None),
            )
        ],
    }
    options["三项轮转范围"] = {
        "type": "select", "label": "轮转范围", "default_case": "全三项",
        "description": "跳过多人上时，满 10 局和常规 2 小时优先跑多人中。确认缺油或无合适车，先跑 2 局战利品再检查。满分或掉分保护后只跑战利品。指定跳项不能解锁八小时。",
        "cases": [
            {"name": label, "pipeline_override": {"三项轮转_配置_范围": {"attach": {"scope": scope}}}}
            for label, scope in (("全三项", "all"), ("跳过多人上", "skip_classic"),
                                 ("跳过多人中", "skip_trial"), ("仅战利品", "loot_only"))
        ],
    }
    options["三项轮转顶号"] = {
        "type": "select",
        "label": "顶号处理",
        "default_case": "等 30 分钟",
        "description": "默认等 30 分钟后复核账号状态，整轮最多重连一次。选择不顶时立即停机。",
        "cases": [
            {
                "name": label,
                **({"label": "不顶"} if policy == "stop" else {}),
                "pipeline_override": {"三项轮转_配置_顶号": {"attach": {"policy": policy}}},
            }
            for label, policy in (("不顶（默认）", "stop"), ("等 30 分钟", "30m"), ("等 60 分钟", "60m"))
        ],
    }
    options["战利品开始条件"] = {
        "type": "select", "label": "开始条件", "default_case": "直接开始（默认）",
        "description": "先检查当前开放的多人赛事，全部刷满才刷金币。未开放或已结束的赛事不计。",
        "cases": [{"name": label, "pipeline_override": {
            "每日车辆战利品_开始条件": {"attach": {"require_milestones": enabled}}}}
                  for label, enabled in (("直接开始（默认）", False), ("多人里程碑刷满后", True))]}
    options["战利品重启"] = {
        "type": "switch", "label": "找不到赛事时重启游戏", "default_case": "No",
        "description": "重新进入每日赛事仍找不到战利品时，仅重启当前游戏一次。",
        "cases": [{"name": value, "pipeline_override": {
            "每日车辆战利品_重启": {"attach": {"restart_missing": value == "Yes"}}}}
                  for value in ("No", "Yes")]}
    options.update({
        "用户车库扫描账号": {
            "type": "input",
            "label": "账号标签",
            "description": "多账号请分别设置标签，正常结束后会识别本次保存图并导出文件。",
            "inputs": [dict(account_input, default="我的车库")],
            "pipeline_override": {
                "用户车库_自动扫描识别并导出": {
                    "custom_action_param": {"account_label": "{account_label}"}
                }
            },
        },
        "用户车库扫描方式": {
            "type": "select", "label": "扫描方式", "default_case": "快速扫描（默认）",
            "description": "快速扫描只读车辆列表。深度扫描遇到星级被遮挡的车辆时，会尝试进入详情页补读，耗时更长。不会升级、升星或消费。",
            "cases": [{"name": label, "pipeline_override": {
                "用户车库_扫描方式": {"attach": {"deep_scan": enabled}}}}
                      for label, enabled in (("快速扫描（默认）", False), ("深度扫描", True))],
        },
        "用户车库处理方式": {
            "type": "select",
            "label": "处理方式",
            "description": "扫描已自动到尾但识别中断时，选续识别以复用本包缓存。采集中断只能处理部分保存图。",
            "default_case": "处理可靠保存图（部分车库）",
            "cases": [
                {"name": "处理可靠保存图（部分车库）", "option": ["来源_partial_saved_prefix"]},
                {"name": "自动到尾后续识别（无需重扫）", "option": ["来源_resume_automatic_tail"]},
                {"name": "正常结束且我已确认到尾", "option": ["来源_normal_confirmed"]},
            ],
        },
    })

    for mode, confirmed_end in (("partial_saved_prefix", False), ("resume_automatic_tail", False), ("normal_confirmed", True)):
        options[f"来源_{mode}"] = {
            "type": "select",
            "label": "扫描来源",
            "default_case": "本包扫描",
            "cases": [
                {"name": "本包扫描", "option": [f"记录_{mode}_current_package"]},
                {"name": "指定来源包（复用旧扫描）", "option": [f"记录_{mode}_specified_package"]},
            ],
        }
        for source_mode in ("current_package", "specified_package"):
            options[f"记录_{mode}_{source_mode}"] = {
                "type": "select",
                "label": "扫描记录",
                "default_case": "该账号最新扫描",
                "cases": [
                    {"name": "该账号最新扫描", "option": [f"参数_{mode}_{source_mode}_latest"]},
                    {"name": "指定扫描编号", "option": [f"参数_{mode}_{source_mode}_specified"]},
                ],
            }
            for selection in ("latest", "specified"):
                inputs = [account_input]
                param: dict = {
                    "account_label": "{account_label}",
                    "mode": mode,
                    "selection": selection,
                    "source_mode": source_mode,
                    "confirmed_end": confirmed_end,
                }
                if source_mode == "specified_package":
                    inputs.append(source_root_input)
                    param["source_root"] = "{source_root}"
                if selection == "specified":
                    inputs.append(scan_id_input)
                    param["scan_id"] = "{scan_id}"
                options[f"参数_{mode}_{source_mode}_{selection}"] = {
                    "type": "input",
                    "label": "要处理的车库",
                    "description": "填写原扫描使用的账号标签。最新扫描由程序定位，无需填写扫描编号。",
                    "inputs": inputs,
                    "pipeline_override": {
                        "用户车库_处理保存扫描并导出": {"custom_action_param": param}
                    },
                }

    options["用户车库累计来源"] = {
        "type": "select",
        "label": "已导出车库来源",
        "description": "只累计同账号已导出的可靠正项和原来源，不重新识别或扫描；账号标签是用户声明，累计不认证全库完整。",
        "default_case": "本包扫描",
        "cases": [
            {"name": "本包扫描", "option": ["累计记录_current_package"]},
            {"name": "指定来源包（复用旧扫描）", "option": ["累计记录_specified_package"]},
        ],
    }
    for source_mode in ("current_package", "specified_package"):
        options[f"累计记录_{source_mode}"] = {
            "type": "select",
            "label": "已导出扫描记录",
            "default_case": "该账号最新扫描",
            "cases": [
                {"name": "该账号最新扫描", "option": [f"累计参数_{source_mode}_latest"]},
                {"name": "指定扫描编号", "option": [f"累计参数_{source_mode}_specified"]},
            ],
        }
        for selection in ("latest", "specified"):
            inputs = [account_input]
            param = {
                "account_label": "{account_label}",
                "selection": selection,
                "source_mode": source_mode,
            }
            if source_mode == "specified_package":
                inputs.append(source_root_input)
                param["source_root"] = "{source_root}"
            if selection == "specified":
                inputs.append(scan_id_input)
                param["scan_id"] = "{scan_id}"
            options[f"累计参数_{source_mode}_{selection}"] = {
                "type": "input",
                "label": "要累计的已导出车库",
                "inputs": inputs,
                "pipeline_override": {
                    "用户车库_累计已导出车库": {"custom_action_param": param}
                },
            }

    # MaaFramework merges attach objects by field, including on the same
    # Resource. A disabled choice must explicitly undo the previous case.
    duel_defaults = dict(allow_start_race=False, prefer_revenge=True, prefer_sandbagger=True,
                         max_steps=40, defense_only=False, inspect_only=False, lineup_only=False,
                         pause_at_three=False, finish_at_three=False, hold_for_sunday=False)
    for label, cases in {
        "擂台运行": {"只读检查": {"mode": "observe_only"},
                     "下防（进组即停）": {"mode": "sandbag_daily", "allow_start_race": True,
                                             "defense_only": True, "max_steps": 40},
                     "仅查看对手（不挑战）": {"mode": "sandbag_daily", "inspect_only": True,
                                                "prefer_revenge": False, "prefer_sandbagger": False},
                     "实战（下防和进攻）": {"mode": "sandbag_daily", "allow_start_race": True,
                                            "prefer_revenge": False, "max_steps": 240},
                     "实战（三胜提前核验）": {"mode": "sandbag_daily", "allow_start_race": True,
                                              "prefer_revenge": False, "max_steps": 240, "pause_at_three": True},
                     "实战（三胜自动完成）": {"mode": "sandbag_daily", "allow_start_race": True,
                                              "prefer_revenge": False, "max_steps": 240, "finish_at_three": True},
                     "进攻配车后停": {"mode": "sandbag_daily", "lineup_only": True},
                     "卡擂台（周日进组）": {"mode": "qualifier_hold", "allow_start_race": True,
                                           "defense_only": True, "prefer_revenge": False, "hold_for_sunday": True}},
        "提交资格赛": {"不提交": {"allow_submit_qualification": False}, "完成后进组": {"allow_submit_qualification": True}},
        "顶号处理": {"停止任务": {"phone_minutes": 0}, **{
            f"{m}分钟后重连": {"phone_minutes": m} for m in (10, 30, 60)}},
        "定时下防": {"关闭": {"scheduled": False, "confirmed_only": False},
                     "按时执行": {"scheduled": True, "confirmed_only": False},
                     "到点只打明确下防（保票）": {"scheduled": True, "confirmed_only": True}},
        "下防小时": {f"{h:02d} 时": {"hour": h} for h in range(24)},
        "下防分钟": {f"{m:02d} 分": {"minute": m} for m in range(60)},
        "金币换对手": {"关闭": {"allow_coin_refresh": False, "refresh_per_attack": False, "daily_coin_refresh_limit": 5},
                      "每票最多刷新 5 次": {"allow_coin_refresh": True, "refresh_per_attack": True,
                                           "daily_coin_refresh_limit": 5}},
        "本轮购票": {"关闭": {"daily_blue_tickets": False},
                     "零票买1张，仅左侧蓝币（逐档核价），每日最多5张": {"daily_blue_tickets": True}},
    }.items():
        if label == "擂台运行":
            cases = {name: {**duel_defaults, **params} for name, params in cases.items()}
        options[label] = {"type": "select", "default_case": next(iter(cases)),
                          "cases": [{"name": name, "pipeline_override": {
                              "对决_配置_" + label: {"attach": params}}}
                              for name, params in cases.items()]}
    options["下防小时"]["default_case"] = "20 时"
    options["定时下防"]["label"] = "定时下防与进攻"
    options["定时下防"]["description"] = "按电脑时间执行一次。保票只打至少 3 辆 C 或 D 级车的对手，不刷新、不购票。"
    options["金币换对手"]["label"] = "金币刷新"
    options["金币换对手"]["description"] = "优先找下防，每次刷新最多花 20 万金币。"
    options["擂台运行"]["default_case"] = "实战（下防和进攻）"
    options["擂台进组时间"] = {
        "type": "input", "label": "进组时间（北京时间）",
        "description": "提前打完五场资格赛，保留成绩。周日按设定时间提交，进组后停止。不进攻、不刷新、不购票。停止任务会取消等待。",
        "inputs": [{"name": "hold_clock", "label": "进组时间（北京时间）",
                    "default": "23:44:00", "pipeline_type": "string",
                    "verify": r"^23:4[34]:[0-5][0-9]$",
                    "pattern_msg": "可设 23:43:00 至 23:44:59。错过提交时间不补点。"}],
        "pipeline_override": {"对决_配置_进组时间": {"attach": {"hold_clock": "{hold_clock}"}}},
    }
    for case in options["擂台运行"]["cases"]:
        hold = case["name"] == "卡擂台（周日进组）"
        if hold:
            case["option"] = ["擂台进组时间"]
        # A single running custom action can span the week. Reset the old
        # timeout explicitly on the same native Resource after a mode change.
        case["pipeline_override"]["对决_日常入口"] = {"timeout": 691200000 if hold else 108000000}
    options["顶号处理"]["label"] = "账号冲突"
    options["顶号处理"]["description"] = "等待后仍有账号冲突时重连一次，可能使手机掉线。"
    options["提交资格赛"]["label"] = "资格赛进组"
    options["提交资格赛"]["cases"][0]["label"] = "自动进组（默认）"
    options["本轮购票"]["label"] = "每日购票"
    options["本轮购票"]["cases"][1]["label"] = "无券时买 1 张（每天最多 5 张）"
    options["本轮购票"]["description"] = "只用左侧蓝币，前三张分别为 40、50、60，之后每张最多 100，报价不明就停。"
    options["擂台选车依据"] = {
        "type": "select", "label": "选车依据", "default_case": "原车库（默认）",
        "cases": [
            {"name": "原车库（默认）", "pipeline_override": {
                "对决_配置_选车依据": {"attach": {"garage_source": "legacy"}}}},
            {"name": "指定账号的最近扫描", "option": ["擂台车库账号"], "pipeline_override": {
                "对决_配置_选车依据": {"attach": {"garage_source": "scan"}}}},
        ],
    }
    options["擂台车库账号"] = {
        "type": "input", "label": "账号标签", "inputs": [dict(account_input)],
        "description": "只读取该标签最近一次扫描。未导出则停止，选车时再核对实车。",
        "pipeline_override": {"对决_配置_车库账号": {"attach": {"account_label": "{account_label}"}}},
    }
    defense_cases = [
        {
            "name": label,
            "pipeline_override": {
                "对决_防守自动规划入口": {
                    "custom_action_param": {
                        "class": cls,
                        "mode": "plan",
                        "strategy": "weakest_current",
                        "max_pages": 25,
                    }
                },
                "对决_防守自动配置入口": {
                    "custom_action_param": {
                        "class": cls,
                        "mode": "apply",
                        "strategy": "weakest_current",
                        "max_pages": 25,
                    }
                },
            },
        }
        for cls, label in (
            ("D", "D 级（默认）"),
            ("C", "C 级"),
            ("B", "B 级"),
            ("A", "A 级"),
            ("S", "S 级"),
            ("R", "R 级"),
        )
    ]
    options[DEFENSE_OPTION] = {"type": "select", "cases": defense_cases}
    options["游戏渠道"] = {
        "type": "select", "default_case": "自动",
        "cases": [{"name": channel, "pipeline_override": {
            "国服_开始唤醒": {"custom_action_param": {"channel": channel}}}}
            for channel in (
                "自动", "华为", "九游", "OPPO", "TapTap", "小米",
                "Vivo", "九游官包", "应用宝", "4399", "TapTap官包",
                "B服官包", "B服共存", "仅检测",
            )],
    }
    options["多人_运行模式"]["cases"].reverse()  # retain preview at legacy index zero
    for name, limit in ROTATING_SERIES.items():
        options.update(_series_options(name, limit))
    return options


def _mp_preset(options: dict, *, daily: bool) -> dict:
    selected = {key: opt["default_case"] for key, opt in options.items()
                if key.startswith("多人_") and "default_case" in opt}
    if not daily:
        selected["多人_运行模式"] = "仅选车预演"
    return {
        "name": "多人上 · 自动开赛" if daily else "试选一辆 · 不开赛",
        "description": "消耗燃油并影响评级。" if daily else "检查车辆、燃油和自动驾驶，不开赛。",
        "label": "多人上" if daily else "预演",
        "task": [{"name": TASKS[0][0], "enabled": True, "option": selected}],
    }


def _milestone_preset(name: str, limit: int, options: dict) -> dict:
    if name == "经典多人":
        profile = _mp_preset(options, daily=False)
        profile["task"][0]["option"].update(多人_运行模式="实机自动开赛", 多人_循环方式="持续运行",
                                           多人_达标停止="刷满即停（34000 分）")
    else:
        selected = {f"{name}_运行方式": f"刷满即停（{limit} 分）", f"{name}_选车": "改选可用车中性能最高的"}
        profile = {"task": [{"name": name, "enabled": True, "option": selected}]}
    label = TASK_DISPLAY["多人_通用循环入口" if name == "经典多人" else f"多人_{name}入口"][1]
    profile.update(name=f"{label} · 刷到 {limit} 分", label=label,
                   description="实机开赛，会使用燃油并影响评级。达到目标或没有可用车时停止。")
    return profile


def _client_resources(out: Path) -> list[dict]:
    # Keep the legacy first ID. It never identified a verified official launcher.
    # Separate overlay nodes survive an existing task's saved custom_action_param.
    resources = [{"name": "官服", "label": "默认", "path": ["./resource"]}]
    for name, folder in (
        ("华为", "huawei"),
        ("九游", "jiuyou"),
        ("OPPO", "oppo"),
        ("TapTap", "taptap"),
        ("小米", "xiaomi"),
        ("Vivo", "vivo"),
        ("九游官包", "jiuyou_aligames"),
        ("应用宝", "tencent"),
        ("4399", "m4399"),
        ("TapTap官包", "taptap_official"),
        ("B服官包", "bilibili"),
        ("B服共存", "bilibili_coexist"),
    ):
        overlay = f"./channels/{folder}"
        write_json(out / overlay / "pipeline/channel.json", {
            "国服_资源渠道": {"recognition": "DirectHit", "action": "DoNothing", "attach": {"channel": name}}
        })
        resources.append({"name": name, "path": ["./resource", overlay]})
    return resources


def write_interface(out: Path, options: dict, version=DEFAULT_VERSION) -> None:
    from copy import deepcopy

    options = deepcopy(options)
    def setting(node, **fields):
        return {"pipeline_override": {"持续_" + node: {"attach": fields}}}

    arena = options["擂台运行"]
    arena["cases"] = [c for c in arena["cases"] if c["name"].startswith(("下防", "实战", "卡擂台"))]
    entries = {entry: (name, keys) for name, entry, _, keys, _ in TASKS}
    options["游戏渠道"]["cases"] = [c for c in options["游戏渠道"]["cases"] if c["name"] != "仅检测"]
    options["游戏渠道"]["cases"][0]["label"] = "默认"
    options["游戏渠道"]["description"] = "多个版本共存时，请在顶部「资源」选择渠道。"
    entries["国服_开始唤醒"] = ("开始唤醒", ["游戏渠道"])
    options["周末自动跳过"] = {"type": "switch", "label": "未开放时跳过", "default_case": "No",
        "cases": [{"name": v, **setting("周末", enabled=v == "Yes")} for v in ("No", "Yes")]}
    entries["多人_周末对决入口"] = ("周末对决", [*entries["多人_周末对决入口"][1], "周末自动跳过"])
    options["多人_达标停止"]["label"] = "停止条件 · 里程碑或限段"
    options["多人_达标停止"]["description"] = "按目标段位停止时，里程碑刷满后仍会继续。"
    entries["多人_全部刷满入口"] = ("里程碑刷满", [])
    options["领取周末奖励"] = {
        "type": "switch", "default_case": "No",
        "description": "默认跳过，开启后只领已就绪的周末奖励。",
        "cases": [{"name": v, **setting("领取周末", enabled=v == "Yes")} for v in ("No", "Yes")]}
    for entry in ("多人_全部刷满入口", "多人_周末对决入口"):
        name, keys = entries[entry]
        entries[entry] = (name, [*keys, "领取周末奖励"])
    options["通用补划"] = {
        "type": "switch", "label": "补充滑动", "default_case": "Yes",
        "cases": [
            {"name": value, "label": label, "pipeline_override": {
                "通用_配置_路线补划": {"attach": {"enable_route_retry": value == "Yes"}}}}
            for value, label in (("Yes", "开启"), ("No", "关闭"))
        ],
    }
    number = r"(?:[1-9][0-9]?|1[0-9]{2}|200)"
    sequence = rf"{number}(?:(?:\s*[,，、;；]\s*|\s+){number})*"
    def position_option(key, child, mode, labels, help_text):
        options[key] = {
            "type": "select", "label": "选车方式", "default_case": "自动识别（默认）",
            "description": "自定义只试指定顺位，缺油或不可用就换下一个。",
            "cases": [
                {"name": label, **({"option": [child]} if name == mode else {}),
                 "pipeline_override": {"通用_配置_顺位模式": {"attach": {"slot_mode": name}}}}
                for label, name in (("自动识别（默认）", "off"), ("自定义数字顺位", mode), ("使用本机顺位文件", "local"))
            ],
        }
        pattern = sequence + (rf"(?:\s*[/／]\s*{number})?" if mode == "classic" else "")
        if mode != "order":
            pattern = rf"(?:{pattern})?"
        fields = {("slot_order" if mode == "order" else f"{mode}_{i}"): name for i, name in enumerate(labels)}
        options[child] = {
            "type": "input", "label": "选车顺位",
            "description": help_text,
            "inputs": [{"name": field, "label": label, "default": "", "pipeline_type": "string",
                        "verify": rf"^\s*{pattern}\s*$",
                        "pattern_msg": "请填写 1 至 200 的顺位，如 3,1,5，每个位置只能填一次"}
                       for field, label in fields.items()],
            "pipeline_override": {"通用_配置_指定顺位": {"attach": {k: "{"+k+"}" for k in fields}}},
        }

    position_option("顺位兜底", "指定顺位", "order", ("顺位（1 至 200）",), "从左往右，每列先上后下，空位也计数。按优先级填，如 3,1,5。")
    position_option("多人上选车方式", "多人上分段顺位", "classic",
                    ("青铜", "白银", "黄金", "白金", "翡翠", "钻石", "精英", "宗师", "传奇"),
                    "「仅拥有」每段从左往右、先上后下，留空自动识别。例 17,5/18 表示共 18 辆，先试第 17 辆再试第 5 辆。")
    position_option("多人中选车方式", "多人中分段顺位", "trial", ("小白", "菜鸟", "职业", "精英", "大师"),
                    "分段填写，如 3,1,5，留空自动识别。每行从本期列表左侧起算，先上后下。")
    tasks, presets = [], []
    def add(entry, label, description, group="推荐", preset=None):
        name, keys = entries[entry]
        tasks.append(dict(name=name, entry=entry, label=label, group=[group],
                          default_check=not tasks, description=description,
                          **({"option": keys} if keys else {})))
        presets.append(preset or dict(name=label, label=label, description=description,
                                      task=[{"name": name, "enabled": True}]))

    add("多人_全部刷满入口", "里程碑刷满", "缺油先换项，再等自然回油。")
    add("对决_日常入口", "擂台", "未进组时自动下防并进组。")
    add("每日杯赛_入口", "杯赛蓝币", "按指定车刷胜场，跳过已完成、缺车或缺油的项目。", "每日赛事")
    add("每日寻车_入口", "寻车赛事", "用现有票跑当期寻车，可指定车型。", "每日赛事")
    add("每日车辆战利品_入口", "车辆战利品", "按赛道策略持续刷金币。", "每日赛事")
    for name, limit in (("经典多人", 34000), ("试驾挑战", 6000), ("周末对决", 3000)):
        profile = _milestone_preset(name, limit, options)
        entry = "多人_通用循环入口" if name == "经典多人" else f"多人_{name}入口"
        description = f"默认刷到 {limit} 分。"
        profile["description"] = description
        # The queue still uses its existing keys, independently of the task's display label.
        label = {"试驾挑战": "试驾挑战（多人中）", "周末对决": "周末对决（多人右）"}.get(name, profile["label"])
        add(entry, label, description, "多人", profile)

    # This switch belongs to the individual driving task, not to a ticket
    # policy or a global process. Garage and startup have no scripted routes.
    add("赛季_N74入口","N74称霸","自动推进和回补，跳过排名赛与缺油车辆。","赛季赛事")
    loot_options = ("战利品开始条件", "战利品重启")
    for task in tasks:
        task["option"] = [*task.get("option", []), "通用补划"]
        slot_key = {"每日车辆战利品_入口": "顺位兜底", "多人_通用循环入口": "多人上选车方式",
                    "多人_试驾挑战入口": "多人中选车方式", "多人_周末对决入口": "顺位兜底"}.get(task["entry"])
        if slot_key:
            task["option"].append(slot_key)
        if task["entry"] == "每日车辆战利品_入口":
            task["option"].extend(loot_options)
        if task["entry"] == "对决_日常入口":
            task["option"].append("擂台选车依据")

    add("用户车库_自动扫描识别并导出", "车库扫描", "扫描已拥有车辆并导出个人车库。", "工具")
    add("国服_开始唤醒", "开始唤醒", "启动游戏并返回主页，遇到比赛会接管驾驶。", "推荐")
    for driving_entry in ("赛季_特殊赛事入口", "赛季_周末爆冲入口", "每日条件_入口", "多人_三项轮转入口"):
        s_name, s_keys = entries[driving_entry]
        entries[driving_entry] = (s_name, [*s_keys, "通用补划"])
    add("赛季_特殊赛事入口", "特殊赛事", "自动推进和回补，跳过未开放阶段与缺油车辆。", "赛季赛事")
    add("赛季_周末爆冲入口", "周末爆冲（赛季）", "用现有票跑当期周末爆冲，可指定车型。", "赛季赛事")
    add("每日条件_入口", "条件赛事", "按已解锁条件刷每日限时活动。", "每日赛事")
    add("赛季_狂飙寻宝入口", "狂飙寻宝", "领任务币并补满每日 3 次投币。", "赛季赛事")
    add("通用_免费福利入口", "免费福利", "只领免费奖励，跳过付费与广告。", "工具")
    add("通用_日常收尾入口", "日常收尾", "补满每日 3 次寻宝投币并收齐免费奖励。", "推荐")
    add("通用_推送测试入口", "推送测试", "发送一条测试消息，检查推送地址是否可用。", "工具")
    add("多人_三项轮转入口", "三项轮转", "全三项按 1 → 1 → 2 轮转。跳过多人上时，十局和两小时优先跑多人中。", "推荐")
    # MFA can persist index 0 for every unspecified option on an unopened task.
    # Bind the displayed choices by name before cloning them into the queue.
    for task, profile in zip(tasks, presets, strict=True):
        item = profile["task"][0]
        for key in task.get("option", []):
            if "default_case" in options[key]:
                item.setdefault("option", {}).setdefault(key, options[key]["default_case"])
                if key in ("杯赛模式", "寻车模式", "周末爆冲模式", "条件赛事模式"):
                    selected = next(c for c in options[key]["cases"] if c["name"] == item["option"][key])
                    for child in selected["option"]:
                        item["option"][child] = options[child]["default_case"]
    by_label = {p["label"]: p for p in presets}
    queue_labels = (
        "开始唤醒", "免费福利", "多人右", "多人中", "多人上", "擂台",
        "杯赛蓝币", "条件赛事", "寻车赛事", "日常收尾", "车辆战利品",
    )
    optional_labels = ("擂台", "杯赛蓝币", "条件赛事", "寻车赛事")
    queue, continuous = [], []
    for label in queue_labels:
        item = deepcopy(by_label[label]["task"][0])
        item["enabled"] = label not in optional_labels
        if label == "多人右":
            item["option"]["周末自动跳过"] = "Yes"
        queue.append(item)
        if label == "擂台":
            continue
        quick = deepcopy(item)
        if label in ("杯赛蓝币", "条件赛事", "寻车赛事"):
            key = {"杯赛蓝币": "杯赛模式", "条件赛事": "条件赛事模式", "寻车赛事": "寻车模式"}[label]
            quick.update(enabled=label == "杯赛蓝币",
                         option={key: AVAILABLE_TICKETS_MODE, "通用补划": options["通用补划"]["default_case"]})
        continuous.append(quick)
    first_preview = [
        deepcopy(by_label["开始唤醒"]["task"][0]),
        deepcopy(by_label["多人上"]["task"][0]),
    ]
    first_preview[0]["enabled"] = True
    first_preview[1]["enabled"] = True
    first_preview[1]["option"]["多人_运行模式"] = "仅选车预演"
    loot_flagship = deepcopy(by_label["车辆战利品"])
    loot_flagship.update(
        name="每日车辆战利品",
        label="每日车辆战利品",
        description="全自动选有油车刷金币，0蓝币消耗。",
    )
    mp_flagship = deepcopy(by_label["三项轮转"])
    mp_flagship["task"][0]["option"]["三项轮转模式"] = "常规 2 小时"
    mp_flagship.update(
        name="多人挂机 · 上/中",
        label="多人挂机 · 上/中",
        description="自动选车跑多人并带掉分保护，0蓝币。",
    )
    presets = [
        dict(
            name="首次预演（不发车）",
            label="首次预演（不发车）",
            task=first_preview,
            description="检查画面与选车，停在详情页不开赛。",
        ),
        loot_flagship,
        mp_flagship,
        dict(
            name="一键持续运行",
            label="一键持续运行",
            task=continuous,
            description="依次跑福利、多人、杯赛与战利品。",
        ),
        by_label["三项轮转"],
        dict(
            name="自定义",
            label="自定义",
            task=queue,
            description="按勾选顺序运行任务。",
        ),
        by_label["车库扫描"],
        by_label["免费福利"],
        by_label["日常收尾"],
        by_label["特殊赛事"],
        by_label["周末爆冲（赛季）"],
        by_label["条件赛事"],
        by_label["狂飙寻宝"],
        by_label["推送测试"],
    ]
    order = [item["name"] for item in queue]
    tasks.sort(key=lambda t: order.index(t["name"]) if t["name"] in order else len(order))
    for task in tasks:
        task["default_check"] = any(t["name"] == task["name"] and t["enabled"] for t in continuous)
    appended_options = (
        *loot_options,
        "特殊赛事模式", "特殊赛事目标", "特殊赛事指定车型", "特殊赛事阶段", "特殊赛事指定阶段",
        "周末爆冲模式", "周末爆冲目标", "周末爆冲指定车型", "周末爆冲场数", "周末爆冲自定义场数", "周末爆冲补票",
        "条件赛事模式", "条件赛事目标", "条件赛事关键词", "条件赛事场数", "条件赛事补票",
        "狂飙寻宝模式", "免费福利模式",
        "日常收尾内容", "挂机推送", "推送地址", "简报间隔",
        "三项轮转模式", "三项轮转顶号",
    )
    used = {}
    # This traversal uses a stack. Visiting the new controls first would move
    # the existing target-league selector and shift legacy option indices.
    pending = [
        key
        for task in tasks
        if task["entry"] not in (
            "赛季_特殊赛事入口",
            "赛季_周末爆冲入口",
            "每日条件_入口",
            "赛季_狂飙寻宝入口",
            "通用_免费福利入口",
            "通用_日常收尾入口",
            "通用_推送测试入口",
            "多人_三项轮转入口",
        )
        for key in task.get("option", [])
        if key not in loot_options
    ]
    while pending:
        key = pending.pop()
        if key not in used:
            used[key] = options[key]
            for case in options[key].get("cases", []):
                if key == "多人_达标停止" and case["name"] == "满分且达到目标段位":
                    continue  # Reuses the target already reached from the legacy cases.
                pending.extend(child for child in case.get("option", []) if child not in _REWARD_FIELDS)
    used.update((key, options[key]) for key in appended_options)
    # MFA also remembers option indices. Append the two selectors and their
    # grade menus as a unit so no previously saved selection shifts.
    for field in _REWARD_FIELDS:
        used[field] = options[field]
        for case in options[field]["cases"]:
            used.update((key, options[key]) for key in case.get("option", []))
    used["三项轮转范围"] = options["三项轮转范围"]
    write_json(
        out / "interface.json",
        {
            "interface_version": 2,
            "name": "MA9",
            "version": version,
            "title": "MA9 · 狂野飙车助手",
            "description": "先跑「首次预演（不发车）」检查画面与选车；日常推荐直接选「每日车辆战利品」或「多人挂机 · 上/中」。",
            "group": [{"name": name, "default_expand": name == "推荐"} for name in ("推荐", "多人", "每日赛事", "工具","赛季赛事")],
            "preset": presets,
            "controller": [{"name": "安卓端", "type": "Adb", "display_short_side": 720}],
            "resource": _client_resources(out),
            "agent": {"child_exec": "./agent/ma9-agent/ma9-agent.exe", "child_args": []},
            "task": tasks,
            "option": used,
        },
    )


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


def write_coverage_manifest(out: Path, version=DEFAULT_VERSION) -> None:
    sources: dict[str, str] = {}
    compiled: dict[str, str] = {}
    driver = hashlib.sha256()
    for name in ("race_controller", "td_race_adapter", "mp_control", "td_hud_reader",
                 "training_hud", "training_tape", "td_route_retry"):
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


def player_layout(ui: dict) -> None:
    """Size the five existing MFA cards on the clean package template only."""
    for key in ("UI.MainWindow.PositionX", "UI.MainWindow.PositionY"):
        ui.pop(key, None)
    slots = {
        "task_list": (0, 0, 3, 8),
        "settings": (3, 0, 5, 8),
        "task_desc": (8, 0, 4, 3),
        "live_view": (8, 3, 4, 3),
        "log": (8, 6, 4, 2),
    }
    for card in ui["UI.DashboardCardGrid.Layout.TaskQueueView"]:
        col, row, width, height = slots[card["Id"]]
        card.update(Col=col, Row=row, ColSpan=width, RowSpan=height,
                    ExpandedColSpan=width, ExpandedRowSpan=height)


def assemble(out: Path, bundle: Path, work: Path) -> None:
    cohort_dir = bundle / "native-cohort"
    skel = bundle / "mfa-skeleton"
    pin_names = [name for name, _ in COHORT_PINS.values()]

    for name in TOP_FILES:
        shutil.copy2(skel / name, out / name)
    runpy.run_path(str(ROOT / "tools/package_notices.py"))["stage"](ROOT, out)
    copy_tree(
        skel / "libs",
        out / "libs",
        extensions={".dll", ".json", ".pak", ".dat", ".bin"},
        exclude_names=pin_names,
    )
    copy_agent_binaries(skel / "libs/MaaAgentBinary", out / "libs/MaaAgentBinary")
    copy_tree(
        skel / "runtimes/win-x64/native",
        out / "runtimes/win-x64/native",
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

    # A public editor also works before the first scan. Never read a local override.
    from mp_car_planner import render, load_choices
    editor = render(load_choices(), read_json(out / "data/sources/mp_car_selection_strategy.json"), False)
    (out / "MA9-我的车单.html").write_text(editor, encoding="utf-8")
    (out / "首次使用说明.md").write_text(
        "# MA9 首次使用说明（Windows 免配置版）\n\n"
        "1. **准备模拟器与游戏**：打开 MuMu 模拟器并开启本地 ADB 调试，游戏设为**简体中文、横屏**（推荐 16:9，自动兼容宽屏与平板比例），登录账号并停在游戏主页或多人介绍页。\n"
        "2. **连接设备**：双击启动 `MFAAvalonia.exe`，顶部「资源」选 **默认**（多渠道共存时选对应渠道），「控制器」选 **安卓端** 并连接正在运行的模拟器。\n"
        "3. **首次安全预演（不开赛、不耗油）**：保持顶部第 1 个标签 **「首次预演（不发车）」** 直接点开始；程序会自动唤醒游戏并在多人上试选一辆车停在详情页（若当期多人上已满 34000 分会自动跳过并提示）。也可切到 **「三项轮转」**（默认同样为「预演（不发车）」）一次核对多人上、多人中与零票战利品。\n"
        "4. **正式挂机与自定义车单**：预演确认车型、余油和自动驾驶无误后，切到 **「一键持续运行」** 或在 **「三项轮转」** 选择「满 10 局停 / 常规 2 小时」开始实跑。需要调整各段位出车顺序时，用 Edge/Chrome 打开同目录的 `MA9-我的车单.html`。\n\n"
        "## 零消费保护与问题反馈\n\n"
        "- 默认**不买票、不补油、不金币刷新、不触碰付费弹窗**；遇到不明价格、账号冲突或无法确认的结算会立即安全停手，停机原因保存在 `debug/player-stop.json`。\n"
        "- 需要反馈卡点或贡献匿名赛道识别统计时，无需安装 Python，直接双击本目录的 **`一键导出脱敏诊断包.cmd`**，将生成的 `output\\ma9-issue-report.md` 粘贴至 GitHub Issues（已自动剥离本机路径、设备号、UID、截图与余额数值）。\n",
        encoding="utf-8",
    )
    (out / "一键导出脱敏诊断包.cmd").write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal\r\n"
        "set \"ROOT=%~dp0\"\r\n"
        "if \"%ROOT:~-1%\"==\"\\\" set \"ROOT=%ROOT:~0,-1%\"\r\n"
        "set \"OUT=%ROOT%\\output\\ma9-issue-report.md\"\r\n"
        "echo 正在生成自动脱敏诊断与匿名赛道统计（不含截图、车库、路径、UID 与余额）...\r\n"
        "\"%ROOT%\\agent\\ma9-agent\\ma9-agent.exe\" --export-issue-report --root \"%ROOT%\" --include-track-telemetry --output \"%OUT%\"\r\n"
        "if errorlevel 1 (\r\n"
        "  echo 导出失败，请确认包内 agent\\ma9-agent\\ma9-agent.exe 完整。\r\n"
        "  pause\r\n"
        "  exit /b 1\r\n"
        ")\r\n"
        "echo.\r\n"
        "echo 导出完成：%OUT%\r\n"
        "echo 请打开该文件核对后粘贴至 GitHub Issues（切勿上传原始 debug 目录或车库文件）。\r\n"
        "pause\r\n",
        encoding="utf-8",
    )
    (out / "config").mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "maa_option.json"):
        shutil.copy2(skel / "config" / name, out / "config" / name)

    write_json(out / "config/status_server.json", {"enabled": False, "port": 18391})
    write_json(out / "config/remote_config.json", {"enabled": False, "url": ""})
    write_json(out / "config/engine_gray.json", {
        "enabled": True,
        "modes": {
            "multiplayer": True,
            "daily_loot": True,
            "daily_events": False,
        },
    })
    config_path = out / "config/config.json"
    ui = read_json(config_path)
    # This distribution has no MirrorChyan registration. Keep manual updates available.
    ui["EnableCheckVersion"] = False
    player_layout(ui)
    write_json(config_path, ui)
    (out / "output").mkdir(parents=True, exist_ok=True)
    # The packaged agent processes frames from Maa. Video decoding is an offline tool only.
    shutil.copytree(work / "dist/ma9-agent", out / "agent/ma9-agent",
                    ignore=shutil.ignore_patterns("opencv_videoio_ffmpeg*_64.dll"))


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
        capture_output=True,
        text=True,
        encoding="utf-8",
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
    validators.validator_for(schema)(schema, registry=registry).validate(
        read_json(out / "interface.json")
    )
    pipeline_schema = ROOT / "deps/tools/pipeline.schema.json"
    p_schema = read_json(pipeline_schema)
    p_schema["$id"] = pipeline_schema.as_uri()
    p_validator = validators.validator_for(p_schema)(p_schema, registry=registry)
    for name in ("mp_universal.json", "duel_runtime.json", "runtime_agent.json", "user_garage.json"):
        p_validator.validate(read_json(out / "resource/pipeline" / name))


def validate_package(out: Path, work: Path) -> dict:
    runpy.run_path(str(ROOT / "tools/package_notices.py"))["verify"](ROOT, portable=out)
    validate_schemas(out)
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

    # Python invokes these recognition nodes directly, outside the next/on_error graph.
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

    registered = probe_registered_actions(out, work)
    missing_actions = referenced_actions - registered
    if missing_actions:
        raise ValueError(f"custom actions not registered: {sorted(missing_actions)}")

    for relative in (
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
    ):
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
        "debug",
        "logs",
        "detail-evidence-request.json",
        "arena-validation-request.json",
        "data/personal",
        "data/evidence-inputs",
        "config/garage.json",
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

    return {
        "tasks": len(interface["task"]),
        "options": len(interface["option"]),
        "pipeline_files": len(pipeline_files),
        "pipeline_entries": len(nodes),
        "referenced_custom_actions": sorted(referenced_actions),
        "registered_custom_actions": len(registered),
    }


def file_hashes(root: Path) -> dict[str, str]:
    return {
        file.relative_to(root).as_posix(): sha(file)
        for file in sorted(root.rglob("*"))
        if file.is_file()
    }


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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build the clean MA9 baseline package from main repo.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--bundle", type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--strategy-trial-1214", action="store_true", help="include dated A9RL trial profile")
    parser.add_argument("--pack", action="store_true", help="also produce a verified MA9P resource archive")
    parser.add_argument("--keep-work", action="store_true", help="keep PyInstaller staging dir after build")
    parser.add_argument("--version", default=DEFAULT_VERSION, help="Display version and manifest version")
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
        "--hidden-import",
        "ma9_agent.mea_map_layout",
        "--hidden-import",
        "ma9_agent.mea_strategy",
        "--hidden-import",
        "ma9_agent.td_hud_reader",
        "--hidden-import",
        "ma9_agent.td_race_adapter",
        "--hidden-import",
        "ma9_agent.td_route_retry",
        "--hidden-import",
        "ma9_agent.currency_guard",
        "--hidden-import",
        "ma9_agent.common_popups",
        "--hidden-import",
        "ma9_agent.gauntlet_daily_fsm",
        "--hidden-import",
        "ma9_agent.gauntlet_reconnect",
        "--hidden-import",
        "ma9_agent.gauntlet_runtime_hooks",
        "--hidden-import",
        "ma9_agent.track_recognizer",
        "--hidden-import",
        "ma9_agent.mp_runtime",
        "--hidden-import",
        "ma9_agent.basic_cycle",
        "--hidden-import",
        "ma9_agent.cycle_policy",
        "--hidden-import",
        "ma9_agent.pack_recovery",
        "--hidden-import",
        "ma9_agent.android_host",
        "--hidden-import",
        "ma9_agent.mp_stats",
        "--hidden-import",
        "ma9_agent.season_special",
        "--hidden-import",
        "ma9_agent.season_entry",
        "--hidden-import",
        "ma9_agent.viewport",
        "--hidden-import",
        "ma9_agent.device_port",
        "--hidden-import",
        "ma9_agent.vision_nodes",
        "--hidden-import",
        "ma9_agent.vision_rules",
        "--hidden-import",
        "ma9_agent.milestone_archive",
        "--hidden-import",
        "ma9_agent.nav_index",
        "--hidden-import",
        "ma9_agent.free_rewards",
        "--hidden-import",
        "ma9_agent.treasure_hunt",
        "--hidden-import",
        "ma9_agent.daily_condition_event",
        "--hidden-import",
        "ma9_agent.issue_report",
        "--hidden-import",
        "ma9_agent.engine.bridge",
    ]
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

    from PyInstaller.__main__ import run

    run(pyi_args)
    receipt["analysis_module_origins"] = verify_analysis_sdk_sources(
        work / "work/ma9-agent/Analysis-00.toc", shadow
    )
    write_json(work / "sdk-shadow-receipt.json", receipt)
    verify_delivered_cohort(work / "dist/ma9-agent")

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

    if {
        file.relative_to(source).as_posix(): sha(file)
        for file in source.rglob("*.py")
        if "__pycache__" not in file.parts
    } != original_sdk:
        raise ValueError("installed_sdk_changed")

    sources = sorted(
        set(
            [AGENT_ENTRY, "tools/build_baseline_package.py"]
            + [p.relative_to(ROOT).as_posix() for p in sorted((ROOT / "agent/ma9_agent").rglob("*.py"))
               if "__pycache__" not in p.parts]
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
    if args.pack:
        sys.path.insert(0, str(ROOT / "agent"))
        from ma9_agent.ma9_pack import build_pack, verify_pack
        archive = out.with_name(out.name + ".ma9p")
        build_pack(out, archive, cohort={name: digest for name, digest in COHORT_PINS.values()},
                   ocr=ENGLISH_OCR_PINS)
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
