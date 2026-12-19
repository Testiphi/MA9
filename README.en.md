<div align="center">

# MA9

**Open-source Automation Assistant for Asphalt 9 (China Edition)**

Built with image recognition and [MaaFramework](https://github.com/MaaXYZ/MaaFramework) for Windows x64 and MuMu Player.<br>
Automates Multiplayer milestones, Daily Car Loot, Garage export, and Gauntlet routines — **zero-spend guards by default, race-free preview mode, and local-only data.**

[简体中文](README.md) · [Detailed Guide (ZH)](README.zh-CN.md) · [Releases](https://github.com/Testiphi/MA9/releases)

</div>

## Features

- **One-click continuous run & custom queue**: Wakes the game, handles Huawei launch ads, takes over in-progress races, and runs Weekend, Trial, the rotating top multiplayer event, Daily Cups with existing tickets, and zero-ticket Daily Car Loot in order in the current source build. Use **自定义 (Custom)** to run individual events or include Gauntlet.
- **Multiplayer automation**: Supports the rotating top event (34,000), Trial Challenge (6,000), and Weekend Duel (3,000) with 261 built-in track strategies and general smart driving fallback, league stop targets, dynamic rewards (picking unowned blueprints first from the left to avoid red coins), and cross-event fuel rotation (`里程碑刷满`).
- **Smart car selection & offline car planner**: The top multiplayer event prefers cars strictly above 90% of the CN max rank without extra star limits, supports optional numeric slot fallback, and can fall back to lower-rated cars after re-verifying details. Includes `MA9-我的车单.html` to filter, drag-reorder, and directly read/write priorities.
- **Season & Daily Condition Events**: Covers Daily Cups, Car Hunts, reusable Daily Condition Events (`条件赛事`, automatically discovering active condition-reward holiday/limited events, skipping star-locked cards, and adapting 360°/Shockwave routes), multi-stage Special Events (`特殊赛事` & `N74称霸`), and Season Weekend Rampage (`周末爆冲（赛季）`, isolated from MP Weekend Showdown) — all defaulting to race-free preview and zero unauthorized ticket refills.
- **Daily Car Loot**: Verifies zero ticket cost before starting, detects tracks on the loading screen, and switches cars by remaining fuel. A fully starred KTM X-BOW GTX automatically uses dedicated routes on 喧闹铁路, 信仰之跃, and 东方巴黎.
- **Treasure Hunt & Free Rewards**: `狂飙寻宝` claims completed mission coins and tosses up to 3 existing random coins per day without touching paid skips or coin purchases; `免费福利` claims allowlisted free Shop packs (excluding Drive Syndicate), Daily Goals, Club Milestones, and Legend Pass free tiers while archiving star-up/unlock screenshots locally.
- **Garage scan & Gauntlet**: Supports fast and deep garage scans for local export; supports scheduled Gauntlet defense, qualification, Sunday late-entry hold (`卡擂台（周日进组）`), scanned-garage lineup selection, expert speed-car strategies on four designated tracks, and continuous attacks toward 22 daily gloves. Scheduling, coin refreshes, and ticket purchases are off by default.
- **Ultrawide compatibility & zero-spend guards**: Supports `16:9` through ultrawide full-screen MP track banner and milestone boundary recognition, no-progress HUD smart-drive takeover, and a zero-`maa` Android host port layer. Never refills fuel, buys tickets, or spends coins to refresh opponents by default. Stops and preserves local logs on ambiguous payments, account conflicts, or unconfirmed results.

## Quick Start

> **Requirements**: Windows x64, MuMu Player with local ADB debugging enabled, game set to **Simplified Chinese** in **16:9 landscape**.

1. Download the Windows x64 portable release from [Releases](https://github.com/Testiphi/MA9/releases) and extract it to a **new folder** (source archives and standalone `.ma9p` files cannot launch the app).
2. Sign in to the game in MuMu, finish updates, and leave the game on the Home screen or Classic Series intro.
3. Launch `MFAAvalonia.exe`, choose **默认** for resources and **安卓端** for the controller, then connect to your emulator. With multiple clients installed, select your channel in the resource list.
4. For your first check, open **自定义 (Custom)**, leave only **多人上 (Classic)** checked, click its gear icon, switch to **仅选车预演 (Preview only)**, and start. MA9 stops on the car details screen so you can verify the model, rating, fuel, and TouchDrive without racing.

> **Note**: **一键持续运行** and **自定义** run live races by default, which consume fuel and affect rating. Enabling **擂台 (Gauntlet)** runs live by default and challenging an opponent may consume tickets. Check the release notes for your specific build.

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
