<div align="center"><!-- markdownlint-disable-line MD041 -->

# MA9

<strong>Open-source Automation Assistant for Asphalt 9 (China Edition)</strong>

Run MA9 directly on an Android arm64 phone or tablet without a PC or root, or use the Windows x64 app with [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and MuMu Player.<br>
Automate Multiplayer milestones, Daily and Season events, Daily Car Loot and Gauntlet runs. Preview car selection without racing. Purchases are off by default.

[简体中文](README.md) · [Detailed Guide (ZH)](README.zh-CN.md) · [Releases](https://github.com/Testiphi/MA9/releases)

</div>

## Quick Start

Set the mainland China game client to **Simplified Chinese** and play in **full-screen landscape**. Finish game updates and sign in before starting.

The **Android arm64 app** runs directly on your phone or tablet.

1. Install `MA9-*.apk` from [Releases](https://github.com/Testiphi/MA9/releases). Follow the four setup steps to enable touch input, allow the overlay, grant screen capture and set up background operation. On Android 14 or later, share the **entire screen**. Allow unrestricted battery use and lock MA9 in Recent Apps where available.
2. In **自动优选 (Auto)**, you can start with the MA9 accessibility service alone. It injects gestures and listens for Volume Down without reading window contents. Screen capture needs separate consent. If you also authorize Shizuku (root or shell) or Stellar, Auto prefers that connection and falls back to accessibility when available.
3. MA9 detects [14 supported game packages](docs/open-beta-guide.md#核对游戏渠道), counting coexisting variants separately. If several are installed, pick one under **游戏渠道**. Avoid split screen and floating game windows.
4. In the overlay, choose **车辆战利品 → 选车预演** to preview Daily Car Loot. Check the car before trying one **0票实车** race. With accessibility enabled, press **Volume Down** to stop. The red overlay button and notification also stop a run.

The **Windows x64 app** requires MuMu Player with local ADB debugging enabled.

1. Download the Windows x64 portable release from [Releases](https://github.com/Testiphi/MA9/releases) and extract it to a **new folder** (source archives and standalone `.ma9p` files cannot launch the app).
2. Sign in to the game in MuMu, finish updates, and leave the game on the Home screen or Multiplayer intro.
3. Launch `MFAAvalonia.exe`, choose **默认** for resources (or select your channel if multiple clients are installed) and **安卓端** for the controller, then connect to your emulator.
4. For your first check, open **自定义 (Custom)**, leave only **多人上 (Classic)** checked, click its gear icon, switch to **仅选车预演 (Preview only)**, and start. MA9 stops on the car details screen so you can verify the car, rating, fuel, and TouchDrive without racing.

> [!IMPORTANT]
> **Before racing**, check the run mode. On Windows, **一键持续运行** and **自定义** run live races by default (consuming fuel and affecting rating). **擂台 (Gauntlet)** is unchecked by default; once enabled, it runs live and challenging an opponent may consume tickets.

## Key Features

- **Android display support** covers 16:9, 16:10 and 20:9 displays, camera cutouts and 100%–150% system font scaling. OCR runs locally without uploading frames. Multi-touch accessibility gestures let MA9 choose a route while holding a drift and apply nitro after release.
- **Task queues** on Android let you rename or reorder pending tasks without interrupting the current race. Unchecking the active task stops it. On Windows, **一键持续运行** runs Weekend Duel, Trial Challenge, the top Multiplayer series, Daily Cups and Daily Car Loot in sequence.
- **Multiplayer milestones** are set by default to 34,000 for the top series, 6,000 for Trial Challenge and 3,000 for Weekend Duel. Set a league target or use **里程碑刷满** to switch events when cars run out of fuel.
- **Car selection** in the top series favors cars above 90% of their maximum rank in the China edition. Set priorities in the desktop car list editor or mix slot ranges and individual positions, such as `1-20,25`. MA9 taps the car body to avoid the blueprint panel on the right.
- **Daily Car Loot** skips old cards without a countdown, verifies zero ticket cost before starting and checks the coin balance after racing. Standalone Daily Cups, Car Hunts, Daily Condition Events, Special Events and Weekend Rampage default to preview. Treasure Hunt and free reward collection are also available.
- **Routes and rules** can be shared or updated without reinstalling the app. Import or export `MA9R1` route codes under **工具** in the Android overlay. Update event and track rules online or import a trusted `.ma9p` file offline. MA9 checks the contents before applying the update.
- **Gauntlet** supports defense setup, Sunday entry and consecutive attacks. Lineup suggestions use your typical times and consistency on each track. You can also scan and export your garage.
- **Spending controls** are on by default. MA9 avoids fuel and ticket purchases, reward ads and paid opponent refreshes. It blocks cash offers and unauthorized token purchases before tapping, stops on unexpected token loss and prevents a second start while the previous race remains unresolved.

## Custom Car Lists & Privacy

- **Car priority editor**: Open `MA9-我的车单.html` in desktop Edge or Chrome, click **读取 MA9** to select your distribution folder, reorder cars, then click **写入 MA9** (automatically backs up the old config in `config/`). If folder write is unavailable, click **导出车单 ↓** and save the JSON as `config/mp_car_selection_strategy.json`.
- Export **Android diagnostics** from the overlay under **日志 → 导出诊断包(.zip)**. The redacted `ma9-diag-*.zip` includes environment checks, recent task history and available race start records. Review any included images before sharing.
- For **desktop diagnostics**, run `python -X utf8 tools/export_issue_report.py` from the source directory to export a redacted report. Local stop summaries and logs live under `debug/player-stop.json` and `debug/sessions/`. Race tapes stay local by default. **Do not publicly upload raw logs, full `config/` files, personal garage files, race tapes, or unredacted screenshots.**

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
