<div align="center">

# MA9

**《狂野飙车 9》国服开源自动化助手**

基于图像识别与 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 构建，面向 Windows x64 与 MuMu 模拟器。<br>
将多人里程碑、每日与赛季赛事、车辆战利品、车库整理与擂台日常交给自动化流程——默认零消费，支持不开赛预演。

<div>
  <img alt="platform" src="https://img.shields.io/badge/platform-Windows%20x64-blueviolet">
  <a href="https://github.com/Testiphi/MA9/releases"><img alt="release" src="https://img.shields.io/github/v/release/Testiphi/MA9?include_prereleases"></a>
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/github/license/Testiphi/MA9"></a>
  <a href="https://github.com/Testiphi/MA9/stargazers"><img alt="stars" src="https://img.shields.io/github/stars/Testiphi/MA9?style=social"></a>
</div>

<br>

[Releases 下载](https://github.com/Testiphi/MA9/releases) · [安卓 Open Beta 指南](docs/open-beta-guide.md) · [详细使用指南](README.zh-CN.md) · [擂台与多人指南](docs/guide/gauntlet.md) · [English](README.en.md)

</div>

## 快速上手

运行环境为 **Windows x64** 与 **MuMu 模拟器**（开启本地 ADB 调试），游戏设为**简体中文、横屏**（推荐 16∶9，兼容常见全面屏比例）。

1. 前往 [Releases](https://github.com/Testiphi/MA9/releases) 下载 Windows x64 完整分发包，解压到**新目录**。包内已自带运行环境，无需安装 Python（GitHub 的 Source code 与单独的 `.ma9p` 归档不能直接启动）。
2. 在 MuMu 中登录游戏并完成更新，首次核对建议先停在游戏主页或多人系列赛介绍页。
3. 启动 `MFAAvalonia.exe`，顶部资源选择**默认**（安装多个渠道时可直接选择对应渠道），控制器选择**安卓端**，连接正在运行的模拟器。
4. 首次推荐先预演核对：打开**自定义**，只勾选**多人上**，点该行齿轮将运行方式改为**仅选车预演**后开始。程序会停在车辆详情页，方便核对车型、性能分、余油和自动驾驶状态，不开赛、不耗油，也无需提前扫描车库；确认无误后再切回实战或使用**一键持续运行**。

> [!TIP]
> **安卓真机 / 平板免 Root（Open Beta）**：无需电脑与 Root，支持全 9 渠道（含共存包）自动识别、蓝币 0 消耗核账与「连续挂多人中（2 小时）」直达入口，详见 [安卓免 Root 上手指南](docs/open-beta-guide.md)（Android 14/15 录屏授权请选择「共享整个屏幕」）。

> [!IMPORTANT]
> **开跑前提示**：**一键持续运行**与**自定义**默认会真实发车（耗油并影响评级）；**擂台**默认不勾选，勾选后默认实战，点击挑战即可能消耗对决券。历史版本差异以对应 [Release 说明](https://github.com/Testiphi/MA9/releases) 为准。

## 核心功能

- **一键持续运行与自定义**：自动唤醒游戏、处理启动广告并接管进行中的比赛，默认依次执行「多人右 → 多人中 → 多人上 → 杯赛蓝币 → 车辆战利品」。需要跑单项、或加入擂台与寻车时，可在「自定义」里勾选。
- **多人赛事自动化**：支持多人上（34000 分）、试驾挑战（6000 分）与周末对决（3000 分），周末未开放自动跳过，已结束赛事默认保留奖励；支持多人上限段冲分，以及单独添加「里程碑刷满」实现跨赛事缺油轮转与等待回油。
- **智能选车与离线车单**：多人上优先选用当前性能分**高于国服满改分 90%** 的车辆，不额外卡星级，缺车时可自动回找较低分车辆，也支持按数字顺位选车。用包内 `MA9-我的车单.html` 即可按段位筛选、拖动排序并保存到分发目录。
- **每日、赛季赛事与福利**：每日车辆战利品确认零票发车并按赛道自动选路刷金币；杯赛蓝币、寻车赛事、条件赛事、特殊赛事（含 N74 称霸）与周末爆冲单独运行默认预演，不自动买票、不买油；另支持狂飙寻宝（每日 3 币）与免费福利自动领取。
- **车库扫描与擂台日常**：支持扫描已拥有车辆并导出个人车库；擂台支持下防进组、卡擂台（周日进组）与连续进攻（目标每日 22 个手套），定时、金币刷新与每日购票均默认关闭。
- **零消费与异常保护**：默认不补油、不购票、不用金币刷新对手；遇到不明消费提示、账号冲突或无法确认的结算时会立即停手，日志与记录纯本地保存。

## 常用入口速览

| 目标 | 推荐入口 | 说明 |
| --- | --- | --- |
| 首次核对 | **自定义 → 多人上 → 仅选车预演** | 只勾选多人上，试选一辆车停在详情页，不开赛、不耗油 |
| 刷多人后持续攒金币 | **一键持续运行** | 自动唤醒，依次跑多人、杯赛蓝币与车辆战利品，不含擂台 |
| 刷单项或冲段 | **自定义 → 多人上 / 试驾挑战（多人中） / 周末对决（多人右）** | 勾选目标赛事；限段在多人上的「停止条件 · 里程碑或限段」里设置 |
| 跨赛事轮转，刷满即停 | **自定义 → 添加任务 → 里程碑刷满** | 单独勾选即可，详见[轮转与等待规则](docs/guide/all-milestones.md) |
| 只刷金币 | **自定义 → 车辆战利品** | 确认零票发车，可保留开始唤醒并取消其他赛事 |
| 每日、赛季活动与福利 | **条件赛事 / 特殊赛事 / 周末爆冲（赛季） / 狂飙寻宝 / 免费福利** | 顶部独立标签即可运行（也可在自定义中添加），赛事默认预演 |
| 整理车库与车单 | **车库扫描** / `MA9-我的车单.html` | 导出个人车库，或用网页调整各段位的[自定义车单](README.zh-CN.md#自定义车单) |
| 擂台下防、卡擂台与进攻 | **自定义 → 擂台** | 默认不勾选；支持「下防（进组即停）」与「卡擂台（周日进组）」 |

## 进阶文档与反馈

- [安卓免 Root Open Beta 指南](docs/open-beta-guide.md) — 3 步授权、Android 14/15 全屏录屏提醒、全 9 渠道识别、规则热更与脱敏诊断反馈
- [使用指南与常见问题](README.zh-CN.md) — 任务队列、每日/赛季赛事、车单、换车方式与 FAQ
- [每日车辆战利品](README.zh-CN.md#每日车辆战利品) — 每周赛道、选车顺序与跑法说明
- [多人里程碑刷满规则](docs/guide/all-milestones.md) — 跨赛事推进顺序、缺油换项与等待复查
- [擂台与多人指南](docs/guide/gauntlet.md) — 资格赛、下防、卡擂台、进攻与停止条件
- [分发与本地诊断](docs/ma9-packaging.md) — 本地日志、状态查询与运行配置
- [协作与数据贡献指南](CONTRIBUTING.md) — 参与开发、一键导出脱敏诊断与匿名赛道统计

如遇异常或希望贡献未识别赛道别名与跑法统计，可运行 `python -X utf8 tools/export_issue_report.py --include-track-telemetry` 一键生成自动脱敏摘要并提交至 [Issues](https://github.com/Testiphi/MA9/issues)。日志和跑图记录默认保存在本机，**请勿公开上传原始日志、未打码截图、账号信息、跑图磁带或车库文件。**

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

- **致谢**：项目基于 [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate) 创建，由 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 与 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) 驱动，任务组织与交互体验参考 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights)。
- **开源许可**：采用 [GNU AGPL-3.0-or-later](LICENSE) 开源。源自 MaaPracticeBoilerplate 的部分保留原 MIT 声明，见 [NOTICE](NOTICE) 与 [MIT 许可](LICENSES/MIT-MaaPracticeBoilerplate.txt)。
- **使用声明**：本工具开源免费，仅供学习与交流。真实参赛会耗油并影响评级，擂台挑战可能消耗对决券。项目不承诺账号安全或比赛胜率，请自行评估并承担使用风险。
