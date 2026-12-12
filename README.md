# MA9

English · [简体中文](README.zh-CN.md)

MA9 is an automation suite for the Chinese version of *Asphalt 9* (*Asphalt Legends Unite CN*), powered by [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) on Windows + MuMu Player.

Classic Multiplayer supports all nine leagues and ships with 178 Multiplayer and 83 Gauntlet TouchDrive v2 strategies. Features include car priorities, dynamic rewards, target stops and local session reports. Validation across all leagues, ten consecutive completed cycles and endurance testing remain open. See the [Multiplayer validation record](docs/mp-reliability-20261212.md).

**December 12 progress**  A previous build completed five consecutive cycles. The higher car qualification thresholds passed a separate three-race run. The current version also limits repeated visual route switches. [Validation](docs/mp-reliability-20261212.md) · [Car planner and data experiments](docs/mp-data-and-garage-20261212.md) · [Packaging and dashboard](docs/ma9-packaging.md)

---

## Highlights

### 1. Classic Multiplayer (all nine leagues)
- **All 9 Leagues Auto-Adapted**: Supports Bronze through Legend (including Emerald, demotion-protection handling, and weekend 4-card hub layouts), with optional manual league lock under Advanced Settings.
- **261-Track TouchDrive Strategy v2 + Visual Smart-Drive Fallback**:
  - Automatically recognizes bilingual CN/EN pre-race track banners across all 22 cities and executes progress%-driven drifting, nitro management, and route switches with an aerial/ramp mis-tap guard.
  - Falls back smoothly to visual minimap curve & nitro-bar smart driving whenever a track is unmatched or progress stalls, logging unmatched CN track names to `debug/mp_unmatched_tracks.jsonl` for alias backfill.
- **Fast Smart Car Selection & Custom Priority Lists**:
  - Ships with a 9-league priority strategy (`data/sources/mp_car_selection_strategy.json`). Users can enter quick inline priority cars directly in the GUI or place persistent overrides at `config/mp_car_selection_strategy.json`.
  - Features 0-swipe fast viewport reuse, full-star reverse fallback, automatic "Owned Only" & TouchDrive verification, lower-league fallback, and strict blocking of Star-Up / Unlock / Blueprint / Blue-Token Refill prompts.
  - Cars may have at most one missing star and must reach 90% of their fully upgraded CN rating. Detail and pre-start checks remain mandatory. The optional 跨页按车单查找 mode searches up to eight pages per league and rechecks priority candidates before tapping.
- **Target Auto-Stop Rules**: Stop by round count (`1 / 3 / 5 / 10 / 20 / 50 / 999 continuous / custom`) or automatically upon reaching a target **league, rating, milestone score, leaderboard rank (≤ target), or combined league/rank rule**.
- **23-Class Common Popup Dismisser & Dynamic Reward Picker**:
  - Safely handles promos, season carousels, mechanic tips, disconnect results, CN in-race pause menus, free Hall-of-Fame / season rewards, promotion/demotion prompts, and "Miss Out" prompts.
  - On milestone "Dynamic Reward / Choose One" screens, automatically avoids maxed blueprints showing the red trade-coin badge ("交易价格"), picking the leftmost non-red card by default, with custom car-name priority and fixed-slot options.
- **Hard Blue-Token Zero-Spend Guard & Multi-Round Self-Healing**:
  - Hard-blocks blue-token, voucher, and real-money purchase prompts as well as paid fuel/ticket refills — never spends blue tokens automatically.
  - Retries transient network and pre-race navigation failures within the configured budget. Login conflicts, spending prompts, unknown results and settlement timeouts stop the run. Start commands are capped at the requested round count.
- **Live Session Statistics & Compact `ma9-race-tape-v2` Telemetry**:
  - Reports distinguish start commands, confirmed entries, race exits, confirmed results and completed cycles. Only a confirmed result followed by settlement and return counts toward the target. Multi-frame balance samples track observed increases and decreases separately. Missing readings yield unknown totals. Sampling cannot rule out transactions between observations.
  - Each run writes a summary, rounds, events and optional v2 tapes under `debug/sessions/<session_id>/`. Latest reports and `debug/race_tapes/mp_tapes.jsonl` remain available. Tapes include car rating, recognized track, strategy fingerprint, progress and controls. Uploads default to off. The bounded background queue may lose pending deliveries on exit.

### 2. Gauntlet (Duel) & Garage Utilities
- **Gauntlet 5-Car Weak Defense Setup**: Preview or automatically assign the five lowest-rank owned cars in D/C/B/A/S/R class without starting a match.
- **Offline Gauntlet Strategy & FSM Modules**: 354-vehicle CN catalog (`data/generated/vehicle_catalog.json`), 83-track × 2-zone × 4-tier strategy snapshot (`data/generated/duel_mea_strategy.json`), 5-map OCR layout parser (`mea_map_layout.py`), BO5 Maximin solver (`mea_strategy.py`), and daily FSM (`gauntlet_daily_fsm.py`).
- **User Garage Auto-Scan & Export**: Automatic garage scrolling capture, offline OCR export, and cumulative merging across scans.
- **General Utilities**: Simplified Chinese language switcher, common popup cleaner, concurrent-login recovery, read-only MP status diagnostics, and read-only MP track banner recognition test.

---

## Download & Quick Start

### 1. Extract the Portable Package
Download the Windows x64 release package (`MA9-baseline`) from [GitHub Releases](https://github.com/Testiphi/MA9/releases) and extract it fully to a local folder. Do not run it inside the archive or use the repository Source code archive instead. Everything (MFAAvalonia UI, MaaFramework, and standalone Python Agent) is bundled — **no Python or VS Code installation required**.

### 2. Emulator Preparation
1. Install **MuMu Player** (MuMu 12 / v5+ recommended) and enable **ADB debugging** in emulator settings.
2. Sign in to *Asphalt 9* (CN), set the game language to **Simplified Chinese**, and close third-party overlays covering the game window.
3. Use a 16:9 landscape resolution (e.g., `1280×720` or `1600×900`; controller short side is scaled to 720). Garage scans require native MuMu 1600×900 or 1920×1080 using EmulatorExtras.
4. Start from the game home screen or Classic World Series intro page.

### 3. First Run
1. Launch `MFAAvalonia.exe` from the extracted folder.
2. Confirm Resource = **`官服`**, Controller = **`安卓端`**, select your running MuMu instance, and wait until the log reports connected.
3. Open **常用任务**. Choose tasks on the left, edit settings in the center and review the live view and log on the right. Only **经典多人** is checked initially. **仅选车预演** selects a car and stops on its detail page for fuel, star and TouchDrive checks.
4. **车辆星级** supports the priority file, full stars, one missing star, a four- or five-star minimum, or a custom minimum and maximum gap. With a minimum of four and a gap of one, 4/6 is skipped while 4/5 and 5/6 qualify.
5. **实机自动开赛** reveals the round limit, target stops, route strategy and reward preferences. The live default is one race. Racing uses fuel and can change your rating. **展开高级设置** includes league locking, lower-league fallback, driving controls, retries and tapes.
6. Use **满星车预演** for a full-star preview or **多人自检** for diagnostics. The plus button creates a separate configuration. Check enabled tasks, mode and limits when switching or importing profiles. Automatic version checks are disabled in the local distribution because it has no registered update channel.

### 4. Customizing Car Priority
- **Quick inline override**: Set **选车方案** to **`自定义优先车`** and enter comma-separated English model keywords (e.g., `E-R9, REVUELTO, SPEIRLING, PANTHER`).
- **Persistent 9-league config**: Copy `data/sources/mp_car_selection_strategy.json` to `config/mp_car_selection_strategy.json` and edit your per-league rankings; `config/` takes precedence for local overrides. Keep your previous package when upgrading and migrate your own priority file as needed.

### 5. Bug Reports & Logs
Keep the package’s `debug/` directory locally. Redact account details, screenshots and custom endpoints before sharing diagnostics.
- Emulator version, resolution, and screen where the issue occurred;
- `debug/mp_session_stats.json`, `debug/mp_loop_run_live.json`, `debug/mp_unmatched_tracks.jsonl`, and `debug/maafw.log` / `debug/on_error` captures.
- Review logs for local paths or in-game nicknames before posting publicly (`debug/race_tapes/mp_tapes.jsonl` is anonymized and contains no account/UID fields).

---

## Current Scope & Known Boundaries
- The longest successful historical task completed five consecutive cycles. A ten-race run stopped during its final settlement. Historical evidence covers Bronze, Platinum and Emerald. Of 178 Multiplayer strategies, 53 have Chinese primary names and 167 have a Chinese name or alias. The files mark zero Multiplayer and 28 Gauntlet strategies as `verified_live`.
- **Special MP / Weekend Series**: Weekend 4-card hub layout is supported for navigating to Classic Series; automated rotation into Special/Weekend series will follow in a later release.
- **Gauntlet (Duel)**: 5-car weak defense setup is ready for live use; full attack/daily Gauntlet automation is offline-verified and will be enabled for staged live testing after broader Multiplayer testing stabilizes.

---

## Development & Packaging

Set up the Windows dev environment with `.\tools\setup_dev.ps1` (dependencies in `agent/requirements*.txt`).

### Run the Offline Regression Suite
```powershell
./.venv/Scripts/python.exe -X utf8 -m unittest discover -s agent/tests
```

### Build the Portable Windows x64 Baseline Package
```powershell
./.venv/Scripts/python.exe -X utf8 tools/build_baseline_package.py --force
```
The builder compiles `ma9-agent.exe` via PyInstaller, pins and verifies all native MaaFramework DLL hashes, validates `interface.json` and all pipelines against official JSON Schemas, checks every custom action registration, and enforces zero personal-data or machine-path leaks. Output lands in `dist/MA9-baseline/`.

| Path | Contents |
| --- | --- |
| `agent/ma9_agent/` | Core runtime modules (9-league MP loop, 23-class popup dismisser, blue-token guard, TD Strategy v2 controller/HUD, 22-city track recognizer, session stats & Race Tape v2, Gauntlet parser/planner/FSM) |
| `assets/resource/pipeline/` | MaaFramework pipelines (`mp_universal.json`, navigation, Duel defense, recovery) |
| `data/generated/` | 354-vehicle catalog, 83 Gauntlet + 178 MP + 261 combined Strategy v2 bundles, HUD digit templates |
| `data/sources/` | Customizable 9-league car priority config (`mp_car_selection_strategy.json`), track aliases, source tables |
| `tools/` | Standalone baseline package builder (`build_baseline_package.py`), selection GUI, offline checkers |

---

## Credits & License

MA9 is built on [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate), powered by [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia), and inspired by [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights) in task UX, runtime state handling, and scheduling design.

Released under [GNU AGPL-3.0-or-later](LICENSE). Components derived from MaaPracticeBoilerplate retain their original MIT license notices; see [NOTICE](NOTICE) and [LICENSES/MIT-MaaPracticeBoilerplate.txt](LICENSES/MIT-MaaPracticeBoilerplate.txt).
