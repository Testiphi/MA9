# MA9 · 狂野飙车 9 国服自动化助手

[下载已发布版本](https://github.com/Testiphi/MA9/releases) · [车单与常见问题](README.zh-CN.md) · [English](README.en.md)

MA9 在 Windows 上连接 MuMu 模拟器，支持三项多人赛事、个人车库管理和擂台日常。第一次使用可以直接试选一辆车，无需扫描车库或填写车单。

> **新版首次使用请选择「预演」。** 公开版 v1.0.0-beta.2 没有「预演」，首次请只选「多人运行时数据自检（Agent）」，两项「多人循环试跑」均会真实发车。 「日常」会真实参赛、消耗燃油并影响评级。本文按 2026 年 12 月 14 日的源码界面编写，已发布版本的功能以对应发布说明为准。

## 第一次使用

1. 下载 Windows x64 完整分发包，解压到新目录。使用分发包无需安装 Python。GitHub 的 Source code 和单独的 `.ma9p` 资源归档都不能直接启动。
2. 在 MuMu 中开启 ADB 调试，登录游戏并切换到简体中文。使用 16∶9 横屏，先停在游戏主页或经典系列赛介绍页。
3. 双击 `MFAAvalonia.exe`，选择资源「官服」、控制器「安卓端」，连接正在运行的模拟器。「官服」是资源名称，游戏渠道另行识别。
4. 选择「预演」（试选一辆 · 不开赛），点击「开始任务」。停在车辆详情页后，核对车型、性能分、余油和 TouchDrive。

## 接下来想做什么？

| 目标 | 在界面里选择 | 会发生什么 |
| --- | --- | --- |
| 先跑一局 | 多人上 → 实机，局数设为 1 | 实际参赛一次，建议先看完整结算 |
| 自动跑日常 | 日常 | 自动识别段位、智能选车和用油，最多发车 10 次 |
| 接着跑中断的日常 | 续跑 | 仅在记录可核对且没有未决比赛时继续剩余局数 |
| 刷单项里程碑 | 多人上 / 多人中 / 多人右 | 分别对应经典系列赛、试驾挑战、周末对决。实机目标为 34000 / 6000 / 3000 分 |
| 刷多项里程碑 | 全满 → 全部刷满 | 周末开放时先跑周末，再跑试驾、经典。缺车先换项，详见[轮转与等待规则](docs/ma9-all-milestones.md) |
| 检查擂台进度 | 擂台 → 擂台日常 | 先做只读检查。实战会用票，购票默认关闭，详见[擂台指南](docs/ma9-player-gauntlet-guide-20261213.md) |
| 只打开游戏 | 唤醒 | 启动已识别的客户端，登录与角色确认由你完成 |
| 清理已知弹窗 | 处理弹窗 | 尝试安全关闭并核对主页，遇到无法判断的页面会停止 |
| 整理自己的车 | 扫描并导出，或打开 `MA9-我的车单.html` | 可按段位选车、搜索昵称、拖动调整顺序 |
| 设置擂台防守 | 防守预览 → 五车防守 | 先看方案，再决定是否在游戏内选车 |

## 默认如何选车？

经典多人要求当前性能分**严格超过国服满改分的 90%**。例如满改 4000 分，3600 分不通过，3601 分通过。使用国服满改数据，卡片斜杠后的当前星级上限不参与计算。多人不再额外卡星级。

智能用油会参考上一局的余油安排下一辆车。位置记忆只帮助缩短查找时间，每次开赛前仍会核对当前车辆、分数、余油和 TouchDrive。需要固定出车顺序时，参见[自定义车单](README.zh-CN.md#自定义车单)。

## 停下来怎么办？

- **华为端广告**。识别到华为渠道和对应浮窗时，会核验「本应用今日不再展示」的勾选状态，再关闭广告。若已勾选，只尝试关闭。游戏内礼包另行识别。
- **主页面被横幅遮挡**。等待油量回满提示消失。遇到徽章或余额图标疑似价格时，程序会重新取帧。请勿手动连点，持续无法排除消费风险时会停止。
- **多人补油或门票弹窗**。只尝试关闭已核实的叉。选车时若满足恢复条件，会回大厅核对段位和蓝币，再尝试换车一次。不会主动购买油量或门票。
- **顶号、支付提示或余额异常**。先人工检查账号和画面。不要反复启动任务，也不要为继续运行而确认消费。
- **已经发车但结果未知**。先在游戏内检查比赛是否结束。关闭弹窗不代表完成比赛，程序不会自动补发。详见[续跑条件和故障排查](README.zh-CN.md#中断后能否继续)。

## 当前验证范围

| 功能 | 验证进度 | 使用边界 |
| --- | --- | --- |
| 经典多人 | G56 在钻石段位[连续完成 10 局](docs/ma9-mp-g54-live.md)，全程自动结算、返回，油尽后自动换车 | 真实补油弹窗和其他段位仍需复测。日常多人预设只跑经典系列赛 |
| 试驾挑战、周末对决 | [试驾连续 3/3，周末单局通过](docs/ma9-mp-rotating-series.md)，试驾已验证油尽换车 | G56 未包含。周末连续测试在匹配时保护停机，两项刷满均待实测 |
| 擂台防守 | G56 提供阵容预览和五车防守配置 | 先预览方案，确认后再选车 |
| 擂台挑战 | 源码已离线验证[五槽互斥选车与同槽回读](docs/ma9-gauntlet-lineup-20261213.md)、[五局策略、刷新和领箱保护](docs/ma9-gauntlet-daily-guards-20261213.md) | 各路径的实测范围见擂台指南。点击游戏内的「挑战」就可能扣票 |

[补油与换车验收](docs/ma9-refill-g50.md) · [弹窗与中断记录](docs/ma9-mp-g49-interruptions.md) · [位置记忆实测](docs/ma9-position-memory-g44.md) · [渠道与续跑](docs/ma9-g37-client-and-resume.md)

## 数据、统计与本地记录

- [国服数据同步](docs/zh_cn/develop/rp01_sync.md)采用预检、备份、写入和回读。12 月 14 日同步后共有 4806 条记录，含 622 条自动候选。理论成绩的更新不改变自动候选顺序。
- 金币时薪按本次任务累计收益和总耗时计算，包含导航、选车、匹配、结算和跨赛事等待。
- 启用[训练磁带](docs/ma9-training-tapes.md)后，v3.1 记录保存在当前包的 `debug/training_tapes/batches-v3`。排查故障时先看 `debug/navigation` 和 `debug/sessions`。请勿公开上传原始日志、截图、车库绑定或账本。

## 开发与打包

Windows 环境初始化见 [setup_dev.ps1](tools/setup_dev.ps1)。运行逻辑在 [agent/ma9_agent](agent/ma9_agent)，正式任务与选项由 [build_baseline_package.py](tools/build_baseline_package.py) 生成。构建需另备匹配的原生运行时，包括 Git 忽略的 `deps/runtime-bundle/native-cohort/host_witness_1600.dll`。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s agent/tests
$env:NODE_OPTIONS='--max-old-space-size=16384'
pnpm check
.\.venv\Scripts\python.exe -X utf8 tools/build_baseline_package.py --pack --output dist/MA9-local --work build/MA9-local-work
```

请给输出和工作目录分别选用新的空路径。固定验证包 `dist/MA9-baseline` 可能已有配置、车单和磁带。`--force` 会删除原输出目录，构建工具也会重建工作目录。参考[分发与本地诊断](docs/ma9-packaging.md)。

## 鸣谢与许可

基于 [MaaPracticeBoilerplate](https://github.com/MaaXYZ/MaaPracticeBoilerplate)，由 [MaaFramework](https://github.com/MaaXYZ/MaaFramework) 和 [MFAAvalonia](https://github.com/SweetSmellFox/MFAAvalonia) 驱动。任务交互参考 [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights)。

项目采用 [GNU AGPL-3.0-or-later](LICENSE)。源自 MaaPracticeBoilerplate 的部分保留原 MIT 声明，见 [NOTICE](NOTICE) 和 [MIT 许可](LICENSES/MIT-MaaPracticeBoilerplate.txt)。
