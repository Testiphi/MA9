"""Player-facing standalone documents, car-planner HTML, and default runtime configs."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from .constants import ROOT, read_json, write_json
from .ui_layout import player_layout

FIRST_USE_GUIDE_MD = (
    "# MA9 首次使用说明（Windows 免配置版）\n\n"
    "1. **准备模拟器与游戏**：打开 MuMu 模拟器并开启本地 ADB 调试，游戏设为**简体中文、横屏**（推荐 16:9，自动兼容宽屏与平板比例），登录账号并停在游戏主页或多人介绍页。\n"
    "2. **连接设备**：双击启动 `MFAAvalonia.exe`，顶部「资源」选 **默认**（多渠道共存时选对应渠道），「控制器」选 **安卓端** 并连接正在运行的模拟器。\n"
    "3. **首次安全预演（不开赛、不耗油）**：保持顶部第 1 个标签 **「首次预演（不发车）」** 直接点开始；程序会自动唤醒游戏并在多人上试选一辆车停在详情页（若当期多人上已满 34000 分会自动跳过并提示）。也可切到 **「三项轮转」**（默认同样为「预演（不发车）」）一次核对多人上、多人中与零票战利品。\n"
    "4. **正式挂机与自定义车单**：预演确认车型、余油和自动驾驶无误后，切到 **「一键持续运行」** 或在 **「三项轮转」** 选择「满 10 局停 / 常规 2 小时」开始实跑。需要调整各段位出车顺序时，用 Edge/Chrome 打开同目录的 `MA9-我的车单.html`。\n\n"
    "## 零消费保护与问题反馈\n\n"
    "- 默认**不买票、不补油、不金币刷新、不触碰付费弹窗**；遇到不明价格、账号冲突或无法确认的结算会立即安全停手，停机原因保存在 `debug/player-stop.json`。\n"
    "- 需要反馈卡点或贡献匿名赛道识别统计时，无需安装 Python，直接双击本目录的 **`一键导出脱敏诊断包.cmd`**，将生成的 `output\\ma9-issue-report.md` 粘贴至 GitHub Issues（已自动剥离本机路径、设备号、UID、截图与余额数值）。\n"
)

EXPORT_ISSUE_CMD = (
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
    "pause\r\n"
)

ENGINE_GRAY_CONFIG = {
    "enabled": True,
    "modes": {
        "multiplayer": True,
        "daily_loot": True,
        "daily_events": True,
    },
}


def write_player_docs(out: Path) -> None:
    """Render public car-list editor HTML and player onboarding/diagnostic helpers."""
    tools_dir = str(ROOT / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from mp_car_planner import load_choices, render

    # A public editor also works before the first scan. Never read a local override.
    editor = render(load_choices(), read_json(out / "data/sources/mp_car_selection_strategy.json"), False)
    (out / "MA9-我的车单.html").write_text(editor, encoding="utf-8")
    (out / "首次使用说明.md").write_text(FIRST_USE_GUIDE_MD, encoding="utf-8")
    (out / "一键导出脱敏诊断包.cmd").write_text(EXPORT_ISSUE_CMD, encoding="utf-8")


def write_default_configs(out: Path, skel: Path) -> None:
    """Stage clean runtime config files with desktop daily_events enabled."""
    (out / "config").mkdir(parents=True, exist_ok=True)
    for name in ("config.json", "maa_option.json"):
        shutil.copy2(skel / "config" / name, out / "config" / name)

    write_json(out / "config/status_server.json", {"enabled": False, "port": 18391})
    write_json(out / "config/remote_config.json", {"enabled": False, "url": ""})
    write_json(out / "config/engine_gray.json", ENGINE_GRAY_CONFIG)

    config_path = out / "config/config.json"
    ui = read_json(config_path)
    # This distribution has no MirrorChyan registration. Keep manual updates available.
    ui["EnableCheckVersion"] = False
    player_layout(ui)
    write_json(config_path, ui)
