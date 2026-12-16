# MA9 · Asphalt 9 China

[简体中文](README.md) · [Published builds](https://github.com/Testiphi/MA9/releases)

MA9 automates Classic Multiplayer in the Chinese edition of Asphalt 9 on Windows with MuMu Player. It also includes a garage scanner, a car priority editor and tools for setting up a five-car Gauntlet defense. This guide describes the current source tree. Check the release notes for the build you downloaded.

## First run

1. Extract the complete Windows x64 distribution to a new folder. The portable build includes its runtime. Source archives and standalone `.ma9p` files cannot launch the app.
2. Enable ADB debugging in MuMu, sign in to the game and select Simplified Chinese. Use a landscape 16:9 display. Start on the home screen or the Classic Series introduction.
3. Run `MFAAvalonia.exe`. Select **官服** for resources and **安卓端** for the controller, then connect to your emulator.
4. Open **自定义** and leave only **多人上** checked. Click its gear, choose **仅选车预演** and start the task. The preview stops at car details so you can check the model, rating, fuel and TouchDrive.

**Live races consume fuel and can change your rating.** The three tabs in v1.0.0-beta.4 are 一键持续运行 (one-click continuous run), 自定义 (custom) and 车库扫描 (garage scan). Continuous runs wake-up, Weekend, Trial, Classic and Daily Car Loot in order. Custom adds an unchecked Gauntlet task before loot. To run one event, uncheck the others. Loot loops until stopped or a safety check fails. Use the add-task button to run 里程碑刷满 separately for fuel rotation across multiplayer events.

The local r2 test build adds Class Cups before Daily Car Loot in the one-click queue. Car Hunt is optional and uses the tickets left after the cups. Both use existing tickets and fuel by default. In Custom, both start unchecked in preview mode. See the [daily event guide in Chinese](docs/ma9-daily-events-20261215.md) for ticket and reward checks.

## Cars and fuel

Classic Multiplayer prefers a live rating strictly above 90% of the fully upgraded CN rating. If no qualifying car is available, automatic selection can revisit a lower-rated car after verifying its identity and rating. The current star tier's rating cap is not the benchmark. There is no separate star requirement in this mode.

The built-in strategy works without a garage scan. To customize it, open `MA9-我的车单.html` in a browser, select a league, click cars in order and drag to reorder. Export the JSON, back up the existing file and save your list as `config/mp_car_selection_strategy.json`. Preview the result before racing.

## Daily Car Loot

In 自定义, select 车辆战利品 and leave it last in the queue. MA9 checks that entry costs zero tickets, reads the track on the loading screen and switches cars as fuel runs out. On 信仰之跃 (Leap of Faith), a fully starred KTM X-BOW GTX rated 1738 automatically uses a dedicated route. Other ratings and cars keep their usual routes.

## Interruptions

- MA9 can close a recognized refill dialog after verifying its X. Before a race, it may recheck the league and token balance and try another car once. Ambiguous payments, account conflicts and unconfirmed results stop the run.
- After an unexpected exit, confirm the original game account and return to the Classic Series introduction. Resolve any pending race before restarting. Completed milestones are skipped.
- Keep `debug/sessions/` locally. Redact personal information before sharing log excerpts. Race recordings stay local by default.

G56 [completed ten consecutive Diamond races](docs/ma9-mp-g54-live.md) without manual input, including automatic switches after fuel ran out. Live refill dialogs and other leagues still need separate verification.

After G56, the source added [Trial Challenge and Weekend Duel](docs/ma9-mp-rotating-series.md). Each has completed a live single-race run. Series score targets are 34,000 for Classic, 6,000 for Trial and 3,000 for Weekend. Continuous play can ignore the score target. Only Classic offers a stop at Legend. Trial completed three consecutive races with a fuel-driven car change. Weekend stopped during matchmaking in its three-race test. Full milestone runs and consecutive Weekend races still need live verification.

## Gauntlet

In 自定义, enabling 擂台 selects live defense and attack by default. Choose 下防（进组即停） for defense only. Qualification submission and ticket purchases are separate opt-ins. A challenge can consume a ticket before the first race. Confirm the game state before restarting after any interruption.

Scheduled defense, coin refreshes and ticket purchases are off by default. To schedule a run, choose 按时执行 and start the queue. MA9 waits until earlier tasks finish and uses the computer's local time. Stopping the queue cancels the wait. The task does not restart itself. The local r2 test build also offers 到点只打明确下防（保票）. It reserves tickets when no eligible opponent has at least three Class C or D cars in a verified lineup of five. It disables refreshes and ticket purchases. The CN Gauntlet day resets at 08:00 Beijing time.

## Development

Use [setup_dev.ps1](tools/setup_dev.ps1) to prepare the Windows environment. Packaging also requires the matching native runtime, including the untracked `deps/runtime-bundle/native-cohort/host_witness_1600.dll`. Choose fresh output directories.

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s agent/tests
$env:NODE_OPTIONS='--max-old-space-size=16384'
pnpm check
.\.venv\Scripts\python.exe -X utf8 -B tools/build_baseline_package.py --pack --output dist/MA9-local --work build/MA9-local
```

Built on [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate), powered by [MaaFramework](https://github.com/MaaXYZ/MaaFramework) and [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia), with workflow inspiration from [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights).

Licensed under [GNU AGPL-3.0-or-later](LICENSE). See [NOTICE](NOTICE) and the [original MIT license](LICENSES/MIT-MaaPracticeBoilerplate.txt).
