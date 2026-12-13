# MA9 · Asphalt 9 China

[简体中文](README.md) · [Published builds](https://github.com/Testiphi/MA9/releases)

MA9 automates Classic Multiplayer in the Chinese edition of Asphalt 9 on Windows with MuMu Player. It also includes a garage scanner, a car priority editor and tools for setting up a five-car Gauntlet defense. This guide describes the G56 candidate. Check the release notes for the build you downloaded.

## First run

1. Extract the complete Windows x64 distribution to a new folder. The portable build includes its runtime. Source archives and standalone `.ma9p` files cannot launch the app.
2. Enable ADB debugging in MuMu, sign in to the game and select Simplified Chinese. Use a landscape 16:9 display. Start on the home screen or the Classic Series introduction.
3. Run `MFAAvalonia.exe`. Select **官服** for resources and **安卓端** for the controller, then connect to your emulator.
4. Select **试选一辆 · 不开赛** and click **开始任务**. The preview stops at the car details screen. Check the model, rating, fuel and TouchDrive.

**Live races consume fuel and can change your rating.** For a single race, choose 经典多人 → 实机自动开赛 → 1 局（单局验证）. The 日常多人 · 实机 10 局 preset allows up to ten starts.

## Cars and fuel

Classic Multiplayer requires a live rating strictly above 90% of the fully upgraded CN rating. A car with a maximum of 4000 needs at least 3601. The current star tier's rating cap is not the benchmark. There is no separate star requirement in this mode.

The built-in strategy works without a garage scan. To customize it, open `MA9-我的车单.html` in a browser, select a league, click cars in order and drag to reorder. Export the JSON, back up the existing file and save your list as `config/mp_car_selection_strategy.json`. Preview the result before racing.

## Interruptions

- MA9 can close a recognized refill dialog after verifying its X. Before a race, it may recheck the league and token balance and try another car once. Ambiguous payments, account conflicts and unconfirmed results stop the run.
- After an unexpected exit, confirm the original game account and return to the Classic Series introduction. **继续日常 · 确认同一账号** only resumes eligible ten-race daily sessions with matching local records and no unresolved race.
- Keep `debug/sessions/` locally. Redact personal information before sharing log excerpts. Race recordings stay local by default.

G56 [completed ten consecutive Diamond races](docs/ma9-mp-g54-live.md) without manual input, including automatic switches after fuel ran out. Live refill dialogs and other leagues still need separate verification.

After G56, the source added [Trial Challenge and Weekend Duel](docs/ma9-mp-rotating-series.md). Each has completed a live single-race run. Series score targets are 34,000 for Classic, 6,000 for Trial and 3,000 for Weekend. Continuous play can ignore the score target. Only Classic offers a stop at Legend. Trial completed three consecutive races with a fuel-driven car change. Weekend stopped during matchmaking in its three-race test. Full milestone runs and consecutive Weekend races still need live verification.

## Gauntlet progress

G56 includes defense preview and five-car setup. The [attack lineup](docs/ma9-gauntlet-lineup-20261213.md) and [five-race workflow](docs/ma9-gauntlet-daily-guards-20261213.md) have only been tested offline and are outside G56. The in-game challenge button can spend a ticket before the first race. Race starts and coin refreshes default to off. An interrupted or unconfirmed race stops the workflow.

## Development

Use [setup_dev.ps1](tools/setup_dev.ps1) to prepare the Windows environment. Packaging also requires the matching native runtime, including the untracked `deps/runtime-bundle/native-cohort/host_witness_1600.dll`. Choose fresh output directories.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s agent/tests
$env:NODE_OPTIONS='--max-old-space-size=16384'
pnpm check
.\.venv\Scripts\python.exe -X utf8 tools/build_baseline_package.py --pack --output dist/MA9-local --work build/MA9-local
```

Built on [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate), powered by [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia), with workflow inspiration from [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights).

Licensed under [GNU AGPL-3.0-or-later](LICENSE). See [NOTICE](NOTICE) and the [original MIT license](LICENSES/MIT-MaaPracticeBoilerplate.txt).
