<div align="center">

# MA9

**Open-source Automation Assistant for Asphalt 9 (China Edition)**

Built with image recognition and [MaaFramework](https://github.com/MaaXYZ/MaaFramework) for Windows x64 and MuMu Player.<br>
Automates Multiplayer milestones, Daily & Season events, Daily Car Loot, Garage export, and Gauntlet routines — zero-spend guards by default and race-free preview mode.

[简体中文](README.md) · [Detailed Guide (ZH)](README.zh-CN.md) · [Releases](https://github.com/Testiphi/MA9/releases)

</div>

## Quick Start

> **Requirements**: Windows x64, MuMu Player with local ADB debugging enabled, game set to **Simplified Chinese** in **landscape** (16:9 recommended; common ultrawide ratios supported).

1. Download the Windows x64 portable release from [Releases](https://github.com/Testiphi/MA9/releases) and extract it to a **new folder** (source archives and standalone `.ma9p` files cannot launch the app).
2. Sign in to the game in MuMu, finish updates, and leave the game on the Home screen or Multiplayer intro.
3. Launch `MFAAvalonia.exe`, choose **默认** for resources (or select your channel if multiple clients are installed) and **安卓端** for the controller, then connect to your emulator.
4. For your first check, open **自定义 (Custom)**, leave only **多人上 (Classic)** checked, click its gear icon, switch to **仅选车预演 (Preview only)**, and start. MA9 stops on the car details screen so you can verify the car, rating, fuel, and TouchDrive without racing.

> [!IMPORTANT]
> **Before racing**: **一键持续运行** and **自定义** run live races by default (consuming fuel and affecting rating). **擂台 (Gauntlet)** is unchecked by default; once enabled, it runs live and challenging an opponent may consume tickets.

## Key Features

- **One-click continuous run & custom queue**: Wakes the game, closes launch ads, takes over in-progress races, and runs Weekend, Trial, the rotating top multiplayer event, Daily Cups, and zero-ticket Daily Car Loot in order. Use **自定义 (Custom)** to run individual tasks or include Gauntlet and Car Hunts.
- **Multiplayer automation**: Supports the rotating top event (34,000), Trial Challenge (6,000), and Weekend Duel (3,000). Skips closed weekends, preserves finished-event rewards by default, supports league stop targets, and offers cross-event fuel rotation (`里程碑刷满`).
- **Smart car selection & offline car planner**: Prefers cars above 90% of CN max rank without extra star limits, falls back to lower-rated cars after re-checking details, and supports optional numeric slot fallback. Edit per-league priorities visually with the bundled `MA9-我的车单.html`.
- **Daily, Season events & free rewards**: Daily Car Loot verifies zero ticket cost and selects tracks automatically; Daily Cups, Car Hunts, Daily Condition Events (`条件赛事`), Special Events (`特殊赛事` / `N74称霸`), and Weekend Rampage (`周末爆冲（赛季）`) default to race-free preview without buying tickets or fuel. Also includes Treasure Hunt (`狂飙寻宝`) and Free Rewards (`免费福利`).
- **Garage scan & Gauntlet**: Scans owned cars for local export; supports Gauntlet defense, Sunday late-entry hold (`卡擂台（周日进组）`), and continuous attacks toward 22 daily gloves. Scheduling, coin refreshes, and ticket purchases are off by default.
- **Zero-spend & safety guards**: Never refills fuel, buys tickets, or spends coins to refresh opponents by default. Stops and keeps local logs on ambiguous purchases, account conflicts, or unconfirmed results.

## Custom Car Lists & Privacy

- **Car priority editor**: Open `MA9-我的车单.html` in desktop Edge or Chrome, click **读取 MA9** to select your distribution folder, reorder cars, then click **写入 MA9** (automatically backs up the old config in `config/`). If folder write is unavailable, click **导出车单 ↓** and save the JSON as `config/mp_car_selection_strategy.json`.
- **Diagnostics & privacy**: Local stop summaries and logs live under `debug/player-stop.json` and `debug/sessions/`. Race tapes stay local by default. **Do not publicly upload raw logs, full `config/` files, personal garage files, race tapes, or unredacted screenshots.**

## Development

Use [tools/setup_dev.ps1](tools/setup_dev.ps1) to set up Windows development dependencies. Full packaging and native runtime requirements are documented in [docs/ma9-packaging.md](docs/ma9-packaging.md).

<details>
<summary>Common test & packaging commands (Windows)</summary>

```powershell
$env:PYTHONPATH='agent;.;agent/tests;tools'
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s agent/tests
$env:NODE_OPTIONS='--max-old-space-size=16384'
pnpm check
.\.venv\Scripts\python.exe -X utf8 -B tools/build_baseline_package.py --pack --output dist/MA9-local --work build/MA9-local-work
```

</details>

## Credits & License

- Built on [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate), powered by [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia), with workflow inspiration from [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights).
- Licensed under [GNU AGPL-3.0-or-later](LICENSE). Boilerplate components retain their original MIT notice; see [NOTICE](NOTICE) and [MIT-MaaPracticeBoilerplate.txt](LICENSES/MIT-MaaPracticeBoilerplate.txt).
- **Disclaimer**: Free and open source for learning and research. Live races consume fuel and affect ratings; Gauntlet challenges may consume tickets. Use at your own risk.
