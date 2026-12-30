<div align="center"><!-- markdownlint-disable-line MD041 -->

# MA9

<strong>《狂野飙车 9》国服开源自动化助手</strong>

安卓手机或平板可独立运行，无需电脑或 Root。Windows x64 桌面版通过 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 连接 MuMu 模拟器。<br>
支持多人里程碑、每日与赛季赛事、车辆战利品、车库整理和擂台日常。默认零消费，可先预演选车，不发车。

<div>
  <img alt="Android arm64" src="https://img.shields.io/badge/platform-Android%20arm64-3DDC84">
  <img alt="Windows x64" src="https://img.shields.io/badge/platform-Windows%20x64-blueviolet">
  <a href="https://github.com/Testiphi/MA9/releases"><img alt="release" src="https://img.shields.io/github/v/release/Testiphi/MA9?include_prereleases"></a>
  <a href="LICENSE"><img alt="license" src="https://img.shields.io/github/license/Testiphi/MA9"></a>
  <a href="https://github.com/Testiphi/MA9/stargazers"><img alt="stars" src="https://img.shields.io/github/stars/Testiphi/MA9?style=social"></a>
</div>

<br>

[Releases 下载](https://github.com/Testiphi/MA9/releases) · [安卓 Open Beta 指南](docs/open-beta-guide.md) · [详细使用指南](README.zh-CN.md) · [擂台与多人指南](docs/guide/gauntlet.md) · [English](README.en.md)

</div>

## 快速上手

两端都请先登录国服，完成游戏更新，设为**简体中文、横屏全屏**。从 [Releases](https://github.com/Testiphi/MA9/releases) 选择对应平台的安装包。

**安卓独立版（Android arm64）** 可在手机或平板上直接安装 `MA9-*.apk`。

1. 按首页四步引导开启触控、允许悬浮窗、授权屏幕捕获，再按设备提示将后台省电设为「无限制」，在最近任务中锁定 MA9。Android 14 及以上请选择「共享整个屏幕」。
2. 默认「自动优选」可直接使用免 Root 无障碍触控，无需安装 Shizuku。在「游戏渠道」核对自动识别结果，装了多个服时手动指定。请勿使用小窗或分屏。
3. 切回游戏，在悬浮控制台选「车辆战利品 → 选车预演」，核对后再选实车模式，点「开始执行」。也可用「一键日常」选好任务后开跑。

> [!TIP]
> 开启「MA9 触控与急停服务」后，运行中随时可按**音量下键**急停。只用 Shizuku 或 Stellar 时，请点悬浮窗红色停止键或从通知栏停止。详见[安卓上手指南](docs/open-beta-guide.md)。

**Windows x64 桌面版** 需要 MuMu 模拟器，请先开启本地 ADB 调试。

1. 将 Windows x64 完整包解压到**新目录**。包内已带运行环境，无需安装 Python。源码与单独的 `.ma9p` 规则包不能直接启动。
2. 在 MuMu 中打开游戏，停在主页。启动 `MFAAvalonia.exe`，资源选「默认」或指定渠道，控制器选「安卓端」，连接模拟器。
3. 打开「自定义」，只勾选「多人上」，点齿轮选「仅选车预演」。在车辆详情页核对车型、性能分、余油和自动驾驶，确认后再切换实战。

> [!IMPORTANT]
> **桌面版「一键持续运行」与「自定义」默认会真实发车**，会耗油并影响评级。「擂台」默认不勾选，勾选后默认实战，点击挑战即可能消耗对决券。历史版本差异以对应 [Release 说明](https://github.com/Testiphi/MA9/releases) 为准。

## 核心功能

- **安卓独立版**能自动识别[国服 14 个渠道包](docs/open-beta-guide.md#核对游戏渠道)，适配 16:9、16:10、20:9 等常见比例、挖孔屏及 100%～150% 系统字号。OCR 在本机离线运行，无需上传游戏画面。
- **无障碍触控**只注入手势，不读取窗口内容。支持多指并发，长按漂移时可点选路线，松开后衔接喷氮。也可授权 Shizuku（Root 或 Shell）或 Stellar，连接不可用时「自动优选」会切回已开启的无障碍触控。
- **任务队列**可按需调整。安卓端运行中可给后续任务改名、排序，不打断当前对局。桌面版「一键持续运行」依次跑多人右、中、上、杯赛蓝币和车辆战利品，也可在「自定义」里单独选任务。
- **多人里程碑**默认目标为多人上 34000 分、试驾挑战 6000 分、周末对决 3000 分。多人上可按段位停止，「里程碑刷满」可在缺油时换项、等待回油。
- **智能选车**在多人上优先选性能分高于国服满改分 90% 的车。可用桌面版网页按段位自定义车单，也可按 `1-20,25` 这样的顺位选车。点击车身时避开右侧图纸小卡。
- **每日车辆战利品**跳过没有倒计时的往期卡，确认零票才发车，赛后核对金币到账。杯赛蓝币、寻车、条件赛事、特殊赛事和周末爆冲单独运行默认预演，另支持狂飙寻宝和免费福利。
- **路线分享与规则更新**可在安卓端完成。悬浮窗支持导入、导出 `MA9R1` 路线码。赛道和赛事规则可在线更新或离线导入 `.ma9p` 包，通过完整性校验后生效。
- **擂台**支持下防、等到周日指定时段进组和连续进攻。可扫描并导出个人车库，配车时参考自己在各条赛道上的稳定用时与出分率。
- **默认零消费**，不买油、不买票、不点广告、不用金币刷新。点击前拦截真钱礼包和未经授权的蓝币消费，蓝币异常减少立即停机。每局发车后锁定本次记录，结算未核实前不会重复发车。

## 常用入口速览

| 目标 | 推荐入口 | 说明 |
| --- | --- | --- |
| 安卓首次核对 | **悬浮窗 → 车辆战利品 → 选车预演** | 先看选车结果，再选「0票实车」试跑一局 |
| 安卓调整任务 | **悬浮窗 → 一键日常 / 日常+多人刷分** | 核对勾选项和运行方式后点「开始执行」 |
| 桌面首次核对 | **自定义 → 多人上 → 仅选车预演** | 只勾选多人上，试选一辆车停在详情页，不开赛、不耗油 |
| 刷多人后持续攒金币 | **一键持续运行** | 自动唤醒，依次跑多人、杯赛蓝币与车辆战利品，不含擂台 |
| 刷单项或冲段 | **自定义 → 多人上 / 试驾挑战（多人中） / 周末对决（多人右）** | 勾选目标赛事；限段在多人上的「停止条件 · 里程碑或限段」里设置 |
| 跨赛事轮转，刷满即停 | **自定义 → 添加任务 → 里程碑刷满** | 单独勾选即可，详见[轮转与等待规则](docs/guide/all-milestones.md) |
| 只刷金币 | **自定义 → 车辆战利品** | 确认零票发车，可保留开始唤醒并取消其他赛事 |
| 每日、赛季活动与福利 | **条件赛事 / 特殊赛事 / 周末爆冲（赛季） / 狂飙寻宝 / 免费福利** | 顶部独立标签即可运行（也可在自定义中添加），赛事默认预演 |
| 整理车库与车单 | **车库扫描** / `MA9-我的车单.html` | 导出个人车库，或用网页调整各段位的[自定义车单](README.zh-CN.md#自定义车单) |
| 擂台下防、卡擂台与进攻 | **自定义 → 擂台** | 默认不勾选；支持「下防（进组即停）」与「卡擂台（周日进组）」 |

## 进阶文档与反馈

- [安卓免 Root Open Beta 指南](docs/open-beta-guide.md) — 四步设置、14 个渠道包、触控切换、规则热更新与诊断反馈
- [使用指南与常见问题](README.zh-CN.md) — 任务队列、每日/赛季赛事、车单、换车方式与 FAQ
- [每日车辆战利品](README.zh-CN.md#每日车辆战利品) — 每周赛道、选车顺序与跑法说明
- [多人里程碑刷满规则](docs/guide/all-milestones.md) — 跨赛事推进顺序、缺油换项与等待复查
- [擂台与多人指南](docs/guide/gauntlet.md) — 资格赛、下防、卡擂台、进攻与停止条件
- [分发与本地诊断](docs/ma9-packaging.md) — 本地日志、状态查询与运行配置
- [协作与数据贡献指南](CONTRIBUTING.md) — 参与开发、一键导出脱敏诊断与匿名赛道统计

遇到异常时，安卓端可在悬浮窗「日志」导出自动脱敏的 `ma9-diag-*.zip`，内含环境体检、近期任务状态和可用的发车记录。桌面端可在源码目录运行 `python -X utf8 tools/export_issue_report.py --include-track-telemetry` 生成脱敏摘要和匿名赛道统计。检查内容后再提交至 [Issues](https://github.com/Testiphi/MA9/issues)。日志和跑图记录默认保存在本机，**请勿公开上传原始日志、未打码截图、账号信息、跑图磁带或车库文件。**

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
