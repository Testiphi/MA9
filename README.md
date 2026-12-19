<div align="center">

# MA9

**《狂野飙车 9》国服开源自动化助手**

基于图像识别与 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 构建，面向 Windows x64 与 MuMu 模拟器。<br>
将多人里程碑、每日与赛季赛事、车辆战利品、车库整理、擂台日常与免费福利交给自动化流程——**默认零消费，支持不开赛预演，数据纯本地。**

<div>
  <img alt="platform" src="https://img.shields.io/badge/platform-Windows%20x64-blueviolet">
  <a href="https://github.com/Testiphi/MA9/releases"><img alt="release" src="https://img.shields.io/github/v/release/Testiphi/MA9?include_prereleases"></a>
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/github/license/Testiphi/MA9"></a>
  <a href="https://github.com/Testiphi/MA9/stargazers"><img alt="stars" src="https://img.shields.io/github/stars/Testiphi/MA9?style=social"></a>
</div>

<br>

[Releases 下载](https://github.com/Testiphi/MA9/releases) · [详细使用指南](README.zh-CN.md) · [擂台与多人指南](docs/guide/gauntlet.md) · [English](README.en.md)

</div>

## 功能介绍

- **一键持续运行与自定义**：自动唤醒游戏、处理华为启动广告并接管进行中的比赛，当前源码的一键队列依次执行开始唤醒、周末对决（多人右）、试驾挑战（多人中）、多人上、杯赛蓝币和车辆战利品。需要单项运行或加入擂台时，可在「自定义」中勾选。
- **多人赛事自动化**：支持多人上（赛事轮换，34000 分）、试驾挑战（多人中，6000 分）与周末对决（多人右，3000 分），内置 261 条赛道策略与通用智能驾驶。周末未开放自动跳过，已结束赛事默认保留奖励；支持多人上限段冲分、动态奖励按未拥有从左选起，以及跨赛事「里程碑刷满」缺油轮转。
- **智能选车与离线车单**：多人上优先选择当前性能分**严格高于国服满改分 90%** 的车辆，不额外限制星级；没有达标车时可自动回找并复核较低分车辆，亦支持按数字顺位选车兜底。随包附带离线网页 `MA9-我的车单.html`，可按段位筛选、拖动排序，并用「读取 MA9 / 写入 MA9」直接保存到分发目录（或导出 JSON）。
- **每日与赛季赛事推进**：覆盖**杯赛蓝币**、**寻车赛事**、可复用**条件赛事**（自动识别每日限时条件活动、过滤星级锁定卡并自适应特技/保速跑法）、**特殊赛事**（含 **N74称霸** 与当期多阶段特赛自动推进回补）及**周末爆冲（赛季）**（自动与多人右周末对决区分），默认均支持不开赛预演与仅用现有票实战。
- **每日车辆战利品**：确认零票后发车，自动识别赛道、按余油换车并统计金币收益。满星 KTM X-BOW GTX 跑「喧闹铁路」「信仰之跃」和「东方巴黎」时会自动匹配跑法，无需手动选图。
- **狂飙寻宝与免费福利**：**狂飙寻宝**自动领已完成任务币并仅用现有普通随机币补满每日 3 次投币；**免费福利**自动收齐商店免费包（不含车手联会）、每日目标、俱乐部里程碑（无俱乐部自动跳过）与通行证免费档，遇到车辆升星或可解锁提示自动截图归档。
- **个人车库与擂台日常**：支持快速/深度扫描已拥有车辆并导出个人车库，擂台可按指定账号最近扫描选车；支持定时下防、资格赛进组、**卡擂台（周日进组）**北京时间读秒提交与连续进攻（目标每日 22 个手套，指定四图支持极速车高手档策略）。定时、金币刷新与每日购票默认关闭。
- **全面屏兼容与消费保护**：适配 `16∶9` 至全面屏比例的多人赛道横幅与里程碑定界识别，支持无路程模式局内智能驾驶与底栏防遮挡识别（并预留安卓端零 `maa` 依赖内核接口）。默认不补油、不购票、不用金币刷新对手；遇到不明消费提示、账号冲突或无法确认的结算时立即停手并保留本地记录。

| 模块 | 默认安全边界 |
| --- | --- |
| 一键持续运行 / 多人上、中、右 / 里程碑刷满 | 杯赛蓝币只用现有活动票。多人赛事已结束时默认保留奖励，均不补油 |
| 杯赛 / 寻车 / 条件赛事 / 特殊赛事 / 周末爆冲 | 单独运行时默认预演（不发车），实战默认不补票、不买油；不触碰车手联会与特赛右上角阶段奖励 |
| 每日车辆战利品 | 确认零票才发车，只耗油 |
| 狂飙寻宝 / 免费福利 | 只用现有普通随机币、只领免费项（商店不含车手联会），跳过付费与广告 |
| 车库扫描与 `MA9-我的车单.html` | 纯本地运行，写入配置前自动备份旧文件 |
| 擂台（下防、卡擂台与进攻） | 默认不勾选。实战自动进组，定时、金币刷新与每日购票默认关闭 |

## 快速上手

> **运行环境**：Windows x64 + MuMu 模拟器（开启本地 ADB 调试），游戏设为**简体中文、16∶9 横屏**。

1. **下载解压**：前往 [Releases](https://github.com/Testiphi/MA9/releases) 下载 Windows x64 完整分发包，解压到**新目录**。包内已包含运行环境，无需安装 Python（GitHub 自动生成的 Source code 与单独的 `.ma9p` 归档不能直接启动）。
2. **准备游戏**：在 MuMu 中登录游戏并完成更新，首次核对建议先停在游戏主页或经典系列赛介绍页。
3. **连接模拟器**：启动 `MFAAvalonia.exe`，顶部资源选择**默认**，控制器选择**安卓端**，连接正在运行的模拟器。多个游戏包共存时，在顶部资源中指定渠道。
4. **首次预演核对（推荐）**：打开**自定义**，只勾选**多人上** → 点该行齿轮将运行方式改为**仅选车预演** → 点击开始任务。程序会停在车辆详情页，方便核对车型、性能分、余油和自动驾驶状态，无需提前扫描车库；确认无误后再切回实战或使用**一键持续运行**。

> [!IMPORTANT]
> **开跑前提示**：**一键持续运行**与**自定义**默认会真实发车（耗油并影响评级）；**擂台**默认不勾选，勾选后默认实战，点击挑战即可能消耗对决券。首次使用建议先按第 4 步完成预演。

<details>
<summary>历史版本差异说明（v1.0.0-beta.5 / v1.0.0-beta.4 / v1.0.0-beta.2）</summary>

- `v1.0.0-beta.5` 新增赛季「特殊赛事」「周末爆冲（赛季）」「狂飙寻宝」、每日通用「条件赛事」、工具「免费福利」、擂台「卡擂台（周日进组）」与指定账号扫描车库选车、深度车库扫描、数字顺位选车兜底及全面屏识别兼容。
- 从 `v1.0.0-beta.4` 起，「持续运行」更名为「一键持续运行」。
- 仍在使用 `v1.0.0-beta.2` 的玩家，该版本没有选车预演，两项「多人循环试跑」都会真实发车；首次核验请只勾选「多人运行时数据自检（Agent）」。
- 其他版本请以对应 [Release 说明](https://github.com/Testiphi/MA9/releases) 为准。

</details>

## 常用入口速览

| 目标 | 推荐入口 | 说明 |
| --- | --- | --- |
| 首次核对 | **自定义 → 多人上 → 仅选车预演** | 只勾选多人上，试选一辆车停在详情页，不开赛、不耗油 |
| 刷多人后持续攒金币 | **一键持续运行** | 自动唤醒，依次跑多人右、中、上、杯赛蓝币与车辆战利品，不含擂台 |
| 刷单项或冲段 | **自定义 → 多人上 / 试驾挑战（多人中） / 周末对决（多人右）** | 勾选目标赛事；限段在多人上的「停止条件 · 里程碑或限段」里设置 |
| 跨赛事缺油轮转，刷满即停 | **自定义 → 添加任务 → 里程碑刷满** | 单独勾选即可，详见[轮转与等待规则](docs/guide/all-milestones.md) |
| 每日限时与赛季特赛 | **自定义 → 添加任务 → 条件赛事 / 特殊赛事 / 周末爆冲（赛季）** | 默认预演核对选车；切至「用现有票实战（不补票）」即可按已解锁条件刷奖 |
| 寻宝投币与日常领奖 | **自定义 → 添加任务 → 狂飙寻宝 / 免费福利** | 补满每日 3 次寻宝投币并回领任务奖；一键收齐免费奖励 |
| 只刷金币 | **自定义 → 车辆战利品** | 可保留开始唤醒、取消其他赛事；默认持续运行，建议排在最后 |
| 整理车库与车单 | **车库扫描** / `MA9-我的车单.html` | 导出个人车库，或用网页读取/写入各段位的[自定义车单](README.zh-CN.md#自定义车单) |
| 擂台下防、卡擂台与进攻 | **自定义 → 擂台** | 默认不勾选；支持「下防（进组即停）」与「卡擂台（周日进组）」 |

## 进阶文档与反馈

- [使用指南与常见问题](README.zh-CN.md) — 任务队列、自定义车单、换车方式、中断恢复与 FAQ
- [每日车辆战利品](README.zh-CN.md#每日车辆战利品) — 每周赛道、选车顺序与自动驾驶
- [多人里程碑刷满规则](docs/guide/all-milestones.md) — 跨赛事推进、缺油换项与等待复查
- [擂台与多人指南](docs/guide/gauntlet.md) — 资格赛、下防、进攻与停止条件
- [分发与本地诊断](docs/ma9-packaging.md) — 本地日志、状态查询与运行配置

如遇异常，欢迎前往 [Issues](https://github.com/Testiphi/MA9/issues) 提交版本、任务名、停止位置与脱敏片段。日志和跑图记录默认只保存在本机，**请勿公开上传原始日志、截图、账号信息、跑图磁带或车库文件。**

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
