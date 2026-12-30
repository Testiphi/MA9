"""Shared constants, static tables, and JSON/SHA helpers for baseline packaging."""
from __future__ import annotations

import hashlib
import json
import re
import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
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
AVAILABLE_TICKETS_MODE = "用现有票实战（不补票）"

_REWARD_FIELDS = ("多人_优先图纸", "多人_优先车贴")
_REWARD_HELP = (
    "从左选第一张不折红币的卡，整排均折红币时取最高值。"
    "可按级别和昵称指定车型。找不到车或车型已折红币时沿用默认选择。"
)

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
        "预演停在车辆详情。实机会耗油，影响评级。多人上刷满目标 34000 分，可选到传奇即停。",
    ),
    *[
        (
            name,
            f"多人_{name}入口",
            False,
            [f"{name}_运行方式", f"{name}_选车"],
            f"自动尝试从结算或其他页面返回{name}，首局无需排名。实机会耗油，刷满目标 {limit} 分。持续运行不按分数停。",
        )
        for name, limit in ROTATING_SERIES.items()
    ],
    (
        "多人里程碑全部刷满",
        "多人_全部刷满入口",
        False,
        ["刷满之后"],
        "自动尝试返回多人主页。周末开放时先刷 3000 分，再刷试驾 6000 分、多人上 34000 分。"
        "实机会耗油并影响评级。满分跳过，缺油先换项，都无车再等自然回油。不购买、不补油。",
    ),
    (
        "三项轮转",
        "多人_三项轮转入口",
        False,
        ["三项轮转模式", "三项轮转顶号", "三项轮转范围"],
        "全三项按多人上 1 → 多人中 1 → 0 票战利品 2 轮转。跳过多人上后，十局和两小时优先刷多人中里程碑。默认预演，不发车。",
    ),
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
    (
        "每日车辆战利品",
        "每日车辆战利品_入口",
        False,
        ["战利品模式"],
        "从游戏主页或赛事详情开始。每局加载时自动识别赛道。优先满星 KTM、满星 LEAF NISMO RC，其次 ZL1、DS。缺油换车，不补油。只耗油、零票、跳过广告，自动记录本地磁带。",
    ),
    (
        "擂台：资格赛与进攻",
        "对决_日常入口",
        False,
        ["擂台运行", "提交资格赛", "定时下防", "下防小时", "下防分钟", "金币换对手", "本轮购票", "顶号处理"],
        "从多人主页或对决页开始，默认实战。进攻会用票和燃油，优先挑战至少三辆 C 或 D 车的 +5 对手。",
    ),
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
    ("确保简体中文（英文自动切换）", "语言切换_入口", False, None, "界面语言确认与自动切换为简体中文。"),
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
    (
        "开始唤醒",
        "国服_开始唤醒",
        False,
        ["游戏渠道"],
        "从安卓桌面打开游戏。多端共存时请指定渠道。不会切换账号、登录或开赛。",
    ),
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
    "duel_runtime.json": (
        "对决_配置_定时下防", "对决_配置_下防小时", "对决_配置_下防分钟", "对决_配置_擂台运行",
        "对决_配置_提交资格赛", "对决_配置_金币换对手", "对决_配置_本轮购票", "对决_配置_顶号处理",
        "对决_配置_选车依据", "对决_配置_车库账号", "对决_配置_进组时间",
        "对决_日常入口", "对决_防守自动规划入口", "对决_防守自动配置入口",
    ),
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
    "data/sources/mp_reward_pools.json",
    "data/sources/multiplayer_tracks.json",
    "data/sources/daily_loot_rules.json",
    "data/sources/event_playbooks.json",
    "data/sources/vehicle_name_aliases.json",
    "data/sources/live_events.json",
    "agent/ma9_agent/data/sources/event_semantics.json",
)


def read_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def file_hashes(root: Path) -> dict[str, str]:
    return {
        file.relative_to(root).as_posix(): sha(file)
        for file in sorted(root.rglob("*"))
        if file.is_file()
    }
