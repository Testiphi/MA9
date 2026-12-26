"""MFA interface.json generation, channel overlays, presets, and dashboard layout."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from .constants import (
    AVAILABLE_TICKETS_MODE,
    DEFAULT_VERSION,
    TASKS,
    TASK_DISPLAY,
    _REWARD_FIELDS,
    write_json,
)

_LOOT_OPTIONS = ("战利品开始条件", "战利品重启")
_NEW_TASK_ENTRIES = (
    "赛季_特殊赛事入口",
    "赛季_周末爆冲入口",
    "每日条件_入口",
    "赛季_狂飙寻宝入口",
    "通用_免费福利入口",
    "通用_日常收尾入口",
    "通用_推送测试入口",
    "多人_三项轮转入口",
)


def _mp_preset(options: dict, *, daily: bool) -> dict:
    selected = {
        key: opt["default_case"]
        for key, opt in options.items()
        if key.startswith("多人_") and "default_case" in opt
    }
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
        profile["task"][0]["option"].update(
            多人_运行模式="实机自动开赛",
            多人_循环方式="持续运行",
            多人_达标停止="刷满即停（34000 分）",
        )
    else:
        selected = {
            f"{name}_运行方式": f"刷满即停（{limit} 分）",
            f"{name}_选车": "改选可用车中性能最高的",
        }
        profile = {"task": [{"name": name, "enabled": True, "option": selected}]}
    label = TASK_DISPLAY["多人_通用循环入口" if name == "经典多人" else f"多人_{name}入口"][1]
    profile.update(
        name=f"{label} · 刷到 {limit} 分",
        label=label,
        description="实机开赛，会使用燃油并影响评级。达到目标或没有可用车时停止。",
    )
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


def _add_position_options(options: dict) -> None:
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
            "inputs": [
                {"name": field, "label": label, "default": "", "pipeline_type": "string",
                 "verify": rf"^\s*{pattern}\s*$",
                 "pattern_msg": "请填写 1 至 200 的顺位，如 3,1,5，每个位置只能填一次"}
                for field, label in fields.items()
            ],
            "pipeline_override": {"通用_配置_指定顺位": {"attach": {k: "{" + k + "}" for k in fields}}},
        }

    position_option(
        "顺位兜底", "指定顺位", "order", ("顺位（1 至 200）",),
        "从左往右，每列先上后下，空位也计数。按优先级填，如 3,1,5。",
    )
    position_option(
        "多人上选车方式", "多人上分段顺位", "classic",
        ("青铜", "白银", "黄金", "白金", "翡翠", "钻石", "精英", "宗师", "传奇"),
        "「仅拥有」每段从左往右、先上后下，留空自动识别。例 17,5/18 表示共 18 辆，先试第 17 辆再试第 5 辆。",
    )
    position_option(
        "多人中选车方式", "多人中分段顺位", "trial",
        ("小白", "菜鸟", "职业", "精英", "大师"),
        "分段填写，如 3,1,5，留空自动识别。每行从本期列表左侧起算，先上后下。",
    )


def _prepare_interface_options_and_entries(options: dict) -> dict[str, tuple[str, list[str] | None]]:
    def setting(node, **fields):
        return {"pipeline_override": {"持续_" + node: {"attach": fields}}}

    arena = options["擂台运行"]
    arena["cases"] = [c for c in arena["cases"] if c["name"].startswith(("下防", "实战", "卡擂台"))]
    entries = {entry: (name, keys) for name, entry, _, keys, _ in TASKS}
    options["游戏渠道"]["cases"] = [c for c in options["游戏渠道"]["cases"] if c["name"] != "仅检测"]
    options["游戏渠道"]["cases"][0]["label"] = "默认"
    options["游戏渠道"]["description"] = "多个版本共存时，请在顶部「资源」选择渠道。"
    entries["国服_开始唤醒"] = ("开始唤醒", ["游戏渠道"])
    options["周末自动跳过"] = {
        "type": "switch", "label": "未开放时跳过", "default_case": "No",
        "cases": [{"name": v, **setting("周末", enabled=v == "Yes")} for v in ("No", "Yes")],
    }
    entries["多人_周末对决入口"] = ("周末对决", [*entries["多人_周末对决入口"][1], "周末自动跳过"])
    options["多人_达标停止"]["label"] = "停止条件 · 里程碑或限段"
    options["多人_达标停止"]["description"] = "按目标段位停止时，里程碑刷满后仍会继续。"
    entries["多人_全部刷满入口"] = ("里程碑刷满", [])
    options["领取周末奖励"] = {
        "type": "switch", "default_case": "No",
        "description": "默认跳过，开启后只领已就绪的周末奖励。",
        "cases": [{"name": v, **setting("领取周末", enabled=v == "Yes")} for v in ("No", "Yes")],
    }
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
    _add_position_options(options)
    return entries


def _register_interface_tasks(options: dict, entries: dict) -> tuple[list[dict], list[dict]]:
    tasks: list[dict] = []
    presets: list[dict] = []

    def add(entry, label, description, group="推荐", preset=None):
        name, keys = entries[entry]
        tasks.append(dict(
            name=name, entry=entry, label=label, group=[group],
            default_check=not tasks, description=description,
            **({"option": keys} if keys else {}),
        ))
        presets.append(preset or dict(
            name=label, label=label, description=description,
            task=[{"name": name, "enabled": True}],
        ))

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
        label = {"试驾挑战": "试驾挑战（多人中）", "周末对决": "周末对决（多人右）"}.get(name, profile["label"])
        add(entry, label, description, "多人", profile)

    add("赛季_N74入口", "N74称霸", "自动推进和回补，跳过排名赛与缺油车辆。", "赛季赛事")
    for task in tasks:
        task["option"] = [*task.get("option", []), "通用补划"]
        slot_key = {
            "每日车辆战利品_入口": "顺位兜底",
            "多人_通用循环入口": "多人上选车方式",
            "多人_试驾挑战入口": "多人中选车方式",
            "多人_周末对决入口": "顺位兜底",
        }.get(task["entry"])
        if slot_key:
            task["option"].append(slot_key)
        if task["entry"] == "每日车辆战利品_入口":
            task["option"].extend(_LOOT_OPTIONS)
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
    return tasks, presets


def _finalize_presets_and_task_order(tasks: list[dict], raw_presets: list[dict], options: dict) -> list[dict]:
    # MFA can persist index 0 for every unspecified option on an unopened task.
    # Bind the displayed choices by name before cloning them into the queue.
    for task, profile in zip(tasks, raw_presets, strict=True):
        item = profile["task"][0]
        for key in task.get("option", []):
            if "default_case" in options[key]:
                item.setdefault("option", {}).setdefault(key, options[key]["default_case"])
                if key in ("杯赛模式", "寻车模式", "周末爆冲模式", "条件赛事模式"):
                    selected = next(c for c in options[key]["cases"] if c["name"] == item["option"][key])
                    for child in selected["option"]:
                        item["option"][child] = options[child]["default_case"]
    by_label = {p["label"]: p for p in raw_presets}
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
            quick.update(
                enabled=label == "杯赛蓝币",
                option={key: AVAILABLE_TICKETS_MODE, "通用补划": options["通用补划"]["default_case"]},
            )
        continuous.append(quick)

    first_preview = [deepcopy(by_label["开始唤醒"]["task"][0]), deepcopy(by_label["多人上"]["task"][0])]
    first_preview[0]["enabled"] = True
    first_preview[1]["enabled"] = True
    first_preview[1]["option"]["多人_运行模式"] = "仅选车预演"
    loot_flagship = deepcopy(by_label["车辆战利品"])
    loot_flagship.update(name="每日车辆战利品", label="每日车辆战利品", description="全自动选有油车刷金币，0蓝币消耗。")
    mp_flagship = deepcopy(by_label["三项轮转"])
    mp_flagship["task"][0]["option"]["三项轮转模式"] = "常规 2 小时"
    mp_flagship.update(name="多人挂机 · 上/中", label="多人挂机 · 上/中", description="自动选车跑多人并带掉分保护，0蓝币。")

    presets = [
        dict(name="首次预演（不发车）", label="首次预演（不发车）", task=first_preview, description="检查画面与选车，停在详情页不开赛。"),
        loot_flagship,
        mp_flagship,
        dict(name="一键持续运行", label="一键持续运行", task=continuous, description="依次跑福利、多人、杯赛与战利品。"),
        by_label["三项轮转"],
        dict(name="自定义", label="自定义", task=queue, description="按勾选顺序运行任务。"),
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
    return presets


def _collect_ordered_interface_options(tasks: list[dict], options: dict) -> dict:
    appended_options = (
        *_LOOT_OPTIONS,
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
        if task["entry"] not in _NEW_TASK_ENTRIES
        for key in task.get("option", [])
        if key not in _LOOT_OPTIONS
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
    return used


def write_interface(out: Path, options: dict, version: str = DEFAULT_VERSION) -> None:
    working_options = deepcopy(options)
    entries = _prepare_interface_options_and_entries(working_options)
    tasks, raw_presets = _register_interface_tasks(working_options, entries)
    presets = _finalize_presets_and_task_order(tasks, raw_presets, working_options)
    used = _collect_ordered_interface_options(tasks, working_options)
    write_json(
        out / "interface.json",
        {
            "interface_version": 2,
            "name": "MA9",
            "version": version,
            "title": "MA9 · 狂野飙车助手",
            "description": "先跑「首次预演（不发车）」检查画面与选车；日常推荐直接选「每日车辆战利品」或「多人挂机 · 上/中」。",
            "group": [{"name": name, "default_expand": name == "推荐"} for name in ("推荐", "多人", "每日赛事", "工具", "赛季赛事")],
            "preset": presets,
            "controller": [{"name": "安卓端", "type": "Adb", "display_short_side": 720}],
            "resource": _client_resources(out),
            "agent": {"child_exec": "./agent/ma9-agent/ma9-agent.exe", "child_args": []},
            "task": tasks,
            "option": used,
        },
    )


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
        card.update(
            Col=col, Row=row, ColSpan=width, RowSpan=height,
            ExpandedColSpan=width, ExpandedRowSpan=height,
        )
