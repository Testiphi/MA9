# MA9

English · [简体中文](README.zh-CN.md)

MA9 is an automation suite for the Chinese version of *Asphalt 9* (*Asphalt Legends Unite CN*), powered by [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) on Windows + MuMu Player.

The **all-9-league Classic Multiplayer autonomous loop** has passed progressive unattended live endurance testing up to 10 consecutive races (0 manual interventions, 0 blue tokens spent). It ships with the **261-track TouchDrive Strategy Format v2 bundle** (83 Gauntlet + 178 Multiplayer across all 22 cities), customizable 9-league smart car priority with full-star reverse fallback, dynamic milestone reward selection, auto-stop targets, live session telemetry, and compact anonymized `ma9-race-tape-v2` recording. The project is now ready for broader live testing and distribution; Gauntlet (Duel) five-car weak defense setup, map/lineup planning, and daily FSM modules are also built in and offline-verified while full live Gauntlet runs are staged next.

---

## Highlights

### 1. Classic Multiplayer Universal Column (All 9 Leagues, Live-Verified)
- **All 9 Leagues Auto-Adapted**: Supports Bronze through Legend (including Emerald, demotion-protection handling, and weekend 4-card hub layouts), with optional manual league lock under Advanced Settings.
- **261-Track TouchDrive Strategy v2 + Visual Smart-Drive Fallback**:
  - Automatically recognizes bilingual CN/EN pre-race track banners across all 22 cities and executes progress%-driven drifting, nitro management, and route switches with an aerial/ramp mis-tap guard.
  - Falls back smoothly to visual minimap curve & nitro-bar smart driving whenever a track is unmatched or progress stalls, logging unmatched CN track names to `debug/mp_unmatched_tracks.jsonl` for alias backfill.
- **Fast Smart Car Selection & Custom Priority Lists**:
  - Ships with a 9-league priority strategy (`data/sources/mp_car_selection_strategy.json`). Users can enter quick inline priority cars directly in the GUI or place persistent overrides at `config/mp_car_selection_strategy.json`.
  - Features 0-swipe fast viewport reuse, full-star reverse fallback, automatic "Owned Only" & TouchDrive verification, lower-league fallback, and strict blocking of Star-Up / Unlock / Blueprint / Blue-Token Refill prompts.
- **Target Auto-Stop Rules**: Stop by round count (`1 / 3 / 5 / 10 / 20 / 50 / 999 continuous / custom`) or automatically upon reaching a target **league, rating, milestone score, leaderboard rank (≤ target), or combined league/rank rule**.
- **23-Class Common Popup Dismisser & Dynamic Reward Picker**:
  - Safely handles promos, season carousels, mechanic tips, disconnect results, CN in-race pause menus, free Hall-of-Fame / season rewards, promotion/demotion prompts, and "Miss Out" prompts.
  - On milestone "Dynamic Reward / Choose One" screens, automatically avoids maxed blueprints showing the red trade-coin badge ("交易价格"), picking the leftmost non-red card by default, with custom car-name priority and fixed-slot options.
- **Hard Blue-Token Zero-Spend Guard & Multi-Round Self-Healing**:
  - Hard-blocks blue-token, voucher, and real-money purchase prompts as well as paid fuel/ticket refills — never spends blue tokens automatically.
  - Automatically self-heals transient server/network errors and settlement stalls up to a configurable retry limit while aborting immediately on concurrent-login conflicts or uncloseable purchase modals.
- **Live Session Statistics & Compact `ma9-race-tape-v2` Telemetry**:
  - Streams concise per-round summaries into MFAAvalonia's live log pane and persists detailed metrics to `debug/mp_session_stats.json` (total & healthy uptime, matches/h, coins/h, league/rating/milestone/rank deltas, win & podium rates, strategy match rate, and 0-spend blue-token audit).
  - Records privacy-safe anonymized `ma9-race-tape-v2` sparse tapes locally to `debug/race_tapes/mp_tapes.jsonl` (track, car name/rank/stars, strategy SHA-12 fingerprint, finish time/rank, 2% progress-split nitro curves, and control-transition events; ~0.6–1.2 KB gzipped per race; zero UID/account info). Remote HTTPS upload is strictly opt-in and disabled by default.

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
3. Use a 16:9 landscape resolution (e.g., `1280×720` or `1600×900`; controller short side is scaled to 720).
4. Start from the game home screen or Classic World Series intro page.

### 3. First Run
1. Launch `MFAAvalonia.exe` from the extracted folder.
2. Confirm Resource = **`官服`**, Controller = **`安卓端`**, select your running MuMu instance, and wait until the log reports connected.
3. **`经典多人模式（全 9 段位自动循环）`** is checked by default on the left:
   - **Safe dry-run first**: Set **运行模式** to **`仅选车预演`** and click **开始任务** — MA9 selects an eligible car, ensures TouchDrive is ON, and stops cleanly on the vehicle detail screen without starting a race.
   - **Live racing**: Switch **运行模式** back to **`实机自动开赛`**, run **`3 局（快速试跑）`** first to verify full race + settlement flow, then scale up to **`10 局`** or **`持续挂机（999 局）`** with optional auto-stop targets.
   - Toggle **`展开高级设置`** at the bottom of Task Settings whenever you want league locking, fine-grained driving/selection switches, retry limits, or Race Tape v2 settings.

### 4. Customizing Car Priority
- **Quick inline override**: Set **选车方案** to **`自定义优先车`** and enter comma-separated English model keywords (e.g., `E-R9, REVUELTO, SPEIRLING, PANTHER`).
- **Persistent 9-league config**: Copy `data/sources/mp_car_selection_strategy.json` to `config/mp_car_selection_strategy.json` and edit your per-league rankings; `config/` takes precedence and survives package updates.

### 5. Bug Reports & Logs
If you hit a stall, unrecognized track, or unexpected stop, keep the package's `debug/` directory and include:
- Emulator version, resolution, and screen where the issue occurred;
- `debug/mp_session_stats.json`, `debug/mp_loop_run_live.json`, `debug/mp_unmatched_tracks.jsonl`, and `debug/maafw.log` / `debug/on_error` captures.
- Review logs for local paths or in-game nicknames before posting publicly (`debug/race_tapes/mp_tapes.jsonl` is anonymized and contains no account/UID fields).

---

## Current Scope & Known Boundaries
- **Classic Multiplayer**: Verified end-to-end across all 9 leagues up to 10 unattended races. Of the 178 Multiplayer tracks, 53 carry verified CN names and 125 newer-city tracks currently match via official EN names/aliases; unrecognized CN banners fall back cleanly to visual smart-drive and are logged for alias backfill.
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
