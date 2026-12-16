<div align="center">

# MA9

**《狂野飙车 9》国服自动化助手**

基于图像识别与 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 构建，面向 Windows 与 MuMu 模拟器。<br>
将多人里程碑、车辆战利品、车库整理与擂台日常交给自动化流程，同时保留选车预演与消费保护。

<div>
  <img alt="platform" src="https://img.shields.io/badge/platform-Windows%20x64-blueviolet">
  <a href="https://github.com/Testiphi/MA9/releases"><img alt="release" src="https://img.shields.io/github/v/release/Testiphi/MA9?include_prereleases"></a>
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/github/license/Testiphi/MA9"></a>
  <a href="https://github.com/Testiphi/MA9/stargazers"><img alt="stars" src="https://img.shields.io/github/stars/Testiphi/MA9?style=social"></a>
</div>

<br>

[Releases 下载](https://github.com/Testiphi/MA9/releases) · [详细使用指南](README.zh-CN.md) · [擂台与多人指南](docs/ma9-player-gauntlet-guide-20261213.md) · [English](README.en.md)

</div>

## 快速上手

运行环境为 **Windows x64** 和 **MuMu 模拟器**。请开启 ADB 调试，将游戏设为**简体中文、16∶9 横屏**。

1. 前往 [Releases](https://github.com/Testiphi/MA9/releases) 下载 Windows x64 完整分发包，解压到新目录。包内已包含运行环境，无需安装 Python。GitHub 自动生成的 Source code 和单独的 `.ma9p` 归档不能直接启动。
2. 在 MuMu 中登录游戏并完成更新，首次核对时先停在游戏主页或经典系列赛介绍页。
3. 启动 `MFAAvalonia.exe`，资源选择**官服**，控制器选择**安卓端**，连接正在运行的模拟器。「官服」仅作资源名，游戏渠道在「开始唤醒」中选择。
4. 首次建议打开**自定义**，只勾选**多人上**。点该行齿轮，将运行方式改为**仅选车预演**，再点击开始任务。程序会停在车辆详情页，方便核对车型、性能分、余油和 TouchDrive 状态，无需提前扫描车库。

> [!IMPORTANT]
> **公开版试跑提示**　从 `v1.0.0-beta.4` 起，「持续运行」更名为「一键持续运行」。该入口和「自定义」默认会真实发车，首次预演请先取消其他勾选。擂台默认不勾选，勾选后默认实战。<br>
> 仍在使用 `v1.0.0-beta.2` 的玩家，首次核验请只勾选「多人运行时数据自检（Agent）」。该版本没有选车预演，两项「多人循环试跑」都会真实发车。其他版本请以对应 [Release 说明](https://github.com/Testiphi/MA9/releases) 为准。

## 核心功能

- **一键持续运行与自定义**　自动唤醒游戏，识别到比赛时接管驾驶。完成结算后依次跑多人右、中、上，最后持续刷车辆战利品。新版测试包的一键队列会在战利品前先跑杯赛蓝币，寻车可手动勾选。自定义保留原有五项勾选，车库扫描保留独立入口。
- **多人赛事自动化**　周末对决（多人右，3000 分）未开放时跳过，接着跑试驾挑战（多人中，6000 分）和经典系列赛（多人上，34000 分）。已结束的赛事默认保留奖励。想冲段，可在多人上设置目标段位。想缺油先换项、再统一等回油，可单独添加「里程碑刷满」。
- **智能选车与自定义车单**　经典多人优先选择当前性能分**严格高于国服满改分 90%** 的车辆。例如满改 4000 分时，优先选择 3601 分及以上的车，不额外限制星级。没有达标车时，智能选车可回找并复核较低分车辆。打开包内 `MA9-我的车单.html`，即可按段位筛选、拖动排序并导出车单。
- **每日车辆战利品**　确认零票后发车，自动识别赛道、按余油换车并统计金币收益。满星 KTM X-BOW GTX 跑「喧闹铁路」「信仰之跃」和「东方巴黎」时会自动匹配跑法，无需手动选图。
- **选车顺位兜底**　战利品、寻车、杯赛和三项多人任务可用本机列表顺位协助找车。默认关闭，仍须核对车型和油量。详见 [顺位设置](docs/ma9-car-slots.md)。
- **N74 称霸（测试版）**　独立入口默认预演。按单人条件和剩余票油自动推进，遇到门槛会优先回补能一场完成多项的阶段。跳过排名赛，不买油。详见 [N74 使用与续跑](docs/ma9-n74-20261216.md)。
- **寻车赛事与杯赛蓝币（测试版）**　一键默认用现有票跑杯赛，按未完成的指定车胜场选车。勾选寻车后用余票跑当期活动车。两项共用活动票，默认不买票、不买油。自定义里两项默认关闭、只预演，也可单独领旧排名奖励。详见[试跑说明](docs/ma9-daily-events-20261215.md)。
- **个人车库与擂台**　支持扫描已拥有车辆、识别并导出个人车库。擂台支持定时下防、资格赛进组与连续进攻，目标为每日 22 个手套。定时、提交资格赛、金币刷新和购票默认关闭。点击挑战就可能消耗对决券。
- **开始唤醒与消费保护**　支持多渠道唤醒、华为启动广告处理和局内智能驾驶。默认不补油、不购票、不用金币刷新对手。遇到不明消费提示、账号冲突或无法确认的结算时，程序会停止并保留本地记录。

## 常用入口速览

| 目标 | 推荐入口 | 说明 |
| --- | --- | --- |
| 首次核对 | **自定义 → 多人上 → 仅选车预演** | 只勾选多人上，试选一辆车，不开赛、不耗油 |
| 刷多人后持续攒金币 | **一键持续运行** | 唤醒 → 多人右、中、上 → 杯赛蓝币（新版测试包）→ 车辆战利品。不含擂台 |
| 刷单项或冲段 | **自定义 → 多人上 / 多人中 / 多人右** | 勾选目标赛事，限段在多人上的「停止条件」里设置 |
| 跨赛事轮转，刷满即停 | **自定义 → 添加任务 → 里程碑刷满** | 单独勾选该任务，详见[轮转与等待规则](docs/ma9-all-milestones.md) |
| 只刷金币 | **自定义 → 车辆战利品** | 可保留开始唤醒，取消其他赛事。默认持续运行，建议排在最后 |
| 试跑限时每日赛事 | **自定义 → 杯赛蓝币 / 寻车赛事** | 测试版可用。首次只勾选一项，核对选车后再设实战场数。默认不买票、不买油 |
| 整理车库车单 | **车库扫描** / `MA9-我的车单.html` | 导出个人车库，或调整各段位的[自定义车单](README.zh-CN.md#自定义车单) |
| 擂台下防与进攻 | **自定义 → 擂台** | 默认不勾选，只想下防时选「下防（进组即停）」 |

## 进阶文档与反馈

- [使用指南与常见问题](README.zh-CN.md)　任务队列、车单、用油方式与中断处理
- [每日车辆战利品](README.zh-CN.md#每日车辆战利品)　每周赛道、选车顺序与自动驾驶
- [多人里程碑刷满规则](docs/ma9-all-milestones.md)　跨赛事推进顺序、缺油换项与等待复查
- [擂台与多人指南](docs/ma9-player-gauntlet-guide-20261213.md)　资格赛、下防、进攻与停止条件
- [分发与本地诊断](docs/ma9-packaging.md)　本地日志、状态查询与运行配置

如遇异常，欢迎前往 [Issues](https://github.com/Testiphi/MA9/issues) 提交版本、任务名和停止位置。日志和跑图记录默认保存在本机。**请勿公开上传原始日志、截图、账号信息、跑图磁带或车库文件。**

## 参与开发

Windows 开发环境初始化见 [tools/setup_dev.ps1](tools/setup_dev.ps1)，核心逻辑位于 [agent/ma9_agent](agent/ma9_agent)，分发包任务与选项由 [tools/build_baseline_package.py](tools/build_baseline_package.py) 生成。完整打包与本机运行时要求见 [分发与本地诊断](docs/ma9-packaging.md)。

<details>
<summary>常用测试与打包命令（Windows）</summary>

```powershell
$env:PYTHONPATH='agent;.;agent/tests;tools'
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s agent/tests
$env:NODE_OPTIONS='--max-old-space-size=16384'
pnpm check
.\.venv\Scripts\python.exe -X utf8 -B tools/build_baseline_package.py --pack --output dist/MA9-local --work build/MA9-local-work
```

</details>

## 鸣谢与声明

- **致谢**　项目基于 [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate) 创建，由 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 与 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) 驱动，任务组织与交互体验参考 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights)。
- **开源许可**　采用 [GNU AGPL-3.0-or-later](LICENSE) 开源。源自 MaaPracticeBoilerplate 的部分保留原 MIT 声明，见 [NOTICE](NOTICE) 与 [MIT 许可](LICENSES/MIT-MaaPracticeBoilerplate.txt)。
- **使用声明**　本工具开源免费，仅供学习与交流。真实参赛会消耗燃油并影响评级，擂台挑战可能消耗门票。项目不承诺账号安全或比赛胜率，请自行评估并承担使用风险。
